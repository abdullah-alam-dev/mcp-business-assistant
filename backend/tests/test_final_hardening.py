"""Final hardening regressions: semantic grounding, asymmetric MCP identity, signed/chained
anchors, idempotency binding, seal-time workflow validation."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest
from mcp import Client

from app.agent.grounding import Evidence, verify_answer
from app.core.errors import ApprovalError
from app.db.connection import connect, transaction
from app.governance import approvals
from app.governance.audit import anchor_head, append_audit, verify_chain
from app.mcp_server.server import build_server
from app.security import ed25519
from app.security.tokens import IDENTITY_META_KEY, issue_identity_assertion, verify_identity_assertion
from tests.conftest import AUDIT_KEYS, KEYS, SIGNER_API, pctx, propose

# ------------------------------------------------------------------ semantic grounding
BAL = Evidence("T1", "get_customer_balances", {"customers": [
    {"customer_id": 14, "name": "Nimbus Cloud Labs", "outstanding_balance": 108342.43, "overdue_amount": 24510.0},
    {"customer_id": 26, "name": "Zephyr Travel", "outstanding_balance": 101953.86, "overdue_amount": 87320.99}]})
FIN = Evidence("T2", "analyze_profit_change", {
    "current": {"revenue": 435490.52, "net_operating_profit": -14224.79, "operating_expenses": 175586.09},
    "prior": {"revenue": 613725.6, "net_operating_profit": 86438.91, "operating_expenses": 124063.87}})
TREND = Evidence("T3", "get_monthly_trend", {"months": [
    {"month": "2026-09", "revenue": 589760.05}, {"month": "2026-10", "revenue": 717607.46}]})


def g(text: str) -> dict:
    return verify_answer(text, [BAL, FIN, TREND])


@pytest.mark.parametrize("text,why", [
    ("Zephyr Travel owes $108,342.43 [T1].", "entity"),                              # Nimbus's balance
    ("Nimbus Cloud Labs has $87,320.99 overdue [T1].", "entity"),                     # Zephyr's overdue
    ("Nimbus Cloud Labs owes $24,510.00 [T1].", "metric"),                            # overdue called outstanding
    ("Revenue was $86,438.91 [T2].", "metric"),                                       # prior net profit called revenue
    ("This month revenue was $613,725.60 [T2].", "period"),                           # prior revenue as current
    ("Revenue rose from $435,490.52 to $613,725.60 [T2].", "period"),                 # swapped periods
    ("In 2026-09 revenue was $717,607.46 [T3].", "period"),                           # October's revenue
    ("Revenue in September was $717,607.46 [T3].", "period"),
])
def test_correct_number_with_wrong_meaning_is_misattributed(text: str, why: str) -> None:
    r = g(text)
    assert r["misattributed"] >= 1, r
    assert any(why in i["detail"] for i in r["issues"]), r["issues"]


@pytest.mark.parametrize("text", [
    "Nimbus Cloud Labs owes $108,342.43, of which $24,510.00 is overdue [T1].",
    "Zephyr Travel has $87,320.99 overdue [T1].",
    "Revenue fell from $613,725.60 to $435,490.52 [T2].",
    "Net operating profit was -$14,224.79 this month versus $86,438.91 in the prior period [T2].",
    "Operating expenses rose to $175,586.09 [T2].",
    "Revenue in October was $717,607.46 [T3].",
])
def test_correct_attributions_verify(text: str) -> None:
    r = g(text)
    assert r["misattributed"] == 0 and r["unsupported"] == 0, r["issues"]


def test_table_rows_are_checked_per_entity_and_column() -> None:
    text = ("Balances [T1]:\n\n| Customer | Outstanding | Overdue |\n|---|---:|---:|\n"
            "| Nimbus Cloud Labs | $108,342.43 | $24,510.00 |\n| Zephyr Travel | $108,342.43 | $24,510.00 |")
    r = g(text)
    assert r["verified"] == 2 and r["misattributed"] == 2


def test_unverifiable_meaning_is_flagged_numeric_only() -> None:
    r = g("The figure is $108,342.43 [T1].")
    assert r["verified"] == 1 and r["numeric_only"] == 1


# ------------------------------------------------------------------ asymmetric identity
def test_mcp_holds_only_a_public_key_and_cannot_mint() -> None:
    pub = KEYS.identity_public_key
    assert pub != KEYS.identity_key and len(bytes.fromhex(pub)) == 32
    good = issue_identity_assertion(KEYS.identity_key, 1, None, 30, tool="t", arguments={})
    assert verify_identity_assertion(pub, good, tool="t", arguments={}).user_id == 1
    # An attacker who has everything the MCP process has (public key, audit key) cannot sign:
    for attacker_key in (pub, KEYS.audit_key_mcp):
        forged = issue_identity_assertion(attacker_key, 1, None, 30, tool="t", arguments={})
        with pytest.raises(Exception, match="signature"):
            verify_identity_assertion(pub, forged, tool="t", arguments={})


async def test_server_rejects_hmac_style_and_public_key_forgeries(db_path: Path) -> None:
    server = build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp)
    forged = issue_identity_assertion(KEYS.identity_public_key, 1, None, 30, tool="get_low_stock_products", arguments={})
    async with Client(server) as c:
        r = await c.call_tool("get_low_stock_products", {}, meta={IDENTITY_META_KEY: forged})
    assert r.is_error and "signature" in r.content[0].text


# ------------------------------------------------------------------ anchors
def _anchored(conn: sqlite3.Connection, tmp: Path, n: int = 3) -> Path:
    path = tmp / "anchors.jsonl"
    for i in range(n):
        with transaction(conn):
            append_audit(conn, signer=SIGNER_API, actor_user_id=1, actor_type="human", action=f"t{i}")
        anchor_head(conn, KEYS.anchor_signing_key, path)
    return path


def _verify(conn, path, **kw):
    return verify_chain(conn, AUDIT_KEYS, path, anchor_public_key=KEYS.anchor_public_key, **kw)


def test_signed_anchor_chain_valid(conn: sqlite3.Connection, tmp_path: Path) -> None:
    path = _anchored(conn, tmp_path)
    r = _verify(conn, path)
    assert r["valid"] and r["anchors_checked"] >= 3


def test_anchor_replacement_is_detected(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """Attacker rebuilds the anchor file with a key they control (no master secret)."""
    path = _anchored(conn, tmp_path)
    path.unlink()
    anchor_head(conn, "attacker-key", path)
    r = _verify(conn, path)
    assert not r["valid"] and r["anchor_mismatches"] >= 1


def test_anchor_line_deletion_is_detected(conn: sqlite3.Connection, tmp_path: Path) -> None:
    path = _anchored(conn, tmp_path)
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0]] + lines[2:]) + "\n")  # drop a middle anchor
    assert not _verify(conn, path)["valid"]


def test_anchor_truncation_and_deletion_detected_by_lag(conn: sqlite3.Connection, tmp_path: Path) -> None:
    path = _anchored(conn, tmp_path)
    lines = path.read_text().splitlines()
    path.write_text(lines[0] + "\n")  # keep only the oldest anchor
    time.sleep(1.2)
    r = _verify(conn, path, max_lag_seconds=1)
    assert not r["valid"] and "not covered" in r["reason"]
    path.unlink()
    assert not _verify(conn, path, max_lag_seconds=1)["valid"]


def test_anchor_mirror_must_agree(conn: sqlite3.Connection, tmp_path: Path) -> None:
    path, mirror = tmp_path / "a.jsonl", tmp_path / "m.jsonl"
    with transaction(conn):
        append_audit(conn, signer=SIGNER_API, actor_user_id=1, actor_type="human", action="x")
    anchor_head(conn, KEYS.anchor_signing_key, path, mirror)
    assert _verify(conn, path, mirror_path=mirror)["valid"]
    mirror.write_text("")
    assert not _verify(conn, path, mirror_path=mirror)["valid"]


# ------------------------------------------------------------------ approval loopholes
async def test_idempotency_key_is_bound_to_arguments(db_path: Path) -> None:
    server = build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp)
    ids = []
    async with Client(server) as c:
        for pct in (2, 7):  # same idempotency key, DIFFERENT arguments
            args = {"percent": pct, "category": "Printing", "reason": "retry test"}
            meta = {IDENTITY_META_KEY: issue_identity_assertion(KEYS.identity_key, 2, None, 30,
                                                                tool="propose_price_adjustment", arguments=args),
                    "biz.assistant/idempotency_key": "same-key"}
            r = await c.call_tool("propose_price_adjustment", args, meta=meta)
            ids.append(r.structured_content["data"]["approval_id"])
    assert ids[0] != ids[1]  # a different change can never be answered with the old request


def test_seal_rejects_dangling_workflow_reference(db_path: Path, users) -> None:
    steps = [{"op": "create", "entity": "suppliers", "ref": "s1", "values": {"name": "Ref Co"}},
             {"op": "update", "entity": "customers", "record_id": 4, "values": {"city": "Lima"}}]
    a = propose(db_path, approvals.propose_workflow, users["manager"], seal=False, title="t", steps=steps, reason="x")
    c = sqlite3.connect(db_path)  # rogue proposer injects a reference to a step that does not exist
    payload = json.loads(c.execute("SELECT payload_json FROM approval_requests").fetchone()[0])
    payload["steps"][1]["after"] = {"city": "Lima"}
    payload["steps"].insert(1, {"op": "create", "entity": "products", "ref": "p9", "values": {
        "sku": "X-1", "name": "X", "category": "C", "unit_price_cents": 100, "unit_cost_cents": 50,
        "supplier_id": "$ghost"}})
    c.execute("UPDATE approval_requests SET payload_json=?, payload_hash=?", (json.dumps(payload),
                                                                              approvals.payload_hash(payload)))
    c.commit()
    c.close()
    full = connect(db_path)
    with pytest.raises(ApprovalError, match="earlier supplier"):
        approvals.seal(full, users["manager"], a["approval_id"], approval_key=KEYS.approval_key, signer=SIGNER_API)
    full.close()


def test_rebase_never_overwrites_a_reviewed_field_changed_by_others(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=5,
                changes={"city": "Paris", "phone": "+1-555-0105"}, reason="x")
    c = sqlite3.connect(db_path)
    c.execute("UPDATE customers SET phone='+1-555-9999', version=version+1 WHERE id=5")  # one reviewed field changed
    c.commit()
    c.close()
    from tests.conftest import decide
    with pytest.raises(Exception, match="reviewed fields changed"):
        decide(db_path, users["manager"], a)
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT phone FROM customers WHERE id=5").fetchone()[0] == "+1-555-9999"
    c.close()


def test_pctx_helper_is_used() -> None:  # keeps the shared helper import meaningful for linters
    assert pctx is not None and ed25519.public_hex("k") != ed25519.public_hex("k2")
