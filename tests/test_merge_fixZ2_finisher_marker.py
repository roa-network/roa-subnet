"""FIX-Z part 2, finding Z2-3 (RC2 audit review H4; an owner ruling 'save the judges job finished marker BEFORE the
closing journal entry', v15 S1b): the ledger-only finisher (_finish_ledger_only_close) of a
REFUND must not write the refund record's journal unit while its finished-job marker is not on disk.

The case: a person's REFUND_WHOLE decision on a held Rail E part dispute; settle() staged its plan, the escrow ledger
committed the refund, and the process died at the first step after the commit (the outbox / _publish). The next start
finds the kept plan matching the close and the recovery sweep finishes it. Here the finisher's marker save FAILS (a Desk
save refused before its rename: _mark_terminal returns False, the file is as it was, no STOP). On CANDIDATE-RELEASE-2
(an earlier candidate tree roa/economy/market.py _close_refunded L9398-9399) the False was ignored and the refund unit went to
the journal ahead of its marker, and the finisher dropped the owed plan: the first test FAILS on fixY. Now the finisher
raises: no journal unit, the plan and the publication debt are kept, the job is listed; the next tick writes the marker
FIRST (checked on disk at the moment the unit is appended), then the unit, once; two restarts change nothing.
The second test (keep guard, both trees): a crash between that marker save and the refund unit is finished at the next
start from the marker's copy, once.

Set-up copied from tests/_fixY2_util.py (all three files, real restarts) and tests/test_merge_fixY3_ledger_commit_seam.py.
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import _fixY2_util as U
import test_merge_fixI_part_decisions as I
import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import signed as S

NO_MARKER = "the finished-job marker could not be saved"


def _refunds(market, job_id="job-1"):
    return [item for item in market.journal()
            if S.parse(item).record().get("job_id") == job_id and S.parse(item).record()["schema"] == M.REFUND_SCHEMA]


def _refund_committed_then_cut(tmp_path, monkeypatch):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_publish", s1c._die)  # a refund's first step after the ledger commit
        with pytest.raises(s1c.PowerCut):
            m.apply_part_decision(I._part(m, M.PART_REFUND, world.clock.now))
    close = world.market._closed_entry("job-1")
    head = world.ledger.head_hash()
    world = U.boot(world, files)
    assert any("kept settlement plan matches" in note for note in world.market.replay_notes())
    assert "job-1" in world.market._publish_owed and _refunds(world.market) == []
    return world, files, close, head


def _marker_on_disk(files, job_id="job-1"):
    return (json.loads(files.desk.read_bytes()).get(M.TERMINAL_KEY) or {}).get(job_id)


def test_fixZ2_3_a_failed_finisher_marker_save_writes_no_refund_unit_keeps_the_debt_and_the_retry_writes_marker_first(
        tmp_path, monkeypatch):
    world, files, close, head = _refund_committed_then_cut(tmp_path, monkeypatch)
    journal_before = files.journal.read_bytes()

    def refused_before_rename(self, *args, **kwargs):
        raise M.MarketError("the Desk counter file cannot be written: TEST (refused before its rename)")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", refused_before_rename)
        world.market.tick()
    # nothing reached the journal ahead of its durable marker; the plan and the publication debt are kept and listed
    assert files.journal.read_bytes() == journal_before and _refunds(world.market) == []
    assert _marker_on_disk(files) is None
    assert "job-1" in world.market._publish_owed and world.market._review_due["job-1"].get("plan") is not None
    assert any(job_id == "job-1" and NO_MARKER in error for job_id, _utc, error in world.market.overdue_errors())
    assert world.ledger.head_hash() == head
    # the retry: the marker FIRST (on disk at the moment the refund unit is appended), then the unit, once
    seen = []
    real_append = M.Marketplace._journal_append

    def append(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.REFUND_SCHEMA for item in records):
            seen.append(_marker_on_disk(files))
        return real_append(self, records)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", append)
        world.market.tick()
    assert len(seen) == 1 and seen[0] is not None
    assert seen[0]["status"] == M.STATUS_REFUNDED and seen[0]["utc"] == close.time
    (refund,) = _refunds(world.market)
    record = S.parse(refund).record()
    assert record["reason"] == M.REFUND_PERSON_DECISION and record["refunded_utc"] == close.time
    assert "job-1" not in world.market._publish_owed and world.ledger.head_hash() == head
    assert not any(job_id == "job-1" for job_id, _utc, _error in world.market.overdue_errors())
    world = U.restart(world, files)
    world = U.restart(world, files)
    assert len(_refunds(world.market)) == 1 and world.ledger.head_hash() == head


def test_fixZ2_3_keep_guard_a_second_crash_after_the_finisher_marker_is_finished_from_the_marker_once(
        tmp_path, monkeypatch):
    world, files, close, head = _refund_committed_then_cut(tmp_path, monkeypatch)
    real_append = M.Marketplace._journal_append

    def die_at_the_refund_unit(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.REFUND_SCHEMA for item in records):
            raise s1c.PowerCut()
        return real_append(self, records)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", die_at_the_refund_unit)
        with pytest.raises(s1c.PowerCut):
            world.market.tick()
    marker = _marker_on_disk(files)
    assert marker is not None and marker["utc"] == close.time and len(marker["records"]) == 1  # the copy is on disk
    world = U.boot(world, files)
    assert any("closing record(s) taken from the Desk file" in note for note in world.market.replay_notes())
    assert world.market.status("job-1") == M.STATUS_REFUNDED and len(_refunds(world.market)) == 1
    world.market.tick()
    assert len(_refunds(world.market)) == 1 and world.ledger.head_hash() == head
    world = U.restart(world, files)
    world = U.restart(world, files)
    assert len(_refunds(world.market)) == 1
