"""Core build fix round 1m (LAW #13751; FOC-1 #13612; CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300).

Targets ALL findings from BOTH independent R1l reviews:
1. REVIEW-r1l-opus.md (Opus review):
   - R1L-H1 (HIGH): `.published` index path defaulted `complete` to True -> require explicit `complete is True`
     on EVERY source type (bulk, per-route mapping/int, and `.published` index); refuse raw `.published` index
     by default in production config (`allow_raw_published_index=False`), permitting it ONLY for explicit test
     doubles (`allow_raw_published_index=True` AND `complete is True`).
   - R1L-L1 (LOW): `'is there a version above'` probe (`read(r, v+1)`) must not be fooled by a version gap ->
     cross-check against every highest-version view the source exposes (per-route vs bulk vs enabled index),
     retain max monotonically, and fail closed if inconsistent.
   - R1L-L3 (LOW): log invalid `head["route_versions"]` entries/types in `_capture_head_recovery_floors()`
     instead of returning silently.
2. REVIEW-r1l-kimi.md (Kimi review):
   - R1L-H1 (HIGH): stale-but-self-attested `complete=True` initial bulk snapshot omitting an already-published
     route was cached as init OK with floor 0 -> enforce INV-M6 ("absence of a route in any source is never
     evidence of version 0"): cross-check every route on its first appearance; any route whose first observed
     public version > 0 after init while local+head have nothing is treated as the total-loss case (durably
     record recovery_floor = pub_ver, refuse <= floor, require fresh active two-key > floor).
   - R1L-L1 / R1L-L2 (LOW): H4 docstring in test_core_r1k_fixes.py + DESIGN-r1m.md invariants aligned.

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1l/work; every test_control_* case
passes on both work-r1l/work and work-r1m/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import inspect
import logging

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, PublicRecords, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _setup_route_v1_stopped, _verify
from test_core_r1k_fixes import _gv


class _StrictExplicitPublic:
    """Explicit own-node adapter returning complete=True on BOTH bulk and per-route queries."""

    def __init__(self, *, source: str = "own_node", down: bool = False) -> None:
        self._entries: dict[tuple[str, int], dict] = {}
        self._source = source
        self.down = down

    def publish(self, record: G.Record) -> None:
        self._entries[(record.route_id, record.version)] = {
            "hash": G.record_hash(record),
            "route_id": record.route_id,
            "version": record.version,
            "expiry": record.expiry,
            "source": self._source,
        }

    def read(self, route_id: str, version: int):
        if self.down:
            raise RuntimeError("own node public record unavailable")
        return self._entries.get((route_id, version))

    def highest_version(self, route_id: str) -> dict:
        if self.down:
            raise RuntimeError("own node public record unavailable")
        vers = [v for (r, v) in self._entries if r == route_id]
        return {"route_id": route_id, "version": max(vers) if vers else 0, "source": self._source, "complete": True}

    def highest_versions(self) -> dict:
        if self.down:
            raise RuntimeError("own node public record unavailable")
        out: dict[str, int] = {}
        for r, v in self._entries:
            if v > out.get(r, 0):
                out[r] = v
        return {"source": self._source, "versions": out, "complete": True}


class _IndexViews(PublicRecords):
    """Opus R1L-H1 exact adapter: .published index with NO complete attribute whose view omits R1 at init."""

    source = "own_node"

    def __init__(self) -> None:
        super().__init__()
        self.visible = None

    @property
    def published(self):
        return self._all if self.visible is None else self.visible

    @published.setter
    def published(self, value):
        self._all = value
        self.visible = value

    def read(self, route_id, version):
        return self._all.get((route_id, version))


def _make_clean_verifier(public, vp, fp, head, *, known_routes=None, **kw):
    params = inspect.signature(G.GateVerifier.__init__).parameters
    extra = dict(kw)
    if known_routes is not None and "known_routes" in params:
        extra["known_routes"] = known_routes
    return _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), head, **extra)


# ---------------------------------------------------------------------------
# Group 1: Opus R1L-H1 — .published missing complete, production raw-index
#          refusal, and complete is True required on EVERY source type
# ---------------------------------------------------------------------------


def test_mustfail_r1l_h1_opus_index_path_partial_omission_at_init(tmp_path):
    """Opus R1L-H1 exact probe: .published index with no `complete` attribute omits R1 at init (R2 only)
    after total local loss while head omits R1. Once the index becomes complete, old v1 MUST NOT submit,
    reconcile, or pay, while all 6 exits remain open."""
    vp, fp, original, _h, v1, _stop = _setup_route_v1_stopped(tmp_path, head=_CommitHead(rv={}, fh={}))
    other = rec(1, "open", scope(routes=("R2",)), route="R2")
    original.publish(other)
    public = _IndexViews()
    public.published = original.published.copy()
    vp.unlink()
    fp.unlink()
    public.visible = {("R2", 1): original.published[("R2", 1)]}
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), head)
    assert g._public_init_snapshot_ok is False
    public.visible = None
    assert g.submit(v1).applied is False
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_mustfail_r1l_h1_opus_raw_published_index_refused_in_production_default(tmp_path):
    """Opus R1L-H1: in production config (default allow_raw_published_index=False), a raw .published index
    adapter MUST be refused as a floor source even when `complete = True` is set, while exits and offline
    one-key stops stay open."""
    assert "allow_raw_published_index" in inspect.signature(G.GateVerifier.__init__).parameters
    public = PublicRecords()
    public.complete = True
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=G.VersionStore.init(vp),
        head=head,
        public_records=public,
        clock=lambda: NOW,
        fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    with pytest.raises(G.GateRefused):
        g._read_public_versions_bulk()
    with pytest.raises(G.GateRefused):
        g._public_highest_version("R1")
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="offline-raw-index")
    assert g.submit(stop).applied is True


def test_mustfail_r1l_h1_opus_index_missing_complete_even_with_test_flag_refused(tmp_path):
    """Even when explicit test-double flag allow_raw_published_index=True is passed, a .published index
    lacking explicit complete=True MUST be refused AND still retain any listed route floors monotonically."""
    assert "allow_raw_published_index" in inspect.signature(G.GateVerifier.__init__).parameters
    public = PublicRecords()  # intentionally has NO `complete` attribute
    v1_r2 = rec(1, "open", scope(routes=("R2",)), route="R2")
    public.publish(v1_r2)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=G.VersionStore.init(vp),
        head=head,
        public_records=public,
        clock=lambda: NOW,
        fence_store=G.FenceStore.init(fp),
        enforcer_set=("e1",),
        enforcer_id="e1",
        allow_raw_published_index=True,
    )
    assert g._public_init_snapshot_ok is False
    # Listed route R2 was still retained monotonically even though the index lacked complete=True
    assert g.versions.recovery_floor("R2") >= 1
    with pytest.raises(G.GateRefused):
        g._read_public_versions_bulk()
    with pytest.raises(G.GateRefused):
        g._public_highest_version("R2")
    assert _exits_ok(g, "R2") is True


def test_mustfail_r1l_h1_every_source_type_requires_complete_true(tmp_path):
    """Opus R1L-H1: explicit complete=True MUST be required on EVERY source type — including per-route
    highest_version() returning a mapping without 'complete': True AND bare-int highest_version() on an
    adapter lacking complete=True (while monotonically retaining any reported version > 0)."""

    class PerRouteMapMissingComplete:
        source = "own_node"

        def __init__(self, record: G.Record) -> None:
            self._rec = record

        def read(self, route_id: str, version: int):
            if (route_id, version) == (self._rec.route_id, self._rec.version):
                return {
                    "hash": G.record_hash(self._rec), "route_id": route_id,
                    "version": version, "expiry": self._rec.expiry, "source": "own_node",
                }
            return None

        def highest_version(self, route_id: str) -> dict:
            # Missing 'complete': True!
            return {"route_id": route_id, "source": "own_node", "version": 1 if route_id == "R1" else 0}

    class PerRouteIntMissingComplete:
        source = "own_node"

        def __init__(self, record: G.Record) -> None:
            self._rec = record

        def read(self, route_id: str, version: int):
            if (route_id, version) == (self._rec.route_id, self._rec.version):
                return {
                    "hash": G.record_hash(self._rec), "route_id": route_id,
                    "version": version, "expiry": self._rec.expiry, "source": "own_node",
                }
            return None

        def highest_version(self, route_id: str) -> int:
            return 1 if route_id == "R1" else 0

    v1 = rec(1, "open", scope())
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g1 = _gv(PerRouteMapMissingComplete(v1), G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), head)
    with pytest.raises(G.GateRefused):
        g1._public_highest_version("R1")
    assert g1.versions.public_floor("R1") >= 1
    assert g1.submit(v1).applied is False
    assert _exits_ok(g1) is True

    g2 = _gv(PerRouteIntMissingComplete(v1), G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"), head)
    with pytest.raises(G.GateRefused):
        g2._public_highest_version("R1")
    assert g2.versions.public_floor("R1") >= 1
    assert g2.submit(v1).applied is False
    assert _exits_ok(g2) is True


# ---------------------------------------------------------------------------
# Group 2: Kimi R1L-H1 & INV-M6 — Absence of a route in any source is NEVER
#          evidence of version 0 (stale-complete bulk, omitting bulk, first-obs)
# ---------------------------------------------------------------------------


def test_mustfail_r1l_h1_kimi_honest_stale_bulk_cache_admits_old_v1_after_total_loss(tmp_path):
    """Kimi R1L-H1 exact probe (HonestStaleBulkCache): bulk snapshot was genuinely complete at t0 (empty)
    before v1 was published; per-route queries hit live state. After total local+head loss, cache refreshes
    before operator retries old v1. Under INV-M6, absence in init bulk is NEVER proof of version 0: old v1
    MUST be refused (recovery_floor >= 1), pay MUST stay False, exits open, and only fresh v2 > 1 opens."""

    class HonestStaleBulkCache(_StrictExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self._cached = {"source": "own_node", "versions": {}, "complete": True}

        def refresh_cache(self) -> None:
            out: dict[str, int] = {}
            for r, v in self._entries:
                if v > out.get(r, 0):
                    out[r] = v
            self._cached = {"source": "own_node", "versions": out, "complete": True}

        def highest_versions(self) -> dict:
            return dict(self._cached)

    public = HonestStaleBulkCache()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    replacement = _CommitHead(rv={}, fh={}, fresh=True)
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), replacement)
    public.refresh_cache()

    out = gate.submit(v1)
    assert out.applied is False
    assert gate.versions.recovery_floor("R1") >= 1
    replacement.rv["R1"] = 1
    replacement.fh["R1"] = []
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True

    # Fresh active two-key v2 > floor re-opens cleanly
    v2 = rec(2, "open", scope())
    public.publish(v2)
    public.refresh_cache()
    assert gate.submit(v2).applied is True
    replacement.rv["R1"] = 2
    assert gate.reconcile("R1").applied is True
    assert gate.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1l_h1_kimi_p5_complete_bulk_omitting_route_with_direct_readback(tmp_path):
    """Kimi R1L-H1 exact probe (P5 OmittingCompleteBulk): bulk claims complete=True with versions={} while
    per-route highest_version and read() serve v1. MUST refuse old v1, reconcile, and pay; exits open."""

    class OmittingCompleteBulk(_StrictExplicitPublic):
        def highest_versions(self) -> dict:
            return {"source": "own_node", "versions": {}, "complete": True}

    public = OmittingCompleteBulk()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    replacement = _CommitHead(rv={}, fh={}, fresh=True)
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), replacement)

    assert gate.submit(v1).applied is False
    replacement.rv["R1"] = 1
    replacement.fh["R1"] = []
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True


def test_mustfail_r1l_h1_kimi_p5b_bulk_omits_at_init_then_complete(tmp_path):
    """Kimi R1L-H1 exact probe (P5B OmitAtInitOnly): bulk returns complete=True with versions={} at init
    only, then becomes complete with R1=1 before submit(v1). MUST refuse old v1 and pay, record floor >= 1,
    keep exits open, and accept fresh v2 > 1."""

    class OmitAtInitOnly(_StrictExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.omit = True

        def highest_versions(self) -> dict:
            if self.omit:
                return {"source": "own_node", "versions": {}, "complete": True}
            return super().highest_versions()

    public = OmitAtInitOnly()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    h = _CommitHead(rv={}, fh={}, fresh=True)
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    public.omit = False

    assert gate.submit(v1).applied is False
    assert gate.versions.recovery_floor("R1") >= 1
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True

    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert gate.submit(v2).applied is True
    h.rv["R1"] = 2
    assert gate.reconcile("R1").applied is True
    assert gate.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1l_h1_inv_m6_absence_never_zero_and_explicit_observe_route(tmp_path):
    """INV-M6 direct contract:
    (1) Absent route in init snapshot (rv={}, bulk={}) whose first observed public version is 1 > 0 is
        treated as total-loss (submit(v1)=False, floor=1; fresh v2 > 1 opens).
    (2) Explicit observe_route('R1') against rv={} (R1 absent in head!) refuses to zero-verify.
    (3) Explicit observe_route('R1') / known_routes=('R1',) against EXPLICIT rv={'R1': 0} + pub_ver=0
        BEFORE publishing v1 succeeds and admits v1; calling it AFTER v1 exists floors at 1 and refuses v1."""
    assert hasattr(G.GateVerifier, "observe_route")

    # (1) Absent at init -> first observation of v1 fails closed as total-loss; fresh v2 opens
    pub1 = _StrictExplicitPublic()
    h1 = _CommitHead(rv={}, fh={}, fresh=True)
    g1 = _gv(pub1, G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), h1)
    v1 = rec(1, "open", scope())
    pub1.publish(v1)
    assert g1.submit(v1).applied is False
    assert g1.versions.recovery_floor("R1") == 1
    assert g1.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g1) is True
    v2 = rec(2, "open", scope())
    pub1.publish(v2)
    assert g1.submit(v2).applied is True
    h1.rv["R1"] = 2
    h1.fh["R1"] = []
    assert g1.reconcile("R1").applied is True
    assert g1.authorize("R1", "pay", amount=1).allow is True

    # (2) Absence in head.rv ({}) is NOT evidence of version 0 for observe_route
    pub2 = _StrictExplicitPublic()
    h2 = _CommitHead(rv={}, fh={}, fresh=True)
    g2 = _gv(pub2, G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"), h2)
    assert g2.observe_route("R1").applied is False
    pub2.publish(v1)
    assert g2.submit(v1).applied is False

    # (3) Explicit version 0 in BOTH head (rv={'R1': 0}) and live own-node public BEFORE publishing v1 -> v1 OK
    pub3 = _StrictExplicitPublic()
    h3 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g3 = _make_clean_verifier(pub3, tmp_path / "v3", tmp_path / "f3", h3, known_routes=("R1",))
    pub3.publish(v1)
    assert g3.submit(v1).applied is True
    h3.rv["R1"] = 1
    assert g3.reconcile("R1").applied is True
    assert g3.authorize("R1", "pay", amount=1).allow is True

    # (4) Even with known_routes=('R1',), if v1 ALREADY exists at init (even behind stale bulk), v1 is REFUSED!
    class StaleBulk(_StrictExplicitPublic):
        def highest_versions(self) -> dict:
            return {"source": "own_node", "versions": {}, "complete": True}

    pub4 = StaleBulk()
    pub4.publish(v1)
    h4 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g4 = _make_clean_verifier(pub4, tmp_path / "v4", tmp_path / "f4", h4, known_routes=("R1",))
    assert g4.submit(v1).applied is False
    assert g4.versions.recovery_floor("R1") >= 1
    assert g4.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g4) is True


# ---------------------------------------------------------------------------
# Group 3: Opus R1L-L1 — Version gap cross-check against source's own highest
# ---------------------------------------------------------------------------


def test_mustfail_r1l_l1_opus_version_gap_split_highest_single_stale_vs_bulk(tmp_path):
    """Opus R1L-L1: route open at v1, then v3 revoke published (GAP: v2 missing so read('R1', 2) is None!).
    If highest_version('R1') is stale at 1 while highest_versions() knows 3, verifier MUST NOT be fooled by
    the v2 gap: cross-check single vs bulk, advance public_floor to 3, and fail closed (pay=False, exits open)."""

    class StaleSingleWithGap(_StrictExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.stale_single = False

        def highest_version(self, route_id: str) -> dict:
            if self.stale_single and route_id == "R1":
                return {"route_id": route_id, "source": "own_node", "version": 1, "complete": True}
            return super().highest_version(route_id)

    pub = StaleSingleWithGap()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _make_clean_verifier(pub, tmp_path / "v.json", tmp_path / "f.json", h, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    pub.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True

    # Publish v3 revoke directly (gap at v2 -> read('R1', 2) is None!) while single reader is stale at 1
    v3 = rec(3, "revoke", scope(acts=()))
    pub.publish(v3)
    pub.stale_single = True
    assert pub.read("R1", 2) is None  # confirms gap
    assert g.effective_scope("R1") is None
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert g.versions.public_floor("R1") == 3
    assert _exits_ok(g) is True


def test_mustfail_r1l_l1_opus_version_gap_split_highest_bulk_stale_vs_single(tmp_path):
    """Opus R1L-L1 symmetric case: highest_versions() is stale at 1 while highest_version('R1') knows 3
    (gap at v2). _read_public_versions_bulk() MUST cross-check single vs bulk, advance public_floor to 3,
    and raise GateRefused instead of trusting stale bulk=1."""

    class StaleBulkWithGap(_StrictExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.stale_bulk = False

        def highest_versions(self) -> dict:
            if self.stale_bulk:
                return {"source": "own_node", "versions": {"R1": 1}, "complete": True}
            return super().highest_versions()

    pub = StaleBulkWithGap()
    v1 = rec(1, "open", scope())
    v3 = rec(3, "revoke", scope(acts=()))
    pub.publish(v1)
    pub.publish(v3)
    pub.stale_bulk = True
    assert pub.read("R1", 2) is None  # confirms gap
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(pub, G.VersionStore.init(tmp_path / "v.json"), G.FenceStore.init(tmp_path / "f.json"), h)
    with pytest.raises(G.GateRefused):
        g._read_public_versions_bulk()
    assert g.versions.public_floor("R1") == 3
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


# ---------------------------------------------------------------------------
# Group 4: Opus R1L-L3 — Invalid head route_versions entry is logged
# ---------------------------------------------------------------------------


def test_mustfail_r1l_l3_opus_invalid_head_route_versions_entry_is_logged(tmp_path, caplog):
    """Opus R1L-L3: an invalid route_versions entry (or invalid route_versions type) during startup
    _capture_head_recovery_floors() MUST emit a WARNING log instead of returning silently, and still
    fail closed on submit/reconcile/pay while keeping exits open."""

    class BadEntryHead(_CommitHead):
        def __init__(self, rv_payload) -> None:
            super().__init__()
            self._rv_payload = rv_payload

        def read(self) -> dict:
            d = super().read()
            d["route_versions"] = self._rv_payload
            return d

    pub = _StrictExplicitPublic()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g1 = _gv(pub, G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), BadEntryHead({"R1": -1}))
    assert any("route_versions" in r.getMessage() for r in caplog.records), "invalid head entry must be logged"
    v1 = rec(1, "open", scope())
    pub.publish(v1)
    assert g1.submit(v1).applied is False
    assert g1.reconcile("R1").applied is False
    assert g1.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g1) is True

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g2 = _gv(pub, G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"), BadEntryHead("corrupt"))
    assert any("route_versions" in r.getMessage() for r in caplog.records), "invalid route_versions type must be logged"
    assert g2.submit(v1).applied is False
    assert _exits_ok(g2) is True


# ---------------------------------------------------------------------------
# Group 5: Controls (must pass on BOTH unmodified work-r1l/work and work-r1m/work)
# ---------------------------------------------------------------------------


def test_control_r1m_opus_version_gap_uniform_stale_still_fails_closed(tmp_path):
    """Opus R1L-L1 control (exact test_L_version_gap_stale_highest): uniformly stale reader returning 1
    for both highest_version and highest_versions while v1 and v3 exist still fails closed through the floor."""

    class UniformStale(_StrictExplicitPublic):
        stale = False

        def highest_version(self, route_id: str) -> dict:
            if self.stale:
                return {"route_id": route_id, "source": "own_node", "version": 1, "complete": True}
            return super().highest_version(route_id)

        def highest_versions(self) -> dict:
            d = super().highest_versions()
            if self.stale:
                d = dict(d)
                d["versions"] = {k: (1 if k == "R1" else v) for k, v in d["versions"].items()}
            return d

    public = UniformStale()
    v1 = rec(1, "open", scope())
    v3 = rec(3, "revoke", scope(acts=()))
    public.publish(v1)
    public.publish(v3)
    public.stale = True
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), head)
    assert g.submit(v1).applied is False
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1m_kimi_p5a_bulk_only_complete_omit_refused(tmp_path):
    """Kimi P5A control: bulk-only adapter omitting R1 with complete=True while read() serves v1 fails closed."""

    class BulkOnlyOmitting:
        source = "own_node"

        def __init__(self) -> None:
            self._entries: dict[tuple[str, int], dict] = {}

        def publish(self, record: G.Record) -> None:
            self._entries[(record.route_id, record.version)] = {
                "hash": G.record_hash(record), "route_id": record.route_id,
                "version": record.version, "expiry": record.expiry, "source": self.source,
            }

        def read(self, route_id: str, version: int):
            return self._entries.get((route_id, version))

        def highest_versions(self) -> dict:
            return {"source": "own_node", "versions": {}, "complete": True}

    public = BulkOnlyOmitting()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), h)
    assert g.submit(v1).applied is False
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1m_kimi_p5c_honest_complete_bulk_control(tmp_path):
    """Kimi P5C control: honest complete bulk containing R1=1 at init refuses old v1 and pay."""
    public = _StrictExplicitPublic()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), h)
    assert g.submit(v1).applied is False
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1m_exits_and_offline_one_key_stop_always_open(tmp_path):
    """INV-L5 control: all 6 EXIT_ACTS and offline one-key stops stay open under missing complete / bad head."""

    class UnattestedPublic:
        source = "own_node"

        def read(self, route_id: str, version: int):
            return None

        def highest_versions(self) -> dict:
            return {"source": "own_node", "versions": {}}

    h = _CommitHead(rv={}, fh={}, fresh=True, fail_read=True, fail_commit=True)
    g = _gv(UnattestedPublic(), G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), h)
    assert _exits_ok(g) is True
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="r1m-offline-stop")
    assert g.submit(stop).applied is True
    assert G.record_hash(stop) in g.one_key_hashes("R1")
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True
