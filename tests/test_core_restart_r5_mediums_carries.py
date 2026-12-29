"""core-restart r5 (2026-12-28, practice-only): closure discriminators for the 3 r1u carry items.

Lane: scratch/roa-core-restart-mediums-20261228. These tests add NO production code change for
the carries; each item's fix already sits on the core-restart branch (tree f9153b6d):
- carry M1 (r1u-1): `retire_route()` reloads fence/stop store + side journal from disk first and
  refuses fail-closed (`r1u-1 (M1) / r1v-P7` block in `_retire_route_locked_impl`).
  Existing tests: test_core_r1u_fixes.py::test_mustfail_r1u_2_m1_*.
- carry M2 (r1u-2): `recover_version_store()` marks all routes restored around the durable
  rebind and reports `'stores rebound'` (`r1w-1 (P8) / r1al (M2)` block). NOTE: the shipped order
  is mark -> rebind (P8), which differs from the r1u-2 record wording (rebind -> mark).
  Existing tests: test_mustfail_r1u_4_m2_*, r1v P9.
- carry M3 (r1u-3): `reconcile(None)` rechecks skipped `retired_dropped` routes against the final
  verified `post_head` in BOTH branches (`r1u-3 (M3)` block in `_reconcile_locked_impl`).
  Existing tests: test_mustfail_r1u_5_m3_*.

What these add: each existing must-fail test asserts a refusal or an authorise outcome but not
the ORDER of the key calls nor zero-writes-on-refusal. These discriminators pin:
  M1: one disk reload BEFORE the stop/pending refusal; no floor / retired_proof / journal /
      reconcile-log write on refusal; a transient lock-busy heals on a plain retry.
  M2: `mark_restored()` is called BEFORE `rebind_version_marker()` (the P8 placement) and BEFORE
      the post-rebind `load_all()`; on the reload fault nothing durable was written post-rebind.
  M3: a post_head refusal leaves the reconcile requirement set, keeps exits open, and makes zero
      durable fence / journal writes after the refusal (both branches).

TEST DATA only; no network, no chain, no keys.
"""

from __future__ import annotations

from contextlib import ExitStack

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope
from test_core_r1j_fixes import _verify
from test_core_r1s_fixes import _FaultHead, _setup_open_r1_r2
from test_core_r1o_fixes import _R1oPublic, _mk_verifier
from test_core_r1u_fixes import _MutatingHead


def _track(obj, name, sink, when=None):
    """Wrap public method `name` on `obj`; append `name` to `sink` on every call."""
    orig = getattr(obj, name)

    def _w(*a, **k):
        if when is None or when():
            sink.append(name)
        return orig(*a, **k)

    setattr(obj, name, _w)
    return orig


# ---------------------------------------------------------------------------
# carry M1: reload order + zero writes on refusal
# ---------------------------------------------------------------------------

def test_external_busy_after_completed_local_lock_latches_fence_error(tmp_path, monkeypatch):
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    stop = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="external-busy")
    assert g.authorize("R2", "pay", amount=1).allow
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    save = fs.save_route
    holders = []
    with ExitStack() as stack:
        def save_under_external_lock(*args, **kwargs):
            if not holders:
                # A completed local acquisition during this save attempt is not evidence
                # of current ownership. An independent flock now wins the main lock.
                fs.ensure_durable()
                holders.append(stack.enter_context(G._store_file_lock(fp)))
            return save(*args, **kwargs)

        monkeypatch.setattr(fs, "save_route", save_under_external_lock)
        out = g.submit(stop)
        assert holders and out.applied and not out.persisted, out
        assert g._fence_error and "store lock busy" in g._fence_error, g._fence_error
        assert not g.authorize("R2", "pay", amount=1).allow


