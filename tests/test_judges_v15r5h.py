"""Judges v15r5h (fix round of audit V15R5G of review, 2026-11-24; an owner ruling an owner ruling an owner ruling
an owner ruling an owner ruling an owner ruling an owner ruling an owner ruling).

H1 (an owner ruling). An expired unused decision is replaced ONCE. With a replaced decision on record no further decision
     is taken on that hold, live and at a start; a replacement that lapses unused too leaves the job held for a
     person (nothing paid, nothing refunded) and listed for the daily report. v15r5g took a third decision, a
     fourth, without limit.
M1 (an owner ruling). The replacement is RECORDED as replacing the old decision: the new signed record names the record it
     replaces (replaces_sha256), so the journal says it too; the daily report lists every replacement, also after
     the job was paid and after a restart.
H3 (an owner ruling). The 72 hours of a decision must hold at the moment the escrow ledger RECORDS the movement: the ledger
     reads its clock once inside its lock, the rule is asked about that reading, and the entry and the closing
     record carry it. A start checks the ledger entry's own time. v15r5g checked the clock reading of the start of
     settle() and let the ledger write at whatever its own later reading was.
H2. A market-wired 'serve' gives the gateway a service with PINNED models (--models, --models-sha256, with
     --roa-keys-only): the real builder and the real gateway check, no stand-in. v15r5g could not start one.
L4. From a person's pay decision until the settlement no further result of a seeded task is marked.
L2. A doubled word in a test file's first line.

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5h_keep_* FAILS on the v15r5g code. Where it fails on what the code DOES, nothing is said.
  The tests of H1 and M1 sign a replacement record with the one new field (replaces_sha256); v15r5g refuses that
  field, so on v15r5g they fail at that record (said in each docstring). No test of this file reads a NEW name of
  the product at import time: every new text and key is written out here, so on v15r5g the file is collected and
  each test fails for itself;
- test_v15r5h_keep_* guard what v15r5g already did and must keep doing. They are no must-fail evidence.
Real files and real restarts, with the helpers of test_judges_v15r5f.py / _v15r5e.py / _v15r5.py / _v15_s1c.py."""

from __future__ import annotations

import json
import sys
import types

import pytest

import _fixK_forge  # FIX-K (NC-I3): re-signed bad journals
import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
import test_judges_v15r5f as r5f
from _eco_util import H
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges import __main__ as cli

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file
configured = r5.configured  # every marketplace of a test that asks for it starts with r5.PERSON as its decision signer

#: the texts, the record field and the Desk-file key of v15r5h, written out (see the module docstring)
REPLACES = "replaces_sha256"
LAPSED_KEY = "hold_lapsed"
REPLACED_ONCE = "the lapsed decision of this held job was already replaced once"
MUST_NAME = "a decision that replaces a lapsed one must name it"
NAMES_NONE = "a first decision names none"
NO_MARK_DECIDED = "no further result of it is marked before it is settled"
LEDGER_MOMENT = "the escrow ledger recorded the movement of this job's money at"
UNUSABLE = r5f.UNUSABLE
ACCEPTED_AT = r5f.ACCEPTED_AT   # 2026-11-23T12:30:00Z: the first decision (signed at 12:00) is accepted
BEFORE_LAST = r5f.BEFORE_LAST   # 71 hours after the first decision was signed
USE_LAST = r5f.USE_LAST         # 71:59:59 after it
USE_MARK = r5f.USE_MARK         # 2026-11-26T12:00:00Z: EXACTLY 72 hours after it; the replacement is signed here
SECOND_MARK = "2026-11-29T12:00:00Z"  # EXACTLY 72 hours after the replacement was signed: it has lapsed too


def _sha(envelope):
    return envelope["payload_sha256"]


