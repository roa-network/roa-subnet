"""Judges v15r4 (audit V15R3 of v15r3, and three owner rulings that v15r3 did not yet encode).

G1a. (Owner ruling.) An appeal filed at EXACTLY the 72-hour mark is LATE: the deadline instant itself is out
     of time. v15r3 took it (live and in replay) and held the job one second longer. v15r4: one rule for the live
     call and for replay (strictly less than 72 hours), and the job is settled from the 72-hour mark on.
G1b. (Owner ruling.) A verdict recovered at a restart has its 72 hours from the notice to both parties
     (an owner ruling). When that window would run PAST the appeal cutoff - the refusal filing + 168 hours -
     the late notice opens no window: the job is HELD for a person to decide. No payout, no refund, no appeal
     while it is held; replay refuses a journal that pays, refunds or reopens it. v15r3 had no cutoff: a notice
     recorded late opened a fresh 72 hours and the job was then paid.
BASE. (Owner ruling.) The notice is the ONLY base of a recovered verdict's window. v15r3 still carried
     two other values and a constant to choose; replay took what the latest of three times allowed.
L1.  (Audit V15R2 review NEW-L1.) fix_judge_round kept the round in memory when its Desk save failed.

Real files and real restarts, with the helpers of test_judges_v15r3.py / test_judges_v15_s1c.py. This file runs
with the REAL rules (V15R3_RULES: conftest's seam for the older files is off here), and one test proves the hold
for a person is not behind that seam at all.

Two kinds of test, told apart by name:
- a test NOT named test_v15r4_keep_* fails on the v15r3 market code, on what the code DOES. The few that can only
  fail on a missing name say so in their docstring (a parametrized test may have single cases v15r3 passes: said
  in its docstring too);
- test_v15r4_keep_* guard what v15r3 already did and must keep doing. They are no must-fail evidence."""

from __future__ import annotations

import inspect
import json
import types

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r3 as r3
from _eco_util import H, NETUID
from roa.economy import market as M
from roa.economy import params as P  # FIX-I: the published quality gate (NC-F4 refusal helper)
from roa.economy import signed as S

V15R3_RULES = True  # conftest: this file runs with the real appeal hold and the real derived round

end_every_process = s1c.end_every_process  # no lock is left held after a test of this file either
T1 = r3.T1                           # 2026-11-17T00:00:00Z: job k is delivered here and its verdict is given here
LAST = "2026-11-19T23:59:59Z"        # the last second of the appeal window of a verdict at T1
MARK = "2026-11-20T00:00:00Z"        # T1 + 72 hours exactly: late for an appeal, and the job is settled from here
CUTOFF = "2026-11-24T00:00:00Z"      # T1 + 168 hours: the appeal cutoff of job k (no refusal: from its delivery)
ON_TIME = "2026-11-21T00:00:00Z"     # a notice whose 72 hours end exactly AT the cutoff (not past it)
TOO_LATE = "2026-11-21T00:00:01Z"    # one second later: its 72 hours would run one second past the cutoff
WINDOW = "this job's verdict can still be appealed: it is settled only when its 72 hour appeal window has closed"
CLOSED = "the appeal window \\(72 hours after the judges' verdict\\) is closed"
WAS_CLOSED = "the appeal window \\(72 hours after the judges' verdict\\) was closed"
NOT_STARTED = ("this job's verdict was recovered at a restart and its parties are not recorded as told yet: its 72 hour "
               "appeal window has not started")
HELD = "this job is HELD for a person to decide"


def _awaiting_note(job_id, cutoff):
    """v15r5 (audit V15R4 review L1): what every start says of a recovered verdict with no notice that a notice now would hold."""
    return (f"job {job_id}: recovered verdict with NO notice yet; a notice recorded now would run past its appeal cutoff "
            f"({cutoff}): it will be HELD for a person (awaiting_notice_past_cutoff)")


QUALITY_GATE = P.QUALITY_GATE_PUBLISHED_BP  # FIX-I: a mark below it refuses the delivery


