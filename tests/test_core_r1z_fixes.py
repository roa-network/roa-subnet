"""Core round r1z tidy-round regression & must-fail tests (owner rulings #15424, #14828, #15373, #15385).

Every `test_mustfail_r1z_*` test MUST FAIL on `r1y` for its exact behavioural defect and PASS on `r1z`.
Every `test_control_r1z_*` control MUST PASS on both `r1y` and `r1z`.

Items covered:
 1. Fix Z1 (stale backup floor guard):
    - On rollback, `retired_proofs_prev[route_id]` is restored ONLY if `backup.version >= retired_floor`;
      otherwise the stale backup is dropped in the same atomic write while an above-floor primary
      (`version >= retired_floor > 0`) is kept so recovery evidence is never emptied.
 2. Fix Z2 (no-FenceStore idempotent convergence predicate):
    - 2a: memory-only `VersionStore(None)` with `fence_store=None` refuses idempotent `"already retired"`
      and falls through to `"strictly above"`.
    - 2b: legacy `enforcer_set=None` with memory-only `VersionStore` and `fence_store=None`
      refuses idempotent `"already retired"` and falls through to `"strictly above"`.
 3. Fix Z3 (raw error text sanitization):
    - 3a: `_record_floor_write_error()` sanitizes sentinel paths in `floor_error`, `Outcome.reason`,
      and captured logs via `_format_safe_io_error`.
    - 3b: `observe_route()` sanitizes sentinel paths raised by `versions.highest` / floor getters.
 4. Fix Z4 (`rollback_retired_proof` previous-record validation):
    - `rollback_retired_proof(..., previous=...)` runs the same kind/route/problems/scope checks as
      `save_retired_proof()` before writing, refusing invalid `previous` records with disk unchanged.
 5. Fix Z5 (fd leak guard & secondary cleanup isolation):
    - 5a: `_atomic_write_json()` closes the `mkstemp` fd if `os.fdopen` raises.
    - 5b: `compact_stop_journal()` closes the `mkstemp` fd if `os.fdopen` raises.
    - 5c: a non-OSError secondary temp-file cleanup failure in `compact_stop_journal()` never masks
      the primary sanitized `GateRefused`.
 6. Fix Z6 (`_append_unsaved_stop_journal` pathless adapter text):
    - Drops `allow_pathless_msg=True` at the adapter log seam so opaque pathless `OSError` text is
      not logged verbatim.
 7. Fix Z7 (constructor `_FORK_LOCK` timeout degradation & no-fd disposal fast-path):
    - `_FORK_LOCK` timeout during `VersionStore(path)` / `FenceStore(path)` construction records
      `probe_error` instead of aborting construction, keeping all 6 literal exits open; no-fd
      `close()`/`__del__` returns without blocking on `_FORK_LOCK`.
 8. Controls (pass on both `r1y` and `r1z`):
    - 8a: fault-injection control for BOTH `clear_retired_proof_prev` failure branches (post-success
      and idempotent convergence) with sentinel-path OSError(EIO), verifying fail-closed refusal,
      zero path leak, durable proof/floor retention, 6 exits open, and clean direct retry (#14713(b)).
    - 8b: no-FenceStore published-alternate same-version retire control asserting value acts remain
      refused, `retired_floor` is unchanged, `two_key` is `None`, and all 6 exits stay open.
    - 8c: normal `backup.version >= retired_floor` restore control, old-format JSON without
      `retired_proofs_prev`, and proof that `retired_proofs_prev` is never admission/recovery evidence.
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
# 1. Fix Z1: stale backup below on-disk retired floor dropped on rollback
# ---------------------------------------------------------------------------


def test_mustfail_r1z_1_stale_backup_below_retired_floor_dropped_on_rollback(tmp_path, monkeypatch):
    """Fix Z1 (MUST FAIL on r1y, PASS on r1z):
    1. Retire R2 at v2 (P1) cleanly -> floor=2, primary=P1, backup={}.
    2. Reopen R2 at v3 cleanly.
    3. Retire R2 at v4 (P2) while `clear_retired_proof_prev` fails once -> floor=4 lands,
       primary=P2, stale backup=P1 (v2) remains on disk.
    4. Reconcile clears latch and reopen R2 at v5 (above floor=4) while stale backup P1 (v2)
       remains in `retired_proofs_prev`.
    5. Attempt 1 of P3 (v6 retire): both `retire_head_floor` and `retired_floor` fail -> P3 kept,
       backup=P1 (v2) preserved.
    6. Attempt 2 of P3 (v6 retire): `retired_floor` heals (returns 4 < 6), `retire_head_floor`
       fails pre-replace -> rollback runs with `min_restore_version=4`:
       - On r1y: restores stale P1 (v2) below `retired_floor == 4`!
       - On r1z: drops stale P1 (v2 < 4) and clears `retired_proofs_prev` (`{}`), keeping floor=4
         and all 6 exits open.
    7. Heal `retire_head_floor` -> direct Attempt 3 succeeds with proof == P3 and floor == 6."""
    g, public, head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Step 1: retire R2 at v2 (P1) cleanly
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z1-p1")
    public.publish(p1)
    assert g.retire_route(p1).applied is True
    assert vs.retired_floor("R2") == 2
    assert fs.load_retired_proofs()["R2"] == p1

    # Step 2: reopen R2 at v3
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z1-open-v3")
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    # Step 3: retire R2 at v4 (P2), faulting clear_retired_proof_prev so stale P1 (v2) stays in backup
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z1-p2")
    public.publish(p2)
    orig_clear_prev = fs.clear_retired_proof_prev
    monkeypatch.setattr(
        fs,
        "clear_retired_proof_prev",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EIO, "Input/output error", os.fspath(fp))),
    )
    out_p2 = g.retire_route(p2)
    assert out_p2.applied is False and out_p2.persisted is False
    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs()["R2"] == p2
    assert fs.load_retired_proofs_prev()["R2"] == p1
    monkeypatch.setattr(fs, "clear_retired_proof_prev", orig_clear_prev)

    # Step 4: reconcile clears _fence_error; reopen R2 at v5 (stale backup P1 stays in retired_proofs_prev)
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z1-open-v5")
    public.publish(open_v5)
    assert g.submit(open_v5).applied is True
    head.rv["R2"] = 5
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True
    assert fs.load_retired_proofs_prev()["R2"] == p1

    # Step 5 (Attempt 1): P3 (v6 retire) with both retire_head_floor and retired_floor raising
    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z1-p3")
    public.publish(p3)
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
    out_p3_1 = g.retire_route(p3)
    assert out_p3_1.applied is False and out_p3_1.persisted is False
    assert fs.load_retired_proofs()["R2"] == p3
    # Landed prior proof P2 (v4 == floor 4) replaces stale P1 (v2 < 4) in retired_proofs_prev
    assert fs.load_retired_proofs_prev()["R2"] == p2

    # Step 6 (Attempt 2): readback heals (returns real floor 4 < 6), retire_head_floor still fails pre-replace
    fail_readback["on"] = False
    monkeypatch.setattr(fs, "save_retired_proof", orig_save_ret)
    out_p3_2 = g.retire_route(p3)
    assert out_p3_2.applied is False and out_p3_2.persisted is False

    # Behavioural check BEFORE reason-substring check: stale P1 (v2 < floor 4) is NEVER restored,
    # and the landed proof P2 (v4 == floor 4) is preserved on disk.
    proofs_after_rb = fs.load_retired_proofs()
    assert proofs_after_rb.get("R2") == p2 and proofs_after_rb.get("R2") != p1, (
        f"stale backup P1 (v2) below on-disk retired_floor (4) must never be restored; "
        f"expected landed P2 (v4), got: {proofs_after_rb}"
    )
    assert fs.load_retired_proofs_prev() == {}
    assert vs.retired_floor("R2") == 4
    assert "rolled back" in out_p3_2.reason
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Direct below-floor check: if a stale below-floor backup (P1 v2) IS on disk beneath P3
    # at floor 4 with no eligible backup, rollback_retired_proof drops the stale backup (never
    # restoring P1) and keeps the current primary P3 (v6 >= floor 4) so recovery evidence stays intact.
    raw_stale = json.loads(fp.read_text(encoding="utf-8"))
    raw_stale["retired_proofs"]["R2"] = G._record_to_dict(p3)
    raw_stale["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
    fp.write_text(json.dumps(raw_stale), encoding="utf-8")
    fs.rollback_retired_proof("R2", G.record_hash(p3), min_restore_version=4)
    assert fs.load_retired_proofs().get("R2") == p3 and fs.load_retired_proofs().get("R2") != p1
    assert fs.load_retired_proofs_prev() == {}

    # Step 7 (Heal): direct Attempt 3 succeeds cleanly without reconcile
    monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
    out_p3_3 = g.retire_route(p3)
    assert out_p3_3.applied is True and out_p3_3.persisted is True
    assert vs.retired_floor("R2") == 6
    assert fs.load_retired_proofs()["R2"] == p3
    assert fs.load_retired_proofs_prev() == {}
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. Fix Z2: no-FenceStore 'already retired' requires on-disk VersionStore + enforcer_set
# ---------------------------------------------------------------------------


def test_mustfail_r1z_2a_no_fence_memory_store_retire_refuses_already_retired():
    """Fix Z2a (MUST FAIL on r1y, PASS on r1z):
    Memory-only `VersionStore(None)` + `fence_store=None` + `enforcer_set=("e1",)`:
    Retire R2 at v2 cleanly, then construct a fresh verifier on the same memory `VersionStore`
    and resubmit the identical retire record:
    - On r1y: returns `Outcome(True, '...already retired...')` despite no on-disk store.
    - On r1z: refuses fail-closed (`applied=False`, `'strictly above'`); value acts refused,
      6 exits open, `retired_floor` unchanged."""
    vs = G.VersionStore(None)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1z2a-r1-v1")
    open_r2 = rec(1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z2a-r2-v1")
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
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

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z2a-r2-ret")
    public.publish(ret_r2)
    assert g1.retire_route(ret_r2).applied is True
    assert vs.retired_floor("R2") == 2

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        fence_store=None,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    out_retry = g2.retire_route(ret_r2)
    assert out_retry.applied is False, (
        f"memory VersionStore(None) without FenceStore must refuse idempotent convergence: {out_retry}"
    )
    assert "strictly above" in out_retry.reason
    assert vs.retired_floor("R2") == 2
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")


def test_mustfail_r1z_2b_no_fence_legacy_mode_retire_refuses_already_retired():
    """Fix Z2b (MUST FAIL on r1y, PASS on r1z):
    Legacy mode (`enforcer_set=None`, `fence_store=None`, no public-highest check; note that
    `GateVerifier.__init__` already rejects `enforcer_set=None` with a file-backed store, so
    legacy mode uses `VersionStore(None)`):
    Retire R2 at v2 cleanly on `g1`, publish a higher v3 record on `public` (which an active
    public-highest check would catch), then construct a fresh legacy verifier `g2` on the same
    store and resubmit the identical v2 retire record:
    - On r1y: returns `Outcome(True, '...already retired...')` with no public-highest check.
    - On r1z: refuses fail-closed (`applied=False`, `'strictly above'`); value acts refused,
      6 exits open, `retired_floor` unchanged."""
    vs = G.VersionStore(None)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1z2b-r1-v1")
    open_r2 = rec(1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z2b-r2-v1")
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        fence_store=None,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=None,
        known_routes=("R1", "R2"),
    )
    public.publish(open_r1)
    public.publish(open_r2)
    assert g1.submit(open_r1).applied is True
    assert g1.submit(open_r2).applied is True
    head.rv["R1"] = 1
    head.rv["R2"] = 1

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z2b-r2-ret")
    public.publish(ret_r2)
    assert g1.retire_route(ret_r2).applied is True
    assert vs.retired_floor("R2") == 2

    # Publish a later v3 record on public: legacy mode skips _public_highest_version completely
    later_v3 = rec(3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z2b-r2-v3")
    public.publish(later_v3)

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        fence_store=None,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=None,
    )
    out_retry = g2.retire_route(ret_r2)
    assert out_retry.applied is False, (
        f"legacy enforcer_set=None without FenceStore must refuse idempotent convergence: {out_retry}"
    )
    assert "strictly above" in out_retry.reason
    assert vs.retired_floor("R2") == 2
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R2")


# ---------------------------------------------------------------------------
# 3. Fix Z3: raw error text sanitization (_record_floor_write_error, observe_route)
# ---------------------------------------------------------------------------


def test_mustfail_r1z_3a_record_floor_write_error_sanitizes_sentinel_path(
    tmp_path, monkeypatch, caplog
):
    """Fix Z3a (MUST FAIL on r1y, PASS on r1z):
    When `versions.record_recovery_floor` raises an `OSError` carrying an absolute sentinel path
    during `observe_route`, `_record_floor_write_error` must sanitize the error via
    `_format_safe_io_error` so zero path leaks into `Outcome.reason`, `floor_error`, or `caplog`."""
    sentinel = "secret_floor_sentinel_r1z_5501"
    g, _public, head, vp, _fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head.rv["R3"] = 2
    head.fh["R3"] = []

    monkeypatch.setattr(
        vs,
        "record_recovery_floor",
        lambda r, v: (_ for _ in ()).throw(
            OSError(errno.EIO, "Input/output error", f"/{sentinel}/private/{vp.name}")
        ),
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out = g.observe_route("R3")

    assert out.applied is False
    assert g.floor_error is not None
    log_msgs = [r.getMessage() for r in caplog.records]
    assert sentinel not in out.reason, f"observe_route floor_error leaked sentinel path: {out.reason!r}"
    assert sentinel not in g.floor_error, f"floor_error property leaked sentinel path: {g.floor_error!r}"
    assert all(sentinel not in m for m in log_msgs), f"caplog leaked sentinel path: {log_msgs}"
    assert "errno=EIO" in g.floor_error and vp.name in g.floor_error
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R3")
    monkeypatch.undo()
    _close_if_supported(g)


def test_mustfail_r1z_3b_observe_route_sanitizes_sentinel_path(tmp_path, monkeypatch):
    """Fix Z3b (MUST FAIL on r1y, PASS on r1z):
    When `versions.highest` raises an `OSError` carrying an absolute sentinel path inside
    `observe_route`, the returned `Outcome.reason` must carry errno + store basename only
    with zero path leak."""
    sentinel = "secret_observe_sentinel_r1z_5502"
    g, _public, _head, vp, _fp, vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    monkeypatch.setattr(
        vs,
        "highest",
        lambda r: (_ for _ in ()).throw(
            OSError(errno.EIO, "Input/output error", f"/{sentinel}/private/{vp.name}")
        ),
    )

    out = g.observe_route("R3")
    assert out.applied is False
    assert sentinel not in out.reason, f"observe_route leaked sentinel path: {out.reason!r}"
    assert "errno=EIO" in out.reason and vp.name in out.reason
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R3")
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. Fix Z4: rollback_retired_proof validates previous identically to save_retired_proof
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_case", ["wrong_route", "wrong_kind"])
def test_mustfail_r1z_4_rollback_retired_proof_validates_previous_record(tmp_path, bad_case):
    """Fix Z4 (MUST FAIL on r1y, PASS on r1z):
    `FenceStore.rollback_retired_proof(route_id, expected_hash, previous=bad_rec)` MUST validate
    `previous` with the same checks as `save_retired_proof()` (kind=='retire', route_id match,
    record_problems, scope membership), raising `GateRefused` and leaving the on-disk store
    completely unchanged."""
    g, public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z4-p1")
    public.publish(p1)
    assert g.retire_route(p1).applied is True
    assert fs.load_retired_proofs()["R2"] == p1
    before_bytes = fp.read_bytes()

    if bad_case == "wrong_route":
        bad_prev = rec(
            1, "retire", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1z4-bad-route"
        )
    else:
        bad_prev = rec(
            1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z4-bad-kind"
        )

    with pytest.raises(G.GateRefused):
        fs.rollback_retired_proof("R2", G.record_hash(p1), bad_prev)

    assert fp.read_bytes() == before_bytes, "invalid previous must leave fence store unchanged on disk"
    assert fs.load_retired_proofs()["R2"] == p1
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Fix Z5: fd leak guard on os.fdopen failure & secondary cleanup isolation
# ---------------------------------------------------------------------------


def test_mustfail_r1z_5a_atomic_write_json_closes_fd_when_fdopen_fails(tmp_path, monkeypatch):
    """Fix Z5a (MUST FAIL on r1y, PASS on r1z):
    If `os.fdopen` raises after `tempfile.mkstemp` inside `_atomic_write_json()`, the raw fd must
    be closed (never leaked) and the temporary file removed."""
    target = tmp_path / "atomic_fd_test.json"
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
            raise OSError(errno.EMFILE, "simulated fdopen failure")
        return real_fdopen(fd, *a, **kw)

    monkeypatch.setattr(tempfile, "mkstemp", spy_mkstemp)
    monkeypatch.setattr(os, "fdopen", spy_fdopen)

    with pytest.raises(G.GateRefused):
        G._atomic_write_json(target, {"ok": True})

    fd = captured["fd"]
    assert isinstance(fd, int)
    leaked = False
    try:
        try:
            os.fstat(fd)
            leaked = True
        except OSError as exc:
            assert exc.errno == errno.EBADF
    finally:
        if leaked:
            try:
                os.close(fd)
            except OSError:
                pass
    assert not leaked, f"_atomic_write_json leaked mkstemp fd={fd} when os.fdopen failed"
    assert not os.path.lexists(str(captured["tmp"]))


def test_mustfail_r1z_5b_compact_stop_journal_closes_fd_when_fdopen_fails(tmp_path, monkeypatch):
    """Fix Z5b (MUST FAIL on r1y, PASS on r1z):
    If `os.fdopen` raises after `tempfile.mkstemp` inside `compact_stop_journal()`, the raw fd
    must be closed (never leaked), the temp file removed, and the original journal kept intact."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1z5b-s1")
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1z5b-s2")
    assert g.submit(stop1).persisted is True
    assert fs.append_stop_journal(stop1, base_known=True) is True
    assert fs.append_stop_journal(stop2, base_known=True) is True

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
            raise OSError(errno.EMFILE, "simulated fdopen failure")
        return real_fdopen(fd, *a, **kw)

    monkeypatch.setattr(tempfile, "mkstemp", spy_mkstemp)
    monkeypatch.setattr(os, "fdopen", spy_fdopen)

    with pytest.raises(G.GateRefused):
        fs.compact_stop_journal(verified_spent_by_route={})

    fd = captured["fd"]
    assert isinstance(fd, int)
    leaked = False
    try:
        try:
            os.fstat(fd)
            leaked = True
        except OSError as exc:
            assert exc.errno == errno.EBADF
    finally:
        if leaked:
            try:
                os.close(fd)
            except OSError:
                pass
    assert not leaked, f"compact_stop_journal leaked mkstemp fd={fd} when os.fdopen failed"
    assert not os.path.lexists(str(captured["tmp"]))
    assert jpath.is_file()
    monkeypatch.undo()
    _close_if_supported(g)


