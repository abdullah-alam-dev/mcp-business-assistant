"""Regression tests for audit findings F-H2, F-L1, F-L15, F-M2, F-M7, F-M8, F-M11 (API level)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.governance import approvals
from tests.conftest import PASSWORDS, business_fingerprint, chat, login, make_settings, propose


def test_cookie_session_requires_csrf_for_mutations(client) -> None:
    r = client.post("/api/auth/login", json={"username": "manager", "password": PASSWORDS["manager"]})
    assert r.status_code == 200 and "token" not in r.json()  # session token never exposed to JavaScript
    set_cookie = " ".join(r.headers.get_list("set-cookie")).lower()
    assert "ba_session=" in set_cookie and "httponly" in set_cookie and "samesite=strict" in set_cookie
    csrf = r.json()["csrf_token"]
    assert client.get("/api/auth/me").status_code == 200  # cookie auth works for reads
    assert client.post("/api/auth/logout").status_code == 403  # state change without CSRF header
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": "forged"}).status_code == 403
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_csrf_enforced_on_chat_and_decisions(client, db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
                changes={"phone": "+1-555-0104"}, reason="x")
    client.post("/api/auth/login", json={"username": "manager", "password": PASSWORDS["manager"]})
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 403
    body = {"decision": "approve", "payload_hash": a["payload_hash"]}
    assert client.post(f"/api/approvals/{a['approval_id']}/decision", json=body).status_code == 403


def test_account_lockout_after_repeated_failures(make_client, settings) -> None:
    # production mode: demo accounts are only exempt from lockout while DEMO_MODE is on
    s = settings.model_copy(update={"account_lockout_threshold": 3, "account_lockout_minutes": 15, "demo_mode": False})
    with make_client(s=s) as client:
        codes = [client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code
                 for _ in range(3)]
        locked = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORDS["admin"]})
        ghost = [client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code
                 for _ in range(4)]
    assert codes == [401, 401, 401]
    assert locked.status_code == 429  # correct password refused while locked
    assert ghost == [401, 401, 401, 429]  # unknown accounts behave identically (no enumeration)



def test_public_demo_accounts_cannot_be_locked_out_by_others(make_client, settings, db_path) -> None:
    """Live QA: 5 bad passwords locked the public 'viewer' demo account for every visitor (429 even with
    the correct password). In DEMO_MODE seeded demo accounts are exempt; failures are still audited."""
    s = settings.model_copy(update={"account_lockout_threshold": 3})
    with make_client(s=s) as client:
        codes = [client.post("/api/auth/login", json={"username": "viewer", "password": "wrong"}).status_code
                 for _ in range(6)]
        ok = client.post("/api/auth/login", json={"username": "viewer", "password": PASSWORDS["viewer"]})
        ghost = [client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code
                 for _ in range(4)]
    assert codes == [401] * 6 and ok.status_code == 200
    assert ghost == [401, 401, 401, 429]  # unknown names still lock (no enumeration via different behaviour)
    with sqlite3.connect(db_path) as c:
        failed = c.execute("SELECT COUNT(*) FROM audit_logs WHERE action = 'auth.login_failed'").fetchone()[0]
    assert failed >= 6

def test_successful_login_resets_failure_counter(make_client, settings) -> None:
    s = settings.model_copy(update={"account_lockout_threshold": 3, "demo_mode": False})
    with make_client(s=s) as client:
        for _ in range(2):
            client.post("/api/auth/login", json={"username": "ops", "password": "wrong"})
        assert client.post("/api/auth/login", json={"username": "ops", "password": PASSWORDS["ops"]}).status_code == 200
        codes = [client.post("/api/auth/login", json={"username": "ops", "password": "wrong"}).status_code
                 for _ in range(2)]
    assert codes == [401, 401]  # counter was reset; not locked after 2 more failures


def test_password_spraying_is_rate_limited_per_ip(make_client, settings) -> None:
    s = settings.model_copy(update={"login_ip_rate_limit_per_minute": 10})
    with make_client(s=s) as client:
        codes = [client.post("/api/auth/login", json={"username": f"user{i}", "password": "Winter2026!"}).status_code
                 for i in range(25)]
    assert codes[:10] == [401] * 10 and set(codes[10:]) == {429}


def test_idle_session_expires(client, db_path: Path) -> None:
    h = login(client, "viewer")
    c = sqlite3.connect(db_path)
    c.execute("UPDATE sessions SET last_seen_at='2000-01-01T00:00:00.000000Z'")
    c.commit()
    c.close()
    r = client.get("/api/auth/me", headers=h)
    assert r.status_code == 401 and "inactivity" in r.json()["error"]["message"]


def test_concurrent_sessions_are_capped(make_client, settings) -> None:
    s = settings.model_copy(update={"max_sessions_per_user": 2})
    with make_client(s=s) as client:
        tokens = [login(client, "viewer") for _ in range(3)]
        codes = [client.get("/api/auth/me", headers=t).status_code for t in tokens]
    assert codes == [401, 200, 200]  # oldest session revoked


def test_security_headers_include_csp(client) -> None:
    r = client.get("/api/health")
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "script-src 'self'" in csp
    assert r.headers["cross-origin-opener-policy"] == "same-origin"


def test_public_config_and_demo_mode_flag(make_client, settings) -> None:
    with make_client() as client:
        cfg = client.get("/api/config/public").json()
        assert cfg["demo_mode"] is True and {a["username"] for a in cfg["demo_accounts"]} == {"admin", "manager", "ops", "viewer"}
    with make_client(s=settings.model_copy(update={"demo_mode": False})) as client:
        assert client.get("/api/config/public").json() == {"demo_mode": False}


def test_non_demo_install_requires_bootstrap_admin(tmp_path: Path) -> None:
    from app.db.seed import init_database
    p = tmp_path / "prod.db"
    with pytest.raises(RuntimeError, match="BOOTSTRAP_ADMIN_PASSWORD"):
        init_database(p, settings=make_settings(p, demo_mode=False))
    p2 = tmp_path / "prod2.db"
    init_database(p2, settings=make_settings(p2, demo_mode=False, bootstrap_admin_password="Very-Strong-Passw0rd!",
                                             seed_sample_data=False))
    c = sqlite3.connect(p2)
    names = [r[0] for r in c.execute("SELECT username FROM users")]
    customers = c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    c.close()
    assert names == ["admin"] and customers == 0  # no demo accounts, no sample data


def test_viewer_pending_count_is_scoped(client, db_path: Path, users) -> None:
    """F-L1 regression: dashboard counts only approvals the viewer may see."""
    propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
            changes={"phone": "+1-555-0103"}, reason="x")
    assert client.get("/api/dashboard", headers=login(client, "viewer")).json()["kpis"]["pending_approvals"] == 0
    assert client.get("/api/dashboard", headers=login(client, "manager")).json()["kpis"]["pending_approvals"] == 1


def test_dashboard_period_filters(client) -> None:
    h = login(client, "viewer")
    d = client.get("/api/dashboard", params={"period": "last_quarter", "compare_to": "same_period_last_year",
                                             "trend_months": 6}, headers=h).json()
    assert d["period_preset"] == "last_quarter" and len(d["monthly"]) == 6
    assert d["comparison_period"]["start_date"][:4] == str(int(d["period"]["start_date"][:4]) - 1)
    assert client.get("/api/dashboard", params={"period": "bogus"}, headers=h).status_code == 422


def test_simulation_endpoints_are_read_only(client, db_path: Path) -> None:
    h = login(client, "viewer")
    fp = business_fingerprint(db_path)
    r = client.post("/api/simulations/price", json={"percent": 10, "category": "Furniture", "price_elasticity": -1},
                    headers=h).json()
    assert r["writes_performed"] is False and r["assumptions"]["volume_change_pct"] == -10.0
    r = client.post("/api/simulations/restock", json={}, headers=h).json()
    assert r["writes_performed"] is False and r["total_cost"] > 0
    assert business_fingerprint(db_path) == fp


def test_conversation_delete_keeps_operation_history(client, db_path: Path) -> None:
    """F-H2 regression via the API: history survives deletion and the deletion is audited."""
    h = login(client, "manager")
    cid = chat(client, h, "Identify products that require restocking.")[0]["conversation_id"]
    assert client.delete(f"/api/conversations/{cid}", headers=h).status_code == 200
    assert client.get(f"/api/conversations/{cid}", headers=h).status_code == 404
    execs = client.get("/api/tool-executions", params={"conversation_id": cid}, headers=h).json()["executions"]
    assert len(execs) == 1
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT COUNT(*) FROM audit_logs WHERE action='conversation.deleted'").fetchone()[0] == 1
    c.close()


def test_audit_verify_endpoint_uses_keys_and_anchors(client) -> None:
    v = client.get("/api/audit/verify", headers=login(client, "manager")).json()
    assert v["valid"] and v["anchors_checked"] >= 1 and v["anchor_mismatches"] == 0


def test_record_detail_and_history_endpoints(client) -> None:
    h = login(client, "viewer")
    assert client.get("/api/records/products/1", headers=h).json()["id"] == 1
    assert client.get("/api/suppliers/1/history", headers=h).json()["supplier"]["id"] == 1
    assert "entities" in client.get("/api/records", headers=h).json()
    tools = client.get("/api/mcp/tools", headers=h).json()["tools"]
    assert all(t["output_schema"] for t in tools)
