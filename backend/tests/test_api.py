"""HTTP API: authentication, sessions, RBAC, rate limiting, error handling, explorer."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tests.conftest import PASSWORDS, login


def test_login_success_and_me(client) -> None:
    h = login(client, "admin")
    me = client.get("/api/auth/me", headers=h).json()
    assert me["role"] == "admin" and "changes:approve_any" in me["permissions"]


def test_login_failures_are_uniform_and_audited(client, db_path: Path) -> None:
    r1 = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    r2 = client.post("/api/auth/login", json={"username": "nobody", "password": "wrong"})
    assert r1.status_code == r2.status_code == 401
    assert r1.json() == r2.json()  # no user enumeration
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT COUNT(*) FROM audit_logs WHERE action='auth.login_failed'").fetchone()[0] == 2
    c.close()


def test_login_rate_limited(make_client, settings) -> None:
    s = settings.model_copy(update={"login_rate_limit_per_minute": 3})
    with make_client(s=s) as client:
        codes = [client.post("/api/auth/login", json={"username": "admin", "password": "x"}).status_code
                 for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]


def test_logout_revokes_session(client) -> None:
    h = login(client, "manager")
    assert client.post("/api/auth/logout", headers=h).status_code == 200
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_expired_session_rejected(client, db_path: Path) -> None:
    h = login(client, "manager")
    c = sqlite3.connect(db_path)
    c.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00.000000Z'")
    c.commit()
    c.close()
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_deactivated_user_session_rejected(client, db_path: Path) -> None:
    h = login(client, "manager")
    c = sqlite3.connect(db_path)
    c.execute("UPDATE users SET is_active=0 WHERE username='manager'")
    c.commit()
    c.close()
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_session_tokens_stored_hashed(client, db_path: Path) -> None:
    token = login(client, "viewer")["Authorization"][7:]
    c = sqlite3.connect(db_path)
    stored = [r[0] for r in c.execute("SELECT token_hash FROM sessions")]
    pw = [r[0] for r in c.execute("SELECT password_hash FROM users")]
    c.close()
    assert token not in stored and all(len(s) == 64 for s in stored)
    assert not any(p in pw for p in PASSWORDS.values()) and all(p.startswith("pbkdf2_sha256$") for p in pw)


def test_unauthenticated_requests_rejected(client) -> None:
    for path in ("/api/dashboard", "/api/records/customers", "/api/approvals", "/api/audit", "/api/conversations"):
        r = client.get(path)
        assert r.status_code == 401 and r.json()["error"]["code"] == "authentication_failed"


def test_rbac_on_endpoints(client) -> None:
    hv = login(client, "viewer")
    assert client.get("/api/dashboard", headers=hv).status_code == 200
    assert client.get("/api/audit", headers=hv).status_code == 403
    assert client.get("/api/audit/verify", headers=hv).status_code == 403
    hm = login(client, "manager")
    assert client.get("/api/audit", headers=hm).status_code == 200
    v = client.get("/api/audit/verify", headers=hm).json()
    assert v["valid"] is True and v["entries_checked"] >= 1


def test_records_explorer(client) -> None:
    h = login(client, "viewer")
    r = client.get("/api/records/invoices", params={"sort_by": "outstanding", "sort_dir": "desc", "limit": 5,
                                                    "filters": json.dumps([{"field": "status", "op": "in",
                                                                            "value": ["open", "partially_paid"]}])},
                   headers=h).json()
    assert r["returned"] == 5 and all(x["status"] in ("open", "partially_paid") for x in r["records"])
    assert client.get("/api/records/users", headers=h).status_code == 400
    assert client.get("/api/records/customers", params={"filters": "not json"}, headers=h).status_code == 400
    assert client.get("/api/records/customers/99999", headers=h).status_code == 404
    hist = client.get("/api/customers/1/history", headers=h).json()
    assert hist["customer"]["id"] == 1 and "recent_invoices" in hist


def test_dashboard_reports_and_tools(client) -> None:
    h = login(client, "viewer")
    d = client.get("/api/dashboard", headers=h).json()
    assert {"revenue_mtd", "accounts_receivable", "low_stock_count", "pending_approvals"} <= set(d["kpis"])
    rep = client.get("/api/reports/executive_summary", headers=h).json()
    assert rep["title"] == "Executive Summary"
    tools = client.get("/api/mcp/tools", headers=h).json()["tools"]
    avail = {t["name"]: t["available_to_you"] for t in tools}
    assert avail["get_customer_balances"] and not avail["propose_price_adjustment"]
    health = client.get("/api/health").json()
    assert health == {"status": "ok", "mcp": {"connected": True}}  # public health discloses nothing else
    details = client.get("/api/health/details", headers=h).json()
    assert details["mcp"]["tool_count"] == 22 and details["mcp"]["healthy_connections"] == 1
    assert client.get("/api/health/details").status_code == 401


def test_validation_and_error_envelope(client) -> None:
    h = login(client, "manager")
    r = client.post("/api/chat", json={"message": "x" * 5000}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"
    r = client.post("/api/approvals/abc/decision", json={"decision": "approve", "payload_hash": "short"}, headers=h)
    assert r.status_code == 422
    r = client.post("/api/approvals/abc/decision", json={"decision": "approve", "payload_hash": "a" * 64}, headers=h)
    assert r.status_code == 404


def test_security_headers(client) -> None:
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-request-id"]


def test_chat_rate_limit(make_client, settings) -> None:
    s = settings.model_copy(update={"chat_rate_limit_per_minute": 2})
    with make_client(s=s) as client:
        h = login(client, "manager")
        codes = [client.post("/api/chat", json={"message": "hello"}, headers=h).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
