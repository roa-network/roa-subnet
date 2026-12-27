"""The one shared monthly sales cap, read from the pool (v3.1 fix pass: audits O1, O2, O3, OA-5, X6).

Owner decision #5947 Q1: ONE shared monthly cap for every sale and conversion of ROA alpha by the
Republic's own accounts. The Miner Welfare Fund has the first claim; the owner side uses
the rest. The cap is the amount of alpha that would move the pool price by 5% in the
month (CANONICAL-V31 rows 19 and 45). By the fix pass, transfers of owner alpha IN KIND to
persons (Verifiers, outside Suppliers, vendors) count on the owner side of the same cap,
in the same records: a recipient may sell what it receives (audit O2).

The pool is constant-product: holding x alpha, a sale of d alpha leaves the price at
(x / (x + d))^2 of what it was. A fall of m (500 basis points = 5%) needs
d = x (1 / sqrt(1 - m) - 1), about 2.598% of the alpha reserve. The reading (block,
alpha reserve, TAO reserve) is published each month as a cap entry in the mission book;
each month is checked against its own entry, so a later, smaller pool never makes an
earlier month's record fail (audit O1).

[A] The pool's alpha reserve is read live on the first day of each month (SubnetAlphaIn
of the subnet, SDK 11.3.2 storage name); the number in any document is an illustration.
"""

from __future__ import annotations

from math import isqrt

MOVE_BP = 500  # 5% of the price
BP = 10_000


def cap_units_from_pool(alpha_reserve_units: int, move_bp: int = MOVE_BP) -> int:
    """Alpha (base units) that can be sold into the pool before its price falls by move_bp.

    floor(x / sqrt(1 - m)) - x, in whole numbers (the square root is rounded down, so the cap
    is never larger than the exact amount)."""
    if isinstance(alpha_reserve_units, bool) or not isinstance(alpha_reserve_units, int) or alpha_reserve_units < 0:
        raise ValueError("the alpha reserve is a whole number of base units, zero or more")
    if isinstance(move_bp, bool) or not isinstance(move_bp, int) or not 0 < move_bp < BP:
        raise ValueError("the price move is 1..9999 basis points")
    x = alpha_reserve_units
    return max(0, isqrt(x * x * BP // (BP - move_bp)) - x)


def month_problems(*, cap_units: int, welfare_claim_units: int | None, welfare_converted_units: int, owner_side_units: int) -> list[str]:
    """The shared cap for one month, both sides, Welfare first. Empty list = inside the rule.

    owner_side_units = owner-side sales + owner alpha transferred in kind to persons."""
    problems: list[str] = []
    claim = 0 if welfare_claim_units is None else welfare_claim_units
    if welfare_claim_units is None and (owner_side_units or welfare_converted_units):
        problems.append("Welfare first: the month's Welfare claim (0 if none) is published before any sale")
    if claim > cap_units:
        problems.append("the Welfare claim is larger than the month's shared cap")
    if welfare_converted_units > claim:
        problems.append("Welfare conversions exceed the month's published Welfare claim")
    if owner_side_units > max(0, cap_units - claim):
        problems.append("owner-side sales and transfers in kind exceed the cap left after the Welfare claim")
    return problems
