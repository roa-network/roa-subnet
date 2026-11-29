"""FIX-Z part 3, finding Z3-4 (RC2 audit review H4 'require marker-save success before EVERY new closing unit'; owner ruling
an owner ruling 'save the judges job finished marker BEFORE the closing journal entry', v15 S1b;
N3 STOP an owner ruling). NEEDS OWNER (recommended): on a LIVE close of a marketplace that keeps its own journal file, a finished-
job marker save that fails (refused before its rename: _mark_terminal returns False, no STOP of its own) now STOPS the
marketplace at once: no closing unit is written after it. The next start finishes the close from the files exactly as
after a power cut at that point (a kept plan: the ledger-only finisher writes marker, then unit, once; no plan: the
ledger is the book of record and the start notes the close for a person). A marketplace without a journal file keeps the
FIX-V 'safe direction' (keep guard).

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there settle() / expire() ignored the False and wrote the closing
unit to the journal ahead of its marker (fixY _settle_now L11639, _close_refunded L9398-9399).
Set-up copied from tests/test_merge_fixY3_ledger_commit_seam.py and tests/test_merge_fixN_marker_order.py (judges Host:
all three files, real starts) and tests/test_defs_j1_j7._crash_before_marker (Desk-only keep guard).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_defs_j1_j7 as J
import test_judges_v15_s1c as s1c
from _eco_util import make_world
from roa.economy import market as M
from roa.economy import signed as S
from test_merge_fixY3_ledger_commit_seam import _closing

CLOSE = s1c.CLOSE
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process
STOPPED = getattr(M, "MARKER_SAVE_STOP", "the finished-job marker of a closing job could not be saved")[:60]
AFTER_DEADLINE = "2026-11-20T00:00:01Z"


def _refuse_the_first_save_after_the_ledger(patch, host):
    """The FIRST Desk save after the escrow ledger file changed (= the finished-job marker of the close) is refused
    before its rename (the file stays as it was); every other save goes through."""
    real = M.Marketplace._save_desk_counts
    ledger_before = host.ledger.read_bytes()
    fired = []

    def save(self, *args, **kwargs):
        if not fired and host.ledger.read_bytes() != ledger_before:
            fired.append(1)
            raise M.MarketError("the Desk counter file cannot be written: TEST (refused before its rename)")
        return real(self, *args, **kwargs)

    patch.setattr(M.Marketplace, "_save_desk_counts", save)
    return fired


def _marker(host, job_id):
    return (json.loads(host.desk.read_text()).get(M.TERMINAL_KEY) or {}).get(job_id)


def test_fixZ3_4_a_payment_whose_marker_save_fails_stops_and_the_next_start_finishes_it_marker_first(tmp_path, monkeypatch):
    host, _w = s1c._accepted(tmp_path)
    before = host.files()
    whole = host.boot(CLOSE)  # the payment as it goes when nothing fails
    whole.market.settle("j")
    want_settled, want_closing = whole.market.settled_jobs(), _closing(whole.market, "j")
    want_head = whole.ledger.head_hash()

    host.files(*before)
    old = host.boot(CLOSE)
    units = len(host.units())
    with monkeypatch.context() as patch:
        fired = _refuse_the_first_save_after_the_ledger(patch, host)
        with pytest.raises(M.MarketStopped, match=STOPPED):
            old.market.settle("j")
        assert fired == [1]
    assert host.files()[0] != before[0]  # the escrow ledger took the payment
    assert len(host.units()) == units and _marker(host, "j") is None  # NO closing unit after the failed marker save
    with pytest.raises(M.MarketStopped):
        old.market.settle("j")  # the stopped marketplace takes nothing more

    new = host.boot(CLOSE)
    assert any("kept settlement plan matches" in note for note in new.market.replay_notes())
    seen = []
    real_append = M.Marketplace._journal_append

    def append(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.SETTLEMENT_SCHEMA for item in records):
            seen.append(_marker(host, "j"))
        return real_append(self, records)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", append)
        new.market.tick()  # the recovery sweep finishes the close from the kept plan
    assert len(seen) == 1 and seen[0] is not None and seen[0]["status"] == M.STATUS_SETTLED  # marker first
    assert new.ledger.head_hash() == want_head  # paid once: the ledger never moved again
    assert new.market.settled_jobs() == want_settled and _closing(new.market, "j") == want_closing
    again = host.restart(new, CLOSE)
    again = host.restart(again, CLOSE)
    assert _closing(again.market, "j") == want_closing and again.ledger.head_hash() == want_head


def test_fixZ3_4_a_refund_that_ends_a_job_whose_marker_save_fails_stops_before_its_refund_unit(tmp_path, monkeypatch):
    host, w = s1c._first(tmp_path)
    s1c._post(w, "lapsed", ())  # no bid: refunded at its deadline
    w.clock.now = AFTER_DEADLINE
    units = len(host.units())
    ledger_before = host.ledger.read_bytes()
    with monkeypatch.context() as patch:
        fired = _refuse_the_first_save_after_the_ledger(patch, host)
        with pytest.raises(M.MarketStopped, match=STOPPED):
            w.market.expire()
        assert fired == [1]
    assert host.ledger.read_bytes() != ledger_before  # the ledger refunded the lock
    assert len(host.units()) == units and _marker(host, "lapsed") is None  # no refund unit ahead of its marker
    head = w.ledger.head_hash()
    new = host.boot(AFTER_DEADLINE)
    assert new.market.status("lapsed") == M.STATUS_REFUNDED  # the ledger is the book of record (an owner ruling)
    assert any("job lapsed: closed as refunded from the escrow ledger" in note for note in new.market.replay_notes())
    assert new.market.expire() == [] and new.ledger.head_hash() == head  # never refunded twice
    third = host.boot(AFTER_DEADLINE)
    assert third.market.status("lapsed") == M.STATUS_REFUNDED and third.ledger.head_hash() == head


def test_fixZ3_4_keep_guard_without_a_journal_file_the_safe_direction_stays(tmp_path, monkeypatch):
    """A marketplace with NO journal file (the defs Desk-only start, test_defs_j1_j7._restart_market): a marker save that
    fails is the FIX-V safe direction, as before (passes on both trees)."""
    world = make_world()
    world.market = J._restart_market(world, str(tmp_path / "desk.json"))
    J._plain_accepted(world)
    monkeypatch.setattr(world.market, "_mark_terminal", lambda *args, **kwargs: False)
    settled = world.market.settle("job-p")
    assert settled is not None and world.market.status("job-p") == M.STATUS_SETTLED
    assert world.market._write_stop is None
