"""Core build fix round 1v (owner ruling #14936 — P1, P2, P3, P7, P8; plus P9/P10/P11 in test_core_r1u_fixes.py).

Every approved r1v code fix has behavioural must-fail tests (fail on frozen r1u for the intended
behaviour, pass on r1v) plus controls and exit-act checks:
- P1: All store `Path.exists()` (incl. `VersionStore.init` / `FenceStore.init` guards and read
  paths at old 728/763/784/1238/1617/1644) -> shared `os.lstat` fail-closed helper `_path_present()`;
  init refuses under ENOTDIR/EIO/EACCES and leaves file bytes unchanged; read paths report errno
  and heal on reload without a new handle.
- P2: `reconcile(None)` refuses when retired-route data (`_all_retired_floors()` or
  `versions.highest(r)`) is unreadable before the reconcile-log write without clearing flags;
  removes misleading `"keeping as reconcile target"` warning; M3b checks `enforcer_fences_fresh`
  when `required or "enforcer_fences_fresh" in post_head`.
- P3: GPT M1 + Fable L-1: reload before prune in two-key `submit()` tail (skip prune on
  `_fence_error`), return `persisted=False` when prune save fails, `_load_fence_store` skips disk
  `pending_clear` entries in `completed_pending_clears`, and settles any hash in both `spent` and
  cached `fence` on load.
- P7: Fix 2 lock recheck: `retire_route()` reloads before checking `_fence_error` (one reload,
  then one check) so transient lock/read errors heal on retry without requiring `reconcile()`
  (`#14713(b)`), and reason text includes `"run reconcile()"`.
- P8: Fix 4 half-rebound exit: split `rebind_version_marker` / `bind_fence_marker` try block;
  call `mark_restored()` after first durable rebind; report `"stores rebound on the fence side
  (committed) ..."` with recovery steps.

Explicitly NOT in r1v (deferred to r1w per #14936): P5, P6.
Preserved invariants: #14713(b) (no reconcile prerequisite in retire_route), #14720 T8 (unchanged),
FOC-1 (chain.py + plancall.py untouched), all 6 EXIT_ACTS and offline one-key stop stay open.

TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope
from test_core_r1j_fixes import _exits_ok, _verify
from test_core_r1o_fixes import _R1oPublic, _mk_verifier
from test_core_r1s_fixes import (
    _FaultHead,
    _hold_lock_during,
    _setup_open_r1_r2,
)
from test_core_r1u_fixes import _MutatingHead, _patch_stat_for_path


def _patch_py314_exists_false_for_path(monkeypatch, target: Path):
    """Simulate Python 3.14 Path.exists() / os.path.exists() returning False on stat OSError for `target`."""
    orig_os_exists = os.path.exists
    orig_path_exists = Path.exists
    target_str = str(target)

    def _wrapped_os_exists(p):
        try:
            if os.fspath(p) == target_str:
                return False
        except TypeError:
            pass
        return orig_os_exists(p)

    def _wrapped_path_exists(self, *args, **kwargs):
        if str(self) == target_str:
            return False
        return orig_path_exists(self, *args, **kwargs)

    monkeypatch.setattr(os.path, "exists", _wrapped_os_exists)
    monkeypatch.setattr(Path, "exists", _wrapped_path_exists)


def _setup_retired_only_r2(tmp_path):
    """Create a store where ONLY R2 existed, had no stops (so no FenceStore.routes entry), was
    cleanly retired at v2, and is now omitted from the committed head."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R2",))
    head = _FaultHead(rv={"R2": 0}, fh={"R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R2",),
        versions=vs,
        fence_store=fs,
    )
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="p2-r2-v1")
    public.publish(r2_v1)
    assert g.submit(r2_v1).applied is True
    head.rv["R2"] = 1
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p2-ret-r2")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g
    # Sanity: R2 has no FenceStore.routes entry, only retired_proofs + VersionStore retired_floor
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "R2" not in disk_f["routes"]
    assert "R2" in disk_f["retired_proofs"]
    return public, vp, fp


