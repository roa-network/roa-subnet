"""Judges v15r5 (an owner ruling, and audit V15R4 findings of review, 2026-11-24).

JH1. A job HELD for a person ends ONLY by a SIGNED person-decision record: pay, refund or reopen, bound to that job and
     its hold (hold_id), one-shot, journalled and replayed across restarts. The signer is configured at start
     (hold_decision_signer + key type); with none configured every decision is refused (the default). No operator path
     moves money: a decision lifts the hold, and settle() then moves the money under its normal checks.
review-2. A recovered verdict's appeal needs the Desk's notice first; a refused pre-notice appeal is not used up; a notice
     is never dated before its recovery or its verdict (live and replay).
review-3. Replay never ends a HELD job from a ledger-only closure: the start stops for a person.
review-L1. A recovered verdict with no notice yet that a notice now would hold is listed (awaiting_notice_past_cutoff)
     and named at every start.
review-L3. The keys-only HTTP round client ignores ambient proxy and CA environment (trust_env=False).

Tests named test_v15r5_* are the must-fail evidence against v15r4b (the decision API does not exist there, the notice
gate and chronology are not there, the ledger-only stop is not there, the drand client trusts the environment).
Real files and real restarts, with the helpers of test_judges_v15r4.py (which runs with the real rules)."""

from __future__ import annotations

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r4 as r4
from _eco_util import H, NETUID
from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges import drand as D

V15R3_RULES = True  # conftest: this file runs with the real appeal hold and the real derived round
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file

T1 = r4.T1
TOO_LATE = r4.TOO_LATE
CUTOFF = r4.CUTOFF
PERSON = throwaway_keypair()  # the one configured person-decision signer of these tests
STRANGER = throwaway_keypair()  # a second key: never configured
NOT_CONFIGURED = "no person-decision signer is configured"
WRONG_SIGNER = "this decision is not signed by the configured person-decision signer"
OTHER_HOLD = "the decision names another hold"
ONCE = "this held job already has its person's decision \\(once\\)"
FUTURE = "the decision is dated in the future"
DECIDED = "2026-11-23T12:00:00Z"  # after the notice (TOO_LATE), before the clock the decisions are made at
SETTLE_AFTER = "2026-11-24T00:00:02Z"  # after the 72 hours of the notice (the hold's window has closed)


@pytest.fixture
def configured(monkeypatch):
    """Start every marketplace of this file with PERSON as its decision signer (the testnet-only signer in production)."""
    original = M.Marketplace.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("hold_decision_signer", PERSON.ss58_address)
        kwargs.setdefault("hold_decision_key_type", signer_key_type(PERSON))
        original(self, *args, **kwargs)

    monkeypatch.setattr(M.Marketplace, "__init__", init)


def _decision(job_id, job, outcome, *, decided=DECIDED, signer=PERSON, hold_id=None, **over):
    record = {"schema": M.HOLD_DECISION_SCHEMA, "netuid": NETUID, "job_id": job_id,
              "hold_id": hold_id or M.Marketplace.hold_id_of(job_id, job), "outcome": outcome,
              "decider": signer.ss58_address, "reason_sha256": H, "decided_utc": decided}
    record.update(over)
    return S.seal(record, M.HOLD_DECISION_DOMAIN, signer).to_dict()


def _held(tmp_path, monkeypatch, mark=9000):
    """Job k held for a person (its notice is past the cutoff). The clock is set to after the decisions' date.
    FIX-I (an owner ruling, NC-F4): a refusing mark (below the gate) is built on the payer's REFUSAL
    (r4._recovered), so 'the judges refused the delivery' still means no money to the supplier."""
    host, w = r4._late_notice(tmp_path, monkeypatch, mark)
    w.clock.now = "2026-11-23T12:30:00Z"
    return host, w


# ================================================================ JH1: who may decide, on which hold

def test_v15r5_jh1_no_signer_configured_refuses_every_decision(tmp_path, monkeypatch):
    """The default (no signer configured) refuses all decisions, even one signed by the right key."""
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    with pytest.raises(M.MarketError, match=NOT_CONFIGURED):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY))
    assert m.held_for_person() and m.settled_jobs() == []


def test_v15r5_jh1_a_decision_by_another_key_is_refused(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    with pytest.raises(M.MarketError, match=WRONG_SIGNER):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY, signer=STRANGER))
    assert m._jobs["k"].hold_outcome is None and m.held_for_person()