def _held_note(job_id, notice, cutoff):
    return (f"job {job_id}: HELD for a person to decide: the 72 hours from the notice of its recovered verdict ({notice}) "
            f"would run past its appeal cutoff ({cutoff}); it is neither paid nor refunded and no appeal of it is taken "
            "(held_for_person)")


def _recovered(tmp_path, monkeypatch, boot_at, mark=9000, refuse=None):
    """Job k (checked by the judges, delivered at T1): its first verdict (at T1) reached the Desk file and never the
    journal; the process died; a new one starts at boot_at and records the verdict as recovered.
    FIX-I (an owner ruling, NC-F4): a REFUSING verdict (mark below the published quality gate) is built on a payer's
    REFUSAL (the dispute path), as these tests meant it: after a full acceptance the payer's key pays whatever the mark
    (an owner ruling b / an owner ruling / D-3, unchanged). refuse=None: refused when the mark is below the gate."""
    if refuse is None:
        refuse = mark < QUALITY_GATE
    host, w = r3._judged(tmp_path, refuse=("k",) if refuse else ())
    r3._between_the_files(monkeypatch, lambda: w.market.verdict("k", mark, M.METHOD_JUDGES, H))
    return host, host.boot(boot_at)


def _late_notice(tmp_path, monkeypatch, mark=9000):
    """Job k, recovered at TOO_LATE, and both parties recorded as told at that same time."""
    host, w = _recovered(tmp_path, monkeypatch, TOO_LATE, mark)
    w.market.record_verdict_notice("k")
    return host, w


def _refused_recovered(tmp_path, monkeypatch, answer, boot_at):
    """Job j: checked by its buyer, delivered at the bid close (2026-11-16T12:00:00Z). At T1 it goes to the judges
    (a dispute, a part acceptance or a refusal: the refusal filing). The judges' verdict six hours later reaches
    the Desk file and never the journal; a new process starts at boot_at."""
    host, w = r3._delivered(tmp_path)
    m = w.market
    if answer == "dispute":
        m.dispute(w.dispute_record("bob", "j"))
    else:
        m.accept(w.acceptance("ann", "j", 5000 if answer == "part acceptance" else 0))
    w.clock.now = "2026-11-17T06:00:00Z"
    r3._between_the_files(monkeypatch, lambda: m.verdict("j", 9000, M.METHOD_JUDGES, H))
    return host, host.boot(boot_at)


# ================================================================ G1a: exactly 72 hours is late

def test_v15r4_g1a_an_appeal_at_exactly_72_hours_is_late_and_the_job_is_settled_from_that_instant(tmp_path):
    host, w = r3._judged(tmp_path, "k2", "k3")
    m = w.market
    for job_id, mark in (("k", 9000), ("k2", 9000), ("k3", 3000)):
        m.verdict(job_id, mark, M.METHOD_JUDGES, H)
    head = w.ledger.head_hash()
    w.clock.now = LAST
    for job_id in ("k", "k3"):  # one second before the mark: still held (a pass and a fail alike)
        with pytest.raises(M.MarketError, match=WINDOW + " \\(at 2026-11-20T00:00:00Z\\)"):
            m.settle(job_id)
    assert w.ledger.head_hash() == head
    m.mark_appeal("k2")  # the last second of the window: taken
    w = host.restart(w, LAST)
    m = w.market
    assert m.status("k2") == M.STATUS_REVIEW
    w.clock.now = MARK  # EXACTLY 72 hours after the verdict
    for job_id in ("k", "k3"):
        with pytest.raises(M.MarketError, match=CLOSED):
            m.mark_appeal(job_id)
    assert m.settle("k") is not None and m.settle("k3") is not None  # settled AT the mark  # FIX-F (an owner ruling two keys, an owner ruling): the payer accepted in full; a refusing mark is the quality only: paid
    final = host.restart(w, MARK)
    assert [final.market.status(job_id) for job_id in ("k", "k2", "k3")] == [M.STATUS_SETTLED, M.STATUS_REVIEW, M.STATUS_SETTLED]


