"""Core build fix round 1h (LAW #13751; CD-M-13; CD-N-47; CD-P-2295..2302).

Targets ALL H/M/L code findings from:
1. AUDIT-CORE-R1G-1of6-neon.md:
   - H1 (roa/common/gate_rv.py, CD-M-13 / CD-N-47): authorize() and effective_scope() refuse value-raising acts
     when VersionStore.highest(route_id) > state.top.version (superseded scope) or when store is down/reset/invalid;
     exit acts remain unconditionally allowed (CD-N-46).
   - M1 (roa/common/policy_gates.py, OwnerActionClock): validate call_hash and go_call_hash with _CALL_HASH in
     start(), started_at(), and allow(); normalize to lowercase before store/lookup.
   - L1 (sanctions.py, policy_gates.py, gate_rv.py): strict \\Z / fullmatch in all four hash validators so trailing
     newlines are refused.
   - L2 (sanctions.py, policy_gates.py, gate_rv.py, oath.py): defensive type checks where trivially safe.
2. AUDIT-CORE-R1G-5of6-gpt.md:
   - R1G-H1 (roa/common/gate_rv.py, CD-N-47): two-enforcer shared VersionStore case (up-to-date enforcer commits
     v2 revoke or expired v2; lagging enforcer holding v1 must fail closed on value-raising acts while exits remain
     allowed on both).
   - R1G-M1 (roa/common/gate_rv.py, CD-P-2296 / CD-P-2297): cleared_one_key_ids accepts and matches ONLY exact
     canonical record hashes (0x + 64 lowercase hex digits), never unbound display record_id, across both open/widen
     and two-key-revoke complete_clear paths, preserving CD-P-2297 unknown-base hash recovery and preventing display
     ID aliasing.
   - R1G-M2 (roa/common/gate_rv.py, CD-P-2295 / CD-P-2299..2302): durable file-backed VersionStore & FenceStore
     outside backups (retaining one-key stops and spent hashes across restarts and gate-key rotation; fail-closed on
     down/corrupt store), explicit restore/reconcile gate before value-raising resumes, and head-to-fence /
     head-to-version / enforcer-fences-fresh binding on head.read().

Must-fail FIRST: every test_mustfail_* case fails on unmodified work-r1g/work; every test_control_* case passes on
both work-r1g/work and work-r1h/work. TEST DATA only; no network, no keys, no servers.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from roa.common import gate_rv as G
from roa.common import policy_gates as P
from roa.common import sanctions as S
from roa.registry import forms as F
from roa.registry import oath as O
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, Head, PublicRecords, make, opened, rec, scope, sign

HOUR = 3_600
VALID_HASH = "0x" + "ab" * 32
UPPER_HASH = "0x" + "AB" * 32
MIXED_HASH = "0x" + "aB" * 32
NL_HASH = "0x" + "aa" * 32 + "\n"
CONST_HEX = "cc" * 32
KEY_A_NEW = "pub-a-new"


class _OwnNodeListReader:
    own_node = True
    network = "testnet"

    def __init__(self, listed: set[str] | None = None) -> None:
        self._listed = set(listed or ())

    def is_listed(self, address: str, list_id: str) -> bool:
        return address in self._listed


def _sanctions_rule_doc(published_record: str = VALID_HASH) -> dict:
    return {
        "version": 1,
        "lists": ["list-a"],
        "read_when": "before_act",
        "match": "exact",
        "on_match": "refuse",
        "published_record": published_record,
    }


def _sanctions_gate() -> S.SanctionsGate:
    doc = _sanctions_rule_doc()
    rule = S.PublishedRule.load(doc, S.rule_sha256(doc))
    return S.SanctionsGate(rule, _OwnNodeListReader(), require_publication_read=False)


def _verify_sig(key: str, digest: str, sig: str) -> bool:
    return sig == f"sig|{key}|{digest}"


def _two_enforcers_at_v1():
    """Two enforcers holding the same open v1 and sharing one out-of-backup VersionStore."""
    public = PublicRecords()
    versions = G.VersionStore()
    pins = G.Pins(key_a=KEY_A, key_b=KEY_B)
    enforcer_1 = G.GateVerifier(
        pins=pins, verify=_verify_sig, versions=versions, head=Head(), public_records=public, clock=lambda: NOW,
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert enforcer_1.submit(v1).applied is True

    enforcer_2 = G.GateVerifier(
        pins=pins, verify=_verify_sig, versions=versions, head=Head(), public_records=public, clock=lambda: NOW,
    )
    enforcer_2._routes = copy.deepcopy(enforcer_1._routes)
    return enforcer_1, enforcer_2, versions, public


# ---------------------------------------------------------------------------
# H1 / GPT R1G-H1: Gate RV CD-N-47 — superseded scope & two-enforcer shared store
# ---------------------------------------------------------------------------


def test_mustfail_h1_two_enforcers_shared_store_two_key_revoke_freezes_lagging_enforcer():
    """Seat 5 GPT R1G-H1 reproduction: two enforcers hold open v1 and share a VersionStore; enforcer 1 accepts
    a valid v2 two-key revoke advancing the shared floor to 2. Both enforcers must refuse payment while exits
    stay allowed on both."""
    enforcer_1, enforcer_2, versions, _ = _two_enforcers_at_v1()
    v2_revoke = rec(2, "revoke", scope(acts=()))
    assert enforcer_1.submit(v2_revoke).applied is True
    assert versions.highest("R1") == 2

    # Up-to-date enforcer refuses payment
    assert enforcer_1.effective_scope("R1") is None
    assert enforcer_1.authorize("R1", "pay", amount=10).allow is False
    # Lagging enforcer holding v1 MUST ALSO refuse payment (was fail-open 'in scope' on work-r1g)
    assert enforcer_2.effective_scope("R1") is None
    assert enforcer_2.authorize("R1", "pay", amount=10).allow is False
    assert enforcer_2.authorize("R1", "hold").allow is False
    # Exit acts stay allowed on both enforcers
    for act in sorted(G.EXIT_ACTS):
        assert enforcer_1.authorize("R1", act).allow is True
        assert enforcer_2.authorize("R1", act).allow is True


def test_mustfail_h1_two_enforcers_shared_store_expired_v2_freezes_lagging_enforcer():
    """When enforcer 1 commits an expired v2 grant advancing the shared VersionStore to 2, neither enforcer
    may authorize on the superseded v1 grant (CD-N-47: never fall back to an earlier record)."""
    enforcer_1, enforcer_2, versions, public = _two_enforcers_at_v1()
    v2_expired = rec(2, "open", scope(expiry=NOW - 1))
    public.publish(v2_expired)
    assert enforcer_1.submit(v2_expired).applied is True
    assert versions.highest("R1") == 2

    assert enforcer_1.effective_scope("R1") is None
    assert enforcer_1.authorize("R1", "pay", amount=1).allow is False
    assert enforcer_2.effective_scope("R1") is None
    assert enforcer_2.authorize("R1", "pay", amount=1).allow is False


def test_mustfail_h1_enforcer_behind_narrower_v2_refuses_value_acts():
    """When VersionStore.highest(route_id) > state.top.version, this enforcer must refuse value-raising acts
    and return empty effective_scope."""
    gv, _ = opened()
    gv.versions.raise_to("R1", 2)
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False


@pytest.mark.parametrize("mode", ["ahead", "down", "reset", "negative"])
def test_mustfail_h1_effective_scope_fails_closed_on_store_mismatch_or_outage(mode):
    """effective_scope() itself consults VersionStore and returns None on ahead, down, reset, or negative store."""
    gv, _ = opened()
    if mode == "ahead":
        gv.versions.raise_to("R1", 2)
    elif mode == "down":
        gv.versions.down = True
    elif mode == "reset":
        gv.versions = G.VersionStore()
    elif mode == "negative":
        gv.versions = type("NegStore", (), {"highest": staticmethod(lambda route_id: -1)})()
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False


@pytest.mark.parametrize("act", sorted(G.EXIT_ACTS))
def test_control_h1_exit_acts_remain_allowed_when_superseded(act):
    """CD-N-46: exit acts remain unconditionally allowed even when enforcer is behind VersionStore."""
    gv, _ = opened()
    gv.versions.raise_to("R1", 2)
    assert gv.authorize("R1", act).allow is True


def test_control_h1_catching_up_with_v3_two_key_open_restores_authorization():
    """Once a higher valid two-key record (v3) is read back and applied, store and top match again."""
    gv, public = opened()
    gv.versions.raise_to("R1", 2)
    v3 = rec(3, "open", scope(limit=50))
    public.publish(v3)
    assert gv.submit(v3).applied is True
    assert gv.effective_scope("R1") is not None
    assert gv.authorize("R1", "pay", amount=25).allow is True


# ---------------------------------------------------------------------------
# GPT R1G-M1: Gate RV clears stops ONLY by exact canonical hash (CD-P-2296)
# ---------------------------------------------------------------------------


def test_mustfail_r1g_m1_widen_naming_display_id_cannot_clear_one_key_stop():
    """CD-P-2296: a two-key widen naming only an unbound display record_id (not the stop's canonical hash)
    must be refused and must NOT clear the active one-key stop."""
    gv, public = opened()
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="stop-display-id")
    assert gv.submit(stop).applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is False

    widen_by_id = rec(3, "widen", scope(limit=200), cleared=("stop-display-id",))
    public.publish(widen_by_id)
    assert gv.submit(widen_by_id).applied is False
    assert G.record_hash(stop) in gv.one_key_hashes("R1")
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_mustfail_r1g_m1_two_key_revoke_naming_display_id_is_refused():
    """CD-P-2296: a two-key revoke naming only a display record_id in cleared_one_key_ids must be refused."""
    gv, public = opened()
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="one-key-1")
    assert gv.submit(stop).applied is True
    revoke_by_id = rec(3, "revoke", scope(acts=()), cleared=("one-key-1",))
    public.publish(revoke_by_id)
    assert gv.submit(revoke_by_id).applied is False
    assert G.record_hash(stop) in gv.one_key_hashes("R1")


def test_mustfail_r1g_m1_cleared_list_rejects_uppercase_or_newline_hash():
    """cleared_one_key_ids must reject non-canonical uppercase or trailing-newline hashes."""
    gv, public = opened()
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="stop-1")
    assert gv.submit(stop).applied is True
    stop_hash = G.record_hash(stop)
    for bad in ("0x" + stop_hash[2:].upper(), stop_hash + "\n"):
        widen = rec(3, "widen", scope(limit=200), cleared=(bad,))
        assert G.record_problems(widen) != []
        public.publish(widen)
        assert gv.submit(widen).applied is False
    assert stop_hash in gv.one_key_hashes("R1")


def test_mustfail_r1g_m1_display_id_alias_collision_clears_only_exact_hash():
    """Two distinct one-key stops sharing the same display record_id: naming stop1's hash clears ONLY stop1
    and leaves stop2 intact; naming the shared display record_id is refused."""
    gv, public = opened()
    stop1 = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="shared-label")
    stop2 = rec(2, "narrow", scope(limit=40), keys=(KEY_B,), rid="shared-label")
    assert gv.submit(stop1).applied is True
    assert gv.submit(stop2).applied is True
    assert len(gv.one_key_hashes("R1")) == 2

    # Attempting to clear by shared display ID fails
    bad = rec(3, "widen", scope(limit=200), cleared=("shared-label",))
    public.publish(bad)
    assert gv.submit(bad).applied is False

    # Clearing by stop1's exact canonical hash clears ONLY stop1; stop2 still caps per_day at 40
    clear_one = rec(3, "widen", scope(limit=200), cleared=(G.record_hash(stop1),))
    public.publish(clear_one)
    assert gv.submit(clear_one).applied is True
    assert G.record_hash(stop1) not in gv.one_key_hashes("R1")
    assert G.record_hash(stop2) in gv.one_key_hashes("R1")
    assert gv.authorize("R1", "pay", amount=40).allow is True
    assert gv.authorize("R1", "pay", amount=41).allow is False


def test_control_r1g_m1_unknown_base_recovery_by_canonical_hash_preserved():
    """CD-P-2297: a one-key narrowing on an unknown base freezes the route until a higher two-key record
    clears it by its exact canonical hash."""
    gv, public = opened()
    unknown_base = rec(99, "open", scope(), rid="never-seen")
    stop = rec(2, "narrow", scope(limit=50), keys=(KEY_A,), base=unknown_base, rid="unk-stop")
    assert gv.submit(stop).applied is True
    assert gv.effective_scope("R1") is None
    clear = rec(3, "widen", scope(limit=200), cleared=(G.record_hash(stop),))
    public.publish(clear)
    assert gv.submit(clear).applied is True
    assert G.record_hash(stop) not in gv.one_key_hashes("R1")
    assert gv.authorize("R1", "pay", amount=150).allow is True


# ---------------------------------------------------------------------------
# GPT R1G-M2: Durable VersionStore/FenceStore, reconcile gate, head binding
# ---------------------------------------------------------------------------


class _R1jBoundHead(Head):
    """Committed head supplying required R1j enforcer-set bindings and commit_one_key."""

    def __init__(self) -> None:
        super().__init__()
        self.rv: dict[str, int] = {}
        self.fh: dict[str, list[str]] = {}
        self.stops: list[G.Record] = []

    def read(self) -> dict:
        d = super().read()
        d["route_versions"] = dict(self.rv)
        d["fence_hashes"] = {k: list(v) for k, v in self.fh.items()}
        d["enforcer_fences_fresh"] = True
        return d

    def one_key_records(self, route_id: str | None = None) -> list[G.Record]:
        return [s for s in self.stops if route_id is None or s.route_id == route_id]

    def commit_one_key(self, record: G.Record) -> None:
        digest = G.record_hash(record)
        hashes = self.fh.setdefault(record.route_id, [])
        if digest not in hashes:
            hashes.append(digest)
        if all(G.record_hash(s) != digest for s in self.stops):
            self.stops.append(record)


def test_mustfail_r1g_m2_durable_fence_and_version_store_survive_restart_and_rotation(tmp_path):
    """CD-P-2295 / CD-P-2302: file-backed VersionStore and FenceStore persist stops, spent hashes, and version
    floor across restarts and gate-key rotation; a retired key's previously admitted stop still applies."""
    assert hasattr(G, "FenceStore"), "FenceStore missing from roa.common.gate_rv"
    v_path = tmp_path / "versions.json"
    f_path = tmp_path / "fence.json"
    public = PublicRecords()
    public.complete = True
    public.published[("R1", 0)] = {"source": "own_node", "route_id": "R1", "version": 0}
    head = _R1jBoundHead()
    head.rv["R1"] = 0
    head.fh["R1"] = []
    versions1 = G.VersionStore.init(v_path)
    fence1 = G.FenceStore.init(f_path)
    pins1 = G.Pins(key_a=KEY_A, key_b=KEY_B)
    gv1 = G.GateVerifier(
        pins=pins1, verify=_verify_sig, versions=versions1, head=head,
        public_records=public, clock=lambda: NOW, fence_store=fence1,
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv1.submit(v1).applied is True
    head.rv["R1"] = 1
    head.fh["R1"] = []

    # Admit a one-key stop by KEY_A (version floor stays 1; FenceStore persists the stop)
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="persist-stop")
    assert gv1.submit(stop).applied is True
    stop_hash = G.record_hash(stop)
    assert gv1.authorize("R1", "pay", amount=1).allow is False

    # Restart with rotated KEY_A -> KEY_A_NEW (old KEY_A in pins.retired_a as historical verify-only per CD-P-2302 / R1H-L3)
    gv1.close()
    versions2 = G.VersionStore(path=v_path)
    fence2 = G.FenceStore(path=f_path)
    assert versions2.highest("R1") == 1
    pins2 = G.Pins(key_a=KEY_A_NEW, key_b=KEY_B, retired_a=frozenset({KEY_A}))
    gv2 = G.GateVerifier(
        pins=pins2, verify=_verify_sig, versions=versions2, head=head,
        public_records=public, clock=lambda: NOW, fence_store=fence2, require_reconcile=True,
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    # Persisted stop loaded immediately; not reconciled yet -> value acts refused, exits allowed
    assert stop_hash in gv2.one_key_hashes("R1")
    v2 = rec(2, "open", scope(limit=200), keys=(KEY_A_NEW, KEY_B))
    public.publish(v2)
    assert gv2.submit(v2).applied is True
    head.rv["R1"] = 2
    # Before reconcile: even 'hold' (in narrowed scope) is refused; exit acts remain allowed
    assert gv2.effective_scope("R1") is None
    assert gv2.authorize("R1", "hold").allow is False
    assert gv2.authorize("R1", "leave").allow is True

    # Reconcile completes and logs applied stop hashes
    assert gv2.reconcile("R1").applied is True
    assert gv2.reconcile_log and stop_hash in gv2.reconcile_log[-1]["applied_hashes"]

    # After reconcile: persisted stop from rotated KEY_A STILL blocks 'pay' on v2, while 'hold' is allowed
    assert gv2.authorize("R1", "pay", amount=1).allow is False
    assert gv2.authorize("R1", "hold").allow is True

    # Now v3 explicitly clears stop_hash by canonical hash -> spent hash persists across next restart
    v3 = rec(3, "widen", scope(limit=200), keys=(KEY_A_NEW, KEY_B), cleared=(stop_hash,))
    public.publish(v3)
    assert gv2.submit(v3).applied is True
    head.rv["R1"] = 3
    assert gv2.authorize("R1", "pay", amount=150).allow is True

    # Restart #3: spent stop_hash cannot be replayed
    gv2.close()
    gv3 = G.GateVerifier(
        pins=pins2, verify=_verify_sig, versions=G.VersionStore(path=v_path), head=head,
        public_records=public, clock=lambda: NOW, fence_store=G.FenceStore(path=f_path),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert gv3.submit(stop).applied is False


def test_mustfail_r1g_m2_fence_store_down_or_corrupt_fails_closed_exits_open(tmp_path):
    """CD-P-2299: an unreadable or corrupted local FenceStore freezes value-raising acts while exit acts stay open."""
    assert hasattr(G, "FenceStore"), "FenceStore missing from roa.common.gate_rv"
    f_path = tmp_path / "fence.json"
    fence = G.FenceStore.init(f_path)
    public = PublicRecords()
    public.complete = True
    public.published[("R1", 0)] = {"source": "own_node", "route_id": "R1", "version": 0}
    head = _R1jBoundHead()
    head.rv["R1"] = 0
    head.fh["R1"] = []
    gv = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify_sig, versions=G.VersionStore(),
        head=head, public_records=public, clock=lambda: NOW, fence_store=fence,
        enforcer_set=("e1",), enforcer_id="e1",
        allow_raw_published_index=True, known_routes=("R1",),
    )
    v1 = rec(1, "open", scope())
    public.publish(v1)
    assert gv.submit(v1).applied is True
    head.rv["R1"] = 1
    head.fh["R1"] = []
    assert gv.reconcile("R1").applied is True
    assert gv.authorize("R1", "pay", amount=10).allow is True

    # Fence store outage -> fail closed on value acts, open on exits
    fence.down = True
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=10).allow is False
    assert gv.authorize("R1", "leave").allow is True

    # Corrupt fence file on disk -> fresh enforcer fails closed
    gv.close()
    f_path.write_text("{corrupt-json", encoding="utf-8")
    gv_corrupt = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify_sig, versions=G.VersionStore(),
        head=head, public_records=public, clock=lambda: NOW, fence_store=G.FenceStore(path=f_path),
        enforcer_set=("e1",), enforcer_id="e1", allow_raw_published_index=True,
    )
    assert gv_corrupt.effective_scope("R1") is None
    assert gv_corrupt.authorize("R1", "pay", amount=10).allow is False
    assert gv_corrupt.authorize("R1", "leave").allow is True


