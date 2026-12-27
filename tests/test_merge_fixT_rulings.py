"""FIX-T (release merge 27 Nov; an owner ruling, Q-2, R-1; judges S1b decision 10).

Q-1  a restart checks the panel of 5 senior (tier-S) judges on the verdict of a reopened / appealed task.
Q-2  EVERY dispute verdict and every appeal verdict gets the same 5-judge check (an owner ruling), live and at every start.
R-1  a recovered judges' verdict with no payer acceptance stays waiting: nothing is paid and nothing is refunded.
S1b  the closing record is signed BEFORE the finished-job marker is saved, and its copy is kept with the marker: a
     journal cut after the marker never loses the payment record (FIX-R R-1)."""
from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r2 as r2
from _eco_util import H
from roa.economy import market as M
from roa.judges import panel as P

CLOSE = s1c.CLOSE
T1 = r2.T1
ROA_JUDGES_OPEN_CATEGORIES = True  # the judges' Host (s1c) with the conftest category set-up (DEFS J4), as FIX-N
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file

Q2 = "Q-2 \\(#11737\\)"


def _three_seats(*_args, **_kwargs):
    """A panel rule that would give a dispute or an appeal only three seats (what the check must refuse)."""
    return P.PanelPlan("standard", ("S", "S", "A"), True, "test: three seats")


