"""Core build fix round 1k (LAW #13751; FOC-1 #13612; CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300).

Targets ALL findings from BOTH independent R1j reviews:
1. REVIEW-r1j-kimi.md (Kimi review):
   - R1J-H1: Recovery floor must NOT depend only on the head or on a resettable local VersionStore.
     Adds an independent own-node public-record floor (read-only; highest published version per route) so
     total local loss + a head that omits/zeroes the route version cannot resume old v1, including after a
     second reset (Kimi's 2 failing recovery probes).
2. REVIEW-r1j-opus.md (Opus review):
   - R1J-M1 (Probe H2): Same total-loss + head-omits-route family; independent own-node public-record floor
     refuses old records and later-published superseding versions, and fails closed for value acts whenever
     the own-node public-record floor source is unavailable (all 6 exits + offline stops stay open).
   - R1J-L1 (Probe H4): Rolled-back store with same marker refuses old/equal records at submit() whenever a
     fresh proven head is readable (never raising VersionStore on a stale record).
   - R1J-L2 (Probe R1 / R2): recover_version_store() refuses unless FenceStore.version_marker currently
     mismatches VersionStore.marker (never acts as a second open path on healthy/bound stores), and records
     recovery_floors ONLY for routes whose highest < target floor (never needlessly freezing healthy siblings).
   - R1J-L3 (Probe U2): _try_commit_stop() and reconcile() always verify _head_has_fence_hash() whenever a
     commit_one_key hook is called (even in in-memory mode without enforcer_set), so a no-op commit hook
     can never mark stops committed.

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1j/work; every test_control_* case
passes on both work-r1j/work and work-r1k/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import json

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, PublicRecords, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _setup_route_v1_stopped, _verify


def _gv(public, vs, fs, head, **kw):
    kw.setdefault("enforcer_set", ("e1",))
    kw.setdefault("enforcer_id", "e1")
    return G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        fence_store=fs,
        **kw,
    )


def _pub_index(zero_routes: tuple[str, ...] = ("R1", "R2")) -> PublicRecords:
    """R1m/R1o test double: explicit complete=True and explicit zero entries on raw .published index
    (opt-in via allow_raw_published_index=True; INV-M6 / T-M1)."""
    p = PublicRecords()
    p.complete = True
    for r in zero_routes:
        p.published[(r, 0)] = {"source": "own_node", "route_id": r, "version": 0}
    return p


class _ExplicitFloorPublic:
    """Read-only own-node public-record adapter exposing highest_version/highest_versions WITHOUT .published."""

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


class _ReadOnlyNoFloorPublic:
    """Adapter exposing ONLY read(route_id, version) with NO highest-version floor source."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, int], dict] = {}

    def publish(self, record: G.Record) -> None:
        self._store[(record.route_id, record.version)] = {
            "hash": G.record_hash(record),
            "route_id": record.route_id,
            "version": record.version,
            "expiry": record.expiry,
            "source": "own_node",
        }

    def read(self, route_id: str, version: int):
        return self._store.get((route_id, version))


class _FailingPublicRecords(PublicRecords):
    def __init__(self, *, fail: bool = False, source: str = "own_node", zero_routes: tuple[str, ...] = ("R1",)) -> None:
        super().__init__(source=source)
        self.complete = True
        self.fail = fail
        for r in zero_routes:
            self.published[(r, 0)] = {"source": source, "route_id": r, "version": 0}

    def read(self, route_id: str, version: int):
        if self.fail:
            raise RuntimeError("own node public record unreachable")
        return super().read(route_id, version)


class _LyingFloorPublic(_ExplicitFloorPublic):
    """Returns readback OK for record v2 while claiming highest_version == 0 (inconsistent)."""

    def highest_version(self, route_id: str) -> dict:
        return {"version": 0, "source": "own_node"}

    def highest_versions(self) -> dict:
        return {"source": "own_node", "versions": {}}


# ---------------------------------------------------------------------------
# Group 1: R1J-H1 (Kimi) + R1J-M1 (Opus Probe H2) — Independent own-node
#          public-record floor defeats total local loss + head omitting/zeroing
# ---------------------------------------------------------------------------