def test_mustfail_r1g_m2_head_fence_binding_and_reconcile_pulls_missing_stop():
    """CD-P-2300 / CD-P-2301: when committed head names a one-key stop hash this enforcer has not applied
    (or reports enforcer_fences_fresh=False), authorization fails closed until reconcile() applies it."""
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="head-stop")
    stop_hash = G.record_hash(stop)

    class _BoundHead:
        def __init__(self) -> None:
            self.fences_fresh = True
            self.published: list[G.Record] = []

        def read(self) -> dict:
            return {
                "committed_at": NOW - 5.0,
                "proven": True,
                "fence_hashes": {"R1": [stop_hash]},
                "enforcer_fences_fresh": self.fences_fresh,
            }

        def one_key_records(self, route_id: str | None = None) -> list[G.Record]:
            return [stop]

        def commit_one_key(self, record: G.Record) -> None:
            self.published.append(record)

    head = _BoundHead()
    gv, _ = opened(head=head)

    # Enforcer has NOT applied stop_hash yet -> MUST fail closed
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=10).allow is False
    assert gv.authorize("R1", "hold").allow is False
    assert gv.authorize("R1", "leave").allow is True

    # Reconcile pulls the missing stop from the head, applies it, and logs its hash
    assert hasattr(gv, "reconcile"), "GateVerifier.reconcile missing"
    assert gv.reconcile("R1").applied is True
    assert stop_hash in gv.one_key_hashes("R1")
    # Now 'hold' is allowed, 'pay' is blocked by the reconciled stop
    assert gv.authorize("R1", "hold").allow is True
    assert gv.authorize("R1", "pay", amount=10).allow is False

    # If another enforcer's fence statement at head goes stale -> fail closed
    head.fences_fresh = False
    assert gv.authorize("R1", "hold").allow is False
    assert gv.authorize("R1", "leave").allow is True