@pytest.mark.parametrize("appeal_utc, taken", [(LAST, True), (MARK, False), ("2026-11-20T00:00:01Z", False)])
def test_v15r4_g1a_replay_checks_the_same_boundary(tmp_path, monkeypatch, appeal_utc, taken):
    """The reopen record a start writes again from the Desk file's persisted appeal time goes through replay's own
    check. (v15r3 fails the case of exactly 72 hours; it passes the other two.)"""
    host, w = r3._judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T01:00:00Z"
    r3._between_the_files(monkeypatch, lambda: m.mark_appeal("k"))
    crashed = host.files()
    raw = json.loads(crashed[1])
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = appeal_utc
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    if taken:
        assert host.boot("2026-11-20T02:00:00Z").market.status("k") == M.STATUS_REVIEW
    else:
        host.refused(WAS_CLOSED)


def _job(**over):
    """A job as the rule functions read it (they are static: they read the job's fields and nothing else)."""
    # v15r5 (an owner ruling, JH1): a job carries its person's decision (hold_outcome); the hold rule reads it
    fields = dict(status=M.STATUS_ACCEPTED, method=M.METHOD_JUDGES, appealed=False, verdict_utc=T1,
                  verdict_recovered_utc=None, verdict_notice_utc=None, delivered_utc=T1, refusal_utc=None,
                  hold_outcome=None)
    fields.update(over)
    return types.SimpleNamespace(**fields)


def test_v15r4_the_one_appeal_rule_the_cutoff_and_the_hold_to_the_second():
    """(Reads the new names _appeal_in_time, _appeal_cutoff, _held_for_person: on v15r3 it fails on those names.)"""
    rule, base = M.Marketplace._appeal_in_time, M.Marketplace._appeal_base
    cutoff, held = M.Marketplace._appeal_cutoff, M.Marketplace._held_for_person
    # a verdict the parties saw: [verdict, verdict + 72 h)
    seen = _job()
    assert [rule(seen, when) for when in ("2026-11-16T23:59:59Z", T1, LAST, MARK)] == [False, True, True, False]
    assert base(seen) == T1 and held(seen) is False
    # recovered, nobody told yet: not started, so not closed - up to the cutoff, and not AT it
    waiting = _job(verdict_recovered_utc="2026-11-18T00:00:00Z")
    assert base(waiting) is None and held(waiting) is False
    assert [rule(waiting, when) for when in ("2026-11-16T23:59:59Z", T1, "2026-11-23T23:59:59Z", CUTOFF)] == [False, True, True, False]
    # recovered and told: [notice, notice + 72 h). The time of the restart is no base
    # v15r5d (audit V15R5C review Low; CHANGED by design): an appeal dated BEFORE the notice is not in time (v15r4 to
    # v15r5c took [verdict, notice + 72 h): the first case here was True); AT the notice it is
    told = _job(verdict_recovered_utc="2026-11-18T00:00:00Z", verdict_notice_utc="2026-11-18T01:00:00Z")
    assert base(told) == "2026-11-18T01:00:00Z"
    assert [rule(told, when) for when in (T1, "2026-11-18T00:59:59Z", "2026-11-18T01:00:00Z", "2026-11-21T00:59:59Z",
                                          "2026-11-21T01:00:00Z")] == [False, False, True, True, False]
    odd = _job(verdict_recovered_utc="2026-11-19T00:00:00Z", verdict_notice_utc="2026-11-18T00:00:00Z")  # (a clock that went back)
    assert base(odd) == "2026-11-18T00:00:00Z" and rule(odd, "2026-11-21T00:00:00Z") is False
    # the cutoff: the refusal filing + 168 h; the typed filing time counts only between the delivery and the verdict
    assert cutoff(seen) == CUTOFF  # no refusal: from the Desk's receipt of the delivery
    early = dict(delivered_utc="2026-11-16T12:00:00Z")
    assert cutoff(_job(**early)) == "2026-11-23T12:00:00Z"
    assert cutoff(_job(**early, refusal_utc="2026-11-16T18:00:00Z")) == "2026-11-23T18:00:00Z"
    assert cutoff(_job(**early, refusal_utc="2020-01-01T00:00:00Z")) == "2026-11-23T12:00:00Z"  # typed before the delivery
    assert cutoff(_job(**early, refusal_utc="2027-01-01T00:00:00Z")) == CUTOFF                  # typed after the verdict
    assert cutoff(_job(delivered_utc=None)) is None and cutoff(_job(verdict_utc=None)) is None
    # the hold: only a recovered, told, standing first verdict of the judges whose 72 hours run PAST the cutoff
    assert held(_job(verdict_recovered_utc=ON_TIME, verdict_notice_utc=ON_TIME)) is False  # ends exactly AT the cutoff
    late = dict(verdict_recovered_utc=ON_TIME, verdict_notice_utc=TOO_LATE)
    assert held(_job(**late)) is True
    for other in (dict(appealed=True), dict(method=M.METHOD_PROGRAM), dict(status=M.STATUS_REVIEW),
                  dict(status=M.STATUS_SETTLED), dict(verdict_notice_utc=None), dict(verdict_recovered_utc=None),
                  dict(hold_outcome=M.HOLD_PAY)):  # v15r5 (JH1): a decided job is no longer held
        assert held(_job(**{**late, **other})) is False, other
    assert rule(_job(**late), TOO_LATE) is True  # the window rule alone would take it: mark_appeal asks the hold first
    # no cutoff can be worked out: fail closed (held; no appeal in time)
    assert held(_job(**late, delivered_utc=None)) is True
    assert rule(_job(verdict_recovered_utc=T1, delivered_utc=None), T1) is False
    # none of it reads a clock, the environment or a setting
    source = "".join(inspect.getsource(call) for call in (rule, base, cutoff, held, M.Marketplace._hold_for_appeal))
    assert "environ" not in source and "getenv" not in source and "_clock" not in source


