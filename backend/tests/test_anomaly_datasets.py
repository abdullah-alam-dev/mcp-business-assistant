"""Anomaly detection validated on independently generated businesses (F-M4, F-M5).

The generator below shares NO code with ``app/db/seed.py``. Each dataset has its own size,
price levels and seasonality, includes realistic *confounders* that a naive detector flags
(legitimate 50/50 split payments, recurring identical subscriptions, noisy expenses,
occasional large-but-normal orders) and plants a random number of genuine anomalies of each
type at random positions. We then measure recall and precision per anomaly type.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.db.connection import connect
from app.db.migrate import migrate
from app.domain.anomalies import detect_anomalies

AS_OF = date(2026, 6, 30)
T = "2026-01-01T00:00:00Z"


@dataclass
class Planted:
    duplicate_payment: set[int] = field(default_factory=set)      # payment ids (the second payment)
    duplicate_expense: set[int] = field(default_factory=set)      # expense ids (the later one)
    expense_outlier: set[int] = field(default_factory=set)
    unusual_discount: set[int] = field(default_factory=set)       # order ids
    sold_below_cost: set[int] = field(default_factory=set)        # order ids
    customer_order_spike: set[int] = field(default_factory=set)   # order ids


def build_business(path: Path, seed: int, profile: str) -> Planted:
    rng = random.Random(seed)
    big = profile == "wholesale"
    c = connect(path)
    migrate(c)
    c.execute("BEGIN")  # one transaction: generation is I/O-bound otherwise (one fsync per insert)
    planted = Planted()
    n_cust = rng.randint(25, 45) if big else rng.randint(12, 25)
    n_prod = rng.randint(15, 30)
    c.execute("INSERT INTO suppliers(id,name,created_at,updated_at) VALUES (1,'Supplier',?,?)", (T, T))
    for i in range(1, n_cust + 1):
        c.execute("INSERT INTO customers(id,name,segment,credit_limit_cents,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                  (i, f"Customer {i}", rng.choice(["SMB", "Mid-Market", "Enterprise"]), 10**7, T, T))
    prods = []
    for i in range(1, n_prod + 1):
        price = rng.randint(2_000, 90_000) if big else rng.randint(500, 20_000)
        cost = int(price * rng.uniform(0.45, 0.8))
        prods.append((i, price, cost))
        c.execute("INSERT INTO products(id,sku,name,category,supplier_id,unit_price_cents,unit_cost_cents,created_at,"
                  "updated_at) VALUES (?,?,?,?,1,?,?,?,?)", (i, f"P-{i}", f"Product {i}", "Cat", price, cost, T, T))
    oid = iid = inv = pay = 0
    start = AS_OF - timedelta(days=420)

    def order(cust: int, day: date, lines: list[tuple[int, int, int, int]], disc_pct: float) -> int:
        nonlocal oid, iid
        oid += 1
        sub = sum(q * p for _, q, p, _ in lines)
        disc = int(sub * disc_pct)
        c.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?)",
                  (oid, f"O-{oid}", cust, day.isoformat(), "fulfilled", sub, disc, sub - disc, T))
        for pid, q, p, cost in lines:
            iid += 1
            c.execute("INSERT INTO order_items VALUES (?,?,?,?,?,?,?)", (iid, oid, pid, q, p, cost, q * p))
        return oid

    def invoice_and_pay(order_id: int, cust: int, day: date, total: int, split: bool) -> int:
        nonlocal inv, pay
        inv += 1
        c.execute("INSERT INTO invoices(id,invoice_number,order_id,customer_id,issue_date,due_date,total_cents,status)"
                  " VALUES (?,?,?,?,?,?,?,'paid')", (inv, f"I-{inv}", order_id, cust, day.isoformat(),
                                                    (day + timedelta(days=30)).isoformat(), total))
        pd = day + timedelta(days=rng.randint(5, 25))
        parts = [total // 2, total - total // 2] if split else [total]
        for k, amt in enumerate(parts):
            pay += 1
            c.execute("INSERT INTO payments VALUES (?,?,?,?,?,?,?)",
                      (pay, inv, cust, (pd + timedelta(days=k * rng.randint(0, 3))).isoformat(), amt, "card", f"R{pay}"))
        return inv

    # --- normal trading, with confounders
    cust_scale = {i: rng.uniform(0.5, 2.0) for i in range(1, n_cust + 1)}
    d = start
    while d <= AS_OF:
        for _ in range(rng.randint(1, 6 if big else 3)):
            cust = rng.randint(1, n_cust)
            k = rng.randint(1, 3)
            lines = []
            for pid, price, cost in rng.sample(prods, k):
                q = max(1, int(rng.randint(1, 6) * cust_scale[cust] * (rng.uniform(2.5, 3.5) if rng.random() < 0.03 else 1)))
                lines.append((pid, q, price, cost))
            o = order(cust, d, lines, rng.choice([0, 0, 0, 0.02, 0.05, 0.08, 0.1]))
            total = c.execute("SELECT total_cents FROM orders WHERE id=?", (o,)).fetchone()[0]
            invoice_and_pay(o, cust, d, total, split=rng.random() < 0.25)  # many legitimate split payments
        d += timedelta(days=1)

    # --- expenses: noisy categories + recurring identical subscriptions
    eid = 0

    def expense(day: date, cat: str, desc: str, amount: int, vendor: str) -> int:
        nonlocal eid
        eid += 1
        c.execute("INSERT INTO expenses(id,expense_date,category,description,amount_cents,vendor,created_at,updated_at)"
                  " VALUES (?,?,?,?,?,?,?,?)", (eid, day.isoformat(), cat, desc, amount, vendor, T, T))
        return eid

    for m in range(14):
        base = start + timedelta(days=30 * m)
        expense(base, "Software", "CRM subscription", 249_000, "SaaS Co")          # identical every month
        expense(base + timedelta(days=1), "Rent", "Office lease", 1_500_000, "Landlord")
        for _ in range(rng.randint(3, 6)):
            expense(base + timedelta(days=rng.randint(0, 27)), "Marketing", rng.choice(["Ads", "Campaign", "Print"]),
                    int(rng.lognormvariate(12.2, 0.35)), rng.choice(["AdNet", "PrintHouse"]))
        for _ in range(rng.randint(2, 5)):
            expense(base + timedelta(days=rng.randint(0, 27)), "Travel", "Client visit",
                    int(rng.lognormvariate(11.0, 0.3)), rng.choice(["Air", "Hotel"]))
        # same vendor, same day, different purchases (not duplicates)
        expense(base + timedelta(days=10), "Logistics", "Freight - inbound", rng.randint(80_000, 120_000), "Haulers")
        expense(base + timedelta(days=10), "Logistics", "Freight - outbound", rng.randint(80_000, 120_000), "Haulers")

    # --- planted anomalies (inside the last 60 days)
    recent = [AS_OF - timedelta(days=x) for x in range(2, 58)]
    for _ in range(rng.randint(1, 3)):  # duplicate payments that overpay an invoice
        cust = rng.randint(1, n_cust)
        day = rng.choice(recent)
        pid, price, cost = rng.choice(prods)
        o = order(cust, day, [(pid, 2, price, cost)], 0)
        inv += 1
        c.execute("INSERT INTO invoices(id,invoice_number,order_id,customer_id,issue_date,due_date,total_cents,status)"
                  " VALUES (?,?,?,?,?,?,?,'paid')", (inv, f"I-{inv}", o, cust, day.isoformat(),
                                                    (day + timedelta(days=30)).isoformat(), 2 * price))
        for k in range(2):
            pay += 1
            c.execute("INSERT INTO payments VALUES (?,?,?,?,?,?,?)",
                      (pay, inv, cust, min(AS_OF, day + timedelta(days=k)).isoformat(), 2 * price, "card", f"R{pay}"))
        planted.duplicate_payment.add(pay)
    for _ in range(rng.randint(1, 3)):  # duplicate expenses
        day = rng.choice(recent)
        amt = int(rng.lognormvariate(11.0, 0.3))  # an ordinary amount: only the duplication is anomalous
        expense(day, "Travel", "Conference hotel", amt, "Hotel")
        planted.duplicate_expense.add(expense(day + timedelta(days=1), "Travel", "Conference hotel", amt, "Hotel"))
    for _ in range(rng.randint(1, 3)):  # expense outliers
        planted.expense_outlier.add(expense(rng.choice(recent), "Marketing", "Sponsorship",
                                            int(rng.lognormvariate(12.2, 0.0) * rng.uniform(15, 40)), "Events"))
    for _ in range(rng.randint(1, 3)):  # unusual discounts
        cust = rng.randint(1, n_cust)
        pid, price, cost = rng.choice(prods)
        planted.unusual_discount.add(order(cust, rng.choice(recent), [(pid, 3, price, cost)], rng.uniform(0.35, 0.5)))
    for _ in range(rng.randint(1, 2)):  # below-cost sales
        cust = rng.randint(1, n_cust)
        pid, price, cost = rng.choice(prods)
        planted.sold_below_cost.add(order(cust, rng.choice(recent), [(pid, 2, int(cost * 0.8), cost)], 0))
    spike_customers = rng.sample(range(1, n_cust + 1), rng.randint(1, 3))
    for cust in spike_customers:  # order spikes: an order the customer has never come close to before
        hist = sorted(r[0] for r in c.execute("SELECT total_cents FROM orders WHERE customer_id=?", (cust,)))
        target = max(25 * hist[len(hist) // 2], 6 * hist[-1]) if hist else 10_000_000
        pid, price, cost = max(prods, key=lambda p: p[1])
        q = max(1, int(target / price) + 1)
        planted.customer_order_spike.add(order(cust, rng.choice(recent[:20]), [(pid, q, price, cost)], 0))
    c.execute("COMMIT")
    c.close()
    return planted


TYPE_MAP = {"possible_duplicate_payment": "duplicate_payment", "possible_duplicate_expense": "duplicate_expense",
            "expense_outlier": "expense_outlier", "unusual_discount": "unusual_discount",
            "sold_below_cost": "sold_below_cost", "customer_order_spike": "customer_order_spike"}
# Minimum precision per type. Rule-based types must be exact; statistical types tolerate rare noise.
MIN_PRECISION = {"duplicate_payment": 1.0, "duplicate_expense": 1.0, "sold_below_cost": 1.0,
                 "unusual_discount": 1.0, "expense_outlier": 0.6, "customer_order_spike": 0.6}


@pytest.mark.parametrize("seed", [11, 23, 37, 41, 59, 73])
@pytest.mark.parametrize("profile", ["retail", "wholesale"])
def test_detector_recall_and_precision_on_independent_data(tmp_path: Path, seed: int, profile: str) -> None:
    db = tmp_path / f"biz_{profile}_{seed}.db"
    planted = build_business(db, seed, profile)
    conn = connect(db, "readonly")
    result = detect_anomalies(conn, lookback_days=60, sensitivity="medium", as_of=AS_OF, max_results=200)
    conn.close()
    found: dict[str, set[int]] = {k: set() for k in TYPE_MAP.values()}
    for f in result["findings"]:
        if f["type"] in TYPE_MAP:
            found[TYPE_MAP[f["type"]]].add(f["record_id"])
    report = {}
    for kind, expected in planted.__dict__.items():
        got = found[kind]
        tp = len(expected & got)
        recall = tp / len(expected) if expected else 1.0
        precision = tp / len(got) if got else 1.0
        report[kind] = (recall, precision, len(expected), len(got))
        assert recall == 1.0, (kind, report)
        assert precision >= MIN_PRECISION[kind], (kind, report)
