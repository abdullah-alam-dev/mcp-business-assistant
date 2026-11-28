from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Fast password hashing for tests (production default is 310k iterations).
os.environ.setdefault("PASSWORD_HASH_ITERATIONS", "1000")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.app import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db.connection import connect  # noqa: E402
from app.db.seed import init_database  # noqa: E402
from app.governance import approvals  # noqa: E402
from app.governance.audit import AuditSigner  # noqa: E402
from app.llm.base import LLMProvider  # noqa: E402
from app.security.rbac import Principal  # noqa: E402

SECRET = "test-secret-" + "x" * 40
PASSWORDS = {"admin": "Admin#2026!", "manager": "Manager#2026!", "ops": "Ops#2026!", "viewer": "Viewer#2026!"}
BUSINESS_TABLES = ["customers", "suppliers", "products", "inventory", "orders", "order_items", "invoices",
                   "payments", "expenses"]


def make_settings(db_path: Path, **kw: Any) -> Settings:
    base = dict(database_path=db_path, app_secret_key=SECRET, llm_provider="deterministic", demo_mode=True,
                login_rate_limit_per_minute=1000, login_ip_rate_limit_per_minute=1000, chat_rate_limit_per_minute=1000,
                account_lockout_threshold=1000)
    base.update(kw)
    return Settings(_env_file=None, **base)


KEYS = make_settings(Path("unused.db"))
SIGNER_API = AuditSigner("api", KEYS.audit_key_api)
SIGNER_MCP = AuditSigner("mcp", KEYS.audit_key_mcp)
AUDIT_KEYS = {"api": KEYS.audit_key_api, "mcp": KEYS.audit_key_mcp}
DECISION = approvals.DecisionContext(approval_key=KEYS.approval_key, signer=SIGNER_API)


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "business.db"
    init_database(path, settings=make_settings(path))
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return path


@pytest.fixture
def db_path(template_db: Path, tmp_path: Path) -> Path:
    target = tmp_path / "business.db"
    shutil.copy(template_db, target)
    anchors = template_db.with_name(template_db.stem + ".audit-anchors.jsonl")
    if anchors.exists():
        shutil.copy(anchors, target.with_name(target.stem + ".audit-anchors.jsonl"))
    return target


@pytest.fixture
def settings(db_path: Path) -> Settings:
    return make_settings(db_path)


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(db_path, "full")
    yield c
    c.close()


def principal(conn: sqlite3.Connection, username: str) -> Principal:
    r = conn.execute("SELECT id, username, full_name, role FROM users WHERE username=?", (username,)).fetchone()
    return Principal(r["id"], r["username"], r["full_name"], r["role"])


@pytest.fixture
def users(conn: sqlite3.Connection) -> dict[str, Principal]:
    return {u: principal(conn, u) for u in PASSWORDS}


def pctx(who: Principal, *, ttl: int = 30, second_ops: frozenset[str] | None = None, max_pending: int = 20,
         idem: str | None = None) -> approvals.ProposalContext:
    return approvals.ProposalContext(
        principal=who, conversation_id=None, signer=SIGNER_MCP, ttl_minutes=ttl,
        second_approver_ops=second_ops if second_ops is not None else frozenset({"bulk_update", "delete", "workflow"}),
        max_pending=max_pending, idempotency_key=idem)


def propose(db_path: Path, fn: Callable[..., dict[str, Any]], who: Principal, *, seal: bool = True,
            ctx: approvals.ProposalContext | None = None, **kwargs: Any) -> dict[str, Any]:
    """Production path: MCP-side proposal on the least-privilege connection, then API-side seal."""
    c = connect(db_path, "proposer")
    try:
        result = fn(c, ctx or pctx(who), **kwargs)
    finally:
        c.close()
    if seal:
        full = connect(db_path)
        try:
            approvals.seal(full, who, result["approval_id"], approval_key=KEYS.approval_key, signer=SIGNER_API)
        finally:
            full.close()
    return result


def decide(db_path: Path, who: Principal, approval: dict[str, Any], decision: str = "approve",
           confirmed: str | None = None) -> dict[str, Any]:
    c = connect(db_path)
    try:
        return approvals.decide(c, who, approval["approval_id"], decision=decision,
                                confirmed_payload_hash=confirmed or approval["payload_hash"], note=None, ctx=DECISION)
    finally:
        c.close()


@pytest.fixture
def make_client(settings: Settings) -> Callable[..., Any]:
    @contextmanager
    def factory(provider: LLMProvider | None = None, transport: str = "inprocess",
                s: Settings | None = None) -> Iterator[TestClient]:
        app = create_app(s or settings, provider=provider, mcp_transport=transport, serve_frontend=False,
                         maintenance_interval_seconds=3600)
        with TestClient(app) as client:
            yield client
    return factory


@pytest.fixture
def client(make_client: Callable[..., Any]) -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def login(client: TestClient, username: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": PASSWORDS[username], "token_mode": True})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # tests using bearer tokens must not silently rely on cookies
    return {"Authorization": f"Bearer {r.json()['token']}"}


def chat(client: TestClient, headers: dict[str, str], message: str, conversation_id: str | None = None) -> list[dict]:
    events = []
    with client.stream("POST", "/api/chat", json={"message": message, "conversation_id": conversation_id},
                       headers=headers) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def answer_text(events: list[dict]) -> str:
    return "".join(e["delta"] for e in events if e["type"] == "text")


def business_fingerprint(path: Path) -> str:
    """Hash of every row of every business table - detects ANY data modification."""
    c = sqlite3.connect(path)
    h = hashlib.sha256()
    for t in BUSINESS_TABLES:
        for row in c.execute(f"SELECT * FROM {t} ORDER BY rowid"):
            h.update(repr(row).encode())
    c.close()
    return h.hexdigest()
