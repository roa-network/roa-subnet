"""Core build fix round 1i (LAW #13751; CD-M-13; CD-N-46/47; CD-P-2295..2302).

Targets ALL H/M/L findings from BOTH independent R1h reviews:
1. REVIEW-r1h-opus.md (Opus first review):
   - R1H-M1: creation marker + explicit init() on file-backed VersionStore & FenceStore so a missing store
     file = LOST -> fail closed for value-raising acts while exit acts remain allowed (Opus probes A, B, D, E);
     cross-store creation marker binding catches delete+re-init; require_reconcile defaults to True when
     fence_store (or enforcer_set) is configured; head route_versions / fence_hashes / enforcer_fences_fresh
     REQUIRED when enforcer_set is configured; never resume on an earlier record (CD-P-2300).
   - R1H-L1: reconcile_log written durably BEFORE applying head stops (CD-P-2300) and survives restarts.
   - R1H-L2: re-verify signatures on reload of BOTH pending_clear records (and bind names to signed
     record.cleared_one_key_ids + record_hash) AND spent hashes (verified two-key clearing record proofs).
   - R1H-L3: historical signer-slot check for retired-key stops (retired_a / retired_b; no "RETIRED" bypass).
   - R1H-L4: retired-key head stop admitted during reconcile() via admitted_one_key_slot_of (still fail closed
     until a fresh two-key record under active keys clears its hash; direct submit() still refuses retired keys).
2. REVIEW-r1h-kimi.md (Kimi second review):
   - K-H1: lost durable fence file treated as empty -> reconcile() reopens payment (same family as R1H-M1).
   - K-H2: persisted pending_clear.names not bound to signed record -> tampering names cleared wrong stop.
   - K-M1: route-scoped reconcile("R1") cleared global restore flag and released sibling route R2.

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1h/work; every test_control_* case passes
on both work-r1h/work and work-r1i/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import replace

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, Head, PublicRecords, rec, scope, sign

KEY_A_NEW = "pub-a-new"
KEY_B_NEW = "pub-b-new"


def _verify(key: str, digest: str, sig: str) -> bool:
    return sig == f"sig|{key}|{digest}"


def _init_versions(vp):
    if hasattr(G.VersionStore, "init"):
        return G.VersionStore.init(vp)
    return G.VersionStore(path=vp)


def _init_fence(fp):
    if hasattr(G.FenceStore, "init"):
        return G.FenceStore.init(fp)
    return G.FenceStore(path=fp)


def _route_entry(data: dict, route_id: str) -> dict:
    if "routes" in data and isinstance(data["routes"], dict):
        return data["routes"][route_id]
    return data[route_id]


def _pub_index(zero_routes: tuple[str, ...] = ("R1", "R2")) -> PublicRecords:
    """R1m/R1o test double: explicit complete=True and explicit zero entries on raw .published index
    (opt-in via allow_raw_published_index=True; INV-M6 / T-M1)."""
    p = PublicRecords()
    p.complete = True
    for r in zero_routes:
        p.published[(r, 0)] = {"source": "own_node", "route_id": r, "version": 0}
    return p


def _setup_stopped_route(tmp_path):
    """Matches Opus probe_review_r1h._setup (aligned for R1j/R1m mandatory enforcer_set + INV-M6):
    v1 open + one-key revoke stop persisted to vp and fp."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    vs = _init_versions(vp)
    fs = _init_fence(fp)
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
        head=head, public_records=public, clock=lambda: NOW, fence_store=fs,
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="s1")
    assert g.submit(stop).applied is True
    assert g.authorize("R1", "pay", amount=1).allow is False
    return vp, fp, public, v1, stop


