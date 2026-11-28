"""F-M3 regression: receivables computed as of a past date use only invoices issued and
payments received by that date (exact values on a hand-built ledger)."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from app.db.connection import connect
from app.db.migrate import migrate
from app.domain import analytics

T = "2026-01-01T00:00:00Z"


@pytest.fixture
def ledger(tmp_path: Path) -> sqlite3.Connection:
    c = connect(tmp_path / "asof.db")
    migrate(c)
    c.executescript(f"""
        INSERT INTO customers(id,name,segment,credit_limit_cents,created_at,updated_at) VALUES
            (1,'Alpha','SMB',100000,'{T}','{T}'), (2,'Beta','SMB',100000,'{T}','{T}');
        INSERT INTO invoices(id,invoice_number,customer_id,issue_date,due_date,total_cents,status) VALUES
            (1,'INV-1',1,'2026-02-10','2026-02-20',8000,'paid'),
            (2,'INV-2',2,'2026-03-05','2026-04-04',10000,'open'),
            (3,'INV-3',2,'2026-02-12','2026-02-15',4000,'void');
        INSERT INTO payments VALUES (1,1,1,'2026-02-25',3000,'card','R1'), (2,1,1,'2026-03-20',5000,'card','R2');
    """)
    yield c
    c.close()


@pytest.mark.parametrize("as_of,total,alpha,beta", [
    (date(2026, 2, 9), 0.0, None, None),        # nothing issued yet
    (date(2026, 2, 20), 80.0, 80.0, None),      # INV-1 issued, unpaid; void INV-3 ignored
    (date(2026, 3, 1), 50.0, 50.0, None),       # after the 30.00 partial payment
    (date(2026, 3, 10), 150.0, 50.0, 100.0),    # INV-2 issued
    (date(2026, 3, 25), 100.0, None, 100.0),    # INV-1 fully paid (currently 'paid')
])
def test_historical_balances(ledger: sqlite3.Connection, as_of: date, total: float, alpha, beta) -> None:
    r = analytics.customer_balances(ledger, top_n=10, as_of=as_of)
    assert r["total_accounts_receivable"] == total
    by_name = {c["name"]: c["outstanding_balance"] for c in r["customers"]}
    assert by_name.get("Alpha") == alpha and by_name.get("Beta") == beta


def test_historical_overdue_includes_invoices_paid_later(ledger: sqlite3.Connection) -> None:
    od = analytics.overdue_invoices(ledger, min_days_overdue=1, as_of=date(2026, 3, 1))
    assert od["invoice_count"] == 1
    inv = od["invoices"][0]
    # INV-1's CURRENT status is 'paid', but on 2026-03-01 it was partially paid and 9 days overdue.
    assert (inv["invoice_number"], inv["outstanding"], inv["days_overdue"], inv["status_as_of"]) == \
        ("INV-1", 50.0, 9, "partially_paid")
    assert analytics.overdue_invoices(ledger, as_of=date(2026, 3, 25))["invoice_count"] == 0
