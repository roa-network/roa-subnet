"""Core build fix round 1q (Owner ruling #14201: Decision 1 Option A + Decision 2;
r1p review findings M-1, L-1, L-3, L-4, R2-M1, R2-L1, R2-L2; r1r test hygiene upgrades;
CD-P-2295..2302).

Targets every r1q item:
- M-1 (Decision 1 Option A): a route's head watermark may be retired ONLY
  through a published 2-key route-retirement record (`kind="retire"`, both active confirmed gate
  keys, published and read back by our own node before it counts). Until such a record exists,
  a missing or dropped watermarked route still refuses globally exactly as in r1p. Retirement
  removes ONLY that route's active head watermark, never lowers any sibling route's watermark,
  survives a restart, and can NEVER be used to re-admit a lower version of the same route id.
- Decision 2 + crash-stop durability (R1P-L1 / R1P-R2-M1): operator rules (`gate_rv.py` header +
  `docs/GATE-RV-DESIGN.md`) document the caller contract ('re-send a stop until persisted=True');
  file-backed `FenceStore` also appends unsaved (`persisted=False`) stops to a separate-lock fsynced
  same-dir side journal replayed at startup/reload so an immediate crash with head down never loses
  a stop; and a caller following the re-send rule across a simulated crash recovers and persists
  the stop cleanly.
- L-3: `_flush_pending_floors()` checks and barriers `FenceStore.durability_uncertain`
  as well as `VersionStore.durability_uncertain`.
- L-1 (R1P-R2-L1): `recover_version_store()` skips and logs unrelated malformed `route_versions`
  entries (never accepts them; still refuses malformed entries for target/intact/watermarked
  routes) and does not wedge post-rebind recovery if `submit()` refuses a malformed snapshot.
- L-2 (R1P-R2-L2): `durability_uncertain` persists across a restart on both `VersionStore` and
  `FenceStore` until a real file + parent-dir fsync barrier succeeds.

Must-fail FIRST: every `test_mustfail_*` test fails on unmodified r1p at the behavioural
`authorize` outcome (or missing doc rule for D2); every `test_control_*` test passes on both
r1p and r1q/r1r. All restart tests perform real disk reloads and real public-API reopens (zero
hand-restoring of `_routes`).
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import dataclasses
import fcntl
import logging
import os
import threading
import time
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, SPARE_A, rec, scope, sign
from test_core_r1j_fixes import _CommitHead, _exits_ok
from test_core_r1o_fixes import _R1oPublic, _mk_verifier


# ---------------------------------------------------------------------------
# Group 1: M-1 (Option A) — Published 2-key route-retirement record
# ---------------------------------------------------------------------------


def test_mustfail_m1_route_retirement_requires_published_two_key_record_and_survives_restart(tmp_path):
    """M-1 exact Option A repro:
    - R1, R2, R3 open at v1; head advances R2=2, R3=4 (observed on an R1 read).
    - Dropping R2 before a published 2-key retirement record refuses R1 exactly as in r1p.
    - 1-key retire, same-slot retire, unpublished 2-key retire, and too-low-version retire are
      ALL refused.
    - Published 2-key retire record for R2 (v3, read back from own node) retires ONLY R2's head
      watermark, leaves R1=1 and R3=4 untouched, allows R1 while R2 is omitted, survives a real
      disk-reload restart + real public-API reopen of R1, keeps R2 itself refused for value acts
      (exits open), and NEVER allows a lower version of R2 (v1/v2/v3) to be re-admitted."""
    public = _R1oPublic(zero_routes=("R1", "R2", "R3"))
    head = _CommitHead(
        rv={"R1": 0, "R2": 0, "R3": 0},
        fh={"R1": [], "R2": [], "R3": []},
        fresh=True,
    )
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2", "R3"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    r3_v1 = rec(1, "open", scope(routes=("R3",), limit=100), route="R3", rid="r3-v1")
    for r in (r1_v1, r2_v1, r3_v1):
        public.publish(r)
        assert g.submit(r).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    head.rv["R3"] = 1
    assert g.reconcile(None).applied

    # Advance head watermarks on siblings R2=2 and R3=4 via an R1 read
    head.rv["R2"] = 2
    head.rv["R3"] = 4
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.versions.head_floor("R2") == 2
    assert g.versions.head_floor("R3") == 4

    # Head legitimately drops R2 BEFORE any retirement record -> MUST still refuse globally!
    del head.rv["R2"]
    del head.fh["R2"]
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # 1. Single-key retire record MUST be refused
    bad_one_key = rec(
        3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r2-ret-1k",
    )
    assert g.submit(bad_one_key).applied is False

    # 2. Same-slot (KEY_A + SPARE_A) retire record MUST be refused
    bad_same_slot = rec(
        3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, SPARE_A), route="R2", rid="r2-ret-same",
    )
    assert g.submit(bad_same_slot).applied is False

    # 3. Unpublished 2-key retire record (no own-node readback) MUST be refused
    retire_v3 = rec(
        3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-v3",
    )
    assert g.submit(retire_v3).applied is False
    assert g.authorize("R1", "pay", amount=10).allow is False

    # 4. Published 2-key retire at TOO LOW a version (v1 < observed head_floor 2) MUST be refused
    bad_low_ret = rec(
        1, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-low",
    )
    assert g.submit(bad_low_ret).applied is False

    # 5. Publish valid 2-key retire record at v3 on own-node public record and retire R2
    public.publish(retire_v3)
    out_ret = g.retire_route(retire_v3) if hasattr(g, "retire_route") else g.submit(retire_v3)

    # Behavioural outcome FIRST: R1 works with R2 dropped; R2 stays closed for value acts; exits open
    dec_r1_after_ret = g.authorize("R1", "pay", amount=10)
    assert dec_r1_after_ret.allow is True, f"R1 must be allowed after published 2-key R2 retirement: {dec_r1_after_ret} (retire={out_ret})"
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert hasattr(g, "retire_route") and out_ret.applied is True
    assert g.effective_scope("R2") is None
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2") and _exits_ok(g, "R3")

    # Secondary store checks: only R2's active head watermark was removed; R1 and R3 untouched!
    assert g.versions.head_floor("R2") == 0
    assert g.versions.head_floor("R1") == 1
    assert g.versions.head_floor("R3") == 4
    assert g.versions.retired_floor("R2") == 3
    assert g.versions.highest("R2") == 3

    # Real restart against the same head (R2 still omitted) -> reload from disk & real reopen of R1!
    del g
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    # Note R3 is at head_ver=4 while local has v1; reconcile("R1") specifically must succeed with R2 dropped!
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
    assert g2.versions.head_floor("R2") == 0
    assert g2.versions.head_floor("R1") == 2
    assert g2.versions.head_floor("R3") == 4
    assert g2.versions.retired_floor("R2") == 3

    # Anti-downgrade: re-introducing R2 at ANY lower version (v1 or v2 < retired_floor 3) in head
    # MUST be refused, and submitting a lower open version for R2 MUST be refused!
    for lower_v in (1, 2):
        head.rv["R2"] = lower_v
        head.fh["R2"] = []
        dec_r1_down = g2.authorize("R1", "pay", amount=10)
        assert dec_r1_down.allow is False, f"re-introducing retired R2 at v{lower_v} must refuse: {dec_r1_down}"
        dec_r2_down = g2.authorize("R2", "pay", amount=10)
        assert dec_r2_down.allow is False
    del head.rv["R2"]
    del head.fh["R2"]
    assert g2.authorize("R1", "pay", amount=10).allow is True

    # Cannot submit any lower (or equal) open version for R2 after retirement
    r2_open_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-reopen-v2")
    assert g2.submit(r2_open_v2).applied is False
    r2_open_v3 = rec(3, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-reopen-v3")
    assert g2.submit(r2_open_v3).applied is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_m1_retire_via_submit_and_validation_rules(tmp_path):
    """M-1 via submit(): a retire record with non-empty acts or a signer_slot MUST be refused;
    a valid published 2-key retire record submitted via submit() retires ONLY that route and
    reconcile(None) succeeds afterwards with the retired route dropped from head."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    # Retire with non-empty acts MUST fail validation
    bad_acts = rec(2, "retire", scope(routes=("R2",), acts=("pay",)), keys=(KEY_A, KEY_B), route="R2", rid="bad-acts")
    assert G.record_problems(bad_acts), "retire record with non-empty acts must fail record_problems"
    assert g.submit(bad_acts).applied is False

    # Retire with signer_slot set MUST fail validation
    bad_slot_raw = dataclasses.replace(
        rec(2, "retire", scope(routes=("R2",), acts=()), keys=(), route="R2", rid="bad-slot"),
        signer_slot="A",
    )
    bad_slot = bad_slot_raw.with_signatures(tuple(sign(k, bad_slot_raw) for k in (KEY_A, KEY_B)))
    assert G.record_problems(bad_slot), "retire record with signer_slot must fail record_problems"
    assert g.submit(bad_slot).applied is False

    # Valid published 2-key retire via submit()
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-v2")
    public.publish(ret_r2)
    out_ret = g.submit(ret_r2)

    # Drop R2 from head; behavioural outcome FIRST: R1 stays open after reconcile(None)!
    del head.rv["R2"]
    del head.fh["R2"]
    g.mark_restored()
    rec_all = g.reconcile(None)
    dec_r1 = g.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, f"R1 must be allowed after submit(retire) + reconcile(None): {dec_r1} (ret={out_ret}, rec={rec_all})"
    assert out_ret.applied is True
    assert rec_all.applied is True
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# Group 2: Decision 2 + crash-stop durability — Side journal replay on crash +
#          caller rule ('re-send a stop until persisted=True') + docs check
# ---------------------------------------------------------------------------