class _BoundHead:
    def __init__(self, *, route_versions=None, fence_hashes=None, enforcer_fences_fresh=True,
                 records=None, include_rv=True, include_fh=True, include_fresh=True):
        self.route_versions = {} if route_versions is None else dict(route_versions)
        self.fence_hashes = {} if fence_hashes is None else {k: list(v) for k, v in fence_hashes.items()}
        self.enforcer_fences_fresh = enforcer_fences_fresh
        self.records = list(records or [])
        self.include_rv = include_rv
        self.include_fh = include_fh
        self.include_fresh = include_fresh
        self.committed: list[G.Record] = []

    def read(self) -> dict:
        out = {"committed_at": NOW - 5.0, "proven": True}
        if self.include_rv:
            out["route_versions"] = dict(self.route_versions)
        if self.include_fh:
            out["fence_hashes"] = {k: list(v) for k, v in self.fence_hashes.items()}
        if self.include_fresh:
            out["enforcer_fences_fresh"] = self.enforcer_fences_fresh
        return out

    def one_key_records(self, route_id: str | None = None) -> list[G.Record]:
        if route_id is None:
            return list(self.records)
        return [r for r in self.records if r.route_id == route_id]

    def commit_one_key(self, record: G.Record) -> None:
        self.committed.append(record)
        digest = G.record_hash(record)
        hashes = self.fence_hashes.setdefault(record.route_id, [])
        if digest not in hashes:
            hashes.append(digest)
        if all(G.record_hash(r) != digest for r in self.records):
            self.records.append(record)


# ---------------------------------------------------------------------------
# R1H-M1 / K-H1: Opus Probes A, B, D, E + Kimi Lost Fence + Default Reconcile
#                + Creation Marker Binding + Enforcer Set Required Head Keys
# ---------------------------------------------------------------------------


def test_mustfail_r1h_m1_probe_A_lost_fence_default_restart_fails_closed(tmp_path):
    """Opus Probe A: fence file deleted; restart with defaults (no require_reconcile kwarg); a later v2
    open that does not name the stop must NOT authorize pay (exits stay allowed)."""
    vp, fp, public, _, _ = _setup_stopped_route(tmp_path)
    fp.unlink()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(path=vp),
        head=_BoundHead(route_versions={"R1": 2}, fence_hashes={"R1": []}), public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    g2.submit(v2)
    assert g2.effective_scope("R1") is None
    assert g2.authorize("R1", "pay", amount=1).allow is False
    for act in sorted(G.EXIT_ACTS):
        assert g2.authorize("R1", act).allow is True


def test_mustfail_r1h_m1_probe_B_lost_fence_reconcile_refused_and_pay_blocked(tmp_path):
    """Opus Probe B: fence file deleted; restart with require_reconcile=True; reconcile() MUST refuse
    and pay MUST stay blocked while exit acts remain allowed."""
    vp, fp, public, _, _ = _setup_stopped_route(tmp_path)
    fp.unlink()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(path=vp),
        head=_BoundHead(route_versions={"R1": 2}, fence_hashes={"R1": []}), public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        require_reconcile=True, enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    g2.submit(v2)
    r = g2.reconcile("R1")
    assert r.applied is False
    assert g2.effective_scope("R1") is None
    assert g2.authorize("R1", "pay", amount=1).allow is False
    for act in sorted(G.EXIT_ACTS):
        assert g2.authorize("R1", act).allow is True


def test_mustfail_r1h_m1_probe_D_deleted_version_file_raises_lost(tmp_path):
    """Opus Probe D: deleting version file after start OR opening a missing version file must raise
    GateRefused (never return cached value or 0)."""
    vp, fp, _, _, _ = _setup_stopped_route(tmp_path)
    vs = G.VersionStore(path=vp)
    assert vs.highest("R1") == 1
    vp.unlink()
    with pytest.raises(G.GateRefused):
        vs.highest("R1")
    vs2 = G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused):
        vs2.highest("R1")


def test_mustfail_r1h_m1_probe_E_lost_both_stores_cannot_replay_old_v1(tmp_path):
    """Opus Probe E (CD-P-2300): lose BOTH version file and fence file; replaying old v1 must NOT
    submit, reconcile, or authorize pay; all 6 exits remain allowed."""
    vp, fp, public, v1, _ = _setup_stopped_route(tmp_path)
    vp.unlink()
    fp.unlink()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(path=vp),
        head=_BoundHead(route_versions={"R1": 1}, fence_hashes={"R1": []}), public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        require_reconcile=True, enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    out = g2.submit(v1)
    r = g2.reconcile("R1")
    d = g2.authorize("R1", "pay", amount=1)
    assert out.applied is False
    assert r.applied is False
    assert d.allow is False
    for act in sorted(G.EXIT_ACTS):
        assert g2.authorize("R1", act).allow is True


