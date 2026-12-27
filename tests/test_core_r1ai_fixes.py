"""Regression and must-fail tests for core fix round r1ai (HIGH).

Covers:
 1. L1 (MUST FAIL on r1ah, PASS on r1ai):
    - `test_mustfail_r1ai_1a_busy_lock_two_key_revoke_resend_records_pending_clear`:
      When a fresh two-key revoke finds `_stop_lock` busy after raising the version floor
      and is kept as a pending stop, re-sending the exact same record once `_stop_lock`
      frees MUST record `pending_clear`, upgrade `state.top`, and let `complete_clear()`
      clear the named one-key stop (rather than answering 'already in force' or consuming
      the version without a way to clear).
    - `test_mustfail_r1ai_1b_busy_lock_two_key_revoke_drained_before_resend_and_superseded_safe`:
      (a) Even if another stop drains the pending two-key revoke into `state.fence` before
          the caller re-sends it, re-sending the exact same record still records
          `pending_clear` and lets `complete_clear()` clear the named stop.
      (b) A DIFFERENT two-key revoke at the same version cannot hijack the raised version,
          and if a newer version (v3) lands first, re-sending the old v2 revoke records no
          `pending_clear` and never downgrades `state.top`.
 2. L2 (MUST FAIL on r1ah, PASS on r1ai):
    - `test_mustfail_r1ai_2_locked_upgrade_fault_downgrades_in_flight_entry_and_allows_recovery`:
      Injecting an exception inside the locked upgrade region of `_two_key_revoke`
      (drain, journal merge, or pre-persist snapshot) MUST release `_stop_lock`, never
      leave an `upgrade_in_flight=True` entry trapped in `_pending_stops`, keep value acts
      refused continuously with all six exits open, allow subsequent drains/flushes to
      persist the downgraded stop (or track unsaved `pending_clear` for post-upgrade
      snapshot faults), and allow exact re-send to complete `pending_clear` persistence
      and `complete_clear()`.
"""
from __future__ import annotations

from pathlib import Path
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, rec, scope
from tests.test_core_r1s_fixes import _setup_open_r1_r2

_EXITS = ("leave", "export", "destroy", "unlink", "cap_to_zero", "delete_account")


