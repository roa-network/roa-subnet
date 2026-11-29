"""FIX-Y part 3, finding 8 (rel1 audit 4 review H; v15 S1b, an owner ruling): the crash
seam BEFORE the marker.

settle() stages its plan in the Desk file, the escrow ledger commits (the ledger writes its own file), and only then
come the finished-job marker save (a payment) or the outbox save (a refund). A cut right after the ledger commit,
before that first durable save, left on the frozen tree (merged/roa/economy/market.py _replay_reconcile ledger-only
branch; recover_deadlines and _refund_orphan_locks skip every id in _jobs; settle() refuses a final job): the job
SETTLED/REFUNDED from the ledger with NO closing record (no settlement record, no scoring row, no refund record) and a
kept plan that the next Desk save pruned. Now the start checks the kept plan against the close (hash, the close's
note, rows, units, decision) and the next recovery sweep writes the closing records from it, marker first, without
moving the ledger again; the plan is kept until they are written. A plan that does not match the close STOPS.

Expected to FAIL on the frozen tree (after the cut and a tick: settled_jobs() == [] / no refund record).
Written on a host without pytest: NOT run here; the test server decides.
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


def _closing(market, job_id):
    """The payload hashes of the job's closing records in the journal (settlements of the job and its draws, refunds)."""
    out = []
    for item in market.journal():
        record = S.parse(item).record()
        named = str(record.get("job_id"))
        if record["schema"] in (M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA) and (named == job_id
                                                                            or named.startswith(job_id + "/draw-")):
            out.append(item["payload_sha256"])
    return out


def cut_right_after_the_ledger_commit(host, job_id, settle_at, monkeypatch):
    """The one procedure, for every kind of close. (1) the close as it goes when nothing fails, from a copy of the
    three files; (2) the same files again, the process cut right after the ledger commit (the first step after it is
    the marker save of a payment or the outbox write of a refund: both die); (3) a start + one tick, then two real
    restarts: the same close, once, the ledger never moving again."""
    before = host.files()
    whole = host.boot(settle_at)
    whole.market.settle(job_id)
    want_settled = whole.market.settled_jobs()
    want_closing = _closing(whole.market, job_id)
    want_head = whole.ledger.head_hash()
    want_status = whole.market.status(job_id)
    assert want_closing  # the close writes at least one closing record

    host.files(*before)
    old = host.boot(settle_at)
    units = len(host.units())
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)
        patch.setattr(M.Marketplace, "_publish", s1c._die)
        with pytest.raises(s1c.PowerCut):
            old.market.settle(job_id)
    ledger, desk, _journal = host.files()
    assert ledger != before[0]  # the escrow ledger committed the close (its own file)
    assert len(host.units()) == units  # the journal took nothing
    assert job_id not in (json.loads(desk).get(M.TERMINAL_KEY) or {})  # no marker was saved

    new = host.boot(settle_at)
    assert any("kept settlement plan matches" in note for note in new.market.replay_notes())
    assert new.ledger.head_hash() == want_head  # the ledger holds the one close already
    new.market.tick()  # the recovery sweep writes the closing records from the kept plan
    assert new.ledger.head_hash() == want_head  # ... and never moves the ledger again
    new.ledger.verify()
    assert new.market.status(job_id) == want_status
    assert new.market.settled_jobs() == want_settled
    assert _closing(new.market, job_id) == want_closing  # the same closing records, each once
    assert json.loads(host.desk.read_text())[M.TERMINAL_KEY][job_id]["status"] == want_status
    with pytest.raises(M.MarketError):
        new.market.settle(job_id)  # never paid or refunded twice
    again = host.restart(new, settle_at)
    again = host.restart(again, settle_at)
    assert again.market.settled_jobs() == want_settled and _closing(again.market, job_id) == want_closing
    assert again.ledger.head_hash() == want_head
    return again


def test_fixY3_f8_a_plain_payment_cut_right_after_the_ledger_commit_is_finished_from_its_kept_plan(tmp_path, monkeypatch):
    """Job j: direct award, delivered, accepted by its buyer (B2-2: settles at the acceptance)."""
    host, _w = s1c._accepted(tmp_path)
    cut_right_after_the_ledger_commit(host, "j", CLOSE, monkeypatch)


def test_fixY3_f8_a_kept_plan_that_does_not_match_the_ledger_close_stops_the_start(tmp_path, monkeypatch):
    """The plan the close names, changed in the Desk file after the cut (one unit more to the supplier): the start
    stops (two books, one story; a person must review), nothing is written."""
    host, w = s1c._accepted(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_mark_terminal", s1c._die)
        patch.setattr(M.Marketplace, "_publish", s1c._die)
        with pytest.raises(s1c.PowerCut):
            w.market.settle("j")
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    entry = raw[M.REVIEW_DUE_KEY]["j"]
    entry["outcome"]["gross_units"] += 1  # the decision no longer matches its hash / the close
    host.files(ledger, json.dumps(raw, sort_keys=True).encode(), journal)
    assert "replay STOPPED at" in host.refused(M.LEDGER_PLAN_MISMATCH.split(" (")[0], now=CLOSE)
