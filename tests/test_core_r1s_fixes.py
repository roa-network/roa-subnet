"""Core build fix round 1s (TRIAGE-R1R accepted findings; CD-P-2295..2302; T10-T13 test repairs).

Targets every accepted TRIAGE-R1R finding (updated in round 1t for T10-T13 test hygiene and the
ruling #14713(b) removal of the retire_route reconcile guard, which is covered by MF-T1a/MF-T1b in
test_core_r1t_fixes.py):
- F1 (M): `retire_route()` refuses with `active_stop_check_unavailable` whenever the committed
  head snapshot is stale (`head.age = 120.0`), unproven (`head.proven = False`), unreadable
  (transient first head read error), has missing/malformed `fence_hashes`/`route_versions` or
  `enforcer_fences_fresh is not True`, or when either store is `durability_uncertain` or the
  route has a spent-readback error. Never falls back to a second head read that skips the head
  active-stop guard.
- F2 (M): `VersionStore` and `FenceStore` dynamically re-check the same-directory `.uncertain`
  marker in `durability_uncertain`, `record_head_floors`, and inside `_finish_noop_if_uncertain`
  under lock so an already-open second handle never skips the fsync barrier or reports healthy
  while another handle's post-replace directory fsync failed.
- F3 (M): `FenceStore` durably retains authenticated two-key `retired_proofs` on `retire_route()`.
  After `VersionStore` loss and replacement, `recover_version_store()` accepts a cleanly retired
  sibling route dropped from head ONLY when it has no active/uncommitted/pending/journal/head
  stops, passes own-node public-record readback with `pub_ver == ret_rec.version`, and re-seeds
  `retired_floors` on the replacement `VersionStore` (preserving anti-downgrade). Parametrised
  negative controls verify every refusal condition.
- L2 (L): `_submit_one_key` pre-check refuses a `narrow` naming a known `retire` base record
  explicitly (matching `_base_of`).
- L3 (L): `FenceStore.append_stop_journal()` deduplicates identical complete entries on repeated
  retries (preventing unbounded growth) and separates a parseable-but-unterminated final JSON
  line with a newline before appending so valid stops never fuse into a corrupt line.
- L4 (L): Conservative `except Exception` fallbacks in `_advance_head_watermarks` and
  `reconcile(None)` emit `WARNING` logs with context and exception type while staying fail closed.

All restart tests perform real disk reloads and real public-API reopens (zero `_routes` poking
and zero private verifier calls).
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import threading
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok
from test_core_r1o_fixes import _R1oPublic, _mk_verifier


class _FaultHead(_CommitHead):
    """Commit-head test double with controllable read/commit failures and malformed bindings."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.fail_commit = False
        self.fail_reads_remaining = 0
        self.raw_override = None

    def read(self):
        if self.fail_reads_remaining > 0:
            self.fail_reads_remaining -= 1
            raise RuntimeError("transient head read error")
        base = super().read()
        if isinstance(self.raw_override, dict):
            merged = dict(base)
            merged.update(self.raw_override)
            return merged
        return base

    def commit_one_key(self, record):
        if self.fail_commit:
            raise RuntimeError("head commit unreachable")
        return super().commit_one_key(record)


def _hold_lock_during(lock_path: Path, fn):
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def _holder():
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_ev.set()
            release_ev.wait(timeout=10.0)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        return fn()
    finally:
        release_ev.set()
        t.join(timeout=5.0)
        assert not t.is_alive()


class _DirFsyncSpy:
    """Path-filtered parent-directory fsync fault injector (never intercepts unrelated paths)."""

    def __init__(self, monkeypatch, target_dir: Path) -> None:
        self._target = target_dir.resolve()
        self.fail = False
        self.ok_count = 0
        self._fds: set[int] = set()
        real_open = os.open
        real_fsync = os.fsync
        real_close = os.close

        def spy_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            try:
                if Path(os.fspath(path)).resolve() == self._target:
                    self._fds.add(fd)
            except (OSError, TypeError):
                pass
            return fd

        def spy_fsync(fd):
            if fd in self._fds:
                if self.fail:
                    raise OSError("simulated target-dir fsync failure")
                res = real_fsync(fd)
                self.ok_count += 1
                return res
            return real_fsync(fd)

        def spy_close(fd):
            self._fds.discard(fd)
            return real_close(fd)

        monkeypatch.setattr(os, "open", spy_open)
        monkeypatch.setattr(os, "fsync", spy_fsync)
        monkeypatch.setattr(os, "close", spy_close)


