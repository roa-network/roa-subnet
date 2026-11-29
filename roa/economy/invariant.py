"""The self-dealing invariant at canonical values (CANONICAL-V3 rows 3-6, doc 09 s10.5).

Per USD of job value on the escrow rail, a member who is payer, Demand Creator and
supplier at once (undetected, panel q = 1, scale s = 1):

    pays the Treasury fee lambda                 -lambda
    earns emission credit <= kappa x lambda      +kappa x lambda
    pays the Treasury allocation on that credit  -tau x kappa x lambda
    pays the judge fee                           -fee
    may get back a share c of the Welfare half of its own Treasury fee (WF3 caps c at 0.30,
    WF8 at 0.40), worth 0.535 c per USD of Treasury fee; holding alpha h costs about 0.2 h.

    result = lambda x (-(1 - kappa (1 - tau)) - 0.2 h + 0.535 c) - fee

At lambda 10%, kappa 0.70, tau 10%: -3.7% at c = 0, -2.1% at c = 0.30, -1.6% at
c = 0.40; the judge fee takes another 0.5%. Burn rail: at most 0.80 N back, 0.72 N after
tax (Rail G is not built: the scorer refuses a burn-rail job, contribution.score_members).

THE EXTENDED INVARIANT (Art 2.5, CN-MI25), rule "floorfix/2" (owner items #9273-1, #9283 D1b,
#9321). ONE budget, per USD of Treasury fee RECEIVED, escrow rail and Rail F:

    credit after the Treasury allocation   kappa x (1 - te)
    + alive floor bought by the fee        floor multiple (admission.floor_fee_multiple)
    + Welfare return                       W(te) x c
    + Introduction (referral) share        REFERRAL_SHARE_OF_FEE (0 today)        <= 0.85

W(te), the Welfare money one fee creates, has ONE source: welfare_return_per_fee() =
max(0.535, 1/2 x (1 + te x kappa)). 1/2 x (1 + te x kappa) is the derivation of doc 09 s10.5
(half of the Treasury's inflow, the fee 1 plus the allocation te x kappa, goes to the Welfare
Fund); 0.535 is its value at launch and the only figure the papers print, so the budget never
counts less than the published number.

c is ONE named constant, FLOOR_WELFARE_CAP = WF8 0.40 (owner decision #9283 D1b). WF3 caps
the activity-linked return to the payer at 0.30 of the month's spending; WF8 caps
activity-linked + grants + voter-linked vendors TOGETHER at 0.40. WF8 is the larger number,
so counting it reserves more room for Welfare and leaves less for the floor: it is the
conservative choice for this budget. Both are caps on a month's AGGREGATE spending
(welfare.check_month); the budget models the worst case in which the whole capped share
flows back to the payer of the fee.

The floor multiple is the room left at the LOWEST lawful te (FLOOR_TE_BASIS_BP, Art 7.4: 5%),
because credit + Welfare falls as te rises. At kappa 0.70: 0.665 + 0.214 = 0.879 > 0.85, so
the fee-bought floor multiple is 0.

Low te (params.low_te_rule, an owner ruling D-F1 = B). At kappa 0.70, credit + the full
Welfare cap pass 0.85 when te is below 9.15%.
    "scale-welfare" (B, default): the Welfare cap IN FORCE for the day is scaled down to
        (0.85 - credit - floor - Introduction share) / W(te), never above 0.40, so the total is
        at most 0.85 over the whole 5-15% band. The cap in force is published in every earned
        day's evidence (outputs.invariant) and is the limit welfare.check_month must be given.
    "refuse" (A): a te below the safe point is refused.
Under both, credit + floor + Introduction share alone above 0.85 is refused, and so is a floor
multiple above floor_room() (the drift guard: the floor never takes room from Welfare).

The cap in force is ENFORCED where Welfare money is spent: welfare_vote.build_proposal and
welfare_vote.count take the month's evidence and hold the linked spending to the lower of
welfare_cap_in_force(params) and welfare.month_linked_max(that evidence).

Grandfathering (owner item #9351 d). The budget above is the budget of a job POSTED on or after
the cut-over day (params.invariant_rule_from_day). A job posted before it settles under the
rule published when it was posted (admission.job_rule): its fee buys floor at the old multiple
while the job is in the floor window, so for those jobs the total is the old rule's, not 0.85.
A network with no cut-over day (no day ever published under the old rule) has no such job.

epoch_gate() runs on every path that computes a day (pipeline.run_epoch, so also rebuild,
the demo, the weekly jobs and the command line): an unsafe earned day raises before anything
is scored, written or sent. A file published before the fix (params.RULE_LEGACY) is only ever
RE-CHECKED, under the old arithmetic, and only for a day before the reader's cut-over day.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Mapping

from roa.common.errors import ConfigError
from roa.economy import welfare as WF
from roa.economy.params import (
    BP,
    LOW_TE_REFUSE,
    LOW_TE_SCALE_WELFARE,
    RAIL_BURN,
    RAIL_ESCROW,
    RAIL_FEE,
    RULE_FLOORFIX,
    RULE_LEGACY,
    EconomyParams,
    is_day,
)

#: doc 09 s10.5 as printed: the Welfare money per USD of Treasury fee at launch (te 10%, kappa 0.70).
WELFARE_RETURN_PER_LEVY = Fraction(535, 1000)
HOLDING_COST_PER_LEVY = Fraction(2, 10)
EXTENDED_LIMIT = Fraction(85, 100)
JUDGE_FEE = Fraction(5, 1000)

#: The two Welfare caps, read from the Welfare rules themselves (one source: economy/welfare.py).
WELFARE_CAP_WF3 = WF.WF3_ACTIVITY_MAX
WELFARE_CAP_WF8 = WF.WF8_AGGREGATE_MAX
#: THE Welfare cap the budget counts. The ONLY place it is chosen (owner decision an owner ruling).
FLOOR_WELFARE_CAP = WELFARE_CAP_WF8
#: Constitution Art 7.4 (CN-TX6): the Treasury allocation stays between 5% and 15%.
LAWFUL_TE_MIN_BP = 500
LAWFUL_TE_MAX_BP = 1500
#: The Treasury allocation the floor budget is computed at: the lowest lawful one. The live te
#: is used whenever it is LOWER than this basis, so a raised basis can never under-count.
FLOOR_TE_BASIS_BP = LAWFUL_TE_MIN_BP
#: doc 09 s10.5: with no cost owed, half of the Treasury's inflow goes to the Welfare Fund.
WELFARE_SHARE_OF_TREASURY = Fraction(1, 2)
#: The share of a Treasury fee paid on as an Introduction (referral) reward. No such reward
#: exists in the code today: 0. It is a term of the budget so that a referral design cannot
#: ship outside it; a value above 0 passes only when the whole sum, with the FULL Welfare cap,
#: still fits under 0.85 (at launch the room is 0.006). Changing this number changes
#: floor_room, so it needs a new rule id (params.INVARIANT_RULES) and a cut-over day.
REFERRAL_SHARE_OF_FEE = Fraction(0)
#: The rails on which a Treasury fee earns Lane A credit (params.kappa_bp).
FEE_RAILS = (RAIL_ESCROW, RAIL_FEE)


def _kappa(params: EconomyParams) -> Fraction:
    """The highest credit ceiling of any fee-bearing rail."""
    return max(Fraction(params.kappa_bp(rail), BP) for rail in FEE_RAILS)


def _welfare_cap(c: Fraction | None) -> Fraction:
    """The Welfare cap in use: FLOOR_WELFARE_CAP unless one is given (tests, the two variants)."""
    value = FLOOR_WELFARE_CAP if c is None else c
    if not isinstance(value, Fraction) or not 0 <= value <= 1:
        raise ConfigError("extended Invariant: the Welfare cap must be a Fraction between 0 and 1: refusing to start")
    return value


def _referral(share: Fraction | None) -> Fraction:
    value = REFERRAL_SHARE_OF_FEE if share is None else share
    if not isinstance(value, Fraction) or not 0 <= value <= 1:
        raise ConfigError("extended Invariant: the Introduction share must be a Fraction between 0 and 1: refusing to start")
    return value


def _lawful_te(te_bp: object, what: str) -> int:
    if not isinstance(te_bp, int) or isinstance(te_bp, bool) or not LAWFUL_TE_MIN_BP <= te_bp <= LAWFUL_TE_MAX_BP:
        raise ConfigError(f"extended Invariant: {what} must be a whole number of basis points within the 5-15% bounds: refusing to start")
    return te_bp


def floor_te_bp(params: EconomyParams, te_bp: int | None = None) -> int:
    """The Treasury allocation (basis points) the floor budget is computed at.

    Not given: the lower of FLOOR_TE_BASIS_BP (the lowest lawful te, 5%) and the live te. The
    lower te is always the worse case, so this never under-counts. Given: that te, checked."""
    if te_bp is None:
        te_bp = min(_lawful_te(FLOOR_TE_BASIS_BP, "FLOOR_TE_BASIS_BP"), _lawful_te(params.emission_tax_bp, "the Treasury allocation"))
    return _lawful_te(te_bp, "the Treasury allocation")


def max_credit_after_allocation(params: EconomyParams, te_bp: int) -> Fraction:
    """The most Lane A credit one USD of Treasury fee can earn, after the Treasury allocation
    (the highest ceiling of the fee-bearing rails: escrow and Rail F)."""
    return _kappa(params) * (1 - Fraction(_lawful_te(te_bp, "the Treasury allocation"), BP))


def welfare_return_per_fee(params: EconomyParams, te_bp: int) -> Fraction:
    """THE Welfare money one USD of Treasury fee creates at most. The one source of this number.

    max(0.535, 1/2 x (1 + te x kappa)): half of the fee (1) plus half of the Treasury allocation
    on the credit that fee earns (te x kappa), and never less than the 0.535 the papers print."""
    derived = WELFARE_SHARE_OF_TREASURY * (1 + Fraction(_lawful_te(te_bp, "the Treasury allocation"), BP) * _kappa(params))
    return max(WELFARE_RETURN_PER_LEVY, derived)


def max_welfare_return(params: EconomyParams, te_bp: int, c: Fraction | None = None) -> Fraction:
    """The most Welfare money that can flow back to the payer per USD of its Treasury fee, at
    the full cap c (not scaled; see welfare_cap_in_force)."""
    return welfare_return_per_fee(params, te_bp) * _welfare_cap(c)


def self_deal_result(params: EconomyParams, c: Fraction = Fraction(0), h: Fraction = Fraction(0), fee: Fraction = Fraction(0)) -> Fraction:
    """Net result per USD of job value for an undetected self-trade on the escrow rail."""
    lam = Fraction(params.job_tax_bp, BP)
    kappa = Fraction(params.kappa_bp(RAIL_ESCROW), BP)
    tau = Fraction(params.emission_tax_bp, BP)
    per_levy = -(1 - kappa * (1 - tau)) - HOLDING_COST_PER_LEVY * h + welfare_return_per_fee(params, params.emission_tax_bp) * c
    return lam * per_levy - fee


def burn_rail_back(params: EconomyParams) -> Fraction:
    """What comes back, after the Treasury allocation, per alpha burned on the burn rail."""
    return Fraction(params.kappa_bp(RAIL_BURN), BP) * (1 - Fraction(params.emission_tax_bp, BP))


def extended_return(params: EconomyParams, c: Fraction) -> Fraction:
    """Credit after the Treasury allocation plus the Welfare return at cap c, per USD of
    Treasury fee, at the live te. Two of the four terms only (no floor, no Introduction share):
    a report figure for the papers' tables. The check that decides is combined_problems()."""
    te = params.emission_tax_bp
    return max_credit_after_allocation(params, te) + max_welfare_return(params, te, c)


