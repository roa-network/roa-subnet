"""FIX-AE1 M1/M2 (answer store): no answer is appended while the file ends with an unfinished line (the torn line is never sealed
by another job's write and stays damaged); a judging binding that already holds two judging records takes no further answer
and is reported; a store path that is a link is never followed (the read refuses).

On CANDIDATE-RELEASE-7 the next publication sealed the unfinished line into an ordinary answer, a legacy mixed binding took an
answer matching its first digest, and the read followed the link. Every test FAILS on RC7. Set-up: the five throwaway judges
of tests/test_merge_fixAB1_panel_liveness.py. Written on a host without pytest: the test server decides.
"""

from __future__ import annotations

import json
import os

import pytest

import test_merge_fixAB1_panel_liveness as L
from roa.judges import market_verdict as mv

FIXZ3_RULES = True
BINDING = L.BINDING


def _store(tmp_path):
    keys, rows = L._five()
    return keys, mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))


def _line(envelope):
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"))


def test_fixae1_m1_no_answer_is_appended_while_a_torn_line_exists(tmp_path):
    keys, store = _store(tmp_path)
    store.publish(L._batch(keys, "job-a"))
    family = sorted(keys)[0]
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write(_line(L._answer(keys[family], family, "job-b")))  # a complete answer text, no line end
    before = open(store.path, "rb").read()
    with pytest.raises(mv.PanelVerdictRefused, match="unfinished line"):
        store.publish([L._answer(keys[family], family, "job-c")])  # another job's answer
    assert open(store.path, "rb").read() == before  # nothing was appended, the torn line was not sealed
    assert any("unfinished last line" in problem for problem in store.problems())
    with pytest.raises(mv.PanelVerdictRefused, match="damaged"):
        store.answer_of(family, "job-b", BINDING)  # still a damaged line for its own job


def test_fixae1_m2_a_binding_that_holds_two_judging_records_takes_no_answer(tmp_path):
    keys, store = _store(tmp_path)
    fam = sorted(keys)
    with open(store.path, "w", encoding="utf-8") as handle:  # a legacy store: two judging records under one binding
        handle.write(_line(L._answer(keys[fam[0]], fam[0], "job-a", judging="f" * 64)) + "\n")
        handle.write(_line(L._answer(keys[fam[1]], fam[1], "job-a", judging="e" * 64)) + "\n")
    with pytest.raises(mv.PanelVerdictRefused, match="two judging records"):
        store.publish([L._answer(keys[fam[2]], fam[2], "job-a", judging="f" * 64)])
    assert any("name 2 judging records" in problem for problem in store.problems())


def test_fixae1_m2_keep_guard_a_clean_binding_still_takes_its_answers(tmp_path):
    keys, store = _store(tmp_path)
    store.publish(L._batch(keys, "job-a"))
    assert len(store.answers_for("job-a", BINDING)) == 5


def test_fixae1_store_path_that_is_a_link_is_never_followed(tmp_path):
    keys, store = _store(tmp_path)
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("", encoding="utf-8")
    os.symlink(target, store.path)
    with pytest.raises(OSError):  # RC7 read through the link as an empty store
        store.answer_of(sorted(keys)[0], "job-a", BINDING)