def _setup_open_r1_r2(tmp_path: Path):
    """Create a reconciled file-backed verifier with R1 and R2 open at v1."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir(exist_ok=True)
    fdir.mkdir(exist_ok=True)
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=vs,
        fence_store=fs,
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied
    assert g.authorize("R1", "pay", amount=10).allow is True
    return g, public, head, vp, fp, vs, fs, vdir, fdir


# ---------------------------------------------------------------------------
# Group 1: F1 — retire_route must never skip committed-head active-stop guard
# ---------------------------------------------------------------------------


def test_mustfail_r1s_f1_retire_refuses_when_head_stale_or_unproven(tmp_path):
    """F1 / T10 Part A:
    1. Head-only foreign stop on R2 with stale head (`head.age = 120.0`) -> retire_route MUST
       refuse without dropping R2's watermark; healing head and dropping R2 MUST still refuse R1.
    2. Head-only foreign stop on R2 with unproven head (`head.proven = False`) -> retire_route
       MUST refuse without dropping R2's watermark; healing head and dropping R2 MUST still refuse R1."""
    g, public, head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    foreign = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="foreign-stop")
    head.fh["R2"] = [G.record_hash(foreign)]
    ret = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-v2")
    public.publish(ret)

    # Case A1: Stale head (head.age = 120.0)
    head.age = 120.0
    out_stale = g.retire_route(ret)

    head.age = 5.0
    saved_rv = head.rv.pop("R2")
    saved_fh = head.fh.pop("R2")
    dec_r1_stale = g.authorize("R1", "pay", amount=10)
    assert dec_r1_stale.allow is False, (
        f"retire_route while head was stale must NOT retire R2 or drop its watermark: {dec_r1_stale} (out={out_stale})"
    )
    assert out_stale.applied is False
    assert "active_stop_check_unavailable" in out_stale.reason
    assert "stale" in out_stale.reason.lower()
    assert g.versions.retired_floor("R2") == 0
    assert g.versions.head_floor("R2") == 1
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Restore head with foreign stop
    head.rv["R2"] = saved_rv
    head.fh["R2"] = saved_fh

    # Case A2: Unproven head (head.proven = False)
    head.proven = False
    out_unproven = g.retire_route(ret)

    head.proven = True
    head.rv.pop("R2")
    head.fh.pop("R2")
    dec_r1_unp = g.authorize("R1", "pay", amount=10)
    assert dec_r1_unp.allow is False, (
        f"retire_route while head was unproven must NOT retire R2: {dec_r1_unp} (out={out_unproven})"
    )
    assert out_unproven.applied is False
    assert "active_stop_check_unavailable" in out_unproven.reason
    assert "proven" in out_unproven.reason.lower()
    assert g.versions.retired_floor("R2") == 0
    assert g.versions.head_floor("R2") == 1
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_f1_retire_refuses_on_transient_first_head_read_error(tmp_path):
    """F1 / T10 split: transient first head read failure (second read would succeed) MUST refuse
    without falling back to a second read that skips the head active-stop guard."""
    g, public, head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    foreign = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="foreign-trans")
    head.fh["R2"] = [G.record_hash(foreign)]
    ret = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-trans")
    public.publish(ret)

    head.fail_reads_remaining = 1
    out_transient = g.retire_route(ret)

    # Behavioural check FIRST: dropping R2 from healthy head MUST still refuse R1!
    head.rv.pop("R2")
    head.fh.pop("R2")
    dec_r1 = g.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is False, (
        f"retire_route on transient first head read error must NOT retire R2: {dec_r1} (out={out_transient})"
    )
    assert out_transient.applied is False
    assert "active_stop_check_unavailable" in out_transient.reason
    assert g.versions.retired_floor("R2") == 0
    assert g.versions.head_floor("R2") == 1
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_f1_retire_refuses_on_malformed_head_bindings(tmp_path):
    """F1 / T10 split: `enforcer_fences_fresh=False`, non-Mapping `fence_hashes`, and active route
    present in `route_versions` but missing from `fence_hashes` MUST each refuse with specific
    reason text and leave R2 unretired."""
    g, public, head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-shape")
    public.publish(ret)

    # 1. enforcer_fences_fresh=False even with empty fh["R2"]
    head.fh["R2"] = []
    head.raw_override = {"enforcer_fences_fresh": False}
    out_unf = g.retire_route(ret)
    assert out_unf.applied is False
    assert g.versions.retired_floor("R2") == 0
    assert "active_stop_check_unavailable" in out_unf.reason
    assert "fresh fence statement" in out_unf.reason

    # 2. Malformed non-Mapping fence_hashes
    head.raw_override = {"fence_hashes": ["not-a-mapping"]}
    out_bad_fh = g.retire_route(ret)
    assert out_bad_fh.applied is False
    assert g.versions.retired_floor("R2") == 0
    assert "active_stop_check_unavailable" in out_bad_fh.reason
    assert "fence_hashes is not readable" in out_bad_fh.reason

    # 3. Active route in route_versions missing from fence_hashes
    head.raw_override = None
    del head.fh["R2"]
    out_missing_fh = g.retire_route(ret)
    assert out_missing_fh.applied is False
    assert g.versions.retired_floor("R2") == 0
    assert "active_stop_check_unavailable" in out_missing_fh.reason
    assert "missing active route R2" in out_missing_fh.reason

    # Behavioural check: dropping R2 from healed head still refuses R1 because R2 was never retired
    del head.rv["R2"]
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.versions.head_floor("R2") == 1
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_f1_retire_refuses_when_stores_durability_uncertain(tmp_path, monkeypatch):
    """F1 / T13: when either FenceStore or VersionStore is durability_uncertain (after a
    target-dir fsync failure via local public store handles — zero private verifier calls),
    retire_route MUST refuse with `active_stop_check_unavailable` and the store-specific reason."""
    g, public, head, _vp, _fp, vs, fs, vdir, fdir = _setup_open_r1_r2(tmp_path)
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-unc")
    public.publish(ret_v2)

    # Part A: FenceStore durability_uncertain
    f_spy = _DirFsyncSpy(monkeypatch, fdir)
    f_spy.fail = True
    with pytest.raises(G.GateRefused):
        fs.append_reconcile_log({"route_id": "R1", "applied_hashes": [], "at": 100.0})
    assert fs.durability_uncertain is True

    out_f_unc = g.retire_route(ret_v2)
    assert out_f_unc.applied is False, f"retire_route must refuse while FenceStore is uncertain: {out_f_unc}"
    assert g.versions.retired_floor("R2") == 0
    assert "active_stop_check_unavailable" in out_f_unc.reason
    assert "local fence store durability is uncertain" in out_f_unc.reason
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    f_spy.fail = False
    fs.ensure_durable()
    assert fs.durability_uncertain is False

    # Part B: VersionStore durability_uncertain
    v_spy = _DirFsyncSpy(monkeypatch, vdir)
    v_spy.fail = True
    with pytest.raises(G.GateRefused):
        vs.record_head_floor("R1", 2)
    assert vs.durability_uncertain is True

    out_v_unc = g.retire_route(ret_v2)
    assert out_v_unc.applied is False, f"retire_route must refuse while VersionStore is uncertain: {out_v_unc}"
    assert g.versions.retired_floor("R2") == 0
    assert "active_stop_check_unavailable" in out_v_unc.reason
    assert "version store durability is uncertain" in out_v_unc.reason
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# Group 2: F2 — Concurrent open handle observes live .uncertain marker (T11)
# ---------------------------------------------------------------------------


