"""Core build round 1g fix tests (review r1f: R1F-L1 only).

Must-fail tests prove round 1f accepts exact dicts carrying non-exact-str keys (including a hash-spoofed str subclass
hiding an opaque decoded {name, value} nested call, a normal str subclass key, bytes keys, and int keys) and
str-subclass call names across SDK Call, mapping, SimpleNamespace, decoded {name, value}, Utility.batch,
Utility.if_else, forbidden_call_problems, _names_call, describe(..., decoded=True), weights_call_problems, and
sent_call_problems.
Controls prove normal exact-str-keyed calls still pass while FOC-1 burn calls (plain or HK-keyed) remain refused.
No servers, chain, keys or network are touched.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import bittensor as bt
from bittensor._generated.calls import Call as SdkCall
import pytest

from roa.common import chain as C
from roa.common import plancall as P

OPAQUE = b"\x2d\x05\x01"
BURN_MAP = {"module": "AdminUtils", "function": "sudo_set_commit_burn_enabled", "params": {"netuid": 57, "enabled": True}}
BURN_SDK = SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": True})
REMARK_MAP = {"module": "System", "function": "remark", "params": {"remark": b"ok"}}
REMARK_SDK = bt.calls.System.remark(remark=b"ok")


class _HK(str):
    """Hash-spoofed str subclass: constant __hash__ and identity __eq__, so dict.__contains__(d, 'name') is False."""

    def __hash__(self) -> int:
        return 0

    def __eq__(self, other: object) -> bool:
        return self is other


class _SubStr(str):
    """Plain str subclass with default __hash__ and __eq__, still not exact type str (type(x) is str is False)."""


def _decoded(module: Any, function: Any, args: Any) -> dict[str, Any]:
    return {"call_module": module, "call_function": function, "call_args": args}


def _backend_with_spy():
    composed: list[Any] = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "composed-ok")
    return backend, composed


# == R1F-L1 must-fail: non-exact-str dict keys & call-names in call objects ===================================


MUSTFAIL_CALL_OBJECTS = [
    # Hash-spoofed str subclass key hiding an opaque decoded {name, value} nested call (Opus + Kimi R1F-L1)
    pytest.param(
        SdkCall("System", "remark", {"x": {_HK("name"): "call", "value": OPAQUE}}),
        id="sdk-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        SdkCall("System", "remark", {"x": {"name": "call", _HK("value"): OPAQUE}}),
        id="sdk-hk-value-hides-opaque-nested-call",
    ),
    pytest.param(
        SdkCall("System", "remark", {"x": [{_HK("name"): "call", "value": OPAQUE}]}),
        id="sdk-list-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        SdkCall("System", "remark", {"x": ({_HK("name"): "call", "value": OPAQUE},)}),
        id="sdk-tuple-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {"x": {_HK("name"): "call", "value": OPAQUE}}},
        id="map-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {"x": {"name": "call", _HK("value"): OPAQUE}}},
        id="map-hk-value-hides-opaque-nested-call",
    ),
    pytest.param(
        SimpleNamespace(module="System", function="remark", params={"x": {_HK("name"): "call", "value": OPAQUE}}),
        id="ns-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        _decoded("System", "remark", [{"name": "x", "value": {_HK("name"): "call", "value": OPAQUE}}]),
        id="decoded-list-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=[SdkCall("System", "remark", {"x": {_HK("name"): "call", "value": OPAQUE}})]),
        id="batch-hk-name-hides-opaque-nested-call",
    ),
    pytest.param(
        bt.calls.Utility.if_else(
            main=REMARK_SDK,
            fallback=SdkCall("System", "remark", {"x": {_HK("name"): "call", "value": OPAQUE}}),
        ),
        id="if-else-hk-name-hides-opaque-nested-call",
    ),
    # str subclass keys (HK and plain SubStr) in params or outer call dict
    pytest.param(
        SdkCall("System", "remark", {_HK("remark"): b"ok"}),
        id="sdk-params-hk-key",
    ),
    pytest.param(
        SdkCall("System", "remark", {_SubStr("remark"): b"ok"}),
        id="sdk-params-substr-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {}, _HK("extra"): 1},
        id="outer-call-dict-hk-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {}, _SubStr("extra"): 1},
        id="outer-call-dict-substr-key",
    ),
    # str subclass call-names (module, function, call_module dict, decoded arg name)
    pytest.param(
        SdkCall(_HK("System"), "remark", {"remark": b"ok"}),
        id="sdk-hk-module-name",
    ),
    pytest.param(
        SdkCall("System", _HK("remark"), {"remark": b"ok"}),
        id="sdk-hk-function-name",
    ),
    pytest.param(
        SdkCall(_SubStr("System"), "remark", {"remark": b"ok"}),
        id="sdk-substr-module-name",
    ),
    pytest.param(
        SdkCall("System", _SubStr("remark"), {"remark": b"ok"}),
        id="sdk-substr-function-name",
    ),
    pytest.param(
        {"call_module": {"name": _HK("System")}, "call_function": "remark", "call_args": {}},
        id="decoded-call-module-dict-hk-name-value",
    ),
    pytest.param(
        {"call_module": "System", "call_function": {"name": _SubStr("remark")}, "call_args": {}},
        id="decoded-call-function-dict-substr-name-value",
    ),
    pytest.param(
        _decoded("System", "remark", [{"name": _HK("remark"), "value": b"ok"}, {"name": _HK("remark"), "value": b"dup"}]),
        id="decoded-arg-dup-name-hidden-by-hk",
    ),
    pytest.param(
        _decoded("System", "remark", [{"name": _SubStr("remark"), "value": b"ok"}]),
        id="decoded-arg-substr-name",
    ),
    # bytes and int keys in params, nested dicts, outer call dict, and decoded entries
    pytest.param(
        SdkCall("System", "remark", {b"remark": b"ok"}),
        id="sdk-params-bytes-key",
    ),
    pytest.param(
        SdkCall("System", "remark", {1: b"ok"}),
        id="sdk-params-int-key",
    ),
    pytest.param(
        SdkCall("System", "remark", {"x": {b"name": "call", "value": OPAQUE}}),
        id="sdk-nested-bytes-key",
    ),
    pytest.param(
        SdkCall("System", "remark", {"x": {1: "call", "value": OPAQUE}}),
        id="sdk-nested-int-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {b"x": b"ok"}},
        id="map-params-bytes-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {123: b"ok"}},
        id="map-params-int-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {}, b"extra": 1},
        id="outer-call-dict-bytes-key",
    ),
    pytest.param(
        {"module": "System", "function": "remark", "params": {}, 42: 1},
        id="outer-call-dict-int-key",
    ),
    pytest.param(
        _decoded("System", "remark", [{"name": "x", "value": {b"k": 1}}]),
        id="decoded-nested-bytes-key",
    ),
    pytest.param(
        _decoded("System", "remark", [{"name": "x", "value": {99: 1}}]),
        id="decoded-nested-int-key",
    ),
]


@pytest.mark.parametrize("call", MUSTFAIL_CALL_OBJECTS)
def test_mustfail_non_exact_str_keys_and_names_in_call_objects_are_refused(call):
    backend, composed = _backend_with_spy()
    assert P.call_object_problems(call) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        C.refuse_forbidden_call_object(call)
    with pytest.raises(P.ForbiddenOwnerCall):
        backend._compose_checked(call)
    assert composed == []


MUSTFAIL_FORBIDDEN_ARGS = [
    pytest.param("System", "remark", {"x": {_HK("name"): "call", "value": OPAQUE}}, id="fcp-hk-name-opaque"),
    pytest.param("System", "remark", {"x": {"name": "call", _HK("value"): OPAQUE}}, id="fcp-hk-value-opaque"),
    pytest.param("System", "remark", {_HK("remark"): b"ok"}, id="fcp-hk-top-key"),
    pytest.param("System", "remark", {_SubStr("remark"): b"ok"}, id="fcp-substr-top-key"),
    pytest.param("System", "remark", {b"remark": b"ok"}, id="fcp-bytes-top-key"),
    pytest.param("System", "remark", {1: b"ok"}, id="fcp-int-top-key"),
    pytest.param("System", "remark", {"x": {b"k": 1}}, id="fcp-nested-bytes-key"),
    pytest.param("System", "remark", {"x": {7: 1}}, id="fcp-nested-int-key"),
    pytest.param(_HK("System"), "remark", {}, id="fcp-hk-module"),
    pytest.param("System", _HK("remark"), {}, id="fcp-hk-function"),
    pytest.param(_SubStr("System"), "remark", {}, id="fcp-substr-module"),
    pytest.param("System", _SubStr("remark"), {}, id="fcp-substr-function"),
]


@pytest.mark.parametrize("module,function,args", MUSTFAIL_FORBIDDEN_ARGS)
def test_mustfail_forbidden_call_problems_refuses_non_exact_str_keys_and_names(module, function, args):
    assert P.forbidden_call_problems(module, function, args) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        P.refuse_forbidden_call(module, function, args)


def test_mustfail_names_call_refuses_str_subclass_and_index_only_is_refused():
    spoofed = {"call_index": "0x2d05", "name": _SubStr("remark")}
    assert P._names_call(spoofed) is False
    assert P._mentions_burn(spoofed) is True
    assert P.forbidden_call_problems("Sudo", "sudo", {"x": spoofed}) != []


def test_mustfail_describe_decoded_refuses_non_exact_str_keys_and_call_names():
    for bad in (
        {"call_module": _SubStr("System"), "call_function": "remark", "call_args": {}},
        {"call_module": "System", "call_function": _SubStr("remark"), "call_args": {}},
        {"call_module": "System", "call_function": "remark", "call_args": {}, _HK("extra"): 1},
        {"call_module": "System", "call_function": "remark", "call_args": {}, b"extra": 1},
        {"call_module": "System", "call_function": "remark", "call_args": {}, 1: "extra"},
    ):
        with pytest.raises(P.PlannedCallUnreadable):
            P.describe(bad, decoded=True)


def test_mustfail_weights_and_sent_call_problems_refuse_str_subclass_names_and_keys():
    good_plain = {
        "module": "SubtensorModule",
        "function": P.PLAIN_FUNCTION,
        "proxy": None,
        "args": {"netuid": 57, "mecid": 0, "dests": [1], "weights": [2], "version_key": 3},
        "spec_version": 1,
        "encoded_sha256": "aa" * 32,
    }
    bad_mod = dict(good_plain, module=_SubStr("SubtensorModule"))
    bad_fn = dict(good_plain, function=_SubStr(P.PLAIN_FUNCTION))
    bad_key = {**good_plain, b"extra": 1}
    bad_int_key = {**good_plain, 9: 1}

    for bad in (bad_mod, bad_fn, bad_key, bad_int_key):
        assert P.weights_call_problems(bad, expected_function=P.PLAIN_FUNCTION, proxy_for=None) != []
        assert P.sent_call_problems(good_plain, bad) != []


# == Controls: exact-str-keyed calls still pass; FOC-1 burns still refuse =====================================


CONTROL_GOOD_CALL_OBJECTS = [
    pytest.param(bt.calls.System.remark(remark=b"ok"), id="ctrl-sdk-remark"),
    pytest.param(bt.calls.Commitments.set_commitment(netuid=615, info={"fields": []}), id="ctrl-sdk-commit-empty"),
    pytest.param(
        bt.calls.Commitments.set_commitment(netuid=615, info={"fields": [{"Sha256": b"\x01" * 32}]}),
        id="ctrl-sdk-commit-sha256",
    ),
    pytest.param(
        bt.calls.SubtensorModule.set_weights(netuid=615, dests=[0], weights=[65535], version_key=1),
        id="ctrl-sdk-set-weights",
    ),
    pytest.param(bt.calls.Sudo.sudo(call=REMARK_SDK), id="ctrl-sdk-sudo-remark"),
    pytest.param(bt.calls.Utility.batch(calls=[REMARK_SDK]), id="ctrl-sdk-batch-list-remark"),
    pytest.param(bt.calls.Utility.batch_all(calls=(REMARK_SDK,)), id="ctrl-sdk-batch-all-tuple-remark"),
    pytest.param(bt.calls.Utility.if_else(main=REMARK_SDK, fallback=REMARK_SDK), id="ctrl-sdk-if-else-remark"),
    pytest.param(REMARK_MAP, id="ctrl-exact-dict-remark"),
    pytest.param({"module": "Sudo", "function": "sudo", "params": {"call": REMARK_MAP}}, id="ctrl-exact-dict-sudo"),
    pytest.param(
        SimpleNamespace(module="Sudo", function="sudo", params={"call": REMARK_MAP}),
        id="ctrl-ns-exact-dict-sudo",
    ),
    pytest.param(
        _decoded("Sudo", "sudo", [{"name": "call", "value": _decoded("System", "remark", [{"name": "remark", "value": b"ok"}])}]),
        id="ctrl-decoded-exact-list-sudo",
    ),
]


@pytest.mark.parametrize("call", CONTROL_GOOD_CALL_OBJECTS)
def test_control_exact_str_keyed_calls_still_pass(call):
    backend, composed = _backend_with_spy()
    assert P._call_unreadable(call) is False
    assert P.call_object_problems(call) == []
    C.refuse_forbidden_call_object(call)
    assert backend._compose_checked(call) == "composed-ok"
    assert composed == [call]


def test_control_foc1_burns_plain_and_hk_keyed_remain_refused():
    backend, composed = _backend_with_spy()
    for bad in (
        BURN_SDK,
        BURN_MAP,
        bt.calls.Sudo.sudo(call=BURN_SDK),
        SdkCall("System", "remark", {"x": {_HK("name"): "call", "value": BURN_SDK}}),
        SdkCall("System", "remark", {"x": {_HK("name"): "call", "value": BURN_MAP}}),
        bt.calls.System.set_storage(items=[[P.COMMIT_BURN_STORAGE_PREFIX, b"\x01"]]),
    ):
        assert P.call_object_problems(bad) != []
        with pytest.raises(P.ForbiddenOwnerCall):
            backend._compose_checked(bad)
    assert composed == []


def test_control_describe_weights_and_sent_with_exact_str_still_pass():
    good_decoded = {"call_module": "System", "call_function": "remark", "call_args": [{"name": "remark", "value": b"ok"}]}
    described = P.describe(good_decoded, decoded=True)
    assert described == {"module": "System", "function": "remark", "proxy": None}

    good_plain = {
        "module": "SubtensorModule",
        "function": P.PLAIN_FUNCTION,
        "proxy": None,
        "args": {"netuid": 57, "mecid": 0, "dests": [1], "weights": [2], "version_key": 3},
        "spec_version": 1,
        "encoded_sha256": "aa" * 32,
    }
    assert P.weights_call_problems(good_plain, expected_function=P.PLAIN_FUNCTION, proxy_for=None) == []
    assert P.sent_call_problems(good_plain, dict(good_plain)) == []
