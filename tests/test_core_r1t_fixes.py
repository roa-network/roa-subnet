"""Core build fix round 1t (TRIAGE-R1S FIX rows C1-C7 + T14; owner ruling #14713 b).

Every FIX row has behavioural must-fail tests (fail on frozen r1s for the behavioural reason,
pass on r1t) plus safety controls:
- C1 (T1, ruling #14713 b): remove ONLY the reconcile guard in `retire_route` (MF-T1a liveness
  incl. offline peer variant; MF-T1b 14-case safety matrix + Case 15 documenting TRIAGE T8).
- C2 (T2): single authenticated `retired_proofs` snapshot from `_verify_fence_contents`,
  `pins.distinct()` check on retire-proof reload, structured `Outcome(False, ...)` on any proof
  read error before durable writes, and one redacted WARNING per rejected proof.
- C3 (T3): `intact_routes` includes every authenticated `retired_proofs` key; proof-only routes
  cannot be silently omitted when ineligible, while anti-downgrade floors stay separate from
  permission to omit.
- C4 (T4): `FenceStore.append_stop_journal()` deduplicates ONLY on full signed-envelope equality
  (incl. signatures and `base_known`); same-digest mismatched rows log a redacted WARNING and
  append the authentic line (preserving torn-tail truncation and newline-prefix rules).
- C5 (T5): `_marker_uncertain_on_disk` and `_clear_uncertain_on_disk` probe via `os.lstat`
  (`FileNotFoundError` -> absent, any other `OSError` incl. `NotADirectoryError`/`PermissionError`
  -> fail closed).
- C6 (T7): `retire_route()` refuses with `"complete_clear first"` before any write while
  `pending_clear` is non-empty; after `complete_clear`, retire and sibling recovery succeed.
- C7 (T6): `recover_version_store()` (and `reconcile(None)`) allow a cleanly retired route
  omitted from `route_versions` when `fence_hashes[r] == []`; non-empty `fence_hashes[r]` still
  refuses.
- T14: one-key stop stays accepted (`applied=True`) while either store is durability-uncertain
  or a route is unreconciled after restart; route stays frozen and all 6 exits stay open.

Zero `_routes` poking, zero private verifier calls, real disk reloads throughout.
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, SPARE_A, SPARE_B, rec, scope, sign
from test_core_r1j_fixes import _exits_ok, _verify
from test_core_r1o_fixes import _R1oPublic, _mk_verifier
from test_core_r1s_fixes import (
    _DirFsyncSpy,
    _FaultHead,
    _hold_lock_during,
    _setup_f3_clean_retired_fixture,
    _setup_open_r1_r2,
)


def _setup_proof_only_r2_fixture(tmp_path: Path):
    """Create a file-backed verifier where R2 exists ONLY in FenceStore.retired_proofs (no routes['R2'])."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir(exist_ok=True)
    fdir.mkdir(exist_ok=True)
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=vs,
        fence_store=fs,
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="po-r1-v1")
    public.publish(r1_v1)
    assert g.submit(r1_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 0
    # Reconcile(None) with R2 never submitted so R2 is reconciled (works on both r1s and r1t)
    # while FenceStore.routes contains ONLY R1 and has NO entry for R2.
    assert g.reconcile(None).applied is True
    ret_r2_v2 = rec(
        2,
        "retire",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="po-r2-ret-v2",
        finding="SECRET-FIND-C3",
        ruling="SECRET-RUL-C3",
    )
    public.publish(ret_r2_v2)
    assert g.retire_route(ret_r2_v2).applied is True

    # Confirm on disk that R2 is genuinely proof-only (no routes['R2'] entry)
    raw_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "R2" not in raw_f["routes"], f"expected proof-only R2, found routes keys: {list(raw_f['routes'])}"
    assert "R2" in raw_f["retired_proofs"]
    return g, public, head, vp, fp, ret_r2_v2


# ---------------------------------------------------------------------------
# C1 = T1 (ruling #14713 b): MF-T1a (liveness) + MF-T1b (14-case safety + Case 15 T8)
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c1_mft1a_post_restart_retire_liveness(tmp_path):
    """C1 / MF-T1a (MUST FAIL on r1s, PASS on r1t):
    File-backed restart with head listing R2 at v1 (`fh['R2'] = []`, fresh & proven,
    `enforcer_fences_fresh=True`). Publish two-key retire v2 -> `retire_route` succeeds before
    reconcile; head drops R2 -> `reconcile(None)` -> `authorize('R1', 'pay')` is allowed."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    # Real restart (unreconciled)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="mft1a-ret-v2")
    public.publish(ret_v2)

    out_ret = g2.retire_route(ret_v2)
    assert out_ret.applied is True, f"post-restart retire_route with clean fresh head must succeed: {out_ret}"
    assert g2.versions.retired_floor("R2") == 2

    # Head drops R2; reopen R1 at v2, reconcile(None), verify R1 pay is allowed and R2 pay is refused
    del head.rv["R2"]
    del head.fh["R2"]
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="mft1a-r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    rec_out = g2.reconcile(None)
    assert rec_out.applied is True, f"reconcile(None) after post-restart retire must succeed: {rec_out}"

    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, f"R1 pay must be allowed after post-restart retire + reconcile: {dec_r1}"
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1t_c1_mft1a_variant_peer_retired_and_dropped_while_down(tmp_path):
    """C1 / MF-T1a variant (MUST FAIL on r1s, PASS on r1t):
    Enforcers e1 and e2 both open R1 and R2 at v1. While e2 is down, e1 retires R2 and the head
    drops R2. e2 restarts and retires R2 from the published proof -> reconcile(None) -> R1 pay allowed."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp1, fp1 = tmp_path / "e1.v", tmp_path / "e1.f"
    vp2, fp2 = tmp_path / "e2.v", tmp_path / "e2.f"
    e1 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1", "e2"), known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp1), fence_store=G.FenceStore.init(fp1),
    )
    e2 = _mk_verifier(
        tmp_path, "e2", public, head, enforcers=("e1", "e2"), known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp2), fence_store=G.FenceStore.init(fp2),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="var-r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="var-r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert e1.submit(r1_v1).applied and e1.submit(r2_v1).applied
    assert e2.submit(r1_v1).applied and e2.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert e1.reconcile(None).applied and e2.reconcile(None).applied
    assert e1.authorize("R1", "pay", amount=10).allow is True
    assert e2.authorize("R1", "pay", amount=10).allow is True

    # e2 goes down while e1 retires R2 and head drops R2
    del e2
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="var-ret-v2")
    public.publish(ret_v2)
    assert e1.retire_route(ret_v2).applied is True
    del head.rv["R2"]
    del head.fh["R2"]
    assert e1.authorize("R1", "pay", amount=10).allow is True

    # e2 restarts from disk (unreconciled!) and retires R2 from the published proof
    e2_up = _mk_verifier(
        tmp_path, "e2", public, head, enforcers=("e1", "e2"),
        versions=G.VersionStore(path=vp2), fence_store=G.FenceStore(path=fp2),
    )
    out_ret_e2 = e2_up.retire_route(ret_v2)
    assert out_ret_e2.applied is True, f"restarted e2 must retire R2 from published proof after head drop: {out_ret_e2}"
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="var-r1-v2")
    public.publish(r1_v2)
    assert e2_up.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    assert e2_up.reconcile(None).applied is True
    dec_e2_r1 = e2_up.authorize("R1", "pay", amount=10)
    assert dec_e2_r1.allow is True, f"e2 R1 pay must be allowed after retiring R2 and reconciling: {dec_e2_r1}"
    assert e2_up.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(e2_up, "R1") and _exits_ok(e2_up, "R2")


