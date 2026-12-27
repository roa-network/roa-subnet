"""Core build fix round 1n (LAW #13751; FOC-1 #13612; CD-M-13; CD-N-46/47; CD-P-2295..2302, esp. CD-P-2300).

Final small liveness + hygiene round before freeze (value-safety loop closed in R1m; not reopened):
- R1M-M1 (liveness, fail-closed): pin the post-init head floor once per process (`_head_snapshotted_routes`,
  never pinned on absence per INV-M6) so a late-joining or empty-store enforcer refuses <= its first-observed
  head floor and < live head_ver, yet catches up cleanly on a fresh two-key record == head_ver (INV-L2 #3)
  even after a sibling enforcer advances the shared head first.
- R1M-L3 (API hygiene): `observe_route()` refuses (`applied=False`) in legacy mode (`enforcer_set is None`)
  instead of returning `Outcome(True, ...)`.
- R1M-L1 / R1M-L2 (operator rule & trust boundary controls): verify degraded-path ratchet (disagreeing
  pre-observation and durable floor-write outage) stays strictly fail-closed and recovers with one extra
  fresh two-key record; verify uniform-lie total-loss case stays fail-closed.

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1m/work; every test_control_* case
passes on both work-r1m/work and work-r1n/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok, _verify
from test_core_r1m_fixes import _StrictExplicitPublic


def _mk_enforcer(tmp_path, name: str, public, head, *, enforcers=("e1", "e2"), known_routes=None,
                 versions=None, fence_store=None):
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
    )


# ---------------------------------------------------------------------------
# Group 1: R1M-M1 — Two-enforcer late joiner / shared-head ordering (must-fail on r1m)
# ---------------------------------------------------------------------------


def test_mustfail_r1m_m1_late_joiner_empty_store_catches_up_on_shared_head(tmp_path):
    """R1M-M1 exact two-enforcer probe: e1 opens v1 and advances shared head to 1. e2 joins later
    with an empty store (head and public already at v1, so e2 pins recovery_floor=1). Next, in the
    real shared-head order, v2 is published, e1 applies v2 and advances shared head to 2, and THEN e2
    submits v2. e2 MUST refuse old v1, MUST accept v2 == head_ver (INV-L2 #3) without ratcheting
    recovery_floor to 2, reconcile cleanly, and allow pay while keeping all 6 exits open."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied
    assert e1.authorize("R1", "pay", amount=10).allow

    # Late joiner e2 starts with a fresh empty store after v1 is live on head and public.
    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    assert e2.versions.recovery_floor("R1") == 1
    # Safety: old v1 (equal to first-observed floor) MUST stay refused.
    assert e2.submit(v1).applied is False
    assert e2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(e2)

    # Real shared-head ordering: v2 published, e1 applies v2 and commits head.rv["R1"] = 2 FIRST.
    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2
    assert e1.reconcile("R1").applied

    # Behind late joiner e2 now submits v2 == head_ver: MUST catch up cleanly (INV-L2 #3).
    out2 = e2.submit(v2)
    assert out2.applied, out2.reason
    assert e2.versions.recovery_floor("R1") == 1
    assert e2.versions.highest("R1") == 2
    rec2 = e2.reconcile("R1")
    assert rec2.applied, rec2.reason
    assert e2.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(e2)


def test_mustfail_r1m_m1_late_joiner_refuses_stale_v2_accepts_v3_equal_head(tmp_path):
    """R1M-M1 multi-step lag: e2 joins at v1 (floor pinned at 1). e1 advances through v2 and v3
    (head at 3). e2 MUST refuse old v1 (<= floor), MUST refuse stale v2 (< head_ver), and MUST
    catch up on v3 (3 > 1 and 3 == head_ver)."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    assert e2.versions.recovery_floor("R1") == 1

    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2
    v3 = rec(3, "open", scope(limit=140))
    public.publish(v3)
    assert e1.submit(v3).applied
    head.rv["R1"] = 3
    assert e1.reconcile("R1").applied

    assert e2.submit(v1).applied is False
    assert e2.submit(v2).applied is False
    assert e2.authorize("R1", "pay", amount=10).allow is False

    out3 = e2.submit(v3)
    assert out3.applied, out3.reason
    assert e2.versions.recovery_floor("R1") == 1
    assert e2.reconcile("R1").applied
    assert e2.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(e2)


def test_mustfail_r1m_m1_late_joiner_head_outage_at_init_pins_once_on_first_head_read(tmp_path):
    """R1M-M1 init head outage: e2 starts while head is unavailable (public already at v1).
    Once head recovers at v1, the first submit(v1) pins the post-init head floor ONCE at 1 and
    refuses v1. When e1 then submits v2 and advances shared head to 2, e2 catches up on v2 == head_ver."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    # Head unavailable when e2 starts
    head.fresh = False
    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    assert e2.submit(v1).applied is False

    # Head recovers at v1; first head read for R1 pins head floor once at 1 (v1 still refused)
    head.fresh = True
    assert e2.submit(v1).applied is False
    assert e2.versions.recovery_floor("R1") == 1

    # e1 advances shared head to v2; e2 catches up on v2 == head_ver
    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2
    out2 = e2.submit(v2)
    assert out2.applied, out2.reason
    assert e2.reconcile("R1").applied
    assert e2.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(e2)


def test_mustfail_r1m_m1_late_joiner_two_key_revoke_equal_head_catchup_and_next_open(tmp_path):
    """R1M-M1 two-key revoke catch-up: e2 joins late at v1 (floor pinned at 1). e1 applies a two-key
    v2 revoke and advances shared head to 2. e2 MUST accept v2 as a fresh two-key revoke (raising
    highest to 2 while keeping pay closed), and then catch up on v3 open after head advances to 3."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    assert e2.versions.recovery_floor("R1") == 1

    v2_rev = rec(2, "revoke", scope(acts=()))
    public.publish(v2_rev)
    assert e1.submit(v2_rev).applied
    head.rv["R1"] = 2

    out2 = e2.submit(v2_rev)
    assert out2.applied, out2.reason
    assert e2.versions.highest("R1") == 2
    assert e2.versions.recovery_floor("R1") == 1
    assert e2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(e2)

    v3 = rec(3, "open", scope(limit=150))
    public.publish(v3)
    assert e1.submit(v3).applied
    head.rv["R1"] = 3
    out3 = e2.submit(v3)
    assert out3.applied, out3.reason
    assert e2.reconcile("R1").applied
    assert e2.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(e2)


def test_mustfail_r1m_m1_observe_route_already_known_head_pins_once(tmp_path):
    """R1M-M1 observe_route head floor pin: e2 starts during a head outage, then head recovers at v1
    and operator calls observe_route('R1'). observe_route MUST refuse (applied=False), record
    recovery_floor=1, and pin the head floor once so e2 catches up on v2 after e1 advances head to 2."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    head.fresh = False
    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    head.fresh = True
    obs = e2.observe_route("R1")
    assert obs.applied is False
    assert "R1" not in e2._zero_verified_routes
    assert e2.versions.recovery_floor("R1") == 1

    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2
    out2 = e2.submit(v2)
    assert out2.applied, out2.reason
    assert e2.reconcile("R1").applied
    assert e2.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(e2)


# ---------------------------------------------------------------------------
# Group 2: R1M-L3 — observe_route must NOT return True in legacy mode (must-fail on r1m)
# ---------------------------------------------------------------------------


def test_mustfail_r1m_l3_observe_route_refused_in_legacy_mode():
    """R1M-L3: in legacy in-memory mode (no enforcer_set), observe_route() MUST refuse (applied=False)
    rather than returning True without any version-0 proof, and must not mark the route zero-verified."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    legacy = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=G.VersionStore(),
        head=head,
        public_records=public,
        clock=lambda: NOW,
    )
    out = legacy.observe_route("R1")
    assert out.applied is False, f"legacy observe_route must refuse, got {out}"
    assert "R1" not in legacy._zero_verified_routes
    assert _exits_ok(legacy)


# ---------------------------------------------------------------------------
# Group 3: Safety & operator-rule controls (MUST pass on both r1m and r1n)
# ---------------------------------------------------------------------------


def test_control_r1n_late_joiner_never_accepts_first_observed_head_floor(tmp_path):
    """Safety guard: once-per-process head floor NEVER admits a record equal to the first-observed
    floor, and a fresh process starting later with an empty store pins its own first-observed head
    floor at the newer head version (refusing both v1 and v2)."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    assert e2.submit(v1).applied is False
    assert e2.authorize("R1", "pay", amount=10).allow is False

    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2

    # Fresh process e2b starting when head is ALREADY at v2 pins floor at 2 and refuses both v1 and v2.
    e2b = _mk_enforcer(tmp_path, "e2b", public, head, enforcers=("e1", "e2", "e2b"))
    assert e2b.versions.recovery_floor("R1") == 2
    assert e2b.submit(v1).applied is False
    assert e2b.submit(v2).applied is False
    assert e2b.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(e2b)


def test_control_r1n_late_joiner_catchup_respects_committed_head_stop(tmp_path):
    """Safety guard: when e1 holds a committed one-key stop on the shared head and advances head to v2
    without clearing that stop, e2 catching up on v2 == head_ver STILL refuses pay before and after
    reconcile() because head fence binding pulls the stop in. All 6 exits stay open."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    e1 = _mk_enforcer(tmp_path, "e1", public, head, known_routes=("R1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert e1.submit(v1).applied
    head.rv["R1"] = 1
    assert e1.reconcile("R1").applied

    e2 = _mk_enforcer(tmp_path, "e2", public, head)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="r1n-head-stop")
    assert e1.submit(stop).applied
    assert G.record_hash(stop) in head.fh["R1"]

    v2 = rec(2, "open", scope(limit=150))
    public.publish(v2)
    assert e1.submit(v2).applied
    head.rv["R1"] = 2

    # L1: assert actual catch-up and reconciliation outcomes while verifying pay stays blocked by the stop.
    out2 = e2.submit(v2)
    assert out2.applied, out2.reason
    assert e2.versions.highest("R1") == 2
    assert e2.authorize("R1", "pay", amount=10).allow is False
    rec2 = e2.reconcile("R1")
    assert rec2.applied, rec2.reason
    assert G.record_hash(stop) in e2.one_key_hashes("R1")
    assert e2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(e2)


def test_control_r1n_absence_in_head_never_pins_head_floor_inv_m6(tmp_path):
    """INV-M6 guard: absence of R1 in head.route_versions NEVER pins the head floor as 0.
    If v1 is submitted while R1 is absent from head, public floors R1 at 1 (refusing v1) without
    marking R1 head-snapshotted; if head then jumps to 2, the first non-zero head read still floors at 2."""
    public = _StrictExplicitPublic()
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g = _mk_enforcer(tmp_path, "e1", public, head, enforcers=("e1",))

    v1 = rec(1, "open", scope(limit=100))
    public.publish(v1)
    assert g.submit(v1).applied is False
    assert g.versions.recovery_floor("R1") == 1
    assert g.authorize("R1", "pay", amount=10).allow is False

    # Head now reports R1=2 (first non-zero head observation): MUST floor at 2, not trust earlier absence.
    v2 = rec(2, "open", scope(limit=120))
    public.publish(v2)
    head.rv["R1"] = 2
    head.fh["R1"] = []
    assert g.submit(v2).applied is False
    assert g.versions.recovery_floor("R1") == 2
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g)


def test_control_r1n_degraded_path_ratchet_disagreeing_pre_observation_and_floor_outage(tmp_path):
    """R1M-L1 / R1M-L2 operator-rule control: both degraded paths (disagreeing pre-observation and
    durable floor-write outage) stay strictly fail-closed and cost at most one extra fresh two-key
    record after recovery (never opening an old record; exits and offline stops always open)."""
    # (a) Disagreeing pre-observation: stale-but-complete bulk omits R1 while per-route serves v1.
    class _StaleBulk(_StrictExplicitPublic):
        stale = True

        def highest_versions(self):
            if self.stale:
                return {"source": "own_node", "versions": {}, "complete": True}
            return super().highest_versions()

    pub_a = _StaleBulk()
    v1 = rec(1, "open", scope(limit=100))
    pub_a.publish(v1)
    head_a = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    dir_a = tmp_path / "a"
    dir_a.mkdir()
    ga = _mk_enforcer(dir_a, "e1", pub_a, head_a, enforcers=("e1",), known_routes=("R1",))
    assert "R1" not in ga._zero_verified_routes
    assert ga.submit(v1).applied is False
    assert ga.versions.recovery_floor("R1") == 1

    pub_a.stale = False
    v2 = rec(2, "open", scope(limit=120))
    pub_a.publish(v2)
    # L2: assert safety only (old v1 refused, exits open, route reopens within at most one extra fresh record).
    out2 = ga.submit(v2)
    if out2.applied:
        head_a.rv["R1"] = 2
        assert ga.reconcile("R1").applied
        assert ga.authorize("R1", "pay", amount=10).allow
    else:
        assert ga.authorize("R1", "pay", amount=10).allow is False
        assert _exits_ok(ga)
        v3 = rec(3, "open", scope(limit=140))
        pub_a.publish(v3)
        assert ga.submit(v3).applied
        head_a.rv["R1"] = 3
        assert ga.reconcile("R1").applied
        assert ga.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(ga)

    # (b) Durable floor-write outage at init, flushed on reconcile, then recovers within at most one extra record.
    class _FailingPubFloor(G.VersionStore):
        def __init__(self, path):
            super().__init__(path=path)
            self.fail_pub = True

        def record_public_floor(self, route_id, version):
            if self.fail_pub:
                raise OSError("disk full on public floor")
            super().record_public_floor(route_id, version)

    dir_b = tmp_path / "b"
    dir_b.mkdir()
    vp = dir_b / "v.json"
    G.VersionStore.init(vp)
    vs_b = _FailingPubFloor(vp)
    pub_b = _StrictExplicitPublic()
    pub_b.publish(v1)
    head_b = _CommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    gb = _mk_enforcer(dir_b, "e1", pub_b, head_b, enforcers=("e1",), versions=vs_b, known_routes=("R1",))
    assert gb.floor_error is not None
    assert gb.submit(v1).applied is False
    assert gb.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(gb)
    stop = rec(2, "revoke", scope(acts=()), keys=(KEY_A,), rid="r1n-outage-stop")
    assert gb.submit(stop).applied

    vs_b.fail_pub = False
    gb.reconcile()
    assert gb.floor_error is None
    head_b.fh["R1"] = []
    head_b.stops.clear()
    v4 = rec(4, "open", scope(limit=150), cleared=(G.record_hash(stop),))
    pub_b.publish(v4)
    out4 = gb.submit(v4)
    if out4.applied:
        head_b.rv["R1"] = 4
        assert gb.reconcile("R1").applied
        assert gb.authorize("R1", "pay", amount=10).allow
    else:
        assert gb.authorize("R1", "pay", amount=10).allow is False
        assert _exits_ok(gb)
        v5 = rec(5, "open", scope(limit=150), cleared=(G.record_hash(stop),))
        pub_b.publish(v5)
        assert gb.submit(v5).applied
        head_b.rv["R1"] = 5
        assert gb.reconcile("R1").applied
        assert gb.authorize("R1", "pay", amount=10).allow
    assert _exits_ok(gb)


def test_control_r1n_uniform_lie_total_loss_fails_closed(tmp_path):
    """Trust-boundary control (R1M-L1): a uniformly lying adapter across a version gap remains a
    production blocker for the real own-node adapter milestone; confirm a fresh total-loss enforcer
    still fails closed against a uniformly lying adapter showing only v1 (while hiding v3)."""
    liar = _StrictExplicitPublic()
    v1 = rec(1, "open", scope(limit=100))
    liar.publish(v1)  # v3 hidden uniformly across every method of the adapter
    head = _CommitHead(rv={}, fh={}, fresh=True)
    g = _mk_enforcer(tmp_path, "e1", liar, head, enforcers=("e1",))
    assert g.submit(v1).applied is False
    assert g.versions.recovery_floor("R1") == 1
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g)
