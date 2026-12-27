"""Regression and must-fail tests for core fix round r1ad (HIGH).

Covers landed-proof preservation across `FenceStore.save_retired_proof()` and
`FenceStore.rollback_retired_proof()` plus multi-step fault-sequence sweeps:
 1. AD1 (live `retire_route` two-record fault sequence — MUST FAIL on r1ac, PASS on r1ad):
    - Landed P2 v4 at floor 4;
    - A1: `retire_route(P3 v6)` floor write fails + readback fault -> `primary=v6`, `backup=v4`;
    - A2: `publish(P4 v8)`, `retire_route(P4 v8)` floor write fails + healthy readback (floor 4)
      -> rollback restores `P3 v6` to primary AND preserves landed `P2 v4` in `retired_proofs_prev`
      (instead of popping it), so a subsequent retry/failure never loses the landed v4 proof.
 2. AD2 (landed primary `cur == floor` with strictly above-floor candidate — MUST FAIL on r1ac):
    - Restoring an eligible above-floor `previous` or `backup` over a landed primary `cur`
      preserves `cur` in `retired_proofs_prev` in the same atomic write rather than deleting it.
 3. AD3 (`save_retired_proof` landed primary with unlanded above-floor backup + below-floor
    current with above-floor `previous` and landed backup — MUST FAIL on r1ac):
    - `save_retired_proof` replaces an unlanded above-floor backup (`> floor`) with a landed
      primary (`== floor > 0`) rather than deleting the landed proof.
    - `rollback_retired_proof` with `cur < floor`, `previous > floor`, `backup == floor`
      restores `previous` AND retains the landed backup.
 4. AD4 (direct `cur > floor` with candidate `> floor` matrix):
    - Covers `cur=v8, floor=4` with `backup=v6` (no landed proof), `previous=v6` + `backup=None`,
      `previous=v6` + stale `backup=v2` (stale popped), and `previous=v6` + landed `backup=v4`
      (landed preserved — MUST FAIL on r1ac).
 5. AD5 (144 selected 2-step and 3-step live fault-sequence sweep — MUST FAIL on r1ac):
    - Sweeps 144 selected live sequences (48 2-step + 96 3-step) of save fail, write fail + healthy
      readback, write fail + readback fault, write fail + rollback fail, same-record retry,
      higher-record retire, and healthy landing starting from landed v4 at floor 4, asserting at
      EVERY step that a proof whose version equals the on-disk floor survives in `{primary, backup}`,
      the floor never decreases, and all six literal exit acts stay open.
 6. Control (`test_control_r1ad_6`, passes on both r1ac and r1ad):
    - Pins retained r1ac/r1ab2 guarantees: exact `landed == floor` rule, eligible `>= floor`
      restore, stale-previous fallback to eligible backup, below-floor no-candidate fail-closed
      retention + honest warning, landed equal-floor backup cleanup, `floor == 0` unlanded
      removal, and `min_restore_version=None` legacy behaviour.
"""
from __future__ import annotations

import errno
import itertools
import json
import logging
import os
import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, rec, scope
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


def _write_retired_slots(fp, primary: G.Record, backup: G.Record | None) -> None:
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw.setdefault("retired_proofs", {})["R2"] = G._record_to_dict(primary)
    prev_map = dict(raw.get("retired_proofs_prev", {}))
    if backup is None:
        prev_map.pop("R2", None)
    else:
        prev_map["R2"] = G._record_to_dict(backup)
    raw["retired_proofs_prev"] = prev_map
    fp.write_text(json.dumps(raw), encoding="utf-8")


