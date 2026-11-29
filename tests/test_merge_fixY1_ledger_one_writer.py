"""FIX-Y part 1, finding 1 (an owner ruling; rel1 audits 1/3/4/5/6): ONE book of record with ONE writer = the
escrow ledger's own file (EscrowLedger.persist_to / load(durable=True), written on every entry, before the entry stands).

Each test below is written to FAIL on the frozen tree (merged/roa/economy/market.py), where the marketplace rewrote
the whole ledger file itself (_ledger_sync -> _write_whole_file, and at start) beside the ledger's own writer:
- a second ledger_path next to a bound ledger was accepted and a second copy was written;
- _write_whole_file was called by the marketplace (a second writer);
- a ledger entry that never reached its file did not stop the step (the marketplace rewrote the file instead).
"""

from __future__ import annotations

import pytest

from roa.economy import escrow as E
from roa.economy import market as M
from test_judges_v15_s1c import CLOSE, Host, _accepted, end_every_process  # noqa: F401 (the autouse fixture of that module)

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (DEFS J4)


def test_merge_fixY1_a_ledger_path_that_is_not_the_ledgers_own_file_is_refused_and_no_second_copy_is_written(tmp_path):
    host, w = _accepted(tmp_path)
    own = E.EscrowLedger.load(host.ledger, w.oracle, w.clock, durable=True)  # bound to host.ledger
    second = tmp_path / "second-ledger.json"
    text = host.refused("the marketplace's ledger_path must be the escrow ledger's own durable file", M.MarketStopped,
                        ledger=own, ledger_path=str(second))
    assert "one book of record, one writer" in text
    assert not second.exists()  # the marketplace never made a second copy of the book


def test_merge_fixY1_the_marketplace_never_writes_the_ledger_file_the_ledger_binds_and_writes_its_own(tmp_path, monkeypatch):
    host, w = _accepted(tmp_path)

    def never(path, data):
        raise AssertionError(f"the marketplace wrote a ledger file itself: {path}")

    with monkeypatch.context() as patch:
        patch.setattr(M, "_write_whole_file", never)
        # a NEW process: the ledger from its file is not bound yet; the ledger binds itself to ledger_path at the start
        new = host.boot(CLOSE)
        assert new.ledger.durable_path == str(host.ledger)
        assert new.market.settle("j") is not None  # every step writes through the ledger's own file, never the market
        before = new.ledger.head_hash()
        again = host.boot(CLOSE)  # and a restart from the files writes no ledger file either
        assert again.market.status("j") == M.STATUS_SETTLED
        assert again.ledger.head_hash() == before


def test_merge_fixY1_a_ledger_entry_that_does_not_reach_its_file_stops_the_step_before_the_desk_file_and_the_journal(
        tmp_path, monkeypatch):
    host, _w = _accepted(tmp_path)
    new = host.boot(CLOSE)
    before = host.files()

    def silent(self, target):  # the ledger takes the entry in memory, but its file is not written
        return None

    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "_write", silent)
        with pytest.raises(M.MarketStopped, match="the escrow ledger file is not the ledger's own book"):
            new.market.settle("j")
    now = host.files()
    assert now[0] == before[0] and now[2] == before[2]  # the ledger file and the journal file took nothing
    assert new.market.replay_notes() == []