def test_mustfail_r1s_f2_version_store_peer_handle_observes_uncertain_marker_and_runs_barrier(tmp_path, monkeypatch):
    """F2 / T11 (VersionStore):
    1. Open TWO handles (`vs_a`, `vs_b`) BEFORE any fault. Advance R2 cleanly to v2 on `g_b` and
       set `head.rv['R2'] = 2` so there is ZERO head-floor mismatch before the fault.
    2. Fail `vdir` parent-dir fsync on `vs_a.record_head_floor('R2', 2)` so `.uncertain` is written.
    3. While fault is ongoing: `g_b.authorize('R1', 'pay')` MUST refuse with `'durability'` in
       reason, `vs_b.durability_uncertain` MUST be True, and same-value writes MUST fail.
    4. After heal + barrier + `reconcile(None)`: `g_b.authorize('R1', 'pay')` MUST be allowed."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"

    vs_a = G.VersionStore.init(vp)
    vs_b = G.VersionStore(path=vp, exclusive_owner=False)  # r1w-P4: intentional peer-handle test
    fs_b = G.FenceStore.init(fp)

    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=vs_b,
        fence_store=fs_b,
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v2")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g_b.submit(r1_v1).applied and g_b.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g_b.reconcile(None).applied
    assert g_b.authorize("R1", "pay", amount=10).allow is True

    # Publish & submit r2_v2 so head.rv["R2"] = 2 matches g_b's version (zero floor mismatch!)
    public.publish(r2_v2)
    assert g_b.submit(r2_v2).applied is True
    head.rv["R2"] = 2

    v_spy = _DirFsyncSpy(monkeypatch, vdir)
    v_spy.fail = True
    with pytest.raises(G.GateRefused):
        vs_a.record_head_floor("R2", 2)
    assert vs_a.durability_uncertain is True

    # Behavioural assertions FIRST on already-open peer handle vs_b / g_b
    dec_b = g_b.authorize("R1", "pay", amount=10)
    assert dec_b.allow is False, f"peer handle g_b must refuse value acts while .uncertain exists: {dec_b}"
    assert "durability" in dec_b.reason.lower() or "fsync barrier" in dec_b.reason.lower(), (
        f"refusal must be due to store durability/fsync barrier, not watermark mismatch: {dec_b}"
    )
    assert "rollback" not in dec_b.reason.lower() and "watermark" not in dec_b.reason.lower()
    assert vs_b.durability_uncertain is True
    with pytest.raises(G.GateRefused):
        vs_b.record_head_floor("R2", 2)
    with pytest.raises(G.GateRefused):
        vs_b.record_head_floors({"R2": 2})
    assert _exits_ok(g_b, "R1") and _exits_ok(g_b, "R2")

    # Heal vdir fsync -> peer handle vs_b runs real barrier, clears .uncertain, and reconcile reopens R1
    v_spy.fail = False
    before_v_syncs = v_spy.ok_count
    vs_b.record_head_floor("R2", 2)
    assert v_spy.ok_count > before_v_syncs, "peer handle no-op retry must perform a real parent-dir fsync barrier"
    assert vs_b.durability_uncertain is False
    assert not (vdir / f".{vp.name}.uncertain").exists()
    assert g_b.reconcile(None).applied is True
    assert g_b.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g_b, "R1") and _exits_ok(g_b, "R2")


def test_mustfail_r1s_f2_fence_store_peer_handle_observes_uncertain_marker_and_runs_barrier(tmp_path, monkeypatch):
    """F2 / T11 (FenceStore, separate from VersionStore):
    1. Open TWO FenceStore handles (`fs_a`, `fs_b`) BEFORE any fault.
    2. Fail `fdir` parent-dir fsync on `fs_a.append_reconcile_log(...)` so `.uncertain` is written.
    3. While fault is ongoing: `g_b.authorize('R1', 'pay')` MUST refuse with `'durability'` in
       reason, `fs_b.durability_uncertain` MUST be True, and no-op binds MUST fail.
    4. After heal + barrier + `reconcile(None)`: `g_b.authorize('R1', 'pay')` MUST be allowed."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"

    vs_b = G.VersionStore.init(vp)
    fs_a = G.FenceStore.init(fp)
    fs_b = G.FenceStore(path=fp, exclusive_owner=False)  # r1w-P4: intentional peer-handle test

    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=vs_b,
        fence_store=fs_b,
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g_b.submit(r1_v1).applied and g_b.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g_b.reconcile(None).applied
    assert g_b.authorize("R1", "pay", amount=10).allow is True

    f_spy = _DirFsyncSpy(monkeypatch, fdir)
    f_spy.fail = True
    with pytest.raises(G.GateRefused):
        fs_a.append_reconcile_log({"route_id": "R1", "applied_hashes": [], "at": 100.0})
    assert fs_a.durability_uncertain is True

    dec_b_f = g_b.authorize("R1", "pay", amount=10)
    assert dec_b_f.allow is False, f"peer handle g_b must refuse while FenceStore .uncertain exists: {dec_b_f}"
    assert "durability" in dec_b_f.reason.lower()
    assert fs_b.durability_uncertain is True
    with pytest.raises(G.GateRefused):
        fs_b.bind_enforcer_id("e1")
    with pytest.raises(G.GateRefused):
        fs_b.bind_version_marker(vs_b.marker, enforcer_id="e1")
    assert _exits_ok(g_b, "R1") and _exits_ok(g_b, "R2")

    f_spy.fail = False
    before_f_syncs = f_spy.ok_count
    fs_b.bind_enforcer_id("e1")
    assert f_spy.ok_count > before_f_syncs, "peer FenceStore no-op retry must perform a real parent-dir fsync barrier"
    assert fs_b.durability_uncertain is False
    assert not (fdir / f".{fp.name}.uncertain").exists()
    assert g_b.reconcile(None).applied is True
    assert g_b.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g_b, "R1") and _exits_ok(g_b, "R2")


