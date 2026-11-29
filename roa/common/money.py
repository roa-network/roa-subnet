"""US dollar amounts and prices without floating point.

The ledger is in US dollars (Treasury plan 7.1.1): amounts have 2 decimals and are
held as whole cents; unit prices have 6 decimals and are held as Decimal.
Rounding is always half-up and always stated.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Union

Number = Union[int, str, Decimal]

CENT = Decimal("0.01")
PRICE_STEP = Decimal("0.000001")
RAO_PER_TAO = 10**9


def to_decimal(value: Number) -> Decimal:
    """Exact Decimal from an int, decimal text or Decimal. Floats are refused."""
    if isinstance(value, bool):
        raise TypeError("a boolean is not an amount")
    if isinstance(value, float):
        raise TypeError("float amounts are refused: use decimal text, for example '207.09'")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value)
        except InvalidOperation:
            raise ValueError(f"not a decimal number: {value!r}") from None
    else:
        raise TypeError(f"unsupported amount type: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("amount must be finite")
    return result


def quantize_price(value: Number) -> Decimal:
    """A unit price with 6 decimals, rounded half-up."""
    return to_decimal(value).quantize(PRICE_STEP, rounding=ROUND_HALF_UP)


def usd_to_cents(value: Number) -> int:
    """US dollars to whole cents, rounded half-up."""
    return int((to_decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def cents_to_usd_text(cents: int) -> str:
    """Whole cents as dollar text with 2 decimals, for example -1234 -> '-12.34'."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise TypeError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole}.{part:02d}"


def value_in_cents(units: Number, unit_price_usd: Number) -> int:
    """units x price, in whole cents, rounded half-up."""
    return usd_to_cents(to_decimal(units) * to_decimal(unit_price_usd))


def tao_to_rao(value: Number) -> int:
    """TAO to rao (1 TAO = 1,000,000,000 rao). Refuses more than 9 decimals."""
    scaled = to_decimal(value) * RAO_PER_TAO
    if scaled != scaled.to_integral_value():
        raise ValueError("a TAO amount has at most 9 decimals")
    return int(scaled)


def rao_to_tao_text(rao: int) -> str:
    """rao as TAO text with 9 decimals."""
    if isinstance(rao, bool) or not isinstance(rao, int):
        raise TypeError("rao must be an integer")
    sign = "-" if rao < 0 else ""
    whole, part = divmod(abs(rao), RAO_PER_TAO)
    return f"{sign}{whole}.{part:09d}"
