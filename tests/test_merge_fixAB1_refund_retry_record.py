"""FIX-AB part 1, item 3 (an owner ruling item 3 'a retried refund writes its missing refund record'; RC4 audits review
M3 'no test', review H 'the retry is incomplete when the signing fails INSIDE _close_refunded').

World: a seeded task (Entrant lane) whose lead and one drawn co-supplier deliver, both marked below the gate, accepted by
the requester: settle() REFUNDS the lock from the kept plan (_settle_seeded_split, reason 'none-passed'). Judges' s1c
Host with all three files (real starts).

1. test_fixAB1_3_..._publish_fails_after_the_commit (KEEP GUARD on fixAA, must-fail on fixZ as review M3 asks): the outputs
   fail once after the ledger committed the refund (before _close_refunded); settle() again writes exactly ONE refund
   record with the first try's reason, the marker (with its copy) is on disk when that unit is appended, the ledger
   never moves again, and a plain restart is clean.
2. test_fixAB1_3_..._signing_fails_inside_close_refunded_settle_retry (FAILS on fixAA): the refund record cannot be
   signed once INSIDE _close_refunded and the fallback marker save succeeds. RC4 set the job REFUNDED in memory, saved
   the marker without a record and pruned the kept plan: settle() refused ('not ready to settle') and the sweep skipped
   the job: no refund record, ever, in that process. Now the plan is pinned as publication owed and the retry writes
   the ONE record (marker with the copy first), same reason, ledger unchanged, clean restart.
3. test_fixAB1_3_..._signing_fails_inside_close_refunded_tick_retry (FAILS on fixAA): the same, the next tick writes it
   (the ledger-only finisher, marker first).
4. test_fixAB1_3_..._restart_before_any_retry (FAILS on fixAA): the process ends right after that failure; the next start
   finds the kept plan the close names (pinned through the marker save) and the first tick writes the ONE record.
Written on a host without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
from _eco_util import H, TAO
from roa.economy import market as M
from roa.economy import signed as S

ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process
JOB = "seed-2"
THREE = ("bob", "cy", "dee")
VERDICT_TIME = "2026-11-15T00:00:00Z"


def _none_passed(tmp_path):
    """As test_judges_v15_s1c 'seed-2': an Entrant seeded task, two results, both below the gate, requester's key in."""
    host, w = s1c._first(tmp_path)
    m = w.market
    m.post_job(w.seed_job(JOB, 1, budget_units=TAO // 100))
    for name in THREE:
        m.bid(w.bid(name, JOB))
    order = [w.name_of(address) for address, _share in m.seed_draw(JOB)]
    w.clock.now = "2026-11-14T00:00:00Z"  # FIX-B2: J6, the award waits 24 h of applications (posted at T0)
    m.award(w.award("desk", JOB, order[0]))
    m.deliver(w.delivery(order[0], JOB))
    m.seed_codeliver(w.delivery(order[1], JOB))
    w.clock.now = VERDICT_TIME
    m.verdict(JOB, 3000, M.METHOD_JUDGES, H)
    m.seed_coverdict(JOB, w.addr(order[1]), 2000, H)
    m.accept(w.acceptance("requester", JOB))
    assert m.status(JOB) == M.STATUS_ACCEPTED
    return host, w


def _refunds(market):
    return [S.parse(item).record() for item in market.journal()
            if S.parse(item).record().get("schema") == M.REFUND_SCHEMA and S.parse(item).record().get("job_id") == JOB]


def _marker(host):
    return (json.loads(host.desk.read_text()).get(M.TERMINAL_KEY) or {}).get(JOB)


def _watch_refund_appends(patch, host):
    """The Desk file's finished-job marker AT the moment a unit with the job's refund record is appended."""
    real_append = M.Marketplace._journal_append
    seen = []

    def append(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.REFUND_SCHEMA
               and S.parse(dict(item)).record().get("job_id") == JOB for item in records):
            seen.append(_marker(host))
        return real_append(self, records)

    patch.setattr(M.Marketplace, "_journal_append", append)
    return seen


def _fails_once(patch, name, text):
    real = getattr(M.Marketplace, name)
    fired = []

    def once(self, *args, **kwargs):
        if not fired:
            fired.append(1)
            raise M.MarketError(text)
        return real(self, *args, **kwargs)

    patch.setattr(M.Marketplace, name, once)
    return fired


def _signing_failed_inside_close_refunded(host, w, patch):
    fired = _fails_once(patch, "_refund_record", "the refund record cannot be signed: TEST (one-time signer fault)")
    with pytest.raises(M.MarketError, match="one-time signer fault"):
        w.market.settle(JOB)
    assert fired == [1]
    assert w.ledger.job_locked(JOB) is None  # the ledger committed the refund
    assert w.market._write_stop is None  # the fallback marker save succeeded: no stop
    marker = _marker(host)
    assert marker is not None and marker["status"] == M.STATUS_REFUNDED and not marker.get("records")
    assert _refunds(w.market) == []  # no refund record yet
    return w.ledger.head_hash()


def _the_one_record(host, w, head, seen):
    refunds = _refunds(w.market)
    assert len(refunds) == 1 and refunds[0]["reason"] == M.REFUND_NONE_PASSED  # settle()'s own reason, written once
    assert len(seen) == 1 and seen[0] is not None and seen[0]["status"] == M.STATUS_REFUNDED
    assert seen[0].get("records")  # the marker with the copy of the refund record, on disk BEFORE its unit
    assert w.ledger.head_hash() == head  # the ledger never moved again
    assert w.market.status(JOB) == M.STATUS_REFUNDED


def test_fixAB1_3_keep_guard_a_retried_refund_writes_its_missing_record_after_publish_fails_after_the_commit(
        tmp_path, monkeypatch):
    host, w = _none_passed(tmp_path)
    with monkeypatch.context() as patch:
        fired = _fails_once(patch, "_publish", "the outputs cannot be written: TEST (one-time outbox fault)")
        with pytest.raises(M.MarketError, match="one-time outbox fault"):
            w.market.settle(JOB)
        assert fired == [1] and w.ledger.job_locked(JOB) is None  # committed, nothing written after it
        assert _refunds(w.market) == [] and w.market.status(JOB) == M.STATUS_ACCEPTED
        head = w.ledger.head_hash()
        seen = _watch_refund_appends(patch, host)
        assert w.market.settle(JOB) is None  # the retry (_settle_saved -> _close_refunded)
    _the_one_record(host, w, head, seen)
    again = host.restart(w, VERDICT_TIME)
    assert again.market.status(JOB) == M.STATUS_REFUNDED and again.ledger.head_hash() == head
    assert len(_refunds(again.market)) == 1
    with pytest.raises(M.MarketError):
        again.market.settle(JOB)  # never refunded twice


def test_fixAB1_3_signing_fails_inside_close_refunded_settle_retry_writes_the_one_refund_record(tmp_path, monkeypatch):
    host, w = _none_passed(tmp_path)
    with monkeypatch.context() as patch:
        head = _signing_failed_inside_close_refunded(host, w, patch)
        seen = _watch_refund_appends(patch, host)
        assert w.market.settle(JOB) is None  # fixAA: 'this job is not ready to settle'
    _the_one_record(host, w, head, seen)
    with pytest.raises(M.MarketError):
        w.market.settle(JOB)  # nothing more owed: refused as any finished job
    assert len(_refunds(w.market)) == 1
    again = host.restart(w, VERDICT_TIME)
    assert again.market.status(JOB) == M.STATUS_REFUNDED and again.ledger.head_hash() == head
    assert len(_refunds(again.market)) == 1


def test_fixAB1_3_signing_fails_inside_close_refunded_tick_retry_writes_the_one_refund_record(tmp_path, monkeypatch):
    host, w = _none_passed(tmp_path)
    with monkeypatch.context() as patch:
        head = _signing_failed_inside_close_refunded(host, w, patch)
        seen = _watch_refund_appends(patch, host)
        w.market.tick()  # fixAA: the sweep skipped the job (in memory), nothing written
    _the_one_record(host, w, head, seen)
    assert all(row[0] != JOB for row in w.market.overdue_errors())
    w.market.tick()
    assert len(_refunds(w.market)) == 1 and w.ledger.head_hash() == head  # a second tick writes nothing more
    again = host.restart(w, VERDICT_TIME)
    assert again.market.status(JOB) == M.STATUS_REFUNDED and again.ledger.head_hash() == head
    assert len(_refunds(again.market)) == 1


def test_fixAB1_3_signing_fails_inside_close_refunded_then_restart_before_any_retry_writes_the_one_record(
        tmp_path, monkeypatch):
    host, w = _none_passed(tmp_path)
    with monkeypatch.context() as patch:
        head = _signing_failed_inside_close_refunded(host, w, patch)
    kept = json.loads(host.desk.read_text()).get(M.REVIEW_DUE_KEY) or {}
    assert kept.get(JOB, {}).get("plan") is not None  # fixAA: the marker save pruned the kept plan
    new = host.boot(VERDICT_TIME)  # the process is gone; a new one starts from the three files
    assert new.ledger.head_hash() == head
    new.market.tick()  # the recovery sweep writes the closing record from the plan the close names
    refunds = _refunds(new.market)
    assert len(refunds) == 1 and refunds[0]["reason"] == M.REFUND_NONE_PASSED
    assert new.ledger.head_hash() == head and new.market.status(JOB) == M.STATUS_REFUNDED
    again = host.boot(VERDICT_TIME)  # a third process: the journal now holds the record; nothing is owed
    assert len(_refunds(again.market)) == 1 and again.ledger.head_hash() == head
    assert again.market.status(JOB) == M.STATUS_REFUNDED
    again.market.tick()
    assert len(_refunds(again.market)) == 1 and again.ledger.head_hash() == head
