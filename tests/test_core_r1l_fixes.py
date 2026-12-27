"""Core build fix round 1l (LAW #13751; FOC-1 #13612; CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300).

Targets ALL findings from BOTH independent R1k reviews:
1. REVIEW-r1k-kimi.md (Kimi review):
   - R1K-H1 (HIGH): A partial / unattested initial public-floor bulk response MUST NOT be cached as proof
     of first use; incomplete reads retain any seen route versions monotonically, fail closed for value acts,
     and retry until a complete own-node snapshot is obtained (init-omission + second-reset + complete=False).
   - R1K-M1 (MEDIUM): Public-floor monotonicity across reads and restarts (`public_floors` persisted in
     VersionStore + in-memory high-water mark) and readback cross-check (`read(route, ver+1) is None`) so
     public-floor rollback or stale same-height answers never re-enable value acts.
   - R1K-L1 (LOW): recover_version_store() accepts a valid fresh recovery record strictly above committed
     head and pre-recovery floor for BOTH bulk and per-route-only adapters, even after an init outage
     (without flooring the route at the newly published recovery record itself).
   - R1K-L2 (LOW): No default `"own_node"` source; `None` from highest_version() is an error (never 0);
     every route in bulk/index reads is verified against readback (no single-route sampling).
2. REVIEW-r1k-opus.md (Opus review):
   - R1K-M1 (MEDIUM): submit() / _two_key_revoke() refuse versions strictly `< head_ver` and ACCEPT
     `== head_ver` when local highest `< head_ver`, `record.version > rec_floor`, own-node readback matches,
     and `pub_ver == record.version` (two-enforcer shared-head test; stops on head still pull in at reconcile).
   - R1K-L1 (LOW): Brand-new route v1 published before enforcer startup fails closed per CD-P-2300
     (indistinguishable from total local+head loss); documented operator rule + honest test-edit labelling.
   - R1K-L2 (LOW): _public_source_ok() defaults to None (fail closed, no default `"own_node"`).
   - R1K-L3 (LOW): Startup floor-write failures are surfaced (`floor_error`), never swallowed, and fail
     closed for value acts while keeping all 6 EXIT_ACTS and offline one-key stops open.

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1k/work; every test_control_* case
passes on both work-r1k/work and work-r1l/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, PublicRecords, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _setup_route_v1_stopped, _verify
from test_core_r1k_fixes import _gv


def _pub_index(zero_routes: tuple[str, ...] = ("R1", "R2")) -> PublicRecords:
    """R1m/R1o test double: explicit complete=True and explicit zero entries on raw .published index
    (opt-in via allow_raw_published_index=True; INV-M6 / T-M1)."""
    p = PublicRecords()
    p.complete = True
    for r in zero_routes:
        p.published[(r, 0)] = {"source": "own_node", "route_id": r, "version": 0}
    return p


class _CompleteExplicitPublic:
    """Explicit own-node adapter returning complete=True on bulk snapshots (read-only floor contract)."""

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


class _PerRouteOnlyPublic:
    """Per-route-only own-node adapter exposing ONLY read() and highest_version() (no bulk, no .published)."""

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


# ---------------------------------------------------------------------------
# Group 1: Kimi R1K-H1 — Partial / unattested initial public-floor response
#          must NOT be cached as first use (fail closed and retry)
# ---------------------------------------------------------------------------


def test_mustfail_r1k_h1_partial_init_bulk_not_cached_as_first_use(tmp_path):
    """Kimi R1K-H1 exact probe (plus second-reset variant): initial bulk response lacking completeness
    proof ({'source': 'own_node', 'versions': {}}) MUST NOT be cached as first use. When current data
    arrives, old v1 MUST be refused, pay MUST stay False, exits MUST stay open, and only v2 > 1 opens."""

    class ChangingFloor(_CompleteExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.omit = True

        def highest_version(self, route_id: str) -> dict:
            if self.omit:
                return {"source": "own_node", "version": 0}
            return super().highest_version(route_id)

        def highest_versions(self) -> dict:
            if self.omit:
                return {"source": "own_node", "versions": {}}
            return super().highest_versions()

    public = ChangingFloor()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    replacement = _CommitHead(rv={}, fh={}, fresh=True)
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), replacement)

    # While partial/unattested response persists, submit(v1) fails closed
    assert gate.submit(v1).applied is False
    assert _exits_ok(gate) is True

    # Complete current response arrives -> old v1 STILL refused, floor recorded = 1
    public.omit = False
    assert gate.submit(v1).applied is False
    assert gate.versions.recovery_floor("R1") >= 1
    replacement.rv["R1"] = 1
    replacement.fh["R1"] = []
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True

    # Second-reset variant: delete both stores again while init omits R1, then recovers
    gate.close()
    vp.unlink()
    fp.unlink()
    public.omit = True
    replacement2 = _CommitHead(rv={}, fh={}, fresh=True)
    gate2 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), replacement2)
    public.omit = False
    assert gate2.submit(v1).applied is False
    assert gate2.versions.recovery_floor("R1") >= 1
    replacement2.rv["R1"] = 1
    replacement2.fh["R1"] = []
    assert gate2.reconcile("R1").applied is False
    assert gate2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate2) is True

    # Only a fresh active two-key v2 > 1 can re-open
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert gate2.submit(v2).applied is True
    replacement2.rv["R1"] = 2
    replacement2.fh["R1"] = []
    assert gate2.reconcile("R1").applied is True
    assert gate2.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1k_h1_explicit_partial_or_complete_false_bulk_fails_closed_and_retains_seen_floors(tmp_path):
    """A bulk response marked complete=False (or partial=True) carrying R2=1 while omitting R1 MUST fail
    closed for R1 (never cached as first use) AND MUST still monotonically retain R2's floor."""

    class PartialBulk(_CompleteExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.partial_mode = True

        def highest_versions(self) -> dict:
            if self.partial_mode:
                return {"source": "own_node", "versions": {"R2": 1}, "complete": False}
            return super().highest_versions()

    public = PartialBulk()
    v1_r1 = rec(1, "open", scope(routes=("R1",)), route="R1")
    v1_r2 = rec(1, "open", scope(routes=("R2",)), route="R2")
    public.publish(v1_r1)
    public.publish(v1_r2)

    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h)

    # Partial response already recorded R2's floor even though incomplete
    assert g.versions.recovery_floor("R2") >= 1
    # R1 must NOT have been cached as first-use while partial_mode=True
    assert g.submit(v1_r1).applied is False
    assert g.submit(v1_r2).applied is False
    assert _exits_ok(g, "R1") is True and _exits_ok(g, "R2") is True

    # Once complete response returns, BOTH old v1_r1 and old v1_r2 remain refused
    public.partial_mode = False
    assert g.submit(v1_r1).applied is False
    assert g.submit(v1_r2).applied is False
    assert g.versions.recovery_floor("R1") >= 1
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g, "R1") is True


