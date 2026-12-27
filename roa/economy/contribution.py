"""Scoring by lanes (v3.1: document 09 sections 4.2, 5.2 and 8; CN-MI5..MI13, MI24, CN-TX2, CN-JG9).

What a member earns is CREDIT in US dollars for one day; the day's credit becomes shares
of the miner row M (M_usd = miner_row_usd_micro, the dollar value of the day's miner row):

    Lane A  Open Market   paid jobs: DC = kD x I x n x [q > 0] and SP = kS x I x n x q, with
                          I the Treasury fee (Rail E, escrow) or the whole spend (Rail G,
                          burn) and n what the anti-self-dealing count kept (selfdeal.py
                          R1-R6). (kD, kS) = (0.25, 0.45) on Rail E, (0.10, 0.70) on Rail G.
                          Budget: at most M x (1 - b - 1%) (CN-MI6).
    Lane B  Seeded Work   tasks posted only by the Seeding Desk: SP = r x q, with r the
                          task's value (the Desk's reference value times the drawn rank
                          share). Budget: b x M; b = 40% in months 1-3 from day S, then 5
                          points less a month down to 10% (CN-MI7, MI8). The Entrant lane
                          is entrant_lane_bp (10%) of the Lane B budget (CN-MI28).
    floor                 1 unit (of alive_floor_row_units) per active UID with a full
                          role bond, at most 1% of M in all (CN-MI9, canonical row 30).

    q = 0 below a panel median of 50, else min(1, (m - 50) / 40)                (CN-JG9)

Each lane is scaled down to its budget (s = min(1, budget / credit); never up). Then, per
Operator cluster (CN-MI2: summed over its UIDs): the Lane A cap (15% of the Lane A
budget, waived while fewer than 20 Operators are active), the Lane B cap (max(5%, 1.5/n)
of the Lane B budget, Entrant credit included), the Entrant cluster cap (USD 10 a day)
and, for clusters the caller names as in probation, USD 50 a day (CN-MI14). Then the
penalty factor of the member's standing. Every paid credit is split: te (10%) to the
Treasury UID, the rest to the member (CN-TX2). Whatever nobody earned, and whatever the
scale-down or a cap removed, is BURNED (CN-MI10).

A job is credited ONCE, on the day its 72-hour hold ends (settled day + hold_days), and is
paid over that day's 20 tempos (the same row every tempo, CN-MI13). The anti-self-dealing
count nets flows over the rolling 30 days of jobs the pipeline passes in (CN-MI19).

Not built here (listed in BUILD-NOTES): the award factor a (open award 1, direct 0.5 -
the market has no open-award draw yet, so a = 1), the price check (CN-MI23), the carry
ledger of rounding, and the Rail G payment path (no SettledJob carries Rail G yet; the
coefficients are in lane_a_credit).

Everything is exact (fractions of whole numbers): two people who run this on the same
records get the same shares to the last digit.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Iterable, Mapping, Sequence

from roa.common.canonical import is_sha256_hex
from roa.common.errors import RoaError
from roa.economy.market import CLASS_SEED
from roa.economy.members import Members
from roa.economy.params import BP, RAIL_BURN, RAIL_ESCROW, RAIL_FEE, RAILS, RULE_LEGACY, EconomyParams, price_7d_avg
from roa.economy.selfdeal import CountedJob

ZERO = Fraction(0)
ONE = Fraction(1)
Q_SPAN_BP = 4000  # CN-JG9: q rises from 0 at a median of 50 to 1 at a median of 90


class ScoreError(RoaError):
    """The scores could not be computed from what was given."""


def days_between(earlier: str, later: str) -> int:
    try:
        return (_dt.date.fromisoformat(later) - _dt.date.fromisoformat(earlier)).days
    except (TypeError, ValueError):
        raise ScoreError("a day is written YYYY-MM-DD") from None


def quality_factor(quality_bp: int, params: EconomyParams) -> Fraction:
    """CN-JG9: q = 0 if the panel median m < 50, else min(1, (m - 50) / 40). quality_bp = m x 100."""
    if quality_bp < params.quality_gate_bp:
        return ZERO
    return min(ONE, Fraction(quality_bp - params.quality_gate_bp, Q_SPAN_BP))


def lane_a_credit(i_usd_micro: Fraction | int, n: Fraction | int, q: Fraction, rail: str, params: EconomyParams) -> tuple[Fraction, Fraction]:
    """(DC credit, SP credit) of one Lane A job in USD micro (doc 09 8.1; a = 1, see the module note)."""
    if rail in (RAIL_ESCROW, RAIL_FEE):  # N09: Rail F credits as the escrow rail (I = the Treasury fee)
        kd, ks = params.credit_dc_escrow_bp, params.credit_sp_escrow_bp
    elif rail == RAIL_BURN:
        kd, ks = params.credit_dc_burn_bp, params.credit_sp_burn_bp
    else:
        raise ScoreError("rail is escrow, burn or fee")
    base = Fraction(i_usd_micro) * Fraction(n)
    dc = base * kd / BP if q > 0 else ZERO
    return dc, base * ks / BP * q


FEE_TRANSFER_SCHEMA = "roa.rail-f-fee/1"


RAIL_F_PRICE_TOLERANCE_BP = 200  # N09 (an owner ruling item 6): 2% tolerance on the 7-day average price


def read_fee_transfer(
    *,
    job_id: str,
    declared_value_usd_micro: int,
    memo_job_id: str | None,
    received_rao: int,
    tao_price_usd_micro: int | None = None,
    params: EconomyParams,
    tao_prices_7d: Sequence[int] | None = None,
    tao_spot_usd_micro: int | None = None,
) -> dict:
    """N09: the scorer's read of a Rail F fee transfer to the Treasury. The fee due is
    job_tax_bp (10%) of the declared value, paid in TAO with the job id. A transfer that
    names another job, or brings less than the fee due at the given price, credits nothing.
    I for lane_a_credit is the fee due (never more, however much was sent).
    FIX ROUND 2 (an owner ruling D-F2): and never more than the value RECEIVED. A transfer
    inside the 2% tolerance still passes, but it is credited on what reached the Treasury:
    I = min(fee due, value received). Credited on the fee due, 0.98 paid earned the credit of
    1.00 and one USD really given up brought back 0.844 / 0.98 = 0.861, above the 0.85 line.
    Owner answer #6826 item 6: tao_price_usd_micro is the 7-day average price (the same price
    as the bond, N11), and the transfer passes when it is within 2% under the fee due.
    GFIX X07: give tao_prices_7d (the 7 daily readings); the average is COMPUTED here with
    params.price_7d_avg and the readings are published in the record. A typed price alone is
    accepted only for older callers and is marked price_source "given".
    Preconditions for the chain reader (not checked here, [A]): the transfer goes to the
    Treasury address, is made after the job was posted, and is used for one job only."""
    problems = []
    def _whole(value: object, low: int) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= low
    if not _whole(declared_value_usd_micro, 1):
        problems.append("the declared value is a whole number above zero")
    price_source = "given"
    if tao_prices_7d is not None:
        try:
            average = price_7d_avg(tao_prices_7d)
        except ValueError as exc:
            average = None
            problems.append(str(exc))
        if average is not None and tao_price_usd_micro is not None and tao_price_usd_micro != average:
            problems.append("the given TAO price is not the 7-day average of the given readings")
        tao_price_usd_micro = average if average is not None else tao_price_usd_micro
        if average is not None:  # G9 (review G-11): the label says 7-day-average only when it was computed
            price_source = "7-day-average"
        else:
            price_source = "7-day-average-failed"
    if tao_spot_usd_micro is not None:
        # G13 owner ruling: the received TAO is valued at the LOWER of the spot price and the
        # 7-day average, so the payer must cover the fee at both prices and the Treasury is
        # never underpaid when the price falls.
        if not _whole(tao_spot_usd_micro, 1):
            problems.append("the spot TAO price is a whole number above zero")
        elif _whole(tao_price_usd_micro, 1):
            if tao_spot_usd_micro < tao_price_usd_micro:
                tao_price_usd_micro = tao_spot_usd_micro
                price_source = "spot-below-7-day-average"
            else:
                price_source = price_source + "-not-above-spot"
    if not (_whole(received_rao, 0) and _whole(tao_price_usd_micro, 1)):
        problems.append("the transfer and the TAO price are whole numbers (price above zero)")
    if memo_job_id != job_id:
        problems.append("the fee transfer does not carry this job's id")
    due = Fraction(declared_value_usd_micro * params.job_tax_bp, BP) if not problems else ZERO
    got = Fraction(received_rao * tao_price_usd_micro, 10**9) if not problems else ZERO
    if not problems and got * BP < due * (BP - RAIL_F_PRICE_TOLERANCE_BP):
        problems.append("the fee transfer is below the Treasury fee due")
    ok = not problems
    return {
        "schema": FEE_TRANSFER_SCHEMA,
        "job_id": job_id,
        "declared_value_usd_micro": declared_value_usd_micro,  # GFIX2: compared with the job's gross by the scorer
        "rail": RAIL_FEE,
        "ok": ok,
        "fee_due_usd_micro": str(due),
        "received_usd_micro": str(got),
        "i_usd_micro": str(min(due, got) if ok else ZERO),
        "problems": problems,
        "price_usd_micro": tao_price_usd_micro if _whole(tao_price_usd_micro, 1) else None,
        "price_source": price_source,
        **({"price_readings_7d": list(tao_prices_7d)} if tao_prices_7d is not None else {}),
    }


def fee_read_credit(job: Any, read: Any, params: EconomyParams) -> Fraction | None:
    """RAIL-F (#6917): I (USD micro) of a Rail F job from its fee read, or None when the read
    does not credit the job (no read, not ok, another job, another value, malformed, or I above
    the job's Treasury fee). One check for selfdeal.count_jobs (a job without a credited fee
    counts for nobody) and score_members (I = the fee, never an escrow value)."""
    if not (isinstance(read, Mapping) and read.get("ok") is True and read.get("job_id") == job.job_id):
        return None
    if read.get("schema") != FEE_TRANSFER_SCHEMA or read.get("declared_value_usd_micro") != job.gross_usd_micro:
        return None
    if read.get("problems"):
        return None
    try:
        i_usd = Fraction(str(read["i_usd_micro"]))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    if i_usd <= 0 or i_usd > Fraction(job.gross_usd_micro * params.job_tax_bp, BP):
        return None
    posted = getattr(job, "posted_utc", None)
    if params.rule_for_posted_day(posted[:10] if isinstance(posted, str) else None) == RULE_LEGACY:
        # FIX ROUND 3 (an owner ruling): a job posted under the old rule settles under it: I as its row
        # states it (the fee due), exactly as before the fix.
        return i_usd
    # FIX ROUND 2 (an owner ruling D-F2), FIX ROUND 3 (an owner ruling): never more than the value received,
    # whoever wrote the row. A row that does not state the value received credits nothing.
    try:
        received = Fraction(str(read["received_usd_micro"]))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    if received <= 0:
        return None
    return min(i_usd, received)


COUNCIL_CUT = "cut"  # a Council cut is written "cut:<sha256 of the published replacement evidence>"
COUNCIL_WAIT = "wait"
LANE_B_NOTICE_MONTHS = 3


def council_cut(evidence_sha256: str) -> str:
    """The text of a Council cut decision: it must name the published evidence hash (#6340 N01 C)."""
    if not is_sha256_hex(evidence_sha256):
        raise ScoreError("a Council cut names the SHA-256 of its published replacement evidence")
    return f"{COUNCIL_CUT}:{evidence_sha256}"


def _decision_kind(value: Any) -> str:
    if value == COUNCIL_WAIT:
        return COUNCIL_WAIT
    if isinstance(value, str) and value.startswith(COUNCIL_CUT + ":") and is_sha256_hex(value[len(COUNCIL_CUT) + 1 :]):
        return COUNCIL_CUT
    if value == COUNCIL_CUT:
        raise ScoreError("a Council cut without its published evidence hash is refused: write cut:<sha256> (#6340 N01 C)")
    raise ScoreError('a Council decision on Lane B is "wait" or "cut:<sha256 of the published evidence>"')


@dataclass(frozen=True)
class LaneBState:
    """Lane B share b of a day under CN-MI8 option C (owner decision #6340 N01)."""

    month: int
    b_bp: int
    cuts_taken: int
    cuts_due: int  # cuts the calendar allows by this month (the earliest dates)
    waiting_months: int  # months in a row a due cut has waited
    council_notice: bool  # three waiting months in a row: the Council may publish cut-or-wait
    last_cut_month: int | None = None  # fix pass 3 (CG3-5): the month of the latest cut taken


def lane_b_state(
    start_day: str | None,
    day: str,
    params: EconomyParams,
    lane_a_bp_by_month: Mapping[int, int] | None = None,
    council_decisions: Mapping[int, str] | None = None,
    cuts_taken_before: int | None = None,
    cut_month_before: int | None = None,
    replacement_evidence: Mapping[int, str] | None = None,
) -> LaneBState:
    """CN-MI8 option C: b starts at lane_b_start_bp and never goes up. From month
    lane_b_flat_months + 1 (months of 30 days counted from the start day; month 1 if it
    is not given) one cut of lane_b_step_bp falls due each month, down to lane_b_floor_bp.
    A due cut is taken only if last month's Lane A credit was at least lane_b_step_bp of
    the miner row for each cut taken so far plus this one (outside work replaced it);
    otherwise it waits (no catch-up: at most one cut a month).

    The Council (owner decision #6403, option A FINAL): it may decide only once
    LANE_B_NOTICE_MONTHS waiting months have passed in a row - an earlier decision (cut or
    wait) is refused. "wait" then resets the waiting clock. A Council cut is honoured ONLY
    if the replacement condition is met (last month's Lane A >= step x (cuts taken + 1))
    AND its record names the SHA-256 of the published evidence ("cut:<sha256>"); a Council
    cut without replacement is refused (ScoreError).

    lane_a_bp_by_month: month -> Lane A credit of that month in basis points of the miner
    row (from the published evidence; 0..10000). cuts_taken_before: the cuts the previous
    day's evidence recorded; b never rises, so fewer cuts than that are refused.

    Fix pass 3 (CG3-5, no catch-up): with cuts_taken_before given, a day takes at most ONE
    new cut over it, and none if the previous evidence already took this month's cut
    (cut_month_before == this month). Missed evidence days never let several cuts land at once.

    Fix pass 3 (CG3-6): replacement_evidence is month -> the SHA-256 of the PUBLISHED
    replacement evidence of that month. A Council cut in month m is honoured only when its
    hash equals replacement_evidence[m - 1]; a missing or different hash is refused.
    """
    month = 1 if start_day is None else max(0, days_between(start_day, day)) // 30 + 1
    history = dict(lane_a_bp_by_month or {})
    decisions = dict(council_decisions or {})
    for name, value in history.items():
        if isinstance(name, bool) or not isinstance(name, int) or isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ScoreError("Lane A history is month number -> basis points, both whole numbers")
        if value > BP:
            raise ScoreError("Lane A credit of a month is at most 10000 basis points of the miner row")
    kinds = {}
    for name, value in decisions.items():
        if isinstance(name, bool) or not isinstance(name, int):
            raise ScoreError("a Council decision is keyed by its month number")
        kinds[name] = _decision_kind(value)
    if cuts_taken_before is not None and (isinstance(cuts_taken_before, bool) or not isinstance(cuts_taken_before, int) or cuts_taken_before < 0):
        raise ScoreError("cuts_taken_before is a whole number, zero or more")
    if cut_month_before is not None:
        if isinstance(cut_month_before, bool) or not isinstance(cut_month_before, int) or not 1 <= cut_month_before <= month:
            raise ScoreError("cut_month_before is the month of the latest cut: a whole number from 1 to this month")
        if cuts_taken_before is None or cuts_taken_before < 1:
            raise ScoreError("cut_month_before comes with the cuts it records (cuts_taken_before >= 1)")
    replacements = dict(replacement_evidence or {})
    for name, value in replacements.items():
        if isinstance(name, bool) or not isinstance(name, int) or not is_sha256_hex(value):
            raise ScoreError("replacement evidence is month number -> SHA-256 of the published evidence")
    step = params.lane_b_step_bp
    max_cuts = 0 if step <= 0 else (params.lane_b_start_bp - params.lane_b_floor_bp) // step
    taken = waiting = 0
    last_cut: int | None = None
    for m in sorted(kinds):
        if m <= params.lane_b_flat_months:
            raise ScoreError(f"no Lane B cut is due in month {m}: the Council has nothing to decide")
        # Fix pass 5 (CG5-3): a decision for a month after this one is refused, never kept
        # dormant in the inputs to take effect later.
        if m > month:
            raise ScoreError(f"a Council decision for month {m} is after this month ({month}): refused")
    for m in range(params.lane_b_flat_months + 1, month + 1):
        decision = kinds.get(m)
        if taken >= max_cuts:
            # Fix pass 4 (CG4-8): every Council decision from this month to today is refused,
            # not only one in the month the floor is first seen (the loop stops here).
            late = sorted(k for k in kinds if m <= k <= month)
            if late:
                raise ScoreError(f"Lane B is at its floor in month {late[0]}: the Council has nothing to decide")
            waiting = 0
            break
        if decision is not None and waiting < LANE_B_NOTICE_MONTHS:
            raise ScoreError(
                f"the Council decides on Lane B only after {LANE_B_NOTICE_MONTHS} waiting months in a row "
                f"(month {m} follows {waiting})"
            )
        replaced = history.get(m - 1, 0) >= step * (taken + 1)
        if decision == COUNCIL_CUT and not replaced:
            raise ScoreError(
                f"a Council cut in month {m} is refused: outside work has not replaced it (Lane A of month {m - 1} "
                f"is below {step * (taken + 1)} bp) - owner decision #6403 option A"
            )
        if decision == COUNCIL_CUT:
            named = decisions[m][len(COUNCIL_CUT) + 1 :]
            published = replacements.get(m - 1)
            if published is None:
                raise ScoreError(f"a Council cut in month {m} is refused: no published replacement evidence of month {m - 1} is given")
            if named != published:
                raise ScoreError(
                    f"a Council cut in month {m} is refused: its hash is not the published replacement evidence hash of month {m - 1}"
                )
        if replaced:
            taken += 1
            last_cut = m
            waiting = 0
        elif decision == COUNCIL_WAIT:
            waiting = 0
        else:
            waiting += 1
    if cuts_taken_before is not None:
        if cuts_taken_before > max_cuts:
            raise ScoreError("cuts_taken_before is more than the floor allows")
        if taken < cuts_taken_before:
            raise ScoreError(
                f"the inputs give {taken} Lane B cuts but the previous evidence recorded {cuts_taken_before}: b never rises"
            )
        # CG3-5: no catch-up. At most one new cut a day over yesterday, none twice in a month.
        allowed = cuts_taken_before + (0 if cut_month_before == month else 1)
        if taken > allowed:
            taken = allowed
        if taken > cuts_taken_before:
            last_cut = month
        else:
            last_cut = cut_month_before
    cuts_due = min(max_cuts, max(0, month - params.lane_b_flat_months))
    return LaneBState(
        month=month,
        b_bp=max(params.lane_b_floor_bp, params.lane_b_start_bp - step * taken),
        cuts_taken=taken,
        cuts_due=cuts_due,
        waiting_months=waiting,
        council_notice=waiting >= LANE_B_NOTICE_MONTHS,
        last_cut_month=last_cut,
    )


def lane_b_share_bp(
    start_day: str | None,
    day: str,
    params: EconomyParams,
    lane_a_bp_by_month: Mapping[int, int] | None = None,
    council_decisions: Mapping[int, str] | None = None,
    cuts_taken_before: int | None = None,
    cut_month_before: int | None = None,
    replacement_evidence: Mapping[int, str] | None = None,
) -> int:
    """b of the day (CN-MI8 option C, #6340 N01): see lane_b_state. Without Lane A history b stays at its start."""
    return lane_b_state(
        start_day, day, params, lane_a_bp_by_month, council_decisions, cuts_taken_before, cut_month_before, replacement_evidence
    ).b_bp


@dataclass
class MemberScore:
    """One member's credit for the day, in USD micro (exact fractions)."""

    hotkey: str
    uid: int
    work_trusted: Fraction = ZERO  # Lane B: SP credit on seeded tasks (graduated members)
    work_open: Fraction = ZERO  # Lane A: SP credit on paid jobs
    contribution_trusted: Fraction = ZERO  # always 0 in v3.1: no uncapped class (vetted demand is Lane A)
    contribution_open: Fraction = ZERO  # Lane A: DC credit on paid jobs
    tax_credit_supply: Fraction = ZERO  # the Treasury fee behind the SP credit (I x n), for the record
    tax_credit_demand: Fraction = ZERO  # the Treasury fee behind the DC credit
    jobs_supplied: int = 0
    jobs_created: int = 0
    work_entrant: Fraction = ZERO  # the Entrant lane: SP credit on Entrant tasks (CN-MI28)

    @property
    def work(self) -> Fraction:
        return self.work_trusted + self.work_open + self.work_entrant

    @property
    def contribution(self) -> Fraction:
        return self.contribution_trusted + self.contribution_open


def score_members(
    counted: Sequence[CountedJob],
    members: Members,
    params: EconomyParams,
    day: str,
    *,
    entrants: Iterable[str] | None = None,
    rails: Mapping[str, str] | None = None,
    fee_reads: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, MemberScore]:
    """The credit of every member on one day: the jobs whose 72-hour hold ends today.

    rails (N09, GFIX X12): job id -> rail. A job not listed settles on the escrow rail (the
    market's only rail today). A Rail F job is credited with I = the fee read from its transfer
    (fee_reads[job_id], read_fee_transfer, ok); without an ok read it credits nothing."""
    scores = {member.hotkey: MemberScore(hotkey=member.hotkey, uid=member.uid) for member in members}
    entrant = set(entrants or ())
    rails = dict(rails or {})
    fee_reads = dict(fee_reads or {})
    for job_id, rail in rails.items():
        if rail not in RAILS:
            raise ScoreError("rail is escrow, burn or fee")
        if rail == RAIL_BURN:
            # GFIX2 review GF-05: Rail G is not built (C13): no burn proof exists, so no credit path
            raise ScoreError("Rail G (burn) is not built: a job cannot be scored on the burn rail")
    for item in counted:
        job = item.job
        if days_between(job.settled_day, day) != params.hold_days:
            continue  # credited once, on the day its hold ends
        q = quality_factor(job.quality_bp, params)
        supplier = scores.get(job.supplier)
        if job.demand_class == CLASS_SEED:  # Lane B: Seeding Desk tasks; SP credit only
            if supplier is not None and item.supply_usd_micro > 0 and q > 0:
                credit = Fraction(item.supply_usd_micro) * q
                if job.supplier in entrant:
                    if job.gross_usd_micro <= params.entrant_task_max_usd_micro:  # an Entrant task: at most USD 5
                        supplier.work_entrant += credit
                else:
                    supplier.work_trusted += credit
                supplier.jobs_supplied += 1
            continue
        if job.gross_usd_micro <= 0:
            continue
        rail = rails.get(job.job_id, RAIL_ESCROW)  # the market settles on the escrow rail; Rail G is not built (C13)
        i_usd: Fraction | int = job.tax_usd_micro
        if rail == RAIL_FEE:
            # N09 / GFIX2 / G9 / RAIL-F: the scorer's own fee read for THIS job and value; I is the
            # fee read (never an escrow value) and never exceeds the job's Treasury fee
            credited = fee_read_credit(job, fee_reads.get(job.job_id), params)
            if credited is None:
                continue  # no valid fee transfer, no credit
            i_usd = credited
        if supplier is not None and item.supply_usd_micro > 0 and job.supplier not in entrant:  # no Lane A for Entrants
            n = Fraction(item.supply_usd_micro, job.gross_usd_micro)
            _, sp = lane_a_credit(i_usd, n, q, rail, params)
            supplier.work_open += sp
            supplier.tax_credit_supply += Fraction(i_usd) * n  # GFIX2: the same I as the credit (= job tax on escrow)
            supplier.jobs_supplied += 1
        creator = scores.get(job.credit_to) if job.credit_to is not None else None
        if creator is not None and item.demand_usd_micro > 0 and job.credit_to not in entrant:  # no DC role for Entrants
            n = Fraction(item.demand_usd_micro, job.gross_usd_micro)
            dc, _ = lane_a_credit(i_usd, n, q, rail, params)
            if dc > 0:
                creator.contribution_open += dc
                creator.tax_credit_demand += Fraction(i_usd) * n  # GFIX2: the same I as the credit
                creator.jobs_created += 1
    return scores


@dataclass(frozen=True)
class MemberShare:
    hotkey: str
    uid: int
    floor: Fraction
    supply: Fraction  # SP credit paid to the member (after te), share of the row
    demand: Fraction  # DC credit paid to the member (after te), share of the row
    cut_open_ceiling: Fraction  # removed by the scale-down of a lane to its budget
    cut_penalty: Fraction  # removed by the penalty factor
    cut_member_cap: Fraction  # removed by the Operator, Entrant and probation caps
    spread: Fraction  # always 0 in v3.1 (unplaced emission is burned)
    share: Fraction  # the member's final share of the miner row

    def to_dict(self) -> dict[str, Any]:
        def text(value: Fraction) -> str:
            return f"{value.numerator}/{value.denominator}"

        return {
            "hotkey": self.hotkey,
            "uid": self.uid,
            "floor": text(self.floor),
            "supply": text(self.supply),
            "demand": text(self.demand),
            "cut_open_ceiling": text(self.cut_open_ceiling),
            "cut_penalty": text(self.cut_penalty),
            "cut_member_cap": text(self.cut_member_cap),
            "spread": text(self.spread),
            "share": text(self.share),
        }


@dataclass(frozen=True)
class RowShares:
    """How the miner row is shared on one day. Member shares + treasury + stranded + burned = 1."""

    members: dict[str, MemberShare]
    treasury_tax: Fraction  # the Treasury allocation: te of every paid credit (CN-TX2)
    treasury_unplaced: Fraction  # always 0 in v3.1: what nobody earned is burned
    stranded: Fraction  # always 0 in v3.1
    notes: tuple[str, ...] = field(default_factory=tuple)
    # CN-MI10: unearned miner emission, and what the scale-down or the caps removed, is BURNED
    # (burn slot first, then the burn UID), never kept; reconciled weekly against MinerBurned.
    burned: Fraction = Fraction(0)
    # Fix pass 4 (CG4-7): the Lane A credit paid today as a share of the miner row (open
    # supply + demand after scale-down, caps and penalties, Treasury tax included). Written
    # into every evidence file as outputs.lane_a_bp; a month's Lane A history is recomputed
    # from these daily values (pipeline.check_chain_of_days).
    lane_a: Fraction = Fraction(0)
    # an owner ruling HOLD: shares of members whose P2+ Review waits, held in reserve on the Treasury UID
    # (not paid to the member, not burned) until the Review is decided (policing.held_payout).
    treasury_held: Fraction = Fraction(0)
    # G9 (review G-09, review G-14): True when Lane A was scaled down to its budget today (s < 1).
    # Written into the evidence as outputs.lane_a_scaled; the weekly N02 lead is COMPUTED from it
    # (weekly.lane_a_over_budget_from), never typed.
    lane_a_scaled: bool = False

    @property
    def treasury(self) -> Fraction:
        return self.treasury_tax + self.treasury_unplaced + self.treasury_held

    def total(self) -> Fraction:
        return sum((item.share for item in self.members.values()), ZERO) + self.treasury + self.stranded + self.burned


def _cap_groups(amounts: dict[str, Fraction], group_of: Mapping[str, str], cap: Fraction) -> dict[str, Fraction]:
    """Scale each group's members down so that the group's total is at most cap. Returns the cut per member."""
    totals: dict[str, Fraction] = {}
    for hotkey, amount in amounts.items():
        totals[group_of[hotkey]] = totals.get(group_of[hotkey], ZERO) + amount
    cuts: dict[str, Fraction] = {}
    for hotkey, amount in amounts.items():
        total = totals[group_of[hotkey]]
        if total > cap and amount > 0:
            keep = amount * cap / total
            cuts[hotkey] = amount - keep
            amounts[hotkey] = keep
    return cuts


def row_shares(
    scores: Mapping[str, MemberScore],
    standing: Mapping[str, int],
    params: EconomyParams,
    has_treasury_uid: bool,
    miner_row_usd_micro: int | None = None,
    floor_eligible: Iterable[str] | None = None,
    *,
    lane_b_bp: int | None = None,
    clusters: Mapping[str, str] | None = None,
    probation: Iterable[str] = (),
    floor_cap_share: Mapping[str, Fraction] | None = None,
) -> RowShares:
    """Share the miner row of one day by lanes (see the module note).
    SD1 (F1b): floor_cap_share (admission.floor_fee_caps) caps a UID's alive floor; a UID absent
    from it keeps the normal floor; what the cap holds back is burned like any unearned row."""
    notes: list[str] = []
    te = Fraction(params.emission_tax_bp, BP)
    b = Fraction(params.lane_b_start_bp if lane_b_bp is None else lane_b_bp, BP)
    floor_cap = Fraction(params.alive_floor_max_bp, BP)
    a_budget = ONE - b - floor_cap
    if a_budget < 0:
        raise ScoreError("Lane B and the floor leave no room for Lane A")
    group_of = {hotkey: (clusters or {}).get(hotkey, f"addr:{hotkey}") for hotkey in scores}
    credit_usd = sum((s.work + s.contribution for s in scores.values()), ZERO)
    if credit_usd > 0 and (miner_row_usd_micro is None or miner_row_usd_micro <= 0):
        raise ScoreError("credit needs the dollar value of the miner row (miner_row_usd_micro); refusing to guess")
    row_usd = Fraction(miner_row_usd_micro) if miner_row_usd_micro else ONE

    def usd_to_row(value: Fraction) -> Fraction:
        return value / row_usd

    sp_a = {h: usd_to_row(s.work_open) for h, s in scores.items()}
    dc_a = {h: usd_to_row(s.contribution_open + s.contribution_trusted) for h, s in scores.items()}
    gen_b = {h: usd_to_row(s.work_trusted) for h, s in scores.items()}
    ent = {h: usd_to_row(s.work_entrant) for h, s in scores.items()}
    cut_scale = {h: ZERO for h in scores}
    cut_cap = {h: ZERO for h in scores}

    # Entrant cluster cap first (USD 10 a day for all Entrants of one Operator cluster), in row terms
    if any(v > 0 for v in ent.values()):
        for h, cut in _cap_groups(ent, group_of, usd_to_row(Fraction(params.entrant_cluster_day_max_usd_micro))).items():
            cut_cap[h] += cut

    # Scale each lane down to its budget (never up)
    def scale(parts: list[dict[str, Fraction]], budget: Fraction) -> bool:
        total = sum((v for part in parts for v in part.values()), ZERO)
        if total > budget:
            factor = budget / total
            for part in parts:
                for h, v in part.items():
                    if v > 0:
                        cut_scale[h] += v - v * factor
                        part[h] = v * factor
            return True
        return False

    entrant_budget = b * params.entrant_lane_bp / BP
    scale([ent], entrant_budget)
    entrant_used = sum(ent.values(), ZERO)
    scale([gen_b], b - entrant_used)
    lane_a_scaled = scale([sp_a, dc_a], a_budget)

    # Operator caps per cluster
    active = {group_of[h] for h in scores if sp_a[h] + dc_a[h] + gen_b[h] + ent[h] > 0}
    if len(active) >= params.lane_a_cap_min_operators:
        a_parts = {h: sp_a[h] + dc_a[h] for h in scores}
        before = dict(a_parts)
        for h, cut in _cap_groups(a_parts, group_of, a_budget * params.lane_a_operator_cap_bp / BP).items():
            cut_cap[h] += cut
            keep = a_parts[h] / before[h]
            sp_a[h], dc_a[h] = sp_a[h] * keep, dc_a[h] * keep
    elif any(v > 0 for v in list(sp_a.values()) + list(dc_a.values())):
        notes.append(f"Lane A Operator cap waived: {len(active)} active Operators (fewer than {params.lane_a_cap_min_operators}; CN-MI11)")
    b_groups = {group_of[h] for h in scores if gen_b[h] + ent[h] > 0}
    if b_groups:
        share_bp = max(Fraction(params.lane_b_operator_cap_bp), Fraction(params.lane_b_operator_cap_n_bp, len(b_groups)))
        b_parts = {h: gen_b[h] + ent[h] for h in scores}
        before = dict(b_parts)
        for h, cut in _cap_groups(b_parts, group_of, b * share_bp / BP).items():
            cut_cap[h] += cut
            keep = b_parts[h] / before[h]
            gen_b[h], ent[h] = gen_b[h] * keep, ent[h] * keep
    probation_set = set(probation)
    if probation_set:
        p_parts = {h: (sp_a[h] + dc_a[h] + gen_b[h] + ent[h]) if group_of[h] in probation_set else ZERO for h in scores}
        before = dict(p_parts)
        for h, cut in _cap_groups(p_parts, group_of, usd_to_row(Fraction(params.probation_day_max_usd_micro))).items():
            cut_cap[h] += cut
            keep = p_parts[h] / before[h]
            sp_a[h], dc_a[h], gen_b[h], ent[h] = sp_a[h] * keep, dc_a[h] * keep, gen_b[h] * keep, ent[h] * keep

    # The alive floor
    if floor_eligible is None:
        eligible = [h for h in scores if standing.get(h, BP) > 0]
    else:
        wanted = set(floor_eligible)
        eligible = [h for h in scores if h in wanted and standing.get(h, BP) > 0]
        if not eligible:
            notes.append("AF2: no member holds a full role bond and an accepted job lately; no alive floor today")
    floor_each = ZERO
    if eligible:
        floor_each = min(Fraction(1, params.alive_floor_row_units), floor_cap / len(eligible))

    members: dict[str, MemberShare] = {}
    paid_total = ZERO
    lane_a_paid = ZERO
    for h, score in scores.items():
        factor = Fraction(standing.get(h, BP), BP)
        lane_a_paid += (sp_a[h] + dc_a[h]) * factor
        sp = (sp_a[h] + gen_b[h] + ent[h]) * factor
        dc = dc_a[h] * factor
        cut_pen = (sp_a[h] + gen_b[h] + ent[h] + dc_a[h]) - (sp + dc)
        paid_total += sp + dc
        floor = floor_each if h in eligible else ZERO
        if floor_cap_share is not None and h in floor_cap_share and floor > floor_cap_share[h]:
            floor = max(ZERO, Fraction(floor_cap_share[h]))  # SD1 (F1b): floor <= floor_fee_multiple x own fee / day
        members[h] = MemberShare(
            hotkey=h,
            uid=score.uid,
            floor=floor,
            supply=sp * (ONE - te),
            demand=dc * (ONE - te),
            cut_open_ceiling=cut_scale[h],
            cut_penalty=cut_pen,
            cut_member_cap=cut_cap[h],
            spread=ZERO,
            share=floor + (sp + dc) * (ONE - te),
        )
    treasury = paid_total * te
    if not has_treasury_uid and treasury > 0:
        notes.append("no Treasury UID: the Treasury allocation (te) of today's credit is burned")
        treasury = ZERO
    if floor_cap_share and any(h in eligible and floor_each > floor_cap_share[h] for h in floor_cap_share):
        notes.append("SD1: alive floor capped by the Treasury fees the UID paid (extended Invariant 0.85, doc 09 10.5)")
    if paid_total == 0:
        notes.append("no credit today: the rest of the row is burned (CN-MI10)")
    burned = ONE - sum((m.share for m in members.values()), ZERO) - treasury
    return RowShares(members=members, treasury_tax=treasury, treasury_unplaced=ZERO, stranded=ZERO, notes=tuple(notes), burned=burned,
                     lane_a=lane_a_paid, lane_a_scaled=lane_a_scaled)