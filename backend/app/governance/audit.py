"""Tamper-evident, append-only audit trail: keyed hash chain + external anchors (F-H3).

* Every entry: ``entry_hash = HMAC-SHA256(key[key_id], prev_hash || canonical(entry))``.
  ``key_id`` names the key family of the writer: ``api`` (API process only) or ``mcp``
  (MCP server). Because each hash covers the previous one, rewriting ANY earlier entry
  forces recomputation of every later entry - including API-keyed ones, which requires
  the API key that the MCP process and the database never hold.
* Entries written before keyed hashing (``key_id='legacy'``) use plain SHA-256 and are
  sealed once by an API-keyed ``audit.legacy_sealed`` entry.
* The chain head is periodically *anchored* to an append-only JSONL file outside the
  database (HMAC-protected). Verification cross-checks every anchor, so truncation or a
  full rewrite with recomputed hashes is detected even by an attacker with DB write access
  - unless they also hold the API key AND can rewrite the anchor file (ship anchors to WORM
  storage in production).
* DB triggers forbid UPDATE/DELETE on ``audit_logs``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.core.util import canonical_json, iso, utcnow

GENESIS = "0" * 64
ActorType = Literal["human", "ai", "system"]


@dataclass(frozen=True)
class AuditSigner:
    key_id: Literal["api", "mcp"]
    key: str


def _entry_payload(entry: dict[str, Any]) -> str:
    return canonical_json(entry)


def _keyed_hash(key: str, prev_hash: str, entry: dict[str, Any]) -> str:
    return hmac.new(key.encode(), (prev_hash + _entry_payload(entry)).encode(), hashlib.sha256).hexdigest()


def _legacy_hash(prev_hash: str, entry: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical_json(entry)).encode()).hexdigest()


def append_audit(conn: sqlite3.Connection, *, signer: AuditSigner, actor_user_id: int | None,
                 actor_type: ActorType, action: str, entity: str | None = None,
                 entity_id: str | int | None = None, approval_id: str | None = None,
                 details: dict[str, Any] | None = None) -> int:
    if not conn.in_transaction:
        raise RuntimeError("append_audit must run inside a transaction")
    last = conn.execute("SELECT entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else GENESIS
    entry = {
        "ts": iso(utcnow()), "actor_user_id": actor_user_id, "actor_type": actor_type, "action": action,
        "entity": entity, "entity_id": None if entity_id is None else str(entity_id), "approval_id": approval_id,
        "details_json": canonical_json(details or {}), "key_id": signer.key_id,
    }
    h = _keyed_hash(signer.key, prev, entry)
    cur = conn.execute(
        """INSERT INTO audit_logs(ts, actor_user_id, actor_type, action, entity, entity_id, approval_id,
                                  details_json, prev_hash, entry_hash, key_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (entry["ts"], actor_user_id, actor_type, action, entity, entry["entity_id"], approval_id,
         entry["details_json"], prev, h, signer.key_id))
    return int(cur.lastrowid)


def _row_entry(r: sqlite3.Row) -> dict[str, Any]:
    e = {k: r[k] for k in ("ts", "actor_user_id", "actor_type", "action", "entity", "entity_id",
                           "approval_id", "details_json")}
    if r["key_id"] != "legacy":
        e["key_id"] = r["key_id"]
    return e