def test_mustfail_k_h1_kimi_lost_fence_restored_state_cannot_reopen_via_reconcile(tmp_path):
    """Kimi K-H1 exact probe: persisted narrow stop blocks pay; delete fence file; restore v1 two-key state
    from backup; reconcile('R1') MUST refuse and pay MUST remain refused while leave stays allowed."""
    vp, fp = tmp_path / "versions.json", tmp_path / "fence.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,))
    assert gv.submit(stop).applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert fp.exists()

    gv.close()
    fp.unlink()
    restored = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    restored._routes["R1"] = G._RouteState(
        top=v1, top_signers=(KEY_A, KEY_B), two_key=v1, history={G.record_hash(v1): v1},
    )
    assert restored.authorize("R1", "pay", amount=1).allow is False
    rr = restored.reconcile("R1")
    dec = restored.authorize("R1", "pay", amount=1)
    assert rr.applied is False
    assert dec.allow is False
    assert restored.authorize("R1", "leave").allow is True


def test_mustfail_r1h_m1_fence_store_requires_reconcile_by_default(tmp_path):
    """When a fence_store is configured, require_reconcile defaults to True so value-raising acts stay
    frozen on startup/restart until reconcile() succeeds (exits stay allowed)."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    # Before reconcile(): value-raising acts MUST be refused by default
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R1", "leave").allow is True
    # After reconcile(): value-raising acts succeed
    assert gv.reconcile("R1").applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1h_m1_reinit_replaced_fence_caught_by_version_store_marker_binding(tmp_path):
    """If an attacker deletes fp and calls FenceStore.init(fp) to forge an empty initialized fence file,
    VersionStore's bound creation marker catches the replacement and fails closed."""
    assert hasattr(G.VersionStore, "init") and hasattr(G.FenceStore, "init")
    vp, fp, public, _, _ = _setup_stopped_route(tmp_path)
    # Attacker wipes fp and creates a fresh empty initialized FenceStore at the same path
    fp.unlink()
    G.FenceStore.init(fp)
    head = _BoundHead(route_versions={"R1": 2}, fence_hashes={"R1": []})
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    g2.submit(v2)
    assert g2.reconcile("R1").applied is False
    assert g2.effective_scope("R1") is None
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.authorize("R1", "leave").allow is True


def test_mustfail_r1h_m1_reinit_replaced_version_store_caught_by_fence_marker_binding(tmp_path):
    """Symmetric marker binding: wiping vp and re-initializing it is caught by FenceStore's bound version_marker."""
    assert hasattr(G.VersionStore, "init") and hasattr(G.FenceStore, "init")
    vp, fp, public, v1, _ = _setup_stopped_route(tmp_path)
    vp.unlink()
    G.VersionStore.init(vp)
    head = _BoundHead(route_versions={"R1": 1}, fence_hashes={"R1": []})
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.authorize("R1", "leave").allow is True


def test_mustfail_r1h_m1_raw_empty_json_without_creation_marker_fails_closed(tmp_path):
    """A hand-crafted '{}' file without a valid creation marker must fail closed on both stores."""
    assert hasattr(G.VersionStore, "init") and hasattr(G.FenceStore, "init")
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    vp.write_text("{}", encoding="utf-8")
    fp.write_text("{}", encoding="utf-8")
    vs = G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused):
        vs.highest("R1")
    fs = G.FenceStore(path=fp)
    with pytest.raises(G.GateRefused):
        fs.check_readable()
    # init() must also refuse to overwrite an existing file
    with pytest.raises(G.GateRefused):
        G.VersionStore.init(vp)
    with pytest.raises(G.GateRefused):
        G.FenceStore.init(fp)