# ---------------------------------------------------------------------------
# P1 (FIRST): Store Path.exists() -> shared os.lstat fail-closed helper
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_name,exc_factory,sim_py314",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory"), False),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error"), False),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied"), False),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error"), True),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied"), True),
    ],
)
def test_mustfail_r1v_p1_fence_store_init_refuses_stat_fault_and_preserves_bytes(
    tmp_path, monkeypatch, exc_name, exc_factory, sim_py314
):
    """P1 (MUST FAIL on r1u, PASS on r1v):
    Create a FenceStore with one active stop on disk. Patch os.lstat/os.stat to raise ENOTDIR/EIO/EACCES
    for the store path only (plus Python 3.14 Path.exists->False simulation for EIO/EACCES).
    Calling FenceStore.init() MUST raise GateRefused naming the errno and leave file bytes unchanged!
    - On r1u: ENOTDIR (3.12) and EIO/EACCES (3.14) pass the `target.exists()` guard and OVERWRITE
      the existing FenceStore on disk, erasing all stops; 3.12 EIO/EACCES leak raw OSError."""
    g, _public, _head, _vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"p1-fs-{exc_name}-{sim_py314}")
    assert g.submit(stop_r2).applied is True
    stop_h = G.record_hash(stop_r2)
    del g

    before_bytes = fp.read_bytes()
    _patch_stat_for_path(monkeypatch, fp, exc_factory)
    if sim_py314:
        _patch_py314_exists_false_for_path(monkeypatch, fp)

    with pytest.raises(G.GateRefused, match=f"local fence store probe failed.*errno={exc_name}"):
        G.FenceStore.init(fp)

    monkeypatch.undo()
    assert fp.read_bytes() == before_bytes, "FenceStore.init under stat fault MUST NOT modify existing store bytes!"
    loaded = G.FenceStore(path=fp).load_all()
    assert stop_h in loaded["R2"][0], "Existing stop on disk must still be intact after refused init()"


@pytest.mark.parametrize(
    "exc_name,exc_factory,sim_py314",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory"), False),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error"), False),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied"), False),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error"), True),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied"), True),
    ],
)
def test_mustfail_r1v_p1_version_store_init_refuses_stat_fault_and_preserves_bytes(
    tmp_path, monkeypatch, exc_name, exc_factory, sim_py314
):
    """P1 (MUST FAIL on r1u, PASS on r1v):
    Create a VersionStore with version state on disk. Patch os.lstat/os.stat to raise ENOTDIR/EIO/EACCES
    for the store path only (plus Python 3.14 Path.exists->False simulation for EIO/EACCES).
    Calling VersionStore.init() MUST raise GateRefused naming the errno and leave file bytes unchanged."""
    vp = tmp_path / "e1.v"
    vs = G.VersionStore.init(vp)
    vs.raise_to("R1", 5)
    before_bytes = vp.read_bytes()

    _patch_stat_for_path(monkeypatch, vp, exc_factory)
    if sim_py314:
        _patch_py314_exists_false_for_path(monkeypatch, vp)

    with pytest.raises(G.GateRefused, match=f"version store probe failed.*errno={exc_name}"):
        G.VersionStore.init(vp)

    monkeypatch.undo()
    assert vp.read_bytes() == before_bytes, "VersionStore.init under stat fault MUST NOT modify existing store bytes!"
    vs.close()
    assert G.VersionStore(path=vp).highest("R1") == 5