def _assert_six_exits_open(g: G.GateVerifier, route_id: str) -> None:
    for act in _EXITS:
        dec = g.authorize(route_id, act)
        assert dec.allow is True, f"exit {act!r} on {route_id!r} must stay open; got {dec}"


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _close_if_supported(obj) -> None:
    for target in (obj, getattr(obj, "versions", None), getattr(obj, "_fence_store", None)):
        fn = getattr(target, "close", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass


def _submit_with_busy_stop_lock_after_journal_read(
    g: G.GateVerifier,
    rev: G.Record,
    monkeypatch,
    *,
    route_id: str = "R1",
) -> G.Outcome:
    """Trigger busy `_stop_lock` right after `_read_verified_journal_stops` in `_two_key_revoke`."""
    held = threading.Event()
    rel = threading.Event()

    def holder() -> None:
        g._stop_lock.acquire()
        held.set()
        rel.wait(10.0)
        g._stop_lock.release()

    th = threading.Thread(target=holder, name="r1ai-stop-lock-holder")
    orig_rj = g._read_verified_journal_stops

    def wrapped_rj(r_id=None):
        result = orig_rj(r_id)
        if r_id == route_id and not held.is_set():
            th.start()
            assert held.wait(5.0), "holder failed to acquire _stop_lock"
        return result

    with monkeypatch.context() as mp:
        mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
        mp.setattr(g, "_read_verified_journal_stops", wrapped_rj)
        try:
            return g.submit(rev)
        finally:
            rel.set()
            if th.is_alive():
                th.join(5.0)


# ---------------------------------------------------------------------------
# 1. L1: fresh two-key revoke hitting busy _stop_lock -> re-send clears cleanly
# ---------------------------------------------------------------------------


def test_mustfail_r1ai_1a_busy_lock_two_key_revoke_resend_records_pending_clear(
    tmp_path, monkeypatch
):
    """Adapted for r1al D1/S1: a fresh two-key revoke hitting busy `_stop_lock` stays active
    as a pending plain stop (`clears nothing`, ever); exact re-send persists it as a plain stop
    without recording `pending_clear`, and a fresh higher two-key record (v3) naming both the
    prior stop and the fallback revoke clears both cleanly."""
    g, pub, _head, _vp, _fp, vs, fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, "l1a"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ai-l1a-s1")
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1a-rev",
            cleared=(h1,),
        )
        h_rev = G.record_hash(rev)
        pub.publish(rev)

        out1 = _submit_with_busy_stop_lock_after_journal_read(g, rev, monkeypatch, route_id="R1")
        assert out1.applied is True and out1.persisted is False, f"unexpected first outcome: {out1}"
        assert "STOP NOT SAVED" in out1.reason
        assert "clears nothing" in out1.reason
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
        assert 2 not in g._routes["R1"].pending_clear

        # Exact re-send persists rev as a plain stop (no upgrade, clears nothing).
        out2 = g.submit(rev)
        assert out2.applied is True and out2.persisted is True, f"unexpected resend outcome: {out2}"
        assert "clears nothing" in out2.reason
        assert 2 not in g._routes["R1"].pending_clear
        assert ("R1", h_rev) not in g._pending_stops
        assert h_rev in g.one_key_hashes("R1")
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")

        # Fresh higher two-key record v3 naming both h1 and h_rev clears both cleanly.
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1a-rev-v3",
            cleared=(h1, h_rev),
        )
        pub.publish(rev_v3)
        out3 = g.submit(rev_v3)
        assert out3.applied is True and out3.persisted is True
        assert 3 in g._routes["R1"].pending_clear
        assert g._routes["R1"].top.version == 3 and g._routes["R1"].top.kind == "revoke"
        assert g.complete_clear("R1", 3) is True, (
            f"complete_clear must succeed: {g.last_complete_clear_reason}"
        )
        assert h1 not in g.one_key_hashes("R1"), "named stop h1 must be cleared after complete_clear"
        assert h_rev not in g.one_key_hashes("R1"), "named fallback stop h_rev must be cleared after complete_clear"
        assert g.authorize("R1", "pay", amount=1).allow is False
        disk_r1 = fs.load_all().get("R1", ({}, {}, {}))
        assert h1 not in disk_r1[0] and h_rev not in disk_r1[0]
    finally:
        _close_if_supported(g)


