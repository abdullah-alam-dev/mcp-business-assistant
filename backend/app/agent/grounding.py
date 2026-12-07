"""Evidence verification for numeric claims in assistant answers (F-H4, F-L12).

For every figure in the answer the verifier determines WHICH evidence it is attributed to
(its ``[T#]`` citations, inherited from its paragraph / table caption), WHAT kind of
quantity it is (money, percent, count, plain number) and HOW PRECISELY it is stated, and
then checks it only against compatible values from the cited tool results:

* ``verified``      equals a same-kind value in the cited evidence at the displayed precision
* ``approximate``   a truncated / last-digit rounding of such a value
* ``derived``       difference, sum or ratio (percent) of two compatible cited values
* ``misattributed`` not supported by the cited evidence but present in another tool result
* ``unsupported``   no compatible value anywhere -> treated as a likely fabrication
* ``context``       echoed from the user's question or used as a tool parameter (not a claim)

Semantic attribution (beyond numeric equality): every evidence value carries the METRIC family of
its field (revenue, net profit, outstanding, overdue, cost, price, ...), the ENTITY labels of the
record it belongs to (customer / supplier / product / category names) and its PERIOD (current vs
prior period, or the month of a trend row). Every claim gets the metric, entity and period cues
of its own clause (or of its table column header and row). A number that only matches a value
of a different metric, entity or period is ``misattributed`` - e.g. Zephyr's balance attributed
to Nimbus, last month's revenue reported as this month's, or net profit called revenue. When a
claim's clause names no metric, entity or period, its meaning cannot be checked: it is still
counted as supported but reported as ``numeric_only``.

Identifiers (``id``, ``*_id``, versions, document numbers, SKUs, dates) are never evidence,
so a fabricated "$1,309" cannot be "verified" by invoice id 1309, and "26%" cannot be
verified by customer id 26. Integers of any size are checked as counts.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any

Kind = str  # "money" | "percent" | "count" | "number" | "id"

# Field-name classification works on underscore-separated TOKENS (never substrings:
# "total_accounts_receivable" contains "count" but is money).
_ID_TOKENS = {"id", "ids", "version", "rank", "jti", "number", "sku", "year"}
_PERCENT_TOKENS = {"pct", "percent", "rate", "share"}
_NUMBER_TOKENS = {"z", "score", "threshold", "elasticity", "avg", "cover", "ratio", "mad", "daily", "median_prior"}
_COUNT_TOKENS = {"count", "units", "unit", "quantity", "days", "day", "orders", "entries", "returned", "matches",
                 "months", "steps", "size", "invoices", "findings", "calls", "records", "lines", "n", "checked",
                 "affected", "customers", "products", "supplied", "level"}
# Amount tokens outrank count tokens: unit_price / unit_cost are money even though "unit" is a count token.
_MONEY_TOKENS = {"price", "cost"}


# metric family -> (field-name tokens, text phrases). Checked in order (specific before generic).
_FAMILIES: list[tuple[str, set[str], tuple[str, ...]]] = [
    ("gross_profit", {"gross"}, ("gross profit",)),
    ("net_profit", {"net", "profit_impact"}, ("net operating profit", "net profit", "operating profit")),
    ("margin", {"margin"}, ("margin",)),
    ("cogs", {"cogs"}, ("cogs", "cost of goods")),
    ("overdue", {"overdue"}, ("overdue", "past due")),
    ("outstanding", {"outstanding", "receivable", "balance", "ar"},
     ("outstanding", "receivable", "receivables", "balance", "owes", "owe", "owed", "a/r")),
    ("revenue", {"revenue", "sales"}, ("revenue", "sales", "turnover")),
    ("expense", {"expense", "expenses", "opex"}, ("operating expenses", "expense", "expenses", "spending", "spend", "opex")),
    ("cash", {"cash", "paid", "payment", "payments"}, ("cash", "collected", "paid", "payment")),
    ("credit_limit", {"limit"}, ("credit limit",)),
    ("discount", {"discount"}, ("discount",)),
    ("price", {"price"}, ("price", "priced")),
    ("cost", {"cost"}, ("cost", "costs", "costing", "costed")),
]
_GENERIC_PROFIT = ("profit",)
_LABEL_KEYS = {"name", "customer_name", "supplier_name", "label", "product", "category", "product_category",
               "component", "group", "supplier", "entity"}
_PERIOD_KEYS = {"current": "current", "current_period": "current", "prior": "prior", "prior_period": "prior"}
_MONTH_NUM = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                           "nov", "dec"], 1)}
_PRIOR_CUES = re.compile(r"\b(prior|previous|preceding|last month|last period|a month earlier|before that)\b", re.I)
_CURRENT_CUES = re.compile(r"\b(this month|this period|current|currently|month[- ]to[- ]date|so far this)\b", re.I)
_MONTH_TEXT = re.compile(r"\b(?:(\d{4})-(\d{2})|(" + "|".join(_MONTH_NUM) + r")[a-z]*\.?(?:\s+(\d{4}))?)\b", re.I)


def _family_from_tokens(toks: set[str]) -> str | None:
    # A field naming a margin is a ratio, never a profit amount. Compound names such as
    # gross_margin_pct / net_margin_pct also contain the "gross" / "net" tokens, and the
    # ordered scan below would claim them for the profit families - while the text side
    # classifies "Gross margin 34.12%" as margin. That disagreement flagged true margin
    # figures as misattributed whenever no coincidentally equal, unclassified value
    # happened to be in the evidence pool (a calendar-dependent failure: the report's
    # "last month" window changes the pool). Margin therefore takes precedence here.
    if "margin" in toks:
        return "margin"
    for fam, keys, _ in _FAMILIES:
        if toks & keys:
            return fam
    if "profit" in toks:
        return "net_profit"
    return None


def _tokens(key: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", key.lower()) if t}


_MONTHS = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_SKIP_TOKENS = re.compile(
    rf"\b{_MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS}\b(?:\s+\d{{4}})?|"
    r"\[T\d+(?:,\s*T\d+)*\]|\b\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+Z?)?\b|\b\d{4}-\d{2}\b|\b[A-Z]{2,5}-\d{3,}(?:-\d+)*\b|"
    r"#\d+\b|\b\d{1,2}:\d{2}\b|\bT\d+\b|\bQ[1-4]\b")
_NUM = re.compile(
    r"(?P<cur>\$|USD\s?)?(?P<sign>[-−+])?(?P<cur2>\$)?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s?(?P<suf>%|percent\b|[kK]\b|[mM]\b|million\b|thousand\b|billion\b|bn\b)?")
_YEAR = re.compile(r"^(19|20)\d{2}$")


@dataclass
class Value:
    v: float
    kind: Kind
    source: str  # evidence id
    family: str | None = None
    labels: frozenset[str] = frozenset()
    period: str | None = None  # "current" | "prior" | "YYYY-MM"
    where: str = ""


@dataclass
class Claim:
    raw: str
    value: Decimal
    kind: Kind
    decimals: int
    scale: Decimal
    citations: list[str]
    line: str
    status: str = "unsupported"
    detail: str = ""
    family: str | None = None          # metric named by the claim's own clause / column
    family_any_profit: bool = False
    entities: frozenset[str] = frozenset()
    period: str | None = None          # "current" | "prior" | "MM" | "YYYY-MM"
    semantic: bool = False             # True when any metric/entity/period cue was found


def _kind_for_key(key: str, val: Any) -> Kind:
    toks = _tokens(key)
    if toks & _ID_TOKENS or key.lower() == "id":
        return "id"
    if toks & _PERCENT_TOKENS:
        return "percent"
    if toks & _NUMBER_TOKENS:
        return "number"
    if toks & _MONEY_TOKENS:
        return "money"
    if toks & _COUNT_TOKENS:
        return "count"
    return "count" if isinstance(val, int) else "money"


def _flatten(obj: Any, source: str, out: list[Value], key: str = "", field_hint: str | None = None,
             depth: int = 0, ancestors: tuple[str, ...] = (), labels: frozenset[str] = frozenset(),
             period: str | None = None) -> None:
    if depth > 12:
        return
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, int | float):
        if isinstance(obj, float) and not math.isfinite(obj):
            return
        kind = _kind_for_key(field_hint or key, obj)
        if kind != "id":
            fam = _family_from_tokens(_tokens(field_hint or key))
            for anc in reversed(ancestors):
                if fam:
                    break
                fam = _family_from_tokens(_tokens(anc))
            out.append(Value(float(obj), kind, source, fam, labels, period,
                             ".".join((*ancestors[-2:], field_hint or key))))
        return
    if isinstance(obj, str):
        if _tokens(key) & _ID_TOKENS or len(obj) > 2000:
            return
        for m in _NUM.finditer(_SKIP_TOKENS.sub(" ", obj)):
            try:
                out.append(Value(float(m.group("num").replace(",", "")), "number", source))
            except ValueError:
                pass
        return
    if isinstance(obj, dict):
        hint = obj.get("field") if isinstance(obj.get("field"), str) else None
        own = {str(v).strip().lower() for k, v in obj.items()
               if k in _LABEL_KEYS and isinstance(v, str) and 3 <= len(v.strip()) <= 80}
        if own:
            labels = frozenset(own)  # a record's own labels replace its parents' (nearest record wins)
        if isinstance(obj.get("month"), str):
            period = obj["month"]
        for k, v in obj.items():
            if isinstance(k, str) and any(ch.isdigit() for ch in k):  # categorical labels such as "90+", "1-30"
                for m in re.finditer(r"\d+(?:\.\d+)?", k):
                    out.append(Value(float(m.group(0)), "number", source))
            use_hint = hint if hint and k in ("before", "after", "value") else None
            _flatten(v, source, out, str(k), use_hint, depth + 1, (*ancestors, str(key)) if key else ancestors,
                     labels, _PERIOD_KEYS.get(str(k), period))
    elif isinstance(obj, list):
        for v in obj[:2000]:
            _flatten(v, source, out, key, field_hint, depth + 1, ancestors, labels, period)


def _strings(obj: Any, out: set[str], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, str):
        if 4 <= len(obj) <= 200 and any(ch.isdigit() for ch in obj):
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _strings(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:2000]:
            _strings(v, out, depth + 1)


def _context_numbers(obj: Any, out: set[Decimal]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        out.add(Decimal(str(obj)).normalize())
    elif isinstance(obj, dict):
        for v in obj.values():
            _context_numbers(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _context_numbers(v, out)
    elif isinstance(obj, str):
        for m in _NUM.finditer(obj):
            try:
                out.add(Decimal(m.group("num").replace(",", "")).normalize())
            except ArithmeticError:
                pass


def _assign_citations(text: str) -> list[tuple[str, list[str]]]:
    """Split into lines; each line inherits citations from itself, else its paragraph/table block."""
    lines = text.split("\n")
    blocks: list[list[int]] = []
    cur: list[int] = []
    for i, ln in enumerate(lines):
        if ln.strip() == "":
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(i)
    if cur:
        blocks.append(cur)
    cites_of = [re.findall(r"T\d+", " ".join(re.findall(r"\[(T\d+(?:,\s*T\d+)*)\]", ln))) for ln in lines]
    out: list[tuple[str, list[str]]] = [("", [])] * len(lines)
    prev_block_cites: list[str] = []
    for bi, block in enumerate(blocks):
        block_cites = sorted({c for i in block for c in cites_of[i]})
        is_table = all(lines[i].lstrip().startswith("|") for i in block)
        if is_table and not block_cites:
            nxt = blocks[bi + 1] if bi + 1 < len(blocks) else []
            nxt_cites = sorted({c for i in nxt for c in cites_of[i]}) if nxt and len(nxt) == 1 else []
            block_cites = prev_block_cites or nxt_cites
        for i in block:
            out[i] = (lines[i], cites_of[i] or block_cites)
        prev_block_cites = block_cites
    return out


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}")


def _blank(m: re.Match[str]) -> str:
    return " " * len(m.group(0))


def _parse_claims(text: str, labels: set[str], entity_labels: set[str] | None = None) -> list[Claim]:
    claims: list[Claim] = []
    rows = _assign_citations(text)
    header: list[str] | None = None
    entity_labels = entity_labels or set()
    for li, (line, cites) in enumerate(rows):
        is_table = line.lstrip().startswith("|")
        if not is_table:
            header = None
        elif li + 1 < len(rows) and _TABLE_SEP.match(rows[li + 1][0] or ""):
            header = [c.strip().lower() for c in line.strip().strip("|").split("|")]
            continue  # header row itself
        if is_table and _TABLE_SEP.match(line):
            continue
        masked = line
        for label in sorted((x for x in labels if x in masked), key=len, reverse=True):
            masked = masked.replace(label, " " * len(label))
        masked = _SKIP_TOKENS.sub(_blank, masked)
        masked = re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", _blank, masked)  # list markers
        line_claims: list[Claim] = []
        spans: list[tuple[int, int]] = []
        for m in _NUM.finditer(masked):
            num = m.group("num")
            start = m.start()
            if start > 0 and (masked[start - 1].isalnum() or masked[start - 1] in "_/"):
                continue  # part of a word / code such as "SKU1234" or "3x"
            nxt = masked[m.end("num"):m.end("num") + 1]
            if nxt and nxt.isalpha() and not m.group("suf"):
                if nxt.lower() == "x":
                    pass  # multipliers like "11.6x" are plain numbers
                else:
                    continue
            plain = num.replace(",", "")
            if _YEAR.match(plain) and not m.group("cur") and not m.group("cur2") and not m.group("suf"):
                continue
            suf = (m.group("suf") or "").lower()
            is_money = bool(m.group("cur") or m.group("cur2"))
            neg = m.group("sign") in ("-", "−")
            scale = Decimal(1)
            if suf in ("k", "thousand"):
                scale = Decimal(1000)
            elif suf in ("m", "million"):
                scale = Decimal(1_000_000)
            elif suf in ("billion", "bn"):
                scale = Decimal(1_000_000_000)
            if suf in ("%", "percent"):
                kind = "percent"
            elif is_money:
                kind = "money"
            elif "." not in plain and scale == 1:
                kind = "count"
            else:
                kind = "number"
            value = Decimal(plain) * (-1 if neg else 1)
            decimals = len(plain.split(".")[1]) if "." in plain else 0
            c = Claim(m.group(0).strip(), value, kind, decimals, scale, cites, line.strip()[:160])
            line_claims.append(c)
            spans.append((m.start(), m.end()))
        for idx, c in enumerate(line_claims):
            _attach_semantics(c, line, spans, idx, header if is_table else None, entity_labels)
        claims.extend(line_claims)
    return claims


def _clause(line: str, spans: list[tuple[int, int]], idx: int) -> tuple[str, str]:
    """Text belonging to claim ``idx``: from the previous number / clause boundary up to it, and a
    short tail after it (up to the next number or boundary)."""
    start, end = spans[idx]
    lo = spans[idx - 1][1] if idx else 0
    cut = max(line.rfind(ch, lo, start) for ch in (";", "|", ". ", ":"))
    before = line[max(lo, cut + 1):start]
    hi = spans[idx + 1][0] if idx + 1 < len(spans) else len(line)
    after = line[end:hi]
    # "(" ends this claim's tail: a parenthetical such as "(prior 37.08%)" introduces the
    # NEXT figure, so its period cue must not be attributed to this claim (doing so marked
    # the current period's margin as a prior-period claim and flagged it misattributed).
    stop = min([i for i in (after.find(ch) for ch in (";", "|", ". ", ",", "(")) if i >= 0] + [len(after), 40])
    return before, after[:stop]


def _find_family(text: str) -> tuple[str | None, bool, int]:
    """Nearest metric phrase to the END of ``text`` (returns family, generic-profit flag, distance)."""
    low = text.lower()
    best: tuple[str | None, bool, int] = (None, False, 10**6)
    for fam, _, phrases in _FAMILIES:
        for ph in phrases:
            for m in re.finditer(r"\b" + re.escape(ph) + r"\b", low):
                d = len(low) - m.end()
                if d < best[2]:
                    best = (fam, False, d)
    for ph in _GENERIC_PROFIT:
        for m in re.finditer(r"\b" + ph + r"\b", low):
            d = len(low) - m.end()
            if d < best[2] - 1:  # a more specific phrase at the same spot wins
                best = (None, True, d)
    return best


_ADJACENT = 10  # chars between a metric phrase and its figure that still count as "directly before"


def _leading_family(after: str) -> str | None:
    """Metric family of a phrase that immediately follows a figure ("$0.00 overdue", "$5 in revenue")."""
    low = after.lower().lstrip(" *_")  # skip markdown emphasis closing the figure: "**$0.00** overdue"
    for fam, _, phrases in _FAMILIES:
        if fam == "cash":  # "$48,500 paid to ExpoEvents": after a figure, paid/collected are verbs, not metrics
            continue
        for ph in phrases:
            if re.match(r"(?:in\s+)?" + re.escape(ph) + r"\b", low):
                return fam
    return None


def _attach_semantics(c: Claim, line: str, spans: list[tuple[int, int]], idx: int, header: list[str] | None,
                      entity_labels: set[str]) -> None:
    before, after = _clause(line, spans, idx)
    if header is not None:  # table cell: the column header names the metric; the row names the entity
        col = line[:spans[idx][0]].count("|") - 1
        head = header[col] if 0 <= col < len(header) else ""
        fam, anyp, _ = _find_family(head)
        row_text = line.lower()
        ents = {e for e in entity_labels if re.search(r"\b" + re.escape(e) + r"\b", row_text)}
        per_text = head
    else:
        fam, anyp, dist = _find_family(before)
        lead = _leading_family(after)
        if lead is not None and (dist >= _ADJACENT or (fam is None and not anyp)):
            # "... by outstanding balance, but has $0.00 overdue": a metric word directly after the figure
            # names it more reliably than a phrase further back; a phrase right before it still wins.
            fam, anyp = lead, False
        elif fam is None and not anyp:
            fam, anyp, _ = _find_family(after)
        low = before.lower()
        # The entity closest before the figure; for nested names ("logistics" inside "harbor logistics")
        # the full, longest name wins.
        found = [(m.end(), -m.start(), e) for e in entity_labels for m in re.finditer(r"\b" + re.escape(e) + r"\b", low)]
        ents = {max(found)[2]} if found else set()
        per_text = before + " " + after
    c.family, c.family_any_profit, c.entities = fam, anyp, frozenset(ents)
    # period cues
    rng = re.search(r"from\s+(\S+)\s+to\s+(\S+)", line, re.I)
    raw = c.raw
    period = None
    if rng and raw in rng.group(1):
        period = "prior"
    elif rng and raw in rng.group(2):
        period = "current"
    elif _PRIOR_CUES.search(per_text):
        period = "prior"
    elif _CURRENT_CUES.search(per_text):
        period = "current"
    mm = _MONTH_TEXT.search(per_text)
    if mm and period is None:
        if mm.group(1):
            period = f"{mm.group(1)}-{mm.group(2)}"
        else:
            num = _MONTH_NUM[mm.group(3).lower()[:3]]
            period = f"{mm.group(4)}-{num:02d}" if mm.group(4) else f"{num:02d}"
    c.period = period
    c.semantic = bool(fam or anyp or ents or period)


def _consistent(c: Claim, v: Value) -> tuple[bool, str]:
    """Does value ``v`` mean what the claim's text says it means?"""
    if c.family and v.family and c.family != v.family:
        return False, f"metric: text says {c.family.replace('_', ' ')}, value is {v.family.replace('_', ' ')}"
    if c.family_any_profit and v.family and v.family not in ("net_profit", "gross_profit", "margin"):
        return False, f"metric: text says profit, value is {v.family.replace('_', ' ')}"
    if c.entities and v.labels and not (c.entities & v.labels):
        return False, f"entity: text says {sorted(c.entities)[0]!r}, value belongs to {sorted(v.labels)[0]!r}"
    if c.period and v.period:
        if c.period in ("current", "prior") and v.period in ("current", "prior") and c.period != v.period:
            return False, f"period: text says {c.period} period, value is from the {v.period} period"
        if c.period not in ("current", "prior") and v.period not in ("current", "prior"):
            if not (v.period == c.period or v.period.endswith("-" + c.period)):
                return False, f"period: text says {c.period}, value is from {v.period}"
    return True, ""


