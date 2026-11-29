"""Judges v15r5d (fix round of audit V15R5C of review, 2026-11-24; an owner ruling an owner ruling an owner ruling an owner ruling).

M1 / review-High. A process that dies between the Desk save and the journal unit of a person's decision loses nothing: the
     signed decision is in the Desk file's pending copy (written with the very save that takes its flags), and the next
     start takes that very record through the checks of a journal record. For pay, refund and reopen. The ordinary
     appeal guard is not weakened: a reopen flag on a held job WITHOUT the signed decision still stops the start.
M2 (an owner ruling). A signed decision is valid for less than 72 hours after its decided_utc, at acceptance: 71:59:59 is
     taken, exactly 72 hours is refused (an owner ruling O-G1a). A restart never measures it against its own clock; the Desk file
     keeps the acceptance time and replay wants the two to tell one story.
L2 / review-M3. 'pay' on a verdict that refuses the delivery is refused (settle() would refund it); a job decided 'pay' is
     never refunded, live or in replay.
review-M2. Replay refuses a journal (or a ledger) that closes a RECOVERED verdict before its notice or before the 72 hours
     from it, and never ends a job from the ledger while the Desk file holds a signed record of it the journal lacks.
review-M4. The person-decision signer is never the Desk's own key, and comes with its key type or not at all.
review-L1. An appeal dated before the notice of a recovered verdict is not in time (0 <= elapsed < 72 hours).
review-L2. The hold text names the real anchor of the cutoff; verdict_notice_kinds() tells the two kinds of notice apart.

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5d_keep_* FAILS on the v15r5c market code (a parametrized test may have single cases that
  v15r5c passes: said in its docstring);
- test_v15r5d_keep_* guard what v15r5c already did and must keep doing. They are no must-fail evidence.
Real files and real restarts, with the helpers of test_judges_v15r5.py / _v15r4.py / _v15r3.py / _v15_s1c.py."""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r3 as r3
import test_judges_v15r4 as r4
import test_judges_v15r5 as r5
from _eco_util import H
from roa.common.keys import signer_key_type
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

V15R3_RULES = True  # conftest: this file runs with the real appeal hold and the real derived round
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file
configured = r5.configured  # every marketplace of a test that asks for it starts with r5.PERSON as its decision signer

TOO_LATE = r4.TOO_LATE  # 2026-11-21T00:00:01Z: the notice of the held job k (and its recovery)
TOO_OLD = "the decision is too old"
PAY_REFUSED = "a pay decision applies only to a verdict that pays the supplier"
RECOVERED_CLOSURE = "but its verdict was recovered at a restart and"
NOTICE = "2026-11-20T02:00:00Z"  # the notice of the not-held recovered job k of the review-M2 / review-L1 tests
NOTICE_END = "2026-11-23T02:00:00Z"  # NOTICE + 72 hours (inside the cutoff 2026-11-24T00:00:00Z)


def _taken_note(outcome):
    return f"job k: the person's signed decision ({outcome}) was taken from the Desk file (the journal did not hold it)"


def _told(tmp_path, monkeypatch, mark=9000):
    """Job k: its first verdict recovered at 2026-11-20T01:00:00Z, both parties recorded as told at NOTICE. Not held."""
    # FIX-I (an owner ruling NC-F4): mark 3000 is built on the payer's REFUSAL (r4._recovered), so the closure is a refund
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z", mark)
    w.clock.now = NOTICE
    w.market.record_verdict_notice("k")
    return host, w


# ================================================================ M1 / review-High: the crash between the two files

