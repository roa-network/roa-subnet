"""Judges v15r5l (fix round of the six audits V15R5K, 2026-11-25; an owner ruling (C1-C3), an owner ruling, and
an owner ruling an owner ruling an owner ruling an owner ruling an owner ruling as before).

M1 (review M1). A decided escrow movement has ONE moment: a start requires the closing record's time (from the journal or
     from the Desk file's finished-job marker) and the marker's time to be EXACTLY the escrow ledger entry's time.
     v15r5k checked each against the rules separately: two valid but different times (here on two UTC days) started.
C3 (an owner ruling; review L1, review L-2, review L-4 a, review L1). A pay decision lapses unused, an on-time drawn result is
     delivered, ONE replacement pay decision is judged on the job as it stands then (the split, eligible marked results
     only), survives the Desk-saved / journal-missing seam, is paid, and starts again. A refund replacement on a task
     with a drawn result is refused and does not use up the one replacement.
L1 (review L-1, review L-1; an owner ruling). hold_daily_check(): the daily check step over hold_daily_report(), with an
     alert line per job that needs a person; the daily cycle (roa.economy.demo) prints it.
L2 (review L-2). The pay plan is KEPT with the decision (Desk file, same save, with the gate and shares it was worked
     out with) and settle() pays from it; a start refuses a missing or changed kept plan.
L3 (review L-3). A start refuses a person-decided refund written under any reason but the person's decision.
L4 (review L-4 b). A decided pay never reaches the no-payout refund branch of a seeded split.

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5l_keep_* FAILS on the v15r5k code. Every new text and key is written out here (no new
  product name is read at import time); 'the market without the rule' is played with raising=False stand-ins;
- test_v15r5l_keep_* guard what v15r5k already did and must keep doing (no must-fail evidence).
Real files and real restarts, with the helpers of test_judges_v15r5i.py / _v15r5h.py / _v15r5f.py / _v15r5e.py / _v15r5.py."""

from __future__ import annotations

import dataclasses
import json
import re

import pytest

import _fixK_forge  # FIX-K (NC-I3): re-signed bad journals
import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
import test_judges_v15r5f as r5f
import test_judges_v15r5i as r5i
from roa.economy import market as M
from roa.economy import signed as S

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process
configured = r5.configured

#: the texts and the Desk-file key of v15r5l, written out (see the module docstring)
ONE_MOMENT = "name two different times (one movement has one moment)"
PLAN_KEY = "hold_pay_plan"
PLAN_MISSING = "the Desk file holds no pay plan of this person's pay decision"
PLAN_MISMATCH = "the pay plan the Desk file keeps with this person's pay decision is not the plan of the job"
REFUND_REASON = "a job the person decided to refund is refunded as that decision, under no other reason"
NEVER_REFUNDED = "would refund it as a seeded task with no passing result"
NO_DRAWN = "a refund decision applies to an escrow job with no drawn results"
USE_MARK = r5f.USE_MARK                  # 2026-11-26T12:00:00Z: the first decision (signed 23rd 12:00) has lapsed
SETTLE_LATE = "2026-11-24T23:59:59Z"     # settle()'s reading: after the notice wait, the decision valid
LEDGER_LATER = "2026-11-25T00:00:05Z"    # the ledger's reading: also valid, but another moment (and another UTC day)
AFTER = "2026-11-25T01:00:00Z"


def _closing_time(host):
    closing = S.parse(host.records()[-1]).record()
    return closing.get("refunded_utc") or closing.get("settled_utc")


def _two_moments(monkeypatch, w, job_id, host=None):
    """The market WITHOUT the one-moment rule (what v15r5k could write): no ledger gate, so the closing record carries
    settle()'s own reading while the ledger writes its later one. Both readings pass every rule of use.
    FIX-K (NC-I3): the production now writes the ledger's own time into the closing record even without the gate, so
    the record v15r5k wrote is made here: re-signed by the Desk with settle()'s reading, in the journal file and in
    the Desk file's marker (tests/_fixK_forge.py). host=None keeps the old call form (no forgery)."""
    w.clock.now = SETTLE_LATE
    w.ledger._clock = lambda: LEDGER_LATER
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_movement_gate", lambda self, job: {}, raising=False)
        w.market.settle(job_id)
    if host is not None:
        _fixK_forge.closing_said_at(host, w, job_id, SETTLE_LATE)


