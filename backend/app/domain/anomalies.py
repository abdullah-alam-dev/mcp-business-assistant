"""Transparent anomaly detection: robust statistics + explicit business rules.

Each finding includes the method, the threshold and the evidence numbers, so the
assistant can explain *why* something is unusual without inventing reasons.
Statistical method: modified z-score  M = 0.6745 * (x - median) / MAD  (Iglewicz & Hoaglin);
|M| > 3.5 is the conventional outlier threshold.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from datetime import date, timedelta
from typing import Any, Literal

from app.core.util import from_cents, today

Sensitivity = Literal["low", "medium", "high"]
_Z_THRESHOLD = {"low": 5.0, "medium": 3.5, "high": 2.5}
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


def modified_z(x: float, median: float, mad: float) -> float | None:
    if mad == 0:
        return None
    return 0.6745 * (x - median) / mad


def _mad(values: list[float]) -> tuple[float, float]:
    med = statistics.median(values)
    return med, statistics.median([abs(v - med) for v in values])


def detect_anomalies(conn: sqlite3.Connection, lookback_days: int = 60, sensitivity: Sensitivity = "medium",
                     as_of: date | None = None, max_results: int = 50) -> dict[str, Any]:
    t = as_of or today()
    lookback_days = max(1, min(int(lookback_days), 730))
    since = (t - timedelta(days=lookback_days)).isoformat()
    baseline_since = (t - timedelta(days=365 + lookback_days)).isoformat()
    z_thr = _Z_THRESHOLD[sensitivity]
    findings: list[dict[str, Any]] = []

    # 1. Expense outliers per category (robust z-score vs trailing baseline).
    cats = conn.execute("SELECT DISTINCT category FROM expenses").fetchall()
    for (cat,) in cats:
        base = [r[0] for r in conn.execute(
            "SELECT amount_cents FROM expenses WHERE category=? AND expense_date >= ? AND expense_date <= ?",
            (cat, baseline_since, t.isoformat()))]
        if len(base) < 8:
            continue
        # Expenses are multiplicative (log-normal): score on log(amount) so ordinary right-tail
        # variation is not flagged, while a 10x+ jump still is. Require >= 3x the median as well.
        logs = [math.log(v) for v in base if v > 0]
        lmed, lmad = _mad(logs)
        med = math.exp(lmed)
        mad = statistics.median([abs(v - med) for v in base])
        for r in conn.execute(
                "SELECT id, expense_date, description, vendor, amount_cents FROM expenses "
                "WHERE category=? AND expense_date BETWEEN ? AND ?", (cat, since, t.isoformat())):
            z = modified_z(math.log(r["amount_cents"]), lmed, lmad) if lmad > 0 else None
            if z is not None and z > z_thr and r["amount_cents"] >= 3 * med:
                findings.append({
                    "type": "expense_outlier", "severity": "high" if z > z_thr * 2 else "medium",
                    "entity": "expenses", "record_id": r["id"], "date": r["expense_date"],
                    "summary": f"{cat} expense of {from_cents(r['amount_cents']):,.2f} is far above the typical "
                               f"{cat} entry ({from_cents(int(med)):,.2f} median).",
                    "evidence": {"amount": from_cents(r["amount_cents"]), "category_median": from_cents(int(med)),
                                 "category_mad": from_cents(int(mad)), "modified_z_score": round(z, 2),
                                 "threshold": z_thr, "baseline_sample_size": len(base),
                                 "description_untrusted": r["description"], "vendor": r["vendor"]},
                    "method": "Modified z-score of log(amount) vs. trailing 12-month category baseline; >= 3x median",
                })

    # 2+3. Duplicate payments / overpayments. A pair of equal payments is only a *duplicate* when the
    # invoice ends up overpaid by at least that amount - legitimate split payments (e.g. 50/50) that
    # sum to the invoice total are NOT flagged (F-M4).
    overpaid = {r["id"]: r for r in conn.execute(
        """SELECT i.id, i.invoice_number, c.name, i.total_cents, SUM(p.amount_cents) AS paid, MAX(p.payment_date) AS last
           FROM invoices i JOIN payments p ON p.invoice_id=i.id JOIN customers c ON c.id=i.customer_id
           GROUP BY i.id HAVING paid > i.total_cents AND last >= ?""", (since,))}
    dup_invoices: set[int] = set()
    for r in conn.execute(
            """SELECT a.id AS a_id, b.id AS b_id, a.invoice_id, i.invoice_number, c.name, a.amount_cents,
                      a.payment_date AS a_date, b.payment_date AS b_date
               FROM payments a JOIN payments b ON a.invoice_id=b.invoice_id AND a.amount_cents=b.amount_cents AND a.id<b.id
               JOIN invoices i ON i.id=a.invoice_id JOIN customers c ON c.id=a.customer_id
               WHERE abs(julianday(a.payment_date)-julianday(b.payment_date)) <= 3 AND b.payment_date >= ?""", (since,)):
        ov = overpaid.get(r["invoice_id"])
        if ov is None or ov["paid"] - ov["total_cents"] < r["amount_cents"]:
            continue
        dup_invoices.add(r["invoice_id"])
        findings.append({
            "type": "possible_duplicate_payment", "severity": "high", "entity": "payments", "record_id": r["b_id"],
            "date": r["b_date"],
            "summary": f"Two identical payments of {from_cents(r['amount_cents']):,.2f} on invoice {r['invoice_number']} "
                       f"({r['name']}) within 3 days, leaving the invoice overpaid by "
                       f"{from_cents(ov['paid'] - ov['total_cents']):,.2f}.",
            "evidence": {"payment_ids": [r["a_id"], r["b_id"]], "dates": [r["a_date"], r["b_date"]],
                         "amount": from_cents(r["amount_cents"]), "invoice_id": r["invoice_id"],
                         "invoice_total": from_cents(ov["total_cents"]), "total_paid": from_cents(ov["paid"])},
            "method": "Rule: same invoice, same amount, <= 3 days apart AND invoice overpaid by >= that amount",
        })
    for inv_id, r in overpaid.items():
        if inv_id in dup_invoices:
            continue
        findings.append({
            "type": "overpaid_invoice", "severity": "medium", "entity": "invoices", "record_id": r["id"], "date": r["last"],
            "summary": f"Invoice {r['invoice_number']} ({r['name']}) received {from_cents(r['paid'] - r['total_cents']):,.2f} "
                       "more than its total.",
            "evidence": {"invoice_total": from_cents(r["total_cents"]), "total_paid": from_cents(r["paid"])},
            "method": "Rule: sum(payments) > invoice total",
        })

    # 4. Duplicate expenses: same vendor & amount within 2 days.
    for r in conn.execute(
            """SELECT a.id AS a_id, b.id AS b_id, a.vendor, a.amount_cents, a.expense_date AS a_date, b.expense_date AS b_date,
                      a.category
               FROM expenses a JOIN expenses b ON a.vendor=b.vendor AND a.amount_cents=b.amount_cents AND a.id<b.id
                    AND a.category=b.category AND lower(trim(a.description))=lower(trim(b.description))
               WHERE a.vendor IS NOT NULL AND abs(julianday(a.expense_date)-julianday(b.expense_date)) <= 2
                 AND b.expense_date >= ? AND a.category NOT IN ('Rent','Payroll')""", (since,)):
        findings.append({
            "type": "possible_duplicate_expense", "severity": "medium", "entity": "expenses", "record_id": r["b_id"],
            "date": r["b_date"],
            "summary": f"Two {r['category']} expenses of {from_cents(r['amount_cents']):,.2f} to '{r['vendor']}' within 2 days.",
            "evidence": {"expense_ids": [r["a_id"], r["b_id"]], "dates": [r["a_date"], r["b_date"]],
                         "amount": from_cents(r["amount_cents"])},
            "method": "Rule: same vendor, category, description and amount, <= 2 days apart",
        })

    # 5. Unusually high order discounts (robust z on discount %).
    disc = [(r["id"], r["order_number"], r["name"], r["order_date"], r["discount_cents"], r["subtotal_cents"])
            for r in conn.execute(
                """SELECT o.id, o.order_number, c.name, o.order_date, o.discount_cents, o.subtotal_cents
                   FROM orders o JOIN customers c ON c.id=o.customer_id WHERE o.subtotal_cents > 0 AND o.order_date >= ?""",
                (baseline_since,))]
    pcts = [d[4] * 100.0 / d[5] for d in disc]
    if len(pcts) >= 20:
        med, mad = _mad(pcts)
        for (oid, num, name, odate, dc, sub), pct in zip(disc, pcts):
            if odate < since:
                continue
            z = modified_z(pct, med, mad) if mad else None
            if pct >= 25 or (z is not None and z > z_thr * 1.5 and pct >= 10):
                findings.append({
                    "type": "unusual_discount", "severity": "high" if pct >= 35 else "medium", "entity": "orders",
                    "record_id": oid, "date": odate,
                    "summary": f"Order {num} ({name}) carries a {pct:.1f}% discount (typical: {med:.1f}%).",
                    "evidence": {"discount": from_cents(dc), "subtotal": from_cents(sub), "discount_pct": round(pct, 2),
                                 "median_discount_pct": round(med, 2),
                                 "modified_z_score": round(z, 2) if z is not None else None},
                    "method": "Rule: discount >= 25%, or modified z-score above threshold",
                })

    # 6. Sales below cost.
    for r in conn.execute(
            """SELECT oi.id, o.id AS order_id, o.order_number, o.order_date, pr.name, oi.unit_price_cents, oi.unit_cost_cents, oi.quantity
               FROM order_items oi JOIN orders o ON o.id=oi.order_id JOIN products pr ON pr.id=oi.product_id
               WHERE oi.unit_price_cents < oi.unit_cost_cents AND o.order_date >= ?""", (since,)):
        findings.append({
            "type": "sold_below_cost", "severity": "medium", "entity": "orders", "record_id": r["order_id"],
            "date": r["order_date"],
            "summary": f"{r['name']} sold at {from_cents(r['unit_price_cents']):,.2f}, below unit cost "
                       f"{from_cents(r['unit_cost_cents']):,.2f}, on order {r['order_number']}.",
            "evidence": {"order_item_id": r["id"], "quantity": r["quantity"],
                         "loss": from_cents((r["unit_cost_cents"] - r["unit_price_cents"]) * r["quantity"])},
            "method": "Rule: unit price < unit cost",
        })

    # 7. Customer order spikes (F-M5): robust z-score of log(order total) against the customer's OWN
    # prior orders (>= 8), requiring >= 5x the prior median and >= 10,000; at most one finding per
    # customer (the most extreme), so large-but-normal ordering does not flood results.
    best: dict[int, dict[str, Any]] = {}
    spike_thr = {"low": 5.0, "medium": 3.5, "high": 2.5}[sensitivity]
    # Scale-free floor: the order must also be large for THIS business (>= its 90th-percentile order),
    # so small customers' normal fluctuations are ignored regardless of currency/price level.
    all_totals = sorted(r[0] for r in conn.execute(
        "SELECT total_cents FROM orders WHERE status!='cancelled' AND total_cents > 0 AND order_date >= ?",
        (baseline_since,)))
    p90 = all_totals[int(len(all_totals) * 0.9)] if len(all_totals) >= 20 else 0
    # Set-based: ONE ordered scan of all orders (customer, date, id) replaces a history query per order;
    # each order is compared with exactly the same "prior orders" set as before.
    history: dict[int, list[int]] = {}
    for r in conn.execute(
            """SELECT o.id, o.order_number, o.order_date, o.total_cents, o.customer_id, c.name
               FROM orders o JOIN customers c ON c.id=o.customer_id
               WHERE o.status!='cancelled' AND o.total_cents > 0 AND o.order_date <= ?
               ORDER BY o.customer_id, o.order_date, o.id""", (t.isoformat(),)):
        prior = history.setdefault(r["customer_id"], [])
        hist = list(prior)
        prior.append(r["total_cents"])
        if r["order_date"] < since or len(hist) < 8:
            continue
        logs = [math.log(v) for v in hist]
        med, mad = _mad(logs)
        z = modified_z(math.log(r["total_cents"]), med, mad)
        ratio = r["total_cents"] / math.exp(med)
        unprecedented = r["total_cents"] >= 4 * max(hist)
        statistical = z is not None and z > spike_thr and ratio >= 5
        if not (statistical or unprecedented) or r["total_cents"] < p90:
            continue
        cur = best.get(r["customer_id"])
        z = z if z is not None else 0.0
        if cur is None or z > cur["evidence"]["modified_z_score"]:
            best[r["customer_id"]] = {
                "type": "customer_order_spike", "severity": "low", "entity": "orders", "record_id": r["id"],
                "date": r["order_date"],
                "summary": f"Order {r['order_number']} from {r['name']} ({from_cents(r['total_cents']):,.2f}) is "
                           f"{ratio:.1f}x that customer's typical prior order.",
                "evidence": {"order_total": from_cents(r["total_cents"]),
                             "customer_median_prior_order": from_cents(int(math.exp(med))),
                             "customer_largest_prior_order": from_cents(max(hist)),
                             "prior_orders": len(hist), "modified_z_score": round(z, 2), "threshold": spike_thr},
                "method": "Modified z-score of log(order total) vs the customer's prior orders; >=5x median and >= the business-wide 90th-percentile order",
            }
    findings.extend(best.values())

    # 8. Products priced below cost (catalog integrity).
    for r in conn.execute("SELECT id, sku, name, unit_price_cents, unit_cost_cents FROM products "
                          "WHERE is_active=1 AND unit_price_cents < unit_cost_cents"):
        findings.append({
            "type": "negative_margin_product", "severity": "medium", "entity": "products", "record_id": r["id"], "date": None,
            "summary": f"{r['name']} ({r['sku']}) is priced at {from_cents(r['unit_price_cents']):,.2f}, below its cost "
                       f"{from_cents(r['unit_cost_cents']):,.2f}.",
            "evidence": {"unit_price": from_cents(r["unit_price_cents"]), "unit_cost": from_cents(r["unit_cost_cents"])},
            "method": "Rule: active product with price < cost",
        })

    findings.sort(key=lambda f: f["date"] or "", reverse=True)
    findings.sort(key=lambda f: _SEVERITY_RANK[f["severity"]])
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["type"]] = counts.get(f["type"], 0) + 1
    return {
        "as_of": t.isoformat(), "lookback_days": lookback_days, "sensitivity": sensitivity,
        "total_findings": len(findings), "counts_by_type": counts,
        "findings": findings[: max(1, min(int(max_results), 200))],
        "disclaimer": "Findings are statistical or rule-based signals that warrant review; they are not proof of error or fraud.",
    }