def invariant_holds(params: EconomyParams, c_max: Fraction = Fraction(40, 100)) -> bool:
    """True when a self-trade loses at every c up to c_max, the burn rail returns less than it
    burns, and the combined check (all four terms, the rule in force) finds no problem."""
    try:
        clean = combined_problems(params, c=c_max) == []
    except ConfigError:
        return False
    return self_deal_result(params, c=c_max) < 0 and burn_rail_back(params) < 1 and clean


# ---------------------------------------------------------------------------
# credit + alive floor + Welfare return + Introduction share in one budget
# ---------------------------------------------------------------------------


def floor_room(params: EconomyParams, *, c: Fraction | None = None, te_bp: int | None = None,
               referral: Fraction | None = None) -> Fraction:
    """The alive floor one USD of Treasury fee may buy: what is left under 0.85 after the most
    credit, the most Welfare return (full cap) and the Introduction share the same fee can
    bring. Never below 0."""
    te = floor_te_bp(params, te_bp)
    used = max_credit_after_allocation(params, te) + max_welfare_return(params, te, c) + _referral(referral)
    return max(Fraction(0), EXTENDED_LIMIT - used)


def combined_return(params: EconomyParams, floor: Fraction, *, c: Fraction | None = None, te_bp: int | None = None,
                    referral: Fraction | None = None) -> Fraction:
    """Credit + the given floor multiple + the Welfare return at the FULL cap c + the
    Introduction share, per USD of Treasury fee, at one te (not given: floor_te_bp)."""
    te = floor_te_bp(params, te_bp)
    return max_credit_after_allocation(params, te) + floor + max_welfare_return(params, te, c) + _referral(referral)