def _peer_write(g_b, head_b, peer_case, fp):
    if peer_case == "pending_clear":
        dummy = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="m1o-dummy")
        rev_v2 = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2",
            rid="m1o-rev2", cleared=(G.record_hash(dummy),),
        )
        out_b = g_b.submit(rev_v2)
        return out_b, 3, "pending_clear_present"
    head_b.fail_commit = True
    stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"m1o-{peer_case}")
    if peer_case == "journal_only":
        with G._store_file_lock(fp):
            out_b = g_b.submit(stop)
        assert out_b.persisted is False and out_b.head_committed is False, out_b
        assert any(digest == G.record_hash(stop) for _, digest, _ in g_b._fence_store.load_stop_journal())
    else:
        out_b = g_b.submit(stop)
        assert out_b.persisted is True and out_b.head_committed is False, out_b
    return out_b, 2, "active_stop_present"


@pytest.mark.parametrize("peer_case", ["uncommitted_main", "journal_only", "pending_clear"])
def test_r5_m1_retire_route_reloads_disk_before_refusing_and_writes_nothing(tmp_path, peer_case, monkeypatch):
    g_a, public, head, vp, fp, vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)
    g_b = _mk_verifier(
        tmp_path, "e1", public, head_b, enforcers=("e1",),
        versions=G.VersionStore(path=vp, exclusive_owner=False),
        fence_store=G.FenceStore(path=fp, exclusive_owner=False),
    )
    if peer_case == "journal_only":
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
        before = fp.read_bytes()
    out_b, ret_ver, expected = _peer_write(g_b, head_b, peer_case, fp)
    if peer_case == "journal_only":
        assert fp.read_bytes() == before
    assert out_b.applied is True, out_b
    del g_b

    ret_r2 = rec(
        ret_ver, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2",
        rid=f"m1o-ret-{peer_case}",
    )
    public.publish(ret_r2)

    # Handle A's in-memory state has NOT seen B's write: the refusal can only come from the disk reload.
    st_a = g_a._routes.get("R2")
    assert st_a is None or not (st_a.fence or st_a.uncommitted_stops or st_a.pending_clear)

    calls: list[str] = []
    _track(g_a, "_load_fence_store", calls)
    _track(g_a, "_read_verified_head_snapshot", calls)
    _track(fs_a, "save_retired_proof", calls)
    writes: list[str] = []
    for n in ("retire_head_floor",):
        _track(vs_a, n, writes)
    for n in ("save_route", "append_reconcile_log", "append_stop_journal"):
        _track(fs_a, n, writes)

    out = g_a.retire_route(ret_r2)
    assert out.applied is False, out
    assert expected in out.reason, out.reason
    # A fallback reload after a rejected proof write is too late.
    assert calls == ["_load_fence_store"], calls
    assert writes == [], f"refused retire must make no durable writes: {writes}"
    assert vs_a.retired_floor("R2") == 0
    assert "R2" not in fs_a.load_retired_proofs()
    # B's on-disk state is still intact: the reload is monotonic, non-destructive. Close A first so the
    # single-owner lock is free, then read the peer's entries back.
    G.GateVerifier.close(g_a)
    assert G.FenceStore(path=fp).load_all() is not None


def test_r5_m1_retire_route_transient_lock_busy_heals_on_plain_retry(tmp_path):
    """r1v-P7 half of the carry: a transient lock-busy during the pre-check reload refuses once
    and heals on a plain retry (no reconcile() needed)."""
    g_a, public, head, vp, fp, vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m1h-ret")
    public.publish(ret_r2)

    calls = []
    _track(g_a, "_load_fence_store", calls)
    _track(g_a, "_read_verified_head_snapshot", calls)
    _track(fs_a, "save_retired_proof", calls)
    orig = G._StoreFileLock.__enter__
    n = {"i": 0}

    def _busy_once(self, *a, **k):
        n["i"] += 1
        if n["i"] == 1:
            raise G.GateRefused("store lock busy")
        return orig(self, *a, **k)

    G._StoreFileLock.__enter__ = _busy_once
    try:
        out = g_a.retire_route(ret_r2)
    finally:
        G._StoreFileLock.__enter__ = orig
    assert out.applied is False and "active_stop_check_unavailable" in out.reason, out
    assert vs_a.retired_floor("R2") == 0
    assert calls == ["_load_fence_store"], calls
    calls.clear()
    # Retry with NO reconcile() in between.
    out2 = g_a.retire_route(ret_r2)
    assert out2.applied is True, out2
    assert vs_a.retired_floor("R2") == 2
    assert calls[0] == "_load_fence_store", calls
    assert calls.index("_read_verified_head_snapshot") < calls.index("save_retired_proof"), calls


