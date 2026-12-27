"""FIX-I (release merge 27 Nov) - the signed person decision that ends a HELD Rail E part-acceptance dispute (FIX-G,
an owner ruling with an owner ruling), held to an owner ruling:

G-1 the part-dispute decision follows the SAME 72-hour age rule and the SAME replace-once rule as the held-judges
    decision (an owner ruling): a decision 72 hours old or more is refused at acceptance (71:59:59 is
    taken); a pay or refund decision that was not used (its settlement failed) moves no money once it is 72 hours old,
    and a lapsed decision is replaced ONCE by a fresh signed record that names it (replaces_sha256); a replacement
    while the kept decision is still valid, and a second replacement, are refused.
G-2 REOPEN rewrites the Desk review entry: the due time a restart reads is the new one (acceptance + REVIEW_DUE_HOURS),
    the same as the live job's.
G-3 a judges' verdict that arrives AFTER the person's pay/refund decision and BEFORE the settlement is saved as
    evidence (a signed late-verdict record): it moves no money and changes neither the decision nor the key; the
    settlement follows the decision.

Rules kept: only a signed decision ends a held part dispute (an owner ruling); a late verdict is evidence only; two keys
(an owner ruling b / an owner ruling); N3 STOP. These tests were written before the FIX-H production change they test and were NOT run
here (no pytest on the writing host): the test server decides. Throwaway keys only; no names, no secrets.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

import test_defs_j1_j7 as J
from _eco_util import APPEAL_JUDGES, H, appeal_answer_of, make_world
from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

TAO = 10**9
PERSON = throwaway_keypair()  # the configured person-decision (Council) signer of these tests
ONCE = "already has its person's decision in force"  # FIX-H G-1 text (a decision still valid)
REPLACED_ONCE = "already replaced ONCE"  # FIX-H G-1 text (the one replacement is used)
TOO_OLD = "too old"


def _market(world, path=None):
    """The defs test marketplace (J._restart_market) with PERSON configured as its person-decision signer."""
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=J._decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path,
                         hold_decision_signer=PERSON.ss58_address, hold_decision_key_type=signer_key_type(PERSON))


def _held(path=None):
    """job-1: Rail E, buyer-checked, delivered; the payer accepts a PART (4000 bp: a dispute, an owner ruling); no verdict by
    the judges' decision deadline: HELD for a person (an owner ruling QA). The clock stands AT that deadline."""
    world = make_world()
    world.market = _market(world, path)
    J._delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    deadline = M.add_hours(world.market._jobs["job-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    world.clock.now = deadline
    world.market.tick()
    assert "job-1" in J._held_for_a_person(world.market)
    return world, deadline


def _part(market, outcome, decided, job_id="job-1", **over):
    job = market._jobs[job_id]
    record = {"schema": M.PART_DECISION_SCHEMA, "netuid": market._netuid, "job_id": job_id,
              "hold_id": M.Marketplace.part_hold_id_of(job_id, job), "outcome": outcome,
              "decider": PERSON.ss58_address, "reason_sha256": H, "decided_utc": decided}
    record.update(over)
    return S.seal(record, M.HOLD_DECISION_DOMAIN, PERSON).to_dict()


def _plus(utc, seconds):
    """utc + seconds (the market's own time form)."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return (datetime.strptime(utc, fmt) + timedelta(seconds=seconds)).strftime(fmt)


def _ann(world):
    return world.ledger.balance(E.party(world.addr("ann")), "TAO")


def _failing_settle(monkeypatch):
    """settle() fails (a transient fault) for as long as the patch stands: the decision is kept, nothing moves."""
    def broken(self, job_id):
        raise RuntimeError("transient settle fault (test)")
    monkeypatch.setattr(M.Marketplace, "settle", broken)


def _unused_pay(monkeypatch, world, outcome=M.PART_PAY):
    """A pay (or refund) decision accepted at the market time whose settlement failed: in force, unused."""
    m = world.market
    decided = world.clock.now
    with monkeypatch.context() as patch:
        _failing_settle(patch)
        signed = m.apply_part_decision(_part(m, outcome, decided))
    assert m._jobs["job-1"].part_outcome == outcome and m.status("job-1") == M.STATUS_ACCEPTED
    assert [row["job_id"] for row in m.part_decisions_unsettled()] == ["job-1"]
    return signed, decided


# ================================================================ G-1: 72-hour age at acceptance

def test_fixI_g1_a_part_decision_72_hours_old_at_acceptance_is_refused_and_one_second_younger_is_taken():
    world, deadline = _held()
    m = world.market
    world.clock.now = M.add_hours(deadline, 80)
    balances, units = J._balances(world), len(m.journal())
    old = M.add_hours(deadline, 8)  # exactly 72:00:00 before the market time
    with pytest.raises(M.MarketError, match=TOO_OLD):
        m.apply_part_decision(_part(m, M.PART_PAY, old))
    assert J._balances(world) == balances and len(m.journal()) == units
    assert m._jobs["job-1"].part_outcome is None and "job-1" in J._held_for_a_person(m)  # nothing used up
    ann = _ann(world)
    m.apply_part_decision(_part(m, M.PART_REFUND, _plus(old, 1)))  # 71:59:59 old: taken
    assert m.status("job-1") == M.STATUS_REFUNDED and _ann(world) == ann + 2 * TAO


# ================================================================ G-1: lapse at use (the sweep's retry)

@pytest.mark.parametrize("age_seconds, moves", [(72 * 3600 - 1, True), (72 * 3600, False)], ids=["71:59:59", "72:00:00"])
def test_fixI_g1_an_unused_part_decision_moves_money_only_while_it_is_less_than_72_hours_old(monkeypatch, age_seconds, moves):
    world, _deadline = _held()
    _signed, decided = _unused_pay(monkeypatch, world, M.PART_REFUND)
    world.clock.now = _plus(decided, age_seconds)
    ann, balances = _ann(world), J._balances(world)
    world.market.tick()  # the sweep retries the unsettled decision
    if moves:
        assert world.market.status("job-1") == M.STATUS_REFUNDED and _ann(world) == ann + 2 * TAO
    else:  # lapsed unused: no money, the lock stays, the job waits for a NEW signed decision
        assert J._balances(world) == balances and world.ledger.job_locked("job-1") is not None
        assert world.market.status("job-1") != M.STATUS_REFUNDED and world.market.settled_jobs() == []


def test_fixI_g1_a_lapsed_part_decision_is_replaced_once_by_a_record_that_names_it(monkeypatch):
    world, _deadline = _held()
    m = world.market
    first, decided = _unused_pay(monkeypatch, world, M.PART_PAY)
    world.clock.now = M.add_hours(decided, 72)  # the first decision has lapsed unused
    m.tick()
    balances = J._balances(world)
    # a fresh decision that does not name the lapsed one is no replacement: refused, nothing used up
    with pytest.raises(M.MarketError, match="must name it"):
        m.apply_part_decision(_part(m, M.PART_REFUND, world.clock.now))
    assert J._balances(world) == balances
    # the ONE replacement, signed, naming the lapsed record; its settlement fails too (transient)
    with monkeypatch.context() as patch:
        _failing_settle(patch)
        second = m.apply_part_decision(_part(m, M.PART_REFUND, world.clock.now,
                                             **{M.HOLD_REPLACES_KEY: first["payload_sha256"]}))
    assert J._balances(world) == balances
    world.clock.now = M.add_hours(world.clock.now, 72)  # the replacement lapses unused too
    m.tick()
    assert J._balances(world) == balances and world.ledger.job_locked("job-1") is not None
    # a second replacement is refused: the job stays held for a person, nothing is paid or refunded
    with pytest.raises(M.MarketError, match=REPLACED_ONCE):
        m.apply_part_decision(_part(m, M.PART_REFUND, world.clock.now,
                                    **{M.HOLD_REPLACES_KEY: second["payload_sha256"]}))
    assert J._balances(world) == balances and m.settled_jobs() == []


def test_fixI_g1_a_replacement_while_the_kept_decision_is_still_valid_is_refused(monkeypatch):
    world, _deadline = _held()
    m = world.market
    first, decided = _unused_pay(monkeypatch, world, M.PART_PAY)
    world.clock.now = M.add_hours(decided, 71)  # still valid (less than 72 hours old)
    balances, units = J._balances(world), len(m.journal())
    with pytest.raises(M.MarketError, match=ONCE):
        m.apply_part_decision(_part(m, M.PART_REFUND, world.clock.now,
                                    **{M.HOLD_REPLACES_KEY: first["payload_sha256"]}))
    assert J._balances(world) == balances and len(m.journal()) == units
    assert m._jobs["job-1"].part_outcome == M.PART_PAY


# ================================================================ G-2: REOPEN rewrites the Desk review entry

def test_fixI_g2_a_restart_after_reopen_sees_the_new_review_due_time(tmp_path):
    path = str(tmp_path / "desk.json")
    world, deadline = _held(path)
    m = world.market
    world.clock.now = M.add_hours(deadline, 2)
    reopened_at = world.clock.now
    m.apply_part_decision(_part(m, M.PART_REOPEN, reopened_at))
    new_due = M.add_hours(reopened_at, DEF.REVIEW_DUE_HOURS)
    assert m._jobs["job-1"].review_utc == reopened_at and m.status("job-1") == M.STATUS_REVIEW
    # the Desk file's review entry carries the NEW due time (live and file tell one story)
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-1"]
    assert entry["due_utc"] == new_due
    assert [row["due_utc"] for row in m.daily_report()["review_due"] if row["job_id"] == "job-1"] == [new_due]
    balances = J._balances(world)
    world.clock.now = M.add_hours(reopened_at, 1)
    world.market = _market(world, path)  # restart: the job is no longer in memory
    world.market.tick()
    assert "job-1" not in J._held_for_a_person(world.market)  # the old due time is gone: no hold, nothing moves
    assert J._balances(world) == balances
    world.clock.now = new_due
    world.market.tick()  # no verdict by the NEW deadline: held for a person again, nothing moves
    assert "job-1" in J._held_for_a_person(world.market)
    assert J._balances(world) == balances and world.ledger.job_locked("job-1") is not None


# ================================================================ G-3: a verdict after the decision, before the settlement

@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_fixI_g3_a_late_verdict_after_the_decision_is_evidence_and_moves_no_money(monkeypatch, outcome):
    world, _deadline = _held()
    m = world.market
    _unused_pay(monkeypatch, world, outcome)
    job = m._jobs["job-1"]
    balances, before = J._balances(world), (job.part_outcome, job.accept_bp, job.part_decision_sha256)
    late = len(job.part_late_verdicts)
    m.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # saved as evidence, not refused
    last = S.parse(m.journal()[-1]).record()
    assert last["schema"] == M.PART_LATE_VERDICT_SCHEMA and last["job_id"] == "job-1" and last["quality_bp"] == 9000
    assert len(job.part_late_verdicts) == late + 1
    assert J._balances(world) == balances and m.status("job-1") == M.STATUS_ACCEPTED
    assert (job.part_outcome, job.accept_bp, job.part_decision_sha256) == before  # the decision stands, the key too
    ann = _ann(world)
    m.tick()  # the settlement follows the person's decision, never the late mark
    if outcome == M.PART_REFUND:
        assert m.status("job-1") == M.STATUS_REFUNDED and _ann(world) == ann + 2 * TAO
    else:
        assert m.status("job-1") == M.STATUS_SETTLED and _ann(world) == ann + 2 * TAO * 6000 // 10000
    with pytest.raises(M.MarketError):  # after the settlement a verdict is refused, as before
        m.verdict("job-1", 9000, M.METHOD_JUDGES, H)