def _floor_in_use(params: EconomyParams, floor: Fraction | None) -> Fraction:
    if floor is None:
        from roa.economy.admission import floor_fee_multiple  # lazy: admission reads this module

        floor = floor_fee_multiple(params)
    if not isinstance(floor, Fraction) or floor < 0:
        raise ConfigError("extended Invariant: the alive-floor multiple is not a Fraction of 0 or more: refusing to start")
    return floor


def welfare_cap_in_force(params: EconomyParams, *, floor: Fraction | None = None, c: Fraction | None = None,
                         referral: Fraction | None = None) -> Fraction:
    """The Welfare cap that applies to money raised under these parameters (live te).

    low_te_rule "refuse" (A): the full cap c. "scale-welfare" (B, #9321): the lower of c and
    (0.85 - credit - floor - Introduction share) / W(te), so the four terms never pass 0.85.
    Raises ConfigError when even a Welfare return of 0 would not fit."""
    full = _welfare_cap(c)
    if params.low_te_rule == LOW_TE_REFUSE:
        return full
    if params.low_te_rule != LOW_TE_SCALE_WELFARE:
        raise ConfigError("extended Invariant: low_te_rule is not one this version knows: refusing to start")
    te = _lawful_te(params.emission_tax_bp, "the Treasury allocation")
    room = EXTENDED_LIMIT - max_credit_after_allocation(params, te) - _floor_in_use(params, floor) - _referral(referral)
    if room < 0:
        raise ConfigError("extended Invariant: credit + alive floor + Introduction share alone are above 17/20: refusing to start")
    return min(full, room / welfare_return_per_fee(params, te))


