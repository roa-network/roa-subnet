"""FIX ROUND 5 (owner GO an owner ruling, items F1-F4).

F1  a Welfare vote rebuilds every day file of the funded month before it uses it; an earned day
    relabelled burn-all is refused (the reviewers' 37/107 -> 2/5 case).
F2  a settled job keeps the posting hash of its settlement (job_sha256); a posting record must name it.
F3  option A: a dry run writes nothing into the evidence folder; a live day keeps the one-evidence-per-day
    rule and its lock; a refused run, or one whose send plan fails, writes nothing there.
F4  the owner-ruled switch is the reader's (network parameters), never the evidence file's, in every re-check.

These tests use days with no member and no job (tests/_month_util.py) and a stand-in sender, so they
run without key or chain code. The command-line refusals are in tests/test_v31_floorfix5_cli.py.
"""

from __future__ import annotations

import copy
import io
import json
from dataclasses import replace
from fractions import Fraction as F
from types import SimpleNamespace

import pytest

from _month_util import burn_all_day, earned_day, earned_month, month_days
from roa.economy import dayfiles as DF
from roa.economy import market as M
from roa.economy import pipeline as PL
from roa.economy import posting as PO
from roa.economy import weekly as W
from roa.economy import welfare as WF
from roa.economy import welfare_vote as WV
from roa.economy.params import MICRO, launch_params

