"""Regression and must-fail tests for core fix round r1ae (HIGH).

Covers per-verifier operation serialization (AE1), same-version conflicting proof refusal (AE2),
equal-floor tie warning symmetry (AE5), concurrent multi-operation serialization & exit invariants,
multi-iteration two-thread stress without deadlock, and rollback expected-hash guard controls:
 1. AE1 (overlapping same-verifier `retire_route` — MUST FAIL on r1ad, PASS on r1ae):
    - `test_mustfail_r1ae_1_overlapping_same_verifier_retire_preserves_landed_proof`:
      Replays the confirmed overlap defect on two threads of the SAME `GateVerifier`:
      v6 retire lands (`floor=6, persisted=True`) while an overlapping v8 retire tries to read
      floor 4, overwrite primary, and fail both floor write and readback.
      On r1ad: v6 is lost from both slots (`primary=v8, backup=v4, floor=6`).
      On r1ae: per-verifier `_op_lock` serializes the two calls so v8 runs only after v6 lands
      (preserving exact v6 in backup) or refuses with `'retire in progress'`; v6 never leaves
      `{primary, backup}` and a later healthy v8 lands cleanly.
    - `test_mustfail_r1ae_1b_retire_lock_timeout_refuses_retire_in_progress`:
      When one retire holds the per-verifier lock past the bounded acquire timeout, a second
      concurrent `retire_route` refuses cleanly with `'retire in progress'` and `persisted=False`,
      leaving disk untouched while the first retire lands cleanly.
 2. AE2 (same-version second distinct retire record — MUST FAIL on r1ad, PASS on r1ae):
    - `test_mustfail_r1ae_2_conflicting_same_version_retire_refused_live_and_direct`:
      After v6a fails floor write + readback (`primary=v6a, backup=v4, floor=4`), attempting to
      retire a different valid two-key record v6b at the same version MUST refuse with
      `conflicting_retired_proof` (not silently no-op in `save_retired_proof` and land floor 6
      with v6a standing in for v6b), without latching `_fence_error`, so both retrying v6a and
      retiring a strictly higher v8 succeed cleanly. Also pins direct `save_retired_proof(v6b)`
      refusal vs same-hash `save_retired_proof(v6a)` idempotent no-op.
 3. AE5 (`save_retired_proof` equal-floor tie warning symmetry — MUST FAIL on r1ad, PASS on r1ae):
    - `test_mustfail_r1ae_3_save_equal_floor_tie_emits_warning`:
      When `primary` and `existing_backup` are distinct equal-floor landed records (`v4` vs
      `v4_alt` at `min_backup_version=4`), saving `v6` keeps the existing landed backup AND emits
      a structured WARNING naming the route and floor.
 4. AE1 shared lock across `submit` / `reconcile` / `retire_route` + lock-free exits & `close()`:
    - `test_r1ae_4_shared_verifier_lock_reentry_and_exits_stay_open`:
      Verifies `submit(retire_record)` does not self-deadlock on `_op_lock`, concurrent
      `submit(open)` and `reconcile(None)` refuse cleanly on bounded lock timeout while all six
      literal exit acts stay open immediately without acquiring `_op_lock`, and calling
      `g.close()` inside a store callback during `retire_route` does not deadlock.
 5. Two-thread multi-iteration stress test:
    - `test_r1ae_5_two_thread_stress_many_iterations_no_deadlock_landed_proof_kept`:
      Two threads running 40 iterations on the same `GateVerifier` (concurrent `retire_route`
      attempts with injected floor-write/readback faults + healthy landings + `reconcile` + exit
      checks), asserting zero deadlocks, monotonic floors, exact landed proof always in
      `{primary, backup}`, and all six exit acts open throughout.
 6. Control (`test_control_r1ae_6`, passes on both r1ad and r1ae):
    - Pins negative expected-hash guard on `rollback_retired_proof` (wrong hash leaves both slots
      byte-identical), direct same-version tie rules on rollback, and same-record retry convergence.
"""
from __future__ import annotations

import errno
import json
import logging
import os
import threading
import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, rec, scope
from tests.test_core_r1s_fixes import _setup_open_r1_r2


def _assert_literal_six_exits_open(g: G.GateVerifier, route_id: str) -> None:
    for act in ("leave", "export", "destroy", "unlink", "cap_to_zero", "delete_account"):
        dec = g.authorize(route_id, act)
        assert dec.allow is True, f"exit {act!r} on {route_id!r} must stay open; got {dec}"


