"""SQLite connection factory with least-privilege access modes.

Access modes
------------
* ``readonly``  - opened with ``mode=ro`` and ``PRAGMA query_only``; any write raises.
* ``proposer``  - used by the MCP server. A SQLite *authorizer* callback denies every
                  write except INSERTs into the governance tables (approval requests,
                  audit log, tool executions). The MCP process is therefore physically
                  unable to mutate business data, regardless of what code runs in it.
* ``full``      - used only by the API process (approval executor, auth, conversations).

All connections use explicit transactions (``isolation_level=None`` + ``BEGIN``),
foreign keys ON, WAL journaling and a busy timeout for concurrent writers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

AccessMode = Literal["readonly", "proposer", "full"]

PROPOSER_INSERTABLE_TABLES = frozenset({"approval_requests", "audit_logs", "tool_executions", "identity_nonces"})

_ALWAYS_ALLOWED = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}


def _proposer_authorizer(action: int, arg1: str | None, arg2: str | None, db: str | None, src: str | None) -> int:
    if action in _ALWAYS_ALLOWED:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_INSERT and arg1 in PROPOSER_INSERTABLE_TABLES:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect(path: Path | str, mode: AccessMode = "full") -> sqlite3.Connection:
    path = Path(path)
    if mode == "readonly":
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10, check_same_thread=False)
    else:
        conn = sqlite3.connect(path, isolation_level=None, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if mode == "readonly":
        conn.execute("PRAGMA query_only = ON")
    elif mode == "proposer":
        conn.set_authorizer(_proposer_authorizer)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """Atomic unit of work. ``BEGIN IMMEDIATE`` takes the write lock up front so
    read-check-write sequences (version checks, hash chains) are serialized."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def open_db(path: Path | str, mode: AccessMode = "full") -> Iterator[sqlite3.Connection]:
    conn = connect(path, mode)
    try:
        yield conn
    finally:
        conn.close()


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict]:
    return [dict(r) for r in rows]