@pytest.mark.parametrize("store_kind", ["fence", "version"])
@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory")),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
    ],
)
def test_mustfail_r1v_p1_store_read_paths_report_errno_and_heal_on_reload_without_new_handle(
    tmp_path, monkeypatch, store_kind, exc_name, exc_factory
):
    """P1 read paths (MUST FAIL on r1u, PASS on r1v):
    1. Runtime stat fault (ENOTDIR/EIO + 3.14 Path.exists->False) on an open handle MUST refuse
       naming the errno (NOT a silent sticky 'lost'), keep all 6 exits open, and HEAL on reload
       (`reconcile(None)`) on the SAME handle once the fault clears.
    2. Startup stat fault when constructing the store handle MUST also refuse naming the errno
       (NOT sticky 'lost'), keep exits open, and HEAL on `reconcile(None)` on the SAME handle
       once the fault clears."""
    # Case 1: runtime fault on already-open healthy handle
    sub1 = tmp_path / "runtime"
    sub1.mkdir()
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(sub1)
    assert g.authorize("R1", "pay", amount=10).allow is True
    target = fp if store_kind == "fence" else vp

    _patch_stat_for_path(monkeypatch, target, exc_factory)
    _patch_py314_exists_false_for_path(monkeypatch, target)

    dec_fault = g.authorize("R1", "pay", amount=10)
    assert dec_fault.allow is False
    out_rec_fault = g.reconcile(None)
    assert out_rec_fault.applied is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Behavioural check FIRST: clearing fault + reconcile on the SAME handle MUST heal (r1u marks _lost sticky!)
    monkeypatch.undo()
    out_heal = g.reconcile(None)
    assert out_heal.applied is True, (
        f"P1 runtime ({store_kind}/{exc_name}): clearing fault + reconcile must heal same handle: {out_heal}"
    )
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert f"errno={exc_name}" in dec_fault.reason, (
        f"P1 runtime ({store_kind}/{exc_name}): expected errno in authorize refusal, got {dec_fault.reason!r}"
    )
    assert "lost" not in dec_fault.reason.lower()
    assert f"errno={exc_name}" in out_rec_fault.reason, (
        f"P1 runtime ({store_kind}/{exc_name}): expected errno in reconcile refusal, got {out_rec_fault.reason!r}"
    )
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
    del g

    # Case 2: startup fault while opening store handle
    _patch_stat_for_path(monkeypatch, target, exc_factory)
    _patch_py314_exists_false_for_path(monkeypatch, target)

    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        sub1,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs2,
        fence_store=fs2,
    )
    out_rec2_fault = g2.reconcile(None)
    assert out_rec2_fault.applied is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Clear fault and heal on the SAME g2/vs2/fs2 handle without creating a new handle!
    monkeypatch.undo()
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"p1-heal-r1-{store_kind}-{exc_name}")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid=f"p1-heal-r2-{store_kind}-{exc_name}")
    public.publish(r1_v2)
    public.publish(r2_v2)
    g2.reconcile(None)
    assert g2.submit(r1_v2).applied is True
    assert g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    out_heal2 = g2.reconcile(None)
    assert out_heal2.applied is True, f"P1 startup heal failed on same handle: {out_heal2}"
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert f"errno={exc_name}" in out_rec2_fault.reason, (
        f"P1 startup ({store_kind}/{exc_name}): expected errno in reconcile refusal, got {out_rec2_fault.reason!r}"
    )
    assert "lost" not in out_rec2_fault.reason.lower()
    assert vs2.probe_error is None
    assert fs2.probe_error is None
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_control_r1v_p1_init_on_truly_missing_path_still_works(tmp_path):
    """P1 control: genuine FileNotFoundError allows init() on a brand-new path, while a second
    init() on the existing path raises GateRefused ('already exists')."""
    vp = tmp_path / "fresh.v"
    fp = tmp_path / "fresh.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    assert vp.is_file() and fp.is_file()
    assert getattr(vs, "probe_error", None) is None and getattr(fs, "probe_error", None) is None
    with pytest.raises(G.GateRefused, match="already exists"):
        G.VersionStore.init(vp)
    with pytest.raises(G.GateRefused, match="already exists"):
        G.FenceStore.init(fp)


# ---------------------------------------------------------------------------
# P2: GPT M3 + M3b + misleading "keeping as reconcile target" log
# ---------------------------------------------------------------------------


