"""FIX-AA part 1, finding AA1-4 (RC3 audit review H3; an owner ruling 'the job finished marker BEFORE the closing
journal entry', an owner ruling 'a failed live marker save with a journal = STOP'; v15 S1b).

A payment COMMITS in the escrow ledger and then fails while its closing records are signed (_presign_closing, before the
finished-job marker is saved). On CANDIDATE-RELEASE-3 (an earlier candidate tree roa/economy/market.py _settle_saved) the
in-process retry (settle() again; also the seeded review-timeout retry of the next tick) called _publish directly: the
settlement reached the journal with NO durable marker. Now the retry keeps the first try's order: sign, save the marker
with its copy (a failed save STOPS with a journal file), then publish. And a live refund whose record cannot be signed
now applies the live stop rule to its marker save too (fixZ ignored that save's result).

Set-up copied from tests/test_merge_fixZ3_marker_stop.py (judges Host, all three files); the review-timeout retry is in
tests/test_merge_fixAA1_signing_retry_timeout.py. Every test FAILS on fixZ (the settlement unit was appended with no
marker on disk / the refund signing failure did not stop). Written on a host
without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import signed as S

CLOSE = s1c.CLOSE
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process
AFTER_DEADLINE = "2026-11-20T00:00:01Z"
STOPPED = getattr(M, "MARKER_SAVE_STOP", "the finished-job marker of a closing job could not be saved")[:60]


def _signing_fails_once(patch):
    real = M.Marketplace._presign_closing
    fired = []

    def presign(self, *args, **kwargs):
        if not fired:
            fired.append(1)
            raise M.MarketError("the settlement record cannot be signed: TEST (one-time signer fault)")
        return real(self, *args, **kwargs)

    patch.setattr(M.Marketplace, "_presign_closing", presign)
    return fired


def _watch_settlement_appends(patch, marker_of):
    """Record the Desk file's finished-job marker AT the moment a settlement unit is appended to the journal file."""
    real_append = M.Marketplace._journal_append
    seen = []

    def append(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.SETTLEMENT_SCHEMA for item in records):
            seen.append(marker_of())
        return real_append(self, records)

    patch.setattr(M.Marketplace, "_journal_append", append)
    return seen


def _marker(desk_path, job_id):
    return (json.loads(desk_path.read_text()).get(M.TERMINAL_KEY) or {}).get(job_id)


def test_fixAA1_4_a_settle_retry_after_a_signing_failure_saves_the_marker_before_the_settlement_unit(tmp_path, monkeypatch):
    host, _w = s1c._accepted(tmp_path)
    new = host.boot(CLOSE)
    units = len(host.units())
    with monkeypatch.context() as patch:
        fired = _signing_fails_once(patch)
        with pytest.raises(M.MarketError, match="one-time signer fault"):
            new.market.settle("j")
        assert fired == [1]
        assert new.ledger.job_locked("j") is None  # the ledger committed the payment
        assert len(host.units()) == units and _marker(host.desk, "j") is None  # nothing journaled, no marker yet
        head = new.ledger.head_hash()
        seen = _watch_settlement_appends(patch, lambda: _marker(host.desk, "j"))
        assert new.market.settle("j") is not None  # the in-process retry (fixZ: _settle_saved -> _publish)
    assert len(seen) == 1 and seen[0] is not None and seen[0]["status"] == M.STATUS_SETTLED  # marker FIRST
    assert seen[0].get("records")  # with the copy of the signed settlement record
    assert new.ledger.head_hash() == head and new.market.status("j") == M.STATUS_SETTLED  # never moved again
    again = host.restart(new, CLOSE)
    assert again.market.status("j") == M.STATUS_SETTLED and again.ledger.head_hash() == head


def test_fixAA1_4_a_live_refund_whose_record_cannot_be_signed_and_whose_marker_save_fails_stops(tmp_path, monkeypatch):
    host, w = s1c._first(tmp_path)
    s1c._post(w, "lapsed", ())  # no bid: refunded at its deadline
    w.clock.now = AFTER_DEADLINE
    units = len(host.units())
    real_save = M.Marketplace._save_desk_counts
    ledger_before = host.ledger.read_bytes()

    def save(self, *args, **kwargs):
        if host.ledger.read_bytes() != ledger_before:  # every Desk save after the ledger refunded is refused
            raise M.MarketError("the Desk counter file cannot be written: TEST (refused before its rename)")
        return real_save(self, *args, **kwargs)

    def unsigned(self, *args, **kwargs):
        raise M.MarketError("the refund record cannot be signed: TEST")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", save)
        patch.setattr(M.Marketplace, "_refund_record", unsigned)
        try:
            w.market.expire()
        except M.MarketError:
            pass  # MarketStopped is a MarketError
    assert host.ledger.read_bytes() != ledger_before  # the ledger refunded the lock
    assert w.market._write_stop is not None and STOPPED in w.market._write_stop  # fixZ: not stopped
    assert len(host.units()) == units  # no refund unit
    with pytest.raises(M.MarketStopped):
        w.market.expire()
