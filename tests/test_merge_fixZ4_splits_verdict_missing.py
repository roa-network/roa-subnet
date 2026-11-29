"""FIX-Z part 4, row Z-6 = Z4-2 (RC2 audit review M6, review L2; an owner ruling; DEFS fix6 B3).

ONE answer to 'is this job paid by rank (the split of a seeded task) or as one payment?'. The live settle()
(_settle_now) pays a no-verdict job (verdict_missing: the payer's own signed part, no mark) as ONE payment to the lead
(`split and not job.verdict_missing`); the frozen Marketplace._splits (an earlier candidate tree market.py L5888) - the answer
the replay of a SETTLEMENT record asks - ignored verdict_missing and said 'split' from job.co, and the replay of a REFUND
record asked `seeded and job.co` itself. So a seeded no-verdict job with drawn results that settle() paid / refunded as one
payment was replayed as a split (live/replay mismatch = STOP). Today no live path makes that state (FIX-Y2 finding 7: a
seeded part-dispute hold is REOPEN only, live and at replay), so the fix is defence in depth: _splits says False for a
no-verdict job (first, for every job), the refund replay asks _splits, and a restart RECOVERY of a kept plan bound to a
part pay/refund decision of a seeded task (a Desk file no live path writes) moves nothing (HOLD_REOPEN_ONLY).

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): _splits answers True for the no-verdict seeded job; the recovery
admission does not exist there (FIX-Z1-b) - that test fails on fixY by absence. Keep guards: every other job keeps its
answer (seeded with drawn results = split; a pay decision's kept plan = its own flag; a payer job = one payment).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from _eco_util import make_world
from roa.economy import market as M


def _job(demand_class=M.CLASS_SEED, co=True, verdict_missing=False, hold_outcome=None, plan=None):
    return SimpleNamespace(record={"demand_class": demand_class},
                           co={"cy": {"position": 1, "quality_bp": 9000, "proof_sha256": "ab" * 32}} if co else {},
                           verdict_missing=verdict_missing, hold_outcome=hold_outcome, hold_pay_plan=plan)


def test_fixZ4_2_a_no_verdict_seeded_job_with_drawn_results_is_one_payment_as_settle_pays_it():
    """Fails on fixY: _splits returned True from job.co (settle() pays it as one payment to the lead)."""
    assert M.Marketplace._splits(_job(verdict_missing=True)) is False
    # a pay decision's kept plan does not turn a no-verdict job into a split either (settle(): `split and not
    # job.verdict_missing`; the combination is not made by any live path - a pay decision needs a paying verdict)
    plan = {"split": True, "payouts": [["cy", 1]], "gate_bp": 5000, "shares_bp": [6000, 4000]}
    assert M.Marketplace._splits(_job(verdict_missing=True, hold_outcome=M.HOLD_PAY, plan=plan)) is False


@pytest.mark.parametrize("job, split", [
    (_job(), True),                                                   # seeded, drawn results, a verdict: by rank
    (_job(co=False), False),                                          # seeded, no drawn result: one payment
    (_job(demand_class=M.CLASS_OPEN), False),                         # not seeded: one payment
    (_job(co=False, hold_outcome=M.HOLD_PAY,
          plan={"split": True, "payouts": [["cy", 1]], "gate_bp": 5000, "shares_bp": [6000, 4000]}), True),  # kept plan
    (_job(hold_outcome=M.HOLD_PAY,
          plan={"split": False, "payouts": [["bob", 1]], "gate_bp": 5000, "shares_bp": [6000, 4000]}), False),
])
def test_fixZ4_2_keep_guard_every_other_job_keeps_its_answer(job, split):
    """Both trees: the answer for every job WITH a verdict is unchanged."""
    assert M.Marketplace._splits(job) is split


def test_fixZ4_2_keep_guard_the_refund_reason_settle_gives_follows_the_same_answer():
    """Keep guard (both trees): a no-verdict seeded job with drawn results is refunded as ONE payment refused
    (REFUND_REFUSED), as _settle_now refunds it - the reason _settle_refund_reason gives and the replay REFUND branch
    (now asking _splits) both agree with that."""
    world = make_world()
    job = _job(verdict_missing=True)
    job.accept_bp, job.part_outcome = 4000, None
    assert world.market._settle_refund_reason(job) == M.REFUND_REFUSED


@pytest.mark.parametrize("outcome", ["PAY_ACCEPTED_PART", "REFUND_WHOLE"])
def test_fixZ4_2_a_recovery_never_moves_a_seeded_part_decision(outcome):
    """A review-deadline entry of a SEEDED task (payer seed) whose kept plan is bound to a part pay/refund decision: the
    restart recovery's admission refuses it (nothing moves, a person must review). Keep guard: the same entry of a payer
    job is not refused for that reason (it then needs the Desk lane's record of the decision: refused for that)."""
    world = make_world()
    now = world.clock.now
    binding = {"kind": "part", "outcome": outcome, "decided_utc": now, "record_sha256": "ab" * 32, "replaced": False,
               "not_before_utc": None}
    kind = "refund" if outcome == M.PART_REFUND else "settle"
    seeded = {"payer": "seed", "outcome": {"kind": kind}, M.PERSON_DECISION_KEY: binding}
    with pytest.raises(M.MarketError, match=M.HOLD_REOPEN_ONLY):
        world.market._recovery_admission("seed-1", seeded, now)
    payer = dict(seeded, payer="escrow")
    with pytest.raises(M.MarketError) as caught:
        world.market._recovery_admission("job-1", payer, now)
    assert M.HOLD_REOPEN_ONLY not in str(caught.value) and "does not name this decision" in str(caught.value)