def _make_retire_records():
    p0 = rec(1, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p0-v1")
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p1-v2")
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p2-v4")
    p2_alt = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p2-alt-v4")
    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p3-v6")
    p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p4-v8")
    p5 = rec(10, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-p5-v10")
    return p0, p1, p2, p2_alt, p3, p4, p5


def _setup_landed_v4_reopened_v5(tmp_path):
    """Set up a clean file-backed verifier with landed P2 (v4) at floor 4, no backup,
    and R2 reopened at v5 (ready to retire at v6, v8, v10, ...)."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-landed-v4")
    public.publish(p2)
    out = g.retire_route(p2)
    assert out.applied is True, f"initial P2 v4 retire failed: {out}"
    assert vs.retired_floor("R2") == 4
    assert fs.load_retired_proofs().get("R2") == p2
    assert fs.load_retired_proofs_prev().get("R2") is None

    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True
    op5 = rec(5, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-open-v5")
    public.publish(op5)
    assert g.submit(op5).applied is True
    head.rv["R2"] = 5
    head.fh["R2"] = []
    assert g.reconcile(None).applied is True
    return g, public, head, vp, fp, vs, fs, p2


def _slots_for(fs: G.FenceStore, route_id: str) -> tuple[G.Record | None, G.Record | None]:
    return fs.load_retired_proofs().get(route_id), fs.load_retired_proofs_prev().get(route_id)


# ---------------------------------------------------------------------------
# 1. AD1: Live two-record fault sequence — landed v4 must survive A1 + A2
# ---------------------------------------------------------------------------


def test_mustfail_r1ad_1_live_two_record_fault_sequence_preserves_landed_proof(
    tmp_path, monkeypatch, caplog
):
    """AD1 (MUST FAIL on r1ac, PASS on r1ad):
    Landed P2 v4 at floor 4 ->
      A1: retire_route(P3 v6) floor write fails + readback fault -> primary=P3 v6, backup=P2 v4
      A2: publish(P4 v8), retire_route(P4 v8) floor write fails + healthy readback (floor 4)
    On r1ac: rollback restores unlanded P3 v6 and pops landed P2 v4 -> primary=P3 v6, backup=None
    (landed proof v4 LOST from both slots).
    On r1ad: rollback restores P3 v6 AND keeps landed P2 v4 in `retired_proofs_prev`, so A3 direct
    rollback of P3 v6 restores landed P2 v4 back to primary, and a later healthy retire of P4 v8
    lands cleanly at floor 8."""
    g, public, _head, vp, fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(tmp_path)
    try:
        p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-live-p3-v6")
        p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ad-live-p4-v8")
        public.publish(p3)

        orig_retire_floor = vs.retire_head_floor
        orig_retired_floor = vs.retired_floor

        # --- Attempt 1: retire_route(P3 v6) fails at retire_head_floor AND readback faults ---
        retire_write_failed = {"done": False}

        def _a1_retire_fail(route_id, version):
            retire_write_failed["done"] = True
            raise OSError(errno.EIO, "simulated a1 floor write fault", os.fspath(vp))

        def _a1_readback_fail_after_write(route_id):
            if retire_write_failed["done"]:
                raise OSError(errno.EIO, "simulated a1 readback fault", os.fspath(vp))
            return orig_retired_floor(route_id)

        monkeypatch.setattr(vs, "retire_head_floor", _a1_retire_fail)
        monkeypatch.setattr(vs, "retired_floor", _a1_readback_fail_after_write)

        out1 = g.retire_route(p3)
        assert out1.applied is False and out1.persisted is False
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)
        monkeypatch.setattr(vs, "retired_floor", orig_retired_floor)

        prim1, bak1 = _slots_for(fs, "R2")
        assert prim1 == p3
        assert bak1 == p2
        assert vs.retired_floor("R2") == 4
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # --- Attempt 2: publish P4 v8, retire_route(P4 v8) fails floor write + healthy readback ---
        public.publish(p4)
        monkeypatch.setattr(
            vs,
            "retire_head_floor",
            lambda route_id, version: (_ for _ in ()).throw(
                OSError(errno.EIO, "simulated a2 floor write fault", os.fspath(vp))
            ),
        )
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            out2 = g.retire_route(p4)
        assert out2.applied is False and out2.persisted is False
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire_floor)

        prim2, bak2 = _slots_for(fs, "R2")
        assert vs.retired_floor("R2") == 4
        assert p2 in (prim2, bak2), (
            f"LANDED PROOF LOST after A2 rollback! primary={prim2}, backup={bak2}, floor=4"
        )
        assert prim2 == p3
        assert bak2 == p2
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "kept landed retired_proofs_prev backup" in m and "route=R2" in m and "backup_version=4" in m
            for m in msgs
        ), f"expected landed-backup preservation warning; got {msgs}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

        # --- Attempt 3: direct rollback of P3 (failing write, healthy readback) recovers landed P2 ---
        fs.rollback_retired_proof("R2", G.record_hash(p3), previous=None, min_restore_version=4)
        prim3, bak3 = _slots_for(fs, "R2")
        assert prim3 == p2
        assert bak3 is None
        assert vs.retired_floor("R2") == 4

        # --- Attempt 4: healthy retire_route(P4 v8) lands at floor 8 and clears old backup ---
        out4 = g.retire_route(p4)
        assert out4.applied is True, f"healthy P4 v8 retire failed: {out4}"
        prim4, bak4 = _slots_for(fs, "R2")
        assert prim4 == p4
        assert bak4 is None
        assert vs.retired_floor("R2") == 8
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. AD2: Landed primary replaced by above-floor candidate preserves landed primary in backup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["backup", "previous", "stale_previous_with_above_floor_backup"])
def test_mustfail_r1ad_2_landed_primary_above_floor_candidate_preserves_landed_in_backup(
    tmp_path, caplog, source
):
    """AD2 (MUST FAIL on r1ac, PASS on r1ad):
    When `cur=p2 (v4 == floor 4)` is landed and rollback restores a strictly above-floor
    candidate `p3 (v6 > floor 4)`:
    - On r1ac: `p3` overwrites `p2` and `prev_backup` is popped -> landed `p2` is LOST from both slots.
    - On r1ad: `p3` becomes primary AND displaced landed `p2` is atomically preserved in
      `retired_proofs_prev["R2"]` so no subsequent failure can lose `p2`."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3, _p4, _p5 = _make_retire_records()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            if source == "backup":
                _write_retired_slots(fp, primary=p2, backup=p3)
                fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
            elif source == "previous":
                _write_retired_slots(fp, primary=p2, backup=None)
                fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p3, min_restore_version=4)
            else:
                _write_retired_slots(fp, primary=p2, backup=p3)
                fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p1, min_restore_version=4)

        prim, bak = _slots_for(fs, "R2")
        assert prim == p3
        assert bak == p2, f"landed primary p2 (v4) must be preserved in backup; got {bak}"
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "preserved landed retired proof in backup" in m and "route=R2" in m and "backup_version=4" in m
            for m in msgs
        ), f"expected landed-primary preservation warning; got {msgs}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. AD3: save_retired_proof landed primary vs unlanded above-floor backup,
