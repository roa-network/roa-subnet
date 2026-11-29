"""Admission: one set of rules for every UID, however it was registered: the Entrant.

owner decision 2026-11-13 (J2, item 1): registration by proof of work is open - no TAO needed. Free
entry invites floods: thousands of UIDs that do nothing and hope to be paid for being
there. The answer here is NOT to treat proof-of-work UIDs differently (the validator
treats both routes the same; no rule below even receives the route). The answer is
that being registered earns nothing, and every benefit is tied to something a flood
cannot fake cheaply: a locked bond, judged work, or time.

v3.1 alignment (2026-11-13, ALIGN-REPORT C12): the v3 "newcomer" rules (3 accepted jobs + 14
days, one open award, USD 25 jobs, 50% earn-in) are replaced by THE ENTRANT of document 00
CN-MI28 and the canonical table, row 29 (the three amounts are [A] and open as P2):

    AF1  registration earns nothing. Before validation starts the whole miner row is
         burned (economy/validation_start.py); after, pay follows judged work only.
    AF2  the alive floor goes only to UIDs with a full role bond AND an accepted job in
         the last floor_active_days (CN-MI9, row 30). Entrants get no floor.
    AF3  THE ENTRANT: every UID without a full role bond, and every UID that has not yet
         graduated, is an Entrant (that includes every agent that came through the puzzle
         door). An Entrant takes Entrant-lane tasks only: seeded qualifying tasks worth at
         most entrant_task_max_usd_micro (USD 5) each, judged by the cheapest panel, in a
         lane that is entrant_lane_bp (10%) of the Lane B budget. All Entrants of one
         Operator cluster together are credited at most entrant_cluster_day_max_usd_micro
         (USD 10) a day (economy/lanes.py applies the lane and the cluster cap).
         Until graduation: no Lane A bids, no Demand Creator role, no alive floor.
    AF4  THE BOND FROM WORK: an Entrant's first credit fills its Supplier bond of USD 100
         (at the 7-day price): entrant_bond_fill_bp (100%) of its credit goes to the bond
         until the bond is full (bond_fill_split). Nothing is bought.
    AF5  bids_per_day and posts_per_day per member (code-only anti-flood limits; listed).
    AF6  seeded draws: one place per coldkey cluster (seed_draw_one_per_cluster), so
         many UIDs under one coldkey do not multiply their chances.
    AF7  seeded draws need a passed known-answer qualification task in the last
         qualification_valid_days: each UID in a swarm must do real work to enter.
    AF8  chain levers (the owner sets them, published, [A] numbers on the day): the PoW
         minimum difficulty, the shared bump multiplier and half-life, the per-block
         registration limit, immunity and the owner's immune UIDs. Pruning removes the
         lowest-emission non-immune UID first; a UID that earns nothing is pruned first.
    AF9  the weekly admission report (the ONLY place the route is read) counts
         registrations by route and day, and how many newcomers did any accepted work
         after 14 days. A flood is answered with one published change to the chain
         levers - never with a rule aimed at one route or one UID.
    AF10 GRADUATION: the role bond full and graduation_clean_days (7) days without a
         sanction; then the general lanes, the caps and the Operator's probation apply
         (CN-MI14: the first probation_days (30) of an Operator, credit at most
         probation_day_max_usd_micro (USD 50) a day). A cluster votes in the Welfare
         Fund only once one of its members has been graduated for
         welfare_vote_graduated_days (30) days.

Roles and their bonds (CN-MI15): Supplier USD 100, Demand Creator USD 50. A UID graduates
per role: its posted bond has covered that role's bond for 7 days with no sanction since.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping, Sequence

from roa.common.errors import RoaError
from fractions import Fraction

from roa.economy.market import CLASS_SEED, CLASS_VETTED, SettledJob
from roa.economy.members import Member, Members
from roa.economy.params import BP, EconomyParams, price_7d_avg

ROUTE_POW = "pow"
ROUTE_BURN = "burn"
ROUTES = (ROUTE_POW, ROUTE_BURN)
REPORT_SCHEMA = "roa.admission-report/1"
ROLE_SUPPLIER = "sp"
ROLE_DEMAND = "dc"
ROLES = (ROLE_SUPPLIER, ROLE_DEMAND)
#: G2 S3 (fix pass EC-6, PLAN 6.4 S3 [GDC], owner GO an owner ruling): at most 20 Entrant tasks a day are
#: posted by the Desk, and judging for the Entrant lane stays inside USD 5 of the USD 25 daily judge
#: budget (roa.judges.budget.Caps.entrant_day_microusd enforces the spend part). Kept here, not in
#: EconomyParams, so the published parameter file (and every evidence hash) is unchanged. [proposed]
DESK_ENTRANT_TASKS_PER_DAY = 20
ENTRANT_JUDGE_DAY_MAX_USD_MICRO = 5_000_000
JUDGE_DAY_BUDGET_USD_MICRO = 25_000_000
#: G2 S8 (CN-MI28, Law 1.10): the label every Republic-owned UID carries in published reports.
OWN_UID_LABEL = "republic-own"


class AdmissionError(RoaError):
    """An admission rule was asked about with inputs that do not hold."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise AdmissionError(message)