@pytest.mark.parametrize("omit", ["route_versions", "fence_hashes", "enforcer_fences_fresh", "route_entry"])
def test_mustfail_r1h_m1_enforcer_set_requires_all_head_binding_keys(tmp_path, omit):
    """When enforcer_set is configured, head.read() MUST supply route_versions, fence_hashes, and
    enforcer_fences_fresh=True (including the route entry); omitting any fails closed in reconcile & authorize."""
    assert "enforcer_set" in inspect.signature(G.GateVerifier.__init__).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(
        route_versions={"R1": 0},
        fence_hashes={"R1": []},
        enforcer_fences_fresh=True,
        include_rv=True,
        include_fh=True,
        include_fresh=True,
    )
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp), enforcer_set=("e1", "e2"), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions = {} if omit == "route_entry" else {"R1": 1}
    head.fence_hashes = {} if omit == "route_entry" else {"R1": []}
    head.include_rv = (omit != "route_versions")
    head.include_fh = (omit != "fence_hashes")
    head.include_fresh = (omit != "enforcer_fences_fresh")
    assert gv.reconcile("R1").applied is False
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R1", "leave").allow is True


def test_mustfail_r1h_m1_enforcer_set_blocks_earlier_record_when_head_version_ahead(tmp_path):
    """CD-P-2300: when head route_versions is ahead of the enforcer's record, authorize & reconcile fail closed."""
    assert "enforcer_set" in inspect.signature(G.GateVerifier.__init__).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []}, enforcer_fences_fresh=True)
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp), enforcer_set=("e1", "e2"), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 2
    head.fence_hashes["R1"] = []
    assert gv.reconcile("R1").applied is False
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R1", "leave").allow is True


# ---------------------------------------------------------------------------
# K-M1: Per-route reconcile state (reconciling R1 must NOT release R2)
# ---------------------------------------------------------------------------


def test_mustfail_k_m1_reconcile_one_route_does_not_release_sibling_route():
    """Kimi K-M1 exact probe: with require_reconcile=True and two routes R1/R2, reconciling ONLY R1
    must allow R1 while leaving R2 frozen for value-raising acts (exits open) until R2 reconciles."""
    public = PublicRecords()
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(),
        head=Head(), public_records=public, clock=lambda: NOW, require_reconcile=True,
    )
    for route in ("R1", "R2"):
        first = rec(1, "open", scope(routes=(route,)), route=route)
        public.publish(first)
        assert gv.submit(first).applied is True

    assert gv.reconcile("R1").applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is True
    # R2 MUST remain frozen until R2 itself reconciles
    assert gv.effective_scope("R2") is None
    assert gv.authorize("R2", "pay", amount=1).allow is False
    assert gv.authorize("R2", "leave").allow is True

    # Reconciling R2 now unfreezes R2
    assert gv.reconcile("R2").applied is True
    assert gv.authorize("R2", "pay", amount=1).allow is True


def test_mustfail_k_m1_mark_restored_single_route_freezes_only_named_route():
    """mark_restored('R1') freezes R1 while leaving already-reconciled R2 unaffected; mark_restored() freezes all."""
    assert "route_id" in inspect.signature(G.GateVerifier.mark_restored).parameters
    public = PublicRecords()
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=G.VersionStore(),
        head=Head(), public_records=public, clock=lambda: NOW, require_reconcile=True,
    )
    for route in ("R1", "R2"):
        first = rec(1, "open", scope(routes=(route,)), route=route)
        public.publish(first)
        assert gv.submit(first).applied is True
    assert gv.reconcile().applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is True
    assert gv.authorize("R2", "pay", amount=1).allow is True

    gv.mark_restored("R1")
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R2", "pay", amount=1).allow is True
    gv.mark_restored()
    assert gv.authorize("R2", "pay", amount=1).allow is False


# ---------------------------------------------------------------------------
# R1H-L1: Durable reconcile log written BEFORE applying head stops (CD-P-2300)
# ---------------------------------------------------------------------------


