"""FIX-V (release merge 27 Nov; an owner ruling).

RF-1  a Rail F payer refusal ends the job WITH a Desk refund record (rail fee, no escrow entry) and a finished-job
      marker in the Desk file; a restart accepts it (from the journal, or from the marker's copy when the journal
      lost the refund's unit) and never takes a second refund of the job."""
from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import signed as S

CLOSE = s1c.CLOSE
ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-W: this module drives the judges' Host (s1c); conftest opens the six categories only when it is set (as in FIX-M)
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file


def _fee_refused(tmp_path):
    """Job f on Rail F (one bidder: a direct award), delivered, REFUSED by its payer (accept 0)."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "f", rail="fee")
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "f", "bob"))
    s1c._deliver(w, "f")
    w.market.accept(w.acceptance("ann", "f", 0))
    return host, w


def test_fixV_rf1_a_rail_f_refusal_ends_the_job_with_a_refund_record_and_a_marker(tmp_path):
    host, w = _fee_refused(tmp_path)
    m = w.market
    assert m.status("f") == M.STATUS_REFUNDED and m.settled_jobs() == []
    assert s1c._schemas(m, "f")[-2:] == [M.ACCEPT_SCHEMA, M.REFUND_SCHEMA]
    refund = S.parse(m.journal()[-1]).record()
    assert refund["reason"] == M.REFUND_REFUSED and refund["rail"] == "fee" and refund["escrow_entry_hash"] is None
    marker = json.loads(host.desk.read_text())[M.TERMINAL_KEY]["f"]
    assert marker["status"] == M.STATUS_REFUNDED
    with pytest.raises(M.MarketError):
        m.settle("f")  # never paid, never refunded twice
    # a restart accepts it and changes no file (Host.restart checks the files, the journal and the state)
    new = host.restart(w, "2026-11-17T00:00:00Z")
    assert new.market.status("f") == M.STATUS_REFUNDED and new.market.replay_notes() == []
    assert s1c._schemas(new.market, "f").count(M.REFUND_SCHEMA) == 1
    with pytest.raises(M.MarketError):
        new.market.settle("f")


def test_fixV_rf1_a_refund_unit_lost_from_the_journal_is_taken_from_the_marker_once(tmp_path):
    host, w = _fee_refused(tmp_path)
    m = w.market
    ledger, desk, journal = host.files()
    lines = journal.split(b"\n")[:-1]
    marker = json.loads(desk)[M.TERMINAL_KEY]["f"]
    assert [S.parse(item).record()["schema"] for item in marker["records"]] == [M.REFUND_SCHEMA]  # its copy, until a later save
    # the refund's unit is gone, the marker still holds its copy: taken from the marker and appended again
    host.files(ledger, desk, b"".join(line + b"\n" for line in lines[:-1]))
    new = host.boot(CLOSE)
    assert new.market.status("f") == M.STATUS_REFUNDED
    assert host.records() == new.market.journal() == m.journal()
    assert any("taken from the Desk file" in note for note in new.market.replay_notes())
    assert s1c._schemas(new.market, "f").count(M.REFUND_SCHEMA) == 1
