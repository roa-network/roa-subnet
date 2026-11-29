"""FIX ROUND 4 (owner GO an owner ruling, items R1-R6): the hard switch of the vetted-buyer rule (an owner ruling), the
rule of a day read from the parameters, Clerk-signed posting records (no bare day list), the whole
funded month for a Welfare vote, one evidence file per day on every path, and a vetted job with no
credit_to. Runs with the test-only shim where the real SDK is absent (no key code; signatures replaced where needed)."""

from __future__ import annotations

import datetime as _dt
from dataclasses import replace
from fractions import Fraction as F
from types import SimpleNamespace

import pytest

from roa.common.errors import ConfigError
from roa.economy import admission as AD
from roa.economy import invariant as I
from roa.economy import pipeline as PL
from roa.economy import posting as PO
from roa.economy import welfare as WF
from roa.economy import welfare_vote as WV
from roa.economy.market import CLASS_OPEN, CLASS_VETTED, SettledJob
from roa.economy.params import (
    LOW_TE_LEGACY,
    MICRO,
    RAIL_ESCROW,
    RULE_FLOORFIX,
    RULE_LEGACY,
    EconomyParams,
    launch_params,
)

P = launch_params()
LOW = replace(P, emission_tax_bp=500)
WF3 = F(30, 100)
WF8 = F(40, 100)
H = "ab" * 32
DAY0 = _dt.date(2026, 11, 1)
ROW_USD = 5_000 * MICRO
TAO_USD = 400 * MICRO
OPENS, CLOSES = "2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"
CUTOVER = "2026-11-10"
DATED = replace(P, invariant_rule_from_day=CUTOVER)
NETUID = 77
CLERK = "the-clerk"


def _day(offset: int) -> str:
    return (DAY0 + _dt.timedelta(days=offset)).isoformat()


def _job(job_id: str, buyer: str, supplier: str, usd: int, *, offset: int = 0, demand_class: str = CLASS_OPEN,
         credit_to: str | None = "same-as-buyer") -> SettledJob:
    gross = usd * MICRO
    return SettledJob(
        job_id=job_id, poster=buyer, credit_to=buyer if credit_to == "same-as-buyer" else credit_to, supplier=supplier,
        demand_class=demand_class, origin="internal", kind="code.review/1", check="buyer", asset="TAO",
        gross_units=gross * 10**9 // TAO_USD, gross_usd_micro=gross, tax_usd_micro=gross * 1000 // 10_000,
        quality_bp=10_000, settled_utc=_day(offset) + "T12:00:00Z", settlement_sha256=H, rail=RAIL_ESCROW, posted_utc=None,
        job_sha256="cd" * 32,  # FIX ROUND 5 (F2): the posting hash of the Desk's settlement (the posting records below name it)
    )  # fmt: skip


def _earned(day: str, params=P) -> dict:
    outputs = {"mode": "earned"}
    if params.invariant_rule == RULE_FLOORFIX:
        outputs["invariant"] = I.day_statement(params)
    # FIX ROUND 6 (G3): welfare.month_linked_max refuses a file with no inputs; the short form states its mode there
    return {"day": day, "params": params.to_dict(), "inputs": {"burn_all": False}, "outputs": outputs}


def _month(start: str, params=P) -> list[dict]:
    first = _dt.date.fromisoformat(start)
    return [_earned((first + _dt.timedelta(days=i)).isoformat(), params) for i in range(WF.MONTH_DAYS)]


def _real_month(start: str, params=P) -> list[dict]:
    """FIX ROUND 5 (F1): a vote rebuilds every day file, so a month that a vote ACCEPTS is made of files
    the pipeline computed (tests/_month_util.py). The short forms above stay for the refusals that are
    decided before the rebuild, and for welfare.month_linked_max alone."""
    from _month_util import earned_month

    return earned_month(start, params)


@pytest.fixture
def signature_holds(monkeypatch):
    """Key code is not what these tests are about: the Clerk check accepts exactly the message of
    the record (the real signature is exercised with throwaway keys on the real-SDK run)."""
    from roa.common import keys as K

    monkeypatch.setattr(K, "signature_from_hex", lambda text: bytes.fromhex(text), raising=False)
    monkeypatch.setattr(K, "verify_signature", lambda message, signature, address, key_type: True, raising=False)