# ---------------------------------------------------------------------------
# M1: OwnerActionClock validates _CALL_HASH and normalizes to lowercase
# ---------------------------------------------------------------------------


def test_mustfail_m1_uppercase_call_hash_cannot_bypass_existing_clock():
    """Starting a clock with lowercase hash and calling allow()/start() with uppercase/mixed-case hash
    must hit the existing clock and refuse a backdated publication time."""
    clock = P.OwnerActionClock()
    assert clock.start(VALID_HASH, published_at=100 * HOUR) is True
    assert clock.start(UPPER_HASH, published_at=0) is False
    assert clock.start(MIXED_HASH, published_at=0) is False
    assert clock.started_at(UPPER_HASH) == 100 * HOUR
    assert clock.started_at(MIXED_HASH) == 100 * HOUR
    dec = clock.allow(
        record_published_at=0,
        now=49 * HOUR,
        go_issued_at=48 * HOUR,
        go_id="go-upper-bypass",
        go_call_hash=UPPER_HASH,
        call_hash=UPPER_HASH,
    )
    assert dec.allow is False


def test_mustfail_m1_uppercase_start_then_lowercase_allow_refuses_backdate():
    """Starting with uppercase hash and calling allow() with lowercase hash also hits the same clock."""
    clock = P.OwnerActionClock()
    assert clock.start(UPPER_HASH, published_at=100 * HOUR) is True
    assert clock.start(VALID_HASH, published_at=0) is False
    assert clock.started_at(VALID_HASH) == 100 * HOUR
    dec = clock.allow(
        record_published_at=0,
        now=49 * HOUR,
        go_issued_at=48 * HOUR,
        go_id="go-lower-bypass",
        go_call_hash=VALID_HASH,
        call_hash=VALID_HASH,
    )
    assert dec.allow is False


