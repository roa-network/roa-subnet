"""Judges v15r5s (fix round of the six audits V15R5R, 2026-11-27; an owner ruling).

F  (review M, review M2): a start that can move money (signer, network or live) refuses a lapsed PAY decision with no kept
   plan (no silent fallback); the fallback stays only for old-style marketplaces with no signer (an owner ruling).
N  (review L1): a hold_pay_plan beside a decision in force that is not a pay stops the start.
G  (review M1): raising the gate while a plan kept under a lower gate exists is refused with a text that says what to do.
R  (review M3, review M, review M1): the runbook is in the tree with every required section.

Must-fail on v15r5r: every test here fails there (reason in each docstring). New names are read with getattr or
written out, never at import, so the file loads on v15r5r.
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

V15R3_RULES = True
V15R5E_RULES = True
V15R5F_RULES = True
end_every_process = s1c.end_every_process
configured = r5.configured

MISSING = "keeps no pay plan (hold_lapsed_pay_plan) for this lapsed pay decision, and this start can move money"
NOT_PAY_IN_FORCE = "keeps a pay plan (hold_pay_plan) beside a decision in force that is not a pay"
RAISE_HINT = "do not lower the gate and do not edit the Desk"  # v15r5u (an owner ruling wording)


def test_v15r5s_f_a_lapsed_pay_without_its_kept_plan_stops_a_start_that_can_move_money(tmp_path, monkeypatch, configured):
    """Fails on v15r5r: the record without a kept plan is judged by this start's parameters (unchanged here) and
    the start succeeds."""
    host, w, first_sha = r5r._replaced(tmp_path, monkeypatch, M.HOLD_PAY)
    assert w.market._hold_signer is not None, "fixture must start with the decision signer (#10939 (c))"
    # the whole key goes (an empty hold_lapsed_pay_plan map is refused as malformed by the parser): this is the shape a
    # v15r5n-or-older writer left, which v15r5r took by the fallback
    r5r._tamper(host, lambda lane: lane.pop(r5r.LAPSED_PLAN_KEY))
    text = host.refused(re.escape(MISSING), now=r5r.AFTER)
    assert "replay STOPPED at" in text


def test_v15r5s_n_a_pay_plan_beside_a_refund_in_force_stops_the_start(tmp_path, monkeypatch, configured):
    """v15r5r already refused this shape with a more general message; v15r5s names it (HELD_PLAN_NOT_PAY). On v15r5r
    this test fails only on the text."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_REFUND))
    lane = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert r5r.PLAN_KEY not in lane
    r5r._tamper(host, lambda lane: lane.__setitem__(r5r.PLAN_KEY, json.loads(json.dumps(r5r.A_PLAN))))
    text = host.refused(re.escape(NOT_PAY_IN_FORCE), now=r5.SETTLE_AFTER)
    assert "replay STOPPED at" in text


def test_v15r5s_g_raising_the_gate_over_a_plan_kept_under_a_lower_gate_is_refused_with_what_to_do(tmp_path, monkeypatch, configured):
    """Fails on v15r5r: the refusal said only 'below the gate of this start'. v15r5s keeps the refusal (an edit and a
    real lower-gate history look the same in an unsigned Desk file) and says what to do: start with that gate."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    low = dataclasses.replace(m._params, quality_gate_bp=4000)
    m._params = low
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    high = dataclasses.replace(low, quality_gate_bp=5000)
    text = host.refused(re.escape(RAISE_HINT), now=r5.SETTLE_AFTER, params=high)
    assert "replay STOPPED at" in text


def test_v15r5s_r_the_runbook_is_in_the_tree_with_every_section():
    """Fails on v15r5r: the runbook was a side note, not in the tree."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(M.__file__)))
    path = os.path.join(os.path.dirname(root), "RUNBOOK-JUDGES-V15R5T.md")
    if not os.path.exists(path):
        path = os.path.join(root, "RUNBOOK-JUDGES-V15R5T.md")
    assert os.path.exists(path), "runbook missing"
    text = open(path).read()
    for head in ("## 1. Quality gate", "## 2. Missing kept plan", "## 3. Before any upgrade",
                 "## 4. Rollback per key", "## 5. Funded networks", "## 6. Daily check", "## 7. Limits"):
        assert head in text, head
    assert "#10939 (b)" in text and "owner's GO" in text and "sha256" in text
