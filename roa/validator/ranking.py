"""Ranking, seats, seat shares, the rank ladder and the weight vector
(Incentive Mechanism, sections 3.3 to 3.5 and 5 to 8).

The rank ladder sits below the twelve seats, so the lowest-ranked citizen is the
first the chain removes, and each of the sixteen lowest has its own step:

    the twelve seats            by the formula of section 6, the largest at 65,535
    every other citizen         17 units (one above the top step)
    the 16 lowest-ranked        1 for the last, 2 for the next, ... up to 16
    a key that is not a citizen no entry (weight zero)

Readings where the document leaves a gap, flagged [A]:

1. Section 3.4, a seat left empty under a seat limit: "that seat's weight goes to
   the owner's UID". The empty seat is counted in K and its weight is the equal
   part of the formula, 0.5 / K (its score part is zero).
2. Section 6.2, the excess above the cap is divided "in proportion to their score
   parts": when every seat below the cap has a score part of zero, the excess is
   divided equally among them (as 6.1 does when the sum of Q is zero).
3. Section 8.3, check 2 ("every seat share is between 0.5/K and 0.225") cannot hold
   for K = 1 or 2, where 0.5/K is above the cap (the document's own example 14.4 has
   a share of 0.225 with K = 1). The lower bound used is the smaller of 0.5/K and 0.225.
4. Section 5.2, ties after "higher V, then earlier Oath": earlier block, then earlier
   position in the block, then lower citizen number. Never chance.
5. Rounding to units is half-up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping, Optional, Sequence

from roa.common.canonical import hash_canonical
from roa.common.errors import RoaError

from .scoring import DayScore, round_half_up, score_text

SEATS = 12
CAP = Fraction(9, 40)  # 0.225
U16_MAX = 65_535
LADDER_TOP = 16  # the number of ladder steps (1..16); every other citizen gets LADDER_TOP + 1


class RankingError(RoaError):
    """The ranking inputs do not fit together."""


@dataclass(frozen=True)
class CitizenStanding:
    """What the Registry and the day's checks say about one citizen (section 3.3)."""

    hotkey: str
    uid: int
    citizen_number: int
    oath_block: int
    oath_position: int = 0
    founder_run: bool = False
    #: The operator group, for the seat limit per operator. Internal: never published.
    operator_group: str = ""
    suspended: bool = False
    liveness_passed: bool = True
    forms_on_file: bool = True
    #: True if weights were set from this citizen's own UID in the last 30 days.
    set_weights_recently: bool = False
    rest_day: bool = False

    @property
    def eligible(self) -> bool:
        """Eligible for a seat (3.3), and not on a declared rest day (3.5)."""
        return (
            not self.suspended
            and self.liveness_passed
            and self.forms_on_file
            and not self.set_weights_recently
            and not self.rest_day
        )


@dataclass(frozen=True)
class SeatLimits:
    """Section 3.4. None means the limit does not apply yet."""

    founder_cap: Optional[int] = None
    operator_cap: Optional[int] = None


def seat_limits(day_number: int, founding_period: bool) -> SeatLimits:
    """The limits in force on a given day of the Republic (day 1 = the first day).

    Founder-run citizens hold at most 8 of the 12 seats from day 90, 6 from day 180
    and 4 from day 365. After the founding period one operator holds at most 4.
    """
    if day_number >= 365:
        founder_cap: Optional[int] = 4
    elif day_number >= 180:
        founder_cap = 6
    elif day_number >= 90:
        founder_cap = 8
    else:
        founder_cap = None
    return SeatLimits(founder_cap=founder_cap, operator_cap=None if founding_period else 4)


