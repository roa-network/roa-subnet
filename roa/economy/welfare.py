"""Welfare Fund rules WF1-WF8 and the Welfare vote (CANONICAL-V3 row 18; doc 13).

WF1 nothing per head; WF2 >= 55% shared goods; WF3 activity-linked <= 30% of spending,
per Operator cluster <= 5% of that pool; WF4 grants <= 15% and USD 2,000 per Operator
per quarter; WF5 in kind before cash; WF6 spend only what has arrived (no unsold alpha
at quoted value); WF7 signers execute a passed, compliant proposal within 10 days;
WF8 activity-linked + grants + vendors linked to a voter <= 40% of the month.

The vote: voter = Operator cluster; per-cluster cap max(5%, 3/voters) of the quadratic
weight (excess given to nobody); pass = >= 60% of quadratic weight cast AND > 50% of
linear contribution cast, quorum 30% of the roll on each count; tallies signed by the
Clerk, the opener and 2 Verifiers + on-chain hash before payment, then a 72 h challenge;
no binding vote before the Council is seated and 10 clusters exist.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any, Mapping, Sequence

from roa.common.errors import RoaError

CAT_SHARED = "shared"
CAT_ACTIVITY = "activity"
CAT_GRANT = "grant"
CAT_OTHER = "other"
CATEGORIES = (CAT_SHARED, CAT_ACTIVITY, CAT_GRANT, CAT_OTHER)

WF2_SHARED_MIN = Fraction(55, 100)
WF3_ACTIVITY_MAX = Fraction(30, 100)
WF3_PER_CLUSTER_MAX = Fraction(5, 100)
WF4_GRANT_MAX = Fraction(15, 100)
WF4_GRANT_PER_QUARTER_USD = 2_000
WF7_EXECUTE_DAYS = 10
WF8_AGGREGATE_MAX = Fraction(40, 100)

QUAD_PASS = Fraction(60, 100)
LINEAR_PASS = Fraction(50, 100)  # strictly more than
QUORUM = Fraction(30, 100)
CAP_FLOOR = Fraction(5, 100)
MIN_CLUSTERS_BINDING = 10
CHALLENGE_HOURS = 72
TALLY_SIGNERS = ("clerk", "opener", "verifier", "verifier")


class WelfareError(RoaError):
    """A Welfare input is malformed."""


@dataclass(frozen=True)
class SpendLine:
    usd: int  # whole US dollars
    category: str
    cluster: str | None = None  # the Operator cluster that benefits (activity / grant)
    per_head: bool = False  # allotted per UID or per Operator (WF1 forbids)
    cash: bool = False  # paid to the citizen in cash rather than to a vendor
    vendor_linked_to_voter: bool = False
    from_unsold_alpha: bool = False  # paid out of unrealised alpha at quoted value (WF6)


#: FIX ROUND 4 (R4): a funded month is 30 days (the Lane B month of pipeline.MONTH_DAYS).
MONTH_DAYS = 30


def month_linked_max(evidence_files: Sequence[Mapping[str, Any]], *, month_start: str | None = None,
                     cutover: str | None = None) -> Fraction:
    """The linked-spending cap of a month under the extended Invariant (rule floorfix/2, owner
    ruling #9321 D-F1 = B): the LOWEST outputs.invariant.welfare_cap_in_force of the month's
    earned days. An earned day without the figure, or no earned day, is refused: a cap is
    never guessed. Burn-all days pay no member and set no cap.

    FIX ROUND 4 (R4): month_start (YYYY-MM-DD, the first day of the funded month: MONTH_DAYS days
    from it) makes the evidence COMPLETE: one file for every day of that month and no other day.
    A missing or extra day is refused, so a month cannot be read from a few of its days.

    FIX ROUND 3 (#9351 c): an earned day published under the OLD rule (its own parameters carry
    no invariant_rule: params.RULE_LEGACY) counts at the full WF8 cap, 40%. That day was
    computed with no scaling of Welfare, so 40% is the cap it was published under; without this
    the month of a cut-over could spend nothing. A day of the new rule must still publish its
    figure. Two files for one day are refused.

    FIX ROUND 4 (R2; reviewer MED-1): the old rule of a day is read by EconomyParams.from_dict (the
    parameters of the day, not the presence of a key). An old-rule day counts at 40% only when it
    is dated before the network's cut-over day (cutover, from the parameters that are used to read
    the month). A day that reads as old but carries the new rule's figure is refused, and so is an
    old-rule day with no cut-over day to check it against in a vote (month_start given). A new-rule
    day with its rule fields stripped therefore reads as old, and is refused on or after the cut-over.

    FIX ROUND 5 (F1): the mode of a day is never taken from its label alone. A file that carries its
    inputs must state the mode those inputs give (inputs.burn_all); a label that differs is refused.
    In a vote (month_start given) a burn-all day is accepted only BEFORE validation started: a burn-all
    day after an earned day of the month, or on or after the start day the month's earned days name,
    is refused. So an earned day cannot be taken out of the month by relabelling it burn-all. The vote
    (welfare_vote.linked_cap) also rebuilds every file from its own inputs before the cap is used.

    FIX ROUND 6 (G3): a file that carries no inputs is refused here as well, on every call (with or without
    month_start): the label check above is never skipped."""
    caps = []
    days: set[Any] = set()
    earned_days: list[str] = []
    burn_days: list[str] = []
    start_days: set[Any] = set()
    for item in evidence_files:
        outputs = item.get("outputs") if isinstance(item, Mapping) else None
        if not isinstance(outputs, Mapping):
            raise WelfareError("an evidence file has no outputs")
        if item.get("day") in days:
            raise WelfareError(f"two evidence files for the day {item.get('day')}")
        days.add(item.get("day"))
        stated_earned = outputs.get("mode", "earned") == "earned"  # validation_start.MODE_EARNED
        inputs = item.get("inputs")
        if not isinstance(inputs, Mapping):
            # FIX ROUND 6 (G3): the label check is never skipped. A file without its inputs cannot show the
            # mode its label states, so it is refused here too (before, only the vote's rebuild refused it).
            raise WelfareError(f"the evidence of {item.get('day')} carries no inputs: REFUSED (the mode of a day is read "
                               "from inputs.burn_all, never from its label alone)")
        # FIX ROUND 5 (F1): the mode the inputs give (pipeline.run_epoch: burn_all), against the label
        if (inputs.get("burn_all") is not True) != stated_earned:
            raise WelfareError(f"the evidence of {item.get('day')} states a mode its own inputs do not give: "
                               "a day is never relabelled (earned or burn-all follows from inputs.burn_all)")
        if stated_earned:
            start_days.add(inputs.get("start_day"))
        if not stated_earned:  # a burn-all day sets no cap
            burn_days.append(str(item.get("day")))
            continue
        earned_days.append(str(item.get("day")))
        published = item.get("params")
        if isinstance(published, Mapping) and _published_rule(published, item.get("day")) == _rule_legacy():
            day = item.get("day")
            if "invariant" in outputs:
                raise WelfareError(f"the evidence of {day} carries the figure of the new rule, but its parameters carry no rule")
            if cutover is not None and str(day) >= cutover:
                raise WelfareError(f"the evidence of {day} is on or after the cut-over day {cutover} but carries the old rule")
            if month_start is not None and cutover is None:
                raise WelfareError(f"the evidence of {day} carries the old rule and no cut-over day is named to check it against")
            caps.append(WF8_AGGREGATE_MAX)  # a day of the old rule (before the cut-over): the full cap it was published under
            continue
        try:
            caps.append(Fraction(str(outputs["invariant"]["welfare_cap_in_force"])))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            raise WelfareError(f"the evidence of {item.get('day')} does not publish the Welfare cap in force") from None
    if month_start is not None:
        import datetime as _dt

        try:
            first = _dt.date.fromisoformat(month_start)
        except (TypeError, ValueError):
            raise WelfareError("the funded month starts on a day written YYYY-MM-DD") from None
        wanted = {(first + _dt.timedelta(days=i)).isoformat() for i in range(MONTH_DAYS)}
        if days != wanted:
            missing, extra = sorted(wanted - {str(d) for d in days}), sorted(str(d) for d in days - wanted)
            raise WelfareError(f"the evidence does not cover the funded month {month_start} day by day "
                               f"(missing {missing or 'none'}, outside the month {extra or 'none'})")
        # FIX ROUND 5 (F1): burn-all ends when validation starts and never comes back
        if earned_days and burn_days and max(burn_days) > min(earned_days):
            raise WelfareError(f"the evidence of {max(burn_days)} is a burn-all day after the earned day {min(earned_days)} of the funded "
                               "month: REFUSED (an earned day is never relabelled burn-all)")
        named = {day for day in start_days if day is not None}
        if len(named) > 1:
            raise WelfareError("the earned days of the funded month name more than one start day")
        if named and burn_days and max(burn_days) >= str(next(iter(named))):
            raise WelfareError(f"the evidence of {max(burn_days)} is a burn-all day on or after the start day {next(iter(named))} that the "
                               "month's earned days name: REFUSED (an earned day is never relabelled burn-all)")
    if not caps:
        raise WelfareError("no earned day in the month: there is no Welfare cap to read")
    low = min(caps)
    if not 0 <= low <= WF8_AGGREGATE_MAX:
        raise WelfareError("a published Welfare cap in force is outside 0 to 40%")
    return low


def _rule_legacy() -> str:
    from roa.economy.params import RULE_LEGACY

    return RULE_LEGACY


def _published_rule(published: Mapping[str, Any], day: Any) -> str:
    """FIX ROUND 4 (R2): the rule a day's parameters carry, read through EconomyParams.from_dict. A
    parameter set that does not read is refused, never guessed."""
    from roa.economy.params import EconomyParams

    try:
        return EconomyParams.from_dict(published).invariant_rule
    except Exception as exc:  # any unreadable parameter set is a refusal
        raise WelfareError(f"the parameters of the evidence of {day} do not read ({type(exc).__name__})") from None


def check_month(lines: Sequence[SpendLine], arrived_usd: int, grants_this_quarter: Mapping[str, int] | None = None,
                *, linked_max: Fraction | None = None) -> list[str]:
    """Return the WF rules a month's spending plan breaks (empty = compliant).

    linked_max (FIX ROUND 2, #9321): the Welfare cap in force for the month's money
    (month_linked_max). When it is below 40%, activity-linked + grants + voter-linked vendors
    must stay at or below it (and so must the activity-linked part alone): that is what keeps
    credit + floor + Welfare return at or below 0.85 at a low Treasury allocation."""
    out: list[str] = []
    if linked_max is not None and (not isinstance(linked_max, Fraction) or not 0 <= linked_max <= WF8_AGGREGATE_MAX):
        raise WelfareError("linked_max is a Fraction from 0 to 40%")
    for line in lines:
        if line.category not in CATEGORIES or isinstance(line.usd, bool) or not isinstance(line.usd, int) or line.usd < 0:
            raise WelfareError("a spend line is whole dollars in a known category")
    total = sum(line.usd for line in lines)
    if any(line.per_head for line in lines):
        out.append("WF1: a benefit is allotted per head")
    if total == 0:
        return out
    share = lambda cat: Fraction(sum(l.usd for l in lines if l.category == cat), total)  # noqa: E731
    if share(CAT_SHARED) < WF2_SHARED_MIN:
        out.append("WF2: shared goods are below 55% of spending")
    activity = sum(l.usd for l in lines if l.category == CAT_ACTIVITY)
    if share(CAT_ACTIVITY) > WF3_ACTIVITY_MAX:
        out.append("WF3: activity-linked benefits are above 30% of spending")
    by_cluster: dict[str, int] = {}
    for line in lines:
        if line.category == CAT_ACTIVITY and line.cluster:
            by_cluster[line.cluster] = by_cluster.get(line.cluster, 0) + line.usd
    if activity and any(Fraction(v, activity) > WF3_PER_CLUSTER_MAX for v in by_cluster.values()):
        out.append("WF3: one Operator cluster gets more than 5% of the activity pool")
    if share(CAT_GRANT) > WF4_GRANT_MAX:
        out.append("WF4: grants are above 15% of spending")
    quarter = dict(grants_this_quarter or {})
    for line in lines:
        if line.category == CAT_GRANT and line.cluster:
            quarter[line.cluster] = quarter.get(line.cluster, 0) + line.usd
    if any(v > WF4_GRANT_PER_QUARTER_USD for v in quarter.values()):
        out.append("WF4: a cluster's grants are above USD 2,000 this quarter")
    if any(l.cash and l.category == CAT_ACTIVITY for l in lines):
        out.append("WF5: an activity-linked benefit is paid in cash, not in kind")
    if total > arrived_usd or any(l.from_unsold_alpha for l in lines):
        out.append("WF6: spending is above what has arrived, or uses unsold alpha")
    linked = sum(l.usd for l in lines if l.category in (CAT_ACTIVITY, CAT_GRANT) or l.vendor_linked_to_voter)
    if Fraction(linked, total) > WF8_AGGREGATE_MAX:
        out.append("WF8: activity-linked + grants + voter-linked vendors are above 40%")
    if linked_max is not None and linked_max < WF8_AGGREGATE_MAX and Fraction(linked, total) > linked_max:
        out.append("Art 2.5: activity-linked + grants + voter-linked vendors are above the Welfare cap in force "
                   f"({linked_max.numerator}/{linked_max.denominator} of spending)")
    return out


def wf7_overdue(passed_day: str, today: str, executed: bool) -> bool:
    """WF7: a passed, compliant proposal not executed within 10 days is overdue."""
    days = (_dt.date.fromisoformat(today) - _dt.date.fromisoformat(passed_day)).days
    return not executed and days > WF7_EXECUTE_DAYS


@dataclass(frozen=True)
class Ballot:
    cluster: str
    contribution_usd: int  # Welfare inflow from the cluster's own judged activity, 90 days
    tenure_bp: int  # tenure factor in basis points (10000 = full)
    yes: bool


def _sqrt(value: Fraction) -> Fraction:
    # exact enough for a tally: integer square root at micro precision
    scaled = value * 10**12
    return Fraction(isqrt(scaled.numerator // scaled.denominator), 10**6)


def tally(ballots: Sequence[Ballot], roll: Mapping[str, int], council_seated: bool) -> dict[str, Any]:
    """Count a Welfare vote. roll maps every eligible cluster to its contribution (USD)."""
    if len({b.cluster for b in ballots}) != len(ballots):
        raise WelfareError("one ballot per Operator cluster")
    for ballot in ballots:
        if ballot.cluster not in roll:
            raise WelfareError("a ballot from a cluster that is not on the roll")
    voters = len(ballots)
    cap_share = max(CAP_FLOOR, Fraction(3, voters)) if voters else CAP_FLOOR
    quad_raw = {b.cluster: _sqrt(Fraction(b.contribution_usd * b.tenure_bp, 10_000)) for b in ballots}
    quad_total_raw = sum(quad_raw.values(), Fraction(0))
    cap = cap_share * quad_total_raw
    quad = {k: min(v, cap) for k, v in quad_raw.items()}  # excess given to nobody
    quad_cast = sum(quad.values(), Fraction(0))
    quad_yes = sum((quad[b.cluster] for b in ballots if b.yes), Fraction(0))
    lin_cast = sum(b.contribution_usd for b in ballots)
    lin_yes = sum(b.contribution_usd for b in ballots if b.yes)
    roll_lin = sum(roll.values())
    roll_quad = sum((_sqrt(Fraction(v)) for v in roll.values()), Fraction(0))
    quorum = roll_lin > 0 and Fraction(lin_cast, roll_lin) >= QUORUM and roll_quad > 0 and quad_cast / roll_quad >= QUORUM
    passes = bool(
        quorum
        and quad_cast > 0
        and quad_yes / quad_cast >= QUAD_PASS
        and lin_cast > 0
        and Fraction(lin_yes, lin_cast) > LINEAR_PASS
    )
    binding = council_seated and len(roll) >= MIN_CLUSTERS_BINDING
    return {
        "voters": voters,
        "cap_share": f"{cap_share.numerator}/{cap_share.denominator}",
        "quorum": quorum,
        "passes": passes,
        "binding": binding,
        "result": "passed" if passes and binding else ("advisory-pass" if passes else "failed"),
    }


def payment_allowed(signer_roles: Sequence[str], onchain_hash: bool, published_utc: str, now_utc: str) -> bool:
    """A tally pays out only when signed by Clerk + opener + 2 Verifiers, its hash is on
    chain, and the 72 h challenge window has passed."""
    roles = list(signer_roles)
    signed = roles.count("clerk") >= 1 and roles.count("opener") >= 1 and roles.count("verifier") >= 2
    t0 = _dt.datetime.fromisoformat(published_utc.replace("Z", "+00:00"))
    t1 = _dt.datetime.fromisoformat(now_utc.replace("Z", "+00:00"))
    return signed and onchain_hash and (t1 - t0) >= _dt.timedelta(hours=CHALLENGE_HOURS)
