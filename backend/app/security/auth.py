"""Login with layered brute-force protection (F-M2).

1. Per-IP global limiter (all usernames)        -> stops password *spraying*
2. Per-IP+username limiter                       -> stops focused guessing bursts
3. Per-account lockout after N consecutive failures (persisted in ``users``)
4. Unknown usernames get an identical in-memory lockout so responses never reveal
   whether an account exists; a dummy hash equalizes timing.
5. In DEMO_MODE the seeded demo accounts (whose passwords are public) are exempt from the
   account-wide lockout, so nobody can lock other visitors out of the demo; they stay rate limited.
Every failure and lockout is written to the keyed audit trail.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import timedelta

from app.config import Settings
from app.core.errors import AuthenticationFailed, RateLimited
from app.core.util import iso, parse_iso, utcnow
from app.db.seed import DEMO_USERS
from app.db.connection import transaction
from app.governance.audit import AuditSigner, append_audit
from app.security.passwords import DUMMY_HASH, verify_password
from app.security.ratelimit import RateLimiter
from app.security.rbac import Principal
from app.security.tokens import NewSession, create_session

LOCKED_MESSAGE = "Too many failed attempts. Try again later."
DEMO_USERNAMES = frozenset(u for u, *_ in DEMO_USERS)


class _PhantomLockouts:
    """Mirror of the per-account lockout for usernames that do not exist."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def locked(self, username: str) -> bool:
        with self._lock:
            n, until = self._data.get(username, (0, 0.0))
            return until > time.time()

    def fail(self, username: str, threshold: int, minutes: int) -> None:
        with self._lock:
            n, until = self._data.get(username, (0, 0.0))
            n += 1
            self._data[username] = (0, time.time() + minutes * 60) if n >= threshold else (n, until)
            if len(self._data) > 50_000:
                self._data.clear()


@dataclass
class AuthService:
    settings: Settings
    signer: AuditSigner

    def __post_init__(self) -> None:
        self.ip_limiter = RateLimiter(self.settings.login_ip_rate_limit_per_minute)
        self.user_limiter = RateLimiter(self.settings.login_rate_limit_per_minute)
        self.phantoms = _PhantomLockouts()

    def login(self, conn: sqlite3.Connection, username: str, password: str, ip: str) -> tuple[Principal, NewSession]:
        uname = username.strip().lower()[:64]
        self.ip_limiter.check(f"ip:{ip}")
        self.user_limiter.check(f"{ip}:{uname}")
        s = self.settings
        row = conn.execute("SELECT id, username, full_name, role, password_hash, is_active, failed_login_count, "
                           "locked_until FROM users WHERE username = ?", (uname,)).fetchone()
        now = utcnow()
        if row is None:
            verify_password(password, DUMMY_HASH)
            locked = self.phantoms.locked(uname)
            if not locked:
                self.phantoms.fail(uname, s.account_lockout_threshold, s.account_lockout_minutes)
            with transaction(conn):
                append_audit(conn, signer=self.signer, actor_user_id=None, actor_type="human",
                             action="auth.login_failed", details={"username": uname, "ip": ip, "reason": "unknown"})
            if locked:
                raise RateLimited(LOCKED_MESSAGE)
            raise AuthenticationFailed("Invalid username or password")
        # Public demo credentials: an account-wide lockout would only let anyone lock everyone else out.
        lockable = not (s.demo_mode and row["username"] in DEMO_USERNAMES)
        if lockable and row["locked_until"] and parse_iso(row["locked_until"]) > now:
            verify_password(password, DUMMY_HASH)
            with transaction(conn):
                append_audit(conn, signer=self.signer, actor_user_id=row["id"], actor_type="human",
                             action="auth.login_blocked", details={"ip": ip, "locked_until": row["locked_until"]})
            raise RateLimited(LOCKED_MESSAGE)
        ok = verify_password(password, row["password_hash"]) and bool(row["is_active"])
        with transaction(conn):
            if not ok:
                failures = row["failed_login_count"] + 1
                lock_until = None
                if not lockable:
                    failures = 0
                elif failures >= s.account_lockout_threshold:
                    lock_until = iso(now + timedelta(minutes=s.account_lockout_minutes))
                    failures = 0
                conn.execute("UPDATE users SET failed_login_count=?, locked_until=? WHERE id=?",
                             (failures, lock_until, row["id"]))
                append_audit(conn, signer=self.signer, actor_user_id=row["id"], actor_type="human",
                             action="auth.account_locked" if lock_until else "auth.login_failed",
                             details={"ip": ip, **({"locked_until": lock_until} if lock_until else {})})
            else:
                conn.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE id=?", (row["id"],))
                session = create_session(conn, row["id"], s.session_ttl_minutes, s.max_sessions_per_user)
                append_audit(conn, signer=self.signer, actor_user_id=row["id"], actor_type="human",
                             action="auth.login", details={"ip": ip})
        if not ok:
            raise AuthenticationFailed("Invalid username or password")
        return Principal(row["id"], row["username"], row["full_name"], row["role"]), session
