"""Whitelisted query engine (incl. SQL-injection attempts), anomaly detection, grounding."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from app.agent.grounding import check_grounding, extract_claims
from app.core.errors import NotFound, ValidationFailed
from app.domain import anomalies, queries, reports
from app.domain.queries import Filter

INJECTIONS = [
    "name; DROP TABLE customers; --",
    "name FROM customers UNION SELECT password_hash FROM users --",
    "(SELECT password_hash FROM users)",
    "1=1",
    "\"name\"",
]


@pytest.mark.parametrize("payload", INJECTIONS)
def test_injection_in_identifiers_is_rejected(conn: sqlite3.Connection, payload: str) -> None:
    with pytest.raises(ValidationFailed):
        queries.search(conn, "customers", sort_by=payload)
    with pytest.raises(ValidationFailed):
        queries.search(conn, "customers", filters=[Filter(field=payload, op="eq", value="x")])
    with pytest.raises(ValidationFailed):
        queries.aggregate(conn, "customers", metric="count", group_by=payload)
    with pytest.raises(ValidationFailed):
        queries.search(conn, payload)


@pytest.mark.parametrize("payload", ["' OR '1'='1", "x'; DELETE FROM customers; --", "%", "_", "\\"])
def test_injection_in_values_is_inert(conn: sqlite3.Connection, payload: str) -> None:
    before = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    r = queries.search(conn, "customers", query=payload)
    assert r["total_matches"] == 0  # treated as literal text, wildcards escaped
    r = queries.search(conn, "customers", filters=[Filter(field="name", op="eq", value=payload)])
    assert r["total_matches"] == 0
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == before


def test_users_and_secrets_are_not_queryable(conn: sqlite3.Connection) -> None:
    for entity in ("users", "sessions", "audit_logs", "approval_requests", "sqlite_master"):
        with pytest.raises(ValidationFailed):
            queries.search(conn, entity)


def test_search_filters_sort_and_pagination(conn: sqlite3.Connection) -> None:
    r = queries.search(conn, "invoices", filters=[Filter(field="days_overdue", op="gt", value=30)],
                       sort_by="outstanding", sort_dir="desc", limit=5)
    assert r["returned"] <= 5 and r["total_matches"] >= r["returned"]
    outs = [x["outstanding"] for x in r["records"]]
    assert outs == sorted(outs, reverse=True)
    assert all(x["days_overdue"] > 30 for x in r["records"])
    page2 = queries.search(conn, "invoices", filters=[Filter(field="days_overdue", op="gt", value=30)],
                           sort_by="outstanding", sort_dir="desc", limit=5, offset=5)
    assert {x["id"] for x in r["records"]}.isdisjoint({x["id"] for x in page2["records"]})


def test_search_validates_value_types(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationFailed):
        queries.search(conn, "customers", filters=[Filter(field="segment", op="eq", value="Galactic")])
    with pytest.raises(ValidationFailed):
        queries.search(conn, "invoices", filters=[Filter(field="issue_date", op="gt", value="not-a-date")])
    with pytest.raises(ValidationFailed):
        queries.search(conn, "invoices", filters=[Filter(field="total", op="in", value=list(range(101)))])
    with pytest.raises(ValidationFailed):
        queries.search(conn, "customers", filters=[Filter(field="credit_limit", op="contains", value="1")])


def test_money_filter_uses_currency_units(conn: sqlite3.Connection) -> None:
    r = queries.search(conn, "products", filters=[Filter(field="unit_price", op="gte", value=1000)])
    assert r["records"] and all(p["unit_price"] >= 1000 for p in r["records"])


def test_aggregate_matches_sql(conn: sqlite3.Connection) -> None:
    r = queries.aggregate(conn, "expenses", metric="sum", field="amount", group_by="category", limit=50)
    sql = dict(conn.execute("SELECT category, SUM(amount_cents) FROM expenses GROUP BY category").fetchall())
    for g in r["groups"]:
        assert g["value"] == pytest.approx(sql[g["group"]] / 100)
    monthly = queries.aggregate(conn, "invoices", metric="count", group_by="issue_date", date_bucket="month",
                                sort="group_asc")
    assert all(len(g["group"]) == 7 for g in monthly["groups"])
    with pytest.raises(ValidationFailed):
        queries.aggregate(conn, "customers", metric="sum", field="name")


def test_get_record_not_found(conn: sqlite3.Connection) -> None:
    with pytest.raises(NotFound):
        queries.get_record(conn, "customers", 99999)


def test_planted_anomalies_are_detected_with_evidence(conn: sqlite3.Connection) -> None:
    r = anomalies.detect_anomalies(conn, lookback_days=60)
    types = r["counts_by_type"]
    for expected in ("expense_outlier", "possible_duplicate_payment", "possible_duplicate_expense",
                     "unusual_discount", "sold_below_cost"):
        assert types.get(expected, 0) >= 1, f"missing {expected}: {types}"
    for f in r["findings"]:
        assert f["method"] and f["evidence"] and f["severity"] in ("high", "medium", "low")
    dup = next(f for f in r["findings"] if f["type"] == "possible_duplicate_payment")
    # the duplicate is only reported because it left the invoice overpaid (F-M4)
    assert dup["evidence"]["total_paid"] > dup["evidence"]["invoice_total"]
    outlier = next(f for f in r["findings"] if f["type"] == "expense_outlier")
    assert outlier["evidence"]["modified_z_score"] > outlier["evidence"]["threshold"]
    assert "Trade show" in outlier["evidence"]["description_untrusted"]


def test_anomaly_sensitivity_is_monotonic(conn: sqlite3.Connection) -> None:
    lo = anomalies.detect_anomalies(conn, 90, "low")["counts_by_type"].get("expense_outlier", 0)
    hi = anomalies.detect_anomalies(conn, 90, "high")["counts_by_type"].get("expense_outlier", 0)
    assert hi >= lo


def test_modified_z_score() -> None:
    assert anomalies.modified_z(10, 5, 1) == pytest.approx(0.6745 * 5)
    assert anomalies.modified_z(10, 5, 0) is None


def test_reports_are_figure_backed(conn: sqlite3.Connection) -> None:
    for rtype in ("financial_performance", "receivables", "inventory", "executive_summary"):
        r = reports.generate_report(conn, rtype)  # type: ignore[arg-type]
        assert r["highlights"] and r["sections"]
        g = check_grounding(" ".join(r["highlights"]), [s["data"] for s in r["sections"]])
        assert g["unmatched"] == [], g  # every number in highlights comes from report data


# Regression: the report window is "last month" relative to as_of, so the evidence pool
# changes with the calendar. The grounding verifier once classified gross_margin_pct as
# gross_profit, so the true "Gross margin ..." highlight was flagged misattributed on
# every window except ones containing a coincidentally equal unclassified value
# (observed: passed 2026-11-28/29, failed 2026-08-15, 2026-09-10, 2026-10-15,
# 2026-12-01, 2026-12-06, 2027-01-10). Pinning as_of across month boundaries keeps the
# whole calendar honest instead of only the day the suite happens to run.
@pytest.mark.parametrize("as_of", [
    date(2026, 8, 15), date(2026, 9, 10), date(2026, 10, 15), date(2026, 11, 28),
    date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 6), date(2026, 12, 31),
    date(2027, 1, 10), date(2027, 2, 15),
])
@pytest.mark.parametrize("rtype", ["financial_performance", "executive_summary"])
def test_reports_are_figure_backed_across_the_calendar(conn: sqlite3.Connection,
                                                        rtype: str, as_of: date) -> None:
    r = reports.generate_report(conn, rtype, as_of=as_of)  # type: ignore[arg-type]
    assert r["highlights"] and r["sections"]
    g = check_grounding(" ".join(r["highlights"]), [s["data"] for s in r["sections"]])
    assert g["unmatched"] == [], g  # every number in highlights comes from report data


def test_grounding_check() -> None:
    payload = [{"revenue": 435490.52, "change_pct": -29.04, "customers": [{"balance": 108342.43}], "top_n": 5}]
    g = check_grounding("Revenue was $435,490.52 (-29.04%), Nimbus owes $108.3K. Top 5 customers in 2026.", payload)
    assert g["numeric_claims"] == 4 and g["verified"] + g["approximate"] == 4 and g["score"] == 1.0
    bad = check_grounding("Revenue was $999,999.99 [T1].", payload)
    assert bad["unmatched"] == ["$999,999.99"] and bad["unsupported"] == 1
    assert extract_claims("See INV-2026-00398 on 2026-02-25 [T3]") == []