def _close_if_supported(obj) -> None:
    for target in (obj, getattr(obj, "versions", None), getattr(obj, "_fence_store", None)):
        fn = getattr(target, "close", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass


def _write_retired_slots(fp, primary: G.Record, backup: G.Record | None) -> None:
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw.setdefault("retired_proofs", {})["R2"] = G._record_to_dict(primary)
    prev_map = dict(raw.get("retired_proofs_prev", {}))
    if backup is None:
        prev_map.pop("R2", None)
    else:
        prev_map["R2"] = G._record_to_dict(backup)
    raw["retired_proofs_prev"] = prev_map
    fp.write_text(json.dumps(raw), encoding="utf-8")


def _slots_for(fs: G.FenceStore, route_id: str) -> tuple[G.Record | None, G.Record | None]:
    return fs.load_retired_proofs().get(route_id), fs.load_retired_proofs_prev().get(route_id)


def _setup_landed_v4_reopened_v5(tmp_path):
    """Set up a clean file-backed verifier with landed P2 (v4) at floor 4, no backup,
    and R2 reopened at v5 (ready to retire at v6, v8, ...)."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-landed-v4")
    public.publish(p2)
    out = g.retire_route(p2)
    assert out.applied is True and out.persisted is True, f"initial P2 v4 retire failed: {out}"
    assert vs.retired_floor("R2") == 4
    assert _slots_for(fs, "R2") == (p2, None)

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    op5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-open-v5")
    public.publish(op5)
    assert g.submit(op5).applied is True
    head.rv["R2"] = 5
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True
    return g, public, head, vp, fp, vs, fs, p2


# ---------------------------------------------------------------------------
# 1. AE1: Overlapping same-verifier retire_route serialization (MUST FAIL on r1ad)
# ---------------------------------------------------------------------------


def test_mustfail_r1ae_1_overlapping_same_verifier_retire_preserves_landed_proof(
    tmp_path, monkeypatch
):
    """AE1 (MUST FAIL on r1ad, PASS on r1ae):
    Replays the confirmed overlapping same-verifier retirement scenario:
    - Start at (floor=4, primary=P2 v4, backup=None), R2 reopened at v5.
    - Thread A calls `g.retire_route(P3 v6)` and pauses just before `vs.retire_head_floor("R2", 6)`.
    - Thread B publishes P4 v8 and calls `g.retire_route(P4 v8)` on the SAME `GateVerifier`,
      with an EIO fault injected on v8's floor write and subsequent floor readback.
    - On r1ad: B enters concurrently while floor is still 4, saves P4 over P3 (keeping P2 in
      backup), A lands floor 6 (`applied=True, persisted=True`) with a no-op cleanup, and B fails
      write+readback -> disk ends at `(floor=6, primary=P4 v8, backup=P2 v4)` with landed P3 v6
      absent from BOTH slots.
    - On r1ae: per-verifier `_op_lock` serializes B behind A; B never overlaps A's transaction,
      A lands floor 6 cleanly, then B reads floor 6 and saves P4 with exact P3 v6 as landed backup
      before hitting EIO -> disk ends at `(floor=6, primary=P4 v8, backup=P3 v6)` with landed P3
      intact, and a subsequent healthy v8 retire lands cleanly at floor 8."""
    g, public, _head, vp, _fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-ov-p3-v6")
        p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-ov-p4-v8")
        public.publish(p3)

        orig_retire_floor = vs.retire_head_floor
        orig_retired_floor = vs.retired_floor

        lo_ready = threading.Event()
        hi_ready = threading.Event()
        lo_done = threading.Event()
        write_failed = threading.Event()
        overlap_observed = {"hit": False}
        outcomes: dict[int, G.Outcome] = {}
        worker_exc: list[BaseException] = []

        def ordered_write(route_id, ver):
            if ver == 6:
                lo_ready.set()
                # Short wait (< _VERIFIER_OP_LOCK_TIMEOUT_SECONDS) so unfixed r1ad overlaps
                # immediately (<10ms) while fixed r1ae blocks thread B until A finishes.
                if hi_ready.wait(timeout=0.35):
                    overlap_observed["hit"] = True
                return orig_retire_floor(route_id, ver)
            hi_ready.set()
            lo_done.wait(timeout=5.0)
            write_failed.set()
            raise OSError(errno.EIO, "simulated overlapping v8 floor write fault", os.fspath(vp))

        def faulted_floor(route_id):
            if write_failed.is_set():
                raise OSError(errno.EIO, "simulated overlapping v8 readback fault", os.fspath(vp))
            return orig_retired_floor(route_id)

        monkeypatch.setattr(vs, "retire_head_floor", ordered_write)
        monkeypatch.setattr(vs, "retired_floor", faulted_floor)

        def run_lower():
            try:
                outcomes[6] = g.retire_route(p3)
            except BaseException as exc:  # noqa: BLE001
                worker_exc.append(exc)
            finally:
                lo_done.set()

        t = threading.Thread(target=run_lower, daemon=True)
        t.start()
        assert lo_ready.wait(timeout=5.0), "thread A never reached retire_head_floor"

        # Publish v8 and attempt overlapping retire_route on the SAME verifier
        public.publish(p4)
        try:
            outcomes[8] = g.retire_route(p4)
        finally:
            t.join(timeout=8.0)
            assert not t.is_alive(), "thread A hung / deadlocked"
            write_failed.clear()
            monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)
            monkeypatch.setattr(vs, "retired_floor", orig_retired_floor)

        assert not worker_exc, f"thread A raised unexpected exception: {worker_exc}"
        assert outcomes[6].applied is True and outcomes[6].persisted is True, f"v6 must land: {outcomes[6]}"
        assert outcomes[8].applied is False and outcomes[8].persisted is False, f"v8 must refuse: {outcomes[8]}"

        floor = vs.retired_floor("R2")
        prim, bak = _slots_for(fs, "R2")
        assert floor == 6
        assert p3 in (prim, bak), (
            f"LANDED PROOF v6 LOST after overlapping retire! primary={prim}, backup={bak}, floor={floor}"
        )
        assert overlap_observed["hit"] is False, (
            "two retire_route calls overlapped on the same GateVerifier!"
        )
        assert prim == p4 and bak == p3, f"expected serialized (p4, p3) slots; got ({prim}, {bak})"
        assert "/private/" not in outcomes[8].reason and os.fspath(vp) not in outcomes[8].reason
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # Healthy retry of v8 must still land cleanly at floor 8 and clear old backup
        out_final = g.retire_route(p4)
        assert out_final.applied is True and out_final.persisted is True, f"healthy v8 failed: {out_final}"
        assert vs.retired_floor("R2") == 8
        assert _slots_for(fs, "R2") == (p4, None)
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


def test_mustfail_r1ae_1b_retire_lock_timeout_refuses_retire_in_progress(tmp_path, monkeypatch):
    """AE1b (MUST FAIL on r1ad, PASS on r1ae):
    When thread A holds the verifier lock past the bounded acquire timeout, thread B calling
    `retire_route(p4)` MUST refuse with `'retire in progress'` and `persisted=False`, without
    modifying FenceStore or VersionStore, while thread A lands cleanly with `(floor=6, p3, None)`."""
    g, public, _head, _vp, _fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-to-p3-v6")
        p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-to-p4-v8")
        public.publish(p3)

        orig_retire_floor = vs.retire_head_floor
        lo_ready = threading.Event()
        release_lo = threading.Event()
        outcomes: dict[int, G.Outcome] = {}
        worker_exc: list[BaseException] = []

        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.15, raising=False)

        def paused_write(route_id, ver):
            if ver == 6:
                lo_ready.set()
                release_lo.wait(timeout=5.0)
            return orig_retire_floor(route_id, ver)

        monkeypatch.setattr(vs, "retire_head_floor", paused_write)

        def run_a():
            try:
                outcomes[6] = g.retire_route(p3)
            except BaseException as exc:  # noqa: BLE001
                worker_exc.append(exc)

        t = threading.Thread(target=run_a, daemon=True)
        t.start()
        assert lo_ready.wait(timeout=5.0)

        public.publish(p4)
        try:
            outcomes[8] = g.retire_route(p4)
            # While A is still paused, B must have refused without touching p3 on disk
            assert outcomes[8].applied is False and outcomes[8].persisted is False
            assert "retire in progress" in outcomes[8].reason, (
                f"expected 'retire in progress' refusal; got {outcomes[8]}"
            )
            assert _slots_for(fs, "R2") == (p3, p2), "refused B must not overwrite in-flight primary p3"
            assert vs.retired_floor("R2") == 4
            # All 6 exits must stay open even while A holds the lock
            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")
        finally:
            release_lo.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)

        assert not worker_exc, f"thread A failed: {worker_exc}"
        assert outcomes[6].applied is True and outcomes[6].persisted is True
        assert vs.retired_floor("R2") == 6
        assert _slots_for(fs, "R2") == (p3, None)
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. AE2: Same-version conflicting retire record refused (MUST FAIL on r1ad)
# ---------------------------------------------------------------------------


def test_mustfail_r1ae_2_conflicting_same_version_retire_refused_live_and_direct(
    tmp_path, monkeypatch
):
    """AE2 (same-version conflict — MUST FAIL on r1ad, PASS on r1ae):
    1. Landed P2 v4 at floor 4.
    2. `retire_route(v6a)` fails floor write + readback -> `(floor=4, primary=v6a, backup=p2 v4)`.
    3. A second, distinct valid two-key retire record `v6b` at the SAME version 6 is published
       and passed to `retire_route(v6b)`:
       - On r1ad: `save_retired_proof(v6b)` is a silent no-op (`6 <= 6`), `retire_route` sets
         `proof_saved=True`, lands floor 6 (`applied=True`), leaves `v6a` in primary and stale
         backup `p2` uncleaned, so `v6b` has no stored proof.
       - On r1ae: `save_retired_proof(v6b)` raises `GateRefused("...conflicting_retired_proof...")`,
         `retire_route(v6b)` returns `Outcome(False, ..., persisted=False)` without latching
         `_fence_error` and without changing floor or slots.
    4. Same-hash direct `save_retired_proof(v6a)` remains an idempotent no-op, direct
       `save_retired_proof(v6b)` raises `GateRefused`, retrying `retire_route(v6a)` lands cleanly,
       and a strictly higher `v8` also lands cleanly."""
    g, public, _head, vp, _fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        v6a = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-v6a")
        v6b = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-v6b")
        v8 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-v8")
        assert G.record_hash(v6a) != G.record_hash(v6b)
        public.publish(v6a)

        orig_retire_floor = vs.retire_head_floor
        orig_retired_floor = vs.retired_floor
        hit = {"failed": False}

        def _fail_write(route_id, ver):
            hit["failed"] = True
            raise OSError(errno.EIO, "v6a floor write fault", os.fspath(vp))

        def _fail_rb(route_id):
            if hit["failed"]:
                raise OSError(errno.EIO, "v6a readback fault", os.fspath(vp))
            return orig_retired_floor(route_id)

        monkeypatch.setattr(vs, "retire_head_floor", _fail_write)
        monkeypatch.setattr(vs, "retired_floor", _fail_rb)
        out_a1 = g.retire_route(v6a)
        assert out_a1.applied is False and out_a1.persisted is False
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)
        monkeypatch.setattr(vs, "retired_floor", orig_retired_floor)

        assert vs.retired_floor("R2") == 4
        assert _slots_for(fs, "R2") == (v6a, p2)

        # Live retire_route(v6b) MUST refuse without landing floor 6 or latching _fence_error
        public.publish(v6b)
        out_b = g.retire_route(v6b)
        assert out_b.applied is False and out_b.persisted is False, (
            f"conflicting same-version retire v6b MUST be refused; got {out_b}"
        )
        assert "conflicting_retired_proof" in out_b.reason, f"unexpected reason: {out_b.reason}"
        assert vs.retired_floor("R2") == 4, "floor must stay 4 after conflicting same-version refusal"
        assert _slots_for(fs, "R2") == (v6a, p2), "slots must stay unchanged after conflict refusal"
        assert g._fence_error is None, f"conflict refusal must not latch _fence_error; got {g._fence_error}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # Direct save_retired_proof: same-hash v6a is idempotent no-op; different-hash v6b MUST refuse
        fs.save_retired_proof(v6a, verified_spent=(), min_backup_version=4)
        assert _slots_for(fs, "R2") == (v6a, p2)
        with pytest.raises(G.GateRefused, match="conflicting_retired_proof"):
            fs.save_retired_proof(v6b, verified_spent=(), min_backup_version=4)
        assert _slots_for(fs, "R2") == (v6a, p2)

        # Even after a conflicting same-version refusal, a strictly higher v8 lands cleanly
        # (never wedging the route or requiring reconcile())
        public.publish(v8)
        out_v8 = g.retire_route(v8)
        assert out_v8.applied is True and out_v8.persisted is True, f"v8 failed: {out_v8}"
        assert vs.retired_floor("R2") == 8
        assert _slots_for(fs, "R2") == (v8, None)
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # Second verifier check: retrying the original same-hash v6a after a failed write+readback
    # still lands cleanly at floor 6 and clears the backup (exact-hash idempotent save path).
    case2 = tmp_path / "same_hash_retry"
    case2.mkdir()
    g2, public2, _head2, vp2, _fp2, vs2, fs2, p2_2 = _setup_landed_v4_reopened_v5(case2)
    try:
        v6a2 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-v6a-retry")
        public2.publish(v6a2)
        orig_w2 = vs2.retire_head_floor
        orig_r2 = vs2.retired_floor
        hit2 = {"failed": False}

        def _w2(route_id, ver):
            hit2["failed"] = True
            raise OSError(errno.EIO, "v6a2 floor write fault", os.fspath(vp2))

        def _r2(route_id):
            if hit2["failed"]:
                raise OSError(errno.EIO, "v6a2 readback fault", os.fspath(vp2))
            return orig_r2(route_id)

        monkeypatch.setattr(vs2, "retire_head_floor", _w2)
        monkeypatch.setattr(vs2, "retired_floor", _r2)
        out_f = g2.retire_route(v6a2)
        assert out_f.applied is False and out_f.persisted is False
        monkeypatch.setattr(vs2, "retire_head_floor", orig_w2)
        monkeypatch.setattr(vs2, "retired_floor", orig_r2)
        assert _slots_for(fs2, "R2") == (v6a2, p2_2)

        out_ok = g2.retire_route(v6a2)
        assert out_ok.applied is True and out_ok.persisted is True, f"same-hash v6a retry failed: {out_ok}"
        assert vs2.retired_floor("R2") == 6
        assert _slots_for(fs2, "R2") == (v6a2, None)
        _assert_literal_six_exits_open(g2, "R1")
        _assert_literal_six_exits_open(g2, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 3. AE5: save_retired_proof equal-floor tie warning symmetry (MUST FAIL on r1ad)
# ---------------------------------------------------------------------------


def test_mustfail_r1ae_3_save_equal_floor_tie_emits_warning(tmp_path, caplog):
    """AE5 (equal-floor tie warning — MUST FAIL on r1ad, PASS on r1ae):
    When `primary=p2 (v4 == floor 4)` and `existing_backup=p2_alt (v4 == floor 4)` are distinct
    at-floor records, `save_retired_proof(p3 v6, min_backup_version=4)` keeps `p2_alt` in backup
    and emits a WARNING documenting the equal-floor tie."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-tie-p2")
        p2_alt = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-tie-p2-alt")
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-tie-p3")
        _write_retired_slots(fp, primary=p2, backup=p2_alt)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.save_retired_proof(p3, verified_spent=(), min_backup_version=4)

        assert _slots_for(fs, "R2") == (p3, p2_alt)
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "kept existing landed retired_proofs_prev backup on equal-floor tie" in m
            and "route=R2" in m
            and "floor=4" in m
            for m in msgs
        ), f"expected equal-floor tie warning; got {msgs}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. Shared lock across submit/reconcile/retire_route + no self-deadlock + exits open
