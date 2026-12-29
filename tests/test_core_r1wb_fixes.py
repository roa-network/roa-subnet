"""Core build fix round 1w-b (owner ruling #15146 — audit Medium fixes on r1w).

Every audit Medium item has a test that FAILS on r1w FIRST (for its intended behavioural defect,
never on missing attributes or import errors) and PASSES on r1w-b, plus controls and unconditional
exit-act checks:
 1. Item 1: owner-lock I/O error (EROFS/EACCES) at VersionStore/FenceStore construction must NOT
    prevent verifier construction or serving the 6 EXIT_ACTS and offline one-key stops; value acts
    stay refused with errno surfaced, and clearing the fault heals on the same handles. Control:
    live single-owner contention ('already owned') STILL raises GateRefused at construction.
 2. Item 2: `save_route()` reading the side journal before the main write must NOT block
    persisting a new one-key stop to the main FenceStore when the route has a pending-clear
    tombstone and the journal faults (lstat EIO or corrupt journal); the stop persists
    (`persisted=True`), `_journal_probe_error` latches, value acts fail closed, exits stay open,
    and clearing the fault + `reconcile(None)` heals.
 3. Item 3: fork-safe single-owner lock — record owner PID; a forked child must refuse inherited
    store handle use (`GateRefused`) and must NEVER release the parent's `flock` via `close()` or
    `__del__()` (verified by a third fresh process still being refused until the parent closes).
 4. Item 4: `retire_route()` rollback after `os.replace` — when
    `retire_head_floor()` fails AFTER `os.replace` (e.g. parent-dir `os.fsync` EIO), re-read the
    retired floor from disk; KEEP the retired proof if the floor landed (so proof + floor agree
    and VersionStore-loss recovery never wedges), and roll back ONLY if confirmed absent (control).
 5a. Item 5a: journal-lock coverage gap in `save_route()` and `save_retired_proof()` — hold
     main -> journal lock even when the journal is initially absent and keep it held through
     `_write_raw()` so a synthetic journal-only admission at the observation/write boundary cannot
     interleave before the main FenceStore commit.
 5b. Item 5b: stop preservation when clearing-proof readback is unavailable — raw disk `spent`
     (and historically admitted `state.spent` whose receipt is now unavailable) must NOT justify
     dropping a journaled/active stop during `compact_stop_journal()`, `save_route()`, or
     `_load_fence_store()`; signed stop bytes survive unrelated saves/compactions and the route
     stays blocked until readback recovers.

TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import errno
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope
from test_core_r1j_fixes import _exits_ok, _verify
from test_core_r1o_fixes import _mk_verifier
from test_core_r1s_fixes import _setup_open_r1_r2
from test_core_r1u_fixes import _patch_stat_for_path


def _close_if_supported(obj) -> None:
    fn = getattr(obj, "close", None)
    if callable(fn):
        fn()


def _open_peer_fence_store(fp: Path) -> G.FenceStore:
    if "exclusive_owner" in inspect.signature(G.FenceStore.__init__).parameters:
        return G.FenceStore(path=fp, exclusive_owner=False)
    return G.FenceStore(path=fp)


# ---------------------------------------------------------------------------
# 1. Owner-lock I/O error at construction keeps exits & offline stops open
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "err_name,err_no",
    [
        ("EROFS", errno.EROFS),
        ("EACCES", errno.EACCES),
    ],
)
def test_mustfail_r1wb_1_owner_lock_io_error_at_ctor_keeps_exits_and_offline_stops_open(
    tmp_path, monkeypatch, err_name, err_no
):
    """Item 1 (MUST FAIL on r1w, PASS on r1w-b):
    Simulate a read-only or unwritable store directory (`os.open` raising EROFS/EACCES ONLY on
    `.owner` lock paths) during daemon restart:
    - On r1w: `VersionStore(vp)` / `FenceStore(fp)` raises `GateRefused` at construction, so no
      `GateVerifier` exists to serve the 6 EXIT_ACTS or offline one-key stops!
    - On r1w-b: both stores and `GateVerifier` construct without raising, all 6 EXIT_ACTS stay
      allowed, an offline one-key stop applies (`applied=True, persisted=False`), value acts stay
      refused with errno text surfaced, and clearing the fault heals cleanly on the SAME handles
      (and subsequently enforces the single-owner lock against a second open)."""
    g1, public, head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    v_owner = G._owner_lock_path(vp)
    f_owner = G._owner_lock_path(fp)
    owner_paths = {os.fspath(v_owner), os.fspath(f_owner)}
    real_open = os.open

    def spy_open(path, flags, mode=0o777, *a, **kw):
        if os.fspath(path) in owner_paths:
            raise OSError(err_no, f"simulated {err_name} on owner lock", os.fspath(path))
        return real_open(path, flags, mode, *a, **kw)

    monkeypatch.setattr(os, "open", spy_open)

    # MUST NOT raise on read-only/unwritable owner-lock I/O fault
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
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

    # All 6 EXIT_ACTS stay open
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Value acts MUST stay refused with errno surfaced
    dec_pay = g2.authorize("R1", "pay", amount=10)
    assert dec_pay.allow is False
    out_rec_fault = g2.reconcile(None)
    assert out_rec_fault.applied is False
    assert f"errno={err_name}" in dec_pay.reason or f"errno={err_name}" in out_rec_fault.reason, (
        f"expected errno={err_name} in refusal, got dec={dec_pay}, rec={out_rec_fault}"
    )

    # Offline one-key stop MUST still be admitted (in memory, persisted=False)
    head_orig_read = head.read
    head.read = lambda: (_ for _ in ()).throw(RuntimeError("head offline"))
    stop_off = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1wb1-off-{err_name}")
    h_off = G.record_hash(stop_off)
    out_off = g2.submit(stop_off)
    assert out_off.applied is True
    assert out_off.persisted is False
    assert h_off in g2.one_key_hashes("R1")
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Remove fault -> same handles heal, acquire owner locks, commit offline stop, and open sibling R2
    monkeypatch.undo()
    head.read = head_orig_read

    r1_v2 = rec(
        2,
        "open",
        scope(routes=("R1",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"r1wb1-r1-v2-{err_name}",
        cleared=(h_off,),
    )
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid=f"r1wb1-r2-v2-{err_name}")
    public.publish(r1_v2)
    public.publish(r2_v2)
    # First reconcile acquires locks and commits the offline stop; then submit v2 and reconcile
    g2.reconcile(None)
    assert g2.submit(r1_v2).applied is True
    assert g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    head.fh["R1"] = []
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert g2.authorize("R2", "pay", amount=10).allow is True

    # Once healed, the single-owner lock IS now held and refuses a second live open
    with pytest.raises(G.GateRefused, match=r"already owned|single-owner lock"):
        G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused, match=r"already owned|single-owner lock"):
        G.FenceStore(path=fp)
    _close_if_supported(g2)


def test_control_r1wb_1_live_owner_contention_still_raises_at_ctor(tmp_path):
    """Control for item 1 (passes on both r1w and r1w-b): live lock contention ('already owned')
    MUST still raise GateRefused at VersionStore/FenceStore construction."""
    g1, _public, _head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    with pytest.raises(G.GateRefused, match=r"already owned"):
        G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused, match=r"already owned"):
        G.FenceStore(path=fp)
    _close_if_supported(g1)


# ---------------------------------------------------------------------------
# 2. save_route journal fault + tombstone must still persist a new one-key stop
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fault_kind", ["lstat_EIO", "corrupt_journal"])
def test_mustfail_r1wb_2_save_route_journal_fault_with_tombstone_still_persists_one_key_stop(
    tmp_path, monkeypatch, fault_kind
):
    """Item 2 (MUST FAIL on r1w, PASS on r1w-b):
    Build a completed pending-clear tombstone on R1 (`completed_pending_clears` non-empty). Then
    fault the side journal (`os.lstat` EIO on `.stopjournal` OR a corrupt `.stopjournal`) and
    submit a NEW offline one-key stop on R1:
    - On r1w: `save_route()` reads the journal BEFORE writing the main store, raises, returns
      `persisted=False`, and the new stop is NOT persisted to the on-disk main FenceStore!
    - On r1w-b: `save_route()` preserves all pending entries conservatively, STILL writes the main
      FenceStore (`persisted=True`, stop hash durable in on-disk JSON), latches
      `journal_probe_error`, refuses value acts on R1 and sibling R2, keeps all 6 exits open, and
      heals cleanly once the fault is cleared and `reconcile(None)` runs."""
    g, public, head, _vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Create a real completed_pending_clears tombstone on R1
    stop1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1wb2-s1-{fault_kind}")
    h1 = G.record_hash(stop1)
    assert g.submit(stop1).applied is True

    rev2 = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"r1wb2-rev2-{fault_kind}",
        cleared=(h1,),
    )
    out_rev2 = g.submit(rev2)
    assert out_rev2.applied is True and out_rev2.pending_clear == (h1,)
    public.publish(rev2)
    head.rv["R1"] = 2
    head.fh["R1"] = []
    assert g.complete_clear("R1", 2) is True

    open3 = rec(3, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid=f"r1wb2-o3-{fault_kind}")
    public.publish(open3)
    assert g.submit(open3).applied is True
    head.rv["R1"] = 3
    assert g.reconcile(None).applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Now inject the side-journal fault
    jpath = G._stop_journal_path(fp)
    if fault_kind == "lstat_EIO":
        _patch_stat_for_path(monkeypatch, jpath, lambda: OSError(errno.EIO, "simulated journal EIO", str(jpath)))
    else:
        jpath.write_text("{corrupt-journal-line\n", encoding="utf-8")

    # Submit a NEW offline one-key stop on R1 (tombstone set for R1 is non-empty!)
    stop_new = rec(4, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1wb2-new-{fault_kind}")
    h_new = G.record_hash(stop_new)
    out_new = g.submit(stop_new)
    assert out_new.applied is True
    # MUST-FAIL on r1w: main-store write MUST succeed even though R1 has a tombstone & journal faults
    assert out_new.persisted is True, (
        f"new one-key stop must still persist to main FenceStore despite tombstone + {fault_kind}; got: {out_new}"
    )
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert h_new in disk_f["routes"]["R1"]["fence"], (
        f"new one-key stop hash must be durable on disk in main FenceStore; got: {disk_f['routes']['R1']['fence']}"
    )

    # P6 latch must be active: value acts refused on R1 & sibling R2; exits stay open
    assert g.journal_probe_error is not None
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Clear fault -> reconcile(None) heals sibling R2 while R1 remains stopped by h_new
    if fault_kind == "lstat_EIO":
        monkeypatch.undo()
    else:
        jpath.unlink(missing_ok=True)
    assert g.reconcile(None).applied is True
    assert g.journal_probe_error is None
    assert g.authorize("R2", "pay", amount=10).allow is True
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert h_new in g.one_key_hashes("R1")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. Fork-safe single-owner lock
# ---------------------------------------------------------------------------


def test_mustfail_r1wb_3_fork_safe_owner_lock_refuses_child_use_and_preserves_parent_lock(tmp_path):
    """Item 3 (MUST FAIL on r1w, PASS on r1w-b):
    When a process owning `VersionStore` / `FenceStore` forks:
    1. The forked child MUST fail closed (`GateRefused`) on any inherited store operation
       (`vs.highest`, `fs.load_all`, `fs.append_stop_journal`, value `authorize`).
    2. Calling `g.close()` / `vs.close()` / `fs.close()` (and `__del__`) in the forked child MUST
       NOT execute `LOCK_UN` on the parent's open file description — a third fresh process MUST
       still be refused with `GateRefused` ('already owned') until the original parent closes!
    3. Once the parent calls `close()`, a fresh process acquires both locks cleanly."""
    if not hasattr(os, "fork"):
        pytest.skip("os.fork not available on this platform")

    g1, _public, _head, vp, fp, vs1, fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop_sample = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1wb3-fork-stop")

    # Sub-phase A: child tests inherited store operations AND calls explicit close()
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        results = {}
        try:
            vs1.highest("R1")
            results["vs_highest"] = "ALLOWED"
        except G.GateRefused as exc:
            results["vs_highest"] = f"REFUSED:{exc}"
        except Exception as exc:  # noqa: BLE001
            results["vs_highest"] = f"ERR:{type(exc).__name__}:{exc}"

        try:
            fs1.load_all()
            results["fs_load_all"] = "ALLOWED"
        except G.GateRefused as exc:
            results["fs_load_all"] = f"REFUSED:{exc}"
        except Exception as exc:  # noqa: BLE001
            results["fs_load_all"] = f"ERR:{type(exc).__name__}:{exc}"

        try:
            fs1.append_stop_journal(stop_sample, base_known=True)
            results["fs_journal"] = "ALLOWED"
        except G.GateRefused as exc:
            results["fs_journal"] = f"REFUSED:{exc}"
        except Exception as exc:  # noqa: BLE001
            results["fs_journal"] = f"ERR:{type(exc).__name__}:{exc}"

        # Exits still allowed even in child; value acts refused
        results["exit_leave"] = g1.authorize("R1", "leave").allow
        results["pay_allow"] = g1.authorize("R1", "pay", amount=10).allow

        # Explicitly close inherited handles in child — must NOT unlock parent's flock!
        g1.close()
        vs1.close()
        fs1.close()
        os.write(w_fd, json.dumps(results).encode("utf-8"))
        os.close(w_fd)
        os._exit(0)

    os.close(w_fd)
    raw_chunks = []
    while True:
        chunk = os.read(r_fd, 4096)
        if not chunk:
            break
        raw_chunks.append(chunk)
    os.close(r_fd)
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    child_res = json.loads(b"".join(raw_chunks).decode("utf-8"))

    # Child MUST have refused every inherited store operation
    assert child_res["vs_highest"].startswith("REFUSED:"), f"forked child used parent VersionStore: {child_res}"
    assert child_res["fs_load_all"].startswith("REFUSED:"), f"forked child used parent FenceStore: {child_res}"
    assert child_res["fs_journal"].startswith("REFUSED:"), f"forked child used parent stop journal: {child_res}"
    assert child_res["exit_leave"] is True
    assert child_res["pay_allow"] is False

    # Sub-phase B: second forked child lets __del__ run directly (no explicit close)
    pid2 = os.fork()
    if pid2 == 0:
        vs1.__del__()
        fs1.__del__()
        os._exit(0)
    _, status2 = os.waitpid(pid2, 0)
    assert os.WIFEXITED(status2) and os.WEXITSTATUS(status2) == 0

    # CRITICAL: Third fresh process MUST STILL be refused while parent owns the stores!
    repo_root = str(Path(__file__).resolve().parents[1])
    probe_code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from roa.common import gate_rv as G; "
        "out = {}; "
        "\nfor name, cls, p in [('vs', G.VersionStore, sys.argv[2]), ('fs', G.FenceStore, sys.argv[3])]:\n"
        "    try:\n"
        "        h = cls(path=p); h.close(); out[name] = 'ACQUIRED'\n"
        "    except G.GateRefused as e:\n"
        "        out[name] = f'REFUSED:{e}'\n"
        "import json; print(json.dumps(out))\n"
    )
    proc_held = subprocess.run(
        [sys.executable, "-c", probe_code, repo_root, str(vp), str(fp)],
        capture_output=True,
        text=True,
        check=True,
    )
    held_res = json.loads(proc_held.stdout.strip())
    assert held_res["vs"].startswith("REFUSED:"), f"fork child released parent VersionStore lock: {held_res}"
    assert held_res["fs"].startswith("REFUSED:"), f"fork child released parent FenceStore lock: {held_res}"

    # Parent still works normally while open
    assert g1.authorize("R1", "pay", amount=10).allow is True

    # After parent closes cleanly, a fresh process acquires both locks
    g1.close()
    proc_free = subprocess.run(
        [sys.executable, "-c", probe_code, repo_root, str(vp), str(fp)],
        capture_output=True,
        text=True,
        check=True,
    )
    free_res = json.loads(proc_free.stdout.strip())
    assert free_res == {"vs": "ACQUIRED", "fs": "ACQUIRED"}, f"locks not released after parent close: {free_res}"


# ---------------------------------------------------------------------------
# 4. retire_route rollback after os.replace (post-replace dir fsync fault)
# ---------------------------------------------------------------------------


def test_mustfail_r1wb_4_retire_route_after_replace_fsync_fault_keeps_proof_when_floor_landed(
    tmp_path, monkeypatch
):
    """retire_route rollback (MUST FAIL on r1w, PASS on r1w-b):
    Fault parent-dir `os.fsync` with EIO ONCE right AFTER `os.replace` onto the VersionStore path
    inside `VersionStore.retire_head_floor()`:
    - On r1w: `retire_route()` unconditionally calls `rollback_retired_proof()`, creating an
      inverse dangle (retired floor on disk, proof deleted) that wedges subsequent
      `recover_version_store()` if VersionStore is lost!
    - On r1w-b: `retire_route()` re-reads the on-disk retired floor, sees it landed (`>= v`),
      KEEPS the retired proof in `FenceStore`, stays fail-closed while durability is uncertain
      (exits open), and after the barrier + head drop, sibling R1 opens, R2 stays retired, a
      restarted verifier agrees, and VersionStore-loss `recover_version_store()` succeeds cleanly."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1wb4-ret-r2")
    public.publish(ret_r2)

    real_replace = os.replace
    real_fsync = os.fsync
    orig_retire_head_floor = vs.retire_head_floor
    state_spy = {"in_retire": False, "replaced_vp": False, "faulted_dir_fsync": False}

    def wrapped_retire_head_floor(route_id, ver):
        state_spy["in_retire"] = True
        try:
            return orig_retire_head_floor(route_id, ver)
        finally:
            state_spy["in_retire"] = False

    def spy_replace(src, dst, *a, **kw):
        res = real_replace(src, dst, *a, **kw)
        if state_spy["in_retire"] and os.fspath(dst) == os.fspath(vp):
            state_spy["replaced_vp"] = True
        return res

    def spy_fsync(fd):
        if state_spy["in_retire"] and state_spy["replaced_vp"] and not state_spy["faulted_dir_fsync"]:
            state_spy["faulted_dir_fsync"] = True
            raise OSError(errno.EIO, "simulated post-replace parent-dir fsync EIO")
        return real_fsync(fd)

    monkeypatch.setattr(vs, "retire_head_floor", wrapped_retire_head_floor)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)

    out_ret = g.retire_route(ret_r2)
    assert state_spy["replaced_vp"] is True and state_spy["faulted_dir_fsync"] is True
    assert out_ret.applied is False
    assert out_ret.persisted is False

    # While durability is uncertain: value acts on BOTH R1 and R2 refused; all 6 exits open
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # MUST-FAIL on r1w: retired floor landed on disk -> retired proof MUST be KEPT in agreement!
    monkeypatch.undo()
    assert vs.retired_floor("R2") == 2
    proofs_after = fs.load_retired_proofs()
    assert "R2" in proofs_after and G.record_hash(proofs_after["R2"]) == G.record_hash(ret_r2), (
        f"retired floor landed on disk (2) so retired proof MUST be kept, not rolled back; got: {proofs_after}"
    )

    # Drop R2 from head + run durability barrier via reconcile(None): sibling R1 opens, R2 stays retired
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Restarted verifier agrees on both proof and retired floor
    _close_if_supported(g)
    del g
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    assert vs2.retired_floor("R2") == 2
    assert "R2" in fs2.load_retired_proofs()
    vs2.close()
    fs2.close()

    # VersionStore-loss recovery with R2 omitted from head MUST accept the kept proof (no wedge!)
    vp.unlink()
    vs3 = G.VersionStore.init(vp)
    fs3 = G.FenceStore(path=fp)
    g3 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs3,
        fence_store=fs3,
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1wb4-r1-v2")
    public.publish(r1_v2)
    out_rec = g3.recover_version_store(r1_v2)
    assert out_rec.applied is True, f"recover_version_store must accept kept retired proof for R2; got: {out_rec}"
    head.rv["R1"] = 2
    assert g3.reconcile(None).applied is True
    assert g3.authorize("R1", "pay", amount=10).allow is True
    assert g3.authorize("R2", "pay", amount=10).allow is False
    _close_if_supported(g3)


