"""Regression and must-fail tests for core fix round r1ah (HIGH).

Covers:
 1. AH1 / M1 (MUST FAIL on r1ag, PASS on r1ah):
    - `test_mustfail_r1ah_1a_duplicate_stop_lstat_stall_does_not_delay_new_stop`:
      A duplicate stop whose `os.lstat` (via `durability_uncertain`) stalls MUST NOT hold
      `_stop_lock` and MUST NOT delay a new authenticated stop on another route entering
      memory (`authorize('R1', 'pay')` refused within milliseconds, far below the 2 s lock
      timeout).
    - `test_mustfail_r1ah_1b_zero_os_syscalls_under_stop_lock`:
      ZERO `os.*` filesystem/syscall calls, `builtins.open`, or `fcntl.flock` calls may
      ever occur while `_stop_lock` is held across duplicate stop, new stop, narrow,
      two-key revoke (fresh + duplicate), `complete_clear`, `reconcile`, named-clear
      `submit`, and `retire_route`.
 2. AH2 / M2 (MUST FAIL on r1ag, PASS on r1ah):
    - `test_mustfail_r1ah_2_uncontended_two_key_revoke_admits_before_public_or_head_read`:
      An uncontended two-key revoke (`_op_lock` free) whose public-record read OR committed-head
      read stalls MUST STILL have its stop active in memory immediately (`authorize('R1', 'pay')`
      refused and `effective_scope('R1') is None` within milliseconds, six exits open), and
      after release upgrades cleanly to `state.top` + `pending_clear` (or falls back cleanly to
      a plain stop on stale/replay version) with zero visibility gap and preserved replay rules.
 3. AH3 / M3 (MUST FAIL on r1ag, PASS on r1ah):
    - `test_mustfail_r1ah_3_stale_snapshot_after_complete_clear_never_resurrects_and_retire_succeeds`:
      (a) A stale pre-clear snapshot (from a retried stop of the cleared digest stalled after
          snapshotting / at `save_route` entry) landing after `complete_clear` MUST be dropped
          by per-route clear generation check and NEVER resurrect cleared fence/uncommitted or
          `pending_clear` entries on disk; a valid published retirement v3 MUST succeed directly
          without manual save or reconcile.
      (b) If a concurrent NEW unnamed stop on the same route took its snapshot before
          `complete_clear` and finishes after it, the stale snapshot is dropped and re-snapshotted
          fresh so the cleared stop is NOT resurrected while the new unnamed stop IS saved on disk.
      (c) Belt-and-suspenders: if disk already contains stale cleared fence/pending entries from
          a prior state, `retire_route` refreshes the route before `save_retired_proof`'s stop
          check and succeeds cleanly.
 4. AH4 / AH5 / AH6 Lows (MUST FAIL on r1ag, PASS on r1ah):
    - `test_mustfail_r1ah_4_lows_busy_lock_no_latch_auto_flush_and_two_key_not_saved_resend`:
      (a) Busy `_stop_lock` during `_persist_fence_with_prune` does NOT latch store-wide
          `_fence_error` (unrelated routes stay open for `pay`).
      (b) A stop admitted into `_pending_stops` under lock contention is automatically flushed
          to the main disk store on the next stop opportunity without requiring a retry of the
          first stop; lock-busy two-key revoke reason includes retry instructions.
      (c) Fresh two-key revoke whose `pending_clear` fails to save uses `'STOP NOT SAVED'`
          prefix + ERROR log, and exact re-send retries persistence rather than blindly
          returning `persisted=True`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import builtins
import fcntl
import logging
import os
from pathlib import Path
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


@contextmanager
def _paused_in_thread(monkeypatch, obj, attr_name, work, thread_prefix="r1ah-holder", predicate=lambda *_: True):
    """Pause the named background thread the first time `obj.<attr_name>` matches `predicate`."""
    orig = getattr(obj, attr_name)
    entered = threading.Event()
    resume = threading.Event()

    def wrapped(*args, **kwargs):
        if (
            threading.current_thread().name.startswith(thread_prefix)
            and not entered.is_set()
            and predicate(*args)
        ):
            entered.set()
            assert resume.wait(timeout=15.0), f"timed out waiting to resume {attr_name}"
        return orig(*args, **kwargs)

    with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix=thread_prefix) as pool:
        mp.setattr(obj, attr_name, wrapped)
        fut = pool.submit(work)
        try:
            assert entered.wait(timeout=10.0), f"holder never reached {attr_name}"
            yield fut, resume
        finally:
            resume.set()
            fut.result(timeout=15.0)


# ---------------------------------------------------------------------------
# 1. M1: duplicate stop lstat stall + ZERO os.* calls under _stop_lock
# ---------------------------------------------------------------------------


def test_mustfail_r1ah_1a_duplicate_stop_lstat_stall_does_not_delay_new_stop(
    tmp_path, monkeypatch
):
    """Stalling `os.lstat` on a duplicate R2 stop must NOT hold `_stop_lock` and must NOT
    delay a new R1 stop entering memory (pay refused in ms, well under the 2.0 s timeout)."""
    g, _pub, _head, _vp, _fp, _vs, fs, _vdir, fdir = _setup_open_r1_r2(_subdir(tmp_path, "m1a"))
    try:
        stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ah-m1-r2")
        out_r2_1 = g.submit(stop_r2)
        assert out_r2_1.applied is True and out_r2_1.persisted is True

        stop_r1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ah-m1-r1")
        h_r1 = G.record_hash(stop_r1)
        marker_path = str(G._uncertain_marker_path(fs.path))

        # Keep default 2.0 s _STOP_LOCK_TIMEOUT_SECONDS so any _stop_lock hold stalls > 1.5 s.
        with _paused_in_thread(
            monkeypatch,
            os,
            "lstat",
            lambda: g.submit(stop_r2),
            thread_prefix="r1ah-dup-lstat",
            predicate=lambda p, *_: str(p) == marker_path,
        ) as (dup_fut, _resume):
            assert g._stop_lock.locked() is False, (
                "duplicate stop MUST NOT hold _stop_lock while calling os.lstat"
            )
            t0 = time.monotonic()
            with ThreadPoolExecutor(1, thread_name_prefix="r1ah-new-stop") as pool_new:
                new_fut = pool_new.submit(lambda: g.submit(stop_r1))
                # Poll lock-free authorize: pay MUST be refused within milliseconds (< 0.3 s).
                deadline = t0 + 0.30
                refused_at = None
                while time.monotonic() < deadline:
                    if g.authorize("R1", "pay", amount=1).allow is False:
                        refused_at = time.monotonic() - t0
                        break
                    time.sleep(0.002)
                assert refused_at is not None, (
                    "R1 pay stayed open > 300 ms while duplicate R2 stop stalled in os.lstat"
                )
                assert h_r1 in g.one_key_hashes("R1")
                _assert_six_exits_open(g, "R1")
                _assert_six_exits_open(g, "R2")
                new_out = new_fut.result(timeout=5.0)
            assert not dup_fut.done(), "duplicate lstat holder should still be paused"

        dup_out = dup_fut.result()
        assert dup_out.applied is True
        assert new_out.applied is True and new_out.persisted is True, f"expected clean save: {new_out}"
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert h_r1 in fs.load_all()["R1"][0]
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


def test_mustfail_r1ah_1b_zero_os_syscalls_under_stop_lock(tmp_path, monkeypatch):
    """NO `os.*` / `builtins.open` / `fcntl.flock` call may happen while `_stop_lock` is held
    across duplicate stop, new stop, narrow, two-key revoke, complete_clear, reconcile,
    named-clear submit, and retire_route."""
    g2, pub2, head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "m1b"))
    violations: list[str] = []
    watched_os = (
        "lstat",
        "stat",
        "fstat",
        "open",
        "replace",
        "rename",
        "fsync",
        "unlink",
        "remove",
        "mkdir",
        "makedirs",
        "listdir",
        "scandir",
        "access",
        "ftruncate",
        "readlink",
    )
    try:
        with monkeypatch.context() as mp:
            for fn_name in watched_os:
                orig_fn = getattr(os, fn_name, None)
                if not callable(orig_fn):
                    continue

                def _make_os_guard(name, orig):
                    def _guarded(*args, **kwargs):
                        if g2._stop_lock.locked():
                            violations.append(f"os.{name}")
                        return orig(*args, **kwargs)

                    return _guarded

                mp.setattr(os, fn_name, _make_os_guard(fn_name, orig_fn))

            orig_open = builtins.open

            def _guarded_open(*args, **kwargs):
                if g2._stop_lock.locked():
                    violations.append("builtins.open")
                return orig_open(*args, **kwargs)

            mp.setattr(builtins, "open", _guarded_open)

            orig_flock = fcntl.flock

            def _guarded_flock(*args, **kwargs):
                if g2._stop_lock.locked():
                    violations.append("fcntl.flock")
                return orig_flock(*args, **kwargs)

            mp.setattr(fcntl, "flock", _guarded_flock)

            # Exercise EVERY major verifier operation on single thread:
            # 1) New one-key stop + 2) Duplicate one-key stop
            s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ah-os-s1")
            h1 = G.record_hash(s1)
            assert g2.submit(s1).applied is True
            assert g2.submit(s1).applied is True  # duplicate!
            # 3) Narrow on unknown base + known base
            fake_base = rec(1, "open", scope(routes=("R2",), acts=("pay",), limit=50), route="R2", rid="r1ah-fake-b")
            n_unk = rec(
                2,
                "narrow",
                scope(routes=("R2",), acts=("pay",), limit=5),
                keys=(KEY_A,),
                route="R2",
                rid="r1ah-os-nunk",
                base=fake_base,
            )
            assert g2.submit(n_unk).applied is True
            h_nunk = G.record_hash(n_unk)
            # 4) Fresh two-key revoke + duplicate two-key revoke
            rev_r1 = rec(
                2,
                "revoke",
                scope(routes=("R1",), acts=()),
                keys=(KEY_A, KEY_B),
                route="R1",
                rid="r1ah-os-2k-r1",
                cleared=(h1,),
            )
            pub2.publish(rev_r1)
            assert g2.submit(rev_r1).applied is True
            assert g2.submit(rev_r1).applied is True  # duplicate 2-key!
            # 5) complete_clear
            assert g2.complete_clear("R1", 2) is True
            # 6) Named-clear open/widen on R2
            op_r2 = rec(
                2,
                "open",
                scope(routes=("R2",), acts=("pay",), limit=10),
                keys=(KEY_A, KEY_B),
                route="R2",
                rid="r1ah-os-open-r2",
                cleared=(h_nunk,),
            )
            pub2.publish(op_r2)
            assert g2.submit(op_r2).applied is True
            head2.rv["R2"] = 2
            # 7) reconcile
            assert g2.reconcile("R2").applied is True
            # 8) retire_route on R1 (had cleared stop) and R2 (clean open)
            ret_r1 = rec(
                3, "retire", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1ah-os-ret1"
            )
            pub2.publish(ret_r1)
            head2.rv["R1"] = 2
            assert g2.retire_route(ret_r1).applied is True
            ret_r2 = rec(
                3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ah-os-ret2"
            )
            pub2.publish(ret_r2)
            assert g2.retire_route(ret_r2).applied is True

        assert violations == [], f"syscalls occurred while _stop_lock was held: {violations}"
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 2. M2: uncontended two-key revoke enters memory BEFORE public/head read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stall_target", ["public", "head"])
def test_mustfail_r1ah_2_uncontended_two_key_revoke_admits_before_public_or_head_read(
    tmp_path, monkeypatch, stall_target
):
    """Uncontended two-key revoke (`_op_lock` free) whose public-record read OR head read stalls
    MUST still put its stop in memory immediately (pay refused + effective_scope None within ms),
    and on release upgrade cleanly to state.top + pending_clear (or plain stop if stale/replay)."""
    # --- Part A: fresh uncontended two-key revoke ---
    g, pub, head, _vp, _fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, f"fresh-{stall_target}"))
    try:
        s_old = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ah-m2-old")
        # Keep R1 open first by NOT submitting s_old; test an open route directly!
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.effective_scope("R1") is not None

        h_named = G.record_hash(s_old)
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ah-m2-2k-v2",
            cleared=(h_named,),
        )
        h_rev = G.record_hash(rev_v2)

        if stall_target == "public":
            target_obj, target_attr = pub, "highest_version"
        else:
            target_obj, target_attr = head, "read"

        with _paused_in_thread(
            monkeypatch,
            target_obj,
            target_attr,
            lambda: g.submit(rev_v2),
            thread_prefix="r1ah-2k-stall",
        ) as (rev_fut, _resume):
            t0 = time.monotonic()
            # Must be in memory AT ONCE — no waiting for stalled public/head adapter!
            assert g.authorize("R1", "pay", amount=1).allow is False, (
                f"uncontended two-key revoke left pay open while {stall_target} read stalled"
            )
            assert g.effective_scope("R1") is None, (
                f"uncontended two-key revoke left effective_scope live while {stall_target} read stalled"
            )
            assert h_rev in g.one_key_hashes("R1")
            assert (time.monotonic() - t0) < 0.25
            _assert_six_exits_open(g, "R1")
            _assert_six_exits_open(g, "R2")
            # Close-out P1-01: while the R1 stop is pending persistence, value acts on sibling
            # routes are refused store-wide without latching `_fence_error`.
            dec_r2_while_pending = g.authorize("R2", "pay", amount=1)
            assert dec_r2_while_pending.allow is False, dec_r2_while_pending
            assert g._fence_error is None
            assert not rev_fut.done()

        out_rev = rev_fut.result()
        assert out_rev.applied is True and out_rev.persisted is True, f"unexpected outcome: {out_rev}"
        assert g.authorize("R2", "pay", amount=1).allow is True
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert g.effective_scope("R1") is None
        assert g._routes["R1"].top == rev_v2
        assert 2 in g._routes["R1"].pending_clear
        # Upgraded fresh two-key revoke must NOT linger in pending_stops or one-key fence
        assert not g._pending_for_route("R1")
        assert h_rev not in g._routes["R1"].fence
        assert h_rev not in fs.load_all().get("R1", ({},))[0]
        assert 2 in fs.load_all()["R1"][2]
        _assert_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part B: stale/replay uncontended two-key revoke (fresh=False) ---
    # Same-version / public-floor replay rule preserved: stop STILL enters memory immediately,
    # and on release falls back to plain one-key stop (clears nothing, no pending_clear).
    g2, pub2, head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(
        _subdir(tmp_path, f"stale-{stall_target}")
    )
    try:
        # Publish a higher v3 on public so v2 is NOT fresh (pub_ver > 2 -> fresh=False)
        open_v3 = rec(
            3,
            "open",
            scope(routes=("R1",), acts=("pay",), limit=10),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ah-m2-pub-v3",
        )
        pub2.publish(open_v3)
        rev_stale = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ah-m2-stale-v2",
            cleared=("0x" + "11" * 32,),
        )
        h_stale = G.record_hash(rev_stale)

        if stall_target == "public":
            target_obj2, target_attr2 = pub2, "highest_version"
        else:
            target_obj2, target_attr2 = head2, "read"

        with _paused_in_thread(
            monkeypatch,
            target_obj2,
            target_attr2,
            lambda: g2.submit(rev_stale),
            thread_prefix="r1ah-2k-stale",
        ) as (stale_fut, _resume2):
            assert g2.authorize("R1", "pay", amount=1).allow is False
            assert g2.effective_scope("R1") is None
            assert h_stale in g2.one_key_hashes("R1")
            _assert_six_exits_open(g2, "R1")
            assert not stale_fut.done()

        out_stale = stale_fut.result()
        assert out_stale.applied is True and out_stale.persisted is True, f"unexpected: {out_stale}"
        assert "clears nothing" in out_stale.reason
        assert 2 not in g2._routes["R1"].pending_clear
        assert h_stale in g2._routes["R1"].fence
        assert h_stale in fs2.load_all()["R1"][0]
        assert g2.authorize("R1", "pay", amount=1).allow is False
        assert not g2._pending_for_route("R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 3. M3: stale snapshot after complete_clear never resurrects + retire succeeds
# ---------------------------------------------------------------------------


def test_mustfail_r1ah_3_stale_snapshot_after_complete_clear_never_resurrects_and_retire_succeeds(
    tmp_path, monkeypatch
):
    """Part A: exact retry-of-cleared-digest schedule (M3): stall retry of s_old at
    `fs.save_route`, run `complete_clear('R2', 2)`, release retry -> disk MUST NOT resurrect
    s_old in fence/uncommitted or pending_clear[2], and valid published retirement v3 MUST
    succeed directly without manual save or reconcile.
    Part B: concurrent NEW unnamed stop on R2 takes snapshot before `complete_clear('R2', 2)`
    and finishes after -> cleared s_old is NOT resurrected while new stop IS persisted on disk.
    Part C: pre-existing stale disk entry (cleared stop still in disk fence + pending_clear)
    is healed automatically by `retire_route`'s fresh route save before `save_retired_proof`."""
    # --- Part A: retry of the cleared digest stalled at save_route ---
    g, pub, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, "m3a"))
    try:
        # Submit s_old while head commit fails so s_old stays uncommitted on R2
        orig_commit = head.commit_one_key
        monkeypatch.setattr(head, "commit_one_key", lambda _r: (_ for _ in ()).throw(RuntimeError("head down")))
        s_old = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ah-m3-old")
        h_old = G.record_hash(s_old)
        out_old = g.submit(s_old)
        assert out_old.applied is True and out_old.persisted is True and out_old.head_committed is False

        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ah-m3-2k-v2",
            cleared=(h_old,),
        )
        pub.publish(rev_v2)
        out_2k = g.submit(rev_v2)
        assert out_2k.applied is True and out_2k.persisted is True
        assert 2 in g._routes["R2"].pending_clear

        # Stall retry of s_old inside fs.save_route (after snapshot under _stop_lock)
        with _paused_in_thread(
            monkeypatch,
            fs,
            "save_route",
            lambda: g.submit(s_old),
            thread_prefix="r1ah-stale-retry",
            predicate=lambda route_id, *_: route_id == "R2",
        ) as (retry_fut, _resume):
            assert g.complete_clear("R2", 2) is True, f"complete_clear failed: {g.last_complete_clear_reason}"
            disk_mid = fs.load_all()["R2"]
            assert h_old not in disk_mid[0], "disk fence must be clear after complete_clear"
            assert h_old in disk_mid[1], "disk spent must record h_old"
            assert 2 not in disk_mid[2], "disk pending_clear must be empty after complete_clear"
            assert h_old not in disk_mid[4], "disk uncommitted must be empty after complete_clear"
            # Restore head commit before releasing the stalled retry
            monkeypatch.setattr(head, "commit_one_key", orig_commit)
            assert not retry_fut.done()

        retry_out = retry_fut.result()
        assert retry_out.applied is True
        disk_after = fs.load_all()["R2"]
        assert h_old not in disk_after[0], f"stale snapshot resurrected h_old in disk fence: {disk_after[0]}"
        assert h_old in disk_after[1], "h_old must remain in disk spent"
        assert 2 not in disk_after[2], f"stale snapshot resurrected pending_clear[2] on disk: {disk_after[2]}"
        assert h_old not in disk_after[4], f"stale snapshot resurrected uncommitted stop on disk: {disk_after[4]}"

        # Valid published retirement v3 MUST succeed directly (NO manual save, NO reconcile)!
        head.rv["R2"] = 2
        ret_v3 = rec(
            3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ah-m3-ret-v3"
        )
        pub.publish(ret_v3)
        ret_out = g.retire_route(ret_v3)
        assert ret_out.applied is True and ret_out.persisted is True, f"valid retirement blocked: {ret_out}"
        assert vs.retired_floor("R2") == 3
        assert g.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part B: concurrent NEW unnamed stop on R2 stalled across complete_clear ---
    g2, pub2, head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "m3b"))
    try:
        s_old2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ah-m3b-old")
        h_old2 = G.record_hash(s_old2)
        assert g2.submit(s_old2).applied is True
        rev_v2b = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ah-m3b-2k",
            cleared=(h_old2,),
        )
        pub2.publish(rev_v2b)
        assert g2.submit(rev_v2b).applied is True

        s_new2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1ah-m3b-new")
        h_new2 = G.record_hash(s_new2)

        with _paused_in_thread(
            monkeypatch,
            fs2,
            "save_route",
            lambda: g2.submit(s_new2),
            thread_prefix="r1ah-new-stale",
            predicate=lambda route_id, *_: route_id == "R2",
        ) as (new_fut, _resume2):
            assert g2.complete_clear("R2", 2) is True
            assert not new_fut.done()

        new_out2 = new_fut.result()
        assert new_out2.applied is True and new_out2.persisted is True, f"new stop failed: {new_out2}"
        disk_b = fs2.load_all()["R2"]
        assert h_old2 not in disk_b[0], "cleared h_old2 must NOT be resurrected on disk"
        assert h_old2 in disk_b[1], "h_old2 must remain in spent"
        assert 2 not in disk_b[2], "completed pending_clear[2] must NOT be resurrected on disk"
        assert h_new2 in disk_b[0], "new unnamed stop h_new2 MUST be durably saved on disk"
        assert g2.authorize("R2", "pay", amount=1).allow is False
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)

    # --- Part C: pre-existing stale disk entry healed by retire_route fresh save ---
    g3, pub3, head3, vp3, fp3, vs3, fs3, _vdir3, _fdir3 = _setup_open_r1_r2(_subdir(tmp_path, "m3c"))
    try:
        s_old3 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ah-m3c-old")
        h_old3 = G.record_hash(s_old3)
        assert g3.submit(s_old3).applied is True
        rev_v2c = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ah-m3c-2k",
            cleared=(h_old3,),
        )
        pub3.publish(rev_v2c)
        assert g3.submit(rev_v2c).applied is True
        assert g3.complete_clear("R2", 2) is True

        # Inject a pre-existing stale envelope directly on disk (simulating a pre-r1ah crash)
        fs3.save_route(
            "R2",
            {h_old3: G._Admitted(s_old3, h_old3, True)},
            {h_old3},
            {2: (rev_v2c, (h_old3,))},
            {h_old3: rev_v2c},
            {h_old3},
            verified_spent=set(),
        )
        assert h_old3 in fs3.load_all()["R2"][0] and 2 in fs3.load_all()["R2"][2]

        head3.rv["R2"] = 2
        ret_v3c = rec(
            3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ah-m3c-ret3"
        )
        pub3.publish(ret_v3c)
        ret_out3 = g3.retire_route(ret_v3c)
        assert ret_out3.applied is True and ret_out3.persisted is True, (
            f"retire_route must save route fresh before stop check and succeed: {ret_out3}"
        )
        assert vs3.retired_floor("R2") == 3
        disk_c = fs3.load_all()["R2"]
        assert h_old3 not in disk_c[0] and 2 not in disk_c[2]
    finally:
        monkeypatch.undo()
        _close_if_supported(g3)