def test_mustfail_r1h_l1_reconcile_log_written_durably_before_applying_stops(tmp_path):
    """CD-P-2300: reconcile() must durably persist the reconcile log entry on disk BEFORE applying
    head one-key stops, and the persisted log must survive restarts."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    v1 = rec(1, "open", scope())
    head_stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="head-stop-l1")
    h_stop = G.record_hash(head_stop)
    head = _BoundHead(
        route_versions={"R1": 0}, fence_hashes={"R1": []},
        enforcer_fences_fresh=True, records=[head_stop],
    )

    events: list[str] = []
    fs = _init_fence(fp)
    orig_save_route = fs.save_route

    def _spy_save_route(*args, **kwargs):
        # At the moment the first head stop is persisted to fence, reconcile_log MUST already be on disk!
        disk_text = fp.read_text(encoding="utf-8")
        disk_obj = json.loads(disk_text)
        has_log = isinstance(disk_obj.get("reconcile_log"), list) and any(
            h_stop in entry.get("applied_hashes", []) for entry in disk_obj["reconcile_log"]
        )
        events.append(f"save_route:log_on_disk={has_log}")
        return orig_save_route(*args, **kwargs)

    fs.save_route = _spy_save_route
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=fs, require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = [h_stop]
    assert gv.reconcile("R1").applied is True
    assert events and events[0] == "save_route:log_on_disk=True", f"expected durable log BEFORE apply: {events}"

    # Restart: durable reconcile_log must survive on disk
    gv.close()
    gv2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert any(h_stop in entry.get("applied_hashes", []) for entry in gv2.reconcile_log)


# ---------------------------------------------------------------------------
# K-H2 / R1H-L2: Re-verify signatures on reload of pending_clear & spent hashes
# ---------------------------------------------------------------------------


def test_mustfail_k_h2_tampered_pending_clear_names_fails_closed_never_clears_wrong_stop(tmp_path):
    """Kimi K-H2 exact probe: tampering persisted pending_clear.names from [h1] to [h2] must fail closed
    on reload, refuse complete_clear and pay, and never clear stop2."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    stop1 = rec(2, "narrow", scope(limit=50), keys=(KEY_A,), rid="stop-one")
    stop2 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_B,), rid="stop-two")
    assert gv.submit(stop1).applied is True and gv.submit(stop2).applied is True
    h1, h2 = G.record_hash(stop1), G.record_hash(stop2)
    v3 = rec(3, "revoke", scope(acts=()), cleared=(h1,))
    public.publish(v3)
    assert gv.submit(v3).applied is True
    head.route_versions["R1"] = 3

    # Tamper ONLY pending_clear["3"]["names"] from [h1] to [h2]
    data = json.loads(fp.read_text(encoding="utf-8"))
    pending = _route_entry(data, "R1")["pending_clear"]["3"]
    pending["names"] = [h2]
    fp.write_text(json.dumps(data), encoding="utf-8")

    v4 = rec(4, "open", scope(limit=100))
    public.publish(v4)
    gv.close()
    restored = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert restored.complete_clear("R1", 3) is False
    restored.submit(v4)
    head.route_versions["R1"] = 4
    assert restored.reconcile("R1").applied is False
    assert restored.authorize("R1", "pay", amount=40).allow is False
    assert restored.authorize("R1", "leave").allow is True


