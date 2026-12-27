"""Core build fix round 1o (CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300/2301).

Targets EVERY item in TRIAGE-R1N.md Section 4:
- T-H1 (HIGH): Durable monotonic per-route committed-head watermark in VersionStore (`head_floors`),
  updated on every verified head read (including reads ending in refusal); `_head_binding_problem`
  refuses rollback (`head_ver < watermark`) or omission of a previously named route across reads
  and restarts; `_head_route_version_if_fresh` returns watermark on stale/unreadable head so
  `submit()` refuses `< watermark`; one head snapshot per decision.
- T-M1 (MEDIUM): INV-M6 at public boundary of `observe_route()` / `_public_highest_version()` —
  preserve explicit bulk zeros separately from absent routes; require an affirmative zero
  (per-route answer or explicit 0 entry in bulk/index); absence refuses.
- T-M2 (MEDIUM): Durable spent clearing proofs bound to published clearing records via
  `_readback_ok(proof_rec)` on `FenceStore` load and before a spent hash satisfies a head stop.
- T-M3 (MEDIUM): Crash-durable `_atomic_write_json` (parent-directory `os.fsync` after `os.replace`)
  and `fcntl.flock` sidecar locking with re-read (and monotonic merge) in `VersionStore`/`FenceStore`.
- T-M4 (MEDIUM): `effective_scope()` verifies head freshness (`proven`, finite `committed_at`,
  fresh age) and bindings on one head snapshot.
- T-M5 (MEDIUM, liveness): Per-route-only public adapter (`bulk is None`) snapshots per-route
  public floors at init for head-known routes so late joiners catch up cleanly on `v2 == head_ver`.
- Small fixes: L18 single-route Mapping `route_id` check; L19 `recover_version_store()` flushes
  pending floors via `_flush_pending_floors()`; L16 structured `Outcome.already_spent` flag;
  L15 warning log when startup public floor snapshot is skipped.

Must-fail FIRST: every `test_mustfail_*` test fails on unmodified `work-r1n/work`; every
`test_control_*` test passes on both `work-r1n/work` and `work-r1o/work`.
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, PublicRecords, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _verify


class _R1oPublic:
    """Explicit own-node adapter returning route_id, source='own_node', complete=True, and explicit zeros."""

    def __init__(self, *, source: str = "own_node", down: bool = False, zero_routes: tuple[str, ...] = ()) -> None:
        self._entries: dict[tuple[str, int], dict] = {}
        self._zero_routes: set[str] = set(zero_routes)
        self._source = source
        self.down = down

    def declare_zero(self, route_id: str) -> None:
        self._zero_routes.add(route_id)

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
        return {
            "route_id": route_id,
            "version": max(vers) if vers else 0,
            "source": self._source,
            "complete": True,
        }

    def highest_versions(self) -> dict:
        if self.down:
            raise RuntimeError("own node public record unavailable")
        out: dict[str, int] = {r: 0 for r in self._zero_routes}
        for r, v in self._entries:
            if v > out.get(r, 0):
                out[r] = v
        return {"source": self._source, "versions": out, "complete": True}


class _BulkOnlyPublic:
    """Own-node adapter exposing ONLY read() and bulk highest_versions() (no per-route highest_version)."""

    def __init__(self, *, explicit_zeros: tuple[str, ...] = (), source: str = "own_node") -> None:
        self._entries: dict[tuple[str, int], dict] = {}
        self._zeros: set[str] = set(explicit_zeros)
        self._source = source

    def publish(self, record: G.Record) -> None:
        self._entries[(record.route_id, record.version)] = {
            "hash": G.record_hash(record),
            "route_id": record.route_id,
            "version": record.version,
            "expiry": record.expiry,
            "source": self._source,
        }

    def read(self, route_id: str, version: int):
        return self._entries.get((route_id, version))

    def highest_versions(self) -> dict:
        out: dict[str, int] = {r: 0 for r in self._zeros}
        for r, v in self._entries:
            if v > out.get(r, 0):
                out[r] = v
        return {"source": self._source, "versions": out, "complete": True}


class _PerRouteOnlyR1oPublic:
    """Per-route-only adapter exposing ONLY read() and highest_version() with route_id (no bulk, no .published)."""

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
        return {
            "route_id": route_id,
            "version": max(vers) if vers else 0,
            "source": self._source,
            "complete": True,
        }


def _mk_verifier(
    tmp_path: Path,
    name: str,
    public,
    head,
    *,
    enforcers=("e1", "e2"),
    known_routes=None,
    versions=None,
    fence_store=None,
    allow_raw_published_index: bool = False,
):
    vs = versions if versions is not None else G.VersionStore.init(tmp_path / f"{name}.v")
    fs = fence_store if fence_store is not None else G.FenceStore.init(tmp_path / f"{name}.f")
    return G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs,
        fence_store=fs,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=enforcers,
        enforcer_id=name,
        known_routes=known_routes,
        allow_raw_published_index=allow_raw_published_index,
    )


# ---------------------------------------------------------------------------
# Group 1: T-H1 — Durable committed-head watermark, rollback/omission refusal,
#          outage watermark retention, and one head snapshot per decision
# ---------------------------------------------------------------------------


def test_mustfail_th1_head_rollback_inside_freshness_window_refuses_pay_and_survives_restart(tmp_path):
    """T-H1 exact repro: enforcer open at v1 -> committed head advances to v2 (e.g. unpublished two-key
    revoke) -> authorize refuses and durably persists watermark=2 -> head replica rolls back to v1 with
    fresh committed_at inside 60s window (head==top==store==pub==1). Value acts and effective_scope MUST
    stay refused both immediately and after restart; all 6 exits and offline stops stay open."""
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
    assert g.authorize("R1", "pay", amount=10).allow is True

    # Restrictive v2 reaches committed head before public record catches up
    head.rv["R1"] = 2
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.effective_scope("R1") is None
    assert _exits_ok(g)

    # Head replica rolls back to v1 inside the 60s freshness window: head == top == store == pub == 1
    head.rv["R1"] = 1
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.effective_scope("R1") is None
    assert g.reconcile("R1").applied is False
    assert _exits_ok(g)

    # Restart on the same durable stores against the rolled-back head: refusal MUST survive restart
    # and MUST be specifically attributable to the persisted head_floors["R1"] == 2 watermark.
    g.close()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    disk_raw = json.loads(vp.read_text(encoding="utf-8"))
    assert disk_raw["head_floors"].get("R1") == 2
    assert g2.versions.head_floor("R1") == 2
    # Restore otherwise-eligible v1 top + reconciled status on g2 so ONLY the persisted watermark blocks pay
    st2 = g2._routes.setdefault("R1", G._RouteState())
    st2.top = v1
    st2.two_key = v1
    st2.top_signers = (KEY_A, KEY_B)
    st2.history[G.record_hash(v1)] = v1
    g2._reconciled_routes.add("R1")
    g2._routes_needing_reconcile.discard("R1")
    dec_restart = g2.authorize("R1", "pay", amount=10)
    assert dec_restart.allow is False
    assert "watermark" in dec_restart.reason.lower() or "rollback" in dec_restart.reason.lower()
    assert g2.effective_scope("R1") is None
    rec_restart = g2.reconcile("R1")
    assert rec_restart.applied is False
    assert "watermark" in rec_restart.reason.lower() or "rollback" in rec_restart.reason.lower()
    assert _exits_ok(g2)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="th1-offline-stop")
    assert g2.submit(stop).applied is True

    # Positive control: with identical restored v1 state and head_floors["R1"] == 1 (no rollback), pay opens
    ctrl_dir = tmp_path / "ctrl_restart"
    ctrl_dir.mkdir()
    vp_c = ctrl_dir / "e1.v"
    fp_c = ctrl_dir / "e1.f"
    pub_c = _R1oPublic(zero_routes=("R1",))
    head_c = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g_c1 = _mk_verifier(
        ctrl_dir,
        "e1",
        pub_c,
        head_c,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp_c),
        fence_store=G.FenceStore.init(fp_c),
    )
    pub_c.publish(v1)
    assert g_c1.submit(v1).applied
    head_c.rv["R1"] = 1
    assert g_c1.reconcile("R1").applied
    g_c1.close()
    g_c2 = _mk_verifier(
        ctrl_dir,
        "e1",
        pub_c,
        head_c,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp_c),
        fence_store=G.FenceStore(path=fp_c),
    )
    st_c = g_c2._routes.setdefault("R1", G._RouteState())
    st_c.top = v1
    st_c.two_key = v1
    st_c.top_signers = (KEY_A, KEY_B)
    st_c.history[G.record_hash(v1)] = v1
    g_c2._reconciled_routes.add("R1")
    g_c2._routes_needing_reconcile.discard("R1")
    assert g_c2.authorize("R1", "pay", amount=10).allow is True


def test_mustfail_th1_head_omits_previously_observed_route_refuses(tmp_path):
    """T-H1 omission case: after observing committed head v2 for R1, if a later fresh head omits R1
    from route_versions (even in optional route_versions mode), value acts and effective_scope MUST
    refuse; and with durable stores, refusal after omission survives restart."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 1}, fh={"R1": []}, fresh=True)
    # Optional route_versions mode (enforcer_set=None): head first names R1=1, then advances to R1=2,
    # then omits R1 from route_versions. Without a watermark check on omission, authorize would fail open!
    g_opt = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=G.VersionStore(),
        head=head,
        public_records=public,
        clock=lambda: NOW,
    )
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g_opt.submit(v1).applied
    assert g_opt.authorize("R1", "pay", amount=10).allow is True

    head.rv["R1"] = 2
    assert g_opt.authorize("R1", "pay", amount=10).allow is False

    # Omission of R1 after watermark=2 was observed MUST still refuse!
    del head.rv["R1"]
    assert g_opt.authorize("R1", "pay", amount=10).allow is False
    assert g_opt.effective_scope("R1") is None
    assert _exits_ok(g_opt)

    # Durable-store restart variant: omission after persisted watermark=2 survives restart
    dur_dir = tmp_path / "omit_restart"
    dur_dir.mkdir()
    vp = dur_dir / "e1.v"
    fp = dur_dir / "e1.f"
    head_d = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    pub_d = _R1oPublic(zero_routes=("R1",))
    gd = _mk_verifier(
        dur_dir,
        "e1",
        pub_d,
        head_d,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    pub_d.publish(v1)
    assert gd.submit(v1).applied
    head_d.rv["R1"] = 1
    assert gd.reconcile("R1").applied
    head_d.rv["R1"] = 2
    assert gd.authorize("R1", "pay", amount=10).allow is False
    del head_d.rv["R1"]
    gd.close()
    gd2 = _mk_verifier(
        dur_dir,
        "e1",
        pub_d,
        head_d,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    assert gd2.versions.head_floor("R1") == 2
    st_d = gd2._routes.setdefault("R1", G._RouteState())
    st_d.top = v1
    st_d.two_key = v1
    st_d.top_signers = (KEY_A, KEY_B)
    st_d.history[G.record_hash(v1)] = v1
    gd2._reconciled_routes.add("R1")
    gd2._routes_needing_reconcile.discard("R1")
    dec_omit = gd2.authorize("R1", "pay", amount=10)
    assert dec_omit.allow is False
    assert "omitted" in dec_omit.reason.lower() or "watermark" in dec_omit.reason.lower()
    assert _exits_ok(gd2)


def test_mustfail_th1_stale_or_unreadable_head_retains_watermark_for_submit(tmp_path):
    """T-H1 / A2-M1: once committed head v3 has been observed, even if the head later goes stale
    (age > 60s) or unreadable (raises on read), `_head_route_version_if_fresh` returns watermark 3
    so `submit(v2)` is refused."""

    class _AgingHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.age = 5.0
            self.fail = False

        def read(self):
            if self.fail:
                raise RuntimeError("head store unreachable")
            d = super().read()
            d["committed_at"] = NOW - self.age
            return d

    public = _R1oPublic(zero_routes=("R1",))
    head = _AgingHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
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

    # Observe committed head at v3 (refusing authorize), then make head stale (> 60s)
    head.rv["R1"] = 3
    assert g.authorize("R1", "pay", amount=10).allow is False
    head.age = 120.0

    # Now v2 is published (below watermark 3) while head is stale: submit(v2) MUST refuse!
    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    out2 = g.submit(v2)
    assert out2.applied is False, f"submit(v2) must refuse below head watermark 3 during stale head: {out2}"
    assert g.versions.highest("R1") == 1

    # Also when head raises completely (unreadable)
    head.fail = True
    out2b = g.submit(v2)
    assert out2b.applied is False, f"submit(v2) must refuse below head watermark 3 during head outage: {out2b}"
    assert g.versions.highest("R1") == 1
    assert _exits_ok(g)


def test_mustfail_th1_single_head_snapshot_per_decision(tmp_path):
    """T-H1 single-snapshot check: authorize(), effective_scope(), and observe_route() MUST each read
    `head.read()` EXACTLY ONCE per decision so proven, committed_at, and route_versions come from one snapshot."""

    class _CountingHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.reads = 0

        def read(self):
            self.reads += 1
            return super().read()

    public = _R1oPublic(zero_routes=("R1",))
    head = _CountingHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",))

    head.reads = 0
    obs = g.observe_route("R1")
    assert obs.applied is True
    assert head.reads == 1, f"observe_route read head {head.reads} times (expected 1)"

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    head.reads = 0
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert head.reads == 1, f"authorize read head {head.reads} times (expected 1)"

    head.reads = 0
    assert g.effective_scope("R1") is not None
    assert head.reads == 1, f"effective_scope read head {head.reads} times (expected 1)"


# ---------------------------------------------------------------------------
# Group 2: T-M1 — INV-M6 at public boundary of observe_route / _public_highest_version
# ---------------------------------------------------------------------------


def test_mustfail_tm1_bulk_only_absent_route_refused_and_explicit_zero_accepted(tmp_path):
    """T-M1: with a bulk-only adapter, absence of R1 in highest_versions() MUST NOT count as public 0
    in observe_route() or _public_highest_version(); only an explicit 0 entry counts as affirmative zero."""
    pub_absent = _BulkOnlyPublic(explicit_zeros=())
    head1 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    d1 = tmp_path / "absent"
    d1.mkdir()
    g1 = _mk_verifier(d1, "e1", pub_absent, head1, enforcers=("e1",))
    obs_absent = g1.observe_route("R1")
    assert obs_absent.applied is False, f"absent route in bulk-only adapter must refuse observe_route: {obs_absent}"
    assert "R1" not in g1._zero_verified_routes
    with pytest.raises(G.GateRefused):
        g1._public_highest_version("R1")
    assert _exits_ok(g1)

    # Explicit 0 entry in bulk-only adapter IS an affirmative zero and allows clean v1 open.
    pub_zero = _BulkOnlyPublic(explicit_zeros=("R1",))
    head2 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    d2 = tmp_path / "explicit_zero"
    d2.mkdir()
    g2 = _mk_verifier(d2, "e1", pub_zero, head2, enforcers=("e1",))
    obs_zero = g2.observe_route("R1")
    assert obs_zero.applied is True, obs_zero.reason
    v1 = rec(1, "open", scope(limit=100))
    pub_zero.publish(v1)
    assert g2.submit(v1).applied is True
    head2.rv["R1"] = 1
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True


def test_mustfail_tm1_raw_index_absent_route_refused_and_explicit_zero_accepted(tmp_path):
    """T-M1 raw index test mode: empty .published (R1 absent) MUST refuse observe_route() and
    _public_highest_version(); an explicit ('R1', 0) entry in .published is accepted as affirmative zero."""
    pub_empty = PublicRecords()
    pub_empty.complete = True
    head1 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    d1 = tmp_path / "idx_empty"
    d1.mkdir()
    g1 = _mk_verifier(d1, "e1", pub_empty, head1, enforcers=("e1",), allow_raw_published_index=True)
    obs = g1.observe_route("R1")
    assert obs.applied is False, f"absent route in raw .published must refuse observe_route: {obs}"
    assert "R1" not in g1._zero_verified_routes
    with pytest.raises(G.GateRefused):
        g1._public_highest_version("R1")

    pub_zero = PublicRecords()
    pub_zero.complete = True
    pub_zero.published[("R1", 0)] = {"source": "own_node", "route_id": "R1", "version": 0}
    head2 = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    d2 = tmp_path / "idx_zero"
    d2.mkdir()
    g2 = _mk_verifier(d2, "e1", pub_zero, head2, enforcers=("e1",), allow_raw_published_index=True)
    obs2 = g2.observe_route("R1")
    assert obs2.applied is True, obs2.reason
    v1 = rec(1, "open", scope(limit=100))
    pub_zero.publish(v1)
    assert g2.submit(v1).applied is True
    head2.rv["R1"] = 1
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True


# ---------------------------------------------------------------------------
# Group 3: T-M2 — Durable spent proof bound to published clearing record
# ---------------------------------------------------------------------------


def test_mustfail_tm2_unpublished_spent_proof_on_disk_refused_on_reload(tmp_path):
    """T-M2: a signed-but-unpublished clearing record injected into FenceStore.spent_proofs on disk
    MUST fail closed on reload (authorize, effective_scope, reconcile all refuse) while exits and
    offline one-key stops stay open."""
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

    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="tm2-stop")
    h_stop = G.record_hash(stop)
    assert g.submit(stop).applied
    assert h_stop in head.fh["R1"], "commit_one_key must record h_stop in head.fh['R1']"

    # Forge an UNPUBLISHED two-key clearing record directly into FenceStore on disk
    unpublished_clear = rec(2, "open", scope(limit=100), cleared=(h_stop,))
    raw = json.loads(fp.read_text(encoding="utf-8"))
    raw["routes"]["R1"]["fence"] = {}
    raw["routes"]["R1"]["uncommitted_stops"] = []
    raw["routes"]["R1"]["spent"] = [h_stop]
    raw["routes"]["R1"]["spent_proofs"] = {h_stop: G._record_to_dict(unpublished_clear)}
    fp.write_text(json.dumps(raw), encoding="utf-8")

    # Reload verifier, advance route with published v3 (which does NOT clear h_stop!) while head
    # still lists h_stop in fence_hashes. Without readback verification of spent_proofs on reload
    # and head binding, r1n would accept the unpublished v2 clearing proof and open pay on v3!
    g.close()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    v3 = rec(3, "open", scope(limit=100))
    public.publish(v3)
    g2.submit(v3)
    head.rv["R1"] = 3
    assert g2.reconcile("R1").applied is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.effective_scope("R1") is None
    assert _exits_ok(g2)
    stop2 = rec(4, "revoke", scope(acts=()), keys=(KEY_B,), rid="tm2-offline-stop")
    assert g2.submit(stop2).applied is True


def test_mustfail_tm2_spent_hash_cannot_satisfy_head_stop_without_live_readback(tmp_path):
    """T-M2 head-binding check: even after a valid clear enters state.spent, if the clearing record
    is no longer readable via own-node readback when the head still names the stop hash, value acts
    and effective_scope MUST fail closed (exits stay open)."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1",))
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="tm2-live-stop")
    h_stop = G.record_hash(stop)
    assert g.submit(stop).applied
    assert h_stop in head.fh["R1"]

    v2 = rec(2, "open", scope(limit=100), cleared=(h_stop,))
    public.publish(v2)
    assert g.submit(v2).applied
    head.rv["R1"] = 2
    assert g.reconcile("R1").applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    # Now v3 opens while head STILL lists h_stop in fence_hashes, and public drops v2 (readback fails for v2)
    v3 = rec(3, "open", scope(limit=100))
    public.publish(v3)
    assert g.submit(v3).applied
    head.rv["R1"] = 3
    assert g.reconcile("R1").applied
    del public._entries[("R1", 2)]

    # Highest public version is still 3 and read(R1, 3) still succeeds, but clearing proof v2 readback fails!
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.effective_scope("R1") is None
    assert _exits_ok(g)


# ---------------------------------------------------------------------------
# Group 4: T-M3 — Parent-dir fsync + fcntl.flock writer serialisation & re-read
# ---------------------------------------------------------------------------


def test_mustfail_tm3_atomic_write_fsyncs_parent_directory(tmp_path, monkeypatch):
    """T-M3 crash durability: `_atomic_write_json` MUST fsync the parent directory after `os.replace`."""
    events: list[tuple[str, str]] = []
    real_open = os.open
    real_fsync = os.fsync
    real_replace = os.replace
    real_close = os.close
    dir_fds: dict[int, str] = {}

    def spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.path.isdir(path):
            dir_fds[fd] = str(Path(path).resolve())
        return fd

    def spy_replace(src, dst):
        events.append(("replace", str(Path(dst).resolve())))
        return real_replace(src, dst)

    def spy_fsync(fd):
        if fd in dir_fds:
            events.append(("dir_fsync", dir_fds[fd]))
        else:
            events.append(("file_fsync", str(fd)))
        return real_fsync(fd)

    def spy_close(fd):
        dir_fds.pop(fd, None)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "close", spy_close)

    target = tmp_path / "store.json"
    G._atomic_write_json(target, {"ok": True})

    replace_idxs = [i for i, (ev, _) in enumerate(events) if ev == "replace"]
    dir_fsync_idxs = [
        i for i, (ev, p) in enumerate(events)
        if ev == "dir_fsync" and p == str(tmp_path.resolve())
    ]
    assert replace_idxs, f"expected os.replace event, got {events}"
    assert dir_fsync_idxs, f"expected parent-dir os.fsync on {tmp_path}, got {events}"
    assert dir_fsync_idxs[-1] > replace_idxs[-1], f"parent-dir fsync must occur AFTER os.replace: {events}"


def test_mustfail_tm3_interleaved_version_store_writers_lose_no_update(tmp_path):
    """T-M3 VersionStore concurrency (deterministic RMW interleave): two independent VersionStore
    handles racing on the same file MUST serialize under flock (zero overlapping read-modify-write
    critical sections) and MUST NOT lose raise_to / recovery_floor / public_floor / head_floor updates."""
    vp = tmp_path / "shared.v"
    G.VersionStore.init(vp)
    vs_a = G.VersionStore(path=vp, exclusive_owner=False)  # r1w-P4: intentional multi-handle flock stress test
    vs_b = G.VersionStore(path=vp, exclusive_owner=False)

    # Phase 1: Deterministic RMW-window probe. Writer A pauses inside its read-modify-write critical
    # section after _read_disk(); Writer B is launched while A is inside the window. Without flock,
    # B immediately enters _read_disk() concurrently (overlap_detected=True) and overwrites A's update!
    t1_in_rmw = threading.Event()
    t2_entered_rmw = threading.Event()
    overlap_detected = False
    orig_read_a = vs_a._read_disk
    orig_read_b = vs_b._read_disk
    armed = {"a": True, "b": True}

    def hooked_read_a():
        res = orig_read_a()
        if armed["a"]:
            armed["a"] = False
            t1_in_rmw.set()
            if t2_entered_rmw.wait(timeout=0.25):
                nonlocal overlap_detected
                overlap_detected = True
        return res

    def hooked_read_b():
        res = orig_read_b()
        if armed["b"]:
            armed["b"] = False
            t2_entered_rmw.set()
        return res

    vs_a._read_disk = hooked_read_a  # type: ignore[method-assign]
    vs_b._read_disk = hooked_read_b  # type: ignore[method-assign]

    errors: list[Exception] = []

    def probe_a():
        try:
            vs_a.raise_to("DET-A", 1)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def probe_b():
        try:
            vs_b.raise_to("DET-B", 1)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    pa = threading.Thread(target=probe_a)
    pb = threading.Thread(target=probe_b)
    pa.start()
    assert t1_in_rmw.wait(timeout=5.0), "Writer A did not enter RMW critical section"
    pb.start()
    pa.join(timeout=30.0)
    pb.join(timeout=30.0)
    assert not pa.is_alive() and not pb.is_alive(), "deterministic probe threads did not terminate"
    assert not errors, f"deterministic VersionStore probe raised: {errors}"
    assert not overlap_detected, "two VersionStore writers overlapped inside RMW critical section (flock missing)"
    vs_a._read_disk = orig_read_a  # type: ignore[method-assign]
    vs_b._read_disk = orig_read_b  # type: ignore[method-assign]

    # Phase 2: Multi-field concurrent stress across all four VersionStore maps (no silent hasattr skips)
    barrier = threading.Barrier(2)

    def worker(store: G.VersionStore, prefix: str):
        try:
            barrier.wait(timeout=5)
            for i in range(1, 16):
                store.raise_to(f"{prefix}-hi-{i}", i)
                store.record_recovery_floor(f"{prefix}-rf-{i}", i)
                store.record_public_floor(f"{prefix}-pf-{i}", i)
                store.record_head_floor(f"{prefix}-hf-{i}", i)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=(vs_a, "A"))
    t2 = threading.Thread(target=worker, args=(vs_b, "B"))
    t1.start()
    t2.start()
    t1.join(timeout=30.0)
    t2.join(timeout=30.0)
    assert not t1.is_alive() and not t2.is_alive(), "VersionStore worker threads did not terminate"
    assert not errors, f"concurrent VersionStore writers raised: {errors}"

    reloaded = G.VersionStore(path=vp)
    assert reloaded.highest("DET-A") == 1 and reloaded.highest("DET-B") == 1
    for prefix in ("A", "B"):
        for i in range(1, 16):
            assert reloaded.highest(f"{prefix}-hi-{i}") == i
            assert reloaded.recovery_floor(f"{prefix}-rf-{i}") == i
            assert reloaded.public_floor(f"{prefix}-pf-{i}") == i
            assert reloaded.head_floor(f"{prefix}-hf-{i}") == i


def test_mustfail_tm3_interleaved_fence_store_writers_lose_no_update(tmp_path):
    """T-M3 FenceStore concurrency (deterministic RMW interleave): two independent FenceStore
    handles writing stops on sibling routes, stops on the same route, and reconcile log entries
    MUST serialize under flock (zero RMW overlap) and MUST NOT lose any update."""
    fp = tmp_path / "shared.f"
    G.FenceStore.init(fp)
    fs_a = G.FenceStore(path=fp, exclusive_owner=False)  # r1w-P4: intentional multi-handle flock stress test
    fs_b = G.FenceStore(path=fp, exclusive_owner=False)

    stop_a_shared = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="shared-stop-a")
    stop_b_shared = rec(2, "revoke", scope(acts=()), keys=(KEY_B,), rid="shared-stop-b")
    ha = G.record_hash(stop_a_shared)
    hb = G.record_hash(stop_b_shared)

    # Phase 1: Deterministic RMW-window probe on the same route ("R1"). Without flock, Writer B
    # enters _read_raw() while Writer A holds the stale snapshot and drops stop_a_shared!
    t1_in_rmw = threading.Event()
    t2_entered_rmw = threading.Event()
    overlap_detected = False
    orig_raw_a = fs_a._read_raw
    orig_raw_b = fs_b._read_raw
    armed = {"a": True, "b": True}

    def hooked_raw_a():
        res = orig_raw_a()
        if armed["a"]:
            armed["a"] = False
            t1_in_rmw.set()
            if t2_entered_rmw.wait(timeout=0.25):
                nonlocal overlap_detected
                overlap_detected = True
        return res

    def hooked_raw_b():
        res = orig_raw_b()
        if armed["b"]:
            armed["b"] = False
            t2_entered_rmw.set()
        return res

    fs_a._read_raw = hooked_raw_a  # type: ignore[method-assign]
    fs_b._read_raw = hooked_raw_b  # type: ignore[method-assign]

    errors: list[Exception] = []

    def probe_a():
        try:
            fs_a.save_route("R1", {ha: G._Admitted(stop_a_shared, ha, True)}, set(), {})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def probe_b():
        try:
            fs_b.save_route("R1", {hb: G._Admitted(stop_b_shared, hb, True)}, set(), {})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    pa = threading.Thread(target=probe_a)
    pb = threading.Thread(target=probe_b)
    pa.start()
    assert t1_in_rmw.wait(timeout=5.0), "FenceStore writer A did not enter RMW critical section"
    pb.start()
    pa.join(timeout=30.0)
    pb.join(timeout=30.0)
    assert not pa.is_alive() and not pb.is_alive(), "FenceStore deterministic probe threads did not terminate"
    assert not errors, f"deterministic FenceStore probe raised: {errors}"
    assert not overlap_detected, "two FenceStore writers overlapped inside RMW critical section (flock missing)"
    fs_a._read_raw = orig_raw_a  # type: ignore[method-assign]
    fs_b._read_raw = orig_raw_b  # type: ignore[method-assign]

    # Phase 2: Concurrent sibling routes + reconcile_log writes
    barrier = threading.Barrier(2)

    def writer_a():
        try:
            barrier.wait(timeout=5)
            for i in range(1, 11):
                rname = f"RA{i}"
                st = rec(2, "revoke", scope(acts=(), routes=(rname,)), keys=(KEY_A,), route=rname, rid=f"a-{i}")
                h = G.record_hash(st)
                fs_a.save_route(rname, {h: G._Admitted(st, h, True)}, set(), {})
                fs_a.append_reconcile_log({"route_id": rname, "applied_hashes": [h], "at": NOW})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def writer_b():
        try:
            barrier.wait(timeout=5)
            for i in range(1, 11):
                rname = f"RB{i}"
                st = rec(2, "revoke", scope(acts=(), routes=(rname,)), keys=(KEY_B,), route=rname, rid=f"b-{i}")
                h = G.record_hash(st)
                fs_b.save_route(rname, {h: G._Admitted(st, h, True)}, set(), {})
                fs_b.append_reconcile_log({"route_id": rname, "applied_hashes": [h], "at": NOW})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=writer_a)
    t2 = threading.Thread(target=writer_b)
    t1.start()
    t2.start()
    t1.join(timeout=30.0)
    t2.join(timeout=30.0)
    assert not t1.is_alive() and not t2.is_alive(), "FenceStore worker threads did not terminate"
    assert not errors, f"concurrent FenceStore writers raised: {errors}"

    reloaded = G.FenceStore(path=fp)
    loaded = reloaded.load_all()
    for i in range(1, 11):
        assert f"RA{i}" in loaded, f"missing RA{i}"
        assert f"RB{i}" in loaded, f"missing RB{i}"
    assert "R1" in loaded
    r1_fence = loaded["R1"][0]
    assert ha in r1_fence and hb in r1_fence, f"lost concurrent same-route stop: {set(r1_fence)}"
    rlog = reloaded.load_reconcile_log()
    assert len(rlog) == 20, f"lost reconcile_log entries: got {len(rlog)}, expected 20"


# ---------------------------------------------------------------------------
# Group 5: T-M4 — effective_scope() enforces proven + committed_at + binding
# ---------------------------------------------------------------------------


def test_mustfail_tm4_effective_scope_refuses_stale_unproven_or_nonfinite_head(tmp_path):
    """T-M4: effective_scope() MUST return None whenever the committed head is unproven, stale,
    or has a non-finite committed_at (not only authorize())."""

    class _MutHead(_CommitHead):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.proven = True
            self.committed_at = NOW - 5.0

        def read(self):
            d = super().read()
            d["proven"] = self.proven
            d["committed_at"] = self.committed_at
            return d

    public = _R1oPublic(zero_routes=("R1",))
    head = _MutHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1",))
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied
    assert g.effective_scope("R1") is not None

    # Unproven head
    head.proven = False
    assert g.effective_scope("R1") is None
    assert _exits_ok(g)

    # Stale head (> 60s old)
    head.proven = True
    head.committed_at = NOW - 120.0
    assert g.effective_scope("R1") is None
    assert _exits_ok(g)

    # Non-finite committed_at
    head.committed_at = float("nan")
    assert g.effective_scope("R1") is None
    assert _exits_ok(g)

    # Restore valid fresh proven head
    head.committed_at = NOW - 5.0
    assert g.effective_scope("R1") is not None


# ---------------------------------------------------------------------------
# Group 6: T-M5 — Per-route-only public adapter late joiner catches up on v2 == head_ver
# ---------------------------------------------------------------------------


def test_mustfail_tm5_per_route_only_late_joiner_catches_up_on_shared_head(tmp_path):
    """T-M5: late joiner using a per-route-only own-node public adapter (no highest_versions)
    snapshots per-route public floors at init for head-known routes, refuses old v1, and catches up
    cleanly on v2 == head_ver after sibling e1 advances the shared head to v2 (stops still respected)."""
    public = _PerRouteOnlyR1oPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_verifier(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied
    assert e1.authorize("R1", "pay", amount=10).allow

    # Late joiner e2 with per-route-only public adapter starts when head & public are already at v1.
    # Do NOT submit v1 first: in the real shared-head ordering, e1 publishes and advances to v2 before
    # e2 receives its first record (v2).
    e2 = _mk_verifier(tmp_path, "e2", public, head)
    assert e2.versions.recovery_floor("R1") == 1
    assert e2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(e2)

    # Real shared-head ordering: e1 submits v2 and commits head.rv["R1"] = 2 BEFORE e2 sees v2
    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2
    assert e1.reconcile("R1").applied

    # Safety: old v1 MUST still be refused; fresh v2 == head_ver MUST catch up cleanly!
    assert e2.submit(v1).applied is False
    out2 = e2.submit(v2)
    assert out2.applied, f"per-route-only late joiner must catch up on v2 == head_ver: {out2.reason}"
    assert e2.versions.highest("R1") == 2
    assert e2.versions.recovery_floor("R1") == 1
    rec2 = e2.reconcile("R1")
    assert rec2.applied, rec2.reason
    assert e2.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(e2)


# ---------------------------------------------------------------------------
# Group 7: Small fixes — L18, L19, L16, L15
# ---------------------------------------------------------------------------


def test_mustfail_l18_single_route_mapping_checks_route_id(tmp_path):
    """L18: single-route Mapping from highest_version() MUST match the queried route_id (wrong or
    missing route_id raises GateRefused)."""

    class _WrongRoutePublic(_PerRouteOnlyR1oPublic):
        def highest_version(self, route_id: str) -> dict:
            return {"route_id": "OTHER", "version": 0, "source": "own_node", "complete": True}

    class _MissingRoutePublic(_PerRouteOnlyR1oPublic):
        def highest_version(self, route_id: str) -> dict:
            return {"version": 0, "source": "own_node", "complete": True}

    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    d1 = tmp_path / "wrong"
    d1.mkdir()
    g1 = _mk_verifier(d1, "e1", _WrongRoutePublic(), head, enforcers=("e1",))
    with pytest.raises(G.GateRefused):
        g1._public_highest_version("R1")

    d2 = tmp_path / "missing"
    d2.mkdir()
    g2 = _mk_verifier(d2, "e1", _MissingRoutePublic(), head, enforcers=("e1",))
    with pytest.raises(G.GateRefused):
        g2._public_highest_version("R1")


def test_mustfail_l19_recover_version_store_flushes_pending_floors_not_blind_clear(tmp_path):
    """L19: recover_version_store() MUST call _flush_pending_floors() instead of blindly setting
    _floor_write_error = None; if a pending floor flush still fails, recovery MUST refuse and keep
    floor_error set."""

    class _FailRecFlushVersionStore(G.VersionStore):
        def __init__(self, path):
            super().__init__(path=path)
            self.fail_rec_routes: set[str] = set()

        def record_recovery_floor(self, route_id: str, version: int) -> None:
            if route_id in self.fail_rec_routes:
                raise OSError("simulated disk error flushing recovery floor")
            super().record_recovery_floor(route_id, version)

    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g1 = _mk_verifier(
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
    assert g1.submit(v1).applied
    head.rv["R1"] = 1
    assert g1.reconcile("R1").applied

    # Simulate VersionStore loss and replacement while FenceStore stays intact
    g1.close()
    vp.unlink()
    G.VersionStore.init(vp)
    vs_new = _FailRecFlushVersionStore(vp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs_new,
        fence_store=G.FenceStore(path=fp),
    )
    # Seed a pending in-memory head recovery floor for R2 that fails when flushed during recover_version_store
    g2._head_init_floors["R2"] = 1
    g2._floor_write_error = "pending floor write failure on R2"
    vs_new.fail_rec_routes.add("R2")

    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    out = g2.recover_version_store(v2)
    assert out.applied is False, f"recover_version_store must fail when pending floor flush fails: {out}"
    assert g2.floor_error is not None
    assert _exits_ok(g2)


def test_mustfail_l16_outcome_already_spent_structured_flag(tmp_path):
    """L16: Outcome carries a structured `already_spent` boolean flag (True when a one-key stop is
    refused solely because it is already spent, False on ordinary outcomes)."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1",))
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    o1 = g.submit(v1)
    assert o1.applied is True
    assert o1.already_spent is False

    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="l16-stop")
    assert g.submit(stop).applied is True

    v2 = rec(2, "open", scope(limit=100), cleared=(G.record_hash(stop),))
    public.publish(v2)
    assert g.submit(v2).applied is True

    replay = g.submit(stop)
    assert replay.applied is False
    assert replay.already_spent is True


