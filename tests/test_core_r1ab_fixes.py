"""Regression tests for core fix round r1ab (HIGH).

Covers every finding addressed in r1ab:
 1. AB1 (pre-save retired_floor validation in `retire_route()`):
    - 1a: Pre-save `retired_floor()` fault refuses BEFORE `save_retired_proof()`, leaving disk
      unchanged and sanitizing any path-bearing I/O error.
    - 1b: Pre-save fault + post-save readback fault + retry (`probe_inst` scenario): landed
      prior proof `P2` survives across pre-save fault, readback fault, rollback, and direct
      healing retry without losing recovery evidence.
    - 1c: Invalid pre-save `retired_floor()` values (`-1`, `1.5`, `'4'`, `True`) and missing
      `retired_floor` method all refuse BEFORE `save_retired_proof()`, leaving disk unchanged.
    - 1d: Rollback durability invariant (`rollback_retired_proof` + `retire_route` retry on
      pre-existing stale-backup state): a landed proof (`version == on-disk floor`) is NEVER
      removed by rollback; when `backup < floor` (or `previous < floor`, or no backup with
      `floor > 0`), rollback drops the stale backup (with WARNING) and keeps the current primary
      (`version >= floor`) instead of leaving `retired_proofs` empty.
 2. AB2 (`close()` vs `_ensure_owner_lock()` and concurrent `close()` synchronization):
    - 2a: Controlled interleaving at the `_ensure_owner_lock()` publication boundary in both
      `VersionStore` and `FenceStore` proves `close()` never returns while the owner flock is
      still held, and preserves the idle no-fd fast path under `_FORK_LOCK` contention.
    - 2b: Concurrent `close()` in both `VersionStore` and `FenceStore` waits until an in-flight
      `_release_owner_lock()` finishes before returning, so a fresh handle acquires immediately.
 3. AB3 (raw custom `GateRefused` sanitization at the 5 remaining sites):
    - `_fence_fresh` (`check_readable`, `_bind_and_check_store_markers` version & fence paths),
      `reconcile(None)` (`_all_retired_floors`, per-route `highest`), and `_store_fresh`
      (`highest`) never leak sentinel filesystem paths from custom `GateRefused` messages.
 4. AB4 (`save_retired_proof` preserves eligible above-floor `prev` when `prev.version >= floor`):
    - Both no-backup (`floor == 0`, `prev.version > 0`) and stale-backup replacement
      (`backup < floor`, `prev.version > floor`) back up `prev`, while below-floor `prev`
      (`prev.version < floor`) is never backed up.
 5. Control (`test_control_r1ab_5`, passes on both `r1aa` and `r1ab2`):
    - Guards the fail-closed exception collapse in the same-version idempotent-convergence read:
      read errors on `retired_floor()` or `highest()` during convergence refuse strictly without
      accepting convergence or calling `save_retired_proof()`, and direct retry converges once
      reads recover.
"""
from __future__ import annotations

import errno
import gc
import json
import logging
import os
import threading
import time
import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, NOW, _verify, rec, scope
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


def _setup_r2_stale_p1_backup_landed_p2(tmp_path, monkeypatch):
    """Build the standard state with landed P2 (v4), stale backup P1 (v2), floor 4, and
    reopened R2 (v5), plus a published candidate retire record P3 (v6)."""
    g, public, head, vp, fp, vs, fs, vdir, fdir = _setup_open_r1_r2(tmp_path)

    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-p1")
    public.publish(p1)
    assert g.retire_route(p1).applied is True

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    op3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-v3")
    public.publish(op3)
    assert g.submit(op3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-p2")
    public.publish(p2)
    orig_clear_prev = fs.clear_retired_proof_prev
    monkeypatch.setattr(
        fs,
        "clear_retired_proof_prev",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EIO, "io", os.fspath(fp))),
    )
    out_p2 = g.retire_route(p2)
    assert out_p2.applied is False and out_p2.persisted is False
    monkeypatch.setattr(fs, "clear_retired_proof_prev", orig_clear_prev)

    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs()["R2"] == p2
    assert fs.load_retired_proofs_prev()["R2"] == p1

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    op5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-v5")
    public.publish(op5)
    assert g.submit(op5).applied is True
    head.rv["R2"] = 5
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-p3")
    public.publish(p3)
    return g, public, head, vp, fp, vs, fs, p1, p2, p3


# ---------------------------------------------------------------------------
# 1. AB1: pre-save retired_floor validation in retire_route()
# ---------------------------------------------------------------------------


