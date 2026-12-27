"""Judges v15r5r (fix round of the six audits V15R5Q, 2026-11-25; an owner ruling).

L1 (review L-1, review L-2, review L-3). Only a lapsed PAY decision keeps a plan in the Desk file. A plan kept beside a
   lapsed refund or reopen is refused at replay (v15r5q ignored it silently).
L2 (review L-2, review L-1). The quality gate a kept pay plan names is bounded at replay: not below both the published
   gate (params.QUALITY_GATE_PUBLISHED_BP, 5000) and the gate of the start. v15r5q took any gate from 0 to 10000.
D  (review M, an owner call: docs; review L-2, review L-1). The fallback for a lapsed pay decision without a kept plan says in the
   code when it applies and the upgrade rule; the v15r5o module docstring no longer says every test there fails on
   v15r5n.

Must-fail on v15r5q: every test named *_l1_*, *_l2_* and *_d_* fails there (reason in each docstring). The one test
named *_control_* passes on v15r5q and on v15r5r. New product names are read with getattr or written out, never at
import, so the file loads on v15r5q.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5f as r5f
import test_judges_v15r5o as r5o
from roa.economy import market as M

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process
configured = r5.configured

#: the Desk-file keys and the texts of v15r5r, written out
LAPSED_KEY = "hold_lapsed"
LAPSED_PLAN_KEY = "hold_lapsed_pay_plan"
PLAN_KEY = "hold_pay_plan"
NOT_PAY = "keeps a pay plan (hold_lapsed_pay_plan) for a lapsed decision that is not a pay"
GATE_LOW = "names a quality gate below the published gate and below the gate of this start"
AFTER = "2026-11-26T13:00:00Z"
A_PLAN = {"split": False, "payouts": [["x", 1]], "gate_bp": 5000, "shares_bp": [6000, 3000, 1000]}


def _tamper(host, change):
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    change(raw[M.JOB_LANES_KEY]["k"])
    host.files(ledger, json.dumps(raw).encode(), journal)


def _replaced(tmp_path, monkeypatch, outcome):
    """Job k: a decision of this outcome lapses unused and the ONE replacement of the same outcome is taken."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    first = r5._decision("k", m._jobs["k"], outcome)
    m.apply_hold_decision(first)
    w.clock.now = r5f.USE_MARK
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], outcome, decided=r5f.USE_MARK,
                                       replaces_sha256=first["payload_sha256"]))
    return host, w, first["payload_sha256"]


# ================================================================ L1: a lapsed plan belongs to a pay only

def test_v15r5r_l1_a_lapsed_plan_beside_a_lapsed_refund_stops_the_start(tmp_path, monkeypatch, configured):
    """Fails on v15r5q: the parser takes the plan (one entry, its hash is in hold_lapsed, plan form) and the replay
    sets no rules for a refund and skips the plan check, so the start succeeds. The writer never writes this shape."""
    host, w, first_sha = _replaced(tmp_path, monkeypatch, M.HOLD_REFUND)
    lane = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert list(lane[LAPSED_KEY]) == [first_sha] and LAPSED_PLAN_KEY not in lane  # the writer keeps no plan
    w = host.restart(w, AFTER)  # the files as the writer left them start
    _tamper(host, lambda lane: lane.__setitem__(LAPSED_PLAN_KEY, {first_sha: json.loads(json.dumps(A_PLAN))}))
    text = host.refused(re.escape(NOT_PAY), now=AFTER)
    assert "replay STOPPED at" in text


# ================================================================ L2: the kept gate is bounded

def test_v15r5r_l2_a_kept_plan_in_force_with_a_gate_below_the_published_gate_stops_the_start(tmp_path, monkeypatch, configured):
    """Fails on v15r5q: the plan worked out again with the edited gate (4000) is the edited plan (the one result's mark,
    9000, passes either gate), so the start takes it and only notes the other gate."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY))
    assert json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"][PLAN_KEY]["gate_bp"] == 5000
    _tamper(host, lambda lane: lane[PLAN_KEY].__setitem__("gate_bp", 4000))
    text = host.refused(re.escape(GATE_LOW), now=r5.SETTLE_AFTER)
    assert "replay STOPPED at" in text


def test_v15r5r_l2_a_kept_lapsed_plan_with_a_gate_below_the_published_gate_stops_the_start(tmp_path, monkeypatch, configured):
    """Fails on v15r5q: the lapsed record is judged by the edited gate (0) and its plan worked out again with it equals
    the edited plan, so the plan-mismatch check does not fire and the start succeeds."""
    host, _w, first_sha = _replaced(tmp_path, monkeypatch, M.HOLD_PAY)
    _tamper(host, lambda lane: lane[LAPSED_PLAN_KEY][first_sha].__setitem__("gate_bp", 0))
    text = host.refused(re.escape(GATE_LOW), now=AFTER)
    assert "replay STOPPED at" in text


def test_v15r5r_control_a_start_that_runs_a_lower_gate_takes_a_plan_kept_under_that_gate(tmp_path, monkeypatch, configured):
    """v15r5t (an owner ruling): a start that can move money no longer runs a gate below the published one, so this
    old CONTROL now expects that refusal: the plan kept under 4000 is never taken by a 4000 start of such a network."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    low = dataclasses.replace(m._params, quality_gate_bp=4000)
    m._params = low
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    assert json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"][PLAN_KEY]["gate_bp"] == 4000
    host.refused(re.escape("below the published gate (5000 bp)"), error=M.MarketError, now=r5.SETTLE_AFTER, params=low)


# ================================================================ D: the documents say what is true

def test_v15r5r_d_the_v15r5o_module_no_longer_says_every_test_fails_on_v15r5n():
    """Fails on v15r5q: the module docstring said 'Every test here FAILS on the v15r5n code' next to a COVERAGE test."""
    doc = r5o.__doc__ or ""
    assert not re.search(r"Every\s+test\s+here\s+FAILS", doc)
    assert re.search(r"COVERAGE", doc) and re.search(r"5\s+failed\s*/\s*1\s+passed", doc)


def test_v15r5r_d_the_fallback_in_the_replay_names_when_it_applies_and_the_upgrade_rule():
    """Fails on v15r5q: the code at the fallback only said 'a record with no kept plan is judged by the parameters'."""
    source = inspect.getsource(M)
    assert re.search(r"WHEN\s+THE\s+FALLBACK\s+APPLIES", source)
    assert re.search(r"UPGRADE\s+RULE:\s+never\s+change\s+quality_gate_bp\s+or\s+seed_draw_shares_bp\s+in\s+the"
                     r"\s+same\s+start\s+as\s+an\s+upgrade", source)
    assert getattr(M, "QUALITY_GATE_PUBLISHED_BP", None) == 5000
