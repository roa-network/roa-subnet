"""Core build fix round 1p (CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300/2301).

Targets EVERY item in TRIAGE-R1O.md Section 4:
- H1 (HIGH; GPT H1 = Neon H1): Advance durable head watermark for EVERY valid (r, hv) in
  route_versions on EVERY verified head read (with or without route_id) via batched atomic
  `VersionStore.record_head_floors(updates)` (skipping and logging malformed entries without
  dropping valid ones; Neon L3 folded in). `_head_binding_problem` enforces a global watermark
  check across ALL routes with watermark > 0 (refusing rollback or omission of any observed route).
- M1 (MEDIUM; GPT M1): Track `durability_uncertain` on `VersionStore` and `FenceStore` across
  write failures (e.g., parent-dir fsync failure after `os.replace`); retry MUST execute a real
  file + parent-dir fsync barrier before succeeding, and `_flush_pending_floors()` clears
  `_floor_write_error` ONLY after that barrier succeeds.
- M2 (MEDIUM; GPT M2): `_store_file_lock` uses `fcntl.LOCK_EX | fcntl.LOCK_NB` with a bounded
  retry (~2 s), then raises `GateRefused("store lock busy")`. An offline one-key stop stays
  applied in memory, keeps the route frozen, keeps the stop in `uncommitted_stops`, and returns
  `Outcome(applied=True, ..., persisted=False)` so it can be persisted later. Exits never lock.
- M3 (MEDIUM; GPT M3): `recover_version_store(record)` checks spent-proof readback only for the
  route it is recovering (`record.route_id`); sibling routes with spent-proof readback errors
  stay frozen (value refused, stops preserved and never dropped) rather than blocking healthy
  routes' store recovery. `reconcile(None)` skips and reports routes with spent-proof readback
  errors and reconciles the rest.
- M4 (MEDIUM; Neon M1): `recover_version_store()` runs `_flush_pending_floors()` (returning None)
  BEFORE `append_reconcile_log` / `rebind_version_marker` / `bind_fence_marker`, and sets
  snapshotted-route sets / `_public_init_snapshot_ok` ONLY after both flush and rebind succeed.
- Cheap Ls: stop `pending_clear` resurrection in `FenceStore.save_route` (Neon L1 / Opus A2-L3);
  multi-phase `reconcile`/`recover_version_store` documentation and phase-rollback coverage
  (GPT L1 / DeepSeek L1).

Must-fail FIRST: every `test_mustfail_*` test fails on unmodified `work-r1o/work`; every
`test_control_*` test passes on both `work-r1o/work` and `work-r1p/work`.
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _verify
from test_core_r1o_fixes import _R1oPublic, _mk_verifier


def _restore_v1_top_state(verifier: G.GateVerifier, route_id: str, record: G.Record) -> None:
    """Restore an otherwise-eligible in-memory top record + reconciled status on a restarted
    verifier so any post-restart refusal is strictly attributable to durable store watermarks."""
    st = verifier._routes.setdefault(route_id, G._RouteState())
    st.top = record
    st.two_key = record
    st.top_signers = (KEY_A, KEY_B)
    st.history[G.record_hash(record)] = record
    verifier._reconciled_routes.add(route_id)
    verifier._routes_needing_reconcile.discard(route_id)


# ---------------------------------------------------------------------------
# Group 1: H1 (Confirmed H) — Sibling-route head watermark & global rollback
#          check (including restart attribution and Neon L3 malformed entries)
# ---------------------------------------------------------------------------


def test_mustfail_h1_sibling_route_rollback_refused_immediately_and_after_restart(tmp_path):
    """H1 exact two-route repro (immediate + post-restart):
    1. R1 and R2 are both open & reconciled at v1 (head_floors={R1:1, R2:1}).
    2. Restrictive two-key v2 for R2 commits at head (not applied locally, not published yet):
       head serves proven fresh route_versions={R1:1, R2:2}.
    3. authorize('R1', 'pay') runs (deciding ONLY R1, never R2): R1 stays usable on the
       consistent head, AND durable head_floors['R2'] MUST advance to 2.
    4. Head replica rolls back to {R1:1, R2:1} inside the 60s window (head==top==store==pub==1).
    5. authorize('R2', 'pay') and effective_scope('R2') MUST refuse immediately AND after a
       restart (with R2's v1 top + reconciled status restored so refusal is proven to come
       from persisted head_floors['R2'] == 2). Exits and offline stops stay open."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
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
    assert g.submit(r1_v1).applied
    assert g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile("R1").applied
    assert g.reconcile("R2").applied
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Step 2-3: Restrictive R2=v2 commits at head; ONLY R1 is queried (consistent head)
    head.rv["R2"] = 2
    dec_r1_consistent = g.authorize("R1", "pay", amount=10)
    assert dec_r1_consistent.allow is True, f"R1 must stay usable on consistent head: {dec_r1_consistent}"
    disk_before_rollback = json.loads(vp.read_text(encoding="utf-8"))

    # Step 4-5 (r1q L-4): assert the behavioural attack outcome (authorize refusal) FIRST
    # before checking the persisted watermark value directly!
    head.rv["R2"] = 1
    dec_r2 = g.authorize("R2", "pay", amount=10)
    assert dec_r2.allow is False, f"R2 rollback after R1 read MUST refuse pay: {dec_r2}"
    assert "watermark" in dec_r2.reason.lower() or "rollback" in dec_r2.reason.lower()
    assert g.effective_scope("R2") is None
    # Global check: rolled-back snapshot also refuses R1 value acts
    dec_r1_rb = g.authorize("R1", "pay", amount=10)
    assert dec_r1_rb.allow is False, f"globally rolled-back head snapshot must refuse R1 too: {dec_r1_rb}"
    assert g.versions.head_floor("R2") == 2, "authorize('R1') MUST persist sibling R2 watermark=2"
    assert disk_before_rollback["head_floors"].get("R2") == 2
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Step 6: Restart against the rolled-back head BEFORE submitting any offline stop so
    # refusal is strictly attributable to the persisted head_floors["R2"] == 2 watermark!
    g.close()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    disk_after_restart = json.loads(vp.read_text(encoding="utf-8"))
    assert disk_after_restart["head_floors"].get("R2") == 2
    assert g2.versions.head_floor("R2") == 2

    # Restore otherwise-eligible v1 top + reconciled status on g2 so ONLY the persisted watermark blocks pay
    _restore_v1_top_state(g2, "R1", r1_v1)
    _restore_v1_top_state(g2, "R2", r2_v1)
    dec_r2_restart = g2.authorize("R2", "pay", amount=10)
    assert dec_r2_restart.allow is False, f"post-restart R2 rollback MUST refuse pay: {dec_r2_restart}"
    assert "watermark" in dec_r2_restart.reason.lower() or "rollback" in dec_r2_restart.reason.lower()
    assert g2.effective_scope("R2") is None
    rec_r2_restart = g2.reconcile("R2")
    assert rec_r2_restart.applied is False
    assert "watermark" in rec_r2_restart.reason.lower() or "rollback" in rec_r2_restart.reason.lower()

    # Exits and offline one-key stops MUST stay open on both routes
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="h1-r2-stop")
    assert g2.submit(stop_r2).applied is True


