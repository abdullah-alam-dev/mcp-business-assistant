"""Evidence verifier (F-H4, F-L12): citation-scoped, field-, unit- and precision-aware."""

from __future__ import annotations

import pytest

from app.agent.grounding import Evidence, verify_answer

BAL = Evidence("T1", "get_customer_balances", {
    "total_accounts_receivable": 781894.72,
    "customers": [{"customer_id": 14, "name": "Nimbus Cloud Labs", "outstanding_balance": 108342.43,
                   "overdue_amount": 24510.0, "open_invoices": 9, "credit_utilization_pct": 43.3}]},
    {"top_n": 10})
LOW = Evidence("T2", "get_low_stock_products", {
    "product_count": 11, "out_of_stock_count": 3, "estimated_total_restock_cost": 162862.0,
    "products": [{"product_id": 8, "name": '27" 4K Monitor', "quantity_on_hand": 4, "reorder_level": 20}]})
FIN = Evidence("T3", "analyze_profit_change", {
    "current": {"revenue": 435490.52, "net_operating_profit": -14224.79},
    "prior": {"revenue": 613725.6, "net_operating_profit": 86438.91},
    "net_operating_profit_change": -100663.7, "net_operating_profit_change_pct": -116.46})


def v(text: str, *ev: Evidence, user: str = "") -> dict:
    return verify_answer(text, list(ev) or [BAL, LOW, FIN], user)


MARGIN = Evidence("T4", "get_financial_summary", {
    "current": {"revenue": 470936.33, "gross_profit": 163539.17, "gross_margin_pct": 34.73,
                "net_margin_pct": 10.11},
    "prior": {"revenue": 404939.70, "gross_profit": 150141.70, "gross_margin_pct": 37.08}})


@pytest.mark.parametrize("text", [
    "Gross margin was 34.73% [T4].",   # gross_margin_pct is a margin, not gross profit
    "Net margin was 10.11% [T4].",     # net_margin_pct is a margin, not net profit
    "Gross margin 34.73% (prior 37.08%) [T4].",
    "Gross profit was $163,539.17 [T4].",
])
def test_margin_fields_belong_to_the_margin_family(text: str) -> None:
    r = v(text, MARGIN)
    assert r["unsupported"] == 0 and r["misattributed"] == 0 and r["score"] == 1.0, r["issues"]


@pytest.mark.parametrize("text,bad", [
    ("Gross profit was 34.73% [T4].", "34.73%"),        # a margin ratio is not gross profit
    ("Gross margin was $163,539.17 [T4].", "$163,539.17"),  # a profit amount is not a margin
])
def test_margin_and_profit_amounts_are_not_interchangeable(text: str, bad: str) -> None:
    r = v(text, MARGIN)
    assert bad in r["unmatched"], r["issues"]


@pytest.mark.parametrize("text", [
    "Total receivables are $781,894.72 [T1].",
    "Nimbus Cloud Labs owes $108,342.43, of which $24,510.00 is overdue across 9 invoices [T1].",
    "Credit utilization is 43.3% [T1].",
    "11 products need restocking, 3 are out of stock, costing about $162,862 [T2].",
    "Receivables are roughly $781.9K [T1].",
    "Revenue fell from $613,725.60 to $435,490.52 [T3].",
    "Net operating profit decreased by $100,663.70 (-116.46%) [T3].",
])
def test_correct_claims_verify(text: str) -> None:
    r = v(text)
    assert r["unsupported"] == 0 and r["misattributed"] == 0 and r["score"] == 1.0, r["issues"]


@pytest.mark.parametrize("text,bad", [
    ("Net profit this month was $1,309 [T1].", "$1,309"),                    # matches nothing (ids excluded)
    ("Nimbus Cloud Labs is customer 14 and owes $14 [T1].", "$14"),          # id 14 must not verify money
    ("There are 57 overdue invoices [T1].", "57"),                           # counts are checked
    ("Receivables are $780,000.00 [T1].", "$780,000.00"),                    # precise but wrong
    ("Revenue grew 26% [T3].", "26%"),                                        # fabricated percentage
    ("Nimbus owes $9 [T1].", "$9"),                                           # 9 is a COUNT, not money
])
def test_fabricated_or_wrong_unit_claims_are_flagged(text: str, bad: str) -> None:
    r = v(text)
    assert bad in r["unmatched"], r


def test_misattributed_citation_detected() -> None:
    r = v("Restock cost is $162,862 [T1].")  # value exists, but in T2, not the cited T1
    assert r["misattributed"] == 1 and r["issues"][0]["detail"].endswith("T2")


def test_precision_matters() -> None:
    assert v("Receivables are $781,894.72 [T1].")["verified"] == 1
    approx = v("Receivables are $781,894 [T1].")  # truncated, not rounded
    assert approx["approximate"] == 1 and approx["unsupported"] == 0
    assert v("Receivables are $781,899.72 [T1].")["unsupported"] == 1


def test_derived_values_are_labelled() -> None:
    r = v("Revenue fell by $178,235.08 [T3].")  # 613725.60 - 435490.52
    assert r["derived"] == 1 and r["unsupported"] == 0


def test_numbers_echoed_from_question_or_parameters_are_context() -> None:
    r = v("As requested, here are the top 10 customers and a 5% scenario [T1].", user="show top 10, try 5%")
    assert r["context"] == 2 and r["numeric_claims"] == 0


