"""Judges v15r5i (fix round of audit V15R5H of review, 2026-11-24; an owner ruling an owner ruling an owner ruling
an owner ruling an owner ruling an owner ruling an owner ruling an owner ruling).

H1 (review High 1). Once a pay decision is signed, the payment is EXACTLY what the standing verdict paid when the decision
     was taken: the same way (one payment of the award, or the split of a seeded task), the same suppliers, the same
     units. A drawn supplier's result that is delivered after the decision is kept as a delivery and changes nothing.
     v15r5h sent such a task through the split and paid the lead award x quality instead of the award; and its own
     start stopped on the refund its live path wrote after a refund decision and a later delivery.
H2 (review High 2 = review M-1; an owner ruling). The wait of the verdict's notice (notice + 72 hours) is asked at the moment
     the escrow ledger RECORDS the movement, about the very clock reading the entry is written with, together with the
     72 hours of the decision. A start asks it about the ledger entry's own time. v15r5h asked it about the earlier
     reading of settle() only.
L1 (review L-1). A refused seeded split leaves no incident behind; the retry records each incident once.
L4 (review L-4). The models pin of 'serve' has the form of a sha256; a Desk file that lists replaced decisions of a job
     that has no decision record stops the start; two imports nobody used are gone from the v15r5e test file.

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5i_keep_* FAILS on the v15r5h code, on what the code DOES. No test of this file reads a NEW
  name of the product at import time: every new text is written out here, so on v15r5h the file is collected and
  each test fails for itself. Where a test plays 'the market without the rule' it sets two names that v15r5h does not
  have (raising=False): on v15r5h that changes nothing, which is the point;
- test_v15r5i_keep_* guard what v15r5h already did and must keep doing. They are no must-fail evidence.
Real files and real restarts, with the helpers of test_judges_v15r5h.py / _v15r5f.py / _v15r5e.py / _v15r5.py."""

from __future__ import annotations

import inspect
import json

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)

import _fixK_forge  # FIX-K (NC-I3): re-signed bad journals
import test_judges_v15_s1c as s1c
import test_judges_v15r3 as r3
import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
import test_judges_v15r5f as r5f
import test_judges_v15r5h as r5h
from _eco_util import H
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges import __main__ as cli

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file
configured = r5.configured  # every marketplace of a test that asks for it starts with r5.PERSON as its decision signer

#: the texts of v15r5i, written out (see the module docstring)
AS_SIGNED = "pays exactly what its standing verdict paid when the decision was taken"
NOT_THE_AWARD = "the settlement does not pay the award"
WAITING = "waiting time only"
LEDGER_MOMENT = "the escrow ledger recorded the movement of this job's money at"
INSIDE_THE_WAIT = "no live path moves the money of a decided job inside that wait"
NO_DECISION = "neither the journal nor the Desk file holds any person's decision of it"
NOT_A_PIN = "--models-sha256 is not a sha256 pin (64 hex characters)"
UNUSABLE = r5f.UNUSABLE
USE_LAST = r5f.USE_LAST         # 71:59:59 after the decision of r5.DECIDED was signed
USE_MARK = r5f.USE_MARK         # EXACTLY 72 hours after it
LONG_DEADLINE = "2026-12-20T00:00:00Z"  # a seeded task that still takes results when its hold is decided
NOTICE_END = "2026-11-24T00:00:01Z"     # the notice of every held job here (r5e.TOO_LATE) + 72 hours, exactly
INSIDE = "2026-11-24T00:00:00Z"         # one second before it: still inside the wait
AFTER = "2026-11-24T01:00:00Z"          # a later start


#: FIX-M (an owner ruling): the requester's seeded acceptance FREEZES the result set; it comes before the lead's verdict
#: (an owner ruling), so no drawn result is taken after a hold is decided. Tests deliver drawn results BEFORE the acceptance.
FROZEN = "the requester's key has turned: the result set is frozen"


def late_result_refused(host, w, job_id, name):
    """FIX-M (an owner ruling): a drawn supplier's result after the requester's acceptance is REFUSED; nothing changes."""
    job = w.market._jobs[job_id]
    before, co = host.files(), dict(job.co)
    with pytest.raises(M.MarketError, match=FROZEN):
        w.market.seed_codeliver(w.delivery(name, job_id))
    assert host.files() == before and dict(job.co) == co


