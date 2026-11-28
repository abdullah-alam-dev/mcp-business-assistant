"""Human-in-the-loop approval workflow - happy paths and adversarial scenarios."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.core.errors import ApprovalError, Conflict, NotFound, PermissionDenied, ValidationFailed
from app.db.connection import connect
from app.governance import approvals
from app.governance.audit import verify_chain
from tests.conftest import (
    AUDIT_KEYS, KEYS, SIGNER_API, business_fingerprint, decide, login, pctx, propose,
)


def propose_price(db_path: Path, who, product_ids=(1, 2), percent=5.0, ttl=30, seal=True, **ctx_kw) -> dict:
    return propose(db_path, approvals.propose_price_adjustment, who, seal=seal, ctx=pctx(who, ttl=ttl, **ctx_kw),
                   percent=percent, product_ids=list(product_ids), category=None, reason="test")


def prices(db_path: Path, ids=(1, 2)) -> list[int]:
    c = sqlite3.connect(db_path)
    out = [c.execute("SELECT unit_price_cents FROM products WHERE id=?", (i,)).fetchone()[0] for i in ids]
    c.close()
    return out


def status(db_path: Path, approval_id: str) -> str:
    c = sqlite3.connect(db_path)
    s = c.execute("SELECT status FROM approval_requests WHERE id=?", (approval_id,)).fetchone()[0]
    c.close()
    return s


# ---------------------------------------------------------------- happy paths --
def test_proposal_changes_nothing_until_second_person_approves(db_path: Path, users) -> None:
    fp = business_fingerprint(db_path)
    before = prices(db_path)
    a = propose_price(db_path, users["manager"])
    assert a["status"] == "pending" and a["requires_second_approver"] and len(a["preview"]["records"]) == 2
    assert business_fingerprint(db_path) == fp
    r = decide(db_path, users["ops"], a)  # a different manager is the second approver
    assert r["status"] == "executed"
    assert prices(db_path) == [round(p * 1.05) for p in before]
    c = connect(db_path)
    assert c.execute("SELECT version FROM products WHERE id=1").fetchone()[0] == 2
    actions = [r[0] for r in c.execute("SELECT action FROM audit_logs WHERE approval_id=? ORDER BY id", (a["approval_id"],))]
    assert actions == ["approval.proposed", "approval.sealed", "record.updated", "record.updated", "approval.executed"]
    assert verify_chain(c, AUDIT_KEYS)["valid"]
    c.close()


def test_separation_of_duties_blocks_self_approval(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    with pytest.raises(PermissionDenied, match="different approver"):
        decide(db_path, users["manager"], a)
    assert status(db_path, a["approval_id"]) == "pending"
    assert decide(db_path, users["manager"], a, "reject")["status"] == "rejected"  # requester may withdraw


def test_self_approval_allowed_when_policy_disabled(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], second_ops=frozenset())
    assert not a["requires_second_approver"]
    assert decide(db_path, users["manager"], a)["status"] == "executed"
    with pytest.raises(NotFound):  # and without the policy, peers do not even see it
        decide(db_path, users["ops"], propose_price(db_path, users["manager"], product_ids=(3,),
                                                    second_ops=frozenset()))


def test_single_record_update_is_self_approvable_by_default(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
                changes={"phone": "+1-555-0101"}, reason="new number")
    assert not a["requires_second_approver"]
    assert decide(db_path, users["manager"], a)["status"] == "executed"


def test_rejection_changes_nothing(db_path: Path, users) -> None:
    fp = business_fingerprint(db_path)
    a = propose_price(db_path, users["manager"])
    assert decide(db_path, users["ops"], a, "reject")["status"] == "rejected"
    assert business_fingerprint(db_path) == fp
    with pytest.raises(ApprovalError, match="already rejected"):
        decide(db_path, users["ops"], a, "approve")


def test_create_update_delete_flows(db_path: Path, users) -> None:
    created = propose(db_path, approvals.propose_create, users["manager"], entity="expenses", values={
        "expense_date": (date.today() - timedelta(days=3)).isoformat(), "category": "Travel",
        "description": "Client visit", "amount": "412.30"}, reason="log trip")
    new_id = decide(db_path, users["manager"], created)["result"]["records"][0]["record_id"]
    c = connect(db_path)
    assert c.execute("SELECT amount_cents FROM expenses WHERE id=?", (new_id,)).fetchone()[0] == 41230
    upd = propose(db_path, approvals.propose_update, users["manager"], entity="inventory", record_id=1,
                  changes={"quantity_on_hand": 500}, reason="cycle count")
    dele = propose(db_path, approvals.propose_delete, users["admin"], entity="expenses", record_id=new_id,
                   reason="duplicate")
    decide(db_path, users["manager"], upd)
    assert c.execute("SELECT quantity_on_hand FROM inventory WHERE product_id=1").fetchone()[0] == 500
    with pytest.raises(PermissionDenied):
        decide(db_path, users["admin"], dele)        # requester cannot approve own deletion (SoD)
    with pytest.raises(PermissionDenied):
        decide(db_path, users["manager"], dele)      # peers without records:delete cannot approve deletions
    c.execute("INSERT INTO users(username, full_name, role, password_hash) VALUES ('admin2','Second Admin','admin','x')")
    from tests.conftest import principal
    decide(db_path, principal(c, "admin2"), dele)
    assert c.execute("SELECT COUNT(*) FROM expenses WHERE id=?", (new_id,)).fetchone()[0] == 0
    c.close()


def test_product_creation_creates_inventory_row(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_create, users["manager"], entity="products", values={
        "sku": "NEW-1", "name": "New Product", "category": "Furniture", "unit_price": 10, "unit_cost": 4,
        "supplier_id": 1}, reason="new line")
    pid = decide(db_path, users["manager"], a)["result"]["records"][0]["record_id"]
    c = connect(db_path)
    assert c.execute("SELECT quantity_on_hand FROM inventory WHERE product_id=?", (pid,)).fetchone()[0] == 0
    c.close()


# ------------------------------------------------------------ proposal checks --
@pytest.mark.parametrize("kwargs,error", [
    ({"entity": "customers", "record_id": 1, "changes": {"credit_limit": -1}}, "must be >="),
    ({"entity": "customers", "record_id": 1, "changes": {"lifetime_revenue": 1}}, "read-only"),
    ({"entity": "customers", "record_id": 1, "changes": {"segment": "Galactic"}}, "must be one of"),
    ({"entity": "customers", "record_id": 1, "changes": {"email": "not-an-email"}}, "valid email"),
    ({"entity": "products", "record_id": 1, "changes": {"supplier_id": 9999}}, "does not exist"),
    ({"entity": "orders", "record_id": 1, "changes": {"status": "cancelled"}}, "not permitted"),
    ({"entity": "inventory", "record_id": 999999, "changes": {"quantity_on_hand": 1}}, "not found"),
    ({"entity": "users", "record_id": 1, "changes": {"role": "admin"}}, "Unknown entity"),
    ({"entity": "expenses", "record_id": 1, "changes": {"expense_date": "2099-12-31"}}, "future"),
    ({"entity": "expenses", "record_id": 1, "changes": {"expense_date": "1990-01-01"}}, "ten years"),
])
def test_invalid_proposals_rejected(db_path: Path, users, kwargs: dict, error: str) -> None:
    with pytest.raises((ValidationFailed, NotFound), match=error):
        propose(db_path, approvals.propose_update, users["manager"], seal=False, reason="x", **kwargs)


def test_large_and_future_expense_warnings(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_create, users["manager"], entity="expenses", values={
        "expense_date": (date.today() + timedelta(days=30)).isoformat(), "category": "Travel",
        "description": "Huge trip", "amount": "999999"}, reason="x")
    warnings = " ".join(a["preview"]["warnings"])
    assert "future" in warnings and "20x" in warnings


def test_noop_update_rejected(db_path: Path, users) -> None:
    c = connect(db_path)
    name = c.execute("SELECT name FROM customers WHERE id=1").fetchone()[0]
    c.close()
    with pytest.raises(ValidationFailed, match="identical"):
        propose(db_path, approvals.propose_update, users["manager"], seal=False, entity="customers", record_id=1,
                changes={"name": name}, reason="x")


def test_delete_with_dependents_blocked_at_proposal(db_path: Path, users) -> None:
    with pytest.raises(ValidationFailed, match="referenced by"):
        propose(db_path, approvals.propose_delete, users["admin"], seal=False, entity="customers", record_id=1,
                reason="x")


def test_viewer_cannot_propose(db_path: Path, users) -> None:
    with pytest.raises(PermissionDenied):
        propose_price(db_path, users["viewer"], seal=False)


def test_pending_quota_limits_flooding(db_path: Path, users) -> None:
    for i in range(3):
        propose_price(db_path, users["manager"], product_ids=(i + 1,), max_pending=3)
    with pytest.raises(ValidationFailed, match="pending approval requests"):
        propose_price(db_path, users["manager"], product_ids=(9,), max_pending=3)


def test_idempotent_retry_returns_same_request(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], idem="2:turn-1:0")
    b = propose_price(db_path, users["manager"], idem="2:turn-1:0", seal=False)
    assert b["approval_id"] == a["approval_id"] and b["idempotent_replay"]
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0] == 1
    c.close()


# ------------------------------------------------------------- adversarial --
def test_unsealed_request_cannot_execute(db_path: Path, users) -> None:
    """An approval row created outside the API seal step (e.g. a compromised MCP process) is inert."""
    a = propose_price(db_path, users["manager"], seal=False)
    with pytest.raises(ApprovalError, match="never sealed"):
        decide(db_path, users["ops"], a)
    assert status(db_path, a["approval_id"]) == "failed"


def test_seal_rejects_forged_snapshot(db_path: Path, users) -> None:
    """A rogue proposer that lies about 'before' values is caught by API-side re-validation."""
    a = propose_price(db_path, users["manager"], seal=False)
    c = sqlite3.connect(db_path)
    payload = json.loads(c.execute("SELECT payload_json FROM approval_requests WHERE id=?", (a["approval_id"],)).fetchone()[0])
    payload["changes"][0]["before"]["unit_price_cents"] = 1
    c.execute("UPDATE approval_requests SET payload_json=?, payload_hash=? WHERE id=?",
              (json.dumps(payload), approvals.payload_hash(payload), a["approval_id"]))
    c.commit()
    c.close()
    full = connect(db_path)
    with pytest.raises(ApprovalError, match="does not match the database"):
        approvals.seal(full, users["manager"], a["approval_id"], approval_key=KEYS.approval_key, signer=SIGNER_API)
    full.close()
    assert status(db_path, a["approval_id"]) == "failed"


def test_seal_only_by_requester(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], seal=False)
    full = connect(db_path)
    with pytest.raises(NotFound):
        approvals.seal(full, users["ops"], a["approval_id"], approval_key=KEYS.approval_key, signer=SIGNER_API)
    full.close()
    assert status(db_path, a["approval_id"]) == "pending"  # someone else's attempt does not fail it


def test_sealed_content_is_immutable_in_db(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    c = sqlite3.connect(db_path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        c.execute("UPDATE approval_requests SET payload_json='{}' WHERE id=?", (a["approval_id"],))
    c.close()


def test_replay_and_duplicate_execution_blocked(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    decide(db_path, users["ops"], a)
    once = prices(db_path)
    for _ in range(3):
        with pytest.raises(ApprovalError, match="already executed"):
            decide(db_path, users["ops"], a)
    assert prices(db_path) == once


def _tamper(db_path: Path, approval_id: str, sql: str, params: tuple) -> None:
    c = sqlite3.connect(db_path)
    c.execute("DROP TRIGGER approval_sealed_immutable")  # attacker with raw DB access removes the guard
    c.execute(sql, params)
    c.commit()
    c.close()


def test_payload_tampering_detected(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    before = prices(db_path)
    c = sqlite3.connect(db_path)
    payload = json.loads(c.execute("SELECT payload_json FROM approval_requests WHERE id=?", (a["approval_id"],)).fetchone()[0])
    c.close()
    payload["changes"][0]["after"]["unit_price_cents"] = 1
    _tamper(db_path, a["approval_id"], "UPDATE approval_requests SET payload_json=? WHERE id=?",
            (json.dumps(payload), a["approval_id"]))
    with pytest.raises(ApprovalError, match="Integrity check failed"):
        decide(db_path, users["ops"], a)
    assert prices(db_path) == before and status(db_path, a["approval_id"]) == "failed"


def test_hash_and_payload_rewritten_together_still_detected(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    c = sqlite3.connect(db_path)
    payload = json.loads(c.execute("SELECT payload_json FROM approval_requests WHERE id=?", (a["approval_id"],)).fetchone()[0])
    c.close()
    payload["changes"][0]["after"]["unit_price_cents"] = 1
    new_hash = approvals.payload_hash(payload)
    _tamper(db_path, a["approval_id"], "UPDATE approval_requests SET payload_json=?, payload_hash=? WHERE id=?",
            (json.dumps(payload), new_hash, a["approval_id"]))
    with pytest.raises(ApprovalError, match="signature"):
        decide(db_path, users["ops"], {**a, "payload_hash": new_hash})
    assert status(db_path, a["approval_id"]) == "failed"


@pytest.mark.parametrize("column,value", [("expires_at", "2099-01-01T00:00:00.000000Z"), ("entity", "customers"),
                                          ("operation", "update"), ("requires_second_approver", 0)])
def test_metadata_tampering_detected(db_path: Path, users, column: str, value: object) -> None:
    a = propose_price(db_path, users["manager"])
    _tamper(db_path, a["approval_id"], f"UPDATE approval_requests SET {column}=? WHERE id=?", (value, a["approval_id"]))
    who = users["manager"] if column == "requires_second_approver" else users["ops"]
    with pytest.raises(ApprovalError, match="Integrity check failed"):
        decide(db_path, who, a)
    assert status(db_path, a["approval_id"]) == "failed"


def test_requester_swap_tampering_detected(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    _tamper(db_path, a["approval_id"], "UPDATE approval_requests SET requested_by=? WHERE id=?",
            (users["ops"].user_id, a["approval_id"]))
    with pytest.raises(ApprovalError, match="signature"):
        decide(db_path, users["manager"], a)  # manager now looks like a second approver
    assert status(db_path, a["approval_id"]) == "failed"


def test_confirmed_hash_must_match_reviewed_change(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    before = prices(db_path)
    with pytest.raises(ApprovalError, match="does not match"):
        decide(db_path, users["ops"], a, confirmed="0" * 64)
    assert prices(db_path) == before and status(db_path, a["approval_id"]) == "pending"


def test_expired_approval_cannot_execute(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], ttl=-1)
    before = prices(db_path)
    with pytest.raises(ApprovalError, match="expired"):
        decide(db_path, users["ops"], a)
    assert prices(db_path) == before and status(db_path, a["approval_id"]) == "expired"


def test_visibility_rules(db_path: Path, users) -> None:
    single = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
                     changes={"phone": "+1-555-0102"}, reason="x")
    with pytest.raises(NotFound):
        decide(db_path, users["ops"], single)    # single-record change: peers do not see it
    with pytest.raises(NotFound):
        decide(db_path, users["viewer"], single)
    assert status(db_path, single["approval_id"]) == "pending"
    decide(db_path, users["admin"], single)      # admin may approve anyone's request
    assert status(db_path, single["approval_id"]) == "executed"


def test_stale_reviewed_field_prevents_execution(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], product_ids=(1, 2))
    c = sqlite3.connect(db_path)
    c.execute("UPDATE products SET unit_price_cents = 77777, version = version + 1 WHERE id = 2")
    c.commit()
    c.close()
    p1_before = prices(db_path, (1,))
    with pytest.raises(Conflict, match="reviewed fields changed"):
        decide(db_path, users["ops"], a)
    assert prices(db_path, (1,)) == p1_before and prices(db_path, (2,)) == [77777]  # whole set rolled back
    assert status(db_path, a["approval_id"]) == "failed"


def test_non_overlapping_concurrent_edit_is_rebased(db_path: Path, users) -> None:
    """F-L3: an unrelated field changed concurrently -> safe to apply, recorded as rebased."""
    a1 = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
                 changes={"phone": "+1-555-0000"}, reason="x")
    a2 = propose(db_path, approvals.propose_update, users["manager"], entity="customers", record_id=1,
                 changes={"city": "Boston"}, reason="x")
    decide(db_path, users["manager"], a1)
    r = decide(db_path, users["manager"], a2)
    assert r["status"] == "executed" and r["result"]["records"][0]["rebased"]
    c = connect(db_path)
    row = c.execute("SELECT phone, city, version FROM customers WHERE id=1").fetchone()
    assert (row["phone"], row["city"], row["version"]) == ("+1-555-0000", "Boston", 3)
    c.close()


def test_conflicting_approvals_second_fails(db_path: Path, users) -> None:
    a1 = propose_price(db_path, users["manager"], product_ids=(3,), percent=5)
    a2 = propose_price(db_path, users["manager"], product_ids=(3,), percent=10)
    decide(db_path, users["ops"], a1)
    with pytest.raises(Conflict):
        decide(db_path, users["ops"], a2)  # same field changed -> genuine conflict


def test_concurrent_approvals_execute_exactly_once(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], product_ids=(4, 5))
    before = prices(db_path, (4, 5))
    results: list[str] = []
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        try:
            decide(db_path, users["ops"], a)
            results.append("ok")
        except ApprovalError:
            results.append("rejected")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 1 and results.count("rejected") == 7
    assert prices(db_path, (4, 5)) == [round(p * 1.05) for p in before]


def test_execution_failure_rolls_back_everything(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_create, users["manager"], entity="products", values={
        "sku": "DUP-1", "name": "Dup", "category": "Furniture", "unit_price": 1, "unit_cost": 1}, reason="x")
    c = sqlite3.connect(db_path)
    c.execute("INSERT INTO products(sku,name,category,unit_price_cents,unit_cost_cents,created_at,updated_at) "
              "VALUES ('DUP-1','Other','Furniture',1,1,'t','t')")
    c.commit()
    n_before = c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    c.close()
    with pytest.raises(Conflict, match="rolled back"):
        decide(db_path, users["manager"], a)
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT COUNT(*) FROM products").fetchone()[0] == n_before
    c.close()
    assert status(db_path, a["approval_id"]) == "failed"


def test_live_check_reports_staleness_and_rebasable(db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"], product_ids=(6,))
    c = connect(db_path)
    view = approvals.get_approval(c, users["manager"], a["approval_id"], KEYS.approval_key)
    assert view["live_check"]["integrity_ok"] and view["live_check"]["stale_records"] == []
    assert view["sealed"] and not view["can_approve"] and view["can_reject"]
    c.execute("UPDATE products SET version = version + 1 WHERE id = 6")
    assert approvals.get_approval(c, users["manager"], a["approval_id"], KEYS.approval_key)["live_check"][
        "rebasable_records"] == [6]
    c.execute("UPDATE products SET unit_price_cents = unit_price_cents + 1, version = version + 1 WHERE id = 6")
    assert approvals.get_approval(c, users["manager"], a["approval_id"], KEYS.approval_key)["live_check"][
        "stale_records"] == [6]
    c.close()


# ------------------------------------------------------------ workflows --
def _wf_steps(sku: str = "WF-1", stock: int = 50) -> list[dict]:
    return [
        {"op": "create", "entity": "suppliers", "ref": "s1", "values": {"name": "Workflow Supplier", "country": "USA",
                                                                       "payment_terms_days": 30}},
        {"op": "create", "entity": "products", "ref": "p1", "values": {
            "sku": sku, "name": "Workflow Chair", "category": "Furniture", "unit_price": 200, "unit_cost": 120,
            "supplier_id": "$s1"}},
        {"op": "update", "entity": "inventory", "record_ref": "p1", "values": {"quantity_on_hand": stock,
                                                                              "reorder_level": 10}},
        {"op": "create", "entity": "expenses", "values": {
            "expense_date": date.today().isoformat(), "category": "Logistics", "description": "Initial stock freight",
            "amount": "300.00"}},
        {"op": "update", "entity": "customers", "record_id": 2, "values": {"credit_limit": 123456}},
    ]


def test_workflow_executes_atomically_with_references(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_workflow, users["manager"], title="Launch chair", steps=_wf_steps(),
                reason="new line")
    assert a["operation"] == "workflow" and a["requires_second_approver"] and len(a["preview"]["records"]) == 5
    r = decide(db_path, users["ops"], a)
    c = connect(db_path)
    sup = c.execute("SELECT id FROM suppliers WHERE name='Workflow Supplier'").fetchone()[0]
    prod = c.execute("SELECT id, supplier_id FROM products WHERE sku='WF-1'").fetchone()
    inv = c.execute("SELECT quantity_on_hand, reorder_level FROM inventory WHERE product_id=?", (prod["id"],)).fetchone()
    assert prod["supplier_id"] == sup and (inv[0], inv[1]) == (50, 10)
    assert c.execute("SELECT credit_limit_cents FROM customers WHERE id=2").fetchone()[0] == 12345600
    assert c.execute("SELECT COUNT(*) FROM expenses WHERE description='Initial stock freight'").fetchone()[0] == 1
    assert len(r["result"]["records"]) == 5
    c.close()


def test_workflow_failure_rolls_back_every_step(db_path: Path, users) -> None:
    a = propose(db_path, approvals.propose_workflow, users["manager"], title="Launch", steps=_wf_steps("WF-2"),
                reason="x")
    c = sqlite3.connect(db_path)  # customer 2 changes after review -> the last step must fail
    c.execute("UPDATE customers SET credit_limit_cents = 1, version = version + 1 WHERE id = 2")
    c.commit()
    c.close()
    fp = business_fingerprint(db_path)
    with pytest.raises(Conflict, match="rolled back"):
        decide(db_path, users["ops"], a)
    assert business_fingerprint(db_path) == fp  # supplier, product, inventory, expense all rolled back


@pytest.mark.parametrize("steps,error", [
    ([{"op": "create", "entity": "expenses", "values": {"expense_date": "2026-01-01", "category": "Travel",
                                                        "description": "x", "amount": 1}}], "2-10 steps"),
    ([{"op": "update", "entity": "inventory", "record_ref": "zz", "values": {"quantity_on_hand": 1}},
      {"op": "update", "entity": "customers", "record_id": 1, "values": {"city": "X"}}], "record_ref"),
    ([{"op": "update", "entity": "customers", "record_id": 1, "values": {"city": "X"}},
      {"op": "update", "entity": "customers", "record_id": 1, "values": {"city": "Y"}}], "more than one step"),
    ([{"op": "create", "entity": "products", "values": {"sku": "A1", "name": "n", "category": "c", "unit_price": 1,
                                                        "unit_cost": 1, "supplier_id": "$nope"}},
      {"op": "update", "entity": "customers", "record_id": 1, "values": {"city": "X"}}], "not allowed"),
    ([{"op": "delete", "entity": "expenses", "record_id": 1},
      {"op": "update", "entity": "customers", "record_id": 1, "values": {"city": "X"}}], "may not propose 'delete'"),
])
def test_workflow_validation(db_path: Path, users, steps: list, error: str) -> None:
    with pytest.raises((ValidationFailed, PermissionDenied), match=error):
        propose(db_path, approvals.propose_workflow, users["manager"], seal=False, title="t", steps=steps, reason="x")


# ----------------------------------------------------------------- via HTTP --
def test_http_approval_requires_authenticated_second_human(client, db_path: Path, users) -> None:
    a = propose_price(db_path, users["manager"])
    body = {"decision": "approve", "payload_hash": a["payload_hash"]}
    url = f"/api/approvals/{a['approval_id']}/decision"
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers={"Authorization": "Bearer forged"}).status_code == 401
    assert client.post(url, json=body, headers=login(client, "viewer")).status_code == 404
    assert client.post(url, json=body, headers=login(client, "manager")).status_code == 403  # SoD
    h = login(client, "ops")
    r = client.post(url, json=body, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "executed"
    assert client.post(url, json=body, headers=h).status_code == 409
    lst = client.get("/api/approvals", headers=h).json()
    assert lst["approvals"][0]["status"] == "executed"