# ================================================================ BASE: the notice and nothing else

def test_v15r4_base_the_notice_is_the_only_base_and_nothing_chooses_another(tmp_path, monkeypatch):
    """Owner ruling. (On v15r3 this fails on its first lines: the setting and its three values exist.)"""
    assert not hasattr(M, "RECOVERED_VERDICT_APPEAL_BASE") and not hasattr(M, "RECOVERED_VERDICT_APPEAL_BASES")
    assert "RECOVERED_VERDICT_APPEAL" not in inspect.getsource(M)
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-18T00:00:00Z")  # recovered 24 hours after its verdict
    m = w.market
    head = w.ledger.head_hash()
    # 72 hours after the verdict, and 72 hours after the restart: neither starts or ends anything
    for now in ("2026-11-20T00:00:01Z", "2026-11-21T00:00:01Z"):
        w.clock.now = now
        with pytest.raises(M.MarketError, match=NOT_STARTED):
            m.settle("k")
        # v15r5 (audit V15R4 review-2; CHANGED by design): no appeal of a recovered verdict before its notice is
        # recorded (v15r4 took it here: "not started, so not closed"); the refused appeal is not used up
        with pytest.raises(M.MarketError, match="not recorded as told yet"):
            m.mark_appeal("k")
    assert w.ledger.head_hash() == head and not m._jobs["k"].appealed
    before = host.files()
    # v15r5 (audit V15R4 review L1; CHANGED by design): a start names a recovered verdict with no notice that a notice
    # now would hold, so this is a boot with its one note (Host.restart wants no note at all)
    new = host.boot("2026-11-21T01:00:00Z")
    assert new.market.status("k") == M.STATUS_ACCEPTED and not new.market._jobs["k"].appealed
    assert new.market.replay_notes() == [_awaiting_note("k", CUTOFF)] and host.files() == before


