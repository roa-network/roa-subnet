"""Core round r1aa regression & must-fail tests.

Every `test_mustfail_r1aa_*` test MUST FAIL on `r1z` for its exact behavioural defect and PASS on `r1aa`.
Every `test_control_r1aa_*` control MUST PASS on both `r1z` and `r1aa` (exercising defense-in-depth).

Items covered:
 1. AA1 (single-owner fd close on `os.fdopen` failure):
    - 1a: `_atomic_write_json()` passes `closefd=False` and closes the `mkstemp` fd in one place
      so a post-adoption `os.fdopen` failure never double-closes an unrelated reused fd.
    - 1b: `FenceStore.compact_stop_journal()` likewise never double-closes an unrelated reused fd.
 2. AA2 (race-free `close()` / `__del__()` vs lazy `_ensure_owner_lock()`):
    - Concurrent `close()` while `_ensure_owner_lock()` is in flight synchronizes with acquisition,
      releases the owner flock before returning, leaves `_owner_fd is None`, and lets a fresh handle
      acquire ownership immediately without blocking at-fork when no acquisition is in flight.
 3. AA3 (`save_retired_proof` stale-backup replacement + rollback drop warning):
    - 3a: `save_retired_proof()` replaces a stale below-floor backup with the landed prior primary
      so a subsequent rollback preserves the landed proof instead of losing it.
    - 3b: `rollback_retired_proof()` logs a `WARNING` (route + integer versions only) when dropping
      a stale below-floor `retired_proofs_prev` backup or explicit `previous`.
 4. AA4 (sanitizing remaining raw exception sites + explicit `store_kind`):
    - 4a: `_record_floor_write_error()` uses explicit `store_kind` instead of `"fence" in context`.
    - 4b: `_public_floor_fresh()` sanitizes raw `OSError` sentinel paths in `authorize().reason`.
    - 4c: `_head_route_version_if_fresh()` sanitizes raw `OSError` sentinel paths in `submit().reason`.
    - 4d: `_capture_public_recovery_floors()` sanitizes all three startup warning log sites.
    - 4e: `_persist_fence_with_prune()`, `reconcile()` `append_reconcile_log`, and `_load_fence_store()`
      sanitize sentinel paths stored in `_fence_error` and returned in `Outcome.reason`.
    - 4f: `retire_route()` and `recover_version_store()` sanitize adapter `OSError` sentinel paths.
 5. AA5 (defense-in-depth control):
    - Isolates the `and self._enforcer_set is not None` clause on file-backed no-FenceStore
      `retire_route()` convergence.
"""

from __future__ import annotations

import errno
import gc
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import (
    KEY_A,
    KEY_B,
    NOW,
    _verify,
    rec,
    scope,
)
from tests.test_core_r1o_fixes import _R1oPublic
from tests.test_core_r1s_fixes import _FaultHead, _setup_open_r1_r2
from tests.test_core_r1w_fixes import _close_if_supported
from tests.test_core_r1x_fixes import _assert_literal_six_exits_open


# ---------------------------------------------------------------------------
# 1. AA1: no double-close of reused unrelated fd on os.fdopen post-adoption failure
# ---------------------------------------------------------------------------


