"""FIX-AA part 2, item 1 (an owner ruling; RC3 audits review H2 + M (conftest seam / evidence), review M2, review M2;
an owner ruling): the five tier-S judges' signed answers go through the REAL judging path into Marketplace.verdict().

End to end, with NO hand-built rows and NO test answer dictionary (APPEAL_ANSWERS is not used): a judges-checked job is
posted with its rubric hash, its drand round is fixed, the payer disputes it; JudgeItem.for_market_job builds the item
from the market's own judge fields; JudgeService.judge (stub providers, no network) gives the 5 tier-S panel result;
roa.judges.market_verdict.give_panel_verdict signs one answer per seat with that family's tier-S judge key, publishes the
five to the durable PanelAnswerStore file and calls verdict(panel_answers=...); the marketplace reads every answer back
through the store's answer_of (its appeal_answer_of: signature, domain, judge = signer, key type on file) and signs the
rows into the verdict record. Two real restarts take it. And the refusals: an answer re-signed by another key, the store
gone or damaged, a panel drawn from another round, a 3-seat result, a result for another phase.

On CANDIDATE-RELEASE-3 (an earlier candidate tree) there is no producer at all (roa/judges/market_verdict.py does not exist;
nothing in roa/ passes panel_answers): every test FAILS there (ImportError inside each test). Runs with the real gate
(FIXZ3_RULES; the conftest seam is not used). Written on a host without pytest: NOT run here; the test server decides.
Throwaway keys only; stub providers (tests/test_judges_v10.Stub), no network.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_judges_v10 as v10
import test_merge_fixI_part_decisions as I
from _eco_util import make_world
from _ops_util import pulse
from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S
from roa.judges.service import JudgeItem, STATUS_JUDGED

FIXZ3_RULES = True  # the real gate (tests/conftest.py _roa_market_before_fixZ3 does NOT put it aside here)
RUBRIC_SHA = hashlib.sha256(v10.RUBRIC.encode("utf-8")).hexdigest()
BAD = "the five senior judges named for this verdict do not hold"


def _mv():
    """The producer module (absent on fixZ: the test fails there with ImportError)."""
    return importlib.import_module("roa.judges.market_verdict")


class Rig:
    """One validator host: the three market files, the answer store file, the tier-S judge identities, the judges."""

    def __init__(self, tmp_path):
        mv = _mv()
        self.files = U.Files(tmp_path)
        self.svc, self.stub, _ledger = v10.build()
        self.keys = {}
        rows = []
        for family in self.svc.schedule.draw_pool():
            if "S" in family.tiers:
                key = throwaway_keypair()
                self.keys[family.family_id] = key
                rows.append(mv.PanelJudge(judge_id=key.ss58_address, family_id=family.family_id,
                                          key_type=signer_key_type(key), signer=key))
        self.judges = mv.PanelJudges(rows)
        self.store = mv.PanelAnswerStore(tmp_path / "panel-answers.jsonl", self.judges)
        self.world = make_world()
        self.world.market = self.market()

    def market(self):
        w = self.world
        return M.Marketplace(netuid=w.market._netuid, params=w.params, members=w.members, ledger=w.ledger,
                             oracle=w.oracle, desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32,
                             category_decision=J._decision(w, DEF.CATEGORIES), category_signer=w.addr("registry"),
                             appeal_judges=self.judges.authorised(), appeal_answer_of=self.store.answer_of,
                             desk_counter_path=str(self.files.desk), journal_path=str(self.files.journal),
                             ledger_path=str(self.files.ledger), hold_decision_signer=I.PERSON.ss58_address,
                             hold_decision_key_type=signer_key_type(I.PERSON))

    def restart(self):
        old = self.world.market
        statuses = {job_id: old.status(job_id) for job_id in old._jobs}
        journal, before = old.journal(), self.files.read()
        U.gone(self.world)
        self.world.ledger = E.EscrowLedger.load(self.files.ledger, self.world.oracle, self.world.clock)
        self.world.market = self.market()
        new = self.world.market
        assert {job_id: new.status(job_id) for job_id in new._jobs} == statuses
        assert new.journal() == journal and new.replay_notes() == []
        assert self.files.read()[2] == before[2]

    def disputed(self):
        w = self.world
        J._delivered(w, rubric_sha256=RUBRIC_SHA)  # job-1: judges-checked, delivered, with its posted rubric hash
        w.market.fix_judge_round("job-1")  # the derived round (first quicknet round after the deadline)
        w.market.dispute(w.dispute_record("bob", "job-1"))
        assert w.market.status("job-1") == M.STATUS_REVIEW
        for k, family in enumerate(sorted(self.keys)):
            self.stub.behaviour[family] = {"mark": [0.7, 0.8, 0.9, 0.85, 0.75, 0.95, 0.6, 0.65][k % 8]}
        return w.market

    def judge(self, round_shift=0):
        m = self.world.market
        item = JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
        return self.svc.judge(item, pulse(int(m.judge_fields("job-1")["drand_round"]) + round_shift))


def _answers_on_disk(rig):
    if not os.path.exists(rig.store.path):
        return []
    return [json.loads(line) for line in open(rig.store.path, encoding="utf-8").read().splitlines() if line.strip()]


def test_fixAA2_1_a_dispute_verdict_through_the_real_judging_path_names_its_five_signed_judges_and_restarts(tmp_path):
    mv = _mv()
    rig = Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    assert result.status == STATUS_JUDGED and len(result.seats) == 5 and all(s.tier == "S" for s in result.seats)
    signed = mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    record = S.parse(signed).record()
    assert record["schema"] == M.VERDICT_SCHEMA and record["quality_bp"] == result.q_bp
    assert record["proof_sha256"] == result.to_dict()["record_sha256"]
    assert record["panel_sha256"] == m.panel_binding_of("job-1")["panel_sha256"]
    named = {row["judge"] for row in record["panel_answers"]}
    assert len(named) == 5 and named <= set(rig.judges.authorised())
    assert {rig.judges.for_family(seat.family_id).judge_id for seat in result.seats} == named
    lines = _answers_on_disk(rig)
    assert len(lines) == 5 and all(S.parse(line).domain == S.DOMAIN_PANEL_ANSWER for line in lines)
    for row in record["panel_answers"]:  # every row's proof is the hash of the judge's own stored, signed answer
        answer = rig.store.answer_of(row["judge"], "job-1", record["panel_sha256"])
        assert DEF.appeal_answer_sha256(answer) == row["proof_sha256"] and answer["quality_bp"] == row["quality_bp"]
    assert m.journal()[-1]["payload_sha256"] == signed["payload_sha256"]
    rig.restart()
    rig.restart()


def test_fixAA2_1_an_answer_re_signed_by_another_key_is_refused_and_nothing_is_kept(tmp_path):
    mv = _mv()
    rig = Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    stranger = throwaway_keypair()
    forged = S.seal(S.parse(envelopes[0]).record(), S.DOMAIN_PANEL_ANSWER, stranger).to_dict()  # same answer, other key
    with pytest.raises(Exception):
        rig.store.publish([forged])  # the store refuses it at publication
    with open(rig.store.path, "a", encoding="utf-8") as handle:  # ... and a hand-written line is caught at reading
        for envelope in [forged, *envelopes[1:]]:
            handle.write(json.dumps(envelope, sort_keys=True) + "\n")
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=BAD):
        m.verdict("job-1", result.q_bp, M.METHOD_JUDGES, judging, panel_answers=rows)
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


@pytest.mark.parametrize("damage", ["gone", "garbage"])
def test_fixAA2_1_an_unavailable_or_damaged_answer_store_refuses_the_verdict(tmp_path, damage):
    mv = _mv()
    rig = Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    rig.store.publish(envelopes)
    if damage == "gone":
        os.replace(rig.store.path, str(tmp_path / "moved-away.jsonl"))
    else:
        with open(rig.store.path, "a", encoding="utf-8") as handle:
            handle.write("{not json\n")
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(M.MarketError, match=BAD):
        m.verdict("job-1", result.q_bp, M.METHOD_JUDGES, judging, panel_answers=rows)
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


def test_fixAA2_1_a_panel_of_another_round_or_not_five_tier_s_or_another_phase_is_never_signed(tmp_path, monkeypatch):
    mv = _mv()
    rig = Rig(tmp_path)
    m = rig.disputed()
    other_round = rig.judge(round_shift=1)  # the service refuses an item off its posted round
    with pytest.raises(mv.PanelVerdictRefused):
        mv.give_panel_verdict(m, "job-1", other_round, rig.judges, rig.store)
    plain = rig.svc.judge(v10.item("job-1"), pulse(int(m.judge_fields("job-1")["drand_round"])))  # a 3-seat panel
    with pytest.raises(mv.PanelVerdictRefused):
        mv.give_panel_verdict(m, "job-1", plain, rig.judges, rig.store)
    good = rig.judge()
    real_binding = M.Marketplace.panel_binding_of

    def appeal_phase(self, job_id):
        return dict(real_binding(self, job_id), phase="appeal")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "panel_binding_of", appeal_phase)
        with pytest.raises(mv.PanelVerdictRefused, match="phase"):
            mv.give_panel_verdict(m, "job-1", good, rig.judges, rig.store)
    assert _answers_on_disk(rig) == [] and m.status("job-1") == M.STATUS_REVIEW  # nothing signed or published


def test_fixAA2_1_the_answer_store_keeps_one_answer_per_judge_and_judging(tmp_path):
    mv = _mv()
    rig = Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    envelopes, _rows, _judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    rig.store.publish(envelopes)
    rig.store.publish(envelopes)  # the same answers again: kept once
    assert len(_answers_on_disk(rig)) == 5
    record = dict(S.parse(envelopes[0]).record(), quality_bp=1234)
    family = record["family_id"]
    other = S.seal(record, S.DOMAIN_PANEL_ANSWER, rig.keys[family]).to_dict()
    with pytest.raises(mv.PanelVerdictRefused, match="one answer per judging"):
        rig.store.publish([other])
    assert len(_answers_on_disk(rig)) == 5