def _replaced_once(tmp_path, monkeypatch):
    """Job k, held; a pay decision accepted at 12:30 and never used; at exactly 72 hours it is replaced by ONE new
    signed pay decision that names it. Returns (host, world, first envelope, second envelope); the clock is USE_MARK."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    first = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    m.apply_hold_decision(first)
    w.clock.now = USE_MARK
    second = r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=USE_MARK, **{REPLACES: _sha(first)})
    m.apply_hold_decision(second)
    return host, w, first, second


# ================================================================ H1 (an owner ruling): replaced ONCE

def test_v15r5h_h1_with_a_replaced_decision_on_record_no_further_decision_is_taken_and_the_job_stays_held(tmp_path, monkeypatch, configured):
    """Owner ruling: 'may be replaced ONCE'. The one replacement lapsed unused as well. v15r5g then took a
    third signed decision (and a fourth: no count anywhere). Now every further decision is refused, nothing moves,
    no store changes, and the job is listed as held for a person - live and after a restart. (On v15r5g this test
    fails at the replacement record: v15r5g refuses the field that names the replaced decision.)"""
    host, w, first, second = _replaced_once(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    with pytest.raises(M.MarketError, match=r5.ONCE):  # never while the decision in force is still valid
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_REFUND, decided=USE_MARK, **{REPLACES: _sha(second)}))
    w.clock.now = SECOND_MARK
    for attempt in range(2):  # live, then in a fresh process
        m = w.market
        job = m._jobs["k"]
        before, head = host.files(), w.ledger.head_hash()
        for outcome in M.HOLD_OUTCOMES:
            third = r5._decision("k", job, outcome, decided=SECOND_MARK, **{REPLACES: _sha(second)})
            with pytest.raises(M.MarketError, match=REPLACED_ONCE) as caught:
                m.apply_hold_decision(third)
            text = str(caught.value)
            assert not isinstance(caught.value, M.MarketStopped)
            assert "HELD for a person" in text and "#10939" in text and "no further decision is taken" in text
        with pytest.raises(M.MarketError, match=UNUSABLE) as caught:
            m.settle("k")
        text = str(caught.value)
        assert "no further decision is taken" in text and "a new decision must be signed" not in text
        assert host.files() == before and w.ledger.head_hash() == head and "k" not in m._pending
        assert m.status("k") == M.STATUS_ACCEPTED and m.settled_jobs() == []
        assert job.hold_outcome == M.HOLD_PAY and job.hold_decided_utc == USE_MARK
        # the lists of the daily report: not 'sign a new decision', but 'held for a person'
        assert m.hold_decisions_lapsed() == []
        listed = m.hold_replacements_lapsed()
        assert [(item["job_id"], item["outcome"], item["decided_utc"], item["decision_sha256"], item["replaced_sha256"])
                for item in listed] == [("k", M.HOLD_PAY, USE_MARK, _sha(second), [_sha(first)])]
        report = m.hold_daily_report()
        assert report["replacements_lapsed"] == listed and report["decisions_lapsed"] == []
        assert [item["job_id"] for item in report["decisions_replaced"]] == ["k"]
        if attempt == 0:
            w = host.restart(w, SECOND_MARK)


def test_v15r5h_h1_a_start_refuses_files_that_hold_a_second_replacement(tmp_path, monkeypatch, configured):
    """A market WITHOUT the count (what v15r5g was) takes a third decision after the replacement lapsed. No start
    takes such files: neither as that market left them, nor with a Desk file that lists two replaced decisions.
    (On v15r5g this test fails at the replacement record, as the test above.)"""
    host, w, first, second = _replaced_once(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    w.clock.now = SECOND_MARK
    # the market without the count: it has forgotten that a decision of this hold was replaced before
    job.hold_replaced = []
    del m._job_lanes["k"][LAPSED_KEY]
    third = r5._decision("k", job, M.HOLD_PAY, decided=SECOND_MARK, **{REPLACES: _sha(second)})
    m.apply_hold_decision(third)
    assert [S.parse(item).record().get(REPLACES) for item in host.records()
            if S.parse(item).record()["schema"] == M.HOLD_DECISION_SCHEMA] == [None, _sha(first), _sha(second)]
    ledger, desk, journal = host.files()
    lane = json.loads(desk)[M.JOB_LANES_KEY]["k"]
    assert lane[LAPSED_KEY] == {_sha(second): USE_MARK} and lane[M.HOLD_DECISION_KEY] == _sha(third)
    # (a) the files as that market left them: the first decision record has no acceptance of its own any more
    text = host.refused(r5e.OTHER_RECORD, now="2026-11-29T13:00:00Z")
    assert "replay STOPPED at" in text and "a person must review" in text
    # (b) a Desk file that lists BOTH earlier decisions as replaced: replaced once = one entry, the file is refused
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["k"][LAPSED_KEY] = {_sha(first): ACCEPTED_AT, _sha(second): USE_MARK}
    host.files(ledger, json.dumps(raw).encode(), journal)
    host.refused("malformed", error=M.MarketError, now="2026-11-29T13:00:00Z")


# ================================================================ M1 (an owner ruling): recorded as replacing, and reported

def test_v15r5h_m1_the_replacement_names_the_decision_it_replaces_and_the_daily_report_lists_it(tmp_path, monkeypatch, configured):
    """Owner ruling: 'recorded as replacing the old one + shown in the daily report'. v15r5g kept the old
    hash in the Desk file only: the new signed record and the journal did not name what was replaced, and no read
    listed a replacement once it was made. (On v15r5g this test fails at the first record that carries the field.)"""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    hold_id = M.Marketplace.hold_id_of("k", job)
    with pytest.raises(M.MarketError, match=NAMES_NONE):  # a first decision replaces nothing
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY, **{REPLACES: "11" * 32}))
    assert job.hold_outcome is None and m.held_for_person() and m.hold_decisions_replaced() == []
    first = r5._decision("k", job, M.HOLD_PAY)
    m.apply_hold_decision(first)
    assert m.hold_decisions_replaced() == [] and m.hold_daily_report()["decisions_replaced"] == []
    w.clock.now = USE_MARK
    before = host.files()
    for wrong in ({}, {REPLACES: "11" * 32}):  # no name; the name of another record
        with pytest.raises(M.MarketError, match=MUST_NAME) as caught:
            m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY, decided=USE_MARK, **wrong))
        assert "#10939" in str(caught.value) and not isinstance(caught.value, M.MarketStopped)
    with pytest.raises(M.MarketError):
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY, decided=USE_MARK, **{REPLACES: "not-a-hash"}))
    assert host.files() == before and job.hold_decided_utc == r5.DECIDED and "k" not in m._pending
    assert [item["job_id"] for item in m.hold_decisions_lapsed()] == ["k"]  # it still waits for its ONE replacement
    second = r5._decision("k", job, M.HOLD_PAY, decided=USE_MARK, **{REPLACES: _sha(first)})
    m.apply_hold_decision(second)
    # the journal's last record is the signed replacement, and it names the record it replaces
    last = S.parse(host.records()[-1])
    assert last.payload_sha256 == _sha(second) and last.record()[REPLACES] == _sha(first)
    expected = {"job_id": "k", "hold_id": hold_id,
                "replaced": {"decision_sha256": _sha(first), "outcome": M.HOLD_PAY, "decided_utc": r5.DECIDED,
                             "accepted_utc": ACCEPTED_AT},
                "replacement": {"decision_sha256": _sha(second), "outcome": M.HOLD_PAY, "decided_utc": USE_MARK,
                                "accepted_utc": USE_MARK},
                "status": M.STATUS_ACCEPTED}
    assert m.hold_decisions_replaced() == [expected]
    report = m.hold_daily_report()
    assert report["decisions_replaced"] == [expected] and report["as_of_utc"] == USE_MARK
    assert report["decisions_lapsed"] == [] and report["replacements_lapsed"] == [] and report["held_for_person"] == []
    w = host.restart(w, USE_MARK)  # both records replay; the replacement is still reported
    m = w.market
    assert m.hold_decisions_replaced() == [expected]
    assert m.settle("k") is not None  # the replacement is used at once
    paid = {**expected, "status": M.STATUS_SETTLED}
    assert m.hold_decisions_replaced() == [paid]
    w = host.restart(w, "2026-12-30T00:00:00Z")  # five weeks after the job was paid
    assert w.market.hold_decisions_replaced() == [paid] and w.market.hold_daily_report()["decisions_replaced"] == [paid]


def test_v15r5h_m1_a_start_refuses_a_replacement_whose_record_names_no_or_another_decision(tmp_path, monkeypatch, configured):
    """Replay asks the same rule: a market WITHOUT it (what v15r5g was) takes a second decision that does not name the
    lapsed one. The start on that journal stops at that record. (On v15r5g this test fails on the start: it starts.)"""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY))
    w.clock.now = USE_MARK
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_check_replaces", lambda self, job, record: None, raising=False)  # no such rule
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY, decided=USE_MARK))
    text = host.refused(MUST_NAME, now="2026-11-26T13:00:00Z")
    assert "replay STOPPED at" in text and "#10939" in text


# ================================================================ H3 (an owner ruling): the moment the ledger records the movement

@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5h_h3_the_72_hours_must_hold_when_the_escrow_ledger_records_the_movement(tmp_path, monkeypatch, configured, outcome):
    """Owner ruling at the moment that counts. settle() starts in the last valid second (71:59:59); by the time
    the escrow ledger writes its entry its clock reads exactly 72 hours. v15r5g had checked the first reading only: the
    ledger recorded a payment (or a refund) at the 72-hour mark. Now the ledger asks the rule about the very reading
    it writes with: nothing is written and nothing moves."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], outcome))
    w = host.restart(w, USE_LAST)
    m = w.market
    before, head = host.files(), w.ledger.head_hash()
    w.ledger._clock = lambda: USE_MARK  # the ledger's own reading, one second after the market's
    with pytest.raises(M.MarketError, match=UNUSABLE) as caught:
        m.settle("k")
    text = str(caught.value)
    assert not isinstance(caught.value, M.MarketStopped) and "too old" in text and "#10933" in text
    assert w.ledger.head_hash() == head and host.files() == before
    assert m.status("k") == M.STATUS_ACCEPTED and m.settled_jobs() == [] and m._jobs["k"].hold_outcome == outcome
    assert m._write_stop is None  # a refusal like any other: the marketplace goes on


