"""FIX-N (release merge 27 Nov; an owner ruling). Judges v15 S1b: a job that has just
finished is marked in the Desk file BEFORE its closing record goes to the journal. The merged settle (defs durable
outbox + judges marker) saved the marker AFTER the closing unit; FIX-N saves it before the outbox save, and the
outbox save brings the escrow ledger file up first (v15 S1c order on disk: ledger, Desk file, journal).

These tests cut the process in the gap between the marker save and the outbox save: the payment is never lost and
never made twice."""
from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
from roa.economy import escrow as E
from roa.economy import market as M

CLOSE = s1c.CLOSE
# FIX-O: this module drives the judges' Host (s1c): it opts in to the conftest category set-up (DEFS J4), as FIX-M
# merge modules do (the run-9 failures were "J4: category code/1 is not open for jobs" in the set-up, not the rule)
ROA_JUDGES_OPEN_CATEGORIES = True
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file


def test_fixN_m2_the_marker_is_saved_before_the_closing_unit(tmp_path, monkeypatch):
    """The order of one plain settle: the marker save comes before the outbox save, and no Desk save follows the
    closing unit (the Desk file has seen every unit but the closing one)."""
    host, w = s1c._accepted(tmp_path)
    m = w.market
    calls = []
    real_mark, real_put = M.Marketplace._mark_terminal, M.Marketplace._outbox_put
    monkeypatch.setattr(M.Marketplace, "_mark_terminal",
                        lambda self, *a, **k: calls.append("marker") or real_mark(self, *a, **k))
    monkeypatch.setattr(M.Marketplace, "_outbox_put",
                        lambda self, *a, **k: calls.append("outbox") or real_put(self, *a, **k))
    assert m.settle("j") is not None
    assert calls == ["marker", "outbox"]
    units = host.units()
    seen = json.loads(host.desk.read_text())[M.JOURNAL_HEAD_KEY]
    assert seen == {"units": len(units) - 1, "hash": units[-2]["hash"]}
    assert json.loads(host.desk.read_text())[M.TERMINAL_KEY]["j"]["status"] == M.STATUS_SETTLED


def test_fixN_m2_a_crash_between_the_marker_save_and_the_outbox_save_never_loses_the_payment_or_pays_twice(
        tmp_path, monkeypatch):
    host, _ = s1c._accepted(tmp_path)
    before = host.files()  # the three files right before the payment
    units_before = len(host.units())
    whole = host.boot(CLOSE)  # the payment as it goes when nothing fails
    paid = whole.market.settle("j")
    bob = whole.ledger.balance(E.party(whole.addr("bob")), "TAO")
    assert paid is not None
    settlement = whole.market.journal()[-1]["payload_sha256"]

    host.files(*before)
    old = host.boot(CLOSE)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_outbox_put", s1c._die)  # dies right after the marker save
        with pytest.raises(s1c.PowerCut):
            old.market.settle("j")
    ledger, desk, _journal = host.files()
    assert ledger != before[0]  # the escrow ledger file took the payment FIRST
    assert json.loads(desk)[M.TERMINAL_KEY]["j"]["status"] == M.STATUS_SETTLED  # then the marker
    assert len(host.units()) == units_before  # the journal took nothing

    new = host.boot(CLOSE)
    if new.market.settled_jobs() == []:
        new.market.tick()  # the recovery sweep finishes the kept, committed plan
    assert new.market.settled_jobs() == [paid]  # the same settlement, made once, from the kept plan
    assert new.ledger.balance(E.party(new.addr("bob")), "TAO") == bob  # paid once: the lock never moved again
    new.ledger.verify()
    with pytest.raises(M.MarketError, match="not ready to settle"):
        new.market.settle("j")
    again = host.restart(new, CLOSE)
    assert again.market.settled_jobs() == [paid]
    assert [r["payload_sha256"] for r in again.market.journal()].count(settlement) == 1  # one closing record
    assert again.ledger.balance(E.party(again.addr("bob")), "TAO") == bob
