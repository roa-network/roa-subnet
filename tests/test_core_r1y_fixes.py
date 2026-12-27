"""Core round r1y regression & must-fail tests (owner rulings #15424, #15373, #15385).

Every `test_mustfail_r1y_*` test MUST FAIL on frozen `r1x` for its exact behavioural defect
and PASS on `r1y`. Every `test_control_r1y_*` control MUST PASS on both `r1x` and `r1y`.

Items covered:
 1. Fix 1 (X5 `retired_proofs_prev` backup slot):
    - 1a: overwriting a distinct lower prior retirement proof saves it atomically into
      `retired_proofs_prev[route_id]`; a two-fault retry rollback restores the prior proof
      instead of deleting all proof; healing clears `retired_proofs_prev[route_id]`.
    - 1b: corrupt `retired_proofs_prev` entries on disk are refused fail-closed like
      `retired_proofs`.
 2. Fix 2 (X1 compaction `GateRefused` sanitization):
    - direct `compact_stop_journal()` calls (both unlink and rewrite branches) sanitize even
      a path-bearing `GateRefused` raised by a wrapped storage operation, leaking zero paths
      in either the raised exception or captured logs while leaving the journal intact.
 3. Fix 3 (X6 fix (a) — drop `state.top` fallback, disk only):
    - in no-FenceStore mode (`fence_store=None`), a fresh `GateVerifier` on the same
      file-backed `VersionStore` (`state.top` empty) converges idempotently for the exact
      published retire record while still refusing an unpublished/unreadable same-version
      alternate record, any lower-version record, and all value acts on the retired route.
 4. Fix 4 (`_append_unsaved_stop_journal` raw exception log):
    - a custom adapter exception with an absolute path raised by `append_stop_journal()` is
      sanitized via `_format_safe_io_error` (errno + basename only, zero path leak).
 5. Fix 5 (`_store_file_lock` lock-open errno preservation):
    - `os.open` EIO on the `.lock` file preserves `errno=EIO` and lock basename without
      leaking the parent directory path.
 6. Fix 6 (`_persist_fence_with_prune` `jpath` initialized before `try:`):
    - an error computing the journal path after a successful main `FenceStore` save latches
      `journal_probe_error` without raising `NameError` or flipping `persisted` to `False`.
 7. Fix 7 (`_FORK_LOCK` bounded acquire + `mkdir` outside lock):
    - when another thread holds `_FORK_LOCK`, an offline one-key stop `submit()` returns
      bounded (`applied=True, persisted=False`) rather than stalling indefinitely.
 8. Fix 8 (`GateVerifier` shallow copy / deepcopy / pickle refusal):
    - `copy.copy(g)`, `copy.deepcopy(g)`, and `pickle.dumps(g)` all raise `GateRefused`.
 9. Fix 9 (`reconcile(None)` X7 report corner):
    - when a head stop on a skipped route latches `_journal_probe_error` and all remaining
      target routes have no local `_RouteState`, `reconcile(None)` returns `Outcome(False)`
      instead of reporting success while latched.
10. Strengthened controls (10a–10e):
    - 10a: offline one-key stop submitted during isolated constructor owner-lock EROFS is
      retained and recovered/committed on first reconcile before replacement v2 records.
    - 10b: guarding `pending_clear` whose named stop exists ONLY in `.stopjournal` is
      preserved during a save-stage journal fault with save-stage `errno=EIO` latched.
    - 10c: verifier-level withdrawn clearing receipt leaves journal stop uncompacted and
      route frozen.
    - 10d: live multi-threaded fork rendezvous around transient lock registration plus
      separate destructor-only (`__del__` without `close()`) PID guard proof.
    - 10e: X6 mismatch control where the alternate v2 retire record has positive own-node
      readback so only the durable `FenceStore.retired_proofs` hash check rejects it.
"""

from __future__ import annotations

import copy
import errno
import json
import logging
import os
from pathlib import Path
import pickle
import select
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
from tests.test_core_r1u_fixes import _patch_stat_for_path
from tests.test_core_r1w_fixes import _close_if_supported
from tests.test_core_r1x_fixes import (
    _assert_literal_six_exits_open,
    _probe_owner_lock_subprocess,
    _read_pipe_bounded,
    _waitpid_bounded,
)


# ---------------------------------------------------------------------------
# 1. Fix 1 (ORDER 1 — X5): retired_proofs_prev backup slot
# ---------------------------------------------------------------------------