@pytest.mark.parametrize("outcome", [M.HOLD_REOPEN, M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5d_m1_a_crash_between_the_desk_save_and_the_journal_never_loses_a_signed_decision(tmp_path, monkeypatch, configured, outcome):
    """v15r5c: a reopen left its flags in the Desk file without the signed decision and the next start STOPPED for good;
    a pay or a refund left nothing at all. Now the start takes the very record the person signed, once."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    envelope = r5._decision("k", m._jobs["k"], outcome)
    units, head = len(host.units()), w.ledger.head_hash()
    r3._between_the_files(monkeypatch, lambda: m.apply_hold_decision(envelope))
    saved = json.loads(host.desk.read_text())
    # the Desk save carried the SIGNED decision (the pending copy) and the acceptance time; the journal took nothing
    assert saved[M.PENDING_KEY]["k"]["payload_sha256"] == envelope["payload_sha256"]
    assert saved[M.PENDING_KEY]["k"]["signer"] == r5.PERSON.ss58_address
    assert saved[M.JOB_LANES_KEY]["k"][M.HOLD_ACCEPTED_KEY] == "2026-11-23T12:30:00Z"
    assert bool(saved[M.JOB_LANES_KEY]["k"].get("appeal_open")) == (outcome == M.HOLD_REOPEN)
    assert len(host.units()) == units
    new = host.boot("2026-11-23T13:00:00Z")  # a cold start from the three files as the crash left them
    nm = new.market
    job = nm._jobs["k"]
    assert job.hold_outcome == outcome and job.hold_decided_utc == r5.DECIDED and nm.held_for_person() == []
    notes = nm.replay_notes()
    assert notes[0] == _taken_note(outcome) and len(notes) == 2 and "appended to it" in notes[1]
    # the journal file holds the person's own envelope now (same payload, same signer: nothing was signed again)
    assert len(host.units()) == units + 1 and host.records() == nm.journal()
    last = S.parse(host.records()[-1])
    assert last.payload_sha256 == envelope["payload_sha256"] and last.signer == r5.PERSON.ss58_address
    assert last.record()["schema"] == M.HOLD_DECISION_SCHEMA
    assert new.ledger.head_hash() == head and nm.settled_jobs() == []  # no money moved
    if outcome == M.HOLD_REOPEN:
        assert nm.status("k") == M.STATUS_REVIEW and job.appealed  # REVIEW, once
        with pytest.raises(M.MarketError, match="already appealed"):
            nm.mark_appeal("k")
        with pytest.raises(M.MarketError):
            nm.settle("k")
    else:
        assert nm.status("k") == M.STATUS_ACCEPTED and not job.appealed
    with pytest.raises(M.MarketError, match=r5.ONCE):
        nm.apply_hold_decision(envelope)  # one-shot, also across the crash
    again = host.restart(new, "2026-11-23T14:00:00Z")  # the journal tells the whole story now: nothing to report
    assert again.market._jobs["k"].hold_outcome == outcome and len(host.units()) == units + 1


def test_v15r5d_m1_a_pending_decision_by_another_key_stops_the_start(tmp_path, monkeypatch, configured):
    """The pending copy is checked like a journal record: a decision in the Desk file that the configured person did not
    sign is not taken. (v15r5c knew no pending decision: it stopped with the text of an unknown pending kind.)"""
    host, w = r5._held(tmp_path, monkeypatch)
    forged = r5._decision("k", w.market._jobs["k"], M.HOLD_PAY, signer=r5.STRANGER)
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.PENDING_KEY] = {"k": forged}
    host.files(ledger, json.dumps(raw).encode(), journal)
    host.refused(r5.WRONG_SIGNER, now="2026-11-23T13:00:00Z")


def test_v15r5d_keep_a_reopen_flag_on_a_held_job_without_its_signed_decision_still_stops(tmp_path, monkeypatch, configured):
    """The ordinary appeal guard is not weakened: the Desk file of a crashed reopen with the pending decision taken OUT
    (what v15r5c wrote) is a reopen flag on a held job with no person's record: the start stops, as before."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    r3._between_the_files(monkeypatch, lambda: m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_REOPEN)))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw.pop(M.PENDING_KEY, None)
    host.files(ledger, json.dumps(raw).encode(), journal)
    text = host.refused(r4.HELD, now="2026-11-23T13:00:00Z")
    assert "written again from the Desk file" in text and "a person must review" in text


def test_v15r5d_m1_a_decision_whose_desk_save_fails_is_not_taken_and_can_be_given_again(tmp_path, monkeypatch, configured):
    """The Desk save fails (nothing was replaced): memory goes back, the pending copy too, and the same decision is
    taken afterwards. (On v15r5c a pay made no Desk save at all, so the failing save is never reached: it is taken.)"""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    envelope = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    before = host.files()

    def no_disk(self):
        raise M.MarketError("TEST: the Desk counter file cannot be written")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", no_disk)
        with pytest.raises(M.MarketError, match="TEST: the Desk counter file cannot be written"):
            m.apply_hold_decision(envelope)
    job = m._jobs["k"]
    assert job.hold_outcome is None and job.hold_decided_utc is None and "k" not in m._pending
    assert M.HOLD_ACCEPTED_KEY not in m._job_lanes["k"] and m.held_for_person() and host.files() == before
    m.apply_hold_decision(envelope)
    assert job.hold_outcome == M.HOLD_PAY and "k" not in m._pending


# ================================================================ M2 (an owner ruling): valid for less than 72 hours

@pytest.mark.parametrize("now, taken", [("2026-11-24T00:00:00Z", True),    # 71:59:59 after the decision was signed
                                        ("2026-11-24T00:00:01Z", False),   # EXACTLY 72 hours: refused
                                        ("2026-11-25T00:00:00Z", False)])  # long after
def test_v15r5d_m2_a_decision_is_valid_for_less_than_72_hours(tmp_path, monkeypatch, configured, now, taken):
    """Owner ruling, boundary of an owner ruling O-G1a. (v15r5c had no bound: it fails the two refused cases on what
    it DOES. v15r5e, audit V15R5D review L-1: the taken case fails on v15r5c too, but only on the missing name
    HOLD_DECISION_MAX_AGE_HOURS in the first line of this test - a missing-symbol failure, no behaviour evidence.
    So on v15r5c this file gives 24 failed / 11 passed, of which 23 are behaviour failures.)"""
    assert M.HOLD_DECISION_MAX_AGE_HOURS == 72
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    w.clock.now = now
    envelope = r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=TOO_LATE)  # signed at the notice, the earliest it can be
    if taken:
        m.apply_hold_decision(envelope)
        assert m._jobs["k"].hold_outcome == M.HOLD_PAY
    else:
        units = len(host.units())
        with pytest.raises(M.MarketError, match=TOO_OLD) as caught:
            m.apply_hold_decision(envelope)
        assert not isinstance(caught.value, M.MarketStopped) and "a new decision must be signed" in str(caught.value)
        assert m._jobs["k"].hold_outcome is None and m.held_for_person() and len(host.units()) == units
        # a NEW decision, signed now, is taken: the old one being too old used nothing up
        m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=now))
        assert m._jobs["k"].hold_outcome == M.HOLD_PAY