def _posting_entry(job: SettledJob, posted_day: str, *, decided: str = _day(0), clerk: str = CLERK, **over) -> dict:
    record = PO.build_record(job, NETUID, "cd" * 32, posted_day, decided)
    record.update(over)
    return {"record": record, "clerk_ss58": clerk, "key_type": "sr25519", "signature": "ab" * 64}


# ---------------------------------------------------------------- R1: the hard switch (an owner ruling)


def test_r1_vetted_records_are_refused_while_the_rule_is_not_approved() -> None:
    """Default False: any non-empty vetted_independent stops the day, on every network."""
    with pytest.raises(PL.EvidenceError, match="REFUSED: the rule is not approved"):
        PL._refuse_unapproved_vetted({"vet-1": {"record": {}}}, False, RULE_FLOORFIX)
    with pytest.raises(PL.EvidenceError, match="not approved"):
        PL._refuse_unapproved_vetted({"vet-1": {"record": {}}}, None, RULE_FLOORFIX)  # not True is refused too


def test_r1_vetted_records_are_used_once_the_rule_is_approved() -> None:
    PL._refuse_unapproved_vetted({"vet-1": {"record": {}}}, True, RULE_FLOORFIX)  # no raise
    PL._refuse_unapproved_vetted({}, False, RULE_FLOORFIX)  # no records: nothing to refuse


def test_r1_the_approval_defaults_to_false_and_is_written_only_when_true() -> None:
    from roa.economy import networks as NW

    assert NW._OPTIONAL_FIELDS["vetted_record_rule_approved"] is False
    assert PL.EpochInputs.__dataclass_fields__["vetted_rule_approved"].default is False


# ---------------------------------------------------------------- R2: legacy day detection through from_dict


def _strip_rule_fields(params: EconomyParams) -> dict:
    raw = params.to_dict()
    for key in ("invariant_rule", "invariant_rule_from_day", "low_te_rule"):
        raw.pop(key, None)
    return raw


def test_r2_a_parameter_file_with_rule_fields_stripped_reads_as_the_old_rule() -> None:
    raw = _strip_rule_fields(DATED)
    assert EconomyParams.from_dict(raw).invariant_rule == RULE_LEGACY
    assert EconomyParams.from_dict(DATED.to_dict()).invariant_rule == RULE_FLOORFIX


def test_r2_a_new_rule_day_with_the_rule_fields_stripped_is_refused() -> None:
    legacy = EconomyParams.from_dict(_strip_rule_fields(DATED))
    day_after = _day(12)
    with pytest.raises(ConfigError, match="on or after the cut-over day"):
        I.epoch_gate(legacy, day_after, burn_all=False, legacy_replay_before_day=CUTOVER)
    with pytest.raises(ConfigError, match="must name"):
        I.epoch_gate(legacy, day_after, burn_all=False)  # no cut-over day named: no new day under the old rule
    # the only passing use of the old rule is a re-check of a day BEFORE the cut-over
    assert I.epoch_gate(legacy, _day(2), burn_all=False, legacy_replay_before_day=CUTOVER) == RULE_LEGACY


# ---------------------------------------------------------------- R3: posting records, not a day list


def test_r3_a_bare_day_string_is_refused_before_anything_is_computed() -> None:
    job = _job("late", "buyer", "sp", 800, offset=12)
    with pytest.raises(PL.EvidenceError, match="does not hold"):
        PL._check_posted_before_cutover(_inputs(DATED, job, {"late": _day(2)}), [job], RULE_FLOORFIX)


def test_r3_a_signed_posting_record_gives_the_posting_day(signature_holds) -> None:
    job = _job("late", "buyer", "sp", 800, offset=12)
    days = PL._check_posted_before_cutover(_inputs(DATED, job, {"late": _posting_entry(job, _day(2))}), [job], RULE_FLOORFIX)
    assert days == {"late": _day(2)}