def test_mustfail_r1j_h1_kimi_probe1_and_opus_H2_total_loss_head_omits_route(tmp_path):
    """Kimi Probe 1 & Opus Probe H2: after v1+stop, delete both local stores and present a fresh-looking
    replacement head omitting R1 (rv={}). Independent own-node public-record floor MUST refuse old v1 at
    submit, refuse reconcile/pay even if head is later re-seeded to rv={'R1':1}, keep all 6 exits open,
    and re-open ONLY on a fresh active two-key v2 > 1."""
    vp, fp, public, _, v1, _ = _setup_route_v1_stopped(tmp_path)
    vp.unlink()
    fp.unlink()
    replacement_head = _CommitHead(rv={}, fh={}, fresh=True)
    g2 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), replacement_head, allow_raw_published_index=True)

    submitted = g2.submit(v1)
    assert submitted.applied is False
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False

    # Even if the replacement head is re-seeded to claim R1 is at v1 with no stops, pay MUST stay False
    replacement_head.rv["R1"] = 1
    replacement_head.fh["R1"] = []
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Only a fresh active two-key v2 strictly above the published floor can re-open R1
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g2.submit(v2).applied is True
    replacement_head.rv["R1"] = 2
    replacement_head.fh["R1"] = []
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1j_h1_kimi_probe2_second_reset_head_zeroes_route(tmp_path):
    """Kimi Probe 2: first reset records floor=1, second reset deletes both stores AGAIN against a lying
    replacement head claiming rv={'R1': 0}. Independent own-node public-record floor MUST still refuse
    old v1 and keep pay=False while keeping all 6 exits open."""
    public = _pub_index()
    v1 = rec(1, "open", scope())
    public.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    h1 = _CommitHead(rv={"R1": 1}, fh={"R1": []})
    g1 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h1, allow_raw_published_index=True)
    assert g1.versions.recovery_floor("R1") == 1
    assert g1.submit(v1).applied is False

    # Second reset loses the local recovery_floor file itself; replacement head lies rv={"R1": 0}
    g1.close()
    vp.unlink()
    fp.unlink()
    h0 = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g2 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h0, allow_raw_published_index=True)
    out = g2.submit(v1)
    assert out.applied is False
    assert g2.versions.recovery_floor("R1") >= 1
    h0.rv["R1"] = 1
    h0.fh["R1"] = []
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