def test_v15r5d_m2_the_bound_is_checked_at_acceptance_and_never_against_the_clock_of_a_restart(tmp_path, monkeypatch, configured):
    """A decision accepted at 71:59:59 stays accepted at every later start (the anchor is the acceptance time the Desk
    file keeps, not the wall clock of the restart); a Desk file whose acceptance time and the signed decision do not
    tell one story stops the start. (On v15r5c this fails on the first lines: no acceptance time is kept.)"""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    w.clock.now = "2026-11-24T00:00:00Z"
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=TOO_LATE))
    good = host.files()
    assert json.loads(good[1])[M.JOB_LANES_KEY]["k"][M.HOLD_ACCEPTED_KEY] == "2026-11-24T00:00:00Z"
    for wrong, text in (("2026-11-24T00:00:01Z", "hours or more after it"),   # exactly 72 hours after it was signed
                        ("2026-11-21T00:00:00Z", "before it was signed")):
        raw = json.loads(good[1])
        raw[M.JOB_LANES_KEY]["k"][M.HOLD_ACCEPTED_KEY] = wrong
        host.files(good[0], json.dumps(raw).encode(), good[2])
        host.refused(text, now="2026-12-30T00:00:00Z")
    host.files(*good)
    new = host.restart(w, "2026-12-30T00:00:00Z")  # five weeks later: the decision stands
    assert new.market._jobs["k"].hold_outcome == M.HOLD_PAY and new.market.held_for_person() == []


# ================================================================ L2 / review-M3: what 'pay' and 'refund' mean

