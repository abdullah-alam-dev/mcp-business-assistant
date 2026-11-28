"""Sessions (API) and single-use identity assertions (API -> MCP server).

Sessions
  256-bit random opaque tokens; only SHA-256 hashes are stored. Each session also has a
  CSRF token (hash stored) for cookie-based auth. Absolute TTL + idle timeout + a cap on
  concurrent sessions per user (oldest revoked).

Identity assertions (F-M6)
  HMAC-signed with the dedicated *identity* key (never the master secret), audience-bound,
  short-lived (default 30 s), bound to the exact tool name and a SHA-256 of the canonical
  arguments, and single-use: the MCP server records each ``jti`` in ``identity_nonces``
  (shared by every MCP process), so a captured assertion cannot be replayed - not for the
  same call, and not for any other tool or arguments.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.core.errors import AuthenticationFailed
from app.core.util import canonical_json, iso, parse_iso, utcnow
from app.security import ed25519
from app.security.rbac import Principal

IDENTITY_META_KEY = "biz.assistant/identity"
AUDIENCE = "biz-mcp-server"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- sessions --
@dataclass(frozen=True)
class NewSession:
    token: str
    csrf_token: str
    expires_at: str


def create_session(conn: sqlite3.Connection, user_id: int, ttl_minutes: int, max_sessions: int = 5) -> NewSession:
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    now = utcnow()
    expires = iso(now + timedelta(minutes=ttl_minutes))
    conn.execute(
        "INSERT INTO sessions(user_id, token_hash, csrf_hash, created_at, last_seen_at, expires_at) VALUES (?,?,?,?,?,?)",
        (user_id, hash_token(token), hash_token(csrf), iso(now), iso(now), expires))
    # Cap concurrent sessions: revoke the oldest active ones beyond the limit.
    active = conn.execute(
        "SELECT id FROM sessions WHERE user_id=? AND revoked_at IS NULL AND expires_at > ? ORDER BY id DESC",
        (user_id, iso(now))).fetchall()
    for (sid,) in active[max_sessions:]:
        conn.execute("UPDATE sessions SET revoked_at=? WHERE id=?", (iso(now), sid))
    return NewSession(token, csrf, expires)


@dataclass(frozen=True)
class SessionInfo:
    principal: Principal
    session_id: int
    csrf_hash: str | None


def resolve_session(conn: sqlite3.Connection, token: str, idle_minutes: int = 30, touch: bool = True) -> SessionInfo:
    if not token or len(token) > 200:
        raise AuthenticationFailed("Invalid or expired session")
    row = conn.execute(
        """SELECT s.id AS sid, s.expires_at, s.revoked_at, s.last_seen_at, s.csrf_hash,
                  u.id, u.username, u.full_name, u.role, u.is_active
           FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""",
        (hash_token(token),)).fetchone()
    now = utcnow()
    if row is None or row["revoked_at"] is not None or not row["is_active"]:
        raise AuthenticationFailed("Invalid or expired session")
    if parse_iso(row["expires_at"]) <= now:
        raise AuthenticationFailed("Invalid or expired session")
    last_seen = parse_iso(row["last_seen_at"]) if row["last_seen_at"] else None
    if last_seen and now - last_seen > timedelta(minutes=idle_minutes):
        conn.execute("UPDATE sessions SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (iso(now), row["sid"]))
        raise AuthenticationFailed("Session expired due to inactivity")
    if touch and (last_seen is None or now - last_seen > timedelta(seconds=30)):
        conn.execute("UPDATE sessions SET last_seen_at=? WHERE id=?", (iso(now), row["sid"]))
    return SessionInfo(Principal(row["id"], row["username"], row["full_name"], row["role"]), row["sid"],
                       row["csrf_hash"])


def revoke_session(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                 (iso(utcnow()), hash_token(token)))


def check_csrf(info: SessionInfo, presented: str | None) -> bool:
    return bool(presented and info.csrf_hash and hmac.compare_digest(hash_token(presented), info.csrf_hash))


# ------------------------------------------------------ identity assertions --
@dataclass(frozen=True)
class IdentityClaims:
    user_id: int
    conversation_id: str | None
    tool: str
    args_hash: str
    jti: str
    expires_at: int


def args_digest(arguments: Any) -> str:
    return hashlib.sha256(canonical_json(arguments if arguments is not None else {}).encode()).hexdigest()


def issue_identity_assertion(key: str, user_id: int, conversation_id: str | None, ttl_seconds: int, *,
                             tool: str, arguments: Any) -> str:
    """Signed with the Ed25519 PRIVATE identity key (API process only)."""
    now = int(time.time())
    claims = {"uid": user_id, "cid": conversation_id, "iat": now, "exp": now + ttl_seconds, "aud": AUDIENCE,
              "jti": secrets.token_hex(16), "tool": tool, "args": args_digest(arguments)}
    body = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_b64(ed25519.sign(key, body.encode()))}"


def verify_identity_assertion(public_key: str, token: object, *, tool: str, arguments: Any) -> IdentityClaims:
    """Ed25519 signature (PUBLIC key only - the verifier cannot mint assertions), audience, expiry
    and call binding. Single-use is enforced by ``consume_nonce``."""
    if not isinstance(token, str) or token.count(".") != 1 or len(token) > 2048:
        raise AuthenticationFailed("Missing or malformed identity assertion")
    body, sig = token.split(".")
    try:
        sig_bytes = _unb64(sig)
    except (ValueError, TypeError):
        sig_bytes = b""
    if not ed25519.verify(public_key, sig_bytes, body.encode()):
        raise AuthenticationFailed("Identity assertion signature invalid")
    try:
        c = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError) as exc:
        raise AuthenticationFailed("Identity assertion malformed") from exc
    if c.get("aud") != AUDIENCE:
        raise AuthenticationFailed("Identity assertion audience invalid")
    if int(c.get("exp", 0)) < int(time.time()):
        raise AuthenticationFailed("Identity assertion expired")
    if c.get("tool") != tool:
        raise AuthenticationFailed("Identity assertion was issued for a different tool")
    if c.get("args") != args_digest(arguments):
        raise AuthenticationFailed("Identity assertion does not match the call arguments")
    if not isinstance(c.get("jti"), str) or len(c["jti"]) < 16:
        raise AuthenticationFailed("Identity assertion lacks a nonce")
    return IdentityClaims(int(c["uid"]), c.get("cid"), c["tool"], c["args"], c["jti"], int(c["exp"]))


def consume_nonce(conn: sqlite3.Connection, claims: IdentityClaims) -> None:
    """Record the jti; a second use (from any MCP process) violates the PRIMARY KEY."""
    from datetime import UTC, datetime
    exp = iso(datetime.fromtimestamp(claims.expires_at + 5, UTC))
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO identity_nonces(jti, expires_at) VALUES (?, ?)", (claims.jti, exp))
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        raise AuthenticationFailed("Identity assertion already used (replay)") from None
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def purge_nonces(conn: sqlite3.Connection) -> int:
    cur = conn.execute("DELETE FROM identity_nonces WHERE expires_at < ?", (iso(utcnow()),))
    return cur.rowcount


def load_principal(conn: sqlite3.Connection, user_id: int) -> Principal:
    row = conn.execute(
        "SELECT id, username, full_name, role, is_active FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None or not row["is_active"]:
        raise AuthenticationFailed("User is not active")
    return Principal(row["id"], row["username"], row["full_name"], row["role"])
