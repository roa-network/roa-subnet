"""The judge draw: three judges from three different families, repeatable by anyone.

Rule (plan v2 5.4, Papers P-6 section 4): for each work item, three judges from three
different families are drawn from "the drand round fixed for the day's snapshot, hashed
with the item's identifier". The tier of each seat (S or A) is drawn the same way.

Method (rank by hash)

    key(family) = sha256( "ROA-JUDGE-DRAW-v1" | seed | item id | family id )

The three families with the smallest keys sit, in that order. Every family in the
pool has the same chance. The pool is the list of enabled outside families in the
PUBLIC schedule, so the draw never depends on which keys a machine happens to hold.

    tier(family) = S  when the first 8 bytes of
                   sha256( "ROA-JUDGE-TIER-v1" | seed | item id | family id )
                   fall below tier_s_share (basis points), else A.

When money runs low (80% of the month's cap) only a random half of ordinary items is
judged. That half is fixed by the same seed (sampled_half), so it too can be repeated.

v3.1 (doc 09 section 7.3, CN-JG6..JG8, JG10, JG17, JG18): a JOB is judged by a panel that
follows its size, with each seat's tier fixed by the plan, not drawn:

    micro    value below USD 20          1 tier-S + 2 tier-A  (3 tier-A at 80% of the cap)
    standard USD 20 to USD 500           2 tier-S + 1 tier-A
    large    above USD 500, any dispute,  5 tier-S from 5 families
             any appeal

v4 (doc 09 section 5.5 S4, signed v4 final): an ENTRANT-lane task (worth at most USD 5) is judged
by the cheapest panel: the local judge and two outside tier-A judges (two families, TIERS_ENTRANT).
The local judge holds one seat (PanelPlan.local_seat); the panel's mark is the median of the three
marks. An Entrant dispute or appeal still takes the 5 tier-S panel. (The v4 text names no vacancy
rule; the code still waits for a vacant outside seat.)

A 3-seat panel whose marks spread more than 25 points is re-panelled with 5 tier-S
judges (needs_repanel). At 100% of the month's cap only large jobs, disputes and
appeals are judged (panel_plan(...).judged). The 50% tier draw and the sampled half
remain only for items that are not jobs (no value).

Each field is written with its length in front, so two different inputs can never
produce the same bytes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

DOMAIN_DRAW = b"ROA-JUDGE-DRAW-v1"
DOMAIN_TIER = b"ROA-JUDGE-TIER-v1"
DOMAIN_SAMPLE = b"ROA-JUDGE-SAMPLE-v1"
SEATS = 3
MAX_ITEM_ID_BYTES = 200

# --- v3.1: the panel follows the job's size (doc 09 section 7.3) ---
SIZE_MICRO = "micro"
SIZE_STANDARD = "standard"
SIZE_LARGE = "large"
SIZE_ENTRANT = "entrant"  # v13
LANE_ENTRANT = "entrant"
ENTRANT_MAX_USD_MICRO = 5 * 1_000_000  # doc 09 S4: Entrant tasks are worth at most USD 5 [A]
USD_MICRO = 1_000_000
MICRO_BELOW_USD_MICRO = 20 * USD_MICRO  # CN-JG6: micro = value below USD 20 (1S + 2A)
LARGE_ABOVE_USD_MICRO = 500 * USD_MICRO  # CN-JG7/JG8: standard USD 20-500 (2S + 1A); large above USD 500 (5S)
SPREAD_REPANEL_BP = 2_500  # CN-JG10: a spread above 25 points calls a 5 tier-S re-panel
CAP_CHEAP_MICRO_BP = 8_000  # CN-JG17: at 80% of the month's cap micro jobs get 3 tier-A judges
CAP_STOP_BP = 10_000  # CN-JG18: at 100% only large jobs, disputes and appeals are judged
TIERS_MICRO = ("S", "A", "A")
TIERS_MICRO_CHEAP = ("A", "A", "A")
TIERS_STANDARD = ("S", "S", "A")
TIERS_LARGE = ("S", "S", "S", "S", "S")
TIERS_ENTRANT = ("A", "A")  # v4: two drawn outside tier-A judges (two families) + the local judge seat


class PanelError(ValueError):
    """The draw cannot be made (for example fewer than three families in the pool)."""


def _field(data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + data


def _digest(domain: bytes, seed: bytes, item_id: str, extra: str = "") -> bytes:
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise PanelError("the seed is 32 bytes (see roa.judges.drand.seed_from_pulse)")
    item = item_id.encode("utf-8")
    if not item or len(item) > MAX_ITEM_ID_BYTES:
        raise PanelError("the item id must be 1 to 200 bytes")
    return hashlib.sha256(_field(domain) + _field(bytes(seed)) + _field(item) + _field(extra.encode("utf-8"))).digest()


@dataclass(frozen=True)
class Seat:
    index: int
    family_id: str
    tier: str
    rank_key: str  # hex, so anyone can check the order

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "family_id": self.family_id, "tier": self.tier, "rank_key": self.rank_key}


@dataclass(frozen=True)
class PanelDraw:
    item_id: str
    seed: str  # hex
    pool: tuple[str, ...]
    excluded: tuple[str, ...]
    tier_s_share_bp: int
    seats: tuple[Seat, ...]
    fixed_tiers: tuple[str, ...] | None = None  # v3.1 job panels: the tiers by seat, from the plan

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": "rank-by-hash/1",
            "item_id": self.item_id,
            "seed": self.seed,
            "pool": list(self.pool),
            "excluded": list(self.excluded),
            "tier_s_share_bp": self.tier_s_share_bp,
            "fixed_tiers": None if self.fixed_tiers is None else list(self.fixed_tiers),
            "seats": [seat.to_dict() for seat in self.seats],
        }


@dataclass(frozen=True)
class PanelPlan:
    """Which panel a job gets (doc 09 section 7.3) and whether it is judged now."""

    size: str
    tiers: tuple[str, ...]
    judged: bool
    why: str
    #: v4 (signature spec 09 S4): the Entrant lane panel is "the local judge and two tier-A judges":
    #: the local judge holds one seat beside the tiers drawn here (two outside tier-A, two families).
    local_seat: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"size": self.size, "tiers": list(self.tiers), "judged": self.judged, "why": self.why}
        if self.local_seat:  # v4: only recorded when the panel carries the local judge's seat (Entrant)
            out["local_seat"] = True
        return out


def panel_plan(value_usd_micro: int, *, dispute: bool = False, appeal: bool = False, cap_used_bp: int = 0,
               lane: str | None = None) -> PanelPlan:
    """The panel for a job of this value (USD micro), dispute or appeal, at this use of the month's cap.

    micro (< USD 20) 1S+2A, or 3A from 80% of the cap; standard (USD 20-500) 2S+1A;
    large (> USD 500), every dispute and every appeal 5S. From 100% of the cap only
    large jobs, disputes and appeals are judged: the others wait (judged=False).
    """
    for name, number in (("value_usd_micro", value_usd_micro), ("cap_used_bp", cap_used_bp)):
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            raise PanelError(f"{name} is a whole number, 0 or more")
    if lane not in (None, LANE_ENTRANT):
        raise PanelError("lane is None or 'entrant'")
    if lane == LANE_ENTRANT and value_usd_micro > ENTRANT_MAX_USD_MICRO:
        # v14: the Entrant USD 5 limit is checked FIRST,
        # before dispute/appeal/above-USD-500: an oversized Entrant item is refused, never escalated to 5S
        raise PanelError("an Entrant-lane task is worth at most USD 5 (doc 09 S4): refused")
    if dispute or appeal or value_usd_micro > LARGE_ABOVE_USD_MICRO:
        why = "dispute" if dispute else "appeal" if appeal else "above-usd-500"
        return PanelPlan(SIZE_LARGE, TIERS_LARGE, True, why)
    if lane == LANE_ENTRANT:
        # v4 (spec 09 S4): "the cheapest panel (the local judge and two tier-A judges)" - the local
        # judge holds a seat beside two outside tier-A judges (two distinct families).
        if cap_used_bp >= CAP_STOP_BP:
            return PanelPlan(SIZE_ENTRANT, (), False, "month-cap-reached: only large jobs, disputes and appeals are judged")
        return PanelPlan(SIZE_ENTRANT, TIERS_ENTRANT, True, "entrant-lane: the local judge and two tier-A", local_seat=True)
    if cap_used_bp >= CAP_STOP_BP:
        size = SIZE_MICRO if value_usd_micro < MICRO_BELOW_USD_MICRO else SIZE_STANDARD
        return PanelPlan(size, (), False, "month-cap-reached: only large jobs, disputes and appeals are judged")
    if value_usd_micro < MICRO_BELOW_USD_MICRO:
        if cap_used_bp >= CAP_CHEAP_MICRO_BP:
            return PanelPlan(SIZE_MICRO, TIERS_MICRO_CHEAP, True, "below-usd-20; 80%-of-cap: three tier-A")
        return PanelPlan(SIZE_MICRO, TIERS_MICRO, True, "below-usd-20")
    return PanelPlan(SIZE_STANDARD, TIERS_STANDARD, True, "usd-20-to-500")


def needs_repanel(marks: Sequence[int]) -> bool:
    """CN-JG10: a 3-seat panel whose marks spread more than 25 points is re-panelled (5 tier-S)."""
    return len(marks) == 3 and max(marks) - min(marks) > SPREAD_REPANEL_BP


def draw_tier(item_id: str, seed: bytes, family_id: str, tier_s_share_bp: int = 5000) -> str:
    """S or A for one seat."""
    if not (0 <= tier_s_share_bp <= 10_000):
        raise PanelError("tier_s_share_bp is 0 to 10000")
    number = int.from_bytes(_digest(DOMAIN_TIER, seed, item_id, family_id)[:8], "big")
    return "S" if number * 10_000 < tier_s_share_bp * (1 << 64) else "A"


def draw_panel(
    item_id: str,
    seed: bytes,
    pool: Sequence[str],
    *,
    tier_s_share_bp: int = 5000,
    exclude: Iterable[str] = (),
    seats: int = SEATS,
    tiers: Sequence[str] | None = None,
) -> PanelDraw:
    """Draw the panel for one item.

    pool     family ids of the enabled outside families in the public schedule.
    exclude  family ids left out for this item (recorded in the result). The final
             papers do not require any exclusion; the caller decides and publishes it.
    tiers    v3.1 job panels: the tier of each seat in rank order (panel_plan); the
             number of seats is then len(tiers) and no tier is drawn.
    """
    fixed: tuple[str, ...] | None = None
    if tiers is not None:
        fixed = tuple(tiers)
        if not fixed or any(t not in ("S", "A") for t in fixed):
            raise PanelError("tiers is a list of S and A, one per seat")
        seats = len(fixed)
    families = sorted(set(pool))
    if len(families) != len(list(pool)):
        raise PanelError("a family appears twice in the pool")
    left_out = tuple(sorted(set(exclude) & set(families)))
    candidates = [f for f in families if f not in left_out]
    if len(candidates) < seats:
        raise PanelError(f"the draw needs {seats} different families; the pool has {len(candidates)}")
    keyed = sorted((_digest(DOMAIN_DRAW, seed, item_id, family), family) for family in candidates)
    chosen = tuple(
        Seat(
            index=i,
            family_id=family,
            tier=fixed[i] if fixed is not None else draw_tier(item_id, seed, family, tier_s_share_bp),
            rank_key=key.hex(),
        )
        for i, (key, family) in enumerate(keyed[:seats])
    )
    return PanelDraw(
        item_id=item_id,
        seed=bytes(seed).hex(),
        pool=tuple(families),
        excluded=left_out,
        tier_s_share_bp=tier_s_share_bp,
        seats=chosen,
        fixed_tiers=fixed,
    )


def sampled_half(item_id: str, seed: bytes) -> bool:
    """True for the random half of items that is still judged at 80% of the cap."""
    return _digest(DOMAIN_SAMPLE, seed, item_id)[0] < 128


def needs_review_two(marks: Sequence[int]) -> bool:
    """v13: a two-seat Entrant panel whose marks are more than 25 points apart is held."""
    return len(marks) == 2 and max(marks) - min(marks) > SPREAD_REPANEL_BP


def median_bp(marks: Sequence[int]) -> int:
    """The middle of three marks, or of five for a large job, dispute, appeal or re-panel (basis points).
    v13: of TWO marks (an Entrant panel) the median is their mean, rounded down."""
    if len(marks) not in (2, 3, 5):
        raise PanelError("the median is taken over exactly two (Entrant), three or (5 tier-S) five seat marks")
    for mark in marks:
        if isinstance(mark, bool) or not isinstance(mark, int) or not (0 <= mark <= 10_000):
            raise PanelError("a mark is a whole number of basis points from 0 to 10000")
    if len(marks) == 2:
        return (int(marks[0]) + int(marks[1])) // 2
    return sorted(marks)[len(marks) // 2]