def test_mustfail_m1_allow_sets_normalized_clock_for_later_case_flipped_call():
    """An allow() call that implicitly starts a clock must also normalize its key so a later case-flipped
    start() or allow() cannot establish a second clock."""
    clock = P.OwnerActionClock()
    ok = clock.allow(
        record_published_at=10 * HOUR,
        now=59 * HOUR,
        go_issued_at=58 * HOUR,
        go_id="go-first",
        go_call_hash=VALID_HASH,
        call_hash=VALID_HASH,
    )
    assert ok.allow is True
    assert clock.start(UPPER_HASH, published_at=0) is False
    bad = clock.allow(
        record_published_at=0,
        now=59 * HOUR,
        go_issued_at=58 * HOUR,
        go_id="go-second",
        go_call_hash=UPPER_HASH,
        call_hash=UPPER_HASH,
    )
    assert bad.allow is False


@pytest.mark.parametrize(
    "bad_hash",
    ["not-a-hash", "0x1234", "0x" + "gg" * 32, "0x" + "aa" * 31, "0x" + "aa" * 33, "aa" * 32],
)
def test_mustfail_m1_allow_refuses_malformed_call_hash(bad_hash):
    """OwnerActionClock.allow() must validate call_hash with _CALL_HASH."""
    clock = P.OwnerActionClock()
    dec = clock.allow(
        record_published_at=0,
        now=49 * HOUR,
        go_issued_at=48 * HOUR,
        go_id="go-bad-hash",
        go_call_hash=bad_hash,
        call_hash=bad_hash,
    )
    assert dec.allow is False