def test_mustfail_r1v_p2_m3_reconcile_refuses_when_highest_raises_for_retired_only_route(
    tmp_path, monkeypatch, caplog
):
    """P2 / GPT M3 (MUST FAIL on r1u, PASS on r1v):
    Restart with one route (R2) that has ONLY a retired floor and no FenceStore.routes entry.
    Make versions.highest('R2') raise during reconcile(None) and change R2 in the head.
    - On r1u: highest_r falls back to ret_v+1, R2 is in neither retired_dropped nor target_routes,
      post_head is skipped, misleading 'keeping as reconcile target' is logged, and reconcile(None)
      returns applied=True clearing the global reconcile flag!
    - On r1v: reconcile(None) refuses BEFORE writing the reconcile log, keeps global reconcile
      required, logs no misleading 'keeping as reconcile target', keeps exits open, and heals
      on a second reconcile(None) once the fault clears."""
    public, vp, fp = _setup_retired_only_r2(tmp_path)
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    peer_stop = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="p2-peer-stop")
    h_peer = G.record_hash(peer_stop)

    def _mutate(n: int, h: _MutatingHead):
        if n == 1:
            h.fh["R2"] = [h_peer]

    mhead = _MutatingHead(rv={}, fh={}, fresh=True)
    g2 = _mk_verifier(
        tmp_path, "e1", public, mhead, enforcers=("e1",), versions=vs2, fence_store=fs2
    )
    log_len_before = len(fs2.load_reconcile_log())

    orig_highest = vs2.highest

    def _flaky_highest(r):
        if r == "R2":
            raise RuntimeError("simulated version store highest failure on R2")
        return orig_highest(r)

    monkeypatch.setattr(vs2, "highest", _flaky_highest)
    mhead.read_count = 0
    mhead.on_read = _mutate

    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        caplog.clear()
        out_fail = g2.reconcile(None)

    assert out_fail.applied is False, f"P2/M3: reconcile(None) MUST refuse when highest('R2') raises: {out_fail}"
    assert "unreadable while classifying retired routes" in out_fail.reason
    assert len(fs2.load_reconcile_log()) == log_len_before, (
        "P2/M3: refusal must happen BEFORE the reconcile-log write"
    )
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert not any("keeping as reconcile target" in m for m in warns), (
        f"P2: misleading 'keeping as reconcile target' log must be removed: {warns}"
    )
    assert _exits_ok(g2, "R2")

    # Verify global reconcile flag stayed set via public API (new route R3 needs reconcile)
    mhead.on_read = None
    mhead.rv = {"R3": 0}
    mhead.fh = {"R3": []}
    public.declare_zero("R3")
    assert g2.observe_route("R3").applied is True
    r3_v1 = rec(1, "open", scope(routes=("R3",), limit=100), route="R3", rid="p2-r3-v1")
    public.publish(r3_v1)
    assert g2.submit(r3_v1).applied is True
    mhead.rv["R3"] = 1
    dec_r3 = g2.authorize("R3", "pay", amount=10)
    assert dec_r3.allow is False and "reconcile" in dec_r3.reason.lower()

    # Clear fault -> second reconcile(None) applies and opens R3
    monkeypatch.undo()
    out_ok = g2.reconcile(None)
    assert out_ok.applied is True, f"P2/M3: second reconcile after fault cleared must succeed: {out_ok}"
    assert g2.authorize("R3", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R2") and _exits_ok(g2, "R3")


def test_mustfail_r1v_p2_m3_reconcile_refuses_when_retired_floors_snapshot_raises(
    tmp_path, monkeypatch, caplog
):
    """P2 / GPT M3 (MUST FAIL on r1u, PASS on r1v):
    Same retired-only restart setup, but with `retired_floors_snapshot()` raising.
    - On r1u: retired_map falls back to {}, target_routes is [], reconcile(None) returns True!
    - On r1v: refuses before reconcile-log write without clearing flags; heals when fault clears."""
    public, vp, fp = _setup_retired_only_r2(tmp_path)
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    head = _FaultHead(rv={}, fh={}, fresh=True)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs2, fence_store=fs2
    )
    log_len_before = len(fs2.load_reconcile_log())

    monkeypatch.setattr(
        vs2, "retired_floors_snapshot", lambda: (_ for _ in ()).throw(RuntimeError("retired snap fail"))
    )

    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        caplog.clear()
        out_fail = g2.reconcile(None)

    assert out_fail.applied is False, f"P2/M3: reconcile(None) MUST refuse when retired_floors_snapshot raises: {out_fail}"
    assert "unreadable while classifying retired routes" in out_fail.reason
    assert len(fs2.load_reconcile_log()) == log_len_before
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert not any("keeping all routes as reconcile targets" in m for m in warns)
    assert _exits_ok(g2, "R2")

    # Clear fault -> second reconcile(None) applies
    monkeypatch.undo()
    assert g2.reconcile(None).applied is True
    assert _exits_ok(g2, "R2")


