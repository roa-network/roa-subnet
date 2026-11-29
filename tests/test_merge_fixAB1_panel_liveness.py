"""FIX-AB part 1, item 4 (RC4 audits review M4 (a)(b)(c), review M1 + L, review M; owner job 'the five-judge step can never get
stuck'): roa/judges/market_verdict.py and Marketplace.panel_settings_problem.

(a) a verdict the market refused AFTER the five answers were published is given again from the stored answers
    (resume_panel_verdict), across a restart; a FRESH panel result for that judging is refused before anything is
    signed (one answer per judging: the marks are never drawn twice);
(b) a judge identity rotated or removed no longer breaks later publications (RC4 re-opened every stored line against the
    CURRENT judge list); a retired identity is read-only (its answers verify, it signs nothing new); an identity listed
    nowhere is never taken;
(c) one damaged line refuses only the job it belongs to, with a clear text; other jobs are read and published; an
    unfinished last line is never sealed by another append: a new line is refused while it exists (owner #12209);
(e) the marketplace's settings are checked BEFORE any answer is written: another panel reader, a signing judge outside
    the authorised list, the store at one of the market's own files, and a Q2 appeal's appeal_answers are all refused
    with nothing signed or written; with panel_answer_of set apart from appeal_answer_of the dispute verdict goes through.
The Q2 seeded-appeal side of (d) is in tests/test_merge_fixAB1_q2_panel_reader.py.

Every test FAILS on an earlier candidate tree (RC4): no resume_panel_verdict, no PanelJudges(retired=...), the whole store
refused on one damaged line, answers written before the settings refuse, no panel_answer_of. Real gate (FIXZ3_RULES).
Set-up: tests/test_merge_fixAA2_panel_verdict_e2e.py (Rig: real JudgeService with stub providers, the three market files,
the answer store file). Written on a host without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import json
import os

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixAA2_panel_verdict_e2e as E2E
import test_merge_fixI_part_decisions as I
from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges import market_verdict as mv

FIXZ3_RULES = True  # the real gate (tests/conftest.py _roa_market_before_fixZ3 does NOT put it aside here)
BINDING = "e" * 64


def _rebuild(rig, **over):
    """The judging host's marketplace started again on the same three files, with other settings."""
    U.gone(rig.world)
    w = rig.world
    w.ledger = E.EscrowLedger.load(rig.files.ledger, w.oracle, w.clock)
    settings = dict(netuid=w.market._netuid, params=w.params, members=w.members, ledger=w.ledger, oracle=w.oracle,
                    desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32,
                    category_decision=J._decision(w, DEF.CATEGORIES), category_signer=w.addr("registry"),
                    appeal_judges=rig.judges.authorised(), appeal_answer_of=rig.store.answer_of,
                    desk_counter_path=str(rig.files.desk), journal_path=str(rig.files.journal),
                    ledger_path=str(rig.files.ledger), hold_decision_signer=I.PERSON.ss58_address,
                    hold_decision_key_type=signer_key_type(I.PERSON))
    settings.update(over)
    w.market = M.Marketplace(**settings)
    return w.market


def _five(n=5):
    keys = {f"fam-{i}": throwaway_keypair() for i in range(n)}
    rows = [mv.PanelJudge(judge_id=key.ss58_address, family_id=family, key_type=signer_key_type(key), signer=key)
            for family, key in keys.items()]
    return keys, rows


def _answer(key, family, job_id, mark=7000, judging="f" * 64):
    record = {"schema": mv.PANEL_ANSWER_SCHEMA, "netuid": 1, "judge": key.ss58_address, "family_id": family,
              "job_id": job_id, "delivery_sha256": "d" * 64, "drand_round": 1, "phase": "dispute", "quality_bp": mark,
              "panel_sha256": BINDING, "reopen_sha256": None, "judging_record_sha256": judging}
    return S.seal(record, S.DOMAIN_PANEL_ANSWER, key).to_dict()


def _line_count(path):
    with open(path, encoding="utf-8") as handle:
        return len([line for line in handle.read().splitlines() if line.strip()])


def _batch(keys, job_id):
    return [_answer(key, family, job_id) for family, key in keys.items()]


# ---------------------------------------------------------------- (a) resume after a refused verdict


