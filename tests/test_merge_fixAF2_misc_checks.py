"""FIX-AF misc: (1) a verdict's ordinary decided review entry written by _note_outcome keeps this Desk's signed
classification (STAGE_CLASS_KEY) and is finished after a restart with no journal file, while the same entry with its
classification removed or its unsigned keys changed moves nothing; (2) the answer store refuses a re-publish of answers it
already holds while the file ends with an unfinished line; (3) the gate precheck checks the form of the Desk copy's journal
head before it looks at the journal copy (also for a copy of bare records or an empty copy).

(2) and (3) FAIL on CANDIDATE-RELEASE-8 (the re-publish returned with nothing written; a malformed head beside bare records
or an empty copy was never read). (1) is the coverage named open in FIX-AE (H1 (d)) and passes on RC8. Set-ups: the
fix11 restart market of tests/test_defs_j1_j7.py and the five throwaway judges of tests/test_merge_fixAB1_panel_liveness.py.
Throwaway keys only. Written on a host without pytest: the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_defs_j1_j7 as J
import test_merge_fixAB1_panel_liveness as L
from _eco_util import H
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges import market_verdict as mv

# ------------------------------------------------------------------ (1) _note_outcome signs the ordinary verdict entry


def _decided_review(tmp_path):
    world, path = J._fix11_market(tmp_path)
    J._delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # review: _note_outcome persists the decided outcome
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    entry = J._desk(path)[M.REVIEW_DUE_KEY]["job-1"]
    return world, path, entry


def _errors(market, job_id):
    return " | ".join(error for named, _utc, error in market.overdue_errors() if named == job_id)


def test_fixaf_note_outcome_signs_the_ordinary_decided_entry(tmp_path):
    world, _path, entry = _decided_review(tmp_path)
    assert entry["decided"] is True and M.PERSON_DECISION_KEY not in entry
    signed = S.parse(entry[M.STAGE_CLASS_KEY])
    assert signed.domain == S.DOMAIN_RECOVERY_STAGE and signed.signer == world.market.desk_address
    record = signed.record()
    assert record["person_decision"] is False and record["job_id"] == "job-1"
    assert record["kind"] == entry["kind"] and record["decided"] is True and record["phase"] == entry.get("phase")
    assert record["outcome"] == entry["outcome"] and record["plan_sha256"] == entry["plan_sha256"]
    assert record["payer"] == entry["payer"]


def test_fixaf_note_outcome_keep_guard_the_signed_entry_is_finished_after_a_no_journal_restart(tmp_path):
    world, path, _entry = _decided_review(tmp_path)
    world.market = J._restart_market(world, path)  # the Desk file alone: no journal file on this market
    assert world.market.tick()["recovered"] == ["job-1"] and world.market.overdue_errors() == []
    assert world.ledger.job_locked("job-1") is None and len(world.market.settled_jobs()) == 1


@pytest.mark.parametrize("change", ["classification removed", "kind changed", "phase added", "decided flipped"])
def test_fixaf_note_outcome_a_changed_entry_moves_nothing_after_a_no_journal_restart(tmp_path, change):
    world, path, _entry = _decided_review(tmp_path)
    data = J._desk(path)
    entry = data[M.REVIEW_DUE_KEY]["job-1"]
    if change == "classification removed":
        entry.pop(M.STAGE_CLASS_KEY)
    elif change == "kind changed":
        entry["kind"] = "settle" if entry["kind"] == "review" else "review"
    elif change == "phase added":
        entry["phase"] = "staged"
    else:
        entry["decided"] = not entry["decided"]
    J._write_desk(path, data)
    balances = J._balances(world)
    if change == "kind changed" and entry["kind"] == "settle" and "phase" not in entry:
        # FIX-AF3: only the expected refusal is accepted: a settle entry without its phase is a malformed review
        # deadline (FIX-AE1 H1), so the start itself refuses; nothing starts, nothing moves. Any other start error,
        # and every other change, must start and reach the hold-and-report checks below
        with pytest.raises(M.MarketError, match=r"the Desk counter file is malformed \(review deadlines\)"):
            J._restart_market(world, path)
        assert J._balances(world) == balances and world.ledger.job_locked("job-1") is not None
        return
    else:
        world.market = J._restart_market(world, path)
    for _ in range(2):
        assert "job-1" not in world.market.tick()["recovered"]
        assert J._balances(world) == balances and world.ledger.job_locked("job-1") is not None
    assert _errors(world.market, "job-1")  # held and reported
    assert "job-1" in world.market._review_due  # kept
    if change == "classification removed":
        assert M.STAGE_CLASS_MISSING in _errors(world.market, "job-1")


# ------------------------------------------------------------------ (2) no re-publish while a torn line exists


def test_fixaf_store_refuses_a_re_publish_of_held_answers_while_a_torn_line_exists(tmp_path):
    keys, rows = L._five()
    store = mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))
    batch = L._batch(keys, "job-a")
    store.publish(batch)
    family = sorted(keys)[0]
    with open(store.path, "a", encoding="utf-8") as handle:  # a complete answer text of another job, no line end
        handle.write(json.dumps(L._answer(keys[family], family, "job-b"), sort_keys=True, separators=(",", ":")))
    before = open(store.path, "rb").read()
    with pytest.raises(mv.PanelVerdictRefused, match="unfinished line"):  # RC8: returned, as if published
        store.publish(batch)  # every answer already held: nothing new
    assert open(store.path, "rb").read() == before
    assert len(store.answers_for("job-a", L.BINDING)) == 5  # unrelated reads still work


def test_fixaf_store_keep_guard_a_re_publish_of_held_answers_without_a_torn_line_passes(tmp_path):
    keys, rows = L._five()
    store = mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))
    batch = L._batch(keys, "job-a")
    store.publish(batch)
    before = open(store.path, "rb").read()
    store.publish(batch)  # the same answers again: kept once, nothing written
    assert open(store.path, "rb").read() == before


# ------------------------------------------------------------------ (3) the Desk copy's journal head form is checked first

@pytest.mark.parametrize("head", [{"units": -1, "hash": "ab" * 32}, {"units": True, "hash": "ab" * 32},
                                  {"units": 3, "hash": "AB" * 32}, {"units": 3}, {"units": 0, "hash": "ab" * 32},
                                  {"units": 3, "hash": M.JOURNAL_GENESIS_HASH}, {"units": 3, "hash": "ab" * 32, "x": 1},
                                  [3, "ab" * 32], "3"])
@pytest.mark.parametrize("copy", ["empty", "bare records"])
def test_fixaf_gate_a_malformed_desk_journal_head_is_refused_before_the_journal_copy_is_read(tmp_path, head, copy):
    if copy == "empty":
        journal = []
    else:
        world, _path = J._fix11_market(tmp_path)
        J._plain_accepted(world)
        journal = list(world.market.journal())
        assert journal  # signed records only (an in-memory journal), no journal units
    desk = {M.JOB_LANES_KEY: {}, M.JOURNAL_HEAD_KEY: head}
    with pytest.raises(M.MarketError, match="journal head is not in its form"):
        M.gate_change_blockers({}, 2, journal=journal, old_gate_bp=2, desk_file=desk)


def test_fixaf_gate_keep_guard_a_well_formed_head_beside_bare_records_still_passes(tmp_path):
    world, _path = J._fix11_market(tmp_path)
    J._plain_accepted(world)
    journal = list(world.market.journal())
    for head in ({"units": 4, "hash": "ab" * 32}, None):
        desk = {M.JOB_LANES_KEY: {}, M.JOURNAL_HEAD_KEY: head}
        assert M.gate_change_blockers({}, 2, journal=journal, old_gate_bp=2, desk_file=desk) == []