def test_mustfail_r1y_1a_x5_retired_proofs_prev_restored_on_two_fault_rollback_and_cleared_on_heal(
    tmp_path, monkeypatch
):
    """Fix 1a (MUST FAIL on r1x, PASS on r1y):
    1. Retire R2 at v2 (P1) cleanly, then reopen R2 at v3.
    2. Attempt 1 with P2 (v4 retire): both `retire_head_floor` and `retired_floor` raise ->
       P2 is kept on disk, `_fence_error` is latched, and P1 is backed up in `retired_proofs_prev`.
    3. Attempt 2 with P2: `retire_head_floor` fails pre-replace while `retired_floor` returns
       real floor `2` -> rollback runs:
       - On r1x: `fs.load_retired_proofs()` loses R2 (`{}` — P1 deleted!).
       - On r1y: `fs.load_retired_proofs()["R2"] == P1`, `retired_proofs_prev` is empty,
         value acts on R2 stay refused, and all 6 literal exits stay open.
    4. Heal: direct Attempt 3 (#14713(b), no reconcile) succeeds with proof == P2 and no prev entry."""
    g, public, head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Step 1: retire R2 at v2 (P1) cleanly
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y1-p1")
    public.publish(p1)
    out_p1 = g.retire_route(p1)
    assert out_p1.applied is True and out_p1.persisted is True
    assert vs.retired_floor("R2") == 2
    assert fs.load_retired_proofs()["R2"] == p1

    # Reopen R2 at v3 (strictly above retired_floor=2)
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1y1-open-v3")
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Step 2 (Attempt 1): P2 (v4 retire) with BOTH retire_head_floor AND retired_floor raising
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y1-p2")
    public.publish(p2)

    orig_retire = vs.retire_head_floor
    orig_ret_floor = vs.retired_floor
    orig_save_ret = fs.save_retired_proof

    monkeypatch.setattr(vs, "retire_head_floor", lambda r, v: (_ for _ in ()).throw(G.GateRefused("write fault 1")))
    fail_readback = {"on": False}

    def flaky_ret_floor(route_id: str) -> int:
        if fail_readback["on"]:
            raise G.GateRefused("simulated retired_floor readback EIO")
        return orig_ret_floor(route_id)

    def arm_readback_fault(record, **kw):
        res = orig_save_ret(record, **kw)
        fail_readback["on"] = True
        return res

    monkeypatch.setattr(vs, "retired_floor", flaky_ret_floor)
    monkeypatch.setattr(fs, "save_retired_proof", arm_readback_fault)

    out1 = g.retire_route(p2)
    assert out1.applied is False and out1.persisted is False
    assert fs.load_retired_proofs()["R2"] == p2
    assert g.authorize("R1", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Step 3 (Attempt 2): readback heals (returns real floor 2 < 4), retire_head_floor still fails pre-replace
    fail_readback["on"] = False
    monkeypatch.setattr(fs, "save_retired_proof", orig_save_ret)
    out2 = g.retire_route(p2)
    assert out2.applied is False and out2.persisted is False
    assert "rolled back" in out2.reason

    # Behavioural check: P1 MUST be restored as the durable retired proof (r1x drops R2 -> {})!
    proofs_after_rb = fs.load_retired_proofs()
    assert "R2" in proofs_after_rb and proofs_after_rb["R2"] == p1, (
        f"two-fault rollback must restore distinct prior proof P1 from retired_proofs_prev; got {proofs_after_rb}"
    )
    disk_after_rb = json.loads(fp.read_text(encoding="utf-8"))
    assert disk_after_rb.get("retired_proofs_prev", {}) == {}
    assert vs.retired_floor("R2") == 2
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Step 4 (Heal): direct Attempt 3 succeeds without reconcile (#14713(b)) and clears retired_proofs_prev
    monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
    out3 = g.retire_route(p2)
    assert out3.applied is True and out3.persisted is True
    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs()["R2"] == p2
    disk_after_heal = json.loads(fp.read_text(encoding="utf-8"))
    assert disk_after_heal.get("retired_proofs_prev", {}) == {}
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


def test_mustfail_r1y_1b_x5_corrupt_retired_proofs_prev_refused_fail_closed(tmp_path):
    """Fix 1b (MUST FAIL on r1x, PASS on r1y):
    `FenceStore._read_raw()` validates `retired_proofs_prev` with the same strict schema checks as
    `retired_proofs`, refusing corrupt backup entries fail-closed instead of silently ignoring them."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g)
    del g

    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw["retired_proofs_prev"] = {"R2": {"not": "a-valid-retire-record"}}
    fp.write_text(json.dumps(raw), encoding="utf-8")

    fs2 = G.FenceStore(path=fp)
    try:
        with pytest.raises(G.GateRefused, match="corrupt|structure"):
            fs2.load_retired_proofs()
    finally:
        fs2.close()


# ---------------------------------------------------------------------------
# 2. Fix 2 (ORDER 2 — X1): compact_stop_journal sanitizes raised GateRefused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["unlink_GateRefused", "rewrite_GateRefused"])
def test_mustfail_r1y_2_x1_compact_stop_journal_sanitizes_raised_gaterefused(
    tmp_path, monkeypatch, caplog, branch
):
    """Fix 2 (MUST FAIL on r1x, PASS on r1y):
    If a wrapped storage operation inside `compact_stop_journal()` (unlink or rewrite branch) raises
    `GateRefused` containing an absolute path, direct callers must receive a sanitized `GateRefused`
    with zero path leak in both the raised exception and captured logs, leaving `.stopjournal` intact."""
    sentinel = "/secret_compaction_sentinel_r1y/private/path"
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1y2-s1-{branch}")
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid=f"r1y2-s2-{branch}")
    assert g.submit(stop1).persisted is True

    if branch == "unlink_GateRefused":
        assert fs.append_stop_journal(stop1, base_known=True) is True
        real_unlink = Path.unlink

        def spy_unlink(self_path, *a, **kw):
            if os.fspath(self_path) == os.fspath(jpath):
                raise G.GateRefused(f"boom {sentinel}")
            return real_unlink(self_path, *a, **kw)

        monkeypatch.setattr(Path, "unlink", spy_unlink)
    else:
        # stop1 in main fence, stop2 only in journal -> triggers rewrite via os.replace
        assert fs.append_stop_journal(stop1, base_known=True) is True
        assert fs.append_stop_journal(stop2, base_known=True) is True
        real_replace = os.replace

        def spy_replace(src, dst, *a, **kw):
            if os.fspath(dst) == os.fspath(jpath):
                raise G.GateRefused(f"boom {sentinel}")
            return real_replace(src, dst, *a, **kw)

        monkeypatch.setattr(os, "replace", spy_replace)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        with pytest.raises(G.GateRefused) as exc_info:
            fs.compact_stop_journal(verified_spent_by_route={})

    exc_msg = str(exc_info.value)
    log_msgs = [r.getMessage() for r in caplog.records]
    assert sentinel not in exc_msg and "secret_compaction_sentinel_r1y" not in exc_msg, (
        f"compact_stop_journal leaked raw GateRefused path to caller: {exc_msg!r}"
    )
    assert all("secret_compaction_sentinel_r1y" not in m for m in log_msgs), (
        f"compact_stop_journal leaked path into logs: {log_msgs}"
    )
    assert jpath.name in exc_msg
    assert jpath.is_file(), "journal file must remain intact on failed compaction"
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. Fix 3 (ORDER 3 — X6 fix a): drop state.top fallback, disk VersionStore only
# ---------------------------------------------------------------------------


def test_mustfail_r1y_3_x6_no_fence_store_retire_converges_from_disk_version_store(tmp_path):
    """Fix 3 (MUST FAIL on r1x, PASS on r1y):
    With a file-backed `VersionStore` and `fence_store=None`:
    1. Retire R2 at v2 cleanly on verifier `g1`.
    2. Construct a fresh verifier `g2` on the SAME file-backed `VersionStore` (`fence_store=None`,
       `enforcer_set=("e1",)`, `state.top` empty) after R2 drops from head, and directly retry
       `g2.retire_route(ret_r2)` (no reconcile prerequisite per #14713(b)):
       - On r1x: refuses because `state.top` is `None`!
       - On r1y: accepts idempotently (`applied=True`) from on-disk `VersionStore` retired floor
         + public highest + own-node readback alone.
    3. Negatives: an unpublished/unreadable alternate retire record at v2 and a lower-version
       retire record (v1) are both refused, value acts on R2 stay refused, and all 6 literal
       exits stay open."""
    vp = tmp_path / "vs_nofs.json"
    vs1 = G.VersionStore.init(vp)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1y3-r1-v1")
    open_r2 = rec(1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1y3-r2-v1")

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

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y3-r2-ret")
    public.publish(ret_r2)
    out_ret1 = g1.retire_route(ret_r2)
    assert out_ret1.applied is True and out_ret1.persisted is True
    assert vs1.retired_floor("R2") == 2
    g1.close()

    # Fresh verifier g2 on the SAME file-backed VersionStore with fence_store=None (state.top is empty!)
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
    assert "R2" not in g2._routes

    out_retry = g2.retire_route(ret_r2)
    assert out_retry.applied is True, (
        f"no-FenceStore exact retry on fresh verifier must converge from disk VersionStore: {out_retry}"
    )
    assert "already retired" in out_retry.reason
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")

    # Negative 1: an unpublished/unreadable alternate retire record at v2 MUST be refused
    ret_r2_diff = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y3-r2-diff")
    out_diff = g2.retire_route(ret_r2_diff)
    assert out_diff.applied is False
    assert "strictly above" in out_diff.reason

    # Negative 2: a lower version retire record (v1) MUST be refused
    ret_r2_low = rec(1, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y3-r2-low")
    out_low = g2.retire_route(ret_r2_low)
    assert out_low.applied is False
    assert "strictly above" in out_low.reason
    g2.close()


# ---------------------------------------------------------------------------
# 4. Fix 4: _append_unsaved_stop_journal raw exception log sanitized
# ---------------------------------------------------------------------------


def test_mustfail_r1y_4_append_unsaved_stop_journal_log_sanitizes_adapter_exception(
    tmp_path, monkeypatch, caplog
):
    """Fix 4 (MUST FAIL on r1x, PASS on r1y):
    When main `save_route` fails and `append_stop_journal` raises an `OSError` carrying an absolute
    path, `_append_unsaved_stop_journal` must log errno + basename only (zero path leak) while
    keeping the offline stop applied in memory (`persisted=False`) and all 6 exits open."""
    sentinel = "secret_adapter_dir_r1y_7742"
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    monkeypatch.setattr(fs, "save_route", lambda *a, **kw: (_ for _ in ()).throw(G.GateRefused("store lock busy")))
    monkeypatch.setattr(
        fs,
        "append_stop_journal",
        lambda *a, **kw: (_ for _ in ()).throw(
            OSError(errno.EIO, "Input/output error", f"/{sentinel}/sub/{jpath.name}")
        ),
    )

    stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1y4-stop")
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
        out = g.submit(stop)

    assert out.applied is True and out.persisted is False
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs, "expected ERROR log when append_stop_journal raises"
    assert all(sentinel not in m for m in msgs), f"adapter exception leaked path in log: {msgs}"
    assert any("errno=EIO" in m and jpath.name in m for m in msgs), f"expected errno=EIO + basename: {msgs}"
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Fix 5: _store_file_lock preserves errno on lock-open without path leak
# ---------------------------------------------------------------------------


def test_mustfail_r1y_5_store_file_lock_open_preserves_errno_without_path_leak(tmp_path, monkeypatch):
    """Fix 5 (MUST FAIL on r1x, PASS on r1y):
    An `OSError(EIO, ..., '<sentinel>/.../.lock')` during `_store_file_lock`'s `os.open` must
    preserve `errno=EIO` and the lock basename without leaking the directory sentinel."""
    sentinel = "secret_lock_open_dir_r1y_8812"
    work_dir = tmp_path / sentinel
    work_dir.mkdir(parents=True, exist_ok=True)
    fp = work_dir / "fence_lock_test.json"
    lock_path = fp.parent / f".{fp.name}.lock"

    real_open = os.open

    def spy_open(path, flags, mode=0o777, *a, **kw):
        if os.fspath(path) == os.fspath(lock_path):
            raise OSError(errno.EIO, "Input/output error", os.fspath(lock_path))
        return real_open(path, flags, mode, *a, **kw)

    monkeypatch.setattr(os, "open", spy_open)
    with pytest.raises(G.GateRefused) as exc_info:
        with G._store_file_lock(fp):
            pass

    msg = str(exc_info.value)
    assert sentinel not in msg, f"lock-open error leaked absolute directory path: {msg!r}"
    assert "errno=EIO" in msg and lock_path.name in msg, (
        f"lock-open error must preserve errno=EIO and lock basename: {msg!r}"
    )


# ---------------------------------------------------------------------------
# 6. Fix 6: _persist_fence_with_prune jpath initialized before try
# ---------------------------------------------------------------------------


def test_mustfail_r1y_6_persist_fence_jpath_error_preserves_main_save_and_latches_journal_error(
    tmp_path, monkeypatch
):
    """Fix 6 (MUST FAIL on r1x, PASS on r1y):
    If `_stop_journal_path()` raises inside `_persist_fence_with_prune()` AFTER `save_route()`
    succeeded:
    - On r1x: `jpath` was unbound inside the `except` handler, raising `NameError` and flipping
      the already-durable main save into `persisted=False` + `_fence_error`!
    - On r1y: `jpath` is initialized to `None` before `try:`, so main save stays `persisted=True`,
      `journal_probe_error` latches cleanly, and `_fence_error` stays `None`."""
    g, _public, _head, _vp, _fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    orig_jpath = G._stop_journal_path
    orig_save = fs.save_route
    after_save = {"on": False}

    def wrapped_save(*a, **kw):
        res = orig_save(*a, **kw)
        after_save["on"] = True
        return res

    def flaky_jpath(path):
        if after_save["on"]:
            raise RuntimeError("simulated journal path error")
        return orig_jpath(path)

    monkeypatch.setattr(fs, "save_route", wrapped_save)
    monkeypatch.setattr(G, "_stop_journal_path", flaky_jpath)

    stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1y6-stop")
    out = g.submit(stop)

    assert out.applied is True and out.persisted is True, (
        f"main FenceStore save succeeded; jpath error must NOT flip persisted=False via NameError: {out}"
    )
    assert g.journal_probe_error is not None and "<journal>" in g.journal_probe_error
    assert g._fence_error is None
    assert G.record_hash(stop) in fs.load_all()["R2"][0]
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 7. Fix 7: _FORK_LOCK contention is bounded for offline stops
# ---------------------------------------------------------------------------


def test_mustfail_r1y_7_fork_lock_contention_is_bounded_for_offline_stop(tmp_path, monkeypatch):
    """Fix 7 (MUST FAIL on r1x, PASS on r1y):
    While a helper thread holds `G._FORK_LOCK` longer than the lock timeout, submitting an offline
    one-key stop on the main thread MUST return bounded (`applied=True, persisted=False`) rather
    than waiting unboundedly for the helper thread to release `G._FORK_LOCK`."""
    g, _public, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.25)

    held = threading.Event()
    release = threading.Event()

    def hold_fork_lock():
        with G._FORK_LOCK:
            held.set()
            release.wait(timeout=2.2)

    worker = threading.Thread(target=hold_fork_lock, daemon=True)
    worker.start()
    assert held.wait(timeout=2.0), "helper thread failed to acquire _FORK_LOCK"
    try:
        stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1y7-stop")
        t0 = time.monotonic()
        out = g.submit(stop)
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        worker.join(timeout=3.0)
        assert not worker.is_alive()

    assert out.applied is True and out.persisted is False, (
        f"offline stop must return applied=True, persisted=False when _FORK_LOCK is held: {out}"
    )
    assert elapsed < 1.5, f"submit() stalled on unbounded _FORK_LOCK wait ({elapsed:.2f}s)"
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 8. Fix 8: GateVerifier refuses shallow copy, deepcopy, and pickle
# ---------------------------------------------------------------------------


def test_mustfail_r1y_8_gate_verifier_refuses_shallow_copy_deepcopy_and_pickle(tmp_path):
    """Fix 8 (MUST FAIL on r1x, PASS on r1y):
    `copy.copy(g)`, `copy.deepcopy(g)`, and `pickle.dumps(g)` on a `GateVerifier` must all fail
    closed with `GateRefused` (preventing a shallow copy's `__del__` from closing live stores)."""
    g, _public, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    with pytest.raises(G.GateRefused, match="copied or pickled"):
        copy.copy(g)
    with pytest.raises(G.GateRefused, match="copied or pickled"):
        copy.deepcopy(g)
    with pytest.raises(G.GateRefused, match="copied or pickled"):
        pickle.dumps(g)
    # Original verifier remains live and healthy
    assert g.authorize("R1", "pay", amount=10).allow is True
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 9. Fix 9: reconcile(None) X7 report corner (no target enters _persist_fence)
# ---------------------------------------------------------------------------


def test_mustfail_r1y_9_reconcile_none_surfaces_journal_fault_when_targets_have_no_local_state(
    tmp_path, monkeypatch
):
    """Fix 9 (MUST FAIL on r1x, PASS on r1y):
    Route R1 has a withdrawn clearing receipt (so `reconcile(None)` skips R1 in `skipped_routes`),
    and the only remaining target route R3 is zero-version with NO local `_RouteState` yet.
    A head-supplied stop for R1 is persisted during `_admit_head_stop()` while journal `lstat`
    faults after `_load_fence_store()`:
    - On r1x: R3 has `state is None`, so the loop never enters `_persist_fence()` and
      `reconcile(None)` returns `Outcome(True, 'reconciled (R3); skipped routes ...')` even though
      `journal_probe_error` is latched!
    - On r1y: unconditional post-loop check catches `journal_probe_error` and returns
      `Outcome(False, ...)` without clearing reconcile flags."""
    vp = tmp_path / "vs9.json"
    fp = tmp_path / "fs9.json"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R1", "R3"))
    head = _FaultHead(rv={"R1": 0, "R3": 0}, fh={"R1": [], "R3": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1y9-open-r1")
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        fence_store=fs,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
        known_routes=("R1", "R3"),
    )
    public.publish(open_r1)
    assert g.submit(open_r1).applied is True
    head.rv["R1"] = 1
    assert g.reconcile(None).applied is True

    # Seed a cleared stop on R1, then withdraw its clearing receipt from public readback
    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1y9-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).persisted is True
    clr1 = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid="r1y9-clr1",
        cleared=(h1,),
    )
    public.publish(clr1)
    assert g.submit(clr1).applied is True
    assert g.complete_clear("R1", 2) is True

    # Corrupt clr1's readback hash (keeping public highest at v2) so _load_fence_store()
    # flags R1 in _spent_readback_errors without triggering a bulk-floor rollback refusal
    public._entries[("R1", 2)]["hash"] = "0x" + "0" * 64

    # Seed a journal file so _persist_fence probes it during _admit_head_stop
    s_head = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="r1y9-head-stop")
    h_head = G.record_hash(s_head)
    jpath = G._stop_journal_path(fp)
    assert fs.append_stop_journal(s_head, base_known=True) is True
    assert "R3" not in g._routes

    # Arm journal lstat EIO ONLY once _admit_head_stop runs (after initial _load_fence_store succeeds)
    arm = {"fault": False}
    orig_admit = g._admit_head_stop

    def spy_admit(record):
        arm["fault"] = True
        return orig_admit(record)

    real_lstat = os.lstat

    def spy_lstat(path, *a, **kw):
        if arm["fault"] and os.fspath(path) == os.fspath(jpath):
            raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
        return real_lstat(path, *a, **kw)

    monkeypatch.setattr(g, "_admit_head_stop", spy_admit)
    monkeypatch.setattr(os, "lstat", spy_lstat)

    head.fh["R1"] = [h_head]
    out_rec = g.reconcile(None, head_records=(s_head,))
    assert out_rec.applied is False, (
        f"reconcile(None) must refuse when _admit_head_stop latched journal_probe_error: {out_rec}"
    )
    assert "journal" in out_rec.reason.lower()
    assert g.journal_probe_error is not None
    assert h_head in fs.load_all()["R1"][0]
    assert g.authorize("R1", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R3")
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 10. Strengthened controls (pass on both r1x and r1y; close seat test-coverage Lows)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fault_store", ["version_only", "fence_only"])
def test_control_r1y_10a_ctor_owner_lock_fault_offline_stop_recovered_on_first_reconcile(
    tmp_path, monkeypatch, fault_store
):
    """Control 10a: submit an offline one-key stop while isolated constructor owner-lock EROFS is
    active and head commit is unavailable; assert durable retention (side journal or main store),
    then heal and prove first `reconcile(None)` commits the stop to head while keeping it durable
    on disk (main FenceStore for `version_only`; side journal for `fence_only` while CD-P-2300
    refuses prior to final per-route persistence) before any replacement v2 record."""
    g1, public, head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target_owner = os.fspath(G._owner_lock_path(vp if fault_store == "version_only" else fp))
    real_open = os.open

    def spy_open(path, flags, mode=0o777, *a, **kw):
        if os.fspath(path) == target_owner:
            raise OSError(errno.EROFS, "Read-only file system", target_owner)
        return real_open(path, flags, mode, *a, **kw)

    monkeypatch.setattr(os, "open", spy_open)
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)

    # Make head commit unavailable during the active constructor fault
    orig_commit = head.commit_one_key
    monkeypatch.setattr(
        head,
        "commit_one_key",
        lambda _rec: (_ for _ in ()).throw(RuntimeError("head unreachable during fault")),
    )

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
    stop_offline = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A,),
        route="R2",
        rid=f"r1y10a-offline-{fault_store}",
    )
    h_stop = G.record_hash(stop_offline)
    out_stop = g2.submit(stop_offline)
    assert out_stop.applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")

    jpath = G._stop_journal_path(fp)
    if fault_store == "fence_only":
        assert out_stop.persisted is False
        assert jpath.is_file()
        assert h_stop in {d for _r, d, _bk in fs2.load_stop_journal()}
    else:
        assert out_stop.persisted is True
        assert h_stop in fs2.load_all()["R2"][0]
    assert h_stop not in head.fh.get("R2", [])

    # Heal fault and restore head commit; first reconcile MUST recover & commit stop to head
    monkeypatch.undo()
    assert head.commit_one_key == orig_commit
    out_rec1 = g2.reconcile(None)
    assert out_rec1.applied is False  # fresh verifier still needs replacement v2 per CD-P-2300
    assert vs2.probe_error is None
    assert fs2.probe_error is None
    assert h_stop in head.fh.get("R2", []), "first reconcile must commit recovered offline stop to head"
    if fault_store == "version_only":
        assert h_stop in fs2.load_all()["R2"][0], "offline stop must remain durable in main FenceStore"
    else:
        assert h_stop in {d for _r, d, _bk in fs2.load_stop_journal()}, (
            "offline stop must remain durable in side journal until post-replacement persistence"
        )
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")
    _close_if_supported(g2)


