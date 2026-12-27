"""Regression tests for core fix round r1ac (HIGH).

Covers rollback boundary fixes in `FenceStore.rollback_retired_proof()`:
 1. AC1 (below-floor primary with eligible backup):
    - When `cur.version < min_restore_version` (e.g. `cur=v2`, `floor=4`), `cur` is NOT a
      landed primary. Any eligible durable backup (`backup.version >= min_restore_version`,
      e.g. `v4` or `v6`) MUST be restored instead of cleared.
 2. AC2 (below-floor primary with eligible explicit `previous`, plus stale `previous` fallback):
    - When `cur.version < min_restore_version`, an eligible explicit `previous` (`>= floor`)
      MUST be restored.
    - When an explicit `previous` is stale (`< floor`) while an eligible durable backup
      (`>= floor`) sits in `retired_proofs_prev`, rollback logs a WARNING for the stale
      `previous` and STILL restores the eligible backup instead of discarding it.
 3. AC3 (landed primary `cur.version == floor` with eligible above-floor backup or `previous`):
    - An eligible strictly above-floor (`> min_restore_version`) durable backup or explicit
      `previous` (e.g. `cur=v4`, `backup/previous=v6`, `floor=4`) MUST still be restored
      rather than skipped and cleared by the landed-primary guard.
 4. AC4 (below-floor primary with NO eligible backup — fail-closed retention & honest logging):
    - When `cur.version < min_restore_version` and no eligible backup/previous exists
      (`backup=None` or stale `backup=v1` at `floor=4`), rollback retains the authenticated
      primary `cur` (fail-closed: keeps the route in `retired_proofs` / `intact_routes`
      without lowering `VersionStore.retired_floor`, all six exits open), drops any stale
      backup, and emits a WARNING that does NOT mislabel the below-floor primary as landed.
 5. Control (`test_control_r1ac_5`, passes on both `r1ab2` and `r1ac`):
    - Preserves landed-primary protection (`cur.version == floor` kept when backup is absent,
      stale `< floor`, or redundant `== floor`, and when `previous` is stale or `== floor`),
      normal above-floor rollback to landed backup/previous (`cur=v6`, `backup/previous=v4`,
      `floor=4` -> `v4` restored), and `floor == 0` unlanded removal negative control.
"""
from __future__ import annotations