def test_v15r5h_h3_a_ledger_clock_that_went_back_before_the_decision_moves_nothing(tmp_path, monkeypatch, configured):
    """The other side of the rule (never future-dated, an owner ruling): the decision was signed at 12:00; settle() reads
    12:45, and the escrow ledger's reading is 11:00 (its clock went back between the two). v15r5g wrote the payment
    with a time before the decision it stood on."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.clock.now = "2026-11-25T12:30:00Z"
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY, decided="2026-11-25T12:00:00Z"))
    w = host.restart(w, "2026-11-25T12:45:00Z")
    m = w.market
    before = host.files()
    w.ledger._clock = lambda: "2026-11-25T11:00:00Z"
    with pytest.raises(M.MarketError, match=UNUSABLE) as caught:
        m.settle("k")
    assert "dated in the future at the time of use" in str(caught.value)
    assert host.files() == before and m.status("k") == M.STATUS_ACCEPTED
    w.ledger._clock = w.clock
    assert m.settle("k") is not None and m.status("k") == M.STATUS_SETTLED


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5h_h3_the_closing_record_carries_the_moment_the_ledger_recorded(tmp_path, monkeypatch, configured, outcome):
    """One moment for the movement: the ledger entry, the Desk's closing record and the settled job say the same
    time, the one the rule was asked about. v15r5g wrote the earlier reading of settle() into the record, so the
    journal and the ledger named two moments for one payment."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], outcome))
    w = host.restart(w, BEFORE_LAST)  # settle() reads 11:00
    m = w.market
    moment = "2026-11-26T11:30:00Z"   # the ledger records at 11:30: still inside the 72 hours
    w.ledger._clock = lambda: moment
    settled = m.settle("k")
    assert (settled is None) == (outcome == M.HOLD_REFUND)
    assert w.ledger.entries[-1].time == moment
    closing = S.parse(host.records()[-1]).record()
    assert closing["refunded_utc" if outcome == M.HOLD_REFUND else "settled_utc"] == moment
    assert closing["escrow_entry_hash"] == w.ledger.entries[-1].hash
    assert settled is None or settled.settled_utc == moment
    done = M.STATUS_REFUNDED if outcome == M.HOLD_REFUND else M.STATUS_SETTLED
    assert host.boot("2026-11-26T11:45:00Z").market.status("k") == done  # a start takes the closure as recorded


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5h_h3_a_start_refuses_a_ledger_entry_recorded_at_72_hours_under_a_record_dated_in_time(tmp_path, monkeypatch, configured, outcome):
    """What v15r5g wrote on that crossing: a closing record dated 71:59:59 (in time) over a ledger entry recorded at
    exactly 72 hours. The journal alone looks fine; the moment the money moved does not. v15r5g started on these
    files. Now the start checks the ledger entry's own time and stops."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], outcome))
    w = host.restart(w, USE_LAST)
    w.ledger._clock = lambda: USE_MARK
    with monkeypatch.context() as patch:
        # the market without the rule at the ledger (what v15r5g was): no gate, and its own reading in the record
        patch.setattr(M.Marketplace, "_movement_gate", lambda self, job: {}, raising=False)
        assert (w.market.settle("k") is None) == (outcome == M.HOLD_REFUND)
    # FIX-K (NC-I3): the production now writes the ledger entry's own time into the closing record even without the
    # gate, so the bad record is made here: re-signed by the Desk with settle()'s earlier reading (journal + marker)
    _fixK_forge.closing_said_at(host, w, "k", USE_LAST)
    closing = S.parse(host.records()[-1]).record()
    assert closing["refunded_utc" if outcome == M.HOLD_REFUND else "settled_utc"] == USE_LAST
    assert w.ledger.entries[-1].time == USE_MARK
    text = host.refused(LEDGER_MOMENT, now="2026-11-26T13:00:00Z")
    assert "replay STOPPED at" in text and UNUSABLE in text and "too old" in text and f"at {USE_MARK}" in text
    assert "a person must review" in text


def test_v15r5h_keep_a_job_without_a_persons_decision_is_settled_as_before(tmp_path):
    """The gate is for a movement on a person's decision only: an ordinary job's ledger call and its record are the
    ones older versions made (the record carries the reading of settle(), the ledger its own)."""
    host, w = s1c._accepted(tmp_path)
    w.ledger._clock = lambda: "2026-11-16T12:00:05Z"  # the ledger reads five seconds later: nobody asks about it
    settled = w.market.settle("j")
    # FIX-O (merged rule, DEFS fix8: the closing record names the ledger CLOSE time and close key - one movement, one
    # moment, as v15r5h already does for a person's decision): the record carries the ledger's reading. No gate is
    # asked (no decision), the job is settled as before; only the time written is the ledger's one (OWNER CALL O-5)
    assert settled is not None and settled.settled_utc == "2026-11-16T12:00:05Z"
    assert w.ledger.entries[-1].time == "2026-11-16T12:00:05Z"
    assert host.boot("2026-11-16T13:00:00Z").market.status("j") == M.STATUS_SETTLED


# ================================================================ L4: no further mark between a pay decision and the settlement

def test_v15r5h_l4_no_result_of_a_seeded_task_is_marked_between_the_pay_decision_and_the_settlement(tmp_path, monkeypatch, configured):
    """Audits V15R5G review L-4 / review. The lead's result passed; a second drawn result was delivered and not marked when
    the task was held; the person decided PAY on that standing verdict. v15r5g then took a mark on the second result
    (the task was 'no longer held'), and the split the person had decided on changed - also after the decision had
    lapsed. Now the mark is refused until the task is settled, and the task pays what the standing verdict says."""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
    m = w.market
    job = m._jobs["s"]
    lead, second = w.addr(names[0]), w.addr(names[1])
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    standing = m._seeded_payouts("s", job)[1]
    assert [item[0] for item in standing] == [lead]
    for when in (r5e.DECIDE_AT, USE_MARK):  # while the decision is valid, and after it has lapsed
        w.clock.now = when
        units = len(host.units())
        with pytest.raises(M.MarketError, match=NO_MARK_DECIDED) as caught:
            m.seed_coverdict("s", second, 9500, H)
        assert not isinstance(caught.value, M.MarketStopped)
        assert job.co[second]["quality_bp"] is None and len(host.units()) == units
        assert m._seeded_payouts("s", job)[1] == standing
    w.clock.now = r5.SETTLE_AFTER  # the 72 hours of the notice have run and the decision is still valid
    paid = m.settle("s")
    assert paid is not None and paid.supplier == lead and m.status("s") == M.STATUS_SETTLED
    assert [item.supplier for item in m.settled_jobs()] == [lead]
    assert host.restart(w, "2026-11-24T01:00:00Z").market.status("s") == M.STATUS_SETTLED


def test_v15r5h_l4_a_start_refuses_a_journal_that_marks_a_result_after_the_pay_decision(tmp_path, monkeypatch, configured):
    """A market WITHOUT the rule (what v15r5g was) marks the second result after the person's pay decision. The start
    on that journal stops at the mark. (On v15r5g this test fails on the start: it starts.)"""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
    m = w.market
    job = m._jobs["s"]
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    with monkeypatch.context() as patch:
        # the market without the rule: for this one call the job looks like a task nobody holds and nobody decided
        patch.setattr(M.Marketplace, "_held_for_person", classmethod(lambda cls, job: False))
        # FIX-O: merged, the requester's key is in from T1 (FIX-F), so the live DEFS due-time rule refuses this late
        # mark first (stricter, earlier). The market without the rule is built without it too; the START is checked
        patch.setattr(M.Marketplace, "_check_due", lambda self, job, now: None)
        decided, job.hold_outcome = job.hold_outcome, None
        try:
            m.seed_coverdict("s", w.addr(names[1]), 9500, H)
        finally:
            job.hold_outcome = decided
    text = host.refused(NO_MARK_DECIDED, now="2026-11-23T13:00:00Z")
    assert "replay STOPPED at" in text


# ================================================================ H2: a market-wired 'serve' with the real service and gateway

def real_gateway(folder, monkeypatch, *, keys_only=True):
    """Everything a REAL market-wired 'serve' reads, in `folder`: a reviewed schedule file and its models file (the
    pinned pair the 615 runner takes), a key folder with 0600 key files, a network file with a Council signer, the
    paths of the spend ledger, the run guard and the Desk file. NOTHING of the product is replaced: the schedule, the
    spend ledger, the run guard, the keys-only builder of the service, its adapters and the gateway's own
    create_app (with verify_service) are the real ones. Stand-ins for I/O only: the server (uvicorn.run takes the app
    and returns) and the drand relay client (no network in a test). create_app is watched, not replaced: the watcher
    calls the real function with what serve handed it.
    Returns (seen, argv, pins): argv lacks --models / --models-sha256 (a test adds them, or not)."""
    import test_judges_v10 as v10
    from _ops_util import make_schedule
    from roa.judges import gateway, keyfiles

    raw = v10._raw_schedule()
    schedule = make_schedule(mutate=lambda r: (r.clear(), r.update(json.loads(json.dumps(raw, default=str)))))
    pins = v10._write_pinned(folder, raw, schedule)
    keys = v10._key_dir(folder, schedule)
    for name in (
        keyfiles.config_names(schedule)
        | keyfiles.credential_names(schedule)
        | {"ROA_JUDGE_SCHEDULE", "ROA_DRAND_RELAYS", keyfiles.MODELS_FILE_ENV}
    ):
        monkeypatch.delenv(name, raising=False)  # no ambient address, key or model: the files are the only source
    monkeypatch.setenv(keyfiles.KEYS_DIR_ENV, keys)
    seen: dict = {}
    create_app = gateway.create_app

    def watched(judge_service, **settings):
        seen.update(settings, service=judge_service)
        return create_app(judge_service, **settings)

    monkeypatch.setattr(gateway, "create_app", watched)
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **settings: seen.update(ran=app)))
    monkeypatch.setattr(cli, "serve_round_source", lambda environ, roa_keys_only=False: object())
    gateway_key, caller = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    network = r5e._network_file(folder, council_signer=r5.PERSON.ss58_address, council_signer_key_type="sr25519")
    argv = ["--config", pins["schedule_path"], "serve", "--db", str(folder / "spend.sqlite"),
            "--gateway-hotkey", gateway_key, "--trusted-caller", caller, "--month-usd", "9", "--day-usd", "9",
            "--run-hard-usd", "10", "--run-abort-usd", "8", "--run-headroom-usd", "2",
            "--run-state", str(folder / "guard.db"), *(["--roa-keys-only"] if keys_only else []),
            "--network-config", str(network), "--market-desk-file", str(folder / "desk.json")]
    seen.update(gateway_key=gateway_key, caller=caller)
    return seen, argv, pins


def test_v15r5h_h2_a_market_wired_serve_without_pinned_models_is_refused_before_any_store_is_opened(tmp_path, monkeypatch, capsys):
    """Audit V15R5G review High 2. The command line v15r5g offered for a market-wired gateway (it had no models flags): the
    real keys-only service was built WITHOUT a models pin, and the real gateway then refused it ('models-not-pinned')
    after the spend ledger and the run guard had been opened. Now the start is refused first, with one text that
    says what is needed, and no file is made."""
    seen, argv, _pins = real_gateway(tmp_path, monkeypatch)
    code = cli.main(argv)
    err = capsys.readouterr().err
    assert code == 1 and "ran" not in seen and "service" not in seen, err
    assert "a market-wired 'serve'" in err and "--models" in err and "--models-sha256" in err and "--roa-keys-only" in err and "REFUSED" in err
    assert not (tmp_path / "spend.sqlite").exists() and not (tmp_path / "guard.db").exists(), err


def test_v15r5h_h2_a_market_wired_serve_starts_with_the_real_service_and_the_real_gateway_check(tmp_path, monkeypatch, capsys):
    """The product path, end to end: 'serve' reads the reviewed models file, checks it against its pin, and the ONE
    builder binds the pin in the run guard and records it in the service's provenance; the gateway's own
    verify_service (unchanged) then takes the service and create_app builds the app. (On v15r5g this test fails on
    the command line: 'serve' had no --models / --models-sha256, which is the defect.)"""
    from fastapi import FastAPI

    from roa.judges import gateway
    from roa.judges.service import JudgeService

    seen, argv, pins = real_gateway(tmp_path, monkeypatch)
    code = cli.main(argv + ["--models", pins["models_path"], "--models-sha256", pins["models_sha256"]])
    assert code == 0, capsys.readouterr().err
    assert isinstance(seen["ran"], FastAPI)  # the app the REAL create_app built went to the server
    service = seen["service"]
    assert isinstance(service, JudgeService) and service.roa_keys_only
    assert service.provenance["models_sha256"] == pins["models_sha256"] and service.provenance["adapters"] == "trusted"
    assert service.ledger.guard.pin("models_sha256") == pins["models_sha256"]
    gateway.verify_service(service)  # the gateway's own check, asked once more here: it raises on any problem
    source = seen["market"]
    assert isinstance(source, M.DeskFileJudgeFields) and source.desk_counter_path == str(tmp_path / "desk.json")
    assert source.council_signer == r5.PERSON.ss58_address
    assert seen["gateway_hotkey_ss58"] == seen["gateway_key"] and seen["trusted_callers"] == {seen["caller"]: "sr25519"}


@pytest.mark.parametrize("case", ["wrong pin", "pin alone", "file alone", "no file", "not keys-only"])
def test_v15r5h_h2_serve_refuses_a_models_file_that_is_missing_unpinned_or_not_the_pinned_one(tmp_path, monkeypatch, capsys, case):
    """The pin is checked, never taken on trust, and never without --roa-keys-only. Every refusal comes before the
    spend ledger and the run guard are opened. (On v15r5g these fail on the command line: the flags did not exist.)"""
    seen, argv, pins = real_gateway(tmp_path, monkeypatch, keys_only=case != "not keys-only")
    more, text = {
        "wrong pin": (["--models", pins["models_path"], "--models-sha256", "0" * 64], "does not match --models-sha256"),
        "pin alone": (["--models-sha256", pins["models_sha256"]], "are given together"),
        "file alone": (["--models", pins["models_path"]], "are given together"),
        "no file": (["--models", str(tmp_path / "none.json"), "--models-sha256", pins["models_sha256"]],
                    "the models file cannot be read"),
        "not keys-only": (["--models", pins["models_path"], "--models-sha256", pins["models_sha256"]], "--roa-keys-only"),
    }[case]
    assert cli.main(argv + more) == 1
    err = capsys.readouterr().err
    assert text in err and "ran" not in seen and "service" not in seen
    assert not (tmp_path / "spend.sqlite").exists() and not (tmp_path / "guard.db").exists()


def test_v15r5h_h2_the_stand_in_for_the_service_is_gone_from_the_attach_test():
    """The v15r5e attach test replaced the service AND create_app, so it never met the gateway's check. It now runs
    the real builder and the real create_app (real_gateway above). This test keeps the stand-ins from coming back."""
    import inspect

    source = inspect.getsource(r5e.test_v15r5e_ma_serve_attaches_the_market_record_source)
    for stand_in in ('setattr(service, "JudgeService"', 'setattr(adapters, "default_adapters"',
                     'setattr(gateway, "create_app"', 'setattr(cli, "environ_with_key_files"'):
        assert stand_in not in source, stand_in
    assert "real_gateway" in source


# ================================================================ L2: a doubled word

def test_v15r5h_l2_no_test_file_of_this_round_starts_with_a_doubled_word():
    """Audit V15R5G review L-2: the wording pass of v15r5g left 'the the test host' in the first line of the v15r5f file."""
    for module in (r5e, r5f, sys.modules[__name__]):
        first = (module.__doc__ or "").splitlines()[0]
        words = first.lower().split()
        assert not [a for a, b in zip(words, words[1:]) if a == b and a.isalpha()], first
