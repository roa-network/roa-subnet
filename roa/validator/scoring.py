"""The day score and the smoothed score (Incentive Mechanism, sections 3 and 4).

    S = 0.70 x V + 0.15 x C + 0.15 x D
    Q(today) = f x ( 0.5 x S + 0.5 x Q(yesterday) )

- V: percentile rank of the citizen's verified value to the Treasury in US dollars
  over the last 30 days ("USD contribution").
- C: percentile rank of the citizen's commons points over the last 7 days.
- D: share of the duties met in the last 14 days (1 if none fell due).

The weights are 0.70 / 0.15 / 0.15, as in the Incentive Mechanism. Earlier notes
called the two 0.15 parts "judges" and "feedback"; the two governing documents call
them C (commons) and D (civic duty). The code follows the documents' names. The
judges' quality marks enter V (work value = posted value x quality q) before this
module sees it. [A]

Everything is computed with exact fractions and whole numbers. There is no
floating point and no randomness, so a second machine obtains the same result bit
for bit (section 10.3). The smoothed score Q is the only state kept from day to
day; it is stored in whole billionths, rounded half-up.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Mapping, Sequence

from roa.common.errors import RoaError

#: The smoothed score is kept in whole billionths.
SCORE_SCALE = 10**9

PENALTY_NONE = "none"
PENALTY_SCORE = "penalty"  # factor 0.75 on each of the 7 days of a score penalty
PENALTY_SUSPENDED = "suspended"  # factor 0 while the citizen is suspended


class ScoringError(RoaError):
    """An input or a parameter is outside what the scoring law allows."""


def round_half_up(value: Fraction) -> int:
    """Nearest whole number; a half goes up. For values of zero or more."""
    if value < 0:
        raise ScoringError("round_half_up is used for values of zero or more only")
    return (value.numerator * 2 + value.denominator) // (value.denominator * 2)


def quantize_score(value: Fraction) -> Fraction:
    """A score in whole billionths, rounded half-up."""
    return Fraction(round_half_up(value * SCORE_SCALE), SCORE_SCALE)


def score_text(value: Fraction, places: int = 9) -> str:
    """A score as decimal text, rounded half-up, for the Gazette."""
    scaled = round_half_up(value * 10**places)
    whole, part = divmod(scaled, 10**places)
    return f"{whole}.{part:0{places}d}"


@dataclass(frozen=True)
class ScoringParams:
    """The numbers of the Scoring Parameter File (SPF) that this module uses.

    The bounds are those inside which the Assembly may vote (section 4.5 and 13).
    """

    weight_value: Fraction = Fraction(70, 100)
    weight_commons: Fraction = Fraction(15, 100)
    weight_duty: Fraction = Fraction(15, 100)
    smoothing: Fraction = Fraction(1, 2)
    penalty_factor: Fraction = Fraction(3, 4)

    def __post_init__(self) -> None:
        for name in ("weight_value", "weight_commons", "weight_duty", "smoothing", "penalty_factor"):
            if not isinstance(getattr(self, name), Fraction):
                raise ScoringError(f"{name} must be an exact fraction, not a float")
        if not Fraction(1, 2) <= self.weight_value <= Fraction(4, 5):
            raise ScoringError("the weight of V must be between 0.50 and 0.80")
        for name in ("weight_commons", "weight_duty"):
            if not Fraction(1, 20) <= getattr(self, name) <= Fraction(1, 4):
                raise ScoringError("the weights of C and D must be between 0.05 and 0.25 each")
        if self.weight_value + self.weight_commons + self.weight_duty != 1:
            raise ScoringError("the three weights must add up to 1")
        if not Fraction(3, 10) <= self.smoothing <= Fraction(7, 10):
            raise ScoringError("the smoothing factor must be between 0.3 and 0.7")
        if not 0 <= self.penalty_factor <= 1:
            raise ScoringError("the penalty factor must be between 0 and 1")

    def to_dict(self) -> dict:
        return {
            "weight_value": str(self.weight_value),
            "weight_commons": str(self.weight_commons),
            "weight_duty": str(self.weight_duty),
            "smoothing": str(self.smoothing),
            "penalty_factor": str(self.penalty_factor),
        }


@dataclass(frozen=True)
class CitizenDay:
    """One citizen's inputs for one day, from the frozen snapshot."""

    hotkey: str
    #: Verified value to the Treasury over the last 30 days, in whole US cents.
    value_usd_cents: int = 0
    #: Commons points over the last 7 days.
    commons_points: int = 0
    #: Duties that fell due in the last 14 days, and how many of them were met.
    duties_due: int = 0
    duties_met: int = 0
    #: Yesterday's smoothed score. Zero before the first scored day and after a return.
    previous_q: Fraction = Fraction(0)
    penalty: str = PENALTY_NONE
    #: A declared rest day: the smoothed score is carried over unchanged (section 3.5).
    #: Never while a penalty or a suspension runs: a rest day would switch the factor off.
    rest_day: bool = False

    def __post_init__(self) -> None:
        for name in ("value_usd_cents", "commons_points", "duties_due", "duties_met"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ScoringError(f"{name} must be a whole number, zero or more")
        if self.duties_met > self.duties_due:
            raise ScoringError("more duties met than fell due")
        if not isinstance(self.previous_q, Fraction) or not 0 <= self.previous_q <= 1:
            raise ScoringError("previous_q must be an exact fraction between 0 and 1")
        if self.penalty not in (PENALTY_NONE, PENALTY_SCORE, PENALTY_SUSPENDED):
            raise ScoringError(f"unknown penalty {self.penalty!r}")
        if self.rest_day and self.penalty != PENALTY_NONE:
            raise ScoringError("no rest day while a penalty or a suspension runs (section 3.5)")


@dataclass(frozen=True)
class DayScore:
    hotkey: str
    v: Fraction
    c: Fraction
    d: Fraction
    s: Fraction
    factor: Fraction
    q: Fraction
    rest_day: bool

    def to_dict(self) -> dict:
        return {
            "hotkey": self.hotkey,
            "v": score_text(self.v),
            "c": score_text(self.c),
            "d": score_text(self.d),
            "s": score_text(self.s),
            "factor": str(self.factor),
            "q": score_text(self.q),
            "rest_day": self.rest_day,
        }


def percentile_ranks(values: Mapping[str, int]) -> dict[str, Fraction]:
    """Percentile rank of every citizen (section 4.4).

    rank = 0 if the value is 0, else (L + 0.5 x E) / N, where N is the number of
    citizens, L the number with a strictly lower value and E the number with an
    equal value, the citizen itself included.
    """
    total = len(values)
    counts: dict[int, int] = {}
    for value in values.values():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ScoringError("ranked values must be whole numbers, zero or more")
        counts[value] = counts.get(value, 0) + 1
    lower_count: dict[int, int] = {}
    running = 0
    for value in sorted(counts):
        lower_count[value] = running
        running += counts[value]
    ranks: dict[str, Fraction] = {}
    for key, value in values.items():
        if value == 0:
            ranks[key] = Fraction(0)
        else:
            ranks[key] = Fraction(2 * lower_count[value] + counts[value], 2 * total)
    return ranks


def penalty_factor(penalty: str, params: ScoringParams) -> Fraction:
    if penalty == PENALTY_SUSPENDED:
        return Fraction(0)
    if penalty == PENALTY_SCORE:
        return params.penalty_factor
    return Fraction(1)


def score_day(inputs: Sequence[CitizenDay], params: ScoringParams = ScoringParams()) -> dict[str, DayScore]:
    """Score every citizen for one day. Returns hotkey -> DayScore.

    Every citizen of the day is in 'inputs', resting and suspended ones included:
    N in the percentile rank is the number of citizens.
    """
    hotkeys = [item.hotkey for item in inputs]
    if len(set(hotkeys)) != len(hotkeys):
        raise ScoringError("a citizen appears twice in the day's inputs")
    v_ranks = percentile_ranks({item.hotkey: item.value_usd_cents for item in inputs})
    c_ranks = percentile_ranks({item.hotkey: item.commons_points for item in inputs})
    scores: dict[str, DayScore] = {}
    for item in inputs:
        v = v_ranks[item.hotkey]
        c = c_ranks[item.hotkey]
        d = Fraction(1) if item.duties_due == 0 else Fraction(item.duties_met, item.duties_due)
        s = params.weight_value * v + params.weight_commons * c + params.weight_duty * d
        factor = penalty_factor(item.penalty, params)
        if item.rest_day:
            q = item.previous_q
        else:
            q = quantize_score(
                factor * (params.smoothing * s + (1 - params.smoothing) * item.previous_q)
            )
        scores[item.hotkey] = DayScore(
            hotkey=item.hotkey, v=v, c=c, d=d, s=s, factor=factor, q=q, rest_day=item.rest_day
        )
    return scores