# ---------------------------------------------------------------------------


def test_r1ae_4_shared_verifier_lock_reentry_and_exits_stay_open(tmp_path, monkeypatch):
    """Verifies:
    - `g.submit(retire_record)` dispatches to `_retire_route_locked` without self-deadlocking;
    - While a retire holds `_op_lock`, concurrent `submit()` and `reconcile()` refuse cleanly
      after the bounded timeout without corrupting state, while all 6 exit acts stay open;
    - Calling `g.close()` inside a store callback during `retire_route()` does not deadlock."""
    g, public, _head, _vp, _fp, vs, fs, _p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        # 1. submit(retire_record) must work without self-deadlock
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-sub-ret-v6")
        public.publish(p3)
        out_sub_ret = g.submit(p3)
        assert out_sub_ret.applied is True and out_sub_ret.persisted is True, f"submit(retire) failed: {out_sub_ret}"
        assert vs.retired_floor("R2") == 6
        assert _slots_for(fs, "R2") == (p3, None)

        # 2. While a retire holds _op_lock, concurrent submit/reconcile refuse cleanly after bounded timeout
        p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-hold-p4-v8")
        public.publish(p4)
        op9 = rec(9, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-open-v9")

        orig_retire_floor = vs.retire_head_floor
        in_write = threading.Event()
        release_write = threading.Event()
        res_a: list[G.Outcome] = []

        monkeypatch.setattr(G, "_VERIFIER_OP_LOCK_TIMEOUT_SECONDS", 0.12, raising=False)

        def hold_write(route_id, ver):
            in_write.set()
            release_write.wait(timeout=5.0)
            return orig_retire_floor(route_id, ver)

        monkeypatch.setattr(vs, "retire_head_floor", hold_write)
        t = threading.Thread(target=lambda: res_a.append(g.retire_route(p4)), daemon=True)
        t.start()
        assert in_write.wait(timeout=5.0)
        try:
            public.publish(op9)
            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")
            out_rec = g.reconcile(None)
            assert out_rec.applied is False and out_rec.persisted is False
            assert "in progress" in out_rec.reason
            out_sub = g.submit(op9)
            assert out_sub.applied is False and out_sub.persisted is False
            assert "in progress" in out_sub.reason
        finally:
            release_write.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)

        assert len(res_a) == 1 and res_a[0].applied is True and res_a[0].persisted is True
        assert vs.retired_floor("R2") == 8

        # 3. Calling g.close() inside a store callback during retire_route() must not deadlock
        p5 = rec(10, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-close-cb-v10")
        public.publish(p5)

        def close_inside_write(route_id, ver):
            g.close()
            return orig_retire_floor(route_id, ver)

        monkeypatch.setattr(vs, "retire_head_floor", close_inside_write)
        out_cb = g.retire_route(p5)
        assert out_cb.applied is False and out_cb.persisted is False
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Two-thread multi-iteration stress test (no deadlock, landed proof kept)
# ---------------------------------------------------------------------------


def test_r1ae_5_two_thread_stress_many_iterations_no_deadlock_landed_proof_kept(
    tmp_path, monkeypatch
):
    """Two threads contending on the same GateVerifier over 40 iterations mixing concurrent
    retirements (some with injected floor-write / readback EIO faults, some healthy),
    reconciles, and exit checks:
    - Zero deadlocks (every iteration joins well within bound);
    - Zero unhandled exceptions;
    - Retired floor is strictly non-decreasing;
    - At EVERY iteration end, the exact landed proof matching on-disk `retired_floor("R2")`
      is present in `{primary, backup}`;
    - All six literal exit acts stay open on R1 and R2."""
    g, public, _head, vp, _fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        orig_retire_floor = vs.retire_head_floor
        orig_retired_floor = vs.retired_floor

        fault_state = {"fail_ver": None, "fail_rb": False}
        fault_lock = threading.Lock()

        def stress_retire_floor(route_id, ver):
            with fault_lock:
                should_fail = fault_state["fail_ver"] == ver
            if should_fail:
                with fault_lock:
                    fault_state["fail_rb"] = True
                raise OSError(errno.EIO, "stress floor write fault", os.fspath(vp))
            return orig_retire_floor(route_id, ver)

        def stress_retired_floor(route_id):
            with fault_lock:
                fail_rb = fault_state["fail_rb"]
            if fail_rb:
                raise OSError(errno.EIO, "stress readback fault", os.fspath(vp))
            return orig_retired_floor(route_id)

        monkeypatch.setattr(vs, "retire_head_floor", stress_retire_floor)
        monkeypatch.setattr(vs, "retired_floor", stress_retired_floor)

        expected_by_version: dict[int, G.Record] = {4: p2}
        prev_floor = 4
        iterations = 40
        next_ver = 6

        for it in range(iterations):
            v_lo = next_ver
            v_hi = next_ver + 2
            next_ver += 4

            r_lo = rec(v_lo, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"st-lo-{it}-{v_lo}")
            r_hi = rec(v_hi, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"st-hi-{it}-{v_hi}")
            expected_by_version[v_lo] = r_lo
            expected_by_version[v_hi] = r_hi
            public.publish(r_lo)

            # Alternate fault injection on v_hi (every even iter) and healthy races (every odd iter)
            with fault_lock:
                fault_state["fail_ver"] = v_hi if (it % 2 == 0) else None
                fault_state["fail_rb"] = False

            barrier = threading.Barrier(2)
            errors: list[BaseException] = []
            results: dict[str, G.Outcome] = {}

            def worker(tag: str, record: G.Record, do_publish: bool, do_reconcile: bool) -> None:
                try:
                    barrier.wait(timeout=5.0)
                    if do_publish:
                        public.publish(record)
                    results[tag] = g.retire_route(record)
                    if do_reconcile:
                        g.reconcile(None)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=worker, args=("lo", r_lo, False, False), daemon=True)
            t2 = threading.Thread(target=worker, args=("hi", r_hi, True, (it % 5 == 0)), daemon=True)
            t1.start()
            t2.start()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)
            assert not t1.is_alive() and not t2.is_alive(), f"deadlock on iteration {it}"
            assert not errors, f"worker error on iteration {it}: {errors}"

            with fault_lock:
                fault_state["fail_ver"] = None
                fault_state["fail_rb"] = False

            floor = orig_retired_floor("R2")
            assert floor >= prev_floor, f"iter {it}: floor decreased {prev_floor} -> {floor}"
            prev_floor = floor
            prim, bak = _slots_for(fs, "R2")
            slots = [r for r in (prim, bak) if r is not None]
            assert floor in expected_by_version
            assert expected_by_version[floor] in slots, (
                f"iter {it}: LANDED PROOF LOST for floor={floor}! primary={prim}, backup={bak}, results={results}"
            )
            _assert_literal_six_exits_open(g, "R1")
            _assert_literal_six_exits_open(g, "R2")

        # Final healthy landing must succeed cleanly after all 40 contended iterations
        v_end = next_ver + 2
        r_end = rec(v_end, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"st-end-{v_end}")
        public.publish(r_end)
        out_end = g.retire_route(r_end)
        assert out_end.applied is True and out_end.persisted is True, f"final landing failed: {out_end}"
        assert orig_retired_floor("R2") == v_end
        assert _slots_for(fs, "R2") == (r_end, None)
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 6. Control: rollback expected-hash mismatch guard + same-version tie rules
# ---------------------------------------------------------------------------


