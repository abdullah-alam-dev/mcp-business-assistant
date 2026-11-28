"""Small shared helpers: money conversion, time, canonical JSON."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any


class MoneyError(ValueError):
    pass


def to_cents(value: Any) -> int:
    """Convert a decimal currency amount (str/int/float/Decimal) to integer cents.

    Uses Decimal with banker-safe HALF_UP rounding; rejects NaN/inf and values
    with more than 2 decimal places of meaningful precision only by rounding.
    """
    if isinstance(value, bool):
        raise MoneyError("boolean is not a valid amount")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MoneyError(f"invalid amount: {value!r}") from exc
    if not d.is_finite():
        raise MoneyError("amount must be finite")
    cents = (d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if abs(cents) > 10**13:
        raise MoneyError("amount out of range")
    return int(cents)


def from_cents(cents: int | None) -> float | None:
    if cents is None:
        return None
    return float(Decimal(cents) / 100)


def pct_change(new: int | float, old: int | float) -> float | None:
    if not old:
        return None
    return round((new - old) / abs(old) * 100, 2)


def apply_percent(cents: int, percent: Decimal) -> int:
    """Apply a percentage change to a cents value with HALF_UP rounding."""
    result = (Decimal(cents) * (Decimal(100) + percent) / Decimal(100)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return int(result)


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def today() -> date:
    return utcnow().date()


def canonical_json(obj: Any) -> str:
    """Deterministic JSON used for hashing/signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
