"""Deterministic TEST provider - clearly labelled simulation, NOT an AI model.

Purpose: run the full application and the automated test-suite without paid API
credits. It routes requests with simple keyword rules (unlike the real LLM, which
selects tools dynamically from the MCP tool descriptions) but still executes REAL
MCP tool calls and composes answers strictly from the returned data.

``ScriptedProvider`` replays a fixed script of tool calls / text - used by tests to
simulate malicious or malformed model behaviour.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.llm.base import (
    ChatSession, HistoryMessage, LLMProvider, ProviderInfo, TextDelta, ToolCall, ToolCalls, ToolDef,
)

SIM_BANNER = "_Simulated response from the deterministic test provider (not an AI model)._\n\n"


def _call(name: str, **args: Any) -> ToolCall:
    return ToolCall(id=f"sim_{uuid.uuid4().hex[:8]}", name=name, arguments=args)


def _money(v: Any) -> str:
    return f"{v:,.2f}" if isinstance(v, int | float) else str(v)


class DeterministicProvider(LLMProvider):
    def __init__(self) -> None:
        self.info = ProviderInfo(name="deterministic", model="rule-based-simulator", simulated=True,
                                 label="Deterministic test provider (simulated, not AI)")

    def start_session(self, system_prompt: str, history: list[HistoryMessage], user_message: str,
                      tools: list[ToolDef]) -> ChatSession:
        return DeterministicSession(history, user_message, {t.name for t in tools})


class DeterministicSession(ChatSession):
    def __init__(self, history: list[HistoryMessage], message: str, available: set[str]):
        self.history, self.msg, self.available = history, message, available
        self.results: list[tuple[ToolCall, dict[str, Any]]] = []
        self.stage = 0

    # ------------------------------------------------------------- planning --
    def _plan(self) -> list[ToolCall] | str:
        m = self.msg.lower()
        num = re.search(r"(\d+(?:\.\d+)?)\s*%", m)
        days = re.search(r"(\d+)\s*days?", m)
        months = re.search(r"(?:last|past)\s+(\d+|six|three|twelve)\s+months", m)
        cat = next((c for c in ("furniture", "electronics", "networking", "office supplies", "printing", "software")
                    if c in m), None)
        if re.search(r"\b(price|prices)\b", m) and num and re.search(r"increase|raise|decrease|reduce|lower|cut", m):
            pct = float(num.group(1)) * (-1 if re.search(r"decrease|reduce|lower|cut", m) else 1)
            if re.search(r"what if|simulate|impact", m):
                return [_call("simulate_price_change", percent=pct, **({"category": cat.title()} if cat else {}))]
            if cat:
                return [_call("propose_price_adjustment", percent=pct, category=cat.title(),
                              reason=f"User request: {self.msg[:200]}")]
            ids = self._ids_from_history()
            if not ids:
                return ("Which products should I change? Please name a category (e.g. Furniture) or list the "
                        "products, or first ask me to identify products (e.g. those that need restocking).")
            return [_call("propose_price_adjustment", percent=pct, product_ids=ids,
                          reason=f"User request: {self.msg[:200]}")]
        if re.search(r"why .*profit|profit .*(decreas|drop|fall|declin|down)", m):
            return [_call("analyze_profit_change", period="this_month")]
        if re.search(r"overdue|past due|late", m):
            return [_call("get_overdue_invoices", min_days_overdue=int(days.group(1)) if days else 1)]
        if re.search(r"outstanding|owe|balance|receivable", m):
            return [_call("get_customer_balances", top_n=10)]
        if re.search(r"restock|low.stock|reorder|out of stock", m):
            return [_call("get_low_stock_products")]
        if re.search(r"unusual|anomal|suspicious|odd|fraud", m):
            return [_call("detect_anomalies", lookback_days=60)]
        if "report" in m:
            rtype = ("executive_summary" if "executive" in m else "receivables" if "receivable" in m
                     else "inventory" if "inventory" in m else "financial_performance")
            return [_call("generate_business_report", report_type=rtype, period="last_month")]
        if re.search(r"revenue|sales", m) and re.search(r"month|compare|trend", m):
            n = {"six": 6, "three": 3, "twelve": 12}.get(months.group(1), None) if months else None
            n = n or (int(months.group(1)) if months and months.group(1).isdigit() else 6)
            return [_call("get_monthly_trend", months=n)]
        cust = re.search(r"(?:history|details|profile) (?:of|for) ([\w&' .-]{3,60})", self.msg, re.I)
        if cust:
            return [_call("search_records", entity="customers", query=cust.group(1).strip(" ?."), limit=1)]
        if re.search(r"summary|how are we doing|performance", m):
            return [_call("get_financial_summary", period="this_month")]
        return ("I'm the deterministic test provider, so I only recognise a fixed set of requests: outstanding "
                "balances, overdue invoices, revenue trends, profit changes, restocking, anomalies, reports, "
                "customer history and price changes. Configure LLM_PROVIDER=gemini for open-ended questions.")

    def _ids_from_history(self) -> list[int]:
        for h in reversed(self.history):
            if h.role == "assistant":
                ids = [int(x) for x in re.findall(r"#(\d+)\b", h.content)]
                if ids:
                    return sorted(set(ids))[:50]
        return []

    # --------------------------------------------------------------- stepping --
    async def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | ToolCalls]:
        self.stage += 1
        if self.stage == 1 and allow_tools:
            plan = self._plan()
            if isinstance(plan, str):
                for chunk in _chunks(SIM_BANNER + plan):
                    yield TextDelta(chunk)
                return
            yield ToolCalls([c for c in plan if c.name in self.available] or [])
            if not any(c.name in self.available for c in plan):
                for chunk in _chunks(SIM_BANNER + "That action is not available for your role."):
                    yield TextDelta(chunk)
            return
        # Chained step: customer search -> history
        if self.results and self.results[-1][0].name == "search_records" and allow_tools and self.stage == 2:
            data = self.results[-1][1].get("data") or {}
            recs = data.get("records") or []
            if recs:
                yield ToolCalls([_call("get_customer_history", customer_id=recs[0]["id"])])
                return
        for chunk in _chunks(SIM_BANNER + self._answer()):
            yield TextDelta(chunk)

    def add_tool_results(self, results: list[tuple[ToolCall, dict[str, Any]]]) -> None:
        self.results.extend(results)

    # -------------------------------------------------------------- answering --
    def _answer(self) -> str:
        parts = []
        for call, res in self.results:
            ref = res.get("evidence_id", "")
            cite = f" [{ref}]" if ref else ""
            if res.get("status") != "ok":
                parts.append(f"The tool `{call.name}` returned an error: {res.get('error')}{cite}")
                continue
            parts.append(_format(call.name, res.get("data") or {}, cite))
        return "\n\n".join(parts) or "No results."


def _format(tool: str, d: dict[str, Any], cite: str) -> str:
    if tool == "get_customer_balances":
        rows = "\n".join(f"| {c['name']} | {_money(c['outstanding_balance'])} | {_money(c['overdue_amount'])} | "
                         f"{c['oldest_days_overdue']} |" for c in d.get("customers", []))
        return (f"**Customers with the highest outstanding balances**{cite} (total A/R "
                f"{_money(d.get('total_accounts_receivable'))}):\n\n| Customer | Outstanding | Overdue | Oldest days overdue |\n"
                f"|---|---:|---:|---:|\n{rows}")
    if tool == "get_overdue_invoices":
        rows = "\n".join(f"| {i['invoice_number']} | {i['customer_name']} | {_money(i['outstanding'])} | {i['days_overdue']} |"
                         for i in d.get("invoices", [])[:15])
        custs = sorted({i["customer_name"] for i in d.get("invoices", [])})
        return (f"**{d.get('invoice_count')} invoices** at least {d.get('min_days_overdue')} days overdue, totalling "
                f"**{_money(d.get('total_overdue'))}** across {d.get('distinct_customers')} customers{cite}.\n\n"
                f"Customers: {', '.join(custs[:20])}\n\n| Invoice | Customer | Outstanding | Days overdue |\n|---|---|---:|---:|\n{rows}")
    if tool == "get_monthly_trend":
        rows = "\n".join(f"| {r['month']}{' (partial)' if r['partial_month'] else ''} | {_money(r['revenue'])} | "
                         f"{r.get('revenue_change_pct_vs_prior_month') if r.get('revenue_change_pct_vs_prior_month') is not None else '-'} |"
                         for r in d.get("months", []))
        return (f"**Monthly revenue**{cite}\n\n| Month | Revenue | Change vs prior month (%) |\n|---|---:|---:|\n{rows}\n\n"
                f"Highest complete month: {d.get('highest_revenue_month')}; lowest: {d.get('lowest_revenue_month')}.")
    if tool == "analyze_profit_change":
        drivers = "\n".join(f"- {x['component']}: change {_money(x['change'])}, profit impact {_money(x['profit_impact'])}"
                            for x in d.get("verified_drivers", []))
        exp = "\n".join(f"- {x['category']}: {_money(x['prior'])} -> {_money(x['current'])}"
                        for x in d.get("expense_category_changes", [])[:3])
        hyp = "\n".join(f"- {h}" for h in d.get("hypotheses_unverified", [])) or "- none"
        return (f"**Net operating profit changed by {_money(d.get('net_operating_profit_change'))}** "
                f"({d['current_period']['start_date']}..{d['current_period']['end_date']} vs "
                f"{d['prior_period']['start_date']}..{d['prior_period']['end_date']}){cite}.\n\n"
                f"**Verified drivers:**\n{drivers}\n\nLargest expense changes:\n{exp}\n\n"
                f"Reconciliation: {d.get('reconciliation')}\n\n**Hypotheses (not verified):**\n{hyp}")
    if tool == "get_low_stock_products":
        rows = "\n".join(f"| #{p['product_id']} | {p['name']} | {p['quantity_on_hand']} | {p['reorder_level']} | "
                         f"{p['suggested_order_quantity']} | {_money(p['estimated_restock_cost'])} |" for p in d.get("products", []))
        return (f"**{d.get('product_count')} products need restocking** ({d.get('out_of_stock_count')} out of stock), "
                f"estimated cost {_money(d.get('estimated_total_restock_cost'))}{cite}.\n\n"
                f"| ID | Product | On hand | Reorder level | Suggested qty | Est. cost |\n|---|---|---:|---:|---:|---:|\n{rows}")
    if tool == "detect_anomalies":
        rows = "\n".join(f"- **{f['severity']}** - {f['summary']} _(method: {f['method']})_" for f in d.get("findings", [])[:10])
        return f"**{d.get('total_findings')} anomaly signals** in the last {d.get('lookback_days')} days{cite}:\n\n{rows}\n\n{d.get('disclaimer')}"
    if tool == "generate_business_report":
        hl = "\n".join(f"- {h}" for h in d.get("highlights", []))
        return f"**{d.get('title')}** ({d['period']['start_date']} to {d['period']['end_date']}){cite}\n\n{hl}"
    if tool.startswith("propose_"):
        recs = d.get("preview", {}).get("records", [])
        rows = "\n".join(f"- {r['label']}: " + ", ".join(f"{f['field']} {f['before']} -> {f['after']}" for f in r["fields"])
                         for r in recs[:15])
        return (f"I've prepared approval request **{d.get('summary')}**{cite}. Nothing has changed yet - review and "
                f"approve or reject it in the Approval Center.\n\n{rows}")
    if tool == "simulate_price_change":
        a = d.get("annualized_estimate", {})
        return (f"Simulation (no data changed){cite}: a {d.get('percent')}% price change on {d.get('products_affected')} "
                f"products would change annualized revenue by about {_money(a.get('revenue_change'))} assuming "
                f"{d['assumptions']['volume_change_pct']}% volume change.")
    if tool == "get_customer_history":
        c, lt = d.get("customer", {}), d.get("lifetime", {})
        return (f"**{c.get('name')}** ({c.get('segment')}){cite}: {lt.get('orders')} orders worth "
                f"{_money(lt.get('order_value'))}, outstanding {_money(lt.get('outstanding_balance'))}, "
                f"average days to pay {lt.get('avg_days_to_pay')}.")
    if tool == "get_financial_summary":
        return (f"Revenue {_money(d.get('revenue'))}, gross profit {_money(d.get('gross_profit'))}, operating expenses "
                f"{_money(d.get('operating_expenses'))}, net operating profit {_money(d.get('net_operating_profit'))}{cite}.")
    if tool == "search_records":
        return f"Found {d.get('total_matches')} matching {d.get('entity')}{cite}."
    return f"`{tool}` completed{cite}."


def _chunks(text: str, size: int = 48) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)]


# ------------------------------------------------------------- test scripts --
class ScriptedProvider(LLMProvider):
    """Replays a scripted conversation. Each script item is either a list of
    (tool_name, arguments) tuples (a tool-calling step) or a string (final text)."""

    def __init__(self, script: list[list[tuple[str, Any]] | str]):
        self.script = script
        self.sessions: list[ScriptedSession] = []
        self.info = ProviderInfo(name="scripted", model="test-script", simulated=True, label="Scripted test provider")

    def start_session(self, system_prompt: str, history: list[HistoryMessage], user_message: str,
                      tools: list[ToolDef]) -> ChatSession:
        s = ScriptedSession(list(self.script), system_prompt, [t.name for t in tools])
        self.sessions.append(s)
        return s


class ScriptedSession(ChatSession):
    def __init__(self, script: list[Any], system_prompt: str, tool_names: list[str]):
        self.script, self.system_prompt, self.tool_names = script, system_prompt, tool_names
        self.received: list[tuple[ToolCall, dict[str, Any]]] = []
        self.allow_tools_history: list[bool] = []

    async def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | ToolCalls]:
        self.allow_tools_history.append(allow_tools)
        if not self.script:
            yield TextDelta("(script exhausted)")
            return
        item = self.script.pop(0)
        if isinstance(item, str):
            yield TextDelta(item)
        elif allow_tools:
            yield ToolCalls([ToolCall(id=f"s{i}_{uuid.uuid4().hex[:6]}", name=n, arguments=a) for i, (n, a) in enumerate(item)])
        else:
            yield TextDelta("(tools disabled)")

    def add_tool_results(self, results: list[tuple[ToolCall, dict[str, Any]]]) -> None:
        self.received.extend(results)
