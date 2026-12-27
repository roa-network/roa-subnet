"""Regression and must-fail tests for core fix round r1af (HIGH).

Covers separate short `_stop_lock` admission for one-key stops under verifier contention (AF1),
`mark_restored()` serialization against concurrent `reconcile()` (AF2), `complete_clear()` timeout
reason surface and full `_op_lock` wrapper coverage (AF4 / AF7):
 1. AF1 (one-key stops must apply immediately and survive concurrent verifier operations —
    MUST FAIL on r1ae, PASS on r1af):
    - `test_mustfail_r1af_1a_one_key_revoke_and_narrow_during_reconcile_head_read`:
      One-key `revoke` and `narrow` on R1 submitted while `reconcile('R2')` holds `_op_lock`
      across a paused head read must apply in memory at once (`authorize('R1', 'pay')` refused
      immediately), persist to the real file-backed fence store, and survive `reconcile('R2')`
      finishing; same-route `reconcile('R1')` paused in Phase 3 `post_head` read must not erase
      or overwrite a concurrently admitted stop on R1.
    - `test_mustfail_r1af_1b_one_key_stop_during_retire_route_and_survives_finish`:
      One-key `revoke` on R1 submitted while `retire_route('R2')` holds `_op_lock` inside its
      real floor write applies at once, persists, and survives `retire_route` finishing; same-route
      stop on R2 admitted while `retire_route('R2')` is in its head read causes `retire_route`
      to re-read stops under `_stop_lock` and refuse (`active_stop_present`), preserving the stop.
    - `test_mustfail_r1af_1c_one_key_stop_during_complete_clear_and_survives_finish`:
      One-key `revoke` on R1 (other route) and a new unnamed one-key `revoke` on R2 (same route)
      submitted while `complete_clear('R2', 2)` holds `_op_lock` in public readback apply at once,
      persist, and survive `complete_clear` finishing.
    - `test_mustfail_r1af_1d_stop_not_applied_reason_and_error_log`:
      Under r1ag, a busy `_stop_lock` never refuses an authenticated stop (it is admitted into
      the lock-free pending set with `applied=True, persisted=False`, `'STOP NOT SAVED'` + ERROR
      log, refuses `pay` at once, and persists after release); when both main fence store and
      side stop journal saves fail, `submit()` likewise returns `applied=True, persisted=False`
      with `'STOP NOT SAVED'` + ERROR log (reserving `'STOP NOT APPLIED'` for real refusals);
      contended two-key `revoke` while `_op_lock` is held still applies at once as a stop.
 2. AF2 (`mark_restored` racing `reconcile` — MUST FAIL on r1ae, PASS on r1af):
    - `test_mustfail_r1af_2a_mark_restored_single_route_racing_reconcile_keeps_freeze`:
      Single-route `mark_restored('R1')` racing `reconcile('R1')` on a file-backed verifier never
      loses the newer restoration freeze and never re-allows `pay` until a fresh reconcile runs;
      under M2, `mark_restored('R1')` is lock-free (never touches `_op_lock`, never raises for
      contention), freezes R1 immediately while `reconcile('R1')` is stalled, and causes the
      in-flight reconcile to refuse at commit.
    - `test_mustfail_r1af_2b_mark_restored_all_routes_racing_reconcile_none_keeps_freeze`:
      All-route `mark_restored()` racing `reconcile(None)` on a file-backed verifier preserves
      the restoration freeze across both R1 and R2 and keeps `pay` refused until a fresh reconcile.
 3. AF4 & AF7 (`complete_clear` timeout reason + full `_op_lock` wrapper contention & recovery):
    - `test_mustfail_r1af_3_complete_clear_timeout_reason_and_all_op_lock_wrappers`:
      Pins `last_complete_clear_reason` + WARNING log on `_op_lock` timeout (without error latches),
      timeout refusals for `observe_route`, `recover_version_store`, and `complete_clear`, lock-free
      `mark_restored` (M2: never refused for `_op_lock` contention), lock-free six exit acts, and no
      self-deadlock when `recover_version_store` invokes `mark_restored()`.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
import time

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, rec, scope
from tests.test_core_r1s_fixes import _hold_lock_during, _setup_open_r1_r2


def _assert_literal_six_exits_open(g: G.GateVerifier, route_id: str) -> None:
    for act in ("leave", "export", "destroy", "unlink", "cap_to_zero", "delete_account"):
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


# ---------------------------------------------------------------------------
# 1a. One-key revoke & narrow during reconcile head read + survival
# ---------------------------------------------------------------------------


def test_mustfail_r1af_1a_one_key_revoke_and_narrow_during_reconcile_head_read(
    tmp_path, monkeypatch
):
    """File-backed verifier:
    Part 1: one-key revoke on R1 while reconcile('R2') holds _op_lock across a paused head read
            applies immediately (pay refused), persists to FenceStore, and survives reconcile finish.
    Part 2: one-key narrow on R1 under the same contention applies immediately (widened pay refused),
            persists to FenceStore, and survives reconcile finish.
    Part 3: one-key revoke on R1 while same-route reconcile('R1') is paused in its Phase 3 post_head
            read applies immediately and is NOT erased or overwritten when reconcile('R1') finishes."""
    # --- Part 1: revoke on R1 while reconcile('R2') holds _op_lock across head read ---
    g, _public, head, _vp, _fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, "p1"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        orig_head_read = head.read
        in_head = threading.Event()
        release_head = threading.Event()
        rec_out: list[G.Outcome] = []

        def slow_head_read():
            if not in_head.is_set():
                in_head.set()
                release_head.wait(timeout=5.0)
            return orig_head_read()

        monkeypatch.setattr(head, "read", slow_head_read)
        t = threading.Thread(target=lambda: rec_out.append(g.reconcile("R2")), daemon=True)
        t.start()
        assert in_head.wait(timeout=5.0), "reconcile('R2') did not reach head.read()"

        try:
            stop_rev = rec(
                2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-rev-r1"
            )
            h_rev = G.record_hash(stop_rev)
            t0 = time.monotonic()
            out_stop = g.submit(stop_rev)
            elapsed = time.monotonic() - t0

            assert out_stop.applied is True, f"one-key revoke MUST apply during reconcile('R2'): {out_stop}"
            assert out_stop.persisted is True, f"one-key revoke MUST persist to main FenceStore: {out_stop}"
            assert elapsed < 0.20, f"one-key revoke stalled behind _op_lock ({elapsed:.3f}s)"
            assert h_rev in g.one_key_hashes("R1")
            assert h_rev in fs.load_all().get("R1", ({},))[0], "revoke missing from file-backed FenceStore"
            assert g.authorize("R1", "pay", amount=1).allow is False, (
                "R1 pay MUST be refused immediately while reconcile('R2') is still paused"
            )
            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")
        finally:
            release_head.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(head, "read", orig_head_read)

        assert len(rec_out) == 1 and rec_out[0].applied is True, f"reconcile('R2') failed: {rec_out}"
        assert h_rev in g.one_key_hashes("R1"), "R1 revoke lost in memory after reconcile('R2') finished"
        assert h_rev in fs.load_all().get("R1", ({},))[0], (
            "R1 revoke lost on disk after reconcile('R2') finished"
        )
        assert g.authorize("R1", "pay", amount=1).allow is False, (
            "R1 pay re-opened after reconcile('R2') finished"
        )
        _assert_literal_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part 2: narrow on R1 while reconcile('R2') holds _op_lock across head read ---
    g2, _public2, head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "p2"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        r1_v1_rec = g2._routes["R1"].two_key
        assert r1_v1_rec is not None
        narrow_r1 = rec(
            2,
            "narrow",
            scope(routes=("R1",), limit=20),
            keys=(KEY_A,),
            route="R1",
            rid="r1af-nar-r1",
            base=r1_v1_rec,
        )
        h_nar = G.record_hash(narrow_r1)
        orig_head_read2 = head2.read
        in_head2 = threading.Event()
        release_head2 = threading.Event()
        rec_out2: list[G.Outcome] = []

        def slow_head_read2():
            if not in_head2.is_set():
                in_head2.set()
                release_head2.wait(timeout=5.0)
            return orig_head_read2()

        monkeypatch.setattr(head2, "read", slow_head_read2)
        t2 = threading.Thread(target=lambda: rec_out2.append(g2.reconcile("R2")), daemon=True)
        t2.start()
        assert in_head2.wait(timeout=5.0)

        try:
            t0 = time.monotonic()
            out_nar = g2.submit(narrow_r1)
            elapsed = time.monotonic() - t0
            assert out_nar.applied is True, f"one-key narrow MUST apply during reconcile('R2'): {out_nar}"
            assert out_nar.persisted is True, f"one-key narrow MUST persist to FenceStore: {out_nar}"
            assert elapsed < 0.20, f"one-key narrow stalled behind _op_lock ({elapsed:.3f}s)"
            assert h_nar in g2.one_key_hashes("R1")
            assert h_nar in fs2.load_all().get("R1", ({},))[0]
            assert g2.authorize("R1", "pay", amount=50).allow is False
            _assert_literal_six_exits_open(g2, "R1")
        finally:
            release_head2.set()
            t2.join(timeout=5.0)
            assert not t2.is_alive()
            monkeypatch.setattr(head2, "read", orig_head_read2)

        assert len(rec_out2) == 1 and rec_out2[0].applied is True
        assert h_nar in g2.one_key_hashes("R1")
        assert h_nar in fs2.load_all().get("R1", ({},))[0]
        assert g2.authorize("R1", "pay", amount=50).allow is False
        _assert_literal_six_exits_open(g2, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)

    # --- Part 3: same-route revoke on R1 while reconcile('R1') is paused in Phase 3 post_head ---
    g3, _public3, head3, _vp3, _fp3, _vs3, fs3, _vdir3, _fdir3 = _setup_open_r1_r2(_subdir(tmp_path, "p3"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        orig_head_read3 = head3.read
        read_count = {"n": 0}
        in_post_head = threading.Event()
        release_post_head = threading.Event()
        rec_out3: list[G.Outcome] = []

        def pause_second_head_read():
            read_count["n"] += 1
            if read_count["n"] == 2:
                in_post_head.set()
                release_post_head.wait(timeout=5.0)
            return orig_head_read3()

        monkeypatch.setattr(head3, "read", pause_second_head_read)
        t3 = threading.Thread(target=lambda: rec_out3.append(g3.reconcile("R1")), daemon=True)
        t3.start()
        assert in_post_head.wait(timeout=5.0), "reconcile('R1') did not reach Phase 3 post_head read"

        try:
            stop_r1 = rec(
                2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-same-r1"
            )
            h_same = G.record_hash(stop_r1)
            out_s3 = g3.submit(stop_r1)
            assert out_s3.applied is True and out_s3.persisted is True, (
                f"same-route stop during reconcile('R1') must apply & persist: {out_s3}"
            )
            assert g3.authorize("R1", "pay", amount=1).allow is False
        finally:
            release_post_head.set()
            t3.join(timeout=5.0)
            assert not t3.is_alive()
            monkeypatch.setattr(head3, "read", orig_head_read3)

        assert len(rec_out3) == 1 and rec_out3[0].applied is False, (
            f"reconcile('R1') must refuse over newly admitted uncommitted stop, got: {rec_out3}"
        )
        assert h_same in g3.one_key_hashes("R1"), "R1 stop erased in memory by reconcile('R1')"
        assert h_same in fs3.load_all().get("R1", ({},))[0], "R1 stop erased on disk by reconcile('R1')"
        assert g3.authorize("R1", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g3, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g3)


# ---------------------------------------------------------------------------
# 1b. One-key stop during retire_route (other route & same route) + survival
# ---------------------------------------------------------------------------


def test_mustfail_r1af_1b_one_key_stop_during_retire_route_and_survives_finish(
    tmp_path, monkeypatch
):
    """File-backed verifier:
    Part 1: one-key revoke on R1 while retire_route('R2') holds _op_lock in retire_head_floor
            applies immediately, persists, and survives retire_route finishing.
    Part 2: one-key revoke on R2 while retire_route('R2') is paused in head.read() applies
            immediately and causes retire_route('R2') to re-read stops under _stop_lock and refuse
            with active_stop_present, leaving the stop intact."""
    # --- Part 1: R1 revoke during R2 retire_head_floor ---
    g, public, _head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, "p1"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        p_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1af-ret-r2")
        public.publish(p_r2)

        orig_ret_floor = vs.retire_head_floor
        in_floor = threading.Event()
        release_floor = threading.Event()
        ret_out: list[G.Outcome] = []

        def pause_floor(route_id, ver):
            in_floor.set()
            release_floor.wait(timeout=5.0)
            return orig_ret_floor(route_id, ver)

        monkeypatch.setattr(vs, "retire_head_floor", pause_floor)
        t = threading.Thread(target=lambda: ret_out.append(g.retire_route(p_r2)), daemon=True)
        t.start()
        assert in_floor.wait(timeout=5.0)

        try:
            stop_r1 = rec(
                2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-stop-during-ret"
            )
            h_r1 = G.record_hash(stop_r1)
            t0 = time.monotonic()
            out_s = g.submit(stop_r1)
            elapsed = time.monotonic() - t0

            assert out_s.applied is True and out_s.persisted is True, (
                f"R1 stop during R2 retire must apply & persist: {out_s}"
            )
            assert elapsed < 0.20, f"R1 stop stalled behind retire _op_lock ({elapsed:.3f}s)"
            assert g.authorize("R1", "pay", amount=1).allow is False
            assert h_r1 in fs.load_all().get("R1", ({},))[0]
            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")
        finally:
            release_floor.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(vs, "retire_head_floor", orig_ret_floor)

        assert len(ret_out) == 1 and ret_out[0].applied is True and ret_out[0].persisted is True
        assert vs.retired_floor("R2") == 2
        assert h_r1 in g.one_key_hashes("R1")
        assert h_r1 in fs.load_all().get("R1", ({},))[0]
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part 2: same-route R2 revoke while retire_route('R2') is paused in head.read() ---
    g2, public2, head2, _vp2, _fp2, vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "p2"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        p_r2_2 = rec(
            2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1af-ret-same-r2"
        )
        public2.publish(p_r2_2)

        orig_head_read2 = head2.read
        in_head2 = threading.Event()
        release_head2 = threading.Event()
        ret_out2: list[G.Outcome] = []

        def pause_head2():
            if not in_head2.is_set():
                in_head2.set()
                release_head2.wait(timeout=5.0)
            return orig_head_read2()

        monkeypatch.setattr(head2, "read", pause_head2)
        t2 = threading.Thread(target=lambda: ret_out2.append(g2.retire_route(p_r2_2)), daemon=True)
        t2.start()
        assert in_head2.wait(timeout=5.0)

        try:
            stop_r2 = rec(
                2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1af-stop-same-r2"
            )
            h_r2 = G.record_hash(stop_r2)
            out_s2 = g2.submit(stop_r2)
            assert out_s2.applied is True and out_s2.persisted is True, (
                f"same-route stop during retire head read must apply & persist: {out_s2}"
            )
            assert g2.authorize("R2", "pay", amount=1).allow is False
        finally:
            release_head2.set()
            t2.join(timeout=5.0)
            assert not t2.is_alive()
            monkeypatch.setattr(head2, "read", orig_head_read2)

        assert len(ret_out2) == 1 and ret_out2[0].applied is False, (
            f"retire_route('R2') must refuse after re-reading concurrent R2 stop: {ret_out2}"
        )
        assert "active_stop_present" in ret_out2[0].reason
        assert vs2.retired_floor("R2") == 0
        assert h_r2 in g2.one_key_hashes("R2")
        assert h_r2 in fs2.load_all().get("R2", ({},))[0]
        assert g2.authorize("R2", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g2, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 1c. One-key stop during complete_clear (other route & same route) + survival
# ---------------------------------------------------------------------------


def _setup_r2_pending_clear(tmp_path: Path):
    """Create file-backed verifier with R1 & R2 open, a one-key stop s_old on R2, and
    a two-key revoke rev_v2 naming s_old in pending_clear[2] (ready for publish + complete_clear)."""
    g, public, head, vp, fp, vs, fs, vdir, fdir = _setup_open_r1_r2(tmp_path)
    s_old = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1af-cc-old")
    h_old = G.record_hash(s_old)
    assert g.submit(s_old).applied is True
    rev_v2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1af-cc-2k-v2",
        cleared=(h_old,),
    )
    out_2k = g.submit(rev_v2)
    assert out_2k.applied is True and out_2k.persisted is True
    assert 2 in g._routes["R2"].pending_clear
    public.publish(rev_v2)
    return g, public, head, vp, fp, vs, fs, h_old, rev_v2


def test_mustfail_r1af_1c_one_key_stop_during_complete_clear_and_survives_finish(
    tmp_path, monkeypatch
):
    """File-backed verifier:
    Part 1: one-key revoke on R1 while complete_clear('R2', 2) holds _op_lock in public.read()
            applies immediately, persists, and survives complete_clear finishing.
    Part 2: new unnamed one-key revoke s_new on R2 while complete_clear('R2', 2) holds _op_lock
            in public.read() applies immediately, persists, and survives complete_clear finishing
            (only s_old is cleared; s_new stays active on disk and in memory)."""
    # --- Part 1: R1 stop while complete_clear('R2', 2) runs ---
    g, public, _head, _vp, _fp, _vs, fs, h_old, _rev = _setup_r2_pending_clear(_subdir(tmp_path, "p1"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        orig_pub_read = public.read
        in_read = threading.Event()
        release_read = threading.Event()
        cc_res: list[bool] = []

        def pause_pub_read(route_id, ver):
            if route_id == "R2" and ver == 2 and not in_read.is_set():
                in_read.set()
                release_read.wait(timeout=5.0)
            return orig_pub_read(route_id, ver)

        monkeypatch.setattr(public, "read", pause_pub_read)
        t = threading.Thread(target=lambda: cc_res.append(g.complete_clear("R2", 2)), daemon=True)
        t.start()
        assert in_read.wait(timeout=5.0)

        try:
            stop_r1 = rec(
                2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-cc-stop-r1"
            )
            h_r1 = G.record_hash(stop_r1)
            t0 = time.monotonic()
            out_s = g.submit(stop_r1)
            elapsed = time.monotonic() - t0

            assert out_s.applied is True and out_s.persisted is True, (
                f"R1 stop during complete_clear must apply & persist: {out_s}"
            )
            assert elapsed < 0.20, f"R1 stop stalled behind complete_clear _op_lock ({elapsed:.3f}s)"
            assert g.authorize("R1", "pay", amount=1).allow is False
            assert h_r1 in fs.load_all().get("R1", ({},))[0]
        finally:
            release_read.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(public, "read", orig_pub_read)

        assert cc_res == [True], f"complete_clear('R2', 2) failed: {cc_res}"
        assert h_old not in g.one_key_hashes("R2")
        assert h_r1 in g.one_key_hashes("R1")
        assert h_r1 in fs.load_all().get("R1", ({},))[0]
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # --- Part 2: same-route new unnamed stop s_new on R2 while complete_clear('R2', 2) runs ---
    g2, public2, _head2, _vp2, _fp2, _vs2, fs2, h_old2, _rev2 = _setup_r2_pending_clear(_subdir(tmp_path, "p2"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        orig_pub_read2 = public2.read
        in_read2 = threading.Event()
        release_read2 = threading.Event()
        cc_res2: list[bool] = []

        def pause_pub_read2(route_id, ver):
            if route_id == "R2" and ver == 2 and not in_read2.is_set():
                in_read2.set()
                release_read2.wait(timeout=5.0)
            return orig_pub_read2(route_id, ver)

        monkeypatch.setattr(public2, "read", pause_pub_read2)
        t2 = threading.Thread(target=lambda: cc_res2.append(g2.complete_clear("R2", 2)), daemon=True)
        t2.start()
        assert in_read2.wait(timeout=5.0)

        try:
            s_new = rec(
                3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1af-cc-new-r2"
            )
            h_new = G.record_hash(s_new)
            out_s2 = g2.submit(s_new)
            assert out_s2.applied is True and out_s2.persisted is True, (
                f"same-route unnamed stop during complete_clear must apply & persist: {out_s2}"
            )
            assert h_new in g2.one_key_hashes("R2")
            assert h_new in fs2.load_all().get("R2", ({},))[0]
        finally:
            release_read2.set()
            t2.join(timeout=5.0)
            assert not t2.is_alive()
            monkeypatch.setattr(public2, "read", orig_pub_read2)

        assert cc_res2 == [True], f"complete_clear('R2', 2) failed: {cc_res2}"
        assert h_old2 not in g2.one_key_hashes("R2"), "named old stop should be cleared"
        assert h_new in g2.one_key_hashes("R2"), "unnamed new stop erased in memory by complete_clear"
        assert h_new in fs2.load_all().get("R2", ({},))[0], "unnamed new stop erased on disk by complete_clear"
        assert g2.authorize("R2", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g2, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 1d. Distinct 'STOP NOT APPLIED' reason + ERROR log + contended two-key revoke
# ---------------------------------------------------------------------------


def test_mustfail_r1af_1d_stop_not_applied_reason_and_error_log(tmp_path, monkeypatch, caplog):
    """Verifies (strengthened in r1ag — never refuse a valid stop for lock contention):
    1. When `_stop_lock` cannot be acquired within timeout, `submit(stop)` applies the stop into
       the lock-free pending set (`applied=True, persisted=False`, `authorize('R1', 'pay')`
       refused immediately), returns distinct `'STOP NOT SAVED'` (never generic `'verifier
       operation in progress'` and never misleading `'STOP NOT APPLIED'`), logs at ERROR level,
       and persists after lock release.
    2. When main FenceStore save AND side stop journal save BOTH fail, the stop remains applied
       in memory (`authorize('R1', 'pay')` refused, `persisted=False`), `reason` contains
       `'STOP NOT SAVED'` (not `'STOP NOT APPLIED'`), and an ERROR log records `'STOP NOT SAVED'`.
    3. A two-key revoke submitted while `_op_lock` is held still applies immediately as a stop."""
    g, _public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(_subdir(tmp_path, "p1"))
    try:
        # Part 1: _stop_lock held past timeout -> lock-free pending stop + STOP NOT SAVED + ERROR log
        monkeypatch.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)
        assert hasattr(g, "_stop_lock"), "GateVerifier must expose dedicated _stop_lock"
        stop_lk = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-slock-busy"
        )
        h_lk = G.record_hash(stop_lk)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            assert g._stop_lock.acquire(timeout=1.0)
            try:
                out_lk = g.submit(stop_lk)
                pay_held = g.authorize("R1", "pay", amount=1)
                assert h_lk in g.one_key_hashes("R1")
            finally:
                g._stop_lock.release()
        assert out_lk.applied is True and out_lk.persisted is False
        assert pay_held.allow is False, f"pending stop must refuse pay immediately while lock held: {pay_held}"
        assert "STOP NOT SAVED" in out_lk.reason, f"expected STOP NOT SAVED, got: {out_lk}"
        assert "STOP NOT APPLIED" not in out_lk.reason
        assert "verifier operation in progress" not in out_lk.reason
        err_msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("STOP NOT SAVED" in m and "R1" in m for m in err_msgs), (
            f"expected ERROR log with STOP NOT SAVED for R1, got: {err_msgs}"
        )
        # Re-sending after release persists durably
        out_lk_retry = g.submit(stop_lk)
        assert out_lk_retry.applied is True and out_lk_retry.persisted is True
        assert h_lk in fs.load_all().get("R1", ({},))[0]

        # Part 2: both main fence store lock busy AND side journal write fail -> STOP NOT SAVED + ERROR log
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.15, raising=False)
        orig_append = fs.append_stop_journal
        monkeypatch.setattr(fs, "append_stop_journal", lambda *a, **kw: False)
        stop_nosave = rec(
            3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1af-nosave"
        )
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
            out_ns = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_nosave))
        monkeypatch.setattr(fs, "append_stop_journal", orig_append)

        assert out_ns.applied is True and out_ns.persisted is False
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert "STOP NOT SAVED" in out_ns.reason and "STOP NOT APPLIED" not in out_ns.reason, (
            f"expected STOP NOT SAVED when neither main store nor journal saved, got: {out_ns}"
        )
        err_msgs2 = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("STOP NOT SAVED" in m and "R1" in m for m in err_msgs2), (
            f"expected ERROR log with STOP NOT SAVED on double-save failure, got: {err_msgs2}"
        )
        _assert_literal_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # Part 3: two-key revoke while _op_lock is held applies immediately as a stop
    g2, _public2, head2, _vp2, _fp2, _vs2, fs2, _vdir2, _fdir2 = _setup_open_r1_r2(_subdir(tmp_path, "p2"))
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.25, raising=False)
        orig_head_read2 = head2.read
        in_head2 = threading.Event()
        release_head2 = threading.Event()
        rec_out2: list[G.Outcome] = []

        def pause_head2():
            if not in_head2.is_set():
                in_head2.set()
                release_head2.wait(timeout=5.0)
            return orig_head_read2()

        monkeypatch.setattr(head2, "read", pause_head2)
        t2 = threading.Thread(target=lambda: rec_out2.append(g2.reconcile("R2")), daemon=True)
        t2.start()
        assert in_head2.wait(timeout=5.0)
        try:
            two_rev = rec(
                2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1af-2k-rev-r1"
            )
            h_2k = G.record_hash(two_rev)
            t0 = time.monotonic()
            out_2k = g2.submit(two_rev)
            elapsed = time.monotonic() - t0
            assert out_2k.applied is True and out_2k.persisted is True, (
                f"contended two-key revoke must apply & persist immediately as stop: {out_2k}"
            )
            assert elapsed < 0.20
            assert h_2k in g2.one_key_hashes("R1")
            assert h_2k in fs2.load_all().get("R1", ({},))[0]
            assert g2.authorize("R1", "pay", amount=1).allow is False
        finally:
            release_head2.set()
            t2.join(timeout=5.0)
            assert not t2.is_alive()
            monkeypatch.setattr(head2, "read", orig_head_read2)
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g2, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 2a. mark_restored(route_id) racing reconcile(route_id) preserves freeze
# ---------------------------------------------------------------------------


def test_mustfail_r1af_2a_mark_restored_single_route_racing_reconcile_keeps_freeze(
    tmp_path, monkeypatch
):
    """File-backed verifier (adapted for r1al M2 lock-free mark_restored):
    1. Start reconcile('R1') on Thread A and pause briefly inside _store_fresh('R1') (right before
       flag commit). Concurrently invoke public mark_restored('R1') on Thread B. Under M2,
       mark_restored('R1') takes effect immediately without touching _op_lock, and Thread A's
       in-flight reconcile('R1') refuses at its final commit so _route_needs_reconcile('R1')
       stays True and authorize('R1', 'pay') stays False. Only a subsequent fresh reconcile('R1')
       unfreezes R1.
    2. Even when reconcile('R1') holds _op_lock past bounded timeout, mark_restored('R1') NEVER
       raises for contention: it returns immediately and freezes R1 at once."""
    g, _public, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        # Part 1: concurrent race -> mark_restored succeeds at once; older reconcile refuses at commit
        orig_store_fresh = g._store_fresh
        in_sf = threading.Event()
        mark_started = threading.Event()
        rec_res: list[G.Outcome] = []
        mark_err: list[Exception] = []

        def delayed_store_fresh(route_id: str):
            res = orig_store_fresh(route_id)
            if route_id == "R1" and not in_sf.is_set():
                in_sf.set()
                # Wait briefly so Thread B enters mark_restored('R1') while reconcile is mid-flight
                mark_started.wait(timeout=2.0)
                time.sleep(0.15)
            return res

        def run_mark():
            assert in_sf.wait(timeout=5.0)
            mark_started.set()
            try:
                g.mark_restored("R1")
            except Exception as exc:  # noqa: BLE001
                mark_err.append(exc)

        monkeypatch.setattr(g, "_store_fresh", delayed_store_fresh)
        t_rec = threading.Thread(target=lambda: rec_res.append(g.reconcile("R1")), daemon=True)
        t_mark = threading.Thread(target=run_mark, daemon=True)
        t_rec.start()
        t_mark.start()
        t_rec.join(timeout=5.0)
        t_mark.join(timeout=5.0)
        assert not t_rec.is_alive() and not t_mark.is_alive()
        monkeypatch.setattr(g, "_store_fresh", orig_store_fresh)

        assert mark_err == [], f"mark_restored('R1') raised unexpectedly: {mark_err}"
        assert len(rec_res) == 1 and rec_res[0].applied is False, (
            f"older reconcile('R1') must refuse at commit after concurrent mark_restored('R1'): {rec_res}"
        )
        assert g._route_needs_reconcile("R1") is True, (
            "newer mark_restored('R1') freeze was ERASED by older reconcile('R1')"
        )
        assert g.authorize("R1", "pay", amount=1).allow is False, (
            "authorize('R1', 'pay') was re-allowed after racing mark_restored('R1')"
        )
        assert g.authorize("R2", "pay", amount=1).allow is True, "sibling R2 must stay unaffected"
        _assert_literal_six_exits_open(g, "R1")

        # Subsequent fresh reconcile('R1') unfreezes R1
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True

        # Part 2 (M2): even when reconcile holds _op_lock past timeout, mark_restored('R1')
        # returns immediately without raising and freezes R1 immediately.
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)
        in_hold = threading.Event()
        release_hold = threading.Event()
        hold_res: list[G.Outcome] = []

        def hold_sf(route_id: str):
            res = orig_store_fresh(route_id)
            if route_id == "R1" and not in_hold.is_set():
                in_hold.set()
                release_hold.wait(timeout=5.0)
            return res

        monkeypatch.setattr(g, "_store_fresh", hold_sf)
        t_hold = threading.Thread(target=lambda: hold_res.append(g.reconcile("R1")), daemon=True)
        t_hold.start()
        assert in_hold.wait(timeout=5.0)
        try:
            g.mark_restored("R1")
            assert g._route_needs_reconcile("R1") is True
            assert g.authorize("R1", "pay", amount=1).allow is False
            _assert_literal_six_exits_open(g, "R1")
        finally:
            release_hold.set()
            t_hold.join(timeout=5.0)
            assert not t_hold.is_alive()
            monkeypatch.setattr(g, "_store_fresh", orig_store_fresh)
        assert len(hold_res) == 1 and hold_res[0].applied is False
        assert g.authorize("R1", "pay", amount=1).allow is False
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2b. mark_restored() all-routes racing reconcile(None) preserves freeze
# ---------------------------------------------------------------------------


def test_mustfail_r1af_2b_mark_restored_all_routes_racing_reconcile_none_keeps_freeze(
    tmp_path, monkeypatch
):
    """File-backed verifier: all-route mark_restored() racing reconcile(None) never loses the
    restoration freeze on R1 or R2 and never re-allows pay until a fresh reconcile(None) runs."""
    g, _public, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        orig_store_fresh = g._store_fresh
        in_sf = threading.Event()
        mark_started = threading.Event()
        rec_res: list[G.Outcome] = []
        mark_err: list[Exception] = []

        def delayed_store_fresh(route_id: str):
            res = orig_store_fresh(route_id)
            if not in_sf.is_set():
                in_sf.set()
                mark_started.wait(timeout=2.0)
                time.sleep(0.15)
            return res

        def run_mark():
            assert in_sf.wait(timeout=5.0)
            mark_started.set()
            try:
                g.mark_restored()
            except Exception as exc:  # noqa: BLE001
                mark_err.append(exc)

        monkeypatch.setattr(g, "_store_fresh", delayed_store_fresh)
        t_rec = threading.Thread(target=lambda: rec_res.append(g.reconcile(None)), daemon=True)
        t_mark = threading.Thread(target=run_mark, daemon=True)
        t_rec.start()
        t_mark.start()
        t_rec.join(timeout=5.0)
        t_mark.join(timeout=5.0)
        assert not t_rec.is_alive() and not t_mark.is_alive()
        monkeypatch.setattr(g, "_store_fresh", orig_store_fresh)

        assert mark_err == [], f"mark_restored() raised unexpectedly: {mark_err}"
        assert len(rec_res) == 1 and rec_res[0].applied is False, (
            f"older reconcile(None) must refuse at commit after concurrent mark_restored(): {rec_res}"
        )
        assert g._route_needs_reconcile("R1") is True, "R1 freeze erased by older reconcile(None)"
        assert g._route_needs_reconcile("R2") is True, "R2 freeze erased by older reconcile(None)"
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert g.authorize("R2", "pay", amount=1).allow is False
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        assert g.reconcile(None).applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. complete_clear timeout reason + all _op_lock wrappers + recovery re-entry
# ---------------------------------------------------------------------------


def test_mustfail_r1af_3_complete_clear_timeout_reason_and_all_op_lock_wrappers(
    tmp_path, monkeypatch, caplog
):
    """Verifies (adapted for r1al M2):
    1. On `_op_lock` timeout, `complete_clear()` returns `False`, surfaces a distinct diagnostic
       reason on `last_complete_clear_reason`, logs a WARNING, and sets no error latches.
    2. `observe_route`, `recover_version_store`, and `complete_clear` all refuse cleanly on bounded
       `_op_lock` timeout, while `mark_restored` is lock-free (M2: never refused for contention and
       freezes immediately) and all 6 exit acts stay open without locking.
    3. `recover_version_store()` calling `self.mark_restored()` on a real version-store loss does
       NOT self-deadlock on `_op_lock`."""
    g, _public, head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_r2_pending_clear(_subdir(tmp_path, "p1"))[:9]
    try:
        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)
        orig_head_read = head.read
        in_head = threading.Event()
        release_head = threading.Event()

        def hold_head():
            if not in_head.is_set():
                in_head.set()
                release_head.wait(timeout=5.0)
            return orig_head_read()

        monkeypatch.setattr(head, "read", hold_head)
        t = threading.Thread(target=lambda: g.reconcile("R1"), daemon=True)
        t.start()
        assert in_head.wait(timeout=5.0)
        try:
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
                cc_ok = g.complete_clear("R2", 2)
            assert cc_ok is False
            reason = getattr(g, "last_complete_clear_reason", None)
            assert isinstance(reason, str) and "verifier operation in progress" in reason, (
                f"expected complete_clear timeout reason, got: {reason!r}"
            )
            warn_msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
            assert any("complete_clear" in m and "in progress" in m for m in warn_msgs), (
                f"expected WARNING log for complete_clear timeout, got: {warn_msgs}"
            )
            assert g._fence_error is None and g._floor_write_error is None

            out_obs = g.observe_route("R3")
            assert out_obs.applied is False and out_obs.persisted is False
            assert "in progress" in out_obs.reason

            dummy_rec = rec(3, "open", scope(routes=("R1",), limit=50), keys=(KEY_A, KEY_B), route="R1", rid="r1af-rec")
            out_rcv = g.recover_version_store(dummy_rec)
            assert out_rcv.applied is False and out_rcv.persisted is False
            assert "in progress" in out_rcv.reason

            g.mark_restored("R1")
            assert g._route_needs_reconcile("R1") is True
            assert g.authorize("R1", "pay", amount=1).allow is False

            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")
        finally:
            release_head.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(head, "read", orig_head_read)

        # Once unlocked, complete_clear succeeds and clears last_complete_clear_reason
        assert g.complete_clear("R2", 2) is True
        assert g.last_complete_clear_reason is None
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # Part 3: recover_version_store() invoking self.mark_restored() must NOT self-deadlock
    p2_dir = _subdir(tmp_path, "p2")
    g2, public2, head2, vp2, fp2, _vs2, _fs2, _vdir2, _fdir2 = _setup_open_r1_r2(p2_dir)
    _close_if_supported(g2)
    vp2.unlink()
    vs_new = G.VersionStore.init(vp2)
    fs_old = G.FenceStore(path=fp2)
    from tests.test_core_r1o_fixes import _mk_verifier
    g_rec = _mk_verifier(
        p2_dir,
        "e1",
        public2,
        head2,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=vs_new,
        fence_store=fs_old,
    )
    try:
        r1_v2 = rec(2, "open", scope(routes=("R1",), limit=80), keys=(KEY_A, KEY_B), route="R1", rid="r1af-rcv-v2")
        public2.publish(r1_v2)
        t0 = time.monotonic()
        out_rec = g_rec.recover_version_store(r1_v2)
        elapsed = time.monotonic() - t0
        assert out_rec.applied is True, f"recover_version_store failed: {out_rec}"
        assert elapsed < 1.5, f"recover_version_store stalled (possible mark_restored self-deadlock): {elapsed:.2f}s"
        # mark_restored() ran so sibling R2 requires reconcile before pay
        assert g_rec.authorize("R2", "pay", amount=1).allow is False
        head2.rv["R1"] = 2
        assert g_rec.reconcile("R1").applied is True
        assert g_rec.authorize("R1", "pay", amount=1).allow is True
        assert g_rec.authorize("R2", "pay", amount=1).allow is False
    finally:
        _close_if_supported(g_rec)