def test_v15r5d_l2_pay_on_a_refused_delivery_is_refused_and_a_refund_moves_the_lock_back(tmp_path, monkeypatch, configured):
    """v15r5c took 'pay' on a refusing verdict and settle() then REFUNDED the job. Now the decision is refused (nothing
    is used up); 'refund' returns the lock to the poster with the person-decision reason."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000)  # the judges refused the delivery
    # FIX-I (an owner ruling NC-F4): r5._held builds this refusing verdict on the payer's REFUSAL (no full acceptance)
    m = w.market
    units, head = len(host.units()), w.ledger.head_hash()
    with pytest.raises(M.MarketError, match=PAY_REFUSED):
        m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    assert m._jobs["k"].hold_outcome is None and m.held_for_person() and len(host.units()) == units
    assert w.ledger.head_hash() == head
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_REFUND))
    w.clock.now = r5.SETTLE_AFTER
    assert m.settle("k") is None
    closing = S.parse(m.journal()[-1]).record()
    assert closing["schema"] == M.REFUND_SCHEMA and closing["reason"] == M.REFUND_PERSON_DECISION
    entry = w.ledger.entries[-1]
    assert entry.kind == E.KIND_REFUND and entry.hash == closing["escrow_entry_hash"] and m.settled_jobs() == []
    assert host.restart(w, "2026-11-24T01:00:00Z").market.status("k") == M.STATUS_REFUNDED


def test_v15r5d_l2_replay_refuses_a_journal_in_which_a_pay_decision_ends_in_a_refund(tmp_path, monkeypatch, configured):
    """A market WITHOUT the rule (what v15r5c was) takes 'pay' on a refusing verdict and refunds it. The start on that
    journal stops at the decision record."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000)
    m = w.market
    with monkeypatch.context() as patch:
        # v15r5p: the stub takes every argument of the real method (v15r5o added rules=; a fixed list broke it)
        patch.setattr(M.Marketplace, "_pays_supplier", lambda self, job_id, job, *a, **k: True, raising=False)
        # v15r5k: the v15r5c market had no pay-as-signed check either (v15r5i rule); the replay below must still stop
        patch.setattr(M.Marketplace, "_pay_as_signed", lambda self, job_id, job, what="": None, raising=False)
        m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
        w.clock.now = r5.SETTLE_AFTER
        assert m.settle("k") is None  # the refund of the refused delivery
    # v15r5m: the v15r5c market kept no pay plan in the Desk file (key of v15r5l). Here apply_hold_decision (real code
    # past the stand-in) kept the plan of a refusing verdict: no payout, a form the Desk file's lane check refuses at
    # load ('malformed (job lanes)') before the replay reaches the decision record. The file is put back as v15r5c
    # wrote it, so the start stops at the rule this test is about.
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    plan = raw[M.JOB_LANES_KEY]["k"].pop(M.HOLD_PAY_PLAN_KEY)
    assert plan["payouts"] == []
    host.files(ledger, json.dumps(raw).encode(), journal)
    text = host.refused(PAY_REFUSED, now="2026-11-24T01:00:00Z")
    assert "replay STOPPED at" in text and "a person must review" in text