def test_control_r1wb_4_retire_route_pre_replace_fault_still_rolls_back_proof(tmp_path, monkeypatch):
    """Control for #4 (passes on both r1w and r1w-b): when `retire_head_floor()` fails BEFORE
    `os.replace` (floor confirmed absent on disk), `retire_route()` STILL rolls back the proof and
    direct retry heals without any reconcile prerequisite (#14713(b))."""
    g, public, head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1wb4-ctrl-ret")
    public.publish(ret_r2)

    orig_retire = vs.retire_head_floor

    def fail_before_replace(route_id, ver):
        raise G.GateRefused("simulated pre-replace failure")

    monkeypatch.setattr(vs, "retire_head_floor", fail_before_replace)
    out_fail = g.retire_route(ret_r2)
    assert out_fail.applied is False and out_fail.persisted is False
    assert "R2" not in fs.load_retired_proofs()
    assert vs.retired_floor("R2") == 0

    monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
    out_ok = g.retire_route(ret_r2)
    assert out_ok.applied is True
    assert vs.retired_floor("R2") == 2
    assert "R2" in fs.load_retired_proofs()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5a. Journal-lock coverage gap in save_route and save_retired_proof
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("journal_exists", [False, True])
def test_mustfail_r1wb_5a_save_route_holds_journal_lock_through_write_raw(
    tmp_path, monkeypatch, journal_exists
):
    """Item 5a (MUST FAIL on r1w, PASS on r1w-b):
    During `save_route()` with a pending-clear prune candidate (both when `.stopjournal` is
    initially absent and when it exists), attempt a peer `append_stop_journal()` right at the
    observation/write boundary (immediately before `_write_raw()`):
    - On r1w: the journal lock was released before `_write_raw()` (or skipped when absent), so the
      peer stop appends to the journal BEFORE `_write_raw()` commits and the guarding
      `pending_clear['2']` is DROPPED from disk!
    - On r1w-b: main -> journal lock is acquired even for an absent journal and held through
      `_write_raw()`, so the concurrent journal append cannot interleave before commit."""
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    fs_peer = _open_peer_fence_store(fp)

    # Create pending_clear['2'] on R1 naming stop_s (not yet admitted so it is a prune candidate)
    stop_s = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1wb5a-sr-{journal_exists}")
    h_s = G.record_hash(stop_s)
    rev2 = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"r1wb5a-rev2-{journal_exists}",
        cleared=(h_s,),
    )
    assert g.submit(rev2).applied is True
    head.rv["R1"] = 2

    jpath = G._stop_journal_path(fp)
    if journal_exists:
        jpath.write_bytes(b"")
    else:
        jpath.unlink(missing_ok=True)

    open3 = rec(3, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid=f"r1wb5a-o3-{journal_exists}")
    public.publish(open3)
    head.rv["R1"] = 3

    real_write_raw = fs._write_raw
    real_lock = G._store_file_lock
    boundary = {"fired": False, "peer_appended": None}

    def spy_write_raw(payload):
        if not boundary["fired"] and "R1" in payload.get("routes", {}):
            boundary["fired"] = True
            # Use a short bounded timeout for the synthetic concurrent append at the boundary
            monkeypatch.setattr(G, "_store_file_lock", lambda p, timeout=0.05: real_lock(p, timeout=0.05))
            try:
                boundary["peer_appended"] = fs_peer.append_stop_journal(stop_s, base_known=True)
            finally:
                monkeypatch.setattr(G, "_store_file_lock", real_lock)
        return real_write_raw(payload)

    monkeypatch.setattr(fs, "_write_raw", spy_write_raw)
    assert g.submit(open3).applied is True
    assert boundary["fired"] is True

    # MUST-FAIL on r1w: journal append MUST NOT have interleaved between observation and _write_raw
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    disk_pending = disk_f["routes"]["R1"]["pending_clear"]
    assert not (boundary["peer_appended"] and "2" not in disk_pending), (
        f"journal stop interleaved before _write_raw and lost guarding pending_clear['2']! "
        f"journal_exists={journal_exists}, peer_appended={boundary['peer_appended']}, pending={disk_pending}"
    )
    assert boundary["peer_appended"] is False, (
        f"journal lock must stay held through _write_raw (journal_exists={journal_exists})"
    )
    _close_if_supported(fs_peer)
    _close_if_supported(g)