def combined_problems(params: EconomyParams, *, floor: Fraction | None = None, c: Fraction | None = None,
                      referral: Fraction | None = None) -> list[str]:
    """[] when credit + alive floor + Welfare return + Introduction share stays at or below
    0.85 per USD of Treasury fee at the LIVE te (what is paid today; a te change is a parameter
    change, which runs this check again). floor not given: the multiple the pipeline really
    uses (admission.floor_fee_multiple), so a floor rule that drifts from this budget is
    caught here: a multiple above floor_room(params) is a problem under either low-te rule,
    whatever the total comes to."""
    if params.invariant_rule != RULE_FLOORFIX:
        return [f"extended Invariant: the rule {params.invariant_rule} is the rule of days published before the fix; "
                f"it is re-checked for those days and never used for a new one"]
    problems: list[str] = []
    if params.floor_requires_bond is not True:
        problems.append("extended Invariant: floor_requires_bond is off, so the alive floor would not be capped by the fees paid")
    try:
        floor = _floor_in_use(params, floor)
    except ConfigError as exc:
        return problems + [str(exc)]
    te = _lawful_te(params.emission_tax_bp, "the Treasury allocation")
    credit = max_credit_after_allocation(params, te)
    share = _referral(referral)
    full = _welfare_cap(c)
    room = floor_room(params, c=c, referral=referral)
    if floor > room:
        # FIX ROUND 3 (an owner ruling, drift guard), under BOTH low-te rules: the fee-bought floor may
        # never be above the room this rule leaves for it. Without this line a floor rule that
        # drifted back to 0.85 - credit would start under "scale-welfare" and take its room by
        # pushing the Welfare cap in force to 0.
        problems.append(
            f"extended Invariant (Art 2.5, CN-MI25): the alive-floor multiple in use, {floor}, is above the room the rule "
            f"{RULE_FLOORFIX} leaves for a fee-bought floor, {room}: the floor rule has drifted from the budget"
        )
    fixed = credit + floor + share
    if fixed > EXTENDED_LIMIT:
        problems.append(
            f"extended Invariant (Art 2.5, CN-MI25): at a Treasury allocation of {te} bp, credit {credit} + alive floor "
            f"{floor} + Introduction share {share} = {fixed} per USD of Treasury fee, above {EXTENDED_LIMIT} before any Welfare return"
        )
        return problems
    if share > 0 and fixed + welfare_return_per_fee(params, te) * full > EXTENDED_LIMIT:
        # An Introduction share is new money out of the same fee. It ships only when it fits
        # beside the FULL Welfare cap: it never takes its room by scaling Welfare down.
        problems.append(
            f"extended Invariant (Art 2.5, CN-MI25): an Introduction share of {share} has no proven room: credit {credit} + alive floor "
            f"{floor} + the full Welfare return {welfare_return_per_fee(params, te) * full} + the share = "
            f"{fixed + welfare_return_per_fee(params, te) * full} per USD of Treasury fee, above {EXTENDED_LIMIT}"
        )
        return problems
    if params.low_te_rule == LOW_TE_SCALE_WELFARE:
        return problems  # the Welfare cap in force takes exactly the room left (welfare_cap_in_force)
    if params.low_te_rule != LOW_TE_REFUSE:
        return problems + ["extended Invariant: low_te_rule is not one this version knows"]
    welfare = welfare_return_per_fee(params, te) * full
    total = fixed + welfare
    if total > EXTENDED_LIMIT:
        problems.append(
            f"extended Invariant (Art 2.5, CN-MI25): at a Treasury allocation of {te} bp, credit {credit} + alive floor "
            f"{floor} + Welfare return {welfare} + Introduction share {share} = {total} per USD of Treasury fee, above {EXTENDED_LIMIT}"
        )
    return problems