def test_control_m1_owner_clock_allows_valid_hash_after_48h_and_blocks_go_reuse():
    clock = P.OwnerActionClock()
    assert clock.start(VALID_HASH, published_at=10 * HOUR) is True
    assert clock.started_at(VALID_HASH) == 10 * HOUR
    assert clock.allow(
        record_published_at=10 * HOUR,
        now=59 * HOUR,
        go_issued_at=58 * HOUR,
        go_id="go-valid-1",
        go_call_hash=VALID_HASH,
        call_hash=VALID_HASH,
    ).allow is True
    assert clock.allow(
        record_published_at=10 * HOUR,
        now=60 * HOUR,
        go_issued_at=58 * HOUR,
        go_id="go-valid-1",
        go_call_hash=VALID_HASH,
        call_hash=VALID_HASH,
    ).allow is False


# ---------------------------------------------------------------------------
# L1: Strict \Z / fullmatch in all four hash validators (refuse trailing \n)
# ---------------------------------------------------------------------------


def test_mustfail_l1_sanctions_published_rule_refuses_trailing_newline():
    doc = _sanctions_rule_doc(published_record=NL_HASH)
    with pytest.raises(S.SanctionsRefused):
        S.PublishedRule.load(doc, S.rule_sha256(doc))


def test_mustfail_l1_sanctions_declaration_and_ban_refuse_trailing_newline():
    store = S.DeclarationStore()
    with pytest.raises(S.SanctionsRefused):
        store.record(NL_HASH, "buyer", VALID_HASH)
    with pytest.raises(S.SanctionsRefused):
        store.record(VALID_HASH, "buyer", NL_HASH)
    with pytest.raises(S.SanctionsRefused):
        S.record_ban("addr-1", human_decision_ref=NL_HASH, decided_by_human=True)


