"""Judges v15r5u (fix round of the six audits V15R5T, 2026-11-27): wording only.
W1 (review M1): the gate refusal no longer advises a lower gate (forbidden by an owner ruling on money-moving starts).
W2 (review M1): the runbook keeps the upgrade inactive on a legacy case and repeats the replay on fresh copies.
W3 (review M2): the runbook allows a straight restore only with no payment/refund/durable change after the snapshot.
Must-fail on v15r5t: all three fail there.
"""
import os

from roa.economy import market as M


def _runbook():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(M.__file__))))
    return open(os.path.join(root, "RUNBOOK-JUDGES-V15R5T.md")).read()


def test_v15r5u_w1_the_gate_refusal_says_stop_and_report_not_lower_the_gate():
    t = M.HELD_PLAN_GATE_LOW
    assert "start with that gate" not in t
    assert "Stop and report" in t and "do not lower the gate" in t and "#11613" in t


def test_v15r5u_w2_a_legacy_case_keeps_the_upgrade_inactive_and_repeats_the_replay():
    t = _runbook()
    assert "INACTIVE" in t and "FRESH copies" in t and "owner-approved resolution" in t


def test_v15r5u_w3_a_straight_restore_needs_no_change_after_the_snapshot():
    t = _runbook()
    assert "no payment, no refund, and no durable job or decision change" in t
    assert "reconcile them with the payment records" in t