# ================================================================ M1 (review M1): one moment for a decided movement

@pytest.mark.parametrize("case", ["pay", "refund", "split"])
def test_v15r5l_m1_a_start_refuses_a_decided_close_whose_record_time_is_not_the_ledger_entry_time(tmp_path, monkeypatch, configured, case):
    host, w, job_id, _outcome = r5i._decided(tmp_path, monkeypatch, case)
    _two_moments(monkeypatch, w, job_id, host)
    assert _closing_time(host) == SETTLE_LATE and w.ledger.entries[-1].time == LEDGER_LATER
    # v15r5m: the text holds '(' and ')' - matched as plain text (re.escape), not as a regex group (r5l test run 1:
    # 'Regex pattern did not match' on the M1 text itself). The stop must be the M1 check's own line, not an earlier one.
    text = host.refused(re.escape(ONE_MOMENT), now=AFTER)
    assert "replay STOPPED at" in text and SETTLE_LATE in text and LEDGER_LATER in text
    assert f"the closing record says {SETTLE_LATE}, the escrow ledger entry {LEDGER_LATER}" in text


@pytest.mark.parametrize("case", ["pay", "refund", "split"])
def test_v15r5l_m1_a_marker_only_recovery_refuses_a_decided_close_at_another_moment(tmp_path, monkeypatch, configured, case):
    """The crash seam: the Desk file's marker (with its copy of the closing records) was saved, the journal unit was
    not. The records come from the marker and are held to the same one moment."""
    host, w, job_id, _outcome = r5i._decided(tmp_path, monkeypatch, case)
    journal_before = host.files()[2]
    _two_moments(monkeypatch, w, job_id, host)
    ledger, desk, _journal = host.files()
    host.files(ledger, desk, journal_before)
    text = host.refused(re.escape(ONE_MOMENT), now=AFTER)  # v15r5m: plain text, see the test above
    assert SETTLE_LATE in text and LEDGER_LATER in text
    assert f"the closing record says {SETTLE_LATE}, the escrow ledger entry {LEDGER_LATER}" in text


@pytest.mark.parametrize("case", ["pay", "refund"])
def test_v15r5l_keep_a_marker_only_recovery_of_a_decided_close_at_one_moment_starts(tmp_path, monkeypatch, configured, case):
    host, w, job_id, outcome = r5i._decided(tmp_path, monkeypatch, case)
    journal_before = host.files()[2]
    w.clock.now = SETTLE_LATE
    w.ledger._clock = lambda: LEDGER_LATER
    w.market.settle(job_id)
    assert _closing_time(host) == LEDGER_LATER == w.ledger.entries[-1].time
    ledger, desk, _journal = host.files()
    host.files(ledger, desk, journal_before)
    new = host.boot(AFTER)
    assert new.market.status(job_id) == (M.STATUS_REFUNDED if outcome == M.HOLD_REFUND else M.STATUS_SETTLED)
    assert any("taken from the Desk file" in note for note in new.market.replay_notes())


# ================================================================ C3 (an owner ruling): lapse, late delivery, replacement, restart