def test_mustfail_r1h_l2_tampered_pending_clear_signatures_fail_closed_on_reload(tmp_path):
    """R1H-L2: a persisted pending_clear record with forged/stripped signatures must fail closed on reload."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    stop1 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="s1")
    assert gv.submit(stop1).applied is True
    h1 = G.record_hash(stop1)
    v2 = rec(2, "revoke", scope(acts=()), cleared=(h1,))
    public.publish(v2)
    assert gv.submit(v2).applied is True
    head.route_versions["R1"] = 2

    # Forge signature on persisted pending_clear record
    data = json.loads(fp.read_text(encoding="utf-8"))
    pending = _route_entry(data, "R1")["pending_clear"]["2"]
    pending["record"]["signatures"] = [[KEY_A, "forged-sig"], [KEY_B, "forged-sig"]]
    fp.write_text(json.dumps(data), encoding="utf-8")

    gv.close()
    restored = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert restored.complete_clear("R1", 2) is False
    assert restored.reconcile("R1").applied is False
    assert restored.authorize("R1", "pay", amount=1).allow is False
    assert restored.authorize("R1", "leave").allow is True


def test_mustfail_r1h_l2_injected_unproven_spent_hash_fails_closed_on_reload(tmp_path):
    """R1H-L2: injecting a stop hash into persisted 'spent' without a verified two-key clearing record
    must fail closed on reload (cannot silently drop an active stop)."""
    vp, fp, public, _, stop = _setup_stopped_route(tmp_path)
    h_stop = G.record_hash(stop)

    # Tamper disk file: add stop's hash to spent with no signed two-key clearing proof
    data = json.loads(fp.read_text(encoding="utf-8"))
    entry = _route_entry(data, "R1")
    entry["spent"] = [h_stop]
    fp.write_text(json.dumps(data), encoding="utf-8")

    head = _BoundHead(route_versions={"R1": 2}, fence_hashes={"R1": []})
    restored = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope())
    public.publish(v2)
    restored.submit(v2)
    assert restored.reconcile("R1").applied is False
    assert restored.authorize("R1", "pay", amount=1).allow is False
    assert restored.authorize("R1", "leave").allow is True


def test_mustfail_r1h_l2_tampered_spent_proof_signature_or_wrong_cleared_list_fails_closed(tmp_path):
    """R1H-L2: even if spent_proofs is present on disk, forging its signature or swapping in a clearing record
    that did not name the spent hash must fail closed on reload."""
    assert hasattr(G.FenceStore, "init")
    vp, fp, public, _, stop = _setup_stopped_route(tmp_path)
    h_stop = G.record_hash(stop)
    # Legitimately clear stop via v2
    v2 = rec(2, "open", scope(), cleared=(h_stop,))
    public.publish(v2)
    head = _BoundHead(route_versions={"R1": 2}, fence_hashes={"R1": []})
    g1 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g1.submit(v2).applied is True

    # Tamper spent_proofs[h_stop] signature on disk
    data = json.loads(fp.read_text(encoding="utf-8"))
    entry = _route_entry(data, "R1")
    entry["spent_proofs"][h_stop]["signatures"] = [[KEY_A, "forged"], [KEY_B, "forged"]]
    fp.write_text(json.dumps(data), encoding="utf-8")

    g1.close()
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.authorize("R1", "leave").allow is True


def test_mustfail_r1h_m1_enforcer_set_valid_head_bindings_allow_reconcile_and_authorize(tmp_path):
    """R1H-M1: when enforcer_set is configured and head supplies fresh valid route_versions, fence_hashes,
    and enforcer_fences_fresh=True, reconcile() and authorize() succeed."""
    assert "enforcer_set" in inspect.signature(G.GateVerifier.__init__).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []}, enforcer_fences_fresh=True)
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp), enforcer_set=("e1", "e2"), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    assert gv.authorize("R1", "pay", amount=10).allow is False  # unreconciled
    assert gv.reconcile("R1").applied is True
    assert gv.authorize("R1", "pay", amount=10).allow is True


# ---------------------------------------------------------------------------
# R1H-L3: Historical signer-slot check for retired-key stops (no "RETIRED" skip)
# ---------------------------------------------------------------------------


def test_mustfail_r1h_l3_retired_key_stop_with_wrong_signer_slot_refused_on_reload(tmp_path):
    """R1H-L3: a retired slot-A key signing a persisted stop that claims signer_slot='B' MUST be refused
    on reload (never skipped via a 'RETIRED' sentinel)."""
    assert "retired_a" in inspect.signature(G.Pins).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    vs = _init_versions(vp)
    fs = _init_fence(fp)
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify, versions=vs,
        head=head, public_records=public, clock=lambda: NOW, fence_store=fs,
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    # Craft a stop claiming signer_slot="B" but signed by KEY_A (historical slot A)
    raw_bad = G.Record(
        record_id="bad-slot-stop", route_id="R1", version=2, kind="revoke",
        scope=scope(acts=()), issued_at=NOW - 10, expiry=NOW + 86_400,
        finding_hash="f1", ruling_id="r1", base_version=1, base_hash=G.record_hash(v1),
        signer_slot="B",
    )
    bad_stop = raw_bad.with_signatures((sign(KEY_A, raw_bad),))
    bad_hash = G.record_hash(bad_stop)
    # Persist it directly into fence store to simulate disk reload after KEY_A rotated to retired_a
    fs.save_route("R1", {bad_hash: G._Admitted(bad_stop, bad_hash, True)}, set(), {})

    pins_rot = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired_a=frozenset({KEY_A}))
    gv.close()
    gv2 = G.GateVerifier(
        pins=pins_rot, verify=_verify, versions=G.VersionStore(path=vp),
        head=head, public_records=public, clock=lambda: NOW, fence_store=G.FenceStore(path=fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert gv2.reconcile("R1").applied is False
    assert gv2.authorize("R1", "pay", amount=1).allow is False
    assert gv2.authorize("R1", "leave").allow is True


def test_mustfail_r1h_l3_unslotted_bare_retired_key_cannot_bypass_slot_check(tmp_path):
    """A retired key without a historical slot mapping (neither active slot nor retired_a/retired_b)
    must not verify stops via a wildcard 'RETIRED' sentinel."""
    pins = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired=frozenset({KEY_A}))
    assert pins.admitted_one_key_slot_of(KEY_A) is None


# ---------------------------------------------------------------------------
# R1H-L4: Retired-key head stop must not leave route permanently stuck
# ---------------------------------------------------------------------------


def test_mustfail_r1h_l4_retired_key_head_stop_reconciles_stays_fail_closed_and_recovers(tmp_path):
    """R1H-L4 (CD-P-2302): a committed-head one-key stop signed by a now-retired slot-A key must be
    admitted during reconcile() (NOT leave reconcile permanently stuck), keep value acts fail-closed,
    refuse direct submit() of new stops by the retired key, and recover cleanly once a fresh two-key
    record under active keys names the stop's canonical hash."""
    assert "retired_a" in inspect.signature(G.Pins).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    # Pre-rotation one-key revoke by KEY_A (historical slot A) held on the committed head (head at v1)
    retired_stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="pre-rot-stop", base=v1)
    stop_hash = G.record_hash(retired_stop)

    head = _BoundHead(
        route_versions={"R1": 1}, fence_hashes={"R1": [stop_hash]},
        enforcer_fences_fresh=True, records=[retired_stop],
    )
    pins_rot = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired_a=frozenset({KEY_A}))
    gv = G.GateVerifier(
        pins=pins_rot, verify=_verify, versions=_init_versions(vp),
        head=head, public_records=public, clock=lambda: NOW,
        fence_store=_init_fence(fp), enforcer_set=("e1", "e2"), enforcer_id="e1",
        allow_raw_published_index=True,
    )
    # Direct submit() of a new stop by retired KEY_A MUST still be refused (CD-P-2302)
    assert gv.submit(retired_stop).applied is False

    # Active keys open fresh v2 > head_ver 1 (does not yet name retired_stop)
    v2 = rec(2, "open", scope(limit=200), keys=(KEY_A_NEW, KEY_B))
    public.publish(v2)
    assert gv.submit(v2).applied is True
    head.route_versions["R1"] = 2

    # reconcile() MUST succeed by admitting the head's pre-rotation stop via admitted_one_key_slot_of
    rr = gv.reconcile("R1")
    assert rr.applied is True, rr.reason
    assert stop_hash in gv.one_key_hashes("R1")
    # Still FAIL CLOSED because retired_stop is a revoke in force! Exits stay open.
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R1", "leave").allow is True

    # Documented recovery path: fresh two-key record v3 under active keys clears stop_hash by name
    v3 = rec(3, "open", scope(limit=200), keys=(KEY_A_NEW, KEY_B), cleared=(stop_hash,))
    public.publish(v3)
    head.route_versions["R1"] = 3
    assert gv.submit(v3).applied is True
    assert stop_hash not in gv.one_key_hashes("R1")
    assert gv.authorize("R1", "pay", amount=100).allow is True