@pytest.mark.parametrize("journal_exists", [False, True])
def test_mustfail_r1wb_5a_save_retired_proof_holds_journal_lock_through_write_raw(
    tmp_path, monkeypatch, journal_exists
):
    """Item 5a (MUST FAIL on r1w, PASS on r1w-b):
    During `save_retired_proof()` (both when `.stopjournal` is initially absent and when it exists),
    attempt a peer `append_stop_journal()` right at the observation/write boundary (immediately
    before `_write_raw()`):
    - On r1w: the journal lock was released before `_write_raw()` (or skipped when absent), so the
      peer stop appends BEFORE `_write_raw()` commits and the retirement proof is written while
      the journal holds an active stop!
    - On r1w-b: main -> journal lock is acquired even for an absent journal and held through
      `_write_raw()`, so the concurrent journal append cannot interleave before commit."""
    g, public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    fs_peer = _open_peer_fence_store(fp)

    jpath = G._stop_journal_path(fp)
    if journal_exists:
        jpath.write_bytes(b"")
    else:
        jpath.unlink(missing_ok=True)

    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1wb5a-ret-s-{journal_exists}")
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1wb5a-ret-{journal_exists}")
    public.publish(ret_r2)

    real_write_raw = fs._write_raw
    real_lock = G._store_file_lock
    boundary = {"fired": False, "peer_appended": None}

    def spy_write_raw(payload):
        if not boundary["fired"] and "R2" in payload.get("retired_proofs", {}):
            boundary["fired"] = True
            monkeypatch.setattr(G, "_store_file_lock", lambda p, timeout=0.05: real_lock(p, timeout=0.05))
            try:
                boundary["peer_appended"] = fs_peer.append_stop_journal(stop_r2, base_known=True)
            finally:
                monkeypatch.setattr(G, "_store_file_lock", real_lock)
        return real_write_raw(payload)

    monkeypatch.setattr(fs, "_write_raw", spy_write_raw)
    out_ret = g.retire_route(ret_r2)
    assert boundary["fired"] is True

    # MUST-FAIL on r1w: journal append MUST NOT interleave before retirement proof commits
    assert not (boundary["peer_appended"] and out_ret.applied), (
        f"journal stop interleaved before save_retired_proof _write_raw! "
        f"journal_exists={journal_exists}, peer_appended={boundary['peer_appended']}, out={out_ret}"
    )
    assert boundary["peer_appended"] is False, (
        f"journal lock must stay held through save_retired_proof _write_raw (journal_exists={journal_exists})"
    )
    _close_if_supported(fs_peer)
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5b. Stop preservation when clearing-proof readback is unavailable
# ---------------------------------------------------------------------------