def test_v15r5d_keep_pay_on_a_passing_verdict_moves_the_award_to_the_supplier(tmp_path, monkeypatch, configured):
    """The disposition of 'pay' in the ledger and in the journal: one settle entry for the supplier, one settlement."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    w.clock.now = r5.SETTLE_AFTER
    settled = m.settle("k")
    closing = S.parse(m.journal()[-1]).record()
    entry = w.ledger.entries[-1]
    assert settled is not None and settled.supplier == m._jobs["k"].supplier and settled.gross_units == m._jobs["k"].award_units
    assert closing["schema"] == M.SETTLEMENT_SCHEMA and entry.kind == E.KIND_SETTLE and entry.hash == closing["escrow_entry_hash"]
    assert host.restart(w, "2026-11-24T01:00:00Z").market.status("k") == M.STATUS_SETTLED


# ================================================================ review-M2: replay and the closure of a recovered verdict

@pytest.mark.parametrize("told, when, mark, taken", [
    (False, "2026-11-21T00:00:00Z", 9000, False),  # recovered, nobody told: the window has not started
    (True, "2026-11-21T00:00:00Z", 9000, False),   # told, inside the 72 hours from the notice
    (True, "2026-11-21T00:00:00Z", 3000, False),   # the same for a refund of a refused delivery
    (True, "2026-11-23T01:59:59Z", 9000, False),   # one second before the 72-hour mark
    (True, NOTICE_END, 9000, True),                # AT the mark: the live rule settles from this instant
    (True, NOTICE_END, 3000, True),
])
def test_v15r5d_gptm2_replay_refuses_a_journal_that_closes_a_recovered_verdict_before_its_notice_window_has_run(
        tmp_path, monkeypatch, told, when, mark, taken):
    """A market WITHOUT the 72-hour hold pays (or refunds) a recovered verdict before its notice, or inside the 72 hours
    from it. No live path writes such a record, and v15r5c started on that journal. (The two cases AT the mark are
    what the live rule allows: v15r5c passes them too.)"""
    if told:
        host, w = _told(tmp_path, monkeypatch, mark)
    else:
        host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z", mark)
    m = w.market
    w.clock.now = when
    with monkeypatch.context() as patch:
        if not taken:
            patch.setattr(M.Marketplace, "_hold_for_appeal", lambda self, job, now: None)  # the market without the hold
        assert (m.settle("k") is None) == (mark == 3000)
    if taken:
        final = host.restart(w, when)
        assert final.market.status("k") == (M.STATUS_REFUNDED if mark == 3000 else M.STATUS_SETTLED)
    else:
        text = host.refused(RECOVERED_CLOSURE, now="2026-11-25T00:00:00Z")
        assert "replay STOPPED at" in text and "a person must review" in text
        assert ("not recorded as told yet" in text) == (not told)


@pytest.mark.parametrize("told", [False, True])
def test_v15r5d_gptm2_replay_adopts_no_ledger_only_closure_of_a_recovered_verdict_before_its_window_has_run(tmp_path, monkeypatch, told):
    """The escrow ledger alone closed the job (no closing record anywhere) before the notice, or inside the 72 hours
    from it. v15r5c closed the job from the ledger with a note; now the start stops for a person."""
    if told:
        host, w = _told(tmp_path, monkeypatch)
    else:
        host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    job = w.market._jobs["k"]
    w.clock.now = "2026-11-21T00:00:00Z"
    w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    w.ledger.save(host.ledger)  # the ledger FILE took the closure; the Desk file and the journal took nothing
    text = host.refused("the escrow ledger closed this job at", now="2026-11-25T00:00:00Z")
    assert RECOVERED_CLOSURE in text and ("not recorded as told yet" in text) == (not told)


def test_v15r5d_gptm2_replay_ends_no_job_from_the_ledger_while_the_desk_file_holds_its_unjournalled_record(tmp_path, monkeypatch):
    """A first verdict waits in the Desk file's pending copy (the journal lacks it) and the escrow ledger closed the job.
    v15r5c first closed the job from the ledger and only then met the pending verdict (a stop with a text about a
    missing delivery). Now the reconciliation itself stops: the verdict's notice duty is not known yet."""
    host, w = r3._judged(tmp_path)
    r3._between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, M.METHOD_JUDGES, H))
    job = w.market._jobs["k"]
    w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    w.ledger.save(host.ledger)
    host.refused("the Desk file still holds a signed record of it that the journal lacks", now="2026-11-17T01:00:00Z")


# ================================================================ review-M4: who can be the person-decision signer

def test_v15r5d_gptm4_the_desk_key_is_never_the_person_decision_signer_and_signer_and_key_type_go_together(tmp_path):
    """v15r5c started with the Desk's own address as the person-decision signer (the Desk could then decide a hold),
    and with a signer that had no key type."""
    host = s1c.Host(tmp_path)
    desk = s1c._key("desk")
    with pytest.raises(M.MarketError, match="other than the Desk's own key"):
        host.boot(hold_decision_signer=desk.ss58_address, hold_decision_key_type=signer_key_type(desk))
    for half in (dict(hold_decision_signer=r5.PERSON.ss58_address), dict(hold_decision_key_type=signer_key_type(r5.PERSON))):
        with pytest.raises(M.MarketError, match="give hold_decision_signer and hold_decision_key_type together"):
            host.boot(**half)
    assert not host.journal.exists() and not host.desk.exists()  # refused before any file is read, locked or written
    w = host.boot(hold_decision_signer=r5.PERSON.ss58_address, hold_decision_key_type=signer_key_type(r5.PERSON))
    assert w.market._hold_signer == r5.PERSON.ss58_address != w.market.desk_address


# ================================================================ review-L1: an appeal is never dated before the notice

@pytest.mark.parametrize("when, taken", [("2026-11-20T01:59:59Z", False),  # the notice - 1 s (the clock went back)
                                         (NOTICE, True),                   # AT the notice
                                         ("2026-11-23T01:59:59Z", True),   # the notice + 72 h - 1 s
                                         (NOTICE_END, False)])             # the notice + 72 h: late