def test_mustfail_m2_unsaved_stop_side_journal_replays_after_crash_with_head_down(tmp_path):
    """Decision 2 / crash-stop durability: when main FenceStore lock is held AND committed head is unreachable,
    submitting an offline one-key stop returns persisted=False AND durably appends the stop to a
    separate-lock fsynced side journal in the same directory. If the process crashes immediately
    before any retry, restarting from disk and attempting a real public-API reopen of R1 (without
    clearing the stop) MUST STILL REFUSE `authorize('R1', 'pay')` (zero lost stop!)."""

    class _DownCommitHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.fail_commit = False

        def commit_one_key(self, record):
            if self.fail_commit:
                raise RuntimeError("head commit unreachable")
            return super().commit_one_key(record)

    public = _R1oPublic(zero_routes=("R1",))
    head = _DownCommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    # Hold main FenceStore lock AND take head commit offline
    head.fail_commit = True
    fence_lock_path = fp.parent / f".{fp.name}.lock"
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def hold_fence_lock():
        fd = os.open(str(fence_lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_ev.set()
            release_ev.wait(timeout=5.0)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    holder = threading.Thread(target=hold_fence_lock, daemon=True)
    holder.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="crash-unsaved-stop")
        h_stop = G.record_hash(stop)
        t0 = time.monotonic()
        out = g.submit(stop)
        elapsed = time.monotonic() - t0
        assert elapsed < 3.5
        assert out.applied is True
        assert out.persisted is False
        assert out.head_committed is False
        assert h_stop not in head.fh["R1"]
    finally:
        release_ev.set()
        holder.join(timeout=5.0)
        assert not holder.is_alive()

    # SIMULATED IMMEDIATE CRASH: discard `g` completely before any retry!
    del g

    # Real restart from disk against the head that STILL does NOT have `stop`, then real reopen of R1
    # via public API (v2 does NOT clear `stop`)!
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    v2 = rec(2, "open", scope(limit=100), rid="r1-v2-reopen")
    public.publish(v2)
    assert g2.submit(v2).applied is True
    head.rv["R1"] = 2
    rec_while_down = g2.reconcile("R1")

    # Behavioural attack outcome FIRST: without the side journal, reconcile succeeded & pay would be ALLOWED!
    dec_attack = g2.authorize("R1", "pay", amount=10)
    assert dec_attack.allow is False, f"unsaved stop MUST survive crash via side journal and block pay: {dec_attack}"
    assert rec_while_down.applied is False
    assert h_stop in g2.one_key_hashes("R1")
    assert g2.effective_scope("R1") is None
    assert _exits_ok(g2, "R1")

    # Once head commit recovers, reconcile commits the replayed stop to head & persists in main store
    head.fail_commit = False
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert h_stop in head.fh["R1"]
    assert h_stop in G.FenceStore(path=fp, exclusive_owner=False).load_all()["R1"][0]
    assert not (fp.parent / f".{fp.name}.stopjournal").exists(), "side journal should compact once persisted"
    assert _exits_ok(g2, "R1")


def test_mustfail_d2_caller_resend_until_persisted_true_and_operator_docs(tmp_path):
    """Decision 2:
    1. Operator rule ('re-send a stop until persisted=True') is documented in both
       `roa/common/gate_rv.py` header and `docs/GATE-RV-DESIGN.md`.
    2. A caller following the rule (keeping any stop with persisted=False and re-sending it
       until persisted=True) NEVER loses a stop even across real disk-reload restarts and
       real public-API reopens."""
    root = Path(G.__file__).resolve().parent.parent.parent
    gate_rv_text = (root / "roa" / "common" / "gate_rv.py").read_text(encoding="utf-8")
    design_path = root / "docs" / "GATE-RV-DESIGN.md"
    assert "persisted=True" in gate_rv_text and "re-send" in gate_rv_text.lower(), (
        "gate_rv.py header must document the caller rule: re-send a stop until persisted=True"
    )
    assert design_path.exists(), "docs/GATE-RV-DESIGN.md must exist with operator rules"
    design_text = design_path.read_text(encoding="utf-8")
    assert "persisted=True" in design_text and "re-send" in design_text.lower(), (
        "docs/GATE-RV-DESIGN.md must document the caller rule: re-send a stop until persisted=True"
    )

    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    # Caller keeps a pending queue of stops not yet confirmed persisted=True
    caller_queue: list[G.Record] = []

    def caller_send(verifier: G.GateVerifier, stop_rec: G.Record) -> G.Outcome:
        out = verifier.submit(stop_rec)
        if not out.persisted:
            if stop_rec not in caller_queue:
                caller_queue.append(stop_rec)
        else:
            if stop_rec in caller_queue:
                caller_queue.remove(stop_rec)
        return out

    # Hold lock so first send returns persisted=False -> caller keeps stop in caller_queue
    fence_lock_path = fp.parent / f".{fp.name}.lock"
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def hold():
        fd = os.open(str(fence_lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_ev.set()
            release_ev.wait(timeout=5.0)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="d2-caller-stop")
        h_stop = G.record_hash(stop)
        out1 = caller_send(g, stop)
        assert out1.applied is True and out1.persisted is False
        assert stop in caller_queue
    finally:
        release_ev.set()
        holder.join(timeout=5.0)
        assert not holder.is_alive()

    # Simulate crash + real restart from disk (even if head didn't keep it AND side journal were unavailable)
    del g
    head.fh["R1"].clear()
    (fp.parent / f".{fp.name}.stopjournal").unlink(missing_ok=True)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    # Caller follows Decision 2: re-sends every queued stop until persisted=True
    for pending_stop in list(caller_queue):
        out_retry = caller_send(g2, pending_stop)
        assert out_retry.applied is True
        assert out_retry.persisted is True
    assert caller_queue == []

    # Real public-API reopen of R1 (without clearing `stop`) + reconcile + another real restart
    v2 = rec(2, "open", scope(limit=100), rid="r1-v2-d2")
    public.publish(v2)
    assert g2.submit(v2).applied is True
    head.rv["R1"] = 2
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert h_stop in G.FenceStore(path=fp, exclusive_owner=False).load_all()["R1"][0]

    g2.close()
    del g2
    g3 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    v3 = rec(3, "open", scope(limit=100), rid="r1-v3-d2")
    public.publish(v3)
    assert g3.submit(v3).applied is True
    head.rv["R1"] = 3
    assert g3.reconcile("R1").applied is True
    # Behavioural outcome FIRST
    assert g3.authorize("R1", "pay", amount=10).allow is False
    assert h_stop in g3.one_key_hashes("R1")
    assert _exits_ok(g3, "R1")


# ---------------------------------------------------------------------------
# Group 3: L-3 — _flush_pending_floors checks FenceStore.durability_uncertain
# ---------------------------------------------------------------------------


def test_mustfail_l3_flush_pending_floors_checks_fence_store_durability_uncertain(tmp_path, monkeypatch):
    """L-3: when ONLY FenceStore is durability-uncertain (parent-dir fsync failed on fdir while
    VersionStore in vdir is completely clean and R1 has no stop), `reconcile('R1')` /
    `_flush_pending_floors()` MUST detect `FenceStore.durability_uncertain`, run
    `FenceStore.ensure_durable()`, keep `authorize('R1', 'pay')` refused while fdir fsync fails,
    and allow R1 only after the real barrier succeeds."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"

    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    fd_paths: dict[int, Path] = {}
    fdir_resolved = fdir.resolve()
    fp_resolved = fp.resolve()
    fail_fdir_fsync = True
    fail_ffile_fsync = False
    events: list[str] = []

    def spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        try:
            fd_paths[fd] = Path(path).resolve()
        except OSError:
            pass
        return fd

    def spy_fsync(fd):
        p = fd_paths.get(fd)
        if p == fdir_resolved:
            if fail_fdir_fsync:
                events.append("fdir_fsync_FAIL")
                raise OSError("simulated fdir fsync failure")
            events.append("fdir_fsync_OK")
        elif p == fp_resolved:
            if fail_ffile_fsync:
                events.append("ffile_fsync_FAIL")
                raise OSError("simulated ffile fsync failure")
            events.append("ffile_fsync_OK")
        return real_fsync(fd)

    def spy_close(fd):
        fd_paths.pop(fd, None)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    # Trigger a FenceStore write failure on fdir parent fsync via an R2 stop while R1 & VersionStore stay clean
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l3-fence-stop-r2")
    out = g.submit(stop_r2)
    assert out.applied is True

    # Now fail ONLY the direct fp barrier fsync (ensure_durable), while tmp+fdir atomic writes work:
    # if _flush_pending_floors() ignores FenceStore.durability_uncertain, reconcile('R1') would succeed
    # and authorize('R1', 'pay') would return allow=True!
    fail_fdir_fsync = False
    fail_ffile_fsync = True
    events.clear()
    rec_while_bad = g.reconcile("R1")
    dec_r1_bad = g.authorize("R1", "pay", amount=10)
    assert dec_r1_bad.allow is False, (
        f"clean route R1 must stay refused while FenceStore durability barrier fails: {dec_r1_bad} (rec={rec_while_bad})"
    )
    assert rec_while_bad.applied is False
    assert g._fence_store.durability_uncertain is True
    assert g.versions.durability_uncertain is False
    assert "ffile_fsync_FAIL" in events
    err = g._flush_pending_floors()
    assert err is not None, "_flush_pending_floors() must check FenceStore.durability_uncertain"

    # Heal fp barrier fsync -> reconcile('R1') runs FenceStore barrier, clears flag, and re-enables R1
    fail_ffile_fsync = False
    events.clear()
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g._fence_store.durability_uncertain is False
    assert "ffile_fsync_OK" in events and "fdir_fsync_OK" in events
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# Group 4: L-1 (R1P-R2-L1) — Malformed input must not block post-rebind recovery
# ---------------------------------------------------------------------------


def test_mustfail_l1_malformed_sibling_entry_skipped_and_logged_during_recovery(tmp_path, caplog):
    """L-1:
    1. An unrelated malformed entry in head['route_versions'] (e.g., GARBAGE='bad', NEG=-3)
       MUST be skipped and logged (never accepted into floors) rather than blocking
       `recover_version_store()` and `authorize('R1', 'pay')` for healthy R1.
    2. A malformed entry for the TARGET route itself (R1='bad') during post-rebind submit
       MUST NEVER be accepted (returns applied=False, keeping reconcile required), and once the
       head is clean again, retrying `submit(r1_v2)` + `reconcile('R1')` succeeds without wedging."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g1 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g1.submit(r1_v1).applied and g1.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g1.reconcile(None).applied

    # Lose VersionStore and re-init while FenceStore is intact
    g1.close()
    vp.unlink()
    G.VersionStore.init(vp)

    # Part A: head has unrelated malformed sibling entries alongside valid R1=1, R2=1
    head.rv["GARBAGE"] = "not-an-int"
    head.rv["NEG"] = -7
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=120), route="R1", rid="r1-v2")
    public.publish(r1_v2)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        out = g2.recover_version_store(r1_v2)

    head.rv["R1"] = 2
    del head.rv["GARBAGE"]
    del head.rv["NEG"]
    rec_out = g2.reconcile("R1")

    # Behavioural outcome FIRST: R1 MUST recover and authorize pay!
    dec_r1 = g2.authorize("R1", "pay", amount=50)
    assert dec_r1.allow is True, f"unrelated malformed rv entry must not block R1 recovery: {dec_r1} (out={out}, rec={rec_out})"
    assert out.applied is True and rec_out.applied is True
    assert any("GARBAGE" in r.getMessage() or "malformed" in r.getMessage().lower() for r in caplog.records)
    # Never accepted into floors
    assert g2.versions.head_floor("GARBAGE") == 0
    assert g2.versions.recovery_floor("GARBAGE") == 0
    assert g2.versions.head_floor("NEG") == 0
    assert g2.versions.recovery_floor("NEG") == 0
    assert _exits_ok(g2, "R1")

    # Part B: target route R1 itself becomes malformed between Phase 1 and Phase 3 (post-rebind submit)
    class _Phase3MalformedHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.corrupt_on_call = 0
            self.calls = 0

        def read(self):
            d = super().read()
            self.calls += 1
            if self.corrupt_on_call and self.calls == self.corrupt_on_call:
                d["route_versions"]["R1"] = "bad-on-phase3"
            return d

    d2 = tmp_path / "part_b"
    d2.mkdir()
    vp2 = d2 / "e1.v"
    fp2 = d2 / "e1.f"
    pub2 = _R1oPublic(zero_routes=("R1",))
    head2 = _Phase3MalformedHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    ga = _mk_verifier(
        d2, "e1", pub2, head2, enforcers=("e1",), known_routes=("R1",),
        versions=G.VersionStore.init(vp2), fence_store=G.FenceStore.init(fp2),
    )
    pub2.publish(r1_v1)
    assert ga.submit(r1_v1).applied
    head2.rv["R1"] = 1
    assert ga.reconcile("R1").applied

    ga.close()
    vp2.unlink()
    G.VersionStore.init(vp2)
    gb = _mk_verifier(
        d2, "e1", pub2, head2, enforcers=("e1",),
        versions=G.VersionStore(path=vp2), fence_store=G.FenceStore(path=fp2),
    )
    pub2.publish(r1_v2)
    # Phase 1 reads head once (call 1 = clean); Phase 3 submit reads head again (call 2 = malformed R1)
    head2.calls = 0
    head2.corrupt_on_call = 2
    out_fail = gb.recover_version_store(r1_v2)
    assert gb.authorize("R1", "pay", amount=10).allow is False
    assert out_fail.applied is False, "malformed target route in Phase 3 must never be accepted"
    # Stores are coherently bound; once head is clean again, retrying submit() + reconcile() succeeds!
    head2.corrupt_on_call = 0
    assert gb.submit(r1_v2).applied is True
    head2.rv["R1"] = 2
    assert gb.reconcile("R1").applied is True
    assert gb.authorize("R1", "pay", amount=50).allow is True
    assert _exits_ok(gb, "R1")


