"""Core build round 1, module R1-C: the Gate RV record verifier (roa.common.gate_rv).

The verifier holds no private key: it checks signatures with an injected verify function against two pinned public
keys. Must-fail first (the module does not exist on the pinned base; the must-fail copy carries a non-passing stub).
All keys and signatures are TEST DATA (labels, not keys); no network.
"""

from __future__ import annotations

import pytest

from roa.common import gate_rv as G

KEY_A, KEY_B, SPARE_A, SPARE_B = "pub-a", "pub-b", "pub-a2", "pub-b2"
OPERATOR = "pub-operator"
NOW = 1_000_000.0


def sign(key, record):
    return (key, "sig|" + key + "|" + G.record_hash(record))


def verify(key, message_hash, signature):
    return signature == "sig|" + key + "|" + message_hash


class Head:
    def __init__(self, age=5.0, proven=True, fail=False):
        self.age, self.proven, self.fail = age, proven, fail

    def read(self):
        if self.fail:
            raise RuntimeError("head store down")
        return {"committed_at": NOW - self.age, "proven": self.proven}


class PublicRecords:
    def __init__(self, source="own_node"):
        self.source = source
        self.published = {}

    def publish(self, record):
        self.published[(record.route_id, record.version)] = {
            "hash": G.record_hash(record), "route_id": record.route_id, "version": record.version,
            "expiry": record.expiry, "source": self.source}

    def read(self, route_id, version):
        return self.published.get((route_id, version))


def scope(acts=("hold", "pay"), limit=100, expiry=NOW + 86_400, routes=("R1",), key_classes=("user_signer",),
          receivers=("buyer",)):
    return G.Scope(routes=frozenset(routes), acts=frozenset(acts), key_classes=frozenset(key_classes),
                   receivers=frozenset(receivers), limits=(("per_day", limit),), expiry=expiry)


SLOTS = {KEY_A: "A", SPARE_A: "A", KEY_B: "B", SPARE_B: "B"}


def rec(version, kind, sc, *, keys=(KEY_A, KEY_B), route="R1", finding="f1", ruling="r1", cleared=(), rid=None,
        base=None):
    """Fix round 1c (CD-P-2296): a narrow, and a revoke signed by one key, carry the label of the slot that signs
    (the first key's) in their signed bytes, and their base (version and hash): the record given as base=, by
    default the first open record of opened() (version 1, scope())."""
    extra = {}
    one_key = kind == "narrow" or (kind == "revoke" and len(keys) == 1)
    if one_key:
        extra["signer_slot"] = SLOTS.get(keys[0], "A") if keys else "A"
        base = base if base is not None else rec(1, "open", scope(), route=route)
        extra.update(base_version=base.version, base_hash=G.record_hash(base))
    record = G.Record(record_id=rid or f"rec-{version}", route_id=route, version=version, kind=kind, scope=sc,
                      issued_at=NOW - 10, expiry=sc.expiry, finding_hash=finding, ruling_id=ruling,
                      cleared_one_key_ids=tuple(cleared), **extra)
    return record.with_signatures(tuple(sign(k, record) for k in keys))


def make(pins=None, head=None, public=None, forbidden=(OPERATOR,)):
    pins = pins or G.Pins(key_a=KEY_A, key_b=KEY_B, spare_a=SPARE_A, spare_b=SPARE_B)
    return G.GateVerifier(pins=pins, verify=verify, versions=G.VersionStore(), head=head or Head(),
                          public_records=public or PublicRecords(), forbidden_keys=frozenset(forbidden),
                          clock=lambda: NOW)


def opened(public=None, **kw):
    public = public or PublicRecords()
    gv = make(public=public, **kw)
    first = rec(1, "open", scope())
    public.publish(first)
    assert gv.submit(first).applied is True
    return gv, public


# -- open / widen needs both gate keys + public-record readback ---------------------------------


def test_two_key_open_after_readback_is_accepted():
    gv, _ = opened()
    assert gv.effective_scope("R1").acts == frozenset({"hold", "pay"})
    assert gv.authorize("R1", "pay", amount=50).allow is True


@pytest.mark.parametrize("keys", [(KEY_A,), (KEY_B,), (KEY_A, KEY_A), (KEY_A, SPARE_A), (KEY_A, OPERATOR),
                                  (KEY_B, SPARE_B)])