#         and rollback cur < floor with previous > floor and landed backup
# ---------------------------------------------------------------------------


def test_mustfail_r1ad_3a_save_replaces_unlanded_above_floor_backup_with_landed_primary(
    tmp_path, caplog
):
    """AD3a (MUST FAIL on r1ac, PASS on r1ad):
    If `primary=p2 (v4 == floor 4, landed)` and `existing_backup=p3 (v6 > floor 4, unlanded)`,
    calling `save_retired_proof(p4 v8, min_backup_version=4)` must NOT keep unlanded `p3` and
    discard landed `p2`; it must replace the unlanded backup with landed `p2` in the same
    atomic write (with a WARNING)."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, _p1, p2, _p2_alt, p3, p4, _p5 = _make_retire_records()
        _write_retired_slots(fp, primary=p2, backup=p3)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.save_retired_proof(p4, verified_spent=(), min_backup_version=4)

        prim, bak = _slots_for(fs, "R2")
        assert prim == p4
        assert bak == p2, f"save_retired_proof must preserve landed p2 (v4) in backup; got {bak}"
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "replaced unlanded retired_proofs_prev backup with landed primary" in m
            and "route=R2" in m
            and "landed_version=4" in m
            for m in msgs
        ), f"expected unlanded-backup replacement warning; got {msgs}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


def test_mustfail_r1ad_3b_below_floor_primary_above_floor_previous_keeps_landed_backup(
    tmp_path, caplog
):
    """AD3b (MUST FAIL on r1ac, PASS on r1ad):
    With `cur=p1 (v2 < floor 4)`, `previous=p3 (v6 > floor 4)`, and `backup=p2 (v4 == floor 4)`:
    rollback restores `p3` to primary AND keeps landed `p2` in `retired_proofs_prev`."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3, _p4, _p5 = _make_retire_records()
        _write_retired_slots(fp, primary=p1, backup=p2)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(p1), previous=p3, min_restore_version=4)

        prim, bak = _slots_for(fs, "R2")
        assert prim == p3
        assert bak == p2, f"landed backup p2 (v4) must survive rollback to unlanded p3 (v6); got {bak}"
        msgs = [r.getMessage() for r in caplog.records]
        assert any(
            "kept landed retired_proofs_prev backup" in m and "route=R2" in m and "backup_version=4" in m
            for m in msgs
        ), f"expected landed-backup preservation warning; got {msgs}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. AD4: Direct cur > floor with candidate > floor coverage (missing row)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "backup_above_floor_no_prev",
        "prev_above_floor_no_backup",
        "prev_above_floor_stale_backup_popped",
        "prev_above_floor_landed_backup_kept",
    ],
)
def test_r1ad_4_above_floor_primary_with_above_floor_candidate_matrix(tmp_path, case):
    """AD4 (direct cur > floor, candidate > floor coverage; last param MUST FAIL on r1ac):
    Exercises `cur=v8 > floor=4` with candidate `v6 > floor=4`:
    - `backup=v6`, `previous=None` -> restores `v6`, clears backup;
    - `previous=v6`, `backup=None` -> restores `v6`, backup stays `None`;
    - `previous=v6`, stale `backup=v2 (< 4)` -> restores `v6`, pops stale `v2`;
    - `previous=v6`, landed `backup=v4 (== 4)` -> restores `v6`, KEEPS landed `v4`."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3, p4, _p5 = _make_retire_records()
        if case == "backup_above_floor_no_prev":
            _write_retired_slots(fp, primary=p4, backup=p3)
            fs.rollback_retired_proof("R2", G.record_hash(p4), min_restore_version=4)
            expected_backup = None
        elif case == "prev_above_floor_no_backup":
            _write_retired_slots(fp, primary=p4, backup=None)
            fs.rollback_retired_proof("R2", G.record_hash(p4), previous=p3, min_restore_version=4)
            expected_backup = None
        elif case == "prev_above_floor_stale_backup_popped":
            _write_retired_slots(fp, primary=p4, backup=p1)
            fs.rollback_retired_proof("R2", G.record_hash(p4), previous=p3, min_restore_version=4)
            expected_backup = None
        else:
            _write_retired_slots(fp, primary=p4, backup=p2)
            fs.rollback_retired_proof("R2", G.record_hash(p4), previous=p3, min_restore_version=4)
            expected_backup = p2

        prim, bak = _slots_for(fs, "R2")
        assert prim == p3
        assert bak == expected_backup, f"case={case}: expected backup={expected_backup}, got {bak}"
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. AD5: 144 selected 2-step & 3-step live fault-sequence sweep
# ---------------------------------------------------------------------------


_FAULT_MODES_STEP = (
    "save_fail",
    "write_fail_rb_ok",
    "write_fail_rb_fail",
    "write_fail_rb_ok_rbk_fail",
)


def _run_fault_step(
    g: G.GateVerifier,
    public,
    vp,
    fp,
    vs: G.VersionStore,
    fs: G.FenceStore,
    monkeypatch,
    record: G.Record,
    mode: str,
) -> G.Outcome:
    """Execute one live `retire_route(record)` attempt under the requested fault mode,
    always restoring monkeypatches before returning."""
    public.publish(record)

    orig_save = fs.save_retired_proof
    orig_retire = vs.retire_head_floor
    orig_rf = vs.retired_floor
    orig_rbk = fs.rollback_retired_proof
    orig_clear = fs.clear_retired_proof_prev

    try:
        if mode == "save_fail":
            monkeypatch.setattr(
                fs,
                "save_retired_proof",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError(errno.EIO, "sweep save_fail", os.fspath(fp))
                ),
            )
        elif mode == "write_fail_rb_ok":
            monkeypatch.setattr(
                vs,
                "retire_head_floor",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError(errno.EIO, "sweep write_fail_rb_ok", os.fspath(vp))
                ),
            )
        elif mode == "write_fail_rb_fail":
            write_hit = {"hit": False}

            def _w_fail(*a, **kw):
                write_hit["hit"] = True
                raise OSError(errno.EIO, "sweep write_fail_rb_fail", os.fspath(vp))

            def _rf_after(*a, **kw):
                if write_hit["hit"]:
                    raise OSError(errno.EIO, "sweep readback_fail", os.fspath(vp))
                return orig_rf(*a, **kw)

            monkeypatch.setattr(vs, "retire_head_floor", _w_fail)
            monkeypatch.setattr(vs, "retired_floor", _rf_after)
        elif mode == "write_fail_rb_ok_rbk_fail":
            monkeypatch.setattr(
                vs,
                "retire_head_floor",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError(errno.EIO, "sweep write_fail", os.fspath(vp))
                ),
            )
            monkeypatch.setattr(
                fs,
                "rollback_retired_proof",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError(errno.EIO, "sweep rollback_fail", os.fspath(fp))
                ),
            )
        elif mode == "succeed_clear_fail":
            monkeypatch.setattr(
                fs,
                "clear_retired_proof_prev",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError(errno.EIO, "sweep clear_fail", os.fspath(fp))
                ),
            )
        elif mode == "succeed":
            pass
        else:
            raise AssertionError(f"unknown sweep mode: {mode!r}")

        return g.retire_route(record)
    finally:
        monkeypatch.setattr(fs, "save_retired_proof", orig_save)
        monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
        monkeypatch.setattr(vs, "retired_floor", orig_rf)
        monkeypatch.setattr(fs, "rollback_retired_proof", orig_rbk)
        monkeypatch.setattr(fs, "clear_retired_proof_prev", orig_clear)


def _assert_landed_invariant(
    g: G.GateVerifier,
    vs: G.VersionStore,
    fs: G.FenceStore,
    min_floor: int,
    expected_by_version: dict[int, G.Record],
    seq_label: str,
) -> int:
    floor = vs.retired_floor("R2")
    assert floor >= min_floor, f"{seq_label}: floor decreased from {min_floor} to {floor}"
    prim, bak = _slots_for(fs, "R2")
    slots = [r for r in (prim, bak) if r is not None]
    assert any(r.version == floor for r in slots), (
        f"{seq_label}: LANDED PROOF LOST for floor={floor}! primary={prim}, backup={bak}"
    )
    if floor in expected_by_version:
        assert expected_by_version[floor] in slots, (
            f"{seq_label}: exact landed record for floor={floor} missing! primary={prim}, backup={bak}"
        )
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")
    return floor


def test_mustfail_r1ad_5a_exhaustive_2step_fault_sequences_never_lose_landed_proof(
    tmp_path, monkeypatch
):
    """AD5a (MUST FAIL on r1ac, PASS on r1ad):
    Sweeps 48 selected 2-step live sequences across `(mode1, target2, mode2)` from landed P2
    (v4, floor 4), where `mode1` ranges over the 4 chosen fault modes (`save_fail`,
    `write_fail_rb_ok`, `write_fail_rb_fail`, `write_fail_rb_ok_rbk_fail`), `target2` is either
    `"same"` (retry P3 v6) or `"higher"` (publish & retire P4 v8), and `mode2` ranges over those
    4 fault modes + `"succeed"` + `"succeed_clear_fail"` (4 * 2 * 6 = 48 selected live sequences).
    At every step, asserts the expected landed proof (matching on-disk floor) survives in
    `{primary, backup}`, floor never decreases, and all 6 exits stay open."""
    mode2_choices = _FAULT_MODES_STEP + ("succeed", "succeed_clear_fail")
    idx = 0
    for m1, target2, m2 in itertools.product(_FAULT_MODES_STEP, ("same", "higher"), mode2_choices):
        idx += 1
        case_dir = tmp_path / f"seq2_{idx:02d}"
        case_dir.mkdir()
        g, public, _head, vp, fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(case_dir)
        try:
            p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"sw2-p3-{idx}")
            p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"sw2-p4-{idx}")
            expected = {4: p2, 6: p3, 8: p4}
            seq_label = f"2step[{idx}]({m1} -> {target2}:{m2})"

            out1 = _run_fault_step(g, public, vp, fp, vs, fs, monkeypatch, p3, m1)
            assert out1.applied is False
            if m1 != "save_fail":
                assert out1.persisted is False
            floor = _assert_landed_invariant(g, vs, fs, 4, expected, f"{seq_label}/step1")

            rec2 = p3 if target2 == "same" else p4
            out2 = _run_fault_step(g, public, vp, fp, vs, fs, monkeypatch, rec2, m2)
            if m2 == "succeed":
                assert out2.applied is True, f"{seq_label}: healthy step2 failed: {out2}"
                assert vs.retired_floor("R2") == rec2.version
                prim, bak = _slots_for(fs, "R2")
                assert prim == rec2 and bak is None
            else:
                assert out2.applied is False
                if m2 != "save_fail":
                    assert out2.persisted is False
            _assert_landed_invariant(g, vs, fs, floor, expected, f"{seq_label}/step2")
        finally:
            monkeypatch.undo()
            _close_if_supported(g)


def test_mustfail_r1ad_5b_exhaustive_3step_fault_sequences_never_lose_landed_proof(
    tmp_path, monkeypatch
):
    """AD5b (MUST FAIL on r1ac, PASS on r1ad):
    Sweeps 96 selected 3-step live fault sequences across `(mode1, mode2, step3_plan)` starting
    from landed P2 (v4, floor 4), where step 1 attempts P3 v6 (`4` modes), step 2 attempts higher
    P4 v8 (`4` modes), and step 3 attempts either higher P5 v10 with `write_fail_rb_ok` /
    `write_fail_rb_fail` / `save_fail` / `succeed`, OR retries P4 v8 with `write_fail_rb_ok` /
    `succeed` (4 * 4 * 6 = 96 selected 3-step live sequences; 48 + 96 = 144 selected live
    sequences total).
    Asserts at every single step that the expected landed proof (matching on-disk floor) is NEVER
    lost from `{primary, backup}`, floor never decreases, and all 6 exits stay open."""
    step3_plans = (
        ("same_p4", "write_fail_rb_ok"),
        ("same_p4", "succeed"),
        ("higher_p5", "save_fail"),
        ("higher_p5", "write_fail_rb_ok"),
        ("higher_p5", "write_fail_rb_fail"),
        ("higher_p5", "succeed"),
    )
    idx = 0
    for m1, m2, (t3, m3) in itertools.product(_FAULT_MODES_STEP, _FAULT_MODES_STEP, step3_plans):
        idx += 1
        case_dir = tmp_path / f"seq3_{idx:03d}"
        case_dir.mkdir()
        g, public, _head, vp, fp, vs, fs, p2 = _setup_landed_v4_reopened_v5(case_dir)
        try:
            p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"sw3-p3-{idx}")
            p4 = rec(8, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"sw3-p4-{idx}")
            p5 = rec(10, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"sw3-p5-{idx}")
            expected = {4: p2, 6: p3, 8: p4, 10: p5}
            seq_label = f"3step[{idx}]({m1} -> p4:{m2} -> {t3}:{m3})"

            out1 = _run_fault_step(g, public, vp, fp, vs, fs, monkeypatch, p3, m1)
            assert out1.applied is False
            if m1 != "save_fail":
                assert out1.persisted is False
            floor = _assert_landed_invariant(g, vs, fs, 4, expected, f"{seq_label}/step1")

            out2 = _run_fault_step(g, public, vp, fp, vs, fs, monkeypatch, p4, m2)
            assert out2.applied is False
            if m2 != "save_fail":
                assert out2.persisted is False
            floor = _assert_landed_invariant(g, vs, fs, floor, expected, f"{seq_label}/step2")

            rec3 = p4 if t3 == "same_p4" else p5
            out3 = _run_fault_step(g, public, vp, fp, vs, fs, monkeypatch, rec3, m3)
            if m3 == "succeed":
                assert out3.applied is True, f"{seq_label}: healthy step3 failed: {out3}"
                assert vs.retired_floor("R2") == rec3.version
                prim, bak = _slots_for(fs, "R2")
                assert prim == rec3 and bak is None
            else:
                assert out3.applied is False
                if m3 != "save_fail":
                    assert out3.persisted is False
            _assert_landed_invariant(g, vs, fs, floor, expected, f"{seq_label}/step3")
        finally:
            monkeypatch.undo()
            _close_if_supported(g)


# ---------------------------------------------------------------------------
# 6. Control: retained r1ac / r1ab2 rollback guarantees (passes on r1ac & r1ad)
# ---------------------------------------------------------------------------


def test_control_r1ad_6_retained_r1ac_and_r1ab2_guarantees(tmp_path, caplog):
    """Control (PASSES on both r1ac and r1ad):
    Verifies every prior rollback guarantee stays intact:
    - Exact `landed == floor` rule (`cur=v2 < floor=4` restores eligible `v4` backup);
    - Stale `previous` (< floor) falls back to eligible durable backup (`>= floor`);
    - Below-floor primary with no eligible backup stays fail-closed with honest WARNING
      (never mislabeled as landed);
    - Landed primary with stale/redundant backup clears backup and keeps landed primary;
    - `floor == 0` with no backup pops unlanded primary;
    - `min_restore_version=None` legacy mode restores `previous`/`backup` or pops primary."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p0, p1, p2, p2_alt, p3, _p4, _p5 = _make_retire_records()

        # 1. Exact landed == floor: cur=v2 < floor=4 restores v4 backup
        _write_retired_slots(fp, primary=p1, backup=p2)
        fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=4)
        assert _slots_for(fs, "R2") == (p2, None)

        # 2. Stale previous (< 4) falls back to eligible backup (v4)
        _write_retired_slots(fp, primary=p3, backup=p2)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(p3), previous=p0, min_restore_version=4)
        assert _slots_for(fs, "R2") == (p2, None)
        assert any("dropped stale previous" in r.getMessage() and "route=R2" in r.getMessage() for r in caplog.records)

        # 3. cur < floor with no eligible candidate keeps cur fail-closed + honest warning
        _write_retired_slots(fp, primary=p1, backup=p0)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=4)
        assert _slots_for(fs, "R2") == (p1, None)
        msgs = [r.getMessage() for r in caplog.records]
        assert any("dropped stale retired_proofs_prev backup" in m and "route=R2" in m for m in msgs)
        assert not any("kept landed" in m.lower() for m in msgs)

        # 4. Landed primary with redundant equal-floor backup clears backup and keeps primary
        _write_retired_slots(fp, primary=p2, backup=p2_alt)
        fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert _slots_for(fs, "R2") == (p2, None)

        # 5. floor == 0 unlanded removal
        _write_retired_slots(fp, primary=p1, backup=None)
        fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=0)
        assert _slots_for(fs, "R2") == (None, None)

        # 6. min_restore_version=None legacy restore and pop
        _write_retired_slots(fp, primary=p3, backup=p1)
        fs.rollback_retired_proof("R2", G.record_hash(p3), min_restore_version=None)
        assert _slots_for(fs, "R2") == (p1, None)
        fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=None)
        assert _slots_for(fs, "R2") == (None, None)

        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)