def test_mustfail_h1_global_head_omission_of_sibling_route_refused(tmp_path):
    """H1 global check: once R2's watermark > 0 is observed, a later head snapshot omitting R2
    MUST be refused even when deciding R1 (exits and offline stops stay open)."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1", "R2"))
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied
    assert g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile("R1").applied
    assert g.reconcile("R2").applied

    # Observe R2=2 during an R1 read
    head.rv["R2"] = 2
    assert g.authorize("R1", "pay", amount=10).allow is True

    # Head now omits R2 altogether while keeping R1=1 (r1q L-4: assert behavioural authorize refusal FIRST)
    del head.rv["R2"]
    dec_r1 = g.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is False, f"omitting watermarked sibling route R2 must refuse R1: {dec_r1}"
    assert "watermark" in dec_r1.reason.lower() or "omitted" in dec_r1.reason.lower()
    assert g.versions.head_floor("R2") == 2
    assert g.effective_scope("R1") is None
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_mustfail_h1_record_head_floors_batched_atomic_and_skips_malformed_l3(tmp_path, monkeypatch, caplog):
    """H1 + Neon L3: VersionStore.record_head_floors(updates) performs ONE atomic write for all
    valid monotonic updates while skipping and logging malformed entries; verified head reads
    with a malformed sibling entry still persist valid watermarks."""
    vp = tmp_path / "batch.v"
    vs = G.VersionStore.init(vp)
    assert hasattr(vs, "record_head_floors"), "VersionStore must implement batched record_head_floors()"

    writes: list[dict] = []
    real_atomic = G._atomic_write_json

    def spy_atomic(path, payload):
        writes.append(dict(payload))
        return real_atomic(path, payload)

    monkeypatch.setattr(G, "_atomic_write_json", spy_atomic)
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        vs.record_head_floors({"R1": 2, "BAD_NEG": -1, "R2": 3, "": 5, "BAD_STR": "oops"})

    assert len(writes) == 1, f"record_head_floors must perform ONE atomic write, got {len(writes)}"
    assert vs.head_floor("R1") == 2
    assert vs.head_floor("R2") == 3
    assert any("invalid" in r.getMessage().lower() or "malformed" in r.getMessage().lower() for r in caplog.records)

    # Monotonic: lower updates are no-ops (0 atomic writes)
    writes.clear()
    vs.record_head_floors({"R1": 1, "R2": 2})
    assert len(writes) == 0
    assert vs.head_floor("R1") == 2 and vs.head_floor("R2") == 3

    # Verified head read with a malformed sibling entry still persists valid R2=2 (Neon L3)
    d2 = tmp_path / "l3"
    d2.mkdir()
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp2 = d2 / "e1.v"
    fp2 = d2 / "e1.f"
    g = _mk_verifier(
        d2,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp2),
        fence_store=G.FenceStore.init(fp2),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    public.publish(r1_v1)
    assert g.submit(r1_v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    caplog.clear()
    head.rv["R2"] = 2
    head.rv["BAD"] = -5
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g.authorize("R1", "pay", amount=10)
    assert g.versions.head_floor("R2") == 2, "malformed entry MUST NOT drop valid sibling R2 watermark"
    assert any("route_versions" in r.getMessage() for r in caplog.records)
    assert _exits_ok(g, "R1")


# ---------------------------------------------------------------------------
# Group 2: M1 (Confirmed M) — Dir-fsync retry must not acknowledge undurable write
# ---------------------------------------------------------------------------


def test_mustfail_m1_dir_fsync_failure_keeps_latch_until_real_barrier_succeeds(tmp_path, monkeypatch):
    """M1 exact repro: put VersionStore and FenceStore in SEPARATE directories; inject a
    parent-dir os.fsync failure AFTER os.replace on the VersionStore directory. Even though the
    new JSON (head_floors['R1']==2) is already on disk, retry / _flush_pending_floors() MUST keep
    the floor_write_error latch set while dir-fsync still fails, and clear it ONLY after a real
    file + parent-dir fsync barrier succeeds."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"

    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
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
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    fd_paths: dict[int, Path] = {}
    vdir_resolved = vdir.resolve()
    vp_resolved = vp.resolve()
    fail_vdir_fsync = True
    barrier_events: list[str] = []

    def spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        try:
            fd_paths[fd] = Path(path).resolve()
        except OSError:
            pass
        return fd

    def spy_fsync(fd):
        p = fd_paths.get(fd)
        if p == vdir_resolved:
            if fail_vdir_fsync:
                barrier_events.append("vdir_fsync_FAIL")
                raise OSError("simulated post-replace parent dir fsync failure")
            barrier_events.append("vdir_fsync_OK")
        elif p == vp_resolved:
            barrier_events.append("vfile_fsync_OK")
        return real_fsync(fd)

    def spy_close(fd):
        fd_paths.pop(fd, None)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    # Trigger a VersionStore write whose os.replace succeeds but parent-dir fsync fails
    head.rv["R1"] = 2
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.floor_error is not None
    # Confirm the new JSON value IS already on disk (because os.replace succeeded before dir fsync failed)
    assert json.loads(vp.read_text(encoding="utf-8"))["head_floors"].get("R1") == 2

    # Retry while vdir fsync STILL fails: latch MUST stay set (never cleared as a no-op!)
    barrier_events.clear()
    flush_err = g._flush_pending_floors()
    assert flush_err is not None, "retry must NOT acknowledge undurable write while dir-fsync still fails"
    assert g.floor_error is not None, "floor_error latch must remain set until real barrier succeeds"
    assert "vdir_fsync_FAIL" in barrier_events
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g)

    # Heal vdir fsync: retry MUST execute both file fsync and vdir fsync, then clear latch
    fail_vdir_fsync = False
    barrier_events.clear()
    flush_ok = g._flush_pending_floors()
    assert flush_ok is None, f"expected clean barrier recovery, got: {flush_ok}"
    assert g.floor_error is None
    assert "vfile_fsync_OK" in barrier_events, f"expected file fsync in barrier: {barrier_events}"
    assert "vdir_fsync_OK" in barrier_events, f"expected parent dir fsync in barrier: {barrier_events}"
    assert _exits_ok(g)