def test_open_without_two_distinct_gate_keys_is_refused(keys):
    public = PublicRecords()
    gv = make(public=public)
    record = rec(1, "open", scope(), keys=keys)
    public.publish(record)
    assert gv.submit(record).applied is False
    assert gv.effective_scope("R1") is None


def test_a_retired_or_unconfirmed_pin_does_not_count():
    for pins in (G.Pins(key_a=KEY_A, key_b=KEY_B, retired=frozenset({KEY_B})),
                 G.Pins(key_a=KEY_A, key_b=KEY_B, unconfirmed=frozenset({KEY_A}))):
        public = PublicRecords()
        gv = make(pins=pins, public=public)
        record = rec(1, "open", scope())
        public.publish(record)
        assert gv.submit(record).applied is False


def test_a_build_with_fewer_than_two_distinct_pins_refuses_every_open():
    public = PublicRecords()
    gv = make(pins=G.Pins(key_a=KEY_A, key_b=KEY_A), public=public)
    record = rec(1, "open", scope(), keys=(KEY_A,))
    public.publish(record)
    assert gv.submit(record).applied is False


def test_pinning_an_operator_key_is_refused():
    with pytest.raises(G.GateRefused):
        make(pins=G.Pins(key_a=OPERATOR, key_b=KEY_B))


def test_open_before_readback_is_refused():
    gv = make()
    assert gv.submit(rec(1, "open", scope())).applied is False


def test_open_read_from_a_repo_copy_is_refused():
    public = PublicRecords(source="repo_copy")
    gv = make(public=public)
    record = rec(1, "open", scope())
    public.publish(record)
    assert gv.submit(record).applied is False


def test_widen_needs_both_keys_and_readback():
    gv, public = opened()
    wider = rec(2, "widen", scope(limit=200))
    assert gv.submit(wider).applied is False  # not read back yet
    public.publish(wider)
    assert gv.submit(wider).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 200


# -- widening is measured, not labelled ---------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"sc": scope(acts=("hold", "pay", "release"))},
    {"sc": scope(limit=101)},
    {"sc": scope(expiry=NOW + 90_000)},
    {"sc": scope(receivers=("buyer", "seller"))},
    {"finding": "f2"},
    {"ruling": "r2"},
])
def test_a_one_key_narrow_that_widens_is_refused(change):
    gv, _ = opened()
    sc = change.get("sc", scope())
    record = rec(2, "narrow", sc, keys=(KEY_A,), finding=change.get("finding", "f1"), ruling=change.get("ruling", "r1"))
    assert gv.submit(record).applied is False
    assert gv.effective_scope("R1") == scope()


# -- hosted keys and route K never open ---------------------------------------------------------


@pytest.mark.parametrize("sc,route", [
    (scope(key_classes=("hosted_mainnet_work_key",)), "R1"),
    (scope(key_classes=("hosted_spend_key",)), "R1"),
    (scope(routes=("K",)), "K"),
])
def test_hosted_keys_and_route_k_are_refused_in_every_state(sc, route):
    public = PublicRecords()
    gv = make(public=public)
    record = rec(1, "open", sc, route=route)
    public.publish(record)
    assert gv.submit(record).applied is False


# -- one-key revoke / narrow, offline -----------------------------------------------------------


@pytest.mark.parametrize("key", [KEY_A, KEY_B])
def test_one_key_revoke_by_either_key_takes_effect_at_once(key):
    gv, _ = opened(head=Head(fail=True))
    out = gv.submit(rec(2, "revoke", scope(acts=()), keys=(key,)))
    assert out.applied is True
    assert gv.authorize("R1", "pay", amount=1).allow is False


@pytest.mark.parametrize("key", [KEY_A, KEY_B])
def test_one_key_narrow_needs_no_public_record(key):
    gv, _ = opened()
    out = gv.submit(rec(2, "narrow", scope(acts=("hold",), limit=50), keys=(key,)))
    assert out.applied is True
    assert gv.effective_scope("R1").acts == frozenset({"hold"})