_COMPAT = {"money": {"money", "number"}, "percent": {"percent", "number"}, "count": {"count", "number"},
           "number": {"money", "percent", "count", "number"}}


def _match(claim: Claim, v: float) -> str | None:
    """Return 'verified' / 'approximate' if v displays as the claim at the claim's precision."""
    target = abs(claim.value)
    scaled = Decimal(str(abs(v))) / claim.scale
    q = Decimal(1).scaleb(-claim.decimals)
    if scaled.quantize(q, rounding=ROUND_HALF_UP) == target:
        return "verified"
    if claim.kind != "count" and scaled.quantize(q, rounding=ROUND_DOWN) == target:
        return "approximate"  # truncated display of a real value (counts must match exactly)
    return None


def _derived(claim: Claim, vals: list[Value]) -> bool:
    nums = [x.v for x in vals if x.kind in ("money", "count", "number")][:200]
    if len(nums) < 2:
        return False
    target = float(abs(claim.value) * claim.scale)
    tol = float(Decimal(1).scaleb(-claim.decimals) * claim.scale) * 0.51
    if claim.kind == "percent":
        for a in nums:
            for b in nums:
                if b and a != b:
                    for cand in (a / b * 100, (a - b) / abs(b) * 100):
                        if abs(abs(cand) - target) <= tol:
                            return True
        return False
    for i, a in enumerate(nums):
        for b in nums[i + 1:]:
            if abs(abs(a - b) - target) <= tol or abs(abs(a + b) - target) <= tol:
                return True
    return False


