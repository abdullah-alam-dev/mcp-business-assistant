"""Agent-level regressions: proposal quota (F-M9), API sealing, workflows, cancellation (F-L5),
strict turn deadline (F-M13), evidence verification wiring (F-H4)."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

from app.agent.orchestrator import Orchestrator
from app.llm.base import ChatSession, LLMProvider, ProviderInfo, TextDelta, ToolCalls
from app.llm.deterministic import ScriptedProvider
from app.mcp_client.client import BusinessMCPClient
from app.mcp_server.server import build_server
from tests.conftest import KEYS, business_fingerprint, chat, login, principal


def results(events: list[dict]) -> list[dict]:
    return [e for e in events if e["type"] == "tool_result"]


def test_proposal_quota_per_turn(make_client, db_path: Path) -> None:
    script = [[("propose_price_adjustment", {"percent": 1, "product_ids": [i + 1], "reason": "flood test"})
               for i in range(16)], "done"]
    with make_client(provider=ScriptedProvider(script)) as client:
        events = chat(client, login(client, "manager"), "flood")
    created = [e for e in events if e["type"] == "approval_created"]
    assert len(created) == 3  # F-M9: was 16 before remediation
    rejected = [r for r in results(events) if r["status"] == "rejected"]
    assert len(rejected) == 13 and "At most 3" in rejected[0]["error"]



def test_rejected_proposals_do_not_use_up_the_quota(make_client, db_path: Path) -> None:
    """Live Gemini regression: three invalid propose_* attempts (wrong field names) blocked the corrected
    fourth one with 'At most 3 change proposals', although no proposal had been created."""
    bad = [[("propose_price_adjustment", {"percent": 1, "product_ids": [987654], "reason": f"typo {i}"})]
           for i in range(3)]
    good = [("propose_price_adjustment", {"percent": 1, "product_ids": [1], "reason": "corrected"})]
    with make_client(provider=ScriptedProvider([*bad, good, "done"])) as client:
        events = chat(client, login(client, "manager"), "raise the price of product 1 by 1%")
    res = results(events)
    assert [r["status"] for r in res[:3]] == ["error"] * 3
    assert res[3]["status"] == "success"
    assert len([e for e in events if e["type"] == "approval_created"]) == 1

def test_ai_proposals_are_sealed_by_api(make_client, db_path: Path) -> None:
    script = [[("propose_price_adjustment", {"percent": 2, "category": "Software", "reason": "list price"})], "ok"]
    with make_client(provider=ScriptedProvider(script)) as client:
        h = login(client, "manager")
        events = chat(client, h, "raise software prices")
        appr = next(e for e in events if e["type"] == "approval_created")["approval"]
        view = client.get(f"/api/approvals/{appr['approval_id']}", headers=h).json()
    assert view["sealed"] and view["live_check"]["integrity_ok"] and view["requires_second_approver"]


def test_workflow_via_agent_and_second_approver(make_client, db_path: Path) -> None:
    fp = business_fingerprint(db_path)
    steps = [
        {"op": "create", "entity": "products", "ref": "p1", "values": [
            {"field": "sku", "value": "FUR-9001"}, {"field": "name", "value": "Phone Booth"},
            {"field": "category", "value": "Furniture"}, {"field": "unit_price", "value": 4900},
            {"field": "unit_cost", "value": 3100}, {"field": "supplier_id", "value": 3}]},
        {"op": "update", "entity": "inventory", "record_ref": "p1", "values": [{"field": "quantity_on_hand", "value": 12}]},
        {"op": "create", "entity": "expenses", "values": [
            {"field": "expense_date", "value": date.today().isoformat()}, {"field": "category", "value": "Logistics"},
            {"field": "description", "value": "Inbound freight"}, {"field": "amount", "value": 650}]},
    ]
    script = [[("propose_workflow", {"title": "Launch phone booth", "steps": steps, "reason": "new product"})], "done"]
    with make_client(provider=ScriptedProvider(script)) as client:
        hm = login(client, "manager")
        appr = next(e for e in chat(client, hm, "launch") if e["type"] == "approval_created")["approval"]
        assert business_fingerprint(db_path) == fp
        body = {"decision": "approve", "payload_hash": appr["payload_hash"]}
        assert client.post(f"/api/approvals/{appr['approval_id']}/decision", json=body, headers=hm).status_code == 403
        r = client.post(f"/api/approvals/{appr['approval_id']}/decision", json=body, headers=login(client, "ops"))
    assert r.status_code == 200 and len(r.json()["result"]["records"]) == 3
    c = sqlite3.connect(db_path)
    pid = c.execute("SELECT id FROM products WHERE sku='FUR-9001'").fetchone()[0]
    assert c.execute("SELECT quantity_on_hand FROM inventory WHERE product_id=?", (pid,)).fetchone()[0] == 12
    c.close()


class SlowProvider(LLMProvider):
    """Streams one chunk then stalls - models a provider that hangs mid-answer."""

    def __init__(self, stall: float):
        self.stall = stall
        self.info = ProviderInfo(name="slow", model="slow", simulated=True, label="slow")

    def start_session(self, *a: Any) -> ChatSession:
        stall = self.stall

        class S(ChatSession):
            async def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | ToolCalls]:
                yield TextDelta("Partial analysis so far")
                await asyncio.sleep(stall)
                yield TextDelta(" ...never reached")

            def add_tool_results(self, results: Any) -> None: ...
        return S()


async def _orchestrator(db_path: Path, provider: LLMProvider, settings) -> tuple[Orchestrator, BusinessMCPClient]:
    client = BusinessMCPClient(identity_key=KEYS.identity_key,
                               inprocess_server=build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp))
    await client.__aenter__()
    return Orchestrator(provider, client, db_path, settings), client


async def test_turn_deadline_is_strict(db_path: Path, settings) -> None:
    s = settings.model_copy(update={"agent_turn_deadline_seconds": 2.0})
    orch, client = await _orchestrator(db_path, SlowProvider(30), s)
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        who = principal(conn, "manager")
        conn.close()
        t0 = time.monotonic()
        events = [e async for e in orch.run(who, None, "hello")]
        elapsed = time.monotonic() - t0
    finally:
        await client.__aexit__(None, None, None)
    assert elapsed < 4, elapsed  # bounded even though the provider would stall for 30 s
    assert any(e["type"] == "error" and "deadline" in e["message"] for e in events)
    assert events[-1]["type"] == "done" and events[-1]["stop_reason"] == "deadline"


async def test_cancelled_turn_is_persisted(db_path: Path, settings) -> None:
    """F-L5: when the client disconnects, the partial answer is still saved."""
    orch, client = await _orchestrator(db_path, SlowProvider(30), settings)
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        who = principal(conn, "manager")
        conn.close()
        agen = orch.run(who, None, "long question")
        seen = []
        async for ev in agen:
            seen.append(ev)
            if ev["type"] == "text":
                break
        await agen.aclose()  # what Starlette does when the browser aborts the stream
    finally:
        await client.__aexit__(None, None, None)
    cid = seen[0]["conversation_id"]
    c = sqlite3.connect(db_path)
    rows = c.execute("SELECT role, content, metadata_json FROM messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()
    c.close()
    assert [r[0] for r in rows] == ["user", "assistant"]
    assert "Partial analysis so far" in rows[1][1] and "cancelled" in rows[1][1]
    assert '"stop_reason": "cancelled"' in rows[1][2]


def test_unsupported_figures_are_flagged_in_metadata(make_client) -> None:
    script = [[("get_customer_balances", {"top_n": 3})], "Total receivables are $1,234,567.89 [T1]."]
    with make_client(provider=ScriptedProvider(script)) as client:
        h = login(client, "manager")
        events = chat(client, h, "balances?")
        conv = client.get(f"/api/conversations/{events[0]['conversation_id']}", headers=h).json()
    g = events[-1]["grounding"]
    assert g["unsupported"] == 1 and g["unmatched"] == ["$1,234,567.89"]
    assert conv["messages"][1]["metadata"]["grounding"]["issues"][0]["status"] == "unsupported"


def test_system_prompt_keeps_its_rules_confidential() -> None:
    """Live QA: refusals quoted the prompt ('Rule 4 explicitly states ...') and listed raw permission ids."""
    from app.agent.prompts import build_system_prompt
    from app.security.rbac import Principal

    prompt = build_system_prompt(Principal(4, "viewer", "Riley Chen", "viewer"))
    assert "Riley Chen" in prompt and "{" not in prompt  # formats cleanly
    assert 'no "rule 4"' in prompt and "never list raw permission identifiers" in prompt
    assert "plain business language" in prompt
    # unnumbered, so there is no "rule N" (or a stray "[10]") for the model to point at
    assert not re.search(r"(?m)^\d+\. ", prompt)