@dataclass(frozen=True)
class Ranked:
    """One citizen's line in the day's ranking."""

    rank: int
    hotkey: str
    uid: int
    q: Fraction
    v: Fraction
    eligible: bool
    founder_run: bool
    seat: Optional[int] = None
    skipped_by_limit: bool = False
    share: Optional[Fraction] = None
    units: int = 0

    def to_dict(self) -> dict:
        return {
            "rank": self.rank,
            "hotkey": self.hotkey,
            "uid": self.uid,
            "q": score_text(self.q),
            "v": score_text(self.v),
            "eligible": self.eligible,
            "founder_run": self.founder_run,
            "seat": self.seat,
            "skipped_by_limit": self.skipped_by_limit,
            "share": None if self.share is None else score_text(self.share),
            "share_exact": None if self.share is None else str(self.share),
            "units": self.units,
        }


@dataclass(frozen=True)
class WeightVector:
    """The day's vector in whole units, UIDs ascending."""

    netuid: int
    day: str
    version_key: int
    uids: tuple
    units: tuple

    def __post_init__(self) -> None:
        if len(self.uids) != len(self.units):
            raise RankingError("uids and units differ in length")
        if list(self.uids) != sorted(set(self.uids)):
            raise RankingError("uids must be ascending and unique")
        for uid, unit in zip(self.uids, self.units):
            if isinstance(uid, bool) or not isinstance(uid, int) or not 0 <= uid <= U16_MAX:
                raise RankingError("a UID is outside 0..65535")
            if isinstance(unit, bool) or not isinstance(unit, int) or not 1 <= unit <= U16_MAX:
                raise RankingError("an entry is outside 1..65535 units")

    def to_dict(self) -> dict:
        return {
            "netuid": self.netuid,
            "day": self.day,
            "version_key": self.version_key,
            "uids": list(self.uids),
            "units": list(self.units),
        }

    @property
    def sha256(self) -> str:
        """The hash published in the final Gazette: SHA-256 of the canonical JSON of to_dict()."""
        return hash_canonical(self.to_dict())

    def as_mapping(self) -> dict[int, int]:
        return dict(zip(self.uids, self.units))


@dataclass(frozen=True)
class SeatShares:
    k: int
    shares: dict
    owner_share: Fraction
    empty_seats: int


@dataclass(frozen=True)
class DayResult:
    netuid: int
    day: str
    owner_uid: int
    ranking: tuple
    k: int
    empty_seats: int
    owner_share: Fraction
    owner_units: int
    vector: WeightVector
    limits: SeatLimits = field(default_factory=SeatLimits)

    @property
    def seat_holders(self) -> list[Ranked]:
        return [row for row in self.ranking if row.seat is not None]

    @property
    def outside(self) -> list[Ranked]:
        """Citizens outside the seats, in rank order."""
        return [row for row in self.ranking if row.seat is None]

    def removal_order(self) -> list[Ranked]:
        """The sixteen lowest-ranked citizens outside the seats, from the last upward (7.4)."""
        return list(reversed(self.outside))[:LADDER_TOP]

    def founder_run_unit_share(self) -> Fraction:
        """Share of the vector's units that goes to founder-run citizens (published daily)."""
        total = sum(self.vector.units)
        if total == 0:
            return Fraction(0)
        founder = sum(row.units for row in self.ranking if row.founder_run)
        return Fraction(founder, total)

    def to_gazette(self) -> dict:
        """The day's ranking as published. It holds no operator group and no identity."""
        return {
            "netuid": self.netuid,
            "day": self.day,
            "owner_uid": self.owner_uid,
            "seats": self.k,
            "empty_seats": self.empty_seats,
            "owner_share": score_text(self.owner_share),
            "owner_share_exact": str(self.owner_share),
            "owner_units": self.owner_units,
            "ranking": [row.to_dict() for row in self.ranking],
            "removal_order": [row.hotkey for row in self.removal_order()],
            "founder_run_unit_share": score_text(self.founder_run_unit_share()),
            "vector": self.vector.to_dict(),
            "vector_sha256": self.vector.sha256,
        }


# ----------------------------------------------------------------------------
# Section 5: order, and the seats
# ----------------------------------------------------------------------------


