"""FIX-Y part 3, finding 10 (rel1 audit 4 review M; an owner ruling; v15 S1b).

A Rail F payer refusal ends the job WITH one Desk refund record and one finished-job marker. The frozen accept()
(merged/roa/economy/market.py accept(), Rail F branch + _close_refunded) wrote the refusal's journal unit FIRST and
only then the marker and the refund: a cut right after the refusal unit left neither, and the start took the job as
REFUNDED with no refund record and no marker (the replay's 'a journal from before RF-1 has none' allowance). Now the
close INTENT (the signed refusal + the presigned refund record, in the marker) is saved before the refusal unit:
  cut 1: after the refusal unit, before the marker save that used to come first -> the refund is taken from the marker
  cut 2: before the refusal unit (right after the intent save) -> refusal and refund are both taken from the marker
Either way, after the start and two more restarts: exactly one refund record, one marker, no fee, nothing settled.
Plus: a refusal left with no refund record anywhere is refused at start unless it is pre-release history on a
marketplace that is not live and not finney (RF1_RELEASE_UTC), and then it is always listed.

Cut 1 and cut 2 are EXPECTED to fail on the frozen tree (cut 1: no refund record after the start; cut 2: the refusal
is lost, the job stays delivered). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
import re

import pytest

import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import signed as S

CLOSE = s1c.CLOSE
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M/FIX-W): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process

AFTER = "2026-11-17T00:00:00Z"
LATER = "2026-11-17T01:00:00Z"
LATEST = "2026-11-17T02:00:00Z"


def _delivered(tmp_path):
    """Job f on Rail F (one bidder: a direct award), delivered, not yet answered."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "f", rail="fee")
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "f", "bob"))
    s1c._deliver(w, "f")
    return host, w


def _refunds(market):
    return [S.parse(item).record() for item in market.journal()
            if S.parse(item).record()["schema"] == M.REFUND_SCHEMA and S.parse(item).record()["job_id"] == "f"]


def _closed_once(host, w, head):
    """One refund record (reason refused, rail fee, no escrow entry), one REFUNDED marker, no fee owed, nothing
    settled, the ledger as it was before the refusal - and the same after two more real restarts."""
    for now in (LATER, LATEST):
        m = w.market
        assert m.status("f") == M.STATUS_REFUNDED and m.settled_jobs() == []
        refunds = _refunds(m)
        assert len(refunds) == 1
        assert refunds[0]["reason"] == M.REFUND_REFUSED and refunds[0]["rail"] == "fee"
        assert refunds[0]["escrow_entry_hash"] is None
        assert s1c._schemas(m, "f").count(M.ACCEPT_SCHEMA) == 1
        marker = json.loads(host.desk.read_text())[M.TERMINAL_KEY]["f"]
        assert marker["status"] == M.STATUS_REFUNDED
        assert all(row.get("job_id") != "f" for row in m.fees_owed())  # no fee on a refused Rail F delivery
        assert w.ledger.head_hash() == head  # Rail F locks nothing: no ledger entry at all
        with pytest.raises(M.MarketError):
            m.settle("f")
        w = host.restart(w, now)  # Host.restart: same state, journal, settled view; notes []; no file changed
    return w


def test_fixY3_f10_a_cut_after_the_refusal_unit_before_the_marker_gives_one_refund_and_one_marker(tmp_path, monkeypatch):
    """Fails on the frozen tree: there the marker save came after the refusal unit (cut here), so the start has no
    refund record (the journal holds only the refusal; the Desk file has no marker of f)."""
    host, w = _delivered(tmp_path)
    head = w.ledger.head_hash()
    units = len(host.units())
    monkeypatch.setattr(M.Marketplace, "_mark_terminal", s1c._die)  # the step after the refusal's journal unit
    with pytest.raises(s1c.PowerCut):
        w.market.accept(w.acceptance("ann", "f", 0))
    monkeypatch.undo()
    assert len(host.units()) == units + 1  # the refusal's unit is durable; its refund unit is not
    new = host.boot(AFTER)
    assert any("taken from the Desk file" in note for note in new.market.replay_notes())
    assert len(host.units()) == units + 2  # the start appended the refund record (one unit)
    _closed_once(host, new, head)


