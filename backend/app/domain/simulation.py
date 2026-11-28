"""What-if simulations. Pure reads: nothing here writes to the database."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.core.errors import ValidationFailed
from app.core.util import apply_percent, from_cents, today


def resolve_product_ids(conn: sqlite3.Connection, product_ids: list[int] | None, category: str | None,
                        active_only: bool = True) -> list[int]:
    if product_ids:
        ids = sorted({int(i) for i in product_ids})[:500]
        found = {r[0] for r in conn.execute(
            f"SELECT id FROM products WHERE id IN ({','.join('?' * len(ids))})", ids)}
        missing = [i for i in ids if i not in found]
        if missing:
            raise ValidationFailed(f"Unknown product ids: {missing[:20]}")
        return ids
    if category:
        rows = conn.execute(
            "SELECT id FROM products WHERE category = ? " + ("AND is_active=1 " if active_only else "") + "ORDER BY id",
            (str(category)[:60],)).fetchall()
        if not rows:
            raise ValidationFailed(f"No {'active ' if active_only else ''}products in category '{category}'")
        return [r[0] for r in rows]
    raise ValidationFailed("Provide product_ids or category")


def simulate_price_change(conn: sqlite3.Connection, percent: float, product_ids: list[int] | None = None,
                          category: str | None = None, price_elasticity: float = 0.0, lookback_days: int = 90,
                          as_of: date | None = None) -> dict[str, Any]:
    pct = Decimal(str(percent))
    if not Decimal(-90) <= pct <= Decimal(200):
        raise ValidationFailed("percent must be between -90 and 200")
    if not -5.0 <= price_elasticity <= 0.0:
        raise ValidationFailed("price_elasticity must be between -5 and 0 (0 = demand unchanged)")
    lookback_days = max(7, min(int(lookback_days), 365))
    ids = resolve_product_ids(conn, product_ids, category)
    t = as_of or today()
    since = (t - timedelta(days=lookback_days)).isoformat()
    rows = conn.execute(
        f"""SELECT p.id, p.sku, p.name, p.unit_price_cents, p.unit_cost_cents,
                   COALESCE((SELECT SUM(oi.quantity) FROM order_items oi JOIN orders o ON o.id=oi.order_id
                             WHERE oi.product_id=p.id AND o.status!='cancelled' AND o.order_date BETWEEN ? AND ?),0) AS units
            FROM products p WHERE p.id IN ({','.join('?' * len(ids))}) ORDER BY p.id""",
        [since, t.isoformat(), *ids]).fetchall()
    volume_factor = 1 + float(price_elasticity) * float(pct) / 100
    items, tot = [], {"rev0": 0, "rev1": 0, "gp0": 0, "gp1": 0}
    for r in rows:
        new_price = apply_percent(r["unit_price_cents"], pct)
        units0 = r["units"]
        units1 = max(0.0, units0 * volume_factor)
        rev0, rev1 = units0 * r["unit_price_cents"], units1 * new_price
        gp0, gp1 = units0 * (r["unit_price_cents"] - r["unit_cost_cents"]), units1 * (new_price - r["unit_cost_cents"])
        tot["rev0"] += rev0
        tot["rev1"] += rev1
        tot["gp0"] += gp0
        tot["gp1"] += gp1
        items.append({
            "product_id": r["id"], "sku": r["sku"], "name": r["name"],
            "current_price": from_cents(r["unit_price_cents"]), "new_price": from_cents(new_price),
            "unit_cost": from_cents(r["unit_cost_cents"]),
            "new_margin_pct": round((new_price - r["unit_cost_cents"]) * 100 / new_price, 2) if new_price else None,
            "units_sold_lookback": units0,
            "projected_revenue_change": from_cents(round(rev1 - rev0)),
            "projected_gross_profit_change": from_cents(round(gp1 - gp0)),
        })
    annual = 365 / lookback_days
    return {
        "simulation": "price_change", "writes_performed": False,
        "percent": float(pct), "products_affected": len(items),
        "assumptions": {
            "lookback_days": lookback_days,
            "price_elasticity": price_elasticity,
            "volume_change_pct": round((volume_factor - 1) * 100, 2),
            "basis": "Historical unit sales in the lookback window are used as the demand baseline. "
                     "Elasticity 0 assumes demand is unaffected by price (an optimistic upper bound for increases).",
        },
        "lookback_totals": {
            "revenue_before": from_cents(round(tot["rev0"])), "revenue_after": from_cents(round(tot["rev1"])),
            "gross_profit_before": from_cents(round(tot["gp0"])), "gross_profit_after": from_cents(round(tot["gp1"])),
        },
        "annualized_estimate": {
            "revenue_change": from_cents(round((tot["rev1"] - tot["rev0"]) * annual)),
            "gross_profit_change": from_cents(round((tot["gp1"] - tot["gp0"]) * annual)),
        },
        "products": items,
    }


def simulate_restock(conn: sqlite3.Connection, product_ids: list[int] | None = None,
                     quantities: dict[str, int] | None = None, as_of: date | None = None) -> dict[str, Any]:
    """Cost / inventory-value impact of restocking. Defaults to all low-stock products with
    their reorder_quantity; explicit quantities override per product id."""
    if product_ids:
        ids = resolve_product_ids(conn, product_ids, None, active_only=False)
    else:
        ids = [r[0] for r in conn.execute(
            "SELECT p.id FROM products p JOIN inventory inv ON inv.product_id=p.id "
            "WHERE inv.quantity_on_hand <= inv.reorder_level AND p.is_active=1")]
    if not ids:
        return {"simulation": "restock", "writes_performed": False, "products": [], "total_cost": 0.0,
                "note": "No products require restocking."}
    qmap = {int(k): int(v) for k, v in (quantities or {}).items()}
    if any(v <= 0 or v > 1_000_000 for v in qmap.values()):
        raise ValidationFailed("quantities must be between 1 and 1,000,000")
    rows = conn.execute(
        f"""SELECT p.id, p.name, p.sku, p.unit_cost_cents, s.name AS supplier, s.payment_terms_days,
                   inv.quantity_on_hand, inv.reorder_level, inv.reorder_quantity
            FROM products p JOIN inventory inv ON inv.product_id=p.id LEFT JOIN suppliers s ON s.id=p.supplier_id
            WHERE p.id IN ({','.join('?' * len(ids))})""", ids).fetchall()
    items, by_supplier, total = [], {}, 0
    for r in rows:
        q = qmap.get(r["id"], r["reorder_quantity"])
        cost = q * r["unit_cost_cents"]
        total += cost
        sup = r["supplier"] or "Unassigned"
        by_supplier.setdefault(sup, {"supplier": sup, "cost": 0, "payment_terms_days": r["payment_terms_days"], "lines": 0})
        by_supplier[sup]["cost"] += cost
        by_supplier[sup]["lines"] += 1
        items.append({"product_id": r["id"], "sku": r["sku"], "name": r["name"], "order_quantity": q,
                      "quantity_before": r["quantity_on_hand"], "quantity_after": r["quantity_on_hand"] + q,
                      "reorder_level": r["reorder_level"], "line_cost": from_cents(cost)})
    t = as_of or today()
    cash_30d = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM payments WHERE payment_date > ?",
                            ((t - timedelta(days=30)).isoformat(),)).fetchone()[0]
    return {
        "simulation": "restock", "writes_performed": False,
        "total_cost": from_cents(total),
        "inventory_value_increase": from_cents(total),
        "cost_as_pct_of_last_30d_cash_collected": round(total * 100 / cash_30d, 1) if cash_30d else None,
        "by_supplier": [{**v, "cost": from_cents(v["cost"])} for v in by_supplier.values()],
        "products": items,
    }