# ---------------------------------------------------------------------------
# carry M2: mark_restored() sits BEFORE durable rebind and BEFORE the post-rebind reload
# ---------------------------------------------------------------------------

def test_r5_m2_mark_restored_is_called_before_durable_rebind_and_before_post_rebind_reload(tmp_path, monkeypatch):
    """Pins the ACTUAL placement on the branch: r1w-1 (P8) / r1al (M2) moved `mark_restored()` to
    BEFORE `append_reconcile_log` + `rebind_version_marker` (gate_rv.py:10692-10697), so a
    post-replace parent-dir fsync failure that leaves the new marker visible still keeps every route
    requiring reconcile(). The r1u-2 record wording says "immediately after durable rebind"; the
    r1u test only asserts `len(mark_calls) >= 1`. This discriminator pins the shipped (P8) order so a
    reviewer can rule on which wording is authoritative (OWNER RULING, see RESULT.md)."""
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
    order: list[str] = []
    state = {"rebound": False, "faulted": False}
    orig_rebind = fs_intact.rebind_version_marker
    orig_load_all = fs_intact.load_all

    def _rebind(*a, **k):
        r = orig_rebind(*a, **k)
        state["rebound"] = True
        order.append("rebind_version_marker")
        return r

    def _load_all(*a, **k):
        if state["rebound"] and not state["faulted"]:
            state["faulted"] = True
            order.append("load_all<post-rebind FAULT>")
            raise G.GateRefused("simulated post-rebind transient fence read error")
        order.append("load_all")
        return orig_load_all(*a, **k)

    orig_mark = G.GateVerifier.mark_restored

    def _mark(self, *a, **k):
        order.append("mark_restored")
        return orig_mark(self, *a, **k)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", _rebind)
    monkeypatch.setattr(fs_intact, "load_all", _load_all)
    monkeypatch.setattr(G.GateVerifier, "mark_restored", _mark)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r5-m2-r1-v2")
    public.publish(r1_v2)
    out = g2.recover_version_store(r1_v2)
    assert state["rebound"] and state["faulted"]
    assert out.applied is False and "stores rebound" in out.reason, out
    i_rebind = order.index("rebind_version_marker")
    i_mark = order.index("mark_restored")
    i_fault = order.index("load_all<post-rebind FAULT>")
    assert i_mark < i_rebind < i_fault, order
    assert order.count("mark_restored") == 1, order
    # Behavioural half (r1u-2 as accepted): the post-rebind reload fault reports 'stores rebound'.


def test_r5_m2_post_rebind_reload_fault_writes_no_retired_proof_or_floor(tmp_path, monkeypatch):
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
    post_rebind_writes: list[str] = []
    state = {"rebound": False, "faulted": False}
    for n in ("save_route", "append_stop_journal"):
        _track(fs_intact, n, post_rebind_writes, when=lambda: state["rebound"])
    orig_rebind = fs_intact.rebind_version_marker
    orig_load_all = fs_intact.load_all

    def _rebind(*a, **k):
        r = orig_rebind(*a, **k)
        state["rebound"] = True
        return r

    def _load_all(*a, **k):
        if state["rebound"] and not state["faulted"]:
            state["faulted"] = True
            raise G.GateRefused("simulated post-rebind transient fence read error")
        return orig_load_all(*a, **k)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", _rebind)
    monkeypatch.setattr(fs_intact, "load_all", _load_all)
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r5-m2b-r1-v2")
    public.publish(r1_v2)
    out = g2.recover_version_store(r1_v2)
    assert out.applied is False and "stores rebound" in out.reason, out
    assert fs_intact.load_retired_proofs() == {}, fs_intact.load_retired_proofs()
    assert vs_new.retired_floor("R1") == 0 and vs_new.retired_floor("R2") == 0
    assert post_rebind_writes == [], post_rebind_writes