def test_control_r1y_10b_save_route_unresolved_journal_guard_retained_and_save_stage_latch(
    tmp_path, monkeypatch
):
    """Control 10b: a `pending_clear` entry whose named stop exists ONLY in `.stopjournal` (NOT in
    main `fence`) MUST be preserved when save-stage journal `lstat` EIO hits, and `journal_probe_error`
    must carry the save-stage `errno=EIO` diagnostic."""
    g, public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    s_jonly = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1y10b-jonly")
    h_jonly = G.record_hash(s_jonly)
    clr_jonly = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid="r1y10b-clr",
        cleared=(h_jonly,),
    )
    # Put s_jonly ONLY in .stopjournal (NOT in main fence), and pending_clear[2] in main store
    assert fs.append_stop_journal(s_jonly, base_known=True) is True
    fs.save_route("R1", {}, set(), {2: (clr_jonly, (h_jonly,))}, verified_spent=set())

    # Now attempt save_route with prune_pending_versions={2} while journal lstat faults with EIO
    _patch_stat_for_path(monkeypatch, jpath, lambda: OSError(errno.EIO, "Input/output error", os.fspath(jpath)))
    pruned: set[int] = set()
    j_errs: list[str] = []
    fs.save_route(
        "R1",
        {},
        set(),
        {2: (clr_jonly, (h_jonly,))},
        prune_pending_versions={2},
        pruned_out=pruned,
        journal_error_out=j_errs,
        verified_spent=set(),
    )
    assert 2 not in pruned
    assert j_errs and "errno=EIO" in j_errs[0] and jpath.name in j_errs[0]
    assert str(tmp_path) not in j_errs[0]
    disk = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk["routes"]["R1"]["pending_clear"], (
        "journal-only guard pending_clear[2] must be preserved when journal observation faults"
    )
    monkeypatch.undo()
    _close_if_supported(g)