def test_two_one_key_records_intersect_in_either_order():
    """Two one-key cuts, by A and by B, give the same scope in either order (each measured against the scope in effect,
    as the design says: a cut that would raise a field above the scope in effect is a widening and is refused)."""
    results = []
    first, second = scope(acts=("hold",), limit=60), scope(acts=("hold",), limit=40)
    for keys in ((KEY_A, KEY_B), (KEY_B, KEY_A)):
        gv, _ = opened()
        assert gv.submit(rec(2, "narrow", first, keys=(keys[0],))).applied is True
        assert gv.submit(rec(3, "narrow", second, keys=(keys[1],))).applied is True
        results.append(gv.effective_scope("R1"))
    assert results[0] == results[1]
    assert results[0].acts == frozenset({"hold"}) and dict(results[0].limits)["per_day"] == 40


def test_a_one_key_cut_above_the_scope_in_effect_is_a_widening():
    # fix round 1b (review H2; CD-P-2297 "against the record's own base and nothing else", applied "as a removal
    # only"): a cut measured against its base is accepted; it never raises the limit already cut to 40
    gv, _ = opened()
    assert gv.submit(rec(2, "narrow", scope(limit=40), keys=(KEY_A,))).applied is True
    assert gv.submit(rec(3, "narrow", scope(acts=("hold",), limit=100), keys=(KEY_B,))).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 40
    assert gv.effective_scope("R1").acts == frozenset({"hold"})


# -- versions, expiry, head ------------------------------------------------------------------------


def test_a_replayed_older_version_is_refused():
    gv, public = opened()
    # fix round 1b (review H2; CD-N-47 / CD-P-2296: a one-key record "is never refused only because a higher
    # version has been seen"): accepted, and nothing comes back (the lower limit stands)
    gv.submit(rec(5, "narrow", scope(limit=80), keys=(KEY_A,)))
    old = rec(3, "narrow", scope(limit=90), keys=(KEY_A,))
    assert gv.submit(old).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 80
    stale = rec(1, "open", scope(limit=500))  # a replay of an older TWO-key record stays refused
    public.publish(stale)
    assert gv.submit(stale).applied is False


def test_an_expired_highest_record_gives_an_empty_scope_never_an_older_one():
    gv, public = opened()
    short = rec(2, "narrow", scope(expiry=NOW - 1), keys=(KEY_A,))
    gv.submit(short)
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "hold").allow is False


@pytest.mark.parametrize("head", [Head(age=61), Head(fail=True), Head(proven=False)])
def test_a_stale_or_missing_head_refuses_value_raising_acts(head):
    gv, _ = opened(head=head)
    assert gv.authorize("R1", "pay", amount=1).allow is False


@pytest.mark.parametrize("act", sorted(G.EXIT_ACTS))
@pytest.mark.parametrize("state", ["missing", "revoked", "stale", "store_down", "expired"])
def test_every_exit_act_succeeds_in_every_state(act, state):
    if state == "missing":
        gv = make(head=Head(fail=True))
    else:
        head = Head(age=500) if state == "stale" else Head(fail=state == "store_down")
        gv, _ = opened(head=head)
        if state == "revoked":
            gv.submit(rec(2, "revoke", scope(acts=()), keys=(KEY_B,)))
        if state == "expired":
            gv.submit(rec(2, "narrow", scope(expiry=NOW - 1), keys=(KEY_A,)))
        if state == "store_down":
            gv.versions.down = True
    assert gv.authorize("R1", act).allow is True
    assert set(G.EXIT_ACTS) == {"leave", "export", "destroy", "unlink", "cap_to_zero", "delete_account"}


# -- two-key revoke that clears one-key records ----------------------------------------------------


def test_two_key_revoke_stops_at_once_and_clears_only_after_readback():
    gv, public = opened()
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="one-key-1")
    gv.submit(stop)
    stop_hash = G.record_hash(stop)
    revoke = rec(3, "revoke", scope(acts=()), cleared=(stop_hash,))
    out = gv.submit(revoke)
    assert out.applied is True and out.pending_clear == (stop_hash,)
    assert gv.authorize("R1", "hold").allow is False
    assert "one-key-1" in gv.one_key_ids("R1")
    assert gv.complete_clear("R1", 3) is False  # not read back yet
    public.publish(revoke)
    assert gv.complete_clear("R1", 3) is True
    assert "one-key-1" not in gv.one_key_ids("R1")
