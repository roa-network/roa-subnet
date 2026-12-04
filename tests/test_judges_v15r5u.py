"""Judges (fix round of the six audits, 2026-11-27): wording only.
W1: the gate refusal no longer advises a lower gate (forbidden by on money-moving starts).
W2: the runbook keeps the upgrade inactive on a legacy case and repeats the replay on fresh copies.
W3: the runbook allows a straight restore only with no payment/refund/durable change after the snapshot.
Must-fail on: all three fail there.
"""
import os

from roa.economy import market as M


def _runbook():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(M.__file__))))
    return open(os.path.join(root, "RUNBOOK-JUDGES-V15R5T.md")).read()


def test_the_gate_refusal_says_stop_and_report_not_lower_the_gate():
    t = M.HELD_PLAN_GATE_LOW
    assert "start with that gate" not in t
    assert "Stop and report" in t and "do not lower the gate" in t and "published gate" in t


def test_a_legacy_case_keeps_the_upgrade_inactive_and_repeats_the_replay():
    t = _runbook()
    assert "INACTIVE" in t and "FRESH copies" in t and "owner-approved resolution" in t


def test_a_straight_restore_needs_no_change_after_the_snapshot():
    t = _runbook()
    assert "no payment, no refund, and no durable job or decision change" in t
    assert "reconcile them with the payment records" in t
