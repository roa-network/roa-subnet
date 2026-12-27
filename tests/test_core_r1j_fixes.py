"""Core build fix round 1j (LAW #13751; FOC-1 #13612; CD-M-13; CD-N-46/47; CD-P-2295..2302).

Targets ALL findings from BOTH independent R1i reviews:
1. REVIEW-r1i-kimi.md (Kimi review):
   - R1I-H1: total-loss delete+init() of BOTH stores followed by old-v1 replay when head bindings are optional
     or head already knows the route version; requires mandatory enforcer_id + enforcer_set with file-backed
     stores and fresh two-key record strictly ABOVE committed head version before any value act (CD-P-2300).
2. REVIEW-r1i-opus.md (Opus review):
   - R1I-M1 (N1, N2b, N4):
     (1) enforcer_id + enforcer_set MANDATORY whenever a file-backed store is used; every marker binding keyed
         strictly by enforcer_id (never by path), plus FenceStore enforcer_id binding.
     (2) init() on a route the head already knows (route_versions[route] > 0) records durable recovery_floor
         and requires a fresh active two-key record STRICTLY ABOVE the head version before any value act.
     (3) local one-key stops commit immediately to the head via commit_one_key when reachable; while any local
         stop is uncommitted at the head (or absent from head fence_hashes), the route stays frozen for all
         value-raising acts while all 6 exit acts remain allowed (CD-P-2295/2300/2301).
   - R1I-L1: persisted pending_clear verified on reload via admitted_two_key_slot_of so key rotation does NOT
     wedge the fence store or sibling routes; complete_clear() retains active slot_of check (still fail closed,
     no auto-clear under retired keys); documented safe exit path via fresh active two-key record naming stop hash.
   - R1I-L2: documented two-key-authorised version-store loss recovery (recover_version_store) when VersionStore
     is lost/re-initialized while FenceStore is intact (requires active two-key record above head, own-node
     readback, proven fresh head, intact verified fence, records recovery floors for all routes, preserves all stops).

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1i/work; every test_control_* case passes
on both work-r1i/work and work-r1j/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import json

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, Head, PublicRecords, rec, scope, sign

KEY_A_NEW = "pub-a-new"
KEY_B_NEW = "pub-b-new"


def _verify(key: str, digest: str, sig: str) -> bool:
    return sig == f"sig|{key}|{digest}"


def _exits_ok(gv: G.GateVerifier, route_id: str = "R1") -> bool:
    return all(gv.authorize(route_id, act).allow for act in sorted(G.EXIT_ACTS))


class _CommitHead(Head):
    """Committed head supporting route_versions, fence_hashes, enforcer_fences_fresh, one_key_records,
    and commit_one_key (configurable to fail, ignore, or be absent)."""

    def __init__(
        self,
        *,
        rv: dict | None = None,
        fh: dict | None = None,
        fresh: bool = True,
        stops: tuple | list = (),
        fail_read: bool = False,
        fail_commit: bool = False,
        noop_commit: bool = False,
    ) -> None:
        super().__init__(fail=fail_read)
        self.rv: dict[str, int] = dict(rv or {})
        self.fh: dict[str, list[str]] = {k: list(v) for k, v in (fh or {}).items()}
        self.fresh = fresh
        self.stops: list[G.Record] = list(stops)
        self.fail_commit = fail_commit
        self.noop_commit = noop_commit
        self.commit_calls: list[G.Record] = []

    def read(self) -> dict:
        d = super().read()
        d["route_versions"] = dict(self.rv)
        d["fence_hashes"] = {k: list(v) for k, v in self.fh.items()}
        d["enforcer_fences_fresh"] = self.fresh
        return d

    def one_key_records(self, route_id: str | None = None) -> list[G.Record]:
        return [s for s in self.stops if route_id is None or s.route_id == route_id]

    def commit_one_key(self, record: G.Record) -> None:
        self.commit_calls.append(record)
        if self.fail_commit:
            raise RuntimeError("head commit unavailable")
        if self.noop_commit:
            return
        digest = G.record_hash(record)
        hashes = self.fh.setdefault(record.route_id, [])
        if digest not in hashes:
            hashes.append(digest)
        if all(G.record_hash(s) != digest for s in self.stops):
            self.stops.append(record)


class _NoCommitHead(Head):
    """Committed head with binding keys but NO commit_one_key method."""

    def __init__(self, *, rv: dict | None = None, fh: dict | None = None, fresh: bool = True, stops=()) -> None:
        super().__init__()
        self.rv = dict(rv or {})
        self.fh = {k: list(v) for k, v in (fh or {}).items()}
        self.fresh = fresh
        self.stops = list(stops)

    def read(self) -> dict:
        d = super().read()
        d["route_versions"] = dict(self.rv)
        d["fence_hashes"] = {k: list(v) for k, v in self.fh.items()}
        d["enforcer_fences_fresh"] = self.fresh
        return d

    def one_key_records(self, route_id: str | None = None) -> list[G.Record]:
        return [s for s in self.stops if route_id is None or s.route_id == route_id]


def _pub_index(zero_routes: tuple[str, ...] = ("R1", "R2")) -> PublicRecords:
    """R1m/R1o test double: explicit complete=True and explicit zero entries on raw .published index
    (opt-in via allow_raw_published_index=True; INV-M6 / T-M1)."""
    p = PublicRecords()
    p.complete = True
    for r in zero_routes:
        p.published[(r, 0)] = {"source": "own_node", "route_id": r, "version": 0}
    return p


def _setup_route_v1_stopped(tmp_path, *, head=None, enforcer_set=("e1",), enforcer_id="e1"):
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = head if head is not None else _CommitHead()
    h.rv.setdefault("R1", 0)
    h.fh.setdefault("R1", [])
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        require_reconcile=False, enforcer_set=enforcer_set, enforcer_id=enforcer_id,
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh.setdefault("R1", [])
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="s1")
    assert g.submit(stop).applied is True
    assert g.authorize("R1", "pay", amount=1).allow is False
    return vp, fp, public, h, v1, stop


# ---------------------------------------------------------------------------
# Group 1: R1I-H1 + R1I-M1 (1) — Mandatory enforcer_id + enforcer_set &
#          enforcer_id-only marker bindings (Opus N1, N4; Kimi R1I-H1)
# ---------------------------------------------------------------------------


def test_mustfail_r1i_h1_m1_probe_N1_file_backed_stores_require_enforcer_set_and_id(tmp_path):
    """Opus Probe N1 & Kimi R1I-H1: file-backed VersionStore or FenceStore MUST refuse construction
    unless BOTH enforcer_set and enforcer_id are explicitly configured."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = PublicRecords()

    # Neither enforcer_set nor enforcer_id with both file-backed stores -> MUST raise GateRefused
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
            head=Head(), public_records=public, clock=lambda: NOW, fence_store=fs,
        )
    # File-backed VersionStore alone without enforcer_set/enforcer_id -> MUST raise GateRefused
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
            head=Head(), public_records=public, clock=lambda: NOW,
        )
    # File-backed FenceStore alone without enforcer_set/enforcer_id -> MUST raise GateRefused
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(),
            head=Head(), public_records=public, clock=lambda: NOW, fence_store=fs,
        )
    # enforcer_set without enforcer_id -> MUST raise GateRefused
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
            head=Head(), public_records=public, clock=lambda: NOW, fence_store=fs,
            enforcer_set=("e1",),
        )
    # enforcer_id without enforcer_set -> MUST raise GateRefused
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
            head=Head(), public_records=public, clock=lambda: NOW, fence_store=fs,
            enforcer_id="e1",
        )