def test_mustfail_l1_policy_gates_free_tier_refuses_trailing_newline():
    dec = P.free_tier_allowed(terms_record_sha256=NL_HASH, terms_now_sha256=NL_HASH, charging=False)
    assert dec.allow is False


def test_mustfail_l1_policy_gates_owner_clock_refuses_trailing_newline():
    clock = P.OwnerActionClock()
    with pytest.raises(P.PolicyRefused):
        clock.start(NL_HASH, published_at=0)
    dec = clock.allow(
        record_published_at=0,
        now=49 * HOUR,
        go_issued_at=48 * HOUR,
        go_id="go-nl",
        go_call_hash=NL_HASH,
        call_hash=NL_HASH,
    )
    assert dec.allow is False


def test_mustfail_l1_gate_rv_base_hash_refuses_trailing_newline():
    base = rec(1, "open", scope())
    bad = replace(rec(2, "narrow", scope(limit=50), keys=(KEY_A,), base=base), base_hash=NL_HASH)
    assert G.record_problems(bad) != []
    gv, _ = opened()
    assert gv.submit(bad).applied is False


# ---------------------------------------------------------------------------
# L2: Defensive type checks where trivially safe (domain refusal, no raw crash)
# ---------------------------------------------------------------------------


def test_mustfail_l2_sanctions_unhashable_role_and_none_gate_fail_closed():
    store = S.DeclarationStore()
    with pytest.raises(S.SanctionsRefused):
        store.record(VALID_HASH, ["buyer"], VALID_HASH)
    assert store.has(VALID_HASH, ["buyer"]) is False
    rail = S.Rail("rail-f", real_value=True)
    gate = _sanctions_gate()
    assert S.entry_check(gate, store, user_ref=VALID_HASH, role=["buyer"], rail=rail, address="addr-1").allow is False
    store.record(VALID_HASH, "buyer", VALID_HASH)
    assert S.entry_check(None, store, user_ref=VALID_HASH, role="buyer", rail=rail, address="addr-1").allow is False