@pytest.mark.parametrize(
    "over,message",
    [
        ({"netuid": 78}, "another network"),
        ({"job_id": "other"}, "another job"),
        ({"settlement_sha256": "cd" * 32}, "another job or settlement"),
        ({"poster": "someone-else"}, "another poster"),
        ({"posted_day": CUTOVER}, "on or after the cut-over"),
        ({"decided_day": _day(30)}, "dated after the day"),
        ({"posting_sha256": "not-a-hash"}, "no hash of the Desk"),
    ],
)
def test_r3_a_posting_record_that_does_not_name_this_job_and_posting_is_refused(signature_holds, over, message) -> None:
    job = _job("late", "buyer", "sp", 800, offset=12)
    entry = _posting_entry(job, _day(2))
    entry["record"].update(over)
    with pytest.raises(PL.EvidenceError, match=message):
        PL._check_posted_before_cutover(_inputs(DATED, job, {"late": entry}), [job], RULE_FLOORFIX)


def test_r3_a_job_settled_before_the_cut_over_needs_no_record(signature_holds) -> None:
    early = _job("early", "buyer", "sp", 800, offset=3)  # settled 11-04, before CUTOVER
    with pytest.raises(PL.EvidenceError, match="needs no posting record"):
        PL._check_posted_before_cutover(_inputs(DATED, early, {"early": _posting_entry(early, _day(1))}), [early], RULE_FLOORFIX)


def test_r3_a_record_signed_by_another_clerk_or_badly_signed_is_refused(monkeypatch) -> None:
    from roa.common import keys as K

    job = _job("late", "buyer", "sp", 800, offset=12)
    monkeypatch.setattr(K, "signature_from_hex", lambda text: bytes.fromhex(text), raising=False)
    monkeypatch.setattr(K, "verify_signature", lambda *args: False, raising=False)
    with pytest.raises(PL.EvidenceError, match="not signed by the named Clerk"):
        PL._check_posted_before_cutover(_inputs(DATED, job, {"late": _posting_entry(job, _day(2))}), [job], RULE_FLOORFIX)
    with pytest.raises(PL.EvidenceError, match="another Clerk"):
        PL._check_posted_before_cutover(_inputs(DATED, job, {"late": _posting_entry(job, _day(2), clerk="stranger")}), [job], RULE_FLOORFIX)


def test_r3_a_listed_job_that_is_not_a_job_of_the_day_is_refused(signature_holds) -> None:
    job = _job("late", "buyer", "sp", 800, offset=12)
    with pytest.raises(PL.EvidenceError, match="not a job of the day"):
        PL._check_posted_before_cutover(_inputs(DATED, job, {"ghost": _posting_entry(job, _day(2))}), [job], RULE_FLOORFIX)


def _inputs(params, job, listed):
    return SimpleNamespace(params=params, posted_before_cutover=listed, netuid=NETUID, day=_day(12), clerk_ss58=CLERK)


# ---------------------------------------------------------------- R4: the Welfare vote needs every day of the month


def test_r4_the_evidence_must_cover_every_day_of_the_funded_month() -> None:
    days = _month("2026-11-11")
    assert WF.month_linked_max(days, month_start="2026-11-11") == WF.WF8_AGGREGATE_MAX  # the whole month: fine
    with pytest.raises(WF.WelfareError, match="does not cover the funded month"):
        WF.month_linked_max(days[:29], month_start="2026-11-11")  # one day short
    with pytest.raises(WF.WelfareError, match="outside the month"):
        WF.month_linked_max(days + [_earned("2026-12-11")], month_start="2026-11-11")  # one day too many


def test_r4_a_vote_is_built_and_counted_only_on_the_whole_month() -> None:
    lines = [WF.SpendLine(66, WF.CAT_SHARED), WF.SpendLine(24, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]
    with pytest.raises(WF.WelfareError, match="does not cover"):
        WV.build_proposal("wf-x", lines, 100, OPENS, CLOSES, "opener", month_evidence=_month("2026-11-11")[:10],
                          funded_month_start="2026-11-11")
    with pytest.raises(TypeError):
        WV.build_proposal("wf-y", lines, 100, OPENS, CLOSES, "opener", month_evidence=_month("2026-11-11"))  # no funded month
    proposal = WV.build_proposal("wf-z", lines, 100, OPENS, CLOSES, "opener", month_evidence=_real_month("2026-11-11"),
                                 funded_month_start="2026-11-11")
    assert proposal["funded_month_start"] == "2026-11-11"
    # FIX ROUND 5 (F1): the same month in the short form (its inputs do not rebuild the day) is refused by the vote
    with pytest.raises(WF.WelfareError, match="does not rebuild from its own inputs"):
        WV.build_proposal("wf-z", lines, 100, OPENS, CLOSES, "opener", month_evidence=_month("2026-11-11"),
                          funded_month_start="2026-11-11")
    counted = WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=_real_month("2026-11-11"))
    assert counted["proposal_sha256"] == WV.proposal_sha256(proposal)  # the whole, rebuilt month is counted
    # counting the same proposal on a partial month is refused, whatever the lines say
    with pytest.raises(WF.WelfareError, match="does not cover"):
        WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=_month("2026-11-11")[:20])
    # a proposal that names no funded month is not counted
    without = {k: v for k, v in proposal.items() if k != "funded_month_start"}
    with pytest.raises(WF.WelfareError, match="funded month is not named"):
        WV.count(without, [], None, {}, False, graduations={}, month_evidence=_month("2026-11-11"))