# ---------------------------------------------------------------------------
# Group 3: F3 — recover_version_store after clean stop->clear->retire->drop
# ---------------------------------------------------------------------------


def _setup_f3_clean_retired_fixture(tmp_path: Path):
    """Build the F3 fixture: R1/R2 open at v1 -> stop+clear R2 at v2 -> retire R2 at v3."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="f3-stop-r2")
    h_stop_r2 = G.record_hash(stop_r2)
    assert g.submit(stop_r2).applied is True
    clear_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
        route="R2", rid="f3-clear-r2-v2", cleared=(h_stop_r2,),
    )
    public.publish(clear_v2)
    assert g.submit(clear_v2).applied is True
    assert g.complete_clear("R2", 2) is True
    head.rv["R2"] = 2
    head.fh["R2"] = []

    ret_v3 = rec(3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="f3-ret-r2-v3")
    public.publish(ret_v3)
    assert g.retire_route(ret_v3).applied is True
    return g, public, head, vp, fp, h_stop_r2, ret_v3


def test_mustfail_r1s_f3_recover_version_store_succeeds_after_clean_retire_and_preserves_antidowngrade(tmp_path):
    """F3:
    1. R1 and R2 open at v1, reconciled.
    2. One-key stop on R2 is submitted, then cleared via published 2-key revoke v2 + complete_clear.
    3. R2 is cleanly retired at v3 via published 2-key retire record.
    4. Committed head drops R2 from `route_versions` and `fence_hashes`.
    5. VersionStore is lost and re-initialized via `VersionStore.init(vp)`; FenceStore stays intact.
    6. Real restart (`g2`) + `recover_version_store(r1_v2)` + `reconcile(None)`:
       - Behavioural assert FIRST: `g2.authorize('R1', 'pay')` MUST be ALLOWED!
       - `g2.authorize('R2', 'pay')` MUST stay REFUSED.
       - Replacement VersionStore MUST have authenticated `retired_floors['R2'] == 3` and
         `versions['R2'] == 3`, refusing head downgrade (R2 at v1/v2) and lower R2 submits!
       - All 6 exits stay open."""
    g, public, head, vp, fp, _h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)

    del head.rv["R2"]
    del head.fh["R2"]
    assert g.authorize("R1", "pay", amount=10).allow is True

    del g
    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs_new,
        fence_store=G.FenceStore(path=fp),
    )

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="f3-r1-v2")
    public.publish(r1_v2)
    recov = g2.recover_version_store(r1_v2)
    head.rv["R1"] = 2
    rec_all = g2.reconcile(None)

    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, (
        f"healthy sibling R1 must recover after VersionStore loss when R2 was cleanly retired: "
        f"{dec_r1} (recover={recov}, reconcile={rec_all})"
    )
    assert recov.applied is True
    assert rec_all.applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    assert g2.versions.retired_floor("R2") == 3
    assert g2.versions.highest("R2") == 3
    for lower_v in (1, 2):
        head.rv["R2"] = lower_v
        head.fh["R2"] = []
        assert g2.authorize("R1", "pay", amount=10).allow is False
    del head.rv["R2"]
    del head.fh["R2"]
    assert g2.authorize("R1", "pay", amount=10).allow is True
    r2_low = rec(3, "open", scope(routes=("R2",), limit=100), route="R2", rid="f3-r2-low")
    assert g2.submit(r2_low).applied is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_control_r1s_f3_unretired_spent_only_route_still_refused_in_recover_version_store(tmp_path):
    """F3 safety control (passes on both r1r and r1s/r1t):
    A route with only historical spent proofs in FenceStore (never retired via an authenticated
    two-key retire record) MUST STILL refuse `recover_version_store()` when missing from head
    `route_versions`, leaving R1 refused and all six exits open."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="ctrl-stop-r2")
    h_stop_r2 = G.record_hash(stop_r2)
    assert g.submit(stop_r2).applied is True
    clear_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
        route="R2", rid="ctrl-clear-r2-v2", cleared=(h_stop_r2,),
    )
    public.publish(clear_v2)
    assert g.submit(clear_v2).applied is True
    assert g.complete_clear("R2", 2) is True

    del head.rv["R2"]
    del head.fh["R2"]
    del g
    vp.unlink()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="ctrl-r1-v2")
    public.publish(r1_v2)
    recov = g2.recover_version_store(r1_v2)
    assert recov.applied is False, f"unretired spent-only route missing from head must refuse recovery: {recov}"
    assert "missing intact route R2" in recov.reason
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