def test_v15r5_jh1_the_desk_cannot_decide_a_hold(tmp_path, monkeypatch, configured):
    """The Desk's own key is not the person: a decision the Desk signs is refused."""
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    desk_signed = S.seal({"schema": M.HOLD_DECISION_SCHEMA, "netuid": NETUID, "job_id": "k",
                          "hold_id": M.Marketplace.hold_id_of("k", m._jobs["k"]), "outcome": M.HOLD_PAY,
                          "decider": m.desk_address, "reason_sha256": H, "decided_utc": DECIDED},
                         M.HOLD_DECISION_DOMAIN, m._desk).to_dict()
    with pytest.raises(M.MarketError, match=WRONG_SIGNER):
        m.apply_hold_decision(desk_signed)
    assert m._jobs["k"].hold_outcome is None


def test_v15r5_jh1_a_decision_for_another_hold_is_refused(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    with pytest.raises(M.MarketError, match=OTHER_HOLD):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY, hold_id="11" * 32))
    assert m._jobs["k"].hold_outcome is None


def test_v15r5_jh1_a_decision_dated_in_the_future_is_refused(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    with pytest.raises(M.MarketError, match=FUTURE):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY, decided="2026-11-25T00:00:00Z"))
    assert m._jobs["k"].hold_outcome is None


def test_v15r5_jh1_a_decision_before_the_notice_is_refused(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    with pytest.raises(M.MarketError, match="dated before the notice"):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY, decided="2026-11-20T00:00:00Z"))


def test_v15r5_jh1_a_decision_on_an_unheld_job_is_refused(tmp_path, monkeypatch, configured):
    """A job that is not held (its notice is well inside the cutoff) takes no person's decision."""
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    m = w.market
    w.clock.now = "2026-11-20T02:00:00Z"
    m.record_verdict_notice("k")  # not held: its 72 hours end well inside the cutoff
    with pytest.raises(M.MarketError, match="not HELD for a person to decide"):
        m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY, decided="2026-11-20T03:00:00Z"))


# ================================================================ JH1: one-shot, replayed, and each outcome

def test_v15r5_jh1_a_decision_is_one_shot_live_and_after_a_restart(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    record = _decision("k", m._jobs["k"], M.HOLD_PAY)
    m.apply_hold_decision(record)
    with pytest.raises(M.MarketError, match=ONCE):
        m.apply_hold_decision(record)  # the replayed record, live
    new = host.restart(w, "2026-11-23T13:00:00Z")
    with pytest.raises(M.MarketError, match=ONCE):
        new.market.apply_hold_decision(record)  # the same record after a restart
    assert new.market._jobs["k"].hold_outcome == M.HOLD_PAY


def test_v15r5_jh1_pay_lifts_the_hold_and_settle_pays_after_the_window(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_PAY))
    assert m.held_for_person() == []
    w.clock.now = "2026-11-23T14:00:00Z"
    # v15r5e (audit V15R5D review Low; CHANGED by design): the text of this wait no longer says the verdict "can still be
    # appealed" (no appeal of a decided job is taken): it is waiting time only
    with pytest.raises(M.MarketError, match="waiting time only"):
        m.settle("k")  # the decision moves no money: the normal window still holds
    w.clock.now = SETTLE_AFTER
    settled = m.settle("k")
    assert settled is not None and settled.supplier and m.status("k") == M.STATUS_SETTLED
    with pytest.raises(M.MarketError, match="cannot be appealed"):
        m.mark_appeal("k")  # a settled job takes no appeal


def test_v15r5_jh1_refund_refunds_through_settle_with_its_own_reason(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch, mark=3000)
    m = w.market
    m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_REFUND))
    w.clock.now = SETTLE_AFTER
    assert m.settle("k") is None
    assert m.status("k") == M.STATUS_REFUNDED and m.settled_jobs() == []
    new = host.restart(w, "2026-11-24T01:00:00Z")
    assert new.market.status("k") == M.STATUS_REFUNDED