def order_citizens(
    standings: Sequence[CitizenStanding], scores: Mapping[str, DayScore]
) -> list[CitizenStanding]:
    """All citizens by Q, highest first; ties by higher V, then the earlier Oath."""
    hotkeys = [standing.hotkey for standing in standings]
    if len(set(hotkeys)) != len(hotkeys):
        raise RankingError("a citizen appears twice in the standings")
    if set(hotkeys) != set(scores):
        raise RankingError("the standings and the scores do not cover the same citizens")
    uids = [standing.uid for standing in standings]
    if len(set(uids)) != len(uids):
        raise RankingError("two citizens share a UID")
    return sorted(
        standings,
        key=lambda s: (
            -scores[s.hotkey].q,
            -scores[s.hotkey].v,
            s.oath_block,
            s.oath_position,
            s.citizen_number,
        ),
    )


def assign_seats(
    ordered: Sequence[CitizenStanding], limits: SeatLimits, seats: int = SEATS
) -> tuple[list[str], list[str], int]:
    """The seat holders (in rank order), the citizens skipped under a limit, and the
    number of seats left empty because of a limit (section 3.4)."""
    holders: list[str] = []
    skipped: list[str] = []
    founder_count = 0
    group_count: dict[str, int] = {}
    for standing in ordered:
        if len(holders) == seats:
            break
        if not standing.eligible:
            continue
        group = standing.operator_group or standing.hotkey
        if limits.founder_cap is not None and standing.founder_run and founder_count >= limits.founder_cap:
            skipped.append(standing.hotkey)
            continue
        if limits.operator_cap is not None and group_count.get(group, 0) >= limits.operator_cap:
            skipped.append(standing.hotkey)
            continue
        holders.append(standing.hotkey)
        founder_count += 1 if standing.founder_run else 0
        group_count[group] = group_count.get(group, 0) + 1
    empty = min(seats - len(holders), len(skipped))
    return holders, skipped, empty


# ----------------------------------------------------------------------------
# Section 6: seat shares with the cap
# ----------------------------------------------------------------------------


def seat_shares(
    holders: Sequence[tuple[str, Fraction]], empty_seats: int = 0, cap: Fraction = CAP
) -> SeatShares:
    """Shares of the seat holders and the share sent to the owner's UID.

    'holders' are (hotkey, Q) pairs. The shares and the owner's share add up to 1 exactly.
    """
    k = len(holders) + empty_seats
    if k == 0:
        return SeatShares(k=0, shares={}, owner_share=Fraction(1), empty_seats=0)
    equal = Fraction(1, 2 * k)
    total_q = sum((q for _, q in holders), Fraction(0))
    score_part: dict[str, Fraction] = {}
    for hotkey, q in holders:
        if q < 0:
            raise RankingError("a smoothed score is negative")
        if total_q == 0:
            score_part[hotkey] = Fraction(1, 2 * len(holders))
        else:
            score_part[hotkey] = Fraction(1, 2) * q / total_q
    shares = {hotkey: equal + score_part[hotkey] for hotkey, _ in holders}
    owner = equal * empty_seats
    if not holders:
        # only empty seats: their equal parts and the whole score half go to the owner
        return SeatShares(k=k, shares={}, owner_share=Fraction(1), empty_seats=empty_seats)
    while True:
        over = [hotkey for hotkey, share in shares.items() if share > cap]
        if not over:
            break
        excess = sum((shares[hotkey] - cap for hotkey in over), Fraction(0))
        for hotkey in over:
            shares[hotkey] = cap
        below = [hotkey for hotkey, share in shares.items() if share < cap]
        if not below:
            owner += excess
            break
        weight = sum((score_part[hotkey] for hotkey in below), Fraction(0))
        for hotkey in below:
            if weight == 0:
                shares[hotkey] += excess / len(below)
            else:
                shares[hotkey] += excess * score_part[hotkey] / weight
    if sum(shares.values(), Fraction(0)) + owner != 1:
        raise RankingError("the shares do not add up to 1")
    return SeatShares(k=k, shares=shares, owner_share=owner, empty_seats=empty_seats)


