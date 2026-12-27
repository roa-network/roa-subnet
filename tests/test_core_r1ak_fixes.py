"""Regression and must-fail tests for core fix round r1ak (HIGH).

Covers:
 1. M1 (MUST FAIL on r1aj, PASS on r1ak):
    - `test_mustfail_r1ak_1a_padded_one_key_stop_cannot_self_clear_after_restart`:
      A one-key stop (carrying `signer_slot`, `base_version`, `base_hash`) padded with
      an added key-B signature cannot count as its own spent proof. Even if injected into
      the local fence store and published, restart must fail closed and a subsequent
      unnamed two-key `open` must keep `pay` refused (while all six exits remain open).
    - `test_mustfail_r1ak_1b_spent_proof_predicate_requires_true_two_key_form`:
      `_is_valid_spent_proof_record` self-proof branch requires true two-key form
      (`signer_slot`, `base_version`, and `base_hash` all `None`, plus at least two
      distinct signing keys). Also verifies a live contended one-key-form revoke with
      both signatures never self-clears into `state.spent`.
 2. L1 (MUST FAIL on r1aj, PASS on r1ak):
    - `test_mustfail_r1ak_2a_upgraded_two_key_revoke_resend_after_restart_idempotent`:
      Re-sending the exact already-upgraded two-key revoke after a restart (whether
      `_op_lock` is free or contended, with or without named stops) is accepted
      idempotently (`applied=True`, `already_spent=False`, `"already in force"` wording,
      no `"one-key record"` / `"cleared by name"` text), keeps `pay` denied and all six
      exits open, and still converges cleanly through `reconcile`, `complete_clear`,
      and `retire_route`.
    - `test_mustfail_r1ak_2b_superseded_upgraded_revoke_after_v3_open_does_not_claim_in_force`:
      Guardrail: if an upgraded v2 two-key revoke was later superseded by a v3 two-key
      `open` and restarted, replaying old v2 does NOT falsely claim `"already in force"`,
      and normal named-cleared one-key stops keep their standard spent refusal.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope, sign
from tests.test_core_r1aj_fixes import (
    _assert_six_exits_open,
    _close_if_supported,
    _submit_while_op_lock_held,
    _submit_with_busy_stop_lock_after_journal_read,
)
from tests.test_core_r1o_fixes import _mk_verifier
from tests.test_core_r1s_fixes import _setup_open_r1_r2


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _setup_contended_v2_revoke_plain_stop(
    work_dir: Path,
    monkeypatch,
    *,
    tag: str,
    named_stop: bool,
):
    """Adapted for r1al D1/S1: bring R1 through contended v2 two-key revoke -> drain to disk
    fence as a plain stop (`clears nothing`, never self-clears)."""
    g, pub, head, vp, fp, vs, fs, vd, fd = _setup_open_r1_r2(work_dir)
    h1 = None
    if named_stop:
        s1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid=f"ak-s1-{tag}",
        )
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True
    rev = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid=f"ak-rev-{tag}",
        cleared=((h1,) if h1 is not None else ()),
    )
    h_rev = G.record_hash(rev)
    pub.publish(rev)
    out_busy = _submit_with_busy_stop_lock_after_journal_read(
        g, rev, monkeypatch, route_id="R1"
    )
    assert out_busy.applied is True and out_busy.persisted is False
    assert g.authorize("R1", "pay", amount=1).allow is False

    # Drain pending stop into memory + disk fence via a sibling route stop.
    s_r2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A,),
        route="R2",
        rid=f"ak-r2-{tag}",
    )
    assert g.submit(s_r2).persisted is True
    assert h_rev in fs.load_all()["R1"][0]
    assert g.authorize("R1", "pay", amount=1).allow is False
    return g, pub, head, vp, fp, rev, h_rev, h1


@pytest.mark.parametrize("inject_padded_proof", [False, True])
def test_mustfail_r1ak_1a_padded_one_key_stop_cannot_self_clear_after_restart(
    tmp_path, inject_padded_proof
):
    """M1 end-to-end reproduction: one-key stop + injected key-B signature self-proof +
    restart + later unnamed two-key v3 open must keep pay refused."""
    work = _subdir(tmp_path, f"m1-inject-{int(inject_padded_proof)}")
    g, pub, head, vp, fp, vs, fs, vd, fd = _setup_open_r1_r2(work)
    try:
        s1 = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="ak-m1-s1",
        )
        assert s1.signer_slot == "A"
        assert s1.base_version == 1 and s1.base_hash is not None
        h1 = G.record_hash(s1)
        assert g.submit(s1).persisted is True
        assert g.authorize("R1", "pay", amount=1).allow is False

        if inject_padded_proof:
            padded = s1.with_signatures(s1.signatures + (sign(KEY_B, s1),))
            assert G.record_hash(padded) == h1
            pub.publish(padded)
            fs.save_route("R1", {}, {h1}, {}, spent_proofs={h1: padded})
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
        v3 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ak-m1-v3",
        )
        pub.publish(v3)
        g2.submit(v3)
        head.rv["R1"] = 3
        g2.reconcile("R1")

        dec_pay = g2.authorize("R1", "pay", amount=1)
        assert dec_pay.allow is False, (
            f"pay MUST stay refused when one-key stop was never named "
            f"(inject={inject_padded_proof}); got {dec_pay}"
        )
        assert g2.effective_scope("R1") is None
        _assert_six_exits_open(g2, "R1")

        if inject_padded_proof:
            assert g2._fence_error is not None, (
                "fence store reload must reject padded one-key self-proof and latch fail-closed error"
            )
            st_r1 = g2._routes.get("R1")
            assert st_r1 is None or h1 not in st_r1.spent
        else:
            assert h1 in g2.one_key_hashes("R1")
    finally:
        _close_if_supported(g2)


def test_mustfail_r1ak_1b_spent_proof_predicate_requires_true_two_key_form(tmp_path):
    """M1 predicate & live contended-path enforcement: self-proof branch requires
    `signer_slot is None`, `base_version is None`, `base_hash is None`, and two
    distinct signing keys."""
    v1_open = rec(1, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="ak-b1")
    h_v1 = G.record_hash(v1_open)

    # 1. One-key revoke padded with key-B signature -> MUST be refused.
    s1 = rec(
        2,
        "revoke",
        scope(routes=("R1",), acts=()),
        keys=(KEY_A,),
        route="R1",
        rid="ak-p-s1",
        base=v1_open,
    )
    h1 = G.record_hash(s1)
    padded_one_key = s1.with_signatures(s1.signatures + (sign(KEY_B, s1),))
    assert G._is_valid_spent_proof_record("R1", h1, padded_one_key) is False

    # 2. Revoke with signer_slot=None but base_version/base_hash populated -> MUST be refused.
    with_base = replace(
        rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="ak-p-base"),
        base_version=1,
        base_hash=h_v1,
    )
    with_base = with_base.with_signatures((sign(KEY_A, with_base), sign(KEY_B, with_base)))
    assert G._is_valid_spent_proof_record("R1", G.record_hash(with_base), with_base) is False

    # 3. True two-key shape but duplicate key-A signatures (only 1 distinct key) -> MUST be refused.
    true_rev = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="ak-p-true")
    h_true = G.record_hash(true_rev)
    dup_key_rev = true_rev.with_signatures((sign(KEY_A, true_rev), sign(KEY_A, true_rev)))
    assert G._is_valid_spent_proof_record("R1", h_true, dup_key_rev) is False

    # 4. True two-key revoke NOT naming its own digest -> refused under r1al D1/S1 (no self-proofs).
    assert G._is_valid_spent_proof_record("R1", h_true, true_rev) is False

    # 5. Non-revoke two-key open with matching hash (not naming digest) -> refused.
    assert G._is_valid_spent_proof_record("R1", h_v1, v1_open) is False

    # 6. Narrow with two signatures -> refused even if naming digest.
    narrow = rec(
        2,
        "narrow",
        scope(routes=("R1",), acts=("pay",), limit=50),
        keys=(KEY_A,),
        route="R1",
        rid="ak-p-nar",
        base=v1_open,
    )
    narrow_two = narrow.with_signatures(narrow.signatures + (sign(KEY_B, narrow),))
    assert G._is_valid_spent_proof_record("R1", G.record_hash(narrow_two), narrow_two) is False

    # 7. Two-key open explicitly naming h1 in cleared_one_key_ids -> accepted.
    open_clears_h1 = rec(
        3,
        "open",
        scope(routes=("R1",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid="ak-p-clr",
        cleared=(h1,),
    )
    assert G._is_valid_spent_proof_record("R1", h1, open_clears_h1) is True

    # 8. Live contended path: one-key-form revoke padded with key-B must NEVER self-clear.
    work = _subdir(tmp_path, "m1-live-contended")
    g, pub, head, vp, fp, vs, fs, vd, fd = _setup_open_r1_r2(work)
    try:
        pub.publish(padded_one_key)
        o_cont = _submit_while_op_lock_held(g, padded_one_key)
        assert o_cont.applied is True
        assert h1 in g.one_key_hashes("R1")
        o_res = g.submit(padded_one_key)
        assert o_res.applied is True
        assert h1 in g.one_key_hashes("R1"), "one-key-form revoke must stay in fence until named"
        assert h1 not in g._routes["R1"].spent
        assert g.authorize("R1", "pay", amount=1).allow is False
    finally:
        _close_if_supported(g)


@pytest.mark.parametrize("named_stop", [True, False])
@pytest.mark.parametrize("contended_resend", [False, True])
def test_mustfail_r1ak_2a_upgraded_two_key_revoke_resend_after_restart_idempotent(
    tmp_path, monkeypatch, named_stop, contended_resend
):
    """Adapted for r1al D1/S1: re-sending a contended two-key revoke after restart (whether
    `_op_lock` is free or contended) is accepted idempotently as a plain stop (`applied=True`,
    `already_spent=False`, `"already in force"` + `"clears nothing"`, no one-key spent wording),
    keeps `pay` denied and all six exits open, and issuing a fresh higher v3 record naming the
    stops clears them and converges through `retire_route(v4)`."""
    tag = f"n{int(named_stop)}-c{int(contended_resend)}"
    work = _subdir(tmp_path, f"l1-{tag}")
    g, pub, head, vp, fp, rev, h_rev, h1 = _setup_contended_v2_revoke_plain_stop(
        work, monkeypatch, tag=tag, named_stop=named_stop
    )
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
        assert g2.authorize("R1", "pay", amount=1).allow is False
        assert g2.effective_scope("R1") is None
        _assert_six_exits_open(g2, "R1")

        if contended_resend:
            o3 = _submit_while_op_lock_held(g2, rev)
        else:
            o3 = g2.submit(rev)

        assert o3.applied is True, f"exact re-send after restart must be idempotent; got {o3}"
        assert o3.already_spent is False, f"active plain stop is not spent; got {o3}"
        assert o3.persisted is True, f"expected persisted=True; got {o3}"
        low = o3.reason.lower()
        assert "already in force" in low, f"unexpected reason: {o3.reason!r}"
        assert "clears nothing" in low, f"expected plain-stop wording: {o3.reason!r}"
        assert "one-key record" not in low, f"wrong one-key wording: {o3.reason!r}"
        assert "cleared by name" not in low, f"wrong cleared-by-name wording: {o3.reason!r}"

        # Pay stays denied; fallback digest remains active in fence; all 6 exits open.
        assert g2.authorize("R1", "pay", amount=1).allow is False
        assert g2.effective_scope("R1") is None
        assert h_rev in g2.one_key_hashes("R1")
        assert h_rev in g2._fence_store.load_all()["R1"][0]
        _assert_six_exits_open(g2, "R1")

        # Fresh v3 two-key revoke naming stops clears them, then retire at v4 cleanly.
        to_clear = (h1, h_rev) if h1 is not None else (h_rev,)
        rev_v3 = rec(
            3,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"ak-rev3-{tag}",
            cleared=to_clear,
        )
        pub.publish(rev_v3)
        assert g2.submit(rev_v3).persisted is True
        assert g2.complete_clear("R1", 3) is True
        assert h_rev not in g2.one_key_hashes("R1")
        if h1 is not None:
            assert h1 not in g2.one_key_hashes("R1")
        assert g2.authorize("R1", "pay", amount=1).allow is False

        head.rv["R1"] = 3
        ret = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid=f"ak-ret-{tag}",
        )
        pub.publish(ret)
        out_ret = g2.retire_route(ret)
        assert out_ret.applied is True, f"retire failed: {out_ret}"
        assert g2.authorize("R1", "pay", amount=1).allow is False
        _assert_six_exits_open(g2, "R1")
    finally:
        _close_if_supported(g2)


def test_mustfail_r1ak_2b_superseded_upgraded_revoke_after_v3_open_does_not_claim_in_force(
    tmp_path, monkeypatch
):
    """Adapted for r1al D1/S1 + L2/L3/S13: once a later v3 two-key `open` clears a contended
    v2 revoke (and its named one-key stop) by name and supersedes it, replaying old v2 after
    restart answers with the unified supersession oracle (never `"already in force"`, never
    one-key wording), while a named-cleared one-key stop keeps its standard spent refusal."""
    work = _subdir(tmp_path, "l1-superseded")
    g, pub, head, vp, fp, rev, h_rev, h1 = _setup_contended_v2_revoke_plain_stop(
        work, monkeypatch, tag="sup", named_stop=True
    )
    assert h1 is not None
    try:
        v3_open = rec(
            3,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ak-sup-v3",
            cleared=(h1, h_rev),
        )
        pub.publish(v3_open)
        assert g.submit(v3_open).applied is True
        head.rv["R1"] = 3
        assert g.reconcile("R1").applied is True
        assert g.authorize("R1", "pay", amount=1).allow is True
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
        v4_open = rec(
            4,
            "open",
            scope(routes=("R1",), limit=100),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ak-sup-v4",
        )
        pub.publish(v4_open)
        assert g2.submit(v4_open).applied is True
        head.rv["R1"] = 4
        assert g2.reconcile("R1").applied is True
        assert g2.authorize("R1", "pay", amount=1).allow is True

        out_old = g2.submit(rev)
        assert out_old.applied is False, f"superseded v2 revoke must not claim already in force on open route; got {out_old}"
        assert out_old.already_spent is True
        assert "superseded by two-key record version 4: not in force" in out_old.reason
        assert "already in force" not in out_old.reason.lower()
        assert "one-key record" not in out_old.reason.lower()
        assert g2.authorize("R1", "pay", amount=1).allow is True

        # Replaying the named-cleared one-key stop s1 still gets standard one-key spent refusal.
        s1_again = rec(
            2,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A,),
            route="R1",
            rid="ak-s1-sup",
        )
        assert G.record_hash(s1_again) == h1
        out_s1 = g2.submit(s1_again)
        assert out_s1.applied is False and out_s1.already_spent is True
        assert "one-key record" in out_s1.reason.lower()
    finally:
        _close_if_supported(g2)