def test_mustfail_r1i_h1_kimi_both_reinit_head_omits_optional_bindings_blocks_v1_replay(tmp_path):
    """Kimi R1I-H1 (without optional head keys): after delete+init() of BOTH stores, a head omitting
    route_versions/fence_hashes/enforcer_fences_fresh MUST refuse old-v1 submit, reconcile, and pay,
    while keeping all 6 exits allowed."""
    vp, fp, public, _, v1, _ = _setup_route_v1_stopped(tmp_path)
    vp.unlink()
    fp.unlink()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=Head(), public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g2.submit(v1).applied is False
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


def test_mustfail_r1i_m1_probe_N4_fence_reinit_new_path_caught_by_enforcer_id_not_path(tmp_path):
    """Opus Probe N4: fence lost and re-initialized at a NEW path fp2. Because enforcer_id is mandatory
    with file-backed stores and marker bindings are keyed strictly by enforcer_id (never by path),
    re-initializing at fp2 MUST be refused and v3 open not naming the stop MUST NOT allow pay."""
    vp, fp, public, h, _, _ = _setup_route_v1_stopped(tmp_path)
    # Confirm version store bound marker strictly under enforcer_id "e1", never under a filesystem path
    raw_v = json.loads(vp.read_text(encoding="utf-8"))
    assert list(raw_v["fence_markers"].keys()) == ["e1"]
    assert str(fp.resolve()) not in raw_v["fence_markers"]

    fp.unlink()
    fp2 = tmp_path / "f2.json"
    # Attempting Opus Probe N4 without enforcer_id/enforcer_set is refused outright
    with pytest.raises(G.GateRefused):
        G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
            versions=G.VersionStore(path=vp), head=Head(), public_records=public,
            clock=lambda: NOW, fence_store=G.FenceStore.init(fp2),
        )
    # Even with enforcer_id="e1" and a fresh fence at fp2, VersionStore catches marker mismatch for "e1"
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp2),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g2.reconcile("R1").applied is False
    v3 = rec(3, "open", scope())
    public.publish(v3)
    g2.submit(v3)
    h.rv["R1"] = 3
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


