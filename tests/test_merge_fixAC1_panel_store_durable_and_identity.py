"""R1 + R2 (the two answer-store points).

R1 (resume durability): earlier release's resume_panel_verdict read the five stored answers and asked the market for the verdict
without making sure the answer file and its folder were durable: a publication whose folder sync FAILED left a visible
batch that resume admitted. Now resume syncs the file and the folder first; a failure refuses (no verdict).

R2 (file collision): earlier release's guard compared real path NAMES only (a hard link of the journal passed) and did not name the
escrow ledger's bound file; nothing was checked on the file actually opened. Now the guard uses the books' alias rule and
FILE IDENTITY over every market file (incl. the bound ledger file and the write / lock paths), and publish() checks the
opened descriptor against them before it writes.

Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py. Every test except the keep guard FAILS on earlier release.
"""

from __future__ import annotations

import os

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M

FIXZ3_RULES = True


def test_resume_refuses_a_batch_whose_folder_sync_failed_until_it_is_durable(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()

    def no_sync(_path):
        raise OSError(5, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(mv, "_fsync_folder", no_sync)
        with pytest.raises(OSError):
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
        assert len(E2E._answers_on_disk(rig)) == 5  # the batch is visible, its durability is not known
        with pytest.raises(mv.PanelVerdictRefused, match="durable"):  # earlier release: the verdict was given
            mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    assert m.status("job-1") == M.STATUS_REVIEW  # no verdict was kept
    signed = mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)  # now synced: the same batch gives it
    assert signed["payload_sha256"] == m.journal()[-1]["payload_sha256"]


def _hard_link_of_journal(rig, tmp_path):
    alias = tmp_path / "panel-answers-alias.jsonl"
    os.link(rig.files.journal, alias)
    return alias


def test_a_hard_link_of_the_journal_is_refused_as_the_answer_store(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    alias = _hard_link_of_journal(rig, tmp_path)
    store = mv.PanelAnswerStore(alias, rig.judges)
    problem = m.panel_settings_problem(store.answer_of, rig.judges.authorised(), store.path)
    # (the market's reader is the Rig's store, so the reader rule answers first: ask with the right reader as well)
    assert problem is not None
    same_reader = m.panel_settings_problem(m._panel_reader(), rig.judges.authorised(), str(alias))
    assert same_reader is not None and "file identity" in same_reader  # earlier release: None (another name)
    journal = open(rig.files.journal, "rb").read()
    result = rig.judge()
    envelopes, _rows, _judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    with pytest.raises(mv.PanelVerdictRefused, match="own files"):  # earlier release: TypeError (no identity recheck at open)
        store.publish(envelopes, protected=m.panel_protected_paths())
    assert open(rig.files.journal, "rb").read() == journal  # nothing appended to the journal


def test_the_protected_files_include_the_bound_ledger_file_and_its_lock_paths(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    paths = m.panel_protected_paths()  # earlier release: AttributeError
    bound = m._ledger.durable_path
    assert bound is not None and bound in paths and bound + ".tmp" in paths
    assert os.path.realpath(str(rig.files.journal)) + M.WRITER_LOCK_SUFFIX in paths


def test_a_separate_store_file_still_publishes(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    assert m.panel_settings_problem(rig.store.answer_of, rig.judges.authorised(), rig.store.path) is None
    mv.give_panel_verdict(m, "job-1", rig.judge(), rig.judges, rig.store)
    assert len(E2E._answers_on_disk(rig)) == 5