def _open_window_held(tmp_path, monkeypatch, mark=9000, co=False):
    """Seeded task s as r5e._seeded_held builds it (three drawn suppliers, the lead delivered at T1, its verdict
    recovered and told at TOO_LATE: HELD), with ONE difference: its deadline is weeks away, so a drawn supplier can
    still deliver a result, on time, after the person has decided the hold. No drawn result was delivered so far."""
    host, w = s1c._first(tmp_path)
    m = w.market
    m.post_job(w.seed_job("s", 2, deadline_utc=LONG_DEADLINE))
    for name in ("bob", "cy", "dee"):
        m.bid(w.bid(name, "s"))
    names = [w.name_of(address) for address, _share in m.seed_draw("s")]
    j6_applications_closed(w, "s")  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", "s", names[0]))
    w.clock.now = r5e.T1
    m.deliver(w.delivery(names[0], "s"))
    if co:  # FIX-M (an owner ruling): a drawn result (unmarked) is delivered BEFORE the requester's acceptance freezes the set
        m.seed_codeliver(w.delivery(names[1], "s"))
    m.fix_judge_round("s")
    m.accept(w.acceptance("requester", "s"))  # FIX-F (an owner ruling): the customer's key, then the mark
    r3._between_the_files(monkeypatch, lambda: m.verdict("s", mark, M.METHOD_JUDGES, H))
    host, w = r5e._hold(host, host.boot(r5e.TOO_LATE), "s")
    assert bool(w.market._jobs["s"].co) is bool(co)
    return host, w, names


def _decided(tmp_path, monkeypatch, case):
    """A held job with its person's decision, accepted at 12:30 (signed at 12:00): job k paid ("pay") or refunded
    ("refund"), or seeded task s paid by its split ("split": a second drawn result was delivered before the hold).
    Returns (host, world, job id, outcome)."""
    if case == "split":
        host, w, _names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
        job_id, outcome = "s", M.HOLD_PAY
    else:
        outcome = M.HOLD_REFUND if case == "refund" else M.HOLD_PAY
        host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
        job_id = "k"
    w.market.apply_hold_decision(r5._decision(job_id, w.market._jobs[job_id], outcome))
    return host, w, job_id, outcome


def _junk(market, job_id):
    """The incidents of the junk kind the market holds for this job (read by value: no field name is assumed)."""
    out = []
    for item in market._incidents:
        values = tuple(item) if isinstance(item, tuple) else tuple(
            getattr(item, name) for name in getattr(item, "__dataclass_fields__", ()))
        if M.INCIDENT_JUNK in values and job_id in values:
            out.append(item)
    return out


# ================================================================ H1: a pay decision pays exactly what was signed

def test_v15r5i_h1_a_result_delivered_after_the_pay_decision_does_not_change_what_is_paid(tmp_path, monkeypatch, configured):
    """Audit V15R5H review High 1. A seeded task whose lead passed (mark 9000) and no drawn result yet; the person decides
    PAY: the standing verdict pays the lead the whole award. Then a second drawn supplier delivers, on time; nobody
    marks it (no mark is taken before the settlement). v15r5h saw 'a seeded task with a drawn result', took the split,
    and paid the lead award x 0.9: less than the person had signed. Now the delivery is kept and the payment is the
    one of the decision - live and after a restart."""
    host, w, names = _open_window_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["s"]
    lead, second = w.addr(names[0]), w.addr(names[1])
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    award = job.award_units
    # FIX-M (an owner ruling): the result set froze at the requester's acceptance: the later result is refused, not kept
    late_result_refused(host, w, "s", names[1])
    assert second not in job.co
    w.clock.now = r5.SETTLE_AFTER
    paid = m.settle("s")
    assert paid is not None and paid.supplier == lead
    assert paid.gross_units == award  # the whole award, as signed (v15r5h: award x 0.9)
    entry = w.ledger.entries[-1]
    assert entry.ref["gross_units"] == award and entry.ref["supplier"] == lead and "payouts" not in entry.ref
    assert [(item.supplier, item.gross_units) for item in m.settled_jobs()] == [(lead, award)]
    assert m.status("s") == M.STATUS_SETTLED
    new = host.restart(w, AFTER)  # the start takes the payment as it was recorded
    assert new.market.status("s") == M.STATUS_SETTLED and second not in new.market._jobs["s"].co