def test_mustfail_r1wb_5b_unverified_spent_preserves_journal_stop_through_unrelated_compaction_and_reload(
    tmp_path,
):
    """Item 5b (MUST FAIL on r1w, PASS on r1w-b):
    Route R2 has a historical spent clearing proof (`clr_v2` for stop `S` = `h1`) on disk (and
    historically admitted into `state.spent`), while signed stop `S` is in `.stopjournal` (not in
    main `routes['R2']['fence']`). Then ONLY `clr_v2`'s historical receipt `(R2, 2)` becomes
    unavailable from own-node public readback:
    1. Reload (`_load_fence_store`) MUST re-verify `state.spent` against readback rather than
       equating historical `state.spent` with `verified_spent`, so `S` is replayed into
       `g.one_key_hashes('R2')` and R2 stays blocked.
    2. An unrelated save + compaction on sibling R1 (calling `compact_stop_journal()`) MUST NOT
       drop `S` from `.stopjournal` based on unverified raw disk `spent`!
    3. A subsequent save on R2 itself (`save_route`) MUST NOT drop `S` from disk `fence` based on
       unverified raw disk `spent`!
    4. Once receipt `(R2, 2)` becomes readable again, `reconcile('R2')` settles `h1`, compacts
       `.stopjournal`, and reopens R2 cleanly."""
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Step 1: admit stop S on R2 and clear it via published clr_v2 (putting h1 into disk spent + state.spent)
    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1wb5b-s1")
    h1 = G.record_hash(stop_s)
    assert g.submit(stop_s).applied is True

    clr_v2 = rec(
        2,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1wb5b-clr2",
        cleared=(h1,),
    )
    public.publish(clr_v2)
    assert g.submit(clr_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []

    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1wb5b-o3")
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    head.rv["R2"] = 3
    assert g.reconcile(None).applied is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Place signed stop S in the side journal (NOT in main routes['R2']['fence']) while raw disk spent has h1
    assert fs.append_stop_journal(stop_s, base_known=True) is True
    jpath = G._stop_journal_path(fp)
    assert jpath.is_file() and h1 in jpath.read_text(encoding="utf-8")

    # Step 2: Withdraw ONLY historical receipt (R2, 2) from own-node public readback
    orig_pub_read = public.read
    block_clr2 = {"active": True}

    def filtered_read(route_id, version):
        if block_clr2["active"] and route_id == "R2" and version == 2:
            return None
        return orig_pub_read(route_id, version)

    public.read = filtered_read

    # Trigger reload via reconcile("R1"): reloads all routes without admitting R2 head stops into main fence
    out_rec = g.reconcile("R1")
    assert out_rec.applied is True

    # MUST-FAIL #1 on r1w: historical state.spent must NOT hide S when current readback failed!
    assert h1 in g.one_key_hashes("R2"), (
        "reload with failed clearing-proof readback must replay journaled stop S instead of using stale state.spent"
    )
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Step 3: Trigger an UNRELATED save + compaction on sibling R1 (submit a one-key stop on R1)
    r1_stop = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A,),
        route="R1",
        rid="r1wb5b-r1-stop",
    )
    assert g.submit(r1_stop).applied is True

    # MUST-FAIL #2 on r1w: compact_stop_journal() must NOT delete S from .stopjournal on unverified raw spent!
    # CO-M1 class fix (2026-12-29): the unrelated R1 save now also flushes the sibling route's
    # journal-only stop into the MAIN fence store (the store-wide unsaved hold heals only through real
    # main persistence), so the journal MAY be compacted here — but only because S reached the main
    # fence. S must stay durable in at least one place; on r1w it was dropped from the journal on raw
    # unverified spent while absent from main (fails).
    _disk_now = json.loads(fp.read_text(encoding="utf-8"))
    journal_digests = [d for _r, d, _bk in fs.load_stop_journal()] if jpath.is_file() else []
    assert h1 in journal_digests or h1 in _disk_now["routes"]["R2"]["fence"], (
        "unrelated R1 save/compaction dropped unverified-spent stop S from .stopjournal without saving it "
        f"to the main fence: journal={journal_digests}"
    )

    # Step 4: Save on R2 itself (another one-key stop S2) must preserve S in disk fence (not drop via raw ex_spent)
    stop_s2 = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1wb5b-s2")
    h2 = G.record_hash(stop_s2)
    assert g.submit(stop_s2).applied is True
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert h1 in disk_f["routes"]["R2"]["fence"], (
        f"save_route on R2 dropped unverified-spent stop S from disk fence: {disk_f['routes']['R2']['fence']}"
    )
    assert h1 in disk_f["routes"]["R2"]["spent"], "durable clearing proof for h1 must still be retained on disk"
    assert h2 in disk_f["routes"]["R2"]["fence"]
    assert g.authorize("R2", "pay", amount=10).allow is False

    # Step 5: Restore receipt (R2, 2) + clear S2 -> reconcile settles h1 cleanly, compacts journal, reopens R2
    block_clr2["active"] = False
    public.read = orig_pub_read
    open_v4 = rec(
        4,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1wb5b-o4",
        cleared=(h2,),
    )
    public.publish(open_v4)
    assert g.submit(open_v4).applied is True
    head.rv["R2"] = 4
    head.fh["R2"] = []
    assert g.reconcile("R2").applied is True
    assert h1 not in g.one_key_hashes("R2")
    assert h2 not in g.one_key_hashes("R2")
    assert g.authorize("R2", "pay", amount=10).allow is True
    assert not jpath.is_file(), "side journal should compact cleanly once readback verifies h1"
    _close_if_supported(g)