def _disputed(tmp_path):
    """Job k: judges-checked, delivered, REFUSED by its payer (accept 0: the dispute path), judging round fixed."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "k", ("bob", "cy", "dee"), check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    assert w.market.close_bidding() == ["k"]
    w.clock.now = T1
    s1c._deliver(w, "k")
    w.market.accept(w.acceptance("ann", "k", 0))
    w.market.fix_judge_round("k", 1000)
    assert w.market.status("k") == M.STATUS_REVIEW
    return host, w


# ---------------------------------------------------------------- Q-2: live, every dispute and appeal verdict

def test_fixT_q2_a_dispute_verdict_without_the_five_senior_panel_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    host, w = _disputed(tmp_path)
    m = w.market
    files, journal = host.files(), m.journal()
    with monkeypatch.context() as patch:
        patch.setattr(P, "panel_plan", _three_seats)
        with pytest.raises(M.MarketError, match=Q2):
            m.verdict("k", 3000, M.METHOD_JUDGES, H)
    assert host.files() == files and m.journal() == journal and m.status("k") == M.STATUS_REVIEW
    m.verdict("k", 3000, M.METHOD_JUDGES, H)  # the real rule: dispute = 5 tier-S
    assert m.status("k") == M.STATUS_ACCEPTED and m._jobs["k"].accept_bp == 0


def test_fixT_q2_an_appeal_verdict_without_the_five_senior_panel_is_refused(tmp_path, monkeypatch):
    host, w = r2._judged(tmp_path)  # the payer accepted in full; the verdict is the mark
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    journal = m.journal()
    with monkeypatch.context() as patch:
        patch.setattr(P, "panel_plan", _three_seats)
        with pytest.raises(M.MarketError, match=Q2):
            m.verdict("k", 3000, M.METHOD_JUDGES, H)
    assert m.journal() == journal and m.status("k") == M.STATUS_REVIEW
    m.verdict("k", 3000, M.METHOD_JUDGES, H)
    assert m.status("k") == M.STATUS_ACCEPTED


def test_fixT_q2_the_rule_itself_gives_five_tier_s_to_every_dispute_and_appeal():
    for dispute, appeal in ((True, False), (False, True), (True, True)):
        for value in (1, 50 * 10**6, 900 * 10**6):
            assert M.Marketplace._five_senior_problem(value, None, dispute, appeal) is None
    assert M.Marketplace._five_senior_problem(4 * 10**6, P.LANE_ENTRANT, True, False) is None
    assert M.Marketplace._five_senior_problem(50 * 10**6, None, False, False) is not None  # neither flag: refused


# ---------------------------------------------------------------- Q-1: every start checks it too

def test_fixT_q1_a_restart_checks_the_five_senior_panel_of_an_appeal_verdict(tmp_path, monkeypatch):
    host, w = r2._judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    m.verdict("k", 3000, M.METHOD_JUDGES, H)  # the appeal panel's verdict, in the journal
    with monkeypatch.context() as patch:
        patch.setattr(P, "panel_plan", _three_seats)
        text = host.refused(Q2, now="2026-11-17T04:00:00Z")
    assert "replay STOPPED at" in text
    again = host.boot("2026-11-17T04:00:00Z")  # the real rule: the start passes
    assert again.market.status("k") == M.STATUS_ACCEPTED and again.market.replay_notes() == []


def test_fixT_q1_a_restart_checks_the_five_senior_panel_of_a_dispute_verdict(tmp_path, monkeypatch):
    host, w = _disputed(tmp_path)
    w.market.verdict("k", 3000, M.METHOD_JUDGES, H)
    with monkeypatch.context() as patch:
        patch.setattr(P, "panel_plan", _three_seats)
        host.refused(Q2, now="2026-11-17T04:00:00Z")
    again = host.boot("2026-11-17T04:00:00Z")
    assert again.market.status("k") == M.STATUS_ACCEPTED and again.market._jobs["k"].accept_bp == 0


# ---------------------------------------------------------------- R-1: a recovered verdict with no payer key waits

def test_fixT_r1_a_recovered_judges_verdict_without_the_payer_key_stays_waiting(tmp_path, monkeypatch):
    host, w = s1c._first(tmp_path)
    m = w.market
    s1c._post(w, "k", ("bob", "cy", "dee"), check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    assert m.close_bidding() == ["k"]
    w.clock.now = T1
    s1c._deliver(w, "k")
    m.fix_judge_round("k", 1000)
    lock = w.ledger.job_locked("k")
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", s1c._die)
        with pytest.raises(s1c.PowerCut):
            m.verdict("k", 3000, M.METHOD_JUDGES, H)  # the Desk file takes the signed verdict, the journal never does
    new = host.boot("2026-11-17T01:00:00Z")
    job = new.market._jobs["k"]
    # the mark is recovered (taken from the Desk file); the payer's key never turned: the job waits for it
    assert new.market.status("k") == M.STATUS_DELIVERED and job.quality_bp == 3000 and job.accept_bp is None
    assert not any("RECOVERED" in note for note in new.market.replay_notes())  # no settle window starts without the key
    assert new.ledger.job_locked("k") == lock and new.market.settled_jobs() == []  # nothing paid, nothing refunded
    with pytest.raises(M.MarketError, match="not ready to settle"):
        new.market.settle("k")
    assert new.ledger.job_locked("k") == lock
    again = host.restart(new, "2026-11-17T02:00:00Z")  # and it stays so across the next start
    assert again.market.status("k") == M.STATUS_DELIVERED and again.ledger.job_locked("k") == lock


# ---------------------------------------------------------------- S1b decision 10: the record is signed first

def test_fixT_r1_the_closing_record_is_signed_before_the_marker_and_kept_with_it(tmp_path, monkeypatch):
    host, w = s1c._accepted(tmp_path)
    m = w.market
    seen = {}
    real_save = M.Marketplace._save_desk_counts

    def save(self, *args, **kwargs):
        real_save(self, *args, **kwargs)
        marker = json.loads(host.desk.read_text()).get(M.TERMINAL_KEY, {}).get("j")
        if marker is not None and "first" not in seen:
            seen["first"] = marker  # the FIRST Desk save that holds the marker
            seen["units"] = len(host.units())

    monkeypatch.setattr(M.Marketplace, "_save_desk_counts", save)
    paid = m.settle("j")
    assert paid is not None and seen["units"] == len(host.units()) - 1  # the marker came before the closing unit
    assert seen["first"]["records"] == [m.journal()[-1]]  # ... and already held the signed record, byte for byte
    assert [r["payload_sha256"] for r in host.units()[-1]["records"]] == [paid.settlement_sha256]  # signed once
