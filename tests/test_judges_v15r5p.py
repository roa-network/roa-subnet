"""Judges v15r5p (fix round after the test host runs of v15r5o, 2026-11-25).

v15r5p changes no product code: the two failures of v15r5o were in tests (a stub with a fixed argument list, and a
tampered Desk file that left the v15r5o lapsed pay plan without its lapsed acceptance). The writer of
hold_lapsed_pay_plan (apply_hold_decision) and the parser of the Desk file (_parse_desk_counts) agree: the plan is
written only when the plan in force has the one plan form, under the very hash that goes into hold_lapsed, in the same
save. The tests below guard that agreement.

Every test here is a KEEP test (test_v15r5p_keep_*): it passes on v15r5o and must keep passing. None is must-fail
evidence (there is no product change to prove). No new product name is read at import time.
"""

from __future__ import annotations

import json

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5f as r5f
from roa.economy import market as M

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process
configured = r5.configured

#: the Desk-file keys and text, written out
LAPSED_KEY = "hold_lapsed"
LAPSED_PLAN_KEY = "hold_lapsed_pay_plan"
MALFORMED = r"the Desk counter file is malformed \(job lanes\)"


def _replaced_pay(tmp_path, monkeypatch):
    """A pay decision lapses unused and the ONE replacement pay decision is taken (the flow of the v15r5f test)."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    first = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    m.apply_hold_decision(first)
    w.clock.now = r5f.USE_MARK
    second = r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=r5f.USE_MARK, replaces_sha256=first["payload_sha256"])
    m.apply_hold_decision(second)
    return host, w, first["payload_sha256"], second["payload_sha256"]


def test_v15r5p_keep_a_replaced_pay_decision_survives_a_restart_and_is_paid(tmp_path, monkeypatch, configured):
    """KEEP (passes on v15r5o). The Desk file written by a replacement of a PAY decision is read back by the parser:
    hold_lapsed and hold_lapsed_pay_plan name the same ONE record, the lapsed plan has the plan form, and the start
    replays both records and pays by the replacement."""
    host, w, first_sha, second_sha = _replaced_pay(tmp_path, monkeypatch)
    lane = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert lane[M.HOLD_DECISION_KEY] == second_sha and list(lane[LAPSED_KEY]) == [first_sha]
    assert list(lane[LAPSED_PLAN_KEY]) == [first_sha] and set(lane[LAPSED_PLAN_KEY][first_sha]) == {
        "split", "payouts", "gate_bp", "shares_bp"}
    w = host.restart(w, r5f.USE_MARK)  # the restart that must not call the Desk file malformed
    m = w.market
    assert m._jobs["k"].hold_outcome == M.HOLD_PAY and m._jobs["k"].hold_decision_sha256 == second_sha
    assert m.settle("k") is not None and m.status("k") == M.STATUS_SETTLED
    assert host.restart(w, "2026-11-26T13:00:00Z").market.status("k") == M.STATUS_SETTLED


def test_v15r5p_keep_a_lapsed_plan_without_its_lapsed_acceptance_is_refused_as_malformed(tmp_path, monkeypatch, configured):
    """KEEP (passes on v15r5o). A Desk file that keeps the plan of a lapsed decision but not its acceptance tells no
    story: the start stops on the Desk file itself (the parser is not weakened). This is the exact Desk file the
    v15r5f test built before v15r5p; it now drops both keys."""
    host, w, _first, _second = _replaced_pay(tmp_path, monkeypatch)
    w = host.restart(w, r5f.USE_MARK)
    good = host.files()
    raw = json.loads(good[1])
    del raw[M.JOB_LANES_KEY]["k"][LAPSED_KEY]
    host.files(good[0], json.dumps(raw).encode(), good[2])
    # v15r5q: the Desk-file parser refuses with MarketError (not MarketStopped, the helper default)
    host.refused(MALFORMED, error=M.MarketError, now="2026-11-26T13:00:00Z")
    host.files(*good)
    assert host.boot("2026-11-26T13:00:00Z").market._jobs["k"].hold_outcome == M.HOLD_PAY