def test_v15r4_base_replay_counts_the_window_of_a_recovered_verdict_from_its_notice_and_from_nothing_else(tmp_path):
    """v15r3's replay took an appeal that the LATEST of three times allowed (the verdict, the recovered record, the
    notice). First journal: the recovered record is later than the notice (a Desk whose clock went back): the appeal
    is 84 hours after the notice and 60 hours after the recovered record. v15r3 started on this journal.
    v15r5 (audit V15R4 review-2; CHANGED by design): replay now refuses that journal one record earlier, at the notice
    dated before its recovery (v15r4 refused it at the appeal). Second journal: the same appeal with the recovered
    record at the notice's time is still refused as out of the window that runs from the notice."""
    host, w = r3._judged(tmp_path)
    m = w.market
    sha = S.parse(m.verdict("k", 9000, M.METHOD_JUDGES, H)).payload_sha256
    desk = m.desk_address
    m.close()
    ledger, desk_file, _journal = host.files()
    about = {"netuid": NETUID, "job_id": "k", "validator": desk}
    notice = dict(about, schema=M.VERDICT_NOTICE_SCHEMA, verdict_sha256=sha, notice_utc="2026-11-18T00:00:00Z")
    reopen = dict(about, schema=M.APPEAL_REOPEN_SCHEMA, appeal_utc="2026-11-21T12:00:00Z")
    key = w.keys["desk"]
    written = [unit["records"] for unit in host.units()]
    raw = json.loads(desk_file)
    raw.pop(M.JOURNAL_HEAD_KEY, None)
    for recovered_utc, refusal in (("2026-11-19T00:00:00Z", "the notice is dated before the recovery or the verdict"),
                                   ("2026-11-18T00:00:00Z", WAS_CLOSED)):
        recovered = dict(about, schema=M.VERDICT_RECOVERED_SCHEMA, verdict_sha256=sha, recovered_utc=recovered_utc)
        units = list(written)
        units.append([S.seal(recovered, S.DOMAIN_VERDICT, key).to_dict(), S.seal(notice, S.DOMAIN_VERDICT, key).to_dict()])
        units.append([S.seal(reopen, S.DOMAIN_APPEAL, key).to_dict()])
        host.files(ledger, json.dumps(raw).encode(), s1c._chain(units))
        host.refused(refusal)


# ================================================================ G1b: the appeal cutoff and the hold for a person

@pytest.mark.parametrize("mark", [9000, 3000])
def test_v15r4_g1b_a_late_notice_opens_no_window_the_job_is_held_for_a_person(tmp_path, monkeypatch, mark):
    """The audit's finding: v15r3 opened a fresh 72 hours at a notice recorded late, and then paid (mark 9000) or
    refunded (mark 3000). Now: neither, at any time, in this process or the next."""
    host, w = _recovered(tmp_path, monkeypatch, TOO_LATE, mark)
    m = w.market
    head = w.ledger.head_hash()
    with pytest.raises(M.MarketError, match=NOT_STARTED):
        m.settle("k")
    notice = S.open_signed(m.record_verdict_notice("k"), S.DOMAIN_VERDICT, signer=m.desk_address)
    assert notice["notice_utc"] == TOO_LATE  # the notice itself IS recorded: the parties were told
    units = len(host.units())
    # at the notice, at the end of the 72 hours it did not open, long after: nothing is paid, refunded or reopened
    for now in (TOO_LATE, "2026-11-24T00:00:01Z", "2026-11-24T00:00:02Z", "2026-12-30T00:00:00Z"):
        w.clock.now = now
        with pytest.raises(M.MarketError, match=HELD) as caught:
            m.settle("k")
        assert not isinstance(caught.value, M.MarketStopped) and "neither paid nor refunded" in str(caught.value)
        with pytest.raises(M.MarketError, match=HELD):
            m.mark_appeal("k")
    job = m._jobs["k"]
    assert w.ledger.head_hash() == head and len(host.units()) == units and m.settled_jobs() == []
    assert m.status("k") == M.STATUS_ACCEPTED and not job.appealed and m.verdict_notices_due() == []
    listed = [{"job_id": "k", "poster": w.addr("ann"), "supplier": job.supplier, "verdict_sha256": job.verdict_sha256,
               # FIX-F (an owner ruling two keys) / FIX-I (an owner ruling NC-F4): the 9000 case is the payer's full acceptance; the
               # 3000 case is built on the payer's refusal, so the refusing verdict's share (nothing) stands
               "verdict_utc": T1, "accept_bp": 10000 if mark >= QUALITY_GATE else 0, "quality_bp": mark, "recovered_utc": TOO_LATE,
               "notice_utc": TOO_LATE, "appeal_cutoff_utc": CUTOFF}]
    assert m.held_for_person() == listed
    with pytest.raises(M.MarketError, match="already recorded \\(once\\)"):
        m.record_verdict_notice("k")  # a second notice cannot move the window either
    # the next start: the same hold, from the journal alone, and it says so
    before = host.files()
    new = host.boot("2026-12-30T01:00:00Z")
    assert new.market.replay_notes() == [_held_note("k", TOO_LATE, CUTOFF)] and host.files() == before
    assert new.market.held_for_person() == listed
    for call in (new.market.settle, new.market.mark_appeal):
        with pytest.raises(M.MarketError, match=HELD):
            call("k")
    assert new.ledger.head_hash() == head and new.market.settled_jobs() == [] and host.files() == before