# ---------------------------------------------------------------------------
# Group 3: M2 (Confirmed M) — Bounded non-blocking flock so offline stops never stall
# ---------------------------------------------------------------------------


def test_mustfail_m2_held_lock_bounds_offline_stop_and_keeps_route_frozen(tmp_path):
    """M2 exact repro: hold the FenceStore sidecar lock from another fd/thread; an offline
    one-key stop MUST return within the bounded lock timeout (~2 s) with applied=True and
    persisted=False, keep the stop in memory & uncommitted_stops, keep value acts refused,
    and persist once the lock is released. Exits MUST never lock."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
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
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    fence_lock_path = fp.parent / f".{fp.name}.lock"
    ver_lock_path = vp.parent / f".{vp.name}.lock"
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def hold_locks():
        f_fd = os.open(str(fence_lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        v_fd = os.open(str(ver_lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(f_fd, fcntl.LOCK_EX)
            fcntl.flock(v_fd, fcntl.LOCK_EX)
            locked_ev.set()
            # Cap hold at 5.0 s so unmodified blocking r1o fails cleanly instead of hanging forever
            release_ev.wait(timeout=5.0)
        finally:
            try:
                fcntl.flock(f_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fcntl.flock(v_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(f_fd)
            os.close(v_fd)

    holder = threading.Thread(target=hold_locks, daemon=True)
    holder.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        # Exits MUST NEVER lock: all 6 return almost instantaneously even while both locks are held
        t_exit0 = time.monotonic()
        assert _exits_ok(g)
        assert (time.monotonic() - t_exit0) < 0.25, "exit acts must never wait on store locks"

        # Offline one-key stop while FenceStore lock is held MUST return within ~2 s bound
        stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="m2-offline-stop")
        h_stop = G.record_hash(stop)
        t0 = time.monotonic()
        out = g.submit(stop)
        elapsed = time.monotonic() - t0

        assert elapsed < 3.5, f"offline stop stalled too long under held flock ({elapsed:.2f}s)"
        assert out.applied is True, f"offline stop must still apply in memory: {out}"
        assert getattr(out, "persisted", None) is False, f"stop must report persisted=False when lock busy: {out}"
        assert h_stop in g.one_key_hashes("R1"), "stop must remain in memory fence"
        assert h_stop in g._routes["R1"].uncommitted_stops, "unsaved stop must stay in uncommitted_stops"
        assert g.authorize("R1", "pay", amount=10).allow is False
        assert g.effective_scope("R1") is None
        assert _exits_ok(g)
    finally:
        release_ev.set()
        holder.join(timeout=5.0)
        assert not holder.is_alive()

    # Once the lock is released, re-submitting or reconciling persists the stop durably
    out_retry = g.submit(stop)
    assert out_retry.applied is True
    assert out_retry.persisted is True
    assert g.reconcile("R1").applied is True
    reloaded = G.FenceStore(path=fp, exclusive_owner=False).load_all()
    assert h_stop in reloaded["R1"][0], "stop must be persisted on disk after lock release"
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g)


def test_mustfail_m2_direct_store_lock_timeout_raises_store_lock_busy(tmp_path):
    """M2 direct store check: VersionStore write under a held sidecar lock raises
    GateRefused('store lock busy') within the bounded timeout."""
    vp = tmp_path / "busy.v"
    vs = G.VersionStore.init(vp)
    lock_path = vp.parent / f".{vp.name}.lock"
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def hold():
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_ev.set()
            release_ev.wait(timeout=5.0)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        t0 = time.monotonic()
        with pytest.raises(G.GateRefused, match="store lock busy"):
            vs.raise_to("R1", 1)
        elapsed = time.monotonic() - t0
        assert elapsed < 3.5, f"VersionStore lock timeout exceeded bound ({elapsed:.2f}s)"
    finally:
        release_ev.set()
        holder.join(timeout=5.0)
        assert not holder.is_alive()


# ---------------------------------------------------------------------------
# Group 4: M3 (Confirmed M) — Missing R2 spent receipt must not block R1
#          store recovery or reconcile(None)
# ---------------------------------------------------------------------------


def test_mustfail_m3_missing_r2_receipt_does_not_block_r1_recovery_or_reconcile(tmp_path):
    """M3 exact two-route repro:
    - R1 and R2 open at v1.
    - R2 clears a stop at v2, moves to v3, and has an active stop still in its fence.
    - R2's historical clearing receipt (R2, v2) goes missing on public records.
    - VersionStore is lost and replaced via VersionStore.init(vp) while FenceStore is intact.
    - recover_version_store(r1_v2) MUST succeed for healthy R1; reconcile(None) MUST skip &
      report R2 while reconciling and reopening R1.
    - R2 MUST stay frozen (pay refused, effective_scope None, reconcile('R2') refused) and
      MUST keep its active stop (never dropped)."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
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
    assert g.submit(r1_v1).applied
    assert g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile("R1").applied
    assert g.reconcile("R2").applied

    # R2: admit stop1, clear it with v2, advance to v3, then admit active stop2 (never cleared)
    r2_stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r2-stop1")
    h_r2_stop1 = G.record_hash(r2_stop1)
    assert g.submit(r2_stop1).applied
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v2", cleared=(h_r2_stop1,))
    public.publish(r2_v2)
    assert g.submit(r2_v2).applied
    head.rv["R2"] = 2
    assert g.reconcile("R2").applied

    r2_v3 = rec(3, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v3")
    public.publish(r2_v3)
    assert g.submit(r2_v3).applied
    head.rv["R2"] = 3
    assert g.reconcile("R2").applied

    r2_active_stop = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r2-active")
    h_r2_active = G.record_hash(r2_active_stop)
    assert g.submit(r2_active_stop).applied
    assert h_r2_active in head.fh["R2"]

    # Historical receipt for R2's spent proof (R2, 2) goes missing on own-node public record!
    del public._entries[("R2", 2)]

    # VersionStore is lost and re-initialized while FenceStore stays intact
    g.close()
    vp.unlink()
    G.VersionStore.init(vp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )

    # Attempting to recover the BROKEN route R2 itself MUST still fail closed!
    r2_v4 = rec(4, "open", scope(routes=("R2",), limit=120), route="R2", rid="r2-v4")
    public.publish(r2_v4)
    assert g2.recover_version_store(r2_v4).applied is False
    # Clean up r2_v4 from public so head R2=3 matches public R2=3 for R1 recovery
    del public._entries[("R2", 4)]

    # Healthy route R1 recovers cleanly despite R2's missing receipt!
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=120), route="R1", rid="r1-v2")
    public.publish(r1_v2)
    rec_out = g2.recover_version_store(r1_v2)
    assert rec_out.applied is True, f"R2's missing receipt must not block R1 recovery: {rec_out}"
    head.rv["R1"] = 2

    # reconcile(None) MUST skip & report R2 while reconciling and reopening R1!
    reconcile_all = g2.reconcile(None)
    assert reconcile_all.applied is True, f"reconcile(None) must reconcile healthy R1: {reconcile_all}"
    assert "R2" in getattr(reconcile_all, "skipped_routes", ()), f"R2 must be reported in skipped_routes: {reconcile_all}"
    assert "R2" in reconcile_all.reason

    # R1 reopened
    assert g2.authorize("R1", "pay", amount=50).allow is True
    assert g2.effective_scope("R1") is not None

    # R2 stayed frozen and kept its active stop (both in memory and on disk)
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.effective_scope("R2") is None
    assert g2.reconcile("R2").applied is False
    assert h_r2_active in g2.one_key_hashes("R2"), "R2's active stop must never be dropped"
    disk_r2_fence = G.FenceStore(path=fp, exclusive_owner=False).load_all()["R2"][0]
    assert h_r2_active in disk_r2_fence, "R2's active stop must stay persisted on disk"

    # Exits and offline stops stay open on both routes
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
    extra_stop = rec(5, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m3-r2-extra")
    assert g2.submit(extra_stop).applied is True


# ---------------------------------------------------------------------------
# Group 5: M4 (Confirmed M) — recover_version_store flushes BEFORE rebind/flags
# ---------------------------------------------------------------------------


def test_mustfail_m4_recover_version_store_flushes_before_rebind_and_retry_succeeds(tmp_path):
    """M4 exact repro: inject a flush failure during recover_version_store(); NOTHING may be
    rebound (FenceStore.version_marker unchanged, reconcile_log unchanged, VersionStore
    fence_marker unbound, snapshot flags unchanged), and retrying recover_version_store() after
    the disk recovers MUST succeed cleanly."""

    class _FailRecFlushVersionStore(G.VersionStore):
        def __init__(self, path):
            super().__init__(path=path)
            self.fail_rec_routes: set[str] = set()

        def record_recovery_floor(self, route_id: str, version: int) -> None:
            if route_id in self.fail_rec_routes:
                raise OSError("simulated disk error flushing recovery floor")
            super().record_recovery_floor(route_id, version)

    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g1 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    v1 = rec(1, "open", scope(limit=100))
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(v1)
    public.publish(r2_v1)
    assert g1.submit(v1).applied
    assert g1.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g1.reconcile("R1").applied
    assert g1.reconcile("R2").applied

    g1.close()
    old_vm = G.FenceStore(path=fp).version_marker
    old_log_len = len(G.FenceStore(path=fp).load_reconcile_log())

    # Simulate VersionStore loss and replacement; R2 is already at highest=1 on vs_new so
    # recover_version_store's pre-rebind recovery_floor loop skips R2 while _flush_pending_floors()
    # still flushes R2's pending recovery floor — isolating the M4 flush-vs-rebind ordering!
    vp.unlink()
    G.VersionStore.init(vp)
    vs_new = _FailRecFlushVersionStore(vp)
    vs_new.raise_to("R2", 1)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs_new,
        fence_store=G.FenceStore(path=fp),
    )
    g2._head_init_floors["R2"] = 1
    g2._floor_write_error = "pending floor write failure on R2"
    g2._public_snapshotted_routes.discard("R1")
    g2._head_snapshotted_routes.discard("R1")
    g2._public_init_snapshot_ok = False
    vs_new.fail_rec_routes.add("R2")

    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    out1 = g2.recover_version_store(v2)
    assert out1.applied is False
    assert g2.floor_error is not None

    # NOTHING was rebound or flagged before the flush succeeded!
    assert G.FenceStore(path=fp, exclusive_owner=False).version_marker == old_vm, "FenceStore.version_marker must NOT be rebound on flush failure"
    assert len(G.FenceStore(path=fp, exclusive_owner=False).load_reconcile_log()) == old_log_len, "reconcile_log must NOT be appended on flush failure"
    assert G.VersionStore(path=vp, exclusive_owner=False)._fence_markers.get("e1") is None, "VersionStore fence_marker must NOT be bound on flush failure"
    assert "R1" not in g2._public_snapshotted_routes, "public snapshot set must NOT be mutated on flush failure"
    assert g2._public_init_snapshot_ok is False, "_public_init_snapshot_ok must NOT be set on flush failure"
    assert _exits_ok(g2)

    # Disk recovers -> retry recover_version_store(v2) MUST succeed cleanly!
    vs_new.fail_rec_routes.clear()
    out2 = g2.recover_version_store(v2)
    assert out2.applied is True, f"retry after disk recovery must succeed (not 'already bound'): {out2}"
    assert g2.floor_error is None
    assert G.FenceStore(path=fp, exclusive_owner=False).version_marker == vs_new.marker
    head.rv["R1"] = 2
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=50).allow is True
    assert _exits_ok(g2)