def verify_chain(conn: sqlite3.Connection, keys: dict[str, str], anchor_path: Path | None = None, *,
                 anchor_public_key: str | None = None, mirror_path: Path | None = None,
                 max_lag_seconds: int = 180) -> dict[str, Any]:
    """Recompute the keyed chain; if an anchor file is given, verify the signed anchor chain too."""
    prev = GENESIS
    count = 0
    hashes: dict[int, str] = {}
    stamps: dict[int, str] = {}
    for r in conn.execute("SELECT * FROM audit_logs ORDER BY id"):
        entry = _row_entry(r)
        if r["key_id"] == "legacy":
            expected = _legacy_hash(prev, entry)
        elif r["key_id"] in keys:
            expected = _keyed_hash(keys[r["key_id"]], prev, entry)
        else:
            return {"valid": False, "entries_checked": count, "first_invalid_id": r["id"],
                    "reason": f"no verification key for key_id={r['key_id']}", **_anchor_stub()}
        if r["prev_hash"] != prev or not hmac.compare_digest(expected, r["entry_hash"]):
            return {"valid": False, "entries_checked": count, "first_invalid_id": r["id"],
                    "reason": "hash mismatch (entry altered, inserted or re-chained)", **_anchor_stub()}
        hashes[r["id"]] = r["entry_hash"]
        stamps[r["id"]] = r["ts"]
        prev = r["entry_hash"]
        count += 1
    if not anchor_path:
        return {"valid": True, "entries_checked": count, "first_invalid_id": None, "reason": None, **_anchor_stub()}
    a = check_anchors(hashes, stamps, anchor_public_key, anchor_path, mirror_path, max_lag_seconds)
    valid = not a["problems"]
    return {"valid": valid, "entries_checked": count, "first_invalid_id": a.get("first_mismatch_id"),
            "reason": None if valid else "; ".join(a["problems"]), **a}


def _anchor_stub() -> dict[str, Any]:
    return {"anchors_checked": 0, "anchor_mismatches": 0, "last_anchor_id": None, "unanchored_entries": 0,
            "problems": []}


# --------------------------------------------------------------------------- anchors --
# Threat model: an attacker with write access to the database AND the anchor file(s), who may even
# hold the HMAC audit keys, but NOT the API master secret (from which the Ed25519 anchor-signing key
# is derived). Each anchor line is {seq, id, entry_hash, ts, prev, sig}: Ed25519-signed and
# hash-chained to the previous line. Hence:
#   * rewriting anchored history            -> entry_hash mismatch at an anchor
#   * forging / replacing anchors           -> invalid signature (no private key)
#   * deleting or reordering anchor lines   -> broken seq / prev chain
#   * truncating the anchor tail or deleting the file
#                                            -> audit entries older than max_lag remain unanchored
#                                               (the API anchors every ~30 s)
#   * an optional mirror on independent storage must agree line-for-line.
# Out of scope: an attacker holding the master secret (mitigate with WORM/remote mirror storage).

def _anchor_body(rec: dict[str, Any]) -> bytes:
    return canonical_json({k: rec[k] for k in ("seq", "id", "entry_hash", "ts", "prev")}).encode()


def _read_anchors(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"_corrupt": line[:80]})
    return out