def test_v15r5d_gptl1_a_live_appeal_is_in_time_only_from_the_notice_to_72_hours_after_it(tmp_path, monkeypatch, when, taken):
    """Owner ruling. (v15r5c took the appeal dated one second before the notice; it passes the other three.)"""
    host, w = _told(tmp_path, monkeypatch)
    m = w.market
    w.clock.now = when
    if taken:
        m.mark_appeal("k")
        assert host.restart(w, when).market.status("k") == M.STATUS_REVIEW
    else:
        with pytest.raises(M.MarketError, match=r4.CLOSED):
            m.mark_appeal("k")
        assert not m._jobs["k"].appealed and m.status("k") == M.STATUS_ACCEPTED  # not used up, nothing changed


@pytest.mark.parametrize("appeal_utc, taken", [("2026-11-20T01:59:59Z", False), (NOTICE, True),
                                               ("2026-11-23T01:59:59Z", True), (NOTICE_END, False)])
def test_v15r5d_gptl1_replay_checks_the_same_two_ends(tmp_path, monkeypatch, appeal_utc, taken):
    """The reopen record a start writes again from the Desk file's persisted appeal time goes through replay's own
    check. (v15r5c started on the appeal dated before the notice; it agrees on the other three.)"""
    host, w = _told(tmp_path, monkeypatch)
    m = w.market
    w.clock.now = "2026-11-20T03:00:00Z"
    r3._between_the_files(monkeypatch, lambda: m.mark_appeal("k"))
    crashed = host.files()
    raw = json.loads(crashed[1])
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = appeal_utc
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    if taken:
        assert host.boot("2026-11-23T03:00:00Z").market.status("k") == M.STATUS_REVIEW
    else:
        host.refused(r4.WAS_CLOSED, now="2026-11-23T03:00:00Z")


# ================================================================ review-L2: the texts say what happened

def test_v15r5d_gptl2_the_hold_text_names_the_anchor_the_cutoff_was_counted_from(tmp_path, monkeypatch):
    """Job k has no refusal on record: its cutoff counts from the Desk's receipt of the delivery (JH2), and v15r5c
    still said 'after the refusal was filed'."""
    host, w = r5._held(tmp_path, monkeypatch)
    with pytest.raises(M.MarketError, match=r4.HELD) as caught:
        w.market.settle("k")
    text = str(caught.value)
    assert "168 hours after the Desk's receipt of the delivery (no refusal was filed)" in text
    assert "after the refusal was filed" not in text and "neither paid nor refunded" in text


def test_v15r5d_keep_the_hold_text_of_a_refused_job_still_names_the_refusal(tmp_path, monkeypatch):
    host, w = r4._refused_recovered(tmp_path, monkeypatch, "dispute", TOO_LATE)
    w.market.record_verdict_notice("j")
    with pytest.raises(M.MarketError, match=r4.HELD) as caught:
        w.market.settle("j")
    assert "168 hours after the refusal was filed" in str(caught.value)


def test_v15r5d_gptl2_the_two_kinds_of_notice_are_told_apart(tmp_path, monkeypatch):
    """A notice in time opens the one appeal window; a notice past the cutoff opens none (the job will be held): the
    Desk must tell the parties which. (v15r5c has no verdict_notice_kinds.)"""
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    m = w.market
    assert m.verdict_notice_kinds() == {"k": M.NOTICE_OPENS_APPEAL} == {"k": "appeal-window"}
    w.clock.now = "2026-11-21T00:00:00Z"  # a notice now ends exactly AT the cutoff: still a window
    assert m.verdict_notice_kinds() == {"k": M.NOTICE_OPENS_APPEAL}
    w.clock.now = TOO_LATE  # one second later it would run past the cutoff
    assert m.verdict_notice_kinds() == {"k": M.NOTICE_HELD} == {"k": "held-for-person"}
    assert [item["job_id"] for item in m.verdict_notices_due()] == ["k"]  # the list and its keys are unchanged
    m.record_verdict_notice("k")
    assert m.verdict_notice_kinds() == {} and [item["job_id"] for item in m.held_for_person()] == ["k"]


# ================================================================ review L3: said where the signer reads it

def test_v15r5d_opus_l3_the_decision_call_says_what_pay_means_and_that_the_notice_window_still_runs():
    text = " ".join((M.Marketplace.apply_hold_decision.__doc__ or "").split())
    assert "It is refused on a verdict that refuses the delivery" in text
    assert "it is waiting time only" in text and "at exactly 72 hours it is refused" in text