def test_v15r4_g1b_a_window_that_ends_exactly_at_the_cutoff_does_not_run_past_it(tmp_path, monkeypatch):
    host, w = _recovered(tmp_path, monkeypatch, ON_TIME)
    m = w.market
    m.record_verdict_notice("k")
    w.clock.now = "2026-11-23T23:59:59Z"
    with pytest.raises(M.MarketError, match=WINDOW + " \\(at 2026-11-24T00:00:00Z\\)"):
        m.settle("k")
    assert m.held_for_person() == [] and m._appeal_cutoff(m._jobs["k"]) == CUTOFF
    w = host.restart(w, CUTOFF)
    with pytest.raises(M.MarketError, match=CLOSED):
        w.market.mark_appeal("k")
    assert w.market.settle("k") is not None
    host.restart(w, "2026-11-24T01:00:00Z")


@pytest.mark.parametrize("answer", ["dispute", "part acceptance", "refusal"])
def test_v15r4_g1b_the_cutoff_counts_from_the_refusal_filing(tmp_path, monkeypatch, answer):
    """Job j was delivered at 2026-11-16T12:00:00Z and refused at T1: its cutoff is T1 + 168 hours, not the
    delivery + 168 hours. A notice at 2026-11-20T18:00:00Z has its 72 hours end between the two: no hold."""
    host, w = _refused_recovered(tmp_path, monkeypatch, answer, "2026-11-20T18:00:00Z")
    m = w.market
    m.record_verdict_notice("j")
    w.clock.now = "2026-11-23T17:59:59Z"
    with pytest.raises(M.MarketError, match=WINDOW + " \\(at 2026-11-23T18:00:00Z\\)"):
        m.settle("j")
    job = m._jobs["j"]
    assert (job.delivered_utc, job.refusal_utc, m._appeal_cutoff(job)) == (r3.CLOSE, T1, CUTOFF)
    assert m.held_for_person() == []
    w = host.restart(w, "2026-11-23T18:00:00Z")
    assert w.market._jobs["j"].refusal_utc == T1  # replay reads the same filing time from the signed record
    assert w.market.settle("j") is not None


def test_v15r4_g1b_a_refused_job_whose_notice_is_late_is_held_too(tmp_path, monkeypatch):
    host, w = _refused_recovered(tmp_path, monkeypatch, "dispute", TOO_LATE)
    m = w.market
    m.record_verdict_notice("j")
    head = w.ledger.head_hash()
    w.clock.now = "2026-11-25T00:00:00Z"
    with pytest.raises(M.MarketError, match=HELD):
        m.settle("j")
    assert [item["job_id"] for item in m.held_for_person()] == ["j"] and w.ledger.head_hash() == head
    new = host.boot("2026-11-25T01:00:00Z")
    assert new.market.replay_notes() == [_held_note("j", TOO_LATE, CUTOFF)]
    with pytest.raises(M.MarketError, match=HELD):
        new.market.settle("j")


# FIX-F (release merge 27 Nov; DEFS ANSWER_SKEW_SECONDS = 600): the merged intake refuses a typed dispute time more than
# 600 s from the market time, so a time before the delivery or after the verdict never reaches the cutoff any more
# (the stronger rule). Each case: the far time is refused with nothing changed; the time at the edge of the skew on
# the same side is taken and the cutoff counts from it (the judges' bound still holds: delivery <= filed <= verdict)
@pytest.mark.parametrize("typed, cutoff", [("2026-11-16T23:50:01Z", "2026-11-23T23:50:01Z"),   # far: before the delivery
                                           ("2026-11-17T00:09:59Z", "2026-11-24T00:09:59Z")])  # far: after the verdict