# ---------------------------------------------------------------------------
# Group 5: L-2 (R1P-R2-L2) — durability_uncertain survives a restart (persisted flag)
# ---------------------------------------------------------------------------


def test_mustfail_l2_durability_uncertain_survives_restart_for_version_and_fence_stores(tmp_path, monkeypatch):
    """L-2: if a parent-dir fsync fails after os.replace on FenceStore or VersionStore and
    the process crashes before retry, reopening from disk MUST keep `authorize('R1', 'pay')`
    refused even after a real public-API reopen of clean route R1 while dir fsync still fails,
    and clear the persisted marker only after a real file + parent-dir fsync barrier succeeds."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"

    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    fd_paths: dict[int, Path] = {}
    vdir_resolved = vdir.resolve()
    fdir_resolved = fdir.resolve()
    fp_resolved = fp.resolve()
    fail_vdir = False
    fail_fdir = False
    fail_ffile = False

    def spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        try:
            fd_paths[fd] = Path(path).resolve()
        except OSError:
            pass
        return fd

    def spy_fsync(fd):
        p = fd_paths.get(fd)
        if p == vdir_resolved and fail_vdir:
            raise OSError("simulated vdir fsync failure")
        if p == fdir_resolved and fail_fdir:
            raise OSError("simulated fdir fsync failure")
        if p == fp_resolved and fail_ffile:
            raise OSError("simulated ffile barrier fsync failure")
        return real_fsync(fd)

    def spy_close(fd):
        fd_paths.pop(fd, None)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    # Part A: FenceStore post-replace parent-dir fsync failure on R2 stop -> crash -> real restart!
    fail_fdir = True
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l2-fence-stop")
    assert g.submit(stop_r2).applied is True
    assert g._fence_store.durability_uncertain is True

    g.close()
    del g
    # Fail ONLY the direct fp barrier fsync (ensure_durable) after restart so atomic tmp+fdir writes work;
    # if .uncertain was NOT persisted on disk, reconcile('R1') skips ensure_durable() and pay is ALLOWED!
    fail_fdir = False
    fail_ffile = True
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs2,
        fence_store=fs2,
    )
    # Reopen clean route R1 via real public API while fp barrier fsync STILL fails!
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    g2.reconcile("R1")

    # Behavioural attack outcome FIRST: without persisted .uncertain, R1 would be ALLOWED!
    dec_f = g2.authorize("R1", "pay", amount=10)
    assert dec_f.allow is False, f"persisted FenceStore uncertainty MUST block R1 pay after restart: {dec_f}"
    assert fs2.durability_uncertain is True, "FenceStore.durability_uncertain MUST survive restart"
    assert _exits_ok(g2, "R1")

    # Heal fp barrier -> real barrier succeeds, clears persisted marker, and R1 authorizes cleanly!
    fail_ffile = False
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert fs2.durability_uncertain is False
    assert G.FenceStore(path=fp, exclusive_owner=False).durability_uncertain is False

    # Part B: VersionStore post-replace parent-dir fsync failure -> crash -> real restart!
    fail_vdir = True
    head.rv["R2"] = 2
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.versions.durability_uncertain is True

    g2.close()
    del g2
    vs3 = G.VersionStore(path=vp)
    fs3 = G.FenceStore(path=fp)
    g3 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs3,
        fence_store=fs3,
    )
    assert g3.reconcile("R1").applied is False
    assert g3.authorize("R1", "pay", amount=10).allow is False
    assert vs3.durability_uncertain is True, "VersionStore.durability_uncertain MUST survive restart"
    # While vdir fsync STILL fails, a no-op write (head_floors['R2']==2 already on disk) MUST still fail!
    with pytest.raises(G.GateRefused):
        vs3.record_head_floor("R2", 2)
    assert vs3.durability_uncertain is True
    assert _exits_ok(g3, "R1")

    # Heal vdir -> flush barrier clears persisted marker, real reopen of R1 succeeds!
    fail_vdir = False
    assert g3._flush_pending_floors() is None
    assert vs3.durability_uncertain is False
    assert G.VersionStore(path=vp, exclusive_owner=False).durability_uncertain is False
    r1_v3 = rec(3, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v3")
    public.publish(r1_v3)
    assert g3.submit(r1_v3).applied is True
    head.rv["R1"] = 3
    assert g3.reconcile("R1").applied is True
    assert g3.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g3, "R1")


# ---------------------------------------------------------------------------
# Group 6: Control (MUST pass on both r1p and r1q/r1r)
# ---------------------------------------------------------------------------


def test_control_r1q_unretired_dropped_route_still_refuses_and_exits_stay_open(tmp_path):
    """Control: without a published 2-key retirement record, omitting a previously observed
    watermarked route R2 from head['route_versions'] still refuses value acts on R1 and R2
    immediately AND after a real disk-reload restart + real reopen attempt, while exits and
    offline stops stay open."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    del head.rv["R2"]
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Real restart from disk with R2 still omitted + real reopen attempt for R1 -> MUST still refuse!
    del g
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")
    stop = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ctrl-stop")
    assert g2.submit(stop).applied is True
