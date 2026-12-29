"""Regression and must-fail tests for core fix round r1al.

One focused test per core-r1al item:
- test_d1_contended_two_key_revoke_no_upgrade_and_legacy_self_proof_fails_closed
- test_d3_landed_proof_loadable_from_either_slot
- test_m1_final_non_io_recheck_and_writer_top_before_pending_pop
- test_m2_mark_restored_lock_free_under_stalled_op_handoff_and_restart
- test_m3_strict_active_key_rule_for_new_clears_and_spare_standin
- test_l4_spent_proof_kind_whitelist_excludes_retire
- test_l5_both_post_raise_stop_lock_timeout_paths_converge
- test_l6_retire_tail_busy_stop_lock_no_global_latch_and_sibling_payable
- test_l2_l3_s13_unified_supersession_oracle_all_entry_points
- test_c4_fork_lock_release_bounded_and_deferred_close
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import threading
import time

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, NOW, SPARE_A, rec, scope, sign
from tests.test_core_r1aj_fixes import (
    _assert_six_exits_open,
    _close_if_supported,
    _submit_while_op_lock_held,
)
from tests.test_core_r1o_fixes import _mk_verifier, _verify
from tests.test_core_r1s_fixes import _setup_open_r1_r2


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# D1 (=S1): delete contended two-key upgrade; legacy self-proof fails closed
# ---------------------------------------------------------------------------


def test_d1_contended_two_key_revoke_no_upgrade_and_legacy_self_proof_fails_closed(
    tmp_path, monkeypatch
):
    """S1:
    1. A two-key revoke admitted while `_op_lock` is busy stays a plain stop (`clears nothing`,
       ever); re-sending answers `already in force` + `clears nothing` (never upgrades); a fresh
       higher two-key record naming the prior stop and fallback hash clears both cleanly.
    2. A legacy fence store whose stop is marked spent solely by a true two-key self-proof fails
       closed on restart (never trusted, pay stays denied after unnamed open + reconcile).
    3. Early pending entry and `_unsaved_two_key_pending_clears` retry are preserved on normal
       uncontended two-key revokes."""
    # Part 1: contended two-key revoke stays a plain stop; fresh higher record clears both.
    w1 = _subdir(tmp_path, "d1_contended")
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(w1)
    try:
        assert not hasattr(g, "_contended_two_key_stops")
        assert not hasattr(g, "_raised_contended_two_key_stops")
        assert not hasattr(G, "_is_true_two_key_revoke_self_proof")
        assert not hasattr(g, "_spent_outcome_for_record")

        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1al-d1-s1")
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1al-d1-rev2",
            cleared=(h1,),
        )
        h_rev2 = G.record_hash(rev_v2)
        pub.publish(rev_v2)

        o1 = _submit_while_op_lock_held(g, rev_v2)
        assert o1.applied is True and o1.persisted is True
        assert "clears nothing" in o1.reason
        assert 2 not in g._routes["R1"].pending_clear

        o2 = g.submit(rev_v2)
        assert o2.applied is True and o2.persisted is True
        assert "already in force" in o2.reason.lower()
        assert "clears nothing" in o2.reason.lower()
        assert 2 not in g._routes["R1"].pending_clear
        assert h_rev2 in g.one_key_hashes("R1")
        assert g.authorize("R1", "pay", amount=1).allow is False

        # Normal uncontended v3 two-key revoke naming (h1, h_rev2) clears both (and preserves
        # `_unsaved_two_key_pending_clears` retry when fence save faults once).
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1al-d1-rev3",
            cleared=(h1, h_rev2),
        )
        pub.publish(rev_v3)
        orig_save = fs.save_route
        monkeypatch.setattr(fs, "save_route", lambda *a, **kw: (_ for _ in ()).throw(OSError(5, "io")))
        o3_fail = g.submit(rev_v3)
        assert o3_fail.applied is True and o3_fail.persisted is False
        assert "STOP NOT SAVED" in o3_fail.reason
        assert ("R1", G.record_hash(rev_v3)) in g._unsaved_two_key_pending_clears
        monkeypatch.setattr(fs, "save_route", orig_save)

        o3_ok = g.submit(rev_v3)
        assert o3_ok.applied is True and o3_ok.persisted is True
        assert ("R1", G.record_hash(rev_v3)) not in g._unsaved_two_key_pending_clears
        head.rv["R1"] = 3
        assert g.reconcile("R1").applied is True
        assert g.complete_clear("R1", 3) is True
        assert h1 not in g.one_key_hashes("R1") and h_rev2 not in g.one_key_hashes("R1")
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        monkeypatch.undo()
        _close_if_supported(g)

    # Part 2 (AMENDMENT-2 item 2): legacy stored true two-key self-proof can NEVER pass after S1;
    # on restart it is demoted back into the active stop list (`fence`, fail-closed) until a fresh
    # two-key record explicitly names its hash (and never bricks sibling routes).
    w2 = _subdir(tmp_path, "d1_legacy_self_proof")
    g_leg, pub_leg, head_leg, vp_leg, fp_leg, _vs_leg, fs_leg, _vd2, _fd2 = _setup_open_r1_r2(w2)
    try:
        true_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1al-d1-legacy-self",
        )
        h_self = G.record_hash(true_rev)
        pub_leg.publish(true_rev)
        assert _submit_while_op_lock_held(g_leg, true_rev).persisted is True
        raw = json.loads(fp_leg.read_text())
        raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_self]
        raw["routes"]["R1"]["spent_proofs"] = {h_self: G._record_to_dict(true_rev)}
        fp_leg.write_text(json.dumps(raw))
    finally:
        _close_if_supported(g_leg)

    g_re = _mk_verifier(
        w2,
        "e1",
        pub_leg,
        head_leg,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp_leg),
        fence_store=G.FenceStore(fp_leg),
    )
    try:
        assert g_re._fence_error is None, (
            f"legacy self-proof must demote back to stop list without bricking store: {g_re._fence_error}"
        )
        assert h_self in g_re.one_key_hashes("R1"), "legacy self-proof MUST return to active stop list"
        assert h_self not in g_re._routes["R1"].spent, "legacy self-proof MUST NOT pass as spent"

        # Unnamed two-key open v3 + reconcile keeps R1 pay DENIED because h_self is back in the stop list.
        v3_open = rec(
            3,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1al-d1-leg-v3",
        )
        pub_leg.publish(v3_open)
        assert g_re.submit(v3_open).applied is True
        head_leg.rv["R1"] = 3
        g_re.reconcile("R1")
        assert h_self in g_re.one_key_hashes("R1")
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        assert g_re.effective_scope("R1") is None
        _assert_six_exits_open(g_re, "R1")

        # Sibling route R2 is not wedged and opens cleanly after its fresh open + reconcile.
        v2_r2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="r1al-d1-leg-r2-v2",
        )
        pub_leg.publish(v2_r2)
        assert g_re.submit(v2_r2).applied is True
        head_leg.rv["R2"] = 2
        assert g_re.reconcile("R2").applied is True
        assert g_re.authorize("R2", "pay", amount=1).allow is True

        # Fresh higher two-key record explicitly naming h_self clears it and reopens R1 cleanly.
        v4_open = rec(
            4,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="r1al-d1-leg-v4",
            cleared=(h_self,),
        )
        pub_leg.publish(v4_open)
        out_v4 = g_re.submit(v4_open)
        assert out_v4.applied is True and out_v4.persisted is True, f"naming clear failed: {out_v4}"
        assert h_self not in g_re.one_key_hashes("R1")
        assert h_self in g_re._routes["R1"].spent
        head_leg.rv["R1"] = 4
        assert g_re.reconcile("R1").applied is True
        assert g_re.authorize("R1", "pay", amount=1).allow is True
        reloaded_r1 = g_re._fence_store.load_all()["R1"]
        assert h_self not in reloaded_r1[0] and h_self in reloaded_r1[1]
        assert reloaded_r1[3][h_self] == v4_open
    finally:
        _close_if_supported(g_re)


# ---------------------------------------------------------------------------
# D3: landed proof loadable from either slot (retired_proofs or retired_proofs_prev)
# ---------------------------------------------------------------------------


def test_d3_landed_proof_loadable_from_either_slot(tmp_path, monkeypatch):
    """C3: for every route whose retired floor F > 0 is on disk in VersionStore, a two-key
    retire record of version F is loadable from FenceStore (`retired_proofs` or
    `retired_proofs_prev`) both mid-fault during a higher retirement and across rollback/restart."""
    work = _subdir(tmp_path, "d3")
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(work)
    try:
        p1 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1al-d3-p1")
        pub.publish(p1)
        assert g.retire_route(p1).applied is True
        assert vs.retired_floor("R2") == 2
        assert fs.load_retired_proofs().get("R2") == p1

        # Reopen R2 at v3, then attempt higher retirement v4 whose VersionStore write fails.
        open_v3 = rec(3, "open", scope(routes=("R2",), limit=50), keys=(KEY_A, KEY_B), route="R2", rid="r1al-d3-o3")
        pub.publish(open_v3)
        assert g.submit(open_v3).applied is True
        head.rv["R2"] = 3
        assert g.reconcile("R2").applied is True

        p2 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1al-d3-p2")
        pub.publish(p2)

        mid_state: dict[str, object] = {}

        def fail_retire_floor(_route_id, _ver):
            # Mid-flight after save_retired_proof(p2): landed floor is still 2, and p1 MUST be
            # loadable from retired_proofs_prev while p2 sits in primary retired_proofs.
            mid_state["floor"] = vs.retired_floor("R2")
            mid_state["primary"] = fs.load_retired_proofs().get("R2")
            mid_state["prev"] = fs.load_retired_proofs_prev().get("R2")
            raise G.GateRefused("simulated version store write fault")

        with monkeypatch.context() as mp:
            mp.setattr(vs, "retire_head_floor", fail_retire_floor)
            out_fail = g.retire_route(p2)
        assert out_fail.applied is False
        assert mid_state["floor"] == 2
        assert mid_state["primary"] == p2
        assert mid_state["prev"] == p1, "landed proof p1 must be loadable from retired_proofs_prev mid-fault"

        # After rollback: landed floor is still 2, and p1 is restored to primary retired_proofs.
        assert vs.retired_floor("R2") == 2
        slots_after = (fs.load_retired_proofs().get("R2"), fs.load_retired_proofs_prev().get("R2"))
        assert any(r is not None and r.version == 2 and r == p1 for r in slots_after)
    finally:
        _close_if_supported(g)

    # Across restart: landed floor 2 still has its loadable proof of version 2.
    vs2 = G.VersionStore(vp)
    fs2 = G.FenceStore(fp)
    try:
        assert vs2.retired_floor("R2") == 2
        slots_restart = (fs2.load_retired_proofs().get("R2"), fs2.load_retired_proofs_prev().get("R2"))
        assert any(r is not None and r.version == 2 and r == p1 for r in slots_restart)
    finally:
        _close_if_supported(vs2)
        _close_if_supported(fs2)


# ---------------------------------------------------------------------------
# M1: final non-I/O re-check in _effective_scope and authorize + ordering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stop_kind", ["two_key_revoke", "narrower_open", "retire", "mark_restored"])
def test_m1_final_non_io_recheck_and_writer_top_before_pending_pop(tmp_path, monkeypatch, stop_kind):
    """M1 (MUST FAIL on r1ak):
    1. Stalling `authorize('R1', 'pay', 50)` inside `_effective_scope` (at its 2nd
       `public.highest_version('R1')` call) while a stop (`two_key_revoke`, `narrower_open`,
       `retire`, or `mark_restored`) completes MUST cause the released `authorize()` to deny.
    2. Stalling `authorize('R1', 'pay', 50)` AFTER `_effective_scope` returns and BEFORE
       `authorize()`'s final allow return MUST also deny.
    3. `_memory_denial` runs with zero `os.lstat` calls.
    4. Writer ordering: `_two_key_revoke` installs `state.top` BEFORE popping `_pending_stops`."""
    # Part 1: stall inside _effective_scope at 2nd public.highest_version("R1")
    g, pub, head, _vp, _fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, f"m1-{stop_kind}"))
    try:
        assert g.authorize("R1", "pay", amount=50).allow is True
        orig_hv = pub.highest_version
        hv_calls = {"n": 0}
        entered = threading.Event()
        release = threading.Event()

        def stall_second_hv(route_id):
            res = orig_hv(route_id)
            if (
                threading.current_thread().name.startswith("m1-auth")
                and route_id == "R1"
            ):
                hv_calls["n"] += 1
                if hv_calls["n"] == 2 and not entered.is_set():
                    entered.set()
                    release.wait(timeout=10.0)
            return res

        with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="m1-auth") as pool:
            mp.setattr(pub, "highest_version", stall_second_hv)
            fut = pool.submit(g.authorize, "R1", "pay", 50)
            try:
                assert entered.wait(timeout=5.0), "authorize never reached 2nd highest_version in _effective_scope"
                if stop_kind == "two_key_revoke":
                    rev = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="m1-rev2")
                    pub.publish(rev)
                    assert g.submit(rev).applied is True
                elif stop_kind == "narrower_open":
                    nar_open = rec(
                        2,
                        "open",
                        scope(routes=("R1",), acts=("hold", "pay"), limit=10),
                        keys=(KEY_A, KEY_B),
                        route="R1",
                        rid="m1-nar2",
                    )
                    pub.publish(nar_open)
                    assert g.submit(nar_open).applied is True
                    head.rv["R1"] = 2
                elif stop_kind == "retire":
                    ret = rec(2, "retire", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="m1-ret2")
                    pub.publish(ret)
                    assert g.retire_route(ret).applied is True
                else:
                    g.mark_restored("R1")
            finally:
                release.set()
            dec = fut.result(timeout=5.0)

        assert dec.allow is False, f"M1 failed for {stop_kind}: stale authorize allowed after stop ({dec})"
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)

    # Part 2 & 3 & 4 (run once under two_key_revoke): post-_effective_scope allow return check,
    # pure-memory _memory_denial (zero lstat), and K-8 two-pause-point writer-order test
    # (Pause Point 1: before `state.top = record`; Pause Point 2: between `state.top = record`
    # and `_pending_stops.pop`).
    if stop_kind == "two_key_revoke":
        g2, pub2, _h2, _vp2, _fp2, _vs2, _fs2, _vd2, _fd2 = _setup_open_r1_r2(_subdir(tmp_path, "m1-post-scope"))
        try:
            orig_eff = g2._effective_scope
            after_scope = threading.Event()
            resume_auth = threading.Event()

            def wrapped_eff(*args, **kwargs):
                sc = orig_eff(*args, **kwargs)
                if threading.current_thread().name.startswith("m1-auth2") and sc is not None:
                    after_scope.set()
                    resume_auth.wait(timeout=10.0)
                return sc

            rev2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="m1-post-rev2")
            with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="m1-auth2") as pool:
                mp.setattr(g2, "_effective_scope", wrapped_eff)
                fut2 = pool.submit(g2.authorize, "R1", "pay", 50)
                try:
                    assert after_scope.wait(timeout=5.0), (
                        "authorize must capture an open scope before v2 is published"
                    )
                    pub2.publish(rev2)
                    assert g2.submit(rev2).applied is True
                finally:
                    resume_auth.set()
                dec2 = fut2.result(timeout=5.0)
            assert dec2.allow is False, f"authorize final allow re-check must deny: {dec2}"

            # Verify _memory_denial executes zero os.lstat calls
            lstat_calls: list[str] = []
            orig_lstat = G.os.lstat
            with monkeypatch.context() as mp:
                mp.setattr(G.os, "lstat", lambda p, *a, **kw: (lstat_calls.append(str(p)), orig_lstat(p, *a, **kw))[1])
                assert g2._memory_denial("R1") is not None
                assert g2._memory_denial("R2") is None
            assert lstat_calls == [], f"_memory_denial must do zero os.lstat I/O: {lstat_calls}"
        finally:
            _close_if_supported(g2)

        # Part 4 (K-8): two explicit pause points on a `_two_key_revoke` writer thread:
        # - Pause Point 1 (BEFORE `state.top = record`): writer holds early `_pending_stops` entry
        #   while `state.top` is still v1 open; concurrent `authorize()` MUST deny via pending entry.
        # - Pause Point 2 (BETWEEN `state.top = record` and `_pending_stops.pop`): `state.top` is
        #   ALREADY the v2 revoke while `_pending_stops` still holds the entry; concurrent
        #   `authorize()` MUST deny (and right after `super().pop`, still denies via `state.top`).
        g3, pub3, _h3, _vp3, _fp3, vs3, _fs3, _vd3, _fd3 = _setup_open_r1_r2(_subdir(tmp_path, "m1-k8-two-pause"))
        try:
            assert g3.authorize("R1", "pay", amount=50).allow is True
            rev3 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="m1-k8-rev2")
            h_rev3 = G.record_hash(rev3)
            pub3.publish(rev3)

            p1_reached = threading.Event()
            p1_release = threading.Event()
            p2_before_pop_reached = threading.Event()
            p2_before_pop_release = threading.Event()
            p2_after_pop_reached = threading.Event()
            p2_after_pop_release = threading.Event()
            pop_observations: list[bool] = []

            orig_raise_to = vs3.raise_to

            def pause_before_top(route_id, ver):
                orig_raise_to(route_id, ver)
                if route_id == "R1" and ver == 2 and not p1_reached.is_set():
                    p1_reached.set()
                    p1_release.wait(timeout=10.0)

            class _TwoPausePendingDict(dict):
                def pop(self, k, *args):
                    st_r1 = g3._routes.get("R1")
                    if k == ("R1", h_rev3) and st_r1 is not None:
                        pop_observations.append(
                            st_r1.top is rev3 and st_r1.top.kind == "revoke" and st_r1.top.version == 2
                        )
                        p2_before_pop_reached.set()
                        p2_before_pop_release.wait(timeout=10.0)
                        res = super().pop(k, *args)
                        p2_after_pop_reached.set()
                        p2_after_pop_release.wait(timeout=10.0)
                        return res
                    return super().pop(k, *args)

            g3._pending_stops = _TwoPausePendingDict(g3._pending_stops)

            with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="m1-k8-writer") as pool:
                mp.setattr(vs3, "raise_to", pause_before_top)
                wf = pool.submit(g3.submit, rev3)
                try:
                    # Pause Point 1: BEFORE `state.top = record` -> denies via `_pending_stops`
                    assert p1_reached.wait(timeout=5.0), "writer never reached Pause Point 1 (before state.top)"
                    assert g3._routes["R1"].top.version == 1
                    assert ("R1", h_rev3) in g3._pending_stops
                    dec_p1 = g3.authorize("R1", "pay", amount=50)
                    assert dec_p1.allow is False, f"Pause Point 1 must deny via pending entry: {dec_p1}"
                    assert "pending" in dec_p1.reason.lower(), f"expected pending denial at Pause Point 1: {dec_p1}"
                    assert g3.effective_scope("R1") is None
                    p1_release.set()

                    # Pause Point 2: BETWEEN `state.top = record` and `_pending_stops.pop`
                    assert p2_before_pop_reached.wait(timeout=5.0), (
                        "writer never reached Pause Point 2 (between state.top and _pending_stops.pop)"
                    )
                    assert g3._routes["R1"].top is rev3 and g3._routes["R1"].top.kind == "revoke"
                    assert ("R1", h_rev3) in g3._pending_stops
                    dec_p2_pre = g3.authorize("R1", "pay", amount=50)
                    assert dec_p2_pre.allow is False, f"Pause Point 2 (pre-pop) must deny: {dec_p2_pre}"
                    assert g3.effective_scope("R1") is None
                    p2_before_pop_release.set()

                    # Immediately AFTER `_pending_stops.pop` (while writer still holds `_stop_lock`)
                    assert p2_after_pop_reached.wait(timeout=5.0)
                    assert ("R1", h_rev3) not in g3._pending_stops
                    assert g3._routes["R1"].top is rev3
                    dec_p2_post = g3.authorize("R1", "pay", amount=50)
                    assert dec_p2_post.allow is False, f"Pause Point 2 (post-pop) must deny via top: {dec_p2_post}"
                    assert g3.effective_scope("R1") is None
                finally:
                    p1_release.set()
                    p2_before_pop_release.set()
                    p2_after_pop_release.set()
                w_out = wf.result(timeout=5.0)

            assert w_out.applied is True and w_out.persisted is True, f"writer failed: {w_out}"
            assert pop_observations == [True], (
                f"writer MUST set state.top before popping _pending_stops; observed={pop_observations}"
            )
            _assert_six_exits_open(g3, "R1")
        finally:
            _close_if_supported(g3)


# ---------------------------------------------------------------------------
# M2: lock-free mark_restored under stalled op, handoff, and restart
# ---------------------------------------------------------------------------


def test_m2_mark_restored_lock_free_under_stalled_op_handoff_and_restart(tmp_path, monkeypatch):
    """M2 (MUST FAIL on r1ak):
    1. While `reconcile(None)` is stalled in `head.read` (holding `_op_lock`), `mark_restored(None)`
       and `mark_restored('R1')` return immediately without raising, freeze value acts at once,
       and cause the stalled reconcile to refuse at final commit.
    2. When `_stop_lock` is held, `mark_restored('R1')` keeps the freeze via lock-free
       `_restore_pending_routes` / `_restore_pending_marks`; a subsequent `reconcile('R1')` folds
       pre-existing marks at its initial fold point, refuses if a newer mark arrives mid-reconcile
       (never erasing the later mark), and unfreezes only on a clean reconcile.
    3. `_recover_mark_owner` is removed; restart keeps routes frozen until `reconcile()`."""
    work = _subdir(tmp_path, "m2")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(work)
    try:
        assert not hasattr(g, "_recover_mark_owner"), "_recover_mark_owner bypass must be removed"
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        # Part 1: mark_restored under stalled reconcile (holding _op_lock)
        orig_read = head.read
        in_read = threading.Event()
        rel_read = threading.Event()

        def stalled_read():
            if threading.current_thread().name.startswith("m2-rec") and not in_read.is_set():
                in_read.set()
                rel_read.wait(timeout=10.0)
            return orig_read()

        with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="m2-rec") as pool:
            mp.setattr(head, "read", stalled_read)
            fut = pool.submit(g.reconcile, None)
            try:
                assert in_read.wait(timeout=5.0)
                t0 = time.monotonic()
                g.mark_restored(None)
                elapsed = time.monotonic() - t0
                assert elapsed < 0.25, f"mark_restored stalled behind _op_lock ({elapsed:.3f}s)"
                assert g.authorize("R1", "pay", amount=1).allow is False
                assert g.authorize("R2", "pay", amount=1).allow is False
                _assert_six_exits_open(g, "R1")
                _assert_six_exits_open(g, "R2")
            finally:
                rel_read.set()
            out_rec = fut.result(timeout=5.0)

        assert out_rec.applied is False, f"stalled reconcile must refuse after mark_restored: {out_rec}"
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert g.authorize("R2", "pay", amount=1).allow is False
        assert g.reconcile(None).applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        # Part 2: handoff when _stop_lock is busy + newer mark mid-reconcile never erased
        with monkeypatch.context() as mp:
            mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
            assert g._stop_lock.acquire(timeout=1.0)
            try:
                g.mark_restored("R1")
                assert "R1" in g._restore_pending_routes
                assert g._route_needs_reconcile("R1") is True
                assert g.authorize("R1", "pay", amount=1).allow is False
                assert g.authorize("R2", "pay", amount=1).allow is True
            finally:
                g._stop_lock.release()

        # Start reconcile('R1') (folds pre-existing R1 mark at start), then inject a NEWER mark
        # while reconcile is paused in head.read -> final commit must refuse and keep R1 frozen!
        in_read2 = threading.Event()
        rel_read2 = threading.Event()

        def pause_for_later_mark():
            if threading.current_thread().name.startswith("m2-handoff") and not in_read2.is_set():
                in_read2.set()
                rel_read2.wait(timeout=10.0)
            return orig_read()

        with monkeypatch.context() as mp, ThreadPoolExecutor(1, thread_name_prefix="m2-handoff") as pool:
            mp.setattr(head, "read", pause_for_later_mark)
            fut2 = pool.submit(g.reconcile, "R1")
            try:
                assert in_read2.wait(timeout=5.0)
                # Initial fold consumed the earlier pending mark; now arrive a newer mark!
                assert "R1" not in g._restore_pending_routes
                g.mark_restored("R1")
            finally:
                rel_read2.set()
            out_rec2 = fut2.result(timeout=5.0)

        assert out_rec2.applied is False, f"newer mark during reconcile must not be erased: {out_rec2}"
        assert g._route_needs_reconcile("R1") is True
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True
    finally:
        _close_if_supported(g)

    # Part 3: restart stays frozen until fresh reconcile()
    g_re = _mk_verifier(
        work,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        assert g_re._route_needs_reconcile("R1") is True
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)


# ---------------------------------------------------------------------------
# M3: strict active-key rule for NEW clears + eligible spare stand-in
# ---------------------------------------------------------------------------


def test_m3_strict_active_key_rule_for_new_clears_and_spare_standin(tmp_path):
    """M3: NEW clears strictly require two distinct ACTIVE confirmed gate keys A+B (retired or
    unconfirmed rejected; eligible spare may stand in for its slot), while historical spent proofs
    re-verify on reload via `admitted_two_key_slot_of` + explicit naming + own-node readback."""
    work = _subdir(tmp_path, "m3")
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(work)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="m3-s1")
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        # Swap pins: KEY_A retired (in retired_a), SPARE_A active for slot A, KEY_B active for slot B
        rotated_pins = G.Pins(
            key_a="pub-a-new",
            key_b=KEY_B,
            spare_a=SPARE_A,
            retired_a=frozenset({KEY_A}),
        )
        g.pins = rotated_pins

        # 1. Retired KEY_A + KEY_B MUST be refused for a new clearing open
        open_retired = rec(
            2,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="m3-open-ret",
            cleared=(h1,),
        )
        pub.publish(open_retired)
        out_ret = g.submit(open_retired)
        assert out_ret.applied is False, f"retired key must not sign a new clear: {out_ret}"
        assert h1 in g.one_key_hashes("R1")

        # 2. Unconfirmed SPARE_A + KEY_B MUST be refused for a new clear
        g.pins = G.Pins(
            key_a="pub-a-new",
            key_b=KEY_B,
            spare_a=SPARE_A,
            retired_a=frozenset({KEY_A}),
            unconfirmed=frozenset({SPARE_A}),
        )
        open_spare = rec(
            2,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(SPARE_A, KEY_B),
            route="R1",
            rid="m3-open-spare",
            cleared=(h1,),
        )
        pub.publish(open_spare)
        assert g.submit(open_spare).applied is False

        # 3. Confirmed eligible SPARE_A + KEY_B stands in for slot A and clears h1 cleanly
        g.pins = rotated_pins
        out_ok = g.submit(open_spare)
        assert out_ok.applied is True and out_ok.persisted is True, f"eligible spare must work: {out_ok}"
        assert h1 not in g.one_key_hashes("R1")
        head.rv["R1"] = 2
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True
    finally:
        _close_if_supported(g)

    # 4. After SPARE_A is later retired into retired_a, historical spent proof still re-verifies on reload
    g2 = G.GateVerifier(
        pins=G.Pins(
            key_a="pub-a-new",
            key_b=KEY_B,
            retired_a=frozenset({KEY_A, SPARE_A}),
        ),
        verify=_verify,
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
        head=head,
        public_records=pub,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
        known_routes=("R1", "R2"),
    )
    try:
        assert g2._fence_error is None, f"historical spent proof under retired_a should reload cleanly: {g2._fence_error}"
        assert h1 in g2._routes["R1"].spent
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# L4: spent proof kind whitelist excludes retire (and narrow)
# ---------------------------------------------------------------------------


def test_l4_spent_proof_kind_whitelist_excludes_retire(tmp_path):
    """L4 (MUST FAIL on r1ak): `_is_valid_spent_proof_record` accepts ONLY `open`, `widen`,
    `renew`, and `revoke` explicitly naming `digest`; a two-key `retire` (or `narrow`) naming
    `digest` is rejected both by the predicate and on FenceStore reload."""
    v1 = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="l4-v1")
    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="l4-s1", base=v1)
    h1 = G.record_hash(s1)

    for ok_kind in ("open", "widen", "renew", "revoke"):
        sc = scope(routes=("R1",), acts=()) if ok_kind == "revoke" else scope(routes=("R1",), limit=50)
        r = rec(2, ok_kind, sc, keys=(KEY_A, KEY_B), route="R1", rid=f"l4-ok-{ok_kind}", cleared=(h1,))
        assert G._is_valid_spent_proof_record("R1", h1, r) is True, f"{ok_kind} naming h1 must be accepted"

    ret_naming = rec(
        2, "retire", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="l4-ret-naming", cleared=(h1,)
    )
    assert G._is_valid_spent_proof_record("R1", h1, ret_naming) is False, "retire must be excluded from spent proofs"

    nar_naming = rec(
        2,
        "narrow",
        scope(routes=("R1",), acts=("pay",), limit=20),
        keys=(KEY_A,),
        route="R1",
        rid="l4-nar-naming",
        base=v1,
        cleared=(h1,),
    )
    assert G._is_valid_spent_proof_record("R1", h1, nar_naming) is False

    # End-to-end reload check: injected retire spent proof must fail closed on restart
    work = _subdir(tmp_path, "l4_reload")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(work)
    try:
        assert g.submit(s1).persisted is True
        pub.publish(ret_naming)
        raw = json.loads(fp.read_text())
        raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h1]
        raw["routes"]["R1"]["spent_proofs"] = {h1: G._record_to_dict(ret_naming)}
        fp.write_text(json.dumps(raw))
    finally:
        _close_if_supported(g)

    g2 = _mk_verifier(
        work,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        assert g2._fence_error is not None, "reload must reject retire record as spent proof"
        v3 = rec(3, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="l4-v3")
        pub.publish(v3)
        g2.submit(v3)
        head.rv["R1"] = 3
        assert g2.reconcile("R1").applied is False
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R1")
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# L5: BOTH post-raise _stop_lock timeout paths in _submit_locked converge
# ---------------------------------------------------------------------------


def test_l5_both_post_raise_stop_lock_timeout_paths_converge(tmp_path, monkeypatch):
    """L5 + K-7 (MUST FAIL on r1ak): after `versions.raise_to` succeeds, `submit()` NEVER returns
    `applied=False` on EITHER post-raise `_stop_lock` timeout path:
    Path 1 (1st `_stop_lock` timeout after `versions.raise_to`): returns `applied=True,
    persisted=False` with `retry submit()` (never `applied=False`); route stays fail-closed
    (`state.top` still v1, named stop still active in fence, pay denied), refuses a different
    same-version record as replay, and converges on exact retry of the same record (clearing the
    named stop and installing `state.top`).
    Path 2 (2nd `_stop_lock` timeout after `persist_snap` with `prune_candidates`): region 1
    already installed `state.top`, returns `applied=True` cleanly without wedging the route."""
    # --- Path 1: 1st _stop_lock acquire timeout after versions.raise_to ---
    g1, pub1, head1, _vp1, _fp1, vs1, _fs1, _vd1, _fd1 = _setup_open_r1_r2(_subdir(tmp_path, "l5_p1"))
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="l5-p1-s1")
        h1 = G.record_hash(s1)
        assert g1.submit(s1).persisted is True

        open_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="l5-p1-v2",
            cleared=(h1,),
        )
        open_v2_other = rec(
            2, "open", scope(routes=("R1",), limit=90), keys=(KEY_A, KEY_B), route="R1", rid="l5-p1-v2-other"
        )
        pub1.publish(open_v2)

        held = threading.Event()
        rel = threading.Event()

        def lock_holder():
            g1._stop_lock.acquire()
            held.set()
            rel.wait(timeout=10.0)
            g1._stop_lock.release()

        th = threading.Thread(target=lock_holder, daemon=True)
        orig_rj = g1._read_verified_journal_stops

        def stall_first_stop_lock(route_id=None):
            res = orig_rj(route_id)
            if route_id == "R1" and not held.is_set():
                th.start()
                assert held.wait(timeout=5.0)
            return res

        with monkeypatch.context() as mp:
            mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
            mp.setattr(g1, "_read_verified_journal_stops", stall_first_stop_lock)
            try:
                out_timeout = g1.submit(open_v2)
            finally:
                rel.set()
                if th.is_alive():
                    th.join(timeout=5.0)

        assert out_timeout.applied is True and out_timeout.persisted is False, (
            f"K-7: Path 1 MUST NEVER return applied=False after raise_to succeeded; got {out_timeout}"
        )
        assert "retry submit()" in out_timeout.reason
        assert vs1.highest("R1") == 2
        assert g1._routes["R1"].top.version == 1
        assert h1 in g1.one_key_hashes("R1"), "named stop must remain active until retry completes"
        assert g1.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g1, "R1")

        # Different same-version record MUST still be refused as replay
        pub1.publish(open_v2_other)
        out_other = g1.submit(open_v2_other)
        assert out_other.applied is False and "replay" in out_other.reason.lower()

        # Re-publish exact open_v2 and retry -> MUST converge cleanly and clear h1!
        pub1.publish(open_v2)
        out_retry = g1.submit(open_v2)
        assert out_retry.applied is True and out_retry.persisted is True, f"Path 1 exact retry failed: {out_retry}"
        assert g1._routes["R1"].top == open_v2
        assert h1 not in g1.one_key_hashes("R1"), "named stop must be cleared on exact retry"
        head1.rv["R1"] = 2
        assert g1.authorize("R1", "pay", amount=50).allow is True
    finally:
        _close_if_supported(g1)

    # --- Path 2: 2nd _stop_lock acquire timeout after persist_snap with prune_candidates ---
    g2, pub2, head2, _vp2, _fp2, _vs2, fs2, _vd2, _fd2 = _setup_open_r1_r2(_subdir(tmp_path, "l5_p2"))
    try:
        # Create a two-key revoke v2 with pending_clear[2] whose named stop was never locally fenced
        # so open_v3 will have prune_candidates == {2} and enter the 2nd _stop_lock region.
        ghost_hash = "0x" + "ab" * 32
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="l5-p2-rev2",
            cleared=(ghost_hash,),
        )
        pub2.publish(rev_v2)
        assert g2.submit(rev_v2).persisted is True
        assert 2 in g2._routes["R1"].pending_clear

        open_v3 = rec(3, "open", scope(routes=("R1",), limit=75), keys=(KEY_A, KEY_B), route="R1", rid="l5-p2-open3")
        pub2.publish(open_v3)

        held2 = threading.Event()
        rel2 = threading.Event()

        def lock_holder2():
            g2._stop_lock.acquire()
            held2.set()
            rel2.wait(timeout=10.0)
            g2._stop_lock.release()

        th2 = threading.Thread(target=lock_holder2, daemon=True)
        orig_persist = g2._persist_fence_snapshot_with_prune

        def stall_second_stop_lock(*args, **kwargs):
            res = orig_persist(*args, **kwargs)
            if not held2.is_set():
                th2.start()
                assert held2.wait(timeout=5.0)
            return res

        with monkeypatch.context() as mp:
            mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
            mp.setattr(g2, "_persist_fence_snapshot_with_prune", stall_second_stop_lock)
            try:
                out_p2 = g2.submit(open_v3)
            finally:
                rel2.set()
                if th2.is_alive():
                    th2.join(timeout=5.0)

        assert out_p2.applied is True and out_p2.persisted is True, (
            f"Path 2 must succeed cleanly since region 1 already installed top: {out_p2}"
        )
        assert g2._routes["R1"].top == open_v3
        assert 2 not in fs2.load_all()["R1"][2], "disk pending_clear[2] was pruned"
        head2.rv["R1"] = 3
        assert g2.authorize("R1", "pay", amount=50).allow is True
        assert g2.reconcile("R1").applied is True
        assert g2.authorize("R1", "pay", amount=50).allow is True
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# L6: retire tail busy _stop_lock must not latch global _fence_error
# ---------------------------------------------------------------------------


def test_l6_retire_tail_busy_stop_lock_no_global_latch_and_sibling_payable(tmp_path, monkeypatch):
    """L6 (MUST FAIL on r1ak): when `_stop_lock` is busy at the post-landing tail of
    `retire_route('R2')`, it MUST NOT latch global `_fence_error`, MUST keep sibling route
    `'R1'` payable, MUST return `Outcome(False, ... 'retry retire_route()', persisted=False)`,
    and exact retry `retire_route(ret_r2)` MUST converge idempotently."""
    g, pub, head, _vp, _fp, vs, _fs, _vd, _fd = _setup_open_r1_r2(_subdir(tmp_path, "l6"))
    try:
        assert g.authorize("R1", "pay", amount=1).allow is True
        ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="l6-ret-r2")
        pub.publish(ret_r2)

        held = threading.Event()
        rel = threading.Event()

        def hold_stop_lock():
            g._stop_lock.acquire()
            held.set()
            rel.wait(timeout=10.0)
            g._stop_lock.release()

        th = threading.Thread(target=hold_stop_lock, daemon=True)
        orig_ret_floor = vs.retire_head_floor

        def retire_then_stall_tail(route_id, ver):
            orig_ret_floor(route_id, ver)
            if route_id == "R2" and not held.is_set():
                th.start()
                assert held.wait(timeout=5.0)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
            mp.setattr(vs, "retire_head_floor", retire_then_stall_tail)
            try:
                out_tail = g.retire_route(ret_r2)
            finally:
                rel.set()
                if th.is_alive():
                    th.join(timeout=5.0)

        assert out_tail.applied is False and out_tail.persisted is False
        assert "in-memory finish skipped (stop lock busy)" in out_tail.reason
        assert "retry retire_route()" in out_tail.reason
        assert g._fence_error is None, f"busy tail stop lock MUST NOT latch global _fence_error: {g._fence_error}"

        # Drop retired R2 from head normally so r1q M-1 anti-downgrade (1 < 2) does not reject the head
        head.rv.pop("R2", None)
        head.fh.pop("R2", None)

        # Sibling route R1 MUST stay payable!
        assert g.authorize("R1", "pay", amount=1).allow is True, "sibling R1 must stay payable"
        # Retired route R2 MUST fail closed for pay while 6 exits stay open
        assert g.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R2")

        # Exact retry finishes in-memory state idempotently
        out_retry = g.retire_route(ret_r2)
        assert out_retry.applied is True, f"idempotent retire_route retry failed: {out_retry}"
        assert g._routes["R2"].top == ret_r2
        assert g.authorize("R1", "pay", amount=1).allow is True
        assert g.authorize("R2", "pay", amount=1).allow is False
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# L2 / L3 / S13: unified supersession oracle across ALL entry points
# ---------------------------------------------------------------------------


def test_l2_l3_s13_unified_supersession_oracle_all_entry_points(tmp_path):
    """L2/L3/S13 (MUST FAIL on r1ak): a two-key revoke in `state.history` superseded by a higher
    different top (or cleared by name into `state.spent`) answers `Outcome(False, 'superseded by
    two-key record version N: not in force; ...')` across normal submit, contended submit, and
    head reconciliation, and is never re-applied."""
    work = _subdir(tmp_path, "l2_l3_s13")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(work)
    try:
        # 1. Normal two-key revoke v2 on R1 -> while still top, re-send is idempotent & pay denied
        rev_v2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="s13-r1-rev2")
        pub.publish(rev_v2)
        assert g.submit(rev_v2).applied is True
        assert g.authorize("R1", "pay", amount=1).allow is False

        o_still = g.submit(rev_v2)
        assert o_still.applied is True and "already in force" in o_still.reason.lower()
        assert g.authorize("R1", "pay", amount=1).allow is False

        # 2. Superseded by two-key open v3 -> pay opens
        open_v3 = rec(3, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="s13-r1-open3")
        pub.publish(open_v3)
        assert g.submit(open_v3).applied is True
        head.rv["R1"] = 3
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True

        # Entry point A: normal submit(rev_v2)
        out_normal = g.submit(rev_v2)
        assert out_normal.applied is False
        assert "superseded by two-key record version 3: not in force" in out_normal.reason
        assert "already in force" not in out_normal.reason.lower()
        assert "one-key record" not in out_normal.reason.lower()
        assert g.authorize("R1", "pay", amount=1).allow is True

        # Entry point B: contended submit(rev_v2) while _op_lock is held
        out_cont = _submit_while_op_lock_held(g, rev_v2)
        assert out_cont.applied is False
        assert "superseded by two-key record version 3: not in force" in out_cont.reason
        assert g.authorize("R1", "pay", amount=1).allow is True

        # Entry point C: head reconciliation _admit_head_stop(rev_v2)
        out_head = g._admit_head_stop(rev_v2)
        assert out_head.applied is False
        assert "superseded by two-key record version 3: not in force" in out_head.reason
        assert g.authorize("R1", "pay", amount=1).allow is True

        # 3. Contended two-key revoke on R2 cleared by name into state.spent by open v3
        rev_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="s13-r2-rev2")
        h_r2 = G.record_hash(rev_r2)
        pub.publish(rev_r2)
        assert _submit_while_op_lock_held(g, rev_r2).persisted is True

        open_r2_v3 = rec(
            3,
            "open",
            scope(routes=("R2",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="s13-r2-open3",
            cleared=(h_r2,),
        )
        pub.publish(open_r2_v3)
        assert g.submit(open_r2_v3).applied is True
        head.rv["R2"] = 3
        assert g.reconcile("R2").applied is True
        assert g.authorize("R2", "pay", amount=1).allow is True

        for out_spent in (
            g.submit(rev_r2),
            _submit_while_op_lock_held(g, rev_r2),
            g._admit_head_stop(rev_r2),
        ):
            assert out_spent.applied is False and out_spent.already_spent is True
            assert "superseded by two-key record version 3: not in force" in out_spent.reason
            assert "one-key record" not in out_spent.reason.lower()
            assert g.authorize("R2", "pay", amount=1).allow is True
    finally:
        _close_if_supported(g)

    # After restart: cleared contended rev_r2 still answers with the unified supersession oracle
    g2 = _mk_verifier(
        work,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        out_after = g2.submit(rev_r2)
        assert out_after.applied is False and out_after.already_spent is True
        assert "superseded by two-key record version 3: not in force" in out_after.reason
        assert "one-key record" not in out_after.reason.lower()
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# C4: _store_file_lock release bounds _FORK_LOCK wait via deferred close
# ---------------------------------------------------------------------------


def test_c4_fork_lock_release_bounded_and_deferred_close(tmp_path):
    """C4 (MUST FAIL on r1ak): exiting `_store_file_lock` while another thread holds `_FORK_LOCK`
    MUST NOT hang unboundedly; it releases the flock immediately, defers `os.close(fd)` into
    `_DEFERRED_TRANSIENT_LOCK_FDS` within the timeout, and drains/closes it cleanly on the next
    `_FORK_LOCK` entry once `_FORK_LOCK` is released."""
    target = _subdir(tmp_path, "c4") / "store.json"
    lock_file = target.parent / f".{target.name}.lock"

    held = threading.Event()
    rel = threading.Event()

    def hold_fork_lock():
        with G._FORK_LOCK:
            held.set()
            rel.wait(timeout=10.0)

    th = threading.Thread(target=hold_fork_lock, daemon=True)
    try:
        t0 = 0.0
        with G._store_file_lock(target, timeout=0.12):
            th.start()
            assert held.wait(timeout=5.0), "helper thread failed to acquire _FORK_LOCK"
            t0 = time.monotonic()
        elapsed = time.monotonic() - t0

        assert elapsed < 0.60, f"_store_file_lock release hung unboundedly on _FORK_LOCK ({elapsed:.3f}s)"
        assert len(G._DEFERRED_TRANSIENT_LOCK_FDS) >= 1, (
            "timed-out fd close must be recorded in _DEFERRED_TRANSIENT_LOCK_FDS"
        )

        # Verify LOCK_UN already ran before deferred close (a fresh non-blocking flock succeeds!)
        probe_fd = os.open(str(lock_file), os.O_RDWR)
        try:
            fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
        finally:
            os.close(probe_fd)
    finally:
        rel.set()
        if th.is_alive():
            th.join(timeout=5.0)

    # Next _store_file_lock acquisition drains and closes all deferred transient fds cleanly
    with G._store_file_lock(target, timeout=0.25):
        pass
    assert len(G._DEFERRED_TRANSIENT_LOCK_FDS) == 0, (
        f"deferred transient lock fds were not drained: {G._DEFERRED_TRANSIENT_LOCK_FDS}"
    )