def test_mustfail_l2_policy_gates_unhashable_inputs_fail_closed():
    assert P.legal_round_non_blocking("sn57_own_gamma", ["own_fees_services"]) is False
    assert P.slice_spend_allowed(
        ceiling_usd=100, realised_take_usd=180, spend_usd=10, source=["take"]
    ).allow is False
    assert P.OwnerActionClock().started_at([VALID_HASH]) is None


@pytest.mark.parametrize("bad_go_id", ["   ", "\t\n", " go-1", "go-1 "])
def test_mustfail_l2_owner_clock_refuses_blank_or_padded_go_id(bad_go_id):
    clock = P.OwnerActionClock()
    dec = clock.allow(
        record_published_at=0,
        now=49 * HOUR,
        go_issued_at=48 * HOUR,
        go_id=bad_go_id,
        go_call_hash=VALID_HASH,
        call_hash=VALID_HASH,
    )
    assert dec.allow is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"route_id": ["R1"], "act": "pay"},
        {"route_id": "R1", "act": ["pay"]},
        {"route_id": "R1", "act": "pay", "key_class": ["user_signer"]},
        {"route_id": "R1", "act": "pay", "receiver": ["buyer"]},
        {"route_id": "R1", "act": "pay", "amount": 1, "limit_name": ["per_day"]},
    ],
)
def test_mustfail_l2_gate_rv_authorize_unhashable_args_fail_closed(kwargs):
    gv, _ = opened()
    assert gv.authorize(**kwargs).allow is False