def test_mustfail_r1h_l4_retired_key_head_stop_wrong_slot_still_fails_closed(tmp_path):
    """R1H-L3 + R1H-L4: a head stop signed by retired slot-A key claiming signer_slot='B' MUST still be refused."""
    assert "retired_a" in inspect.signature(G.Pins).parameters
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    raw_bad = G.Record(
        record_id="head-bad-slot", route_id="R1", version=2, kind="revoke",
        scope=scope(acts=()), issued_at=NOW - 10, expiry=NOW + 86_400,
        finding_hash="f1", ruling_id="r1", base_version=1, base_hash=G.record_hash(v1),
        signer_slot="B",
    )
    bad_stop = raw_bad.with_signatures((sign(KEY_A, raw_bad),))
    head = _BoundHead(
        route_versions={"R1": 1}, fence_hashes={"R1": [G.record_hash(bad_stop)]},
        enforcer_fences_fresh=True, records=[bad_stop],
    )
    pins_rot = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired_a=frozenset({KEY_A}))
    gv = G.GateVerifier(
        pins=pins_rot, verify=_verify, versions=_init_versions(vp),
        head=head, public_records=public, clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    v2 = rec(2, "open", scope(), keys=(KEY_A_NEW, KEY_B))
    public.publish(v2)
    assert gv.submit(v2).applied is True
    head.route_versions["R1"] = 2
    assert gv.reconcile("R1").applied is False
    assert gv.authorize("R1", "pay", amount=1).allow is False
    assert gv.authorize("R1", "leave").allow is True


# ---------------------------------------------------------------------------
# Positive controls (must pass on both r1h and r1i)
# ---------------------------------------------------------------------------


def test_control_r1i_pending_clear_untampered_clears_only_signed_stop_after_restart(tmp_path):
    """Control for K-H2: an untampered pending_clear clears ONLY stop1 (named in signed record)
    and leaves stop2 blocking pay after restart."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _BoundHead(route_versions={"R1": 0}, fence_hashes={"R1": []})
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=_init_fence(fp),
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.route_versions["R1"] = 1
    head.fence_hashes["R1"] = []
    stop1 = rec(2, "narrow", scope(limit=50), keys=(KEY_A,), rid="stop-one")
    stop2 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_B,), rid="stop-two")
    assert gv.submit(stop1).applied is True and gv.submit(stop2).applied is True
    h1, h2 = G.record_hash(stop1), G.record_hash(stop2)
    v3 = rec(3, "revoke", scope(acts=()), cleared=(h1,))
    public.publish(v3)
    assert gv.submit(v3).applied is True
    head.route_versions["R1"] = 3

    v4 = rec(4, "open", scope(limit=100))
    public.publish(v4)
    gv.close()
    restored = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore(path=vp), head=head, public_records=public,
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert restored.complete_clear("R1", 3) is True
    assert restored.submit(v4).applied is True
    head.route_versions["R1"] = 4
    assert restored.reconcile("R1").applied is True
    assert h1 not in restored.one_key_hashes("R1")
    assert h2 in restored.one_key_hashes("R1")
    assert restored.authorize("R1", "pay", amount=40).allow is False
    assert restored.authorize("R1", "hold").allow is True


def test_control_r1i_exits_always_allowed_across_all_failure_modes(tmp_path):
    """CD-N-46 control: all 6 exit acts remain unconditionally allowed when fence is corrupt/down."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    fp.write_text("{corrupt", encoding="utf-8")
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=_init_versions(vp), head=Head(fail=True), public_records=PublicRecords(),
        clock=lambda: NOW, fence_store=G.FenceStore(path=fp), require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1",
    )
    for act in sorted(G.EXIT_ACTS):
        assert gv.authorize("R1", act).allow is True
    assert gv.authorize("R1", "pay", amount=1).allow is False