import json
import logging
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
    p0 = rec(1, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ac-p0-v1")
    p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ac-p1-v2")
    p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ac-p2-v4")
    p2_alt = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ac-p2-alt-v4")
    p3 = rec(6, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1ac-p3-v6")
    return p0, p1, p2, p2_alt, p3


# ---------------------------------------------------------------------------
# 1. AC1: cur < floor with eligible durable backup (>= floor) MUST restore backup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backup_kind", ["at_floor_v4", "above_floor_v6"])
def test_mustfail_r1ac_1_below_floor_primary_restores_eligible_backup(tmp_path, backup_kind):
    """AC1 (MUST FAIL on r1ab2, PASS on r1ac):
    With primary=v2 (below floor=4) and durable backup=v4 (at floor) or v6 (above floor):
    - On r1ab2: `cur.version <= min_restore_version` misclassifies v2 as landed, clears the
      eligible backup, and leaves primary=v2, backup=None (losing the at-floor/above-floor
      recovery evidence).
    - On r1ac: primary counts as landed ONLY when `cur.version == min_restore_version`;
      rollback restores the eligible backup (v4 or v6) and clears `retired_proofs_prev`."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3 = _make_retire_records()
        expected = p2 if backup_kind == "at_floor_v4" else p3

        _write_retired_slots(fp, primary=p1, backup=expected)
        fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=4)

        assert fs.load_retired_proofs().get("R2") == expected, (
            f"expected eligible backup {backup_kind} restored; got {fs.load_retired_proofs().get('R2')}"
        )
        assert fs.load_retired_proofs_prev().get("R2") is None
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. AC2: cur < floor with eligible explicit previous, and stale previous + eligible backup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prev_kind", ["at_floor_v4", "above_floor_v6"])
def test_mustfail_r1ac_2a_below_floor_primary_restores_eligible_explicit_previous(
    tmp_path, prev_kind
):
    """AC2a (MUST FAIL on r1ab2, PASS on r1ac):
    With primary=v2 (below floor=4) and explicit eligible `previous` (v4 or v6):
    - On r1ab2: early return on `cur.version <= min_restore_version` ignores `previous` and
      leaves below-floor primary=v2.
    - On r1ac: rollback restores the eligible `previous` (v4 or v6)."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3 = _make_retire_records()
        expected = p2 if prev_kind == "at_floor_v4" else p3

        _write_retired_slots(fp, primary=p1, backup=None)
        fs.rollback_retired_proof("R2", G.record_hash(p1), previous=expected, min_restore_version=4)

        assert fs.load_retired_proofs().get("R2") == expected
        assert fs.load_retired_proofs_prev().get("R2") is None
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


@pytest.mark.parametrize("cur_kind", ["below_floor_v2", "above_floor_v6"])
def test_mustfail_r1ac_2b_stale_explicit_previous_still_restores_eligible_durable_backup(
    tmp_path, caplog, cur_kind
):
    """AC2b (MUST FAIL on r1ab2, PASS on r1ac):
    If caller passes a stale explicit `previous` (< floor=4) while an eligible durable backup
    (v4 == floor) sits in `retired_proofs_prev`, rollback must log WARNING for the stale
    `previous` and STILL restore the eligible durable backup instead of discarding it."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p0, p1, p2, _p2_alt, p3 = _make_retire_records()
        cur = p1 if cur_kind == "below_floor_v2" else p3

        _write_retired_slots(fp, primary=cur, backup=p2)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(cur), previous=p0, min_restore_version=4)

        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any("R2" in m and "1" in m and "4" in m for m in msgs), (
            f"expected stale previous warning; got {msgs}"
        )
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. AC3: cur == floor with eligible above-floor (> floor) backup or previous
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["backup", "previous", "stale_previous_with_above_floor_backup"])
def test_mustfail_r1ac_3_landed_primary_restores_eligible_above_floor_candidate(
    tmp_path, caplog, source
):
    """AC3 (MUST FAIL on r1ab2, PASS on r1ac):
    When `cur=v4 == floor=4` and an eligible strictly above-floor (`v6 > 4`) backup or explicit
    `previous` exists:
    - On r1ab2: the `cur.version <= min_restore_version` early return skips restoration and
      discards the above-floor backup v6 (leaving v4, backup=None).
    - On r1ac: rollback restores eligible above-floor v6 (and on r1ad preserves the displaced
      landed primary v4 in `retired_proofs_prev` in the same atomic write rather than deleting it)."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, _p2_alt, p3 = _make_retire_records()

        if source == "backup":
            _write_retired_slots(fp, primary=p2, backup=p3)
            fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        elif source == "previous":
            _write_retired_slots(fp, primary=p2, backup=None)
            fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p3, min_restore_version=4)
        else:
            _write_retired_slots(fp, primary=p2, backup=p3)
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
                fs.rollback_retired_proof(
                    "R2", G.record_hash(p2), previous=p1, min_restore_version=4
                )
            msgs = [r.getMessage() for r in caplog.records]
            assert any("R2" in m and "2" in m and "4" in m for m in msgs), (
                f"expected stale previous warning; got {msgs}"
            )

        assert fs.load_retired_proofs().get("R2") == p3
        assert fs.load_retired_proofs_prev().get("R2") == p2
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. AC4: cur < floor with NO eligible backup keeps cur fail-closed & logs honestly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backup_kind", ["none", "stale_v1"])
def test_mustfail_r1ac_4_below_floor_primary_without_eligible_backup_kept_fail_closed_and_honest_log(
    tmp_path, caplog, backup_kind
):
    """AC4 (MUST FAIL on r1ab2, PASS on r1ac):
    When `cur=v2 < floor=4` and NO eligible backup/previous (`>= 4`) exists (`backup=None` or
    stale `backup=v1`):
    - Retaining the authenticated primary `cur=v2` (rather than emptying `retired_proofs`) is
      fail-closed: `R2` remains in `retired_proofs` / `intact_routes`, `VersionStore.retired_floor`
      is unchanged at 4, and all six exits stay open.
    - Stale backup `v1` is cleared with a WARNING.
    - Unlike r1ab2 (which silently returns on `backup=None` and falsely logs "kept landed retired
      proof" on `backup=v1`), r1ac ALWAYS logs an honest WARNING naming route + versions and NEVER
      mislabels a below-floor primary as landed."""
    g, public, _head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        p0, p1, p2, _p2_alt, _p3 = _make_retire_records()
        # Land floor 4 on VersionStore to confirm rollback never lowers it.
        public.publish(p2)
        assert g.retire_route(p2).applied is True
        assert vs.retired_floor("R2") == 4

        backup_rec = None if backup_kind == "none" else p0
        _write_retired_slots(fp, primary=p1, backup=backup_rec)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=4)

        assert fs.load_retired_proofs().get("R2") == p1
        assert fs.load_retired_proofs_prev().get("R2") is None
        assert vs.retired_floor("R2") == 4

        msgs = [r.getMessage() for r in caplog.records]
        assert any("R2" in m and "4" in m and "2" in m for m in msgs), (
            f"expected honest warning naming R2, floor 4, primary 2; got {msgs}"
        )
        assert not any("kept landed" in m.lower() for m in msgs), (
            f"below-floor primary v2 (< floor 4) must never be logged as landed; got {msgs}"
        )
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Control: landed == floor kept, cur > floor restores landed backup/previous, floor=0 pops
# ---------------------------------------------------------------------------