def test_mustfail_r1z_5c_compact_stop_journal_cleanup_error_preserves_sanitized_refusal(
    tmp_path, monkeypatch
):
    """Fix Z5c (MUST FAIL on r1y, PASS on r1z):
    If temp-file cleanup raises a non-OSError exception after a rewrite failure in
    `compact_stop_journal()`, the primary sanitized `GateRefused` (with `errno=EIO` and journal
    basename) must still be raised instead of being replaced by the cleanup exception."""
    sentinel_primary = "secret_primary_r1z_5503"
    sentinel_cleanup = "secret_cleanup_r1z_5504"
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1z5c-s1")
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r1z5c-s2")
    assert g.submit(stop1).persisted is True
    assert fs.append_stop_journal(stop1, base_known=True) is True
    assert fs.append_stop_journal(stop2, base_known=True) is True

    real_replace = os.replace
    real_unlink = Path.unlink
    tmp_seen: list[str] = []

    def spy_replace(src, dst, *a, **kw):
        if os.fspath(dst) == os.fspath(jpath):
            tmp_seen.append(os.fspath(src))
            raise OSError(errno.EIO, "Input/output error", f"/{sentinel_primary}/{jpath.name}")
        return real_replace(src, dst, *a, **kw)

    def spy_unlink(self_path, *a, **kw):
        if tmp_seen and os.fspath(self_path) == tmp_seen[0]:
            raise RuntimeError(f"cleanup boom /{sentinel_cleanup}/tmp")
        return real_unlink(self_path, *a, **kw)

    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(Path, "unlink", spy_unlink)

    with pytest.raises(G.GateRefused) as exc_info:
        fs.compact_stop_journal(verified_spent_by_route={})

    msg = str(exc_info.value)
    assert sentinel_primary not in msg and sentinel_cleanup not in msg
    assert "errno=EIO" in msg and jpath.name in msg
    assert "stop side journal compaction write failed" in msg
    assert jpath.is_file()
    monkeypatch.undo()
    # Clean up the leftover temp file that spy_unlink intentionally refused to unlink
    for tp in tmp_seen:
        try:
            Path(tp).unlink(missing_ok=True)
        except OSError:
            pass
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 6. Fix Z6: _append_unsaved_stop_journal drops pathless free-text adapter OSError
# ---------------------------------------------------------------------------