def test_control_r1v_p2_m3_no_fault_retired_only_reconciles_cleanly(tmp_path):
    """P2 control: retired-only restart with no fault reconciles cleanly."""
    public, vp, fp = _setup_retired_only_r2(tmp_path)
    head = _FaultHead(rv={}, fh={}, fresh=True)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp)
    )
    assert g2.reconcile(None).applied is True
    assert _exits_ok(g2, "R2")


def test_mustfail_r1v_p2_m3b_legacy_no_enforcer_refuses_explicit_false_freshness_on_post_head():
    """P2 / GPT M3b (MUST FAIL on r1u, PASS on r1v):
    Legacy no-enforcer mode (`enforcer_set=None`), `retired_dropped` non-empty, `post_head` carries
    explicit `enforcer_fences_fresh=False`.
    - On r1u: line 4823 checks freshness only when `required` is True -> returns applied=True!
    - On r1v: honours explicit `enforcer_fences_fresh=False` just like line 4522 -> refuses."""
    public = _R1oPublic(zero_routes=("R2",))
    vs = G.VersionStore()
    fs = G.FenceStore()
    pins = G.Pins(key_a=KEY_A, key_b=KEY_B)

    class _LegacyHead:
        def __init__(self):
            self.calls = 0
            self.post_fresh = True
            self.include_fresh = True
            self.rv = {"R2": 0}
            self.fh = {"R2": []}

        def read(self):
            self.calls += 1
            snap = {"proven": True, "committed_at": NOW, "route_versions": dict(self.rv), "fence_hashes": dict(self.fh)}
            if self.include_fresh:
                snap["enforcer_fences_fresh"] = True if self.calls == 1 else self.post_fresh
            return snap

    lhead = _LegacyHead()
    g = G.GateVerifier(
        pins=pins, verify=_verify, versions=vs, fence_store=fs, head=lhead, public_records=public, clock=lambda: NOW
    )
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="m3b-r2-v1")
    public.publish(r2_v1)
    assert g.submit(r2_v1).applied is True
    lhead.rv["R2"] = 1
    assert g.reconcile(None).applied is True
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m3b-ret-r2")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True

    # Drop R2 from head; arm post_head with explicit enforcer_fences_fresh=False
    lhead.rv.clear()
    lhead.fh.clear()
    lhead.calls = 0
    lhead.include_fresh = True
    lhead.post_fresh = False
    g.mark_restored()

    out_refused = g.reconcile(None)
    assert out_refused.applied is False, (
        f"P2/M3b: explicit enforcer_fences_fresh=False on post_head MUST be refused: {out_refused}"
    )
    assert "fresh fence statement" in out_refused.reason
    assert _exits_ok(g, "R2")

    # Control: key omitted in legacy no-enforcer mode reconciles cleanly
    lhead.calls = 0
    lhead.include_fresh = False
    out_ctrl = g.reconcile(None)
    assert out_ctrl.applied is True, f"P2/M3b control (key omitted) must reconcile cleanly: {out_ctrl}"
    assert _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# P3: GPT M1 + Fable L-1 (reload before prune, persisted=False, completed skip, spent+fence settle)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("peer_mode", ["peer_main", "peer_journal_only"])