def test_v15r5i_h1_a_start_refuses_a_split_paid_after_a_pay_decision_on_the_whole_award(tmp_path, monkeypatch, configured):
    """Replay asks the same rule. A market WITHOUT it (what v15r5h was) pays the split after the later delivery: the
    lead gets award x quality. The start on those files stops at that settlement. (On v15r5h this test fails on the
    start: it starts.)"""
    host, w, names = _open_window_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["s"]
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    late_result_refused(host, w, "s", names[1])  # FIX-M (an owner ruling): no later result reaches the task
    w.clock.now = r5.SETTLE_AFTER
    with monkeypatch.context() as patch:
        # the market without the rule: it pays a seeded task as a split whatever the decision was taken on (FIX-M: the
        # later drawn result that made v15r5h split can no longer arrive, an owner ruling), and nothing compares
        patch.setattr(M.Marketplace, "_splits",
                      staticmethod(lambda job: job.record["demand_class"] == M.CLASS_SEED), raising=False)
        patch.setattr(M.Marketplace, "_pay_as_signed", lambda self, job_id, job, what="": None, raising=False)
        paid = m.settle("s")
    assert paid is not None and paid.gross_units < job.award_units  # what v15r5h paid
    # FIX-O: merged, the replay's DEFS settlement check (FIX-D: a settlement pays award x the accepted share) sees the
    # same bad row FIRST and stops there - an earlier, stricter stop of the same start; the judges' own rule
    # (NOT_THE_AWARD, checked after it) is unchanged and still covered by the H1 tests that reach it
    text = host.refused("the settlement does not pay the accepted share of the award", now=AFTER)
    assert "replay STOPPED at" in text and "a person must review" in text and "ROA-SETTLE/1" in text


def test_v15r5i_h1_a_result_delivered_after_the_refund_decision_changes_nothing_and_the_start_takes_the_refund(tmp_path, monkeypatch, configured):
    """The same event after a REFUND decision (taken on a task with no drawn result). The live settle() refunds the
    whole lock, as signed. v15r5h did that too - and its next start then STOPPED on the refund record its own live
    path had written ('only a held job the person decided to refund is refunded this way'), because replay saw a
    drawn result. Now the start takes it."""
    host, w, names = _open_window_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["s"]
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_REFUND))
    late_result_refused(host, w, "s", names[1])  # FIX-M (an owner ruling): the result set froze at the requester's acceptance
    w.clock.now = r5.SETTLE_AFTER
    assert m.settle("s") is None and m.status("s") == M.STATUS_REFUNDED and m.settled_jobs() == []
    closing = S.parse(host.records()[-1]).record()
    assert closing["reason"] == M.REFUND_PERSON_DECISION and closing["escrow_entry_hash"] == w.ledger.entries[-1].hash
    new = host.restart(w, AFTER)
    assert new.market.status("s") == M.STATUS_REFUNDED


