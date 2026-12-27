"""Core build fix round 1w (owner ruling #14976 A + #14936 P5/P6 + P4 one-owner lock).

Every carry-list item has a test that FAILS on frozen r1v FIRST (for its intended behavioural
defect, never on missing attributes or import errors) and PASSES on r1w, plus controls and
unconditional exit-act checks (P8 FIRST):
 1. P8 PRIORITY (single-handle): parent-dir fsync failure after os.replace during
    `recover_version_store()` must still flag siblings via `mark_restored()` before the rebind
    attempt so a subsequent `reconcile(target)` that heals `_fence_error` + `.uncertain` cannot
    let sibling R2 authorize without its own `reconcile("R2")`.
 2a. Pending-clear reload->save race (two-handle defense in depth): `save_route()` decides
     pending_clear pruning atomically under main-store -> side-journal lock against merged fence,
     uncommitted stops, and side journal (both peer main-store and peer journal-only variants).
 2b. Readback before evict: `_load_fence_store()` verifies own-node public-record readback before
     admitting spent digests or evicting cached/journaled active stops or allowing pruning.
 3. Stale deletion marker after failed save: `submit()` and `complete_clear()` commit
    `pending_clear` deletion and `completed_pending_clears` tombstones ONLY after `save_route()`
    succeeds (no stale tombstone deleting a guarding clear for a later-arriving stop).
 4. Conditional P3(c) skip at `_load_fence_store()`: re-admits a disk `pending_clear` entry and
    clears its tombstone whenever any hash it names is active and unspent on disk/memory/journal.
 5. Construction-time transient read error (after lstat succeeds): `OSError` during `read_text()`
    records `probe_error` with errno and heals on reload on the same handle (not sticky `_corrupt`),
    while real JSON corruption and swapped-marker stores still hard-fail.
 6. Failed end-of-submit reload: `submit()` surfaces `persisted=False` and the reload error in
    `Outcome.reason` instead of silently returning `Outcome(True, "opened or widened", persisted=True)`.
 7. One-owner store lock: default `exclusive_owner=True` takes a handle-lifetime non-blocking
    exclusive `flock` on `.<store>.owner` (same-process, same-object verifier attach, and
    cross-process child open all fail closed with `GateRefused`), releasing cleanly on `close()`.
 8. P5 locked retire recheck + proof rollback: `FenceStore.save_retired_proof()` rechecks active/
    uncommitted stops, pending_clear, and side journal under main->journal locks; if
    `VersionStore.retire_head_floor()` subsequently refuses, `retire_route()` rolls back the
    just-written proof (or latches `_fence_error` if rollback also fails) and retry heals without
    adding any reconcile prerequisite (`#14713(b)`).
 9. P6 journal probe error latch + tested owner exit: `_persist_fence()` logs at ERROR level,
    keeps `persisted=True`, and latches `journal_probe_error` (refusing value acts on all routes
    with errno+path while keeping all 6 exits and offline one-key stops open); clearing the fault
    and running `reconcile()` restores value acts cleanly.
10. P2 reconcile refusals preserve errno text from `GateRefused`.
11. `_fence_fresh()` labels VersionStore probe/read errors as version store errors, never blaming
    the local fence store.

TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import errno
import inspect
import json
import logging
import os
import subprocess
import sys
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
from test_core_r1u_fixes import _patch_stat_for_path


def _close_if_supported(obj) -> None:
    fn = getattr(obj, "close", None)
    if callable(fn):
        fn()


def _open_peer_version_store(vp: Path) -> G.VersionStore:
    if "exclusive_owner" in inspect.signature(G.VersionStore.__init__).parameters:
        return G.VersionStore(path=vp, exclusive_owner=False)
    return G.VersionStore(path=vp)


def _open_peer_fence_store(fp: Path) -> G.FenceStore:
    if "exclusive_owner" in inspect.signature(G.FenceStore.__init__).parameters:
        return G.FenceStore(path=fp, exclusive_owner=False)
    return G.FenceStore(path=fp)


# ---------------------------------------------------------------------------
# 1. P8 PRIORITY (single-handle): dir-fsync failure after replace returns before siblings flagged
# ---------------------------------------------------------------------------


def test_mustfail_r1w_1_p8_dir_fsync_failure_after_replace_flags_siblings_for_reconcile(tmp_path, monkeypatch):
    """P8 PRIORITY (single-handle; MUST FAIL on frozen r1v, PASS on r1w):
    During `recover_version_store(r1_v2)` on a `require_reconcile=False` verifier, fail parent-dir
    `os.fsync` with EIO ONLY during `rebind_version_marker()` AFTER `os.replace` has already written
    the new version_marker on disk.
    Then let `reconcile('R1')` run while head fails (healing `_fence_error` + `.uncertain` via the
    now-matching marker on disk), restore head, and advance sibling R2 to v2 above its recovery floor:
    - On r1v: `mark_restored()` was never called when `rebind_version_marker()` raised, so sibling
      `R2` authorizes `pay` WITHOUT ever running `reconcile('R2')`!
    - On r1w: `mark_restored()` runs BEFORE the rebind attempt, so sibling `R2` stays refused until
      `reconcile('R2')` succeeds, while all 6 exits remain open."""
    g1, public, head, vp, fp, _vs, _fs, _vdir, fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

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
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1w1-r1-v2")
    public.publish(r1_v2)

    # Inject a one-shot EIO on parent-directory fsync ONLY inside rebind_version_marker AFTER os.replace
    real_fsync = os.fsync
    real_replace = os.replace
    in_rebind = {"active": False, "replaced": False, "fired": False}

    orig_rebind = fs_intact.rebind_version_marker

    def wrapped_rebind(*a, **kw):
        in_rebind["active"] = True
        try:
            return orig_rebind(*a, **kw)
        finally:
            in_rebind["active"] = False

    def spy_replace(src, dst, *a, **kw):
        res = real_replace(src, dst, *a, **kw)
        if in_rebind["active"] and os.fspath(dst) == os.fspath(fp):
            in_rebind["replaced"] = True
        return res

    def spy_fsync(fd):
        if in_rebind["active"] and in_rebind["replaced"] and not in_rebind["fired"]:
            # Parent dir fd is opened right after os.replace inside _atomic_write_json
            in_rebind["fired"] = True
            raise OSError(errno.EIO, "simulated post-replace parent-dir fsync EIO")
        return real_fsync(fd)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", wrapped_rebind)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)

    out_recov = g2.recover_version_store(r1_v2)
    monkeypatch.undo()
    assert in_rebind["fired"] is True, "test setup must trigger post-replace dir fsync failure"
    assert out_recov.applied is False
    assert "durable rebind failed" in out_recov.reason.lower()
    # Confirm os.replace DID already commit the new version_marker on disk
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert disk_f["version_marker"] == vs_new.marker

    # Now run reconcile('R1') while head raises: this loads the matching marker (clearing _fence_error),
    # binds vs_new, and runs _flush_pending_floors() (clearing .uncertain), then refuses on head!
    orig_head_read = head.read
    head.read = lambda: (_ for _ in ()).throw(RuntimeError("head briefly unavailable"))
    out_r1_fail = g2.reconcile("R1")
    assert out_r1_fail.applied is False
    head.read = orig_head_read

    # Advance sibling R2 to v2 (published after recovery so it is strictly above recovery floor 1)
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r1w1-r2-v2")
    public.publish(r2_v2)
    out_r2_sub = g2.submit(r2_v2)
    assert out_r2_sub.applied is True, f"R2 v2 submit should succeed: {out_r2_sub}"
    head.rv["R2"] = 2
    head.fh["R2"] = []

    # MUST-FAIL behavioural check: sibling R2 MUST stay refused until reconcile('R2') runs!
    dec_r2_before = g2.authorize("R2", "pay", amount=10)
    assert dec_r2_before.allow is False, (
        f"P8 post-replace dir-fsync failure MUST flag sibling R2 for reconcile, got: {dec_r2_before}"
    )
    assert "reconcile" in dec_r2_before.reason.lower()
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Owner recovery: reconcile('R2') succeeds and opens R2 cleanly
    assert g2.reconcile("R2").applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is True
    _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 2a. Pending-clear reload->save race (two-handle defense in depth)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("peer_mode", ["peer_main", "peer_journal_only"])
def test_mustfail_r1w_2a_pending_clear_reload_to_save_race_keeps_guard_for_peer_stop(
    tmp_path, monkeypatch, peer_mode
):
    """Pending-clear reload->save race (MUST FAIL on frozen r1v, PASS on r1w):
    Handle A caches pending_clear[2] naming stop S (not yet admitted). Handle A submits open v3
    (not naming S). AFTER A finishes its pre-prune reload and RIGHT BEFORE A's `save_route()`
    acquires the main lock, Handle B durably persists stop S (into main FenceStore OR side journal
    only). A's save_route resumes:
    - On r1v: A already decided to prune v2 from its stale snapshot and passed
      `cleared_pending_versions={2}`, deleting pending_clear['2'] from disk while S is active!
    - On r1w: `save_route()` decides pruning atomically under main->journal locks against merged
      fence + uncommitted + side journal, keeping BOTH S and pending_clear['2'] durable."""
    g_a, public, head, vp, fp, _vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head_b,
        enforcers=("e1",),
        versions=_open_peer_version_store(vp),
        fence_store=_open_peer_fence_store(fp),
    )

    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1w2a-s-{peer_mode}")
    h_s = G.record_hash(stop_s)

    # Unpublished two-key revoke v2 naming h_s (persisted into pending_clear["2"])
    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1w2a-rev2-{peer_mode}",
        cleared=(h_s,),
    )
    assert g_a.submit(rev_v2).applied is True
    head.rv["R2"] = 2
    head_b.rv["R2"] = 2

    # Interleave: right before fs_a.save_route acquires the lock during open_v3, peer B writes stop_s
    orig_save_route = fs_a.save_route
    injected = {"done": False}

    def interleaved_save_route(*a, **kw):
        if not injected["done"]:
            injected["done"] = True
            if peer_mode == "peer_main":
                head_b.fail_commit = True
                out_b = g_b.submit(stop_s)
                assert out_b.applied is True and out_b.persisted is True
            else:
                head_b.fail_commit = True
                out_b = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g_b.submit(stop_s))
                assert out_b.applied is True and out_b.persisted is False
                assert G._stop_journal_path(fp).is_file()
        return orig_save_route(*a, **kw)

    monkeypatch.setattr(fs_a, "save_route", interleaved_save_route)

    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid=f"r1w2a-v3-{peer_mode}")
    public.publish(open_v3)
    out_v3 = g_a.submit(open_v3)
    monkeypatch.undo()
    assert injected["done"] is True
    assert out_v3.applied is True

    _close_if_supported(g_a)
    _close_if_supported(g_b)
    del g_a, g_b

    # MUST-FAIL check: pending_clear["2"] MUST survive on disk and fresh handle MUST keep stop S + guard!
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk_f["routes"]["R2"]["pending_clear"], (
        f"reload->save race ({peer_mode}) lost guarding pending_clear['2']: {disk_f['routes']['R2']['pending_clear']}"
    )

    g_c = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    assert h_s in g_c.one_key_hashes("R2")
    assert g_c.authorize("R2", "pay", amount=10).allow is False
    ret_v4 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1w2a-ret4-{peer_mode}")
    public.publish(ret_v4)
    assert g_c.retire_route(ret_v4).applied is False

    # Publishing rev_v2 allows complete_clear("R2", 2) to clear S cleanly
    public.publish(rev_v2)
    assert g_c.complete_clear("R2", 2) is True
    assert h_s not in g_c.one_key_hashes("R2")
    assert _exits_ok(g_c, "R1") and _exits_ok(g_c, "R2")
    _close_if_supported(g_c)


# ---------------------------------------------------------------------------
# 2b. Readback before evict (VERIFY #1 / GPT-pB M1)
# ---------------------------------------------------------------------------


def test_mustfail_r1w_2b_reload_does_not_evict_active_stop_before_spent_proof_readback(tmp_path):
    """Readback before evict (MUST FAIL on frozen r1v, PASS on r1w):
    Handle A caches active stop S and pending_clear[2] (naming S) on R2. Peer Handle B clears S
    via published clr_v3 (writing S to disk spent + spent_proofs). Then ONLY clr_v3's historical
    receipt (R2, 3) is temporarily withdrawn from own-node public readback while newer open_v4
    (not naming S) IS published and readable. Handle A submits open_v4 (triggering reload):
    - On r1v: `_load_fence_store()` evicts S from `state.fence` BEFORE checking `_readback_ok`,
      so `h1 not in g_a.one_key_hashes('R2')` and re-sending S is refused as `already_spent`!
    - On r1w: readback runs BEFORE eviction; S stays in `one_key_hashes('R2')`, pending_clear['2']
      stays on disk, value acts on R2 stay refused, and once receipt (R2, 3) returns, reconcile
      cleanly settles S and opens R2."""
    g_a, public, head, vp, fp, _vs_a, _fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=_open_peer_version_store(vp),
        fence_store=_open_peer_fence_store(fp),
    )

    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1w2b-s1")
    h1 = G.record_hash(stop_s)
    assert g_a.submit(stop_s).applied is True
    assert g_b.submit(stop_s).applied is True

    # Peer B clears h1 via published clr_v2
    clr_v2 = rec(
        2, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w2b-clr2", cleared=(h1,)
    )
    public.publish(clr_v2)
    assert g_b.submit(clr_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []

    # Publish a newer record v3 on R2 so highest/boundary reads succeed while ONLY historical clr_v2 fails readback
    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w2b-open3")
    public.publish(open_v3)
    head.rv["R2"] = 3
    head.fh["R2"] = []

    # Make own-node public readback fail ONLY for clr_v2's historical receipt (R2, 2), while
    # highest_version (3) and newer record reads on R2 succeed!
    orig_pub_read = public.read
    block_clr2 = {"active": True}

    def filtered_read(route_id, version):
        if block_clr2["active"] and route_id == "R2" and version == 2:
            return None
        return orig_pub_read(route_id, version)

    public.read = filtered_read

    # Handle A admits an unpublished two-key revoke v4 naming h1 (adds pending_clear['4'] on disk)
    rev_v4 = rec(
        4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w2b-rev4", cleared=(h1,)
    )
    out_rev4 = g_a.submit(rev_v4)
    assert out_rev4.applied is True and out_rev4.pending_clear == (h1,)

    open_v5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w2b-open5")
    public.publish(open_v5)
    head.rv["R2"] = 5

    out_v5 = g_a.submit(open_v5)
    assert out_v5.applied is True

    # MUST-FAIL checks: cached active stop MUST NOT be evicted before readback succeeds!
    assert h1 in g_a.one_key_hashes("R2"), (
        "reload evicted cached active stop before its spent proof passed own-node readback"
    )
    assert g_a.authorize("R2", "pay", amount=10).allow is False
    out_resend = g_a.submit(stop_s)
    assert out_resend.already_spent is False and out_resend.applied is True
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "4" in disk_f["routes"]["R2"]["pending_clear"], (
        f"unverified spent hash must not prune guarding pending_clear['4']: {disk_f['routes']['R2']['pending_clear']}"
    )
    assert _exits_ok(g_a, "R1") and _exits_ok(g_a, "R2")

    # Restore clr_v2 receipt -> reconcile settles h1 cleanly and opens R2
    block_clr2["active"] = False
    public.read = orig_pub_read
    assert g_a.reconcile("R2").applied is True
    assert h1 not in g_a.one_key_hashes("R2")
    assert g_a.authorize("R2", "pay", amount=10).allow is True
    _close_if_supported(g_a)
    _close_if_supported(g_b)


# ---------------------------------------------------------------------------
# 3. Stale deletion marker after failed save (VERIFY #3 / GPT-pB M2(b))
# ---------------------------------------------------------------------------


def test_mustfail_r1w_3_failed_prune_save_leaves_no_stale_tombstone_for_arriving_stop(tmp_path, monkeypatch):
    """Stale deletion marker after failed save (MUST FAIL on frozen r1v, PASS on r1w):
    Handle A caches pending_clear[2] naming stop S (not yet present). Handle A submits open_v3
    (not naming S), and `save_route` fails ONCE before replace (`persisted=False`).
    Then stop S arrives (e.g. submitted on R2), and a subsequent save runs on R2:
    - On r1v: `del state.pending_clear[2]` and `completed_pending_clears.add(2)` ran BEFORE the
      failed save, so reload skipped '2' and the next good save DELETED '2' from disk!
    - On r1w: failed prune save leaves NO deletion or tombstone; '2' survives reload and saves."""
    g, public, head, vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1w3-s1")
    h_s = G.record_hash(stop_s)

    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w3-rev2", cleared=(h_s,)
    )
    assert g.submit(rev_v2).applied is True
    head.rv["R2"] = 2

    # Fail save_route ONCE during open_v3 prune (before replace)
    orig_save = fs.save_route
    failed_once = {"done": False}

    def fail_once_save(*a, **kw):
        if not failed_once["done"]:
            failed_once["done"] = True
            raise G.GateRefused("simulated pre-replace save failure")
        return orig_save(*a, **kw)

    monkeypatch.setattr(fs, "save_route", fail_once_save)

    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w3-v3")
    public.publish(open_v3)
    out_v3 = g.submit(open_v3)
    monkeypatch.undo()
    assert failed_once["done"] is True
    assert out_v3.applied is True and out_v3.persisted is False

    # Now stop S arrives and is persisted (a good save on R2!)
    head.rv["R2"] = 3
    out_stop = g.submit(stop_s)
    assert out_stop.applied is True and out_stop.persisted is True

    # MUST-FAIL check: pending_clear["2"] MUST STILL exist on disk (not wiped by stale tombstone)!
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk_f["routes"]["R2"]["pending_clear"], (
        f"failed prune save left stale tombstone that deleted pending_clear['2']: {disk_f['routes']['R2']['pending_clear']}"
    )
    assert g.reconcile(None).applied is True
    public.publish(rev_v2)
    assert g.complete_clear("R2", 2) is True
    assert h_s not in g.one_key_hashes("R2")
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. Conditional P3(c) skip at _load_fence_store (VERIFY #4 / Fable L1)
# ---------------------------------------------------------------------------


def test_mustfail_r1w_4_conditional_p3c_skip_readmits_pending_clear_when_named_stop_arrives(tmp_path):
    """Conditional P3(c) skip at 3292 (MUST FAIL on frozen r1v, PASS on r1w):
    Handle A and Handle B both cache pending_clear[2] naming stop S (not yet admitted).
    Handle A submits open_v3 (not naming S) -> prunes '2' and records 2 in completed_pending_clears.
    Stale Handle B (still caching pending_clear[2]) now admits S and persists -> disk has S active
    and pending_clear['2'] back on disk. Handle A reloads and performs another save on R2 (e.g.
    admitting a second stop S2):
    - On r1v: `_load_fence_store` unconditionally skipped '2' because 2 in completed_pending_clears,
      so A's next save passed `cleared_pending_versions={2}` and DELETED '2' from disk!
    - On r1w: `_load_fence_store` re-admits '2' and clears its tombstone because S is active/unspent."""
    g_a, public, head, vp, fp, _vs_a, _fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)

    stop_s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1w4-s1")
    h_s = G.record_hash(stop_s)
    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w4-rev2", cleared=(h_s,)
    )
    assert g_a.submit(rev_v2).applied is True
    head.rv["R2"] = 2
    head_b.rv["R2"] = 2

    # Peer B opens while pending_clear["2"] is on disk -> B caches pending_clear[2]
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head_b,
        enforcers=("e1",),
        versions=_open_peer_version_store(vp),
        fence_store=_open_peer_fence_store(fp),
    )

    # A legitimately prunes pending_clear[2] via open_v3 (S not known anywhere yet)
    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w4-v3")
    public.publish(open_v3)
    assert g_a.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head_b.rv["R2"] = 3

    # Stale B now admits stop S and saves -> disk now has S active AND pending_clear["2"] restored
    head_b.fail_commit = True
    assert g_b.submit(stop_s).applied is True
    disk_mid = json.loads(fp.read_text(encoding="utf-8"))
    assert h_s in disk_mid["routes"]["R2"]["fence"]
    assert "2" in disk_mid["routes"]["R2"]["pending_clear"]

    # A reloads (via open_v4) and saves another stop S2 on R2
    open_v4 = rec(4, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1w4-v4")
    public.publish(open_v4)
    assert g_a.submit(open_v4).applied is True
    stop_s2 = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1w4-s2")
    assert g_a.submit(stop_s2).applied is True

    # MUST-FAIL check: pending_clear["2"] MUST STILL exist on disk guarding S!
    disk_after = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk_after["routes"]["R2"]["pending_clear"], (
        f"unconditional P3(c) skip wiped guarding pending_clear['2'] from disk: {disk_after['routes']['R2']['pending_clear']}"
    )
    _close_if_supported(g_a)
    _close_if_supported(g_b)
    del g_a, g_b

    g_c = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    public.publish(rev_v2)
    assert g_c.complete_clear("R2", 2) is True
    assert h_s not in g_c.one_key_hashes("R2")
    assert _exits_ok(g_c, "R1") and _exits_ok(g_c, "R2")
    _close_if_supported(g_c)


# ---------------------------------------------------------------------------
# 5. Construction-time transient read error not sticky corrupt (VERIFY #6 / GPT-pB L1 / Opus L2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("store_kind", ["version", "fence"])
@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied")),
    ],
)
def test_mustfail_r1w_5_ctor_transient_read_error_not_sticky_corrupt_and_heals(
    tmp_path, monkeypatch, store_kind, exc_name, exc_factory
):
    """Construction-time transient read error (MUST FAIL on frozen r1v, PASS on r1w):
    Let `os.lstat` succeed, but inject `OSError` (EIO/EACCES) on `Path.read_text()` for the target
    store ONLY during construction. Then clear the fault and call `reconcile(None)` on the SAME handle:
    - On r1v: `_probe_error` was cleared before `read_text()`, so `__init__` set sticky `_corrupt=True`
      and `reconcile(None)` stays refused forever on that handle!
    - On r1w: transient read `OSError` records `probe_error` with errno, refuses while active, and
      heals cleanly on the same handle once reads recover (with bytes unchanged)."""
    g1, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target = vp if store_kind == "version" else fp
    before_bytes = target.read_bytes()

    real_read_text = Path.read_text

    def spy_read_text(self_path, *a, **kw):
        if os.fspath(self_path) == os.fspath(target):
            raise exc_factory()
        return real_read_text(self_path, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy_read_text)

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

    # While fault active: value acts refused, exits open
    dec_fault = g2.authorize("R1", "pay", amount=10)
    assert dec_fault.allow is False
    out_rec_fault = g2.reconcile(None)
    assert out_rec_fault.applied is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Clear read fault -> SAME handle heals via submit(v2) + reconcile(None) (behavioural check FIRST!)
    monkeypatch.undo()
    assert target.read_bytes() == before_bytes
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"r1w5-r1-{store_kind}-{exc_name}")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid=f"r1w5-r2-{store_kind}-{exc_name}")
    public.publish(r1_v2)
    public.publish(r2_v2)
    # First reconcile(None) heals the store markers/floors even before head advances to v2, or after submit(v2)
    g2.reconcile(None)
    assert g2.submit(r1_v2).applied is True, (
        f"transient ctor read {exc_name} on {store_kind} store must NOT stick as corrupt"
    )
    assert g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    out_heal = g2.reconcile(None)
    assert out_heal.applied is True, (
        f"transient ctor read {exc_name} on {store_kind} store must heal on same handle; got: {out_heal}"
    )
    assert g2.authorize("R1", "pay", amount=10).allow is True
    # Diagnostic check: errno was surfaced during the fault
    assert f"errno={exc_name}" in out_rec_fault.reason or f"errno={exc_name}" in dec_fault.reason, (
        f"expected errno={exc_name} surfaced during transient ctor read error, got rec={out_rec_fault}, dec={dec_fault}"
    )
    _close_if_supported(g2)


def test_control_r1w_5_ctor_real_json_corruption_still_hard_fails(tmp_path):
    """Control for #5 (passes on both r1v and r1w): real JSON corruption at construction STILL
    sticks as corrupt even if disk bytes are later restored."""
    g1, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1
    good_bytes = vp.read_bytes()
    vp.write_text("{not-valid-json", encoding="utf-8")
    vs_bad = G.VersionStore(path=vp)
    fs_ok = G.FenceStore(path=fp)
    g_bad = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), versions=vs_bad, fence_store=fs_ok)
    vp.write_bytes(good_bytes)
    assert g_bad.reconcile(None).applied is False
    assert g_bad.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g_bad, "R1")
    _close_if_supported(g_bad)


def test_mustfail_r1w_5b_swapped_store_after_ctor_read_fault_still_refused_by_marker_mismatch(
    tmp_path, monkeypatch
):
    """Companion must-fail for #5: a swapped differently-marked store after a construction-time
    transient read EIO is healed into a marker-mismatch refusal (not a silent corrupt/lost error)."""
    g2, public2, head2, vp2, fp2, _vs2, _fs2, _vdir2, _fdir2 = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g2)
    del g2

    real_read_text = Path.read_text

    def fail_vp_read(self_path, *a, **kw):
        if os.fspath(self_path) == os.fspath(vp2):
            raise OSError(errno.EIO, "transient read EIO")
        return real_read_text(self_path, *a, **kw)

    monkeypatch.setattr(Path, "read_text", fail_vp_read)
    vs_swap = G.VersionStore(path=vp2)
    fs_swap = G.FenceStore(path=fp2)
    g_swap = _mk_verifier(tmp_path, "e1", public2, head2, enforcers=("e1",), versions=vs_swap, fence_store=fs_swap)
    monkeypatch.undo()

    # Replace vp2 on disk with a brand-new differently-marked store before healing
    vp2_alt = tmp_path / "alt.v"
    vs_alt = G.VersionStore.init(vp2_alt)
    _close_if_supported(vs_alt)
    vp2.write_bytes(vp2_alt.read_bytes())

    out_swap = g_swap.reconcile(None)
    assert out_swap.applied is False
    assert "mismatch" in out_swap.reason.lower() or "replaced" in out_swap.reason.lower()
    assert g_swap.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g_swap, "R1")
    _close_if_supported(g_swap)


# ---------------------------------------------------------------------------
# 6. Failed end-of-submit reload reports error & persisted=False (VERIFY #7 / Fable L3)
# ---------------------------------------------------------------------------


def test_mustfail_r1w_6_failed_end_of_submit_reload_reports_error_and_persisted_false(tmp_path):
    """Failed end-of-submit reload (MUST FAIL on frozen r1v, PASS on r1w):
    Hold the side-journal lock during a clean two-key `submit(r1_v2)` (no fence change) so
    `_load_fence_store(bind=False)` fails and latches `_fence_error`, freezing all value routes:
    - On r1v: `submit()` returns `Outcome(True, 'opened or widened', persisted=True)` with zero error!
    - On r1w: `submit()` returns `persisted=False` and reports the reload failure in `reason`."""
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Ensure the side journal file exists so load_stop_journal() acquires the journal lock
    jpath = G._stop_journal_path(fp)
    jpath.write_bytes(b"")

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1w6-r1-v2")
    public.publish(r1_v2)

    out = _hold_lock_during(jpath.parent / f".{jpath.name}.lock", lambda: g.submit(r1_v2))
    assert out.applied is True
    assert out.persisted is False, f"failed end-of-submit reload must report persisted=False, got: {out}"
    assert "reload failed" in out.reason.lower(), f"failed end-of-submit reload must surface error in reason, got: {out}"

    # All value routes are fenced until reload/reconcile; exits stay open
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # After lock release + reconcile, routes open cleanly
    head.rv["R1"] = 2
    assert g.reconcile(None).applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is True
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 7. One-owner store lock (P4-TWO-HANDLE-FINDINGS.md / #14976)
# ---------------------------------------------------------------------------


def test_mustfail_r1w_7_one_owner_store_lock_refuses_second_handle_and_releases_on_close(tmp_path):
    """One-owner store lock (MUST FAIL on frozen r1v, PASS on r1w):
    Default `VersionStore` and `FenceStore` acquire a handle-lifetime exclusive `flock` on
    `.<name>.owner`:
    - Second same-process open of `VersionStore(vp)` or `FenceStore(fp)` raises `GateRefused`.
    - Cross-process child open of `VersionStore(vp)` or `FenceStore(fp)` raises `GateRefused`.
    - Attaching a second live `GateVerifier` to the same store object raises `GateRefused`.
    - Calling `close()` releases the lock cleanly (a closed handle refuses further operations, and
      a fresh restarted verifier acquires ownership cleanly)."""
    g1, public, head, vp, fp, vs1, fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Same-process second open MUST be refused fail-closed
    with pytest.raises(G.GateRefused, match=r"single-owner lock|already owned"):
        G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused, match=r"single-owner lock|already owned"):
        G.FenceStore(path=fp)

    # Attaching a second live GateVerifier to the exact same store objects MUST also be refused
    with pytest.raises(G.GateRefused, match=r"already attached"):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
            verify=_verify,
            versions=vs1,
            fence_store=fs1,
            head=head,
            public_records=public,
            clock=lambda: NOW,
            enforcer_set=("e1",),
            enforcer_id="e1",
        )

    # Cross-process second open MUST also fail closed with GateRefused
    probe_code = (
        "import sys; from roa.common import gate_rv as G; "
        "vp, fp = sys.argv[1], sys.argv[2]; "
        "ok = 0\n"
        "for cls, p in ((G.VersionStore, vp), (G.FenceStore, fp)):\n"
        "    try:\n"
        "        cls(path=p)\n"
        "    except G.GateRefused as e:\n"
        "        if 'already owned' in str(e) or 'single-owner lock' in str(e): ok += 1\n"
        "sys.exit(0 if ok == 2 else 2)\n"
    )
    repo_root = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-c", probe_code, str(vp), str(fp)],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"cross-process owner lock check failed: rc={proc.returncode} err={proc.stderr}"

    # Existing handle remains healthy and exits stay open
    assert g1.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g1, "R1")

    # Closing g1 releases the locks and marks the old handles closed
    g1.close()
    with pytest.raises(G.GateRefused, match=r"closed"):
        vs1.highest("R1")
    with pytest.raises(G.GateRefused, match=r"closed"):
        fs1.load_all()

    # Fresh restarted handle acquires ownership cleanly and progresses
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1w7-r1-v2")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r1w7-r2-v2")
    public.publish(r1_v2)
    public.publish(r2_v2)
    assert g2.submit(r1_v2).applied is True and g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    g2.close()

    # Design doc records the single-owner rule
    doc_text = (Path(__file__).resolve().parents[1] / "docs" / "GATE-RV-DESIGN.md").read_text(encoding="utf-8")
    assert "single-owner store lock" in doc_text.lower()


# ---------------------------------------------------------------------------
# 8. P5 locked retire recheck + proof-without-floor rollback (BRIEF P5 / #14936)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stop_mode", ["peer_journal_only", "peer_main_fence", "peer_pending_clear"])
def test_mustfail_r1w_8a_p5_save_retired_proof_locked_recheck_refuses_concurrent_stop(
    tmp_path, monkeypatch, stop_mode
):
    """P5 locked stop check in save_retired_proof (MUST FAIL on frozen r1v, PASS on r1w):
    Peer B writes a stop on R2 (journal-only, main fence, or pending_clear) AFTER Handle A's
    retire_route reload and BEFORE `save_retired_proof()` acquires the main lock:
    - On r1v: `save_retired_proof()` only checks proof version monotonicity, so retirement SUCCEEDS
      and writes BOTH the retired proof and the VersionStore retired_floor despite the active stop!
    - On r1w: `save_retired_proof()` rechecks main store + side journal under main->journal locks
      and refuses with zero proof and zero retired_floor written."""
    g_a, public, head, vp, fp, vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head_b,
        enforcers=("e1",),
        versions=_open_peer_version_store(vp),
        fence_store=_open_peer_fence_store(fp),
    )

    ret_ver = 3 if stop_mode == "peer_pending_clear" else 2
    ret_v2 = rec(ret_ver, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1w8a-ret-{stop_mode}")
    if stop_mode != "peer_pending_clear":
        public.publish(ret_v2)

    orig_snap = g_a._read_verified_head_snapshot
    injected = {"done": False}

    def hook_snapshot(*a, **kw):
        res = orig_snap(*a, **kw)
        if not injected["done"]:
            injected["done"] = True
            if stop_mode == "peer_journal_only":
                stop_b = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1w8a-jstop")
                head_b.fail_commit = True
                out_b = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g_b.submit(stop_b))
                assert out_b.applied is True and out_b.persisted is False
            elif stop_mode == "peer_main_fence":
                stop_b = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1w8a-mstop")
                head_b.fail_commit = True
                out_b = g_b.submit(stop_b)
                assert out_b.applied is True and out_b.persisted is True
            else:
                ghost = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1w8a-ghost")
                rev_p = rec(
                    2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w8a-pend",
                    cleared=(G.record_hash(ghost),),
                )
                out_p = g_b.submit(rev_p)
                assert out_p.applied is True and out_p.pending_clear == (G.record_hash(ghost),)
                public.publish(ret_v2)
        return res

    monkeypatch.setattr(g_a, "_read_verified_head_snapshot", hook_snapshot)
    out_ret = g_a.retire_route(ret_v2)
    monkeypatch.undo()

    assert injected["done"] is True
    assert out_ret.applied is False, f"P5: retire_route MUST refuse on concurrent {stop_mode}, got: {out_ret}"
    if stop_mode == "peer_pending_clear":
        assert "pending_clear_present" in out_ret.reason
    else:
        assert "active_stop_present" in out_ret.reason

    # Neither retired_proof nor retired_floor was written
    assert "R2" not in fs_a.load_retired_proofs()
    assert vs_a.retired_floor("R2") == 0
    assert _exits_ok(g_a, "R1") and _exits_ok(g_a, "R2")
    _close_if_supported(g_a)
    _close_if_supported(g_b)


def test_mustfail_r1w_8b_p5_retire_head_floor_failure_rolls_back_proof_and_recovers(tmp_path, monkeypatch):
    """P5 proof-without-floor outcome (MUST FAIL on frozen r1v, PASS on r1w):
    Fault `versions.retire_head_floor` ONCE after `save_retired_proof` succeeds:
    - On r1v: `retire_route()` leaves a dangling retired proof on disk with no retired floor in
      `VersionStore` and no rollback!
    - On r1w: `retire_route()` rolls back the just-written proof (`persisted=False`), leaves
      disk `retired_proofs` clean, and a direct retry once `VersionStore` recovers succeeds cleanly
      without requiring `reconcile()` (#14713(b)). Also verifies double-fault (rollback fails too)
      latches `_fence_error` fail-closed and recovers on retry."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w8b-ret2")
    public.publish(ret_v2)

    orig_retire_floor = vs.retire_head_floor
    fault_state = {"fail_floor": True, "fail_rollback": False}

    def spy_retire_floor(route_id, version):
        if fault_state["fail_floor"]:
            raise G.GateRefused("simulated version store retire_head_floor EIO")
        return orig_retire_floor(route_id, version)

    monkeypatch.setattr(vs, "retire_head_floor", spy_retire_floor)

    # Part A: retire_head_floor fails -> proof rolled back cleanly (behavioural disk check FIRST!)
    out_fail = g.retire_route(ret_v2)
    assert out_fail.applied is False
    assert "R2" not in fs.load_retired_proofs(), (
        "P5: dangling retired_proof must be rolled back when retire_head_floor refuses"
    )
    assert out_fail.persisted is False
    assert "rolled back" in out_fail.reason.lower()
    assert vs.retired_floor("R2") == 0
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Part B: double-fault (retire_head_floor AND rollback both fail) -> fails closed, exits open, retry heals
    if hasattr(fs, "rollback_retired_proof"):
        orig_rb = fs.rollback_retired_proof

        def spy_rb(*a, **kw):
            if fault_state["fail_rollback"]:
                raise G.GateRefused("simulated rollback EIO")
            return orig_rb(*a, **kw)

        monkeypatch.setattr(fs, "rollback_retired_proof", spy_rb)
        fault_state["fail_rollback"] = True
        out_double = g.retire_route(ret_v2)
        assert out_double.applied is False and out_double.persisted is False
        assert "rollback also failed" in out_double.reason.lower()
        assert g.authorize("R1", "pay", amount=10).allow is False
        assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Clear faults -> direct retry of retire_route(ret_v2) heals and succeeds WITHOUT reconcile (#14713(b))!
    fault_state["fail_floor"] = False
    fault_state["fail_rollback"] = False
    monkeypatch.undo()
    out_ok = g.retire_route(ret_v2)
    assert out_ok.applied is True, f"P5 direct retry after recovery must succeed without reconcile: {out_ok}"
    assert "R2" in fs.load_retired_proofs()
    assert vs.retired_floor("R2") == 2
    del head.rv["R2"]
    del head.fh["R2"]
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 9. P6 journal probe error latch with tested owner exit (BRIEF P6 / #14936)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory")),
    ],
)
def test_mustfail_r1w_9_p6_journal_probe_error_latch_freezes_value_acts_and_heals_on_reconcile(
    tmp_path, monkeypatch, caplog, exc_name, exc_factory
):
    """P6 journal-probe error latch + owner exit (MUST FAIL on frozen r1v, PASS on r1w):
    Patch `os.lstat` with `exc_name` for the side-journal path ONLY. Submit a one-key narrow on R1:
    - Main FenceStore save succeeds (`persisted=True`), logged at ERROR with errno + journal name.
    - Value acts on BOTH R1 AND sibling R2 MUST be refused with the journal reason naming errno.
    - All 6 exits stay open and a new offline one-key stop still applies.
    - Owner exit: clear the fault and run `reconcile(None)` -> value acts on healthy R2 are allowed
      again cleanly!"""
    g, public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    _patch_stat_for_path(monkeypatch, jpath, exc_factory)

    narrow_r1 = rec(
        2, "narrow", scope(routes=("R1",), acts=("hold",)), keys=(KEY_A,), route="R1", rid=f"r1w9-narrow-{exc_name}"
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out_narrow = g.submit(narrow_r1)
    assert out_narrow.applied is True and out_narrow.persisted is True, (
        f"main FenceStore save succeeded so persisted must stay True: {out_narrow}"
    )

    # MUST-FAIL behavioural check FIRST: value acts on R1 AND untouched sibling R2 MUST be refused!
    dec_r1 = g.authorize("R1", "hold")
    dec_r2 = g.authorize("R2", "pay", amount=10)
    assert dec_r1.allow is False
    assert dec_r2.allow is False, (
        f"P6: journal probe error latch must refuse value acts on sibling R2, got: {dec_r2}"
    )
    assert "journal" in dec_r2.reason.lower() and f"errno={exc_name}" in dec_r2.reason

    # Logged at ERROR level with errno and journal filename
    err_logs = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any(
        "side stop journal compaction failed" in m and f"errno={exc_name}" in m and jpath.name in m
        for m in err_logs
    ), f"expected ERROR log with errno={exc_name} and {jpath.name}, got: {err_logs}"

    # All 6 exits stay open on both routes
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Offline one-key stop STILL applies while latched (never blocked by P6 latch!)
    stop_r1_2 = rec(
        3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid=f"r1w9-offstop-{exc_name}"
    )
    out_off = g.submit(stop_r1_2)
    assert out_off.applied is True

    # OWNER EXIT: clear the fault and run reconcile(None) -> latch clears and R2 pay is allowed again!
    monkeypatch.undo()
    assert g.reconcile(None).applied is True
    assert getattr(g, "journal_probe_error", None) is None
    assert g.authorize("R2", "pay", amount=10).allow is True
    assert g.authorize("R1", "pay", amount=10).allow is False  # R1 still stopped by stop_r1_2
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Verify #14713(b): while fault active retire_route refuses; once fault clears direct retry applies without reconcile
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1w9-ret-{exc_name}")
    public.publish(ret_r2)
    _patch_stat_for_path(monkeypatch, jpath, exc_factory)
    stop_r1_3 = rec(4, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"r1w9-offstop3-{exc_name}")
    assert g.submit(stop_r1_3).applied is True
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert g.retire_route(ret_r2).applied is False
    monkeypatch.undo()
    out_ret_heal = g.retire_route(ret_r2)
    assert out_ret_heal.applied is True, f"P6+P7/#14713(b): direct retire_route retry after fault clears must apply: {out_ret_heal}"
    assert getattr(g, "journal_probe_error", None) is None
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 10. Errno text in P2 reconcile refusals (DeepSeek L1 / #14976)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["retired_floors_snapshot", "highest"])
def test_mustfail_r1w_10_p2_reconcile_refusals_preserve_errno_text(tmp_path, monkeypatch, branch):
    """P2 errno text (MUST FAIL on frozen r1v, PASS on r1w):
    When `reconcile(None)` refuses while classifying retired routes due to a VersionStore `lstat`
    EIO probe failure, `Outcome.reason` MUST retain `errno=EIO` (on r1v, the generic refusal text
    dropped the errno)."""
    vdir = tmp_path / "v"
    fdir = tmp_path / "f"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R2",))
    head = _FaultHead(rv={"R2": 0}, fh={"R2": []}, fresh=True)
    g1 = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R2",), versions=vs, fence_store=fs)
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r1w10-r2-v1")
    public.publish(r2_v1)
    assert g1.submit(r2_v1).applied is True
    head.rv["R2"] = 1
    assert g1.reconcile(None).applied is True
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1w10-r2-ret2")
    public.publish(ret_v2)
    assert g1.retire_route(ret_v2).applied is True
    del head.rv["R2"]
    del head.fh["R2"]
    _close_if_supported(g1)
    del g1

    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), versions=vs2, fence_store=fs2)

    if branch == "retired_floors_snapshot":
        orig_snap = vs2.retired_floors_snapshot

        def fail_snap():
            _patch_stat_for_path(monkeypatch, vp, lambda: OSError(errno.EIO, "Input/output error"))
            try:
                return orig_snap()
            finally:
                monkeypatch.undo()

        monkeypatch.setattr(vs2, "retired_floors_snapshot", fail_snap)
    else:
        orig_highest = vs2.highest

        def fail_highest(r):
            if r == "R2":
                _patch_stat_for_path(monkeypatch, vp, lambda: OSError(errno.EIO, "Input/output error"))
                try:
                    return orig_highest(r)
                finally:
                    monkeypatch.undo()
            return orig_highest(r)

        monkeypatch.setattr(vs2, "highest", fail_highest)

    out = g2.reconcile(None)
    monkeypatch.undo()
    assert out.applied is False
    assert "unreadable while classifying retired routes" in out.reason
    assert "errno=EIO" in out.reason, f"P2 refusal dropped errno=EIO: {out.reason}"
    assert _exits_ok(g2, "R2")
    _close_if_supported(g2)


