"""the panel answer store - one judging record per judging under the writer lock, an unfinished (torn) last line
that parses is damage, answer lines whose signature does not hold are reported, a market file that cannot be checked
refuses cleanly, the store path is never followed through a link, and a resume refuses when the store file was replaced
between the read of its answers and its sync.

On an earlier release publish() keyed its uniqueness by (judge, job, binding) only, so answers of two judging records
could sit under one judging; a torn last line whose text parsed was read as an answer; problems() listed only lines
that were not in the form of an answer; a stat error other than "no such file" on a market file escaped as a raw
OSError; publish() and sync() followed a link at the store path; resume synced whatever file was at the path; a store
path spelled with ".." was collapsed lexically and taken by panel_settings_problem.

Set-ups: tests/test_merge_fixAB1_panel_liveness.py (stand-alone store with five throwaway judges) and the Rig of
tests/test_merge_fixAA2_panel_verdict_e2e.py. Every test except the keep guard FAILS on earlier release. Written on a host without
pytest: the test suite decides.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
import test_merge_fixAB1_panel_liveness as L
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.judges import market_verdict as mv

FIXZ3_RULES = True  # the real gate (as the e2e module)
BINDING = L.BINDING


def _store(tmp_path):
    keys, rows = L._five()
    return keys, mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))


def test_one_judging_record_per_judging_under_the_writer_lock(tmp_path):
    keys, store = _store(tmp_path)
    families = sorted(keys)
    store.publish([L._answer(keys[f], f, "job-a", judging="f" * 64) for f in families[:4]])
    before = open(store.path, "rb").read()
    with pytest.raises(mv.PanelVerdictRefused, match="another judging record"):  # earlier release: appended
        store.publish([L._answer(keys[families[4]], families[4], "job-a", judging="e" * 64)])
    assert open(store.path, "rb").read() == before
    # the same judging record fills the fifth answer (keep guard of the rule)
    store.publish([L._answer(keys[families[4]], families[4], "job-a", judging="f" * 64)])
    assert len(store.answers_for("job-a", BINDING)) == 5


def test_a_torn_last_line_that_parses_is_damage_and_is_reported(tmp_path):
    keys, store = _store(tmp_path)
    store.publish(L._batch(keys, "job-a"))
    family = sorted(keys)[0]
    whole = json.dumps(L._answer(keys[family], family, "job-b"), sort_keys=True, separators=(",", ":"))
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write(whole)  # a complete answer text, but its line end was never written
    with pytest.raises(mv.PanelVerdictRefused, match="damaged"):  # earlier release: read as an answer
        store.answer_of(keys[family].ss58_address, "job-b", BINDING)
    assert any("unfinished last line" in problem and "job-b" in problem for problem in store.problems())
    assert store.answer_of(keys[family].ss58_address, "job-a", BINDING)["job_id"] == "job-a"  # other jobs go on


def test_an_answer_line_whose_signature_does_not_hold_is_reported(tmp_path):
    keys, store = _store(tmp_path)
    store.publish(L._batch(keys, "job-a"))
    stranger = throwaway_keypair()  # a key on no judge list
    line = json.dumps(L._answer(stranger, "fam-x", "job-z"), sort_keys=True, separators=(",", ":"))
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    assert any("signature does not hold" in problem and "job-z" in problem
               for problem in store.problems())  # earlier release: not listed (the line has the form of an answer)


def test_a_market_file_that_cannot_be_checked_refuses_cleanly(tmp_path):
    keys, store = _store(tmp_path)
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    with pytest.raises(mv.PanelVerdictRefused, match="cannot be checked"):  # earlier release: NotADirectoryError escaped
        store.publish(L._batch(keys, "job-a"), protected=[str(blocker / "below-a-file")])
    assert not os.path.exists(store.path) or open(store.path, "rb").read() == b""


def test_a_link_at_the_store_path_is_never_followed(tmp_path):
    keys, rows = L._five()
    target = tmp_path / "elsewhere.jsonl"
    target.write_bytes(b"")
    link = tmp_path / "answers.jsonl"
    os.symlink(target, link)
    store = mv.PanelAnswerStore(link, mv.PanelJudges(rows))
    with pytest.raises(mv.PanelVerdictRefused):  # earlier release: written through the link
        store.publish(L._batch(keys, "job-a"))
    assert target.read_bytes() == b""


def _refused_once(monkeypatch):
    real = M.Marketplace.verdict
    fired = []

    def refused_once(self, *args, **kwargs):
        if not fired:
            fired.append(1)
            raise M.MarketError("TEST: a passing refusal (the Desk file could not be saved)")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(M.Marketplace, "verdict", refused_once)


def test_resume_refuses_when_the_store_file_is_replaced_after_its_answers_were_read(tmp_path, monkeypatch):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    with monkeypatch.context() as patch:
        _refused_once(patch)
        with pytest.raises(M.MarketError, match="passing refusal"):
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert len(E2E._answers_on_disk(rig)) == 5 and m.status("job-1") == M.STATUS_REVIEW
    real = rig.store.answers_for

    def read_then_replace(job_id, binding):
        out = real(job_id, binding)
        copy = str(tmp_path / "replacement.jsonl")
        shutil.copyfile(rig.store.path, copy)
        os.replace(copy, rig.store.path)  # another file (same bytes) now sits at the path
        return out

    with monkeypatch.context() as patch:
        patch.setattr(rig.store, "answers_for", read_then_replace)
        with pytest.raises(mv.PanelVerdictRefused, match="replaced"):  # earlier release: synced the new file and gave the verdict
            mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    assert m.status("job-1") == M.STATUS_REVIEW
    # keep guard: with the file left as it is, the same batch gives the verdict
    signed = mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]


def test_a_file_sync_failure_still_refuses_resume(tmp_path, monkeypatch):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    with monkeypatch.context() as patch:
        _refused_once(patch)
        with pytest.raises(M.MarketError, match="passing refusal"):
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    real_fsync = os.fsync

    def no_fsync(fd):
        raise OSError(5, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(mv.os, "fsync", no_fsync)
        with pytest.raises(mv.PanelVerdictRefused, match="file sync"):
            mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    assert os.fsync is real_fsync and m.status("job-1") == M.STATUS_REVIEW


# ------------------------------------------------------------------ the answer store path spelling

def test_an_answer_store_path_spelled_with_a_dot_dot_step_is_refused(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    (tmp_path / "sub").mkdir()
    spelled = os.path.join(str(tmp_path), "sub", "..", os.path.basename(rig.store.path))
    problem = m.panel_settings_problem(m._panel_reader(), rig.judges.authorised(), spelled)
    assert problem is not None and '".."' in problem  # earlier release: None (the lexical reading is the store itself)