def test_v15r5i_h1_a_payment_that_differs_from_the_plan_of_the_pay_decision_moves_nothing(tmp_path, monkeypatch, configured):
    """'Or anything else': the plan is kept with the decision, and settle() compares before the ledger moves. Here the
    job's award in memory is not the one the decision was taken on (whatever made it so). v15r5h paid the changed
    amount. Now nothing moves, nothing is written and the marketplace goes on; with the award as signed it pays."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    m.apply_hold_decision(r5._decision("k", job, M.HOLD_PAY))
    award = job.award_units
    w.clock.now = r5.SETTLE_AFTER
    before, head = host.files(), w.ledger.head_hash()
    job.award_units = award // 2
    with pytest.raises(M.MarketError, match=AS_SIGNED) as caught:
        m.settle("k")
    assert not isinstance(caught.value, M.MarketStopped) and "nothing is moved" in str(caught.value)
    assert host.files() == before and w.ledger.head_hash() == head
    assert m.status("k") == M.STATUS_ACCEPTED and m.settled_jobs() == [] and m._write_stop is None
    job.award_units = award
    paid = m.settle("k")
    assert paid is not None and paid.gross_units == award and m.status("k") == M.STATUS_SETTLED


# ================================================================ H2 (an owner ruling): the notice's wait at the ledger moment

@pytest.mark.parametrize("case", ["pay", "refund", "split"])
def test_v15r5i_h2_the_wait_of_the_notice_must_hold_when_the_escrow_ledger_records_the_movement(tmp_path, monkeypatch, configured, case):
    """Audits V15R5H review High 2 = review M-1. settle() reads one second after the end of the wait (notice + 72 hours);
    the escrow ledger's own reading is one second BEFORE it (its clock went back between the two). The decision is
    12 hours old: valid at both readings. v15r5h asked the wait about the first reading only: the ledger moved the
    money inside the wait and the closing record was dated there - a record no start takes. Now the ledger asks the
    rule about the very reading it writes with: nothing is written, nothing moves. At EXACTLY the mark it moves."""
    host, w, job_id, outcome = _decided(tmp_path, monkeypatch, case)
    m = w.market
    w.clock.now = r5.SETTLE_AFTER
    before, head = host.files(), w.ledger.head_hash()
    w.ledger._clock = lambda: INSIDE
    with pytest.raises(M.MarketError, match=WAITING) as caught:
        m.settle(job_id)
    text = str(caught.value)
    assert not isinstance(caught.value, M.MarketStopped) and f"at {NOTICE_END}" in text
    assert w.ledger.head_hash() == head and host.files() == before
    assert m.status(job_id) == M.STATUS_ACCEPTED and m.settled_jobs() == [] and m._jobs[job_id].hold_outcome == outcome
    assert m._write_stop is None  # a refusal like any other: the marketplace goes on
    w.ledger._clock = lambda: NOTICE_END  # the boundary: at the 72-hour mark the wait is over
    settled = m.settle(job_id)
    assert (settled is None) == (outcome == M.HOLD_REFUND)
    assert w.ledger.entries[-1].time == NOTICE_END
    closing = S.parse(host.records()[-1]).record()
    assert closing["refunded_utc" if outcome == M.HOLD_REFUND else "settled_utc"] == NOTICE_END
    done = M.STATUS_REFUNDED if outcome == M.HOLD_REFUND else M.STATUS_SETTLED
    assert host.boot(AFTER).market.status(job_id) == done  # a start takes the closure as recorded


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5i_h2_a_start_refuses_a_ledger_entry_recorded_inside_the_wait_of_the_notice(tmp_path, monkeypatch, configured, outcome):
    """The restart checks the same time. A market without the rule at the ledger writes a closing record dated after
    the wait over a ledger entry recorded one second inside it; the decision is valid at both times. v15r5h started on
    these files (it asked the ledger entry's time about the decision's 72 hours only). Now the start stops."""
    host, w, _job_id, _outcome = _decided(tmp_path, monkeypatch, "refund" if outcome == M.HOLD_REFUND else "pay")
    w.clock.now = r5.SETTLE_AFTER
    w.ledger._clock = lambda: INSIDE
    with monkeypatch.context() as patch:
        # the market without the rule at the ledger: no gate, and its own reading in the record
        patch.setattr(M.Marketplace, "_movement_gate", lambda self, job: {}, raising=False)
        assert (w.market.settle("k") is None) == (outcome == M.HOLD_REFUND)
    # FIX-K (NC-I3): the bad record is re-signed here (the production writes the ledger's time even without the gate)
    _fixK_forge.closing_said_at(host, w, "k", r5.SETTLE_AFTER)
    closing = S.parse(host.records()[-1]).record()
    assert closing["refunded_utc" if outcome == M.HOLD_REFUND else "settled_utc"] == r5.SETTLE_AFTER
    assert w.ledger.entries[-1].time == INSIDE
    text = host.refused(LEDGER_MOMENT, now=AFTER)
    assert "replay STOPPED at" in text and f"at {INSIDE}" in text and WAITING in text and INSIDE_THE_WAIT in text
    assert "a person must review" in text


# ================================================================ L1: a refused split leaves no incident behind

def test_v15r5i_l1_a_refused_seeded_split_records_no_incident_and_the_retry_records_each_once(tmp_path, monkeypatch, configured):
    """Audit V15R5H review L-1 (review Medium 3). A seeded task: the lead passed, a second drawn result was marked below the
    gate; the person decided PAY. The first settle() is refused at the ledger (its reading is exactly 72 hours after
    the decision). v15r5h had recorded the incident of the failed result BEFORE asking the ledger: it stayed in memory
    after the refusal, and the settle() that then went through recorded it a second time."""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co=3000, mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    assert _junk(m, "s") == []
    w.clock.now = USE_LAST
    w.ledger._clock = lambda: USE_MARK
    with pytest.raises(M.MarketError, match=UNUSABLE):
        m.settle("s")
    assert _junk(m, "s") == [] and m.status("s") == M.STATUS_ACCEPTED  # nothing moved: nothing is recorded
    w.ledger._clock = w.clock
    paid = m.settle("s")
    assert paid is not None and paid.supplier == w.addr(names[0]) and m.status("s") == M.STATUS_SETTLED
    assert len(_junk(m, "s")) == 1  # the one failed result, once


# ================================================================ L4: the pin's form, the Desk file's list, two imports

@pytest.mark.parametrize("pin", ["abc", "0" * 63, "0" * 65, "g" * 64])
def test_v15r5i_l4_serve_refuses_a_models_pin_that_has_not_the_form_of_a_sha256(tmp_path, monkeypatch, capsys, pin):
    """Audit V15R5H review L-4. A cut or mistyped pin was refused by v15r5h as well, but as 'the models file does not
    match': the reader was sent to the file. Now the form is checked first, with its own text, before any file is read
    and before any store is opened."""
    seen, argv, pins = r5h.real_gateway(tmp_path, monkeypatch)
    assert cli.main(argv + ["--models", pins["models_path"], "--models-sha256", pin]) == 1
    err = capsys.readouterr().err
    assert NOT_A_PIN in err and "does not match" not in err and "ran" not in seen and "service" not in seen
    assert not (tmp_path / "spend.sqlite").exists() and not (tmp_path / "guard.db").exists()


def test_v15r5i_keep_serve_takes_the_pin_in_upper_case_and_with_spaces_around_it(tmp_path, monkeypatch, capsys):
    """The form check is on the pin as v15r5h read it (trimmed, lower case): what started before still starts."""
    seen, argv, pins = r5h.real_gateway(tmp_path, monkeypatch)
    code = cli.main(argv + ["--models", pins["models_path"], "--models-sha256", " " + pins["models_sha256"].upper() + " "])
    assert code == 0, capsys.readouterr().err
    assert seen["service"].provenance["models_sha256"] == pins["models_sha256"]


def test_v15r5i_l4_a_start_refuses_a_desk_file_that_lists_replaced_decisions_of_a_job_without_any_decision(tmp_path, monkeypatch, configured):
    """Audit V15R5H review L-4 (the replay-check gap). The Desk file's list of lapsed and replaced decisions stands for
    signed records. v15r5h compared the list with the decision records only when the journal held one: a held job
    with NO decision at all and a list in the Desk file started without a word. Now the start stops; the files as
    the market wrote them start as before."""
    host, w = r5._held(tmp_path, monkeypatch)
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["k"]["hold_lapsed"] = {"11" * 32: r5e.DECIDE_AT}
    host.files(ledger, json.dumps(raw).encode(), journal)
    text = host.refused(NO_DECISION, now="2026-11-23T13:00:00Z")
    assert "replay STOPPED at" in text and "job k" in text and "a person must review" in text
    host.files(ledger, desk, journal)
    assert [item["job_id"] for item in host.boot("2026-11-23T13:00:00Z").market.held_for_person()] == ["k"]


def test_v15r5i_l4_the_v15r5e_test_file_imports_nothing_it_does_not_use():
    """Audit V15R5H review L-4: 'sys' and 'types' were left in the v15r5e test file when its stand-ins went (v15r5h)."""
    lines = inspect.getsource(r5e).splitlines()
    assert "import sys" not in lines and "import types" not in lines