P = launch_params()
LOW = replace(P, emission_tax_bp=500)  # te 5%: the Welfare cap in force is 37/107
WF8 = F(40, 100)
BURN = "pre-validation-burn-all"
MONTH_START = "2026-12-01"
LOW_DAY = "2026-12-02"
OPENS, CLOSES = "2027-01-01T00:00:00Z", "2027-01-08T00:00:00Z"
LINES_34 = [WF.SpendLine(66, WF.CAT_SHARED), WF.SpendLine(24, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]  # 34% linked
LINES_40 = [WF.SpendLine(60, WF.CAT_SHARED), WF.SpendLine(30, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]  # 40% linked


def _month(low_day: str = LOW_DAY, *, start_day: str | None = "2026-11-01") -> list[dict]:
    """A funded month of real day files: every day at the launch parameters (cap 2/5), one at te 5% (37/107)."""
    return [earned_day(day, LOW if day == low_day else P, start_day=start_day) for day in month_days(MONTH_START)]


def _index(month: list[dict], day: str) -> int:
    return next(i for i, item in enumerate(month) if item["day"] == day)


# ---------------------------------------------------------------- F1: the vote rebuilds the funded month


def test_f1_the_honest_month_reads_its_lowest_day() -> None:
    month = _month()
    assert WV.linked_cap(P, month, funded_month_start=MONTH_START) == F(37, 107)
    for item in month:
        assert PL.rebuild(item).evidence == item  # every file follows from its own inputs
    # without the low day the other 29 days would give the full cap: that is what a relabel is after
    assert min(F(item["outputs"]["invariant"]["welfare_cap_in_force"]) for item in month if item["day"] != LOW_DAY) == WF8


def test_f1_an_earned_day_relabelled_burn_all_is_refused_37_107_does_not_become_2_5() -> None:
    """The reviewers' case (welfare.py, the burn-all `continue`): the te-5% day of the month is given
    the burn-all label, all 30 days still present. Before this round the cap rose from 37/107 to 2/5."""
    honest = _month()
    spot = _index(honest, LOW_DAY)
    relabelled = copy.deepcopy(honest)
    relabelled[spot]["outputs"]["mode"] = BURN  # the label alone
    stub = copy.deepcopy(honest)
    stub[spot] = {"day": LOW_DAY, "outputs": {"mode": BURN}}  # the reviewers' exact form: outputs replaced, nothing else
    swapped = copy.deepcopy(honest)
    swapped[spot] = burn_all_day(LOW_DAY, LOW)  # a burn-all file that DOES rebuild, put in the earned day's place
    assert PL.rebuild(swapped[spot]).evidence == swapped[spot]
    # FIX ROUND 6 (G3): the stub has no inputs, and that is now refused by the month helper itself; the
    # same stub WITH inputs that state burn-all reaches the order check, as before
    stub_with_inputs = copy.deepcopy(honest)
    stub_with_inputs[spot] = {"day": LOW_DAY, "inputs": {"burn_all": True}, "outputs": {"mode": BURN}}
    for month, why in ((relabelled, "its own inputs do not give"), (stub, "carries no inputs: REFUSED"),
                       (stub_with_inputs, "burn-all day after the earned day"),
                       (swapped, "burn-all day after the earned day")):  # fmt: skip
        with pytest.raises(WF.WelfareError, match=why):
            WF.month_linked_max(month, month_start=MONTH_START)
        with pytest.raises(WF.WelfareError, match="REFUSED|never relabelled"):
            WV.linked_cap(P, month, funded_month_start=MONTH_START)
        with pytest.raises(WF.WelfareError):
            WV.build_proposal("wf-forged", LINES_40, 100, OPENS, CLOSES, "opener", month_evidence=month, funded_month_start=MONTH_START)
    # the honest month still holds a 40% proposal to 37/107, and the count refuses the forged months
    with pytest.raises(WV.VoteError, match="Art 2.5.*37/107"):
        WV.build_proposal("wf-1", LINES_40, 100, OPENS, CLOSES, "opener", month_evidence=honest, funded_month_start=MONTH_START)
    proposal = WV.build_proposal("wf-1", LINES_34, 100, OPENS, CLOSES, "opener", month_evidence=honest, funded_month_start=MONTH_START)
    assert proposal["linked_max"] == "37/107"
    for month in (relabelled, stub, swapped):
        with pytest.raises(WF.WelfareError):
            WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=month)
        forged = dict(proposal, linked_max="2/5", lines=[dict(line) for line in proposal["lines"]])
        with pytest.raises(WF.WelfareError):  # a proposal that states the forged cap is not counted either
            WV.count(forged, [], None, {}, False, graduations={}, month_evidence=month)


def test_f1_the_first_day_of_the_month_cannot_be_relabelled_either() -> None:
    """A relabelled FIRST day is before every earned day, so the order of the days does not show it.
    The label is still not what its inputs give; and a burn-all file put in its place lies on or after
    the start day that the month's earned days name."""
    honest = _month(low_day=MONTH_START)
    assert WV.linked_cap(P, honest, funded_month_start=MONTH_START) == F(37, 107)
    relabelled = copy.deepcopy(honest)
    relabelled[0]["outputs"]["mode"] = BURN
    with pytest.raises(WF.WelfareError, match="its own inputs do not give"):
        WV.linked_cap(P, relabelled, funded_month_start=MONTH_START)
    for forged_day in ({"day": MONTH_START, "inputs": {"burn_all": True}, "outputs": {"mode": BURN}}, burn_all_day(MONTH_START, LOW)):
        swapped = [forged_day] + copy.deepcopy(honest[1:])
        with pytest.raises(WF.WelfareError, match="on or after the start day 2026-11-01"):
            WV.linked_cap(P, swapped, funded_month_start=MONTH_START)
    # FIX ROUND 6 (G3): the reviewers' exact form (outputs only, no inputs) is refused before the order is read
    with pytest.raises(WF.WelfareError, match="carries no inputs: REFUSED"):
        WV.linked_cap(P, [{"day": MONTH_START, "outputs": {"mode": BURN}}] + copy.deepcopy(honest[1:]), funded_month_start=MONTH_START)


def test_f1_a_hand_edited_figure_does_not_rebuild() -> None:
    """The label is honest and the day is in place; only the published cap was raised by hand. The
    month alone reads the forged figure; the vote rebuilds the file and refuses it."""
    month = _month()
    spot = _index(month, LOW_DAY)
    month[spot]["outputs"]["invariant"]["welfare_cap_in_force"] = "2/5"
    assert WF.month_linked_max(month, month_start=MONTH_START) == WF8  # what the vote path used to trust
    with pytest.raises(WF.WelfareError, match=f"REFUSED: the evidence of {LOW_DAY} does not rebuild from its own inputs"):
        WV.linked_cap(P, month, funded_month_start=MONTH_START)
    with pytest.raises(WF.WelfareError, match="does not rebuild"):
        WV.build_proposal("wf-2", LINES_40, 100, OPENS, CLOSES, "opener", month_evidence=month, funded_month_start=MONTH_START)
    honest = _month()
    proposal = WV.build_proposal("wf-2", LINES_34, 100, OPENS, CLOSES, "opener", month_evidence=honest, funded_month_start=MONTH_START)
    with pytest.raises(WF.WelfareError, match="does not rebuild"):
        WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=month)


