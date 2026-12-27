"""Regression and must-fail tests for core fix round r1ag (HIGH).

Covers non-blocking stop admission during FenceStore disk I/O and fsync (AG1), lock-free
pending-stop admission when `_stop_lock` is contended + distinct `'STOP NOT SAVED'` vs
`'STOP NOT APPLIED'` wording (AG1 / AG2), copy-before-iterate fixes in `reconcile()` and
journal compaction (AG3 / AG4), and contended two-key revoke re-send (AG5):
 1. AG1 retire fault schedules (MUST FAIL on r1af, PASS on r1ag):
    - `test_mustfail_r1ag_1_retire_proof_write_and_fsync_schedules`:
      File-backed two-phase fault schedules (paused in `FenceStore._write_raw` before replace
      and paused inside `os.fsync` on a fence-store directory fd):
      * Other-route stop on R1 during `retire_route('R2')`: stop applies in memory at once
        (`applied=True`), `authorize('R1', 'pay')` is refused during and after retirement,
        R2 retirement completes, and the R1 stop is persisted on disk afterwards.
      * Same-route stop on R2 during `retire_route('R2')`: stop applies in memory at once,
        `authorize('R2', 'pay')` is refused during and after, `retire_route('R2')` rolls back
        the unlanded proof and refuses (`active_stop_present`) without calling `retire_head_floor`,
        and the R2 stop is persisted on disk afterwards (removable only by a named verified clear).
 2. AG1 `complete_clear` fault schedules (MUST FAIL on r1af, PASS on r1ag):
    - `test_mustfail_r1ag_2_complete_clear_write_and_fsync_schedules`:
      Same two disk I/O schedules (`before_replace` and `fsync`) on `complete_clear('R2', 2)`:
      * Other-route stop on R1 applies in memory at once, `pay` refused during and after, saved
        on disk afterwards.
      * Same-route new unnamed stop on R2 applies in memory at once, `pay` refused during and
        after, named old stop is cleared while the new unnamed stop survives in memory and on disk.
 3. AG1 `reconcile` fault schedules (MUST FAIL on r1af, PASS on r1ag):
    - `test_mustfail_r1ag_3_reconcile_write_and_fsync_schedules`:
      Same two disk I/O schedules (`before_replace` and `fsync`) on `reconcile` Phase 3 fence
      persistence:
      * Other-route stop on R1 during `reconcile('R2')` applies in memory at once, `pay` refused
        during and after, saved on disk afterwards.
      * Same-route stop on R1 during `reconcile('R1')` applies in memory at once, `pay` refused
        during and after, `reconcile('R1')` refuses without clearing R1's reconcile flag, and the
        R1 stop is saved on disk afterwards.
 4. AG1 / AG2 lock-free pending stop admission & `'STOP NOT SAVED'` vs `'STOP NOT APPLIED'`
    (MUST FAIL on r1af, PASS on r1ag):
    - `test_mustfail_r1ag_4_pending_stop_when_stop_lock_busy_and_label_distinction`:
      With `_stop_lock` held past timeout, `submit(stop)` NEVER refuses the stop: puts it in the
      lock-free pending set consulted by `authorize()` and `effective_scope()`, returns
      `Outcome(applied=True, persisted=False)` with `'STOP NOT SAVED'` + ERROR log, refuses `pay`
      while keeping six exits open, and persists the stop after lock release. Double-save failure
      also uses `'STOP NOT SAVED'` (never `'STOP NOT APPLIED'`, reserved for real refusals).
 5. AG3 / AG4 / AG5 Lows (MUST FAIL on r1af, PASS on r1ag):
    - `test_mustfail_r1ag_5_lows_copy_before_iterate_compaction_and_contended_two_key_resend`:
      Verifies copy-before-iterate in `reconcile()` `local_hashes` (no `RuntimeError` on forced
      interleave), copy-before-iterate in journal compaction over `self._routes.items()`, and
      contended two-key revoke re-send recording `pending_clear` so `complete_clear` clears the
      named stop.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import threading
import time

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, rec, scope
from tests.test_core_r1s_fixes import _hold_lock_during, _setup_open_r1_r2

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


@contextmanager
def _paused_in_holder(monkeypatch, obj, attr_name, work, predicate=lambda *_: True):
    """Pause the background `r1ag-holder` thread the first time `obj.<attr_name>` matches `predicate`."""
    orig = getattr(obj, attr_name)
    entered = threading.Event()
    resume = threading.Event()

    def wrapped(*args, **kwargs):
        if (
            threading.current_thread().name.startswith("r1ag-holder")
            and not entered.is_set()
            and predicate(*args)
        ):
            entered.set()
            assert resume.wait(timeout=15.0), f"timed out waiting to resume {attr_name}"
        return orig(*args, **kwargs)

    with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="r1ag-holder") as pool:
        mp.setattr(obj, attr_name, wrapped)
        fut = pool.submit(work)
        try:
            assert entered.wait(timeout=10.0), f"holder never reached {attr_name}"
            yield fut, resume
        finally:
            resume.set()
            fut.result(timeout=15.0)


def _fd_in_dir(fd: int, target_dir: Path) -> bool:
    try:
        link = os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return False
    prefix = str(target_dir)
    return link == prefix or link.startswith(prefix + "/")


def _setup_r2_pending_clear(tmp_path: Path):
    g, public, head, vp, fp, vs, fs, vdir, fdir = _setup_open_r1_r2(tmp_path)
    s_old = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ag-cc-old")
    h_old = G.record_hash(s_old)
    assert g.submit(s_old).applied is True
    rev_v2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1ag-cc-2k-v2",
        cleared=(h_old,),
    )
    out_2k = g.submit(rev_v2)
    assert out_2k.applied is True and out_2k.persisted is True
    assert 2 in g._routes["R2"].pending_clear
    public.publish(rev_v2)
    return g, public, head, vp, fp, vs, fs, vdir, fdir, h_old, rev_v2


# ---------------------------------------------------------------------------
# 1. Retire proof write & fsync schedules (other-route R1 + same-route R2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["before_replace", "fsync"])
def test_mustfail_r1ag_1_retire_proof_write_and_fsync_schedules(tmp_path, monkeypatch, caplog, phase):
    """File-backed verifier:
    Part A: retire_route('R2') paused in FenceStore._write_raw (before_replace) or os.fsync on
            fence-dir fd (fsync). Unpublished one-key stop on R1 MUST apply in memory at once,
            refuse R1 pay during and after retire, return applied=True (not refused), and be saved
            on disk after retire finishes.
    Part B: same-route one-key stop on R2 during retire_route('R2') proof write/fsync MUST apply
            in memory at once, cause retire_route('R2') to roll back the proof and refuse with
            active_stop_present (without raising retired_floor), keep R2 pay refused during and
            after, save the stop on disk afterwards, and keep it until a named verified clear."""
    # --- Part A: other-route stop on R1 during R2 retire proof write / fsync ---
    g, public, head, _vp, _fp, vs, fs, _vdir, fdir = _setup_open_r1_r2(_subdir(tmp_path, f"a-{phase}"))
    try:
        # Use bounded short store-lock timeout on fsync/before_replace so test completes fast
        # while still exercising full lock-contention timeout (holder stays paused until submit returns).
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        ret_r2 = rec(
            2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ag-ret-r2"
        )
        public.publish(ret_r2)
        stop_r1 = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-stop-r1"
        )
        h_r1 = G.record_hash(stop_r1)

        if phase == "before_replace":
            target = (fs, "_write_raw", lambda: g.retire_route(ret_r2), lambda *_: True)
        else:
            target = (os, "fsync", lambda: g.retire_route(ret_r2), lambda fd: _fd_in_dir(fd, fdir))

        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            with _paused_in_holder(monkeypatch, *target) as (fut, _resume):
                ans = g.submit(stop_r1)
                allow_during = g.authorize("R1", "pay", amount=1).allow
                hashes_during = g.one_key_hashes("R1")
                assert not fut.done(), "holder should still be paused during stop admission"
                _assert_six_exits_open(g, "R1")
                _assert_six_exits_open(g, "R2")

        ret_res = fut.result()
        assert ans.applied is True, f"R1 stop MUST apply in memory during R2 {phase}: {ans}"
        assert ans.persisted is False, f"expected persisted=False while store locks held: {ans}"
        assert "STOP NOT SAVED" in ans.reason, f"expected STOP NOT SAVED label, got: {ans.reason!r}"
        assert "STOP NOT APPLIED" not in ans.reason, f"misleading STOP NOT APPLIED on applied stop: {ans.reason!r}"
        assert allow_during is False, f"R1 pay MUST be refused during R2 {phase}"
        assert h_r1 in hashes_during, "R1 stop hash must be visible in one_key_hashes during stall"
        assert ret_res.applied is True, f"R2 retire should still succeed on unrelated R1 stop: {ret_res}"
        assert vs.retired_floor("R2") == 2

        # Drop retired R2 from head normally and confirm R1 remains stopped in memory AND on disk
        head.rv.pop("R2", None)
        head.fh.pop("R2", None)
        after_dec = g.authorize("R1", "pay", amount=1)
        assert after_dec.allow is False, f"R1 pay MUST stay refused after R2 retire ({phase}): {after_dec}"
        assert h_r1 in g.one_key_hashes("R1"), "R1 stop hash missing from memory after retire"
        assert h_r1 in fs.load_all().get("R1", ({},))[0], "R1 stop must be saved on disk after retire"
        _assert_six_exits_open(g, "R1")

        # Caller retry persists cleanly (persisted=True) and reconcile preserves the stop
        retry_out = g.submit(stop_r1)
        assert retry_out.applied is True and retry_out.persisted is True, f"retry failed: {retry_out}"
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert h_r1 in fs.load_all().get("R1", ({},))[0]
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part B: same-route stop on R2 during R2 retire proof write / fsync ---
    g2, public2, head2, _vp2, _fp2, vs2, fs2, _vdir2, fdir2 = _setup_open_r1_r2(_subdir(tmp_path, f"b-{phase}"))
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        ret_r2_b = rec(
            2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ag-ret-same-r2"
        )
        public2.publish(ret_r2_b)
        stop_r2 = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ag-stop-same-r2"
        )
        h_r2 = G.record_hash(stop_r2)

        if phase == "before_replace":
            target2 = (fs2, "_write_raw", lambda: g2.retire_route(ret_r2_b), lambda *_: True)
        else:
            target2 = (os, "fsync", lambda: g2.retire_route(ret_r2_b), lambda fd: _fd_in_dir(fd, fdir2))

        with _paused_in_holder(monkeypatch, *target2) as (fut2, _resume2):
            ans2 = g2.submit(stop_r2)
            allow_during2 = g2.authorize("R2", "pay", amount=1).allow
            assert not fut2.done()
            _assert_six_exits_open(g2, "R2")

        ret_res2 = fut2.result()
        assert ans2.applied is True, f"same-route R2 stop MUST apply in memory during {phase}: {ans2}"
        assert allow_during2 is False, f"R2 pay MUST be refused during {phase}"
        assert ret_res2.applied is False, (
            f"retire_route('R2') MUST roll back & refuse when same-route stop arrives in {phase}: {ret_res2}"
        )
        assert "active_stop_present" in ret_res2.reason, f"expected active_stop_present, got: {ret_res2}"
        assert vs2.retired_floor("R2") == 0, "retire_head_floor MUST NOT run after same-route stop arrived"
        assert "R2" not in fs2.load_retired_proofs(), "unlanded R2 retired proof MUST be rolled back"
        assert h_r2 in g2.one_key_hashes("R2"), "R2 stop must remain in memory"
        assert h_r2 in fs2.load_all().get("R2", ({},))[0], "R2 stop must be saved on disk afterwards"
        assert g2.authorize("R2", "pay", amount=1).allow is False

        # Only an explicitly named, verified clearing record can remove stop_r2
        open_unnamed = rec(
            3, "open", scope(routes=("R2",), limit=50), keys=(KEY_A, KEY_B), route="R2", rid="r1ag-open-unnamed"
        )
        public2.publish(open_unnamed)
        assert g2.submit(open_unnamed).applied is True
        head2.rv["R2"] = 3
        assert g2.reconcile("R2").applied is True
        assert h_r2 in g2.one_key_hashes("R2")
        assert g2.authorize("R2", "pay", amount=1).allow is False

        open_named = rec(
            4,
            "open",
            scope(routes=("R2",), limit=50),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ag-open-named",
            cleared=(h_r2,),
        )
        public2.publish(open_named)
        assert g2.submit(open_named).applied is True
        head2.rv["R2"] = 4
        assert g2.reconcile("R2").applied is True
        assert h_r2 not in g2.one_key_hashes("R2")
        assert g2.authorize("R2", "pay", amount=1).allow is True
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 2. complete_clear write & fsync schedules (other-route R1 + same-route R2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["before_replace", "fsync"])
def test_mustfail_r1ag_2_complete_clear_write_and_fsync_schedules(tmp_path, monkeypatch, phase):
    """File-backed verifier:
    Part A: other-route stop on R1 during complete_clear('R2', 2) _write_raw / fsync applies
            in memory at once, refuses R1 pay during and after, and is saved on disk afterwards.
    Part B: same-route new unnamed stop on R2 during complete_clear('R2', 2) _write_raw / fsync
            applies in memory at once, refuses R2 pay during and after, and survives in memory
            and on disk while only the named old stop is cleared."""
    # --- Part A: other-route stop on R1 ---
    g, _pub, _head, _vp, _fp, _vs, fs, _vdir, fdir, h_old, _rev = _setup_r2_pending_clear(
        _subdir(tmp_path, f"a-{phase}")
    )
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        stop_r1 = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-cc-stop-r1"
        )
        h_r1 = G.record_hash(stop_r1)

        if phase == "before_replace":
            target = (fs, "_write_raw", lambda: g.complete_clear("R2", 2), lambda *_: True)
        else:
            target = (os, "fsync", lambda: g.complete_clear("R2", 2), lambda fd: _fd_in_dir(fd, fdir))

        with _paused_in_holder(monkeypatch, *target) as (fut, _resume):
            ans = g.submit(stop_r1)
            allow_during = g.authorize("R1", "pay", amount=1).allow
            assert not fut.done()
            _assert_six_exits_open(g, "R1")

        cc_ok = fut.result()
        assert ans.applied is True, f"R1 stop MUST apply in memory during complete_clear {phase}: {ans}"
        assert "STOP NOT SAVED" in ans.reason and "STOP NOT APPLIED" not in ans.reason
        assert allow_during is False
        assert cc_ok is True, f"complete_clear('R2', 2) should finish: {cc_ok}"
        assert h_old not in g.one_key_hashes("R2")
        assert h_r1 in g.one_key_hashes("R1")
        assert h_r1 in fs.load_all().get("R1", ({},))[0], "R1 stop must be saved on disk after complete_clear"
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part B: same-route new unnamed stop on R2 ---
    g2, _pub2, _head2, _vp2, _fp2, _vs2, fs2, _vdir2, fdir2, h_old2, _rev2 = _setup_r2_pending_clear(
        _subdir(tmp_path, f"b-{phase}")
    )
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        s_new = rec(
            3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1ag-cc-same-r2"
        )
        h_new = G.record_hash(s_new)

        if phase == "before_replace":
            target2 = (fs2, "_write_raw", lambda: g2.complete_clear("R2", 2), lambda *_: True)
        else:
            target2 = (os, "fsync", lambda: g2.complete_clear("R2", 2), lambda fd: _fd_in_dir(fd, fdir2))

        with _paused_in_holder(monkeypatch, *target2) as (fut2, _resume2):
            ans2 = g2.submit(s_new)
            allow_during2 = g2.authorize("R2", "pay", amount=1).allow
            assert not fut2.done()
            _assert_six_exits_open(g2, "R2")

        cc_ok2 = fut2.result()
        assert ans2.applied is True, f"R2 unnamed stop MUST apply during complete_clear {phase}: {ans2}"
        assert allow_during2 is False
        assert cc_ok2 is True
        assert h_old2 not in g2.one_key_hashes("R2"), "named old stop should be cleared"
        assert h_new in g2.one_key_hashes("R2"), "unnamed new R2 stop must survive in memory"
        assert h_new in fs2.load_all().get("R2", ({},))[0], "unnamed new R2 stop must be saved on disk"
        assert g2.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 3. reconcile Phase 3 fence write & fsync schedules (other-route + same-route)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["before_replace", "fsync"])
def test_mustfail_r1ag_3_reconcile_write_and_fsync_schedules(tmp_path, monkeypatch, phase):
    """File-backed verifier:
    Pause reconcile inside its Phase 3 final `save_route` write (`before_replace` or `fsync` on
    fence-dir fd — the exact region that held `_stop_lock` in r1af):
    Part A: other-route stop on R1 during `reconcile('R2')` applies in memory at once, refuses R1
            pay during and after, and is saved on disk afterwards.
    Part B: same-route stop on R1 during `reconcile('R1')` applies in memory at once, refuses R1
            pay during and after, causes `reconcile('R1')` to refuse without clearing R1's
            reconcile flag, and is saved on disk afterwards."""
    # --- Part A: R1 stop during reconcile('R2') Phase 3 save_route ---
    g, _pub, _head, _vp, _fp, _vs, fs, _vdir, fdir = _setup_open_r1_r2(_subdir(tmp_path, f"a-{phase}"))
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        stop_r1 = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-rec-stop-r1"
        )
        h_r1 = G.record_hash(stop_r1)

        in_save_route = threading.Event()
        orig_save_route = fs.save_route

        def tracked_save_route(*args, **kwargs):
            if threading.current_thread().name.startswith("r1ag-holder"):
                in_save_route.set()
            try:
                return orig_save_route(*args, **kwargs)
            finally:
                if threading.current_thread().name.startswith("r1ag-holder"):
                    in_save_route.clear()

        monkeypatch.setattr(fs, "save_route", tracked_save_route)
        if phase == "before_replace":
            target = (fs, "_write_raw", lambda: g.reconcile("R2"), lambda *_: in_save_route.is_set())
        else:
            target = (
                os,
                "fsync",
                lambda: g.reconcile("R2"),
                lambda fd: in_save_route.is_set() and _fd_in_dir(fd, fdir),
            )

        with _paused_in_holder(monkeypatch, *target) as (fut, _resume):
            ans = g.submit(stop_r1)
            allow_during = g.authorize("R1", "pay", amount=1).allow
            assert not fut.done()
            _assert_six_exits_open(g, "R1")

        fut.result()
        assert ans.applied is True, f"R1 stop MUST apply during reconcile('R2') {phase}: {ans}"
        assert allow_during is False
        assert h_r1 in g.one_key_hashes("R1")
        assert h_r1 in fs.load_all().get("R1", ({},))[0], "R1 stop must be saved on disk after reconcile"
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part B: same-route R1 stop during reconcile('R1') Phase 3 save_route ---
    g2, _pub2, _head2, _vp2, _fp2, _vs2, fs2, _vdir2, fdir2 = _setup_open_r1_r2(_subdir(tmp_path, f"b-{phase}"))
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        g2.mark_restored("R1")
        assert g2._route_needs_reconcile("R1") is True

        stop_r1_b = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-rec-same-r1"
        )
        h_r1_b = G.record_hash(stop_r1_b)

        in_save_route2 = threading.Event()
        orig_save_route2 = fs2.save_route

        def tracked_save_route2(*args, **kwargs):
            if threading.current_thread().name.startswith("r1ag-holder"):
                in_save_route2.set()
            try:
                return orig_save_route2(*args, **kwargs)
            finally:
                if threading.current_thread().name.startswith("r1ag-holder"):
                    in_save_route2.clear()

        monkeypatch.setattr(fs2, "save_route", tracked_save_route2)
        if phase == "before_replace":
            target2 = (fs2, "_write_raw", lambda: g2.reconcile("R1"), lambda *_: in_save_route2.is_set())
        else:
            target2 = (
                os,
                "fsync",
                lambda: g2.reconcile("R1"),
                lambda fd: in_save_route2.is_set() and _fd_in_dir(fd, fdir2),
            )

        with _paused_in_holder(monkeypatch, *target2) as (fut2, _resume2):
            ans2 = g2.submit(stop_r1_b)
            allow_during2 = g2.authorize("R1", "pay", amount=1).allow
            assert not fut2.done()
            _assert_six_exits_open(g2, "R1")

        rec_res2 = fut2.result()
        assert ans2.applied is True, f"same-route R1 stop MUST apply during reconcile('R1') {phase}: {ans2}"
        assert allow_during2 is False
        assert rec_res2.applied is False, (
            f"reconcile('R1') MUST refuse when same-route stop arrived during {phase}: {rec_res2}"
        )
        assert g2._route_needs_reconcile("R1") is True, "reconcile('R1') MUST NOT clear reconcile flag"
        assert h_r1_b in g2.one_key_hashes("R1")
        assert h_r1_b in fs2.load_all().get("R1", ({},))[0], "R1 stop must be saved on disk afterwards"
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 4. Lock-free pending stop when _stop_lock busy + STOP NOT SAVED vs APPLIED
# ---------------------------------------------------------------------------


def test_mustfail_r1ag_4_pending_stop_when_stop_lock_busy_and_label_distinction(
    tmp_path, monkeypatch, caplog
):
    """Verifies:
    1. Even if `_stop_lock` is held past timeout, `submit(stop)` NEVER refuses the stop:
       puts it into the lock-free pending set consulted by `authorize()` and `effective_scope()`,
       returns `Outcome(applied=True, persisted=False)` with `'STOP NOT SAVED'` + ERROR log,
       and persists the stop once `_stop_lock` is released and retried/reconciled.
    2. Double-save failure (main lock busy + side journal fails) returns `applied=True, persisted=False`
       with `'STOP NOT SAVED'` + ERROR log (NEVER `'STOP NOT APPLIED'`).
    3. Real refusals (e.g. bad signature / widening narrow) return `applied=False`."""
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)
        stop_pend = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-pending-r1"
        )
        h_pend = G.record_hash(stop_pend)

        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            assert g._stop_lock.acquire(timeout=1.0)
            try:
                out_pend = g.submit(stop_pend)
                # While _stop_lock is STILL held, lock-free readers MUST see the pending stop:
                pay_while_held = g.authorize("R1", "pay", amount=1)
                scope_while_held = g.effective_scope("R1")
                hashes_while_held = g.one_key_hashes("R1")
                ids_while_held = g.one_key_ids("R1")
                _assert_six_exits_open(g, "R1")
            finally:
                g._stop_lock.release()

        assert out_pend.applied is True and out_pend.persisted is False, (
            f"stop MUST apply as pending when _stop_lock is busy: {out_pend}"
        )
        assert "STOP NOT SAVED" in out_pend.reason, f"expected STOP NOT SAVED, got: {out_pend.reason!r}"
        assert "STOP NOT APPLIED" not in out_pend.reason, f"contradictory label: {out_pend.reason!r}"
        err_msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("STOP NOT SAVED" in m and "R1" in m for m in err_msgs), (
            f"expected ERROR log with STOP NOT SAVED, got: {err_msgs}"
        )
        assert pay_while_held.allow is False, f"pay must be refused lock-free while pending: {pay_while_held}"
        assert scope_while_held is None, f"effective_scope must be None while pending: {scope_while_held}"
        assert h_pend in hashes_while_held
        assert "r1ag-pending-r1" in ids_while_held

        # After release, re-sending persists the stop durably to FenceStore
        out_saved = g.submit(stop_pend)
        assert out_saved.applied is True and out_saved.persisted is True, f"retry must persist: {out_saved}"
        assert h_pend in fs.load_all().get("R1", ({},))[0]
        assert g.authorize("R1", "pay", amount=1).allow is False

        # Only an explicitly named, verified clearing record can remove it
        open_clear = rec(
            3,
            "open",
            scope(routes=("R1",), limit=50),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ag-clear-pend",
            cleared=(h_pend,),
        )
        public.publish(open_clear)
        assert g.submit(open_clear).applied is True
        head.rv["R1"] = 3
        assert h_pend not in g.one_key_hashes("R1")
        assert g.authorize("R1", "pay", amount=1).allow is True

        # Part 2: double-save failure -> applied=True, persisted=False, 'STOP NOT SAVED' (not APPLIED)
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)
        orig_append = fs.append_stop_journal
        monkeypatch.setattr(fs, "append_stop_journal", lambda *a, **kw: False)
        stop_nosave = rec(
            4, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-nosave-r1"
        )
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            out_ns = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_nosave))
        monkeypatch.setattr(fs, "append_stop_journal", orig_append)

        assert out_ns.applied is True and out_ns.persisted is False
        assert "STOP NOT SAVED" in out_ns.reason and "STOP NOT APPLIED" not in out_ns.reason
        err_msgs2 = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("STOP NOT SAVED" in m and "R1" in m for m in err_msgs2)
        assert g.authorize("R1", "pay", amount=1).allow is False

        # Part 3: real refusal (spent stop) returns applied=False
        out_spent = g.submit(stop_pend)
        assert out_spent.applied is False and out_spent.already_spent is True
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Lows: copy-before-iterate in reconcile & compaction + contended 2-key resend
# ---------------------------------------------------------------------------


def test_mustfail_r1ag_5_lows_copy_before_iterate_compaction_and_contended_two_key_resend(
    tmp_path, monkeypatch
):
    """Verifies:
    1. AG3: inserting a stop while reconcile builds `local_hashes` never raises RuntimeError.
    2. AG4: inserting a new route into `self._routes` while journal compaction snapshots
       `verified_spent_by_route` never raises RuntimeError or latches `_journal_probe_error`.
    3. AG5 (updated for r1al D1/S1): a two-key revoke admitted as a plain stop while `_op_lock`
       is busy stays a plain stop (`clears nothing`, ever); exact re-send answers `"already in
       force"` + `"clears nothing"`, and a fresh higher two-key record naming BOTH the original
       stop and this revoke's hash clears both stops cleanly."""
    # --- Part 1: AG3 (forced interleave on state.fence iteration in reconcile) ---
    g, _pub, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, "p1"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-l2-s1")
        s2 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="r1ag-l2-s2")
        assert g.submit(s1).applied is True

        logged = {"done": False}
        orig_append_log = _fs.append_reconcile_log

        def mark_logged(entry):
            logged["done"] = True
            return orig_append_log(entry)

        monkeypatch.setattr(_fs, "append_reconcile_log", mark_logged)

        class _MutatingDict(dict):
            """Before `append_reconcile_log` (when building `local_hashes`), if iterated WITHOUT
            `_stop_lock`, injects `s2` to simulate a concurrent stop (reproduces AG3)."""

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.injected = False

            def __iter__(self):
                it = super().__iter__()
                first = True
                for k in it:
                    if first and not self.injected and not logged["done"] and not g._stop_lock.locked():
                        self.injected = True
                        self[G.record_hash(s2)] = G._Admitted(s2, G.record_hash(s2), True)
                    first = False
                    yield k

        g._routes["R1"].fence = _MutatingDict(g._routes["R1"].fence)
        out_rec = g.reconcile("R1")
        # Must NOT raise RuntimeError: dictionary changed size during iteration
        assert isinstance(out_rec, G.Outcome)
        assert g._routes["R1"].fence.injected is False, (
            "local_hashes iteration must run under _stop_lock (copy-before-iterate)"
        )
        assert g.authorize("R1", "pay", amount=1).allow is False
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part 2: AG4 (journal compaction snapshots self._routes safely) ---
    g2, _pub2, _head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "p2"))
    try:
        s_j = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ag-comp-j")
        assert fs2.append_stop_journal(s_j, base_known=True) is True

        class _MutatingRoutes(dict):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.injected = False

            def items(self):
                # If caller iterates items() directly (without list()), mutating during iteration
                # raises RuntimeError. Simulate a concurrent _op_lock route insert.
                if not self.injected and g2._stop_lock.locked():
                    self.injected = True
                    orig_items = list(super().items())

                    def _gen():
                        for idx, pair in enumerate(orig_items):
                            if idx == 0:
                                self["R_NEW_CONCURRENT"] = G._RouteState()
                            yield pair

                    return _gen()
                return super().items()

        g2._routes = _MutatingRoutes(g2._routes)
        s_k = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="r1ag-comp-k")
        out_k = g2.submit(s_k)
        assert out_k.applied is True and out_k.persisted is True
        assert g2.journal_probe_error is None, (
            f"journal compaction must snapshot _routes safely without latching error: {g2.journal_probe_error}"
        )
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)

    # --- Part 3: AG5 (contended two-key revoke re-send clears named stop) ---
    g3, pub3, head3, _vp3, _fp3, _vs3, _fs3, _vdir3, _fdir3 = _setup_open_r1_r2(_subdir(tmp_path, "p3"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        s_old = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ag-2k-old")
        h_old = G.record_hash(s_old)
        assert g3.submit(s_old).applied is True

        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ag-2k-resend",
            cleared=(h_old,),
        )
        with _paused_in_holder(monkeypatch, head3, "read", lambda: g3.reconcile("R1")) as (fut3, _resume3):
            out_first = g3.submit(rev_v2)
            assert out_first.applied is True
            assert "clears nothing" in out_first.reason
            assert 2 not in g3._routes["R2"].pending_clear
            assert g3.authorize("R2", "pay", amount=1).allow is False
            assert not fut3.done()
        assert fut3.result().applied is True

        # Now _op_lock is free (r1al D1/S1): re-sending rev_v2 stays a plain stop (clears nothing);
        # to clear, issue a fresh higher two-key record v3 naming BOTH h_old and h_rev_v2.
        h_rev_v2 = G.record_hash(rev_v2)
        pub3.publish(rev_v2)
        out_second = g3.submit(rev_v2)
        assert out_second.applied is True and out_second.persisted is True, f"re-send failed: {out_second}"
        assert "already in force" in out_second.reason.lower()
        assert "clears nothing" in out_second.reason.lower()
        assert 2 not in g3._routes["R2"].pending_clear
        assert g3.authorize("R2", "pay", amount=1).allow is False

        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ag-2k-v3-clear",
            cleared=(h_old, h_rev_v2),
        )
        pub3.publish(rev_v3)
        out_v3 = g3.submit(rev_v3)
        assert out_v3.applied is True and out_v3.persisted is True
        assert 3 in g3._routes["R2"].pending_clear
        assert g3.complete_clear("R2", 3) is True, (
            f"complete_clear must clear both named stops: {g3.last_complete_clear_reason}"
        )
        assert h_old not in g3.one_key_hashes("R2"), "named stop h_old must be cleared after complete_clear"
        assert h_rev_v2 not in g3.one_key_hashes("R2"), "named fallback stop h_rev_v2 must be cleared after complete_clear"
        assert g3.authorize("R2", "pay", amount=1).allow is False
    finally:
        monkeypatch.undo()
        _close_if_supported(g3)