def test_mustfail_r1j_m1_later_published_version_refuses_earlier_submit_and_authorize(tmp_path):
    """If a later version (v2) is published on our own node's public record:
    (a) a fresh enforcer MUST refuse v1 even when head has rv={}, and
    (b) a running enforcer still on v1 MUST fail closed for value acts while keeping exits open."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h, allow_raw_published_index=True, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True

    # A later version v2 is published on our own node's public record -> v1 is now superseded -> fail closed!
    v2 = rec(2, "open", scope(limit=50))
    public.publish(v2)
    assert g.effective_scope("R1") is None
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g) is True

    # Submitting v2 catches up and restores authorization (at v2's limit)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=50).allow is True
    assert g.authorize("R1", "pay", amount=51).allow is False


def test_mustfail_r1j_m1_public_floor_unavailable_or_missing_or_repo_copy_fails_closed(tmp_path):
    """If the own-node public-record floor source is unreachable, lacks a highest-version reader,
    or is a repo_copy, value acts and opens MUST fail closed while exits and offline stops stay allowed."""
    # Case A: own-node public record goes down on a live route
    vp, fp = tmp_path / "v1.json", tmp_path / "f1.json"
    public = _FailingPublicRecords()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []})
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h, allow_raw_published_index=True, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True

    public.fail = True
    assert g.effective_scope("R1") is None
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g) is True
    # Offline one-key stop still works while public record is down (CD-P-2295)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="offline-pub-down")
    assert g.submit(stop).applied is True

    # Case B: adapter with ONLY read() and NO highest-version floor source -> fails closed
    vp2, fp2 = tmp_path / "v2.json", tmp_path / "f2.json"
    no_floor_pub = _ReadOnlyNoFloorPublic()
    g_nof = _gv(no_floor_pub, G.VersionStore.init(vp2), G.FenceStore.init(fp2), _CommitHead())
    no_floor_pub.publish(v1)
    assert g_nof.submit(v1).applied is False
    assert g_nof.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g_nof) is True

    # Case C: repo_copy source -> fails closed
    vp3, fp3 = tmp_path / "v3.json", tmp_path / "f3.json"
    repo_pub = _ExplicitFloorPublic(source="repo_copy")
    g_repo = _gv(repo_pub, G.VersionStore.init(vp3), G.FenceStore.init(fp3), _CommitHead())
    repo_pub.publish(v1)
    assert g_repo.submit(v1).applied is False
    assert g_repo.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g_repo) is True


def test_mustfail_r1j_m1_public_down_at_init_then_recovers_blocks_preexisting_v1(tmp_path):
    """If own-node public record is DOWN when stores are re-initialized after total loss, and later
    comes back up holding pre-existing v1, submit(v1) MUST still fail; fresh v2 > 1 succeeds."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    pub = _ExplicitFloorPublic()
    v1 = rec(1, "open", scope())
    pub.publish(v1)
    pub.down = True
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(pub, G.VersionStore.init(vp), G.FenceStore.init(fp), h)

    # While down: refused, exits open
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    # Own-node public record comes back up holding old v1 -> still refuses v1!
    pub.down = False
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    # Fresh active two-key v2 published after recovery succeeds
    v2 = rec(2, "open", scope())
    pub.publish(v2)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1j_m1_explicit_highest_version_adapter_without_published_dict(tmp_path):
    """Own-node adapter using highest_version/highest_versions (no .published dict) blocks total-loss v1
    replay against an empty head and allows fresh v2."""
    pub = _ExplicitFloorPublic()
    v1 = rec(1, "open", scope())
    pub.publish(v1)
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(pub, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    assert g.submit(v1).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    v2 = rec(2, "open", scope())
    pub.publish(v2)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


def test_mustfail_r1j_m1_inconsistent_public_floor_below_record_refused(tmp_path):
    """If an adapter returns readback OK for v2 while claiming highest_version == 0, submit MUST refuse."""
    pub = _LyingFloorPublic()
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    h = _CommitHead(rv={}, fh={}, fresh=True)
    g = _gv(pub, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    v2 = rec(2, "open", scope())
    pub.publish(v2)
    assert g.submit(v2).applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


# ---------------------------------------------------------------------------
# Group 2: R1J-L1 (Opus Probe H4) — Rolled-back store refuses old record at submit
# ---------------------------------------------------------------------------


def test_mustfail_r1j_l1_probe_H4_rollback_same_marker_refuses_stale_submit(tmp_path):
    """Opus Probe H4 (updated per Kimi R1L-L1 to match the R1K-M1 catch-up contract): restore older v1
    copies of vp/fp (same markers) after head reached v3. Replaying strictly older v2 (< head_ver 3) MUST
    be refused at submit(), and VersionStore.highest('R1') MUST NOT advance on a stale record. Current v3
    (== head_ver == pub_ver, own-node readback matches) is accepted for lagging-enforcer catch-up while
    keeping intact stops in force (pay=False, exits open) until fresh v4 > 3 clears the stop."""
    vp, fp, public, h, v1, stop = _setup_route_v1_stopped(tmp_path)
    h_stop = G.record_hash(stop)
    old_v, old_f = vp.read_bytes(), fp.read_bytes()
    g = _gv(public, G.VersionStore(path=vp), G.FenceStore(path=fp), h, allow_raw_published_index=True)
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    v3 = rec(3, "open", scope())
    public.publish(v3)
    assert g.submit(v3).applied is True
    h.rv["R1"] = 3

    # Roll back disk files to older v1 copies (same markers)
    g.close()
    vp.write_bytes(old_v)
    fp.write_bytes(old_f)
    g2 = _gv(public, G.VersionStore(path=vp), G.FenceStore(path=fp), h, allow_raw_published_index=True)
    assert g2.versions.highest("R1") == 1

    # Replaying strictly older v2 (< head_ver 3) MUST be refused at submit; store stays at 1!
    assert g2.submit(v2).applied is False
    assert g2.versions.highest("R1") == 1
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Under R1l (Opus R1K-M1), current v3 (== head_ver == pub_ver, own-node readback matches) is accepted
    # for lagging-enforcer catch-up, while intact stop stays in force (pay=False, exits open) until v4 clears it.
    assert g2.submit(v3).applied is True
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True

    # Fresh active two-key v4 > 3 naming stop succeeds
    v4 = rec(4, "open", scope(), cleared=(h_stop,))
    public.publish(v4)
    assert g2.submit(v4).applied is True
    h.rv["R1"] = 4
    h.fh["R1"] = []
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=1).allow is True


# ---------------------------------------------------------------------------
# Group 3: R1J-L2 (Opus Probe R1 & R2) — recover_version_store refuses on
#          healthy/bound stores and floors only routes behind head
# ---------------------------------------------------------------------------


def test_mustfail_r1j_l2_probe_R1_recover_version_store_refuses_on_intact_stores(tmp_path):
    """Opus Probe R1: on intact bound stores (no version_marker mismatch), recover_version_store MUST
    refuse (never act as a second open path) and MUST NOT freeze healthy sibling route R2."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []})
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h, require_reconcile=False,
            allow_raw_published_index=True, known_routes=("R1", "R2"))
    for route in ("R1", "R2"):
        r_v1 = rec(1, "open", scope(routes=(route,)), route=route)
        public.publish(r_v1)
        assert g.submit(r_v1).applied is True
        h.rv[route] = 1
        h.fh[route] = []
    assert g.authorize("R2", "pay", amount=1).allow is True

    v2 = rec(2, "open", scope(routes=("R1",)), route="R1")
    public.publish(v2)
    out = g.recover_version_store(v2)
    assert out.applied is False
    # Healthy sibling R2 MUST NOT have a recovery_floor written and MUST stay usable
    assert g.versions.recovery_floor("R2") == 0
    assert g.authorize("R2", "pay", amount=1).allow is True
    assert _exits_ok(g, "R1") is True


def test_mustfail_r1j_l2_probe_R2_recover_version_store_refuses_after_both_lost(tmp_path):
    """Opus Probe R2: after BOTH stores are deleted and re-initialized (stores already matched with no
    version_marker mismatch), recover_version_store MUST refuse (both-lost uses normal submit+reconcile)."""
    vp, fp, public, h, v1, _ = _setup_route_v1_stopped(tmp_path)
    vp.unlink()
    fp.unlink()
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h, allow_raw_published_index=True)
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g.recover_version_store(v1).applied is False
    assert g.recover_version_store(v2).applied is False
    assert _exits_ok(g) is True


def test_mustfail_r1j_l2_recover_version_store_floors_only_routes_behind_head(tmp_path):
    """When VersionStore IS mismatched (replaced) and already holds R2 == head_ver == 1 while R1 is at 0,
    recover_version_store records a recovery_floor for R1 (behind head) and NOT for healthy R2."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []})
    g1 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h,
             allow_raw_published_index=True, known_routes=("R1", "R2"))
    for route in ("R1", "R2"):
        r_v1 = rec(1, "open", scope(routes=(route,)), route=route)
        public.publish(r_v1)
        assert g1.submit(r_v1).applied is True
        h.rv[route] = 1
        h.fh[route] = []
    assert g1.reconcile().applied is True

    # Simulate replacement VersionStore where R1 was lost (0 < 1) while R2 already has version 1 (== head 1)
    g1.close()
    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    vs_new.raise_to("R2", 1)
    g2 = _gv(public, vs_new, G.FenceStore(path=fp), h, allow_raw_published_index=True)
    v2_r1 = rec(2, "open", scope(routes=("R1",)), route="R1")
    public.publish(v2_r1)
    out = g2.recover_version_store(v2_r1)
    assert out.applied is True, out.reason
    assert g2.versions.recovery_floor("R1") == 1
    assert g2.versions.recovery_floor("R2") == 0


