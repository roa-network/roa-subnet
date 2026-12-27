"""Regression and must-fail tests for core fix round r1aj (HIGH).

Covers:
 1. M1 (MUST FAIL on r1ai, PASS on r1aj):
    - `test_mustfail_r1aj_1a_contended_two_key_revoke_converges_through_retire`:
      After a contended two-key revoke (busy `_stop_lock` with or without early drain,
      busy `_op_lock`, or empty `cleared_one_key_ids`), exact re-send removes the revoke's
      own fallback digest from `state.fence` and the disk fence (retrying persistence on
      transient save failure), records `pending_clear` when named stops exist, lets
      `complete_clear()` clear named stops, and lets `retire_route()` succeed cleanly.
    - `test_mustfail_r1aj_1b_later_unnamed_stop_still_blocks_retire`:
      Removing the revoke's own fallback digest never touches any other stop; a later
      unnamed one-key stop on the same route (whether added before re-send or after
      re-send) stays in memory and on disk and still causes `retire_route()` to refuse
      with `active_stop_present`.
 2. L1 (MUST FAIL on r1ai, PASS on r1aj):
    - `test_mustfail_r1aj_2_authorize_refuses_within_ms_under_stalled_marker_lstat`:
      When a stop is already admitted in `_pending_stops` (or active in memory), both
      `authorize()` and `effective_scope()` check in-memory denial BEFORE any
      `durability_uncertain` `os.lstat` call and refuse within milliseconds even if the
      marker `lstat` stalls, while open routes still consult the marker on the allow path.
 3. L2 (MUST FAIL on r1ai, PASS on r1aj):
    - `test_mustfail_r1aj_3_post_replace_version_store_fsync_failure_keeps_exact_clearing_intent`:
      When a real post-replace parent-directory `os.fsync` failure hits `VersionStore`
      during a fresh two-key revoke, the exact record's clearing intent is preserved
      (bound strictly to that exact `(route, digest, version)`), a durability barrier is
      required before upgrade, a different same-version record cannot reuse or inherit it,
      and after `ensure_durable()` exact re-send converges through `complete_clear()` and
      `retire_route()`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stat
import threading
import time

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

    th = threading.Thread(target=holder, name="r1aj-stop-lock-holder")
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


def _submit_while_op_lock_held(g: G.GateVerifier, rev: G.Record) -> G.Outcome:
    """Submit a two-key revoke while `_op_lock` is held by a worker thread."""
    held = threading.Event()
    rel = threading.Event()

    def holder() -> None:
        g._op_lock.acquire()
        held.set()
        rel.wait(10.0)
        g._op_lock.release()

    th = threading.Thread(target=holder, name="r1aj-op-lock-holder")
    th.start()
    try:
        assert held.wait(5.0), "holder failed to acquire _op_lock"
        return g.submit(rev)
    finally:
        rel.set()
        th.join(5.0)


# ---------------------------------------------------------------------------
# 1. M1: contended two-key revoke removes own fallback digest and converges
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode",
    [
        "busy_stop_lock_no_drain",
        "busy_stop_lock_drained",
        "op_lock_busy",
        "busy_stop_lock_drained_empty_cleared",
        "busy_stop_lock_drained_retry_save_failure",
    ],
)
def test_mustfail_r1aj_1a_contended_two_key_revoke_converges_through_retire(
    tmp_path, monkeypatch, mode
):
    """Adapted for r1al D1/S1: a contended two-key revoke stays a plain stop (`clears nothing`,
    ever); exact re-send persists it without self-clearing; issuing a fresh higher two-key record
    (v3) naming the listed stops AND the fallback revoke hash clears them via `complete_clear()`,
    and `retire_route(v4)` succeeds with pay denied throughout."""
    g, pub, head, _vp, _fp, _vs, fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, f"m1a-{mode}"))
    try:
        has_named = mode != "busy_stop_lock_drained_empty_cleared"
        h1 = None
        if has_named:
            s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1aj-m1a-s1-{mode}")
            h1 = G.record_hash(s1)
            assert g.submit(s1).persisted is True
            assert g.authorize("R1", "pay", amount=1).allow is False

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1a-rev-{mode}",
            cleared=((h1,) if h1 is not None else ()),
        )
        h_rev = G.record_hash(rev)
        pub.publish(rev)

        if mode == "op_lock_busy":
            out1 = _submit_while_op_lock_held(g, rev)
            assert out1.applied is True and out1.persisted is True
            assert "clears nothing" in out1.reason
            assert h_rev in fs.load_all()["R1"][0]
        else:
            out1 = _submit_with_busy_stop_lock_after_journal_read(g, rev, monkeypatch, route_id="R1")
            assert out1.applied is True and out1.persisted is False
            assert "STOP NOT SAVED" in out1.reason

        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")

        if mode in (
            "busy_stop_lock_drained",
            "busy_stop_lock_drained_empty_cleared",
            "busy_stop_lock_drained_retry_save_failure",
        ):
            s_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1aj-m1a-r2-{mode}")
            assert g.submit(s_r2).persisted is True
            assert ("R1", h_rev) not in g._pending_stops
            assert h_rev in g._routes["R1"].fence
            assert h_rev in fs.load_all()["R1"][0]
            assert g.authorize("R1", "pay", amount=1).allow is False

        # Exact re-send keeps rev as a plain stop (never upgrades, never self-clears).
        out2 = g.submit(rev)
        assert out2.applied is True and out2.persisted is True, f"resend failed ({mode}): {out2}"
        assert "clears nothing" in out2.reason, f"expected plain-stop wording ({mode}): {out2}"
        assert 2 not in g._routes["R1"].pending_clear
        assert h_rev in g.one_key_hashes("R1")
        assert h_rev in fs.load_all()["R1"][0]
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")

        # Fresh v3 two-key revoke naming both h1 (if present) and h_rev clears them cleanly.
        to_clear = (h1, h_rev) if h1 is not None else (h_rev,)
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1a-rev3-{mode}",
            cleared=to_clear,
        )
        pub.publish(rev_v3)
        if mode == "busy_stop_lock_drained_retry_save_failure":
            orig_save = fs.save_route
            fail_once = {"fail": True}

            def failing_save(*args, **kwargs):
                if fail_once["fail"]:
                    fail_once["fail"] = False
                    raise G.GateRefused("simulated transient fence store save failure")
                return orig_save(*args, **kwargs)

            with monkeypatch.context() as mp:
                mp.setattr(fs, "save_route", failing_save)
                out_fail = g.submit(rev_v3)
            assert out_fail.applied is True and out_fail.persisted is False
            assert "STOP NOT SAVED" in out_fail.reason
            assert ("R1", G.record_hash(rev_v3)) in g._unsaved_two_key_pending_clears
            out_v3 = g.submit(rev_v3)
            assert out_v3.applied is True and out_v3.persisted is True
            assert ("R1", G.record_hash(rev_v3)) not in g._unsaved_two_key_pending_clears
            head.rv["R1"] = 3
            assert g.reconcile("R1").applied is True
        else:
            out_v3 = g.submit(rev_v3)
            assert out_v3.applied is True and out_v3.persisted is True

        assert 3 in g._routes["R1"].pending_clear
        assert g.complete_clear("R1", 3) is True, (
            f"complete_clear failed ({mode}): {g.last_complete_clear_reason}"
        )
        if h1 is not None:
            assert h1 not in g.one_key_hashes("R1")
            assert h1 not in fs.load_all().get("R1", ({},))[0]
        assert h_rev not in g.one_key_hashes("R1")
        assert h_rev not in fs.load_all().get("R1", ({},))[0]
        assert g.authorize("R1", "pay", amount=1).allow is False

        ret_v4 = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1a-ret4-{mode}",
        )
        pub.publish(ret_v4)
        out_ret = g.retire_route(ret_v4)
        assert out_ret.applied is True, f"retire_route v4 must succeed ({mode}); got {out_ret}"
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)


@pytest.mark.parametrize("when_added", ["before_resend", "after_resend"])
def test_mustfail_r1aj_1b_later_unnamed_stop_still_blocks_retire(
    tmp_path, monkeypatch, when_added
):
    """Adapted for r1al D1/S1: clearing a contended two-key revoke and its named stop via a
    fresh v3 record must NEVER touch any other unnamed stop; a later unnamed stop on R1 survives
    in memory and on disk and still blocks `retire_route()`."""
    g, pub, _head, _vp, _fp, _vs, fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, f"m1b-{when_added}"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1aj-m1b-s1-{when_added}")
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1b-rev-{when_added}",
            cleared=(h1,),
        )
        h_rev = G.record_hash(rev)
        pub.publish(rev)

        out1 = _submit_with_busy_stop_lock_after_journal_read(g, rev, monkeypatch, route_id="R1")
        assert out1.applied is True and out1.persisted is False

        # Drain rev into R1 fence & disk fence via unrelated R2 stop.
        s_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1aj-m1b-r2-{when_added}")
        assert g.submit(s_r2).persisted is True
        assert h_rev in fs.load_all()["R1"][0]

        s_unnamed = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid=f"r1aj-m1b-unnamed-{when_added}"
        )
        h_unnamed = G.record_hash(s_unnamed)

        if when_added == "before_resend":
            assert g.submit(s_unnamed).persisted is True

        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1b-rev3-{when_added}",
            cleared=(h1, h_rev),
        )
        pub.publish(rev_v3)
        out_v3 = g.submit(rev_v3)
        assert out_v3.applied is True and out_v3.persisted is True

        if when_added == "after_resend":
            assert g.submit(s_unnamed).persisted is True

        assert g.complete_clear("R1", 3) is True
        assert h1 not in g.one_key_hashes("R1")
        assert h_rev not in g.one_key_hashes("R1")
        assert h_unnamed in g.one_key_hashes("R1"), "later unnamed stop must survive in memory"
        assert h_unnamed in fs.load_all()["R1"][0], "later unnamed stop must survive on disk"

        ret_v4 = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"r1aj-m1b-ret4-{when_added}",
        )
        pub.publish(ret_v4)
        out_ret = g.retire_route(ret_v4)
        assert out_ret.applied is False, f"retire_route must refuse with unnamed stop active: {out_ret}"
        assert "active_stop_present" in out_ret.reason
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. L1: authorize / effective_scope refuse within ms under stalled lstat
# ---------------------------------------------------------------------------


def test_mustfail_r1aj_2_authorize_refuses_within_ms_under_stalled_marker_lstat(
    tmp_path, monkeypatch
):
    """With a two-key revoke already in `_pending_stops` (paused at head read) and `.uncertain`
    marker `os.lstat` stalled, BOTH `authorize()` and `effective_scope()` must refuse within
    milliseconds without entering the stalled `os.lstat`. On an open route with no stop, the
    allow path still consults the marker."""
    g, pub, _head, _vp, _fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, "l1"))
    try:
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l1-head-paused",
        )
        h_rev = G.record_hash(rev)
        pub.publish(rev)

        in_head = threading.Event()
        release = threading.Event()
        lstat_hit_by_probe = threading.Event()

        orig_head_ver = g._head_route_version_if_fresh
        orig_lstat = G.os.lstat

        def paused_head_ver(*args, **kwargs):
            if not in_head.is_set():
                in_head.set()
                release.wait(10.0)
            return orig_head_ver(*args, **kwargs)

        def stalled_marker_lstat(path, *args, **kwargs):
            if threading.current_thread().name.startswith("r1aj-l1-probe") and str(path).endswith(".uncertain"):
                lstat_hit_by_probe.set()
                release.wait(10.0)
            return orig_lstat(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(g, "_head_route_version_if_fresh", paused_head_ver)
            mp.setattr(G.os, "lstat", stalled_marker_lstat)
            with (
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="r1aj-l1-submit") as sub_pool,
                ThreadPoolExecutor(max_workers=2, thread_name_prefix="r1aj-l1-probe") as probe_pool,
            ):
                fut_sub = sub_pool.submit(g.submit, rev)
                try:
                    assert in_head.wait(5.0), "submit never reached _head_route_version_if_fresh"
                    assert h_rev in g.one_key_hashes("R1"), "digest must already be visible in pending"

                    t0 = time.monotonic()
                    fut_auth = probe_pool.submit(g.authorize, "R1", "pay", 1)
                    fut_scope = probe_pool.submit(g.effective_scope, "R1")
                    dec = fut_auth.result(timeout=0.5)
                    eff = fut_scope.result(timeout=0.5)
                    elapsed = time.monotonic() - t0

                    assert dec.allow is False, f"authorize must deny while pending: {dec}"
                    assert eff is None, f"effective_scope must return None while pending: {eff}"
                    assert elapsed < 0.25, f"denial stalled on marker lstat ({elapsed:.3f}s)"
                    assert not lstat_hit_by_probe.is_set(), (
                        "in-memory pending denial must NOT touch .uncertain os.lstat"
                    )
                    _assert_six_exits_open(g, "R1")
                finally:
                    release.set()
                out_sub = fut_sub.result(timeout=5.0)
                assert out_sub.applied is True

        # Post-upgrade (top.kind == 'revoke'): authorize also refuses immediately without marker lstat.
        lstat_hit_post = threading.Event()
        release_post = threading.Event()

        def stalled_lstat_post(path, *args, **kwargs):
            if threading.current_thread().name.startswith("r1aj-l1-post") and str(path).endswith(".uncertain"):
                lstat_hit_post.set()
                release_post.wait(10.0)
            return orig_lstat(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "lstat", stalled_lstat_post)
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="r1aj-l1-post") as post_pool:
                try:
                    t0 = time.monotonic()
                    fut_post = post_pool.submit(g.authorize, "R1", "pay", 1)
                    dec_post = fut_post.result(timeout=0.5)
                    elapsed_post = time.monotonic() - t0
                    assert dec_post.allow is False
                    assert elapsed_post < 0.25
                    assert not lstat_hit_post.is_set(), (
                        "in-memory revoked top must NOT wait on .uncertain os.lstat"
                    )

                    # Control: open route R2 MUST still consult the .uncertain marker on the allow path.
                    fut_open = post_pool.submit(g.authorize, "R2", "pay", 1)
                    assert lstat_hit_post.wait(2.0), "open route allow path must still check .uncertain marker"
                    assert not fut_open.done()
                finally:
                    release_post.set()
                assert fut_open.result(timeout=5.0).allow is True
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. L2: post-replace VersionStore fsync failure preserves exact clearing intent
# ---------------------------------------------------------------------------


def test_mustfail_r1aj_3_post_replace_version_store_fsync_failure_keeps_exact_clearing_intent(
    tmp_path, monkeypatch
):
    """Adapted for r1al D1/S1: post-replace parent-dir `os.fsync` failure on `VersionStore`
    keeps the two-key revoke as a plain stop (`clears nothing`, ever); exact re-send never
    upgrades it (even after `ensure_durable()`), a different same-version record cannot upgrade
    either, and after the durability barrier a fresh v3 two-key revoke naming BOTH the original
    stop and the fallback revoke clears them cleanly through `complete_clear()` and `retire_route()`."""
    g, pub, head, vp, _fp, vs, fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, "l2_part_a"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1aj-l2-s1")
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        rev_a = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2-rev-a",
            cleared=(h1,),
        )
        h_rev_a = G.record_hash(rev_a)
        pub.publish(rev_a)

        orig_atomic = G._atomic_write_json
        orig_fsync = G.os.fsync

        def fault_dir_fsync_on_v2(path, payload):
            if path == vp and payload.get("versions", {}).get("R1") == 2:
                def fail_dir_fsync(fd):
                    if stat.S_ISDIR(G.os.fstat(fd).st_mode):
                        raise OSError(5, "simulated parent-dir fsync failure")
                    return orig_fsync(fd)

                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(G.os, "fsync", fail_dir_fsync)
                    return orig_atomic(path, payload)
            return orig_atomic(path, payload)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", fault_dir_fsync_on_v2)
            out1 = g.submit(rev_a)

        assert out1.applied is True and out1.persisted is True
        assert "clears nothing" in out1.reason
        assert vs.highest("R1") == 2
        assert vs.durability_uncertain is True
        assert h_rev_a in fs.load_all()["R1"][0]
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")

        # Exact re-send before and after durability barrier stays a plain stop (clears nothing).
        with monkeypatch.context() as mp:
            mp.setattr(head, "read", lambda: None)
            out_pre_barrier = g.submit(rev_a)
        assert out_pre_barrier.applied is True
        assert "clears nothing" in out_pre_barrier.reason
        assert 2 not in g._routes["R1"].pending_clear

        vs.ensure_durable()
        assert vs.durability_uncertain is False
        out2 = g.submit(rev_a)
        assert out2.applied is True and out2.persisted is True
        assert "already in force" in out2.reason.lower()
        assert "clears nothing" in out2.reason.lower()
        assert 2 not in g._routes["R1"].pending_clear

        # Fresh v3 two-key revoke naming (h1, h_rev_a) converges through complete_clear + retire v4.
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2-rev-v3",
            cleared=(h1, h_rev_a),
        )
        pub.publish(rev_v3)
        out3 = g.submit(rev_v3)
        assert out3.applied is True and out3.persisted is True
        assert out3.pending_clear == (h1, h_rev_a)
        assert 3 in g._routes["R1"].pending_clear
        assert 3 in fs.load_all()["R1"][2], "pending_clear[3] must be durable on disk"
        assert g._routes["R1"].top.version == 3 and g._routes["R1"].top.kind == "revoke"

        assert g.complete_clear("R1", 3) is True, (
            f"complete_clear failed: {g.last_complete_clear_reason}"
        )
        assert h1 not in g.one_key_hashes("R1")
        assert h_rev_a not in g.one_key_hashes("R1")
        assert h1 not in fs.load_all()["R1"][0]
        assert h_rev_a not in fs.load_all()["R1"][0]
        assert g.authorize("R1", "pay", amount=1).allow is False

        ret_v4 = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2-ret4",
        )
        pub.publish(ret_v4)
        out_ret = g.retire_route(ret_v4)
        assert out_ret.applied is True, f"retire_route v4 must succeed after barrier+v3+clear: {out_ret}"
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)

    # Part B: neither rev_b2 nor rev_a2 upgrades at v2; a fresh v3 record clears only named stops.
    g2, pub2, _head2, vp2, _fp2, vs2, fs2, _vd2, _fd2 = _setup_open_r1_r2(_subdir(tmp_path, "l2_part_b"))
    try:
        s1_b = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1aj-l2b-s1")
        h1_b = G.record_hash(s1_b)
        assert g2.submit(s1_b).persisted is True

        rev_a2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2b-rev-a",
            cleared=(h1_b,),
        )
        h_rev_a2 = G.record_hash(rev_a2)
        pub2.publish(rev_a2)

        rev_b2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2b-rev-b-other",
            cleared=(h1_b,),
        )
        h_rev_b2 = G.record_hash(rev_b2)
        assert h_rev_b2 != h_rev_a2

        orig_atomic2 = G._atomic_write_json
        orig_fsync2 = G.os.fsync

        def fault_dir_fsync_on_v2_b(path, payload):
            if path == vp2 and payload.get("versions", {}).get("R1") == 2:
                def fail_dir_fsync2(fd):
                    if stat.S_ISDIR(G.os.fstat(fd).st_mode):
                        raise OSError(5, "simulated parent-dir fsync failure")
                    return orig_fsync2(fd)

                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(G.os, "fsync", fail_dir_fsync2)
                    return orig_atomic2(path, payload)
            return orig_atomic2(path, payload)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", fault_dir_fsync_on_v2_b)
            out1_b = g2.submit(rev_a2)
        assert out1_b.applied is True and "clears nothing" in out1_b.reason
        assert vs2.highest("R1") == 2 and vs2.durability_uncertain is True

        out_b_before = g2.submit(rev_b2)
        assert out_b_before.applied is True and "clears nothing" in out_b_before.reason
        assert 2 not in g2._routes["R1"].pending_clear
        assert g2._routes["R1"].top.version == 1

        vs2.ensure_durable()
        assert vs2.durability_uncertain is False
        out_b_after = g2.submit(rev_b2)
        assert out_b_after.applied is True and "clears nothing" in out_b_after.reason
        assert 2 not in g2._routes["R1"].pending_clear
        assert g2._routes["R1"].top.version == 1

        # Fresh v3 naming (h1_b, h_rev_a2) clears only those; unnamed rev_b2 stays in fence.
        rev_v3b = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1aj-l2b-rev-v3",
            cleared=(h1_b, h_rev_a2),
        )
        pub2.publish(rev_v3b)
        assert g2.submit(rev_v3b).persisted is True
        assert g2.complete_clear("R1", 3) is True
        assert h1_b not in g2.one_key_hashes("R1")
        assert h_rev_a2 not in g2.one_key_hashes("R1")
        assert h_rev_b2 in g2.one_key_hashes("R1")
        assert h_rev_b2 in fs2.load_all()["R1"][0]
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R1")
    finally:
        _close_if_supported(g2)