def test_mustfail_r1wb_5b_fresh_restart_unrelated_compaction_preserves_unverified_journal_stop(tmp_path):
    """Item 5b (independent compaction-only proof; MUST FAIL on r1w, PASS on r1w-b):
    On a fresh restarted verifier where `h1` is in raw disk `spent` (not in `routes['R2']['fence']`),
    signed stop `S` (`h1`) is in `.stopjournal`, and receipt `(R2, 2)` is unavailable at startup:
    - On r1w: an unrelated save on sibling R1 calls `compact_stop_journal()`, sees `h1` in raw
      `routes['R2']['spent']`, and UNLINKS `.stopjournal` (destroying `S`'s signed bytes)!
    - On r1w-b: `compact_stop_journal()` only compacts spent digests that are readback-verified,
      so `S` survives in `.stopjournal` and R2 stays blocked until receipt `(R2, 2)` returns."""
    g1, public, head, vp, fp, _vs1, fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1wb5b2-s1")
    h1 = G.record_hash(stop_s)
    assert g1.submit(stop_s).applied is True

    clr_v2 = rec(
        2,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1wb5b2-clr2",
        cleared=(h1,),
    )
    public.publish(clr_v2)
    assert g1.submit(clr_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []

    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1wb5b2-o3")
    public.publish(open_v3)
    assert g1.submit(open_v3).applied is True
    head.rv["R2"] = 3
    assert g1.reconcile(None).applied is True

    # Write S to side journal, then close g1 to simulate restart
    assert fs1.append_stop_journal(stop_s, base_known=True) is True
    jpath = G._stop_journal_path(fp)
    assert jpath.is_file()
    _close_if_supported(g1)
    del g1

    # Withdraw receipt (R2, 2) BEFORE restarting
    orig_pub_read = public.read
    block_clr2 = {"active": True}

    def filtered_read(route_id, version):
        if block_clr2["active"] and route_id == "R2" and version == 2:
            return None
        return orig_pub_read(route_id, version)

    public.read = filtered_read

    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs2,
        fence_store=fs2,
    )
    assert h1 in g2.one_key_hashes("R2")
    assert g2.authorize("R2", "pay", amount=10).allow is False

    # Unrelated save on R1 triggers compact_stop_journal()
    r1_stop = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1wb5b2-r1-stop")
    assert g2.submit(r1_stop).applied is True

    # MUST-FAIL on r1w: .stopjournal MUST still hold S (h1) because clr_v2 failed readback — or, since the
    # CO-M1 class fix, S is in the MAIN fence store because the unrelated R1 save flushed the sibling
    # route's journal-only stop. S dropped from the journal while absent from main is the r1w failure.
    _disk_now = json.loads(fp.read_text(encoding="utf-8"))
    journal_digests = [d for _r, d, _bk in fs2.load_stop_journal()] if jpath.is_file() else []
    assert h1 in journal_digests or h1 in _disk_now["routes"]["R2"]["fence"], (
        "unrelated R1 save/compaction dropped unverified-spent stop S from .stopjournal without saving it "
        f"to the main fence: journal={journal_digests}"
    )
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Restore receipt (R2, 2) + fresh open_v4 -> reconcile("R2") settles h1, compacts .stopjournal, opens R2
    block_clr2["active"] = False
    public.read = orig_pub_read
    open_v4 = rec(4, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1wb5b2-o4")
    public.publish(open_v4)
    assert g2.submit(open_v4).applied is True
    head.rv["R2"] = 4
    assert g2.reconcile("R2").applied is True
    assert h1 not in g2.one_key_hashes("R2")
    assert g2.authorize("R2", "pay", amount=10).allow is True
    assert not jpath.is_file()
    _close_if_supported(g2)