def test_f1_a_month_that_starts_in_burn_all_is_still_read() -> None:
    """Burn-all is unchanged: the days before validation started set no cap and count for the month."""
    days = month_days(MONTH_START)
    start = days[5]
    month = [burn_all_day(day) for day in days[:5]] + [earned_day(day, P, start_day=start) for day in days[5:]]
    assert WV.linked_cap(P, month, funded_month_start=MONTH_START) == WF8
    late = copy.deepcopy(month)
    late[9] = burn_all_day(days[9])  # burn-all again after validation started: never
    with pytest.raises(WF.WelfareError, match="burn-all day after the earned day"):
        WV.linked_cap(P, late, funded_month_start=MONTH_START)


def test_f1_the_count_is_made_on_the_files_the_proposal_was_built_on() -> None:
    honest = earned_month(MONTH_START)
    proposal = WV.build_proposal("wf-3", LINES_40, 100, OPENS, CLOSES, "opener", month_evidence=honest, funded_month_start=MONTH_START)
    assert proposal["funded_month_evidence_sha256"] == WV.month_evidence_sha256(honest)
    assert WV.month_evidence_sha256(list(reversed(honest))) == proposal["funded_month_evidence_sha256"]  # day order, not list order
    record = WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=honest)
    assert record["proposal_sha256"] == WV.proposal_sha256(proposal)
    # another file for one day: it rebuilds, it publishes the same cap, and it is not the file of the proposal
    other = copy.deepcopy(honest)
    other[3] = earned_day(other[3]["day"], P, start_day=None)
    assert WV.linked_cap(P, other, funded_month_start=MONTH_START) == WF8
    with pytest.raises(WV.VoteError, match="not the ones the proposal was built on"):
        WV.count(proposal, [], None, {}, False, graduations={}, month_evidence=other)
    with pytest.raises(WV.VoteError, match="not the ones the proposal was built on"):
        WV.count({k: v for k, v in proposal.items() if k != "funded_month_evidence_sha256"}, [], None, {}, False,
                 graduations={}, month_evidence=honest)


# ---------------------------------------------------------------- F2: the posting hash of the settlement

H = "ab" * 32
POSTING = "cd" * 32
CUTOVER = "2026-11-10"
DATED = replace(P, invariant_rule_from_day=CUTOVER)
CLERK = "the-clerk"


