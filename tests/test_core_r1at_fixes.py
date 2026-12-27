"""Must-fail regression tests for core fix round r1at (M1..M4, plus R1-L1 covered by M4).

One dedicated must-fail test per Medium finding:
- M1: test_mustfail_r1at_m1_failed_reload_at_commit_boundary_blocks_save_compact_retire
- M2: test_mustfail_r1at_m2_compact_preserves_unmatched_journal_evidence_on_conflicting_disk_fence
- M3: test_mustfail_r1at_m3_raw_retired_floor_reads_retain_observations_across_faults
- M4 (+ R1-L1): test_mustfail_r1at_m4_head_stop_admission_holds_pin_guard_and_blocks_superseded_revoke

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

import json
from pathlib import Path
import stat

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from tests.test_core_r1aj_fixes import _assert_six_exits_open, _close_if_supported
from tests.test_core_r1o_fixes import _mk_verifier
from tests.test_core_r1s_fixes import _setup_f3_clean_retired_fixture, _setup_open_r1_r2


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _setup_deferred_k7_open_v2_local(work_dir: Path, monkeypatch, rid_prefix: str):
    """Create a verifier with R1 open at v1 (no active stops) and a deferred K-7 pending install
    of open_v2 at v2 (`vs.highest('R1') == 2`, `state.top.version == 1`,
    `_pending_open_installs['R1']` populated, `vs.retired_floor('R1') == 0`)."""
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(work_dir)
    open_v2 = rec(
        2,
        "open",
        scope(routes=("R1",), limit=80),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"{rid_prefix}-open-v2",
    )
    pub.publish(open_v2)

    orig_raise = vs.raise_to

    def hold_stop_lock_after_raise(route_id, version):
        orig_raise(route_id, version)
        if route_id == "R1" and version == 2:
            g._stop_lock.acquire()

    with monkeypatch.context() as mp:
        mp.setattr(vs, "raise_to", hold_stop_lock_after_raise)
        mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.01)
        try:
            out_defer = g.submit(open_v2)
        finally:
            if g._stop_lock.locked():
                g._stop_lock.release()

    assert out_defer.applied is True and out_defer.persisted is False
    assert "in-memory install deferred" in out_defer.reason
    assert g._routes["R1"].top.version == 1
    assert vs.highest("R1") == 2
    assert g._pending_open_installs.get("R1") == (G.record_hash(open_v2), 2)
    return g, pub, head, vp, fp, vs, fs, open_v2


# ---------------------------------------------------------------------------
# M1: coordinate revocation with actual commit (save_route, compact_stop_journal, save_retired_proof)
# ---------------------------------------------------------------------------


def test_mustfail_r1at_m1_failed_reload_at_commit_boundary_blocks_save_compact_retire(
    tmp_path, monkeypatch
):
    """r1at M1 (MUST FAIL on core-r1as; updated in r1au for U3/U4/R1-L2):
    Policy-authority revocation MUST be coordinated with the actual commit syscall under dedicated
    `_policy_commit_lock` (NEVER leaf `_policy_lock`), not merely polled before serialization/fsync:
    1. Part A (`save_route` -> `_atomic_write_json`): when a reload fails during temp-file
       `os.fsync()` AFTER `save_route()` passed its pre-write `authority_check()` poll and
       BEFORE `os.replace()`, the in-flight checked save MUST NOT replace the file on disk.
    2. Part B (`compact_stop_journal` unlink AND replace): when spent authority is used,
       `_policy_commit_lock` MUST stay held (and `_policy_lock` MUST NOT be held) across
       `jpath.unlink()` and `os.replace(tmp_path, jpath)`, AND a failed reload between the last
       `authority_check()` poll / temp-file `os.fsync()` and commit MUST abort both unlink and
       replace leaving `.stopjournal` untouched.
    3. Part C (`save_retired_proof` -> `_atomic_write_json`): when a journal stop is present at
       `save_retired_proof()` entry (after the pre-save refresh) and a reload fails during
       temp-file `os.fsync()` AFTER `save_retired_proof()` passed its pre-write poll and BEFORE
       `os.replace()`, the retirement proof MUST NOT replace the fence store file and
       `retire_route()` MUST refuse fail-closed."""

    # Part A: save_route fails to commit when reload fails during _atomic_write_json fsync.
    wa = _subdir(tmp_path, "r1at_m1_save_route")
    ga, pub_a, _head_a, _vpa, fpa, _vsa, fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1a-s1")
        h1 = G.record_hash(s1)
        assert ga.submit(s1).persisted is True

        open_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm1a-open-v2",
            cleared=(h1,),
        )
        pub_a.publish(open_v2)
        assert ga.submit(open_v2).persisted is True
        assert h1 in ga._routes["R1"].spent

        # Re-inject h1 into disk fence so a checked save_route carrying verified_spent={h1}
        # would evict h1 from disk if it replaced the file after invalidation.
        raw_before = json.loads(fpa.read_text(encoding="utf-8"))
        raw_before["routes"]["R1"]["fence"][h1] = {
            "record": G._record_to_dict(s1),
            "base_known": True,
        }
        fpa.write_text(json.dumps(raw_before), encoding="utf-8")
        disk_bytes_before = fpa.read_bytes()

        orig_fsync = G.os.fsync
        orig_atomic_a = G._atomic_write_json
        in_atomic_a = {"on": False}
        fired_a = {"n": 0}

        def wrap_atomic_a(path, payload):
            if Path(path) == fpa:
                in_atomic_a["on"] = True
            try:
                return orig_atomic_a(path, payload)
            finally:
                in_atomic_a["on"] = False

        def fail_reload_during_tmp_fsync(fd):
            res = orig_fsync(fd)
            if (
                in_atomic_a["on"]
                and fired_a["n"] == 0
                and not stat.S_ISDIR(G.os.fstat(fd).st_mode)
            ):
                fired_a["n"] += 1
                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(
                        fsa,
                        "load_all",
                        lambda: (_ for _ in ()).throw(
                            G.GateRefused("simulated corrupt fence store during save_route fsync")
                        ),
                    )
                    ga._load_fence_store(bind=False)
            return res

        s2 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1a-s2")
        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", wrap_atomic_a)
            mp.setattr(G.os, "fsync", fail_reload_during_tmp_fsync)
            out_s2 = ga.submit(s2)

        assert fired_a["n"] == 1
        assert ga._fence_error is not None
        assert out_s2.applied is True and out_s2.persisted is False, (
            f"r1at M1A: checked save_route must not commit after reload failed mid-fsync; got {out_s2}"
        )
        assert fpa.read_bytes() == disk_bytes_before, (
            "r1at M1A: checked save_route replaced disk fence file after epoch invalidation"
        )
        assert h1 in json.loads(fpa.read_text(encoding="utf-8"))["routes"]["R1"]["fence"]
        assert G.record_hash(s2) in [d for _, d, _ in fsa.load_stop_journal()]
        assert fsa.durability_uncertain is False
    finally:
        _close_if_supported(ga)

    # Part B1: compact_stop_journal unlink holds _policy_commit_lock (not _policy_lock) across
    # jpath.unlink AND aborts if reload fails between the last poll and jpath.unlink.
    wb1 = _subdir(tmp_path, "r1at_m1_compact_unlink")
    gb1, pub_b1, _head_b1, _vpb1, fpb1, _vsb1, fsb1, _vdb1, _fdb1 = _setup_open_r1_r2(wb1)
    try:
        s_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b1-s-r2")
        h_r2 = G.record_hash(s_r2)
        assert gb1.submit(s_r2).persisted is True
        open_r2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1b1-open-r2",
            cleared=(h_r2,),
        )
        pub_b1.publish(open_r2)
        assert gb1.submit(open_r2).persisted is True
        fsb1.append_stop_journal(s_r2, base_known=True)
        jpath_b1 = G._stop_journal_path(fpb1)

        orig_unlink = Path.unlink
        unlink_commit_lock_held: list[bool] = []
        unlink_policy_lock_held: list[bool] = []

        def spy_unlink(self_path, *args, **kwargs):
            if self_path == jpath_b1:
                commit_acq = gb1._policy_commit_lock.acquire(blocking=False)
                if commit_acq:
                    gb1._policy_commit_lock.release()
                unlink_commit_lock_held.append(not commit_acq)
                pol_acq = gb1._policy_lock.acquire(blocking=False)
                if pol_acq:
                    gb1._policy_lock.release()
                unlink_policy_lock_held.append(not pol_acq)
            return orig_unlink(self_path, *args, **kwargs)

        s_r1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1b1-s-r1")
        with monkeypatch.context() as mp:
            mp.setattr(Path, "unlink", spy_unlink)
            out_b1 = gb1.submit(s_r1)

        assert out_b1.applied is True and out_b1.persisted is True
        assert unlink_commit_lock_held == [True], (
            f"r1at M1B1: compact_stop_journal must hold _policy_commit_lock across jpath.unlink: "
            f"{unlink_commit_lock_held}"
        )
        assert unlink_policy_lock_held == [False], (
            f"r1au U3: compact_stop_journal must NOT hold _policy_lock across jpath.unlink: "
            f"{unlink_policy_lock_held}"
        )
        assert not jpath_b1.exists()
    finally:
        _close_if_supported(gb1)

    # Part B1-abort (R1 Low 2): failed reload right after the pre-unlink authority_check() poll
    # aborts jpath.unlink cleanly leaving .stopjournal intact on disk.
    wb1_ab = _subdir(tmp_path, "r1at_m1_compact_unlink_abort")
    gb1_ab, pub_b1_ab, _head_b1_ab, _vpb1_ab, fpb1_ab, _vsb1_ab, fsb1_ab, _vdb1_ab, _fdb1_ab = (
        _setup_open_r1_r2(wb1_ab)
    )
    try:
        s_r2_ab = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b1ab-s-r2"
        )
        h_r2_ab = G.record_hash(s_r2_ab)
        assert gb1_ab.submit(s_r2_ab).persisted is True
        open_r2_ab = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1b1ab-open-r2",
            cleared=(h_r2_ab,),
        )
        pub_b1_ab.publish(open_r2_ab)
        assert gb1_ab.submit(open_r2_ab).persisted is True
        fsb1_ab.append_stop_journal(s_r2_ab, base_known=True)
        jpath_b1_ab = G._stop_journal_path(fpb1_ab)

        orig_compact_b1_ab = fsb1_ab.compact_stop_journal
        orig_has_live_b1_ab = gb1_ab._has_live_policy_authority
        orig_unlink_ab = Path.unlink
        state_b1_ab = {"in_compact": False, "auth_calls": 0, "fired": 0}
        unlinked_ab: list[bool] = []

        def wrap_compact_b1_ab(*args, **kwargs):
            state_b1_ab["in_compact"] = True
            try:
                return orig_compact_b1_ab(*args, **kwargs)
            finally:
                state_b1_ab["in_compact"] = False

        def fail_reload_after_last_unlink_poll(snap_pins, snap_epoch):
            ok = orig_has_live_b1_ab(snap_pins, snap_epoch)
            if state_b1_ab["in_compact"] and ok:
                state_b1_ab["auth_calls"] += 1
                if state_b1_ab["auth_calls"] == 3 and state_b1_ab["fired"] == 0:
                    state_b1_ab["fired"] += 1
                    with monkeypatch.context() as inner_mp:
                        inner_mp.setattr(
                            fsb1_ab,
                            "load_all",
                            lambda: (_ for _ in ()).throw(
                                G.GateRefused("simulated corrupt fence store before jpath.unlink")
                            ),
                        )
                        gb1_ab._load_fence_store(bind=False)
            return ok

        def spy_unlink_ab(self_path, *args, **kwargs):
            if self_path == jpath_b1_ab:
                unlinked_ab.append(True)
            return orig_unlink_ab(self_path, *args, **kwargs)

        s_r1_ab = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1b1ab-s-r1"
        )
        with monkeypatch.context() as mp:
            mp.setattr(fsb1_ab, "compact_stop_journal", wrap_compact_b1_ab)
            mp.setattr(gb1_ab, "_has_live_policy_authority", fail_reload_after_last_unlink_poll)
            mp.setattr(Path, "unlink", spy_unlink_ab)
            out_b1_ab = gb1_ab.submit(s_r1_ab)

        assert out_b1_ab.applied is True
        assert state_b1_ab["fired"] == 1
        assert gb1_ab._fence_error is not None
        assert unlinked_ab == [], (
            f"r1at M1B1-abort: compact_stop_journal unlinked .stopjournal after failed reload: {unlinked_ab}"
        )
        assert [d for _, d, _ in fsb1_ab.load_stop_journal()] == [h_r2_ab]
    finally:
        _close_if_supported(gb1_ab)

    # Part B2: compact_stop_journal replace holds _policy_commit_lock (not _policy_lock) on the
    # checked spent-authority replace (and neither on the post-head-commit no-spent rewrite),
    # AND aborts if reload fails during temp-file fsync.
    wb2 = _subdir(tmp_path, "r1at_m1_compact_replace")
    gb2, pub_b2, _head_b2, _vpb2, fpb2, _vsb2, fsb2, _vdb2, _fdb2 = _setup_open_r1_r2(wb2)
    try:
        s_r2b = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b2-s-r2")
        h_r2b = G.record_hash(s_r2b)
        assert gb2.submit(s_r2b).persisted is True
        open_r2b = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1b2-open-r2",
            cleared=(h_r2b,),
        )
        pub_b2.publish(open_r2b)
        assert gb2.submit(open_r2b).persisted is True
        s_keep = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b2-keep")
        h_keep = G.record_hash(s_keep)
        fsb2.append_stop_journal(s_r2b, base_known=True)
        fsb2.append_stop_journal(s_keep, base_known=True)
        jpath_b2 = G._stop_journal_path(fpb2)

        orig_replace = G.os.replace
        replace_commit_lock_held: list[bool] = []
        replace_policy_lock_held: list[bool] = []

        def spy_replace(src, dst):
            if Path(dst) == jpath_b2:
                commit_acq = gb2._policy_commit_lock.acquire(blocking=False)
                if commit_acq:
                    gb2._policy_commit_lock.release()
                replace_commit_lock_held.append(not commit_acq)
                pol_acq = gb2._policy_lock.acquire(blocking=False)
                if pol_acq:
                    gb2._policy_lock.release()
                replace_policy_lock_held.append(not pol_acq)
            return orig_replace(src, dst)

        s_r1b = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1b2-s-r1")
        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", spy_replace)
            out_b2 = gb2.submit(s_r1b)

        assert out_b2.applied is True and out_b2.persisted is True
        assert replace_commit_lock_held == [True, False], (
            f"r1at M1B2: compact_stop_journal must hold _policy_commit_lock on checked replace "
            f"(1st) and not on post-head-commit no-spent rewrite (2nd): {replace_commit_lock_held}"
        )
        assert replace_policy_lock_held == [False, False], (
            f"r1au U3: compact_stop_journal must NOT hold _policy_lock across os.replace: "
            f"{replace_policy_lock_held}"
        )
        assert [d for _, d, _ in fsb2.load_stop_journal()] == [h_keep]
    finally:
        _close_if_supported(gb2)

    # Part B2-abort (R1 Low 2): failed reload during compact_stop_journal temp-file fsync aborts
    # os.replace cleanly leaving both [h_r2b_ab, h_keep_ab] in .stopjournal.
    wb2_ab = _subdir(tmp_path, "r1at_m1_compact_replace_abort")
    gb2_ab, pub_b2_ab, _head_b2_ab, _vpb2_ab, fpb2_ab, _vsb2_ab, fsb2_ab, _vdb2_ab, _fdb2_ab = (
        _setup_open_r1_r2(wb2_ab)
    )
    try:
        s_r2b_ab = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b2ab-s-r2"
        )
        h_r2b_ab = G.record_hash(s_r2b_ab)
        assert gb2_ab.submit(s_r2b_ab).persisted is True
        open_r2b_ab = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1b2ab-open-r2",
            cleared=(h_r2b_ab,),
        )
        pub_b2_ab.publish(open_r2b_ab)
        assert gb2_ab.submit(open_r2b_ab).persisted is True
        s_keep_ab = rec(
            3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1b2ab-keep"
        )
        h_keep_ab = G.record_hash(s_keep_ab)
        fsb2_ab.append_stop_journal(s_r2b_ab, base_known=True)
        fsb2_ab.append_stop_journal(s_keep_ab, base_known=True)
        jpath_b2_ab = G._stop_journal_path(fpb2_ab)

        orig_compact_b2_ab = fsb2_ab.compact_stop_journal
        orig_fsync_b2_ab = G.os.fsync
        orig_replace_b2_ab = G.os.replace
        state_b2_ab = {"in_compact": False, "compact_calls": 0, "fired": 0}
        first_compact_replaced: list[bool] = []

        def wrap_compact_b2_ab(*args, **kwargs):
            state_b2_ab["compact_calls"] += 1
            state_b2_ab["in_compact"] = True
            try:
                return orig_compact_b2_ab(*args, **kwargs)
            finally:
                state_b2_ab["in_compact"] = False

        def fail_reload_during_compact_tmp_fsync(fd):
            res = orig_fsync_b2_ab(fd)
            if (
                state_b2_ab["in_compact"]
                and state_b2_ab["fired"] == 0
                and not stat.S_ISDIR(G.os.fstat(fd).st_mode)
            ):
                state_b2_ab["fired"] += 1
                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(
                        fsb2_ab,
                        "load_all",
                        lambda: (_ for _ in ()).throw(
                            G.GateRefused("simulated corrupt fence store during compact fsync")
                        ),
                    )
                    gb2_ab._load_fence_store(bind=False)
            return res

        def spy_replace_b2_ab(src, dst):
            if (
                state_b2_ab["in_compact"]
                and state_b2_ab["compact_calls"] == 1
                and Path(dst) == jpath_b2_ab
            ):
                first_compact_replaced.append(True)
            return orig_replace_b2_ab(src, dst)

        s_r1b_ab = rec(
            2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="atm1b2ab-s-r1"
        )
        with monkeypatch.context() as mp:
            mp.setattr(fsb2_ab, "compact_stop_journal", wrap_compact_b2_ab)
            mp.setattr(G.os, "fsync", fail_reload_during_compact_tmp_fsync)
            mp.setattr(G.os, "replace", spy_replace_b2_ab)
            out_b2_ab = gb2_ab.submit(s_r1b_ab)

        assert out_b2_ab.applied is True
        assert state_b2_ab["fired"] == 1
        assert gb2_ab._fence_error is not None
        assert first_compact_replaced == [], (
            f"r1at M1B2-abort: compact_stop_journal replaced .stopjournal after failed reload: "
            f"{first_compact_replaced}"
        )
        assert [d for _, d, _ in fsb2_ab.load_stop_journal()] == [h_r2b_ab, h_keep_ab]
    finally:
        _close_if_supported(gb2_ab)

    # Part C: save_retired_proof fails to commit when a journal stop is present at save_retired_proof
    # entry (after the pre-save refresh) and reload fails during _atomic_write_json fsync.
    wc = _subdir(tmp_path, "r1at_m1_save_retired")
    gc, pub_c, _head_c, _vpc, fpc, vsc, fsc, _vdc, _fdc = _setup_open_r1_r2(wc)
    try:
        s_r2c = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="atm1c-s-r2")
        h_r2c = G.record_hash(s_r2c)
        assert gc.submit(s_r2c).persisted is True
        open_r2c = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1c-open-r2",
            cleared=(h_r2c,),
        )
        pub_c.publish(open_r2c)
        assert gc.submit(open_r2c).persisted is True

        ret_r2 = rec(
            3,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="atm1c-ret-r2",
        )
        pub_c.publish(ret_r2)

        orig_save_ret = fsc.save_retired_proof
        orig_atomic_c = G._atomic_write_json
        orig_fsync_c = G.os.fsync
        in_ret_atomic = {"on": False}
        fired_c = {"n": 0, "latched": False}
        injected_j = {"done": False}

        def inject_journal_at_save_ret(*args, **kwargs):
            if not injected_j["done"]:
                injected_j["done"] = True
                fsc.append_stop_journal(s_r2c, base_known=True)
            return orig_save_ret(*args, **kwargs)

        def wrap_atomic_c(path, payload):
            if Path(path) == fpc and "R2" in payload.get("retired_proofs", {}):
                in_ret_atomic["on"] = True
            try:
                return orig_atomic_c(path, payload)
            finally:
                in_ret_atomic["on"] = False

        def fail_reload_during_ret_fsync(fd):
            res = orig_fsync_c(fd)
            if (
                in_ret_atomic["on"]
                and fired_c["n"] == 0
                and not stat.S_ISDIR(G.os.fstat(fd).st_mode)
            ):
                fired_c["n"] += 1
                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(
                        fsc,
                        "load_all",
                        lambda: (_ for _ in ()).throw(
                            G.GateRefused("simulated corrupt fence store during save_retired_proof fsync")
                        ),
                    )
                    gc._load_fence_store(bind=False)
                fired_c["latched"] = gc._fence_error is not None
            return res

        with monkeypatch.context() as mp:
            mp.setattr(fsc, "save_retired_proof", inject_journal_at_save_ret)
            mp.setattr(G, "_atomic_write_json", wrap_atomic_c)
            mp.setattr(G.os, "fsync", fail_reload_during_ret_fsync)
            out_ret = gc.retire_route(ret_r2)

        assert injected_j["done"] is True
        assert fired_c["n"] == 1 and fired_c["latched"] is True
        assert out_ret.applied is False and "spent authority invalidated" in out_ret.reason, (
            f"r1at M1C: save_retired_proof must refuse when reload failed mid-fsync; got {out_ret}"
        )
        disk_ret = json.loads(fpc.read_text(encoding="utf-8")).get("retired_proofs", {})
        assert "R2" not in disk_ret, (
            f"r1at M1C: save_retired_proof replaced disk file after epoch invalidation: {disk_ret}"
        )
        assert vsc.retired_floor("R2") == 0
    finally:
        _close_if_supported(gc)


# ---------------------------------------------------------------------------
# M2: disk fence key must not count as durable duplicate unless its Record matches journal
# ---------------------------------------------------------------------------


def test_mustfail_r1at_m2_compact_preserves_unmatched_journal_evidence_on_conflicting_disk_fence(
    tmp_path,
):
    """r1at M2 (MUST FAIL on core-r1as):
    A disk fence KEY must not authorize compacting away a journal stop unless the disk Record
    equals the journal Record (including signatures) with equal-or-stronger `base_known`.
    Even with the corruption latch (`_fence_error`) set, a sibling save MUST preserve unmatched
    valid journal evidence rather than compacting it away in favor of a conflicting disk copy."""
    w = _subdir(tmp_path, "r1at_m2_journal_vs_disk")
    g, _pub, _head, _vp, fp, _vs, fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        s_r2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="atm2-s-r2",
        )
        h_r2 = G.record_hash(s_r2)
        assert g.submit(s_r2).persisted is True

        # Keep a valid signed copy of s_r2 in .stopjournal.
        fs.append_stop_journal(s_r2, base_known=True)
        assert [(r, d, bk) for r, d, bk in fs.load_stop_journal()] == [(s_r2, h_r2, True)]

        # Tamper disk routes["R2"]["fence"][h_r2] with forged signatures (same digest key h_r2).
        tampered_s_r2 = s_r2.with_signatures(((KEY_A, "forged-disk-sig-m2"),))
        assert G.record_hash(tampered_s_r2) == h_r2
        assert tampered_s_r2 != s_r2
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R2"]["fence"][h_r2] = {
            "record": G._record_to_dict(tampered_s_r2),
            "base_known": True,
        }
        fp.write_text(json.dumps(raw), encoding="utf-8")

        # Reload detects tampered disk fence record and sets the corruption latch.
        out_rec = g.reconcile(None)
        assert out_rec.applied is False and g._fence_error is not None

        # A sibling save on R1 triggers compact_stop_journal() while the latch is set.
        # Unmatched valid journal evidence for R2 MUST be preserved!
        s_r1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="atm2-s-r1",
        )
        out_s1 = g.submit(s_r1)
        assert out_s1.applied is True and out_s1.persisted is True

        j_after_sib = fs.load_stop_journal()
        assert any(r == s_r2 and d == h_r2 and bk is True for r, d, bk in j_after_sib), (
            f"r1at M2: sibling save compacted away valid journal evidence for conflicting disk "
            f"fence key {h_r2}; journal={j_after_sib}"
        )

        # Direct compaction also preserves journal evidence when disk base_known is weaker or
        # the disk entry is corrupt, and compacts cleanly once disk holds the exact matching Record.
        raw_weak = json.loads(fp.read_text(encoding="utf-8"))
        raw_weak["routes"]["R2"]["fence"][h_r2] = {
            "record": G._record_to_dict(s_r2),
            "base_known": False,
        }
        fp.write_text(json.dumps(raw_weak), encoding="utf-8")
        fs.compact_stop_journal(verified_spent_by_route={})
        assert any(r == s_r2 and d == h_r2 for r, d, _ in fs.load_stop_journal()), (
            "r1at M2: weaker disk base_known=False must not drop journal base_known=True"
        )

        raw_bad = json.loads(fp.read_text(encoding="utf-8"))
        raw_bad["routes"]["R2"]["fence"][h_r2] = {"record": "not-a-record", "base_known": True}
        fp.write_text(json.dumps(raw_bad), encoding="utf-8")
        fs.compact_stop_journal(verified_spent_by_route={})
        assert any(r == s_r2 and d == h_r2 for r, d, _ in fs.load_stop_journal()), (
            "r1at M2: corrupt disk fence entry must not drop valid journal copy"
        )

        # Positive control: exact equal disk Record with base_known=True compacts cleanly.
        raw_ok = json.loads(fp.read_text(encoding="utf-8"))
        raw_ok["routes"]["R2"]["fence"][h_r2] = {
            "record": G._record_to_dict(s_r2),
            "base_known": True,
        }
        fp.write_text(json.dumps(raw_ok), encoding="utf-8")
        fs.compact_stop_journal(verified_spent_by_route={})
        assert fs.load_stop_journal() == []
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# M3: retain validated raw retired_floor observations across faults; suppress outage retry
# ---------------------------------------------------------------------------


def test_mustfail_r1at_m3_raw_retired_floor_reads_retain_observations_across_faults(
    tmp_path, monkeypatch
):
    """r1at M3 (MUST FAIL on core-r1as):
    1. Part A (`retire_route` idempotent check, lines 7139-7143): when `versions.retired_floor`
       returns a newly observed retirement at the K-7 pending version (2) and the immediately
       following `versions.highest` read faults, the retirement observation MUST be retained so
       a subsequent exact K-7 retry during a full version-store outage (`vs.down = True`) is
       suppressed as replay (`applied=False`), while raw equality tests still fail closed if a
       reset store later returns `retired_floor == 0`.
    2. Part B (sibling raw reads at pre-proof-save 7265, rollback readback 7518, and
       recover_version_store 8305): each validated raw `retired_floor` read retains its
       observation monotonically while returning the raw disk value."""

    # Part A: retire_route idempotent check reads retired_floor=3 (strictly above highest=2)
    # then highest faults -> outage retry of pending open_v2 MUST be refused as replay.
    wa = _subdir(tmp_path, "r1at_m3_idempotent_fault")
    ga, pub_a, _head_a, _vpa, _fpa, vsa, fsa, open_v2 = _setup_deferred_k7_open_v2_local(
        wa, monkeypatch, "atm3a"
    )
    try:
        assert vsa.retired_floor("R1") == 0
        assert ga._mem_retired_floor("R1") == 0

        ret_v2 = rec(
            2,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm3a-ret-v2",
        )
        orig_pub_floor = vsa.public_floor
        orig_ret_floor = vsa.retired_floor
        orig_highest = vsa.highest
        orig_retire_hf = vsa.retire_head_floor
        stage = {"armed": False, "fault_highest": False, "faulted": 0}

        def spy_pub_floor(route_id):
            val = orig_pub_floor(route_id)
            if route_id == "R1" and not stage["armed"]:
                stage["armed"] = True
                # Peer/external retirement lands at version 3 (strictly above highest == 2)
                # right before the raw idempotent check.
                orig_retire_hf("R1", 3)
            return val

        def spy_ret_floor(route_id):
            val = orig_ret_floor(route_id)
            if route_id == "R1" and stage["armed"] and val == 3:
                stage["fault_highest"] = True
            return val

        def spy_highest(route_id):
            if route_id == "R1" and stage["fault_highest"]:
                stage["fault_highest"] = False
                stage["faulted"] += 1
                raise G.GateRefused("simulated highest read fault after retired_floor read")
            return orig_highest(route_id)

        with monkeypatch.context() as mp:
            mp.setattr(vsa, "public_floor", spy_pub_floor)
            mp.setattr(vsa, "retired_floor", spy_ret_floor)
            mp.setattr(vsa, "highest", spy_highest)
            out_ret = ga.retire_route(ret_v2)

        assert stage["faulted"] == 1
        assert out_ret.applied is False
        assert ga._mem_retired_floor("R1") == 3, (
            f"r1at M3A: retired_floor=3 was discarded when highest faulted; "
            f"mem_retired={ga._mem_retired_floor('R1')}"
        )

        # Full VersionStore outage: exact K-7 retry of open_v2 MUST be suppressed as replay!
        vsa.down = True
        out_retry = ga.submit(open_v2)
        assert out_retry.applied is False and "replay" in out_retry.reason, (
            f"r1at M3A: outage K-7 retry was not suppressed by retained retirement at v3; "
            f"got {out_retry}"
        )
        assert ga._routes["R1"].top.version == 1
        assert ga.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(ga, "R1")

        # Raw equality test preserved: if disk store was reset to retired_floor=0, retire_route
        # for v3 MUST NOT treat mem_retired_floor=3 as disk_rf == 3 even with matching proof.
        vsa.down = False
        ret_v3 = rec(
            3,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm3a-ret-v3",
        )
        pub_a.publish(ret_v3)
        fsa.save_retired_proof(ret_v3, verified_spent=())
        with monkeypatch.context() as mp:
            mp.setattr(vsa, "retired_floor", lambda _r: 0)
            out_reset = ga.retire_route(ret_v3)
        assert out_reset.applied is False
    finally:
        vsa.down = False
        _close_if_supported(ga)

    # Part B1: pre-proof-save raw retired_floor read (7265) retains newly observed retirement on refusal.
    wb1 = _subdir(tmp_path, "r1at_m3_pre_proof")
    gb1, pub_b1, _head_b1, _vpb1, _fpb1, vsb1, _fsb1, _vdb1, _fdb1 = _setup_open_r1_r2(wb1)
    try:
        ret_v3 = rec(
            3,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm3b1-ret-v3",
        )
        pub_b1.publish(ret_v3)
        orig_rb = gb1._readback_ok
        landed = {"done": False}

        def land_ret_before_pre_check(record):
            ok = orig_rb(record)
            if ok and record.record_id == "atm3b1-ret-v3" and not landed["done"]:
                landed["done"] = True
                vsb1.retire_head_floor("R1", 3)
            return ok

        with monkeypatch.context() as mp:
            mp.setattr(gb1, "_readback_ok", land_ret_before_pre_check)
            out_b1 = gb1.retire_route(ret_v3)

        assert landed["done"] is True
        assert out_b1.applied is False and "retired floor" in out_b1.reason
        assert gb1._mem_retired_floor("R1") == 3, (
            f"r1at M3B1: pre-proof-save raw retired_floor=3 was not retained; "
            f"mem_retired={gb1._mem_retired_floor('R1')}"
        )
    finally:
        _close_if_supported(gb1)

    # Part B2: rollback readback raw retired_floor (7518) retains validated floor even when < record.version.
    wb2 = _subdir(tmp_path, "r1at_m3_rollback_readback")
    gb2, pub_b2, _head_b2, _vpb2, _fpb2, vsb2, _fsb2, _vdb2, _fdb2 = _setup_open_r1_r2(wb2)
    try:
        ret_v4 = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm3b2-ret-v4",
        )
        pub_b2.publish(ret_v4)
        orig_retire_b2 = vsb2.retire_head_floor

        def peer_ret3_then_fail(route_id, version):
            if route_id == "R1" and version == 4:
                orig_retire_b2("R1", 3)
                raise G.GateRefused("simulated retire write fault after peer v3")
            return orig_retire_b2(route_id, version)

        with monkeypatch.context() as mp:
            mp.setattr(vsb2, "retire_head_floor", peer_ret3_then_fail)
            out_b2 = gb2.retire_route(ret_v4)

        assert out_b2.applied is False
        assert gb2._mem_retired_floor("R1") == 3, (
            f"r1at M3B2: rollback readback discarded retired_floor=3 (< 4); "
            f"mem_retired={gb2._mem_retired_floor('R1')}"
        )
    finally:
        _close_if_supported(gb2)

    # Part B3: real recover_version_store() retains the raw retired_floor read on the replacement
    # VersionStore even when a subsequent read faults before recovery finishes, while keeping raw
    # comparison values on a simulated store reset.
    wb3 = _subdir(tmp_path, "r1at_m3_recover_real")
    g_old_b3, pub_b3, head_b3, vp_b3, fp_b3, _h_stop_b3, _ret_v3_b3 = (
        _setup_f3_clean_retired_fixture(wb3)
    )
    _close_if_supported(g_old_b3)
    del head_b3.rv["R2"]
    del head_b3.fh["R2"]
    vp_b3.unlink()
    vs_new_b3 = G.VersionStore.init(vp_b3)
    gb3 = _mk_verifier(
        wb3,
        "e1",
        pub_b3,
        head_b3,
        enforcers=("e1",),
        versions=vs_new_b3,
        fence_store=G.FenceStore(path=fp_b3),
    )
    try:
        assert gb3._mem_retired_floor("R2") == 0
        r1_v2_b3 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="atm3b3-r1-v2")
        pub_b3.publish(r1_v2_b3)

        orig_ret_floor_b3 = vs_new_b3.retired_floor
        orig_retire_hf_b3 = vs_new_b3.retire_head_floor
        orig_highest_b3 = vs_new_b3.highest
        stage_b3 = {"injected": False, "fault_next": False, "faulted": 0}

        def spy_ret_floor_b3(route_id):
            if route_id == "R2" and not stage_b3["injected"]:
                stage_b3["injected"] = True
                orig_retire_hf_b3("R2", 3)
                stage_b3["fault_next"] = True
            return orig_ret_floor_b3(route_id)

        def spy_highest_b3(route_id):
            if stage_b3["fault_next"]:
                stage_b3["fault_next"] = False
                stage_b3["faulted"] += 1
                raise G.GateRefused("simulated highest fault after recovery retired_floor read")
            return orig_highest_b3(route_id)

        with monkeypatch.context() as mp:
            mp.setattr(vs_new_b3, "retired_floor", spy_ret_floor_b3)
            mp.setattr(vs_new_b3, "highest", spy_highest_b3)
            out_recov_b3 = gb3.recover_version_store(r1_v2_b3)

        assert stage_b3["injected"] is True and stage_b3["faulted"] == 1
        assert out_recov_b3.applied is False
        assert gb3._mem_retired_floor("R2") == 3, (
            f"r1at M3B3: recover_version_store discarded retired_floor=3 on subsequent read fault; "
            f"mem_retired={gb3._mem_retired_floor('R2')}"
        )
        # Simulated reset store returns raw 0 while memory retains monotonic 3.
        with monkeypatch.context() as mp:
            mp.setattr(vs_new_b3, "retired_floor", lambda _r: 0)
            assert gb3._read_local_retired_floor("R2") == 0
            assert gb3._mem_retired_floor("R2") == 3
    finally:
        _close_if_supported(gb3)


# ---------------------------------------------------------------------------
# M4 (+ R1-L1): head-stop admission & reconcile must hold pin guard; no revoke install under superseded pins
# ---------------------------------------------------------------------------


def test_mustfail_r1at_m4_head_stop_admission_holds_pin_guard_and_blocks_superseded_revoke(
    tmp_path, monkeypatch
):
    """r1at M4 + R1-L1 (MUST FAIL on core-r1as):
    1. Part A (`reconcile` -> `_admit_head_stop` -> `_two_key_revoke`): attempting `g.pins =
       superseded_pins` mid-revoke (after signature verification at `_admit_head_stop` and right
       at `versions.raise_to` before `state.top` install) MUST refuse with typed
       `pins: pin_change_in_flight:` so a fresh revoke can NEVER advance the version and install
       its top under superseded pins.
    2. Part B (direct `_admit_head_stop`): calling `_admit_head_stop(rev_v2)` directly MUST
       likewise hold `_policy_op_guard()` and refuse a mid-admission pin change."""
    superseded_pins = G.Pins(
        key_a=KEY_A,
        key_b=KEY_B,
        unconfirmed=frozenset({KEY_B}),
    )

    # Part A: reconcile() -> _admit_head_stop() -> _two_key_revoke()
    wa = _subdir(tmp_path, "r1at_m4_reconcile")
    ga, pub_a, head_a, _vpa, _fpa, vsa, _fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        orig_pins_a = ga.pins
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm4a-rev-v2",
        )
        pub_a.publish(rev_v2)
        head_a.rv["R1"] = 2

        orig_raise_a = vsa.raise_to
        raise_calls_a = {"n": 0}
        caught_a: list[Exception] = []

        def hijack_pins_at_raise_a(route_id, version):
            raise_calls_a["n"] += 1
            if route_id == "R1" and version == 2:
                try:
                    ga.pins = superseded_pins
                except G.GateRefused as exc:
                    caught_a.append(exc)
            return orig_raise_a(route_id, version)

        with monkeypatch.context() as mp:
            mp.setattr(vsa, "raise_to", hijack_pins_at_raise_a)
            out_rec = ga.reconcile("R1", head_records=(rev_v2,))

        assert raise_calls_a["n"] >= 1
        assert len(caught_a) == 1 and "pin_change_in_flight" in str(caught_a[0]), (
            f"r1at M4A: pin change during reconcile head-stop admission must refuse with "
            f"pin_change_in_flight; caught={caught_a}, pins={ga.pins}"
        )
        assert ga.pins == orig_pins_a
        assert out_rec.applied is True
        assert ga._routes["R1"].top == rev_v2
        assert vsa.highest("R1") == 2

        # Once reconcile finishes, superseding pins succeeds and a fresh v3 revoke signed under
        # the superseded active pins MUST NOT upgrade to top or advance the version store.
        ga.pins = superseded_pins
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm4a-rev-v3",
        )
        pub_a.publish(rev_v3)
        out_v3 = ga._admit_head_stop(rev_v3)
        assert out_v3.applied is False, (
            f"r1at M4A: superseded-pin revoke must be refused after pin change; got {out_v3}"
        )
        assert vsa.highest("R1") == 2, (
            f"r1at M4A: superseded-pin revoke must not advance version store; highest={vsa.highest('R1')}"
        )
        assert ga._routes["R1"].top == rev_v2
    finally:
        _close_if_supported(ga)

    # Part B: direct _admit_head_stop() also holds _policy_op_guard()
    wb = _subdir(tmp_path, "r1at_m4_direct_admit")
    gb, pub_b, head_b, _vpb, _fpb, vsb, _fsb, _vdb, _fdb = _setup_open_r1_r2(wb)
    try:
        orig_pins_b = gb.pins
        rev_v2b = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="atm4b-rev-v2",
        )
        pub_b.publish(rev_v2b)
        head_b.rv["R1"] = 2

        orig_raise_b = vsb.raise_to
        raise_calls_b = {"n": 0}
        caught_b: list[Exception] = []

        def hijack_pins_at_raise_b(route_id, version):
            raise_calls_b["n"] += 1
            if route_id == "R1" and version == 2:
                try:
                    gb.pins = superseded_pins
                except G.GateRefused as exc:
                    caught_b.append(exc)
            return orig_raise_b(route_id, version)

        with monkeypatch.context() as mp:
            mp.setattr(vsb, "raise_to", hijack_pins_at_raise_b)
            out_admit = gb._admit_head_stop(rev_v2b)

        assert raise_calls_b["n"] >= 1
        assert len(caught_b) == 1 and "pin_change_in_flight" in str(caught_b[0]), (
            f"r1at M4B: pin change during direct _admit_head_stop must refuse with "
            f"pin_change_in_flight; caught={caught_b}, pins={gb.pins}"
        )
        assert gb.pins == orig_pins_b
        assert out_admit.applied is True
        assert gb._routes["R1"].top == rev_v2b
    finally:
        _close_if_supported(gb)