def test_mustfail_r1i_m1_fence_store_enforcer_id_mismatch_refused(tmp_path):
    """A FenceStore bound to enforcer_id 'e1' cannot be silently attached to enforcer_id 'e2'."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1", "e2"), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g1.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g1.reconcile("R1").applied is True

    # Attach the same FenceStore file to enforcer_id 'e2' and open v2 -> MUST fail closed on enforcer_id mismatch
    g1.close()
    g_other = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1", "e2"), enforcer_id="e2", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    g_other.submit(v2)
    h.rv["R1"] = 2
    assert g_other.reconcile("R1").applied is False
    assert g_other.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g_other) is True


# ---------------------------------------------------------------------------
# Group 2: R1I-H1 + R1I-M1 (2) — init() on route head already knows requires
#          fresh two-key record ABOVE head version (Opus N2, N2b; Kimi R1I-H1)
# ---------------------------------------------------------------------------


def test_mustfail_r1i_m1_probe_N2b_both_reinit_head_lacks_stop_blocks_v1_and_requires_above_head(tmp_path):
    """Opus Probe N2b & Kimi R1I-H1: total local loss (both stores deleted & re-init) while head reports
    route_versions={'R1': 1} and lacks the stop. Replaying old v1 MUST fail; only a fresh active two-key
    v2 strictly above head version 1 can re-open R1; all 6 exits remain allowed."""
    public = _pub_index()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    h2 = _CommitHead(rv={"R1": 1}, fh={"R1": []}, fresh=True, stops=[])
    vp2, fp2 = tmp_path / "v2.json", tmp_path / "f2.json"

    g3 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp2), head=h2, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp2),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g3.submit(v1).applied is False
    assert g3.reconcile("R1").applied is False
    assert g3.effective_scope("R1") is None
    assert g3.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g3) is True

    # Durable recovery floor survives restart even if head later forgets R1
    h_empty = _CommitHead(rv={}, fh={}, fresh=True, stops=[])
    g4 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp2, exclusive_owner=False), head=h_empty, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp2, exclusive_owner=False),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g4.submit(v1).applied is False
    assert g4.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g4) is True

    # Re-opening succeeds ONLY with a fresh active two-key record v2 > 1 with own-node readback
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g3.submit(v2).applied is True
    h2.rv["R1"] = 2
    assert g3.reconcile("R1").applied is True
    assert g3.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1i_h1_both_reinit_head_has_stop_blocks_v1_and_keeps_stop_until_named(tmp_path):
    """Opus Probe N2 strengthened: after both stores are deleted & re-init against a head carrying v1 + stop,
    v1 replay is refused at submit(); fresh v2 not naming stop pulls stop and still blocks pay; fresh v3
    naming stop clears it."""
    vp, fp, public, h, v1, stop = _setup_route_v1_stopped(tmp_path)
    h_stop = G.record_hash(stop)
    vp.unlink()
    fp.unlink()

    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g2.submit(v1).applied is False
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Fresh v2 above head version 1, but NOT naming stop -> stop still applies after reconcile
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g2.submit(v2).applied is True
    h.rv["R1"] = 2
    assert g2.reconcile("R1").applied is True
    assert h_stop in g2.one_key_hashes("R1")
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Fresh v3 naming h_stop clears stop and re-opens R1
    v3 = rec(3, "open", scope(), cleared=(h_stop,))
    public.publish(v3)
    assert g2.submit(v3).applied is True
    h.rv["R1"] = 3
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1i_h1_reinit_with_head_down_refuses_open_but_keeps_offline_stop_and_exits(tmp_path):
    """CD-P-2300 / CD-P-2295: after store init(), if the committed head is unreachable, submit(open) MUST
    fail closed (cannot prove head version is 0), while offline one-key stops and all 6 exits still work."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(fail_read=True, fail_commit=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    # One-key stop still applies locally offline (CD-P-2295)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="offline-stop")
    assert g.submit(stop).applied is True
    assert G.record_hash(stop) in g.one_key_hashes("R1")
    assert _exits_ok(g) is True