def test_mustfail_l15_capture_public_recovery_floors_logs_warning_on_skip(tmp_path, caplog):
    """L15: startup public floor snapshot failure logs a WARNING rather than failing silently."""
    public = _R1oPublic(down=True)
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",))
    assert g._public_init_snapshot_ok is False
    assert any(
        rec_log.levelno >= logging.WARNING and "public" in rec_log.getMessage().lower()
        for rec_log in caplog.records
    ), f"expected WARNING log for skipped startup public snapshot, got {[r.getMessage() for r in caplog.records]}"


# ---------------------------------------------------------------------------
# Group 8: Safety & liveness controls (MUST pass on both r1n and r1o)
# ---------------------------------------------------------------------------


def test_control_r1o_exits_and_offline_stops_always_open(tmp_path):
    """Control: all 6 EXIT_ACTS remain unconditionally allowed and offline one-key stops apply even
    when head is down/stale and public records are down."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    g = _mk_verifier(tmp_path, "e1", public, head, enforcers=("e1",), known_routes=("R1",))
    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied

    head.fresh = False
    public.down = True
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="ctrl-offline-stop")
    assert g.submit(stop).applied is True
    assert _exits_ok(g)


def test_control_r1o_clean_progression_across_restart(tmp_path):
    """Control: clean explicit-zero v1 -> v2 progression with restart stays open for pay and exits."""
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
    assert g.authorize("R1", "pay", amount=50).allow is True

    g.close()
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert g2.submit(v2).applied
    head.rv["R1"] = 2
    assert g2.reconcile("R1").applied
    assert g2.authorize("R1", "pay", amount=120).allow is True
    assert _exits_ok(g2)
