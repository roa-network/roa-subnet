"""FIX-Y part 3, finding 9 (rel1 audits 2 review L, 4 review M, 6 review M; an owner ruling,
an owner ruling): ONE effective quality gate for live and replay.

A person's pay decision on a held SEEDED task paid as ONE payment (no drawn result) keeps its gate with its plan
(v15r5l). The live settle() pays by that kept gate. The replay of the SETTLEMENT record compared the lead's mark with
the gate of the START instead (frozen merged/roa/economy/market.py L7268 SETTLEMENT_SCHEMA, L7384 REFUND_SCHEMA), so a
later start with a raised gate STOPPED on the payment its own live path had made ('a refused delivery is refunded,
never settled'). Now both use Marketplace._effective_gate (the kept gate, else the market's).

Fails on the frozen tree: the boot with the raised gate stops at the replay of the settlement. Not a gate weakening:
the kept gate is still bounded (HELD_PLAN_GATE_LOW, an owner ruling fixed floor), the start still notes the difference for a
person, and every job WITHOUT a kept plan is judged by the start's gate as before.
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import dataclasses

import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy.params import launch_params

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve'
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process
configured = r5.configured

LATER = "2026-11-24T01:00:00Z"
LATER_STILL = "2026-11-24T02:00:00Z"
PARAMS_NOTE = "kept with it, not by the parameters of this start"


def _raised_gate():
    """A later start's parameters: the gate raised ABOVE the lead's mark (9000) but the kept gate stays 5000."""
    return dataclasses.replace(launch_params(), quality_gate_bp=9500)


def _view(settled):
    return [(s.job_id, s.supplier, s.gross_units, s.quality_bp, getattr(s, "credit_bp", None),
             getattr(s, "category_flag", None), s.settlement_sha256) for s in settled]


def _paid_single(tmp_path, monkeypatch):
    """Seeded task s, no drawn result, lead marked 9000 (passes the kept 5000 gate), held, decided PAY, paid as one
    payment by settle() in the running process. Returns (host, world, lead address, kept plan, live settled view)."""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co=None, mark=9000)
    m = w.market
    job = m._jobs["s"]
    assert not job.co and job.record["demand_class"] == M.CLASS_SEED
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    plan = job.hold_pay_plan
    assert plan["split"] is False and plan["gate_bp"] == 5000 and len(plan["payouts"]) == 1
    w.clock.now = r5.SETTLE_AFTER
    paid = m.settle("s")
    lead = w.addr(names[0])
    assert paid is not None and paid.supplier == lead and paid.gross_units == plan["payouts"][0][1]
    return host, w, lead, plan, _view(m.settled_jobs())


def test_fixY3_f9_a_raised_gate_start_replays_a_single_seeded_payment_by_its_kept_gate(tmp_path, monkeypatch, configured):
    """Fails on the frozen tree: the boot with gate 9500 stops at the SETTLEMENT replay (9000 < 9500 -> money 0)."""
    host, w, lead, plan, live = _paid_single(tmp_path, monkeypatch)
    head = w.ledger.head_hash()
    before = host.files()
    new = host.boot(LATER, params=_raised_gate())
    assert any(PARAMS_NOTE in note for note in new.market.replay_notes())  # the difference is shown to a person
    assert new.market.status("s") == M.STATUS_SETTLED
    # the same payout and the same credit as the live process (credit worked out at the kept gate: _credit_gate)
    assert _view(new.market.settled_jobs()) == live
    assert new.ledger.head_hash() == head and host.files() == before  # nothing moved, nothing written by the start
    # and once more (two restarts): still the same
    again = host.boot(LATER_STILL, params=_raised_gate())
    assert again.market.status("s") == M.STATUS_SETTLED and _view(again.market.settled_jobs()) == live
    assert again.ledger.head_hash() == head and host.files() == before


def test_fixY3_f9_the_one_gate_is_the_kept_gate_live_and_the_market_gate_without_a_plan(tmp_path, monkeypatch, configured):
    """The shared rule itself: with a pay decision in force _effective_gate is its KEPT gate (live and in the replayed
    process alike); a job with no kept plan is judged by the start's own gate (unchanged)."""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co=None, mark=9000)
    m = w.market
    job = m._jobs["s"]
    assert m._effective_gate(job) == m._params.quality_gate_bp  # no decision yet: the market's gate
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    m._params = dataclasses.replace(m._params, quality_gate_bp=9500)  # the parameters change in this process
    assert m._effective_gate(job) == 5000 == m._credit_gate(job)
    new = host.boot(LATER, params=_raised_gate())
    assert new.market._effective_gate(new.market._jobs["s"]) == 5000
