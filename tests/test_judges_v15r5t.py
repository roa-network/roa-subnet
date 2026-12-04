"""Judges (fix round of the six audits + on the quality-gate floor, 2026-11-27).

A start that can move money refuses a quality gate below the published 5000 bp.
- On such a start the kept-plan floor is the published gate, not min(published, start gate).
- gate_change_blockers lists every job whose kept plan is below a proposed gate.
D the runbook (RUNBOOK-JUDGES-.md) has the gate section, the required pre-upgrade replay, the rollback table,
   and no 'start once on the old parameters' rule.
Must-fail on: A, B, C, D fail there. New names are read with getattr, so the file loads on.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5r as r5r
from roa.economy import market as M
from roa.economy.params import QUALITY_GATE_PUBLISHED_BP

V15R3_RULES = True
V15R5E_RULES = True
V15R5F_RULES = True
end_every_process = s1c.end_every_process
configured = r5.configured

BELOW = "its quality gate is below the published gate (5000 bp)"


def test_a_money_moving_start_refuses_a_gate_below_the_published_one(tmp_path, monkeypatch, configured):
    """Regression test: the start ran with a 4000 bp gate."""
    host, w = r5._held(tmp_path, monkeypatch)
    low = dataclasses.replace(w.market._params, quality_gate_bp=4000)
    host.refused(re.escape(BELOW), error=M.MarketError, now=r5.SETTLE_AFTER, params=low)


def test_the_kept_plan_floor_is_the_published_gate_on_a_money_moving_start(tmp_path, monkeypatch, configured):
    """Regression test: there a start at gate 4500 accepted an edited plan at 4500 (floor = min(5000, start gate)).
    refuses the 4500 start itself, and on a 5000 start a plan edited to 4999 is refused."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY))
    def lower(lane):
        lane[r5r.PLAN_KEY]["gate_bp"] = QUALITY_GATE_PUBLISHED_BP - 1
    r5r._tamper(host, lower)
    host.refused(re.escape(M.HELD_PLAN_GATE_LOW[:60]), now=r5.SETTLE_AFTER)
    mid = dataclasses.replace(w.market._params, quality_gate_bp=4500)
    host.refused(re.escape(BELOW), error=M.MarketError, now=r5.SETTLE_AFTER, params=mid)


def test_change_blockers_lists_jobs_with_a_lower_kept_plan():
    """Regression test: gate_change_blockers does not exist."""
    fn = getattr(M, "gate_change_blockers", None)
    assert fn is not None, "gate_change_blockers missing (v15r5s)"
    plan = {"gate_bp": 5000, "shares_bp": [1, 2]}
    low = dict(plan, gate_bp=4000)
    lanes = {"a": {M.HOLD_PAY_PLAN_KEY: plan}, "b": {M.HOLD_PAY_PLAN_KEY: low},
             "c": {M.HOLD_LAPSED_PLAN_KEY: {"x" * 64: low}}, "d": {}}
    # the preflight reads ALL THREE stores; the lanes alone are
    # refused (never read as 'no blocker'). With an empty journal the kept-plan answers are the same as before.
    with __import__("pytest").raises(M.MarketError, match="ALL THREE stores"):
        fn(lanes, 5000)
    # item 5 (CHANGED BY DESIGN, stricter): the whole Desk file copy is required too (here: its job lanes)
    desk = {M.JOB_LANES_KEY: lanes}
    assert fn(lanes, 5000, journal=[], old_gate_bp=5000, desk_file=desk) == ["b", "c"]
    assert fn(lanes, 4000, journal=[], old_gate_bp=5000, desk_file=desk) == []
    assert fn(lanes, 6000, journal=[], old_gate_bp=5000, desk_file=desk) == ["a", "b", "c"]


def test_the_runbook_has_the_gate_floor_the_preupgrade_replay_and_the_rollback_table():
    """Regression test: no RUNBOOK-JUDGES-.md (and still said 'start once on the OLD parameters')."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(M.__file__))))
    path = os.path.join(root, "RUNBOOK-JUDGES-V15R5T.md")
    assert os.path.exists(path), "runbook v15r5t missing"
    text = open(path).read()
    assert "published 5000 bp floor" in text and "gate_change_blockers" in text
    assert "## 3. Before any upgrade (required)" in text and "mainnet" in text
    assert "| hold_lapsed_pay_plan | v15r5o |" in text and "| hold_pay_plan | v15r5h |" in text
    assert "start once on the OLD parameters" not in text
    assert "local included" in text and "only the signer" in text