# ---------------------------------------------------------------------------
# Group 6: Cheap Ls — Neon L1 pending_clear resurrection + GPT L1 multi-phase
# ---------------------------------------------------------------------------


def test_mustfail_l1_complete_clear_does_not_resurrect_pending_clear_on_disk(tmp_path):
    """Neon L1 / Opus A2-L3: when complete_clear() removes a two-key revoke whose
    cleared_one_key_ids named a hash not present in local state.fence, FenceStore.save_route()
    MUST NOT resurrect the deleted pending_clear entry on disk."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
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
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    stop1 = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="l1-stop1")
    h_stop1 = G.record_hash(stop1)
    assert g.submit(stop1).applied

    # Two-key revoke naming both local stop1 AND a second canonical hash never seen locally
    never_seen_hash = "0x" + ("ab" * 32)
    rev2 = rec(2, "revoke", scope(acts=()), keys=(KEY_A, KEY_B), rid="l1-rev2", cleared=(h_stop1, never_seen_hash))
    out_rev = g.submit(rev2)
    assert out_rev.applied is True
    assert 2 in g._routes["R1"].pending_clear

    # Publish rev2 and complete_clear
    public.publish(rev2)
    assert g.complete_clear("R1", 2) is True
    assert 2 not in g._routes["R1"].pending_clear

    # On disk AND after reload, pending_clear[2] MUST stay gone (never resurrected!)
    g.close()
    disk_pending = G.FenceStore(path=fp).load_all()["R1"][2]
    assert 2 not in disk_pending, f"save_route resurrected deleted pending_clear on disk: {disk_pending}"

    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    assert 2 not in g2._routes["R1"].pending_clear
    assert _exits_ok(g2)


# ---------------------------------------------------------------------------
# Group 7: Controls (MUST pass on both r1o and r1p)
# ---------------------------------------------------------------------------


def test_control_r1p_multi_phase_reconcile_refuses_mid_phase_rollback(tmp_path):
    """GPT L1 control: if the committed head rolls back between Phase 1 (raw_head) and
    Phase 3 (post_head) of reconcile(), Phase 3 refuses via the watermark persisted in Phase 1."""

    class _RollingBackReconcileHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.rollback_after_first_read = False
            self.phase_reads = 0

        def read(self):
            d = super().read()
            if self.rollback_after_first_read:
                self.phase_reads += 1
                if self.phase_reads >= 2:
                    d["route_versions"]["R1"] = 1
            return d

    public = _R1oPublic(zero_routes=("R1",))
    head = _RollingBackReconcileHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1",))
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    # Head advertises R1=2 on Phase 1 read, then rolls back to R1=1 on Phase 3 post_head read
    head.rv["R1"] = 2
    head.rollback_after_first_read = True
    head.phase_reads = 0
    out = g.reconcile("R1")
    assert out.applied is False
    assert _exits_ok(g)


def test_control_r1p_consistent_two_route_operation_and_exits_open(tmp_path):
    """Control: on a consistent head {R1:1, R2:2}, R1 stays usable for pay while R2 awaits v2,
    and all 6 exit acts + offline stops stay open on both routes."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1", "R2"))
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied
    assert g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile("R1").applied
    assert g.reconcile("R2").applied

    # Consistent head advance on R2 only: R1 stays usable, R2 refuses until v2 applied
    head.rv["R2"] = 2
    assert g.authorize("R1", "pay", amount=25).allow is True
    assert g.authorize("R2", "pay", amount=25).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
    stop_r1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ctrl-r1-stop")
    assert g.submit(stop_r1).applied is True
    assert g.authorize("R1", "pay", amount=25).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