def test_mustfail_l2_gate_rv_effective_scope_and_record_problems_unhashable_fail_closed():
    gv, _ = opened()
    assert gv.effective_scope(["R1"]) is None
    bad_kind = replace(rec(1, "open", scope()), kind=["open"])
    assert G.record_problems(bad_kind) != []


@pytest.mark.parametrize("bad_testnet", [1, 0, "true", None, []])
def test_mustfail_l2_oath_text_non_bool_testnet_raises_form_error(bad_testnet):
    with pytest.raises(F.FormError):
        O.oath_text(CONST_HEX, testnet=bad_testnet)
    with pytest.raises(F.FormError):
        O.oath_hash(CONST_HEX, testnet=bad_testnet)
    with pytest.raises(F.FormError):
        O.oath_commitment_info(CONST_HEX, testnet=bad_testnet)


def test_control_l1_l2_valid_inputs_still_succeed():
    # Oath text valid booleans
    assert O.oath_text(CONST_HEX, testnet=True).startswith(F.TESTNET_OATH_LABEL)
    assert len(O.oath_text(CONST_HEX, testnet=False).splitlines()) == 6
    # Sanctions valid flow
    store = S.DeclarationStore()
    store.record(VALID_HASH, "buyer", VALID_HASH)
    assert store.has(VALID_HASH, "buyer") is True
    rail = S.Rail("rail-f", real_value=True)
    assert S.entry_check(_sanctions_gate(), store, user_ref=VALID_HASH, role="buyer", rail=rail, address="a1").allow is True
    assert S.record_ban("a1", human_decision_ref=VALID_HASH, decided_by_human=True).address == "a1"
    # Policy gates valid flow
    assert P.free_tier_allowed(terms_record_sha256=VALID_HASH, terms_now_sha256=VALID_HASH, charging=False).allow is True
    assert P.legal_round_non_blocking("sn57_own_gamma", "own_fees_services") is True
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=180, spend_usd=10, source="take").allow is True
    # Gate RV valid flow
    gv, _ = opened()
    assert gv.authorize("R1", "pay", amount=10, key_class="user_signer", receiver="buyer").allow is True