# ---------------------------------------------------------------------------
# Group 4: R1J-L3 (Opus Probe U2) — In-memory noop commit hook cannot mark
#          stops committed
# ---------------------------------------------------------------------------


def test_mustfail_r1j_l3_probe_U2_in_memory_noop_commit_hook_not_marked_committed():
    """Opus Probe U2: in in-memory mode (no enforcer_set), a noop commit_one_key hook that does NOT
    record the stop in head.fence_hashes MUST return head_committed=False (never True), keep the route
    frozen for value acts, and refuse reconcile until the stop is reflected in head.fence_hashes."""
    public = PublicRecords()
    h = _CommitHead(noop_commit=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=G.VersionStore(),
        head=h,
        public_records=public,
        clock=lambda: NOW,
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.authorize("R1", "pay", amount=1).allow is True

    narrow = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="u2-narrow")
    out_n = g.submit(narrow)
    assert out_n.applied is True
    assert out_n.head_committed is False
    assert g.authorize("R1", "hold").allow is False  # frozen while uncommitted!
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g) is True

    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="u2-stop")
    out_s = g.submit(stop)
    assert out_s.applied is True
    assert out_s.head_committed is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True

    # Once commit hook actually reflects hashes in head.fence_hashes, reconcile succeeds
    h.noop_commit = False
    assert g.reconcile("R1").applied is True
    assert G.record_hash(narrow) in h.fh["R1"]
    assert G.record_hash(stop) in h.fh["R1"]
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


