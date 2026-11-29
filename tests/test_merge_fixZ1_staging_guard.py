"""FIX-Z part 1, finding Z1-c (RC2 audit review H2; v15r2 H1, FIX-H NC-F3, FIX-J H-3, an owner ruling): ONE shared
staging guard. A job keeps at most one pending copy (the Desk file's crash copy of a signed step the journal may still
lack). No step stages its own copy over a copy whose payload_sha256 the journal does not hold yet - and no step goes on
WITHOUT its copy either (FIX-J H-3 let a full acceptance do that): the step is refused with PENDING_NOT_JOURNALED,
nothing changes (files, journal, job, the waiting copy), and once that copy is gone (the next start takes it through
the journal checks) the step is taken. A copy the journal DOES hold may be replaced (it is only a crash copy).

The waiting copy is put into memory the way test_judges_v15r5e (review L-3) does it: a signed record of the job the
journal does not hold (here: a supplier's dispute envelope that was never taken).

Consecutive cuts (keep guards, they hold on fixY too): a first step cut after its Desk save and before its journal unit,
then a restart and the next step -> the first record is in the journal exactly once and the second follows; a Desk
folder-flush failure on a step STOPS the marketplace (N3, an owner ruling) so no next step is staged on that memory, and the next
start replays the step exactly once; a next step whose Desk save fails (not renamed) changes nothing.

The refusal tests FAIL on CANDIDATE-RELEASE-2 (an earlier candidate tree): there accept() (part / refusal), dispute() and
verdict() replaced the waiting copy (_stage_review_copy / _stage_verdict_copy), the Rail F refusal and the full
acceptance went on (the full one with no copy of its own). Written on a host without pytest: NOT run here.
"""

from __future__ import annotations

import os

import pytest

import test_judges_v15_s1c as s1c
from _eco_util import APPEAL_ANSWERS, APPEAL_JUDGES, H, NETUID, appeal_answer_of
from roa.common.canonical import hash_canonical
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open
end_every_process = s1c.end_every_process
GUARD = "the Desk file still holds a signed record of this job that the journal lacks"
#: FIX-Z5: the five senior judges' marks of the dispute verdicts below (median 9000 = the verdict's mark)
PANEL_MARKS = (9000, 8000, 9500, 9000, 7000)


def _judges(market):
    """FIX-Z5: the judges' configuration a validator hands its marketplace (the authorised tier-S judges and the reader
    of their signed answers; tests/_eco_util, as the defs worlds pass them). The s1c Host passes none."""
    market._appeal_judges = frozenset(APPEAL_JUDGES)
    market._appeal_answer_of = appeal_answer_of
    return market


def _panel(market, job_id):
    """FIX-Z5 (an owner ruling; an owner ruling): a dispute verdict names the FIVE senior judges who gave it
    (FIX-Z3-1). These tests' verdicts are dispute verdicts (after a refusal) taken after a monkeypatch.undo(), which also
    undoes the conftest seam (_roa_market_before_fixZ3) - so they run under the real Q-2 gate and give valid panel answers,
    built as tests/test_merge_fixZ3_panel_evidence._rows builds them (each judge's answer published, its proof = the hash
    of that answer). On a tree before FIX-Z3 (CANDIDATE-RELEASE-2 = fixY: no panel_answers parameter, no gate) nothing is
    added, so these keep guards run there exactly as before."""
    if not hasattr(M.Marketplace, "_panel_evidence"):
        return {}
    _judges(market)
    job = market._jobs[job_id]
    rnd = market.judge_round_for(job.record["deadline_utc"])
    phase = "appeal" if job.appealed else "dispute"
    binding = hash_canonical({"netuid": market._netuid, "job_id": job_id, "delivery_sha256": job.delivery_sha256,
                              "drand_round": rnd, "phase": phase})
    rows = []
    for i, mark in enumerate(PANEL_MARKS):
        answer = {"judge": f"judge-{i}", "job_id": job_id, "delivery_sha256": job.delivery_sha256, "drand_round": rnd,
                  "phase": phase, "quality_bp": mark, "panel_sha256": binding}
        APPEAL_ANSWERS[(answer["judge"], job_id, binding)] = answer
        rows.append({"judge": answer["judge"], "tier": "S", "local": False, "job_id": job_id,
                     "delivery_sha256": job.delivery_sha256, "drand_round": rnd, "phase": phase, "quality_bp": mark,
                     "proof_sha256": DEF.appeal_answer_sha256(answer)})
    return {"panel_answers": rows}