# ---------------------------------------------------------------------------
# 4. Lows: no store-wide latch on busy stop lock, auto-flush pending stops,
#    and two-key STOP NOT SAVED + retry verification
# ---------------------------------------------------------------------------


def test_mustfail_r1ah_4_lows_busy_lock_no_latch_auto_flush_and_two_key_not_saved_resend(
    tmp_path, monkeypatch, caplog
):
    """Covers transient busy-lock no-latch (L2), automatic pending-stop flush + busy two-key
    retry wording (L3), and two-key pending_clear STOP NOT SAVED + re-send verification."""
    # --- Part A: busy _stop_lock in _persist_fence_with_prune must NOT latch store-wide _fence_error ---
    g1, _pub1, _head1, _vp1, _fp1, _vs1, _fs1, _vdir1, _fdir1 = _setup_open_r1_r2(_subdir(tmp_path, "low-a"))
    try:
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.10, raising=False)
        assert g1.authorize("R1", "pay", amount=1).allow is True
        g1._stop_lock.acquire()
        try:
            persisted, pruned = g1._persist_fence_with_prune("R2", g1._routes["R2"])
        finally:
            g1._stop_lock.release()
        assert persisted is False and pruned == set()
        assert g1._fence_error is None, (
            f"transient busy _stop_lock must NOT latch store-wide _fence_error: {g1._fence_error!r}"
        )
        assert g1.authorize("R1", "pay", amount=1).allow is True, (
            "unrelated route R1 must stay open after transient _stop_lock contention on R2"
        )
    finally:
        monkeypatch.undo()
        _close_if_supported(g1)

    # --- Part B: pending stop auto-flushes on next stop opportunity + two-key busy reason ---
    g2, _pub2, _head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "low-b"))
    try:
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.10, raising=False)
        s_r1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ah-af-r1")
        h_r1 = G.record_hash(s_r1)
        g2._stop_lock.acquire()
        try:
            out_pend = g2.submit(s_r1)
            assert out_pend.applied is True and out_pend.persisted is False
            assert "STOP NOT SAVED" in out_pend.reason
            assert g2.authorize("R1", "pay", amount=1).allow is False
        finally:
            g2._stop_lock.release()

        # Without re-sending s_r1, submit an unrelated stop on R2 -> s_r1 MUST be flushed to main disk!
        s_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1ah-af-r2")
        out_r2 = g2.submit(s_r2)
        assert out_r2.applied is True and out_r2.persisted is True
        assert h_r1 in fs2.load_all().get("R1", ({},))[0], (
            "pending stop on R1 must be automatically flushed to main disk on next stop opportunity"
        )
        assert not g2._pending_stops and not g2._unsaved_stop_routes

        # Lock-busy two-key revoke reason must include retry instructions
        rev_busy = rec(
            3,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1ah-2k-busy",
            cleared=(G.record_hash(s_r2),),
        )
        g2._stop_lock.acquire()
        try:
            out_2k_busy = g2.submit(rev_busy)
        finally:
            g2._stop_lock.release()
        assert out_2k_busy.applied is True and out_2k_busy.persisted is False
        assert "STOP NOT SAVED" in out_2k_busy.reason
        assert "re-send until persisted=True" in out_2k_busy.reason, (
            f"lock-busy two-key revoke reason must include retry instructions: {out_2k_busy.reason!r}"
        )
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)

    # --- Part C: fresh two-key pending_clear save failure -> STOP NOT SAVED + retry verifies ---
    g3, pub3, _head3, _vp3, _fp3, _vs3, fs3, _vdir3, _fdir3 = _setup_open_r1_r2(_subdir(tmp_path, "low-c"))
    try:
        s_old3 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1ah-l3-old")
        h_old3 = G.record_hash(s_old3)
        assert g3.submit(s_old3).applied is True

        rev_v2c = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1ah-l3-2k",
            cleared=(h_old3,),
        )
        pub3.publish(rev_v2c)

        orig_save = fs3.save_route

        def fail_save(*_args, **_kwargs):
            raise OSError(5, "simulated fence write fault")

        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            monkeypatch.setattr(fs3, "save_route", fail_save)
            out_fail1 = g3.submit(rev_v2c)
            assert out_fail1.applied is True and out_fail1.persisted is False
            assert "STOP NOT SAVED" in out_fail1.reason, (
                f"fresh two-key pending_clear save failure must carry STOP NOT SAVED: {out_fail1.reason!r}"
            )
            assert "re-send until persisted=True" in out_fail1.reason
            assert any("STOP NOT SAVED" in r.getMessage() for r in caplog.records)

            # Exact re-send while save STILL fails must NOT report persisted=True!
            out_fail2 = g3.submit(rev_v2c)
            assert out_fail2.applied is True and out_fail2.persisted is False, (
                f"exact re-send while pending_clear unsaved must stay persisted=False: {out_fail2}"
            )
            assert "STOP NOT SAVED" in out_fail2.reason

            # Restore save_route: exact re-send MUST now persist pending_clear to disk and return persisted=True!
            monkeypatch.setattr(fs3, "save_route", orig_save)
            out_ok = g3.submit(rev_v2c)
            assert out_ok.applied is True and out_ok.persisted is True, f"retry must persist: {out_ok}"
            assert 2 in fs3.load_all()["R1"][2], "pending_clear[2] must now be persisted on disk"
    finally:
        monkeypatch.undo()
        _close_if_supported(g3)