def test_table_rows_inherit_caption_citation() -> None:
    text = ("Customers with the largest balances [T1]:\n\n| Customer | Balance |\n|---|---:|\n"
            "| Nimbus Cloud Labs | $108,342.43 |\n| Fake Corp | $55,555.55 |")
    r = v(text)
    assert r["verified"] == 1 and r["unmatched"] == ["$55,555.55"]


def test_uncited_numbers_are_checked_against_all_evidence() -> None:
    r = v("We have 11 low-stock products and $1.23 in magic.")
    assert r["verified"] == 1 and r["unsupported"] == 1 and r["uncited_claims"] == 2


def test_digits_inside_entity_names_are_not_claims() -> None:
    r = v('The 27" 4K Monitor has 4 units on hand against a reorder level of 20 [T2].')
    assert r["numeric_claims"] == 2 and r["verified"] == 2


def test_dates_ids_and_codes_are_ignored() -> None:
    r = v("Invoice INV-2026-01309 (#1309) for SKU ELE-1008 was due 2026-02-25 in Q1 [T1].")
    assert r["numeric_claims"] == 0


def test_written_dates_are_not_claims() -> None:
    """Regression from the live Gemini run: 'as of November 28, 2026' produced a false 'unsupported 28'."""
    r = v("As of November 28, 2026 (and 3 Oct 2026), receivables are $781,894.72 [T1].")
    assert r["numeric_claims"] == 1 and r["verified"] == 1


SIM = Evidence("T5", "simulate_price_change", {
    "products": [{"product_id": 8, "name": '27" 4K Monitor', "current_price": 429.0, "new_price": 463.32,
                  "unit_cost": 322.56, "units_sold_lookback": 118, "new_margin_pct": 30.38}]})
REC = Evidence("T6", "get_record", {"id": 8, "name": '27" 4K Monitor', "unit_price": 429.0, "unit_cost": 322.56,
                                    "quantity_on_hand": 31})


def test_unit_price_and_unit_cost_are_money_not_counts() -> None:
    """Regression from the live Gemini run: every 'Unit Cost' cell of a price simulation was flagged unsupported
    because the 'unit' token classified unit_cost (and unit_price) as a count."""
    table = ("Simulation [T5]:\n\n| Product | Current Price | New Price | Unit Cost | Units Sold |\n|---|---|---|---|---|\n"
             '| 27" 4K Monitor | $429.00 | $463.32 | $322.56 | 118 |')
    r = v(table, SIM)
    assert r["verified"] == 4 and r["unmatched"] == []
    r = v('The 27" 4K Monitor sells at a unit price of $429.00 and costs $322.56 per unit, with 31 on hand [T6].', REC)
    assert r["verified"] == 3 and r["unmatched"] == []


def test_metric_word_right_after_the_figure_wins_over_a_distant_one() -> None:
    """Regression from the live Gemini run: '... by outstanding balance, but currently has $0.00 overdue' was
    flagged misattributed (outstanding) although the figure is explicitly the overdue amount."""
    ev = Evidence("T1", "get_customer_balances", {"customers": [
        {"customer_id": 40, "name": "Northstar Bank", "outstanding_balance": 67874.2, "overdue_amount": 0.0}]})
    for figure in ("$0.00", "**$0.00**"):
        r = v(f"Northstar Bank ranks high by outstanding balance, but currently has {figure} overdue [T1].", ev)
        assert r["verified"] == 1 and r["misattributed"] == 0
    # a metric phrase directly before the figure still decides it
    r = v("Northstar Bank has an outstanding balance of $67,874.20 overdue for review [T1].", ev)
    assert r["verified"] == 1 and r["misattributed"] == 0
    # a verb after the figure is not a metric: this expense amount stays an expense
    exp = Evidence("T2", "detect_anomalies", {"findings": [{"type": "expense_outlier", "expenses": [
        {"expense_id": 307, "category": "Marketing", "amount": 48500.0}]}]})
    r = v("A Marketing expense booked by the events team for **$48,500.00** paid to ExpoEvents Intl [T2].", exp)
    assert r["verified"] == 1 and r["misattributed"] == 0


def test_entity_named_by_a_shorter_form_is_the_same_entity() -> None:
    """Live QA: a Harbor Logistics figure was flagged misattributed with "text says 'logistics', value belongs
    to 'harbor logistics'": the nested shorter label was picked over the full name it is part of."""
    ev = Evidence("T1", "aggregate_records", {
        "groups": [{"group": "Harbor Logistics", "total_amount": 7357.92}, {"group": "Logistics", "total_amount": 9100.0},
                   {"group": "Zephyr Travel", "total_amount": 1200.0}]})
    for text in ("Payments to Harbor Logistics totalled $7,357.92 [T1].", "Harbor Logistics received $7,357.92 [T1].",
                 "- $7,357.92 Harbor Logistics [T1]"):
        r = v(text, ev)
        assert r["verified"] == 1 and r["misattributed"] == 0, text
    r = v("Logistics as a category came to $9,100.00 [T1].", ev)  # the shorter name on its own still works
    assert r["verified"] == 1
    # a genuinely different entity is still caught
    r = v("Zephyr Travel spent $7,357.92 [T1].", ev)
    assert r["misattributed"] == 1