@pytest.mark.parametrize(
    "case",
    [
        "pub_ver_ne_retire",
        "fence_stop",
        "uncommitted_stop",
        "pending_clear",
        "journal_stop",
        "spent_proof_ge_retire",
        "readback_fails",
        "bad_proof_signature",
        "fh_lists_route_with_hashes",
        "store_written_by_r1r",
    ],
)
def test_control_r1s_f3_recover_version_store_refuses_all_negative_conditions(tmp_path, caplog, case):
    """T12: parametrised F3 negatives — every invalid/ineligible retirement condition MUST cause
    `recover_version_store()` to return `applied=False`, leave R1 refused, and keep all 6 exits open."""
    g, public, head, vp, fp, h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)

    # Apply the specific negative fault before VersionStore loss + recovery
    if case == "pub_ver_ne_retire":
        r2_v4 = rec(4, "open", scope(routes=("R2",), limit=100), route="R2", rid="neg-r2-v4")
        public.publish(r2_v4)
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "fence_stop":
        s_new = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="neg-fence-stop")
        assert g.submit(s_new).applied is True
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "uncommitted_stop":
        head.fail_commit = True
        s_unc = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="neg-uncomm-stop")
        assert g.submit(s_unc).applied is True
        head.fail_commit = False
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "pending_clear":
        dummy = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="neg-pend-dummy")
        rev_v4 = rec(
            4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
            route="R2", rid="neg-pend-rev4", cleared=(G.record_hash(dummy),),
        )
        # Submit without publishing so pub_ver stays 3 while pending_clear is persisted in FenceStore
        assert g.submit(rev_v4).applied is True
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "journal_stop":
        head.fail_commit = True
        s_j = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="neg-journal-stop")
        out_j = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(s_j))
        assert out_j.applied is True and out_j.persisted is False
        head.fail_commit = False
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "spent_proof_ge_retire":
        s_late = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="neg-spent-late")
        h_late = G.record_hash(s_late)
        assert g.submit(s_late).applied is True
        clr_v4 = rec(
            4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
            route="R2", rid="neg-clr-v4", cleared=(h_late,),
        )
        public.publish(clr_v4)
        assert g.submit(clr_v4).applied is True
        assert g.complete_clear("R2", 4) is True
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "readback_fails":
        public._entries.pop(("R2", 3), None)
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "bad_proof_signature":
        raw_f = json.loads(fp.read_text(encoding="utf-8"))
        raw_f["retired_proofs"]["R2"]["signatures"] = [[KEY_A, "sig|pub-a|forged"], [KEY_B, "sig|pub-b|forged"]]
        fp.write_text(json.dumps(raw_f), encoding="utf-8")
        del head.rv["R2"]
        del head.fh["R2"]
    elif case == "fh_lists_route_with_hashes":
        del head.rv["R2"]
        head.fh["R2"] = [h_stop_r2]
    elif case == "store_written_by_r1r":
        raw_f = json.loads(fp.read_text(encoding="utf-8"))
        raw_f.pop("retired_proofs", None)
        fp.write_text(json.dumps(raw_f), encoding="utf-8")
        del head.rv["R2"]
        del head.fh["R2"]
    else:
        raise AssertionError(f"unexpected case: {case}")

    del g
    vp.unlink()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"neg-r1-v2-{case}")
    public.publish(r1_v2)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        recov = g2.recover_version_store(r1_v2)

    assert recov.applied is False, f"F3 negative case {case!r} must refuse recovery: {recov}"
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
    if case == "bad_proof_signature":
        assert "signature" in recov.reason.lower()
    else:
        assert "missing intact route R2" in recov.reason
    if case == "spent_proof_ge_retire":
        warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("spent_version_conflict" in m and "R2" in m for m in warns), f"got {warns}"


