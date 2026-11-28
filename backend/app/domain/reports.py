"""Structured business reports composed from verified analytics.

Highlights are generated deterministically from the numbers (no LLM involved),
so every sentence in a report is traceable to a figure in the same report.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any, Literal

from app.core.util import iso, utcnow
from app.domain import analytics, anomalies

ReportType = Literal["financial_performance", "receivables", "inventory", "executive_summary"]


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:,.2f}"


def generate_report(conn: sqlite3.Connection, report_type: ReportType,
                    period: analytics.PeriodPreset = "last_month", start_date: str | None = None,
                    end_date: str | None = None, as_of: date | None = None) -> dict[str, Any]:
    p = analytics.resolve_period(period, start_date, end_date, as_of=as_of)
    prior = analytics.previous_period(p)
    sections: list[dict[str, Any]] = []
    highlights: list[str] = []

    if report_type in ("financial_performance", "executive_summary"):
        var = analytics.explain_profit_change(conn, p, prior)
        cur, prev = var["current"], var["prior"]
        sections.append({"title": "Financial performance", "data": {"current": cur, "prior": prev,
                         "prior_period": prior.as_dict()}})
        sections.append({"title": "Profit variance analysis", "data": {
            "net_operating_profit_change": var["net_operating_profit_change"],
            "verified_drivers": var["verified_drivers"], "reconciliation": var["reconciliation"],
            "expense_category_changes": var["expense_category_changes"][:6],
            "revenue_by_product_category_changes": var["revenue_by_product_category_changes"][:6],
            "hypotheses_unverified": var["hypotheses_unverified"]}})
        highlights.append(f"Revenue {_fmt(cur['revenue'])} vs {_fmt(prev['revenue'])} in the prior period.")
        highlights.append(f"Net operating profit {_fmt(cur['net_operating_profit'])} "
                          f"(change {_fmt(var['net_operating_profit_change'])}).")
        if cur["gross_margin_pct"] is not None:
            highlights.append(f"Gross margin {cur['gross_margin_pct']}% (prior {prev['gross_margin_pct']}%).")
        trend = analytics.monthly_trend(conn, 6, as_of=as_of)
        sections.append({"title": "Six-month trend", "data": trend["months"]})

    if report_type in ("receivables", "executive_summary"):
        bal = analytics.customer_balances(conn, top_n=10, as_of=as_of)
        od = analytics.overdue_invoices(conn, min_days_overdue=1, limit=15, as_of=as_of)
        sections.append({"title": "Accounts receivable", "data": {
            "total_accounts_receivable": bal["total_accounts_receivable"], "top_balances": bal["customers"],
            "aging_buckets": od["aging_buckets"], "overdue_total": od["total_overdue"],
            "overdue_invoice_count": od["invoice_count"], "most_overdue": od["invoices"][:10]}})
        highlights.append(f"Accounts receivable {_fmt(bal['total_accounts_receivable'])}; "
                          f"{od['invoice_count']} overdue invoices totalling {_fmt(od['total_overdue'])}.")
        if od["aging_buckets"]["90+"]:
            highlights.append(f"{_fmt(od['aging_buckets']['90+'])} is more than 90 days overdue.")

    if report_type in ("inventory", "executive_summary"):
        ls = analytics.low_stock(conn, as_of=as_of)
        sections.append({"title": "Inventory health", "data": {
            "low_stock_count": ls["product_count"], "out_of_stock_count": ls["out_of_stock_count"],
            "estimated_total_restock_cost": ls["estimated_total_restock_cost"], "products": ls["products"][:15],
            "method": ls["method"]}})
        highlights.append(f"{ls['product_count']} products at/below reorder level "
                          f"({ls['out_of_stock_count']} out of stock); estimated restock cost "
                          f"{_fmt(ls['estimated_total_restock_cost'])}.")

    if report_type == "executive_summary":
        an = anomalies.detect_anomalies(conn, lookback_days=max(30, p.days), as_of=as_of, max_results=10)
        sections.append({"title": "Anomalies requiring review", "data": an})
        highlights.append(f"{an['total_findings']} anomaly signals detected in the last {an['lookback_days']} days.")

    titles = {"financial_performance": "Financial Performance Report", "receivables": "Receivables Report",
              "inventory": "Inventory Report", "executive_summary": "Executive Summary"}
    return {
        "report_type": report_type, "title": titles[report_type], "generated_at": iso(utcnow()),
        "period": p.as_dict(), "highlights": highlights, "sections": sections,
        "provenance": "All figures computed directly from the business database at generation time.",
    }