# ---------------------------------------------------------------- R5: no same-day evidence replacement, one folder


def test_r5_a_days_evidence_is_kept_for_the_same_evidence_and_refused_for_another(tmp_path) -> None:
    from roa.economy import dayfiles as MAIN

    new = {"day": "2026-11-12", "outputs": {"x": 1}, "snapshot_block": 5}
    assert MAIN._existing_day(tmp_path, "2026-11-12", new) == (None, None)  # no file yet
    MAIN._write_json(tmp_path / "evidence-2026-11-12.json", new)
    kept, refusal = MAIN._existing_day(tmp_path, "2026-11-12", dict(new, snapshot_block=9))
    assert refusal is None and kept["outputs"] == {"x": 1}  # same evidence, another block: kept
    kept, refusal = MAIN._existing_day(tmp_path, "2026-11-12", dict(new, outputs={"x": 2}))
    assert kept is None and "never replaced" in refusal  # another evidence: refused, on the same path


def test_r5_a_sent_day_goes_through_the_sent_record_rules(tmp_path) -> None:
    from roa.economy import dayfiles as MAIN

    new = {"day": "2026-11-12", "outputs": {"x": 1}}
    MAIN._write_json(tmp_path / "evidence-2026-11-12.json", new)
    MAIN._write_json(MAIN._sent_file(tmp_path, "2026-11-12"),
                     {"schema": MAIN.SENT_SCHEMA, "day": "2026-11-12", "evidence_sha256": PL.hash_canonical(new)})
    kept, refusal = MAIN._existing_day(tmp_path, "2026-11-12", new)  # burn-all replay of a sent earned day: same bytes
    assert refusal is None
    kept, refusal = MAIN._existing_day(tmp_path, "2026-11-12", dict(new, outputs={"x": 2}))
    assert kept is None and refusal is not None


def test_r5_one_run_at_a_time_per_day(tmp_path) -> None:
    from roa.economy import dayfiles as MAIN

    with MAIN._day_lock(tmp_path, "2026-11-12"):
        with pytest.raises(MAIN.DayLockHeld, match="holds the lock"):
            with MAIN._day_lock(tmp_path, "2026-11-12"):
                pass
    with MAIN._day_lock(tmp_path, "2026-11-12"):  # released by the first run: a new run may take it
        pass
    assert not (tmp_path / "day-2026-11-12.lock").exists()


def test_r5_a_second_evidence_root_is_refused(tmp_path, capsys) -> None:
    import io

    from roa.economy import dayfiles as MAIN

    config = SimpleNamespace(data_dir=str(tmp_path / "data"))
    other = tmp_path / "elsewhere"
    buf = io.StringIO()
    assert MAIN._evidence_folder(config, SimpleNamespace(out=str(other)), buf) is None
    assert "one folder only" in buf.getvalue()
    assert MAIN._evidence_folder(config, SimpleNamespace(out=None), buf) == tmp_path / "data" / "evidence"
    assert MAIN._evidence_folder(config, SimpleNamespace(out=str(tmp_path / "data")), buf) == tmp_path / "data" / "evidence"


# ---------------------------------------------------------------- R6: a vetted job with no credit_to


def _fb_cap(monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)  # a multiple above 0 so a cap is a number