def test_fixY3_f10_a_cut_right_before_the_refusal_unit_takes_refusal_and_refund_from_the_marker(tmp_path, monkeypatch):
    """Fails on the frozen tree: no Desk save came before the refusal unit, so the cut loses the refusal (the job
    stays delivered). Here the intent was saved: the start takes both records, once."""
    host, w = _delivered(tmp_path)
    head = w.ledger.head_hash()
    units = len(host.units())
    monkeypatch.setattr(M.Marketplace, "_keep", s1c._die)  # the refusal's own journal unit is never written
    with pytest.raises(s1c.PowerCut):
        w.market.accept(w.acceptance("ann", "f", 0))
    monkeypatch.undo()
    assert len(host.units()) == units
    marker = json.loads(host.desk.read_text())[M.TERMINAL_KEY]["f"]
    assert [S.parse(item).record()["schema"] for item in marker["records"]] == [M.ACCEPT_SCHEMA, M.REFUND_SCHEMA]
    new = host.boot(AFTER)
    assert len(host.units()) == units + 1  # both records, appended as one unit
    _closed_once(host, new, head)


def test_fixY3_f10_the_live_refusal_saves_the_intent_before_its_unit_and_changes_nothing_when_that_save_fails(tmp_path, monkeypatch):
    """The order on disk, and the failure side: a Desk save that fails before its rename refuses the refusal and
    changes nothing (no journal unit, no marker, the job still waits for its payer's answer)."""
    host, w = _delivered(tmp_path)
    before = host.files()
    job = w.market._jobs["f"]

    def fail(self, *args, **kwargs):
        raise M.MarketError("TEST: the Desk file could not be written")

    monkeypatch.setattr(M.Marketplace, "_save_desk_counts", fail)
    with pytest.raises(M.MarketError, match="TEST: the Desk file could not be written"):
        w.market.accept(w.acceptance("ann", "f", 0))
    monkeypatch.undo()
    assert host.files() == before and "f" not in w.market._terminal
    assert job.status == M.STATUS_DELIVERED and job.accept_bp is None
    w.market.accept(w.acceptance("ann", "f", 0))  # taken now, in the ruled order
    assert s1c._schemas(w.market, "f")[-2:] == [M.ACCEPT_SCHEMA, M.REFUND_SCHEMA]
    _closed_once(host, w, w.ledger.head_hash())


def test_fixY3_f10_a_refusal_with_no_refund_anywhere_is_listed_history_or_a_stop(tmp_path, monkeypatch):
    """A journal written by code from before RF-1: the refusal's unit, no refund, no marker. FIX-Z1-a (an owner ruling QB, 615
    inventory: no legacy journal exists): there is no history branch any more - the start STOPS on every marketplace,
    whatever the refusal's signed time (the name is kept for the diff trail)."""
    host, w = _delivered(tmp_path)
    ledger, desk, _journal = host.files()
    monkeypatch.setattr(M.Marketplace, "_stage_fee_refusal",
                        lambda self, job_id, job, refusal, now: None)  # the old order: no intent ...
    monkeypatch.setattr(M.Marketplace, "_mark_terminal", s1c._die)  # ... and the cut after the refusal unit
    with pytest.raises(s1c.PowerCut):
        w.market.accept(w.acceptance("ann", "f", 0))
    monkeypatch.undo()
    assert "f" not in (json.loads(host.desk.read_text()).get(M.TERMINAL_KEY) or {})
    assert not hasattr(M, "RF1_RELEASE_UTC") and not hasattr(M, "RF1_LEGACY_NOTE")
    assert M.RF1_REFUND_MISSING in host.refused(re.escape(M.RF1_REFUND_MISSING), now=AFTER)
    assert M.RF1_REFUND_MISSING in host.refused(re.escape(M.RF1_REFUND_MISSING), now=LATER)