# ---------------------------------------------------------------------------
# Group 5: Controls (must pass on BOTH unmodified work-r1j/work and work-r1k/work)
# ---------------------------------------------------------------------------


def test_control_r1k_brand_new_first_use_v1_opens_and_authorizes_pay(tmp_path):
    """Brand-new route first use (explicitly pre-observed at version 0 before publishing v1 per INV-M6) opens cleanly."""
    vp, fp = tmp_path / "v.json", tmp_path / "f.json"
    public = _pub_index()
    h = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h,
            allow_raw_published_index=True, known_routes=("R1",))
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert g.submit(v1).applied is True
    h.rv["R1"] = 1
    h.fh["R1"] = []
    assert g.reconcile("R1").applied is True
    assert g.authorize("R1", "pay", amount=1).allow is True


def test_control_r1k_opus_probe_H1_head_down_at_first_open_then_up(tmp_path):
    """Opus Probe H1 control: head down at first open refuses v1, then up at v3 refuses v1 and v3."""
    vp, fp, public, h, v1, _ = _setup_route_v1_stopped(tmp_path)
    h.rv["R1"] = 3
    vp.unlink()
    fp.unlink()
    h.fail = True
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    assert g.submit(v1).applied is False
    h.fail = False
    assert g.submit(v1).applied is False
    v3 = rec(3, "open", scope())
    public.publish(v3)
    assert g.submit(v3).applied is False
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1k_opus_probe_H3_floor_store_lost_twice_head_intact(tmp_path):
    """Opus Probe H3 control: floor store lost a second time while head stays intact refuses v1 both times."""
    vp, fp, public, h, v1, _ = _setup_route_v1_stopped(tmp_path)
    vp.unlink()
    fp.unlink()
    g = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    assert g.submit(v1).applied is False
    g.close()
    vp.unlink()
    fp.unlink()
    g2 = _gv(public, G.VersionStore.init(vp), G.FenceStore.init(fp), h)
    assert g2.submit(v1).applied is False
    assert g2.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g2) is True


def test_control_r1k_opus_probe_U1_stripped_uncommitted_still_frozen(tmp_path):
    """Opus Probe U1 control: stripping uncommitted_stops on disk is caught by bidirectional fence_hashes."""
    h = _CommitHead(fail_commit=True)
    vp, fp, public, h, _, stop = _setup_route_v1_stopped(tmp_path, head=h)
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw["routes"]["R1"]["uncommitted_stops"] = []
    fp.write_text(json.dumps(raw), encoding="utf-8")
    g = _gv(public, G.VersionStore(path=vp), G.FenceStore(path=fp), h, require_reconcile=False,
            allow_raw_published_index=True)
    assert g.authorize("R1", "pay", amount=1).allow is False
    h.fail_commit = False
    v2 = rec(2, "open", scope())
    public.publish(v2)
    assert g.submit(v2).applied is True
    h.rv["R1"] = 2
    assert g.reconcile("R1").applied is True
    assert G.record_hash(stop) in h.fh["R1"]
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True


def test_control_r1k_opus_probe_E1_enforcer_id_collision_and_outside_set_refused(tmp_path):
    """Opus Probe E1 control: second fence on shared VersionStore under same enforcer_id fails closed,
    and enforcer_id outside enforcer_set raises GateRefused."""
    vp, fp, public, h, _, _ = _setup_route_v1_stopped(tmp_path)
    fp_b = tmp_path / "fB.json"
    g = _gv(public, G.VersionStore(path=vp), G.FenceStore.init(fp_b), h)
    assert g.reconcile("R1").applied is False
    assert g.authorize("R1", "pay", amount=1).allow is False
    assert _exits_ok(g) is True
    with pytest.raises(G.GateRefused):
        _gv(public, G.VersionStore(path=vp), G.FenceStore(path=fp), h, enforcer_set=("e1",), enforcer_id="e9")
