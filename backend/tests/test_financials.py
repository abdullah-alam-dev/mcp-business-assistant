"""Financial calculation accuracy on a hand-built ledger with known answers,
plus invariants on the seeded dataset."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.util import MoneyError, apply_percent, from_cents, to_cents
from app.db.connection import connect
from app.db.migrate import migrate
from app.domain import analytics, simulation

AS_OF = date(2026, 3, 20)


@pytest.fixture
def ledger(tmp_path: Path) -> sqlite3.Connection:
    """Tiny ledger where every figure can be computed by hand."""
    c = connect(tmp_path / "ledger.db")
    migrate(c)
    t = "2026-01-01T00:00:00Z"
    c.executescript(f"""
        INSERT INTO suppliers(id,name,created_at,updated_at) VALUES (1,'S1','{t}','{t}');
        INSERT INTO customers(id,name,segment,credit_limit_cents,created_at,updated_at) VALUES
            (1,'Alpha','SMB',100000,'{t}','{t}'), (2,'Beta','Enterprise',0,'{t}','{t}');
        INSERT INTO products(id,sku,name,category,supplier_id,unit_price_cents,unit_cost_cents,created_at,updated_at) VALUES
            (1,'P1','Widget','Gadgets',1,1000,600,'{t}','{t}'),
            (2,'P2','Gizmo','Gadgets',1,2550,1000,'{t}','{t}');
        INSERT INTO inventory(product_id,quantity_on_hand,reorder_level,reorder_quantity,updated_at) VALUES
            (1, 5, 10, 30, '{t}'), (2, 100, 10, 30, '{t}');
        -- February: order 1 (Alpha) 3xWidget + 2xGizmo = 3000 + 5100 = 8100, discount 100 -> 8000
        INSERT INTO orders VALUES (1,'SO-1',1,'2026-02-10','fulfilled',8100,100,8000,'{t}');
        INSERT INTO order_items VALUES (1,1,1,3,1000,600,3000),(2,1,2,2,2550,1000,5100);
        INSERT INTO invoices(id,invoice_number,order_id,customer_id,issue_date,due_date,total_cents,status)
            VALUES (1,'INV-1',1,1,'2026-02-10','2026-02-20','8000','partially_paid');
        INSERT INTO payments VALUES (1,1,1,'2026-02-25',3000,'card','R1');
        -- March: order 2 (Beta) 10xWidget = 10000
        INSERT INTO orders VALUES (2,'SO-2',2,'2026-03-05','fulfilled',10000,0,10000,'{t}');
        INSERT INTO order_items VALUES (3,2,1,10,1000,650,10000);
        INSERT INTO invoices(id,invoice_number,order_id,customer_id,issue_date,due_date,total_cents,status)
            VALUES (2,'INV-2',2,2,'2026-03-05','2026-04-04',10000,'open');
        -- A void invoice must be ignored everywhere
        INSERT INTO orders VALUES (3,'SO-3',2,'2026-03-06','fulfilled',5000,0,5000,'{t}');
        INSERT INTO order_items VALUES (4,3,1,5,1000,600,5000);
        INSERT INTO invoices(id,invoice_number,order_id,customer_id,issue_date,due_date,total_cents,status)
            VALUES (3,'INV-3',3,2,'2026-03-06','2026-03-10',5000,'void');
        INSERT INTO expenses(expense_date,category,description,amount_cents,created_at,updated_at) VALUES
            ('2026-02-01','Rent','Rent',2000,'{t}','{t}'), ('2026-03-01','Rent','Rent',2000,'{t}','{t}'),
            ('2026-03-02','Marketing','Ads',1500,'{t}','{t}');
    """)
    yield c
    c.close()


def test_financial_figures_exact(ledger: sqlite3.Connection) -> None:
    feb = analytics.Period(date(2026, 2, 1), date(2026, 2, 28))
    f = analytics.financial_figures(ledger, feb)
    # Revenue 80.00, COGS = 3*6 + 2*10 = 38.00, gross 42.00, opex 20.00, net 22.00, cash 30.00
    assert f["_cents"] == {"revenue": 8000, "cogs": 3800, "gross_profit": 4200, "operating_expenses": 2000,
                           "net_operating_profit": 2200, "cash_collected": 3000}
    assert f["gross_margin_pct"] == 52.5
    assert f["revenue"] == 80.0 and f["net_operating_profit"] == 22.0

    mar = analytics.Period(date(2026, 3, 1), date(2026, 3, 31))
    m = analytics.financial_figures(ledger, mar)
    # void invoice excluded: revenue 100.00, COGS 65.00, opex 35.00, net 0.00
    assert m["_cents"]["revenue"] == 10000
    assert m["_cents"]["cogs"] == 6500
    assert m["_cents"]["operating_expenses"] == 3500
    assert m["_cents"]["net_operating_profit"] == 0


def test_profit_variance_reconciles(ledger: sqlite3.Connection) -> None:
    feb = analytics.Period(date(2026, 2, 1), date(2026, 2, 28))
    mar = analytics.Period(date(2026, 3, 1), date(2026, 3, 31))
    v = analytics.explain_profit_change(ledger, mar, feb)
    assert v["net_operating_profit_change"] == -22.0
    impacts = {d["component"]: d["profit_impact"] for d in v["verified_drivers"]}
    assert impacts == {"revenue": 20.0, "cogs": -27.0, "operating_expenses": -15.0}
    assert sum(impacts.values()) == pytest.approx(v["net_operating_profit_change"])
    mkt = next(e for e in v["expense_category_changes"] if e["category"] == "Marketing")
    assert mkt["change"] == 15.0


def test_overdue_and_balances_exact(ledger: sqlite3.Connection) -> None:
    od = analytics.overdue_invoices(ledger, min_days_overdue=1, as_of=AS_OF)
    # Only INV-1 is overdue: due 2026-02-20, outstanding 50.00, 28 days
    assert od["invoice_count"] == 1
    inv = od["invoices"][0]
    assert inv["invoice_number"] == "INV-1" and inv["outstanding"] == 50.0 and inv["days_overdue"] == 28
    assert od["aging_buckets"] == {"1-30": 50.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
    assert analytics.overdue_invoices(ledger, min_days_overdue=30, as_of=AS_OF)["invoice_count"] == 0

    bal = analytics.customer_balances(ledger, as_of=AS_OF)
    assert bal["total_accounts_receivable"] == 150.0  # 50 (Alpha) + 100 (Beta); void excluded
    assert [c["name"] for c in bal["customers"]] == ["Beta", "Alpha"]
    alpha = bal["customers"][1]
    assert alpha["overdue_amount"] == 50.0 and alpha["credit_utilization_pct"] == 5.0


def test_payments_after_as_of_are_not_counted(ledger: sqlite3.Connection) -> None:
    od = analytics.overdue_invoices(ledger, min_days_overdue=1, as_of=date(2026, 2, 22))
    assert od["invoices"][0]["outstanding"] == 80.0  # payment on 02-25 not yet received


def test_low_stock_exact(ledger: sqlite3.Connection) -> None:
    ls = analytics.low_stock(ledger, as_of=AS_OF, coverage_days_target=45)
    assert [p["product_id"] for p in ls["products"]] == [1]
    p = ls["products"][0]
    # 90-day window covers Feb 10 (3) + Mar 5 (10) + Mar 6 (5) orders = 18 units
    assert p["units_sold_last_90_days"] == 18
    assert p["avg_daily_units"] == 0.2
    # need for 45 days = ceil(0.2*45)=9 - 5 on hand = 4 < reorder_quantity 30 -> 30
    assert p["suggested_order_quantity"] == 30 and p["estimated_restock_cost"] == 180.0


def test_price_simulation_exact(ledger: sqlite3.Connection) -> None:
    sim = simulation.simulate_price_change(ledger, 10, product_ids=[1], lookback_days=90, as_of=AS_OF)
    # 18 units * 1.00 = 18.00 extra revenue; same for gross profit at elasticity 0
    assert sim["lookback_totals"]["revenue_before"] == 180.0
    assert sim["lookback_totals"]["revenue_after"] == 198.0
    assert sim["products"][0]["new_price"] == 11.0
    el = simulation.simulate_price_change(ledger, 10, product_ids=[1], price_elasticity=-1.0, as_of=AS_OF)
    assert el["assumptions"]["volume_change_pct"] == -10.0
    assert el["lookback_totals"]["revenue_after"] == pytest.approx(18 * 0.9 * 11.0)


def test_writes_never_happen_in_simulation(ledger: sqlite3.Connection) -> None:
    before = ledger.execute("SELECT unit_price_cents FROM products WHERE id=1").fetchone()[0]
    simulation.simulate_price_change(ledger, 50, product_ids=[1, 2], as_of=AS_OF)
    simulation.simulate_restock(ledger, as_of=AS_OF)
    assert ledger.execute("SELECT unit_price_cents FROM products WHERE id=1").fetchone()[0] == before


@pytest.mark.parametrize("value,cents", [("19.99", 1999), (19.99, 1999), (0.1 + 0.2, 30), ("1e2", 10000),
                                         (Decimal("2.005"), 201), (-3.335, -334), (7, 700)])
def test_to_cents(value: object, cents: int) -> None:
    assert to_cents(value) == cents


@pytest.mark.parametrize("bad", ["abc", "NaN", "inf", True, None, "1e20"])
def test_to_cents_rejects(bad: object) -> None:
    with pytest.raises(MoneyError):
        to_cents(bad)


def test_apply_percent_rounding() -> None:
    assert apply_percent(1999, Decimal("5")) == 2099  # 20.9895 -> 20.99
    assert apply_percent(1000, Decimal("-33.333")) == 667
    assert from_cents(2099) == 20.99


@pytest.mark.parametrize("as_of,preset,expected", [
    (date(2026, 3, 17), "this_month", ("2026-03-01", "2026-03-17")),
    (date(2026, 3, 17), "last_month", ("2026-02-01", "2026-02-28")),
    (date(2024, 3, 17), "last_month", ("2024-02-01", "2024-02-29")),
    (date(2026, 5, 2), "last_quarter", ("2026-01-01", "2026-03-31")),
    (date(2026, 1, 15), "last_12_months", ("2025-02-01", "2026-01-15")),
])
def test_period_resolution(as_of: date, preset: str, expected: tuple[str, str]) -> None:
    p = analytics.resolve_period(preset, as_of=as_of)  # type: ignore[arg-type]
    assert (p.start.isoformat(), p.end.isoformat()) == expected


def test_partial_month_compared_like_for_like() -> None:
    p = analytics.resolve_period("this_month", as_of=date(2026, 3, 31))
    prior = analytics.previous_period(p)
    assert (prior.start, prior.end) == (date(2026, 2, 1), date(2026, 2, 28))
    p = analytics.resolve_period("this_month", as_of=date(2026, 3, 10))
    prior = analytics.previous_period(p)
    assert (prior.start, prior.end) == (date(2026, 2, 1), date(2026, 2, 10))


def test_seeded_variance_identity_holds(conn: sqlite3.Connection) -> None:
    """Property: profit change == revenue change - cogs change - opex change, for many periods."""
    for preset in ("this_month", "last_month", "last_quarter", "last_90_days", "year_to_date"):
        cur = analytics.resolve_period(preset)
        v = analytics.explain_profit_change(conn, cur, analytics.previous_period(cur))
        assert sum(d["profit_impact"] for d in v["verified_drivers"]) == pytest.approx(
            v["net_operating_profit_change"], abs=0.01)


def test_seeded_summary_matches_independent_sql(conn: sqlite3.Connection) -> None:
    p = analytics.resolve_period("last_month")
    f = analytics.financial_summary(conn, p)
    s, e = p.start.isoformat(), p.end.isoformat()
    rev = conn.execute("SELECT SUM(total_cents) FROM invoices WHERE status!='void' AND issue_date BETWEEN ? AND ?",
                       (s, e)).fetchone()[0]
    opex = conn.execute("SELECT SUM(amount_cents) FROM expenses WHERE expense_date BETWEEN ? AND ?", (s, e)).fetchone()[0]
    assert f["revenue"] == rev / 100
    assert f["operating_expenses"] == opex / 100
    assert sum(c["amount"] for c in f["expenses_by_category"]) == pytest.approx(opex / 100)


def test_dashboard_kpis_match_independent_queries(conn: sqlite3.Connection) -> None:
    d = analytics.dashboard(conn)
    ar = conn.execute("""SELECT SUM(i.total_cents - COALESCE((SELECT SUM(amount_cents) FROM payments p
                         WHERE p.invoice_id=i.id),0)) FROM invoices i WHERE i.status IN ('open','partially_paid')""").fetchone()[0]
    assert d["kpis"]["accounts_receivable"] == ar / 100
    low = conn.execute("""SELECT COUNT(*) FROM inventory inv JOIN products p ON p.id=inv.product_id
                          WHERE inv.quantity_on_hand <= inv.reorder_level AND p.is_active=1""").fetchone()[0]
    assert d["kpis"]["low_stock_count"] == low
    inv_val = conn.execute("SELECT SUM(quantity_on_hand*unit_cost_cents) FROM inventory JOIN products ON id=product_id").fetchone()[0]
    assert d["kpis"]["inventory_value"] == inv_val / 100
    assert len(d["monthly"]) == 12
