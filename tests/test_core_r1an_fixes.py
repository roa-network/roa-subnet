"""Must-fail regression tests for core fix rounds r1an, r1ao, r1ap, r1aq, r1ar, and r1as (MA..MF + M4 + L1/L2 + r1ap M1..M3/L1 + r1aq M1/M2/L1/L2/L3 + r1ar Option B items 1..3 + r1as M1..M3/L1/L2/R1-L2).

One dedicated must-fail test per finding:
- MA: test_mustfail_ma_design_doc_role_based_no_host_paths_or_orphan_wrap
- M4: test_mustfail_m4_design_doc_suite_shared_pin_matches_new_sha
- MB: test_mustfail_mb_k7_retry_under_durability_uncertain_calls_ensure_durable
- MC: test_mustfail_mc_legacy_demotion_drops_own_pending_clear_only
- MD: test_mustfail_md_named_clearing_requires_version_above_fallback_two_key_stop
- ME: test_mustfail_me_m1_post_scope_publishes_after_reader_and_runs_two_pause
- MF: test_mustfail_mf_partly_invalid_legacy_ab_proof_trips_corruption_latch
- r1ap M2: test_mustfail_r1ap_m2_stale_k7_retry_stays_false_across_latched_floor_error
- r1ap M3: test_mustfail_r1ap_m3_save_route_preserves_unverified_legacy_proof_and_keeps_latch
- r1ap L1: test_mustfail_r1ap_l1_k7_retry_version_store_read_fault_stays_applied_true
- r1aq M1: test_mustfail_r1aq_m1_stale_k7_retry_retains_disk_floor_across_store_outage
- r1aq M2: test_mustfail_r1aq_m2_pin_change_invalidates_cached_legacy_proof_and_keeps_latch
- r1aq L1: test_mustfail_r1aq_l1_k7_retry_read_fault_after_precheck_stays_applied_true
- r1aq L3: test_r1aq_l3_unverified_legacy_proof_typed_refusal_and_design_doc
- r1ar 1: test_mustfail_r1ar_1_pin_change_refuses_in_flight_reload_and_save_keeps_latch
- r1ar 2: test_mustfail_r1ar_2_pin_change_revokes_ordinary_spent_save_and_compaction_authority
- r1ar 3: test_mustfail_r1ar_3_pending_route_retains_local_highest_and_bulk_read_fault_retains_verified
- r1as M1: test_mustfail_r1as_m1_failed_reload_during_save_stops_compaction_authority
- r1as M2: test_mustfail_r1as_m2_cached_proof_cannot_overwrite_conflicting_disk_evidence
- r1as M3: test_mustfail_r1as_m3_floor_readers_retain_highest_across_recovery_floor_fault
- r1as L1: test_mustfail_r1as_l1_unverified_legacy_proof_diagnostic_does_not_claim_journal_durable
- r1as L2: test_mustfail_r1as_l2_pin_change_mid_submit_refused_never_installs_under_new_pins
- r1as R1-L2: test_mustfail_r1as_r1l2_valid_pin_rotation_cleans_already_cleared_stops_without_reload

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, NOW, SPARE_A, SPARE_B, rec, scope, sign, verify
from tests.test_core_r1aj_fixes import (
    _assert_six_exits_open,
    _close_if_supported,
    _submit_while_op_lock_held,
)
from tests.test_core_r1al_fixes import (
    test_m1_final_non_io_recheck_and_writer_top_before_pending_pop as _r1al_m1_post_scope_test,
)
from tests.test_core_r1o_fixes import _mk_verifier
from tests.test_core_r1s_fixes import _setup_open_r1_r2


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# MA: docs/GATE-RV-DESIGN.md role-based acceptance wording, no host paths, no orphan wrap
# ---------------------------------------------------------------------------


def test_mustfail_ma_design_doc_role_based_no_host_paths_or_orphan_wrap():
    """MA (MUST FAIL on core-r1am):
    docs/GATE-RV-DESIGN.md must use role-based wording in the K-10 Host acceptance line with
    no absolute host paths, no named operator account assignment, and no orphan line wrap on
    `Before writing fence/retirement`."""
    repo_root = Path(__file__).resolve().parents[1]
    doc_path = repo_root / "docs" / "GATE-RV-DESIGN.md"
    text = doc_path.read_text(encoding="utf-8")

    host_path_re = re.compile(
        r"(?<![A-Za-z0-9_])/(?:root|home|opt|srv|etc|var|Users)/[^\s`\"')>]+"
    )
    matches = host_path_re.findall(text)
    assert matches == [], f"MA: absolute host path leaked into design doc: {matches}"

    k10_match = re.search(
        r"\*\*Host acceptance line \(K-10, AMENDMENT-2 item 7\):\*\*.*?full pytest suite\.",
        text,
        flags=re.DOTALL,
    )
    assert k10_match is not None, "MA: K-10 Host acceptance line missing from design doc"
    k10_block = k10_match.group(0)
    assert re.search(r"\bowner\s*=\s*", k10_block) is None, (
        f"MA: K-10 acceptance line must use role-based wording, not an operator account name: {k10_block}"
    )
    low = k10_block.lower()
    for token in ("operator role", "host acceptance launcher", "primary", "secondary"):
        assert token in low, f"MA: expected role-based token {token!r} in K-10 block: {k10_block}"

    orphan_lines = [
        idx
        for idx, line in enumerate(text.splitlines(), 1)
        if line.strip() == "Before writing fence/retirement"
    ]
    assert orphan_lines == [], f"MA: orphan line wrap still present at lines {orphan_lines}"


# ---------------------------------------------------------------------------
# M4 (r1ao): docs/GATE-RV-DESIGN.md suite_shared.py acceptance pin matches current sha
# ---------------------------------------------------------------------------


def test_mustfail_m4_design_doc_suite_shared_pin_matches_new_sha():
    """M4 (MUST FAIL on core-r1an and core-r1ak):
    docs/GATE-RV-DESIGN.md must declare the updated suite_shared.py new sha
    `ab972e9041843020a31759f4121d07f67792f27c67cfa3b2d4d301f3efb05b03` (seed 16097)
    and must no longer declare the stale pre-S2-L2 sha `7c0912cc...`."""
    repo_root = Path(__file__).resolve().parents[1]
    text = (repo_root / "docs" / "GATE-RV-DESIGN.md").read_text(encoding="utf-8")
    stale_sha = "7c0912ccc32b143d86612ac40cc0c2831e1932817307479838640c53d3b0fc20"
    new_sha = "ab972e9041843020a31759f4121d07f67792f27c67cfa3b2d4d301f3efb05b03"
    assert stale_sha not in text, "M4: stale suite_shared.py sha still declared in GATE-RV-DESIGN.md"
    pin_match = re.search(
        r"old sha `[0-9a-f]{64}`,\s+new sha `([0-9a-f]{64})`, seed `16097`",
        text,
    )
    assert pin_match is not None, "M4: suite_shared.py re-pin declaration missing from GATE-RV-DESIGN.md"
    assert pin_match.group(1) == new_sha, (
        f"M4: expected suite_shared.py new sha {new_sha}, got {pin_match.group(1)}"
    )


# ---------------------------------------------------------------------------
# MB: K-7 retry under durability_uncertain calls ensure_durable(), never raise_to(same version)
# ---------------------------------------------------------------------------


def _setup_deferred_k7_open_v2(work_dir: Path, monkeypatch, rid_prefix: str):
    """Helper: open R1/R2 at v1, submit one-key stop s1, raise_to(R1, 2) and time out _stop_lock
    so open_v2 is left as an exact K-7 pending install."""
    g, pub, head, vp, fp, vs, fs, vd, fd = _setup_open_r1_r2(work_dir)
    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"{rid_prefix}-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).persisted is True

    open_v2 = rec(
        2,
        "open",
        scope(routes=("R1",), limit=80),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"{rid_prefix}-open-v2",
        cleared=(h1,),
    )
    pub.publish(open_v2)

    held = threading.Event()
    rel = threading.Event()

    def hold_stop_lock():
        g._stop_lock.acquire()
        held.set()
        rel.wait(timeout=10.0)
        g._stop_lock.release()

    th = threading.Thread(target=hold_stop_lock, daemon=True)
    orig_rj = g._read_verified_journal_stops

    def stall_once(route_id=None):
        res = orig_rj(route_id)
        if route_id == "R1" and not held.is_set():
            th.start()
            assert held.wait(timeout=5.0)
        return res

    with monkeypatch.context() as mp:
        mp.setattr(G, "_STOP_LOCK_TIMEOUT_SECONDS", 0.05)
        mp.setattr(g, "_read_verified_journal_stops", stall_once)
        try:
            out_deferred = g.submit(open_v2)
        finally:
            rel.set()
            if th.is_alive():
                th.join(timeout=5.0)

    assert out_deferred.applied is True and out_deferred.persisted is False
    assert vs.highest("R1") == 2
    assert g._routes["R1"].top.version == 1
    return g, pub, head, vp, fp, vs, fs, h1, open_v2


def test_mustfail_mb_k7_retry_under_durability_uncertain_calls_ensure_durable(tmp_path, monkeypatch):
    """MB (MUST FAIL on core-r1an and core-r1am):
    When a K-7 pending open install retries while `versions.durability_uncertain` is True:
    - Case A: transient fsync failure runs `ensure_durable()` BEFORE head-floor side effects,
      NEVER latches `_floor_write_error`, NEVER returns `applied=False`, and keeps `effective_scope` None.
    - Case B: once fsync heals, `ensure_durable()` IS called once, `raise_to()` is NOT called,
      and the retry converges cleanly.
    - Case C: freshness checks still run before installation (a stale head `rv['R1']=3` refuses).
    - Case D: a disk-write error on a sibling head-floor update during an exact K-7 retry still
      reports `applied=True, persisted=False` (never `applied=False`), stays fail-closed until
      floors flush, and converges after `reconcile(None)`."""
    g, _pub, head, vp, _fp, vs, _fs, h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "mb"), monkeypatch, "mb"
    )
    try:
        # Simulate durability uncertainty (both in-memory flag and on-disk marker).
        G._mark_uncertain_on_disk(vp)
        vs._durability_uncertain = True
        assert vs.durability_uncertain is True

        # Case A: transient fsync failure during ensure_durable() MUST keep applied=True, persisted=False
        # and MUST NOT latch _floor_write_error via _head_route_version_if_fresh().
        orig_fsync = G._fsync_path_and_parent

        def fail_vp_fsync(path):
            if Path(path) == vp:
                raise OSError(5, "transient eio")
            return orig_fsync(path)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_fsync_path_and_parent", fail_vp_fsync)
            out_fail = g.submit(open_v2)

        assert out_fail.applied is True and out_fail.persisted is False, (
            f"MB/K-7: retry under durability_uncertain must never return applied=False; got {out_fail}"
        )
        assert "retry submit()" in out_fail.reason
        assert g.floor_error is None, (
            f"MB/K-7: pre-head ensure_durable failure must not latch _floor_write_error: {g.floor_error}"
        )
        assert vs.durability_uncertain is True
        assert g._routes["R1"].top.version == 1
        # Check fail-closed refusal without invoking authorize()'s head-watermark fsync barrier.
        assert g.effective_scope("R1") is None
        assert vs.durability_uncertain is True

        # Case B: fsync barrier succeeds -> ensure_durable() called once, raise_to() NOT called, converges!
        ensure_calls = {"n": 0}
        raise_calls = {"n": 0}
        orig_ensure = vs.ensure_durable
        orig_raise = vs.raise_to

        def spy_ensure():
            ensure_calls["n"] += 1
            return orig_ensure()

        def spy_raise(*args, **kwargs):
            raise_calls["n"] += 1
            return orig_raise(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(vs, "ensure_durable", spy_ensure)
            mp.setattr(vs, "raise_to", spy_raise)
            out_ok = g.submit(open_v2)

        assert ensure_calls["n"] == 1, f"MB: expected ensure_durable() call, got {ensure_calls['n']}"
        assert raise_calls["n"] == 0, f"MB: must not call raise_to(same version) on retry; got {raise_calls['n']}"
        assert out_ok.applied is True and out_ok.persisted is True, f"MB: retry failed to converge: {out_ok}"
        assert vs.durability_uncertain is False
        assert g._routes["R1"].top == open_v2
        assert h1 not in g.one_key_hashes("R1")
        head.rv["R1"] = 2
        assert g.authorize("R1", "pay", amount=50).allow is True
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)

    # Case C: freshness checks are still enforced AFTER ensure_durable() runs and clears
    # uncertainty (asserting the barrier call distinguishes old core-r1an, which never called
    # ensure_durable() here and went straight into _head_route_version_if_fresh()).
    gc, _pubc, headc, vpc, _fpc, vsc, _fsc, _h1c, open_v2c = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "mb_stale_head"), monkeypatch, "mbc"
    )
    try:
        G._mark_uncertain_on_disk(vpc)
        vsc._durability_uncertain = True
        headc.rv["R1"] = 3
        ensure_calls_c = {"n": 0}
        orig_ensure_c = vsc.ensure_durable

        def spy_ensure_c():
            ensure_calls_c["n"] += 1
            return orig_ensure_c()

        with monkeypatch.context() as mp:
            mp.setattr(vsc, "ensure_durable", spy_ensure_c)
            out_stale = gc.submit(open_v2c)

        assert ensure_calls_c["n"] == 1, (
            f"MB Case C: expected pre-head ensure_durable() call before stale head refusal, "
            f"got {ensure_calls_c['n']}"
        )
        assert vsc.durability_uncertain is False
        assert out_stale.applied is False and "stale replay" in out_stale.reason, (
            f"MB: stale head must still refuse pending install: {out_stale}"
        )
        assert gc._routes["R1"].top.version == 1
        assert gc.authorize("R1", "pay", amount=1).allow is False
    finally:
        _close_if_supported(gc)

    # Case D: a disk-write error during head-floor persistence on a sibling route during exact K-7 retry
    # MUST NOT report applied=False, stays fail-closed, and converges after reconcile(None) flushes floors.
    gd, _pubd, headd, vpd, _fpd, vsd, _fsd, h1d, open_v2d = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "mb_head_floor_err"), monkeypatch, "mbd"
    )
    try:
        headd.rv["R2"] = 2
        orig_atomic = G._atomic_write_json

        def fail_vpd_write(path, payload):
            if Path(path) == vpd:
                raise OSError(5, "transient head-floor write eio")
            return orig_atomic(path, payload)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", fail_vpd_write)
            out_head_err = gd.submit(open_v2d)

        assert out_head_err.applied is True and out_head_err.persisted is False, (
            f"MB/K-7: head-floor write error on exact retry must never return applied=False; got {out_head_err}"
        )
        assert "retry submit()" in out_head_err.reason
        assert gd.floor_error is not None
        assert gd._routes["R1"].top.version == 1
        assert gd.authorize("R1", "pay", amount=1).allow is False

        # Repeating exact retry while _floor_write_error is still latched also stays applied=True, persisted=False.
        out_still_latched = gd.submit(open_v2d)
        assert out_still_latched.applied is True and out_still_latched.persisted is False
        assert gd._routes["R1"].top.version == 1

        # Once disk recovers and reconcile(None) flushes pending floors, exact retry converges cleanly.
        gd.reconcile(None)
        assert gd.floor_error is None
        out_conv = gd.submit(open_v2d)
        assert out_conv.applied is True and out_conv.persisted is True, f"MB/K-7 Case D failed to converge: {out_conv}"
        assert gd._routes["R1"].top == open_v2d
        assert h1d not in gd.one_key_hashes("R1")
        _assert_six_exits_open(gd, "R1")
    finally:
        _close_if_supported(gd)


# ---------------------------------------------------------------------------
# MC: legacy demotion drops the demoted revoke's own pending_clear (keeps unrelated intents)
# ---------------------------------------------------------------------------


def test_mustfail_mc_legacy_demotion_drops_own_pending_clear_only(tmp_path):
    """MC (MUST FAIL on core-r1am):
    Demoting a legacy self-spent two-key revoke back to `fence` MUST drop that demoted revoke's
    own `pending_clear` entry (matched by record identity) so `complete_clear()` cannot spend
    its named stops, while preserving unrelated `pending_clear` intents."""
    w = _subdir(tmp_path, "mc")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="mc-s1")
        h1 = G.record_hash(s1)
        s2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="mc-s2")
        h2 = G.record_hash(s2)
        assert g.submit(s1).persisted is True
        assert g.submit(s2).persisted is True

        # Legacy self-spent two-key revoke v2 that also left its own pending_clear[2] naming s1.
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="mc-legacy-rev2",
            cleared=(h1,),
        )
        h_rev2 = G.record_hash(rev_v2)
        pub.publish(rev_v2)

        # Unrelated normal two-key revoke v3 with pending_clear[3] naming s2 (must be preserved).
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="mc-unrelated-rev3",
            cleared=(h2,),
        )
        h_rev3 = G.record_hash(rev_v3)
        pub.publish(rev_v3)

        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R1"]["fence"] = {
            h1: {"record": G._record_to_dict(s1), "base_known": True},
            h2: {"record": G._record_to_dict(s2), "base_known": True},
        }
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_rev2]
        raw["routes"]["R1"]["spent_proofs"] = {h_rev2: G._record_to_dict(rev_v2)}
        raw["routes"]["R1"]["pending_clear"] = {
            "2": {"record": G._record_to_dict(rev_v2), "record_hash": h_rev2, "names": [h1]},
            "3": {"record": G._record_to_dict(rev_v3), "record_hash": h_rev3, "names": [h2]},
        }
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    g_re = _mk_verifier(
        w,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        assert g_re._fence_error is None, f"valid legacy demotion must not brick store: {g_re._fence_error}"
        assert h_rev2 in g_re.one_key_hashes("R1")
        assert h_rev2 not in g_re._routes["R1"].spent
        assert 2 not in g_re._routes["R1"].pending_clear, (
            "MC: demoted legacy revoke's own pending_clear MUST NOT be restored"
        )
        assert g_re.complete_clear("R1", 2) is False
        assert h1 in g_re.one_key_hashes("R1"), "MC: stop named only by demoted revoke must remain active"

        # Unrelated pending_clear[3] MUST still be preserved and able to clear s2.
        assert 3 in g_re._routes["R1"].pending_clear, "MC: unrelated pending_clear intent must be preserved"
        assert g_re.complete_clear("R1", 3) is True
        assert h2 not in g_re.one_key_hashes("R1") and h2 in g_re._routes["R1"].spent
        assert h1 in g_re.one_key_hashes("R1") and h_rev2 in g_re.one_key_hashes("R1")

        # Defense-in-depth: even if pending_clear[2] were present in memory while h_rev2 is in fence,
        # complete_clear("R1", 2) must refuse and leave h1 active.
        g_re._routes["R1"].pending_clear[2] = (rev_v2, rev_v2.cleared_one_key_ids)
        assert g_re.complete_clear("R1", 2) is False
        assert h1 in g_re.one_key_hashes("R1")
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)


# ---------------------------------------------------------------------------
# MD: named clearing requires clearing version strictly above fallback two-key stop version
# ---------------------------------------------------------------------------


def test_mustfail_md_named_clearing_requires_version_above_fallback_two_key_stop(tmp_path):
    """MD (MUST FAIL on core-r1am):
    Named clearing on BOTH paths (`_submit_locked` open/widen AND `complete_clear`) MUST
    require `clearing_version > fallback.version` for fallback two-key stops in `state.fence`,
    while still allowing one-key stops at equal/higher version to clear by name."""
    # Part A: _submit_locked (open/widen) path
    g1, pub1, head1, _vp1, _fp1, _vs1, _fs1, _vd1, _fd1 = _setup_open_r1_r2(_subdir(tmp_path, "md_submit"))
    try:
        s_v3 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="md-onekey-v3")
        h_s3 = G.record_hash(s_v3)
        assert g1.submit(s_v3).persisted is True

        # Offline contended fallback two-key revoke at version 3 (does NOT raise VersionStore floor).
        fb_v3 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="md-fb-v3")
        h_fb3 = G.record_hash(fb_v3)
        o_fb = _submit_while_op_lock_held(g1, fb_v3)
        assert o_fb.applied is True and o_fb.persisted is True
        assert h_fb3 in g1.one_key_hashes("R1")

        # Lower-version open v2 names BOTH s_v3 (one-key) and fb_v3 (fallback two-key v3):
        # s_v3 clears cleanly, fb_v3 MUST stay active in fence!
        open_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-open-v2",
            cleared=(h_s3, h_fb3),
        )
        pub1.publish(open_v2)
        assert g1.submit(open_v2).applied is True
        assert h_s3 not in g1.one_key_hashes("R1") and h_s3 in g1._routes["R1"].spent
        assert h_fb3 in g1.one_key_hashes("R1"), "MD: v2 open MUST NOT clear v3 fallback two-key stop"
        assert h_fb3 not in g1._routes["R1"].spent
        assert g1.authorize("R1", "pay", amount=1).allow is False

        # Equal-version open v3 naming fb_v3: STILL MUST NOT clear fb_v3 (requires strictly higher).
        open_v3 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-open-v3",
            cleared=(h_fb3,),
        )
        pub1.publish(open_v3)
        assert g1.submit(open_v3).applied is True
        assert h_fb3 in g1.one_key_hashes("R1"), "MD: v3 open MUST NOT clear v3 fallback two-key stop"
        assert h_fb3 not in g1._routes["R1"].spent
        assert g1.authorize("R1", "pay", amount=1).allow is False

        # Strictly higher open v4 naming fb_v3: clears fb_v3 cleanly and reopens R1!
        open_v4 = rec(
            4,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-open-v4",
            cleared=(h_fb3,),
        )
        pub1.publish(open_v4)
        out_v4 = g1.submit(open_v4)
        assert out_v4.applied is True and out_v4.persisted is True
        assert h_fb3 not in g1.one_key_hashes("R1") and h_fb3 in g1._routes["R1"].spent
        head1.rv["R1"] = 4
        assert g1.reconcile("R1").applied is True
        assert g1.authorize("R1", "pay", amount=50).allow is True
        _assert_six_exits_open(g1, "R1")
    finally:
        _close_if_supported(g1)

    # Part B: complete_clear path
    g2, pub2, _head2, _vp2, _fp2, _vs2, _fs2, _vd2, _fd2 = _setup_open_r1_r2(_subdir(tmp_path, "md_clear"))
    try:
        fb_v3 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="md-cc-fb-v3")
        h_fb3 = G.record_hash(fb_v3)
        assert _submit_while_op_lock_held(g2, fb_v3).persisted is True

        # v2 two-key revoke naming v3 fallback stop -> complete_clear MUST refuse and keep fb_v3 active.
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-cc-rev-v2",
            cleared=(h_fb3,),
        )
        pub2.publish(rev_v2)
        assert g2.submit(rev_v2).applied is True
        assert g2.complete_clear("R1", 2) is False, "MD: v2 complete_clear MUST NOT clear v3 fallback stop"
        assert h_fb3 in g2.one_key_hashes("R1") and h_fb3 not in g2._routes["R1"].spent

        # v3 two-key revoke naming v3 fallback stop -> complete_clear MUST still refuse (3 <= 3).
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-cc-rev-v3",
            cleared=(h_fb3,),
        )
        pub2.publish(rev_v3)
        assert g2.submit(rev_v3).applied is True
        assert g2.complete_clear("R1", 3) is False, "MD: v3 complete_clear MUST NOT clear v3 fallback stop"
        assert h_fb3 in g2.one_key_hashes("R1") and h_fb3 not in g2._routes["R1"].spent

        # v4 two-key revoke naming v3 fallback stop -> complete_clear succeeds and clears fb_v3!
        rev_v4 = rec(
            4,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="md-cc-rev-v4",
            cleared=(h_fb3,),
        )
        pub2.publish(rev_v4)
        assert g2.submit(rev_v4).applied is True
        assert g2.complete_clear("R1", 4) is True, (
            f"MD: v4 complete_clear must clear v3 fallback stop: {g2.last_complete_clear_reason}"
        )
        assert h_fb3 not in g2.one_key_hashes("R1") and h_fb3 in g2._routes["R1"].spent
        _assert_six_exits_open(g2, "R1")
    finally:
        _close_if_supported(g2)


# ---------------------------------------------------------------------------
# ME: M1 post-scope test publishes v2 only AFTER reader captures scope, so two-pause runs
# ---------------------------------------------------------------------------


def test_mustfail_me_m1_post_scope_publishes_after_reader_and_runs_two_pause(tmp_path, monkeypatch):
    """ME (MUST FAIL on core-r1am):
    1. In `tests/test_core_r1al_fixes.py`, `pub2.publish(rev2)` MUST occur AFTER `after_scope.wait(`
       so the reader enters `_effective_scope` and captures an open scope before v2 is published.
    2. Running the `two_key_revoke` parameter of
       `test_m1_final_non_io_recheck_and_writer_top_before_pending_pop` completes without
       `after_scope.wait` timing out, so both Part 2 (post-scope re-check) and Part 4 (K-8
       two-pause writer check) actually execute."""
    r1al_path = Path(__file__).resolve().parent / "test_core_r1al_fixes.py"
    src = r1al_path.read_text(encoding="utf-8")
    wait_pos = src.find("after_scope.wait(")
    pub_pos = src.find("pub2.publish(rev2)")
    assert wait_pos != -1 and pub_pos != -1, "ME: expected M1 post-scope hooks in test_core_r1al_fixes.py"
    assert pub_pos > wait_pos, (
        "ME: pub2.publish(rev2) MUST happen after after_scope.wait(...) so reader captures open scope first"
    )

    _r1al_m1_post_scope_test(
        _subdir(tmp_path, "me_live"), monkeypatch, "two_key_revoke"
    )


# ---------------------------------------------------------------------------
# MF: partly invalid legacy A+B proof trips corruption latch, never passes as migration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        "forged_b_sig",
        "unpinned_second_key",
        "same_slot_a_plus_spare_a",
        "forged_b_in_both_fence_and_spent",
        "valid_fence_copy_masks_forged_spent_proof",
    ],
)
def test_mustfail_mf_partly_invalid_legacy_ab_proof_trips_corruption_latch(tmp_path, variant):
    """MF (MUST FAIL on core-r1an for valid_fence_copy_masks_forged_spent_proof, and on core-r1am):
    A legacy self-spent two-key revoke in `spent_proofs` whose second signature is invalid,
    unpinned, or from the same slot (two configured confirmed aliases of slot A) MUST trip the
    corruption latch (`_fence_error is not None`) on reload instead of passing as an ordinary
    migration — even when an overlapping valid A+B copy with the same unsigned digest is present
    in `fence`."""
    w = _subdir(tmp_path, f"mf_{variant}")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        base_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"mf-bad-{variant}",
        )
        if variant in (
            "forged_b_sig",
            "forged_b_in_both_fence_and_spent",
            "valid_fence_copy_masks_forged_spent_proof",
        ):
            bad_rev = base_rev.with_signatures((sign(KEY_A, base_rev), (KEY_B, "sig|forged")))
        elif variant == "unpinned_second_key":
            rogue = "pub-rogue"
            bad_rev = base_rev.with_signatures((sign(KEY_A, base_rev), sign(rogue, base_rev)))
        else:
            bad_rev = base_rev.with_signatures((sign(KEY_A, base_rev), sign(SPARE_A, base_rev)))

        h_bad = G.record_hash(bad_rev)
        assert G.record_hash(base_rev) == h_bad
        raw = json.loads(fp.read_text(encoding="utf-8"))
        if variant == "valid_fence_copy_masks_forged_spent_proof":
            # Overlapping valid A+B copy in fence MUST NOT mask the forged B signature on spent_proofs.
            raw["routes"]["R1"]["fence"] = {
                h_bad: {"record": G._record_to_dict(base_rev), "base_known": True}
            }
        elif variant == "forged_b_in_both_fence_and_spent":
            raw["routes"]["R1"]["fence"] = {
                h_bad: {"record": G._record_to_dict(bad_rev), "base_known": True}
            }
        else:
            raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_bad]
        raw["routes"]["R1"]["spent_proofs"] = {h_bad: G._record_to_dict(bad_rev)}
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    if variant == "same_slot_a_plus_spare_a":
        # L2 (r1ao): configure SPARE_A as a confirmed slot-A alias so both signers are valid slot-A keys.
        pins_with_spares = G.Pins(key_a=KEY_A, key_b=KEY_B, spare_a=SPARE_A, spare_b=SPARE_B)
        assert pins_with_spares.admitted_two_key_slot_of(KEY_A) == "A"
        assert pins_with_spares.admitted_two_key_slot_of(SPARE_A) == "A"
        g_re = G.GateVerifier(
            pins=pins_with_spares,
            verify=verify,
            versions=G.VersionStore(vp),
            fence_store=G.FenceStore(fp),
            head=head,
            public_records=pub,
            clock=lambda: NOW,
            enforcer_set=("e1",),
            enforcer_id="e1",
            known_routes=("R1", "R2"),
        )
    else:
        g_re = _mk_verifier(
            w,
            "e1",
            pub,
            head,
            enforcers=("e1",),
            known_routes=("R1", "R2"),
            versions=G.VersionStore(vp),
            fence_store=G.FenceStore(fp),
        )
    try:
        assert g_re._fence_error is not None, (
            f"MF ({variant}): partly invalid legacy A+B proof MUST trip corruption latch (_fence_error)"
        )
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        assert g_re.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)


# ---------------------------------------------------------------------------
# r1ap M2: identical stale K-7 retry stays applied=False across latched floor write error
# ---------------------------------------------------------------------------


def test_mustfail_r1ap_m2_stale_k7_retry_stays_false_across_latched_floor_error(tmp_path, monkeypatch):
    """r1ap M2 (MUST FAIL on core-r1ao):
    An identical stale K-7 retry MUST report `applied=False` consistently on EVERY call even
    after a failed head-floor or public-floor write latches `_floor_write_error`:
    - Part A (head watermark): `head.rv['R1']=3`, fail the head-floor write on first `submit(open_v2)`,
      submit identical `open_v2` again while `_floor_write_error` is latched -> BOTH return `applied=False`.
    - Part B (public watermark): publish `open_v3`, fail the public-floor write on first `submit(open_v2)`,
      submit identical `open_v2` again while `_floor_write_error` is latched -> BOTH return `applied=False`."""
    # Part A: stale head watermark retained in memory after head-floor write failure.
    g, _pub, head, vp, _fp, _vs, _fs, _h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ap_m2_head"), monkeypatch, "m2h"
    )
    try:
        head.rv["R1"] = 3
        orig_atomic = G._atomic_write_json

        def fail_vp_write(path, payload):
            if Path(path) == vp:
                raise OSError(5, "transient head-floor write eio")
            return orig_atomic(path, payload)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", fail_vp_write)
            out1 = g.submit(open_v2)

        assert out1.applied is False and "stale replay" in out1.reason, (
            f"r1ap M2 (head): first stale retry must return applied=False; got {out1}"
        )
        assert g.floor_error is not None
        assert g._head_observed_floors.get("R1", 0) == 3
        assert g._routes["R1"].top.version == 1

        # Identical second submit while _floor_write_error is latched MUST STILL return applied=False.
        out2 = g.submit(open_v2)
        assert out2.applied is False and "stale replay" in out2.reason, (
            f"r1ap M2 (head): second identical stale retry flipped outcome; got {out2}"
        )
        assert g._routes["R1"].top.version == 1
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)

    # Part B: stale public watermark retained in memory after public-floor write failure.
    gp, pubp, _headp, vpp, _fpp, _vsp, _fsp, _h1p, open_v2p = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ap_m2_pub"), monkeypatch, "m2p"
    )
    try:
        open_v3 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="m2p-open-v3",
        )
        pubp.publish(open_v3)
        orig_atomic_p = G._atomic_write_json

        def fail_vpp_write(path, payload):
            if Path(path) == vpp:
                raise OSError(5, "transient public-floor write eio")
            return orig_atomic_p(path, payload)

        with monkeypatch.context() as mp:
            mp.setattr(G, "_atomic_write_json", fail_vpp_write)
            out_p1 = gp.submit(open_v2p)

        assert out_p1.applied is False and "CD-P-2300" in out_p1.reason, (
            f"r1ap M2 (public): first stale retry must return applied=False; got {out_p1}"
        )
        assert gp.floor_error is not None
        assert gp._public_observed_floors.get("R1", 0) == 3
        assert gp._routes["R1"].top.version == 1

        # Identical second submit while _floor_write_error is latched MUST STILL return applied=False.
        out_p2 = gp.submit(open_v2p)
        assert out_p2.applied is False and "CD-P-2300" in out_p2.reason, (
            f"r1ap M2 (public): second identical stale retry flipped outcome; got {out_p2}"
        )
        assert gp._routes["R1"].top.version == 1
        assert gp.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(gp, "R1")
    finally:
        _close_if_supported(gp)


# ---------------------------------------------------------------------------
# r1ap M3: save_route must not drop unverified legacy spent proof or clear latch on reload
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        "forged_b_sig",
        "valid_fence_copy_masks_forged_spent_proof",
    ],
)
def test_mustfail_r1ap_m3_save_route_preserves_unverified_legacy_proof_and_keeps_latch(
    tmp_path, variant
):
    """r1ap M3 (MUST FAIL on core-r1ao):
    When a route in `FenceStore` holds an unverified/forged legacy self-spent two-key revoke:
    1. An ordinary one-key stop submitted while `_fence_error` is latched MUST NOT cause
       `save_route()` to overwrite the route and drop the original `spent`/`spent_proofs` entry
       (the new stop stays active in memory and crash-durable in the side stop journal).
    2. A subsequent reload via `reconcile(None)` AND a fresh `GateVerifier` restart MUST keep
       `_fence_error` latched (never healing unverified) and keep both R1 and R2 value acts denied.
    3. A direct `FenceStore.save_route()` call without verified legacy-proof evidence MUST refuse
       with `GateRefused` and leave the stored `spent_proofs` intact on disk."""
    w = _subdir(tmp_path, f"r1ap_m3_{variant}")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        base_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"m3-bad-{variant}",
        )
        bad_rev = base_rev.with_signatures((sign(KEY_A, base_rev), (KEY_B, "sig|forged")))
        h_bad = G.record_hash(bad_rev)
        assert G.record_hash(base_rev) == h_bad

        raw = json.loads(fp.read_text(encoding="utf-8"))
        if variant == "valid_fence_copy_masks_forged_spent_proof":
            raw["routes"]["R1"]["fence"] = {
                h_bad: {"record": G._record_to_dict(base_rev), "base_known": True}
            }
        else:
            raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_bad]
        raw["routes"]["R1"]["spent_proofs"] = {h_bad: G._record_to_dict(bad_rev)}
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    s_new = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A,),
        route="R1",
        rid=f"m3-stop-{variant}",
    )
    h_new = G.record_hash(s_new)

    g_re = _mk_verifier(
        w,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        assert g_re._fence_error is not None, f"r1ap M3 ({variant}): initial load must latch _fence_error"

        # Ordinary stop persistence must NOT rewrite away the unverified legacy spent proof.
        out_stop = g_re.submit(s_new)
        assert out_stop.applied is True and out_stop.persisted is False, (
            f"r1ap M3 ({variant}): stop must apply in memory/journal without rewriting unverified store; got {out_stop}"
        )
        assert h_new in g_re.one_key_hashes("R1")

        disk_after = json.loads(fp.read_text(encoding="utf-8"))
        assert h_bad in disk_after["routes"]["R1"]["spent"], (
            f"r1ap M3 ({variant}): save_route dropped unverified legacy spent entry"
        )
        assert h_bad in disk_after["routes"]["R1"]["spent_proofs"], (
            f"r1ap M3 ({variant}): save_route dropped unverified legacy spent_proofs entry"
        )

        # Reload via reconcile(None) MUST NOT clear the corruption latch unverified.
        out_rec = g_re.reconcile(None)
        assert out_rec.applied is False, f"r1ap M3 ({variant}): reconcile must refuse while latch stands; got {out_rec}"
        assert g_re._fence_error is not None, (
            f"r1ap M3 ({variant}): reload cleared _fence_error unverified after stop save"
        )
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        assert g_re.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)

    # Fresh restart MUST still see the original forged proof and latch _fence_error.
    g_re2 = _mk_verifier(
        w,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    try:
        assert g_re2._fence_error is not None, (
            f"r1ap M3 ({variant}): fresh restart cleared _fence_error unverified"
        )
        assert g_re2.authorize("R1", "pay", amount=1).allow is False
        assert g_re2.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re2, "R1")
    finally:
        _close_if_supported(g_re2)

    # Direct FenceStore.save_route() without verified legacy evidence MUST also refuse and preserve disk.
    fs_direct = G.FenceStore(fp)
    try:
        with pytest.raises(G.GateRefused, match="unverified legacy self-spent"):
            fs_direct.save_route("R1", {h_new: G._Admitted(s_new, h_new, True)}, set(), {})
        disk_direct = json.loads(fp.read_text(encoding="utf-8"))
        assert h_bad in disk_direct["routes"]["R1"]["spent_proofs"]
    finally:
        _close_if_supported(fs_direct)


# ---------------------------------------------------------------------------
# r1ap L1: version-store READ fault on exact K-7 retry must not report applied=False
# ---------------------------------------------------------------------------


def test_mustfail_r1ap_l1_k7_retry_version_store_read_fault_stays_applied_true(tmp_path, monkeypatch):
    """r1ap L1 (MUST FAIL on core-r1ao):
    When an exact K-7 pending open install retries while `VersionStore` suffers a READ fault
    (`vs.down = True`), `submit()` MUST report `applied=True, persisted=False` (never
    `applied=False` after `raise_to()` succeeded), stay fail-closed without installing `top`,
    and converge cleanly once the version store becomes readable again."""
    g, _pub, head, _vp, _fp, vs, _fs, h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ap_l1"), monkeypatch, "l1"
    )
    try:
        vs.down = True
        out_read_fault = g.submit(open_v2)
        assert out_read_fault.applied is True and out_read_fault.persisted is False, (
            f"r1ap L1: version-store read fault on exact K-7 retry must never return applied=False; "
            f"got {out_read_fault}"
        )
        assert "retry submit()" in out_read_fault.reason
        assert g._routes["R1"].top.version == 1
        assert g.authorize("R1", "pay", amount=1).allow is False

        vs.down = False
        out_ok = g.submit(open_v2)
        assert out_ok.applied is True and out_ok.persisted is True, (
            f"r1ap L1: exact K-7 retry failed to converge after version-store read recovery: {out_ok}"
        )
        assert g._routes["R1"].top == open_v2
        assert h1 not in g.one_key_hashes("R1")
        head.rv["R1"] = 2
        assert g.authorize("R1", "pay", amount=50).allow is True
        _assert_six_exits_open(g, "R1")
    finally:
        vs.down = False
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# r1aq M1: identical stale K-7 retry during store outage retains disk-read head/public floors
# ---------------------------------------------------------------------------


def test_mustfail_r1aq_m1_stale_k7_retry_retains_disk_floor_across_store_outage(
    tmp_path, monkeypatch
):
    """r1aq M1 (MUST FAIL on core-r1ap):
    When an exact K-7 retry observes a higher head floor (Part A) or public floor (Part B)
    already persisted in VersionStore (cached in `_head_persisted_floors` / `_public_persisted_floors`,
    NOT in `_head_observed_floors` / `_public_observed_floors`), a subsequent identical retry
    during a version-store outage (`vs.down = True`) MUST NOT forget that retained higher floor
    and MUST keep reporting `applied=False`."""
    # Part A: higher head floor read from disk -> cached in _head_persisted_floors -> store outage.
    g, _pub, _head, _vp, _fp, vs, _fs, _h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1aq_m1_head"), monkeypatch, "aqm1h"
    )
    try:
        vs.record_head_floor("R1", 3)
        assert g._head_observed_floors.get("R1", 0) < 3

        out1 = g.submit(open_v2)
        assert out1.applied is False and "stale replay" in out1.reason, (
            f"r1aq M1 (head): first stale retry must return applied=False; got {out1}"
        )
        assert g._head_persisted_floors.get("R1", 0) == 3
        assert g._head_observed_floors.get("R1", 0) < 3
        assert g._routes["R1"].top.version == 1

        # Store outage on identical retry MUST NOT forget _head_persisted_floors["R1"] == 3.
        vs.down = True
        out2 = g.submit(open_v2)
        assert out2.applied is False and "stale replay" in out2.reason, (
            f"r1aq M1 (head): identical stale retry during store outage forgot retained floor; got {out2}"
        )
        assert g._routes["R1"].top.version == 1
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        vs.down = False
        _close_if_supported(g)

    # Part B (sibling path): higher public floor read from disk -> cached -> store outage.
    gp, _pubp, _headp, _vpp, _fpp, vsp, _fsp, _h1p, open_v2p = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1aq_m1_pub"), monkeypatch, "aqm1p"
    )
    try:
        vsp.record_public_floor("R1", 3)
        assert gp._public_observed_floors.get("R1", 0) < 3

        out_p1 = gp.submit(open_v2p)
        assert out_p1.applied is False and "CD-P-2300" in out_p1.reason, (
            f"r1aq M1 (public): first stale retry must return applied=False; got {out_p1}"
        )
        assert gp._public_observed_floors.get("R1", 0) < 3
        assert gp._routes["R1"].top.version == 1

        vsp.down = True
        out_p2 = gp.submit(open_v2p)
        assert out_p2.applied is False and "CD-P-2300" in out_p2.reason, (
            f"r1aq M1 (public): identical stale retry during store outage forgot retained floor; got {out_p2}"
        )
        assert gp._routes["R1"].top.version == 1
        assert gp.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(gp, "R1")
    finally:
        vsp.down = False
        _close_if_supported(gp)


# ---------------------------------------------------------------------------
# r1aq M2: cached legacy-proof verification must not survive pin change or failed reload
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("order", ["reload_then_stop", "stop_before_reload"])
def test_mustfail_r1aq_m2_pin_change_invalidates_cached_legacy_proof_and_keeps_latch(
    tmp_path, order
):
    """r1aq M2 (MUST FAIL on core-r1ap):
    1. Load a valid legacy self-spent two-key revoke (A+B) under initial confirmed pins -> verifies
       cleanly (`_fence_error is None`), while the legacy proof remains on disk.
    2. Change `g.pins` so `KEY_B` is now unconfirmed (legacy A+B proof no longer verifies under
       current pins, though A alone still satisfies one-key verification).
    3. Whether a reload runs before the ordinary stop (`reload_then_stop`) or the stop arrives
       before reload (`stop_before_reload`), `save_route()` MUST refuse to rewrite the route with
       typed refusal `save_route: unverified_legacy_proof`, leaving `spent`/`spent_proofs` on disk.
    4. Subsequent reload (`reconcile(None)`) AND fresh `GateVerifier` restart under the new pins
       MUST keep `_fence_error` latched and keep R1/R2 value acts denied (with 6 exits open)."""
    w = _subdir(tmp_path, f"r1aq_m2_{order}")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        leg_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"aqm2-leg-{order}",
        )
        h_leg = G.record_hash(leg_rev)
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_leg]
        raw["routes"]["R1"]["spent_proofs"] = {h_leg: G._record_to_dict(leg_rev)}
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    g_re = _mk_verifier(
        w,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=G.FenceStore(fp),
    )
    unconfirmed_b_pins = G.Pins(
        key_a=KEY_A,
        key_b=KEY_B,
        unconfirmed=frozenset({KEY_B}),
    )
    try:
        assert g_re._fence_error is None, (
            f"r1aq M2 ({order}): initial load under valid A+B pins should succeed: {g_re._fence_error}"
        )
        assert h_leg in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent_proofs"]

        # Change pins so KEY_B is unconfirmed -> cached verification MUST be invalidated.
        g_re.pins = unconfirmed_b_pins

        if order == "reload_then_stop":
            out_rec1 = g_re.reconcile(None)
            assert out_rec1.applied is False, (
                f"r1aq M2 ({order}): reload under changed pins must reject legacy proof; got {out_rec1}"
            )
            assert g_re._fence_error is not None

        # Submit an ordinary one-key stop signed by KEY_A: MUST NOT overwrite disk legacy proof.
        s_new = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid=f"aqm2-stop-{order}",
        )
        h_new = G.record_hash(s_new)
        out_stop = g_re.submit(s_new)
        assert out_stop.applied is True and out_stop.persisted is False, (
            f"r1aq M2 ({order}): stop must stay journal-only after pin change invalidates legacy proof; "
            f"got {out_stop}"
        )
        assert h_new in g_re.one_key_hashes("R1")
        assert g_re._fence_error is not None and "unverified_legacy_proof" in g_re._fence_error, (
            f"r1aq M2 ({order}): expected typed unverified_legacy_proof refusal; got {g_re._fence_error}"
        )

        disk_after = json.loads(fp.read_text(encoding="utf-8"))
        assert h_leg in disk_after["routes"]["R1"]["spent"], (
            f"r1aq M2 ({order}): save_route dropped legacy spent entry after pin change"
        )
        assert h_leg in disk_after["routes"]["R1"]["spent_proofs"], (
            f"r1aq M2 ({order}): save_route dropped legacy spent_proofs entry after pin change"
        )

        # Reload MUST NOT clear store-wide latch under the new pins.
        out_rec2 = g_re.reconcile(None)
        assert out_rec2.applied is False, (
            f"r1aq M2 ({order}): reconcile must stay refused while legacy proof fails current pins; "
            f"got {out_rec2}"
        )
        assert g_re._fence_error is not None, (
            f"r1aq M2 ({order}): reload cleared _fence_error unverified after pin change"
        )
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        assert g_re.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)

    # Fresh restart under the changed pins MUST still latch _fence_error.
    g_re2 = G.GateVerifier(
        pins=unconfirmed_b_pins,
        verify=verify,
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
        assert g_re2._fence_error is not None, (
            f"r1aq M2 ({order}): fresh restart under changed pins cleared _fence_error unverified"
        )
        assert g_re2.authorize("R1", "pay", amount=1).allow is False
        assert g_re2.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re2, "R1")
    finally:
        _close_if_supported(g_re2)


# ---------------------------------------------------------------------------
# r1aq L1: version-store read fault AFTER precheck must not report applied=False on exact K-7 retry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("site", ["head_route_version", "public_highest"])
def test_mustfail_r1aq_l1_k7_retry_read_fault_after_precheck_stays_applied_true(
    tmp_path, monkeypatch, site
):
    """r1aq L1 (MUST FAIL on core-r1ap):
    When an exact K-7 pending open install passes the precheck and THEN suffers a version-store
    READ fault inside `_head_route_version_if_fresh()` (or `_public_highest_version()`),
    `submit()` MUST still report `applied=True, persisted=False` (never `applied=False`), keep
    the route fail-closed without installing `top`, and converge once reads succeed."""
    g, _pub, head, _vp, _fp, vs, _fs, h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, f"r1aq_l1_{site}"), monkeypatch, f"aql1-{site}"
    )
    try:
        calls = {"n": 0}
        if site == "head_route_version":
            orig_fn = vs.head_floor
            attr_name = "head_floor"
        else:
            orig_fn = vs.public_floor
            attr_name = "public_floor"

        def fail_after_precheck(route_id):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise G.GateRefused("the version store is not available")
            return orig_fn(route_id)

        with monkeypatch.context() as mp:
            mp.setattr(vs, attr_name, fail_after_precheck)
            out_fault = g.submit(open_v2)

        assert calls["n"] >= 2, f"r1aq L1 ({site}): expected post-precheck read call, got {calls['n']}"
        assert out_fault.applied is True and out_fault.persisted is False, (
            f"r1aq L1 ({site}): post-precheck version-store read fault on exact K-7 retry must "
            f"never return applied=False; got {out_fault}"
        )
        assert "retry submit()" in out_fault.reason
        assert g.floor_error is None
        assert g._routes["R1"].top.version == 1
        assert g.authorize("R1", "pay", amount=1).allow is False

        out_ok = g.submit(open_v2)
        assert out_ok.applied is True and out_ok.persisted is True, (
            f"r1aq L1 ({site}): exact K-7 retry failed to converge after recovery: {out_ok}"
        )
        assert g._routes["R1"].top == open_v2
        assert h1 not in g.one_key_hashes("R1")
        head.rv["R1"] = 2
        assert g.authorize("R1", "pay", amount=50).allow is True
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# r1aq L3: typed refusal message in save_route + operator note in docs/GATE-RV-DESIGN.md
# ---------------------------------------------------------------------------


def test_r1aq_l3_unverified_legacy_proof_typed_refusal_and_design_doc(tmp_path):
    """r1aq L3: `FenceStore.save_route()` emits the clear typed refusal
    `save_route: unverified_legacy_proof:` when a route holds an unverified legacy self-spent
    proof, and `docs/GATE-RV-DESIGN.md` documents this fail-closed availability behavior."""
    repo_root = Path(__file__).resolve().parents[1]
    doc_text = (repo_root / "docs" / "GATE-RV-DESIGN.md").read_text(encoding="utf-8")
    assert "unverified_legacy_proof" in doc_text, (
        "r1aq L3: docs/GATE-RV-DESIGN.md must document the save_route: unverified_legacy_proof refusal"
    )
    assert "side stop journal" in doc_text.lower() and "persisted=False" in doc_text

    w = _subdir(tmp_path, "r1aq_l3")
    g, _pub, _head, _vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        leg_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="aql3-leg",
        )
        h_leg = G.record_hash(leg_rev)
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_leg]
        raw["routes"]["R1"]["spent_proofs"] = {h_leg: G._record_to_dict(leg_rev)}
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    s_new = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="aql3-stop")
    h_new = G.record_hash(s_new)
    fs_direct = G.FenceStore(fp)
    try:
        with pytest.raises(G.GateRefused, match=r"save_route: unverified_legacy_proof:"):
            fs_direct.save_route("R1", {h_new: G._Admitted(s_new, h_new, True)}, set(), {})
    finally:
        _close_if_supported(fs_direct)


# ---------------------------------------------------------------------------
# r1ar item 1: pin setter serialized with reload-merge and save (typed refusal in flight)
# ---------------------------------------------------------------------------


def test_mustfail_r1ar_1_pin_change_refuses_in_flight_reload_and_save_keeps_latch(
    tmp_path, monkeypatch
):
    """r1ar item 1 (MUST FAIL on core-r1aq):
    1. Part A (reload-merge): attempting `g.pins = new_pins` while `_load_fence_store()` is
       merging under `_stop_lock` (before `_fence_error = None`) MUST refuse with typed
       `GateRefused` (`pins: pin_change_in_flight:`) and MUST NOT clear `_fence_error` under
       the new pins.
    2. Part B (save_route): attempting `g.pins = new_pins` while `save_route()` is executing
       `_write_raw()` MUST refuse with typed `GateRefused` (`pins: pin_change_in_flight:`) and
       leave `g.pins` unchanged until the save finishes."""
    unconfirmed_b_pins = G.Pins(
        key_a=KEY_A,
        key_b=KEY_B,
        unconfirmed=frozenset({KEY_B}),
    )

    # Part A: pin change attempted during reload-merge.
    wa = _subdir(tmp_path, "r1ar_1_reload")
    g0, pub_a, head_a, vp_a, fp_a, _vs0, _fs0, _vd0, _fd0 = _setup_open_r1_r2(wa)
    try:
        leg_a = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ar1-leg-a",
        )
        h_leg_a = G.record_hash(leg_a)
        raw_a = json.loads(fp_a.read_text(encoding="utf-8"))
        raw_a["routes"]["R1"]["fence"] = {}
        raw_a["routes"]["R1"]["uncommitted_stops"] = []
        raw_a["routes"]["R1"]["spent"] = [h_leg_a]
        raw_a["routes"]["R1"]["spent_proofs"] = {h_leg_a: G._record_to_dict(leg_a)}
        fp_a.write_text(json.dumps(raw_a), encoding="utf-8")
    finally:
        _close_if_supported(g0)

    g_re = _mk_verifier(
        wa,
        "e1",
        pub_a,
        head_a,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp_a),
        fence_store=G.FenceStore(fp_a),
    )
    try:
        orig_pins = g_re.pins
        g_re._fence_error = "injected transient latch before reload"
        drain_calls = {"n": 0}
        caught_a: list[Exception] = []
        orig_drain = g_re._drain_pending_stops_under_stop_lock

        def hijack_pin_during_merge(*args, **kwargs):
            drain_calls["n"] += 1
            if drain_calls["n"] == 2:
                try:
                    g_re.pins = unconfirmed_b_pins
                except G.GateRefused as exc:
                    caught_a.append(exc)
            return orig_drain(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(g_re, "_drain_pending_stops_under_stop_lock", hijack_pin_during_merge)
            g_re.reconcile(None)

        assert drain_calls["n"] >= 2, f"r1ar 1A: expected reload merge drain call, got {drain_calls['n']}"
        assert len(caught_a) == 1 and "pin_change_in_flight" in str(caught_a[0]), (
            f"r1ar 1A: pin change during reload-merge must refuse with pin_change_in_flight; "
            f"caught={caught_a}, pins={g_re.pins}"
        )
        assert g_re.pins == orig_pins, "r1ar 1A: pins must remain unchanged during in-flight reload"

        # Once reload finishes, pin change succeeds and subsequent reload latches _fence_error.
        g_re.pins = unconfirmed_b_pins
        out_after = g_re.reconcile(None)
        assert out_after.applied is False and g_re._fence_error is not None
        assert g_re.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g_re, "R1")
    finally:
        _close_if_supported(g_re)

    # Part B: pin change attempted during save_route file write (_write_raw).
    wb = _subdir(tmp_path, "r1ar_1_save")
    g1, pub_b, head_b, vp_b, fp_b, _vs1, _fs1, _vd1, _fd1 = _setup_open_r1_r2(wb)
    try:
        leg_b = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ar1-leg-b",
        )
        h_leg_b = G.record_hash(leg_b)
        raw_b = json.loads(fp_b.read_text(encoding="utf-8"))
        raw_b["routes"]["R1"]["fence"] = {}
        raw_b["routes"]["R1"]["uncommitted_stops"] = []
        raw_b["routes"]["R1"]["spent"] = [h_leg_b]
        raw_b["routes"]["R1"]["spent_proofs"] = {h_leg_b: G._record_to_dict(leg_b)}
        fp_b.write_text(json.dumps(raw_b), encoding="utf-8")
    finally:
        _close_if_supported(g1)

    fs_b = G.FenceStore(fp_b)
    g_s = _mk_verifier(
        wb,
        "e1",
        pub_b,
        head_b,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp_b),
        fence_store=fs_b,
    )
    try:
        orig_pins_b = g_s.pins
        write_calls = {"n": 0}
        caught_b: list[Exception] = []
        verify_under_stop_lock_b: list[bool] = []
        orig_write_raw = fs_b._write_raw
        orig_verify_b = g_s._verify

        def check_verify_lock_b(key, digest, sig):
            verify_under_stop_lock_b.append(g_s._stop_lock.locked())
            return orig_verify_b(key, digest, sig)

        def hijack_pin_during_save(payload):
            write_calls["n"] += 1
            if write_calls["n"] == 1:
                try:
                    g_s.pins = unconfirmed_b_pins
                except G.GateRefused as exc:
                    caught_b.append(exc)
            return orig_write_raw(payload)

        s_save = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="ar1-stop-b",
        )
        with monkeypatch.context() as mp:
            mp.setattr(fs_b, "_write_raw", hijack_pin_during_save)
            mp.setattr(g_s, "_verify", check_verify_lock_b)
            out_s = g_s.submit(s_save)

        assert write_calls["n"] >= 1, "r1ar 1B: expected save_route to reach _write_raw"
        assert verify_under_stop_lock_b and not any(verify_under_stop_lock_b), (
            f"r1ar 1B (L2): signature callback ran while _stop_lock was held: {verify_under_stop_lock_b}"
        )
        assert len(caught_b) == 1 and "pin_change_in_flight" in str(caught_b[0]), (
            f"r1ar 1B: pin change during save_route must refuse with pin_change_in_flight; "
            f"caught={caught_b}, pins={g_s.pins}"
        )
        assert g_s.pins == orig_pins_b, "r1ar 1B: pins must remain unchanged during in-flight save"
        assert out_s.applied is True and out_s.persisted is True
    finally:
        _close_if_supported(g_s)


# ---------------------------------------------------------------------------
# r1ar item 2: pin change revokes ordinary spent save & compaction authority until re-verified
# ---------------------------------------------------------------------------


def test_mustfail_r1ar_2_pin_change_revokes_ordinary_spent_save_and_compaction_authority(
    tmp_path, monkeypatch
):
    """r1ar item 2 + L2 (MUST FAIL on core-r1aq):
    1. Part A (compaction authority across sibling routes): after a stop `s_r2` on R2 is
       cleared into `state.spent` and also present in `.stopjournal`, changing `g.pins` MUST
       immediately revoke R2's compaction authority so an unrelated stop save on sibling R1
       preserves `s_r2` in `.stopjournal`. A failed reload keeps compaction revoked; rotating
       to valid historical pins (`KEY_B` in `retired_b`) and re-verifying via reload restores
       compaction authority cleanly.
    2. Part B (save_route eviction authority on same route + no `_verify` under `_stop_lock`):
       after a pin change, submitting a new stop on R2 MUST NOT use stale `state.spent`
       authority to evict a disk fence entry for `s_r2`, and signature verification callbacks
       MUST NEVER run while `_stop_lock` is held."""
    unconfirmed_b_pins = G.Pins(
        key_a=KEY_A,
        key_b=KEY_B,
        unconfirmed=frozenset({KEY_B}),
    )
    rotated_b_pins = G.Pins(
        key_a=KEY_A,
        key_b="pub-b-new",
        spare_b=SPARE_B,
        retired_b=frozenset({KEY_B}),
    )

    # Part A: sibling-route compaction authority revoked on pin change, restored on re-verify.
    wa = _subdir(tmp_path, "r1ar_2_compact")
    ga, pub_a, head_a, _vpa, _fpa, _vsa, fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        s_r2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="ar2-s-r2",
        )
        h_r2 = G.record_hash(s_r2)
        assert ga.submit(s_r2).persisted is True

        open_r2_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ar2-open-r2-v2",
            cleared=(h_r2,),
        )
        pub_a.publish(open_r2_v2)
        out_clr = ga.submit(open_r2_v2)
        assert out_clr.applied is True and out_clr.persisted is True
        assert h_r2 in ga._routes["R2"].spent

        # Place s_r2 into the side stop journal (not in disk fence, only in disk spent).
        fsa.append_stop_journal(s_r2, base_known=True)
        assert h_r2 in [d for _, d, _ in fsa.load_stop_journal()]

        # Pin change MUST immediately revoke R2's ordinary spent compaction authority.
        ga.pins = unconfirmed_b_pins

        # Submit unrelated one-key stop on sibling route R1 -> triggers compact_stop_journal().
        s_r1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="ar2-s-r1",
        )
        out_r1 = ga.submit(s_r1)
        assert out_r1.applied is True and out_r1.persisted is True
        j_digests_after = [d for _, d, _ in fsa.load_stop_journal()]
        assert h_r2 in j_digests_after, (
            f"r1ar 2A: sibling compaction deleted journal stop using pre-pin-change spent authority; "
            f"journal={j_digests_after}"
        )

        # Reload under unconfirmed_b_pins MUST fail and keep compaction authority revoked.
        out_rec_fail = ga.reconcile(None)
        assert out_rec_fail.applied is False and ga._fence_error is not None
        assert h_r2 in [d for _, d, _ in fsa.load_stop_journal()]

        # Rotate to valid historical pins (KEY_B retired) -> reload re-verifies h_r2's proof.
        ga.pins = rotated_b_pins
        head_a.rv["R2"] = 2
        head_a.fh["R1"] = [G.record_hash(s_r1)]
        ga._load_fence_store(bind=False)
        assert ga._fence_error is None, (
            f"r1ar 2A: reload under valid rotated pins should re-verify historical proof: {ga._fence_error}"
        )

        # Now another save on R1 compacts h_r2 from the side journal cleanly.
        s_r1_b = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="ar2-s-r1-b",
        )
        out_r1_b = ga.submit(s_r1_b)
        assert out_r1_b.applied is True and out_r1_b.persisted is True
        j_digests_reverified = [d for _, d, _ in fsa.load_stop_journal()]
        assert h_r2 not in j_digests_reverified, (
            f"r1ar 2A: re-verified spent proof should restore compaction authority; "
            f"journal={j_digests_reverified}"
        )
    finally:
        _close_if_supported(ga)

    # Part B: save_route eviction authority revoked on same route + no _verify under _stop_lock.
    wb = _subdir(tmp_path, "r1ar_2_save_evict")
    gb, pub_b, _head_b, _vpb, fpb, _vsb, _fsb, _vdb, _fdb = _setup_open_r1_r2(wb)
    try:
        s_r2b = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="ar2b-s-r2",
        )
        h_r2b = G.record_hash(s_r2b)
        assert gb.submit(s_r2b).persisted is True

        open_r2b_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ar2b-open-r2-v2",
            cleared=(h_r2b,),
        )
        pub_b.publish(open_r2b_v2)
        assert gb.submit(open_r2b_v2).persisted is True
        assert h_r2b in gb._routes["R2"].spent

        # Re-inject h_r2b into disk routes["R2"]["fence"] to test save_route eviction authority.
        raw_b = json.loads(fpb.read_text(encoding="utf-8"))
        raw_b["routes"]["R2"]["fence"][h_r2b] = {
            "record": G._record_to_dict(s_r2b),
            "base_known": True,
        }
        fpb.write_text(json.dumps(raw_b), encoding="utf-8")

        gb.pins = unconfirmed_b_pins

        # Verify no signature callback runs under _stop_lock (L2).
        verify_under_stop_lock: list[bool] = []
        orig_verify = gb._verify

        def check_verify_lock(key, digest, sig):
            verify_under_stop_lock.append(gb._stop_lock.locked())
            return orig_verify(key, digest, sig)

        s_r2b_new = rec(
            3,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="ar2b-s-r2-new",
        )
        with monkeypatch.context() as mp:
            mp.setattr(gb, "_verify", check_verify_lock)
            out_r2b = gb.submit(s_r2b_new)

        assert out_r2b.applied is True and out_r2b.persisted is True
        assert verify_under_stop_lock and not any(verify_under_stop_lock), (
            f"r1ar 2B (L2): signature callback ran while _stop_lock was held: {verify_under_stop_lock}"
        )
        disk_b = json.loads(fpb.read_text(encoding="utf-8"))
        assert h_r2b in disk_b["routes"]["R2"]["fence"], (
            "r1ar 2B: save_route evicted disk fence entry using stale pre-pin-change spent authority"
        )
    finally:
        _close_if_supported(gb)


# ---------------------------------------------------------------------------
# r1ar item 3: pending-route retains local highest floor + bulk read fault never loses verified version
# ---------------------------------------------------------------------------


def test_mustfail_r1ar_3_pending_route_retains_local_highest_and_bulk_read_fault_retains_verified(
    tmp_path, monkeypatch
):
    """r1ar item 3 (MUST FAIL on core-r1aq):
    1. Part A (local highest floor on pending route): when `versions.highest("R1")` rises to 3
       while `open_v2` is a pending K-7 install (with head/public/recovery/retired floors still
       < 3), the first retry reports `applied=False` (replay) AND a subsequent identical retry
       during a version-store outage (`vs.down = True`) MUST STILL report `applied=False`.
    2. Part B (bulk read fault): when `_read_public_versions_bulk()` verifies `("R1", 3)` via
       readback boundary and then hits a version-store read fault on `public_floors_snapshot()`,
       the verified version 3 MUST NOT be lost — a subsequent K-7 retry during a store outage
       MUST report `applied=False` (`CD-P-2300`).
    3. Part C (`_public_highest_version` bulk loop read fault): same retention when
       `_public_highest_version("R1")` hits a version-store read fault on
       `public_floors_snapshot()` before `_observed_public_floor("R1")`."""
    # Part A: local highest version floor retained across store outage on pending route.
    ga, _pub_a, _head_a, _vpa, _fpa, vsa, _fsa, _h1a, open_v2a = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ar_3_local_hi"), monkeypatch, "ar3a"
    )
    try:
        vsa.raise_to("R1", 3)
        assert vsa.head_floor("R1") < 3
        assert vsa.public_floor("R1") < 3
        assert vsa.recovery_floor("R1") < 3
        assert vsa.retired_floor("R1") < 3

        out1 = ga.submit(open_v2a)
        assert out1.applied is False and "replay" in out1.reason, (
            f"r1ar 3A: first stale retry above local highest must return applied=False; got {out1}"
        )
        assert ga._routes["R1"].top.version == 1

        vsa.down = True
        out2 = ga.submit(open_v2a)
        assert out2.applied is False and "replay" in out2.reason, (
            f"r1ar 3A: identical retry during store outage forgot local highest floor; got {out2}"
        )
        assert ga._routes["R1"].top.version == 1
        assert ga.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(ga, "R1")
    finally:
        vsa.down = False
        _close_if_supported(ga)

    # Part B: _read_public_versions_bulk() read fault retains verified version 3.
    gb, pub_b, _head_b, _vpb, _fpb, vsb, _fsb, _h1b, open_v2b = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ar_3_bulk"), monkeypatch, "ar3b"
    )
    try:
        open_v3b = rec(
            3,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ar3b-open-v3",
        )
        pub_b.publish(open_v3b)

        def fail_pub_snap_b():
            raise G.GateRefused("the version store is not available")

        with monkeypatch.context() as mp:
            mp.setattr(vsb, "public_floors_snapshot", fail_pub_snap_b)
            with pytest.raises(G.GateRefused):
                gb._read_public_versions_bulk()

        vsb.down = True
        out_b = gb.submit(open_v2b)
        assert out_b.applied is False and "CD-P-2300" in out_b.reason, (
            f"r1ar 3B: bulk read fault lost verified public version 3 before outage retry; got {out_b}"
        )
        assert gb._routes["R1"].top.version == 1
        _assert_six_exits_open(gb, "R1")
    finally:
        vsb.down = False
        _close_if_supported(gb)

    # Part C: _public_highest_version() bulk-map rollback loop read fault retains verified version 3.
    gc, pub_c, _head_c, _vpc, _fpc, vsc, _fsc, _h1c, open_v2c = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, "r1ar_3_pub_hi_bulk"), monkeypatch, "ar3c"
    )
    try:
        open_v3c = rec(
            3,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ar3c-open-v3",
        )
        pub_c.publish(open_v3c)

        def fail_pub_snap_c():
            raise G.GateRefused("the version store is not available")

        with monkeypatch.context() as mp:
            mp.setattr(vsc, "public_floors_snapshot", fail_pub_snap_c)
            with pytest.raises(G.GateRefused):
                gc._public_highest_version("R1")

        vsc.down = True
        out_c = gc.submit(open_v2c)
        assert out_c.applied is False and "CD-P-2300" in out_c.reason, (
            f"r1ar 3C: _public_highest_version bulk loop read fault lost verified version 3; got {out_c}"
        )
        assert gc._routes["R1"].top.version == 1
        _assert_six_exits_open(gc, "R1")
    finally:
        vsc.down = False
        _close_if_supported(gc)


# ---------------------------------------------------------------------------
# r1as M1: failed reload during in-flight save invalidates AND stops compaction authority
# ---------------------------------------------------------------------------


def test_mustfail_r1as_m1_failed_reload_during_save_stops_compaction_authority(
    tmp_path, monkeypatch
):
    """r1as M1 (MUST FAIL on core-r1ar):
    1. Part A (between save_route and compact_stop_journal): when `_load_fence_store()` fails
       while a stop save on sibling route R1 is in flight (right after `save_route()` finishes
       and before `compact_stop_journal()` runs), the in-flight save MUST NOT retain its
       entry-time spent compaction authority; `s_r2` MUST stay preserved in `.stopjournal`.
    2. Part B (inside compact_stop_journal before unlink/replace): when `_load_fence_store()`
       fails while `compact_stop_journal()` is reading `.stopjournal`, `compact_stop_journal()`
       MUST re-check live authority and preserve `s_r2` in `.stopjournal`."""
    # Part A: failed reload right after save_route, before compact_stop_journal.
    wa = _subdir(tmp_path, "r1as_m1_between")
    ga, pub_a, _head_a, _vpa, _fpa, _vsa, fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        s_r2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="asm1a-s-r2",
        )
        h_r2 = G.record_hash(s_r2)
        assert ga.submit(s_r2).persisted is True

        open_r2_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="asm1a-open-r2-v2",
            cleared=(h_r2,),
        )
        pub_a.publish(open_r2_v2)
        assert ga.submit(open_r2_v2).persisted is True
        assert h_r2 in ga._routes["R2"].spent

        fsa.append_stop_journal(s_r2, base_known=True)
        assert h_r2 in [d for _, d, _ in fsa.load_stop_journal()]

        orig_save_route = fsa.save_route
        triggered_a = {"n": 0}

        def fail_reload_after_save_route(*args, **kwargs):
            res = orig_save_route(*args, **kwargs)
            if triggered_a["n"] == 0:
                triggered_a["n"] += 1
                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(
                        fsa,
                        "load_all",
                        lambda: (_ for _ in ()).throw(
                            G.GateRefused("simulated corrupt fence store on reload")
                        ),
                    )
                    ga._load_fence_store(bind=False)
            return res

        s_r1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="asm1a-s-r1",
        )
        with monkeypatch.context() as mp:
            mp.setattr(fsa, "save_route", fail_reload_after_save_route)
            out_r1 = ga.submit(s_r1)

        assert out_r1.applied is True and out_r1.persisted is True
        assert triggered_a["n"] == 1
        assert ga._fence_error is not None
        j_after_a = [d for _, d, _ in fsa.load_stop_journal()]
        assert h_r2 in j_after_a, (
            f"r1as M1A: in-flight save used stale entry-time compaction authority after failed "
            f"reload; journal={j_after_a}"
        )
        assert ga.authorize("R1", "pay", amount=1).allow is False
        assert ga.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(ga, "R2")
    finally:
        _close_if_supported(ga)

    # Part B: failed reload inside compact_stop_journal right before unlink/replace.
    wb = _subdir(tmp_path, "r1as_m1_in_compact")
    gb, pub_b, _head_b, _vpb, _fpb, _vsb, fsb, _vdb, _fdb = _setup_open_r1_r2(wb)
    try:
        s_r2b = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="asm1b-s-r2",
        )
        h_r2b = G.record_hash(s_r2b)
        assert gb.submit(s_r2b).persisted is True

        open_r2b_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="asm1b-open-r2-v2",
            cleared=(h_r2b,),
        )
        pub_b.publish(open_r2b_v2)
        assert gb.submit(open_r2b_v2).persisted is True

        fsb.append_stop_journal(s_r2b, base_known=True)
        assert h_r2b in [d for _, d, _ in fsb.load_stop_journal()]

        orig_compact = fsb.compact_stop_journal
        orig_read_j = fsb._read_stop_journal_unlocked
        in_compact = {"on": False}
        triggered_b = {"n": 0}

        def wrap_compact(*args, **kwargs):
            in_compact["on"] = True
            try:
                return orig_compact(*args, **kwargs)
            finally:
                in_compact["on"] = False

        def fail_reload_during_compact_read(jpath):
            entries = orig_read_j(jpath)
            if in_compact["on"] and triggered_b["n"] == 0:
                triggered_b["n"] += 1
                with monkeypatch.context() as inner_mp:
                    inner_mp.setattr(
                        fsb,
                        "load_all",
                        lambda: (_ for _ in ()).throw(
                            G.GateRefused("simulated corrupt fence store during compaction")
                        ),
                    )
                    gb._load_fence_store(bind=False)
            return entries

        s_r1b = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="asm1b-s-r1",
        )
        with monkeypatch.context() as mp:
            mp.setattr(fsb, "compact_stop_journal", wrap_compact)
            mp.setattr(fsb, "_read_stop_journal_unlocked", fail_reload_during_compact_read)
            out_r1b = gb.submit(s_r1b)

        assert out_r1b.applied is True and out_r1b.persisted is True
        assert triggered_b["n"] == 1
        assert gb._fence_error is not None
        j_after_b = [d for _, d, _ in fsb.load_stop_journal()]
        assert h_r2b in j_after_b, (
            f"r1as M1B: compact_stop_journal deleted spent entry after reload failed mid-compaction; "
            f"journal={j_after_b}"
        )
    finally:
        _close_if_supported(gb)


# ---------------------------------------------------------------------------
# r1as M2: cached proof must not overwrite conflicting disk evidence (disk wins, typed refusal)
# ---------------------------------------------------------------------------


def test_mustfail_r1as_m2_cached_proof_cannot_overwrite_conflicting_disk_evidence(tmp_path):
    """r1as M2 (MUST FAIL on core-r1ar):
    When disk `spent_proofs[h1]` is modified to a conflicting proof (with forged signatures),
    reload rejects it and latches `_fence_error`. A subsequent stop save on the same route
    MUST NOT overwrite disk `spent_proofs[h1]` with the stale cached valid proof in memory:
    disk evidence MUST win, `save_route()` MUST raise typed refusal
    `save_route: conflicting_spent_proof:`, `_fence_error` MUST remain latched, and a later
    reload MUST still see the conflicting disk evidence and refuse."""
    w = _subdir(tmp_path, "r1as_m2")
    g, pub, _head, _vp, fp, _vs, fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        s1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="asm2-s1",
        )
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True

        open_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="asm2-open-v2",
            cleared=(h1,),
        )
        pub.publish(open_v2)
        assert g.submit(open_v2).persisted is True
        assert h1 in g._routes["R1"].spent

        # Tamper on-disk spent_proofs[h1] with a distinct record carrying forged signatures.
        tampered_proof = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(),
            route="R1",
            rid="asm2-tampered-clear",
            cleared=(h1,),
        ).with_signatures(((KEY_A, "forged-sig-a"), (KEY_B, "forged-sig-b")))
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R1"]["spent_proofs"][h1] = G._record_to_dict(tampered_proof)
        fp.write_text(json.dumps(raw), encoding="utf-8")

        # Reload rejects tampered disk proof and latches _fence_error.
        out_rec1 = g.reconcile(None)
        assert out_rec1.applied is False and g._fence_error is not None

        # Subsequent one-key stop on R1 MUST NOT overwrite disk spent_proofs[h1] with cached open_v2.
        s2 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="asm2-s2",
        )
        h2 = G.record_hash(s2)
        out_s2 = g.submit(s2)
        assert out_s2.applied is True and out_s2.persisted is False, (
            f"r1as M2: save_route overwrote conflicting disk spent_proofs instead of refusing; "
            f"got {out_s2}"
        )
        assert h2 in g.one_key_hashes("R1")
        assert g._fence_error is not None and "conflicting_spent_proof" in g._fence_error, (
            f"r1as M2: expected typed conflicting_spent_proof refusal; got {g._fence_error}"
        )

        # Disk evidence MUST win untouched.
        disk_after = json.loads(fp.read_text(encoding="utf-8"))
        assert disk_after["routes"]["R1"]["spent_proofs"][h1]["record_id"] == "asm2-tampered-clear", (
            f"r1as M2: cached proof overwrote conflicting disk evidence: "
            f"{disk_after['routes']['R1']['spent_proofs'][h1]}"
        )

        # Direct save_route call with conflicting proof also raises typed refusal.
        with pytest.raises(G.GateRefused, match=r"save_route: conflicting_spent_proof:"):
            fs.save_route(
                "R1",
                {h2: G._Admitted(s2, h2, True)},
                {h1},
                {},
                {h1: open_v2},
            )

        # Subsequent reload still sees tampered disk proof and stays latched fail-closed.
        out_rec2 = g.reconcile(None)
        assert out_rec2.applied is False and g._fence_error is not None
        assert g.authorize("R1", "pay", amount=1).allow is False
        assert g.authorize("R2", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# r1as M3: both floor readers retain highest version seen across a later recovery_floor fault
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reader_name", ["head_binding_problem", "store_fresh"])
def test_mustfail_r1as_m3_floor_readers_retain_highest_across_recovery_floor_fault(
    tmp_path, monkeypatch, reader_name
):
    """r1as M3 (MUST FAIL on core-r1ar):
    When `versions.highest("R1")` rises to 3 on a pending K-7 route (while head/public/recovery/
    retired floors remain < 3), and either `_head_binding_problem("R1", head_snap)` or
    `_store_fresh("R1")` reads `versions.highest("R1") == 3` and THEN hits a read fault in
    `versions.recovery_floor("R1")`, the higher version 3 MUST ALREADY be retained in memory so
    a subsequent identical K-7 retry during a full version-store outage (`vs.down = True`)
    reports `applied=False` (replay)."""
    g, _pub, _head, _vp, _fp, vs, _fs, _h1, open_v2 = _setup_deferred_k7_open_v2(
        _subdir(tmp_path, f"r1as_m3_{reader_name}"), monkeypatch, f"asm3-{reader_name}"
    )
    try:
        vs.raise_to("R1", 3)
        assert vs.head_floor("R1") < 3
        assert vs.public_floor("R1") < 3
        assert vs.recovery_floor("R1") < 3
        assert vs.retired_floor("R1") < 3

        def fail_recovery_floor(_route_id):
            raise G.GateRefused("simulated recovery_floor read fault")

        if reader_name == "head_binding_problem":
            head_snap, snap_err = g._read_verified_head_snapshot("R1")
            assert snap_err is None and head_snap is not None
            with monkeypatch.context() as mp:
                mp.setattr(vs, "recovery_floor", fail_recovery_floor)
                problem = g._head_binding_problem("R1", head_snap)
        else:
            with monkeypatch.context() as mp:
                mp.setattr(vs, "recovery_floor", fail_recovery_floor)
                problem = g._store_fresh("R1")

        assert problem is not None and "cannot be read" in problem, (
            f"r1as M3 ({reader_name}): expected recovery_floor read fault problem; got {problem!r}"
        )

        # Now full version store outage: retained local highest (3 > 2) MUST refuse open_v2 as replay.
        vs.down = True
        out_retry = g.submit(open_v2)
        assert out_retry.applied is False and "replay" in out_retry.reason, (
            f"r1as M3 ({reader_name}): floor reader forgot highest=3 across recovery_floor fault; "
            f"got {out_retry}"
        )
        assert g._routes["R1"].top.version == 1
        assert g.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g, "R1")
    finally:
        vs.down = False
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# r1as L1: durable-journal diagnostic must not claim journal durability before append succeeds
# ---------------------------------------------------------------------------


def test_mustfail_r1as_l1_unverified_legacy_proof_diagnostic_does_not_claim_journal_durable(
    tmp_path, monkeypatch
):
    """r1as L1 (MUST FAIL on core-r1ar):
    `FenceStore.save_route()` raises `save_route: unverified_legacy_proof:` BEFORE any side
    stop journal append has been attempted, so its diagnostic MUST NOT claim that later stops
    stay in the side stop journal unconditionally; it must qualify journal fallback as only
    when writable (matching memory-only reporting when the journal append also fails)."""
    w = _subdir(tmp_path, "r1as_l1")
    g, pub, head, vp, fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        leg_rev = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="asl1-leg",
        )
        h_leg = G.record_hash(leg_rev)
        raw = json.loads(fp.read_text(encoding="utf-8"))
        raw["routes"]["R1"]["fence"] = {}
        raw["routes"]["R1"]["uncommitted_stops"] = []
        raw["routes"]["R1"]["spent"] = [h_leg]
        raw["routes"]["R1"]["spent_proofs"] = {h_leg: G._record_to_dict(leg_rev)}
        fp.write_text(json.dumps(raw), encoding="utf-8")
    finally:
        _close_if_supported(g)

    s_new = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="asl1-stop")
    h_new = G.record_hash(s_new)

    fs_direct = G.FenceStore(fp)
    try:
        with pytest.raises(G.GateRefused, match=r"save_route: unverified_legacy_proof:") as exc_info:
            fs_direct.save_route("R1", {h_new: G._Admitted(s_new, h_new, True)}, set(), {})
        msg = str(exc_info.value)
        assert "later stops stay in the side stop journal" not in msg, (
            f"r1as L1: save_route diagnostic claims journal durability before append succeeds: {msg}"
        )
        assert "in memory" in msg and "only when writable" in msg, (
            f"r1as L1: save_route diagnostic should qualify journal fallback as conditional: {msg}"
        )
    finally:
        _close_if_supported(fs_direct)

    # End-to-end when side stop journal append also fails: verifier reports memory-only and
    # _fence_error does not contradict it by claiming journal durability.
    fs_re = G.FenceStore(fp)
    g_re = _mk_verifier(
        w,
        "e1",
        pub,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore(vp),
        fence_store=fs_re,
    )
    try:
        g_re.pins = G.Pins(key_a=KEY_A, key_b=KEY_B, unconfirmed=frozenset({KEY_B}))
        with monkeypatch.context() as mp:
            mp.setattr(
                fs_re,
                "append_stop_journal",
                lambda *_a, **_kw: (_ for _ in ()).throw(OSError(5, "journal io fault")),
            )
            out_mem_only = g_re.submit(s_new)
        assert out_mem_only.applied is True and out_mem_only.persisted is False
        assert "in memory only" in out_mem_only.reason
        assert "later stops stay in the side stop journal" not in (g_re._fence_error or "")
    finally:
        _close_if_supported(g_re)


# ---------------------------------------------------------------------------
# r1as L2: pin change mid-submit must refuse and never install a record checked under old pins
# ---------------------------------------------------------------------------


def test_mustfail_r1as_l2_pin_change_mid_submit_refused_never_installs_under_new_pins(
    tmp_path, monkeypatch
):
    """r1as L2 (MUST FAIL on core-r1ar):
    Attempting `g.pins = new_pins` in the middle of `submit(open_v2)` (after signature check
    under old pins, during `_readback_ok()` before `raise_to()` and in-memory install) MUST
    refuse with typed `GateRefused` (`pins: pin_change_in_flight:`) and MUST NOT let a pin
    change land mid-submit to install a record checked under old pins."""
    w = _subdir(tmp_path, "r1as_l2")
    g, pub, _head, _vp, _fp, _vs, _fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        unconfirmed_b_pins = G.Pins(
            key_a=KEY_A,
            key_b=KEY_B,
            unconfirmed=frozenset({KEY_B}),
        )
        open_v2 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="asl2-open-v2",
        )
        pub.publish(open_v2)

        orig_pins = g.pins
        orig_rb = g._readback_ok
        rb_calls = {"n": 0}
        caught: list[Exception] = []

        def hijack_pins_mid_submit(record):
            rb_calls["n"] += 1
            if rb_calls["n"] == 1:
                try:
                    g.pins = unconfirmed_b_pins
                except G.GateRefused as exc:
                    caught.append(exc)
            return orig_rb(record)

        with monkeypatch.context() as mp:
            mp.setattr(g, "_readback_ok", hijack_pins_mid_submit)
            out_v2 = g.submit(open_v2)

        assert rb_calls["n"] >= 1, "r1as L2: expected _readback_ok call during submit"
        assert len(caught) == 1 and "pin_change_in_flight" in str(caught[0]), (
            f"r1as L2: pin change mid-submit must refuse with pin_change_in_flight; "
            f"caught={caught}, pins={g.pins}"
        )
        assert g.pins == orig_pins, "r1as L2: pins must stay unchanged while submit is in flight"
        assert out_v2.applied is True and g._routes["R1"].top == open_v2

        # Once submit completes, pin change succeeds and a fresh record signed under old active
        # pins is refused rather than installed.
        g.pins = unconfirmed_b_pins
        open_v3 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=90),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="asl2-open-v3",
        )
        pub.publish(open_v3)
        out_v3 = g.submit(open_v3)
        assert out_v3.applied is False
        assert g._routes["R1"].top == open_v2
    finally:
        _close_if_supported(g)


# ---------------------------------------------------------------------------
# r1as R1-L2: cleanup of already-cleared stops does not wait for a clean reload on valid rotation
# ---------------------------------------------------------------------------


def test_mustfail_r1as_r1l2_valid_pin_rotation_cleans_already_cleared_stops_without_reload(
    tmp_path, monkeypatch
):
    """r1as R1-L2 (MUST FAIL on core-r1ar):
    After a valid pin rotation (`KEY_B` moved into `retired_b`, `_fence_error is None`) with NO
    clean reload run yet:
    1. Part A (side stop journal compaction): submitting an unrelated stop on sibling R1 MUST
       re-verify R2's already-cleared spent proof under the rotated pins OUTSIDE `_stop_lock`
       and compact `s_r2` from `.stopjournal` without waiting for a clean reload.
    2. Part B (disk fence eviction): submitting a new stop on R2 MUST re-verify R2's
       already-cleared spent proof under the rotated pins OUTSIDE `_stop_lock` and evict `s_r2`
       from disk `fence` without waiting for a clean reload."""
    rotated_b_pins = G.Pins(
        key_a=KEY_A,
        key_b="pub-b-new",
        spare_b=SPARE_B,
        retired_b=frozenset({KEY_B}),
    )

    # Part A: sibling-route journal compaction cleans up already-cleared stop without reload.
    wa = _subdir(tmp_path, "r1as_r1l2_journal")
    ga, pub_a, _head_a, _vpa, _fpa, _vsa, fsa, _vda, _fda = _setup_open_r1_r2(wa)
    try:
        s_r2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="asr1l2a-s-r2",
        )
        h_r2 = G.record_hash(s_r2)
        assert ga.submit(s_r2).persisted is True

        open_r2_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="asr1l2a-open-r2-v2",
            cleared=(h_r2,),
        )
        pub_a.publish(open_r2_v2)
        assert ga.submit(open_r2_v2).persisted is True
        assert h_r2 in ga._routes["R2"].spent

        fsa.append_stop_journal(s_r2, base_known=True)
        assert h_r2 in [d for _, d, _ in fsa.load_stop_journal()]

        # Rotate pins validly; DO NOT run reconcile() or _load_fence_store().
        ga.pins = rotated_b_pins
        assert ga._fence_error is None

        verify_under_stop_lock_a: list[bool] = []
        orig_verify_a = ga._verify

        def check_lock_a(key, digest, sig):
            verify_under_stop_lock_a.append(ga._stop_lock.locked())
            return orig_verify_a(key, digest, sig)

        s_r1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="asr1l2a-s-r1",
        )
        with monkeypatch.context() as mp:
            mp.setattr(ga, "_verify", check_lock_a)
            out_r1 = ga.submit(s_r1)

        assert out_r1.applied is True and out_r1.persisted is True
        assert verify_under_stop_lock_a and not any(verify_under_stop_lock_a), (
            f"r1as R1-L2A: signature callback ran under _stop_lock: {verify_under_stop_lock_a}"
        )
        j_after = [d for _, d, _ in fsa.load_stop_journal()]
        assert h_r2 not in j_after, (
            f"r1as R1-L2A: already-cleared stop waited for clean reload instead of compacting "
            f"after valid pin rotation; journal={j_after}"
        )
    finally:
        _close_if_supported(ga)

    # Part B: same-route save_route cleans up already-cleared stop from disk fence without reload.
    wb = _subdir(tmp_path, "r1as_r1l2_fence")
    gb, pub_b, _head_b, _vpb, fpb, _vsb, _fsb, _vdb, _fdb = _setup_open_r1_r2(wb)
    try:
        s_r2b = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="asr1l2b-s-r2",
        )
        h_r2b = G.record_hash(s_r2b)
        assert gb.submit(s_r2b).persisted is True

        open_r2b_v2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="asr1l2b-open-r2-v2",
            cleared=(h_r2b,),
        )
        pub_b.publish(open_r2b_v2)
        assert gb.submit(open_r2b_v2).persisted is True
        assert h_r2b in gb._routes["R2"].spent

        # Re-inject already-cleared stop into disk fence (e.g. stale disk entry).
        raw_b = json.loads(fpb.read_text(encoding="utf-8"))
        raw_b["routes"]["R2"]["fence"][h_r2b] = {
            "record": G._record_to_dict(s_r2b),
            "base_known": True,
        }
        fpb.write_text(json.dumps(raw_b), encoding="utf-8")

        # Rotate pins validly; DO NOT run reconcile() or _load_fence_store().
        gb.pins = rotated_b_pins
        assert gb._fence_error is None

        verify_under_stop_lock_b: list[bool] = []
        orig_verify_b = gb._verify

        def check_lock_b(key, digest, sig):
            verify_under_stop_lock_b.append(gb._stop_lock.locked())
            return orig_verify_b(key, digest, sig)

        s_r2b_new = rec(
            3,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A,),
            route="R2",
            rid="asr1l2b-s-r2-new",
        )
        h_r2b_new = G.record_hash(s_r2b_new)
        with monkeypatch.context() as mp:
            mp.setattr(gb, "_verify", check_lock_b)
            out_r2b = gb.submit(s_r2b_new)

        assert out_r2b.applied is True and out_r2b.persisted is True
        assert verify_under_stop_lock_b and not any(verify_under_stop_lock_b), (
            f"r1as R1-L2B: signature callback ran under _stop_lock: {verify_under_stop_lock_b}"
        )
        disk_b = json.loads(fpb.read_text(encoding="utf-8"))
        assert h_r2b not in disk_b["routes"]["R2"]["fence"], (
            "r1as R1-L2B: already-cleared stop waited for clean reload instead of being evicted "
            "from disk fence after valid pin rotation"
        )
        assert h_r2b_new in disk_b["routes"]["R2"]["fence"]
    finally:
        _close_if_supported(gb)
