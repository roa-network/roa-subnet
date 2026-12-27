"""FIX-AF1: the panel answers are checked, signed and published, and the verdict is asked, from ONE verified snapshot of the
finalized judging record (result.finalized_record(), its record_sha256 checked once against its content and against the
live result). The live result's seats and mark are never read again after that check.

On CANDIDATE-RELEASE-8 sign_panel_answers signed the LIVE result.seats after the check, and a snapshot whose content no
longer gave its own hash was signed: tests 1 and 2 FAIL on RC8; test 3 is the keep guard (passes on both). Set-up: the Rig
of tests/test_merge_fixAA2_panel_verdict_e2e.py. Throwaway keys only. Written on a host without pytest: the test server
decides.
"""

from __future__ import annotations

import json

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges.service import ItemResult

FIXZ3_RULES = True  # the real gate (as the e2e module)


def _changes_after_the_check(result):
    """The live result changes right after its one comparison with the finalized record (the check/sign boundary)."""
    calls = {"n": 0}

    def to_dict(*args, **kwargs):
        record = ItemResult.to_dict(result, *args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 1:
            for seat in result.seats:
                seat.mark_bp = 1
            result.q_bp = 1
        return record

    result.to_dict = to_dict  # an instance attribute, not one of the guarded fields
    return calls


def _marks_by_family(final):
    return {seat["family_id"]: seat["mark_bp"] for seat in final["seats"]}


def _signed_answers(envelopes):
    return [S.parse(envelope).record() for envelope in envelopes]


def test_fixaf1_live_seats_changed_after_the_check_are_never_signed_standalone(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()
    expected = _marks_by_family(final)
    assert 1 not in expected.values()
    calls = _changes_after_the_check(result)
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    assert calls["n"] == 1  # the live result was compared once and not read again
    assert judging == final["record_sha256"]
    answers = _signed_answers(envelopes)
    assert {a["family_id"]: a["quality_bp"] for a in answers} == expected
    assert sorted(row["quality_bp"] for row in rows) == sorted(expected.values())
    assert {a["judging_record_sha256"] for a in answers} == {final["record_sha256"]}


def test_fixaf1_live_seats_and_mark_changed_after_the_check_never_reach_the_answers_or_the_verdict(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()
    expected = _marks_by_family(final)
    asked = []
    real = m.verdict

    def spy(job_id, q_bp, *args, **kwargs):
        asked.append((q_bp, [row["quality_bp"] for row in kwargs.get("panel_answers", [])]))
        return real(job_id, q_bp, *args, **kwargs)

    monkeypatch.setattr(m, "verdict", spy)
    calls = _changes_after_the_check(result)
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert calls["n"] == 1
    assert len(asked) == 1 and asked[0][0] == final["q_bp"] != 1
    assert sorted(asked[0][1]) == sorted(expected.values())
    stored = [S.parse(line).record() for line in E2E._answers_on_disk(rig)]
    assert {a["family_id"]: a["quality_bp"] for a in stored} == expected
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]


@pytest.mark.parametrize("tamper", ["seat mark", "panel mark", "seat family"])
@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf1_a_mismatched_snapshot_is_refused_before_anything_is_signed_or_published(tmp_path, monkeypatch, tamper,
                                                                                         path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    good = result.finalized_record()
    bad = json.loads(json.dumps(good))
    if tamper == "seat mark":
        bad["seats"][0]["mark_bp"] = int(bad["seats"][0]["mark_bp"]) + 1
    elif tamper == "panel mark":
        bad["q_bp"] = int(bad["q_bp"]) + 1
    else:
        bad["seats"][0]["family_id"] = bad["seats"][0]["family_id"] + "-other"
    assert bad["record_sha256"] == good["record_sha256"]  # the hash still names the record the service finalized
    result.finalized_record = lambda: json.loads(json.dumps(bad))  # an instance attribute
    seals = {"n": 0}
    real_seal = S.seal

    def counting(*args, **kwargs):
        seals["n"] += 1
        return real_seal(*args, **kwargs)

    monkeypatch.setattr(S, "seal", counting)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="does not match its own hash"):
        if path == "sign":
            mv.sign_panel_answers(m, "job-1", result, rig.judges)
        else:
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0  # nothing was signed
    assert E2E._answers_on_disk(rig) == []  # nothing was published
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


def test_fixaf1_keep_guard_the_normal_path_signs_publishes_and_gives_the_finalized_marks(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    final = result.finalized_record()
    expected = _marks_by_family(final)
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    assert judging == final["record_sha256"] and len(envelopes) == len(rows) == 5
    assert {a["family_id"]: a["quality_bp"] for a in _signed_answers(envelopes)} == expected
    assert mv.check_panel_result(m, "job-1", result) == m.panel_binding_of("job-1")
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]
    stored = [S.parse(line).record() for line in E2E._answers_on_disk(rig)]
    assert len(stored) == 5 and {a["family_id"]: a["quality_bp"] for a in stored} == expected