def test_mustfail_r1ab_1a_presave_retired_floor_fault_refuses_before_save_disk_unchanged(
    tmp_path, monkeypatch
):
    """AB1a (MUST FAIL on r1aa, PASS on r1ab):
    When `versions.retired_floor()` fails at the pre-save read (after `_floor()` and
    `_readback_ok()` have passed, right before `save_retired_proof()`):
    - On r1aa: the error is swallowed (`prior_disk_ret_floor = None`), `save_retired_proof()`
      is called and overwrites primary P2 with P3 while keeping stale backup P1.
    - On r1ab: `retire_route()` refuses BEFORE calling `save_retired_proof()`, disk is
      byte-for-byte unchanged (primary=P2, backup=P1, floor=4), and the sentinel path is
      not leaked into `Outcome.reason`."""
    g, public, _head, vp, fp, vs, fs, p1, p2, p3 = _setup_r2_stale_p1_backup_landed_p2(tmp_path, monkeypatch)
    sentinel = "secret_presave_rf_r1ab_1a"

    before_fence_bytes = fp.read_bytes()
    before_ver_json = json.loads(vp.read_text(encoding="utf-8"))

    orig_pub_read = public.read
    orig_rf = vs.retired_floor
    orig_save = fs.save_retired_proof
    armed = {"presave": False}
    save_calls = {"n": 0}
    presave_hits = {"n": 0}

    def arm_on_readback(route_id, version):
        res = orig_pub_read(route_id, version)
        if route_id == "R2" and version == 6:
            armed["presave"] = True
        return res

    def faulty_presave_rf(route_id):
        if armed["presave"]:
            armed["presave"] = False
            presave_hits["n"] += 1
            raise OSError(errno.EIO, "io", f"/{sentinel}/private/{vp.name}")
        return orig_rf(route_id)

    def spy_save(*a, **kw):
        save_calls["n"] += 1
        return orig_save(*a, **kw)

    try:
        monkeypatch.setattr(public, "read", arm_on_readback)
        monkeypatch.setattr(vs, "retired_floor", faulty_presave_rf)
        monkeypatch.setattr(fs, "save_retired_proof", spy_save)

        out = g.retire_route(p3)

        assert presave_hits["n"] == 1, "test must trigger the exact pre-save retired_floor call"
        assert out.applied is False and out.persisted is False
        assert save_calls["n"] == 0, f"save_retired_proof must not be called on pre-save floor fault (got {save_calls['n']})"
        assert fp.read_bytes() == before_fence_bytes, "fence store disk content must be unchanged on pre-save refusal"
        after_ver_json = json.loads(vp.read_text(encoding="utf-8"))
        for key in ("versions", "head_floors", "retired_floors", "recovery_floors", "fence_markers", "marker"):
            assert after_ver_json.get(key) == before_ver_json.get(key), (
                f"version store field {key!r} must be unchanged on pre-save refusal"
            )
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") == p1
        assert orig_rf("R2") == 4
        assert sentinel not in out.reason, f"sentinel path leaked into reason: {out.reason!r}"
        assert "errno=EIO" in out.reason and vp.name in out.reason
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # Direct retry after fault clears succeeds cleanly
        monkeypatch.setattr(public, "read", orig_pub_read)
        monkeypatch.setattr(vs, "retired_floor", orig_rf)
        monkeypatch.setattr(fs, "save_retired_proof", orig_save)
        out_ok = g.retire_route(p3)
        assert out_ok.applied is True and out_ok.persisted is True
        assert fs.load_retired_proofs().get("R2") == p3
        assert fs.load_retired_proofs_prev() == {}
        assert orig_rf("R2") == 6
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