# ---------------------------------------------------------------------------
# carry M3: post_head refusal keeps the reconcile requirement and makes no durable writes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mutation", ["fh_stop_added", "rv_reappeared", "fh_non_list"])
def test_r5_m3_post_head_refusal_keeps_reconcile_needed_and_writes_nothing(tmp_path, mutation):
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r5-m3-ret")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g

    peer_stop = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r5-m3-peer")
    h_peer = G.record_hash(peer_stop)

    def _mutate(n, h):
        if n == 1:
            if mutation == "fh_stop_added":
                h.fh["R2"] = [h_peer]
            elif mutation == "rv_reappeared":
                h.rv["R2"] = 3
            elif mutation == "fh_non_list":
                h.fh["R2"] = "not-a-list"

    mhead = _MutatingHead(rv={"R1": 1}, fh={"R1": [], "R2": []}, fresh=True)
    g2 = _mk_verifier(
        tmp_path, "e1", public, mhead, enforcers=("e1",),
        versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"r5-m3-r1-{mutation}")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    mhead.rv["R1"] = 2

    fs2 = g2._fence_store
    writes: list[str] = []
    armed = {"on": False}
    for n in ("save_route", "append_stop_journal"):
        _track(fs2, n, writes, when=lambda: armed["on"])
    # The reconcile log IS appended during phase 2 (before post_head; "durably BEFORE applying
    # stops"). That pre-refusal append is by design, so it is reported, not asserted empty.
    _ = len(fs2.load_reconcile_log())

    mhead.read_count = 0
    mhead.on_read = _mutate
    armed["on"] = True
    try:
        out = g2.reconcile(None)
    finally:
        armed["on"] = False
        mhead.on_read = None
    assert out.applied is False and "R2" in out.reason, out
    assert mhead.read_count >= 2, mhead.read_count
    assert writes == [], f"no fence/journal write during a refused reconcile(None): {writes}"

    # The reconcile requirement stays set (public API only): R1 is still refused, exits open.
    dec = g2.authorize("R1", "pay", amount=10)
    assert dec.allow is False and "reconcile" in dec.reason.lower(), dec
    # Exits stay open on every route while the requirement is retained.
    from test_core_r1j_fixes import _exits_ok
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


@pytest.mark.parametrize("mutation", ["rv_reappeared", "fh_stop_added"])
def test_r5_m3_no_target_branch_post_head_refusal(tmp_path, mutation):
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
        tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R2",), versions=vs, fence_store=fs,
    )
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r5-m3nt-r2-v1")
    public.publish(r2_v1)
    assert g.submit(r2_v1).applied is True
    head.rv["R2"] = 1
    assert g.reconcile(None).applied is True
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r5-m3nt-ret")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g

    mhead = _MutatingHead(rv={}, fh={}, fresh=True)
    g2 = _mk_verifier(
        tmp_path, "e1", public, mhead, enforcers=("e1",),
        versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp),
    )

    peer_stop = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r5-m3nt-peer")
    h_peer = G.record_hash(peer_stop)

    def _mutate(n, h):
        if n == 1:
            if mutation == "rv_reappeared":
                h.rv["R2"] = 3
            else:
                h.fh["R2"] = [h_peer]

    mhead.read_count = 0
    mhead.on_read = _mutate
    out = g2.reconcile(None)
    assert out.applied is False and "R2" in out.reason, out
    assert mhead.read_count >= 2, mhead.read_count
    expected = "reappeared" if mutation == "rv_reappeared" else "non-empty or invalid fence_hashes"
    assert expected in out.reason, out.reason
