"""FIX-AF2: (1) give_panel_verdict reads the market's panel binding again after the earlier-answers read, right before it
signs, and requires it to equal the binding of the verified snapshot: a binding change during the store read signs nothing
and appends nothing (the panel result is not read again); (2) the snapshot refuses a finalized record whose flags is not a
dict or does not name held_q_bp (no empty-dict default), and a held result is refused on the give path and leaves nothing
for the resume path; (3) the snapshot is an owned deep copy: since FIX-AF3 the ORIGINAL record is validated and hashed
first, then the private copy is taken and checked against it, so a dict the accessor still shares and that changes after
the check never reaches the signed answers.

(1), the missing/odd flags cases of (2) and (3) FAIL on CANDIDATE-RELEASE-9 (RC9 signed and appended under the old binding;
RC9 read missing flags as "not held"; RC9 signed the shared dict). The held-mark case of (2) is a keep/coverage guard (RC9
refused it too). Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py. Throwaway keys only. Written on a host
without pytest: the test server decides.
"""

from __future__ import annotations

import json

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges._canon import canonical_sha256
from roa.judges.service import ItemResult

FIXZ3_RULES = True  # the real gate (as the e2e module)


def _counting_seal(monkeypatch):
    seals = {"n": 0}
    real_seal = S.seal

    def counting(*args, **kwargs):
        seals["n"] += 1
        return real_seal(*args, **kwargs)

    monkeypatch.setattr(S, "seal", counting)
    return seals


def _forged(result, change):
    """A finalized record changed by change() and re-hashed consistently; the live result reports the same record (so
    only the field checks of the snapshot can refuse it)."""
    record = result.finalized_record()
    change(record)
    record.pop("record_sha256")
    record["record_sha256"] = canonical_sha256(record)
    result.finalized_record = lambda: json.loads(json.dumps(record))  # instance attributes
    result.to_dict = lambda *args, **kwargs: json.loads(json.dumps(record))
    return record


# ------------------------------------------------------------------ (1) the binding is read again before signing


def test_fixaf2_a_binding_change_during_the_store_read_signs_and_appends_nothing(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    real_binding = m.panel_binding_of
    real_read = rig.store.answers_for
    state = {"moved": False, "result_reads": 0}

    def binding(job_id):
        info = dict(real_binding(job_id))
        if state["moved"]:
            info["panel_sha256"] = "ab" * 32  # the job moved to a fresh binding while the store was read
        return info

    def read(job_id, panel_sha256):
        out = real_read(job_id, panel_sha256)
        state["moved"] = True
        return out

    def finalized():
        state["result_reads"] += 1
        return ItemResult.finalized_record(result)

    monkeypatch.setattr(m, "panel_binding_of", binding)
    monkeypatch.setattr(rig.store, "answers_for", read)
    result.finalized_record = finalized
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="panel binding changed while the earlier answers were read"):
        mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert state["result_reads"] == 1  # the panel result was not read again
    assert seals["n"] == 0  # nothing was signed
    assert E2E._answers_on_disk(rig) == []  # nothing was appended
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


# ------------------------------------------------------------------ (2) flags must name held_q_bp; held is refused


@pytest.mark.parametrize("change", ["flags removed", "flags None", "flags a list", "held_q_bp removed"])
@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf2_a_record_without_its_held_mark_flag_is_refused(tmp_path, monkeypatch, change, path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    assert isinstance(result.finalized_record().get("flags"), dict)  # the genuine record carries the flag

    def edit(record):
        if change == "flags removed":
            record.pop("flags", None)
        elif change == "flags None":
            record["flags"] = None
        elif change == "flags a list":
            record["flags"] = []
        else:
            record["flags"].pop("held_q_bp", None)

    _forged(result, edit)
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="held-mark flag"):
        if path == "sign":
            mv.sign_panel_answers(m, "job-1", result, rig.judges)
        else:
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0 and E2E._answers_on_disk(rig) == []
    assert rig.files.read() == before and len(m.journal()) == units


def test_fixaf2_a_held_result_is_refused_on_the_give_path_and_leaves_nothing_to_resume(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()

    def hold(record):
        record["flags"]["held_q_bp"] = record["q_bp"]

    _forged(result, hold)
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="the panel did not judge this item"):
        mv.sign_panel_answers(m, "job-1", result, rig.judges)
    with pytest.raises(mv.PanelVerdictRefused, match="the panel did not judge this item"):
        mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0 and E2E._answers_on_disk(rig) == []
    with pytest.raises(mv.PanelVerdictRefused, match="of the five answers"):
        mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)  # nothing was published: nothing to resume
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


# ------------------------------------------------------------------ (3) the snapshot is a deep copy


def test_fixaf2_a_shared_record_changed_after_the_check_never_reaches_the_answers(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    shared = result.finalized_record()
    expected = {seat["family_id"]: seat["mark_bp"] for seat in shared["seats"]}
    assert 1 not in expected.values()
    result.finalized_record = lambda: shared  # an accessor that hands out ONE shared dict

    def to_dict(*args, **kwargs):
        record = ItemResult.to_dict(result, *args, **kwargs)
        for seat in shared["seats"]:
            seat["mark_bp"] = 1  # the shared dict changes right after the one comparison
        shared["q_bp"] = 1
        return record

    result.to_dict = to_dict
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    answers = [S.parse(envelope).record() for envelope in envelopes]
    assert {a["family_id"]: a["quality_bp"] for a in answers} == expected
    assert sorted(row["quality_bp"] for row in rows) == sorted(expected.values())


# ------------------------------------------------------------------ (4) problems() reports what halts the store


def test_fixaf2_problems_reports_an_unfinished_tail_of_white_space_only(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    with open(rig.store.path, "w", encoding="utf-8") as handle:
        handle.write("   ")  # no line end: publication is refused, and _scan skips it as a blank line
    assert any("white space only" in problem for problem in rig.store.problems())
    with open(rig.store.path, "w", encoding="utf-8") as handle:
        handle.write("\n")
    assert rig.store.problems() == []  # keep guard: a finished blank file reports nothing
    assert isinstance(mv.PanelAnswerStore, type)


def test_fixaf2_problems_reports_a_store_path_it_cannot_open(tmp_path):
    rig = E2E.Rig(tmp_path)
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("", encoding="utf-8")
    import os

    os.symlink(target, rig.store.path)  # O_NOFOLLOW: the store refuses to open a link
    problems = rig.store.problems()  # RC9 raised OSError here
    assert len(problems) == 1 and "cannot be opened or read" in problems[0]