def test_mustfail_r1v_p3a_submit_reloads_peer_stop_before_pruning_pending_clear(tmp_path, peer_mode):
    """P3(a) / GPT M1 (MUST FAIL on r1u, PASS on r1v):
    Handle A caches pending_clear[2] naming stop S (not yet held by A).
    Handle B persists S to the main store (variant: side journal only, with main lock held).
    Handle A submits verified active two-key open v3 which does NOT name S.
    - On r1u: A prunes pending_clear[2] from its stale cache and drops '2' on disk!
    - On r1v: A reloads FenceStore + side journal before pruning, sees S, and keeps '2' on disk."""
    g_a, public, head, vp, fp, _vs_a, _fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Open peer handle B on the SAME stores
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head_b,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp, exclusive_owner=False),  # r1w-P4: intentional peer-handle test
        fence_store=G.FenceStore(path=fp, exclusive_owner=False),
    )

    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"p3a-stop-{peer_mode}")
    h_s = G.record_hash(stop_s)

    # 1. A caches pending_clear[2] naming S (S not yet held locally)
    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"p3a-rev2-{peer_mode}", cleared=(h_s,)
    )
    out_rev = g_a.submit(rev_v2)
    assert out_rev.applied is True and out_rev.pending_clear == (h_s,)

    # 2. Peer B persists S (main store OR journal-only with main lock held)
    head_b.fail_commit = True
    if peer_mode == "peer_main":
        out_b = g_b.submit(stop_s)
        assert out_b.applied is True and out_b.persisted is True
    else:
        out_b = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g_b.submit(stop_s))
        assert out_b.applied is True and out_b.persisted is False

    # 3. A submits verified active two-key open v3 which does NOT name S
    open_v3 = rec(
        3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid=f"p3a-open3-{peer_mode}", cleared=()
    )
    public.publish(open_v3)
    out_v3 = g_a.submit(open_v3)
    assert out_v3.applied is True

    # 4. Restart and assert disk pending_clear STILL has "2" and S stays in force
    del g_a, g_b
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk_f["routes"]["R2"]["pending_clear"], (
        f"P3(a) ({peer_mode}): pending_clear['2'] MUST stay on disk when peer persisted stop S: "
        f"{disk_f['routes']['R2']['pending_clear']}"
    )
    g3 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp)
    )
    assert h_s in g3.one_key_hashes("R2")
    assert g3.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g3, "R1") and _exits_ok(g3, "R2")