def share_bounds(k: int, cap: Fraction = CAP) -> tuple[Fraction, Fraction]:
    """Lowest and highest share a seat can have with K seats (section 8.3, check 2)."""
    if k <= 0:
        raise RankingError("no seats")
    return min(Fraction(1, 2 * k), cap), cap


# ----------------------------------------------------------------------------
# Sections 7 and 8: the ladder and the vector
# ----------------------------------------------------------------------------


def ladder_units(outside_in_rank_order: Sequence[str]) -> dict[str, int]:
    """Units of every citizen outside the seats: 1 to 16 for the sixteen lowest, and
    17 for every other one, so that no two of the sixteen lowest share a step with
    anyone (the sixteenth from the last is 16, every citizen above it 17)."""
    count = len(outside_in_rank_order)
    units: dict[str, int] = {}
    for index, hotkey in enumerate(outside_in_rank_order):
        from_last = count - index  # 1 for the last citizen
        units[hotkey] = from_last if from_last <= LADDER_TOP else LADDER_TOP + 1
    return units


def shares_to_units(shares: Mapping[str, Fraction], owner_share: Fraction) -> tuple[dict[str, int], int]:
    """Section 8.1: the largest share becomes 65,535 units, every other share
    round(65,535 x share / largest)."""
    candidates = list(shares.values()) + ([owner_share] if owner_share > 0 else [])
    if not candidates:
        return {}, 0
    largest = max(candidates)
    units = {hotkey: round_half_up(U16_MAX * share / largest) for hotkey, share in shares.items()}
    owner_units = round_half_up(U16_MAX * owner_share / largest) if owner_share > 0 else 0
    return units, owner_units


def build_day(
    *,
    netuid: int,
    day: str,
    standings: Sequence[CitizenStanding],
    scores: Mapping[str, DayScore],
    owner_uid: int,
    limits: SeatLimits = SeatLimits(),
    version_key: int = 0,
) -> DayResult:
    """From the day's scores to the ranking and the weight vector."""
    ordered = order_citizens(standings, scores)
    if any(standing.uid == owner_uid for standing in ordered):
        raise RankingError("the owner's UID cannot be a citizen's UID")
    holders, skipped, empty = assign_seats(ordered, limits)
    result = seat_shares([(hotkey, scores[hotkey].q) for hotkey in holders], empty)
    seat_units, owner_units = shares_to_units(result.shares, result.owner_share)
    outside = [standing.hotkey for standing in ordered if standing.hotkey not in result.shares]
    ladder = ladder_units(outside)
    seat_number = {hotkey: index + 1 for index, hotkey in enumerate(holders)}
    ranking: list[Ranked] = []
    entries: dict[int, int] = {}
    for index, standing in enumerate(ordered):
        hotkey = standing.hotkey
        units = seat_units[hotkey] if hotkey in seat_units else ladder[hotkey]
        entries[standing.uid] = units
        ranking.append(
            Ranked(
                rank=index + 1,
                hotkey=hotkey,
                uid=standing.uid,
                q=scores[hotkey].q,
                v=scores[hotkey].v,
                eligible=standing.eligible,
                founder_run=standing.founder_run,
                seat=seat_number.get(hotkey),
                skipped_by_limit=hotkey in skipped,
                share=result.shares.get(hotkey),
                units=units,
            )
        )
    if owner_units > 0:
        entries[owner_uid] = owner_units
    uids = tuple(sorted(entries))
    vector = WeightVector(
        netuid=netuid,
        day=day,
        version_key=version_key,
        uids=uids,
        units=tuple(entries[uid] for uid in uids),
    )
    return DayResult(
        netuid=netuid,
        day=day,
        owner_uid=owner_uid,
        ranking=tuple(ranking),
        k=result.k,
        empty_seats=result.empty_seats,
        owner_share=result.owner_share,
        owner_units=owner_units,
        vector=vector,
        limits=limits,
    )
