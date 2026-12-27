"""FIX-AF3: _panel_snapshot validates and hashes the ORIGINAL finalized record before it takes its owned copy.

RC10 (FIX-AF2) took the JSON round-trip copy first and hashed the copy: ordinary JSON encoding turns an integer, Boolean or
null dict key into a string and a tuple into a list, so a record that is not plain JSON, carrying a record_sha256 that
matches its NORMALIZED form, passed the own-hash check and was signed. RC9 hashed the original first (canonical_sha256
refuses a non-string key). FIX-AF3: (1) canonical_sha256 of the original body (any error refuses); (2) then the owned copy;
(3) the copy must equal the original and give the same hash. Every later check, the signing and the verdict use only the
copy.

The four non-JSON cases (int key, bool key, None key, tuple value) x (sign, give) FAIL on CANDIDATE-RELEASE-10: there they
are signed. The keep guard (a genuine record is still signed, and its answers carry the record's marks) passes on both.
Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py. Throwaway keys only. Written on a host without pytest: the
test server decides.

FIX-AF4: each case asserts the exact refusal of its branch (a non-string key: "is not plain JSON (a non-string key ..."
at the first traversal; a tuple: "is not plain JSON (its owned copy differs from it)" at the copy). Added: a shared dict
that changes size while the first traversal reads it (RuntimeError) is the same not-plain-JSON refusal, and a live
record without its record_sha256 is refused (never a KeyError). Both added cases FAIL on CANDIDATE-RELEASE-11 (the
RuntimeError / KeyError escaped). A store whose parent folder is missing reports a problem line.
"""

from __future__ import annotations

import copy
import json

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges._canon import canonical_sha256

FIXZ3_RULES = True  # the real gate (as the e2e module)


def _counting_seal(monkeypatch):
    seals = {"n": 0}
    real_seal = S.seal

    def counting(*args, **kwargs):
        seals["n"] += 1
        return real_seal(*args, **kwargs)

    monkeypatch.setattr(S, "seal", counting)
    return seals


def _not_plain(result, change):
    """The genuine finalized record changed by change() so that it is no longer plain JSON; its record_sha256 is the hash
    of its JSON-NORMALIZED body (what a copy-first check computes), and the live result reports that same hash."""
    record = result.finalized_record()
    change(record)
    record.pop("record_sha256")
    record["record_sha256"] = canonical_sha256(json.loads(json.dumps(record)))
    result.finalized_record = lambda: copy.deepcopy(record)  # keeps the non-string keys and the tuple
    result.to_dict = lambda *args, **kwargs: copy.deepcopy(record)
    return record


CHANGES = {
    "int key": lambda record: record["flags"].__setitem__(1, "x"),
    "bool key": lambda record: record["flags"].__setitem__(True, "x"),
    "None key": lambda record: record["flags"].__setitem__(None, "x"),
    "tuple value": lambda record: record.__setitem__("extra", (1, 2)),
}

# FIX-AF4: the exact refusal of each branch
NOT_PLAIN_FIRST = (r"the finalized judging record is not plain JSON \(a non-string key or a value that is not JSON, or "
                   r"it changed while it was read\): nothing is signed")
NOT_PLAIN_COPY = r"the finalized judging record is not plain JSON \(its owned copy differs from it\): nothing is signed"
EXPECTED = {"int key": NOT_PLAIN_FIRST, "bool key": NOT_PLAIN_FIRST, "None key": NOT_PLAIN_FIRST,
            "tuple value": NOT_PLAIN_COPY}


@pytest.mark.parametrize("change", sorted(CHANGES))
@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf3_a_record_that_is_not_plain_json_is_refused_before_anything_is_signed(tmp_path, monkeypatch, change,
                                                                                    path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    _not_plain(result, CHANGES[change])
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match=EXPECTED[change]):
        if path == "sign":
            mv.sign_panel_answers(m, "job-1", result, rig.judges)
        else:
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0  # nothing was signed
    assert E2E._answers_on_disk(rig) == []  # nothing was appended
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


class _Shifting(dict):
    """A dict an accessor still shares that gains a key while it is traversed (dict changed size during iteration)."""

    def items(self):
        pairs = iter(dict.items(self))
        first = next(pairs)
        yield first
        self["late-" + str(len(self))] = "x"
        yield from pairs


def _refused_with_nothing_written(rig, m, mv, result, path, monkeypatch, match):
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match=match):
        if path == "sign":
            mv.sign_panel_answers(m, "job-1", result, rig.judges)
        else:
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0  # nothing was signed
    assert E2E._answers_on_disk(rig) == []  # nothing was appended
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf4_a_record_that_changes_while_it_is_read_is_refused_as_not_plain_json(tmp_path, monkeypatch, path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    record = result.finalized_record()
    record["flags"].setdefault("pad", "x")  # two entries at least, so the traversal goes on after the change
    record.pop("record_sha256")
    record["record_sha256"] = canonical_sha256(record)

    def shifting():
        out = json.loads(json.dumps(record))
        out["flags"] = _Shifting(out["flags"])
        return out

    result.finalized_record = shifting
    result.to_dict = lambda *args, **kwargs: json.loads(json.dumps(record))
    _refused_with_nothing_written(rig, m, mv, result, path, monkeypatch, NOT_PLAIN_FIRST)


@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf4_a_live_record_without_its_record_sha256_is_refused(tmp_path, monkeypatch, path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    record = result.finalized_record()
    lost = {key: value for key, value in record.items() if key != "record_sha256"}
    result.to_dict = lambda *args, **kwargs: json.loads(json.dumps(lost))  # the live record lost its digest
    _refused_with_nothing_written(rig, m, mv, result, path, monkeypatch, "changed after its judging completed")


def test_fixaf3_keep_a_genuine_record_is_still_signed_from_its_own_marks(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    record = result.finalized_record()
    expected = {seat["family_id"]: seat["mark_bp"] for seat in record["seats"]}
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    answers = [S.parse(envelope).record() for envelope in envelopes]
    assert judging == record["record_sha256"] and len(answers) == 5
    assert {a["family_id"]: a["quality_bp"] for a in answers} == expected
    binding = m.panel_binding_of("job-1")
    assert all(a["panel_sha256"] == binding["panel_sha256"] for a in answers)


def test_fixaf3_problems_on_an_answer_store_not_yet_created_or_empty_reports_nothing(tmp_path):
    import os

    rig = E2E.Rig(tmp_path)
    if os.path.lexists(rig.store.path):
        os.replace(rig.store.path, str(tmp_path / "moved-away.jsonl"))
    assert not os.path.lexists(rig.store.path)
    assert rig.store.problems() == []  # not yet created: no answer published yet (the first publish creates it)
    with open(rig.store.path, "w", encoding="utf-8"):
        pass  # zero bytes
    assert rig.store.problems() == []


def test_fixaf4_problems_reports_a_missing_answer_store_folder(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    store = mv.PanelAnswerStore(tmp_path / "no-such-folder" / "panel-answers.jsonl", rig.judges)
    problems = store.problems()
    assert len(problems) == 1 and "folder does not exist" in problems[0]
