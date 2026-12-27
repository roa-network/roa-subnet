"""FIX-AB part 1, item 4 (d) (RC4 audit review M1; an owner ruling; an owner ruling): the appeal check of a REFUSED
SEEDED task keeps working when the marketplace reads the five senior judges' panel answers from the answer store.

RC4 had ONE reader (appeal_answer_of) for two record kinds: the Q2 seeded-refusal appeal answers (judge, job,
appeal_sha256; DEF.verify_appeal_proofs) and the panel answers (judge, job, panel binding). RUNBOOK section 8 told the
operator to configure the panel answer store there, which refuses every Q2 appeal ('no signed answer'). Now the panel
reader is its own setting (panel_answer_of); appeal_answer_of stays the Q2 reader.

- test_fixAB1_4d_..._separate_readers: FAILS on an earlier candidate tree (Marketplace takes no panel_answer_of).
- test_fixAB1_4d_keep_guard_...: the RC4 single-reader set-up still refuses the Q2 appeal (documents why the setting
  is apart; passes on both trees).
Runs with the conftest seam for the review mark (this file does not say FIXZ3_RULES, as test_defs_j1_j7): the subject is
the Q2 appeal answers. Written on a host without pytest: NOT run here; the test server decides. Throwaway keys only.
"""

from __future__ import annotations

import pytest

import _eco_util
import test_defs_j1_j7 as J
from _eco_util import H, NETUID, TAO, make_world
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.judges import market_verdict as mv


def _market(world, store, **readers):
    """make_world's marketplace, with the panel answer store configured as given."""
    world.market = M.Marketplace(netuid=NETUID, params=world.params, members=world.members, ledger=world.ledger,
                                 oracle=world.oracle, desk=world.desk, clock=world.clock,
                                 seed_of=lambda job_id: b"\x07" * 32,
                                 category_decision=J._decision(world, DEF.CATEGORIES),
                                 category_signer=world.addr("registry"), appeal_judges=_eco_util.APPEAL_JUDGES,
                                 **readers)
    return world.market


def test_fixAB1_4d_a_seeded_refusal_appeal_is_upheld_with_the_panel_store_and_the_q2_reader_kept_apart(tmp_path):
    world = make_world()
    store = mv.PanelAnswerStore(tmp_path / "panel-answers.jsonl", mv.PanelJudges([]))
    m = _market(world, store, appeal_answer_of=_eco_util.appeal_answer_of, panel_answer_of=store.answer_of)
    J._seed_refused(world)
    m.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # an owner ruling: the ordinary review mark first
    m.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **J._ap(world, "seed-1", J._appeal(3)))  # 3 of 5 uphold (Q2)
    settled = m.settle("seed-1")
    assert settled is not None and settled.gross_units == 1 * TAO and settled.credit_bp == 0


def test_fixAB1_4d_keep_guard_one_reader_for_both_kinds_refuses_the_q2_appeal(tmp_path):
    world = make_world()
    store = mv.PanelAnswerStore(tmp_path / "panel-answers.jsonl", mv.PanelJudges([]))
    m = _market(world, store, appeal_answer_of=store.answer_of)  # the RC4 RUNBOOK set-up
    J._seed_refused(world)
    m.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    with pytest.raises(M.MarketError, match="Q2"):
        m.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **J._ap(world, "seed-1", J._appeal(3)))
    assert m.status("seed-1") == M.STATUS_REVIEW