def anchor_head(conn: sqlite3.Connection, signing_key: str, anchor_path: Path,
                mirror_path: Path | None = None) -> dict[str, Any] | None:
    """Append the current chain head as a signed, chained anchor (idempotent per head)."""
    from app.security import ed25519
    row = conn.execute("SELECT id, entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    existing = _read_anchors(anchor_path)
    last = existing[-1] if existing else None
    if last and last.get("id") == row[0] and last.get("entry_hash") == row[1]:
        return last
    rec = {"seq": (last.get("seq", 0) + 1) if last else 1, "id": row[0], "entry_hash": row[1], "ts": iso(utcnow()),
           "prev": hashlib.sha256(json.dumps(last, sort_keys=True).encode()).hexdigest() if last else GENESIS}
    rec["sig"] = ed25519.sign(signing_key, _anchor_body(rec)).hex()
    for path in (anchor_path, mirror_path):
        if path is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    return rec


def check_anchors(hashes: dict[int, str], stamps: dict[int, str], public_key: str | None, path: Path,
                  mirror_path: Path | None = None, max_lag_seconds: int = 180) -> dict[str, Any]:
    from app.core.util import parse_iso
    from app.security import ed25519
    problems: list[str] = []
    anchors = _read_anchors(path)
    mismatches, first_bad, prev, last_id = 0, None, GENESIS, 0
    if public_key is None:
        problems.append("no anchor public key supplied")
    for idx, a in enumerate(anchors, 1):
        ok = "_corrupt" not in a
        try:
            ok = ok and a["seq"] == idx and a["prev"] == prev
            ok = ok and public_key is not None and ed25519.verify(public_key, bytes.fromhex(a["sig"]), _anchor_body(a))
            ok = ok and hashes.get(a["id"]) == a["entry_hash"]
        except (KeyError, ValueError, TypeError):
            ok = False
        if not ok:
            mismatches += 1
            first_bad = first_bad or a.get("id")
        prev = hashlib.sha256(json.dumps(a, sort_keys=True).encode()).hexdigest()
        if ok:
            last_id = max(last_id, a["id"])
    if mismatches:
        problems.append(f"{mismatches} anchor(s) invalid: forged, reordered, removed or history rewritten")
    # Truncation / deletion / stalled anchoring: old entries that no anchor covers.
    now = utcnow()
    stale = [i for i in hashes if i > last_id and (now - parse_iso(stamps[i])).total_seconds() > max_lag_seconds]
    if stale:
        problems.append(f"{len(stale)} audit entries older than {max_lag_seconds}s are not covered by any anchor "
                        "(anchor file truncated/replaced or anchoring stalled)")
    if mirror_path is not None:
        mirror = _read_anchors(mirror_path)
        if mirror != anchors:
            problems.append("anchor mirror disagrees with primary anchor file")
    return {"anchors_checked": len(anchors), "anchor_mismatches": mismatches, "last_anchor_id": last_id or None,
            "unanchored_entries": sum(1 for i in hashes if i > last_id), "first_mismatch_id": first_bad,
            "problems": problems}


def seal_legacy(conn: sqlite3.Connection, signer: AuditSigner) -> bool:
    """Seal pre-keyed entries once with an API-keyed entry (idempotent)."""
    if signer.key_id != "api":
        raise ValueError("legacy entries must be sealed with the API key")
    legacy = conn.execute("SELECT COUNT(*), MAX(id) FROM audit_logs WHERE key_id='legacy'").fetchone()
    if not legacy[0] or conn.execute("SELECT 1 FROM audit_logs WHERE action='audit.legacy_sealed'").fetchone():
        return False
    head = conn.execute("SELECT entry_hash FROM audit_logs WHERE id=?", (legacy[1],)).fetchone()[0]
    append_audit(conn, signer=signer, actor_user_id=None, actor_type="system", action="audit.legacy_sealed",
                 details={"legacy_entries": legacy[0], "legacy_head": head})
    return True


def list_audit(conn: sqlite3.Connection, *, limit: int = 100, offset: int = 0, action: str | None = None,
               entity: str | None = None, actor_user_id: int | None = None) -> dict[str, Any]:
    where, params = [], []
    if action:
        esc = action[:60].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("a.action LIKE ? ESCAPE '\\'")
        params.append(f"{esc}%")
    if entity:
        where.append("a.entity = ?")
        params.append(entity[:60])
    if actor_user_id:
        where.append("a.actor_user_id = ?")
        params.append(int(actor_user_id))
    w = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM audit_logs a {w}", params).fetchone()[0]
    rows = conn.execute(
        f"""SELECT a.*, u.username FROM audit_logs a LEFT JOIN users u ON u.id = a.actor_user_id {w}
            ORDER BY a.id DESC LIMIT ? OFFSET ?""", [*params, max(1, min(limit, 500)), max(0, offset)]).fetchall()
    return {"total": total, "entries": [{
        "id": r["id"], "ts": r["ts"], "actor_user_id": r["actor_user_id"], "actor_username": r["username"],
        "actor_type": r["actor_type"], "action": r["action"], "entity": r["entity"], "entity_id": r["entity_id"],
        "approval_id": r["approval_id"], "details": json.loads(r["details_json"]), "entry_hash": r["entry_hash"],
        "key_id": r["key_id"],
    } for r in rows]}