def test_v15r4_g1b_a_typed_filing_time_counts_only_between_the_delivery_and_the_verdict(tmp_path, typed, cutoff):
    """The party types the time of its dispute. It cannot move the cutoff before the Desk's receipt of the delivery
    + 168 hours or past the verdict + 168 hours. (Reads the new names: on v15r3 it fails on those names.)"""
    host, w = r3._delivered(tmp_path)
    m = w.market
    far = "2020-01-01T00:00:00Z" if typed < w.clock.now else "2027-01-01T00:00:00Z"
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "j", "by": w.addr("bob"), "reason_sha256": H,
              "dispute_utc": far}
    units = len(host.units())
    with pytest.raises(M.MarketError, match="dispute_utc is too far from the market time"):
        m.dispute(S.seal(record, S.DOMAIN_DISPUTE, w.keys["bob"]).to_dict())
    assert m.status("j") == M.STATUS_DELIVERED and len(host.units()) == units
    record["dispute_utc"] = typed
    m.dispute(S.seal(record, S.DOMAIN_DISPUTE, w.keys["bob"]).to_dict())
    w.clock.now = "2026-11-17T06:00:00Z"
    m.verdict("j", 9000, M.METHOD_JUDGES, H)
    assert m._jobs["j"].refusal_utc == typed and m._appeal_cutoff(m._jobs["j"]) == cutoff
    w = host.restart(w, "2026-11-17T07:00:00Z")
    assert w.market._jobs["j"].refusal_utc == typed and w.market._appeal_cutoff(w.market._jobs["j"]) == cutoff


@pytest.mark.parametrize("when, taken", [("2026-11-23T23:59:59Z", True), (CUTOFF, False), ("2026-11-30T00:00:00Z", False)])
def test_v15r4_g1b_before_its_notice_a_recovered_verdict_is_appealed_only_before_the_cutoff(tmp_path, monkeypatch, when, taken):
    """Nobody was told: the window has not started, so it cannot have closed - but no appeal is in time at or after
    the appeal cutoff. (v15r3 took all three; it fails the two refused cases.)"""
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    m = w.market
    w.clock.now = when
    # v15r5 (audit V15R4 review): no appeal before the notice to both parties; the refused appeal is not used up
    with pytest.raises(M.MarketError, match="not recorded as told yet"):
        m.mark_appeal("k")
    with pytest.raises(M.MarketError, match=NOT_STARTED):
        m.settle("k")
    before = host.files()
    # v15r5 (audit V15R4 review L1; CHANGED by design): at each of these times a notice would be held, and every start
    # says so: a boot with that one note (Host.restart wants no note at all); no file is changed
    new = host.boot(when)
    assert new.market.status("k") == M.STATUS_ACCEPTED and not new.market._jobs["k"].appealed
    assert new.market.replay_notes() == [_awaiting_note("k", CUTOFF)] and host.files() == before


@pytest.mark.parametrize("step", ["payment", "refund", "appeal"])
def test_v15r4_g1b_replay_refuses_a_journal_that_pays_refunds_or_reopens_a_held_job(tmp_path, monkeypatch, step):
    """A market WITHOUT the hold (what v15r3 was) pays, refunds or reopens the job after its late notice. The start
    on that journal stops: no live path of v15r4 writes such a record, so a person must review."""
    host, w = _late_notice(tmp_path, monkeypatch, 3000 if step == "refund" else 9000)
    m = w.market
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_held_for_person", classmethod(lambda cls, job: False), raising=False)
        if step == "appeal":
            w.clock.now = "2026-11-22T00:00:00Z"  # inside the 72 hours the late notice did not open
            m.mark_appeal("k")
        else:
            w.clock.now = "2026-11-24T00:00:02Z"  # after them
            # FIX-I (an owner ruling, NC-F4): the "refund" case is built on the payer's REFUSAL (_recovered), so
            # with the hold off the refusing verdict REFUNDS the job again, as this test meant; "payment" pays
            assert (m.settle("k") is None) == (step == "refund")
    text = host.refused(HELD)
    assert "replay STOPPED at" in text and "a person must review" in text