def test_control_r1ac_5_landed_equal_floor_kept_and_above_floor_restores_landed_candidate(
    tmp_path, caplog
):
    """Control (PASSES on both r1ab2 and r1ac):
    1. Landed primary (`cur=v4 == floor=4`) is kept when backup is stale (`v2`), absent, or
       redundant (`v4_alt`), and when explicit `previous` is stale (`v2`) or equal-floor
       (`v4_alt`); stale/redundant backups are cleared.
    2. Above-floor unlanded primary (`cur=v6 > floor=4`) restores landed backup (`v4`) and
       landed explicit `previous` (`v4`) and clears `retired_proofs_prev`.
    3. Negative control (`floor == 0`, no backup): unlanded first-attempt proof is removed."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    try:
        _p0, p1, p2, p2_alt, p3 = _make_retire_records()

        # 1a. cur=v4, stale backup=v2, floor=4 -> landed v4 kept, stale v2 cleared with WARNING
        _write_retired_slots(fp, primary=p2, backup=p1)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None
        msgs = [r.getMessage() for r in caplog.records]
        assert any("R2" in m and "2" in m and "4" in m for m in msgs)

        # 1b. cur=v4, backup=None, floor=4 -> landed v4 kept
        fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None

        # 1c. cur=v4, stale previous=v2, backup=None, floor=4 -> landed v4 kept
        fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p1, min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2

        # 1d. cur=v4, redundant equal-floor backup=v4_alt, floor=4 -> landed v4 kept, backup cleared
        _write_retired_slots(fp, primary=p2, backup=p2_alt)
        fs.rollback_retired_proof("R2", G.record_hash(p2), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None

        # 1e. cur=v4, equal-floor explicit previous=v4_alt, backup=None, floor=4 -> landed v4 kept
        fs.rollback_retired_proof("R2", G.record_hash(p2), previous=p2_alt, min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2

        # 2a. cur=v6, landed backup=v4, floor=4 -> v4 restored, backup cleared
        _write_retired_slots(fp, primary=p3, backup=p2)
        fs.rollback_retired_proof("R2", G.record_hash(p3), min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None

        # 2b. cur=v6, landed explicit previous=v4, backup=None, floor=4 -> v4 restored
        _write_retired_slots(fp, primary=p3, backup=None)
        fs.rollback_retired_proof("R2", G.record_hash(p3), previous=p2, min_restore_version=4)
        assert fs.load_retired_proofs().get("R2") == p2
        assert fs.load_retired_proofs_prev().get("R2") is None

        # 3. Negative control: floor == 0 with no backup removes unlanded proof
        _write_retired_slots(fp, primary=p1, backup=None)
        fs.rollback_retired_proof("R2", G.record_hash(p1), min_restore_version=0)
        assert "R2" not in fs.load_retired_proofs()
        assert fs.load_retired_proofs_prev().get("R2") is None

        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")
    finally:
        _close_if_supported(g)