def require_combined_invariant(params: EconomyParams, *, floor: Fraction | None = None, c: Fraction | None = None,
                               referral: Fraction | None = None) -> None:
    """Raise ConfigError unless the four terms are proven at or below 0.85. Anything that
    cannot be computed also refuses (fail closed)."""
    try:
        problems = combined_problems(params, floor=floor, c=c, referral=referral)
    except ConfigError:
        raise
    except Exception as exc:  # an unreadable input is a refusal, never a pass
        raise ConfigError(f"extended Invariant: the combined check could not be computed ({type(exc).__name__}): refusing to start") from exc
    if problems:
        raise ConfigError("; ".join(problems) + ": refusing to start")


def _text(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def day_statement(params: EconomyParams) -> dict[str, str]:
    """What an earned day's evidence publishes about the budget (outputs.invariant): the rule,
    each term per USD of Treasury fee at the live te, and the Welfare cap in force. Call only
    after require_combined_invariant passed."""
    te = _lawful_te(params.emission_tax_bp, "the Treasury allocation")
    floor = _floor_in_use(params, None)
    cap = welfare_cap_in_force(params)
    credit = max_credit_after_allocation(params, te)
    welfare = welfare_return_per_fee(params, te) * cap
    share = _referral(None)
    return {
        "rule": params.invariant_rule,
        "low_te_rule": params.low_te_rule,
        "credit": _text(credit),
        "floor_multiple": _text(floor),
        "welfare_cap_in_force": _text(cap),
        "welfare_return": _text(welfare),
        "introduction_share": _text(share),
        "total": _text(credit + floor + welfare + share),
        "limit": _text(EXTENDED_LIMIT),
    }


def epoch_gate(params: EconomyParams, day: str, *, burn_all: bool, legacy_replay_before_day: str | None = None,
               standing: Mapping[str, Any] | None = None) -> str:
    """The gate of every computed day. Returns the rule id the day runs under, or raises
    ConfigError before anything is scored.

    - A burn-all day pays no member: it passes under either rule (the burn is never held up).
      Everything below is about EARNED days.
    - A RULE_LEGACY parameter set (a file published before the fix) passes ONLY as a re-check:
      the reader names its cut-over day (legacy_replay_before_day) and the day lies before it.
      The validator command never names one, so no new day is computed under the old rule.
    - Under RULE_FLOORFIX: a day before the reader's cut-over day, or before the file's own
      invariant_rule_from_day, is refused (a published day is never recomputed under a later
      rule). An earned day must pass
      require_combined_invariant, and every standing factor must be 0-10,000 bp (the budget
      assumes a penalty only ever lowers credit)."""
    if not is_day(day):
        raise ConfigError("the day is written YYYY-MM-DD")
    if legacy_replay_before_day is not None and not is_day(legacy_replay_before_day):
        raise ConfigError("the cut-over day is written YYYY-MM-DD")
    if not isinstance(burn_all, bool):
        raise ConfigError("burn_all must be true or false")
    rule = getattr(params, "invariant_rule", None)
    if rule not in (RULE_LEGACY, RULE_FLOORFIX):
        raise ConfigError("the parameters name an extended-Invariant rule this version does not know: refusing to start")
    if burn_all:
        # The whole miner row goes to the burn UID: no credit, no floor, no member is paid, so
        # neither rule has anything to decide and the burn is never held up by this gate.
        return rule
    if rule == RULE_LEGACY:
        if legacy_replay_before_day is None:
            raise ConfigError(
                f"the parameters carry the rule {RULE_LEGACY} (a file from before the alive-floor fix). It is re-checked only for "
                f"days before the network's cut-over day, which the reader must name; no new day is computed under it"
            )
        if not day < legacy_replay_before_day:
            raise ConfigError(f"the day {day} is on or after the cut-over day {legacy_replay_before_day}: it must carry the rule {RULE_FLOORFIX}")
        return RULE_LEGACY
    if legacy_replay_before_day is not None and day < legacy_replay_before_day:
        raise ConfigError(f"the day {day} is before the cut-over day {legacy_replay_before_day}: it was published under the rule "
                          f"{RULE_LEGACY} and is never recomputed under {RULE_FLOORFIX}")
    start = params.invariant_rule_from_day
    if start is not None and day < start:
        raise ConfigError(f"the rule {RULE_FLOORFIX} of these parameters starts on {start}; the day {day} is before it")
    require_combined_invariant(params)
    for hotkey, factor in (standing or {}).items():
        if isinstance(factor, bool) or not isinstance(factor, int) or not 0 <= factor <= BP:
            raise ConfigError("a standing factor must be a whole number of basis points from 0 to 10000")
    return RULE_FLOORFIX
