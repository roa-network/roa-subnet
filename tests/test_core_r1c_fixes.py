"""Core build fix round 1c: the findings of the two r1b re-reviews.

Must-fail first: every test marked below fails on the r1b code (work-r1b/work) and passes here; the readable /
benign controls pass on both. All keys, signatures and addresses are TEST DATA (labels); no network, no chain.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from roa.common import gate_rv as G
from roa.common import plancall as P

KEY_A, KEY_B, SPARE_A, SPARE_B = "pub-a", "pub-b", "pub-a2", "pub-b2"
NOW = 1_000_000.0
SLOT = {KEY_A: "A", SPARE_A: "A", KEY_B: "B", SPARE_B: "B"}


def _sign(key, record):
    return (key, "sig|" + key + "|" + G.record_hash(record))


def _verify(key, message_hash, signature):
    return signature == "sig|" + key + "|" + message_hash


class _Head:
    def read(self):
        return {"committed_at": NOW - 5, "proven": True}


class _Public:
    def __init__(self):
        self.published = {}

    def publish(self, record):
        self.published[(record.route_id, record.version)] = {
            "hash": G.record_hash(record), "route_id": record.route_id, "version": record.version,
            "expiry": record.expiry, "source": "own_node"}

    def read(self, route_id, version):
        return self.published.get((route_id, version))


def _scope(acts=("hold", "pay"), limit=100, routes=("R1",), key_classes=("user_signer",), receivers=("buyer",),
           expiry=NOW + 86_400):
    return G.Scope(routes=frozenset(routes), acts=frozenset(acts), key_classes=frozenset(key_classes),
                   receivers=frozenset(receivers), limits=(("per_day", limit),), expiry=expiry)


def _rec(version, kind, sc, *, keys=(KEY_A, KEY_B), rid=None, cleared=(), base=None, slot="auto"):
    fields = dict(record_id=rid or f"rec-{version}", route_id="R1", version=version, kind=kind, scope=sc,
                  issued_at=NOW - 10, expiry=sc.expiry, finding_hash="f1", ruling_id="r1",
                  cleared_one_key_ids=tuple(cleared))
    if base is not None:
        fields.update(base_version=base.version, base_hash=G.record_hash(base))
    if slot == "auto":
        slot = SLOT[keys[0]] if (kind == "narrow" or (kind == "revoke" and len(keys) == 1)) else None
    if slot is not None and "signer_slot" in G.Record.__dataclass_fields__:  # r1b has no slot field
        fields["signer_slot"] = slot
    record = G.Record(**fields)
    return record.with_signatures(tuple(_sign(k, record) for k in keys))


def _gv(public):
    return G.GateVerifier(pins=G.Pins(key_a=KEY_A, key_b=KEY_B, spare_a=SPARE_A, spare_b=SPARE_B), verify=_verify,
                          versions=G.VersionStore(), head=_Head(), public_records=public,
                          forbidden_keys=frozenset({"pub-operator"}), clock=lambda: NOW)


def _opened():
    public = _Public()
    gv = _gv(public)
    first = _rec(1, "open", _scope())
    public.publish(first)
    assert gv.submit(first).applied is True
    return gv, public, first


# == Neon R1B-H1: a two-key record labelled narrow never falls into the widening path =====================


@pytest.mark.parametrize("change", [
    dict(key_classes=("user_signer", "hosted_mainnet_work_key")),
    dict(key_classes=("user_signer", "hosted_spend_key")),
    dict(routes=("R1", "K")),
])
def test_mustfail_a_two_key_narrow_never_opens_a_forbidden_key_class_or_route_k(change):
    gv, public, first = _opened()
    wide = _rec(2, "narrow", _scope(**change), base=first)
    public.publish(wide)
    assert gv.submit(wide).applied is False
    for kc in ("hosted_mainnet_work_key", "hosted_spend_key"):
        assert gv.authorize("R1", "pay", amount=1, key_class=kc).allow is False


def test_mustfail_a_two_key_narrow_that_widens_is_refused_not_measured_as_a_widening():
    gv, public, first = _opened()
    wide = _rec(2, "narrow", _scope(limit=500), base=first)
    public.publish(wide)
    assert gv.submit(wide).applied is False
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 100


def test_control_a_real_two_key_widen_still_opens():
    gv, public, _ = _opened()
    wider = _rec(2, "widen", _scope(limit=500))
    public.publish(wider)
    assert gv.submit(wider).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 500


# == Neon R1B-M2: a committed two-key revoke shown again: accepted, nothing changes (CD-P-2126) ============


def test_mustfail_a_committed_two_key_revoke_shown_again_changes_nothing():
    gv, public, _ = _opened()
    revoke = _rec(2, "revoke", _scope(acts=()))
    public.publish(revoke)
    assert gv.submit(revoke).applied is True
    again = gv.submit(revoke)
    assert again.applied is True
    assert gv.one_key_hashes("R1") == set()
    reopen = _rec(3, "open", _scope())
    public.publish(reopen)
    assert gv.submit(reopen).applied is True
    assert gv.effective_scope("R1") is not None


# == Kimi R1B-M1: the one-key narrow carries its signed base (version + hash) and its signer slot ==========


def test_mustfail_a_one_key_narrow_without_its_base_is_refused():
    gv, _, _ = _opened()
    bare = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,))
    assert gv.submit(bare).applied is False
    assert G.record_problems(bare)


def test_mustfail_a_one_key_record_without_its_signer_slot_is_refused():
    gv, _, first = _opened()
    assert gv.submit(_rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first, slot=None)).applied is False
    assert gv.submit(_rec(2, "revoke", _scope(acts=()), keys=(KEY_A,), slot=None)).applied is False


def test_mustfail_the_signer_slot_must_be_the_slot_that_signed():
    gv, _, first = _opened()
    assert gv.submit(_rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first, slot="B")).applied is False
    assert gv.submit(_rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first, slot="C")).applied is False


def test_mustfail_the_signer_slot_and_base_are_in_the_signed_bytes():
    _, _, first = _opened()
    a = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first, slot="A")
    assert G.record_hash(a) != G.record_hash(replace(a, signer_slot="B"))
    assert G.record_hash(a) != G.record_hash(replace(a, base_hash="0x" + "11" * 32))


def test_control_two_enforcers_at_different_versions_judge_one_narrow_against_its_signed_base():
    # enforcer 1 holds v1 only; enforcer 2 holds v1 then a wider v2. A narrow signed on base v1 (limit 100 -> 90)
    # is a strict removal against v1 on both; it is never re-measured against v2 (limit 500) on enforcer 2.
    gv1, _, first = _opened()
    gv2, public2, _ = _opened()
    wider = _rec(2, "widen", _scope(limit=500))
    public2.publish(wider)
    assert gv2.submit(wider).applied is True
    cut = _rec(9, "narrow", _scope(limit=90), keys=(KEY_A,), base=first)
    assert gv1.submit(cut).applied is True and gv2.submit(cut).applied is True
    assert dict(gv1.effective_scope("R1").limits)["per_day"] == 90
    assert dict(gv2.effective_scope("R1").limits)["per_day"] == 90
    # a "narrow" of limit 400 against v2 (500) would be a removal there, but its signed base is v1 (100): refused
    raise_on_v1 = _rec(9, "narrow", _scope(limit=400), keys=(KEY_A,), base=first, rid="raise")
    assert gv1.submit(raise_on_v1).applied is False and gv2.submit(raise_on_v1).applied is False


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_control_two_signed_narrows_on_one_base_commute_on_a_second_enforcer(order):
    gv, _, first = _opened()
    cuts = [_rec(2, "narrow", _scope(acts=("hold",)), keys=(KEY_A,), base=first, rid="a"),
            _rec(2, "narrow", _scope(limit=40), keys=(KEY_B,), base=first, rid="b")]
    for i in order:
        assert gv.submit(cuts[i]).applied is True
    sc = gv.effective_scope("R1")
    assert sc.acts == frozenset({"hold"}) and dict(sc.limits)["per_day"] == 40


def test_control_a_narrow_naming_an_unknown_base_leaves_the_route_not_proved():
    gv, _, first = _opened()
    ghost = replace(first, record_id="ghost", version=7)
    cut = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=ghost)
    assert gv.submit(cut).applied is True
    assert gv.effective_scope("R1") is None


# == FOC-1 (Kimi R1B-H1 / Neon R1B-H2): opaque or unreadable call representations fail CLOSED ============


class _RaisingFunction:
    module = "Commitments"

    @property
    def function(self):
        raise RuntimeError("unreadable")

    params = {"netuid": 1}


class _RaisingParams:
    module = "SubtensorModule"
    function = "set_weights"

    @property
    def params(self):
        raise RuntimeError("unreadable")


OPAQUE_TOP = [
    b"\x2d\x05\x01", bytearray(b"\x2d\x05\x01"), memoryview(b"\x2d\x05\x01"), "0x2d0501", "2d0501",
    SimpleNamespace(call_index="0x2d05", call_args={}),
    SimpleNamespace(value=b"\x2d\x05\x01"),
    SimpleNamespace(params={"a": 1}),
    SimpleNamespace(module="Commitments"),  # no function, no arguments
    _RaisingFunction(),
    _RaisingParams(),
    {"call_index": "0x2d05", "call_args": {}},
    {"params": {"a": 1}},
    object(),
]


@pytest.mark.parametrize("call", OPAQUE_TOP, ids=lambda c: type(c).__name__)
def test_mustfail_an_opaque_or_unreadable_top_level_call_object_is_refused(call):
    assert P.call_object_problems(call), call


@pytest.mark.parametrize("calls", [
    [b"\x2d\x05\x01"], ["0x2d0501"], [memoryview(b"\x2d\x05\x01")],
    [SimpleNamespace(call_index="0x2d05", call_args={})], [SimpleNamespace(value=b"\x2d\x05\x01")],
    [SimpleNamespace(params={"a": 1})], [{"call_index": "0x2d05"}], [{"params": {}}], [_RaisingFunction()],
    (b"\x2d\x05\x01",),
])
def test_mustfail_a_batch_of_opaque_calls_is_refused(calls):
    for fn in ("batch", "batch_all", "force_batch"):
        assert P.forbidden_call_problems("Utility", fn, {"calls": calls})


@pytest.mark.parametrize("on", [True, False])
def test_mustfail_an_opaque_inner_call_beside_the_switch_flag_is_refused_on_and_off(on):
    assert P.forbidden_call_problems("Utility", "batch", {"calls": [b"\x2d\x05\x01"], "enabled": on})
    assert P.call_object_problems(SimpleNamespace(call_index="0x2d05", call_args={"enabled": on}))


def test_mustfail_the_chain_guard_refuses_opaque_call_objects():
    from roa.common import chain as C

    for call in (b"\x2d\x05\x01", SimpleNamespace(value=b"\x2d\x05\x01"), SimpleNamespace(params={})):
        with pytest.raises(P.ForbiddenOwnerCall):
            C.refuse_forbidden_call_object(call)


@pytest.mark.parametrize("on", [True, False])
def test_control_the_switch_by_name_is_refused_on_and_off(on):
    call = SimpleNamespace(module="Commitments", function="set_commit_burn_enabled", params={"enabled": on})
    assert P.call_object_problems(call)


def test_control_readable_calls_with_benign_byte_arguments_stay_allowed():
    weights = SimpleNamespace(module="SubtensorModule", function="set_weights",
                              params={"netuid": 1, "dests": [1], "weights": [65535], "version_key": 0})
    commit = SimpleNamespace(module="SubtensorModule", function="commit_timelocked_mechanism_weights",
                             params={"netuid": 1, "mecid": 0, "commit": b"\x01\x02\x03", "reveal_round": 6,
                                     "commit_reveal_version": 4})
    sdk_style = SimpleNamespace(call_module={"name": "Commitments"}, call_function={"name": "set_commitment"},
                                call_args={"netuid": 1, "info": {"fields": [{"Sha256": b"\x01" * 32}]}})
    for call in (weights, commit, sdk_style):
        assert P.call_object_problems(call) == [], call
    assert P.forbidden_call_problems("Utility", "batch", {"calls": [
        {"call_module": "SubtensorModule", "call_function": "set_weights", "call_args": {"netuid": 1}}]}) == []
    assert P.forbidden_call_problems("SubtensorModule", "commit_timelocked_mechanism_weights",
                                     {"netuid": 1, "commit": b"\x01\x02\x03"}) == []


# -- the r1c spec matrix (F1-F5): more opaque, incomplete and unreadable shapes ----------------------------------


class _Raise:
    """A call object whose named attribute raises; every other call field is readable."""

    def __init__(self, failing, exc=RuntimeError):
        self._failing, self._exc = failing, exc

    def __getattribute__(self, name):
        if name.startswith("_"):
            return object.__getattribute__(self, name)
        if name == object.__getattribute__(self, "_failing"):
            raise object.__getattribute__(self, "_exc")("unreadable")
        return {"module": "SubtensorModule", "function": "set_weights", "params": {"netuid": 1}}.get(name) \
            if name in ("module", "function", "params") else object.__getattribute__(self, name)


class _GetattrRaises:
    def __getattr__(self, name):
        raise ValueError("no")


class _HostileStr:
    module, function, params = "SubtensorModule", "set_weights", {"netuid": 1}
    data = b"\x2d\x05\x01"

    def __str__(self):
        raise RuntimeError("str")

    __repr__ = __str__


class _BadMapping(dict):
    def keys(self):
        raise RuntimeError("keys")

    def get(self, *a):
        raise RuntimeError("get")


def _selfref():
    m = {"call_module": "Utility", "call_function": "batch", "call_args": {}}
    m["call"] = m
    return m


def _deep(n=20):
    inner = {"module": "SubtensorModule", "function": "set_weights", "params": {}}
    for _ in range(n):
        inner = {"module": "Sudo", "function": "sudo", "params": {}, "call": inner}
    return inner


SPEC_UNREADABLE = [
    b"", SimpleNamespace(args={}), SimpleNamespace(value={}),
    SimpleNamespace(module="Commitments", function="set_commitment"),  # no argument container
    {"module": "Commitments", "function": "set_commitment"},
    {"module": 123, "function": "set_commitment", "params": {}},
    SimpleNamespace(module="Commitments", function=123, params={}),
    SimpleNamespace(pallet="Commitments", call_name="set_commitment", value={}),
    None, 0, True, "not-a-call", iter(()), {"x": 1}.items(), {"x": 1}.values(),
    _Raise("module"), _Raise("function"), _Raise("params"), _Raise("call_module"), _Raise("call_function"),
    _Raise("args"), _Raise("call_args"), _Raise("data"), _Raise("call_data"),
    SimpleNamespace(module=lambda: "Commitments", function="set_commitment", params={}),
    SimpleNamespace(module="Commitments", function="set_commitment", params=lambda: {}),
    _GetattrRaises(), _HostileStr(), _BadMapping(module="A", function="b", params={}),
    SimpleNamespace(module="Sudo", function="sudo", params={}, call_data=b"\x2d\x05\x01"),
    SimpleNamespace(module="Sudo", function="sudo", params={}, data=b"\x2d\x05\x01"),
    SimpleNamespace(module="Sudo", function="sudo", params={}, call=None),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": None}),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": 0}),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": "not-a-call"}),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": {"params": {}}}),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": {"module": "C", "function": "s"}}),
    SimpleNamespace(module="Sudo", function="sudo", params={"call": _Raise("function")}),
    SimpleNamespace(module="Unknown", function="opaque", params={"call": b"\x2d\x05\x01"}),
    SimpleNamespace(module="Utility", function="if_else", params={"main": {"module": "S", "function": "f",
                                                                         "params": {}}, "fallback": b"\x2d\x05"}),
    {"module": "Utility", "function": "batch", "params": {"Calls": [b"\x2d\x05\x01"]}},
    {"module": "Utility", "function": "batch", "params": {"CALL": "0x2d0501"}},
    {"module": "Utility", "function": "batch", "params": {"calls": [
        {"module": "SubtensorModule", "function": "set_weights", "params": {}}, b"\x2d\x05\x01"]}},
    _selfref(), _deep(),
]


@pytest.mark.parametrize("call", SPEC_UNREADABLE, ids=lambda c: type(c).__name__)
def test_mustfail_spec_unreadable_shapes_are_refused_without_a_raw_exception(call):
    from roa.common import chain as C

    assert P.call_object_problems(call)
    with pytest.raises(P.ForbiddenOwnerCall):
        C.refuse_forbidden_call_object(call)
    assert P.forbidden_call_problems("Utility", "batch", {"calls": [call]})


def test_mustfail_the_sdk_call_bytes_object_is_refused_at_the_generic_boundary():
    try:
        from bittensor._transport.contract import CallBytes
    except Exception:  # pragma: no cover - the pinned SDK carries it
        pytest.skip("CallBytes not in this SDK")
    try:
        raw = CallBytes(data=b"\x2d\x05\x01", spec_version=497)
    except TypeError:
        raw = CallBytes(b"\x2d\x05\x01", 497)
    assert P.call_object_problems(raw)


@pytest.mark.parametrize("on", [True, False])
def test_control_forbidden_calls_through_readable_shapes_stay_refused(on):
    gen = SimpleNamespace(module="AdminUtils", function="sudo_set_commit_burn_enabled",
                          params={"netuid": 57, "enabled": on})
    dec = {"call_module": "AdminUtils", "call_function": "sudo_set_commit_burn_enabled",
           "call_args": [{"name": "netuid", "value": 615}, {"name": "enabled", "value": on}]}
    store = SimpleNamespace(module="System", function="set_storage", params={
        "items": [[P.COMMIT_BURN_STORAGE_PREFIX + b"\x00" * 8, b"\x01" if on else b"\x00"]]})
    hidden = SimpleNamespace(module="Commitments", function="set_commitment", params={
        "netuid": 615, "info": {"fields": [{"Raw": P.COMMIT_BURN_STORAGE_PREFIX.hex()}]}})
    for call in (gen, dec, store, hidden,
                 SimpleNamespace(module="Sudo", function="sudo", params={"call": gen}),
                 SimpleNamespace(module="Utility", function="batch", params={"calls": [dec]}),
                 SimpleNamespace(module="Utility", function="if_else", params={"main": dec, "fallback": gen}),
                 SimpleNamespace(module="Utility", function="with_weight", params={"call": gen, "weight": 0})):
        assert P.call_object_problems(call), call


def test_control_valid_generated_and_decoded_calls_and_wrappers_stay_allowed():
    commit = SimpleNamespace(module="Commitments", function="set_commitment",
                             params={"netuid": 615, "info": {"fields": []}})
    decoded = {"call_module": "Commitments", "call_function": "set_commitment",
               "call_args": [{"name": "netuid", "value": 615}, {"name": "info", "value": {"fields": []}}]}
    for call in (commit, decoded, SimpleNamespace(module="Utility", function="batch", params={"calls": [commit]}),
                 SimpleNamespace(module="Sudo", function="sudo", params={"call": commit}),
                 SimpleNamespace(module="System", function="remark", params={}),
                 SimpleNamespace(module="Utility", function="x", params={"callback": b"\x2d\x05\x01"})):
        assert P.call_object_problems(call) == [], call


def test_mustfail_compose_is_never_reached_for_an_unreadable_call():
    from roa.common import chain as C

    composed = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "sentinel")
    for call in (b"\x2d\x05\x01", SimpleNamespace(params={}), _Raise("function")):
        with pytest.raises(P.ForbiddenOwnerCall):
            backend._compose_checked(call)
    assert composed == []
    good = SimpleNamespace(module="Commitments", function="set_commitment", params={"netuid": 615, "info": {}})
    assert backend._compose_checked(good) == "sentinel" and composed == [good]


# -- the r1c spec matrix (B1-B3): the signed base pair and the slot label -----------------------------------------


@pytest.mark.parametrize("kind,sc", [("revoke", _scope(acts=())), ("narrow", _scope(limit=50))])
@pytest.mark.parametrize("mutation", [
    dict(base_version=None, base_hash=None), dict(base_hash=None), dict(base_version=None),
    dict(base_version=True), dict(base_version=1.0), dict(base_version="1"), dict(base_version=0),
    dict(base_version=-1), dict(base_hash=""), dict(base_hash="abc"), dict(base_hash="ab" * 32),
    dict(base_hash="0X" + "AB" * 32), dict(base_hash="0x" + "ab" * 31), dict(base_hash="0x" + "ab" * 33),
    dict(base_hash=b"\xab" * 32), dict(base_version=2), dict(signer_slot="a"), dict(signer_slot=""),
    dict(signer_slot="AB"),
])
def test_mustfail_a_malformed_or_contradictory_one_key_record_is_refused_even_resigned(kind, sc, mutation):
    gv, _, first = _opened()
    good = _rec(2, kind, sc, keys=(KEY_A,), base=first)
    if "signer_slot" not in G.Record.__dataclass_fields__:
        mutation = {k: v for k, v in mutation.items() if k != "signer_slot"}
        if not mutation:
            pytest.fail("r1b has no signer slot field")
    bad = replace(good, signatures=(), **mutation)
    try:
        bad = bad.with_signatures((_sign(KEY_A, bad),))
    except (TypeError, ValueError):
        pass
    before = set(gv.one_key_hashes("R1"))
    if kind == "revoke" and mutation.get("base_version") == 2 and len(mutation) == 1:
        # a well-formed pair that names no record this enforcer holds: an unknown base; a revocation applies as it
        # stands (CD-P-2297), never matched to v1 by its hash alone
        assert gv.submit(bad).applied is True and gv.effective_scope("R1") is None
        return
    # fix round 1d (R1C-L3): a narrow naming the known v1 hash with version 2 is contradictory: refused below
    assert gv.submit(bad).applied is False
    assert set(gv.one_key_hashes("R1")) == before


@pytest.mark.parametrize("seq", ["v1-v2-narrow", "v1-narrow-v2"])
def test_mustfail_a_narrow_bound_to_v1_keeps_its_cut_in_both_delivery_orders(seq):
    gv, public, first = _opened()
    v2 = _rec(2, "widen", _scope(limit=200))
    public.publish(v2)
    cut = _rec(5, "narrow", _scope(limit=40), keys=(KEY_A,), base=first)
    order = [v2, cut] if seq == "v1-v2-narrow" else [cut, v2]
    for record in order:
        assert gv.submit(record).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 40
    bare = replace(cut, base_version=None, base_hash=None, signatures=())
    bare = bare.with_signatures((_sign(KEY_A, bare),))
    assert gv.submit(bare).applied is False  # never measured against the current top (v2)


def test_mustfail_a_fresh_enforcer_holding_only_v2_never_takes_v2_as_the_base_of_a_v1_narrow():
    gv1, _, first = _opened()
    public = _Public()
    gv = _gv(public)
    v2 = _rec(2, "open", _scope(limit=200))
    public.publish(v2)
    assert gv.submit(v2).applied is True
    cut = _rec(5, "narrow", _scope(limit=40), keys=(KEY_A,), base=first)
    assert gv.submit(cut).applied is True
    assert gv.effective_scope("R1") is None and gv.authorize("R1", "pay", amount=1).allow is False
    clear = _rec(3, "widen", _scope(limit=200), cleared=(G.record_hash(cut),))
    public.publish(clear)
    assert gv.submit(clear).applied is True and dict(gv.effective_scope("R1").limits)["per_day"] == 200


@pytest.mark.parametrize("key,slot,ok", [(KEY_A, "A", True), (KEY_B, "B", True), (SPARE_A, "A", True),
                                         (SPARE_B, "B", True), (KEY_A, "B", False), (KEY_B, "A", False),
                                         (SPARE_A, "B", False), (SPARE_B, "A", False)])
def test_mustfail_the_slot_label_must_match_the_pinned_slot_of_the_signing_key(key, slot, ok):
    gv, _, first = _opened()
    assert gv.submit(_rec(2, "narrow", _scope(limit=50), keys=(key,), base=first, slot=slot)).applied is ok


def test_mustfail_an_a_signature_relabelled_as_b_never_verifies():
    gv, _, first = _opened()
    a = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first, slot="A")
    (_, sig), = a.signatures
    relabelled = replace(a, signer_slot="B", signatures=((KEY_B, sig),))
    assert gv.submit(relabelled).applied is False
    swapped = replace(a, signatures=((KEY_B, sig),))
    assert gv.submit(swapped).applied is False


def test_control_a_bound_revoke_on_an_unknown_base_stops_offline():
    public = _Public()
    gv = _gv(public)
    _, _, first = _opened()
    gv.versions.down = True
    assert gv.submit(_rec(1, "revoke", _scope(acts=()), keys=(KEY_B,), base=first)).applied is True
    assert gv.effective_scope("R1") is None


# == Neon R1B-M1: Registry.oath_testnet survives to_dict / from_dict ======================================


def _docs():
    from core_helpers import DOCS
    return DOCS


def test_mustfail_the_registry_testnet_oath_flag_is_saved_and_loaded(tmp_path):
    from roa.registry.store import Registry, RegistryError

    reg = Registry(netuid=615, documents=_docs(), constitution_in_force_from=date(2026, 11, 1), oath_testnet=True)
    assert reg.to_dict()["oath_testnet"] is True
    assert Registry.from_dict(reg.to_dict()).oath_testnet is True
    path = str(tmp_path / "reg.json")
    reg.save(path)
    assert Registry.load(path).oath_testnet is True
    historical = Registry(netuid=7, documents=_docs(), constitution_in_force_from=date(2026, 11, 1))
    assert "oath_testnet" not in historical.to_dict()  # historical files stay byte-identical
    assert Registry.from_dict(historical.to_dict()).oath_testnet is False
    for bad in ("yes", 1, None, "false"):
        with pytest.raises(RegistryError):
            Registry.from_dict(dict(reg.to_dict(), oath_testnet=bad))
    with pytest.raises(RegistryError):  # a testnet Oath flag on another subnet
        Registry.from_dict(dict(historical.to_dict(), oath_testnet=True))


def test_mustfail_a_saved_registry_is_loaded_only_with_the_form_its_network_selects(tmp_path):
    from roa.registry.store import Registry, RegistryError

    kw = dict(documents=_docs(), constitution_in_force_from=date(2026, 11, 1))
    path = str(tmp_path / "reg.json")
    Registry.for_network("test", netuid=615, **kw).save(path)
    assert Registry.load_for_network(path, "test").oath_testnet is True
    with pytest.raises(RegistryError):  # a saved testnet form never turns a mainnet registry testnet
        Registry.load_for_network(path, "finney")
    data = json.loads(Path(path).read_text())
    del data["oath_testnet"]  # a lost flag never turns a 615 registry historical
    Path(path).write_text(json.dumps(data))
    with pytest.raises(RegistryError):
        Registry.load_for_network(path, "test")


# == Kimi R1B-M3: the testnet Oath is selected by the real admission path, from the network ===============


def test_mustfail_the_registry_selects_the_oath_from_the_network():
    from roa.registry.store import Registry

    kw = dict(documents=_docs(), constitution_in_force_from=date(2026, 11, 1))
    assert Registry.for_network("test", netuid=615, **kw).oath_testnet is True
    assert Registry.for_network("local", netuid=615, **kw).oath_testnet is False
    assert Registry.for_network("finney", netuid=57, **kw).oath_testnet is False
    for network, netuid in (("", 615), (None, 615), ("testnet ", 615), ("custom", 615), (1, 615),
                            ("test", 7), ("test", None), ("test", True), ("finney", None)):
        with pytest.raises(Exception):
            Registry.for_network(network, netuid=netuid, **kw)
    with pytest.raises(Exception):  # the caller never picks the form
        Registry.for_network("test", netuid=615, oath_testnet=False, **kw)


# a world on the test network's subnet 615 (fake chain, throwaway keys, in memory)

TN = 615


def _tn_world():
    from roa.common.fakechain import FakeChain
    from roa.registry.store import Registry

    chain = FakeChain(netuid=TN)
    reg = Registry.for_network("test", netuid=TN, documents=_docs(), constitution_in_force_from=date(2026, 11, 1))
    return chain, reg


def _tn_signed(text, key, form, uid, chain, trailer=()):
    from core_helpers import T0_TEXT
    from roa.registry import forms as F
    block = F.sign_text(text, key, form=form, netuid=TN, uid=uid, block=chain.block, time=T0_TEXT)
    return F.SignedForm(text=text, signatures=(block,), trailer=tuple(trailer))


def _tn_commit(chain, key, info):
    from roa.common.chain import ACTION_SET_COMMITMENT
    from roa.common.testing import test_permit as permit_for
    chain.send_commitment(netuid=TN, info=info, signer=key, permit=permit_for(chain, ACTION_SET_COMMITMENT))


def _tn_f01a(chain, key, uid):
    from roa.registry import forms as F
    d = _docs()
    text = F.build_f01a(netuid=TN, hotkey=key.ss58_address, uid=uid, operator_pseudonym="Operator One",
                        model_family="test-family", agent_card="https://agent.example/card.json",
                        constitution_version=d.constitution.version, constitution_sha256=d.constitution.sha256,
                        oath_block=chain.block, oath_position=0)
    return _tn_signed(text, key, F.F01A, uid, chain)


def _tn_f03(chain, key, uid):
    from roa.registry import forms as F
    d = _docs()
    text = F.build_f03(netuid=TN, hotkey=key.ss58_address, declaration=d.declaration, constitution=d.constitution,
                       laws=d.laws, incentive=d.incentive)
    return _tn_signed(text, key, F.F03, uid, chain)


def _tn_apply(chain, reg, uid, *, f02_text, info):
    from core_helpers import T0
    from roa.common.testing import throwaway_keypair
    from roa.registry import forms as F
    from roa.registry.store import Application
    key = throwaway_keypair("sr25519")
    chain.register(uid, key.ss58_address)
    if info is not None:
        _tn_commit(chain, key, info)
    f02 = _tn_signed(f02_text, key, F.F02, uid, chain, trailer=(F.oath_record_line(chain.block, 0),))
    app = Application(f02=f02, f01a=_tn_f01a(chain, key, uid), f03=_tn_f03(chain, key, uid), operator_id=f"op-{uid}",
                      operator_forms_on_file=True, proof_of_agent_passed=True)
    return key, reg.apply(app, chain=chain, now=T0)


def test_mustfail_a_testnet_615_admission_commits_generates_verifies_saves_and_renews_the_testnet_oath(tmp_path):
    from core_helpers import T0
    from roa.registry import forms as F
    from roa.registry import oath as O
    from roa.registry.oath import OATH_WINDOW_AFTER
    from roa.registry.store import Registry

    chain, reg = _tn_world()
    h = _docs().constitution.sha256
    info = reg.oath_commitment_info()
    assert info == O.oath_commitment_info(h, testnet=True) != O.oath_commitment_info(h)
    text = reg.f02_text()
    assert text == F.build_f02(h, testnet=True) and F.TESTNET_OATH_LABEL in text
    assert F.OBSOLETE_RANK_PHRASE not in " ".join(text.lower().split())
    key, decision = _tn_apply(chain, reg, 3, f02_text=text, info=info)
    assert decision.accepted, decision
    citizen = reg.by_hotkey(key.ss58_address)
    first_block = citizen.oath_block
    # save and reload for the network, then renew through the reloaded registry with a NEW testnet Oath
    path = str(tmp_path / "reg.json")
    reg.save(path)
    again = Registry.load_for_network(path, "test")
    chain.advance(OATH_WINDOW_AFTER + 2)
    _tn_commit(chain, key, again.oath_commitment_info())
    f02b = _tn_signed(again.f02_text(), key, F.F02, 3, chain, trailer=(F.oath_record_line(chain.block, 0),))
    renewed = again.renew_oath(f02b, _tn_f03(chain, key, 3), chain=chain, now=T0 + timedelta(days=1))
    assert renewed.oath_block == chain.block > first_block
    # a historical renewal on the same registry is refused and changes nothing
    chain.advance(OATH_WINDOW_AFTER + 2)
    _tn_commit(chain, key, O.oath_commitment_info(h))
    old = _tn_signed(F.build_f02(h), key, F.F02, 3, chain, trailer=(F.oath_record_line(chain.block, 0),))
    with pytest.raises(Exception):
        again.renew_oath(old, _tn_f03(chain, key, 3), chain=chain, now=T0 + timedelta(days=2))
    assert again.by_hotkey(key.ss58_address).oath_block == renewed.oath_block


@pytest.mark.parametrize("case", ["historical-form-testnet-commit", "testnet-form-historical-commit",
                                  "historical-both", "rank-line-appended", "no-label", "no-commitment",
                                  "other-constitution"])
def test_mustfail_a_wrong_oath_form_or_commitment_is_refused_on_615(case):
    from roa.registry import forms as F
    from roa.registry import oath as O

    chain, reg = _tn_world()
    h = _docs().constitution.sha256
    text, info = reg.f02_text(), reg.oath_commitment_info()
    other = "0x" + "ab" * 32 if h.startswith("0x") else "ab" * 32
    if case == "historical-form-testnet-commit":
        text = F.build_f02(h)
    elif case == "testnet-form-historical-commit":
        info = O.oath_commitment_info(h)
    elif case == "historical-both":
        text, info = F.build_f02(h), O.oath_commitment_info(h)
    elif case == "rank-line-appended":
        text = text + "\nThe Lowest-Ranked citizen may lose it."
    elif case == "no-label":
        text = text.replace(F.TESTNET_OATH_LABEL, "Oath:")
    elif case == "no-commitment":
        info = None
    elif case == "other-constitution":
        text, info = F.build_f02(other, testnet=True), O.oath_commitment_info(other, testnet=True)
    key, decision = _tn_apply(chain, reg, 3, f02_text=text, info=info)
    assert not decision.accepted
    assert reg.by_hotkey(key.ss58_address) is None or not reg.by_hotkey(key.ss58_address).is_active


def test_control_the_historical_registry_path_is_unchanged():
    import core_helpers as CH

    chain, registry = CH.new_world()
    _, decision = CH.admit(chain, registry, 3)
    assert decision.accepted and registry.oath_testnet is False


def test_mustfail_the_demo_admission_takes_its_oath_from_the_registry():
    from roa.cli import demo

    src = Path(demo.__file__).read_text()
    assert "Registry.for_network(" in src
    assert "self.registry.oath_commitment_info()" in src and "self.registry.f02_text()" in src


# == Kimi R1B-M2: the real non-local sender has a network-bound own-node sanctions gate ===================


def _h(label):
    import hashlib
    return "0x" + hashlib.sha256(label.encode()).hexdigest()


RULE_DOC = {"version": 1, "lists": ["test-list-a"], "read_when": "before each check", "match": "exact",
            "on_match": "refuse", "published_record": _h("published rule record (test)")}


class _Reader:
    def __init__(self, network="test", own_node=True, publish=True, listed=()):
        self.network, self.own_node, self.publish, self.listed = network, own_node, publish, set(listed)

    def is_listed(self, address, list_id):
        return address in self.listed

    def read_published(self, record):
        from roa.common import sanctions as S
        if not self.publish:
            raise RuntimeError("not on the public record")
        return {"source": "own_node", "record": record, "rule_sha256": S.rule_sha256(RULE_DOC)}


def _rule_files(tmp_path, doc=RULE_DOC):
    from roa.common import sanctions as S
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "sanctions-rule.json").write_text(json.dumps({"rule": doc, "published_sha256": S.rule_sha256(doc)}))
    return SimpleNamespace(network="test", data_dir=str(data))


def test_mustfail_the_sender_gate_is_built_network_bound_with_publication_readback(tmp_path):
    from roa.economy import nullweights as N

    config = _rule_files(tmp_path)
    chain = SimpleNamespace(sanctions_reader=lambda network: _Reader(network="test"))
    gate = N.sanctions_gate_for(config, chain)
    assert gate.check_hotkeys(["5-addr-ok"]).allow is True
    assert gate.rule.publication_read is True


@pytest.mark.parametrize("case", ["no-file", "no-reader", "wrong-network", "readback-refused", "not-own-node",
                                  "bad-hash"])
def test_mustfail_the_sender_gate_refuses_every_broken_setup(tmp_path, case):
    from roa.economy import nullweights as N

    config = _rule_files(tmp_path)
    reader = _Reader()
    if case == "no-file":
        (Path(config.data_dir) / "sanctions-rule.json").unlink()
    if case == "wrong-network":
        reader = _Reader(network="finney")
    if case == "readback-refused":
        reader = _Reader(publish=False)
    if case == "not-own-node":
        reader = _Reader(own_node=False)
    if case == "bad-hash":
        (Path(config.data_dir) / "sanctions-rule.json").write_text(
            json.dumps({"rule": RULE_DOC, "published_sha256": "0x" + "00" * 32}))
    chain = SimpleNamespace() if case == "no-reader" else SimpleNamespace(sanctions_reader=lambda network: reader)
    gate = N.sanctions_gate_for(config, chain)
    assert gate.check_hotkeys(["5-addr-ok"]).allow is False


def test_mustfail_the_local_chain_needs_no_sanctions_gate(tmp_path):
    from roa.economy import nullweights as N

    assert N.sanctions_gate_for(SimpleNamespace(network="local", data_dir=str(tmp_path)), SimpleNamespace()) is None


def test_mustfail_the_validator_command_hands_the_sender_its_sanctions_gate():
    from roa.economy import __main__ as EM

    src = Path(EM.__file__).read_text()
    assert "sanctions_gate=N.sanctions_gate_for(config, chain)" in src


def test_mustfail_a_gate_bound_to_a_non_local_network_needs_the_publication_readback():
    from roa.common import sanctions as S

    rule = S.PublishedRule.load(RULE_DOC, S.rule_sha256(RULE_DOC))
    assert S.SanctionsGate(rule, _Reader(), network="test").check_address("a").allow is False
    assert S.SanctionsGate(rule.verify_publication(_Reader()), _Reader(), network="test").check_address("a").allow


# -- the real validator command on the test network (in-memory fake chain, throwaway keys; no network) ----------


def _cli_net(tmp_path, monkeypatch, *, reader=None, rule=True, publish_doc=RULE_DOC):
    from test_eco_demo_cli import Net
    from roa.common import sanctions as S

    net = Net(tmp_path, network="test")
    events = []
    if rule:
        data = Path(net.raw["data_dir"])
        data.mkdir(parents=True, exist_ok=True)
        (data / S.RULE_FILE_NAME).write_text(json.dumps({"rule": publish_doc,
                                                         "published_sha256": S.rule_sha256(publish_doc)}))
    if reader is not None:
        real_is_listed = reader.is_listed

        def is_listed(address, list_id):
            events.append("check")
            return real_is_listed(address, list_id)

        reader.is_listed = is_listed
        net.chain.sanctions_reader = lambda network: reader
    for name in ("plan_raw_weights", "send_raw_weights"):
        real = getattr(net.chain, name)

        def spy(*a, _real=real, _name=name, **k):
            events.append(_name)
            return _real(*a, **k)

        setattr(net.chain, name, spy)
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    return net, events


def _cli_live(net, tmp_path):
    from test_eco_demo_cli import run
    return run(net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key")), chain_factory=net.factory)


def _no_side_effects(net, tmp_path, events):
    assert net.chain.weight_calls == []
    assert "plan_raw_weights" not in events and "send_raw_weights" not in events
    assert not (tmp_path / "data" / "evidence" / "evidence-2026-11-16.json").exists()


def test_mustfail_the_test_network_validator_sends_after_the_gate_checks_every_paid_key(tmp_path, monkeypatch):
    from roa.economy.__main__ import EXIT_OK

    net, events = _cli_net(tmp_path, monkeypatch, reader=_Reader(network="test"))
    code, out, err = _cli_live(net, tmp_path)
    assert code == EXIT_OK, (out, err)
    assert len(net.chain.weight_calls) == 1
    first_plan = events.index("plan_raw_weights") if "plan_raw_weights" in events else events.index("send_raw_weights")
    assert "check" in events[:first_plan]  # the gate ran before anything was planned or sent


@pytest.mark.parametrize("case", ["no-rule", "no-reader", "wrong-network", "readback-refused", "not-own-node",
                                  "listed-key", "ambiguous-answer"])
def test_mustfail_the_test_network_validator_refuses_before_planning(tmp_path, monkeypatch, case):
    from roa.economy.__main__ import EXIT_REFUSED

    reader = {"no-reader": None, "wrong-network": _Reader(network="finney"),
              "readback-refused": _Reader(publish=False), "not-own-node": _Reader(own_node=1)}.get(case, _Reader())
    if case == "ambiguous-answer":
        reader.is_listed = lambda address, list_id: None
    net, events = _cli_net(tmp_path, monkeypatch, reader=reader, rule=case != "no-rule")
    if case == "listed-key":
        reader.listed = {m.hotkey for m in net.world.members}
    code, out, err = _cli_live(net, tmp_path)
    assert code == EXIT_REFUSED, (out, err)
    assert "sanctions" in (out + err).lower()
    _no_side_effects(net, tmp_path, events)


# == Neon R1B-L1 / Kimi R1B-L2: the pipeline itself gives the burn row on a no-miner epoch ================


def test_the_pipeline_run_epoch_gives_the_burn_row_on_a_no_miner_epoch():
    from _eco_util import NETUID, make_world
    from roa.common.testing import throwaway_keypair
    from roa.economy import nullweights as N
    from roa.economy import pipeline as PL

    world = make_world(names=("ann",))
    registered = {0: throwaway_keypair().ss58_address, 99: throwaway_keypair().ss58_address}
    base = dict(netuid=NETUID, day="2026-12-01", version_key=1, params=world.params, members=world.members,
                registered=registered, jobs=world.market.settled_jobs(), standing={}, treasury_uid=None, burn_uid=99,
                miner_row_usd_micro=0, snapshot_block=5000)
    result = PL.run_epoch(PL.EpochInputs(**base))
    assert tuple(result.row.vector.uids) == (99,) and tuple(result.row.vector.units) == (65535,)
    with pytest.raises(N.NullRefused):
        PL.run_epoch(PL.EpochInputs(**dict(base, burn_uid=None)))


# == Neon R1B-L3: no internal review-seat names or ruling numbers in the code of this build ================


def test_mustfail_no_review_seat_names_in_the_code():
    import roa
    root = Path(roa.__file__).parent
    hits = [str(p) for p in root.rglob("*.py") if re.search(r"\b(Kimi|Neon)\b", p.read_text(encoding="utf-8"))]
    assert hits == []
    from roa.economy import pipeline as PL
    assert "#13171" not in Path(PL.__file__).read_text()