def test_mustfail_r1i_h1_both_reinit_higher_head_version_refuses_equal_and_lower_replay(tmp_path):
    """Head already knows R1 at version 5: after store init(), neither v1 nor equal v5 can open R1;
    only fresh v6 > 5 with active two-key signatures and own-node readback can."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    v5_init = rec(5, "open", scope())
    public.publish(v5_init)
    h = _CommitHead(rv={"R1": 5}, fh={"R1": []}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    for ver in (1, 5):
        old_rec = rec(ver, "open", scope())
        public.publish(old_rec)
        assert g.submit(old_rec).applied is False
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    v6 = rec(6, "open", scope())
    public.publish(v6)
    assert g.submit(v6).applied is True
    h.rv["R1"] = 6
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


# ---------------------------------------------------------------------------
# Group 3: R1I-M1 (3) — Stops committed to head before durable, else route
#          frozen while any local stop is uncommitted (CD-P-2295/2300/2301)
# ---------------------------------------------------------------------------


def test_mustfail_r1i_m1_uncommitted_stop_freezes_route_across_restart_until_committed(tmp_path):
    """When head.commit_one_key fails during submit(narrow), the stop applies locally at once (CD-P-2295)
    with head_committed=False, and the route stays FROZEN for all value acts (even 'hold') across restarts
    until reconcile() commits the stop to the head (exits always allowed)."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True

    # Head commit fails -> narrow stop still accepted locally, but head_committed=False & route frozen
    h.fail_commit = True
    narrow = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="n-uncomm")
    out = g.submit(narrow)
    assert out.applied is True
    assert getattr(out, "head_committed", None) is False
    assert g.effective_scope("R1") is None
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert g.authorize("R1", "hold").allow is False  # frozen while uncommitted!
    assert _exits_ok(g) is True

    # Restart: uncommitted status persisted on disk; route still frozen while head commit fails
    g.close()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g2.submit(v2).applied is True
    h.rv["R1"] = 2
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "hold").allow is False
    assert _exits_ok(g2) is True

    # Head recovers -> reconcile() commits narrow to head, unfreezing narrowed scope ('hold' allowed, 'pay' blocked)
    h.fail_commit = False
    assert g2.reconcile("R1").applied is True
    assert G.record_hash(narrow) in h.fh["R1"]
    assert g2.authorize("R1", "hold").allow is True
    assert g2.authorize("R1", "pay", amount=1).allow is False