def test_mustfail_r1z_6_append_unsaved_stop_journal_drops_pathless_adapter_text(
    tmp_path, monkeypatch, caplog
):
    """Fix Z6 (MUST FAIL on r1y, PASS on r1z):
    When a custom FenceStore adapter's `append_stop_journal()` raises a pathless `OSError`
    (no errno, no filename, no slashes) containing arbitrary text, `_append_unsaved_stop_journal()`
    must NOT log that free text verbatim."""
    opaque_marker = "adapter_opaque_marker_r1z_9911"
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    monkeypatch.setattr(fs, "save_route", lambda *a, **kw: (_ for _ in ()).throw(G.GateRefused("store lock busy")))
    monkeypatch.setattr(
        fs,
        "append_stop_journal",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(opaque_marker)),
    )

    stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1z6-stop")
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
        out = g.submit(stop)

    assert out.applied is True and out.persisted is False
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs, "expected ERROR log when adapter append_stop_journal raises"
    assert all(opaque_marker not in m for m in msgs), f"opaque adapter text leaked into log: {msgs}"
    assert any("errno=unknown" in m and jpath.name in m for m in msgs), f"expected safe detail: {msgs}"
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 7. Fix Z7: constructor _FORK_LOCK timeout degrades to probe_error & no-fd disposal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("store_kind", ["version_store", "fence_store"])
def test_mustfail_r1z_7_ctor_fork_lock_timeout_degrades_to_probe_error_and_keeps_exits_open(
    tmp_path, monkeypatch, store_kind
):
    """Fix Z7 (MUST FAIL on r1y, PASS on r1z):
    If another thread holds `G._FORK_LOCK` past `STORE_LOCK_TIMEOUT_SECONDS` while `VersionStore(path)`
    or `FenceStore(path)` is being constructed:
    - On r1y: constructor raises plain `GateRefused('store lock busy')`, preventing handle creation.
    - On r1z: constructor records `'store lock busy'` in `probe_error` without aborting, so a
      `GateVerifier` stays up with all 6 literal exits open (value acts fail closed) and no-fd
      `close()`/`__del__` returns immediately without blocking on `_FORK_LOCK`."""
    g1, public, head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1
    gc.collect()

    # Open the healthy partner store BEFORE acquiring _FORK_LOCK so we can construct g2 while
    # _FORK_LOCK is still held and verify non-vacuous probe_error refusal on authorize().
    vs2 = None if store_kind == "version_store" else G.VersionStore(path=vp)
    fs2 = None if store_kind == "fence_store" else G.FenceStore(path=fp)

    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.08)
    held = threading.Event()
    release = threading.Event()

    def hold_fork_lock():
        with G._FORK_LOCK:
            held.set()
            release.wait(timeout=3.0)

    worker = threading.Thread(target=hold_fork_lock, daemon=True)
    worker.start()
    assert held.wait(timeout=2.0), "helper thread failed to acquire _FORK_LOCK"
    g2 = None
    try:
        if store_kind == "version_store":
            vs2 = G.VersionStore(path=vp)
            assert vs2.probe_error is not None
            assert "store lock busy" in vs2.probe_error
            # No-fd close() AND __del__() must not block on the held _FORK_LOCK
            vs_tmp = G.VersionStore(path=vp)
            t0 = time.monotonic()
            vs_tmp.close()
            assert time.monotonic() - t0 < 0.5
            vs_del = G.VersionStore(path=vp)
            t1 = time.monotonic()
            del vs_del
            gc.collect()
            assert time.monotonic() - t1 < 0.5
        else:
            fs2 = G.FenceStore(path=fp)
            assert fs2.probe_error is not None
            assert "store lock busy" in fs2.probe_error
            fs_tmp = G.FenceStore(path=fp)
            t0 = time.monotonic()
            fs_tmp.close()
            assert time.monotonic() - t0 < 0.5
            fs_del = G.FenceStore(path=fp)
            t1 = time.monotonic()
            del fs_del
            gc.collect()
            assert time.monotonic() - t1 < 0.5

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
        # Non-vacuous fail-closed check while probe_error is active: open route R1 is refused
        # citing the store error, an offline one-key stop still applies, and 6 exits stay open.
        if store_kind == "version_store":
            assert vs2.probe_error is not None and "store lock busy" in vs2.probe_error
        else:
            assert fs2.probe_error is not None and "store lock busy" in fs2.probe_error
        auth_r1 = g2.authorize("R1", "pay", amount=10)
        assert auth_r1.allow is False
        if store_kind == "version_store":
            assert "version store" in auth_r1.reason or "store lock busy" in auth_r1.reason
        else:
            assert "fence store" in auth_r1.reason or "store lock busy" in auth_r1.reason
        stop_r2 = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1z7-stop-{store_kind}"
        )
        out_stop = g2.submit(stop_r2)
        assert out_stop.applied is True
        _assert_literal_six_exits_open(g2, "R1")
        _assert_literal_six_exits_open(g2, "R2")
    finally:
        release.set()
        worker.join(timeout=3.0)
    assert not worker.is_alive()
    if g2 is not None:
        _close_if_supported(g2)
    else:
        if vs2 is not None:
            vs2.close()
        if fs2 is not None:
            fs2.close()