def test_control_r1ae_6_rollback_hash_mismatch_noop_and_tie_rules(tmp_path):
    """Control (PASSES on both r1ad and r1ae):
    - Negative expected-hash guard: `rollback_retired_proof` with a mismatched `expected_record_hash` leaves both
      `retired_proofs` and `retired_proofs_prev` byte-identical on disk.
    - Direct-store same-version tie rule: when primary is unlanded (`v6`), explicit `previous=p2`
      (`v4 == floor 4`) wins over a different equal-floor backup `p2_alt` (`v4`), leaving `p2` in
      primary and `None` in backup; when primary is landed (`p2`), equal-floor `previous=p2_alt`
      is skipped and `p2` stays primary."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-ctrl-p2")
        p2_alt = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-ctrl-p2-alt")
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ae-ctrl-p3")

        # 1. Negative expected-hash guard: wrong hash leaves raw file byte-identical
        _write_retired_slots(fp, primary=p3, backup=p2)
        before_bytes = fp.read_bytes()
        fs.rollback_retired_proof("R2", G.record_hash(p2_alt), previous=p2, min_restore_version=4)
        assert fp.read_bytes() == before_bytes, "mismatched expected_record_hash must not modify FenceStore"
        assert _slots_for(fs, "R2") == (p3, p2)

        # 2. Same-version tie rule (unlanded primary + equal-floor previous vs different equal-floor backup)
        _write_retired_slots(fp, primary=p3, backup=p2_alt)
        fs.rollback_retired_proof("R2", G.record_hash(p3), previous=p2, min_restore_version=4)
        assert _slots_for(fs, "R2") == (p2, None)

        # 3. Same-version tie rule (landed primary wins over different equal-floor previous)
        _write_retired_slots(fp, primary=p2, backup=None)
        fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p2_alt, min_restore_version=4)
        assert _slots_for(fs, "R2") == (p2, None)

        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)