def test_mustfail_r1i_m1_stop_commits_immediately_when_head_answers(tmp_path):
    """When head answers and commit_one_key succeeds, submit(narrow) commits to head immediately
    (head_committed=True) and narrowed scope stays usable."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True

    narrow = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="n-comm")
    out = g.submit(narrow)
    assert out.applied is True
    assert getattr(out, "head_committed", None) is True
    assert len(h.commit_calls) == 1
    assert G.record_hash(narrow) in h.fh["R1"]
    assert g.authorize("R1", "hold").allow is True
    assert g.authorize("R1", "pay", amount=1).allow is False


def test_mustfail_r1i_m1_local_stop_absent_from_head_fence_hashes_freezes_route(tmp_path):
    """Even if commit_one_key returned without raising (noop_commit), if head.fence_hashes['R1'] does NOT
    include the local stop hash, authorize() and reconcile() MUST freeze the route (exits allowed)."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []}, noop_commit=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True

    narrow = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="n-noop")
    assert g.submit(narrow).applied is True
    assert G.record_hash(narrow) not in h.fh["R1"]
    assert g.effective_scope("R1") is None
    assert g.authorize("R1", "hold").allow is False
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g) is True


def test_mustfail_r1i_m1_head_without_commit_hook_freezes_route_on_local_stop(tmp_path):
    """With enforcer_set and a head lacking commit_one_key, admitting a local narrow freezes the route
    (head_committed=False, hold refused, reconcile refused, exits allowed)."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _NoCommitHead(rv={"R1": 0}, fh={"R1": []})
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True

    narrow = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="n-nohook")
    out = g.submit(narrow)
    assert out.applied is True
    assert getattr(out, "head_committed", None) is False
    assert g.authorize("R1", "hold").allow is False
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g) is True


# ---------------------------------------------------------------------------
# Group 4: R1I-L1 — Pending clear after key rotation (safe exit path, still
#          fail closed, no auto-clear)
# ---------------------------------------------------------------------------


def test_mustfail_r1i_l1_pending_clear_after_rotation_keeps_store_usable_no_auto_clear_and_recovers(tmp_path):
    """R1I-L1: a pending_clear written before rotating KEY_A -> retired_a must NOT wedge the whole
    FenceStore or sibling route R2; complete_clear MUST still return False (no auto-clear under retired key);
    R1 stays fail closed until a fresh active two-key record names stop1's hash."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []})
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1", "R2"),
    )
    for route in ("R1", "R2"):
        v1 = rec(1, "open", scope(routes=(route,)), route=route)
        public.publish(v1)
        assert g1.submit(v1).applied is True
        h.rv[route] = 1
        h.fh[route] = []
    assert g1.reconcile().applied is True

    stop1 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="r1-stop")
    assert g1.submit(stop1).applied is True
    h1 = G.record_hash(stop1)
    # Two-key revoke v2 naming h1, NOT yet published -> stored in pending_clear[2]
    v2_rev = rec(2, "revoke", scope(acts=()), cleared=(h1,))
    assert g1.submit(v2_rev).applied is True
    h.rv["R1"] = 2

    # Rotate KEY_A -> KEY_A_NEW (KEY_A moved to retired_a)
    g1.close()
    pins_rot = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired_a=frozenset({KEY_A}))
    g2 = G.GateVerifier(
        pins=pins_rot, verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    # Sibling route R2 MUST NOT be wedged by R1's rotated pending_clear
    v2_r2 = rec(2, "open", scope(routes=("R2",)), route="R2", keys=(KEY_A_NEW, KEY_B))
    public.publish(v2_r2)
    assert g2.submit(v2_r2).applied is True
    h.rv["R2"] = 2
    assert g2.reconcile("R2").applied is True
    assert g2.authorize("R2", "pay", amount=1).allow is True

    # On R1: even if v2_rev is now published, complete_clear MUST refuse (no auto-clear under retired key!)
    public.publish(v2_rev)
    assert g2.complete_clear("R1", 2) is False
    assert h1 in g2.one_key_hashes("R1")
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2, "R1") is True

    # Fresh active two-key v3 NOT naming h1 -> stop1 STILL blocks pay!
    v3_r1 = rec(3, "open", scope(), keys=(KEY_A_NEW, KEY_B))
    public.publish(v3_r1)
    assert g2.submit(v3_r1).applied is True
    h.rv["R1"] = 3
    assert g2.reconcile("R1").applied is True
    assert h1 in g2.one_key_hashes("R1")
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.authorize("R1", "hold").allow is True

    # Safe exit path: fresh active two-key v4 naming h1 clears stop1 and prunes obsolete pending_clear[2]
    v4_r1 = rec(4, "open", scope(), keys=(KEY_A_NEW, KEY_B), cleared=(h1,))
    public.publish(v4_r1)
    assert g2.submit(v4_r1).applied is True
    h.rv["R1"] = 4
    assert g2.reconcile("R1").applied is True
    assert h1 not in g2.one_key_hashes("R1")
    assert g2.authorize("R1", "pay", amount=1).allow is True
    disk = json.loads(fp.read_text(encoding="utf-8"))
    assert disk["routes"]["R1"]["pending_clear"] == {}