def test_control_r1y_10c_withdrawn_clearing_receipt_verifier_level_preserves_journal_stop(tmp_path):
    """Control 10c: withdraw a clearing receipt from public readback, reload a fresh verifier so
    `state.spent` demotes the unverified digest, and verify the signed stop in `.stopjournal`
    survives compaction and keeps R2 frozen."""
    g1, public, head, vp, fp, _vs1, fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1y10c-stop")
    h1 = G.record_hash(stop1)
    assert g1.submit(stop1).persisted is True

    clr = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1y10c-clr",
        cleared=(h1,),
    )
    public.publish(clr)
    assert g1.submit(clr).applied is True
    assert g1.complete_clear("R2", 2) is True
    assert fs1.append_stop_journal(stop1, base_known=True) is True
    _close_if_supported(g1)
    del g1

    # Actually withdraw clr from public readback before restarting verifier
    public._entries.pop(("R2", 2), None)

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
    # Compact using g2's actual verified state.spent (which must NOT include unverified h1)
    fs2.compact_stop_journal(verified_spent_by_route={r: st.spent for r, st in g2._routes.items()})
    assert G._stop_journal_path(fp).is_file()
    assert h1 in {d for _r, d, _bk in fs2.load_stop_journal()}
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")
    _close_if_supported(g2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX os.fork required")
def test_control_r1y_10d_multithreaded_fork_rendezvous_and_destructor_only_pid_guard(tmp_path):
    """Control 10d:
    Part A: a live worker thread holds a transient `_store_file_lock` coordinated via
    `threading.Event` while the main thread forks; child closes inherited transient fd without
    `LOCK_UN`, worker releases cleanly, and parent can immediately re-acquire the lock.
    Part B: destructor-only (`__del__()` WITHOUT calling `close()` first) with at-fork hook
    bypassed still skips `LOCK_UN` via the PID guard and preserves the live parent's flock."""
    # Part A: multi-threaded fork rendezvous (run in an isolated child process so pytest itself stays clean)
    fp_mt = tmp_path / "mt_lock.json"
    r_fd, w_fd = os.pipe()
    pid_outer = os.fork()
    if pid_outer == 0:
        os.close(r_fd)
        try:
            lock_held = threading.Event()
            release_worker = threading.Event()
            worker_err: list[str] = []

            def worker_fn():
                try:
                    with G._store_file_lock(fp_mt):
                        lock_held.set()
                        release_worker.wait(timeout=4.0)
                except BaseException as exc:
                    worker_err.append(repr(exc))

            t = threading.Thread(target=worker_fn, daemon=True)
            t.start()
            if not lock_held.wait(timeout=3.0):
                os.write(w_fd, b"WORKER_TIMEOUT")
                os.close(w_fd)
                os._exit(2)

            pre_fds = list(G._LIVE_TRANSIENT_LOCK_FDS)
            if not pre_fds:
                worker_err.append("no_live_transient_fds")
            hold_r, hold_w = os.pipe()
            chk_r, chk_w = os.pipe()
            pid_child = os.fork()
            if pid_child == 0:
                os.close(w_fd)
                os.close(hold_w)
                os.close(chk_r)
                all_closed = True
                for dfd in pre_fds:
                    try:
                        os.fstat(dfd)
                        all_closed = False
                    except OSError as exc:
                        if exc.errno != errno.EBADF:
                            all_closed = False
                os.write(chk_w, b"CLOSED" if all_closed else b"LEAKED")
                os.close(chk_w)
                try:
                    select.select([hold_r], [], [], 3.0)
                except OSError:
                    pass
                os._exit(0)
            os.close(hold_r)
            os.close(chk_w)
            child_chk = _read_pipe_bounded(chk_r, timeout=3.0).decode("utf-8")
            os.close(chk_r)
            if child_chk != "CLOSED":
                worker_err.append(f"child_fds:{child_chk}")
            try:
                with G._store_file_lock(fp_mt, timeout=0.05):
                    worker_err.append("lock_unlocked_by_child")
            except G.GateRefused as exc:
                if "store lock busy" not in str(exc):
                    worker_err.append(f"unexpected_contend:{exc}")

            # Release worker lock while pid_child is STILL ALIVE, then re-acquire from parent
            release_worker.set()
            t.join(timeout=3.0)
            acquired = False
            try:
                with G._store_file_lock(fp_mt, timeout=0.5):
                    acquired = True
            except BaseException as exc:
                worker_err.append(f"reacquire:{exc!r}")
            try:
                os.close(hold_w)
            except OSError:
                pass
            _waitpid_bounded(pid_child, timeout=3.0)
            msg = "OK" if (acquired and not worker_err) else f"FAIL:{worker_err}"
            os.write(w_fd, msg.encode("utf-8"))
            os.close(w_fd)
            os._exit(0 if msg == "OK" else 3)
        except BaseException:
            os._exit(99)

    os.close(w_fd)
    try:
        out_mt = _read_pipe_bounded(r_fd, timeout=10.0).decode("utf-8")
    finally:
        try:
            os.close(r_fd)
        except OSError:
            pass
        st_outer = _waitpid_bounded(pid_outer, timeout=5.0)
    assert os.WIFEXITED(st_outer) and os.WEXITSTATUS(st_outer) == 0, f"MT fork failed: {out_mt!r}"
    assert out_mt == "OK"

    # Part B: destructor-only (__del__ without close()) PID guard with at-fork hook bypassed
    g, _public, _head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    G._LIVE_OWNER_STORES.discard(vs)
    G._LIVE_OWNER_STORES.discard(fs)
    try:
        pid_del = os.fork()
        if pid_del == 0:
            try:
                assert vs._owner_fd is not None and fs._owner_fd is not None
                # Invoke ONLY __del__ (NOT close()!) so destructor-only PID guard is exercised directly
                vs.__del__()
                fs.__del__()
                os._exit(0)
            except BaseException:
                os._exit(99)
        st_del = _waitpid_bounded(pid_del, timeout=5.0)
        assert os.WIFEXITED(st_del) and os.WEXITSTATUS(st_del) == 0
    finally:
        G._LIVE_OWNER_STORES.add(vs)
        G._LIVE_OWNER_STORES.add(fs)

    probe = _probe_owner_lock_subprocess(vp, fp)
    assert "already owned" in probe["vs"] and "already owned" in probe["fs"], (
        f"destructor-only __del__ in child must NEVER unlock parent flock; got {probe}"
    )
    _close_if_supported(g)


def test_control_r1y_10e_x6_mismatch_control_with_consistent_readback_still_refused_by_disk_proof(
    tmp_path,
):
    """Control 10e: give an alternate v2 retire record positive own-node readback so that ONLY the
    durable `FenceStore.retired_proofs` exact-hash check rejects it on idempotent retry."""
    g, public, head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y10e-ret")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    assert vs.retired_floor("R2") == 2
    assert fs.load_retired_proofs()["R2"] == ret_r2

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True

    # Publish an alternate same-version v2 retire record so _readback_ok(ret_r2_alt) IS TRUE!
    ret_r2_alt = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1y10e-alt")
    public.publish(ret_r2_alt)
    assert g._readback_ok(ret_r2_alt) is True

    # Only the durable FenceStore.retired_proofs hash match distinguishes ret_r2 from ret_r2_alt
    out_alt = g.retire_route(ret_r2_alt)
    assert out_alt.applied is False
    assert "strictly above" in out_alt.reason

    # Restore exact published record and verify exact retry converges idempotently
    public.publish(ret_r2)
    out_exact = g.retire_route(ret_r2)
    assert out_exact.applied is True and "already retired" in out_exact.reason
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)