def _date(day: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(day)
    except (TypeError, ValueError):
        raise AdmissionError("a day is written YYYY-MM-DD") from None


def _days_between(first: str, last: str) -> int:
    return (_date(last) - _date(first)).days


def _plus_days(day: str, days: int) -> str:
    return (_date(day) + _dt.timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# what a member has done (route-blind)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Activity:
    """What the rules may know about a member. There is no field for the route."""

    accepted_jobs: int = 0  # settled jobs as supplier at or above the quality gate
    open_awards: int = 0
    bids_today: int = 0
    posts_today: int = 0
    qualified_on: str | None = None  # day a known-answer qualification task was passed
    bond_posted_usd_micro: int = 0  # the role bond posted (or filled from work), valued at the 7-day price
    sp_bond_full_on: str | None = None  # first day the bond covered the Supplier bond (USD 100)
    dc_bond_full_on: str | None = None  # first day the bond covered the Demand Creator bond (USD 50)
    last_sanction_on: str | None = None  # day of the member's latest sanction (P0 and up), if any
    # N11 (CN-MI15a; an owner ruling): the bond fixed in alpha once, on the day its collateral floor is
    # set, at the 7-day price of that day; never measured again. 0 / None = not fixed yet.
    bond_fixed_on: str | None = None
    bond_price_7d_micro: int = 0  # USD micro per whole alpha, the 7-day price on bond_fixed_on
    bond_floor_alpha_units: int = 0  # the UID's collateral floor (10**9 units = 1 alpha)
    bond_locked_alpha_units: int = 0  # the UID's locked collateral


def role_bond_usd_micro(role: str, params: EconomyParams) -> int:
    _need(role in ROLES, "role is sp or dc")
    return params.supplier_bond_usd_micro if role == ROLE_SUPPLIER else params.demand_bond_usd_micro


ALPHA_UNITS = 10**9
BOND_RECORD_SCHEMA = "roa.bond-fixed/1"


def fix_bond(
    activity: Activity,
    day: str,
    price_7d_micro: int | None = None,
    *,
    daily_prices_usd_micro: Sequence[int] | None = None,
    floor_alpha_units: int | None = None,
    locked_alpha_units: int | None = None,
    params: EconomyParams | None = None,
) -> Activity:
    """N11: fix the bond in alpha once, on the day the collateral floor is set, at that day's
    7-day price. A bond already fixed is never fixed again.

    GFIX X07: give daily_prices_usd_micro (the 7 daily readings); the price is computed with
    params.price_7d_avg (a typed price_7d_micro must then equal it).
    GFIX X11: floor_alpha_units / locked_alpha_units are the chain's collateral floor and lock
    read in the same step. Fixing NEVER demotes (params default: the launch parameters): a member that is bonded
    before the fix (or graduated) must still be bonded after it, else the fix is refused."""
    _date(day)
    _need(activity.bond_fixed_on is None, "N11: a bond is fixed once and not measured again")
    if daily_prices_usd_micro is not None:
        try:
            average = price_7d_avg(daily_prices_usd_micro)
        except ValueError as exc:
            raise AdmissionError(f"N11: {exc}") from None
        _need(price_7d_micro is None or price_7d_micro == average, "N11: the given price is not the 7-day average of the readings")
        price_7d_micro = average
    _need(isinstance(price_7d_micro, int) and not isinstance(price_7d_micro, bool) and price_7d_micro > 0, "the 7-day price must be positive")
    changes: dict[str, Any] = {"bond_fixed_on": day, "bond_price_7d_micro": price_7d_micro}
    for name, value in (("bond_floor_alpha_units", floor_alpha_units), ("bond_locked_alpha_units", locked_alpha_units)):
        if value is not None:
            _need(isinstance(value, int) and not isinstance(value, bool) and value >= 0, f"{name} is a whole number, 0 or more")
            changes[name] = value
    fixed = replace(activity, **changes)
    if params is None:
        from roa.economy.params import launch_params

        params = launch_params()
    for role in ROLES:  # the demotion check always runs (GFIX X11)
        if is_bonded(activity, params, role) and not is_bonded(fixed, params, role):
            raise AdmissionError(
                f"N11: fixing the bond would demote a bonded member ({role}): give the chain's collateral floor "
                "and lock, which must cover the fixed alpha amount"
            )
    return fixed


def bond_records(activities: Mapping[str, Activity], params: EconomyParams) -> dict[str, dict[str, Any]]:
    """N11: the published bond record (amount, day, 7-day price) of every fixed bond."""
    out = {}
    for hotkey, activity in sorted(activities.items()):
        record = bond_record(activity, params)
        if record is not None:
            out[hotkey] = record
    return out


def bond_alpha_units(activity: Activity, role: str, params: EconomyParams) -> int | None:
    """N11: the role bond in alpha units: its USD amount / the 7-day price on the fixing day,
    rounded up. None while the bond is not fixed."""
    if activity.bond_fixed_on is None:
        return None
    return -(-role_bond_usd_micro(role, params) * ALPHA_UNITS // activity.bond_price_7d_micro)


def bond_record(activity: Activity, params: EconomyParams) -> dict[str, Any] | None:
    """N11: what the scorer publishes for a fixed bond: amount, day and price."""
    if activity.bond_fixed_on is None:
        return None
    return {
        "schema": BOND_RECORD_SCHEMA,
        "fixed_on": activity.bond_fixed_on,
        "price_7d_usd_micro": activity.bond_price_7d_micro,
        "sp_alpha_units": bond_alpha_units(activity, ROLE_SUPPLIER, params),
        "dc_alpha_units": bond_alpha_units(activity, ROLE_DEMAND, params),
    }


def graduation_day(activity: Activity, role: str, params: EconomyParams) -> str | None:
    """AF10: the first day the role bond had been full for 7 days with no sanction since; None if not yet."""
    full_on = activity.sp_bond_full_on if role == ROLE_SUPPLIER else activity.dc_bond_full_on
    if full_on is None or not is_bonded(activity, params, role):
        return None
    start = full_on
    if activity.last_sanction_on is not None and activity.last_sanction_on > start:
        start = activity.last_sanction_on  # the clean days count again from the latest sanction
    return _plus_days(start, params.graduation_clean_days)


def is_graduated(activity: Activity, day: str, params: EconomyParams, role: str = ROLE_SUPPLIER) -> bool:
    graduated = graduation_day(activity, role, params)
    return graduated is not None and graduated <= day


def is_entrant(activity: Activity, day: str, params: EconomyParams) -> bool:
    """AF3: an Entrant has graduated in no role (no full role bond, or not 7 clean days yet)."""
    return not any(is_graduated(activity, day, params, role) for role in ROLES)


def accepted_jobs_of(hotkey: str, jobs: Iterable[SettledJob], params: EconomyParams) -> int:
    return sum(1 for job in jobs if job.supplier == hotkey and job.quality_bp >= params.quality_gate_bp)


def _job_and_counts(item: Any) -> tuple[SettledJob, int | None, int | None]:
    """SD1: a CountedJob (selfdeal.count_jobs) gives its counted supply/demand; a bare
    SettledJob gives None (the old, raw reading: tests and tools only, never the pipeline)."""
    if hasattr(item, "supply_usd_micro") and hasattr(item, "job"):
        return item.job, item.supply_usd_micro, item.demand_usd_micro
    return item, None, None


def active_hotkeys(jobs: Iterable[Any], day: str, params: EconomyParams) -> set[str]:
    """Members with an accepted job settled in the last floor_active_days (day included).

    SD1 (F1, doc 09 11.2 'The floor ... per active, bonded UID'): given CountedJobs, a job
    makes a side active only if it COUNTS for that side after R1-R6 (supply > 0 for the
    supplier, demand > 0 for the demand creator). A job zeroed as self-dealing, a funding
    trail, a failed gate or a fully netted ring makes nobody active."""
    active: set[str] = set()
    for item in jobs:
        job, supply, demand = _job_and_counts(item)
        age = _days_between(job.settled_day, day)
        if not 0 <= age < params.floor_active_days:
            continue
        if job.quality_bp >= params.quality_gate_bp:
            if supply is None or supply > 0:
                active.add(job.supplier)
            if job.credit_to is not None and job.demand_class != CLASS_SEED and (demand is None or demand > 0):
                active.add(job.credit_to)
    return active


# SD1 (F1b): doc 09 10.5 extended Invariant: "Credit after the Treasury allocation, plus every
# benefit that scales with a citizen's own paid activity, must stay at or below 0.85 per USD
# given up." The floor is such a benefit once it is bought by paid jobs.
from roa.economy.invariant import EXTENDED_LIMIT as FLOOR_INVARIANT_LIMIT  # noqa: E402  one line, one name


def floor_fee_multiple(params: EconomyParams) -> Fraction:
    """SD1 (F1b), FLOORFIX (#9273-1): the floor a UID may draw per USD of Treasury fee it paid =
    the room left under the 0.85 line after the most the same fee can already bring back as
    Lane A credit, as Welfare return AND as Introduction share (0 today):

        max(0, 0.85 - kappa x (1 - te) - W(te) x c - Introduction share)

    with te the lowest lawful Treasury allocation (invariant.FLOOR_TE_BASIS_BP, 5%), W the one
    Welfare figure invariant.welfare_return_per_fee and c the one Welfare cap constant
    invariant.FLOOR_WELFARE_CAP. At the launch kappa 0.70 and the WF8 cap 0.40 (owner decision
    #9283 D1b): 0.665 + 0.214 = 0.879, already above 0.85, so the multiple is 0 and a UID whose
    floor is capped by its own fees draws none. (Before the fix: 0.85 - 0.63 = 0.22, which left
    the Welfare return out and let one fee bring back 1.01.) The arithmetic lives in
    invariant.floor_room so that the combined check and this rule cannot drift apart."""
    from roa.economy.invariant import floor_room
    from roa.economy.params import RULE_LEGACY

    if params.invariant_rule == RULE_LEGACY:
        # A file published before the fix: its days were computed with 0.85 - credit at the live
        # te, and are re-checked with the same arithmetic (never used for a new day:
        # invariant.epoch_gate).
        return legacy_floor_fee_multiple(params)
    return floor_room(params)


def legacy_floor_fee_multiple(params: EconomyParams) -> Fraction:
    """The floor multiple of the rule sd1-f1b/1: 0.85 - credit at the live te (no Welfare term).
    Used for re-checks of days published under that rule and, FIX ROUND 3 (#9351 d), for the
    fee of a job POSTED under it that is still in the floor window after the cut-over day."""
    credit = Fraction(params.kappa_bp("escrow"), 10_000) * (1 - Fraction(params.emission_tax_bp, 10_000))
    return max(Fraction(0), FLOOR_INVARIANT_LIMIT - credit)


def job_rule(job: SettledJob, params: EconomyParams, posted_before_cutover: Mapping[str, str] | None = None) -> str:
    """FIX ROUND 3 (#9351 d, grandfathering): the rule a job settles under = the rule in force
    on the day it was posted (EconomyParams.rule_for_posted_day). The posting day is read from
    the job (posted_utc: Rail F jobs carry it), else from posted_before_cutover (job id -> day,
    pipeline EpochInputs.posted_before_cutover), else it is taken to be the settlement day: a
    job settled before the cut-over day was posted before it, and a later job with no posting
    day on record has the rule of the day."""
    posted = getattr(job, "posted_utc", None)
    if isinstance(posted, str):
        day = posted[:10]
    else:
        day = (posted_before_cutover or {}).get(job.job_id, job.settled_day)
    return params.rule_for_posted_day(day)


def _fee_received(job: SettledJob, params: EconomyParams, fee_reads: Mapping[str, Any] | None) -> Fraction:
    """The Treasury fee of a job as the Treasury RECEIVED it (#9321 D-F2). Escrow rail: the fee
    is taken from the lock, so it is the job's fee. Rail F: the credited fee of the fee read
    (contribution.fee_read_credit = min(fee due, value received)); no good read, no fee."""
    from roa.economy.params import RAIL_FEE

    if getattr(job, "rail", None) != RAIL_FEE:
        return Fraction(job.tax_usd_micro)
    from roa.economy.contribution import fee_read_credit  # lazy: contribution imports market

    credited = fee_read_credit(job, (fee_reads or {}).get(job.job_id), params)
    return Fraction(0) if credited is None else min(credited, Fraction(job.tax_usd_micro))


def floor_fee_caps(
    counted: Iterable[Any], day: str, params: EconomyParams, miner_row_usd_micro: int | None,
    *, fee_reads: Mapping[str, Any] | None = None, vetted_independent: Iterable[str] | None = None,
    posted_before_cutover: Mapping[str, str] | None = None,
) -> dict[str, Fraction]:
    """SD1 (F1b): the most alive floor (as a share of today's row) each UID may draw today.

    Exact rule:
    - Window: jobs settled in the last floor_active_days (day included), accepted (q >= gate),
      that COUNT for the side (F1).
    - Fee paid: each such open-trade job's Treasury fee (tax_usd_micro, the fee actually paid)
      is split half to the demand side (credit_to, else poster) and half to the supplier, so a
      job's fee is attributed once in total, never twice.
    - Cap per day = floor_fee_multiple x fees paid in the window / floor_active_days, in row
      terms (/ miner_row_usd_micro). Over the window the floor bought by one fee is at most
      floor_fee_multiple x fee; with the Lane A credit and the Welfare return of the same fee
      the total stays <= 0.85 x fee (FLOORFIX #9273-1; invariant.require_combined_invariant).
    - Trusted work keeps the normal floor (no cap; the UID is absent from the result): a UID
      that supplied a counted seeded job (Treasury money, drawn by the public seed draw) or a
      counted job of a vetted buyer, or that is the vetted buyer's credit_to, in the window.
      That money is not the UID's own, so no wash buys it.
    - Every other floor-eligible UID gets an entry (0 when it paid nothing).
    Returns {} when the row value is unknown or not positive (no cap can be computed; the
    pipeline then keeps the old behaviour and notes it): ONLY under the old rule
    (params.RULE_LEGACY, re-checks of published days).

    Rule floorfix/2 (FIX ROUND 2, #9321):
    - the fee counted is the fee RECEIVED (Rail F: the credited fee of the fee read, at most the
      value that reached the Treasury; fee_reads);
    - a vetted buyer's job is trusted only when its id is in vetted_independent (the job has a
      checked independence record: economy/independence.py, pipeline
      EpochInputs.vetted_independent). Without it the job is treated as open work: both sides
      are capped by its fee;
    - an unknown or non-positive row value never lifts a cap: every capped UID gets 0.

    FIX ROUND 3 (#9351):
    - (e) under an independence record only the SUPPLIER of the vetted job is trusted. The
      member named as its credit_to stays capped by the fee (its half), record or no record:
      the record says the buyer's money is not the supplier's, it says nothing that makes the
      demand side's floor free;
    - (d) a job POSTED under the old rule (job_rule) keeps that rule's terms while it is in the
      window: its fee as the job states it, the old multiple (legacy_floor_fee_multiple), and
      a vetted job trusted on both sides without a record. Each fee is multiplied by the
      multiple of ITS OWN rule, so one day can hold both. The 0.85 budget of floorfix/2 is
      proven for jobs posted from the cut-over day on; a job posted before it brings back what
      the old rule allowed, as published when it was posted."""
    from roa.economy.params import RULE_LEGACY

    if params.invariant_rule == RULE_LEGACY:
        return _floor_fee_caps_legacy(counted, day, params, miner_row_usd_micro)
    known_row = isinstance(miner_row_usd_micro, int) and not isinstance(miner_row_usd_micro, bool) and miner_row_usd_micro > 0
    independent = set(vetted_independent or ())
    multiple = {RULE_LEGACY: legacy_floor_fee_multiple(params), params.invariant_rule: floor_fee_multiple(params)}
    bought: dict[str, Fraction] = {}  # UID -> floor its fees buy over the window (USD micro)
    trusted: set[str] = set()
    for item in counted:
        job, supply, demand = _job_and_counts(item)
        age = _days_between(job.settled_day, day)
        if not 0 <= age < params.floor_active_days or job.quality_bp < params.quality_gate_bp:
            continue
        supply = job.gross_usd_micro if supply is None else supply
        demand = job.gross_usd_micro if demand is None else demand
        payer = job.credit_to or job.poster
        rule = job_rule(job, params, posted_before_cutover)
        old_terms = rule == RULE_LEGACY
        fee = Fraction(job.tax_usd_micro) if old_terms else _fee_received(job, params, fee_reads)
        half = multiple[rule] * fee / 2
        if job.demand_class == CLASS_SEED or (job.demand_class == CLASS_VETTED and (old_terms or job.job_id in independent)):
            if supply > 0:
                trusted.add(job.supplier)
            if job.demand_class == CLASS_VETTED and job.credit_to is not None:
                if old_terms:
                    if demand > 0:
                        trusted.add(job.credit_to)
                else:
                    bought.setdefault(job.credit_to, Fraction(0))
                    if demand > 0:
                        bought[job.credit_to] += half
            if job.demand_class == CLASS_VETTED and job.credit_to is None:
                # FIX ROUND 4 (R6): a trusted vetted job with NO credit_to has its buyer (the poster)
                # as the demand side. The poster is never trusted: its payout is capped by its half
                # of the fee, under the job's own rule, like any open job's demand side.
                bought.setdefault(job.poster, Fraction(0))
                if demand > 0:
                    bought[job.poster] += half
            continue
        bought.setdefault(job.supplier, Fraction(0))
        bought.setdefault(payer, Fraction(0))
        if supply > 0:
            bought[job.supplier] += half
        if demand > 0:
            bought[payer] += half
    if not known_row:
        return {h: Fraction(0) for h in sorted(bought) if h not in trusted}
    per_day = Fraction(1, params.floor_active_days) / Fraction(miner_row_usd_micro)
    return {h: v * per_day for h, v in sorted(bought.items()) if h not in trusted}


def _floor_fee_caps_legacy(
    counted: Iterable[Any], day: str, params: EconomyParams, miner_row_usd_micro: int | None
) -> dict[str, Fraction]:
    """floor_fee_caps exactly as it stood before the fix (rule sd1-f1b/1). Not to be edited:
    published days are re-checked against it byte for byte."""
    if not miner_row_usd_micro or miner_row_usd_micro <= 0:
        return {}
    fees: dict[str, Fraction] = {}
    trusted: set[str] = set()
    for item in counted:
        job, supply, demand = _job_and_counts(item)
        age = _days_between(job.settled_day, day)
        if not 0 <= age < params.floor_active_days or job.quality_bp < params.quality_gate_bp:
            continue
        supply = job.gross_usd_micro if supply is None else supply
        demand = job.gross_usd_micro if demand is None else demand
        payer = job.credit_to or job.poster
        if job.demand_class in (CLASS_SEED, CLASS_VETTED):
            if supply > 0:
                trusted.add(job.supplier)
            if job.demand_class == CLASS_VETTED and job.credit_to is not None and demand > 0:
                trusted.add(job.credit_to)
            continue
        half = Fraction(job.tax_usd_micro, 2)
        fees.setdefault(job.supplier, Fraction(0))
        fees.setdefault(payer, Fraction(0))
        if supply > 0:
            fees[job.supplier] += half
        if demand > 0:
            fees[payer] += half
    per_day = floor_fee_multiple(params) / params.floor_active_days / Fraction(miner_row_usd_micro)
    return {h: v * per_day for h, v in sorted(fees.items()) if h not in trusted}


def floor_eligible(bonded: Iterable[str], jobs: Iterable[Any], day: str, params: EconomyParams) -> list[str]:
    """AF2: a full role bond AND active. The pipeline passes this to the alive floor.
    SD1 (F1): the pipeline passes COUNTED jobs (selfdeal.count_jobs), see active_hotkeys."""
    return sorted(set(bonded) & active_hotkeys(jobs, day, params))


def bonded_hotkeys(bond_usd_micro: Mapping[str, int], params: EconomyParams) -> list[str]:
    """Members whose posted bond, valued today, covers a full role bond (the lower one: DC USD 50)."""
    least = min(params.supplier_bond_usd_micro, params.demand_bond_usd_micro)
    return sorted(hotkey for hotkey, value in bond_usd_micro.items() if value >= least)


def is_bonded(activity: Activity, params: EconomyParams, role: str = ROLE_SUPPLIER) -> bool:
    """A full role bond. N11: once fixed in alpha, the bond is full while the collateral floor
    and the locked collateral are both at least the fixed alpha amount; the price is not read.
    Before fixing, the posted USD value is compared (the earlier rule)."""
    fixed = bond_alpha_units(activity, role, params)
    if fixed is not None:
        return activity.bond_floor_alpha_units >= fixed and activity.bond_locked_alpha_units >= fixed
    return activity.bond_posted_usd_micro >= role_bond_usd_micro(role, params)


def in_probation(operator_first_graduation: str | None, day: str, params: EconomyParams) -> bool:
    """CN-MI14: the first probation_days of an Operator (from its first graduated UID)."""
    if operator_first_graduation is None:
        return False
    return 0 <= _days_between(operator_first_graduation, day) < params.probation_days


def cluster_may_vote(graduation_days: Iterable[str | None], day: str, params: EconomyParams) -> bool:
    """AF10: a cluster votes in the Welfare Fund once one of its members graduated 30 days ago."""
    return any(g is not None and _days_between(g, day) >= params.welfare_vote_graduated_days for g in graduation_days)


def desk_may_post_entrant_task(posted_today: int) -> tuple[bool, str]:
    """G2 S3 (EC-6): the Desk posts at most DESK_ENTRANT_TASKS_PER_DAY Entrant tasks a day."""
    _need(isinstance(posted_today, int) and not isinstance(posted_today, bool) and posted_today >= 0,
          "the number of Entrant tasks posted today is a whole number")
    if posted_today >= DESK_ENTRANT_TASKS_PER_DAY:
        return False, f"EC-6: the Desk posts at most {DESK_ENTRANT_TASKS_PER_DAY} Entrant tasks a day"
    return True, "ok"


def entrant_hotkeys(activities: Mapping[str, Activity], hotkeys: Iterable[str], day: str, params: EconomyParams) -> list[str]:
    """G2 S6: the hotkeys that are Entrants on day (is_entrant: no role graduated - a full bond
    AND graduation_clean_days without a sanction). A hotkey with no Activity is an Entrant."""
    return sorted(h for h in hotkeys if is_entrant(activities.get(h, Activity()), day, params))


def is_entrant_task(job_class: str, job_usd_micro: int, params: EconomyParams) -> bool:
    """An Entrant-lane task: a seeded qualifying task worth at most USD 5 (CN-MI28)."""
    return job_class == CLASS_SEED and 0 < job_usd_micro <= params.entrant_task_max_usd_micro


# ---------------------------------------------------------------------------
# the decisions (each returns (allowed, reason); the reason is published as is)
# ---------------------------------------------------------------------------


def may_bid(member: Member, activity: Activity, day: str, params: EconomyParams, *, job_class: str, job_usd_micro: int) -> tuple[bool, str]:
    if activity.bids_today >= params.bids_per_day:
        return False, f"AF5: {params.bids_per_day} bids a day is the limit"
    if not is_graduated(activity, day, params, ROLE_SUPPLIER):
        if not is_entrant_task(job_class, job_usd_micro, params):
            return False, "AF3: an Entrant takes Entrant-lane tasks only (seeded, at most USD 5); no Lane A bids before graduation"
    return True, "ok"


def may_post(activity: Activity, params: EconomyParams, day: str | None = None) -> tuple[bool, str]:
    """A credited job posting (the Demand Creator role)."""
    if activity.posts_today >= params.posts_per_day:
        return False, f"AF5: {params.posts_per_day} job postings a day is the limit"
    if day is not None and not is_graduated(activity, day, params, ROLE_DEMAND):
        return False, "AF3: no Demand Creator role before graduation (a full role bond and 7 days without a sanction)"
    return True, "ok"


def may_be_awarded(member: Member, activity: Activity, day: str, params: EconomyParams, *, job_class: str, job_usd_micro: int) -> tuple[bool, str]:
    if not is_graduated(activity, day, params, ROLE_SUPPLIER) and not is_entrant_task(job_class, job_usd_micro, params):
        return False, "AF3: an Entrant is awarded Entrant-lane tasks only (seeded, at most USD 5)"
    return True, "ok"


def in_seed_draw(activity: Activity, day: str, params: EconomyParams) -> tuple[bool, str]:
    """AF7: a passed known-answer task within qualification_valid_days."""
    if activity.qualified_on is None:
        return False, "AF7: pass the known-answer qualification task to enter seeded draws"
    age = _days_between(activity.qualified_on, day)
    if not 0 <= age < params.qualification_valid_days:
        return False, "AF7: the qualification has expired; pass it again"
    return True, "ok"


def bond_fill_split(payout_units: int, activity: Activity, params: EconomyParams, unit_price_micro: int) -> tuple[int, int]:
    """AF4: (units kept toward the bond, units paid out) for one credit of an Entrant.

    The first credit fills the Supplier bond: entrant_bond_fill_bp (100%) of it goes to the
    bond until the bond is full, never past what the bond still needs.
    """
    _need(isinstance(payout_units, int) and payout_units >= 0, "the payout is a whole number of units")
    _need(isinstance(unit_price_micro, int) and unit_price_micro > 0, "the unit price must be positive")
    fixed = bond_alpha_units(activity, ROLE_SUPPLIER, params)
    if fixed is not None:  # N11: fixed in alpha; today's price is not read
        missing_units = fixed - activity.bond_locked_alpha_units
        if missing_units <= 0 or payout_units == 0:
            return 0, payout_units
        keep = min(payout_units * params.entrant_bond_fill_bp // BP, missing_units)
        return keep, payout_units - keep
    missing_usd = params.supplier_bond_usd_micro - activity.bond_posted_usd_micro
    if missing_usd <= 0 or payout_units == 0:
        return 0, payout_units
    keep = payout_units * params.entrant_bond_fill_bp // BP
    # units still needed, rounded up; prices are micro-dollars per whole unit (10**9 units)
    needed_units = -(-missing_usd * 10**9 // unit_price_micro)
    keep = min(keep, needed_units)
    return keep, payout_units - keep


def one_place_per_cluster(ranked: Sequence[str], members: Members) -> list[str]:
    """AF6: walk a ranked list; keep the first hotkey of each coldkey cluster only."""
    seen: set[str] = set()
    kept: list[str] = []
    for hotkey in ranked:
        member = members.get(hotkey)
        cluster = member.coldkey if member is not None else hotkey
        if cluster in seen:
            continue
        seen.add(cluster)
        kept.append(hotkey)
    return kept


# ---------------------------------------------------------------------------
# AF9: the weekly admission report - the only reader of the route
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegistrationEvent:
    uid: int
    hotkey: str
    coldkey: str
    route: str
    block: int
    day: str
    own: bool = False  # G2 S8: a Republic-owned UID (founder test agent, Treasury UID); labelled

    def __post_init__(self) -> None:
        _need(self.route in ROUTES, "route must be pow or burn")
        _date(self.day)
        _need(isinstance(self.own, bool), "own is true or false")
        # G2 S8 (Law 1.10, CN-MI28): the Republic's own UIDs use the paid door. An own UID that
        # arrived by the puzzle (PoW) route is refused.
        _need(not (self.own and self.route == ROUTE_POW),
              "S8: an own UID uses the paid door; an own UID arriving by the puzzle (PoW) route is refused")


def label_own_uids(
    events: Sequence[RegistrationEvent],
    own_hotkeys: Iterable[str],
    own_coldkeys: Iterable[str] | None = None,
    refused: list[dict[str, Any]] | None = None,
) -> list[RegistrationEvent]:
    """G2 S8: mark the Republic's own UIDs (own_hotkeys, from the published own-UID list).

    GFIX X19: with own_coldkeys, a listed hotkey under another coldkey is not an own UID (it is
    labelled nothing). When refused (a list) is given, a listed own UID that arrived by the
    PoW route is reported there (an alert row) instead of stopping the whole report; without
    it, the old behaviour (AdmissionError) is kept."""
    own = set(own_hotkeys)
    colds = None if own_coldkeys is None else set(own_coldkeys)
    out = []
    for event in events:
        if event.hotkey in own and not event.own and (colds is None or event.coldkey in colds):
            if event.route == ROUTE_POW and refused is not None:
                refused.append({"uid": event.uid, "label": OWN_UID_LABEL, "route": ROUTE_POW,
                                "alert": "S8: an own UID arrived by the puzzle (PoW) route: refused"})
                # G11 (review G10-04, ds G-04): REFUSED means it is not an ordinary row either: it is left
                # out of the returned rows (no route total, no cluster size, no Entrant lane credit) and
                # counted only in the separate own-refused bucket (admission_report(refused_own=)).
                continue
            event = RegistrationEvent(event.uid, event.hotkey, event.coldkey, event.route, event.block, event.day, own=True)
        out.append(event)
    return out


def admission_report(
    events: Sequence[RegistrationEvent],
    accepted_jobs: Mapping[str, int],
    week_of: str,
    today: str,
    refused_own: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Counts only. Nothing computed here feeds any score, pay, draw or limit.

    G11 (review G10-04): refused_own = the alert rows label_own_uids(refused=) wrote (own UIDs that
    arrived by PoW). They are never in the route totals; the report lists them under own_refused."""
    by_route = {route: 0 for route in ROUTES}
    by_day: dict[str, dict[str, int]] = {}
    clusters: dict[str, int] = {}
    idle_after_14 = {route: 0 for route in ROUTES}
    old_enough = {route: 0 for route in ROUTES}
    for event in events:
        by_route[event.route] += 1
        by_day.setdefault(event.day, {route: 0 for route in ROUTES})[event.route] += 1
        clusters[event.coldkey] = clusters.get(event.coldkey, 0) + 1
        if _days_between(event.day, today) >= 14:
            old_enough[event.route] += 1
            if accepted_jobs.get(event.hotkey, 0) == 0:
                idle_after_14[event.route] += 1
    sizes = sorted(clusters.values(), reverse=True)
    own = sorted((event.uid for event in events if event.own))
    report = {
        "schema": REPORT_SCHEMA,
        "week_of": week_of,
        "made_on": today,
        "registrations_by_route": by_route,
        "registrations_by_day": dict(sorted(by_day.items())),
        "largest_clusters": sizes[:10],
        "newcomers_14_days_or_older": old_enough,
        "of_which_no_accepted_job": idle_after_14,
        "rule": "counts only; no score, pay, draw or limit reads the route (AF9)",
    }
    if own:
        # G2 S8: present only when an own UID is listed, so older reports keep their form
        report["own_uids"] = [{"uid": uid, "label": OWN_UID_LABEL, "route": ROUTE_BURN} for uid in own]
    if refused_own:
        # G11: present only when non-empty, so older reports keep their form
        report["own_refused"] = sorted(({"uid": int(row["uid"]), "label": OWN_UID_LABEL, "route": ROUTE_POW}
                                        for row in refused_own), key=lambda row: row["uid"])
    return report