# ---------------------------------------------------------------------------
# 11. _fence_fresh label for VersionStore probe errors (Fable L8 / DeepSeek L1 / #14976)
# ---------------------------------------------------------------------------


def test_mustfail_r1w_11_fence_fresh_labels_version_store_probe_error_accurately(tmp_path, monkeypatch):
    """_fence_fresh label (MUST FAIL on frozen r1v, PASS on r1w):
    Patch `os.lstat` with EIO ONLY on the VersionStore path `vp` (leaving FenceStore healthy):
    - On r1v: `_fence_fresh()` wrapped both `check_readable()` and `_bind_and_check_store_markers()`
      under one `try`, returning `'the local fence store cannot be read (version store probe failed ...)'`!
    - On r1w: `authorize()` labels it `'the version store cannot be read (... errno=EIO ...)'`
      without blaming `'local fence store'`. Control: FenceStore EIO still names `'local fence store'`."""
    g, _public, _head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # VersionStore-only fault
    _patch_stat_for_path(monkeypatch, vp, lambda: OSError(errno.EIO, "Input/output error"))
    dec_v = g.authorize("R1", "pay", amount=10)
    monkeypatch.undo()
    assert dec_v.allow is False
    assert "the version store cannot be read" in dec_v.reason.lower(), (
        f"expected version store label, got: {dec_v.reason}"
    )
    assert "local fence store" not in dec_v.reason.lower(), (
        f"VersionStore probe error misattributed to local fence store: {dec_v.reason}"
    )
    assert "errno=EIO" in dec_v.reason
    assert _exits_ok(g, "R1")

    # Control: FenceStore-only fault still blames local fence store with errno
    _patch_stat_for_path(monkeypatch, fp, lambda: OSError(errno.EIO, "Input/output error"))
    dec_f = g.authorize("R1", "pay", amount=10)
    monkeypatch.undo()
    assert dec_f.allow is False
    assert "the local fence store cannot be read" in dec_f.reason.lower()
    assert "errno=EIO" in dec_f.reason
    assert _exits_ok(g, "R1")
    _close_if_supported(g)
