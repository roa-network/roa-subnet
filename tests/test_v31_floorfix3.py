"""FLOORFIX fix round 3 (owner item an owner ruling), after the four re-reviews of round 2.

What these tests pin, on exact Fractions and without any key or chain:
a. the Welfare cap in force is ENFORCED where a proposal is built and counted;
b. the drift guard: a floor multiple above floor_room is refused under both low-te rules;
c. an earned day of the old rule counts at the full 40% in the month's cap;
d. grandfathering: a job posted before the cut-over day keeps the old rule's terms;
e. the independence record of a vetted job has one form, and its credit_to stays fee-capped;
f. a Rail F fee row must state the value received.
The same rules through pipeline.run_epoch and the validator command (throwaway keys, the real
SDK) are in tests/test_v31_floorfix2_pipeline.py.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import replace
from fractions import Fraction as F

import pytest

from roa.common.errors import ConfigError
from roa.economy import admission as AD
from roa.economy import contribution as C
from roa.economy import independence as IND
from roa.economy import invariant as I
from roa.economy import welfare as WF
from roa.economy import welfare_vote as WV
from roa.economy.market import CLASS_OPEN, CLASS_SEED, CLASS_VETTED, SettledJob
from roa.economy.params import (
    BP,
    LOW_TE_LEGACY,
    LOW_TE_REFUSE,
    LOW_TE_SCALE_WELFARE,
    MICRO,
    RAIL_ESCROW,
    RAIL_FEE,
    RULE_FLOORFIX,
    RULE_LEGACY,
    launch_params,
)

LIMIT = F(85, 100)
WF3, WF8 = F(30, 100), F(40, 100)
H = "ab" * 32
DAY0 = _dt.date(2026, 11, 1)
ROW_USD = 5_000 * MICRO
TAO_USD = 400 * MICRO
OPENS, CLOSES = "2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"
P = launch_params()
LOW = replace(P, emission_tax_bp=500)  # the lowest lawful Treasury allocation: cap in force 37/107


def _legacy(params=None):
    return replace(params or P, invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)


def _day(offset: int) -> str:
    return (DAY0 + _dt.timedelta(days=offset)).isoformat()


def _job(job_id: str, buyer: str, supplier: str, usd: int, *, offset: int = 0, demand_class: str = CLASS_OPEN,
         credit_to: str | None = "same-as-buyer", rail: str = RAIL_ESCROW, posted_offset: int | None = None) -> SettledJob:
    gross = usd * MICRO
    posted = None
    if rail == RAIL_FEE:
        posted = _day(offset if posted_offset is None else posted_offset) + "T08:00:00Z"
    return SettledJob(
        job_id=job_id, poster=buyer, credit_to=buyer if credit_to == "same-as-buyer" else credit_to, supplier=supplier,
        demand_class=demand_class, origin="internal", kind="code.review/1", check="buyer", asset="TAO",
        gross_units=gross * 10**9 // TAO_USD, gross_usd_micro=gross, tax_usd_micro=gross * 1000 // BP,
        quality_bp=10_000, settled_utc=_day(offset) + "T12:00:00Z", settlement_sha256=H, rail=rail, posted_utc=posted,
    )  # fmt: skip


def _earned(day: str, params) -> dict:
    """An earned day's evidence file. FIX ROUND 5 (F1): a Welfare vote rebuilds every day file from its
    own inputs, so this is a file the pipeline computed (tests/_month_util.py: a day with no member and
    no job), no longer the three keys the Welfare rules read."""
    from _month_util import earned_day

    item = earned_day(day, params)
    assert ("invariant" in item["outputs"]) == (params.invariant_rule == RULE_FLOORFIX)
    if params.invariant_rule == RULE_FLOORFIX:
        assert item["outputs"]["invariant"] == I.day_statement(params)  # the figure the short form carried
    return item


FULL_40 = [WF.SpendLine(60, WF.CAT_SHARED), WF.SpendLine(30, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]  # 40% linked
INSIDE_34 = [WF.SpendLine(66, WF.CAT_SHARED), WF.SpendLine(24, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]  # 34% linked


def _whole(evidence):
    """FIX ROUND 4 (R4): a funded month is 30 days, every one of them evidenced. Pads a short list with
    neutral earned days (launch parameters: the full 40% cap) from the first day named, so each value
    check below tests the days it names. Padding never lowers the lowest cap of the month."""
    start = min(item["day"] for item in evidence)
    have = {item["day"] for item in evidence}
    first = _dt.date.fromisoformat(start)
    pad = [_earned(d, P) for d in ((first + _dt.timedelta(days=i)).isoformat() for i in range(WF.MONTH_DAYS)) if d not in have]
    return start, list(evidence) + pad


def _cap(params, evidence):
    start, whole = _whole(evidence)
    return WV.linked_cap(params, whole, funded_month_start=start)


def _proposal(lines, evidence, params=P):
    start, whole = _whole(evidence)
    return WV.build_proposal("wf-2026-12", lines, 100, OPENS, CLOSES, "opener", month_evidence=whole,
                             funded_month_start=start, params=params)


# ---------------------------------------------------------------- a. the Welfare cap in force is enforced


def test_a_full_40_percent_proposal_is_refused_at_te_5_percent() -> None:
    """te 5%: credit 0.665, W 0.535, cap in force (0.85 - 0.665) / 0.535 = 37/107 = 34.58%. A
    proposal at the full WF8 40% would bring the total to 0.665 + 0.535 x 0.40 = 0.879."""
    month = [_earned("2026-12-01", LOW), _earned("2026-12-02", LOW)]
    assert _cap(LOW, month) == F(37, 107)
    assert I.max_credit_after_allocation(LOW, 500) + I.welfare_return_per_fee(LOW, 500) * WF8 == F(879, 1000) > LIMIT
    assert WF.check_month(FULL_40, 100) == []  # WF1-WF8 alone would let it through
    with pytest.raises(WV.VoteError, match="Art 2.5.*37/107"):
        _proposal(FULL_40, month, LOW)
    proposal = _proposal(INSIDE_34, month, LOW)  # 34/100 <= 37/107
    assert proposal["linked_max"] == "37/107"
    assert I.max_credit_after_allocation(LOW, 500) + I.welfare_return_per_fee(LOW, 500) * F(34, 100) <= LIMIT


def test_at_the_launch_te_the_full_wf8_share_still_passes() -> None:
    month = [_earned("2026-12-01", P)]
    assert _cap(P, month) == WF8
    assert _proposal(FULL_40, month)["linked_max"] == "2/5"


def test_the_cap_is_the_lower_of_the_parameters_and_the_months_days() -> None:
    low_day_in_the_month = [_earned("2026-12-01", P), _earned("2026-12-02", LOW)]
    assert _cap(P, low_day_in_the_month) == F(37, 107)  # today's te is 10%, one day of the month ran at 5%
    with pytest.raises(WV.VoteError, match="Art 2.5"):
        _proposal(FULL_40, low_day_in_the_month)
    assert _cap(LOW, [_earned("2026-12-01", P)]) == F(37, 107)  # the month ran at 10%, today's te is 5%
    with pytest.raises(WV.VoteError, match="Art 2.5"):
        _proposal(FULL_40, [_earned("2026-12-01", P)], LOW)


def test_a_proposal_cannot_be_built_without_the_months_evidence() -> None:
    with pytest.raises(TypeError):
        WV.build_proposal("wf-x", INSIDE_34, 100, OPENS, CLOSES, "opener")  # the evidence is not optional
    for missing in ([], [{"day": "2026-12-01", "outputs": {"mode": "pre-validation-burn-all"}}],
                    [{"day": "2026-12-01", "params": P.to_dict(), "outputs": {"mode": "earned"}}],
                    [{"day": "2026-12-01", "inputs": {"burn_all": True}, "outputs": {"mode": "pre-validation-burn-all"}}],
                    [{"day": "2026-12-01", "params": P.to_dict(), "inputs": {"burn_all": False}, "outputs": {"mode": "earned"}}]):  # fmt: skip
        with pytest.raises(WF.WelfareError):  # no earned day, or a new-rule day that publishes no cap: never "40%"
            WV.build_proposal("wf-x", INSIDE_34, 100, OPENS, CLOSES, "opener", month_evidence=missing,
                              funded_month_start="2026-12-01", params=P)
    with pytest.raises(ConfigError, match="extended Invariant"):
        _proposal(INSIDE_34, [_earned("2026-12-01", P)], replace(LOW, low_te_rule=LOW_TE_REFUSE))


def test_the_count_checks_the_cap_again() -> None:
    month_low = [_earned("2026-12-01", LOW)]
    month_launch = [_earned("2026-12-01", P)]

    def count(proposal, month, params):
        start, whole = _whole(month)
        assert proposal.get("funded_month_start", start) == start
        return WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=whole, params=params)

    with pytest.raises(TypeError):
        WV.count(_proposal(FULL_40, month_launch), [], None, {}, False, graduations={})  # the evidence is not optional
    good = _proposal(INSIDE_34, month_low, LOW)
    record = count(good, month_low, LOW)
    assert record["proposal_sha256"] == WV.proposal_sha256(good) and record["result"] == "failed"  # no ballot was cast
    # built when the cap was 40%, counted when it is 37/107 (te lowered, or a te-5% day in the month)
    stale = _proposal(FULL_40, month_launch)
    with pytest.raises(WV.VoteError, match="does not state the Welfare cap in force .37/107"):
        count(stale, month_low, LOW)
    with pytest.raises(WV.VoteError, match="does not state the Welfare cap in force .37/107"):
        count(stale, month_launch + [_earned("2026-12-02", LOW)], P)
    # a proposal whose lines were changed after it was built: the stated cap is right, the lines are not
    edited = dict(good, lines=stale["lines"])
    with pytest.raises(WV.VoteError, match="Art 2.5"):
        count(edited, month_low, LOW)
    with pytest.raises(WV.VoteError, match="does not state the Welfare cap"):
        count({k: v for k, v in good.items() if k != "linked_max"}, month_low, LOW)  # a proposal built by other code
    with pytest.raises(WV.VoteError, match="cannot be read"):
        count(dict(good, lines=[{"usd": 1}]), month_low, LOW)


# ---------------------------------------------------------------- b. the drift guard


@pytest.mark.parametrize("low_te_rule", [LOW_TE_SCALE_WELFARE, LOW_TE_REFUSE])
@pytest.mark.parametrize("te_bp", [1000, 1500])
def test_a_floor_multiple_above_the_room_is_refused_under_both_low_te_rules(low_te_rule, te_bp) -> None:
    """te 10%: 0.63 + 0.214 = 0.844. A multiple of 0.000001 keeps the total far below 0.85, and is
    refused all the same: the room of the rule is 0 (computed at te 5%, 0.665 + 0.214 = 0.879)."""
    p = replace(P, emission_tax_bp=te_bp, low_te_rule=low_te_rule)
    assert I.floor_room(p) == 0
    assert I.combined_problems(p, floor=F(0)) == []
    (problem,) = I.combined_problems(p, floor=F(1, 10**6))
    assert "in use, 1/1000000" in problem and "fee-bought floor, 0:" in problem and "drifted" in problem
    assert I.combined_return(p, F(1, 10**6), te_bp=te_bp) < LIMIT  # the total is not what refuses it
    with pytest.raises(ConfigError, match="drifted from the budget"):
        I.require_combined_invariant(p, floor=F(1, 10**6))


def test_a_drifted_pipeline_rule_stops_every_earned_day(monkeypatch) -> None:
    """The gate reads the multiple the pipeline uses. The old formula gives 0.22 at te 10%: the
    total is exactly 0.85 (round 2 let it start, with a Welfare cap in force of 0)."""
    assert I.epoch_gate(P, "2026-12-01", burn_all=False) == RULE_FLOORFIX
    start, whole = _whole([_earned("2026-12-01", LOW)])  # FIX ROUND 5: real files, computed before the drift
    monkeypatch.setattr(AD, "floor_fee_multiple", AD.legacy_floor_fee_multiple)
    assert AD.floor_fee_multiple(P) == F(22, 100)
    assert I.max_credit_after_allocation(P, 1000) + F(22, 100) == LIMIT
    with pytest.raises(ConfigError, match="in use, 11/50.*drifted from the budget"):
        I.epoch_gate(P, "2026-12-01", burn_all=False)
    assert not I.invariant_holds(P)
    assert I.epoch_gate(P, "2026-12-01", burn_all=True) == RULE_FLOORFIX  # a burn-all day pays no member
    with pytest.raises(ConfigError, match="drifted"):
        WV.linked_cap(P, whole, funded_month_start=start)  # and no Welfare proposal is built or counted


def test_the_guard_passes_the_multiple_of_the_rule_itself(monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)  # the WF3 variant: a multiple above 0
    for te_bp in (500, 1000, 1500):
        p = replace(P, emission_tax_bp=te_bp)
        assert AD.floor_fee_multiple(p) == I.floor_room(p) == F(49, 2000)
        assert I.combined_problems(p) == []
        (problem,) = I.combined_problems(p, floor=F(49, 2000) + F(1, 10**6))
        assert "drifted" in problem


# ---------------------------------------------------------------- c. the month of the cut-over


def test_an_earned_day_of_the_old_rule_counts_at_the_full_cap() -> None:
    old_day = _earned("2026-11-13", _legacy())
    assert "invariant_rule" not in old_day["params"] and "invariant" not in old_day["outputs"]
    assert WF.month_linked_max([old_day]) == WF8
    assert WF.month_linked_max([old_day, _earned("2026-11-14", P)]) == WF8
    assert WF.month_linked_max([old_day, _earned("2026-11-14", P), _earned("2026-11-15", LOW)]) == F(37, 107)
    # the cut-over month stays spendable, at the cap the new days publish
    month = [old_day, _earned("2026-11-14", P)]
    # FIX ROUND 4 (R2): the network's parameters name the cut-over day; the old day is checked against it
    cut = replace(P, invariant_rule_from_day="2026-11-14")
    assert _proposal(FULL_40, month, cut)["linked_max"] == "2/5"
    # a day of the NEW rule must publish its figure; and one day has one file
    silent = {"day": "2026-11-14", "params": P.to_dict(), "inputs": {"burn_all": False}, "outputs": {"mode": "earned"}}  # G3: with its inputs
    with pytest.raises(WF.WelfareError, match="does not publish the Welfare cap in force"):
        WF.month_linked_max([old_day, silent])
    with pytest.raises(WF.WelfareError, match="two evidence files"):
        WF.month_linked_max([old_day, dict(old_day)])


# ---------------------------------------------------------------- d. grandfathering


CUT = _day(3)  # 2026-11-04
DATED = replace(P, invariant_rule_from_day=CUT)


def test_the_rule_of_a_job_is_the_rule_of_its_posting_day() -> None:
    assert DATED.rule_for_posted_day(_day(2)) == RULE_LEGACY
    assert DATED.rule_for_posted_day(CUT) == DATED.rule_for_posted_day(_day(9)) == RULE_FLOORFIX
    assert DATED.rule_for_posted_day(None) == RULE_FLOORFIX  # unknown posting day: the rule of the file
    assert P.rule_for_posted_day(_day(2)) == RULE_FLOORFIX  # no cut-over day: no day was ever published under the old rule
    assert _legacy().rule_for_posted_day(_day(9)) == RULE_LEGACY
    with pytest.raises(ConfigError):
        DATED.rule_for_posted_day("04/11/2026")
    before = _job("a", "buyer-a", "sp-a", 800, offset=1)  # settled before the cut-over: posted before it
    after = _job("b", "buyer-b", "sp-b", 800, offset=4)
    assert AD.job_rule(before, DATED) == RULE_LEGACY and AD.job_rule(after, DATED) == RULE_FLOORFIX
    assert AD.job_rule(after, DATED, {"b": _day(2)}) == RULE_LEGACY  # posted before, settled after: its posting day is given
    assert AD.job_rule(after, DATED, {"other": _day(2)}) == RULE_FLOORFIX
    fee_job = _job("f", "buyer-f", "sp-f", 800, offset=4, rail=RAIL_FEE, posted_offset=2)  # carries its posting time
    assert AD.job_rule(fee_job, DATED) == RULE_LEGACY
    assert AD.job_rule(_job("g", "buyer-g", "sp-g", 800, offset=4, rail=RAIL_FEE), DATED) == RULE_FLOORFIX


def test_a_fee_paid_before_the_cut_over_still_buys_the_floor_it_was_posted_under() -> None:
    """Cut-over 2026-11-04. Job a settled 11-02 (old rule), job b 11-05 (new rule). On every new-rule
    day that still has job a in its 7-day window, a's fee buys what the old rule gave: 0.22 x the
    half fee / 7 days. Job b's fee buys 0. Over its whole window a's fee buys 0.22 x fee, once."""
    old, new = _job("a", "buyer-a", "sp-a", 800, offset=1), _job("b", "buyer-b", "sp-b", 800, offset=4)
    jobs = [old, new]
    half = F(old.tax_usd_micro, 2)
    assert AD.legacy_floor_fee_multiple(DATED) == F(22, 100) and AD.floor_fee_multiple(DATED) == 0
    for offset in range(4, 8):  # 11-05 .. 11-08: both in the window
        caps = AD.floor_fee_caps(jobs, _day(offset), DATED, ROW_USD)
        assert caps == {"buyer-a": F(22, 100) * half / 7 / ROW_USD, "sp-a": F(22, 100) * half / 7 / ROW_USD, "buyer-b": 0, "sp-b": 0}
        legacy = AD.floor_fee_caps([old], _day(offset), _legacy(DATED), ROW_USD)
        assert {h: caps[h] for h in legacy} == legacy  # exactly what the old rule computes for that job
    assert AD.floor_fee_caps(jobs, _day(8), DATED, ROW_USD) == {"buyer-b": 0, "sp-b": 0}  # 11-09: a has left the window
    bought = sum((sum(AD.floor_fee_caps([old], _day(offset), _legacy(DATED) if _day(offset) < CUT else DATED, ROW_USD).values(), F(0))
                  for offset in range(1, 9)), F(0)) * ROW_USD  # fmt: skip
    assert bought == F(22, 100) * old.tax_usd_micro  # old days under the old file, new days under the new one: once in all
    # a network with no cut-over day has no old job; an unknown row value never lifts a cap, old job or not
    assert AD.floor_fee_caps(jobs, _day(4), P, ROW_USD) == {"buyer-a": 0, "sp-a": 0, "buyer-b": 0, "sp-b": 0}
    assert AD.floor_fee_caps(jobs, _day(4), DATED, None) == {"buyer-a": 0, "sp-a": 0, "buyer-b": 0, "sp-b": 0}


def test_a_job_posted_before_and_settled_after_the_cut_over_needs_its_posting_day() -> None:
    late = _job("late", "buyer", "sp", 800, offset=4)  # settled 11-05
    cap = F(22, 100) * F(late.tax_usd_micro, 2) / 7 / ROW_USD
    assert AD.floor_fee_caps([late], _day(4), DATED, ROW_USD) == {"buyer": 0, "sp": 0}
    assert AD.floor_fee_caps([late], _day(4), DATED, ROW_USD, posted_before_cutover={"late": _day(2)}) == {"buyer": cap, "sp": cap}


def test_a_vetted_job_posted_before_the_cut_over_keeps_the_old_trust() -> None:
    old = _job("v-old", "vetted-buyer", "sp-old", 800, offset=1, demand_class=CLASS_VETTED, credit_to="dc-old")
    new = _job("v-new", "vetted-buyer", "sp-new", 800, offset=4, demand_class=CLASS_VETTED, credit_to="dc-new")
    # the old rule trusted every vetted job on both sides; the new rule caps v-new without a record
    assert AD.floor_fee_caps([old, new], _day(4), DATED, ROW_USD) == {"dc-new": 0, "sp-new": 0}
    assert AD.floor_fee_caps([old, new], _day(4), DATED, ROW_USD, vetted_independent={"v-new"}) == {"dc-new": 0}


def _fee_read(job: SettledJob, received_rao: int, params) -> dict:
    return C.read_fee_transfer(job_id=job.job_id, declared_value_usd_micro=job.gross_usd_micro, memo_job_id=job.job_id,
                               received_rao=received_rao, params=params, tao_prices_7d=[TAO_USD] * 7)


def test_a_rail_f_job_is_credited_under_the_rule_of_its_posting_day() -> None:
    """Fee due USD 100; 0.245 TAO at USD 400 = USD 98 received (inside the 2% tolerance). A row as
    the old reader wrote it states I = the fee due."""
    posted_old = _job("rf-old", "buyer", "sp", 1000, offset=4, rail=RAIL_FEE, posted_offset=2)
    posted_new = _job("rf-new", "buyer", "sp", 1000, offset=4, rail=RAIL_FEE)
    due = F(100 * MICRO)
    for job, credited in ((posted_old, due), (posted_new, F(98 * MICRO))):
        row = dict(_fee_read(job, 245_000_000, DATED), i_usd_micro=str(due))
        assert F(row["received_usd_micro"]) == 98 * MICRO
        assert C.fee_read_credit(job, row, DATED) == credited
    row = dict(_fee_read(posted_new, 245_000_000, DATED), i_usd_micro=str(due))
    assert C.fee_read_credit(posted_new, row, _legacy()) == due  # a re-check of a published day: as it was
    # the floor follows the same line: the old job's fee as the job states it, the new job's fee as received
    assert AD._fee_received(posted_new, DATED, {"rf-new": _fee_read(posted_new, 245_000_000, DATED)}) == 98 * MICRO


# ---------------------------------------------------------------- e. the trusted floor


def _vetted():
    return _job("vet-1", "vetted-buyer", "vet-sp", 800, demand_class=CLASS_VETTED, credit_to="vet-dc")


def _entry(job, **over):
    record = IND.build_record(job, 77, "2026-11-01")
    record.update(over)
    return {"record": record, "clerk_ss58": "the-clerk", "key_type": "sr25519", "signature": "ab" * 64}


@pytest.fixture
def signature_holds(monkeypatch):
    """The key code is not what these tests are about (and may be absent from a code copy): the
    signature check is replaced by one that accepts exactly the message of the record. The real
    signature is tested with throwaway keys in tests/test_v31_floorfix2_pipeline.py."""
    from roa.common import keys as K

    seen = []
    monkeypatch.setattr(K, "signature_from_hex", lambda text: bytes.fromhex(text), raising=False)

    def verify(message, signature, address, key_type):
        seen.append((message, address, key_type))
        return True

    monkeypatch.setattr(K, "verify_signature", verify, raising=False)
    return seen


def test_an_independence_record_has_one_form(signature_holds) -> None:
    job = _vetted()
    entry = _entry(job)
    assert tuple(sorted(entry["record"])) == tuple(sorted(IND.RECORD_FIELDS))
    assert entry["record"] == {
        "schema": "roa.vetted-independence/1", "netuid": 77, "job_id": "vet-1", "settlement_sha256": H,
        "buyer": "vetted-buyer", "supplier": "vet-sp", "credit_to": "vet-dc", "finding": "independent", "decided_day": "2026-11-01",
    }  # fmt: skip
    IND.check_entry(entry, job, 77, "2026-11-01", "the-clerk")
    message, address, key_type = signature_holds[-1]
    assert message == IND.signing_message(entry["record"]) and message.startswith(b"ROA-VETTED-INDEPENDENCE/1 ")
    assert (address, key_type) == ("the-clerk", "sr25519")
    bad_entries = [
        "cd" * 32,  # round 2 took a bare hash; it is not a record
        {k: v for k, v in entry.items() if k != "signature"},
        dict(entry, extra=1),
        _entry(job, schema="roa.vetted-independence/2"),
        _entry(job, finding="related"),
        _entry(job, netuid=78),
        _entry(job, job_id="vet-2"),
        _entry(job, settlement_sha256="cd" * 32),
        _entry(job, buyer="someone-else"),
        _entry(job, supplier="someone-else"),
        _entry(job, credit_to=None),
        _entry(job, decided_day="2026-11-02"),  # decided after the day it is used on
        _entry(job, decided_day="soon"),
        dict(entry, record={k: v for k, v in entry["record"].items() if k != "finding"}),
        dict(entry, clerk_ss58="another-clerk"),
        dict(entry, key_type=""),
    ]
    for bad in bad_entries:
        with pytest.raises(IND.IndependenceError):
            IND.check_entry(bad, job, 77, "2026-11-01", "the-clerk")
    with pytest.raises(IND.IndependenceError, match="none is named"):
        IND.check_entry(entry, job, 77, "2026-11-01", None)  # the reader names no Clerk: nothing is trusted
    with pytest.raises(IND.IndependenceError, match="vetted buyer's job"):
        IND.check_entry(_entry(_job("open-1", "b", "s", 800)), _job("open-1", "b", "s", 800), 77, "2026-11-01", "the-clerk")
    own = _job("vet-2", "vetted-buyer", "vet-dc", 800, demand_class=CLASS_VETTED, credit_to="vet-dc")  # supplier = credit_to
    with pytest.raises(IND.IndependenceError, match="its buyer or its credit_to"):
        IND.check_entry(_entry(own), own, 77, "2026-11-01", "the-clerk")


def test_a_signature_that_does_not_hold_is_refused(monkeypatch) -> None:
    from roa.common import keys as K

    job = _vetted()
    monkeypatch.setattr(K, "signature_from_hex", lambda text: bytes.fromhex(text), raising=False)
    monkeypatch.setattr(K, "verify_signature", lambda *args: False, raising=False)
    with pytest.raises(IND.IndependenceError, match="not signed by the named Clerk"):
        IND.check_entry(_entry(job), job, 77, "2026-11-01", "the-clerk")

    def broken(*args):
        raise ValueError("malformed")

    monkeypatch.setattr(K, "verify_signature", broken, raising=False)
    with pytest.raises(IND.IndependenceError, match="not signed by the named Clerk"):
        IND.check_entry(_entry(job), job, 77, "2026-11-01", "the-clerk")


def test_under_a_record_the_credit_to_is_still_capped_by_the_fee(monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)  # a multiple above 0 (49/2000), so a cap is a number, not just 0
    job = _vetted()
    half = F(49, 2000) * F(job.tax_usd_micro, 2)
    day = _day(0)
    assert AD.floor_fee_caps([job], day, P, ROW_USD) == {"vet-dc": half / 7 / ROW_USD, "vet-sp": half / 7 / ROW_USD}
    with_record = AD.floor_fee_caps([job], day, P, ROW_USD, vetted_independent={"vet-1"})
    assert with_record == {"vet-dc": half / 7 / ROW_USD}  # the supplier is trusted; the credit_to keeps its fee cap
    # a credit_to who is ALSO the supplier of seeded work draws the one trusted floor for that work
    seeded = _job("seed-1", "desk", "vet-dc", 800, demand_class=CLASS_SEED, credit_to=None)
    assert AD.floor_fee_caps([job, seeded], day, P, ROW_USD, vetted_independent={"vet-1"}) == {}


# ---------------------------------------------------------------- f. Rail F: the value received is required


def test_a_fee_row_without_the_value_received_credits_nothing() -> None:
    job = _job("rf-1", "buyer", "sp", 1000, rail=RAIL_FEE)
    row = _fee_read(job, 250_000_000, P)
    assert C.fee_read_credit(job, row, P) == 100 * MICRO
    silent = {k: v for k, v in row.items() if k != "received_usd_micro"}
    assert C.fee_read_credit(job, silent, P) is None
    assert AD._fee_received(job, P, {"rf-1": silent}) == 0  # and it buys no floor
    assert C.fee_read_credit(job, silent, _legacy()) == 100 * MICRO  # the old rule, for re-checks: as it was