def test_v15r4_g1b_the_hold_for_a_person_is_not_behind_the_seam_of_the_older_test_files(tmp_path, monkeypatch):
    """conftest puts the 72-hour settle hold aside for the older test files (_hold_for_appeal does nothing there).
    The hold for a person is settle()'s own check: it holds with that seam on, too."""
    host, w = _late_notice(tmp_path, monkeypatch)
    assert V15R3_RULES is True
    monkeypatch.setattr(M.Marketplace, "_hold_for_appeal", lambda self, job, now: None)  # exactly what the seam does
    head = w.ledger.head_hash()
    w.clock.now = "2026-12-01T00:00:00Z"
    with pytest.raises(M.MarketError, match=HELD):
        w.market.settle("k")
    assert w.ledger.head_hash() == head and w.market.settled_jobs() == []


def test_v15r4_keep_a_verdict_the_parties_saw_has_no_cutoff_and_no_hold(tmp_path):
    """The cutoff and the hold are about RECOVERED verdicts only. A verdict made 100 hours after the delivery, in a
    process that stayed up, has its plain 72 hours (they end 4 hours past delivery + 168 hours)."""
    # FIX-O (merged rules): the payer's key turns at T1 (FIX-B, two keys an owner ruling) and the DEFS due-time rule (fix3:
    # a mark at or after key + VERDICT_DUE_HOURS = 24 h is refused) applies to every verdict. The judges' 100-hour
    # verdict is therefore refused live in the merged build (a stricter, earlier rule). The keep
    # is rebuilt on the LATEST verdict the merged rules allow (key + 23 h); its plain 72 hours still run in full, with
    # no cutoff and no hold. (Under the merged rules a verdict the parties saw always ends its 72 h before delivery +
    # 168 h, so the 'past delivery + 168 h' half of the judges' case can no longer arise: OWNER CALL in MERGE-NOTES.)
    host, w = r3._judged(tmp_path)
    m = w.market
    w.clock.now = "2026-11-17T23:00:00Z"  # T1 + 23 hours: inside the due time
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-20T22:59:59Z"  # inside verdict + 72 hours
    with pytest.raises(M.MarketError, match="can still be appealed"):
        m.settle("k")
    assert m.held_for_person() == []  # no hold for a verdict the parties saw
    m.mark_appeal("k")
    assert m.status("k") == M.STATUS_REVIEW and m.verdict_notices_due() == []
    host.restart(w, "2026-11-20T23:00:00Z")


# ================================================================ L1: fix_judge_round and a failed save

@pytest.mark.parametrize("record", ["no judging record yet", "a judging record without a round"])
def test_v15r4_l1_a_judging_round_whose_save_failed_is_not_kept_in_memory(tmp_path, monkeypatch, record):
    """Audit V15R2 review NEW-L1: v15r3 raised the save's error and went on serving the unsaved round from memory;
    a start before the next save came back with no round."""
    if record == "no judging record yet":
        host, w = r3._judged(tmp_path, fix=False)
        job_id = "k"
    else:
        host, w = r3._delivered(tmp_path)
        job_id = "j"
        w.market.dispute(w.dispute_record("bob", "j"))  # the dispute writes the job's judging record (no round in it)
    m = w.market
    job = m._jobs[job_id]
    lanes = json.loads(json.dumps(m._job_lanes))
    assert (job_id in lanes) == (record != "no judging record yet") and job.judge_round is None
    files = host.files()

    def no_disk(self):
        raise M.MarketError("the Desk counter file cannot be written: TEST")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", no_disk)
        with pytest.raises(M.MarketError, match="cannot be written: TEST"):
            m.fix_judge_round(job_id)
    assert job.judge_round is None and m._job_lanes == lanes and m.judge_fields(job_id)["drand_round"] is None
    assert host.files() == files
    w = host.restart(w, T1)  # the files and the memory tell one story
    assert w.market._jobs[job_id].judge_round is None
    assert w.market.fix_judge_round(job_id) == r3.ROUND  # the round was not used up
    w = host.restart(w, T1)
    assert w.market._jobs[job_id].judge_round == r3.ROUND