def test_fixAB1_4a_a_refused_verdict_is_given_again_from_the_stored_answers_after_a_restart(tmp_path, monkeypatch):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    real = M.Marketplace.verdict
    fired = []

    def refused_once(self, *args, **kwargs):
        if not fired:
            fired.append(1)
            raise M.MarketError("TEST: a passing refusal (the Desk file could not be saved)")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "verdict", refused_once)
        with pytest.raises(M.MarketError, match="passing refusal"):
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert len(E2E._answers_on_disk(rig)) == 5 and m.status("job-1") == M.STATUS_REVIEW  # published, no verdict
    rig.restart()  # the process that held the panel result is gone
    m = rig.world.market
    for k, family in enumerate(sorted(rig.keys)):
        rig.stub.behaviour[family] = {"mark": [0.3, 0.4, 0.5, 0.45, 0.35, 0.55, 0.2, 0.25][k % 8]}
    fresh = rig.judge()  # a new judging of the same binding: other marks, another record
    assert fresh.to_dict()["record_sha256"] != result.to_dict()["record_sha256"]
    with pytest.raises(mv.PanelVerdictRefused, match="resume_panel_verdict"):
        mv.give_panel_verdict(m, "job-1", fresh, rig.judges, rig.store)  # never signed over the stored answers
    assert len(E2E._answers_on_disk(rig)) == 5
    signed = mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    record = S.parse(signed).record()
    assert record["quality_bp"] == result.q_bp and record["proof_sha256"] == result.to_dict()["record_sha256"]
    assert record["panel_sha256"] == m.panel_binding_of("job-1")["panel_sha256"]
    assert {row["judge"] for row in record["panel_answers"]} == {
        rig.judges.for_family(seat.family_id).judge_id for seat in result.seats}
    assert len(E2E._answers_on_disk(rig)) == 5  # nothing new written
    rig.restart()


def test_fixAB1_4a_resume_with_fewer_than_five_stored_answers_is_refused_and_writes_nothing(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    envelopes, _rows, _judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    rig.store.publish(envelopes[:4])
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="4 of the five"):
        mv.resume_panel_verdict(m, "job-1", rig.judges, rig.store)
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW
    # the SAME panel result fills the missing answer and gives the verdict
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert S.parse(signed).record()["quality_bp"] == result.q_bp and len(E2E._answers_on_disk(rig)) == 5


# ---------------------------------------------------------------- (b) judge identity change


def test_fixAB1_4b_a_rotated_judge_identity_never_breaks_later_publications_and_a_retired_one_is_read_only(tmp_path):
    keys, rows = _five()
    store = mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))
    store.publish(_batch(keys, "job-a"))
    old = next(row for row in rows if row.family_id == "fam-0")
    new_key = throwaway_keypair()
    rotated = [row if row.family_id != "fam-0" else
               mv.PanelJudge(judge_id=new_key.ss58_address, family_id="fam-0", key_type=signer_key_type(new_key),
                             signer=new_key) for row in rows]
    judges = mv.PanelJudges(rotated, retired=[mv.PanelJudge(judge_id=old.judge_id, family_id="fam-0",
                                                            key_type=old.key_type)])
    assert old.judge_id not in judges.authorised() and new_key.ss58_address in judges.authorised()
    store2 = mv.PanelAnswerStore(store.path, judges)
    later = [_answer(new_key, "fam-0", "job-b")] + [_answer(keys[f], f, "job-b") for f in keys if f != "fam-0"]
    store2.publish(later)  # RC4: refused (job-a's line of the old identity re-opened against the current list)
    assert store2.answer_of(new_key.ss58_address, "job-b", BINDING)["job_id"] == "job-b"
    assert store2.answer_of(old.judge_id, "job-a", BINDING)["quality_bp"] == 7000  # retired: still verifies
    lines = _line_count(store2.path)
    with pytest.raises(mv.PanelVerdictRefused, match="retired"):
        store2.publish([_answer(keys["fam-0"], "fam-0", "job-c")])  # a retired identity signs nothing new
    assert _line_count(store2.path) == lines
    store3 = mv.PanelAnswerStore(store.path, mv.PanelJudges(rotated))  # the old identity listed nowhere
    store3.publish([_answer(new_key, "fam-0", "job-d")])  # still not broken
    with pytest.raises(Exception):
        store3.answer_of(old.judge_id, "job-a", BINDING)  # an identity on no list is never taken


