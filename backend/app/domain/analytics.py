"""Business analytics computed directly from the database.

Accounting definitions (documented in docs/ and returned with results):
* Revenue          = sum of non-void invoice totals, by invoice issue_date (accrual basis).
* COGS             = sum(quantity x unit_cost at time of sale) of order lines on those invoices.
* Gross profit     = Revenue - COGS.
* Operating expenses = sum of `expenses` rows by expense_date.
* Net operating profit = Gross profit - Operating expenses.
* Cash collected   = sum of payments by payment_date.
All arithmetic is done in integer cents and converted for presentation only.
"""

from __future__ import annotations

import calendar
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from app.core.errors import NotFound, ValidationFailed
from app.core.util import from_cents, pct_change, today

PeriodPreset = Literal[
    "this_month", "last_month", "this_quarter", "last_quarter", "year_to_date",
    "last_30_days", "last_90_days", "last_12_months", "custom",
]

DEFINITIONS = {
    "revenue": "Sum of non-void invoice totals by issue date (accrual basis)",
    "cogs": "Quantity x unit cost captured at time of sale, for invoiced orders",
    "gross_profit": "Revenue - COGS",
    "operating_expenses": "Sum of recorded operating expenses by expense date",
    "net_operating_profit": "Gross profit - operating expenses",
    "cash_collected": "Sum of customer payments by payment date",
}