# ---------------------------------------------------------------------------
# Group 2: Kimi R1K-M1 — Monotonic public floor defeats public-floor rollback
#          and stale same-height answers hiding later publications
# ---------------------------------------------------------------------------


def test_mustfail_r1k_m1_public_floor_rollback_never_reenables_value_acts(tmp_path):
    """Kimi R1K-M1 exact probe (plus restart persistence): once v2 is observed on the own-node public
    record, rolling the public index back to v1 MUST NEVER re-enable pay — neither in memory nor after
    restart — while all 6 exits remain open."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), head,
               allow_raw_published_index=True, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gate.submit(v1).applied is True
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert gate.reconcile("R1").applied is True
    assert gate.authorize("R1", "pay", amount=1).allow is True

    # v2 revoke published -> pay closes
    v2 = rec(2, "revoke", scope(acts=()))
    public.publish(v2)
    assert gate.authorize("R1", "pay", amount=1).allow is False

    # Public floor rolls back to v1 while local top/store/head stay at v1
    public.published.clear()
    public.publish(v1)
    assert gate.effective_scope("R1") is None
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True

    # Restarting with the same durable stores against the rolled-back public index STILL refuses pay
    gate.close()
    gate2 = _gv(public, G.VersionStore(path=vp), G.FenceStore(path=fp), head, allow_raw_published_index=True)
    assert gate2.reconcile("R1").applied is False
    assert gate2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate2) is True


def test_mustfail_r1k_m1_stale_same_height_public_floor_hiding_later_v2_fails_closed(tmp_path):
    """Kimi R1K-M1 second probe: if highest_version returns stale 1 after v2 is published while read('R1', 2)
    returns v2, authorize/reconcile/effective_scope MUST detect the hidden later version and fail closed."""

    class StaleFloor(_CompleteExplicitPublic):
        def __init__(self) -> None:
            super().__init__()
            self.stale = False

        def highest_version(self, route_id: str) -> dict:
            if self.stale:
                return {"source": "own_node", "version": 1}
            return super().highest_version(route_id)

    public = StaleFloor()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    gate = _gv(public, G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), head,
               known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gate.submit(v1).applied is True
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert gate.reconcile("R1").applied is True
    assert gate.authorize("R1", "pay", amount=1).allow is True

    v2 = rec(2, "open", scope(limit=50))
    public.publish(v2)
    public.stale = True
    assert gate.effective_scope("R1") is None
    assert gate.reconcile("R1").applied is False
    assert gate.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(gate) is True


# ---------------------------------------------------------------------------
# Group 3: Opus R1K-M1 — Two-enforcer shared head: lagging enforcer accepts
#          == head_ver when own-node readback matches, still refuses < head_ver
# ---------------------------------------------------------------------------


def test_mustfail_r1k_m1_two_enforcers_shared_head_lagging_enforcer_accepts_equal_head_version(tmp_path):
    """Opus R1K-M1 exact Probe M1: e1 and e2 share a committed head. e1 advances head to v2 (and even
    commits v1 to head before e2 sees v1). Lagging e2 MUST accept v2 (== head_ver == pub_ver) when own-node
    readback matches, pull in head stops at reconcile, and STILL refuse strictly older versions (< head_ver)."""
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g1 = _gv(public, G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), h,
             enforcer_set=("e1", "e2"), enforcer_id="e1", allow_raw_published_index=True, known_routes=("R1",))
    g2 = _gv(public, G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"), h,
             enforcer_set=("e1", "e2"), enforcer_id="e2", allow_raw_published_index=True, known_routes=("R1",))

    # Brand-new v1: even if e1 commits v1 to head before e2 submits v1, e2 started cleanly before v1 existed
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g1.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g2.submit(v1).applied is True
    assert g1.reconcile("R1").applied is True
    assert g2.reconcile("R1").applied is True
    assert g1.authorize("R1", "pay", amount=100).allow is True
    assert g2.authorize("R1", "pay", amount=100).allow is True

    # e1 advances to v2 and updates head -> lagging e2 submits v2 (== head_ver) and MUST succeed
    v2 = rec(2, "open", scope(limit=200))
    public.publish(v2)
    assert g1.submit(v2).applied is True
    h.rv["R1"] = 2
    b2 = g2.submit(v2)
    assert b2.applied is True, b2.reason
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=200).allow is True
    assert _exits_ok(g2) is True

    # Head stop committed by e1 at v2 is pulled in by e2 at reconcile (value-safe!)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="shared-head-stop")
    assert g1.submit(stop).applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Strictly older version (< head_ver) is STILL refused at submit
    v3 = rec(3, "open", scope(limit=300), cleared=(G.record_hash(stop),))
    v4 = rec(4, "open", scope(limit=400), cleared=(G.record_hash(stop),))
    public.publish(v3)
    public.publish(v4)
    assert g1.submit(v4).applied is True
    h.rv["R1"] = 4
    h.fh["R1"] = []
    h.stops.clear()
    assert g2.submit(v3).applied is False
    assert g2.versions.highest("R1") == 2
    assert g2.submit(v4).applied is True
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=400).allow is True


# ---------------------------------------------------------------------------
# Group 4: Opus R1K-L2 + Kimi R1K-L2 — Strict source labelling (no default
#          own_node), None floor = error, full-route index readback check
# ---------------------------------------------------------------------------


def test_mustfail_r1k_l2_no_default_own_node_and_none_floor_is_error(tmp_path):
    """Opus Probe S1 + Kimi L2 probe: missing `source` attribute MUST NOT default to 'own_node', and
    highest_version() returning None MUST raise GateRefused (never treated as 0 / first use)."""

    class NoSourceNoneFloor:
        def highest_version(self, route_id: str):
            return None

        def read(self, route_id: str, version: int):
            return None

    class OwnNodeNoneFloor:
        source = "own_node"

        def highest_version(self, route_id: str):
            return None

        def read(self, route_id: str, version: int):
            return None

    class NoSourcePublished:
        def __init__(self) -> None:
            self.published = {}

        def read(self, route_id: str, version: int):
            return self.published.get((route_id, version))

    g1 = _gv(NoSourceNoneFloor(), G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), _CommitHead())
    assert g1._public_source_ok() is False
    with pytest.raises(G.GateRefused):
        g1._public_highest_version("R1")
    assert _exits_ok(g1) is True

    g2 = _gv(OwnNodeNoneFloor(), G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"), _CommitHead())
    with pytest.raises(G.GateRefused):
        g2._public_highest_version("R1")
    assert _exits_ok(g2) is True

    g3 = _gv(NoSourcePublished(), G.VersionStore.init(tmp_path / "v3"), G.FenceStore.init(tmp_path / "f3"), _CommitHead())
    assert g3._public_source_ok() is False
    with pytest.raises(G.GateRefused):
        g3._read_public_versions_bulk()
    with pytest.raises(G.GateRefused):
        g3._public_highest_version("R1")
    assert _exits_ok(g3) is True


def test_mustfail_r1k_l2_bulk_index_checks_every_route_not_single_sample(tmp_path):
    """Kimi R1K-L2 / IndexViews probe: .published index verification MUST check readback for EVERY route
    (not only one sampled route), and omitting an existing route while read(route, 1) serves it MUST fail."""

    class TwoRouteDisagreeingRead(PublicRecords):
        def read(self, route_id: str, version: int):
            if route_id == "R2":
                return None  # R2 disagrees with .published even though R1 matches!
            return super().read(route_id, version)

    pub = TwoRouteDisagreeingRead()
    pub.complete = True
    pub.publish(rec(1, "open", scope(routes=("R1",)), route="R1"))
    pub.publish(rec(1, "open", scope(routes=("R2",)), route="R2"))
    g = _gv(pub, G.VersionStore.init(tmp_path / "v1"), G.FenceStore.init(tmp_path / "f1"), _CommitHead(),
            allow_raw_published_index=True)
    with pytest.raises(G.GateRefused):
        g._read_public_versions_bulk()

    # Partial .published omitting R1 while read('R1', 1) serves v1 -> caught on _public_highest_version('R1')
    class OmittingIndex(PublicRecords):
        def __init__(self, backing: PublicRecords) -> None:
            super().__init__()
            self.complete = True
            self._backing = backing
            self.published = {k: v for k, v in backing.published.items() if k[0] == "R2"}

        def read(self, route_id: str, version: int):
            return self._backing.read(route_id, version)

    backing = _pub_index()
    backing.publish(rec(1, "open", scope(routes=("R1",)), route="R1"))
    backing.publish(rec(1, "open", scope(routes=("R2",)), route="R2"))
    g2 = _gv(OmittingIndex(backing), G.VersionStore.init(tmp_path / "v2"), G.FenceStore.init(tmp_path / "f2"),
             _CommitHead(), allow_raw_published_index=True)
    with pytest.raises(G.GateRefused):
        g2._public_highest_version("R1")
    assert _exits_ok(g2) is True


# ---------------------------------------------------------------------------
# Group 5: Opus R1K-L3 — Startup floor-write failure surfaced, fails closed
# ---------------------------------------------------------------------------


def test_mustfail_r1k_l3_startup_floor_write_failure_surfaced_and_fails_closed(tmp_path):
    """Opus R1K-L3: if durable record_recovery_floor (or record_public_floor) fails during __init__,
    the error MUST be surfaced via floor_error (never silently swallowed), MUST fail closed for value
    acts / opens / reconcile while keeping exits and offline stops open, and recovers once writable."""

    class FailingFloorStore(G.VersionStore):
        def __init__(self, path) -> None:
            super().__init__(path=path)
            self.fail_floor_write = True

        def record_recovery_floor(self, route_id: str, version: int) -> None:
            if self.fail_floor_write:
                raise OSError("disk full on floor write")
            super().record_recovery_floor(route_id, version)

    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    G.VersionStore.init(vp)
    vs = FailingFloorStore(vp)
    public = _pub_index()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(public, vs, G.FenceStore.init(fp), h, allow_raw_published_index=True)

    # Error is surfaced, not swallowed
    assert getattr(g, "floor_error", None) is not None
    assert "OSError" in g.floor_error or "disk full" in g.floor_error

    # Even a fresh v2 open fails closed while durable floor write is failing
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g.submit(v2).applied is False
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False

    # Exits and offline one-key stop remain unconditionally open
    assert _exits_ok(g) is True
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="offline-floor-err")
    assert g.submit(stop).applied is True

    # Once disk recovers, reconcile flushes floors and clears floor_error; fresh v3 clearing stop succeeds
    vs.fail_floor_write = False
    v3 = rec(3, "open", scope(), cleared=(G.record_hash(stop),))
    public.publish(v3)
    # Reconcile flushes pending durable floor writes first (even if route itself isn't open yet)
    g.reconcile()
    assert g.floor_error is None
    assert vs.recovery_floor("R1") >= 1
    assert g.submit(v3).applied is True
    h.rv["R1"] = 3
    h.fh["R1"] = []
    h.stops.clear()
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


# ---------------------------------------------------------------------------
# Group 6: Kimi R1K-L1 — recover_version_store accepts valid fresh recovery
#          record after init outage (both bulk and per-route-only adapters)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_cls", [_CompleteExplicitPublic, _PerRouteOnlyPublic])
def test_mustfail_r1k_l1_recover_version_store_accepts_fresh_v2_after_init_outage_bulk_and_per_route(
    tmp_path, adapter_cls
):
    """Kimi R1K-L1 exact probe: VersionStore lost while FenceStore intact; public floor source was DOWN
    at init and recovers right before fresh v2 is published. recover_version_store(v2) MUST succeed (and
    still refuse old v1, and refuse v1 against a lying head rv={'R1': 0})."""
    public = adapter_cls()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    public.down = True
    head = _CommitHead(rv={"R1": 1}, fh={"R1": []})
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    original = G.VersionStore.init(vp)
    g_init = _gv(public, original, G.FenceStore.init(fp), head)
    original.raise_to("R1", 1)
    g_init.close()

    # VersionStore lost and re-initialized while public is DOWN; public recovers and fresh v2 is published
    # BEFORE any recover_version_store() call (Kimi's exact R1K-L1 probe).
    vp.unlink()
    gate2 = _gv(public, G.VersionStore.init(vp), G.FenceStore(path=fp), head)
    public.down = False
    v2 = rec(2, "open", scope())
    public.publish(v2)
    out = gate2.recover_version_store(v2)
    assert out.applied is True, out.reason
    assert gate2.versions.recovery_floor("R1") == 1
    head.rv["R1"] = 2
    assert gate2.reconcile("R1").applied is True
    assert gate2.authorize("R1", "pay", amount=1).allow is True
    assert _exits_ok(gate2) is True

    # Negative check 1: old v1 MUST still be refused after init outage
    vp_old, fp_old = tmp_path / "v_old.json", tmp_path / "f_old.json"
    pub_old = adapter_cls()
    pub_old.publish(v1)
    pub_old.down = True
    head_old = _CommitHead(rv={"R1": 1}, fh={"R1": []})
    orig_old = G.VersionStore.init(vp_old)
    g_init_old = _gv(pub_old, orig_old, G.FenceStore.init(fp_old), head_old)
    orig_old.raise_to("R1", 1)
    g_init_old.close()
    vp_old.unlink()
    gate_old = _gv(pub_old, G.VersionStore.init(vp_old), G.FenceStore(path=fp_old), head_old)
    pub_old.down = False
    assert gate_old.recover_version_store(v1).applied is False
    assert _exits_ok(gate_old) is True

    # Negative check 2: lying head rv={'R1': 0} after public-down init MUST NOT allow recovering old v1!
    vp2, fp2 = tmp_path / "v2.json", tmp_path / "f2.json"
    pub2 = adapter_cls()
    pub2.publish(v1)
    pub2.down = True
    head_zero = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    orig2 = G.VersionStore.init(vp2)
    g_init2 = _gv(pub2, orig2, G.FenceStore.init(fp2), head_zero)
    g_init2.close()
    vp2.unlink()
    gate3 = _gv(pub2, G.VersionStore.init(vp2), G.FenceStore(path=fp2), head_zero)
    pub2.down = False
    assert gate3.recover_version_store(v1).applied is False
    assert _exits_ok(gate3) is True


# ---------------------------------------------------------------------------
# Group 7: Controls (must pass on BOTH unmodified work-r1k/work and work-r1l/work)
# ---------------------------------------------------------------------------


def test_control_r1l_opus_probe_M2_publish_before_start_refuses_v1_requires_v2(tmp_path):
    """Opus Probe M2 / R1K-L1 control: publishing v1 before enforcer startup is indistinguishable from total
    local+head loss under CD-P-2300, so v1 is refused and a fresh two-key v2 > 1 opens cleanly."""
    public = _pub_index()
    h = _CommitHead()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    g = _gv(public, G.VersionStore.init(tmp_path / "v"), G.FenceStore.init(tmp_path / "f"), h,
            allow_raw_published_index=True)
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


def test_control_r1l_opus_probe_S2_label_spoof_lying_floor_refused(tmp_path):
    """Opus Probe S2 control: adapter claiming own_node with lying floor 0 while read() serves v1 is refused."""

    class LabelSpoof:
        source = "own_node"

        def __init__(self, inner: PublicRecords) -> None:
            self.inner = inner

        def read(self, r: str, v: int):
            return self.inner.read(r, v)

        def highest_version(self, r: str) -> dict:
            return {"version": 0, "source": "own_node"}

    vp, fp, public, _, v1, _ = _setup_route_v1_stopped(tmp_path)
    vp.unlink()
    fp.unlink()
    h2 = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(LabelSpoof(public), G.VersionStore.init(vp), G.FenceStore.init(fp), h2)
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1l_opus_probe_P1_P2_public_down_and_partial_index_refused(tmp_path):
    """Opus Probes P1 & P2 controls: public down at authorize refuses pay (exits + offline stop open), and
    partial .published={} while read() serves v1 refuses submit(v1)."""
    vp, fp, public, h, v1, _ = _setup_route_v1_stopped(tmp_path)

    class Down(PublicRecords):
        def read(self, r: str, v: int):
            raise RuntimeError("down")

    d = Down()
    d.published = public.published
    d.down = True
    g1 = _gv(d, G.VersionStore(path=vp), G.FenceStore(path=fp), h)
    assert g1.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g1) is True

    g1.close()
    vp.unlink()
    fp.unlink()
    p = PublicRecords()
    p.published = {}
    p.read = lambda r, v: public.read(r, v)
    g2 = _gv(p, G.VersionStore.init(vp), G.FenceStore.init(fp), _CommitHead(rv={}, fh={}, fresh=True))
    assert g2.submit(v1).applied is False
    assert _exits_ok(g2) is True


def test_control_r1l_recover_per_route_without_outage_succeeds(tmp_path):
    """Kimi ordinary per-route recovery control (without init outage) succeeds on both r1k and r1l."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _CompleteExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    gate = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), head, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gate.submit(v1).applied is True
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert gate.reconcile("R1").applied is True
    gate.close()
    vp.unlink()
    gate2 = _gv(public, G.VersionStore.init(vp), G.FenceStore(path=fp), head)
    v2 = rec(2, "open", scope())
    public.publish(v2)
    out = gate2.recover_version_store(v2)
    assert out.applied is True, out.reason
    assert _exits_ok(gate2) is True