@dataclass
class Evidence:
    evidence_id: str
    tool: str
    data: Any
    arguments: dict[str, Any] = field(default_factory=dict)


def verify_answer(text: str, evidence: list[Evidence], user_message: str = "") -> dict[str, Any]:
    labels: set[str] = set()
    by_source: dict[str, list[Value]] = {}
    context: set[Decimal] = set()
    _context_numbers(user_message, context)
    for ev in evidence:
        vals: list[Value] = []
        _flatten(ev.data, ev.evidence_id, vals)
        by_source[ev.evidence_id] = vals
        _strings(ev.data, labels)
        _context_numbers(ev.arguments, context)
    all_vals = [v for vs in by_source.values() for v in vs]
    entity_labels = {lab for v in all_vals for lab in v.labels}
    claims = _parse_claims(text, labels, entity_labels)
    counts = {k: 0 for k in ("verified", "approximate", "derived", "misattributed", "unsupported", "context")}
    numeric_only = 0
    issues = []
    for c in claims:
        compat = _COMPAT[c.kind]
        cited = [v for s in c.citations for v in by_source.get(s, [])]
        pool = cited if c.citations else all_vals
        status = "context" if (abs(c.value) * c.scale).normalize() in context else None
        semantic_misfit = ""
        for v in ([] if status else pool):
            if v.kind in compat:
                r = _match(c, v.v)
                if not r:
                    continue
                ok, why = _consistent(c, v)
                if not ok:
                    semantic_misfit = semantic_misfit or f"{why} ({v.where} in {v.source})"
                    continue
                if r == "verified":
                    status = "verified"
                    break
                if r == "approximate" and status is None:
                    status = "approximate"
        if status is None and semantic_misfit:
            status = "misattributed"
            c.detail = "correct number, wrong attribution - " + semantic_misfit
        if status is None and (abs(c.value) * c.scale).normalize() in context:
            status = "context"
        if status is None and _derived(c, [v for v in pool if v.kind in compat or c.kind == "percent"]):
            status = "derived"
        if status is None and c.citations and any(v.kind in compat and _match(c, v.v) for v in all_vals):
            status = "misattributed"
            others = sorted({v.source for v in all_vals if v.kind in compat and _match(c, v.v)})
            c.detail = f"cited {', '.join(c.citations)} but the value appears in {', '.join(others)}"
        if status is None:
            status = "unsupported"
            c.detail = ("no compatible value in the cited evidence" if c.citations
                        else "no citation and no compatible value in any tool result")
        c.status = status
        counts[status] += 1
        if status in ("verified", "approximate") and not c.semantic:
            numeric_only += 1
        if status in ("misattributed", "unsupported", "approximate"):
            issues.append({"claim": c.raw, "kind": c.kind, "status": status, "citations": c.citations,
                           "line": c.line, "detail": c.detail})
    checked = len(claims) - counts["context"]
    supported = counts["verified"] + counts["approximate"] + counts["derived"]
    return {
        "numeric_claims": checked,
        "matched": supported,
        "unmatched": [i["claim"] for i in issues if i["status"] in ("misattributed", "unsupported")],
        **counts,
        "uncited_claims": sum(1 for c in claims if not c.citations and c.status != "context"),
        # supported numbers whose metric/entity/period could not be checked from the text
        "numeric_only": numeric_only,
        "score": round(supported / checked, 3) if checked else None,
        "issues": issues[:30],
        "method": "Each figure is attributed to its [T#] citations (line, paragraph or table caption), classified as "
                  "money/percent/count/number, and checked at its displayed precision against compatible fields of "
                  "the cited tool results only, and it must also match the metric, entity and period named by its "
                  "clause or table column/row. Identifiers never count as evidence. Derived values and numbers "
                  "echoed from the question are labelled separately; numbers whose meaning cannot be checked are "
                  "counted as numeric_only.",
    }


def check_grounding(text: str, tool_payloads: list[Any]) -> dict[str, Any]:
    """Backward-compatible helper: payloads become evidence T1..Tn (uncited claims check all)."""
    return verify_answer(text, [Evidence(f"T{i + 1}", "tool", p) for i, p in enumerate(tool_payloads)])


def extract_claims(text: str) -> list[tuple[str, float]]:
    """All numeric claims found in ``text`` as (raw text, value)."""
    return [(c.raw, float(c.value * c.scale)) for c in _parse_claims(text, set())]