# ---------------------------------------------------------------------------
# Group 4: Cheap Lows (L2, L3 split, L4 split via public API — T13)
# ---------------------------------------------------------------------------


def test_mustfail_r1s_l2_narrow_naming_known_retire_base_is_explicitly_refused(tmp_path):
    """L2: a one-key `narrow` referencing a known `retire` record MUST be explicitly refused
    (matching `_base_of`) rather than admitted into `state.fence` as an unknown base."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _FaultHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    public.publish(r1_v1)
    assert g.submit(r1_v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    ret_v2 = rec(2, "retire", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1-ret-v2")
    public.publish(ret_v2)
    assert g.retire_route(ret_v2).applied is True

    bad_narrow = rec(
        3,
        "narrow",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A,),
        route="R1",
        rid="narrow-on-retire",
        base=ret_v2,
    )
    out = g.submit(bad_narrow)
    assert out.applied is False, f"narrow naming a known retire record must be explicitly refused: {out}"
    assert G.record_hash(bad_narrow) not in g.one_key_hashes("R1")
    assert "retire" in out.reason.lower() or "base" in out.reason.lower()
    assert _exits_ok(g, "R1")


def test_mustfail_r1s_l3_side_journal_deduplicates_retries(tmp_path):
    """L3 / T13 split Part A: repeated failed-persist retries of the exact same signed stop MUST
    NOT append duplicate lines to `.stopjournal` (file size stays constant across retries)."""
    g, _public, head, _vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    head.fail_commit = True
    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l3-stop-dedup")
    jpath = fp.parent / f".{fp.name}.stopjournal"
    out_first = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop1))
    assert out_first.applied is True and out_first.persisted is False
    size_after_1 = jpath.stat().st_size
    assert len(jpath.read_bytes().splitlines()) == 1

    for _ in range(4):
        out_retry = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop1))
        assert out_retry.applied is True and out_retry.persisted is False

    assert jpath.stat().st_size == size_after_1, (
        f"repeated failed-persist retries must not grow stopjournal (expected {size_after_1} B, got {jpath.stat().st_size} B)"
    )
    assert len(jpath.read_bytes().splitlines()) == 1
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_l3_side_journal_protects_parseable_unterminated_tail_across_restart(tmp_path):
    """L3 / T13 split Part B: if a crash leaves a syntactically valid JSON journal entry missing
    only its trailing newline, appending a second stop MUST separate it with `\\n` rather than
    fusing the two lines, and real restart MUST keep R1 open and both R2 stops in force."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    head.fail_commit = True
    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l3-stop-1")
    h1 = G.record_hash(stop1)
    jpath = fp.parent / f".{fp.name}.stopjournal"
    out1 = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop1))
    assert out1.applied is True and out1.persisted is False

    # Strip ONLY the trailing '\n' (crash 1 byte before newline), then append a second stop
    jpath.write_bytes(jpath.read_bytes().rstrip(b"\n"))
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="l3-stop-2")
    h2 = G.record_hash(stop2)
    out2 = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop2))
    assert out2.applied is True and out2.persisted is False
    assert len(jpath.read_bytes().splitlines()) == 2

    del g
    head.fail_commit = False
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="l3-r1-v2")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="l3-r2-v2")
    public.publish(r1_v2)
    public.publish(r2_v2)
    g2.submit(r1_v2)
    g2.submit(r2_v2)
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    rec_out = g2.reconcile(None)

    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, (
        f"parseable unterminated journal tail must not fuse with next append and wedge R1: {dec_r1} (rec={rec_out})"
    )
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert h1 in g2.one_key_hashes("R2") and h2 in g2.one_key_hashes("R2")
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def _setup_retired_r2_for_l4(tmp_path: Path):
    g, public, head, _vp, _fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_v2 = rec(
        2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
        route="R2", rid="l4-ret-r2", finding="SECRET-FIND-L4", ruling="SECRET-RUL-L4",
    )
    public.publish(ret_v2)
    assert g.retire_route(ret_v2).applied is True
    del head.rv["R2"]
    del head.fh["R2"]
    return g, vs, ret_v2