def _delivered(tmp_path, job_id="j", **over):
    host, w = s1c._first(tmp_path)
    if "rail" in over:
        s1c._post(w, job_id, **over)  # Rail F: the poster accepts or refuses (no judges' check needed)
    else:
        s1c._post(w, job_id, check=M.CHECK_JUDGES)  # judges-checked: a verdict is taken on it
    w.clock.now = s1c.CLOSE
    w.market.award(w.award("ann", job_id, "bob"))
    s1c._deliver(w, job_id)
    return host, w


def _waiting(w, job_id):
    """A signed record of this job the journal does not hold (a supplier's dispute that was never taken)."""
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": job_id, "by": w.addr("bob"),
              "reason_sha256": H, "dispute_utc": w.clock.now}
    envelope = S.seal(record, S.DOMAIN_DISPUTE, w.keys["bob"]).to_dict()
    assert envelope["payload_sha256"] not in {item.get("payload_sha256") for item in w.market.journal()}
    w.market._pending[job_id] = dict(envelope)
    return envelope


def _refused(host, w, job_id, step):
    m = w.market
    waiting = _waiting(w, job_id)
    job = m._jobs[job_id]
    state = (job.status, job.accept_bp, job.quality_bp, job.disputed, job.review_utc)
    before, journal = host.files(), list(m.journal())
    with pytest.raises(M.MarketError, match=GUARD) as caught:
        step()
    assert not isinstance(caught.value, M.MarketStopped) and m._write_stop is None  # a refusal like any other
    assert host.files() == before and list(m.journal()) == journal
    assert m._pending[job_id] == waiting  # the waiting copy is never replaced
    assert (job.status, job.accept_bp, job.quality_bp, job.disputed, job.review_utc) == state
    del m._pending[job_id]  # (the next start would take it first); now the step is taken
    step()
    assert m._pending.get(job_id) is None or m._pending[job_id]["payload_sha256"] != waiting["payload_sha256"]


def test_fixZ1_guard_full_acceptance(tmp_path):
    host, w = _delivered(tmp_path)
    _refused(host, w, "j", lambda: w.market.accept(w.acceptance("ann", "j")))
    assert w.market._jobs["j"].accept_bp == M.BP


@pytest.mark.parametrize("bp", [5000, 0])  # a part acceptance, a refusal: both go to the judges
def test_fixZ1_guard_part_acceptance_and_refusal(tmp_path, bp):
    host, w = _delivered(tmp_path)
    _refused(host, w, "j", lambda: w.market.accept(w.acceptance("ann", "j", bp)))
    assert w.market.status("j") == M.STATUS_REVIEW


def test_fixZ1_guard_rail_f_refusal(tmp_path):
    host, w = _delivered(tmp_path, "f", rail="fee")
    _refused(host, w, "f", lambda: w.market.accept(w.acceptance("ann", "f", 0)))
    assert w.market.status("f") == M.STATUS_REFUNDED


def test_fixZ1_guard_dispute(tmp_path):
    host, w = _delivered(tmp_path)
    _refused(host, w, "j", lambda: w.market.dispute(w.dispute_record("bob", "j")))
    assert w.market.status("j") == M.STATUS_REVIEW


def test_fixZ1_guard_verdict(tmp_path):
    host, w = _delivered(tmp_path)
    w.market.accept(w.acceptance("ann", "j", 0))  # a refusal: the judges' dispute verdict decides
    _refused(host, w, "j", lambda: w.market.verdict("j", 9000, M.METHOD_JUDGES, H))
    assert w.market._jobs["j"].quality_bp == 9000


def test_fixZ1_guard_lets_a_journaled_copy_be_replaced(tmp_path):
    """Keep guard: a pending copy the journal already holds (the delivery's own envelope) is only a crash copy."""
    host, w = _delivered(tmp_path)
    m = w.market
    delivered = next(item for item in m.journal() if S.parse(item).record()["schema"] == M.DELIVERY_SCHEMA)
    m._pending["j"] = dict(delivered)
    m.accept(w.acceptance("ann", "j", 0))
    assert m.status("j") == M.STATUS_REVIEW
    new = host.boot(s1c.CLOSE)
    hashes = [item["payload_sha256"] for item in new.market.journal()]
    assert hashes.count(delivered["payload_sha256"]) == 1  # never twice