def _job(**over) -> M.SettledJob:
    gross = 800 * MICRO
    base = dict(job_id="late", poster="buyer", credit_to="buyer", supplier="sp", demand_class=M.CLASS_OPEN, origin="internal",
                kind="code.review/1", check="buyer", asset="TAO", gross_units=2 * 10**9, gross_usd_micro=gross,
                tax_usd_micro=gross // 10, quality_bp=10_000, settled_utc="2026-11-13T12:00:00Z", settlement_sha256=H)  # fmt: skip
    base.update(over)
    return M.SettledJob(**base)


def test_f2_a_settled_job_keeps_the_posting_hash_of_its_settlement(monkeypatch) -> None:
    monkeypatch.setattr(M, "is_valid_ss58", lambda address: True)  # addresses are not what this test is about
    plain, hashed = _job(), _job(job_sha256=POSTING)
    assert "job_sha256" not in plain.to_dict()  # a job settled before this round: its file is unchanged
    assert hashed.to_dict()["job_sha256"] == POSTING
    assert M.SettledJob.from_dict(hashed.to_dict()) == hashed and M.SettledJob.from_dict(plain.to_dict()) == plain
    assert M.SettledJob.from_dict(json.loads(json.dumps(hashed.to_dict()))).to_dict() == hashed.to_dict()
    for bad in ("not-a-hash", None, "CD" * 32, 5):
        with pytest.raises(M.MarketError, match="job_sha256"):
            M.SettledJob.from_dict(dict(hashed.to_dict(), job_sha256=bad))


@pytest.fixture
def signature_holds(monkeypatch):
    from roa.common import keys as K

    monkeypatch.setattr(K, "signature_from_hex", lambda text: bytes.fromhex(text), raising=False)
    monkeypatch.setattr(K, "verify_signature", lambda message, signature, address, key_type: True, raising=False)


def _entry(job, posting_sha256: str) -> dict:
    record = PO.build_record(job, 77, posting_sha256, "2026-11-03", "2026-11-13")
    return {"record": record, "clerk_ss58": CLERK, "key_type": "sr25519", "signature": "ab" * 64}


def test_f2_a_posting_record_must_name_the_posting_hash_of_the_settlement(signature_holds) -> None:
    job = _job(job_sha256=POSTING)
    assert PO.check_entry(_entry(job, POSTING), job, 77, "2026-11-13", CLERK, CUTOVER) == "2026-11-03"
    with pytest.raises(PO.PostingError, match="another posting than the Desk's settlement"):
        PO.check_entry(_entry(job, "ef" * 32), job, 77, "2026-11-13", CLERK, CUTOVER)  # a well-formed hash of something else
    with pytest.raises(PO.PostingError, match="gives no hash of its posting"):
        PO.check_entry(_entry(_job(), POSTING), _job(), 77, "2026-11-13", CLERK, CUTOVER)  # nothing to compare with: refused


def test_f2_the_day_stops_on_a_posting_record_for_another_posting(signature_holds) -> None:
    job = _job(job_sha256=POSTING)

    def inputs(listed):
        return SimpleNamespace(params=DATED, posted_before_cutover=listed, netuid=77, day="2026-11-13", clerk_ss58=CLERK)

    assert PL._check_posted_before_cutover(inputs({"late": _entry(job, POSTING)}), [job], DATED.invariant_rule) == {"late": "2026-11-03"}
    with pytest.raises(PL.EvidenceError, match="does not hold: the posting record names another posting"):
        PL._check_posted_before_cutover(inputs({"late": _entry(job, "ef" * 32)}), [job], DATED.invariant_rule)
    bare = _job()
    with pytest.raises(PL.EvidenceError, match="does not hold: the settlement of the job gives no hash"):
        PL._check_posted_before_cutover(inputs({"late": _entry(bare, POSTING)}), [bare], DATED.invariant_rule)


# ---------------------------------------------------------------- F3: option A, dry runs and the evidence folder

DAY = "2026-12-03"


class _Sender:
    """A stand-in for the weight sender: it records what the run did, and what was on disk when it sent."""

    def __init__(self, folder, *, ok: bool = True, due: bool = True, refuse=None, chain_takes: bool = True) -> None:
        self.folder, self.ok, self.sent, self.on_disk_at_send = folder, ok, 0, None
        # FIX ROUND 6 (G1): what the send's own checks say (prepare), and what the chain answers (submit)
        self.due, self.refuse, self.chain_takes, self.prepared, self.on_disk_at_prepare = due, refuse, chain_takes, 0, None

    def plan(self, vector) -> dict:
        # as the real sender: "ok" does not say that the row is due
        return {"ok": self.ok, "failures": [] if self.ok else ["the chain does not take this row (test)"], "due": self.due, "timing": "due"}

    def prepare(self, vector):
        self.prepared += 1
        self.on_disk_at_prepare = sorted(path.name for path in self.folder.iterdir())
        if self.refuse is not None:
            raise self.refuse
        return SimpleNamespace(ready=self.due, reason="first send of this vector" if self.due else "3 blocks before the epoch: inside the quiet window")

    def submit(self, ready) -> dict:
        assert ready.ready
        self.sent += 1
        self.on_disk_at_send = sorted(path.name for path in self.folder.iterdir())
        return {"sent": self.chain_takes}

    def send(self, vector) -> dict:
        raise AssertionError("the day's run sends through prepare and submit (FIX ROUND 6, G1)")


def _world(tmp_path):
    config = SimpleNamespace(data_dir=str(tmp_path / "data"))
    return config, tmp_path / "data" / "evidence", tmp_path / "data" / "dry-run"


def _run(config, folder, evidence, *, live: bool, burn_all: bool = False, ok: bool = True, burn_failures=(), vector="row", **sender_says):
    out = io.StringIO()
    sender = _Sender(folder, ok=ok, **sender_says)
    row = SimpleNamespace(uids=[9, 50], sha256="ee" * 32) if vector == "row" else None
    with DF._day_lock(DF._lock_folder(config, folder, live), evidence["day"]):
        outcome = DF._finish_day(
            out, day=evidence["day"], live=live, burn_all=burn_all, folder=folder, scratch=None if live else DF._dry_run_folder(config),
            evidence=evidence, carried=None, notes=(), vector=row, burn_failures=list(burn_failures), make_sender=lambda: sender,
        )  # fmt: skip
    return outcome, out.getvalue(), sender


def test_f3_a_dry_run_writes_nothing_into_the_evidence_folder(tmp_path) -> None:
    config, folder, scratch = _world(tmp_path)
    first, other = earned_day(DAY, P), earned_day(DAY, LOW)
    outcome, text, sender = _run(config, folder, first, live=False)
    assert outcome == DF.DAY_OK and "dry run: the row would be sent now" in text and sender.sent == 0
    assert not folder.exists()  # not a file, not a lock, not the folder itself
    assert json.loads((scratch / f"evidence-{DAY}.json").read_text()) == first and "dry-run evidence:" in text
    assert sorted(path.name for path in scratch.iterdir()) == [f"evidence-{DAY}.json"]  # the dry-run lock is gone too
    # a dry run with wrong inputs no longer blocks the day: the corrected dry run simply runs
    outcome, text, _ = _run(config, folder, other, live=False)
    assert outcome == DF.DAY_OK and "REFUSED" not in text and not folder.exists()
    assert json.loads((scratch / f"evidence-{DAY}.json").read_text()) == other
    # and the live run of the day is free to write the day's record
    outcome, text, sender = _run(config, folder, first, live=True)
    assert outcome == DF.DAY_OK and sender.sent == 1 and json.loads((folder / f"evidence-{DAY}.json").read_text()) == first


def test_f3_a_live_run_whose_plan_fails_or_that_is_refused_writes_nothing_into_the_evidence_folder(tmp_path) -> None:
    config, folder, _ = _world(tmp_path)
    evidence = earned_day(DAY, P)
    outcome, text, sender = _run(config, folder, evidence, live=True, ok=False)
    assert outcome == DF.DAY_REFUSED and "REFUSED:" in text and "the chain does not take this row" in text and sender.sent == 0
    assert sorted(path.name for path in folder.iterdir()) == []  # the lock was taken there and released; no evidence, no sent record
    burn = burn_all_day(DAY)
    outcome, text, sender = _run(config, folder, burn, live=True, burn_all=True, burn_failures=["the row does not burn everything (test)"])
    assert outcome == DF.DAY_REFUSED and "does not burn everything" in text and sender.sent == 0
    assert sorted(path.name for path in folder.iterdir()) == []
    # the same failures in a dry run: nothing in the evidence folder either
    outcome, _, _ = _run(config, folder, evidence, live=False, ok=False)
    assert outcome == DF.DAY_REFUSED and sorted(path.name for path in folder.iterdir()) == []
    # once the plan passes, the same day is written and sent: the refused runs did not block it
    outcome, text, sender = _run(config, folder, evidence, live=True)
    assert outcome == DF.DAY_OK and "evidence written:" in text and sender.sent == 1


def test_f3_a_live_day_keeps_the_one_evidence_per_day_rule_and_its_lock(tmp_path) -> None:
    config, folder, scratch = _world(tmp_path)
    evidence, other = earned_day(DAY, P), earned_day(DAY, LOW)
    outcome, text, sender = _run(config, folder, evidence, live=True)
    assert outcome == DF.DAY_OK and sender.sent == 1
    # the evidence and the sent record were on disk before the send, under the day's lock in the evidence folder
    assert sender.on_disk_at_send == [f"day-{DAY}.lock", f"evidence-{DAY}.json", f"sent-{DAY}.json"]
    target, marker = folder / f"evidence-{DAY}.json", folder / f"sent-{DAY}.json"
    sent_bytes = target.read_bytes()
    assert json.loads(marker.read_text()) == {"schema": DF.SENT_SCHEMA, "day": DAY, "evidence_sha256": PL.hash_canonical(evidence)}
    for live in (True, False):  # other inputs for a sent day: refused, live or dry, and nothing is written anywhere
        outcome, text, sender = _run(config, folder, other, live=live)
        assert outcome == DF.DAY_REFUSED and "A published day is never replaced" in text and sender.sent == 0
        assert target.read_bytes() == sent_bytes and not (scratch / f"evidence-{DAY}.json").exists()
    outcome, text, _ = _run(config, folder, evidence, live=False)  # the same inputs: kept, and a dry run copies nothing
    assert outcome == DF.DAY_OK and "evidence kept" in text and target.read_bytes() == sent_bytes
    assert not (scratch / f"evidence-{DAY}.json").exists()
    # one run at a time per live day, in the evidence folder (R5, unchanged); a dry run does not take that lock
    with DF._day_lock(folder, DAY):
        with pytest.raises(DF.DayLockHeld, match="holds the lock"):
            _run(config, folder, evidence, live=True)
        assert _run(config, folder, evidence, live=False)[0] == DF.DAY_OK
    with DF._day_lock(scratch, DAY):
        with pytest.raises(DF.DayLockHeld, match="holds the lock"):
            _run(config, folder, evidence, live=False)


def test_f3_a_live_burn_all_day_is_written_once_and_never_replaced(tmp_path) -> None:
    config, folder, _ = _world(tmp_path)
    burn, other = burn_all_day(DAY), burn_all_day(DAY, LOW)
    outcome, text, sender = _run(config, folder, burn, live=True, burn_all=True)
    assert outcome == DF.DAY_OK and sender.sent == 1 and "evidence written:" in text
    assert sender.on_disk_at_send == [f"day-{DAY}.lock", f"evidence-{DAY}.json"]  # burn-all: no sent record, as before
    stored = (folder / f"evidence-{DAY}.json").read_bytes()
    for live in (True, False):
        outcome, text, sender = _run(config, folder, other, live=live, burn_all=True)
        assert outcome == DF.DAY_REFUSED and "never replaced" in text and sender.sent == 0
        assert (folder / f"evidence-{DAY}.json").read_bytes() == stored
    outcome, text, sender = _run(config, folder, burn, live=True, burn_all=True)  # the same day again: kept, sent again
    assert outcome == DF.DAY_OK and "evidence kept" in text and sender.sent == 1


def test_f3_a_live_day_with_an_empty_row_is_recorded_and_a_dry_one_is_not(tmp_path) -> None:
    config, folder, scratch = _world(tmp_path)
    evidence = earned_day(DAY, P)
    outcome, text, sender = _run(config, folder, evidence, live=False, vector=None)
    assert outcome == DF.DAY_OK and "the row is empty" in text and not folder.exists() and (scratch / f"evidence-{DAY}.json").exists()
    outcome, text, sender = _run(config, folder, evidence, live=True, vector=None)
    assert outcome == DF.DAY_OK and sender.sent == 0 and (folder / f"evidence-{DAY}.json").exists()
    assert not (folder / f"sent-{DAY}.json").exists()


def test_f3_the_dry_run_folder_is_never_the_evidence_folder(tmp_path) -> None:
    config, folder, scratch = _world(tmp_path)
    assert DF._dry_run_folder(config) == scratch != folder
    assert DF._lock_folder(config, folder, True) == folder and DF._lock_folder(config, folder, False) == scratch
    (tmp_path / "data").mkdir()
    folder.mkdir()
    scratch.symlink_to(folder, target_is_directory=True)  # a dry-run folder that points into the evidence folder
    with pytest.raises(DF.RoaError, match="a dry run never writes there"):
        DF._dry_run_folder(config)
    with pytest.raises(DF.RoaError, match="a live run has no dry-run folder"):
        DF._finish_day(io.StringIO(), day=DAY, live=True, burn_all=False, folder=folder, scratch=tmp_path / "x", evidence={}, carried=None,
                       notes=(), vector=None, burn_failures=[], make_sender=lambda: None)  # fmt: skip


def test_f3_the_carried_activities_follow_the_evidence(tmp_path) -> None:
    config, folder, scratch = _world(tmp_path)
    evidence, carried = earned_day(DAY, P), {"hotkey-1": {"bond_filled_units": 5}}
    out = io.StringIO()
    args = dict(day=DAY, burn_all=False, folder=folder, evidence=evidence, carried=carried, notes=("a note",),
                vector=SimpleNamespace(uids=[9], sha256="ee" * 32), burn_failures=[])  # fmt: skip
    assert DF._finish_day(out, live=False, scratch=scratch, make_sender=lambda: _Sender(folder), **args) == DF.DAY_OK
    assert json.loads((scratch / f"activities-next-{DAY}.json").read_text()) == carried and not folder.exists()
    assert "note: a note" in out.getvalue()
    folder.mkdir(parents=True)
    assert DF._finish_day(out, live=True, scratch=None, make_sender=lambda: _Sender(folder), **args) == DF.DAY_OK
    assert json.loads((folder / f"activities-next-{DAY}.json").read_text()) == carried


# ---------------------------------------------------------------- F4: the owner-ruled switch is the reader's


def _stating_approval(day: str = DAY) -> dict:
    """An evidence file that states the approval of the vetted-buyer rule itself (no vetted record in
    it: the line alone). A reader whose network parameters do not carry the approval must refuse it."""
    stating = earned_day(day, P)
    stating["inputs"]["vetted_rule_approved"] = True
    return stating


def test_f4_a_rebuild_takes_the_switch_from_the_reader_never_from_the_file() -> None:
    honest, stating = earned_day(DAY, P), _stating_approval()
    assert "vetted_rule_approved" not in honest["inputs"]
    assert PL.inputs_from_evidence(stating).vetted_rule_approved is True  # what the FILE says
    with pytest.raises(PL.EvidenceError, match="never from an evidence file"):
        PL.rebuild(stating)  # default: the reader names no approval
    for not_true in (False, None, 1, "true"):
        with pytest.raises(PL.EvidenceError, match="never from an evidence file"):
            PL.rebuild(stating, vetted_rule_approved=not_true)
    assert PL.rebuild(stating, vetted_rule_approved=True).evidence == stating  # the reader's network carries it
    # a file that does not state it rebuilds the same under either reader: the switch grants, it never adds
    assert PL.rebuild(honest).evidence == PL.rebuild(honest, vetted_rule_approved=True).evidence == honest
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(dict(honest, inputs=dict(honest["inputs"], vetted_rule_approved=False)), vetted_rule_approved=True)  # one form only
    with pytest.raises(PL.EvidenceError, match="true or false"):
        PL.rebuild(dict(honest, inputs=dict(honest["inputs"], vetted_rule_approved="yes")), vetted_rule_approved=True)


def test_f4_the_weekly_jobs_and_the_welfare_vote_pass_the_readers_switch() -> None:
    stating = _stating_approval()
    with pytest.raises(W.WeeklyError, match="does not rebuild.*never from an evidence file"):
        W.burn_week([stating], {DAY: 1000}, 0, "B", DAY)
    with pytest.raises(W.WeeklyError, match="does not rebuild"):
        W._checked([stating], DAY)
    assert [item["day"] for item in W._checked([stating], DAY, None, None, True)] == [DAY]
    month = earned_month(MONTH_START)
    spot = _index(month, DAY)
    month[spot] = stating
    with pytest.raises(WF.WelfareError, match="does not rebuild.*never from an evidence file"):
        WV.linked_cap(P, month, funded_month_start=MONTH_START)
    assert WV.linked_cap(P, month, funded_month_start=MONTH_START, vetted_rule_approved=True) == WF8


def test_f4_the_network_file_is_where_the_switch_lives() -> None:
    from roa.economy import networks as NW

    assert NW._OPTIONAL_FIELDS["vetted_record_rule_approved"] is False
    # Rail F rebase FIX 3 (test-expectation change): Rail F 7 adds keyword-only rebuild params, all None by default
    assert all(v is None for v in (PL.rebuild.__kwdefaults__ or {}).values()) and PL.rebuild.__defaults__[-1] is False  # off unless the reader turns it on