def test_mustfail_r1aa_1a_atomic_write_json_no_double_close_on_fdopen_post_adoption_error(
    tmp_path, monkeypatch
):
    """AA1a (MUST FAIL on r1z, PASS on r1aa):
    When `os.fdopen` fails AFTER constructing FileIO (simulated via real CPython `os.fdopen`
    with an unknown encoding while honoring the caller's `closefd` argument), an unrelated file
    opened immediately afterward must stay open and never be closed by `_atomic_write_json`."""
    target = tmp_path / "atomic_post_adopt.json"
    sentinel_file = tmp_path / "unrelated_sentinel.lock"
    real_mkstemp = tempfile.mkstemp
    real_fdopen = os.fdopen
    captured: dict[str, object] = {}

    def spy_mkstemp(*a, **kw):
        fd, name = real_mkstemp(*a, **kw)
        captured["fd"] = fd
        captured["tmp"] = name
        return fd, name

    def spy_fdopen(fd, *a, **kw):
        if fd == captured.get("fd"):
            try:
                return real_fdopen(fd, "w", encoding="bogus-encoding-r1aa", closefd=kw.get("closefd", True))
            except LookupError:
                sfd = os.open(str(sentinel_file), os.O_CREAT | os.O_RDWR, 0o600)
                st = os.fstat(sfd)
                captured["sentinel_fd"] = sfd
                captured["sentinel_id"] = (st.st_dev, st.st_ino)
                raise
        return real_fdopen(fd, *a, **kw)

    monkeypatch.setattr(tempfile, "mkstemp", spy_mkstemp)
    monkeypatch.setattr(os, "fdopen", spy_fdopen)

    try:
        with pytest.raises(G.GateRefused):
            G._atomic_write_json(target, {"ok": True})

        sfd = captured["sentinel_fd"]
        assert isinstance(sfd, int)
        # Behavioural check: unrelated sentinel fd MUST still be open and refer to the same file
        st_after = os.fstat(sfd)
        assert (st_after.st_dev, st_after.st_ino) == captured["sentinel_id"]

        orig_fd = captured["fd"]
        assert isinstance(orig_fd, int)
        assert orig_fd != sfd, "single-owner fd must stay open through failed fdopen so sfd cannot collide"
        with pytest.raises(OSError) as e_info:
            os.fstat(orig_fd)
        assert e_info.value.errno == errno.EBADF
        assert not os.path.lexists(str(captured["tmp"]))
    finally:
        sfd_cleanup = captured.get("sentinel_fd")
        if isinstance(sfd_cleanup, int):
            try:
                os.close(sfd_cleanup)
            except OSError:
                pass