def test_fixZ1_cut_before_the_journal_unit_then_restart_then_the_next_step(tmp_path, monkeypatch):
    """Cut 1: the refusal's Desk save (with its copy) is on disk, its journal unit is not. The start takes the copy into
    the journal exactly once; the verdict that follows is taken; a second start holds both, once each."""
    host, w = _delivered(tmp_path)
    signed = w.acceptance("ann", "j", 0)
    monkeypatch.setattr(M.Marketplace, "_journal_append", s1c._die)
    with pytest.raises(s1c.PowerCut):
        w.market.accept(signed)
    monkeypatch.undo()
    new = host.boot(s1c.CLOSE)
    assert new.market.status("j") == M.STATUS_REVIEW
    assert s1c._schemas(new.market, "j").count(M.ACCEPT_SCHEMA) == 1
    assert new.market._pending.get("j") is None
    new.market.verdict("j", 9000, M.METHOD_JUDGES, H, **_panel(new.market, "j"))  # FIX-Z5: the five who gave it
    again = host.boot(s1c.CLOSE)
    schemas = s1c._schemas(again.market, "j")
    assert schemas.count(M.ACCEPT_SCHEMA) == 1 and schemas.count(M.VERDICT_SCHEMA) == 1


def test_fixZ1_desk_rename_without_flush_stops_so_no_next_step_is_staged(tmp_path, monkeypatch):
    """Cut 2: the refusal's Desk file is renamed but its folder flush fails: the marketplace STOPS (N3, an owner ruling), so the
    next step (a verdict) is not staged over that memory; the next start replays the refusal exactly once."""
    host, w = _delivered(tmp_path)

    def no_flush(path):
        raise OSError(5, "TEST: folder flush failed")

    monkeypatch.setattr(M, "_fsync_folder", no_flush)
    with pytest.raises(M.MarketStopped):
        w.market.accept(w.acceptance("ann", "j", 0))
    monkeypatch.undo()
    with pytest.raises(M.MarketStopped):
        w.market.verdict("j", 9000, M.METHOD_JUDGES, H)
    new = host.boot(s1c.CLOSE)
    assert new.market.status("j") == M.STATUS_REVIEW
    assert s1c._schemas(new.market, "j").count(M.ACCEPT_SCHEMA) == 1


def test_fixZ1_next_step_desk_failure_changes_nothing(tmp_path, monkeypatch):
    """Cut 3: the refusal is taken (journaled); the verdict's Desk save fails before the rename: nothing changes (no
    copy left behind), and the verdict is taken afterwards; a restart holds each record once."""
    host, w = _delivered(tmp_path)
    m = w.market
    m.accept(w.acceptance("ann", "j", 0))
    assert m._pending.get("j") is None
    before, journal = host.files(), list(m.journal())
    real = os.replace

    def failing(src, dst, *args, **kwargs):
        if str(dst) == str(host.desk):
            raise OSError(28, "TEST: no space left")
        return real(src, dst, *args, **kwargs)

    # FIX-Z6 (test-server fixZ5 run: Q-2 'a panel answer was drawn for another judging round' on the SECOND try): FIX-Z5 built
    # the rows while the conftest seams were still in place (_roa_market_before_v15r3: every derived round = 1000) and
    # the later monkeypatch.undo() removed them, so the market's real panel binding (the job's real derived round) no
    # longer matched the rows. Now the seams are dropped FIRST (as the cut test above drops them before its verdict),
    # the rows are built from the job's real panel binding, and only the os.replace patch is undone after the first try
    # (monkeypatch.context): both tries meet the full Q-2 gate with the same valid rows
    monkeypatch.undo()
    panel = _panel(m, "j")  # valid evidence for the job's real binding, so the Desk failure (not Q-2) refuses the first try
    with monkeypatch.context() as patch:
        patch.setattr(M.os, "replace", failing)
        with pytest.raises(M.MarketError) as caught:
            m.verdict("j", 9000, M.METHOD_JUDGES, H, **panel)
    assert not str(caught.value).startswith("Q-2")  # FIX-Z6: the Desk failure refused it, never the panel check
    assert host.files() == before and list(m.journal()) == journal and m._pending.get("j") is None
    assert m._jobs["j"].quality_bp is None and m.status("j") == M.STATUS_REVIEW
    m.verdict("j", 9000, M.METHOD_JUDGES, H, **panel)
    again = host.boot(s1c.CLOSE)
    schemas = s1c._schemas(again.market, "j")
    assert schemas.count(M.ACCEPT_SCHEMA) == 1 and schemas.count(M.VERDICT_SCHEMA) == 1