def test_mustfail_r1s_l4_advance_head_watermarks_fallback_logs_warning_and_fails_closed(tmp_path, monkeypatch, caplog):
    """L4 / T13 split case 1: drive `_advance_head_watermarks` retired-floors fallback strictly
    through public `authorize()` (zero private calls), asserting fail-closed behaviour, WARNING log,
    and payload redaction."""
    g, vs, ret_v2 = _setup_retired_r2_for_l4(tmp_path)
    monkeypatch.setattr(vs, "retired_floors_snapshot", lambda: (_ for _ in ()).throw(RuntimeError("ret snap fail")))

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        dec = g.authorize("R1", "pay", amount=10)

    assert dec.allow is False
    assert "cannot be read" in dec.reason.lower()
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("_advance_head_watermarks" in m and "retired" in m.lower() and "RuntimeError" in m for m in warns), (
        f"expected WARNING log for retired_floors fallback in _advance_head_watermarks, got: {warns}"
    )
    for msg in warns:
        assert "SECRET-FIND-L4" not in msg and "SECRET-RUL-L4" not in msg
        assert G.record_hash(ret_v2) not in msg and "sig|" not in msg
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_l4_reconcile_retired_floors_fallback_logs_warning_and_fails_closed(tmp_path, monkeypatch, caplog):
    """L4 / T13 split case 2: fault `retired_floors_snapshot` during public `reconcile(None)`,
    asserting fail-closed behaviour, WARNING log, and payload redaction."""
    g, vs, ret_v2 = _setup_retired_r2_for_l4(tmp_path)
    monkeypatch.setattr(vs, "retired_floors_snapshot", lambda: (_ for _ in ()).throw(RuntimeError("ret snap fail")))

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out_rec = g.reconcile(None)

    assert out_rec.applied is False
    assert "cannot be read" in out_rec.reason.lower()
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("reconcile" in m.lower() and "retired" in m.lower() and "RuntimeError" in m for m in warns), (
        f"expected WARNING log for retired_map fallback in reconcile(None), got: {warns}"
    )
    for msg in warns:
        assert "SECRET-FIND-L4" not in msg and "SECRET-RUL-L4" not in msg
        assert G.record_hash(ret_v2) not in msg and "sig|" not in msg
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1s_l4_reconcile_highest_fallback_logs_warning_and_fails_closed(tmp_path, monkeypatch, caplog):
    """L4 / T13 split case 3: fault `versions.highest('R2')` during public `reconcile(None)`,
    asserting fail-closed behaviour, WARNING log, and payload redaction."""
    g, vs, ret_v2 = _setup_retired_r2_for_l4(tmp_path)
    orig_highest = vs.highest

    def flaky_highest(r):
        if r == "R2":
            raise RuntimeError("highest fail on R2")
        return orig_highest(r)

    monkeypatch.setattr(vs, "highest", flaky_highest)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out_rec = g.reconcile(None)

    assert out_rec.applied is False
    assert "missing" in out_rec.reason.lower() or "cannot be read" in out_rec.reason.lower()
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("reconcile" in m.lower() and "R2" in m and "RuntimeError" in m for m in warns), (
        f"expected WARNING log for highest(r) fallback in reconcile(None), got: {warns}"
    )
    for msg in warns:
        assert "SECRET-FIND-L4" not in msg and "SECRET-RUL-L4" not in msg
        assert G.record_hash(ret_v2) not in msg and "sig|" not in msg
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