# ---------------------------------------------------------------- (c) one damaged line


def test_fixAB1_4c_one_damaged_line_refuses_its_own_job_only_and_a_torn_last_line_refuses_every_publication(tmp_path):
    keys, rows = _five()
    store = mv.PanelAnswerStore(tmp_path / "answers.jsonl", mv.PanelJudges(rows))
    first = keys["fam-1"].ss58_address
    store.publish(_batch(keys, "job-a"))  # lines 1-5
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write("{not json\n")  # line 6: belongs to job-a (the answer line just before it)
    store.publish(_batch(keys, "job-b"))  # RC4: refused (the whole store was damaged)
    assert store.answer_of(first, "job-b", BINDING)["job_id"] == "job-b"
    with pytest.raises(mv.PanelVerdictRefused, match="damaged at line 6"):
        store.answer_of(first, "job-a", BINDING)
    with pytest.raises(mv.PanelVerdictRefused, match="job-a"):
        store.answers_for("job-a", BINDING)
    assert any(problem.startswith("line 6") for problem in store.problems())
    # an unfinished last line (a crash in the middle of a write) that names its job
    text = json.dumps(_answer(keys["fam-0"], "fam-0", "job-c"), sort_keys=True, separators=(",", ":"))
    torn = text[:text.index("job-c") + len("job-c")]
    with open(store.path, "a", encoding="utf-8") as handle:
        handle.write(torn)
    with pytest.raises(mv.PanelVerdictRefused, match="job-c"):
        store.publish(_batch(keys, "job-c"))  # its own job: clear refusal, nothing written
    assert open(store.path, encoding="utf-8").read().endswith(torn)
    # owner #12209: a torn last line is never sealed by another append (AE1b): the publication is refused, nothing is written
    with pytest.raises(mv.PanelVerdictRefused, match="unfinished line"):
        store.publish(_batch(keys, "job-d"))  # another job: refused while the torn line exists
    data = open(store.path, encoding="utf-8").read()
    assert data.endswith(torn) and torn + "\n" not in data  # the torn line is not sealed, nothing was appended
    assert store.answer_of(first, "job-d", BINDING) is None
    assert store.answer_of(first, "job-b", BINDING)["job_id"] == "job-b"
    with pytest.raises(mv.PanelVerdictRefused, match="job-c"):
        store.answer_of(first, "job-c", BINDING)


# ---------------------------------------------------------------- (e) settings before any answer is written


def test_fixAB1_4e_the_marketplace_settings_are_checked_before_any_answer_is_signed_or_written(tmp_path):
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    with pytest.raises(mv.PanelVerdictRefused, match="Q2 appeal"):
        mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store, appeal_sha256="a" * 64, appeal_answers=[])
    assert not os.path.exists(rig.store.path)
    other = _rebuild(rig, appeal_answer_of=lambda judge, job_id, binding: None)
    with pytest.raises(mv.PanelVerdictRefused, match="another reader"):
        mv.give_panel_verdict(other, "job-1", result, rig.judges, rig.store)
    short = _rebuild(rig, appeal_judges=rig.judges.authorised()[1:])
    with pytest.raises(mv.PanelVerdictRefused, match="authorised list"):
        mv.give_panel_verdict(short, "job-1", result, rig.judges, rig.store)
    assert not os.path.exists(rig.store.path)  # RC4 had written the five answers before any of these refusals
    journal = rig.files.journal.read_bytes()
    misplaced = mv.PanelAnswerStore(rig.files.journal, rig.judges)
    inside = _rebuild(rig, appeal_answer_of=misplaced.answer_of)
    with pytest.raises(mv.PanelVerdictRefused, match="own files"):
        mv.give_panel_verdict(inside, "job-1", result, rig.judges, misplaced)
    assert rig.files.journal.read_bytes() == journal

    def q2_reader(judge, job_id, appeal_sha256):
        raise AssertionError("the Q2 appeal reader is never asked for a panel answer")

    apart = _rebuild(rig, appeal_answer_of=q2_reader, panel_answer_of=rig.store.answer_of)
    signed = mv.give_panel_verdict(apart, "job-1", result, rig.judges, rig.store)
    record = S.parse(signed).record()
    assert record["quality_bp"] == result.q_bp and len(record["panel_answers"]) == 5
