"""Must-fail regression tests for core fix round r1au (U1..U3 + R1 Low 1; U4 + R1 Low 2 fixed in test_core_r1at_fixes.py).

One dedicated must-fail test per r1au code fix:
- U1: test_mustfail_r1au_u1_direct_fencestore_authority_check_requires_commit_guard_and_enforces_mutual_exclusion
- U2: test_mustfail_r1au_u2_confirmed_retirement_write_retained_across_cleanup_busy_and_recovery_faults
- U3 (+ R1-L1): test_mustfail_r1au_u3_stalled_commit_does_not_block_unrelated_stop_admission_or_policy_lock

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import stat
import threading
import time

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope, verify
from tests.test_core_r1aj_fixes import _assert_six_exits_open, _close_if_supported
from tests.test_core_r1o_fixes import _R1oPublic, _mk_verifier
from tests.test_core_r1s_fixes import (
    _FaultHead,
    _setup_f3_clean_retired_fixture,
    _setup_open_r1_r2,
)


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _setup_deferred_k7_open_v2_in_memory(monkeypatch, rid_prefix: str):
    """Create an in-memory GateVerifier (enforcer_set=None so retire_route does not populate
    _public_observed_floors for ret_v3) with R1 open at v1 and a deferred K-7 pending install
    of open_v2 at v2 (`vs.highest('R1') == 2`, `state.top.version == 1`,
    `_pending_open_installs['R1'] == (hash(open_v2), 2)`, `vs.retired_floor('R1') == 0`)."""
    vs = G.VersionStore()
    fs = G.FenceStore()
    pub = _R1oPublic(zero_routes=("R1",))
    head = _FaultHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=verify,
        versions=vs,
        fence_store=fs,
        head=head,
        public_records=pub,
        clock=lambda: NOW,
        require_reconcile=False,
    )
    open_v1 = rec(
        1,
        "open",
        scope(routes=("R1",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"{rid_prefix}-open-v1",
    )
    pub.publish(open_v1)
    assert g.submit(open_v1).applied is True
    head.rv["R1"] = 1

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
    assert g._mem_observed_public_floor("R1") == 0
    assert g._mem_retired_floor("R1") == 0
    return g, pub, head, vs, fs, open_v2


# ---------------------------------------------------------------------------
# U1: direct FenceStore callers supplying authority_check must supply a real commit_guard
# ---------------------------------------------------------------------------


def test_mustfail_r1au_u1_direct_fencestore_authority_check_requires_commit_guard_and_enforces_mutual_exclusion(
    tmp_path, monkeypatch
):
    """r1au U1 (MUST FAIL on core-r1at):
    1. Part A: Direct FenceStore callers supplying `authority_check` without `commit_guard` MUST
       be refused fail-closed (`commit_guard_required`) on ALL THREE destructive methods
       (`save_route`, `compact_stop_journal`, `save_retired_proof`), never falling back to a
       poll before `os.replace` / `unlink`, leaving disk and `.stopjournal` byte-identical.
    2. Part B: When a direct caller supplies BOTH `authority_check` and a real mutual-exclusion
       `commit_guard` context manager (even a pure mutex guard that relies on FenceStore to
       re-check `authority_check()` under the mutex), revocation mid-fsync aborts BEFORE
       `os.replace`, and valid authority executes `os.replace` / `jpath.unlink` WITH the mutex
       held across the syscall."""
    w = _subdir(tmp_path, "r1au_u1_direct_store")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="auu1-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="auu1-clr1",
            cleared=(h1,),
        )
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="auu1-s2")
        h2 = G.record_hash(s2)
        clr2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="auu1-clr2",
            cleared=(h2,),
        )
        ret_r2 = rec(
            3,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="auu1-ret-r2",
        )

        # Seed R1 with active fence + spent proof, R2 with spent proof only (so save_retired_proof
        # reaches the journal spent-authority path), and both stops in .stopjournal.
        fs.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        fs.save_route(
            "R2",
            {},
            {h2},
            {},
            spent_proofs={h2: clr2},
            verified_spent=set(),
        )
        fs.append_stop_journal(s1, base_known=True)
        fs.append_stop_journal(s2, base_known=True)
        jpath = G._stop_journal_path(fp)
        disk_before = fp.read_bytes()
        j_before = jpath.read_bytes()

        # Part A: poll-only authority_check without commit_guard MUST refuse on all three methods.
        with pytest.raises(G.GateRefused, match="commit_guard_required"):
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: True,
            )
        with pytest.raises(G.GateRefused, match="commit_guard_required"):
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}, "R2": {h2}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}, "R2": {h2: clr2}},
                authority_check=lambda: True,
            )
        with pytest.raises(G.GateRefused, match="commit_guard_required"):
            fs.save_retired_proof(
                ret_r2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=lambda: True,
            )
        assert fp.read_bytes() == disk_before, "r1au U1A: disk store modified by poll-only caller"
        assert jpath.read_bytes() == j_before, "r1au U1A: side journal modified by poll-only caller"

        # Part B: real mutex commit_guard + authority_check enforces mutual exclusion with commit.
        mu = threading.Lock()
        auth_state = {"valid": True}

        @contextmanager
        def real_mutex_guard():
            with mu:
                yield

        # B1: revocation during temp-file fsync aborts save_route before os.replace (even when
        # real_mutex_guard itself only holds the mutex and relies on FenceStore's in-guard check).
        orig_fsync = G.os.fsync
        orig_atomic = G._atomic_write_json
        in_atomic = {"on": False}
        revoked_mid_fsync = {"n": 0}

        def wrap_atomic(path, payload):
            if Path(path) == fp:
                in_atomic["on"] = True
            try:
                return orig_atomic(path, payload)
            finally:
                in_atomic["on"] = False

        def revoke_during_fsync(fd):
            res = orig_fsync(fd)
            if (
                in_atomic["on"]
                and revoked_mid_fsync["n"] == 0
                and not stat.S_ISDIR(G.os.fstat(fd).st_mode)
            ):
                revoked_mid_fsync["n"] += 1
                with mu:
                    auth_state["valid"] = False
            return res

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", wrap_atomic)
            mp.setattr(G.os, "fsync", revoke_during_fsync)
            with pytest.raises(G.GateRefused, match="policy_authority_invalidated"):
                fs.save_route(
                    "R1",
                    {},
                    {h1},
                    {},
                    spent_proofs={h1: clr1},
                    verified_spent={h1},
                    authority_check=lambda: auth_state["valid"],
                    commit_guard=real_mutex_guard,
                )

        assert revoked_mid_fsync["n"] == 1
        assert fp.read_bytes() == disk_before
        assert fs.durability_uncertain is False

        # B2: positive control on all 3 methods — mutex IS held across os.replace / jpath.unlink.
        auth_state["valid"] = True
        orig_replace = G.os.replace
        orig_unlink = Path.unlink
        replace_mu_held: list[bool] = []
        unlink_mu_held: list[bool] = []

        def spy_replace(src, dst):
            if Path(dst) == fp:
                acq = mu.acquire(blocking=False)
                if acq:
                    mu.release()
                replace_mu_held.append(not acq)
            return orig_replace(src, dst)

        def spy_unlink(self_path, *args, **kwargs):
            if self_path == jpath:
                acq = mu.acquire(blocking=False)
                if acq:
                    mu.release()
                unlink_mu_held.append(not acq)
            return orig_unlink(self_path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", spy_replace)
            mp.setattr(Path, "unlink", spy_unlink)
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: auth_state["valid"],
                commit_guard=real_mutex_guard,
            )
            fs.save_retired_proof(
                ret_r2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=lambda: auth_state["valid"],
                commit_guard=real_mutex_guard,
            )
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}, "R2": {h2}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}, "R2": {h2: clr2}},
                authority_check=lambda: auth_state["valid"],
                commit_guard=real_mutex_guard,
            )

        assert replace_mu_held == [True, True], (
            f"r1au U1B: commit_guard mutex must be held across save_route & save_retired_proof "
            f"os.replace: {replace_mu_held}"
        )
        assert unlink_mu_held == [True], (
            f"r1au U1B: commit_guard mutex must be held across compact_stop_journal unlink: "
            f"{unlink_mu_held}"
        )
        raw_after = json.loads(fp.read_text(encoding="utf-8"))
        assert h1 not in raw_after["routes"]["R1"]["fence"]
        assert "R2" in raw_after["retired_proofs"]
        assert not jpath.exists()
    finally:
        _close_if_supported(fs)


# ---------------------------------------------------------------------------
# U2: confirmed retirement write must be retained across cleanup failure, busy stop lock, & recovery
# ---------------------------------------------------------------------------


def test_mustfail_r1au_u2_confirmed_retirement_write_retained_across_cleanup_busy_and_recovery_faults(
    tmp_path, monkeypatch
):
    """r1au U2 (MUST FAIL on core-r1at):
    1. Part A (`retire_route` cleanup error after `retire_head_floor` succeeds): when
       `clear_retired_proof_prev` fails after `VersionStore.retire_head_floor('R1', 3)` succeeded,
       `_mem_retired_floor('R1')` MUST already be `3`, and a subsequent exact K-7 retry of lower
       pending `open_v2` during a VersionStore outage (`vs.down = True`) MUST refuse as replay
       rather than returning deferred.
    2. Part B (`retire_route` busy `_stop_lock` after `retire_head_floor` succeeds): when
       `_stop_lock` times out at the post-write finish step, `_mem_retired_floor('R1')` MUST
       already be `3`, and a subsequent outage retry of `open_v2` MUST refuse as replay.
    3. Part C (`recover_version_store` failure after `retire_head_floor` succeeds): when
       `rebind_version_marker` fails after `retire_head_floor('R2', 3)` succeeded on the
       replacement VersionStore, `_mem_retired_floor('R2')` MUST already be `3` (retained across
       `vs_new.down = True`) and `_known_stale_watermark_reason('R2', 3)` under `vs_new.down = True`
       MUST return the higher-priority recovery-floor refusal (because replacement-store startup
       recorded R2's public-init recovery floor 3)."""

    # Part A: retire_route backup cleanup failure after confirmed retire_head_floor write.
    ga, pub_a, _head_a, vsa, fsa, open_v2_a = _setup_deferred_k7_open_v2_in_memory(
        monkeypatch, "auu2a"
    )
    try:
        ret_v3_a = rec(
            3,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="auu2a-ret-v3",
        )
        pub_a.publish(ret_v3_a)
        with monkeypatch.context() as mp:
            mp.setattr(
                fsa,
                "clear_retired_proof_prev",
                lambda _r, _d: (_ for _ in ()).throw(
                    G.GateRefused("simulated retired_proofs_prev cleanup failure")
                ),
            )
            out_a = ga.retire_route(ret_v3_a)

        assert out_a.applied is False and "backup cleanup" in out_a.reason
        assert vsa.retired_floor("R1") == 3
        assert ga._mem_retired_floor("R1") == 3, (
            f"r1au U2A: confirmed retirement v3 forgotten after cleanup error; "
            f"mem_retired={ga._mem_retired_floor('R1')}"
        )

        vsa.down = True
        out_retry_a = ga.submit(open_v2_a)
        assert out_retry_a.applied is False and "replay" in out_retry_a.reason, (
            f"r1au U2A: outage retry of lower pending open_v2 must refuse as replay; "
            f"got {out_retry_a}"
        )
        assert ga.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(ga, "R1")
    finally:
        vsa.down = False
        _close_if_supported(ga)

    # Part B: retire_route busy _stop_lock after confirmed retire_head_floor write.
    gb, pub_b, _head_b, vsb, _fsb, open_v2_b = _setup_deferred_k7_open_v2_in_memory(
        monkeypatch, "auu2b"
    )
    try:
        ret_v3_b = rec(
            3,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="auu2b-ret-v3",
        )
        pub_b.publish(ret_v3_b)
        orig_retire_b = vsb.retire_head_floor

        def hold_stop_lock_after_retire(route_id, version):
            orig_retire_b(route_id, version)
            if route_id == "R1" and version == 3:
                gb._stop_lock.acquire()

        with monkeypatch.context() as mp:
            mp.setattr(vsb, "retire_head_floor", hold_stop_lock_after_retire)
            mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.01)
            try:
                out_b = gb.retire_route(ret_v3_b)
            finally:
                if gb._stop_lock.locked():
                    gb._stop_lock.release()

        assert out_b.applied is False and "stop lock busy" in out_b.reason
        assert vsb.retired_floor("R1") == 3
        assert gb._mem_retired_floor("R1") == 3, (
            f"r1au U2B: confirmed retirement v3 forgotten when _stop_lock was busy; "
            f"mem_retired={gb._mem_retired_floor('R1')}"
        )

        vsb.down = True
        out_retry_b = gb.submit(open_v2_b)
        assert out_retry_b.applied is False and "replay" in out_retry_b.reason, (
            f"r1au U2B: outage retry of lower pending open_v2 must refuse as replay; "
            f"got {out_retry_b}"
        )
        assert gb.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(gb, "R1")
    finally:
        vsb.down = False
        _close_if_supported(gb)

    # Part C: recover_version_store rebind failure after confirmed retire_head_floor write.
    wc = _subdir(tmp_path, "r1au_u2_recover_rebind_fail")
    g_old, pub_c, head_c, vp_c, fp_c, _h_stop_c, _ret_v3_c = _setup_f3_clean_retired_fixture(wc)
    _close_if_supported(g_old)
    del head_c.rv["R2"]
    del head_c.fh["R2"]
    vp_c.unlink()
    vs_new = G.VersionStore.init(vp_c)
    fs_new = G.FenceStore(path=fp_c)
    gc = _mk_verifier(
        wc,
        "e1",
        pub_c,
        head_c,
        enforcers=("e1",),
        versions=vs_new,
        fence_store=fs_new,
    )
    try:
        assert gc._mem_retired_floor("R2") == 0
        r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="auu2c-r1-v2")
        pub_c.publish(r1_v2)

        with monkeypatch.context() as mp:
            mp.setattr(
                fs_new,
                "rebind_version_marker",
                lambda *_a, **_kw: (_ for _ in ()).throw(
                    G.GateRefused("simulated fence store rebind failure")
                ),
            )
            out_recov = gc.recover_version_store(r1_v2)

        assert out_recov.applied is False and "rebind failed" in out_recov.reason
        assert vs_new.retired_floor("R2") == 3
        assert gc._mem_retired_floor("R2") == 3, (
            f"r1au U2C: confirmed recovery retirement v3 forgotten when rebind failed; "
            f"mem_retired={gc._mem_retired_floor('R2')}"
        )

        vs_new.down = True
        assert gc._mem_retired_floor("R2") == 3, (
            f"r1au U2C: confirmed recovery retirement v3 not retained during outage; "
            f"mem_retired={gc._mem_retired_floor('R2')}"
        )
        stale_reason = gc._known_stale_watermark_reason("R2", 3)
        assert stale_reason is not None and "recovery floor" in stale_reason, (
            f"r1au U2C: outage watermark check for R2 v3 must return the higher-priority "
            f"recovery-floor refusal; got {stale_reason!r}"
        )
    finally:
        vs_new.down = False
        _close_if_supported(gc)