@dataclass(frozen=True)
class Period:
    start: date
    end: date  # inclusive

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def as_dict(self) -> dict[str, Any]:
        return {"start_date": self.start.isoformat(), "end_date": self.end.isoformat(), "days": self.days}


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def resolve_period(preset: PeriodPreset, start_date: str | None = None, end_date: str | None = None,
                   as_of: date | None = None) -> Period:
    t = as_of or today()
    if preset == "custom":
        if not start_date or not end_date:
            raise ValidationFailed("custom period requires start_date and end_date (YYYY-MM-DD)")
        try:
            s, e = date.fromisoformat(start_date), date.fromisoformat(end_date)
        except ValueError as exc:
            raise ValidationFailed("dates must be YYYY-MM-DD") from exc
        if e < s:
            raise ValidationFailed("end_date must be on or after start_date")
        if (e - s).days > 3660:
            raise ValidationFailed("period may not exceed 10 years")
        return Period(s, e)
    if preset == "this_month":
        return Period(_month_start(t), t)
    if preset == "last_month":
        end = _month_start(t) - timedelta(days=1)
        return Period(_month_start(end), end)
    if preset in ("this_quarter", "last_quarter"):
        q_start = date(t.year, 3 * ((t.month - 1) // 3) + 1, 1)
        if preset == "this_quarter":
            return Period(q_start, t)
        prev_end = q_start - timedelta(days=1)
        return Period(date(prev_end.year, 3 * ((prev_end.month - 1) // 3) + 1, 1), prev_end)
    if preset == "year_to_date":
        return Period(date(t.year, 1, 1), t)
    if preset == "last_30_days":
        return Period(t - timedelta(days=29), t)
    if preset == "last_90_days":
        return Period(t - timedelta(days=89), t)
    if preset == "last_12_months":
        return Period(_add_months(_month_start(t), -11), t)
    raise ValidationFailed(f"unknown period {preset}")


def previous_period(p: Period, mode: Literal["previous_period", "same_period_last_year"] = "previous_period") -> Period:
    if mode == "same_period_last_year":
        return Period(_add_months(p.start, -12), _add_months(p.end, -12))
    # Like-for-like: a partial month (e.g. 1st-17th) compares with the same days of the prior month.
    if p.start.day == 1 and p.days <= 31:
        start = _add_months(p.start, -1)
        last_day_prev = calendar.monthrange(start.year, start.month)[1]
        end = start.replace(day=min(p.end.day, last_day_prev))
        if p.end == p.start.replace(day=calendar.monthrange(p.start.year, p.start.month)[1]):
            end = start.replace(day=last_day_prev)  # full month vs full month
        return Period(start, end)
    return Period(p.start - timedelta(days=p.days), p.start - timedelta(days=1))


# ------------------------------------------------------------- core figures --
def _sum(conn: sqlite3.Connection, sql: str, params: tuple | dict) -> int:
    return int(conn.execute(sql, params).fetchone()[0] or 0)


def financial_figures(conn: sqlite3.Connection, p: Period) -> dict[str, Any]:
    s, e = p.start.isoformat(), p.end.isoformat()
    revenue = _sum(conn, "SELECT SUM(total_cents) FROM invoices WHERE status!='void' AND issue_date BETWEEN ? AND ?", (s, e))
    cogs = _sum(conn, """SELECT SUM(oi.quantity * oi.unit_cost_cents) FROM order_items oi
                         JOIN invoices i ON i.order_id = oi.order_id
                         WHERE i.status!='void' AND i.issue_date BETWEEN ? AND ?""", (s, e))
    opex = _sum(conn, "SELECT SUM(amount_cents) FROM expenses WHERE expense_date BETWEEN ? AND ?", (s, e))
    cash = _sum(conn, "SELECT SUM(amount_cents) FROM payments WHERE payment_date BETWEEN ? AND ?", (s, e))
    invoice_count = _sum(conn, "SELECT COUNT(*) FROM invoices WHERE status!='void' AND issue_date BETWEEN ? AND ?", (s, e))
    by_cat = conn.execute(
        """SELECT category, SUM(amount_cents) AS total, COUNT(*) AS n FROM expenses
           WHERE expense_date BETWEEN ? AND ? GROUP BY category ORDER BY total DESC""", (s, e)).fetchall()
    gross = revenue - cogs
    net = gross - opex
    return {
        "_cents": {"revenue": revenue, "cogs": cogs, "gross_profit": gross, "operating_expenses": opex,
                   "net_operating_profit": net, "cash_collected": cash},
        "revenue": from_cents(revenue),
        "cogs": from_cents(cogs),
        "gross_profit": from_cents(gross),
        "gross_margin_pct": round(gross * 100 / revenue, 2) if revenue else None,
        "operating_expenses": from_cents(opex),
        "net_operating_profit": from_cents(net),
        "net_margin_pct": round(net * 100 / revenue, 2) if revenue else None,
        "cash_collected": from_cents(cash),
        "invoice_count": invoice_count,
        "average_invoice_value": from_cents(revenue // invoice_count) if invoice_count else None,
        "expenses_by_category": [
            {"category": r["category"], "amount": from_cents(r["total"]), "entries": r["n"]} for r in by_cat
        ],
    }


def _strip(fig: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fig.items() if not k.startswith("_")}


def financial_summary(conn: sqlite3.Connection, p: Period) -> dict[str, Any]:
    return {"period": p.as_dict(), "definitions": DEFINITIONS, **_strip(financial_figures(conn, p))}


def monthly_trend(conn: sqlite3.Connection, months: int = 6, as_of: date | None = None,
                  include_current_month: bool = True) -> dict[str, Any]:
    months = max(1, min(int(months), 36))
    t = as_of or today()
    anchor = _month_start(t) if include_current_month else _add_months(_month_start(t), -1)
    rows = []
    for i in range(months - 1, -1, -1):
        ms = _add_months(anchor, -i)
        me = date(ms.year, ms.month, calendar.monthrange(ms.year, ms.month)[1])
        partial = me > t
        fig = financial_figures(conn, Period(ms, min(me, t)))
        c = fig["_cents"]
        rows.append({
            "month": ms.strftime("%Y-%m"), "partial_month": partial,
            "days_covered": (min(me, t) - ms).days + 1,
            "revenue": fig["revenue"], "cogs": fig["cogs"], "gross_profit": fig["gross_profit"],
            "operating_expenses": fig["operating_expenses"], "net_operating_profit": fig["net_operating_profit"],
            "cash_collected": fig["cash_collected"], "invoice_count": fig["invoice_count"],
            "gross_margin_pct": fig["gross_margin_pct"], "_rev": c["revenue"],
        })
    for prev, cur in zip(rows, rows[1:]):
        cur["revenue_change_pct_vs_prior_month"] = pct_change(cur["_rev"], prev["_rev"])
    for r in rows:
        r.pop("_rev")
    complete = [r for r in rows if not r["partial_month"]]
    best = max(complete, key=lambda r: r["revenue"]) if complete else None
    worst = min(complete, key=lambda r: r["revenue"]) if complete else None
    return {
        "months": rows,
        "notes": ["The current month is partial (month-to-date) and is flagged with partial_month=true; "
                  "do not compare it directly with complete months."] if any(r["partial_month"] for r in rows) else [],
        "highest_revenue_month": best and best["month"],
        "lowest_revenue_month": worst and worst["month"],
        "definitions": DEFINITIONS,
    }


def _category_revenue(conn: sqlite3.Connection, p: Period) -> dict[str, dict[str, int]]:
    rows = conn.execute(
        """SELECT pr.category, SUM(oi.line_total_cents) AS rev, SUM(oi.quantity*oi.unit_cost_cents) AS cogs,
                  SUM(oi.quantity) AS units
           FROM order_items oi JOIN invoices i ON i.order_id = oi.order_id
           JOIN products pr ON pr.id = oi.product_id
           WHERE i.status!='void' AND i.issue_date BETWEEN ? AND ? GROUP BY pr.category""",
        (p.start.isoformat(), p.end.isoformat())).fetchall()
    return {r["category"]: {"rev": r["rev"] or 0, "cogs": r["cogs"] or 0, "units": r["units"] or 0} for r in rows}


def explain_profit_change(conn: sqlite3.Connection, current: Period, prior: Period) -> dict[str, Any]:
    """Arithmetic variance decomposition. Drivers are *verified* (exact differences);
    the separate `hypotheses` list is explicitly speculative."""
    a, b = financial_figures(conn, current), financial_figures(conn, prior)
    ca, cb = a["_cents"], b["_cents"]
    d_profit = ca["net_operating_profit"] - cb["net_operating_profit"]
    d_rev, d_cogs, d_opex = ca["revenue"] - cb["revenue"], ca["cogs"] - cb["cogs"], ca["operating_expenses"] - cb["operating_expenses"]

    components = [
        {"component": "revenue", "change": from_cents(d_rev), "profit_impact": from_cents(d_rev)},
        {"component": "cogs", "change": from_cents(d_cogs), "profit_impact": from_cents(-d_cogs)},
        {"component": "operating_expenses", "change": from_cents(d_opex), "profit_impact": from_cents(-d_opex)},
    ]
    cat_a = {x["category"]: x["amount"] for x in a["expenses_by_category"]}
    cat_b = {x["category"]: x["amount"] for x in b["expenses_by_category"]}
    expense_changes = sorted(
        ({"category": c, "current": cat_a.get(c, 0.0), "prior": cat_b.get(c, 0.0),
          "change": round(cat_a.get(c, 0.0) - cat_b.get(c, 0.0), 2),
          "change_pct": pct_change(cat_a.get(c, 0.0), cat_b.get(c, 0.0))}
         for c in set(cat_a) | set(cat_b)),
        key=lambda x: -abs(x["change"]))
    ra, rb = _category_revenue(conn, current), _category_revenue(conn, prior)
    revenue_changes = sorted(
        ({"product_category": c,
          "revenue_current": from_cents(ra.get(c, {}).get("rev", 0)), "revenue_prior": from_cents(rb.get(c, {}).get("rev", 0)),
          "revenue_change": from_cents(ra.get(c, {}).get("rev", 0) - rb.get(c, {}).get("rev", 0)),
          "units_current": ra.get(c, {}).get("units", 0), "units_prior": rb.get(c, {}).get("units", 0)}
         for c in set(ra) | set(rb)),
        key=lambda x: -abs(x["revenue_change"]))

    # Rank verified drivers by absolute profit impact.
    drivers = sorted(components, key=lambda x: -abs(x["profit_impact"]))
    hypotheses: list[str] = []
    top_exp = expense_changes[0] if expense_changes else None
    if top_exp and top_exp["change"] > 0 and (top_exp["change_pct"] or 0) > 25:
        hypotheses.append(
            f"{top_exp['category']} spending rose {top_exp['change_pct']}%; review the individual entries to confirm "
            "whether this is a one-off or recurring cost (use detect_anomalies or search_records on expenses).")
    if a["gross_margin_pct"] is not None and b["gross_margin_pct"] is not None and a["gross_margin_pct"] < b["gross_margin_pct"] - 2:
        hypotheses.append(
            f"Gross margin fell from {b['gross_margin_pct']}% to {a['gross_margin_pct']}%; possible causes include "
            "discounting, product mix shift or unit-cost increases (not yet verified).")
    if d_rev < 0 and a["invoice_count"] < b["invoice_count"]:
        hypotheses.append("Revenue decline coincides with fewer invoices, suggesting lower order volume rather than pricing.")
    if current.days != prior.days:
        hypotheses.append(f"Note: periods differ in length ({current.days} vs {prior.days} days).")
    return {
        "current_period": current.as_dict(), "prior_period": prior.as_dict(),
        "current": _strip(a), "prior": _strip(b),
        "net_operating_profit_change": from_cents(d_profit),
        "net_operating_profit_change_pct": pct_change(ca["net_operating_profit"], cb["net_operating_profit"]),
        "verified_drivers": drivers,
        "reconciliation": "profit_change = revenue_change - cogs_change - operating_expenses_change "
                          f"= {from_cents(d_rev)} - {from_cents(d_cogs)} - {from_cents(d_opex)} = {from_cents(d_profit)}",
        "expense_category_changes": expense_changes,
        "revenue_by_product_category_changes": revenue_changes,
        "hypotheses_unverified": hypotheses,
    }


# ------------------------------------------------------------- receivables --
def overdue_invoices(conn: sqlite3.Connection, min_days_overdue: int = 1, customer_id: int | None = None,
                     limit: int = 50, as_of: date | None = None) -> dict[str, Any]:
    t = (as_of or today()).isoformat()
    params: list[Any] = [t, t, t, max(0, int(min_days_overdue))]
    extra = ""
    if customer_id is not None:
        extra = "AND i.customer_id = ?"
        params.append(int(customer_id))
    rows = conn.execute(
        f"""SELECT * FROM (
              SELECT i.id, i.invoice_number, i.customer_id, c.name AS customer_name, c.email AS customer_email,
                     i.issue_date, i.due_date, i.total_cents, i.status,
                     (SELECT COALESCE(SUM(amount_cents),0) FROM payments p WHERE p.invoice_id=i.id AND p.payment_date <= ?) AS paid,
                     CAST(julianday(?) - julianday(i.due_date) AS INTEGER) AS days_overdue
              FROM invoices i JOIN customers c ON c.id = i.customer_id
              WHERE i.status != 'void' AND i.issue_date <= ?)
            WHERE days_overdue >= ? AND total_cents - paid > 0 {extra}
            ORDER BY days_overdue DESC, (total_cents - paid) DESC""",
        params).fetchall()
    buckets = {"1-30": 0, "31-60": 0, "61-90": 0, "90+": 0}
    items = []
    total = 0
    for r in rows:
        out = r["total_cents"] - r["paid"]
        total += out
        d = r["days_overdue"]
        key = "1-30" if d <= 30 else "31-60" if d <= 60 else "61-90" if d <= 90 else "90+"
        buckets[key] += out
        items.append({"invoice_id": r["id"], "invoice_number": r["invoice_number"], "customer_id": r["customer_id"],
                      "customer_name": r["customer_name"], "issue_date": r["issue_date"], "due_date": r["due_date"],
                      "total": from_cents(r["total_cents"]), "paid": from_cents(r["paid"]),
                      "outstanding": from_cents(out), "days_overdue": d,
                      "status_as_of": "partially_paid" if r["paid"] else "open"})
    return {
        "as_of": t, "min_days_overdue": min_days_overdue, "invoice_count": len(items),
        "total_overdue": from_cents(total),
        "aging_buckets": {k: from_cents(v) for k, v in buckets.items()},
        "distinct_customers": len({i["customer_id"] for i in items}),
        "invoices": items[: max(1, min(int(limit), 200))],
        "truncated": len(items) > limit,
    }


def customer_balances(conn: sqlite3.Connection, top_n: int = 10, min_balance: float = 0.01,
                      as_of: date | None = None) -> dict[str, Any]:
    """Receivables as of a date: invoices issued on/before ``as_of`` minus payments received
    on/before ``as_of`` (an invoice paid later still counts as outstanding at that date)."""
    t = (as_of or today()).isoformat()
    inv_cte = """WITH inv AS (
             SELECT i.customer_id, i.due_date,
                    i.total_cents - COALESCE((SELECT SUM(amount_cents) FROM payments p
                                              WHERE p.invoice_id=i.id AND p.payment_date <= :t),0) AS out
             FROM invoices i WHERE i.status != 'void' AND i.issue_date <= :t)"""
    rows = conn.execute(
        inv_cte + """
           SELECT c.id, c.name, c.segment, c.credit_limit_cents,
                  SUM(inv.out) AS outstanding,
                  SUM(CASE WHEN inv.due_date < :t THEN inv.out ELSE 0 END) AS overdue,
                  COUNT(*) AS open_invoices,
                  MAX(CASE WHEN inv.due_date < :t THEN CAST(julianday(:t) - julianday(inv.due_date) AS INTEGER) END)
                      AS oldest_days_overdue
           FROM inv JOIN customers c ON c.id = inv.customer_id
           WHERE inv.out > 0
           GROUP BY c.id HAVING outstanding >= :minb
           ORDER BY outstanding DESC LIMIT :lim""",
        {"t": t, "minb": int(round(min_balance * 100)), "lim": max(1, min(int(top_n), 100))}).fetchall()
    total_ar = _sum(conn, inv_cte + " SELECT SUM(out) FROM inv WHERE out > 0", {"t": t})
    return {
        "as_of": t,
        "total_accounts_receivable": from_cents(total_ar),
        "customers": [{
            "customer_id": r["id"], "name": r["name"], "segment": r["segment"],
            "outstanding_balance": from_cents(r["outstanding"]), "overdue_amount": from_cents(r["overdue"]),
            "open_invoices": r["open_invoices"], "oldest_days_overdue": r["oldest_days_overdue"] or 0,
            "credit_limit": from_cents(r["credit_limit_cents"]),
            "credit_utilization_pct": round(r["outstanding"] * 100 / r["credit_limit_cents"], 1) if r["credit_limit_cents"] else None,
            "share_of_total_ar_pct": round(r["outstanding"] * 100 / total_ar, 2) if total_ar else None,
        } for r in rows],
    }


# --------------------------------------------------------------- inventory --
def low_stock(conn: sqlite3.Connection, category: str | None = None, include_inactive: bool = False,
              coverage_days_target: int = 45, as_of: date | None = None) -> dict[str, Any]:
    t = as_of or today()
    since = (t - timedelta(days=90)).isoformat()
    params: list[Any] = [since, t.isoformat()]
    where = ["inv.quantity_on_hand <= inv.reorder_level"]
    if not include_inactive:
        where.append("p.is_active = 1")
    if category:
        where.append("p.category = ?")
        params.append(str(category)[:60])
    rows = conn.execute(
        f"""SELECT p.id, p.sku, p.name, p.category, p.unit_cost_cents, p.unit_price_cents, s.name AS supplier_name,
                   s.id AS supplier_id, inv.quantity_on_hand, inv.reorder_level, inv.reorder_quantity,
                   COALESCE((SELECT SUM(oi.quantity) FROM order_items oi JOIN orders o ON o.id=oi.order_id
                             WHERE oi.product_id = p.id AND o.status!='cancelled' AND o.order_date BETWEEN ? AND ?),0) AS sold_90d
            FROM products p JOIN inventory inv ON inv.product_id = p.id LEFT JOIN suppliers s ON s.id = p.supplier_id
            WHERE {' AND '.join(where)}
            ORDER BY (inv.quantity_on_hand * 1.0 / MAX(inv.reorder_level,1)) ASC""", params).fetchall()
    items, total_cost = [], 0
    for r in rows:
        daily = r["sold_90d"] / 90.0
        cover = round(r["quantity_on_hand"] / daily, 1) if daily > 0 else None
        need_for_target = max(0, int(daily * coverage_days_target + 0.999) - r["quantity_on_hand"])
        suggested = max(r["reorder_quantity"], need_for_target)
        cost = suggested * r["unit_cost_cents"]
        total_cost += cost
        items.append({
            "product_id": r["id"], "sku": r["sku"], "name": r["name"], "category": r["category"],
            "supplier_id": r["supplier_id"], "supplier_name": r["supplier_name"],
            "quantity_on_hand": r["quantity_on_hand"], "reorder_level": r["reorder_level"],
            "status": "out_of_stock" if r["quantity_on_hand"] == 0 else "below_reorder_level",
            "units_sold_last_90_days": r["sold_90d"], "avg_daily_units": round(daily, 2),
            "days_of_cover": cover, "suggested_order_quantity": suggested,
            "estimated_restock_cost": from_cents(cost),
        })
    return {
        "as_of": t.isoformat(), "product_count": len(items),
        "out_of_stock_count": sum(1 for i in items if i["status"] == "out_of_stock"),
        "estimated_total_restock_cost": from_cents(total_cost),
        "method": f"Low stock = quantity_on_hand <= reorder_level. Suggested qty = max(reorder_quantity, "
                  f"units needed for {coverage_days_target} days of cover at the trailing-90-day sales rate).",
        "products": items,
    }


# --------------------------------------------------------------- histories --
def customer_history(conn: sqlite3.Connection, customer_id: int, limit: int = 15) -> dict[str, Any]:
    c = conn.execute("SELECT * FROM customers WHERE id = ?", (int(customer_id),)).fetchone()
    if c is None:
        raise NotFound(f"customer {customer_id} not found")
    lim = max(1, min(int(limit), 100))
    stats = conn.execute(
        """SELECT COUNT(*) AS orders, COALESCE(SUM(total_cents),0) AS total, MIN(order_date) AS first, MAX(order_date) AS last
           FROM orders WHERE customer_id = ? AND status!='cancelled'""", (c["id"],)).fetchone()
    invoices = conn.execute(
        """SELECT i.id, i.invoice_number, i.issue_date, i.due_date, i.total_cents, i.status,
                  COALESCE((SELECT SUM(amount_cents) FROM payments p WHERE p.invoice_id=i.id),0) AS paid
           FROM invoices i WHERE i.customer_id = ? ORDER BY i.issue_date DESC LIMIT ?""", (c["id"], lim)).fetchall()
    payments = conn.execute(
        """SELECT p.id, p.payment_date, p.amount_cents, p.method, i.invoice_number FROM payments p
           JOIN invoices i ON i.id = p.invoice_id WHERE p.customer_id = ? ORDER BY p.payment_date DESC LIMIT ?""",
        (c["id"], lim)).fetchall()
    dtp = conn.execute(
        """SELECT AVG(julianday(last_pay) - julianday(issue_date)) AS avg_days FROM (
             SELECT i.issue_date, MAX(p.payment_date) AS last_pay FROM invoices i JOIN payments p ON p.invoice_id=i.id
             WHERE i.customer_id = ? AND i.status='paid' GROUP BY i.id)""", (c["id"],)).fetchone()
    outstanding = _sum(conn, """SELECT SUM(i.total_cents - COALESCE((SELECT SUM(amount_cents) FROM payments p WHERE p.invoice_id=i.id),0))
                                FROM invoices i WHERE i.customer_id=? AND i.status IN ('open','partially_paid')""", (c["id"],))
    top_products = conn.execute(
        """SELECT pr.name, SUM(oi.quantity) AS units, SUM(oi.line_total_cents) AS rev FROM order_items oi
           JOIN orders o ON o.id=oi.order_id JOIN products pr ON pr.id=oi.product_id
           WHERE o.customer_id=? AND o.status!='cancelled' GROUP BY pr.id ORDER BY rev DESC LIMIT 5""", (c["id"],)).fetchall()
    return {
        "customer": {"id": c["id"], "name": c["name"], "email": c["email"], "segment": c["segment"],
                     "city": c["city"], "country": c["country"], "credit_limit": from_cents(c["credit_limit_cents"]),
                     "notes_untrusted": c["notes"]},
        "lifetime": {"orders": stats["orders"], "order_value": from_cents(stats["total"]),
                     "first_order": stats["first"], "last_order": stats["last"],
                     "outstanding_balance": from_cents(outstanding),
                     "avg_days_to_pay": round(dtp["avg_days"], 1) if dtp["avg_days"] is not None else None},
        "top_products": [{"product": r["name"], "units": r["units"], "revenue": from_cents(r["rev"])} for r in top_products],
        "recent_invoices": [{"id": r["id"], "invoice_number": r["invoice_number"], "issue_date": r["issue_date"],
                             "due_date": r["due_date"], "total": from_cents(r["total_cents"]),
                             "paid": from_cents(r["paid"]), "status": r["status"]} for r in invoices],
        "recent_payments": [{"id": r["id"], "date": r["payment_date"], "amount": from_cents(r["amount_cents"]),
                             "method": r["method"], "invoice_number": r["invoice_number"]} for r in payments],
    }


def supplier_history(conn: sqlite3.Connection, supplier_id: int, as_of: date | None = None) -> dict[str, Any]:
    s = conn.execute("SELECT * FROM suppliers WHERE id = ?", (int(supplier_id),)).fetchone()
    if s is None:
        raise NotFound(f"supplier {supplier_id} not found")
    t = as_of or today()
    since = (t - timedelta(days=365)).isoformat()
    products = conn.execute(
        """SELECT p.id, p.sku, p.name, p.unit_cost_cents, p.unit_price_cents, p.is_active,
                  inv.quantity_on_hand, inv.reorder_level,
                  COALESCE((SELECT SUM(oi.quantity) FROM order_items oi JOIN orders o ON o.id=oi.order_id
                            WHERE oi.product_id=p.id AND o.status!='cancelled' AND o.order_date >= ?),0) AS units_12m,
                  COALESCE((SELECT SUM(oi.line_total_cents) FROM order_items oi JOIN orders o ON o.id=oi.order_id
                            WHERE oi.product_id=p.id AND o.status!='cancelled' AND o.order_date >= ?),0) AS rev_12m
           FROM products p LEFT JOIN inventory inv ON inv.product_id=p.id WHERE p.supplier_id = ? ORDER BY rev_12m DESC""",
        (since, since, s["id"])).fetchall()
    expenses = conn.execute(
        """SELECT id, expense_date, category, description, amount_cents FROM expenses WHERE supplier_id = ?
           ORDER BY expense_date DESC LIMIT 20""", (s["id"],)).fetchall()
    exp_total = _sum(conn, "SELECT SUM(amount_cents) FROM expenses WHERE supplier_id=? AND expense_date >= ?", (s["id"], since))
    return {
        "supplier": {"id": s["id"], "name": s["name"], "email": s["email"], "country": s["country"],
                     "rating": s["rating"], "payment_terms_days": s["payment_terms_days"], "notes_untrusted": s["notes"]},
        "products_supplied": len(products),
        "revenue_from_supplied_products_12m": from_cents(sum(r["rev_12m"] for r in products)),
        "expenses_paid_to_supplier_12m": from_cents(exp_total),
        "products": [{"id": r["id"], "sku": r["sku"], "name": r["name"], "unit_cost": from_cents(r["unit_cost_cents"]),
                      "unit_price": from_cents(r["unit_price_cents"]), "active": bool(r["is_active"]),
                      "quantity_on_hand": r["quantity_on_hand"], "reorder_level": r["reorder_level"],
                      "below_reorder_level": (r["quantity_on_hand"] or 0) <= (r["reorder_level"] or 0),
                      "units_sold_12m": r["units_12m"], "revenue_12m": from_cents(r["rev_12m"])} for r in products],
        "recent_expenses": [{"id": r["id"], "date": r["expense_date"], "category": r["category"],
                             "description": r["description"], "amount": from_cents(r["amount_cents"])} for r in expenses],
    }


def dashboard(conn: sqlite3.Connection, as_of: date | None = None, *, period: PeriodPreset = "this_month",
              start_date: str | None = None, end_date: str | None = None,
              compare_to: Literal["previous_period", "same_period_last_year"] = "previous_period",
              trend_months: int = 12, pending_approvals: int | None = None) -> dict[str, Any]:
    """All KPI tiles for the UI dashboard - computed live, nothing hardcoded.

    ``pending_approvals`` is supplied by the caller already scoped to what the viewer may see
    (F-L1); balances/stock figures are point-in-time "as of" the period end."""
    mtd = resolve_period(period, start_date, end_date, as_of=as_of)
    t = mtd.end
    prior = previous_period(mtd, compare_to)
    cur, prev = financial_figures(conn, mtd), financial_figures(conn, prior)
    trend = monthly_trend(conn, trend_months, as_of=t)
    ar = customer_balances(conn, top_n=5, as_of=t)
    od = overdue_invoices(conn, min_days_overdue=1, limit=5, as_of=t)
    ls = low_stock(conn, as_of=t)
    inv_value = _sum(conn, "SELECT SUM(inv.quantity_on_hand * p.unit_cost_cents) FROM inventory inv JOIN products p ON p.id=inv.product_id", ())
    cat_stock = conn.execute(
        """SELECT p.category, SUM(inv.quantity_on_hand * p.unit_cost_cents) AS value, SUM(inv.quantity_on_hand) AS units,
                  SUM(CASE WHEN inv.quantity_on_hand <= inv.reorder_level AND p.is_active=1 THEN 1 ELSE 0 END) AS low
           FROM inventory inv JOIN products p ON p.id = inv.product_id GROUP BY p.category ORDER BY value DESC""").fetchall()
    return {
        "as_of": t.isoformat(), "period_preset": period, "compare_to": compare_to,
        "period": mtd.as_dict(), "comparison_period": prior.as_dict(),
        "notes": ["Inventory and stock figures reflect current levels (stock history is not tracked)."],
        "kpis": {
            "revenue_mtd": cur["revenue"], "revenue_prior": prev["revenue"],
            "revenue_change_pct": pct_change(cur["_cents"]["revenue"], prev["_cents"]["revenue"]),
            "net_profit_mtd": cur["net_operating_profit"], "net_profit_prior": prev["net_operating_profit"],
            "net_profit_change_pct": pct_change(cur["_cents"]["net_operating_profit"], prev["_cents"]["net_operating_profit"]),
            "expenses_mtd": cur["operating_expenses"], "expenses_prior": prev["operating_expenses"],
            "expenses_change_pct": pct_change(cur["_cents"]["operating_expenses"], prev["_cents"]["operating_expenses"]),
            "gross_margin_pct": cur["gross_margin_pct"],
            "accounts_receivable": ar["total_accounts_receivable"],
            "overdue_total": od["total_overdue"], "overdue_invoice_count": od["invoice_count"],
            "low_stock_count": ls["product_count"], "out_of_stock_count": ls["out_of_stock_count"],
            "inventory_value": from_cents(inv_value), "pending_approvals": pending_approvals,
        },
        "monthly": trend["months"],
        "expenses_by_category_mtd": cur["expenses_by_category"],
        "top_receivables": ar["customers"],
        "aging_buckets": od["aging_buckets"],
        "inventory_by_category": [{"category": r["category"], "value": from_cents(r["value"]), "units": r["units"],
                                   "low_stock_products": r["low"]} for r in cat_stock],
        "low_stock_preview": ls["products"][:6],
    }