def test_r6_a_trusted_vetted_job_with_no_credit_to_caps_the_poster(monkeypatch) -> None:
    _fb_cap(monkeypatch)
    job = _job("vet-1", "vetted-buyer", "vet-sp", 800, demand_class=CLASS_VETTED, credit_to=None)
    half = F(49, 2000) * F(job.tax_usd_micro, 2)
    caps = AD.floor_fee_caps([job], _day(0), P, ROW_USD, vetted_independent={"vet-1"})
    assert caps == {"vetted-buyer": half / 7 / ROW_USD}  # the poster is capped by its half; the supplier is trusted
    assert caps["vetted-buyer"] > 0


def test_r6_the_old_terms_vetted_job_with_no_credit_to_also_caps_the_poster(monkeypatch) -> None:
    _fb_cap(monkeypatch)
    job = _job("vet-old", "vetted-buyer", "vet-sp", 800, offset=1, demand_class=CLASS_VETTED, credit_to=None)
    caps = AD.floor_fee_caps([job], _day(4), DATED, ROW_USD, posted_before_cutover={"vet-old": _day(0)})
    assert "vetted-buyer" in caps and "vet-sp" not in caps


# ---------------------------------------------------------------- R2 (reviewer MED-1): the old rule is read from the parameters


def _old_day(day: str) -> dict:
    legacy = replace(P, invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)
    return _earned(day, legacy)


def _stripped(day: str, params=DATED) -> dict:
    """A NEW-rule day with its rule fields and its figure stripped (the reviewer's bypass)."""
    item = _earned(day, params)
    item["params"] = {k: v for k, v in item["params"].items() if k not in ("invariant_rule", "invariant_rule_from_day", "low_te_rule")}
    item["outputs"].pop("invariant", None)
    return item


def test_r2_a_new_rule_day_with_its_rule_and_figure_stripped_is_refused_on_or_after_the_cut_over() -> None:
    month = [_stripped("2026-11-12")] + [_earned((DAY0 + _dt.timedelta(days=i)).isoformat(), DATED) for i in range(30) if i != 11]
    with pytest.raises(WF.WelfareError, match="on or after the cut-over day"):
        WF.month_linked_max(month, month_start="2026-11-01", cutover=CUTOVER)
    with pytest.raises(WF.WelfareError, match="on or after the cut-over day"):
        WV.linked_cap(DATED, month, funded_month_start="2026-11-01")


def test_r2_an_old_rule_day_before_the_cut_over_counts_at_40_percent_and_is_checked_against_it() -> None:
    month = [_old_day("2026-11-03")] + [_earned((DAY0 + _dt.timedelta(days=i)).isoformat(), DATED) for i in range(30) if i != 2]
    assert WF.month_linked_max(month, month_start="2026-11-01", cutover=CUTOVER) == WF8
    # FIX ROUND 5 (F1): the vote rebuilds every file, so its month is a real cut-over month: the days
    # before the cut-over ran under the old rule, the days from it under the new one (a new-rule day
    # dated before the cut-over does not rebuild, and never could be computed).
    from _month_util import earned_day, month_days

    legacy = replace(P, invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)
    real = [earned_day(day, legacy if day < CUTOVER else DATED) for day in month_days("2026-11-01")]
    assert WV.linked_cap(DATED, real, funded_month_start="2026-11-01") == WF8
    with pytest.raises(WF.WelfareError, match="does not rebuild from its own inputs"):
        WV.linked_cap(DATED, month, funded_month_start="2026-11-01")  # the short forms are not evidence


def test_r2_an_old_rule_day_in_a_vote_needs_a_cut_over_day_to_check_it_against() -> None:
    month = [_old_day("2026-11-03")] + [_earned((DAY0 + _dt.timedelta(days=i)).isoformat(), P) for i in range(30) if i != 2]
    with pytest.raises(WF.WelfareError, match="no cut-over day is named"):
        WV.linked_cap(P, month, funded_month_start="2026-11-01")


def test_r2_a_day_that_reads_as_old_but_carries_the_new_figure_is_refused() -> None:
    item = _earned("2026-11-03", DATED)
    item["params"] = {k: v for k, v in item["params"].items() if k not in ("invariant_rule", "invariant_rule_from_day", "low_te_rule")}
    with pytest.raises(WF.WelfareError, match="carries the figure of the new rule"):
        WF.month_linked_max([item], cutover=CUTOVER)