@pytest.mark.parametrize(
    "case_id,expected_reason_substr",
    [
        ("01_head_uncleared_peer_stop", "uncleared stop"),
        ("02_local_fence_stop", "active_stop_present"),
        ("03_uncommitted_stop", "active_stop_present"),
        ("04_side_journal_stop_only", "active_stop_present"),
        ("05_pending_clear_non_empty", "complete_clear first"),
        ("06_stale_head", "stale"),
        ("07_head_not_proven", "proven"),
        ("08_enforcer_fences_fresh_false", "fresh fence statement"),
        ("09_fence_hashes_not_mapping", "fence_hashes is not readable"),
        ("10_r2_in_rv_missing_from_fh", "missing active route R2"),
        ("11_version_store_uncertain", "version store durability is uncertain"),
        ("12_fence_store_uncertain", "local fence store durability is uncertain"),
        ("13_spent_readback_error_on_r2", "public-record readback"),
        ("14_first_head_read_raises", "active_stop_check_unavailable"),
    ],
)
def test_control_r1t_c1_mft1b_restarted_unreconciled_safety_matrix(
    tmp_path, monkeypatch, case_id, expected_reason_substr
):
    """C1 / MF-T1b (cases 1-14): no stop or unsafe condition slips past the remaining F1 checks
    on a restarted, unreconciled verifier. Cases 1-4 and 6-14 also pass on r1s; case 5 requires C6."""
    g, public, head, vp, fp, _vs, _fs, vdir, fdir = _setup_open_r1_r2(tmp_path)
    ret_ver = 2

    # Pre-restart state preparation (all via public API)
    if case_id == "01_head_uncleared_peer_stop":
        peer_stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="t1b-peer-stop")
        head.fh["R2"] = [G.record_hash(peer_stop)]
    elif case_id == "02_local_fence_stop":
        s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t1b-local-stop")
        assert g.submit(s).applied is True
        ret_ver = 3
    elif case_id == "03_uncommitted_stop":
        head.fail_commit = True
        s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t1b-uncomm-stop")
        assert g.submit(s).applied is True
        head.fail_commit = False
        ret_ver = 3
    elif case_id == "04_side_journal_stop_only":
        head.fail_commit = True
        s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t1b-journal-stop")
        out_j = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(s))
        assert out_j.applied is True and out_j.persisted is False
        head.fail_commit = False
        ret_ver = 3
    elif case_id == "05_pending_clear_non_empty":
        dummy = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="t1b-pend-dummy")
        rev_v2 = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
            route="R2", rid="t1b-pend-rev2", cleared=(G.record_hash(dummy),),
        )
        public.publish(rev_v2)
        assert g.submit(rev_v2).applied is True
        head.rv["R2"] = 2
        head.fh["R2"] = []
        assert g.authorize("R1", "pay", amount=10).allow is True  # advances head_floor('R2') to 2
        ret_ver = 3
    elif case_id == "13_spent_readback_error_on_r2":
        s = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t1b-spent-stop")
        h_s = G.record_hash(s)
        assert g.submit(s).applied is True
        clr = rec(
            2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
            route="R2", rid="t1b-spent-clr", cleared=(h_s,),
        )
        public.publish(clr)
        assert g.submit(clr).applied is True
        assert g.complete_clear("R2", 2) is True
        head.rv["R2"] = 2
        head.fh["R2"] = []
        assert g.authorize("R1", "pay", amount=10).allow is True
        # Remove clearing proof receipt from own-node public records before restart
        public._entries.pop(("R2", 2), None)
        ret_ver = 3

    del g

    # Reopen from disk as a restarted, unreconciled verifier
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs2, fence_store=fs2
    )

    # Post-restart fault injection (target-path filtered)
    v_spy = None
    f_spy = None
    if case_id == "06_stale_head":
        head.age = 120.0
    elif case_id == "07_head_not_proven":
        head.proven = False
    elif case_id == "08_enforcer_fences_fresh_false":
        head.fresh = False
    elif case_id == "09_fence_hashes_not_mapping":
        head.raw_override = {"fence_hashes": ["not-a-mapping"]}
    elif case_id == "10_r2_in_rv_missing_from_fh":
        del head.fh["R2"]
    elif case_id == "11_version_store_uncertain":
        v_spy = _DirFsyncSpy(monkeypatch, vdir)
        v_spy.fail = True
        with pytest.raises(G.GateRefused):
            vs2.record_head_floor("R1", 2)
    elif case_id == "12_fence_store_uncertain":
        f_spy = _DirFsyncSpy(monkeypatch, fdir)
        f_spy.fail = True
        with pytest.raises(G.GateRefused):
            fs2.append_reconcile_log({"route_id": "R1", "applied_hashes": [], "at": 100.0})
    elif case_id == "14_first_head_read_raises":
        head.fail_reads_remaining = 1

    before_hf = vs2.head_floor("R2")
    ret = rec(ret_ver, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"t1b-ret-{case_id}")
    public.publish(ret)

    out = g2.retire_route(ret)

    # Behavioural assertions FIRST
    assert out.applied is False, f"MF-T1b case {case_id} must refuse retire_route: {out}"
    assert vs2.retired_floor("R2") == 0
    assert vs2.head_floor("R2") == before_hf

    # Heal transient head/store faults and drop R2 from head -> authorize R1 pay MUST STILL be refused!
    head.age = 5.0
    head.proven = True
    head.fresh = True
    head.raw_override = None
    head.fail_reads_remaining = 0
    if v_spy is not None:
        v_spy.fail = False
    if f_spy is not None:
        f_spy.fail = False
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is False, f"MF-T1b case {case_id}: dropping R2 from head must still refuse R1 pay: {dec_r1}"

    # Reason text assertion SECOND
    assert expected_reason_substr in out.reason.lower() or expected_reason_substr in out.reason, (
        f"MF-T1b case {case_id}: expected {expected_reason_substr!r} in reason {out.reason!r}"
    )
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_control_r1t_c1_mft1b_case15_documents_accepted_behaviour_t8(tmp_path):
    """MF-T1b Case 15 — documents accepted behaviour (TRIAGE T8):
    The committed head leaves R2 out of BOTH `route_versions` and `fence_hashes` while a peer
    stop exists elsewhere. `retire_route` applies on the restarted unreconciled verifier; R2
    remains refused for all value acts, and a later head naming the stop is refused by
    `_head_binding_problem`."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    peer_stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="t8-peer-stop")
    # Head omits R2 from BOTH rv and fh while peer_stop exists off-head
    del head.rv["R2"]
    del head.fh["R2"]

    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp),
    )
    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="t8-ret-v2")
    public.publish(ret_v2)

    # Accepted T8 behaviour: retire succeeds when R2 is absent from both rv and fh
    out_ret = g2.retire_route(ret_v2)
    assert out_ret.applied is True
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="t8-r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False

    # Later head naming R2 with the peer stop MUST be refused by _head_binding_problem
    head.rv["R2"] = 2
    head.fh["R2"] = [G.record_hash(peer_stop)]
    dec_r2 = g2.authorize("R2", "pay", amount=10)
    assert dec_r2.allow is False
    rec_r2 = g2.reconcile("R2")
    assert rec_r2.applied is False
    assert "not applied every one-key stop" in rec_r2.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# C2 = T2: single authenticated retired_proofs snapshot + pins.distinct + WARNING
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c2_recovery_uses_single_authenticated_retired_proof_snapshot(tmp_path, monkeypatch):
    """C2 (MUST FAIL on r1s, PASS on r1t):
    Swap in a bad-signature retire proof AFTER the verified read in `_verify_fence_contents`.
    Recovery MUST use only the single verified snapshot, MUST NOT exclude R2, and MUST NOT call
    `retire_head_floor` or `rebind_version_marker`."""
    g, public, head, vp, fp, _h_stop_r2, ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)
    del head.rv["R2"]
    del head.fh["R2"]
    del g
    vp.unlink()

    vs_new = G.VersionStore.init(vp)
    fs = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs_new, fence_store=fs
    )

    bad_sig_ret = ret_v3.with_signatures(((KEY_A, "sig|pub-a|forged"), (KEY_B, "sig|pub-b|forged")))
    load_calls = 0

    def swapped_load_retired_proofs():
        nonlocal load_calls
        load_calls += 1
        if load_calls == 2:
            return {"R2": bad_sig_ret}
        return {}

    retire_calls = 0
    orig_retire_fn = vs_new.retire_head_floor

    def spy_retire_head_floor(*a, **kw):
        nonlocal retire_calls
        retire_calls += 1
        return orig_retire_fn(*a, **kw)

    rebind_calls = 0
    orig_rebind_fn = fs.rebind_version_marker

    def spy_rebind(*a, **kw):
        nonlocal rebind_calls
        rebind_calls += 1
        return orig_rebind_fn(*a, **kw)

    monkeypatch.setattr(fs, "load_retired_proofs", swapped_load_retired_proofs)
    monkeypatch.setattr(vs_new, "retire_head_floor", spy_retire_head_floor)
    monkeypatch.setattr(fs, "rebind_version_marker", spy_rebind)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c2-r1-v2")
    public.publish(r1_v2)

    recov = g2.recover_version_store(r1_v2)

    # Behavioural assertions FIRST
    assert recov.applied is False, f"unverified second-read bad-sig proof must NOT be trusted: {recov}"
    assert retire_calls == 0, f"retire_head_floor must not be called (got {retire_calls})"
    assert rebind_calls == 0, f"rebind_version_marker must not be called (got {rebind_calls})"
    assert load_calls == 1, f"expected single authenticated read of retired_proofs, got {load_calls}"
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert "missing intact route R2" in recov.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1t_c2_proof_read_error_returns_outcome_false_and_retry_succeeds(tmp_path, monkeypatch):
    """C2 (MUST FAIL on r1s, PASS on r1t):
    1. A second-read fault (if a second read is attempted, as in r1s) never happens on r1t.
    2. When the single proof read raises, `recover_version_store` returns structured `Outcome(False)`
       before any durable write (no retire_head_floor, no rebind), and a later retry succeeds."""
    g, public, head, vp, fp, _h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)
    del head.rv["R2"]
    del head.fh["R2"]
    del g
    vp.unlink()

    vs_new = G.VersionStore.init(vp)
    fs = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs_new, fence_store=fs
    )

    real_load = fs.load_retired_proofs
    mode = {"fail_first": True, "fail_second_pre_rebind": False, "pre_rebind_calls": 0}

    retire_calls = 0
    orig_retire_fn = vs_new.retire_head_floor

    def spy_retire(*a, **kw):
        nonlocal retire_calls
        retire_calls += 1
        return orig_retire_fn(*a, **kw)

    rebind_calls = 0
    orig_rebind_fn = fs.rebind_version_marker

    def spy_rebind(*a, **kw):
        nonlocal rebind_calls
        rebind_calls += 1
        return orig_rebind_fn(*a, **kw)

    def flaky_load():
        if rebind_calls == 0:
            mode["pre_rebind_calls"] += 1
            if mode["fail_first"] and mode["pre_rebind_calls"] == 1:
                raise RuntimeError("transient retired_proofs read failure")
            if mode["fail_second_pre_rebind"] and mode["pre_rebind_calls"] >= 2:
                raise RuntimeError("second pre-rebind read should never occur")
        return real_load()

    monkeypatch.setattr(fs, "load_retired_proofs", flaky_load)
    monkeypatch.setattr(vs_new, "retire_head_floor", spy_retire)
    monkeypatch.setattr(fs, "rebind_version_marker", spy_rebind)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c2-err-r1-v2")
    public.publish(r1_v2)

    # First attempt: proof read raises -> structured Outcome(False), zero durable writes
    out_err = g2.recover_version_store(r1_v2)
    assert out_err.applied is False
    assert retire_calls == 0 and rebind_calls == 0
    assert "transient retired_proofs read failure" in out_err.reason
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Retry: first read succeeds, a second pre-rebind read would raise (catches r1s!) -> succeeds on r1t
    mode["fail_first"] = False
    mode["fail_second_pre_rebind"] = True
    mode["pre_rebind_calls"] = 0
    out_ok = g2.recover_version_store(r1_v2)
    assert out_ok.applied is True, f"retry after transient proof read failure must succeed: {out_ok}"
    assert mode["pre_rebind_calls"] == 1
    head.rv["R1"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1t_c2_rejected_proof_logs_redacted_warning_and_enforces_pins_distinct(tmp_path, caplog):
    """C2 (MUST FAIL on r1s, PASS on r1t):
    1. Rejected proof in `recover_version_store` logs ONE WARNING containing route id + fixed
       reason word and ZERO record payload (no record_id, finding_hash, ruling_id, hash, sig).
    2. `_verify_fence_contents` checks `self.pins.distinct()` on retire-proof reload."""
    g, public, head, vp, fp, _h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)

    # Re-write retired_proofs['R2'] with identifiable secret payload fields (validly signed) to test redaction
    secret_ret = rec(
        3,
        "retire",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="SECRET-RID-C2",
        finding="SECRET-FIND-C2",
        ruling="SECRET-RUL-C2",
    )
    public.publish(secret_ret)
    raw_f = json.loads(fp.read_text(encoding="utf-8"))
    raw_f["retired_proofs"]["R2"] = G._record_to_dict(secret_ret)
    fp.write_text(json.dumps(raw_f), encoding="utf-8")

    # Publish a newer R2 record so recovery rejects the retired proof with public_version_mismatch
    r2_v4 = rec(4, "open", scope(routes=("R2",), limit=100), route="R2", rid="c2-r2-v4")
    public.publish(r2_v4)
    del head.rv["R2"]
    del head.fh["R2"]
    del g
    vp.unlink()

    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore.init(vp), fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c2-warn-r1-v2")
    public.publish(r1_v2)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out = g2.recover_version_store(r1_v2)

    assert out.applied is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("R2" in m and "public_version_mismatch" in m for m in warns), (
        f"expected redacted WARNING for rejected retired_proof, got: {warns}"
    )
    for msg in warns:
        assert "SECRET-RID-C2" not in msg
        assert "SECRET-FIND-C2" not in msg
        assert "SECRET-RUL-C2" not in msg
        assert G.record_hash(secret_ret) not in msg
        assert "sig|" not in msg
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Part B: non-distinct pins (spare_a == spare_b) MUST reject persisted retired proof on reload
    bad_pins = G.Pins(key_a=KEY_A, key_b=KEY_B, spare_a=SPARE_A, spare_b=SPARE_A)
    assert bad_pins.distinct() is False
    g2.close()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g_bad = G.GateVerifier(
            pins=bad_pins,
            verify=_verify,
            versions=G.VersionStore(path=vp),
            fence_store=G.FenceStore(path=fp),
            head=head,
            public_records=public,
            clock=lambda: NOW,
            enforcer_set=("e1",),
            enforcer_id="e1",
        )
    dec_bad = g_bad.authorize("R1", "pay", amount=10)
    assert dec_bad.allow is False
    warns_pins = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("R2" in m and "invalid_signature" in m for m in warns_pins), (
        f"non-distinct pins must reject persisted retired_proof and log invalid_signature, got: {warns_pins}"
    )
    for msg in warns_pins:
        assert "SECRET-RID-C2" not in msg and "SECRET-FIND-C2" not in msg and "sig|" not in msg
    assert _exits_ok(g_bad, "R1") and _exits_ok(g_bad, "R2")


# ---------------------------------------------------------------------------
# C3 = T3: proof-only routes are protected
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c3_proof_only_route_with_newer_public_record_refuses_recovery(tmp_path, monkeypatch):
    """C3 (MUST FAIL on r1s, PASS on r1t):
    File-backed proof-only R2 (no `routes['R2']` entry). Publish a newer valid R2 record while
    the head omits R2, then replace the VersionStore -> `recover_version_store` MUST return
    `applied=False`, perform no rebind, and keep R1 refused."""
    g, public, head, vp, fp, _ret_v2 = _setup_proof_only_r2_fixture(tmp_path)

    # Publish newer valid R2 record while head omits R2
    r2_v3 = rec(3, "open", scope(routes=("R2",), limit=100), route="R2", rid="c3-r2-v3")
    public.publish(r2_v3)
    del head.rv["R2"]
    del head.fh["R2"]

    del g
    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    fs = G.FenceStore(path=fp)
    rebind_calls = 0
    orig_rebind = fs.rebind_version_marker

    def spy_rebind(*a, **kw):
        nonlocal rebind_calls
        rebind_calls += 1
        return orig_rebind(*a, **kw)

    monkeypatch.setattr(fs, "rebind_version_marker", spy_rebind)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs_new, fence_store=fs
    )

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c3-r1-v2")
    public.publish(r1_v2)
    recov = g2.recover_version_store(r1_v2)

    # Behavioural assertions FIRST
    assert recov.applied is False, f"proof-only route with newer public record must refuse recovery: {recov}"
    assert rebind_calls == 0
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert "missing intact route R2" in recov.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_control_r1t_c3_clean_proof_only_recovery_succeeds_and_refuses_lower_reintroduced_r2(tmp_path):
    """C3 paired test:
    1. Lower reintroduced R2 (`head.rv['R2'] = 1 < 2`) is refused during recovery (even when R2
       is proof-only and ineligible for omission).
    2. Clean proof-only recovery succeeds when head omits R2 and `pub_ver == 2`, seeding
       `retired_floor('R2') == 2` on the replacement VersionStore.
    3. After recovery, reintroducing R2 at v1 is refused by anti-downgrade."""
    g, public, head, vp, fp, _ret_v2 = _setup_proof_only_r2_fixture(tmp_path)
    del head.rv["R2"]
    del head.fh["R2"]
    del g
    vp.unlink()

    vs_new = G.VersionStore.init(vp)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=vs_new, fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c3-ok-r1-v2")
    public.publish(r1_v2)

    # 1. Lower reintroduced R2 during recovery is refused by anti-downgrade from authenticated proof
    head.rv["R2"] = 1
    head.fh["R2"] = []
    out_low = g2.recover_version_store(r1_v2)
    assert out_low.applied is False
    assert "below retired floor" in out_low.reason
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # 2. Clean proof-only recovery succeeds when head omits R2
    del head.rv["R2"]
    del head.fh["R2"]
    recov = g2.recover_version_store(r1_v2)
    head.rv["R1"] = 2
    rec_all = g2.reconcile(None)
    assert g2.authorize("R1", "pay", amount=10).allow is True, f"clean proof-only recovery failed: {recov} / {rec_all}"
    assert recov.applied is True
    assert rec_all.applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert vs_new.retired_floor("R2") == 2
    assert vs_new.highest("R2") == 2

    # 3. Post-recovery lower reintroduced R2 is refused
    head.rv["R2"] = 1
    head.fh["R2"] = []
    dec_low = g2.authorize("R1", "pay", amount=10)
    assert dec_low.allow is False
    assert "anti-downgrade" in dec_low.reason
    del head.rv["R2"]
    del head.fh["R2"]
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# C4 = T4: journal dedup on the full signed envelope
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c4_journal_dedup_requires_full_signed_envelope(tmp_path, caplog):
    """C4 (MUST FAIL on r1s, PASS on r1t):
    Pre-seed `.stopjournal` with a same-body row carrying a wrong signature, then submit the real
    stop while the main store is busy. MUST NOT silently dedup: MUST log a redacted WARNING and
    append the authentic signed stop (two lines on disk). On restart, the journal signature error
    is reported explicitly (never silent) and exits stay open."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = fp.parent / f".{fp.name}.stopjournal"

    stop1 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,),
        route="R2", rid="SECRET-RID-C4", finding="SECRET-FIND-C4", ruling="SECRET-RUL-C4",
    )
    h1 = G.record_hash(stop1)
    forged_same_body = stop1.with_signatures(((KEY_A, "sig|pub-a|WRONG-FORGED-SIG"),))
    assert G.record_hash(forged_same_body) == h1

    pre_line = (
        json.dumps(
            {"record": G._record_to_dict(forged_same_body), "record_hash": h1, "base_known": True},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    jpath.write_bytes(pre_line)

    head.fail_commit = True
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop1))

    # Behavioural assertions FIRST: MUST append real line -> TWO lines on disk!
    assert out.applied is True and out.persisted is False
    lines = jpath.read_bytes().splitlines()
    assert len(lines) == 2, f"same-body wrong-sig row must NOT silently dedup real stop (lines={len(lines)})"
    parsed_2 = json.loads(lines[1].decode("utf-8"))
    assert parsed_2["record"]["signatures"] == [list(s) for s in stop1.signatures]
    assert parsed_2["record_hash"] == h1

    # Redacted WARNING assert
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("envelope mismatch" in m.lower() and "R2" in m for m in warns), f"expected WARNING, got: {warns}"
    for msg in warns:
        assert "SECRET-RID-C4" not in msg and "SECRET-FIND-C4" not in msg and "SECRET-RUL-C4" not in msg
        assert h1 not in msg and "sig|" not in msg

    # Restart -> explicit journal signature failure reported (fail closed), exits open
    del g
    head.fail_commit = False
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp),
    )
    rec_out = g2.reconcile(None)
    assert rec_out.applied is False
    assert "signature" in rec_out.reason.lower()
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1t_c4_journal_dedup_different_valid_sig_and_unterminated_tail_reloads_authentic_stop(
    tmp_path, caplog
):
    """C4 companion (MUST FAIL on r1s, PASS on r1t):
    Pre-seed an unterminated same-body row signed by SPARE_A (different valid signature, same
    record_hash), then submit the KEY_A-signed stop while the main store is busy. MUST separate
    with newline, log a redacted WARNING, write TWO lines on disk, and reload the authentic stop
    cleanly on restart."""
    pins_with_spares = G.Pins(key_a=KEY_A, key_b=KEY_B, spare_a=SPARE_A, spare_b=SPARE_B)
    vdir = tmp_path / "vdir_c4"
    fdir = tmp_path / "fdir_c4"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _FaultHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = G.GateVerifier(
        pins=pins_with_spares,
        verify=_verify,
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
        known_routes=("R1", "R2"),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="c4s-r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="c4s-r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied
    jpath = fp.parent / f".{fp.name}.stopjournal"

    stop_a = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="c4-spare-stop")
    h1 = G.record_hash(stop_a)
    stop_spare_a = stop_a.with_signatures((sign(SPARE_A, stop_a),))
    assert G.record_hash(stop_spare_a) == h1

    # Write WITHOUT trailing newline to also verify newline-prefix preservation alongside C4
    pre_no_nl = json.dumps(
        {"record": G._record_to_dict(stop_spare_a), "record_hash": h1, "base_known": True},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    jpath.write_bytes(pre_no_nl)

    head.fail_commit = True
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_a))

    assert out.applied is True and out.persisted is False
    lines = jpath.read_bytes().splitlines()
    assert len(lines) == 2, f"expected 2 lines on disk after unterminated different-sig tail, got {len(lines)}"
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("envelope mismatch" in m.lower() and "R2" in m for m in warns)
    for msg in warns:
        assert h1 not in msg and "sig|" not in msg

    del g
    head.fail_commit = False
    g2 = G.GateVerifier(
        pins=pins_with_spares,
        verify=_verify,
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    assert h1 in g2.one_key_hashes("R2")
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# C5 = T5: marker probe via os.lstat (NotADirectoryError & PermissionError)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_cls,err_no",
    [
        (NotADirectoryError, errno.ENOTDIR),
        (PermissionError, errno.EACCES),
    ],
)
def test_mustfail_r1t_c5_marker_probe_oserror_fails_closed(tmp_path, monkeypatch, exc_cls, err_no):
    """C5 (NotADirectoryError case MUST FAIL on r1s because Python 3.12 Path.exists suppresses
    ENOTDIR; BOTH cases PASS on r1t):
    Patch `os.lstat` and `os.stat` to raise `exc_cls(err_no, ...)` ONLY for the `.uncertain`
    marker path. Both peer `VersionStore` and `FenceStore` MUST report `durability_uncertain=True`,
    `record_head_floors({})` and same-value writes MUST run the barrier or refuse, and `authorize`
    MUST refuse with `'durability'` while exits stay open."""
    g, _public, _head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    vs_peer = G.VersionStore(path=vp, exclusive_owner=False)  # r1w-P4: intentional peer-handle test
    fs_peer = G.FenceStore(path=fp, exclusive_owner=False)  # r1w-P4: intentional peer-handle test
    assert vs_peer.durability_uncertain is False
    assert fs_peer.durability_uncertain is False

    v_marker = str(vp.parent / f".{vp.name}.uncertain")
    f_marker = str(fp.parent / f".{fp.name}.uncertain")
    fault_target = {"path": v_marker}

    real_lstat = os.lstat
    real_stat = os.stat

    def spy_lstat(path, *args, **kwargs):
        try:
            if os.fspath(path) == fault_target["path"]:
                raise exc_cls(err_no, f"simulated marker lstat {exc_cls.__name__}")
        except TypeError:
            pass
        return real_lstat(path, *args, **kwargs)

    def spy_stat(path, *args, **kwargs):
        try:
            if os.fspath(path) == fault_target["path"]:
                raise exc_cls(err_no, f"simulated marker stat {exc_cls.__name__}")
        except TypeError:
            pass
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", spy_lstat)
    monkeypatch.setattr(os, "stat", spy_stat)

    # Part A: VersionStore marker probe error
    assert vs_peer.durability_uncertain is True, (
        f"VersionStore.durability_uncertain must be True on {exc_cls.__name__}"
    )
    dec_v = g.authorize("R1", "pay", amount=10)
    assert dec_v.allow is False
    assert "uncertainty" in dec_v.reason.lower() or "durability" in dec_v.reason.lower(), (
        f"expected uncertainty/durability refusal on marker probe error, got: {dec_v}"
    )
    assert exc_cls.__name__ in dec_v.reason
    with pytest.raises(G.GateRefused):
        vs_peer.record_head_floors({})
    with pytest.raises(G.GateRefused):
        vs_peer.record_head_floor("R1", 1)
    with pytest.raises(G.GateRefused):
        vs_peer.ensure_durable()
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Heal VersionStore marker -> barrier clears uncertainty cleanly
    fault_target["path"] = ""
    vs_peer.ensure_durable()
    assert vs_peer.durability_uncertain is False
    assert g.reconcile(None).applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True

    # Part B: FenceStore marker probe error
    fault_target["path"] = f_marker
    assert fs_peer.durability_uncertain is True, (
        f"FenceStore.durability_uncertain must be True on {exc_cls.__name__}"
    )
    dec_f = g.authorize("R1", "pay", amount=10)
    assert dec_f.allow is False
    assert "durability" in dec_f.reason.lower()
    with pytest.raises(G.GateRefused):
        fs_peer.bind_enforcer_id("e1")
    with pytest.raises(G.GateRefused):
        fs_peer.ensure_durable()
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Heal FenceStore marker -> barrier clears uncertainty cleanly -> healthy again
    fault_target["path"] = ""
    fs_peer.ensure_durable()
    assert vs_peer.durability_uncertain is False
    assert fs_peer.durability_uncertain is False
    assert g.reconcile(None).applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# C6 = T7: refuse retire_route while pending_clear is non-empty
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c6_retire_refuses_while_pending_clear_non_empty_and_recovers_after_complete_clear(tmp_path):
    """C6 (MUST FAIL on r1s, PASS on r1t):
    1. Route R2 has a leftover `pending_clear` with empty local `fence` -> `retire_route` MUST
       refuse with `'complete_clear first'` before any write (`retired_floor == 0`, `head_floor`
       unchanged).
    2. After `complete_clear('R2', 2)` -> `retire_route` succeeds, head drops R2, VersionStore is
       lost & re-initialized, and sibling R1 recovery succeeds."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Create leftover pending_clear on R2 with NO active local stop
    peer_stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="c6-peer-stop")
    rev_v2 = rec(
        2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
        route="R2", rid="c6-rev-v2", cleared=(G.record_hash(peer_stop),),
    )
    public.publish(rev_v2)
    assert g.submit(rev_v2).applied is True
    head.rv["R2"] = 2
    head.fh["R2"] = []
    assert g.authorize("R1", "pay", amount=10).allow is True  # advances head_floor('R2') to 2

    before_hf = g.versions.head_floor("R2")
    ret_v3 = rec(3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="c6-ret-v3")
    public.publish(ret_v3)

    out_refused = g.retire_route(ret_v3)

    # Behavioural assertions FIRST
    assert out_refused.applied is False, f"retire_route must refuse while pending_clear is non-empty: {out_refused}"
    assert g.versions.retired_floor("R2") == 0
    assert g.versions.head_floor("R2") == before_hf
    assert "complete_clear first" in out_refused.reason
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Complete clear -> retire -> drop R2 -> lose VersionStore -> sibling R1 recovery succeeds!
    assert g.complete_clear("R2", 2) is True
    assert g.retire_route(ret_v3).applied is True
    del head.rv["R2"]
    del head.fh["R2"]

    del g
    vp.unlink()
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore.init(vp), fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c6-r1-v2")
    public.publish(r1_v2)
    recov = g2.recover_version_store(r1_v2)
    head.rv["R1"] = 2
    rec_all = g2.reconcile(None)

    assert g2.authorize("R1", "pay", amount=10).allow is True, f"sibling recovery failed: {recov} / {rec_all}"
    assert recov.applied is True and rec_all.applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.versions.retired_floor("R2") == 3
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# C7 = T6: empty fence_hashes[R] == [] after clean retire
# ---------------------------------------------------------------------------


def test_mustfail_r1t_c7_recover_accepts_empty_fence_hashes_list_after_clean_retire(tmp_path):
    """C7 (MUST FAIL on r1s, PASS on r1t):
    F3 fixture where head omits R2 from `route_versions` but leaves `head.fh['R2'] = []`.
    `recover_version_store`, `reconcile(None)`, and `authorize('R1', 'pay')` MUST succeed."""
    g, public, head, vp, fp, _h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)
    del head.rv["R2"]
    head.fh["R2"] = []

    del g
    vp.unlink()
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore.init(vp), fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="c7-r1-v2")
    public.publish(r1_v2)
    recov = g2.recover_version_store(r1_v2)
    head.rv["R1"] = 2
    rec_all = g2.reconcile(None)

    # Behavioural assertions FIRST
    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, (
        f"recovery with empty fh['R2']=[] after clean retire must allow R1 pay: {dec_r1} (recov={recov}, rec={rec_all})"
    )
    assert recov.applied is True
    assert rec_all.applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.versions.retired_floor("R2") == 3
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


@pytest.mark.parametrize("hash_kind", ["spent_hash", "uncleared_hash"])
def test_control_r1t_c7_recover_still_refuses_non_empty_fence_hashes_after_retire(tmp_path, hash_kind):
    """C7 control: if `head.fh['R2']` contains any hash (spent or uncleared) while R2 is omitted
    from `route_versions`, `recover_version_store` MUST still refuse."""
    g, public, head, vp, fp, h_stop_r2, _ret_v3 = _setup_f3_clean_retired_fixture(tmp_path)
    del head.rv["R2"]
    if hash_kind == "spent_hash":
        head.fh["R2"] = [h_stop_r2]
    else:
        foreign = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="c7-foreign")
        head.fh["R2"] = [G.record_hash(foreign)]

    del g
    vp.unlink()
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore.init(vp), fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"c7-ctrl-{hash_kind}")
    public.publish(r1_v2)

    recov = g2.recover_version_store(r1_v2)
    assert recov.applied is False, f"non-empty fh['R2'] ({hash_kind}) must refuse recovery: {recov}"
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert "missing intact route R2" in recov.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# T14: one-key stop accepted while store is uncertain or route is unreconciled
# ---------------------------------------------------------------------------


def test_t14_one_key_stop_accepted_while_version_store_uncertain(tmp_path, monkeypatch):
    """T14 (VersionStore uncertain): a one-key stop MUST be accepted (`applied=True`) while
    VersionStore is durability-uncertain; the route stays frozen and all 6 exits stay open."""
    g, _public, _head, _vp, _fp, vs, _fs, vdir, _fdir = _setup_open_r1_r2(tmp_path)
    v_spy = _DirFsyncSpy(monkeypatch, vdir)
    v_spy.fail = True
    with pytest.raises(G.GateRefused):
        vs.record_head_floor("R1", 2)
    assert vs.durability_uncertain is True

    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t14-v-stop")
    out = g.submit(stop_r2)
    assert out.applied is True, f"one-key stop must be accepted while VersionStore is uncertain: {out}"
    assert G.record_hash(stop_r2) in g.one_key_hashes("R2")
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_t14_one_key_stop_accepted_while_fence_store_uncertain(tmp_path, monkeypatch):
    """T14 (FenceStore uncertain): a one-key stop MUST be accepted (`applied=True`; `persisted`
    may be False) while FenceStore is durability-uncertain; the route stays frozen and exits stay open."""
    g, _public, _head, _vp, _fp, _vs, fs, _vdir, fdir = _setup_open_r1_r2(tmp_path)
    f_spy = _DirFsyncSpy(monkeypatch, fdir)
    f_spy.fail = True
    with pytest.raises(G.GateRefused):
        fs.append_reconcile_log({"route_id": "R1", "applied_hashes": [], "at": 100.0})
    assert fs.durability_uncertain is True

    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t14-f-stop")
    out = g.submit(stop_r2)
    assert out.applied is True, f"one-key stop must be accepted while FenceStore is uncertain: {out}"
    assert G.record_hash(stop_r2) in g.one_key_hashes("R2")
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_t14_one_key_stop_accepted_while_route_unreconciled_after_restart(tmp_path):
    """T14 (unreconciled after restart): a one-key stop MUST be accepted (`applied=True`) on a
    restarted, unreconciled verifier; the route stays frozen (even after reconcile) and exits stay open."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",),
        versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp),
    )
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="t14-unrec-stop")
    out = g2.submit(stop_r2)
    assert out.applied is True, f"one-key stop must be accepted while route is unreconciled: {out}"
    assert G.record_hash(stop_r2) in g2.one_key_hashes("R2")
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Even after reopening R1/R2 and calling reconcile(None), R2 remains frozen while R1 reopens
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="t14-r1-v2")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="t14-r2-v2")
    public.publish(r1_v2)
    public.publish(r2_v2)
    assert g2.submit(r1_v2).applied is True
    assert g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