# ---------------------------------------------------------------------------
# 8. Controls (MUST PASS on BOTH r1y and r1z)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["post_success", "idempotent_convergence"])
def test_control_r1z_8a_clear_retired_proof_prev_failure_branches(tmp_path, monkeypatch, branch):
    """Control 8a: fault-injection control covering BOTH `clear_retired_proof_prev` failure branches
    in `retire_route()` (post-success and idempotent convergence) with a sentinel-path `OSError(EIO)`:
    - Refuses fail-closed (`applied=False, persisted=False`), latches `_fence_error`, zero path leak,
      `errno=EIO` + fence basename present, durable floor & proof retained, value acts refused,
      all 6 literal exits open.
    - Direct retry after fault clears succeeds cleanly without reconcile (#14713(b)) and removes
      `retired_proofs_prev`."""
    sentinel = f"secret_clear_prev_r1z_{branch}"
    g, public, head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Retire R2 at v2 (P1), then reopen at v3 so P2 (v4) populates retired_proofs_prev[R2] == P1
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1z8a-p1-{branch}")
    public.publish(p1)
    assert g.retire_route(p1).applied is True

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    open_v3 = rec(
        3, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid=f"r1z8a-v3-{branch}"
    )
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True

    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1z8a-p2-{branch}")
    public.publish(p2)
    orig_clear_prev = fs.clear_retired_proof_prev

    def fail_clear_prev(*a, **kw):
        raise OSError(errno.EIO, "Input/output error", f"/{sentinel}/dir/{fp.name}")

    monkeypatch.setattr(fs, "clear_retired_proof_prev", fail_clear_prev)

    if branch == "post_success":
        out_fail = g.retire_route(p2)
        assert out_fail.applied is False and out_fail.persisted is False
        assert sentinel not in out_fail.reason
        assert "errno=EIO" in out_fail.reason and fp.name in out_fail.reason
        assert g._fence_error is not None and sentinel not in g._fence_error
    else:
        # First let post-success land floor=4 & primary=P2 with backup=P1 still present
        out_first = g.retire_route(p2)
        assert out_first.applied is False and out_first.persisted is False
        assert vs.retired_floor("R2") == 4
        # Now retry while clear_retired_proof_prev STILL faults -> hits idempotent convergence branch!
        out_fail = g.retire_route(p2)
        assert out_fail.applied is False and out_fail.persisted is False
        assert sentinel not in out_fail.reason
        assert "errno=EIO" in out_fail.reason and fp.name in out_fail.reason
        assert g._fence_error is not None and sentinel not in g._fence_error
        assert "idempotent" in g._fence_error

    # Durable state intact, value acts refused, 6 exits open
    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs()["R2"] == p2
    assert fs.load_retired_proofs_prev()["R2"] == p1
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Heal fault -> direct retry succeeds without reconcile (#14713(b)) and clears backup
    monkeypatch.setattr(fs, "clear_retired_proof_prev", orig_clear_prev)
    out_heal = g.retire_route(p2)
    assert out_heal.applied is True
    assert "already retired" in out_heal.reason
    assert fs.load_retired_proofs()["R2"] == p2
    assert fs.load_retired_proofs_prev() == {}
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


def test_control_r1z_8b_no_fence_published_alternate_retire_keeps_value_refused_and_floor_unchanged(tmp_path):
    """Control 8b: in file-backed `VersionStore` + `enforcer_set` + `fence_store=None` mode,
    even if a separately valid same-version two-key retire record is published with positive
    own-node readback (#15385(a) disk-only mode), convergence sets `two_key=None`, keeps all
    value acts refused, leaves `retired_floor` unchanged, and keeps all 6 literal exits open."""
    vp = tmp_path / "vs_nofs_alt.json"
    vs1 = G.VersionStore.init(vp)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)

    open_r1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1z8b-r1-v1")
    open_r2 = rec(1, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1z8b-r2-v1")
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

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z8b-ret1")
    public.publish(ret_r2)
    assert g1.retire_route(ret_r2).applied is True
    assert vs1.retired_floor("R2") == 2
    g1.close()

    # Publish a different valid same-version two-key retire record so own-node readback succeeds
    ret_r2_alt = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z8b-ret2")
    public.publish(ret_r2_alt)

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
    assert g2._readback_ok(ret_r2_alt) is True
    out_alt = g2.retire_route(ret_r2_alt)
    assert out_alt.applied is True
    assert vs2.retired_floor("R2") == 2
    assert vs2.highest("R2") == 2
    assert g2._routes["R2"].top == ret_r2_alt
    assert g2._routes["R2"].two_key is None
    assert g2.effective_scope("R2") is None
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert "already retired" in out_alt.reason
    _assert_literal_six_exits_open(g2, "R2")
    g2.close()


def test_control_r1z_8c_backup_ge_floor_old_format_and_backup_never_evidence(tmp_path):
    """Control 8c:
    1. Positive `backup.version >= retired_floor` restore control (equality `2 >= 2` restores P1
       and clears `retired_proofs_prev`; threshold `2 < 3` drops stale backup and keeps above-floor
       primary P2).
    2. Old-format `FenceStore` JSON lacking the `retired_proofs_prev` key loads cleanly as `{}`.
    3. A `retired_proofs_prev` entry with NO primary `retired_proofs` entry is NEVER used as
       admission or recovery evidence (recovery refuses omitted route R2 citing `missing intact
       route R2`), contrasted with the positive twin where P1 in primary `retired_proofs` recovers."""
    g1, public, head, vp, fp, _vs1, fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z8c-p1")
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1z8c-p2")
    public.publish(p1)
    assert g1.retire_route(p1).applied is True
    _close_if_supported(g1)
    del g1

    # 1. Positive backup >= floor restore control (equality 2 >= 2 restores P1; 2 < 3 drops stale backup, keeps primary P2)
    raw_rb = json.loads(fp.read_text(encoding="utf-8"))
    raw_rb["retired_proofs"] = {"R2": G._record_to_dict(p2)}
    raw_rb["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
    fp.write_text(json.dumps(raw_rb), encoding="utf-8")
    fs_rb = G.FenceStore(path=fp)
    try:
        fs_rb.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=2)
        assert fs_rb.load_retired_proofs()["R2"] == p1
        assert fs_rb.load_retired_proofs_prev() == {}
        # Threshold check: 2 < 3 drops stale backup (never restoring P1) and keeps primary P2 (v4 >= 3)
        raw_drop = json.loads(fp.read_text(encoding="utf-8"))
        raw_drop["retired_proofs"] = {"R2": G._record_to_dict(p2)}
        raw_drop["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
        fp.write_text(json.dumps(raw_drop), encoding="utf-8")
        fs_rb.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=3)
        assert fs_rb.load_retired_proofs().get("R2") == p2 and fs_rb.load_retired_proofs().get("R2") != p1
        assert fs_rb.load_retired_proofs_prev() == {}
    finally:
        fs_rb.close()

    # Restore P1 as primary for step 2
    raw_base = json.loads(fp.read_text(encoding="utf-8"))
    raw_base["retired_proofs"] = {"R2": G._record_to_dict(p1)}
    raw_base.pop("retired_proofs_prev", None)
    fp.write_text(json.dumps(raw_base), encoding="utf-8")

    # 2. Old-format JSON lacking retired_proofs_prev -> loads cleanly as {}
    fs_old = G.FenceStore(path=fp)
    try:
        assert fs_old.load_retired_proofs()["R2"] == p1
        assert fs_old.load_retired_proofs_prev() == {}
    finally:
        fs_old.close()

    # 3. Move P1 into ONLY retired_proofs_prev (primary retired_proofs empty) -> recovery refuses omission
    raw2 = json.loads(fp.read_text(encoding="utf-8"))
    raw2["retired_proofs"] = {}
    raw2["retired_proofs_prev"] = {"R2": G._record_to_dict(p1)}
    fp.write_text(json.dumps(raw2), encoding="utf-8")

    # Simulate VersionStore loss + fresh VersionStore init; head omits R2
    vp_new = tmp_path / "vs_recovered_8c.json"
    vs_new = G.VersionStore.init(vp_new)
    fs2 = G.FenceStore(path=fp)
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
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
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1z8c-r1-v2")
    public.publish(r1_v2)
    out_recov = g2.recover_version_store(r1_v2)
    assert out_recov.applied is False, (
        f"retired_proofs_prev alone must NEVER serve as recovery evidence for omitted R2: {out_recov}"
    )
    assert "missing intact route R2" in out_recov.reason
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    # Reconcile and value admission with backup-only state stay refused
    assert g2.reconcile(None).applied is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g2, "R1")
    _assert_literal_six_exits_open(g2, "R2")
    _close_if_supported(g2)

    # Positive twin: identical fixture with P1 in primary retired_proofs["R2"] recovers cleanly
    raw_pos = json.loads(fp.read_text(encoding="utf-8"))
    raw_pos["retired_proofs"] = {"R2": G._record_to_dict(p1)}
    raw_pos["retired_proofs_prev"] = {}
    fp.write_text(json.dumps(raw_pos), encoding="utf-8")
    vp_pos = tmp_path / "vs_recovered_8c_pos.json"
    vs_pos = G.VersionStore.init(vp_pos)
    fs_pos = G.FenceStore(path=fp)
    g_pos = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs_pos,
        fence_store=fs_pos,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    r1_v3 = rec(3, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="r1z8c-r1-v3")
    public.publish(r1_v3)
    out_pos = g_pos.recover_version_store(r1_v3)
    assert out_pos.applied is True, f"positive twin with primary retired_proofs['R2'] must recover: {out_pos}"
    assert vs_pos.retired_floor("R2") == 2
    _assert_literal_six_exits_open(g_pos, "R1")
    _assert_literal_six_exits_open(g_pos, "R2")
    _close_if_supported(g_pos)