def test_mustfail_r1ai_1b_busy_lock_two_key_revoke_drained_before_resend_and_superseded_safe(
    tmp_path, monkeypatch
):
    """Adapted for r1al D1/S1: (a) a pending two-key revoke drained into `state.fence` before
    re-send stays a plain stop (`already in force` + `clears nothing`); a fresh v3 record naming
    both stops clears them. (b) Another v2 revoke cannot hijack the version, and a newer v3
    record supersedes the old v2 revoke so re-send clears nothing and never downgrades top."""
    # --- Part A: drained into state.fence before re-send ---
    g1, pub1, _h1, _vp1, _fp1, _vs1, _fs1, _vd1, _fd1 = _setup_open_r1_r2(_subdir(tmp_path, "l1b_drain"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ai-l1b-s1")
        h1 = G.record_hash(s1)
        assert g1.submit(s1).persisted is True

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1b-rev",
            cleared=(h1,),
        )
        h_rev = G.record_hash(rev)
        pub1.publish(rev)

        out1 = _submit_with_busy_stop_lock_after_journal_read(g1, rev, monkeypatch, route_id="R1")
        assert out1.applied is True and out1.persisted is False

        # Trigger drain of `_pending_stops` via an unrelated stop on R2 BEFORE re-sending rev.
        s_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ai-l1b-r2")
        assert g1.submit(s_r2).persisted is True
        assert ("R1", h_rev) not in g1._pending_stops
        assert h_rev in g1._routes["R1"].fence
        assert h_rev not in g1._routes["R1"].history

        # Re-send of the SAME rev answers already in force (kept as a stop; it clears nothing).
        out2 = g1.submit(rev)
        assert out2.applied is True and out2.persisted is True, f"drained resend failed: {out2}"
        assert "already in force" in out2.reason.lower()
        assert "clears nothing" in out2.reason.lower()
        assert 2 not in g1._routes["R1"].pending_clear

        # Fresh v3 two-key revoke naming (h1, h_rev) clears both stops cleanly.
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1b-rev-v3",
            cleared=(h1, h_rev),
        )
        pub1.publish(rev_v3)
        assert g1.submit(rev_v3).persisted is True
        assert g1.complete_clear("R1", 3) is True, (
            f"complete_clear must succeed after fresh v3 record: {g1.last_complete_clear_reason}"
        )
        assert h1 not in g1.one_key_hashes("R1")
        assert h_rev not in g1.one_key_hashes("R1")
        assert g1.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g1, "R1")
    finally:
        _close_if_supported(g1)

    # --- Part B: different v2 revoke cannot hijack; newer v3 supersedes v2 ---
    g2, pub2, _h2, _vp2, _fp2, _vs2, _fs2, _vd2, _fd2 = _setup_open_r1_r2(_subdir(tmp_path, "l1b_super"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ai-l1b-s1b")
        h1 = G.record_hash(s1)
        assert g2.submit(s1).persisted is True

        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1b-v2",
            cleared=(h1,),
        )
        rev_v2_other = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1b-v2-other",
            cleared=(h1,),
        )
        pub2.publish(rev_v2)

        out1 = _submit_with_busy_stop_lock_after_journal_read(g2, rev_v2, monkeypatch, route_id="R1")
        assert out1.applied is True and out1.persisted is False

        # A DIFFERENT v2 record must NOT hijack the raised version or record pending_clear.
        out_other = g2.submit(rev_v2_other)
        assert out_other.applied is True
        assert "clears nothing" in out_other.reason
        assert 2 not in g2._routes["R1"].pending_clear
        assert g2._routes["R1"].top.version == 1

        # A newer v3 two-key revoke lands and supersedes v2.
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ai-l1b-v3",
        )
        pub2.publish(rev_v3)
        out_v3 = g2.submit(rev_v3)
        assert out_v3.applied is True and out_v3.persisted is True
        assert g2._routes["R1"].top.version == 3

        # Re-sending old rev_v2 must NOT record pending_clear[2] or downgrade top.
        out_old = g2.submit(rev_v2)
        assert out_old.applied is True
        assert "clears nothing" in out_old.reason
        assert 2 not in g2._routes["R1"].pending_clear
        assert g2._routes["R1"].top.version == 3
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R1")
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 2. L2: fault injection inside the locked upgrade region of _two_key_revoke
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fault_point", ["drain", "merge", "snapshot"])
def test_mustfail_r1ai_2_locked_upgrade_fault_downgrades_in_flight_entry_and_allows_recovery(
    tmp_path, monkeypatch, fault_point
):
    """An exception inside the locked upgrade region (`_drain_pending_stops_under_stop_lock`,
    `_merge_journal_stops_under_stop_lock`, or `_snapshot_route_for_persist_under_stop_lock`)
    MUST never leave an `upgrade_in_flight=True` entry trapped in `_pending_stops`: pre-upgrade
    faults downgrade the entry so drains/flushes persist it and re-send records `pending_clear`;
    post-upgrade snapshot faults pop `_pending_stops` and mark `_unsaved_two_key_pending_clears`
    so re-send persists `pending_clear` to disk."""
    g, pub, _head, _vp, _fp, _vs, fs, _vd, _fd = _setup_open_r1_r2(
        _subdir(tmp_path, f"l2_{fault_point}")
    )
    try:
        s1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid=f"r1ai-l2-s1-{fault_point}",
        )
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1ai-l2-rev-{fault_point}",
            cleared=(h1,),
        )
        h_rev = G.record_hash(rev)
        pub.publish(rev)

        attr_map = {
            "drain": "_drain_pending_stops_under_stop_lock",
            "merge": "_merge_journal_stops_under_stop_lock",
            "snapshot": "_snapshot_route_for_persist_under_stop_lock",
        }
        target_attr = attr_map[fault_point]
        orig_fn = getattr(g, target_attr)
        fired = {"count": 0}

        def boom_once(*args, **kwargs):
            if fired["count"] == 0:
                fired["count"] += 1
                raise RuntimeError(f"injected {fault_point} fault")
            return orig_fn(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(g, target_attr, boom_once)
            with pytest.raises(RuntimeError, match=f"injected {fault_point} fault"):
                g.submit(rev)

        assert fired["count"] == 1
        assert g._stop_lock.locked() is False, "_stop_lock must be released on exception"
        assert g.authorize("R1", "pay", amount=1).allow is False, (
            "route must stay fail-closed after locked-upgrade exception"
        )
        _assert_six_exits_open(g, "R1")

        # No entry in `_pending_stops` may remain stuck with `upgrade_in_flight=True`.
        stuck = [k for k, adm in list(g._pending_stops.items()) if adm.upgrade_in_flight]
        assert stuck == [], f"upgrade_in_flight entry leaked after {fault_point} fault: {stuck}"

        if fault_point in ("drain", "merge"):
            # Pre-upgrade fault: entry downgraded to drainable (`upgrade_in_flight=False`)
            # and stays a plain stop (S1: clears nothing, ever).
            assert ("R1", h_rev) in g._pending_stops
            assert g._pending_stops[("R1", h_rev)].upgrade_in_flight is False

            # A subsequent stop on R2 drains and persists the downgraded stop to disk.
            s_r2 = rec(
                2,
                "revoke",
                scope(routes=("R2",), acts=()),
                keys=(KEY_A,),
                route="R2",
                rid=f"r1ai-l2-r2-{fault_point}",
            )
            assert g.submit(s_r2).persisted is True
            assert ("R1", h_rev) not in g._pending_stops, (
                "downgraded entry must be drained by subsequent stop"
            )
            assert h_rev in g._routes["R1"].fence
            disk_r1_mid = fs.load_all().get("R1", ({}, {}, {}))
            assert h_rev in disk_r1_mid[0], (
                "downgraded entry must be persisted to disk fence on drain/flush"
            )

            # Re-sending the exact two-key revoke stays a plain stop (clears nothing);
            # a fresh higher two-key record v3 naming (h1, h_rev) clears both cleanly.
            out_retry = g.submit(rev)
            assert out_retry.applied is True and out_retry.persisted is True
            assert "clears nothing" in out_retry.reason
            assert 2 not in g._routes["R1"].pending_clear

            rev_v3 = rec(
                3,
                "revoke",
                scope(routes=("R1",), acts=()),
                keys=(KEY_A, KEY_B),
                route="R1",
                rid=f"r1ai-l2-rev-v3-{fault_point}",
                cleared=(h1, h_rev),
            )
            pub.publish(rev_v3)
            out_v3 = g.submit(rev_v3)
            assert out_v3.applied is True and out_v3.persisted is True
            assert 3 in g._routes["R1"].pending_clear
            clear_ver = 3
        else:
            # Post-upgrade snapshot fault: top/history/pending_clear were updated in memory,
            # pending entry was popped, and unsaved pending_clear was marked so exact re-send
            # retries disk persistence rather than silently returning persisted=True.
            assert ("R1", h_rev) not in g._pending_stops
            assert 2 in g._routes["R1"].pending_clear
            assert ("R1", h_rev) in g._unsaved_two_key_pending_clears
            disk_before = fs.load_all().get("R1", ({}, {}, {}))
            assert 2 not in disk_before[2]

            out_retry = g.submit(rev)
            assert out_retry.applied is True and out_retry.persisted is True, (
                f"retry after snapshot fault failed: {out_retry}"
            )
            assert ("R1", h_rev) not in g._unsaved_two_key_pending_clears
            clear_ver = 2

        disk_after = fs.load_all().get("R1", ({}, {}, {}))
        assert clear_ver in disk_after[2], (
            f"pending_clear[{clear_ver}] must be persisted on disk after retry ({fault_point})"
        )
        assert g.complete_clear("R1", clear_ver) is True, (
            f"complete_clear must succeed after {fault_point} recovery: {g.last_complete_clear_reason}"
        )
        assert h1 not in g.one_key_hashes("R1")
        if fault_point in ("drain", "merge"):
            assert h_rev not in g.one_key_hashes("R1")
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)
