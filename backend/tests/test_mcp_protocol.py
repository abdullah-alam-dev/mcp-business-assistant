"""Genuine MCP protocol integration: discovery, identity enforcement, RBAC, validation,
typed outputs, supervised recovery."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp import Client

from app.config import BACKEND_DIR
from app.mcp_client.client import BusinessMCPClient
from app.mcp_server.server import build_server
from app.security.tokens import IDENTITY_META_KEY, issue_identity_assertion
from tests.conftest import KEYS, business_fingerprint

EXPECTED_TOOLS = {
    "describe_business_schema", "search_records", "get_record", "aggregate_records", "get_financial_summary",
    "get_monthly_trend", "analyze_profit_change", "get_overdue_invoices", "get_customer_balances",
    "get_low_stock_products", "get_customer_history", "get_supplier_history", "detect_anomalies",
    "generate_business_report", "simulate_price_change", "simulate_restock", "propose_record_update",
    "propose_record_creation", "propose_record_deletion", "propose_price_adjustment", "propose_workflow",
    "get_approval_status",
}
IK = KEYS.identity_key


def ident(user_id: int, tool: str, args: dict, ttl: int = 30, key: str = IK) -> dict:
    return {IDENTITY_META_KEY: issue_identity_assertion(key, user_id, None, ttl, tool=tool, arguments=args)}


async def call(c: Client, tool: str, args: dict, user_id: int = 2, **kw):
    return await c.call_tool(tool, args, meta=ident(user_id, tool, args, **kw))


@pytest.fixture
def server(db_path: Path):
    return build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp)


async def test_tool_discovery_and_strict_output_schemas(server) -> None:
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == EXPECTED_TOOLS
    for t in tools.values():
        assert t.description and t.input_schema["type"] == "object"
        assert t.meta and t.meta["biz.assistant/required_permission"]
        schema = json.dumps(t.output_schema)
        # F-L6: the data payload is a concrete, closed schema - not an open dict
        assert '"additionalProperties": false' in schema, t.name
    assert tools["search_records"].annotations.read_only_hint is True
    assert tools["propose_record_update"].annotations.read_only_hint is False
    assert "users" not in json.dumps(tools["search_records"].input_schema["properties"]["entity"])


async def test_no_tool_can_approve_execute_or_run_sql(server) -> None:
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    forbidden = ("approve", "execute", "sql", "query_db", "raw", "admin", "delete_", "update_", "create_", "seal")
    assert not [n for n in names if any(f in n for f in forbidden) and not n.startswith("propose_")]


async def test_resources_and_prompts(server) -> None:
    async with Client(server) as c:
        res = await c.list_resources()
        assert {str(r.uri) for r in res.resources} == {"business://schema", "business://definitions"}
        content = await c.read_resource("business://definitions")
        assert "revenue" in content.contents[0].text
        prompts = await c.list_prompts()
        assert prompts.prompts[0].name == "monthly_business_review"


VALID_CALLS = {
    "describe_business_schema": {}, "search_records": {"entity": "invoices", "limit": 3},
    "get_record": {"entity": "customers", "record_id": 1},
    "aggregate_records": {"entity": "expenses", "metric": "sum", "field": "amount", "group_by": "category"},
    "get_financial_summary": {"period": "last_month"}, "get_monthly_trend": {"months": 3},
    "analyze_profit_change": {}, "get_overdue_invoices": {"min_days_overdue": 30},
    "get_customer_balances": {"top_n": 3, "as_of": "2026-06-30"}, "get_low_stock_products": {},
    "get_customer_history": {"customer_id": 1}, "get_supplier_history": {"supplier_id": 1},
    "detect_anomalies": {"lookback_days": 90}, "generate_business_report": {"report_type": "executive_summary"},
    "simulate_price_change": {"percent": 5, "category": "Furniture"}, "simulate_restock": {},
    "propose_record_update": {"entity": "customers", "record_id": 1,
                              "changes": [{"field": "phone", "value": "+1-555-0199"}], "reason": "updated phone"},
    "propose_record_creation": {"entity": "suppliers", "values": [{"field": "name", "value": "New Co"}],
                                "reason": "onboard supplier"},
    "propose_record_deletion": {"entity": "expenses", "record_id": 1, "reason": "duplicate"},
    "propose_price_adjustment": {"percent": 3, "category": "Software", "reason": "list price update"},
    "propose_workflow": {"title": "Onboard", "reason": "new vendor", "steps": [
        {"op": "create", "entity": "suppliers", "ref": "s1", "values": [{"field": "name", "value": "WF Co"}]},
        {"op": "update", "entity": "customers", "record_id": 3, "values": [{"field": "city", "value": "Oslo"}]}]},
}


async def test_every_tool_returns_schema_valid_output(server) -> None:
    async with Client(server) as c:
        for tool, args in VALID_CALLS.items():
            r = await call(c, tool, args, user_id=1)
            assert not r.is_error, (tool, r.content[0].text)
            assert r.structured_content["tool"] == tool
        ap = (await call(c, "propose_record_update", {"entity": "customers", "record_id": 2, "changes": [
            {"field": "phone", "value": "+1-555-0198"}], "reason": "phone"}, user_id=1)).structured_content["data"]
        st = await call(c, "get_approval_status", {"approval_id": ap["approval_id"]}, user_id=1)
        assert not st.is_error and st.structured_content["data"]["status"] == "pending"
    assert set(VALID_CALLS) | {"get_approval_status"} == EXPECTED_TOOLS


async def test_authenticated_call_returns_structured_output(server) -> None:
    async with Client(server) as c:
        r = await call(c, "get_customer_balances", {"top_n": 3})
    assert not r.is_error
    assert len(r.structured_content["data"]["customers"]) == 3
    assert "untrusted" in r.structured_content["data_notice"]


@pytest.mark.parametrize("meta", [
    None,
    {IDENTITY_META_KEY: "garbage"},
    {IDENTITY_META_KEY: issue_identity_assertion("wrong-key", 1, None, 30, tool="get_customer_balances",
                                                 arguments={"top_n": 3})},
    {IDENTITY_META_KEY: issue_identity_assertion(IK, 1, None, -5, tool="get_customer_balances",
                                                 arguments={"top_n": 3})},  # expired
    {IDENTITY_META_KEY: issue_identity_assertion(KEYS.app_secret_key.get_secret_value(), 1, None, 30,
                                                 tool="get_customer_balances", arguments={"top_n": 3})},  # master key
    {"some.other/key": issue_identity_assertion(IK, 1, None, 30, tool="get_customer_balances", arguments={"top_n": 3})},
])
async def test_calls_without_valid_identity_are_denied(server, db_path: Path, meta) -> None:
    async with Client(server) as c:
        r = await c.call_tool("get_customer_balances", {"top_n": 3}, meta=meta)
    assert r.is_error and "Access denied" in r.content[0].text
    c2 = sqlite3.connect(db_path)
    assert c2.execute("SELECT COUNT(*) FROM audit_logs WHERE action='mcp.call_denied'").fetchone()[0] >= 1
    c2.close()


async def test_identity_assertion_is_single_use(server) -> None:
    """F-M6 regression: the same assertion cannot be replayed, not even for the identical call."""
    args = {"top_n": 2}
    meta = ident(1, "get_customer_balances", args)
    async with Client(server) as c:
        first = await c.call_tool("get_customer_balances", args, meta=meta)
        second = await c.call_tool("get_customer_balances", args, meta=meta)
    assert not first.is_error
    assert second.is_error and "replay" in second.content[0].text


@pytest.mark.parametrize("tool,args", [
    ("propose_record_deletion", {"entity": "expenses", "record_id": 3, "reason": "replayed"}),  # different tool
    ("get_customer_balances", {"top_n": 99}),                                                     # different args
])
async def test_identity_assertion_bound_to_tool_and_arguments(server, db_path: Path, tool: str, args: dict) -> None:
    meta = ident(1, "get_customer_balances", {"top_n": 2})  # issued for a different call
    fp = business_fingerprint(db_path)
    async with Client(server) as c:
        r = await c.call_tool(tool, args, meta=meta)
    assert r.is_error and "Access denied" in r.content[0].text
    assert business_fingerprint(db_path) == fp


async def test_tampered_identity_claims_rejected(server) -> None:
    token = issue_identity_assertion(IK, 4, None, 30, tool="get_customer_balances", arguments={})
    body, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    claims["uid"] = 1  # escalate to admin
    forged_body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    async with Client(server) as c:
        r = await c.call_tool("get_customer_balances", {}, meta={IDENTITY_META_KEY: f"{forged_body}.{sig}"})
    assert r.is_error and "signature" in r.content[0].text


async def test_wrong_audience_rejected(server) -> None:
    claims = {"uid": 1, "cid": None, "iat": int(time.time()), "exp": int(time.time()) + 30, "aud": "other",
              "jti": "a" * 32, "tool": "get_customer_balances",
              "args": hashlib.sha256(b"{}").hexdigest()}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    from app.security import ed25519
    sig = base64.urlsafe_b64encode(ed25519.sign(IK, body.encode())).rstrip(b"=").decode()
    async with Client(server) as c:
        r = await c.call_tool("get_customer_balances", {}, meta={IDENTITY_META_KEY: f"{body}.{sig}"})
    assert r.is_error and "audience" in r.content[0].text


async def test_deactivated_user_is_denied(server, db_path: Path) -> None:
    c2 = sqlite3.connect(db_path)
    c2.execute("UPDATE users SET is_active=0 WHERE username='manager'")
    c2.commit()
    c2.close()
    async with Client(server) as c:
        r = await call(c, "get_customer_balances", {})
    assert r.is_error and "not active" in r.content[0].text


async def test_rbac_enforced_server_side(server, db_path: Path) -> None:
    fp = business_fingerprint(db_path)
    async with Client(server) as c:
        r = await call(c, "propose_price_adjustment", {"percent": 5, "category": "Furniture", "reason": "test reason"},
                       user_id=4)
        assert r.is_error and "lacks permission" in r.content[0].text
        r = await call(c, "propose_record_deletion", {"entity": "expenses", "record_id": 1, "reason": "cleanup test"})
        assert r.is_error and "may not propose 'delete'" in r.content[0].text
        r = await call(c, "propose_record_deletion", {"entity": "expenses", "record_id": 1, "reason": "cleanup test"},
                       user_id=1)
        assert not r.is_error and r.structured_content["data"]["status"] == "pending"
    assert business_fingerprint(db_path) == fp
    c2 = sqlite3.connect(db_path)
    statuses = dict(c2.execute("SELECT status, COUNT(*) FROM tool_executions GROUP BY status").fetchall())
    signature = c2.execute("SELECT signature FROM approval_requests").fetchone()[0]
    c2.close()
    assert statuses.get("denied", 0) == 2 and statuses.get("success", 0) == 1
    assert signature == ""  # the MCP server can only create UNSEALED requests


async def test_idempotency_key_prevents_duplicate_proposals(server, db_path: Path) -> None:
    args = {"percent": 2, "category": "Printing", "reason": "retry test"}
    async with Client(server) as c:
        ids = []
        for _ in range(2):
            meta = {**ident(2, "propose_price_adjustment", args), "biz.assistant/idempotency_key": "turn-1:0"}
            r = await c.call_tool("propose_price_adjustment", args, meta=meta)
            ids.append(r.structured_content["data"]["approval_id"])
    assert ids[0] == ids[1]
    c2 = sqlite3.connect(db_path)
    assert c2.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0] == 1
    c2.close()


@pytest.mark.parametrize("tool,args,fragment", [
    ("search_records", {"entity": "users"}, "validation"),
    ("search_records", {"entity": "customers", "limit": 100000}, "less than or equal"),
    ("search_records", {"entity": "customers", "sort_by": "name; DROP TABLE customers"}, "Unknown field"),
    ("get_record", {"entity": "customers", "record_id": "abc"}, "validation"),
    ("get_record", {"entity": "customers"}, "validation"),
    ("propose_price_adjustment", {"percent": 5000, "category": "Furniture", "reason": "x" * 10}, "less than or equal"),
    ("propose_record_update", {"entity": "products", "record_id": 1, "changes": [{"field": "unit_price", "value": -5}],
                               "reason": "negative price"}, "must be >="),
    ("propose_record_update", {"entity": "products", "record_id": 1, "changes": [{"field": "version", "value": 99}],
                               "reason": "bump version"}, "read-only"),
    ("propose_record_update", {"entity": "orders", "record_id": 1, "changes": [{"field": "total", "value": 1}],
                               "reason": "alter order"}, "validation"),
    ("get_monthly_trend", {"months": -1}, "greater than or equal"),
    ("simulate_restock", {"quantities": [{"field": "abc", "value": 5}]}, "whole numbers"),
    ("propose_workflow", {"title": "x", "reason": "xyz", "steps": [{"op": "create", "entity": "suppliers", "values": [
        {"field": "name", "value": "a"}]}]}, "validation"),
])
async def test_malformed_arguments_rejected(server, db_path: Path, tool: str, args: dict, fragment: str) -> None:
    fp = business_fingerprint(db_path)
    async with Client(server) as c:
        r = await call(c, tool, args, user_id=1)
    assert r.is_error, r
    assert fragment.lower() in r.content[0].text.lower()
    assert business_fingerprint(db_path) == fp


def _kill_mcp_children(db_path: Path) -> list[str]:
    """Hard-kill the MCP server subprocesses (tests run serially, so these are ours)."""
    if sys.platform == "win32":
        cmd = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*-m app.mcp_server*' } | "
               "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }")
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                              timeout=60).stdout.split()
    # Pattern must not start with "-" (pkill would parse it as an option); [.] avoids matching pkill itself.
    subprocess.run(["pkill", "-9", "-f", "app[.]mcp_server"], capture_output=True)
    return ["killed"]


async def _wait_healthy(client: BusinessMCPClient, n: int, timeout: float = 40) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (await client.health())["healthy_connections"] >= n:
            return
        await asyncio.sleep(0.5)
    raise AssertionError(f"pool did not reach {n} healthy sessions: {await client.health()}")


async def test_stdio_pool_recovers_after_subprocess_crash(db_path: Path) -> None:
    """F-H1 regression: kill every MCP subprocess -> health turns false -> supervisor respawns
    -> calls succeed again without restarting the API."""
    client = BusinessMCPClient(identity_key=IK, db_path=db_path, audit_key_mcp=KEYS.audit_key_mcp, pool_size=2,
                               tool_timeout_seconds=30, health_interval_seconds=1.0, recovery_timeout_seconds=40)
    async with client:
        assert {t.name for t in await client.list_tools()} == EXPECTED_TOOLS
        ok = await client.call_tool("get_low_stock_products", {}, principal_user_id=2, conversation_id=None)
        assert ok.ok and ok.data["product_count"] >= 1
        await _wait_healthy(client, 2)  # startup returns once ONE session is ready; wait for the full pool
        killed = await asyncio.to_thread(_kill_mcp_children, db_path)
        assert killed
        h = await client.health()  # active probe right after the crash
        assert h["healthy_connections"] < 2, h  # truthful: the dead sessions are detected
        await _wait_healthy(client, 2)
        h = await client.health()
        assert h["connected"] and h["healthy_connections"] == 2
        assert all(c["restarts"] >= 1 for c in h["connections"])
        again = await client.call_tool("get_low_stock_products", {}, principal_user_id=2, conversation_id=None)
        assert again.ok


async def test_stdio_call_retried_without_duplicate_mutation(db_path: Path) -> None:
    """A proposal whose transport dies mid-flight is retried with the same idempotency key."""
    client = BusinessMCPClient(identity_key=IK, db_path=db_path, audit_key_mcp=KEYS.audit_key_mcp, pool_size=2,
                               health_interval_seconds=30, recovery_timeout_seconds=40)
    args = {"percent": 4, "category": "Networking", "reason": "retry safety"}
    async with client:
        await client.list_tools()
        await _wait_healthy(client, 2)
        first = await client.call_tool("propose_price_adjustment", args, principal_user_id=2, conversation_id=None,
                                       idempotency_key="conv:turn:1:0")
        await asyncio.to_thread(_kill_mcp_children, db_path)
        second = await client.call_tool("propose_price_adjustment", args, principal_user_id=2, conversation_id=None,
                                        idempotency_key="conv:turn:1:0")
    assert first.ok and second.ok
    assert first.data["approval_id"] == second.data["approval_id"] and second.data.get("idempotent_replay")
    c2 = sqlite3.connect(db_path)
    assert c2.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0] == 1
    c2.close()


async def test_stdio_wrong_key_rejected(db_path: Path) -> None:
    async with BusinessMCPClient(identity_key=IK, db_path=db_path, audit_key_mcp=KEYS.audit_key_mcp) as client:
        await client.list_tools()
        client._identity_key = "not-the-server-key"
        denied = await client.call_tool("get_low_stock_products", {}, principal_user_id=1, conversation_id=None)
    assert not denied.ok and "Access denied" in denied.error


def test_standalone_server_refuses_without_dedicated_env(tmp_path: Path) -> None:
    """F-L11 regression: never falls back to the application .env (which holds LLM keys)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("BIZ_MCP_")}
    r = subprocess.run([sys.executable, "-m", "app.mcp_server"], cwd=BACKEND_DIR, env=env, capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 2 and "BIZ_MCP_IDENTITY_PUBLIC_KEY" in r.stderr


async def test_client_filters_tools_by_role(db_path: Path, users) -> None:
    async with BusinessMCPClient(identity_key=IK, inprocess_server=build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp)) as client:
        viewer_tools = {t.name for t in await client.tools_for(users["viewer"])}
        manager_tools = {t.name for t in await client.tools_for(users["manager"])}
    assert not any(n.startswith("propose_") for n in viewer_tools)
    assert {"propose_price_adjustment", "propose_workflow"} <= manager_tools