# ---------------------------------------------------------------------------
# Group 5: R1I-L2 — Documented version-store loss recovery with intact fence
# ---------------------------------------------------------------------------


def test_mustfail_r1i_l2_version_store_loss_with_intact_fence_two_key_recovery(tmp_path):
    """R1I-L2: when VersionStore is lost and re-initialized while FenceStore is intact, normal reconcile
    fails closed on version_marker mismatch; recover_version_store() requires a fresh active two-key record
    strictly above head version with own-node readback, preserves all intact stops, and records recovery
    floors for every sibling route."""
    assert hasattr(G.GateVerifier, "recover_version_store")
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []})
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1", "R2"),
    )
    v1_r1 = rec(1, "open", scope(routes=("R1",)), route="R1")
    v1_r2 = rec(1, "open", scope(routes=("R2",)), route="R2")
    public.publish(v1_r1)
    public.publish(v1_r2)
    assert g1.submit(v1_r1).applied is True
    assert g1.submit(v1_r2).applied is True
    h.rv["R1"] = 1
    h.rv["R2"] = 1
    h.fh["R1"] = []
    h.fh["R2"] = []
    assert g1.reconcile().applied is True

    stop1 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="intact-stop")
    assert g1.submit(stop1).applied is True
    h_stop1 = G.record_hash(stop1)

    # Lose VersionStore ONLY; FenceStore stays intact; operator runs VersionStore.init(vp)
    g1.close()
    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=vs_new, head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    # Fail closed on version_marker mismatch
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.authorize("R2", "pay", amount=1).allow is False
    assert _exits_ok(g2, "R1") is True and _exits_ok(g2, "R2") is True

    # Refusals on recover_version_store: one-key, equal version v1, unpublished v2
    one_key = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="not-two-key")
    assert g2.recover_version_store(one_key).applied is False
    assert g2.recover_version_store(v1_r1).applied is False
    v2_unpub = rec(2, "open", scope(routes=("R1",)), route="R1")
    assert g2.recover_version_store(v2_unpub).applied is False

    # Publish fresh active two-key v2 (above head version 1, NOT naming stop1) -> recovery succeeds!
    public.publish(v2_unpub)
    out = g2.recover_version_store(v2_unpub)
    assert out.applied is True, out.reason
    # Intact stop1 MUST still be preserved in the fence!
    assert h_stop1 in g2.one_key_hashes("R1")
    # Still frozen until reconcile after head advances to 2
    assert g2.authorize("R1", "hold").allow is False
    h.rv["R1"] = 2
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "hold").allow is True
    assert g2.authorize("R1", "pay", amount=1).allow is False  # stop1 STILL blocks pay!

    # Sibling route R2 MUST refuse old v1 replay and re-open only above head version 1
    assert g2.submit(v1_r2).applied is False
    v2_r2 = rec(2, "open", scope(routes=("R2",)), route="R2")
    public.publish(v2_r2)
    assert g2.submit(v2_r2).applied is True
    h.rv["R2"] = 2
    assert g2.reconcile("R2").applied is True
    assert g2.authorize("R2", "pay", amount=1).allow is True

    # Clearing stop1 via fresh v3 re-opens pay on R1
    v3_r1 = rec(3, "open", scope(routes=("R1",)), route="R1", cleared=(h_stop1,))
    public.publish(v3_r1)
    assert g2.submit(v3_r1).applied is True
    h.rv["R1"] = 3
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1i_l2_recover_version_store_refuses_when_fence_was_replaced(tmp_path):
    """Security boundary: recover_version_store MUST refuse when FenceStore was replaced while
    VersionStore is intact (cannot bypass fence-loss detection via version-store recovery)."""
    assert hasattr(G.GateVerifier, "recover_version_store")
    vp, fp, public, h, _, _ = _setup_route_v1_stopped(tmp_path)
    fp.unlink()
    fp2 = tmp_path / "f2.json"
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp2),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g2.recover_version_store(v2).applied is False
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