def test_v15r5l_keep_c3_lapse_late_delivery_replacement_judged_on_the_job_as_it_stands_and_restart(tmp_path, monkeypatch, configured):
    host, w, names = r5i._open_window_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["s"]
    lead, second = w.addr(names[0]), w.addr(names[1])
    award = job.award_units
    first = r5._decision("s", job, M.HOLD_PAY)
    m.apply_hold_decision(first)
    assert job.hold_pay_plan["split"] is False and job.hold_pay_plan["payouts"] == [[lead, award]]
    # FIX-M (an owner ruling): the requester's acceptance froze the result set before the verdict: a drawn result
    # after the decision is REFUSED (v15r5l took it receipted and unmarked)
    r5i.late_result_refused(host, w, "s", names[1])
    assert second not in job.co
    w.clock.now = USE_MARK  # the first decision lapsed unused
    assert [item["job_id"] for item in m.hold_decisions_lapsed()] == ["s"]
    before = host.files()
    second_decision = r5._decision("s", job, M.HOLD_PAY, decided=USE_MARK, replaces_sha256=first["payload_sha256"])
    m.apply_hold_decision(second_decision)
    plan = job.hold_pay_plan
    # judged on the job as it stands NOW: FIX-M (an owner ruling) no drawn result could join, so the whole award to the lead
    assert plan["split"] is False and plan["payouts"] == [[lead, award]]
    after = host.files()
    # the crash seam: the Desk file took the replacement, the journal did not
    host.files(after[0], after[1], before[2])
    w = host.boot(USE_MARK)
    m = w.market
    job = m._jobs["s"]
    assert job.hold_decision_sha256 == second_decision["payload_sha256"] and job.hold_pay_plan == plan
    paid = m.settle("s")
    assert paid is not None and paid.supplier == lead and paid.gross_units == plan["payouts"][0][1]
    assert [item.supplier for item in m.settled_jobs()] == [lead]  # the unmarked late result is not paid
    assert host.boot("2026-11-26T13:00:00Z").market.status("s") == M.STATUS_SETTLED


def test_v15r5l_keep_c3_a_refund_replacement_on_a_task_with_a_drawn_result_is_refused_and_not_used_up(tmp_path, monkeypatch, configured):
    # FIX-M (an owner ruling): the drawn result is delivered BEFORE the requester's acceptance (co=True); after the
    # decision the set is frozen and a further result is refused
    host, w, names = r5i._open_window_held(tmp_path, monkeypatch, co=True)
    m = w.market
    job = m._jobs["s"]
    first = r5._decision("s", job, M.HOLD_PAY)
    m.apply_hold_decision(first)
    r5i.late_result_refused(host, w, "s", names[2])
    w.clock.now = USE_MARK
    before, head = host.files(), w.ledger.head_hash()
    with pytest.raises(M.MarketError, match=NO_DRAWN):
        m.apply_hold_decision(r5._decision("s", job, M.HOLD_REFUND, decided=USE_MARK,
                                           replaces_sha256=first["payload_sha256"]))
    assert host.files() == before and w.ledger.head_hash() == head and job.hold_replaced == []
    assert [item["job_id"] for item in m.hold_decisions_lapsed()] == ["s"]  # the one replacement is still open
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY, decided=USE_MARK, replaces_sha256=first["payload_sha256"]))
    assert job.hold_outcome == M.HOLD_PAY and m.hold_decisions_lapsed() == []


# ================================================================ L1 (an owner ruling): the daily check

def test_v15r5l_l1_the_daily_check_prints_the_hold_report_and_alerts_for_every_job_that_needs_a_person(tmp_path, monkeypatch, configured):
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    check = m.hold_daily_check()
    assert check["report"] == m.hold_daily_report() and check["needs_person"] is True
    assert check["alerts"] == ["job k: held for a person: no money moves until a person decides"]
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    assert m.hold_daily_check()["needs_person"] is False and m.hold_daily_check()["alerts"] == []
    w.clock.now = USE_MARK
    assert m.hold_daily_check()["alerts"] == ["job k: the person's decision lapsed unused: it may be replaced once"]


def test_v15r5l_l1_the_daily_cycle_prints_the_hold_check():
    from roa.economy.demo import demo_text, run_demo
    summary = run_demo()
    assert summary["held_jobs"]["needs_person"] is False and summary["held_jobs"]["alerts"] == []
    assert "Held jobs (daily check): none needs a person" in demo_text(summary)


# ================================================================ L2: the plan is kept with the decision and paid from