def test_v15r5_jh1_reopen_sends_the_job_back_to_the_appeal_panel(tmp_path, monkeypatch, configured):
    host, w = _held(tmp_path, monkeypatch)
    m = w.market
    m.apply_hold_decision(_decision("k", m._jobs["k"], M.HOLD_REOPEN))
    assert m.status("k") == M.STATUS_REVIEW and m._jobs["k"].appealed
    new = host.restart(w, "2026-11-23T13:00:00Z")
    assert new.market.status("k") == M.STATUS_REVIEW and new.market._jobs["k"].appealed
    with pytest.raises(M.MarketError, match="already appealed"):
        new.market.mark_appeal("k")


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND, M.HOLD_REOPEN])
def test_v15r5_jh1_restart_replays_each_decision_from_the_journal(tmp_path, monkeypatch, configured, outcome):
    host, w = _held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    m.apply_hold_decision(_decision("k", m._jobs["k"], outcome))
    before = host.files()
    new = host.restart(w, "2026-11-23T13:00:00Z")
    assert new.market._jobs["k"].hold_outcome == outcome and new.market.held_for_person() == []
    assert host.files() == before


def test_v15r5_jh1_replay_stops_when_the_configured_signer_is_another_key(tmp_path, monkeypatch, configured):
    """A journal holding a decision by PERSON does not replay under another configured signer: the start stops."""
    host, w = _held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(_decision("k", w.market._jobs["k"], M.HOLD_PAY))
    monkeypatch.setitem(globals(), "PERSON", STRANGER)  # the next start is configured with another key
    host.refused("not signed by the configured person-decision signer", now="2026-11-23T13:00:00Z")


# ================================================================ review-2: notice first, and chronology

def test_v15r5_gpt2_a_pre_notice_appeal_is_refused_and_not_used_up(tmp_path, monkeypatch):
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    m = w.market
    w.clock.now = "2026-11-20T02:00:00Z"
    with pytest.raises(M.MarketError, match="not recorded as told yet"):
        m.mark_appeal("k")
    job = m._jobs["k"]
    assert not job.appealed and job.status == M.STATUS_ACCEPTED
    m.record_verdict_notice("k")  # the notice comes; the 72 hours of it are in time
    w.clock.now = "2026-11-21T00:00:00Z"
    m.mark_appeal("k")  # the one appeal was never used up
    assert m.status("k") == M.STATUS_REVIEW


def test_v15r5_gpt2_a_notice_dated_before_its_recovery_is_refused(tmp_path, monkeypatch):
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")
    m = w.market
    w.clock.now = "2026-11-20T00:30:00Z"  # the clock went back: earlier than the recovery
    with pytest.raises(M.MarketError, match="dated before the recovery or the verdict"):
        m.record_verdict_notice("k")
    assert m._jobs["k"].verdict_notice_utc is None


# ================================================================ review-3: a ledger-only closure never ends a hold

def test_v15r5_gpt3_replay_stops_when_the_ledger_alone_closes_a_held_job(tmp_path, monkeypatch):
    host, w = _held(tmp_path, monkeypatch)
    job = w.market._jobs["k"]
    w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    w.ledger.save(host.ledger)  # the ledger FILE took the closure (a start reads the file); Desk file and journal took nothing
    host.refused("closed a HELD job without any closing record", now="2026-11-23T13:00:00Z")


# ================================================================ review L1: the awaiting notice that will be held

def test_v15r5_opus_l1_a_recovered_verdict_without_notice_past_cutoff_is_listed_and_named(tmp_path, monkeypatch):
    host, w = r4._recovered(tmp_path, monkeypatch, "2026-11-23T12:00:00Z")
    m = w.market
    w.clock.now = "2026-11-23T12:00:00Z"  # now + 72 h runs past the cutoff 2026-11-24: a notice now would be held
    listed = m.awaiting_notice_past_cutoff()
    assert [item["job_id"] for item in listed] == ["k"] and listed[0]["appeal_cutoff_utc"] == CUTOFF
    before = host.files()
    new = host.boot("2026-11-23T12:30:00Z")  # a boot: Host.restart wants a start without any note, and this start has one
    assert new.market.replay_notes() == [r4._awaiting_note("k", CUTOFF)] and host.files() == before
    assert [item["job_id"] for item in new.market.awaiting_notice_past_cutoff()] == ["k"]
    assert new.market.held_for_person() == [] and new.market.status("k") == M.STATUS_ACCEPTED


# ================================================================ review L3: the keys-only client ignores the environment

def test_v15r5_opus_l3_the_keys_only_round_client_ignores_the_ambient_environment():
    source = D.HttpRoundSource(D.DOCUMENTED_RELAYS)
    assert getattr(source._client, "_trust_env", True) is False
