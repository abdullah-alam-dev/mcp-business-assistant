"""Human-in-the-loop approval workflow.

Lifecycle and trust split
-------------------------
1. ``propose_*`` (MCP server, AI side): validates against the entity whitelist, snapshots
   affected rows (before values + versions) and stores an UNSEALED request (``signature=''``).
   Its DB connection can only INSERT into governance tables. Idempotency keys make retried
   proposals return the original request instead of creating duplicates. A per-user pending
   quota bounds approval flooding (F-M9).
2. ``seal`` (API process): independently re-validates the stored payload against the live
   database and the requester's permissions, then signs it with the *approval key* that the
   MCP process never holds (F-M6). Unsealed requests can never be executed.
3. ``decide`` (API process, authenticated human only): authorization incl. separation of
   duties (F-M1), pending-state, expiry, payload hash, HMAC signature, confirmed hash,
   record versions (with safe field-level rebase, F-L3), whitelist re-validation - then the
   whole change set executes atomically, or rolls back completely.

Operations: create, update, delete, bulk_update, and multi-entity ``workflow`` (up to 10
steps that may reference records created by earlier steps, executed in one transaction).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from app.core.errors import ApprovalError, Conflict, NotFound, PermissionDenied, ValidationFailed
from app.core.util import apply_percent, canonical_json, from_cents, iso, parse_iso, utcnow
from app.domain.entities import EntitySpec, FieldSpec, get_entity
from app.domain.simulation import resolve_product_ids, simulate_price_change
from app.governance.audit import AuditSigner, append_audit
from app.security.rbac import (
    DELETE_RECORDS, VIEW_ALL_APPROVALS, Principal, can_decide, can_propose, can_view_request,
)

Operation = Literal["create", "update", "delete", "bulk_update", "workflow"]
MAX_BULK = 200
MAX_WORKFLOW_STEPS = 10
REF_RE = re.compile(r"^\$([a-z][a-z0-9_]{0,15})$")


@dataclass(frozen=True)
class ProposalContext:
    principal: Principal
    conversation_id: str | None
    signer: AuditSigner
    ttl_minutes: int = 30
    second_approver_ops: frozenset[str] = frozenset({"bulk_update", "delete", "workflow"})
    max_pending: int = 20
    idempotency_key: str | None = None


@dataclass(frozen=True)
class DecisionContext:
    approval_key: str
    signer: AuditSigner
    second_approver_ops: frozenset[str] = field(default_factory=lambda: frozenset({"bulk_update", "delete", "workflow"}))


# ------------------------------------------------------------------ helpers --
def payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def _sign(key: str, *, approval_id: str, requested_by: int, entity: str, operation: str, p_hash: str,
          expires_at: str, second: int) -> str:
    msg = canonical_json({"id": approval_id, "by": requested_by, "entity": entity, "op": operation,
                          "hash": p_hash, "exp": expires_at, "second": second})
    return hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()


def _col_map(spec: EntitySpec) -> dict[str, FieldSpec]:
    return {f.write_column: f for f in spec.writable_fields}


def _present_cols(spec: EntitySpec, cols: dict[str, Any]) -> list[dict[str, Any]]:
    cmap = _col_map(spec)
    return [{"field": cmap[c].name, "value": v if isinstance(v, str) and REF_RE.match(v) else cmap[c].present(v)}
            for c, v in cols.items() if c in cmap]


def _diff_view(spec: EntitySpec, before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    cmap = _col_map(spec)
    return [{"field": cmap[c].name, "before": cmap[c].present(before.get(c)), "after": cmap[c].present(after[c])}
            for c in after]


def _load_row(conn: sqlite3.Connection, spec: EntitySpec, record_id: int) -> sqlite3.Row:
    row = conn.execute(f"SELECT * FROM {spec.table} WHERE {spec.pk_column} = ?", (int(record_id),)).fetchone()
    if row is None:
        raise NotFound(f"{spec.name} record {record_id} not found")
    return row


def _label(conn: sqlite3.Connection, spec: EntitySpec, row: sqlite3.Row | dict[str, Any]) -> str:
    if spec.name == "inventory":
        p = conn.execute("SELECT name, sku FROM products WHERE id = ?", (row["product_id"],)).fetchone()
        return f"{p['name']} ({p['sku']})" if p else f"product {row['product_id']}"
    if spec.name == "products":
        return f"{row['name']} ({row['sku']})"
    if spec.name == "expenses":
        return f"{row['category']}: {row['description']}"[:120]
    return str(row["name"])


def _validate_values(conn: sqlite3.Connection, spec: EntitySpec, values: dict[str, Any], *, creating: bool,
                     allow_refs: frozenset[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(values, dict) or not values:
        raise ValidationFailed("No field values supplied")
    if len(values) > 30:
        raise ValidationFailed("Too many fields")
    out: dict[str, Any] = {}
    for name, raw in values.items():
        f = spec.field(str(name))
        if not f.writable:
            raise ValidationFailed(f"Field '{f.name}' of {spec.name} is read-only")
        if isinstance(raw, str) and REF_RE.match(raw):
            if f.write_column != "supplier_id" or REF_RE.match(raw).group(1) not in allow_refs:
                raise ValidationFailed(f"Reference {raw!r} is not allowed for field '{f.name}'")
            out[f.write_column] = raw
            continue
        out[f.write_column] = f.coerce(raw, for_write=True)
    if creating:
        missing = [f.name for f in spec.writable_fields if f.required and f.write_column not in out]
        if missing:
            raise ValidationFailed(f"Missing required fields for new {spec.name}: {missing}")
    _business_bounds(spec, out)
    return out


def _business_bounds(spec: EntitySpec, cols: dict[str, Any]) -> None:
    """Hard sanity bounds (F-L2). Softer anomalies become preview warnings."""
    if spec.name == "expenses" and "expense_date" in cols:
        d = date.fromisoformat(cols["expense_date"])
        today = date.today()
        if d > today + timedelta(days=366):
            raise ValidationFailed("expense_date cannot be more than one year in the future")
        if d < today - timedelta(days=3650):
            raise ValidationFailed("expense_date cannot be more than ten years in the past")


def _value_warnings(conn: sqlite3.Connection, spec: EntitySpec, cols: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if spec.name == "expenses":
        if "expense_date" in cols and date.fromisoformat(cols["expense_date"]) > date.today():
            warnings.append(f"Expense is dated in the future ({cols['expense_date']}).")
        if "amount_cents" in cols and cols.get("category"):
            amounts = [r[0] for r in conn.execute("SELECT amount_cents FROM expenses WHERE category=?", (cols["category"],))]
            if len(amounts) >= 5:
                med = statistics.median(amounts)
                if med and cols["amount_cents"] > 20 * med:
                    warnings.append(f"Amount {from_cents(cols['amount_cents']):,.2f} is more than 20x the typical "
                                    f"{cols['category']} expense ({from_cents(int(med)):,.2f}).")
    if spec.name == "products" and {"unit_price_cents", "unit_cost_cents"} <= set(cols):
        if cols["unit_price_cents"] < cols["unit_cost_cents"]:
            warnings.append("Selling price is below unit cost.")
    return warnings


def _check_references(conn: sqlite3.Connection, cols: dict[str, Any]) -> None:
    sid = cols.get("supplier_id")
    if sid is not None and not isinstance(sid, str) and \
            conn.execute("SELECT 1 FROM suppliers WHERE id = ?", (sid,)).fetchone() is None:
        raise ValidationFailed(f"supplier_id {sid} does not exist")


def _require_op(principal: Principal, spec: EntitySpec, operation: str) -> None:
    base_op = "update" if operation == "bulk_update" else operation
    if base_op not in spec.operations:
        raise ValidationFailed(f"Operation '{base_op}' is not permitted on {spec.name}. "
                               f"Allowed: {sorted(spec.operations)}")
    if not can_propose(principal, base_op):
        raise PermissionDenied(f"Your role ({principal.role}) may not propose '{base_op}' operations")


def _blockers(conn: sqlite3.Connection, spec: EntitySpec, record_id: int) -> list[str]:
    out = []
    for table, col in spec.delete_dependents:
        n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (int(record_id),)).fetchone()[0]
        if n:
            out.append(f"{n} {table}")
    return out


# ---------------------------------------------------------------- proposals --
def _store(conn: sqlite3.Connection, ctx: ProposalContext, *, operation: Operation, entity: str, summary: str,
           reason: str | None, payload: dict[str, Any], preview: dict[str, Any]) -> dict[str, Any]:
    principal = ctx.principal
    if ctx.idempotency_key:
        existing = conn.execute("SELECT * FROM approval_requests WHERE idempotency_key = ?",
                                (ctx.idempotency_key,)).fetchone()
        if existing is not None:
            if existing["requested_by"] != principal.user_id:
                raise PermissionDenied("Idempotency key belongs to another user")
            return {**_proposal_view(existing), "idempotent_replay": True}
    pending = conn.execute(
        "SELECT COUNT(*) FROM approval_requests WHERE requested_by=? AND status='pending' AND expires_at > ?",
        (principal.user_id, iso(utcnow()))).fetchone()[0]
    if pending >= ctx.max_pending:
        raise ValidationFailed(f"You already have {pending} pending approval requests (limit {ctx.max_pending}). "
                               "Ask a reviewer to process them before proposing more changes.")
    approval_id = str(uuid.uuid4())
    now = utcnow()
    expires_at = iso(now + timedelta(minutes=ctx.ttl_minutes))
    p_hash = payload_hash(payload)
    second = 1 if operation in ctx.second_approver_ops else 0
    preview = {**preview, "requires_second_approver": bool(second)}
    reason = (reason or "").strip()[:1000] or None
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """INSERT INTO approval_requests(id, requested_by, conversation_id, operation, entity, summary, reason,
                   payload_json, preview_json, payload_hash, signature, status, created_at, expires_at,
                   idempotency_key, requires_second_approver)
               VALUES (?,?,?,?,?,?,?,?,?,?,'','pending',?,?,?,?)""",
            (approval_id, principal.user_id, ctx.conversation_id, operation, entity, summary[:500], reason,
             canonical_json(payload), json.dumps(preview, default=str), p_hash, iso(now), expires_at,
             ctx.idempotency_key, second))
        append_audit(conn, signer=ctx.signer, actor_user_id=principal.user_id, actor_type="ai",
                     action="approval.proposed", entity=entity, approval_id=approval_id,
                     details={"operation": operation, "summary": summary[:500], "payload_hash": p_hash,
                              "requires_second_approver": bool(second)})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return {
        "approval_id": approval_id, "status": "pending", "operation": operation, "entity": entity,
        "summary": summary, "expires_at": expires_at, "payload_hash": p_hash, "preview": preview,
        "requires_second_approver": bool(second),
        "next_step": ("A different authorized person must approve this request in the Approval Center. "
                      if second else "A human must review and approve or reject this request in the Approval Center. ")
        + "No data has been changed.",
    }


def _proposal_view(row: sqlite3.Row) -> dict[str, Any]:
    return {"approval_id": row["id"], "status": row["status"], "operation": row["operation"], "entity": row["entity"],
            "summary": row["summary"], "expires_at": row["expires_at"], "payload_hash": row["payload_hash"],
            "preview": json.loads(row["preview_json"]), "requires_second_approver": bool(row["requires_second_approver"]),
            "next_step": "This request already exists; no duplicate was created. No data has been changed."}


def propose_update(conn: sqlite3.Connection, ctx: ProposalContext, *, entity: str, record_id: int,
                   changes: dict[str, Any], reason: str | None) -> dict[str, Any]:
    spec = get_entity(entity)
    _require_op(ctx.principal, spec, "update")
    cols = _validate_values(conn, spec, changes, creating=False)
    _check_references(conn, cols)
    row = _load_row(conn, spec, record_id)
    after = {c: v for c, v in cols.items() if row[c] != v}
    if not after:
        raise ValidationFailed("The proposed values are identical to the current record; nothing to change")
    before = {c: row[c] for c in after}
    label = _label(conn, spec, row)
    consequences, impact = _consequences(conn, spec, [(row, before, after)])
    payload = {"v": 1, "operation": "update", "entity": spec.name,
               "changes": [{"record_id": int(record_id), "expected_version": row["version"],
                            "before": before, "after": after}]}
    preview = {"records": [{"record_id": int(record_id), "label": label, "fields": _diff_view(spec, before, after)}],
               "consequences": consequences, "impact": impact,
               "warnings": _value_warnings(conn, spec, {**dict(row), **after})}
    fields = ", ".join(d["field"] for d in preview["records"][0]["fields"])
    return _store(conn, ctx, operation="update", entity=spec.name, summary=f"Update {fields} on {spec.name[:-1] if spec.name.endswith('s') else spec.name} '{label}'",
                  reason=reason, payload=payload, preview=preview)


def propose_create(conn: sqlite3.Connection, ctx: ProposalContext, *, entity: str, values: dict[str, Any],
                   reason: str | None) -> dict[str, Any]:
    spec = get_entity(entity)
    _require_op(ctx.principal, spec, "create")
    cols = _validate_values(conn, spec, values, creating=True)
    _check_references(conn, cols)
    if spec.name == "products" and conn.execute("SELECT 1 FROM products WHERE sku = ?", (cols["sku"],)).fetchone():
        raise ValidationFailed(f"SKU '{cols['sku']}' already exists")
    payload = {"v": 1, "operation": "create", "entity": spec.name, "values": cols}
    preview = {"records": [{"record_id": None, "label": "New record", "fields": [
        {"field": x["field"], "before": None, "after": x["value"]} for x in _present_cols(spec, cols)]}],
        "consequences": _create_consequences(spec, cols), "impact": {},
        "warnings": _value_warnings(conn, spec, cols)}
    name = cols.get("name") or cols.get("description") or ""
    return _store(conn, ctx, operation="create", entity=spec.name, summary=f"Create new {spec.name[:-1]} '{str(name)[:80]}'",
                  reason=reason, payload=payload, preview=preview)


def _create_consequences(spec: EntitySpec, cols: dict[str, Any]) -> list[str]:
    out = [f"A new {spec.name[:-1]} record will be created."]
    if spec.name == "products":
        out.append("An inventory record with 0 units on hand will be created for the product.")
    if spec.name == "expenses":
        out.append(f"Operating expenses for {cols['expense_date'][:7]} increase by "
                   f"{from_cents(cols['amount_cents']):,.2f}, reducing net operating profit by the same amount.")
    return out


def propose_delete(conn: sqlite3.Connection, ctx: ProposalContext, *, entity: str, record_id: int,
                   reason: str | None) -> dict[str, Any]:
    spec = get_entity(entity)
    _require_op(ctx.principal, spec, "delete")
    row = _load_row(conn, spec, record_id)
    blockers = _blockers(conn, spec, record_id)
    if blockers:
        hint = " Consider setting is_active=false instead." if spec.name == "products" else ""
        raise ValidationFailed(f"Cannot delete {spec.name[:-1]} {record_id}: referenced by {', '.join(blockers)}.{hint}")
    cmap = _col_map(spec)
    before = {c: row[c] for c in cmap}
    label = _label(conn, spec, row)
    consequences = [f"'{label}' will be permanently deleted. This cannot be undone automatically."]
    if spec.name == "expenses":
        consequences.append(f"Operating expenses for {row['expense_date'][:7]} decrease by {from_cents(row['amount_cents']):,.2f}.")
    payload = {"v": 1, "operation": "delete", "entity": spec.name, "record_id": int(record_id),
               "expected_version": row["version"], "before": before}
    preview = {"records": [{"record_id": int(record_id), "label": label, "fields": [
        {"field": cmap[c].name, "before": cmap[c].present(v), "after": None} for c, v in before.items()]}],
        "consequences": consequences, "impact": {}, "warnings": []}
    return _store(conn, ctx, operation="delete", entity=spec.name, summary=f"Delete {spec.name[:-1]} '{label}'",
                  reason=reason, payload=payload, preview=preview)


def propose_price_adjustment(conn: sqlite3.Connection, ctx: ProposalContext, *, percent: float,
                             product_ids: list[int] | None, category: str | None, reason: str | None) -> dict[str, Any]:
    spec = get_entity("products")
    _require_op(ctx.principal, spec, "bulk_update")
    pct = Decimal(str(percent))
    if pct == 0 or not Decimal(-50) <= pct <= Decimal(100):
        raise ValidationFailed("percent must be non-zero and between -50 and 100")
    ids = resolve_product_ids(conn, product_ids, category)
    if len(ids) > MAX_BULK:
        raise ValidationFailed(f"Bulk changes are limited to {MAX_BULK} records")
    rows = conn.execute(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids).fetchall()
    changes, records, warnings = [], [], []
    for r in rows:
        new = apply_percent(r["unit_price_cents"], pct)
        if new == r["unit_price_cents"]:
            continue
        spec.field("unit_price").coerce(from_cents(new), for_write=True)  # enforce max bound at proposal time
        if new < r["unit_cost_cents"]:
            warnings.append(f"{r['name']} would be priced below its unit cost.")
        changes.append({"record_id": r["id"], "expected_version": r["version"],
                        "before": {"unit_price_cents": r["unit_price_cents"]}, "after": {"unit_price_cents": new}})
        records.append({"record_id": r["id"], "label": _label(conn, spec, r),
                        "fields": [{"field": "unit_price", "before": from_cents(r["unit_price_cents"]),
                                    "after": from_cents(new)}]})
    if not changes:
        raise ValidationFailed("The adjustment does not change any price")
    sim = simulate_price_change(conn, float(pct), product_ids=[c["record_id"] for c in changes])
    payload = {"v": 1, "operation": "bulk_update", "entity": "products", "changes": changes}
    preview = {"records": records,
               "consequences": [f"Selling price of {len(changes)} products changes by {pct}%.",
                                "Applies to future orders only; existing orders and invoices are unchanged."],
               "warnings": warnings,
               "impact": {"what_if": "Based on the last 90 days of unit sales with unchanged demand (elasticity 0)",
                          **sim["lookback_totals"], "annualized_estimate": sim["annualized_estimate"]}}
    return _store(conn, ctx, operation="bulk_update", entity="products",
                  summary=f"Change price of {len(changes)} products by {pct}%", reason=reason, payload=payload,
                  preview=preview)


def propose_workflow(conn: sqlite3.Connection, ctx: ProposalContext, *, title: str, steps: list[dict[str, Any]],
                     reason: str | None) -> dict[str, Any]:
    """Multi-entity change set executed atomically after one human approval.

    Each step: ``{"op": "create"|"update"|"delete", "entity": ..., "record_id": int | None,
    "record_ref": str | None, "ref": str | None, "values": {...}}``. ``ref`` names a record
    created by the step; later steps may use ``"$ref"`` for a supplier_id value or
    ``record_ref`` to update the inventory row of a product created earlier.
    """
    if not isinstance(steps, list) or not 2 <= len(steps) <= MAX_WORKFLOW_STEPS:
        raise ValidationFailed(f"A workflow needs 2-{MAX_WORKFLOW_STEPS} steps")
    created: dict[str, str] = {}   # ref -> entity
    touched: set[tuple[str, int]] = set()
    norm, records, consequences, warnings = [], [], [], []
    for i, st in enumerate(steps, 1):
        op, entity = st.get("op"), st.get("entity")
        if op not in ("create", "update", "delete"):
            raise ValidationFailed(f"Step {i}: op must be create, update or delete")
        spec = get_entity(str(entity))
        _require_op(ctx.principal, spec, op)
        ref = st.get("ref")
        if ref is not None and (op != "create" or not REF_RE.match(f"${ref}") or ref in created):
            raise ValidationFailed(f"Step {i}: 'ref' must be a new short lowercase name on a create step")
        values = st.get("values") or {}
        if op == "create":
            cols = _validate_values(conn, spec, values, creating=True,
                                    allow_refs=frozenset(r for r, e in created.items() if e == "suppliers"))
            _check_references(conn, cols)
            if spec.name == "products" and conn.execute("SELECT 1 FROM products WHERE sku=?", (cols["sku"],)).fetchone():
                raise ValidationFailed(f"Step {i}: SKU '{cols['sku']}' already exists")
            if ref:
                created[ref] = spec.name
            norm.append({"op": "create", "entity": spec.name, "ref": ref, "values": cols})
            records.append({"record_id": None, "label": f"Step {i}: create {spec.name[:-1]}",
                            "fields": [{"field": x["field"], "before": None, "after": x["value"]}
                                       for x in _present_cols(spec, cols)]})
            consequences += _create_consequences(spec, cols)
            warnings += _value_warnings(conn, spec, cols)
            continue
        rref = st.get("record_ref")
        if rref is not None:
            if op != "update" or spec.name != "inventory" or created.get(rref) != "products":
                raise ValidationFailed(f"Step {i}: record_ref may only target the inventory of a product created "
                                       "earlier in this workflow")
            cols = _validate_values(conn, spec, values, creating=False)
            norm.append({"op": "update", "entity": "inventory", "record_ref": rref, "expected_version": 1,
                         "before": {c: None for c in cols}, "after": cols})
            records.append({"record_id": None, "label": f"Step {i}: stock for new product ${rref}",
                            "fields": [{"field": d["field"], "before": None, "after": d["value"]}
                                       for d in _present_cols(spec, cols)]})
            continue
        rid = st.get("record_id")
        if not isinstance(rid, int) or rid < 1:
            raise ValidationFailed(f"Step {i}: record_id is required for {op}")
        if (spec.name, rid) in touched:
            raise ValidationFailed(f"Step {i}: {spec.name} {rid} appears in more than one step")
        touched.add((spec.name, rid))
        row = _load_row(conn, spec, rid)
        label = _label(conn, spec, row)
        if op == "update":
            cols = _validate_values(conn, spec, values, creating=False,
                                    allow_refs=frozenset(r for r, e in created.items() if e == "suppliers"))
            _check_references(conn, cols)
            after = {c: v for c, v in cols.items() if row[c] != v}
            if not after:
                raise ValidationFailed(f"Step {i}: values identical to current record")
            before = {c: row[c] for c in after}
            norm.append({"op": "update", "entity": spec.name, "record_id": rid, "expected_version": row["version"],
                         "before": before, "after": after})
            records.append({"record_id": rid, "label": f"Step {i}: {label}", "fields": _diff_view(spec, before, after)})
            c, _ = _consequences(conn, spec, [(row, before, after)])
            consequences += c
        else:
            b = _blockers(conn, spec, rid)
            if b:
                raise ValidationFailed(f"Step {i}: cannot delete {spec.name[:-1]} {rid}: referenced by {', '.join(b)}")
            cmap = _col_map(spec)
            before = {c: row[c] for c in cmap}
            norm.append({"op": "delete", "entity": spec.name, "record_id": rid, "expected_version": row["version"],
                         "before": before})
            records.append({"record_id": rid, "label": f"Step {i}: delete {label}", "fields": [
                {"field": cmap[c].name, "before": cmap[c].present(v), "after": None} for c, v in before.items()]})
            consequences.append(f"'{label}' will be permanently deleted.")
    consequences.append("All steps are applied in a single transaction: if any step fails, none are applied.")
    payload = {"v": 1, "operation": "workflow", "entity": "workflow", "steps": norm}
    preview = {"records": records, "consequences": list(dict.fromkeys(consequences)), "warnings": warnings,
               "impact": {"steps": len(norm)}}
    return _store(conn, ctx, operation="workflow", entity="workflow",
                  summary=f"Workflow: {(title or 'multi-step change').strip()[:120]} ({len(norm)} steps)",
                  reason=reason, payload=payload, preview=preview)


def _consequences(conn: sqlite3.Connection, spec: EntitySpec,
                  items: list[tuple[sqlite3.Row, dict[str, Any], dict[str, Any]]]) -> tuple[list[str], dict[str, Any]]:
    out: list[str] = []
    impact: dict[str, Any] = {}
    for row, before, after in items:
        if "unit_price_cents" in after:
            out.append("New price applies to future orders; existing orders and invoices are unchanged.")
            pct = float((Decimal(after["unit_price_cents"]) - before["unit_price_cents"]) * 100
                        / max(before["unit_price_cents"], 1))
            sim = simulate_price_change(conn, max(-90.0, min(200.0, pct)), product_ids=[row["id"]])
            impact = {"what_if": "Last 90 days of unit sales, unchanged demand", **sim["lookback_totals"],
                      "annualized_estimate": sim["annualized_estimate"]}
        if "unit_cost_cents" in after:
            out.append("Unit cost affects margin on future sales (historical COGS is preserved per order line).")
        if "quantity_on_hand" in after:
            p = conn.execute("SELECT unit_cost_cents FROM products WHERE id=?", (row["product_id"],)).fetchone()
            delta = after["quantity_on_hand"] - before["quantity_on_hand"]
            impact = {"quantity_change": delta, "inventory_value_change": from_cents(delta * p["unit_cost_cents"])}
            out.append(f"Stock on hand changes by {delta:+d} units (inventory value "
                       f"{from_cents(delta * p['unit_cost_cents']):+,.2f}).")
        if "reorder_level" in after:
            out.append("Low-stock alerts will use the new reorder level.")
        if "credit_limit_cents" in after:
            out.append("Changes the credit available to this customer for future orders.")
        if "is_active" in after and after["is_active"] == 0:
            out.append("Product will be hidden from low-stock alerts and new sales.")
        if "amount_cents" in after:
            d = after["amount_cents"] - before["amount_cents"]
            out.append(f"Operating expenses change by {from_cents(d):+,.2f}, affecting net operating profit.")
    return out or ["The listed fields will be updated."], impact


# ------------------------------------------------------------------ sealing --
def _revalidate(conn: sqlite3.Connection, principal: Principal, payload: dict[str, Any]) -> None:
    """Independent API-side validation of a stored (AI-produced) payload against live data."""
    op = payload.get("operation")

    def check_update(spec: EntitySpec, ch: dict[str, Any]) -> None:
        _validated_cols(spec, ch["after"], allow_refs=True)
        if "record_ref" in ch:
            return
        row = _load_row(conn, spec, ch["record_id"])
        if row["version"] != ch["expected_version"]:
            raise ApprovalError(f"{spec.name} {ch['record_id']} changed before sealing")
        for c, v in ch["before"].items():
            if row[c] != v:
                raise ApprovalError(f"Snapshot of {spec.name} {ch['record_id']}.{c} does not match the database")

    if op in ("update", "bulk_update"):
        spec = get_entity(payload["entity"])
        _require_op(principal, spec, op)
        for ch in payload["changes"]:
            check_update(spec, ch)
    elif op == "create":
        spec = get_entity(payload["entity"])
        _require_op(principal, spec, "create")
        _validated_cols(spec, payload["values"])
        _check_references(conn, payload["values"])
    elif op == "delete":
        spec = get_entity(payload["entity"])
        _require_op(principal, spec, "delete")
        row = _load_row(conn, spec, payload["record_id"])
        if row["version"] != payload["expected_version"]:
            raise ApprovalError("record changed before sealing")
    elif op == "workflow":
        if not 2 <= len(payload["steps"]) <= MAX_WORKFLOW_STEPS:
            raise ApprovalError("invalid workflow size")
        created: dict[str, str] = {}
        seen: set[tuple[str, int]] = set()
        for st in payload["steps"]:
            spec = get_entity(st["entity"])
            _require_op(principal, spec, st["op"])
            # References may only point BACKWARDS to records created by earlier steps of a fitting entity.
            for v in (st.get("values") or st.get("after") or {}).values():
                m = REF_RE.match(v) if isinstance(v, str) else None
                if m and created.get(m.group(1)) != "suppliers":
                    raise ApprovalError(f"Workflow reference {v} does not point to an earlier supplier step")
            if "record_ref" in st and (st["entity"] != "inventory" or created.get(st["record_ref"]) != "products"):
                raise ApprovalError("Workflow record_ref must target the inventory of a product created earlier")
            if st.get("record_id") is not None:
                key = (st["entity"], st["record_id"])
                if key in seen:
                    raise ApprovalError("A record appears in more than one workflow step")
                seen.add(key)
            if st["op"] == "create" and st.get("ref"):
                if st["ref"] in created:
                    raise ApprovalError("Duplicate workflow ref")
                created[st["ref"]] = st["entity"]
            if st["op"] == "create":
                _validated_cols(spec, st["values"], allow_refs=True)
            elif st["op"] == "update":
                check_update(spec, st)
            else:
                row = _load_row(conn, spec, st["record_id"])
                if row["version"] != st["expected_version"]:
                    raise ApprovalError("record changed before sealing")
    else:
        raise ApprovalError(f"Unknown operation {op}")


def seal(conn: sqlite3.Connection, principal: Principal, approval_id: str, *, approval_key: str,
         signer: AuditSigner) -> dict[str, Any]:
    """API-side: verify an unsealed proposal made on behalf of ``principal`` and sign it."""
    row = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM approval_requests WHERE id = ?", (str(approval_id)[:64],)).fetchone()
        if row is None or row["requested_by"] != principal.user_id:
            raise NotFound("Approval request not found")
        if row["signature"]:
            conn.execute("ROLLBACK")
            return {"approval_id": row["id"], "sealed": True}
        if row["status"] != "pending":
            raise ApprovalError("Only pending requests can be sealed")
        payload = json.loads(row["payload_json"])
        if (payload_hash(payload) != row["payload_hash"] or payload.get("operation") != row["operation"]
                or payload.get("entity") != row["entity"]):
            raise ApprovalError("Proposal payload does not match its hash, operation or entity")
        _revalidate(conn, principal, payload)
        sig = _sign(approval_key, approval_id=row["id"], requested_by=row["requested_by"], entity=row["entity"],
                    operation=row["operation"], p_hash=row["payload_hash"], expires_at=row["expires_at"],
                    second=row["requires_second_approver"])
        conn.execute("UPDATE approval_requests SET signature=?, sealed_at=? WHERE id=? AND signature=''",
                     (sig, iso(utcnow()), row["id"]))
        append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="system",
                     action="approval.sealed", entity=row["entity"], approval_id=row["id"],
                     details={"payload_hash": row["payload_hash"]})
        conn.execute("COMMIT")
        return {"approval_id": row["id"], "sealed": True}
    except BaseException as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if (isinstance(exc, (ApprovalError, ValidationFailed, NotFound, PermissionDenied)) and row is not None
                and row["requested_by"] == principal.user_id and not row["signature"]):
            _fail(conn, row["id"], f"Sealing refused: {getattr(exc, 'message', exc)}", signer, principal)
        raise


def _fail(conn: sqlite3.Connection, approval_id: str, msg: str, signer: AuditSigner, principal: Principal) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("UPDATE approval_requests SET status='failed', error=? WHERE id=? AND status='pending'",
                     (msg[:500], approval_id))
        append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="system",
                     action="approval.seal_refused", approval_id=approval_id, details={"error": msg[:500]})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- execution --
def _verify_integrity(row: sqlite3.Row, approval_key: str) -> dict[str, Any]:
    if not row["signature"]:
        raise ApprovalError("Integrity check failed: request was never sealed by the API")
    payload = json.loads(row["payload_json"])
    if payload_hash(payload) != row["payload_hash"]:
        raise ApprovalError("Integrity check failed: payload does not match its recorded hash")
    expected = _sign(approval_key, approval_id=row["id"], requested_by=row["requested_by"], entity=row["entity"],
                     operation=row["operation"], p_hash=row["payload_hash"], expires_at=row["expires_at"],
                     second=row["requires_second_approver"])
    if not hmac.compare_digest(expected, row["signature"]):
        raise ApprovalError("Integrity check failed: approval signature is invalid")
    if payload.get("entity") != row["entity"] or payload.get("operation") != row["operation"]:
        raise ApprovalError("Integrity check failed: payload does not match request metadata")
    return payload


def _validated_cols(spec: EntitySpec, cols: dict[str, Any], allow_refs: bool = False) -> dict[str, Any]:
    cmap = _col_map(spec)
    for c, v in cols.items():
        f = cmap.get(c)
        if f is None:
            raise ApprovalError(f"Column '{c}' is not writable on {spec.name}")
        if allow_refs and isinstance(v, str) and REF_RE.match(v) and c == "supplier_id":
            continue
        if f.coerce(f.present(v), for_write=True) != v:
            raise ApprovalError(f"Value for '{f.name}' failed re-validation")
    return cols


def _resolve_refs(cols: dict[str, Any], ids: dict[str, int]) -> dict[str, Any]:
    out = {}
    for c, v in cols.items():
        m = REF_RE.match(v) if isinstance(v, str) else None
        if m:
            if m.group(1) not in ids:
                raise ApprovalError(f"Unresolved reference {v}")
            v = ids[m.group(1)]
        out[c] = v
    return out


def _apply_update(conn: sqlite3.Connection, spec: EntitySpec, record_id: int, ch: dict[str, Any], now: str,
                  actor: Principal, approval_id: str, signer: AuditSigner, ids: dict[str, int]) -> dict[str, Any]:
    cols = _resolve_refs(_validated_cols(spec, ch["after"], allow_refs=True), ids)
    _check_references(conn, cols)
    row = conn.execute(f"SELECT * FROM {spec.table} WHERE {spec.pk_column} = ?", (record_id,)).fetchone()
    if row is None:
        raise Conflict(f"{spec.name} record {record_id} no longer exists")
    version, rebased = ch["expected_version"], False
    if row["version"] != version:
        # Field-level conflict detection (F-L3): proceed only if every field this change touches
        # still holds exactly the value the human reviewed.
        if "record_ref" not in ch and all(row[c] == v for c, v in ch["before"].items()):
            version, rebased = row["version"], True
        else:
            raise Conflict(f"{spec.name} record {record_id} was modified after this request was created "
                           f"(expected version {ch['expected_version']}, found {row['version']}, "
                           "and the reviewed fields changed)")
    sets = ", ".join(f"{c} = ?" for c in cols)
    cur = conn.execute(f"UPDATE {spec.table} SET {sets}, version = version + 1, updated_at = ? "
                       f"WHERE {spec.pk_column} = ? AND version = ?", [*cols.values(), now, record_id, version])
    if cur.rowcount != 1:
        raise Conflict(f"Concurrent modification detected on {spec.name} {record_id}")
    append_audit(conn, signer=signer, actor_user_id=actor.user_id, actor_type="human", action="record.updated",
                 entity=spec.name, entity_id=record_id, approval_id=approval_id,
                 details={"before": ch["before"], "after": cols, "new_version": version + 1,
                          **({"rebased_from_version": ch["expected_version"]} if rebased else {})})
    return {"record_id": record_id, "new_version": version + 1, **({"rebased": True} if rebased else {})}


def _apply_create(conn: sqlite3.Connection, spec: EntitySpec, values: dict[str, Any], now: str, actor: Principal,
                  approval_id: str, signer: AuditSigner, ids: dict[str, int]) -> int:
    cols = _resolve_refs(_validated_cols(spec, values, allow_refs=True), ids)
    _check_references(conn, cols)
    names = [*cols, "created_at", "updated_at"]
    cur = conn.execute(f"INSERT INTO {spec.table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                       [*cols.values(), now, now])
    new_id = int(cur.lastrowid)
    if spec.name == "products":
        conn.execute("INSERT INTO inventory(product_id, quantity_on_hand, reorder_level, reorder_quantity, updated_at) "
                     "VALUES (?, 0, 0, 0, ?)", (new_id, now))
    append_audit(conn, signer=signer, actor_user_id=actor.user_id, actor_type="human", action="record.created",
                 entity=spec.name, entity_id=new_id, approval_id=approval_id, details={"values": cols})
    return new_id


def _apply_delete(conn: sqlite3.Connection, spec: EntitySpec, rid: int, ver: int, before: dict[str, Any],
                  actor: Principal, approval_id: str, signer: AuditSigner) -> None:
    row = conn.execute(f"SELECT version FROM {spec.table} WHERE {spec.pk_column} = ?", (rid,)).fetchone()
    if row is None:
        raise Conflict(f"{spec.name} record {rid} no longer exists")
    if row["version"] != ver:
        raise Conflict(f"{spec.name} record {rid} was modified after this request was created")
    conn.execute(f"DELETE FROM {spec.table} WHERE {spec.pk_column} = ? AND version = ?", (rid, ver))
    append_audit(conn, signer=signer, actor_user_id=actor.user_id, actor_type="human", action="record.deleted",
                 entity=spec.name, entity_id=rid, approval_id=approval_id, details={"before": before})


def _execute(conn: sqlite3.Connection, payload: dict[str, Any], actor: Principal, approval_id: str,
             signer: AuditSigner) -> dict[str, Any]:
    op = payload["operation"]
    now = iso(utcnow())
    results: list[dict[str, Any]] = []
    if op == "workflow":
        ids: dict[str, int] = {}
        for st in payload["steps"]:
            spec = get_entity(st["entity"])
            if st["op"] not in spec.operations or spec.table is None:
                raise ApprovalError(f"Operation {st['op']} not permitted on {spec.name}")
            if st["op"] == "create":
                new_id = _apply_create(conn, spec, st["values"], now, actor, approval_id, signer, ids)
                if st.get("ref"):
                    ids[st["ref"]] = new_id
                results.append({"entity": spec.name, "record_id": new_id, "created": True})
            elif st["op"] == "update":
                rid = ids[st["record_ref"]] if "record_ref" in st else st["record_id"]
                results.append({"entity": spec.name, **_apply_update(conn, spec, rid, st, now, actor, approval_id,
                                                                    signer, ids)})
            else:
                _apply_delete(conn, spec, st["record_id"], st["expected_version"], st["before"], actor, approval_id,
                              signer)
                results.append({"entity": spec.name, "record_id": st["record_id"], "deleted": True})
        return {"records": results}
    spec = get_entity(payload["entity"])
    base_op = "update" if op == "bulk_update" else op
    if base_op not in spec.operations or spec.table is None:
        raise ApprovalError(f"Operation {op} not permitted on {spec.name}")
    if base_op == "update":
        changes = payload["changes"]
        if not 1 <= len(changes) <= MAX_BULK:
            raise ApprovalError("Invalid change set size")
        for ch in changes:
            results.append(_apply_update(conn, spec, ch["record_id"], ch, now, actor, approval_id, signer, {}))
    elif base_op == "create":
        results.append({"record_id": _apply_create(conn, spec, payload["values"], now, actor, approval_id, signer, {}),
                        "new_version": 1})
    elif base_op == "delete":
        _apply_delete(conn, spec, payload["record_id"], payload["expected_version"], payload["before"], actor,
                      approval_id, signer)
        results.append({"record_id": payload["record_id"], "deleted": True})
    else:
        raise ApprovalError(f"Unknown operation {op}")
    return {"records": results}


def _involves_delete(row: sqlite3.Row) -> bool:
    if row["operation"] == "delete":
        return True
    if row["operation"] == "workflow":
        return any(s.get("op") == "delete" for s in json.loads(row["payload_json"]).get("steps", []))
    return False


def decide(conn: sqlite3.Connection, principal: Principal, approval_id: str, *, decision: Literal["approve", "reject"],
           confirmed_payload_hash: str, note: str | None, ctx: DecisionContext) -> dict[str, Any]:
    if decision not in ("approve", "reject"):
        raise ValidationFailed("decision must be 'approve' or 'reject'")
    note = (note or "").strip()[:1000] or None
    signer = ctx.signer
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM approval_requests WHERE id = ?", (str(approval_id)[:64],)).fetchone()
        if row is None or not can_view_request(principal, row["requested_by"], bool(row["requires_second_approver"])):
            raise NotFound("Approval request not found")
        if not can_decide(principal, row["requested_by"], row["operation"], decision=decision,
                          requires_second_approver=bool(row["requires_second_approver"]),
                          involves_delete=_involves_delete(row)):
            append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="human",
                         action="approval.denied", entity=row["entity"], approval_id=row["id"],
                         details={"reason": "insufficient permission or separation of duties",
                                  "decision": decision})
            conn.execute("COMMIT")
            raise PermissionDenied("You are not permitted to decide this request"
                                   + (" (a different approver is required)" if row["requires_second_approver"]
                                      and row["requested_by"] == principal.user_id else ""))
        if row["status"] != "pending":
            raise ApprovalError(f"Request is already {row['status']}; it cannot be decided again")
        now = utcnow()
        if parse_iso(row["expires_at"]) <= now:
            conn.execute("UPDATE approval_requests SET status='expired' WHERE id=? AND status='pending'", (row["id"],))
            append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="system",
                         action="approval.expired", entity=row["entity"], approval_id=row["id"])
            conn.execute("COMMIT")
            raise ApprovalError("Approval request has expired; ask the assistant to propose it again")
        try:
            payload = _verify_integrity(row, ctx.approval_key)
        except ApprovalError as exc:
            conn.execute("UPDATE approval_requests SET status='failed', error=?, decided_by=?, decided_at=? "
                         "WHERE id=? AND status='pending'", (exc.message, principal.user_id, iso(now), row["id"]))
            append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="system",
                         action="approval.integrity_failure", entity=row["entity"], approval_id=row["id"],
                         details={"error": exc.message})
            conn.execute("COMMIT")
            raise
        if not hmac.compare_digest(str(confirmed_payload_hash or ""), row["payload_hash"]):
            raise ApprovalError("The confirmed change set does not match this request. Reload and review it again.")

        if decision == "reject":
            conn.execute("UPDATE approval_requests SET status='rejected', decided_by=?, decided_at=?, decision_note=? "
                         "WHERE id=? AND status='pending'", (principal.user_id, iso(now), note, row["id"]))
            append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="human",
                         action="approval.rejected", entity=row["entity"], approval_id=row["id"],
                         details={"note": note, "withdrawn_by_requester": principal.user_id == row["requested_by"]})
            conn.execute("COMMIT")
            return {"approval_id": row["id"], "status": "rejected"}

        conn.execute("SAVEPOINT apply_change")
        try:
            result = _execute(conn, payload, principal, row["id"], signer)
        except (Conflict, ApprovalError, ValidationFailed, NotFound, KeyError, sqlite3.IntegrityError) as exc:
            conn.execute("ROLLBACK TO apply_change")
            conn.execute("RELEASE apply_change")
            msg = exc.message if hasattr(exc, "message") else f"Database constraint violated: {exc}"
            conn.execute("UPDATE approval_requests SET status='failed', decided_by=?, decided_at=?, decision_note=?, "
                         "error=? WHERE id=? AND status='pending'",
                         (principal.user_id, iso(now), note, msg, row["id"]))
            append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="system",
                         action="approval.execution_failed", entity=row["entity"], approval_id=row["id"],
                         details={"error": msg, "rolled_back": True})
            conn.execute("COMMIT")
            raise Conflict(f"Change was not applied and has been rolled back: {msg}") from exc
        conn.execute("RELEASE apply_change")
        cur = conn.execute(
            "UPDATE approval_requests SET status='executed', decided_by=?, decided_at=?, decision_note=?, "
            "executed_at=?, result_json=? WHERE id=? AND status='pending'",
            (principal.user_id, iso(now), note, iso(utcnow()), canonical_json(result), row["id"]))
        if cur.rowcount != 1:
            raise ApprovalError("Request state changed concurrently")
        append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="human",
                     action="approval.executed", entity=row["entity"], approval_id=row["id"],
                     details={"operation": row["operation"], "records": len(result["records"]), "note": note,
                              "second_approver": principal.user_id != row["requested_by"]})
        conn.execute("COMMIT")
        return {"approval_id": row["id"], "status": "executed", "result": result}
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ------------------------------------------------------------------ reading --
def expire_stale(conn: sqlite3.Connection, signer: AuditSigner) -> int:
    now = iso(utcnow())
    conn.execute("BEGIN IMMEDIATE")
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM approval_requests WHERE status='pending' AND expires_at <= ?", (now,))]
        for i in ids:
            conn.execute("UPDATE approval_requests SET status='expired' WHERE id=? AND status='pending'", (i,))
            append_audit(conn, signer=signer, actor_user_id=None, actor_type="system", action="approval.expired",
                         entity="approval_requests", approval_id=i)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return len(ids)


def _visible_where(principal: Principal) -> tuple[str, list[Any]]:
    if principal.has(VIEW_ALL_APPROVALS):
        return "1=1", []
    from app.security.rbac import APPROVE_PEER
    if principal.has(APPROVE_PEER):
        return "(requested_by = ? OR requires_second_approver = 1)", [principal.user_id]
    return "requested_by = ?", [principal.user_id]


def _row_view(conn: sqlite3.Connection, row: sqlite3.Row, principal: Principal, approval_key: str | None = None,
              live: bool = False) -> dict[str, Any]:
    names = {r[0]: r[1] for r in conn.execute("SELECT id, full_name FROM users WHERE id IN (?, ?)",
                                               (row["requested_by"], row["decided_by"] or -1))}
    second = bool(row["requires_second_approver"])
    kw = {"requires_second_approver": second, "involves_delete": _involves_delete(row)}
    view = {
        "id": row["id"], "status": row["status"], "operation": row["operation"], "entity": row["entity"],
        "summary": row["summary"], "reason": row["reason"], "conversation_id": row["conversation_id"],
        "requested_by": row["requested_by"], "requested_by_name": names.get(row["requested_by"]),
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "decided_by_name": names.get(row["decided_by"]), "decided_at": row["decided_at"],
        "decision_note": row["decision_note"], "executed_at": row["executed_at"], "error": row["error"],
        "payload_hash": row["payload_hash"], "preview": json.loads(row["preview_json"]),
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "sealed": bool(row["signature"]), "requires_second_approver": second,
        "is_requester": row["requested_by"] == principal.user_id,
        "can_approve": row["status"] == "pending" and bool(row["signature"])
        and can_decide(principal, row["requested_by"], row["operation"], decision="approve", **kw),
        "can_reject": row["status"] == "pending"
        and can_decide(principal, row["requested_by"], row["operation"], decision="reject", **kw),
    }
    view["can_decide"] = view["can_approve"] or view["can_reject"]
    if live and approval_key is not None:
        view["live_check"] = live_check(conn, row, approval_key)
    return view


def live_check(conn: sqlite3.Connection, row: sqlite3.Row, approval_key: str) -> dict[str, Any]:
    """Re-derive the diff from the *signed payload* and compare with current DB state."""
    try:
        payload = _verify_integrity(row, approval_key)
    except ApprovalError as exc:
        return {"integrity_ok": False, "error": exc.message, "stale_records": [], "rebasable_records": []}
    stale, rebasable = [], []

    def check(spec: EntitySpec, rid: int, ver: int, before: dict[str, Any] | None) -> None:
        r = conn.execute(f"SELECT * FROM {spec.table} WHERE {spec.pk_column}=?", (rid,)).fetchone()
        if r is None:
            stale.append(rid)
        elif r["version"] != ver:
            if before is not None and all(r[c] == v for c, v in before.items()):
                rebasable.append(rid)
            else:
                stale.append(rid)

    op = payload["operation"]
    if op in ("update", "bulk_update"):
        spec = get_entity(payload["entity"])
        for ch in payload["changes"]:
            check(spec, ch["record_id"], ch["expected_version"], ch["before"])
    elif op == "delete":
        check(get_entity(payload["entity"]), payload["record_id"], payload["expected_version"], None)
    elif op == "workflow":
        for st in payload["steps"]:
            if st["op"] in ("update", "delete") and "record_id" in st:
                check(get_entity(st["entity"]), st["record_id"], st["expected_version"],
                      st.get("before") if st["op"] == "update" else None)
    return {"integrity_ok": True, "stale_records": stale, "rebasable_records": rebasable}


def list_approvals(conn: sqlite3.Connection, principal: Principal, status: str | None = None,
                   limit: int = 100) -> list[dict[str, Any]]:
    where, params = _visible_where(principal)
    clauses, all_params = [where], list(params)
    if status:
        clauses.append("status = ?")
        all_params.append(status[:20])
    rows = conn.execute(f"SELECT * FROM approval_requests WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?",
                        [*all_params, max(1, min(limit, 500))]).fetchall()
    return [_row_view(conn, r, principal) for r in rows]


def pending_visible_count(conn: sqlite3.Connection, principal: Principal) -> int:
    where, params = _visible_where(principal)
    return conn.execute(f"SELECT COUNT(*) FROM approval_requests WHERE {where} AND status='pending' AND expires_at > ?",
                        [*params, iso(utcnow())]).fetchone()[0]


def get_approval(conn: sqlite3.Connection, principal: Principal, approval_id: str, approval_key: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM approval_requests WHERE id = ?", (str(approval_id)[:64],)).fetchone()
    if row is None or not can_view_request(principal, row["requested_by"], bool(row["requires_second_approver"])):
        raise NotFound("Approval request not found")
    return _row_view(conn, row, principal, approval_key, live=True)


def approval_status_for_ai(conn: sqlite3.Connection, principal: Principal, approval_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT id, status, summary, created_at, expires_at, decided_at, error, requested_by, "
                       "requires_second_approver FROM approval_requests WHERE id = ?", (str(approval_id)[:64],)).fetchone()
    if row is None or not can_view_request(principal, row["requested_by"], bool(row["requires_second_approver"])):
        raise NotFound("Approval request not found")
    return {k: row[k] for k in ("id", "status", "summary", "created_at", "expires_at", "decided_at", "error")}


__all__ = ["ProposalContext", "DecisionContext", "propose_update", "propose_create", "propose_delete",
           "propose_price_adjustment", "propose_workflow", "seal", "decide", "expire_stale", "list_approvals",
           "get_approval", "approval_status_for_ai", "payload_hash", "pending_visible_count", "DELETE_RECORDS"]