# ---------------------------------------------------------------------------
# Group 6: Controls (must pass on both unmodified work-r1i/work and work-r1j/work)
# ---------------------------------------------------------------------------


def test_control_r1j_l1_forged_or_unconfirmed_pending_clear_still_fails_closed(tmp_path):
    """R1I-L1 control: a pending_clear signed by an unconfirmed pin or with forged signature MUST still
    fail closed on reload."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g1.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    stop1 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="s-ctrl")
    assert g1.submit(stop1).applied is True
    h1 = G.record_hash(stop1)
    v2 = rec(2, "revoke", scope(acts=()), cleared=(h1,))
    assert g1.submit(v2).applied is True
    h.rv["R1"] = 2

    # Unconfirmed KEY_A -> reload MUST fail closed
    g1.close()
    g_unconf = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B, unconfirmed=frozenset({KEY_A})), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g_unconf.reconcile("R1").applied is False
    assert g_unconf.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g_unconf) is True


def test_control_r1j_probe_N5_half_bound_crash_recovers_and_keeps_stop(tmp_path):
    """Opus Probe N5 control: crash after VersionStore bound fence marker but before FenceStore bound
    version_marker re-binds cleanly on restart and preserves the stop."""
    vp, fp, public, h, _, stop = _setup_route_v1_stopped(tmp_path)
    h_stop = G.record_hash(stop)
    h.fh["R1"] = [h_stop]
    if all(G.record_hash(s) != h_stop for s in h.stops):
        h.stops.append(stop)
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw["version_marker"] = None
    fp.write_text(json.dumps(raw), encoding="utf-8")

    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g2.submit(v2).applied is True
    h.rv["R1"] = 2
    assert g2.reconcile("R1").applied is True
    assert h_stop in g2.one_key_hashes("R1")
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


def test_control_r1j_probe_N6_first_use_empty_reconcile_then_fresh_v1_allows_pay(tmp_path):
    """Opus Probe N6 control (aligned for INV-M6): brand-new first use with explicit version 0 on head &
    known_routes -> reconcile(None) succeeds -> fresh v1 opens R1 and authorizes pay."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(vp), head=h, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    assert g.reconcile(None).applied is True
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.authorize("R1", "pay", amount=1).allow is True