def test_mustfail_r1v_p3b_submit_returns_persisted_false_when_prune_save_fails(tmp_path, monkeypatch):
    """P3(b) / GPT M1 (MUST FAIL on r1u, PASS on r1v):
    When `save_route` raises during the two-key clear/prune persist in `submit()`, `submit()` MUST
    return `persisted=False` (not `persisted=True`), freeze value acts, and keep exits open."""
    g, public, head, vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    s1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="p3b-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).applied is True

    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p3b-rev2", cleared=(h1,)
    )
    assert g.submit(rev_v2).applied is True

    clr_v3 = rec(
        3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="p3b-clr3", cleared=(h1,)
    )
    public.publish(clr_v3)

    monkeypatch.setattr(fs, "save_route", lambda *a, **kw: (_ for _ in ()).throw(G.GateRefused("simulated save fail")))
    out_clr = g.submit(clr_v3)
    assert out_clr.applied is True
    assert out_clr.persisted is False, (
        f"P3(b): submit() MUST report persisted=False when prune save fails, got {out_clr}"
    )
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1v_p3c_fable_l1_failed_prune_save_not_resurrected_on_reconcile_and_retire_applies(tmp_path):
    """P3(c) / Fable L-1 (MUST FAIL on r1u, PASS on r1v):
    S1 state (h1 fenced, unpublished revoke v2 in pending_clear[2]). Submit clr_v3 (naming h1) under
    `_hold_lock_during` so the prune save fails (`persisted=False`). Release lock, run `reconcile(None)`,
    then `retire_route(v4)` MUST apply!
    - On r1u: `reconcile(None)` reloads `pending_clear[2]` back from disk (ignoring
      `completed_pending_clears`), so `retire_route(v4)` stays wedged with `pending_clear_present`!
    - On r1v: `_load_fence_store` skips entries in `completed_pending_clears`, `reconcile(None)`
      persists the pruned state to disk, and `retire_route(v4)` applies."""
    g, public, head, vp, fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    s1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="p3c-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).applied is True

    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p3c-rev2", cleared=(h1,)
    )
    assert g.submit(rev_v2).applied is True

    clr_v3 = rec(
        3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="p3c-clr3", cleared=(h1,)
    )
    public.publish(clr_v3)
    out_clr = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(clr_v3))
    assert out_clr.applied is True

    # Lock is now released; head moves to v3 with empty fence_hashes
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    # Behavioural check FIRST: retire_route(v4) MUST apply (r1u resurrects pending_clear[2] and wedges!)
    ret_v4 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p3c-ret4")
    public.publish(ret_v4)
    out_ret = g.retire_route(ret_v4)
    assert out_ret.applied is True, f"P3(c)/Fable L-1: retire_route(v4) MUST apply after reconcile: {out_ret}"
    assert out_clr.persisted is False
    assert vs.retired_floor("R2") == 4
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_r1v_p3d_reload_settles_hash_in_both_spent_and_cached_fence(tmp_path):
    """P3(d) (MUST FAIL on r1u, PASS on r1v):
    Handle A and Handle B share the same stores. Both hold stop s1 on R2 in memory.
    Handle B clears s1 via verified two-key clr_v2 (published & committed on head).
    Handle A reloads (via reconcile(None) after open_v3 / clr_v2):
    - On r1u: `_load_fence_store` adds s1 to `state.spent` without removing it from cached
      `state.fence`, so A keeps `s1` in `one_key_hashes('R2')` and refuses value acts until restart!
    - On r1v: `_load_fence_store` settles spent hashes out of cached `state.fence`, so A authorizes
      R2 cleanly without a restart."""
    g_a, public, head, vp, fp, _vs_a, _fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    s1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="p3d-s1")
    h1 = G.record_hash(s1)
    assert g_a.submit(s1).applied is True
    assert h1 in g_a.one_key_hashes("R2")

    # Peer B opens the same stores (loads s1) and clears s1 via verified two-key clr_v2
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp, exclusive_owner=False),  # r1w-P4: intentional peer-handle test
        fence_store=G.FenceStore(path=fp, exclusive_owner=False),
    )
    clr_v2 = rec(
        2, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="p3d-clr2", cleared=(h1,)
    )
    public.publish(clr_v2)
    assert g_b.submit(clr_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []
    assert g_b.reconcile("R2").applied is True
    assert g_b.authorize("R2", "pay", amount=10).allow is True

    # Now A submits a fresh open_v3 (NOT naming h1 — h1 was already cleared by B on disk) and reconciles
    open_v3 = rec(
        3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="p3d-open3", cleared=()
    )
    public.publish(open_v3)
    assert g_a.submit(open_v3).applied is True
    head.rv["R2"] = 3
    assert g_a.reconcile(None).applied is True

    # Without restarting A, h1 MUST be settled out of A's cached fence and R2 MUST authorize!
    assert h1 not in g_a.one_key_hashes("R2"), "P3(d): spent hash h1 must be settled out of cached fence on reload"
    dec_a = g_a.authorize("R2", "pay", amount=10)
    assert dec_a.allow is True, f"P3(d): handle A must authorize R2 after peer clear + reload without restart: {dec_a}"
    assert _exits_ok(g_a, "R1") and _exits_ok(g_a, "R2")


# ---------------------------------------------------------------------------
# P7: Fix 2 lock recheck — sticky _fence_error in retire_route
# ---------------------------------------------------------------------------


def test_mustfail_r1v_p7_retire_route_heals_transient_journal_lock_on_retry_without_reconcile(tmp_path):
    """P7 / Fable L-3 (MUST FAIL on r1u, PASS on r1v; serves #14713(b)):
    Hold the side-journal lock during `retire_route(R2)` -> refused (`active_stop_check_unavailable`,
    naming `run reconcile()`). Release the lock and retry `retire_route(R2)` directly WITHOUT
    calling `reconcile()`:
    - On r1u: the early `if self._fence_error: return` before reload makes the transient error
      sticky, refusing the retry AND leaving sibling R1 frozen until `reconcile()` runs!
    - On r1v: `retire_route` reloads first (one reload, then one check), heals itself on retry,
      applies the retirement, and sibling R1 is NOT frozen."""
    g, public, head, vp, fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    # Ensure side journal file exists (empty compacted journal) so load_stop_journal acquires its lock
    jpath.write_text("", encoding="utf-8")
    jlock = jpath.parent / f".{jpath.name}.lock"

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p7-ret-r2")
    public.publish(ret_r2)

    out1 = _hold_lock_during(jlock, lambda: g.retire_route(ret_r2))
    assert out1.applied is False, f"P7: retire_route while journal lock held must refuse: {out1}"
    assert "active_stop_check_unavailable" in out1.reason
    assert vs.retired_floor("R2") == 0
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Behavioural check FIRST: lock is released -> retry retire_route directly WITHOUT calling reconcile() (#14713(b))!
    out2 = g.retire_route(ret_r2)
    assert out2.applied is True, f"P7: retry of retire_route after transient lock release MUST heal and apply: {out2}"
    assert vs.retired_floor("R2") == 2

    # Sibling route R1 must NOT be frozen after the healed retry
    del head.rv["R2"]
    del head.fh["R2"]
    dec_r1 = g.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, f"P7: sibling R1 must not stay frozen after healed retire_route retry: {dec_r1}"
    assert "run reconcile()" in out1.reason
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# P8: Fix 4 half-rebound exit (rebind_version_marker ok, bind_fence_marker fails)
# ---------------------------------------------------------------------------


def test_mustfail_r1v_p8_half_rebound_bind_fence_marker_fault_reports_and_recovers(tmp_path, monkeypatch):
    """P8 / Fable L-2 (MUST FAIL on r1u, PASS on r1v):
    Fault `versions.bind_fence_marker` ONCE during `recover_version_store()` on a verifier built
    with `require_reconcile=False` (proving `mark_restored()` behaviourally without any spy).
    - On r1u: returns generic 'durable rebind failed', does NOT call `mark_restored()`, does NOT
      give the recovery steps, and leaves sibling R2 openable without reconcile!
    - On r1v: calls `mark_restored()` after `rebind_version_marker` commits, reports
      `'stores rebound on the fence side (committed)'` + recovery steps, retry reports `'already
      bound and healthy'`, `reconcile() + submit() + reconcile('R1')` opens R1, and sibling R2
      stays refused until `reconcile('R2')`."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    fs_intact = G.FenceStore(path=fp)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs_new,
        fence_store=fs_intact,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
        require_reconcile=False,
    )

    faulted = {"done": False}
    orig_bind_fence = vs_new.bind_fence_marker

    def _fault_bind_fence_once(*args, **kwargs):
        if not faulted["done"]:
            faulted["done"] = True
            raise G.GateRefused("simulated transient version-store lock busy on bind_fence_marker")
        return orig_bind_fence(*args, **kwargs)

    monkeypatch.setattr(vs_new, "bind_fence_marker", _fault_bind_fence_once)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="p8-r1-v2")
    public.publish(r1_v2)

    out_recov = g2.recover_version_store(r1_v2)
    assert faulted["done"] is True
    assert out_recov.applied is False

    # Retry reports already bound (because rebind_version_marker already committed on FenceStore)
    out_retry = g2.recover_version_store(r1_v2)
    assert out_retry.applied is False
    assert "already bound and healthy" in out_retry.reason
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Behavioural checks FIRST: follow documented recovery steps: reconcile() -> submit(r1_v2) -> reconcile('R1')
    out_r1 = g2.reconcile(None)
    assert out_r1.applied is False  # reloads + finishes bind_fence_marker, refuses while R1 at local v0 vs head v1
    out_sub = g2.submit(r1_v2)
    assert out_sub.applied is True, f"P8: submit(same record) after reconcile reload must succeed: {out_sub}"
    head.rv["R1"] = 2
    assert g2.authorize("R1", "pay", amount=10).allow is False  # still needs reconcile('R1')!
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True

    # Behavioural proof that mark_restored() ran even with require_reconcile=False:
    # Give sibling R2 a fresh record above its recovery floor with matching head -> MUST stay refused until reconciled!
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="p8-r2-v2")
    public.publish(r2_v2)
    assert g2.submit(r2_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []
    dec_r2 = g2.authorize("R2", "pay", amount=10)
    assert dec_r2.allow is False and "reconcile" in dec_r2.reason.lower(), (
        f"P8: sibling R2 must stay refused until reconcile('R2') even with require_reconcile=False: {dec_r2}"
    )
    assert g2.reconcile("R2").applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is True

    # Reason text checks after behavioural proofs
    assert "stores rebound on the fence side (committed)" in out_recov.reason, (
        f"P8: half-rebound failure must report fence-side committed rebind: {out_recov.reason!r}"
    )
    assert "run reconcile() (reloads; may still refuse), submit() the same record, then reconcile()" in out_recov.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