def test_mustfail_r1ab_1b_presave_fault_plus_readback_fault_retry_keeps_landed_proof(
    tmp_path, monkeypatch
):
    """AB1b (MUST FAIL on r1aa, PASS on r1ab):
    End-to-end probe scenario (pre-save retired_floor fault + post-save readback fault + retry
    with failing `retire_head_floor`):
    - On r1aa: Attempt 1 swallows pre-save floor fault (`min_backup_version=None`), overwrites
      landed P2 with P3 while keeping stale backup P1, then readback fault keeps P3 fail-closed.
      Attempt 2 sees P3==primary (no-op save), readback returns 4, rollback drops stale P1 (v2<4)
      and drops P3 -> `load_retired_proofs()` is empty `{}` while floor stays 4 (landed P2 LOST).
    - On r1ab: Attempt 1 refuses before proof save (disk stays P2/P1); Attempt 2 (with pre-save
      healed and post-save readback faulted) replaces stale P1 with landed P2 and keeps P3+backup P2;
      Attempt 3 (readback healed, retire_head_floor still failing) rolls back cleanly restoring
      landed P2 (v4); Attempt 4 heals cleanly."""
    g, public, _head, _vp, _fp, vs, fs, p1, p2, p3 = _setup_r2_stale_p1_backup_landed_p2(tmp_path, monkeypatch)

    orig_pub_read = public.read
    orig_rf = vs.retired_floor
    orig_save = fs.save_retired_proof
    orig_retire = vs.retire_head_floor

    state = {"presave_arm": False, "presave_fault": True, "rb_arm": False, "rb_fault": True, "saved": False}

    def wrap_pub_read(route_id, version):
        res = orig_pub_read(route_id, version)
        if route_id == "R2" and version == 6 and state["presave_fault"]:
            state["presave_arm"] = True
        return res

    def wrap_save(*a, **kw):
        res = orig_save(*a, **kw)
        state["saved"] = True
        if state["rb_fault"]:
            state["rb_arm"] = True
        return res

    def wrap_rf(route_id):
        if state["presave_arm"]:
            state["presave_arm"] = False
            state["presave_fault"] = False
            raise G.GateRefused("simulated pre-save retired_floor fault")
        if state["rb_arm"]:
            state["rb_arm"] = False
            state["rb_fault"] = False
            raise G.GateRefused("simulated post-save readback fault")
        return orig_rf(route_id)

    try:
        monkeypatch.setattr(public, "read", wrap_pub_read)
        monkeypatch.setattr(fs, "save_retired_proof", wrap_save)
        monkeypatch.setattr(vs, "retired_floor", wrap_rf)
        monkeypatch.setattr(vs, "retire_head_floor", lambda r, v: (_ for _ in ()).throw(G.GateRefused("retire write fail")))

        # Attempt 1: pre-save fault armed -> on r1ab refuses BEFORE save; on r1aa overwrites P2 with P3
        out1 = g.retire_route(p3)
        assert out1.applied is False and out1.persisted is False

        # Attempt 2: pre-save fault cleared; readback fault still armed if save runs (on r1ab)
        # or healthy readback rollback (on r1aa where save already ran in Attempt 1 and consumed rb_fault)
        out2 = g.retire_route(p3)
        assert out2.applied is False and out2.persisted is False

        # On r1aa, landed P2 is ALREADY LOST here (primary={} while floor=4)!
        # On r1ab, Attempt 2 saved P3 with backup=P2 (replacing stale P1) and kept P3 fail-closed on rb_fault.
        # Attempt 3: readback now healthy (4 < 6), retire_head_floor still failing -> restores landed P2!
        if fs.load_retired_proofs().get("R2") == p3:
            assert fs.load_retired_proofs_prev().get("R2") == p2, (
                "after Attempt 2 readback fault, durable backup must hold landed P2 (not stale P1)"
            )
            out3 = g.retire_route(p3)
            assert out3.applied is False and out3.persisted is False

        proofs_after = fs.load_retired_proofs()
        assert orig_rf("R2") == 4
        assert proofs_after.get("R2") == p2, (
            f"landed retirement proof P2 (v4) must never be lost; got primary={proofs_after}, "
            f"backup={fs.load_retired_proofs_prev()}"
        )
        assert fs.load_retired_proofs_prev() == {}
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # Direct healing retry succeeds without reconcile
        monkeypatch.setattr(public, "read", orig_pub_read)
        monkeypatch.setattr(fs, "save_retired_proof", orig_save)
        monkeypatch.setattr(vs, "retired_floor", orig_rf)
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
        out_heal = g.retire_route(p3)
        assert out_heal.applied is True and out_heal.persisted is True
        assert fs.load_retired_proofs().get("R2") == p3
        assert fs.load_retired_proofs_prev() == {}
        assert orig_rf("R2") == 6
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


@pytest.mark.parametrize("bad_case", [-1, 1.5, "4", True, "missing"])
def test_mustfail_r1ab_1c_presave_invalid_retired_floor_values_and_missing_method_refused(
    tmp_path, monkeypatch, bad_case
):
    """AB1c (MUST FAIL on r1aa, PASS on r1ab):
    Invalid pre-save `retired_floor()` return values (`-1`, `1.5`, `'4'`, `True`) and a version
    store adapter lacking `retired_floor` MUST all refuse BEFORE `save_retired_proof()`, leaving
    disk unchanged."""
    g, public, _head, vp, fp, vs, fs, p1, p2, p3 = _setup_r2_stale_p1_backup_landed_p2(tmp_path, monkeypatch)

    before_fence_bytes = fp.read_bytes()
    before_ver_json = json.loads(vp.read_text(encoding="utf-8"))

    orig_pub_read = public.read
    orig_rf = vs.retired_floor
    orig_save = fs.save_retired_proof
    save_calls = {"n": 0}
    presave_hits = {"n": 0}

    def spy_save(*a, **kw):
        save_calls["n"] += 1
        return orig_save(*a, **kw)

    try:
        monkeypatch.setattr(fs, "save_retired_proof", spy_save)

        if bad_case == "missing":
            class _NoRetiredFloorProxy:
                def __init__(self, inner):
                    self._inner = inner

                def __getattr__(self, name):
                    if name == "retired_floor":
                        raise AttributeError(name)
                    return getattr(self._inner, name)

            proxy = _NoRetiredFloorProxy(vs)
            assert getattr(proxy, "retired_floor", None) is None
            monkeypatch.setattr(g, "versions", proxy)
            out = g.retire_route(p3)
        else:
            armed = {"presave": False}

            def arm_on_readback(route_id, version):
                res = orig_pub_read(route_id, version)
                if route_id == "R2" and version == 6:
                    armed["presave"] = True
                return res

            def bad_presave_rf(route_id):
                if armed["presave"]:
                    armed["presave"] = False
                    presave_hits["n"] += 1
                    return bad_case
                return orig_rf(route_id)

            monkeypatch.setattr(public, "read", arm_on_readback)
            monkeypatch.setattr(vs, "retired_floor", bad_presave_rf)
            out = g.retire_route(p3)
            assert presave_hits["n"] == 1, f"pre-save retired_floor call not hit for {bad_case!r}"

        assert out.applied is False and out.persisted is False
        assert save_calls["n"] == 0, f"save_retired_proof must not be called for bad_case={bad_case!r}"
        assert fp.read_bytes() == before_fence_bytes, f"fence store changed on bad_case={bad_case!r}"
        after_ver_json = json.loads(vp.read_text(encoding="utf-8"))
        for key in ("versions", "head_floors", "retired_floors", "recovery_floors", "fence_markers", "marker"):
            assert after_ver_json.get(key) == before_ver_json.get(key), (
                f"version store field {key!r} changed on bad_case={bad_case!r}"
            )
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") == p1
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