# ---------------------------------------------------------------------------
# U3 (+ R1 Low 1): _policy_lock never held across os.replace/unlink; stalled commit never delays stop
# ---------------------------------------------------------------------------


def test_mustfail_r1au_u3_stalled_commit_does_not_block_unrelated_stop_admission_or_policy_lock(
    tmp_path, monkeypatch
):
    """r1au U3 + R1-L1 (MUST FAIL on core-r1at):
    1. Part A (`save_route` stalled `os.replace` on R1): `_policy_commit_lock` is held across
       `os.replace`, leaf `_policy_lock` is NOT held, and an unrelated one-key stop submitted on
       R2 immediately enters memory and blocks `authorize('R2', 'pay')` WHILE R1's `os.replace`
       is still stalled.
    2. Part B (`compact_stop_journal` stalled `jpath.unlink` on R1): `_policy_commit_lock` is
       held across `jpath.unlink`, leaf `_policy_lock` is NOT held, and an unrelated one-key stop
       submitted on R2 immediately blocks `authorize('R2', 'pay')` WHILE `jpath.unlink` is still
       stalled.
    3. Part C (R1 Low 1): `_latch_fence_error` updates `_fence_error` under leaf `_policy_lock`
       without blocking on `_policy_commit_lock`, and prevents subsequent checked commits."""

    # Part A: stalled os.replace in save_route on R1 vs concurrent unrelated stop on R2.
    wa = _subdir(tmp_path, "r1au_u3_stalled_replace")
    ga, pub_a, _head_a, _vpa, fpa, _vsa, _fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="auu3a-s1")
        h1 = G.record_hash(s1)
        assert ga.submit(s1).persisted is True
        open_r1_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="auu3a-open-r1-v2",
            cleared=(h1,),
        )
        pub_a.publish(open_r1_v2)
        assert ga.submit(open_r1_v2).persisted is True
        assert h1 in ga._routes["R1"].spent
        assert ga.authorize("R2", "pay", amount=1).allow is True

        s1_next = rec(
            3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="auu3a-s1-next"
        )
        s2_unrel = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="auu3a-s2-unrel"
        )
        h2_unrel = G.record_hash(s2_unrel)
        assert ("R2", h2_unrel) not in ga._pending_stops
        assert h2_unrel not in ga._routes["R2"].fence

        orig_replace_a = G.os.replace
        stalled_a = threading.Event()
        release_a = threading.Event()
        lock_obs_a = {"stalled_once": False, "commit_held": None, "policy_held": None}

        def stall_first_fpa_replace(src, dst):
            if Path(dst) == fpa and not lock_obs_a["stalled_once"]:
                lock_obs_a["stalled_once"] = True
                commit_lock = getattr(ga, "_policy_commit_lock", None)
                if commit_lock is not None:
                    c_acq = commit_lock.acquire(blocking=False)
                    if c_acq:
                        commit_lock.release()
                    lock_obs_a["commit_held"] = not c_acq
                else:
                    lock_obs_a["commit_held"] = False
                p_acq = ga._policy_lock.acquire(blocking=False)
                if p_acq:
                    ga._policy_lock.release()
                lock_obs_a["policy_held"] = not p_acq
                stalled_a.set()
                release_a.wait(timeout=10.0)
            return orig_replace_a(src, dst)

        out1_a: list[G.Outcome] = []
        out2_a: list[G.Outcome] = []
        r2_stopped_while_stalled_a = False

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", stall_first_fpa_replace)
            t1 = threading.Thread(target=lambda: out1_a.append(ga.submit(s1_next)), daemon=True)
            t2 = threading.Thread(target=lambda: out2_a.append(ga.submit(s2_unrel)), daemon=True)
            t1.start()
            try:
                assert stalled_a.wait(timeout=5.0), "r1au U3A: save_route did not reach os.replace"
                t2.start()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if ("R2", h2_unrel) in ga._pending_stops or h2_unrel in ga._routes["R2"].fence:
                        r2_stopped_while_stalled_a = True
                        break
                    time.sleep(0.01)
            finally:
                release_a.set()
                t1.join(timeout=5.0)
                if t2.ident is not None:
                    t2.join(timeout=5.0)

        assert not t1.is_alive() and not t2.is_alive()
        assert lock_obs_a["commit_held"] is True, (
            f"r1au U3A: _policy_commit_lock must be held across checked os.replace: {lock_obs_a}"
        )
        assert lock_obs_a["policy_held"] is False, (
            f"r1au U3A: _policy_lock must NOT be held across os.replace: {lock_obs_a}"
        )
        assert r2_stopped_while_stalled_a is True, (
            "r1au U3A: unrelated one-key stop on R2 was delayed by R1's stalled os.replace"
        )
        assert len(out1_a) == 1 and out1_a[0].applied is True and out1_a[0].persisted is True
        assert len(out2_a) == 1 and out2_a[0].applied is True and out2_a[0].persisted is True
        _assert_six_exits_open(ga, "R1")
        _assert_six_exits_open(ga, "R2")
    finally:
        _close_if_supported(ga)

    # Part B: stalled jpath.unlink in compact_stop_journal on R1 vs concurrent unrelated stop on R2.
    wb = _subdir(tmp_path, "r1au_u3_stalled_unlink")
    gb, pub_b, _head_b, _vpb, fpb, _vsb, fsb, _vdb, _fdb = _setup_open_r1_r2(wb)
    try:
        s1_b = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="auu3b-s1")
        h1_b = G.record_hash(s1_b)
        assert gb.submit(s1_b).persisted is True
        open_r1_v2_b = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="auu3b-open-r1-v2",
            cleared=(h1_b,),
        )
        pub_b.publish(open_r1_v2_b)
        assert gb.submit(open_r1_v2_b).persisted is True
        fsb.append_stop_journal(s1_b, base_known=True)
        jpath_b = G._stop_journal_path(fpb)
        assert gb.authorize("R2", "pay", amount=1).allow is True

        s1_next_b = rec(
            3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="auu3b-s1-next"
        )
        s2_unrel_b = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="auu3b-s2-unrel"
        )
        h2_unrel_b = G.record_hash(s2_unrel_b)
        assert ("R2", h2_unrel_b) not in gb._pending_stops
        assert h2_unrel_b not in gb._routes["R2"].fence

        orig_unlink_b = Path.unlink
        stalled_b = threading.Event()
        release_b = threading.Event()
        lock_obs_b = {"stalled_once": False, "commit_held": None, "policy_held": None}

        def stall_jpath_unlink(self_path, *args, **kwargs):
            if self_path == jpath_b and not lock_obs_b["stalled_once"]:
                lock_obs_b["stalled_once"] = True
                commit_lock = getattr(gb, "_policy_commit_lock", None)
                if commit_lock is not None:
                    c_acq = commit_lock.acquire(blocking=False)
                    if c_acq:
                        commit_lock.release()
                    lock_obs_b["commit_held"] = not c_acq
                else:
                    lock_obs_b["commit_held"] = False
                p_acq = gb._policy_lock.acquire(blocking=False)
                if p_acq:
                    gb._policy_lock.release()
                lock_obs_b["policy_held"] = not p_acq
                stalled_b.set()
                release_b.wait(timeout=10.0)
            return orig_unlink_b(self_path, *args, **kwargs)

        out1_b: list[G.Outcome] = []
        out2_b: list[G.Outcome] = []
        r2_stopped_while_stalled_b = False

        with monkeypatch.context() as mp:
            mp.setattr(Path, "unlink", stall_jpath_unlink)
            t1_b = threading.Thread(target=lambda: out1_b.append(gb.submit(s1_next_b)), daemon=True)
            t2_b = threading.Thread(target=lambda: out2_b.append(gb.submit(s2_unrel_b)), daemon=True)
            t1_b.start()
            try:
                assert stalled_b.wait(timeout=5.0), "r1au U3B: compact_stop_journal did not reach unlink"
                t2_b.start()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if (
                        (("R2", h2_unrel_b) in gb._pending_stops or h2_unrel_b in gb._routes["R2"].fence)
                        and not gb.authorize("R2", "pay", amount=1).allow
                    ):
                        r2_stopped_while_stalled_b = True
                        break
                    time.sleep(0.01)
            finally:
                release_b.set()
                t1_b.join(timeout=5.0)
                if t2_b.ident is not None:
                    t2_b.join(timeout=5.0)

        assert not t1_b.is_alive() and not t2_b.is_alive()
        assert lock_obs_b["commit_held"] is True, (
            f"r1au U3B: _policy_commit_lock must be held across checked unlink: {lock_obs_b}"
        )
        assert lock_obs_b["policy_held"] is False, (
            f"r1au U3B: _policy_lock must NOT be held across jpath.unlink: {lock_obs_b}"
        )
        assert r2_stopped_while_stalled_b is True, (
            "r1au U3B: unrelated one-key stop on R2 was delayed by R1's stalled jpath.unlink"
        )
        assert len(out1_b) == 1 and out1_b[0].applied is True and out1_b[0].persisted is True
        assert len(out2_b) == 1 and out2_b[0].applied is True and out2_b[0].persisted is True
    finally:
        _close_if_supported(gb)

    # Part C (R1 Low 1): _latch_fence_error latches under leaf _policy_lock without blocking on
    # _policy_commit_lock and blocks subsequent checked commits.
    wc = _subdir(tmp_path, "r1au_u3_latch_under_policy_lock")
    gc, _pub_c, _head_c, _vpc, _fpc, _vsc, _fsc, _vdc, _fdc = _setup_open_r1_r2(wc)
    try:
        snap_pins, snap_epoch = gc._pin_state
        with gc._policy_commit_lock:
            gc._latch_fence_error("simulated non-reload fence error")
        assert gc._fence_error == "simulated non-reload fence error"
        assert gc._has_live_policy_authority(snap_pins, snap_epoch) is False
        with pytest.raises(G._PolicyAuthorityRevoked):
            with gc._policy_commit_guard(snap_pins, snap_epoch):
                pass
    finally:
        _close_if_supported(gc)