def test_v15r5l_l2_the_pay_plan_is_kept_in_the_desk_file_and_settle_pays_from_it(tmp_path, monkeypatch, configured):
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
    m = w.market
    job = m._jobs["s"]
    lead = w.addr(names[0])
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    kept = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["s"][PLAN_KEY]
    assert kept == job.hold_pay_plan and kept["gate_bp"] == 5000 and [item[0] for item in kept["payouts"]] == [lead]
    w.clock.now = r5.SETTLE_AFTER
    # the parameters change after the decision (in this process): the payment is the plan the person decided on
    m._params = dataclasses.replace(m._params, quality_gate_bp=9500)
    paid = m.settle("s")
    assert paid is not None and paid.supplier == lead and paid.gross_units == kept["payouts"][0][1]
    assert host.restart(w, "2026-11-24T01:00:00Z").market.status("s") == M.STATUS_SETTLED


def test_v15r5l_l2_a_start_refuses_a_missing_or_changed_kept_plan(tmp_path, monkeypatch, configured):
    host, w = r5._held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY))
    good = host.files()
    raw = json.loads(good[1])
    plan = raw[M.JOB_LANES_KEY]["k"].pop(PLAN_KEY)
    host.files(good[0], json.dumps(raw).encode(), good[2])
    assert "replay STOPPED at" in host.refused(PLAN_MISSING, now="2026-11-23T13:00:00Z")
    plan["payouts"][0][1] -= 1
    raw[M.JOB_LANES_KEY]["k"][PLAN_KEY] = plan
    host.files(good[0], json.dumps(raw).encode(), good[2])
    assert "replay STOPPED at" in host.refused(PLAN_MISMATCH, now="2026-11-23T13:00:00Z")
    host.files(*good)
    assert host.boot("2026-11-23T13:00:00Z").market._jobs["k"].hold_outcome == M.HOLD_PAY


# ================================================================ L3: a decided refund under its own reason only

def test_v15r5l_l3_a_start_refuses_a_decided_refund_written_under_another_reason(tmp_path, monkeypatch, configured):
    host, w, job_id, _outcome = r5i._decided(tmp_path, monkeypatch, "refund")
    w.clock.now = r5.SETTLE_AFTER
    with monkeypatch.context() as patch:
        # the market without the rule: its refund of a decided job carries the reason of a refused delivery
        patch.setattr(M, "REFUND_PERSON_DECISION", M.REFUND_REFUSED)
        assert w.market.settle(job_id) is None
    assert S.parse(host.records()[-1]).record()["reason"] == M.REFUND_REFUSED
    text = host.refused(REFUND_REASON, now=AFTER)
    assert "replay STOPPED at" in text


# ================================================================ L4: a decided pay never takes the no-payout refund

def test_v15r5l_l4_a_decided_pay_never_reaches_the_no_payout_refund_of_a_seeded_split(tmp_path, monkeypatch, configured):
    host, w, _names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    w.clock.now = r5.SETTLE_AFTER
    before, head = host.files(), w.ledger.head_hash()
    original = M.Marketplace._seeded_payouts
    with monkeypatch.context() as patch:
        # every check before the split weakened, and the split finds no passing result
        patch.setattr(M.Marketplace, "_pays_supplier", lambda self, job_id, job, *a, **k: True)  # v15r5p: any signature
        patch.setattr(M.Marketplace, "_pay_as_signed", lambda self, job_id, job, what="": None, raising=False)
        patch.setattr(M.Marketplace, "_seeded_payouts",
                      lambda self, job_id, job, *a, **k: (original(self, job_id, job, *a, **k)[0], []))
        with pytest.raises(M.MarketError, match=NEVER_REFUNDED):
            m.settle("s")
    assert host.files() == before and w.ledger.head_hash() == head and m.status("s") == M.STATUS_ACCEPTED


# ================================================================ review L-1: every split row is asked the plan

def test_v15r5l_keep_a_two_result_split_on_a_pay_decision_starts_again(tmp_path, monkeypatch, configured):
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co=9500, mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    assert len(m._jobs["s"].hold_pay_plan["payouts"]) == 2
    w.clock.now = r5.SETTLE_AFTER
    assert m.settle("s") is not None and len(m.settled_jobs()) == 2
    assert host.restart(w, "2026-11-24T01:00:00Z").market.status("s") == M.STATUS_SETTLED