def test_mustfail_r1ab_1d_rollback_never_removes_landed_proof_or_drops_primary_on_stale_backup(
    tmp_path, monkeypatch, caplog
):
    """AB1d (MUST FAIL on r1aa, PASS on r1ab):
    Rollback durability invariant (defense-in-depth beyond pre-save validation):
    1. A proof that has already landed (`cur.version == on-disk floor`) MUST NEVER be removed
       or overwritten by `rollback_retired_proof()`.
    2. Even if an existing store already sits in the probe post-A1 state (`primary = P3 (v6)`,
       `backup = P1 (v2 < floor 4)`, `on-disk floor = 4`) and a retry of `retire_route(P3)` hits
       a failing `retire_head_floor`:
       - On r1aa: `rollback_retired_proof` drops BOTH `P3` and stale `P1`, leaving
         `load_retired_proofs() == {}` while floor stays 4 (`LANDED_PROOF_LOST == True`).
       - On r1ab: `rollback_retired_proof` drops ONLY stale `P1` (with WARNING) and keeps the
         current primary `P3` (`version 6 >= floor 4`), so `LANDED_PROOF_LOST == False` and
         direct retry heals cleanly once `retire_head_floor` recovers.
    3. Negative control (`floor == 0`, no backup): first-retirement rollback still removes the
       unlanded proof cleanly."""
    g, _public, _head, _vp, fp, vs, fs, p1, p2, p3 = _setup_r2_stale_p1_backup_landed_p2(tmp_path, monkeypatch)
    orig_retire = vs.retire_head_floor
    try:
        # 1. Landed proof (P2 v4 == floor 4) is NEVER removed by rollback, with or without stale backup
        assert vs.retired_floor("R2") == 4
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") == p1
        fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2, (
            "rollback must never remove a proof whose version == on-disk floor"
        )
        assert fs.load_retired_proofs_prev() == {}

        # Even with no backup, landed proof P2 (v4 == floor 4) stays intact
        fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2

        # 2. Pre-existing probe post-A1 state: primary=P3(v6), stale backup=P1(v2), floor=4
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["retired_proofs"]["R2"] = G._record_to_dict(p3)
        raw["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
        fp.write_text(json.dumps(raw), encoding="utf-8")

        monkeypatch.setattr(
            vs,
            "retire_head_floor",
            lambda r, v: (_ for _ in ()).throw(G.GateRefused("retire write fail")),
        )
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            out_retry = g.retire_route(p3)
        assert out_retry.applied is False and out_retry.persisted is False

        p_after = fs.load_retired_proofs().get("R2")
        floor_after = vs.retired_floor("R2")
        landed_proof_lost = floor_after >= 4 and (p_after is None or p_after.version < floor_after)
        assert landed_proof_lost is False, (
            f"rollback dropped primary on stale backup < floor! floor={floor_after}, primary={p_after}"
        )
        assert p_after == p3 and p_after != p1
        assert fs.load_retired_proofs_prev() == {}
        assert any("R2" in r.getMessage() and "2" in r.getMessage() and "4" in r.getMessage() for r in caplog.records)

        # Also check no-backup rollback when floor > 0 keeps current primary P3
        fs.rollback_retired_proof("R2", G.record_hash(p3), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p3

        # Direct healing retry succeeds cleanly without reconcile
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
        out_heal = g.retire_route(p3)
        assert out_heal.applied is True and out_heal.persisted is True
        assert fs.load_retired_proofs().get("R2") == p3
        assert fs.load_retired_proofs_prev() == {}
        assert vs.retired_floor("R2") == 6
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # 3. Negative control: floor == 0 with no backup STILL drops unlanded first-attempt proof
        raw0 = json.loads(fp.read_text(encoding="utf-8"))
        raw0["retired_proofs"]["R3"] = G._record_to_dict(
            rec(2, "retire", scope(routes=("R3",), acts=()), keys=(KEY_A, KEY_B), route="R3", rid="r1ab-1d-r3")
        )
        raw0["retired_proofs_prev"].pop("R3", None)
        fp.write_text(json.dumps(raw0), encoding="utf-8")
        r3_rec = fs.load_retired_proofs()["R3"]
        fs.rollback_retired_proof("R3", G.record_hash(r3_rec), min_restore_version=0)
        assert "R3" not in fs.load_retired_proofs()
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. AB2: close() vs _ensure_owner_lock() publication & concurrent close()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("store_kind", ["version_store", "fence_store"])
def test_mustfail_r1ab_2a_close_vs_ensure_owner_lock_publication_interleaving(
    tmp_path, monkeypatch, store_kind
):
    """AB2a (MUST FAIL on r1aa, PASS on r1ab):
    Controlled scheduling at the `_ensure_owner_lock()` publication boundary (after Thread A has
    passed its post-acquire `if self._closed:` check, before it writes `_owner_fd` and clears
    `_owner_acquiring`):
    - On r1aa: `close()` reads `_owner_fd` (None) BEFORE `_owner_acquiring`; when Thread A
      publishes `_owner_fd` and clears `_owner_acquiring` in between those two reads, `close()`
      takes the no-lock fast path and returns with a live flock still held (`already owned`).
    - On r1ab: `close()` checks `_owner_acquiring` FIRST, sees it is True, synchronizes on
      `_FORK_LOCK`, releases the published flock before returning, and a fresh handle acquires
      immediately while the closed handle stays referenced."""
    g1, _public, _head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target_path = vp if store_kind == "version_store" else fp
    base_cls = G.VersionStore if store_kind == "version_store" else G.FenceStore
    real_acquire = G._acquire_owner_lock

    acq_paused_at_publish = threading.Event()
    allow_acq_finish = threading.Event()
    acq_finished = threading.Event()
    close_tid_box = {"tid": None}

    class _ScheduledStore(base_cls):
        """Test-only subclass whose descriptors purely coordinate thread scheduling at the
        existing attribute reads/writes without altering any store logic."""

        @property
        def _owner_pid(self):
            return self.__dict__.get("_raw_owner_pid")

        @_owner_pid.setter
        def _owner_pid(self, val):
            # When the acquirer writes a non-None PID after passing `if self._closed:`,
            # pause so `close()` runs right at the publication boundary.
            if (
                val is not None
                and self.__dict__.get("_raw_owner_acquiring", False)
                and self.__dict__.get("_raw_owner_fd") is None
            ):
                acq_paused_at_publish.set()
                allow_acq_finish.wait(timeout=3.0)
            self.__dict__["_raw_owner_pid"] = val

        @property
        def _owner_fd(self):
            val = self.__dict__.get("_raw_owner_fd")
            # If close() checks `_owner_fd` BEFORE `_owner_acquiring` (the r1aa bug), let the
            # acquirer finish publishing `_owner_fd` and clearing `_owner_acquiring` right now.
            if (
                close_tid_box["tid"] == threading.get_ident()
                and val is None
                and self.__dict__.get("_raw_owner_acquiring", False)
            ):
                allow_acq_finish.set()
                acq_finished.wait(timeout=3.0)
            return val

        @_owner_fd.setter
        def _owner_fd(self, val):
            self.__dict__["_raw_owner_fd"] = val

        @property
        def _owner_acquiring(self):
            val = self.__dict__.get("_raw_owner_acquiring", False)
            # When close() checks `_owner_acquiring` FIRST (r1ab fix) and observes True,
            # let the acquirer proceed so close() synchronizes on _FORK_LOCK and releases fd.
            if close_tid_box["tid"] == threading.get_ident() and val is True:
                allow_acq_finish.set()
            return val

        @_owner_acquiring.setter
        def _owner_acquiring(self, val):
            self.__dict__["_raw_owner_acquiring"] = val

    # Construct degraded handle (_owner_fd is None)
    monkeypatch.setattr(
        G,
        "_acquire_owner_lock",
        lambda p, label: (_ for _ in ()).throw(G._OwnerLockIOError("simulated ctor fault")),
    )
    degraded = _ScheduledStore(path=target_path)
    assert degraded._owner_fd is None
    assert degraded.probe_error is not None
    monkeypatch.setattr(G, "_acquire_owner_lock", real_acquire)

    def run_lazy_op():
        try:
            if store_kind == "version_store":
                degraded.highest("R1")
            else:
                degraded.load_all()
        except Exception:
            pass
        finally:
            acq_finished.set()

    def run_close():
        close_tid_box["tid"] = threading.get_ident()
        degraded.close()

    t_acq = threading.Thread(target=run_lazy_op, daemon=True)
    t_close = threading.Thread(target=run_close, daemon=True)
    try:
        t_acq.start()
        assert acq_paused_at_publish.wait(timeout=2.0), "acquirer did not reach publication boundary"
        t_close.start()
        t_close.join(timeout=3.0)
        allow_acq_finish.set()
        t_acq.join(timeout=3.0)
    finally:
        allow_acq_finish.set()
        t_acq.join(timeout=3.0)
        t_close.join(timeout=3.0)

    assert not t_acq.is_alive() and not t_close.is_alive()
    assert degraded._closed is True
    assert degraded._owner_fd is None, f"close() returned with live _owner_fd={degraded._owner_fd}"
    assert degraded._owner_acquiring is False
    assert degraded._owner_releasing is False

    # Fresh handle on the same path MUST acquire immediately while `degraded` stays referenced
    fresh = base_cls(path=target_path)
    try:
        assert fresh.probe_error is None
        assert fresh._owner_fd is not None
    finally:
        fresh.close()

    # Keep `degraded` alive until after fresh handle acquired
    assert degraded._closed is True

    # Idle no-fd fast path must remain non-blocking while _FORK_LOCK is held by another thread
    gc.collect()
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.1)
    held = threading.Event()
    release = threading.Event()

    def hold_fork_lock():
        with G._FORK_LOCK:
            held.set()
            release.wait(timeout=3.0)

    holder = threading.Thread(target=hold_fork_lock, daemon=True)
    holder.start()
    assert held.wait(timeout=2.0)
    try:
        h_close = base_cls(path=target_path)
        t0 = time.monotonic()
        h_close.close()
        assert time.monotonic() - t0 < 1.0

        h_del = base_cls(path=target_path)
        t1 = time.monotonic()
        del h_del
        gc.collect()
        assert time.monotonic() - t1 < 1.0
    finally:
        release.set()
        holder.join(timeout=3.0)
    assert not holder.is_alive()


@pytest.mark.parametrize("store_kind", ["version_store", "fence_store"])
def test_mustfail_r1ab_2b_concurrent_close_waits_until_flock_released(
    tmp_path, monkeypatch, store_kind
):
    """AB2b (MUST FAIL on r1aa, PASS on r1ab):
    When Thread 1's `close()` has cleared `_owner_fd = None` and is still inside
    `_release_owner_lock()`, a concurrent Thread 2 `close()` MUST wait for the kernel flock
    release before returning:
    - On r1aa: Thread 2 observes `_owner_fd is None and not _owner_acquiring`, takes the fast
      path, and returns while Thread 1 still holds the flock.
    - On r1ab: Thread 2 observes `_owner_releasing is True`, synchronizes on `_FORK_LOCK`, and
      returns only after the kernel flock is released."""
    g1, _public, _head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target_path = vp if store_kind == "version_store" else fp
    base_cls = G.VersionStore if store_kind == "version_store" else G.FenceStore
    handle = base_cls(path=target_path)
    assert handle._owner_fd is not None

    real_release = G._release_owner_lock_closer
    in_release = threading.Event()
    allow_release = threading.Event()
    t2_returned = threading.Event()

    def paused_release(closer, owner_pid=None):
        in_release.set()
        allow_release.wait(timeout=3.0)
        return real_release(closer, owner_pid)

    monkeypatch.setattr(G, "_release_owner_lock_closer", paused_release)

    t1 = threading.Thread(target=handle.close, daemon=True)

    def run_t2():
        handle.close()
        t2_returned.set()

    t2 = threading.Thread(target=run_t2, daemon=True)
    try:
        t1.start()
        assert in_release.wait(timeout=2.0), "first close() did not reach _release_owner_lock_closer"
        t2.start()
        # Give Thread 2 time to hit the fast-path check; on r1ab it MUST NOT return yet!
        returned_early = t2_returned.wait(timeout=0.15)
        allow_release.set()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
    finally:
        allow_release.set()
        if t1.ident is not None:
            t1.join(timeout=3.0)
        if t2.ident is not None:
            t2.join(timeout=3.0)
        monkeypatch.setattr(G, "_release_owner_lock_closer", real_release)

    assert not t1.is_alive() and not t2.is_alive()
    assert returned_early is False, "concurrent close() returned while flock release was still in flight"
    assert t2_returned.is_set() is True

    fresh = base_cls(path=target_path)
    try:
        assert fresh.probe_error is None
        assert fresh._owner_fd is not None
    finally:
        fresh.close()


# ---------------------------------------------------------------------------
# 3. AB3 (L1): raw custom GateRefused sanitized at all 5 sites
# ---------------------------------------------------------------------------


def test_mustfail_r1ab_3_l1_raw_gaterefused_sanitized_at_all_five_sites(tmp_path, monkeypatch):
    """AB3 (MUST FAIL on r1aa, PASS on r1ab):
    All 5 remaining raw `GateRefused` interpolation sites (`_fence_fresh` `check_readable` and
    `_bind_and_check_store_markers` version/fence branches, `reconcile(None)` retired-route
    classification `_all_retired_floors` and per-route `highest`, and `_store_fresh` `highest`)
    must strip filesystem paths from custom `GateRefused` messages while keeping fail-closed
    behaviour and pathless built-in messages intact."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        # Site 1: _fence_fresh -> fence_store.check_readable()
        s1 = "secret_l1_site1_check_readable"
        orig_cr = fs.check_readable
        monkeypatch.setattr(
            fs,
            "check_readable",
            lambda: (_ for _ in ()).throw(G.GateRefused(f"local fence store read failed: /{s1}/dir/{fp.name}")),
        )
        dec1 = g.authorize("R1", "pay", amount=10)
        assert dec1.allow is False
        assert s1 not in dec1.reason, f"site 1 leaked sentinel: {dec1.reason!r}"
        assert fp.name in dec1.reason
        _assert_literal_six_exits_open(g, "R1")
        monkeypatch.setattr(fs, "check_readable", orig_cr)

        # Site 2a: _fence_fresh -> _bind_and_check_store_markers (version store branch)
        s2v = "secret_l1_site2_marker_ver"
        orig_bind = g._bind_and_check_store_markers
        monkeypatch.setattr(
            g,
            "_bind_and_check_store_markers",
            lambda bind=False: (_ for _ in ()).throw(
                G.GateRefused(f"version store read failed: /{s2v}/dir/{vp.name}")
            ),
        )
        dec2v = g.authorize("R1", "pay", amount=10)
        assert dec2v.allow is False
        assert "the version store cannot be read" in dec2v.reason
        assert s2v not in dec2v.reason, f"site 2 (version) leaked sentinel: {dec2v.reason!r}"
        assert vp.name in dec2v.reason

        # Site 2b: _fence_fresh -> _bind_and_check_store_markers (fence store branch)
        s2f = "secret_l1_site2_marker_fence"
        monkeypatch.setattr(
            g,
            "_bind_and_check_store_markers",
            lambda bind=False: (_ for _ in ()).throw(
                G.GateRefused(f"local fence store probe failed: /{s2f}/dir/{fp.name}")
            ),
        )
        dec2f = g.authorize("R1", "pay", amount=10)
        assert dec2f.allow is False
        assert "the local fence store cannot be read" in dec2f.reason
        assert s2f not in dec2f.reason, f"site 2 (fence) leaked sentinel: {dec2f.reason!r}"
        assert fp.name in dec2f.reason
        monkeypatch.setattr(g, "_bind_and_check_store_markers", orig_bind)

        # Site 3: reconcile(None) -> _all_retired_floors()
        s3 = "secret_l1_site3_reconcile_retired_snap"
        orig_rfs = vs.retired_floors_snapshot
        monkeypatch.setattr(
            vs,
            "retired_floors_snapshot",
            lambda: (_ for _ in ()).throw(G.GateRefused(f"version store read failed: /{s3}/dir/{vp.name}")),
        )
        out3 = g.reconcile(None)
        assert out3.applied is False
        assert "unreadable while classifying retired routes" in out3.reason
        assert s3 not in out3.reason, f"site 3 leaked sentinel: {out3.reason!r}"
        assert vp.name in out3.reason
        monkeypatch.setattr(vs, "retired_floors_snapshot", orig_rfs)

        # Site 4: reconcile(None) -> versions.highest(r) on a retired route
        p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l1-p1")
        public.publish(p1)
        assert g.retire_route(p1).applied is True
        head.rv.pop("R2", None)
        head.fh.pop("R2", None)

        s4 = "secret_l1_site4_reconcile_highest"
        orig_hi = vs.highest
        monkeypatch.setattr(
            vs,
            "highest",
            lambda r: (
                (_ for _ in ()).throw(G.GateRefused(f"version store read failed: /{s4}/dir/{vp.name}"))
                if r == "R2"
                else orig_hi(r)
            ),
        )
        out4 = g.reconcile(None)
        assert out4.applied is False
        assert "unreadable while classifying retired routes" in out4.reason
        assert s4 not in out4.reason, f"site 4 leaked sentinel: {out4.reason!r}"
        assert vp.name in out4.reason
        monkeypatch.setattr(vs, "highest", orig_hi)
        assert g.reconcile(None).applied is True

        # Site 5: _store_fresh -> versions.highest(route_id)
        # Call #1 to versions.highest("R1") is inside _head_binding_problem; call #2 hits _store_fresh directly.
        s5 = "secret_l1_site5_store_fresh"
        hi_calls = {"n": 0}

        def fail_on_store_fresh(r):
            hi_calls["n"] += 1
            if hi_calls["n"] >= 2:
                raise G.GateRefused(f"version store read failed: /{s5}/dir/{vp.name}")
            return orig_hi(r)

        monkeypatch.setattr(vs, "highest", fail_on_store_fresh)
        dec5 = g.authorize("R1", "pay", amount=10)
        assert hi_calls["n"] == 2, f"expected _store_fresh to be reached on call #2; got {hi_calls['n']}"
        assert dec5.allow is False
        assert "the version store cannot be read" in dec5.reason
        assert s5 not in dec5.reason, f"site 5 leaked sentinel: {dec5.reason!r}"
        assert vp.name in dec5.reason
        _assert_literal_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. AB4 (L2): save_retired_proof backs up eligible prev when version >= floor
# ---------------------------------------------------------------------------


def test_mustfail_r1ab_4_save_retired_proof_backs_up_above_floor_prev(tmp_path):
    """AB4 (MUST FAIL on r1aa, PASS on r1ab):
    `FenceStore.save_retired_proof(..., min_backup_version=floor)` must preserve any eligible
    prior primary (`prev.version >= floor`) in `retired_proofs_prev`, both when no backup exists
    and when replacing a stale below-floor backup, while still dropping/refusing below-floor
    entries (`prev.version < floor`)."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p0 = rec(1, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l2-p0")
        p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l2-p1")
        p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l2-p2")
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l2-p3")
        p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-l2-p4")

        # Case A: floor=0, no existing backup, prev=p1 (v2 > 0) -> p1 MUST be backed up
        fs.save_retired_proof(p1, verified_spent=(), min_backup_version=0)
        assert fs.load_retired_proofs().get("R2") == p1
        assert fs.load_retired_proofs_prev() == {}

        fs.save_retired_proof(p2, verified_spent=(), min_backup_version=0)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") == p1, (
            "unlanded above-floor prev (v2 >= floor 0) must be backed up in retired_proofs_prev"
        )

        # Case B: floor=2, stale backup=p0 (v1 < 2), prev=p2 (v4 > 2) -> stale p0 replaced by p2
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["retired_proofs_prev"] = {"R2": G._record_to_dict(p0)}
        fp.write_text(json.dumps(raw), encoding="utf-8")

        fs.save_retired_proof(p3, verified_spent=(), min_backup_version=2)
        assert fs.load_retired_proofs().get("R2") == p3
        assert fs.load_retired_proofs_prev().get("R2") == p2, (
            "above-floor prev (v4 >= floor 2) must replace stale below-floor backup (v1 < 2)"
        )

        # Case C (negative): floor=7, stale backup=p0 (v1 < 7), prev=p3 (v6 < 7) -> stale dropped, no backup
        raw2 = json.loads(fp.read_text(encoding="utf-8"))
        raw2["retired_proofs_prev"] = {"R2": G._record_to_dict(p0)}
        fp.write_text(json.dumps(raw2), encoding="utf-8")

        fs.save_retired_proof(p4, verified_spent=(), min_backup_version=7)
        assert fs.load_retired_proofs().get("R2") == p4
        assert fs.load_retired_proofs_prev() == {}, (
            "below-floor prev (v6 < floor 7) must NOT be backed up and stale backup must be dropped"
        )
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Control: same-version idempotent-convergence read error fails closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fault_method", ["retired_floor", "highest"])
def test_control_r1ab_5_idempotent_convergence_read_error_fails_closed(
    tmp_path, monkeypatch, fault_method
):
    """Control (passes on both r1aa and r1ab2):
    During same-version idempotent convergence (`record.version == local_floor`), an exception
    raised by `versions.retired_floor()` or `versions.highest()` inside the convergence check
    MUST fail closed (refuse convergence, never reach `save_retired_proof()`, preserve landed
    proof and floor, keep all 6 exits open), and direct retry MUST converge once reads recover."""
    g, public, _head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ab-c5-p1")
    public.publish(p1)
    assert g.retire_route(p1).applied is True
    assert vs.retired_floor("R2") == 2
    assert fs.load_retired_proofs().get("R2") == p1

    orig_rf = vs.retired_floor
    orig_hi = vs.highest
    orig_save = fs.save_retired_proof
    orig_obs_pub = g._observed_public_floor
    save_calls = {"n": 0}
    state = {"armed": False, "triggered": 0}

    def arm_after_floor_reads(route_id):
        res = orig_obs_pub(route_id)
        if route_id == "R2":
            state["armed"] = True
        return res

    def spy_save(*a, **kw):
        save_calls["n"] += 1
        return orig_save(*a, **kw)

    def faulty_rf(route_id):
        if state["armed"]:
            state["armed"] = False
            state["triggered"] += 1
            raise G.GateRefused("simulated convergence retired_floor error")
        return orig_rf(route_id)

    def faulty_hi(route_id):
        if state["armed"]:
            state["armed"] = False
            state["triggered"] += 1
            raise G.GateRefused("simulated convergence highest error")
        return orig_hi(route_id)

    try:
        monkeypatch.setattr(g, "_observed_public_floor", arm_after_floor_reads)
        monkeypatch.setattr(fs, "save_retired_proof", spy_save)
        if fault_method == "retired_floor":
            monkeypatch.setattr(vs, "retired_floor", faulty_rf)
        else:
            monkeypatch.setattr(vs, "highest", faulty_hi)

        out = g.retire_route(p1)
        assert state["triggered"] == 1, f"convergence {fault_method} fault was not triggered"
        assert out.applied is False
        assert "strictly above" in out.reason
        assert save_calls["n"] == 0, "save_retired_proof must not be called on failed convergence"
        assert orig_rf("R2") == 2
        assert fs.load_retired_proofs().get("R2") == p1
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # Direct retry once read recovers converges cleanly
        monkeypatch.setattr(g, "_observed_public_floor", orig_obs_pub)
        monkeypatch.setattr(vs, "retired_floor", orig_rf)
        monkeypatch.setattr(vs, "highest", orig_hi)
        out_ok = g.retire_route(p1)
        assert out_ok.applied is True and out_ok.persisted is True
        assert orig_rf("R2") == 2
        assert fs.load_retired_proofs().get("R2") == p1
    finally:
        monkeypatch.undo()
        _close_if_supported(g)