def test_mustfail_r1aa_1b_compact_stop_journal_no_double_close_on_fdopen_post_adoption_error(
    tmp_path, monkeypatch
):
    """AA1b (MUST FAIL on r1z, PASS on r1aa):
    Same post-adoption `os.fdopen` failure + unrelated fd reuse check inside
    `FenceStore.compact_stop_journal()`."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    sentinel_file = tmp_path / "unrelated_journal_sentinel.lock"

    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1aa1b-s1")
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1aa1b-s2")
    assert g.submit(stop1).persisted is True
    assert fs.append_stop_journal(stop1, base_known=True) is True
    assert fs.append_stop_journal(stop2, base_known=True) is True
    before_journal = jpath.read_bytes()

    real_mkstemp = tempfile.mkstemp
    real_fdopen = os.fdopen
    captured: dict[str, object] = {}

    def spy_mkstemp(*a, **kw):
        fd, name = real_mkstemp(*a, **kw)
        captured["fd"] = fd
        captured["tmp"] = name
        return fd, name

    def spy_fdopen(fd, *a, **kw):
        if fd == captured.get("fd"):
            try:
                return real_fdopen(fd, "w", encoding="bogus-encoding-r1aa", closefd=kw.get("closefd", True))
            except LookupError:
                sfd = os.open(str(sentinel_file), os.O_CREAT | os.O_RDWR, 0o600)
                st = os.fstat(sfd)
                captured["sentinel_fd"] = sfd
                captured["sentinel_id"] = (st.st_dev, st.st_ino)
                raise
        return real_fdopen(fd, *a, **kw)

    monkeypatch.setattr(tempfile, "mkstemp", spy_mkstemp)
    monkeypatch.setattr(os, "fdopen", spy_fdopen)

    try:
        with pytest.raises(G.GateRefused):
            fs.compact_stop_journal(verified_spent_by_route={})

        sfd = captured["sentinel_fd"]
        assert isinstance(sfd, int)
        st_after = os.fstat(sfd)
        assert (st_after.st_dev, st_after.st_ino) == captured["sentinel_id"]

        orig_fd = captured["fd"]
        assert isinstance(orig_fd, int)
        assert orig_fd != sfd
        with pytest.raises(OSError) as e_info:
            os.fstat(orig_fd)
        assert e_info.value.errno == errno.EBADF
        assert not os.path.lexists(str(captured["tmp"]))
        assert jpath.read_bytes() == before_journal
    finally:
        sfd_cleanup = captured.get("sentinel_fd")
        if isinstance(sfd_cleanup, int):
            try:
                os.close(sfd_cleanup)
            except OSError:
                pass
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. AA2: race-free close() / __del__() vs lazy _ensure_owner_lock()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("store_kind", ["version_store", "fence_store"])
def test_mustfail_r1aa_2_close_race_with_inflight_ensure_owner_lock(tmp_path, monkeypatch, store_kind):
    """AA2 (MUST FAIL on r1z, PASS on r1aa):
    When a degraded handle (`_owner_fd is None`) has a lazy `_ensure_owner_lock()` in flight
    on Thread A and Thread B calls `close()`:
    - On r1z: `close()` skips `_FORK_LOCK`, returns immediately, and Thread A publishes a live
      flock on the closed handle, causing a fresh handle to fail with `'already owned'`.
    - On r1aa: `close()` synchronizes with the in-flight acquisition, Thread A releases the fd
      immediately upon seeing `_closed`, `_owner_fd` stays `None`, and a fresh handle acquires
      ownership immediately while the closed handle remains referenced.
    Also verifies no-fd `close()` and `__del__()` do not block when `_FORK_LOCK` is held by
    an unrelated thread with no acquisition in flight on that handle."""
    g1, _public, _head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target_path = vp if store_kind == "version_store" else fp
    real_acquire = G._acquire_owner_lock

    # Construct a degraded handle with _owner_fd is None
    monkeypatch.setattr(
        G,
        "_acquire_owner_lock",
        lambda p, label: (_ for _ in ()).throw(G._OwnerLockIOError("simulated ctor lock fault")),
    )
    degraded = G.VersionStore(path=vp) if store_kind == "version_store" else G.FenceStore(path=fp)
    assert degraded._owner_fd is None
    assert degraded.probe_error is not None

    entered = threading.Event()
    proceed = threading.Event()
    op_errors: list[Exception] = []

    def paused_acquire(path, label):
        fd = real_acquire(path, label)
        entered.set()
        proceed.wait(timeout=3.0)
        return fd

    monkeypatch.setattr(G, "_acquire_owner_lock", paused_acquire)

    def run_lazy_op():
        try:
            if store_kind == "version_store":
                degraded.highest("R1")
            else:
                degraded.load_all()
        except Exception as exc:  # noqa: BLE001
            op_errors.append(exc)

    def run_close():
        degraded.close()

    t_op = threading.Thread(target=run_lazy_op, daemon=True)
    t_close = threading.Thread(target=run_close, daemon=True)
    try:
        t_op.start()
        assert entered.wait(timeout=2.0), "lazy op did not enter _acquire_owner_lock"
        t_close.start()
        deadline = time.monotonic() + 2.0
        while not degraded._closed and time.monotonic() < deadline:
            time.sleep(0.005)
        assert degraded._closed is True
        proceed.set()
        t_op.join(timeout=3.0)
        t_close.join(timeout=3.0)
    finally:
        proceed.set()
        t_op.join(timeout=3.0)
        t_close.join(timeout=3.0)
        monkeypatch.setattr(G, "_acquire_owner_lock", real_acquire)

    assert not t_op.is_alive() and not t_close.is_alive()
    # Closed handle MUST NOT hold a live owner fd
    assert degraded._owner_fd is None, f"closed handle still holds live _owner_fd={degraded._owner_fd}"
    assert getattr(degraded, "_owner_acquiring", False) is False
    assert any(isinstance(e, G.GateRefused) and "closed" in str(e) for e in op_errors), (
        f"expected closed-handle GateRefused from in-flight op; got {op_errors}"
    )

    # Fresh handle on the same path MUST acquire cleanly while `degraded` is still referenced
    fresh = G.VersionStore(path=vp) if store_kind == "version_store" else G.FenceStore(path=fp)
    try:
        assert fresh.probe_error is None
        assert fresh._owner_fd is not None
    finally:
        fresh.close()

    # Non-blocking at-fork check: when _FORK_LOCK is held by another thread and NO acquisition is
    # in flight on a degraded handle, both close() and __del__() return immediately.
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
        h_close = G.VersionStore(path=target_path) if store_kind == "version_store" else G.FenceStore(path=target_path)
        t0 = time.monotonic()
        h_close.close()
        assert time.monotonic() - t0 < 1.0

        h_del = G.VersionStore(path=target_path) if store_kind == "version_store" else G.FenceStore(path=target_path)
        t1 = time.monotonic()
        del h_del
        gc.collect()
        assert time.monotonic() - t1 < 1.0
    finally:
        release.set()
        holder.join(timeout=3.0)
    assert not holder.is_alive()
    # Keep `degraded` alive until the end so GC could not have freed its fd early
    assert degraded._closed is True


# ---------------------------------------------------------------------------
# 3. AA3: save_retired_proof replaces stale backup + rollback warns on drop
# ---------------------------------------------------------------------------


def test_mustfail_r1aa_3a_save_retired_proof_replaces_stale_backup_preserving_landed_proof(
    tmp_path, monkeypatch
):
    """AA3a (MUST FAIL on r1z, PASS on r1aa):
    1. Retire R2 at v2 (P1) cleanly -> floor=2, primary=P1, backup={}.
    2. Reopen R2 at v3 cleanly.
    3. Retire R2 at v4 (P2) while `clear_retired_proof_prev` faults -> floor=4 lands,
       primary=P2, stale backup=P1 (v2) remains.
    4. Reconcile clears latch; reopen R2 at v5 while stale backup P1 remains.
    5. Attempt 1 of P3 (v6): `save_retired_proof` replaces stale P1 (v2 < floor 4) with landed
       P2 (v4 == floor 4); both `retire_head_floor` and `retired_floor` fault.
    6. Attempt 2 of P3 (v6): `retired_floor` heals (4 < 6), `retire_head_floor` faults pre-replace
       -> rollback restores landed P2 (v4) instead of dropping R2!
       - On r1z: P2 is lost (`'R2' not in load_retired_proofs()`).
       - On r1aa: `load_retired_proofs()['R2'] == p2`, `retired_proofs_prev == {}`, floor=4."""
    g, public, head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3a-p1")
    public.publish(p1)
    assert g.retire_route(p1).applied is True

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3a-v3")
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3a-p2")
    public.publish(p2)
    orig_clear_prev = fs.clear_retired_proof_prev
    monkeypatch.setattr(
        fs,
        "clear_retired_proof_prev",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EIO, "io", os.fspath(fp))),
    )
    out_p2 = g.retire_route(p2)
    assert out_p2.applied is False and out_p2.persisted is False
    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs()["R2"] == p2
    assert fs.load_retired_proofs_prev()["R2"] == p1
    monkeypatch.setattr(fs, "clear_retired_proof_prev", orig_clear_prev)

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3a-v5")
    public.publish(open_v5)
    assert g.submit(open_v5).applied is True
    head.rv["R2"] = 5
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3a-p3")
    public.publish(p3)
    orig_retire = vs.retire_head_floor
    orig_ret_floor = vs.retired_floor
    orig_save_ret = fs.save_retired_proof

    monkeypatch.setattr(vs, "retire_head_floor", lambda r, v: (_ for _ in ()).throw(G.GateRefused("write fault")))
    fail_rb = {"on": False}

    def flaky_rf(route_id: str) -> int:
        if fail_rb["on"]:
            raise G.GateRefused("simulated readback fault")
        return orig_ret_floor(route_id)

    def arm_rb(record, **kw):
        res = orig_save_ret(record, **kw)
        fail_rb["on"] = True
        return res

    monkeypatch.setattr(vs, "retired_floor", flaky_rf)
    monkeypatch.setattr(fs, "save_retired_proof", arm_rb)
    assert g.retire_route(p3).applied is False

    fail_rb["on"] = False
    monkeypatch.setattr(fs, "save_retired_proof", orig_save_ret)
    out_rb = g.retire_route(p3)
    assert out_rb.applied is False and out_rb.persisted is False

    # Behavioural assertion: landed P2 (v4) MUST be restored (never lost to stale P1)!
    proofs = fs.load_retired_proofs()
    assert proofs.get("R2") == p2, f"landed proof P2 (v4) must survive rollback; got {proofs}"
    assert fs.load_retired_proofs_prev() == {}
    assert vs.retired_floor("R2") == 4
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Direct Attempt 3 heals without reconcile
    monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
    out_heal = g.retire_route(p3)
    assert out_heal.applied is True and out_heal.persisted is True
    assert fs.load_retired_proofs()["R2"] == p3
    assert vs.retired_floor("R2") == 6
    _close_if_supported(g)


def test_mustfail_r1aa_3b_rollback_logs_warning_when_dropping_stale_backup(tmp_path, caplog):
    """AA3b (MUST FAIL on r1z, PASS on r1aa):
    When `rollback_retired_proof()` drops a stale below-floor backup or explicit `previous`,
    it MUST emit a `WARNING` naming the route and integer versions (no path/payload)."""
    g, public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3b-p1")
    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa3b-p3")
    public.publish(p1)
    assert g.retire_route(p1).applied is True

    # Case 1: stale backup in retired_proofs_prev dropped
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw["retired_proofs"]["R2"] = G._record_to_dict(p3)
    raw["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
    fp.write_text(json.dumps(raw), encoding="utf-8")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        fs.rollback_retired_proof("R2", G.record_hash(p3), min_restore_version=4)

    assert fs.load_retired_proofs().get("R2") == p3 and fs.load_retired_proofs().get("R2") != p1
    assert fs.load_retired_proofs_prev() == {}
    msgs1 = [r.getMessage() for r in caplog.records]
    assert any("R2" in m and "2" in m and "4" in m for m in msgs1), (
        f"expected warning log on dropped stale backup; got {msgs1}"
    )

    # Case 2: stale explicit previous dropped (current primary p3 kept)
    raw2 = json.loads(fp.read_text(encoding="utf-8"))
    raw2["retired_proofs"]["R2"] = G._record_to_dict(p3)
    raw2["retired_proofs_prev"] = {}
    fp.write_text(json.dumps(raw2), encoding="utf-8")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        fs.rollback_retired_proof("R2", G.record_hash(p3), previous=p1, min_restore_version=4)

    assert fs.load_retired_proofs().get("R2") == p3 and fs.load_retired_proofs().get("R2") != p1
    msgs2 = [r.getMessage() for r in caplog.records]
    assert any("R2" in m and "2" in m and "4" in m for m in msgs2), (
        f"expected warning log on dropped stale previous; got {msgs2}"
    )
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. AA4: sanitize remaining raw exception sites + explicit store_kind
# ---------------------------------------------------------------------------


def test_mustfail_r1aa_4a_record_floor_write_error_explicit_store_kind_no_substring_heuristic(tmp_path):
    """AA4a (MUST FAIL on r1z, PASS on r1aa):
    `_record_floor_write_error()` must use an explicit `store_kind` discriminator instead of
    the `"fence" in context` substring heuristic, so a VersionStore context containing the
    substring `"fence"` still attributes the error to the VersionStore basename."""
    sentinel = "secret_store_kind_r1aa_4a"
    g, _public, _head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    assert vp.name != fp.name

    msg_ver = g._record_floor_write_error(
        "fence_like_version_op",
        OSError(errno.EIO, "io", f"/{sentinel}/private/{vp.name}"),
    )
    assert sentinel not in msg_ver
    assert vp.name in msg_ver and fp.name not in msg_ver, (
        f"default version store_kind must label with VersionStore basename {vp.name!r}, got {msg_ver!r}"
    )

    msg_fence = g._record_floor_write_error(
        "durability_barrier_op",
        OSError(errno.EIO, "io", f"/{sentinel}/private/{fp.name}"),
        store_kind="fence",
    )
    assert sentinel not in msg_fence
    assert fp.name in msg_fence and vp.name not in msg_fence
    _close_if_supported(g)


def test_mustfail_r1aa_4b_public_floor_fresh_sanitizes_raw_exception(tmp_path, monkeypatch):
    """AA4b (MUST FAIL on r1z, PASS on r1aa):
    `_public_floor_fresh()` must route exceptions through `_format_safe_io_error` so sentinel
    paths never leak into `authorize().reason`."""
    sentinel = "secret_pubfloor_r1aa_4b"
    g, _public, _head, vp, _fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    monkeypatch.setattr(
        vs,
        "public_floor",
        lambda r: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{sentinel}/dir/{vp.name}")),
    )

    dec = g.authorize("R1", "pay", amount=10)
    assert dec.allow is False
    assert sentinel not in dec.reason, f"authorize() leaked sentinel path: {dec.reason!r}"
    assert "own-node public record floor check failed" in dec.reason
    assert "errno=EIO" in dec.reason and vp.name in dec.reason
    _assert_literal_six_exits_open(g, "R1")
    monkeypatch.undo()
    _close_if_supported(g)


def test_mustfail_r1aa_4c_head_route_version_if_fresh_sanitizes_raw_exception(tmp_path, monkeypatch):
    """AA4c (MUST FAIL on r1z, PASS on r1aa):
    `_head_route_version_if_fresh()` must route exceptions through `_format_safe_io_error` so
    sentinel paths never leak into `submit().reason`."""
    sentinel = "secret_headver_r1aa_4c"
    g, public, _head, vp, _fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1aa4c-v2")
    public.publish(r1_v2)

    monkeypatch.setattr(
        vs,
        "head_floor",
        lambda r: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{sentinel}/dir/{vp.name}")),
    )

    out = g.submit(r1_v2)
    assert out.applied is False
    assert sentinel not in out.reason, f"submit() leaked sentinel path: {out.reason!r}"
    assert "errno=EIO" in out.reason and vp.name in out.reason
    _assert_literal_six_exits_open(g, "R1")
    monkeypatch.undo()
    _close_if_supported(g)


def test_mustfail_r1aa_4d_startup_public_floor_warnings_sanitize_raw_exception(
    tmp_path, monkeypatch, caplog
):
    """AA4d (MUST FAIL on r1z, PASS on r1aa):
    All three startup warning log sites in `_capture_public_recovery_floors()` must route
    exceptions through `_format_safe_io_error` so sentinel paths never appear in logs."""
    sentinel_bulk = "secret_startup_bulk_r1aa_4d"
    sentinel_hf = "secret_startup_hf_r1aa_4d"
    sentinel_pr = "secret_startup_perroute_r1aa_4d"

    # Case 1: bulk public read raises sentinel OSError (via vs2.public_floors_snapshot inside _read_public_versions_bulk)
    g1, public, head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    monkeypatch.setattr(
        vs2,
        "public_floors_snapshot",
        lambda: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{sentinel_bulk}/pub.db")),
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g2 = G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
            verify=_verify,
            versions=vs2,
            fence_store=fs2,
            head=head,
            public_records=public,
            clock=lambda: NOW,
            require_reconcile=False,
            enforcer_set=("e1",),
            enforcer_id="e1",
        )
    msgs_bulk = [r.getMessage() for r in caplog.records]
    assert msgs_bulk
    assert all(sentinel_bulk not in m for m in msgs_bulk), f"bulk startup warning leaked sentinel: {msgs_bulk}"
    assert any("errno=EIO" in m for m in msgs_bulk)
    monkeypatch.undo()
    _close_if_supported(g2)

    # Case 2: per-route-only adapter where head_floors_snapshot AND per-route public_floor raise sentinel OSError
    class _PerRoutePublic:
        source = "own_node"
        complete = True

        def read(self, route_id, version):
            return public.read(route_id, version)

        def highest_version(self, route_id):
            return 1

    vs3 = G.VersionStore(path=vp)
    fs3 = G.FenceStore(path=fp)
    monkeypatch.setattr(
        vs3,
        "head_floors_snapshot",
        lambda: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{sentinel_hf}/dir/{vp.name}")),
    )
    monkeypatch.setattr(
        vs3,
        "public_floor",
        lambda r: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{sentinel_pr}/pub_pr.db")),
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g3 = G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
            verify=_verify,
            versions=vs3,
            fence_store=fs3,
            head=head,
            public_records=_PerRoutePublic(),
            clock=lambda: NOW,
            require_reconcile=False,
            enforcer_set=("e1",),
            enforcer_id="e1",
        )
    msgs_pr = [r.getMessage() for r in caplog.records]
    assert msgs_pr
    assert all(sentinel_hf not in m and sentinel_pr not in m for m in msgs_pr), (
        f"per-route startup warning leaked sentinel: {msgs_pr}"
    )
    assert any("errno=EIO" in m and vp.name in m for m in msgs_pr)
    assert any("errno=EIO" in m and "<public_records>" in m for m in msgs_pr)
    monkeypatch.undo()
    _close_if_supported(g3)


def test_mustfail_r1aa_4e_fence_error_and_reconcile_log_sanitize_raw_exception(tmp_path, monkeypatch):
    """AA4e (MUST FAIL on r1z, PASS on r1aa):
    `_persist_fence_with_prune()`, `reconcile()` `append_reconcile_log`, and `_load_fence_store()`
    must sanitize sentinel paths stored in `_fence_error` and surfaced in subsequent `reconcile()`
    `Outcome.reason`."""
    s_persist = "secret_persist_fence_r1aa_4e"
    s_reconcile = "secret_reconcile_log_r1aa_4e"
    s_load = "secret_load_fence_r1aa_4e"
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # (i) _persist_fence_with_prune
    orig_save_route = fs.save_route
    monkeypatch.setattr(
        fs,
        "save_route",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{s_persist}/dir/{fp.name}")),
    )
    stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1aa4e-stop")
    out_stop = g.submit(stop)
    assert out_stop.applied is True and out_stop.persisted is False
    assert g._fence_error is not None
    assert s_persist not in g._fence_error
    assert "errno=EIO" in g._fence_error and fp.name in g._fence_error
    monkeypatch.setattr(fs, "save_route", orig_save_route)

    # (ii) reconcile append_reconcile_log -> _fence_error echoed by next reconcile()
    assert g.reconcile(None).applied is True
    orig_append_rec = fs.append_reconcile_log
    monkeypatch.setattr(
        fs,
        "append_reconcile_log",
        lambda entry: (_ for _ in ()).throw(OSError(errno.ENOSPC, "no space", f"/{s_reconcile}/dir/{fp.name}")),
    )
    out_rec1 = g.reconcile(None)
    assert out_rec1.applied is False
    assert g._fence_error is not None
    assert s_reconcile not in g._fence_error
    assert "errno=ENOSPC" in g._fence_error and fp.name in g._fence_error

    # Even if load_all raises on next reconcile, _fence_error stays sanitized
    orig_load_all = fs.load_all
    monkeypatch.setattr(
        fs,
        "load_all",
        lambda: (_ for _ in ()).throw(OSError(errno.EACCES, "denied", f"/{s_load}/dir/{fp.name}")),
    )
    out_rec2 = g.reconcile(None)
    assert out_rec2.applied is False
    assert s_load not in out_rec2.reason and s_reconcile not in out_rec2.reason
    assert g._fence_error is not None and s_load not in g._fence_error
    assert "errno=EACCES" in g._fence_error and fp.name in g._fence_error

    monkeypatch.setattr(fs, "append_reconcile_log", orig_append_rec)
    monkeypatch.setattr(fs, "load_all", orig_load_all)
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


def test_mustfail_r1aa_4f_retire_and_recover_sanitize_raw_adapter_exceptions(tmp_path, monkeypatch):
    """AA4f (MUST FAIL on r1z, PASS on r1aa):
    `retire_route()` and `recover_version_store()` must sanitize sentinel-path `OSError`s from
    store adapters in both `Outcome.reason` and `_fence_error`/`floor_error`."""
    s_ret = "secret_retire_adapter_r1aa_4f"
    s_recov = "secret_recover_floor_r1aa_4f"
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # (i) retire_route load_retired_proofs error
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa4f-p1")
    public.publish(p1)
    orig_load_ret = fs.load_retired_proofs
    monkeypatch.setattr(
        fs,
        "load_retired_proofs",
        lambda: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{s_ret}/dir/{fp.name}")),
    )
    out_ret = g.retire_route(p1)
    assert out_ret.applied is False
    assert s_ret not in out_ret.reason
    assert g._fence_error is not None and s_ret not in g._fence_error
    assert "errno=EIO" in out_ret.reason and fp.name in out_ret.reason
    monkeypatch.setattr(fs, "load_retired_proofs", orig_load_ret)
    _close_if_supported(g)

    # (ii) recover_version_store record_recovery_floor error
    vp_new = tmp_path / "vs_recov_4f.json"
    vs_new = G.VersionStore.init(vp_new)
    fs2 = G.FenceStore(path=fp)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs_new,
        fence_store=fs2,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1aa4f-r1-v2")
    public.publish(r1_v2)
    monkeypatch.setattr(
        vs_new,
        "record_recovery_floor",
        lambda r, v: (_ for _ in ()).throw(OSError(errno.EIO, "io", f"/{s_recov}/dir/{vp_new.name}")),
    )
    out_recov = g2.recover_version_store(r1_v2)
    assert out_recov.applied is False
    assert s_recov not in out_recov.reason
    assert g2.floor_error is not None and s_recov not in g2.floor_error
    assert "errno=EIO" in out_recov.reason and vp_new.name in out_recov.reason
    _assert_literal_six_exits_open(g2, "R1")
    monkeypatch.undo()
    _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 5. AA5: defense-in-depth control isolating `and self._enforcer_set is not None`
# ---------------------------------------------------------------------------


def test_control_r1aa_5_enforcer_set_none_defense_in_depth_clause(tmp_path):
    """Control AA5: isolates the `and self._enforcer_set is not None` defense-in-depth clause
    on the no-FenceStore `retire_route()` convergence predicate with a file-backed `VersionStore`
    (`versions.path is not None`) when `_enforcer_set` is `None`. Removing that conjunct must
    cause this control to fail."""
    vp = tmp_path / "vs_enforcer_clause.json"
    vs1 = G.VersionStore.init(vp)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1aa5-r1-v1")
    open_r2 = rec(1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1aa5-r2-v1")
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs1,
        fence_store=None,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
        known_routes=("R1", "R2"),
    )
    public.publish(open_r1)
    public.publish(open_r2)
    assert g1.submit(open_r1).applied is True
    assert g1.submit(open_r2).applied is True
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g1.reconcile(None).applied is True

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1aa5-ret")
    public.publish(ret_r2)
    assert g1.retire_route(ret_r2).applied is True
    g1.close()

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    vs2 = G.VersionStore(path=vp)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs2,
        fence_store=None,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    # Bypass constructor guard to isolate the defense-in-depth conjunct at retire_route()
    g2._enforcer_set = None
    assert g2.versions.path is not None
    out_retry = g2.retire_route(ret_r2)
    assert out_retry.applied is False, (
        f"file-backed VersionStore with _enforcer_set=None must refuse idempotent convergence: {out_retry}"
    )
    assert "strictly above" in out_retry.reason
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")
    g2.close()
