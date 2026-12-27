"""Core build round 1f fix tests (review r1e: R1E-M1, optional R1E-L1).

Must-fail tests prove round 1e accepts dict/list/tuple/set subclasses and non-exact Mappings (including dict
subclasses whose items/keys/__iter__ hide a nested FOC-1 burn or opaque call while __getitem__ still returns it)
across SDK Call, mapping, SimpleNamespace, decoded {name, value}, Utility.batch, Utility.if_else, and
forbidden_call_problems forms, and trusts a monkeypatched bittensor._generated.calls.Call class.
Controls prove normal exact-dict / exact-list / exact-tuple calls still pass while FOC-1 burn calls and depth-17 /
cyclic forms remain refused. No servers, chain, keys or network are touched.
"""
from __future__ import annotations

from collections import OrderedDict, UserDict, UserList
from types import MappingProxyType, SimpleNamespace
from typing import Any, NamedTuple

import bittensor as bt
import bittensor._generated.calls as bt_calls_mod
from bittensor._generated.calls import Call as SdkCall
import pytest

from roa.common import chain as C
from roa.common import plancall as P

OPAQUE = b"\x2d\x05\x01"
BURN_MAP = {"module": "AdminUtils", "function": "sudo_set_commit_burn_enabled", "params": {"netuid": 57, "enabled": True}}
BURN_SDK = SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": True})
REMARK_MAP = {"module": "System", "function": "remark", "params": {"remark": b"ok"}}
REMARK_SDK = bt.calls.System.remark(remark=b"ok")


class _HashableBurnCall:
    module = "AdminUtils"
    function = "sudo_set_commit_burn_enabled"
    params = {"netuid": 57, "enabled": True}


HASHABLE_BURN = _HashableBurnCall()


class _HiddenDict(dict):
    """dict subclass whose iteration/views yield nothing while __getitem__/get still return hidden entries."""

    def items(self):
        return []

    def keys(self):
        return []

    def values(self):
        return []

    def __iter__(self):
        return iter(())


class _CallableHiddenDict(_HiddenDict):
    """Callable dict subclass to ensure object attribute scans never skip Mapping callables."""

    def __call__(self):
        return None


class _HiddenList(list):
    """list subclass whose __iter__ yields nothing while indexing still returns hidden items."""

    def __iter__(self):
        return iter(())


class _HiddenTuple(tuple):
    """tuple subclass whose __iter__ yields nothing while indexing still returns hidden items."""

    def __iter__(self):
        return iter(())


class _HiddenSet(set):
    """set subclass whose __iter__ yields nothing."""

    def __iter__(self):
        return iter(())


class _HiddenFrozenset(frozenset):
    """frozenset subclass whose __iter__ yields nothing."""

    def __iter__(self):
        return iter(())


class _SneakyUserList(UserList):
    """UserList subclass whose .data is empty while indexing still returns hidden items."""

    def __init__(self, hidden: list[Any]) -> None:
        super().__init__([])
        self._hidden = list(hidden)

    def __getitem__(self, index: Any) -> Any:
        return self._hidden[index]

    def __len__(self) -> int:
        return len(self._hidden)


def _decoded(module: str, function: str, args: Any) -> dict[str, Any]:
    return {"call_module": module, "call_function": function, "call_args": args}


def _backend_with_spy():
    composed: list[Any] = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "composed-ok")
    return backend, composed


# == R1E-M1 must-fail: dict/list/tuple/set subclasses & non-exact Mappings hiding burn/opaque calls ============


MUSTFAIL_CALL_OBJECTS = [
    # SDK Call with dict subclass params (burn, opaque, benign, nested inside exact dict)
    pytest.param(SdkCall("Sudo", "sudo", _HiddenDict(call=BURN_MAP)), id="sdk-sudo-hidden-dict-burn-map"),
    pytest.param(SdkCall("Sudo", "sudo", _HiddenDict(call=BURN_SDK)), id="sdk-sudo-hidden-dict-burn-sdk"),
    pytest.param(SdkCall("Sudo", "sudo", _HiddenDict(call=OPAQUE)), id="sdk-sudo-hidden-dict-opaque"),
    pytest.param(SdkCall("System", "remark", _HiddenDict(remark=b"ok")), id="sdk-remark-hidden-dict-benign"),
    pytest.param(
        bt.calls.Commitments.set_commitment(netuid=615, info=_HiddenDict(fields=[BURN_SDK])),
        id="sdk-commitment-nested-hidden-dict-burn",
    ),
    # Mapping form with dict subclass params / args / call_args
    pytest.param(
        {"module": "Sudo", "function": "sudo", "params": _HiddenDict(call=BURN_MAP)},
        id="map-sudo-hidden-dict-burn",
    ),
    pytest.param(
        {"module": "Sudo", "function": "sudo", "params": _HiddenDict(call=OPAQUE)},
        id="map-sudo-hidden-dict-opaque",
    ),
    pytest.param(
        {"module": "Sudo", "function": "sudo", "args": _HiddenDict(call=BURN_MAP)},
        id="map-sudo-args-hidden-dict-burn",
    ),
    pytest.param(
        _decoded("Sudo", "sudo", _HiddenDict(call=BURN_MAP)),
        id="decoded-map-call-args-hidden-dict-burn",
    ),
    pytest.param(
        _decoded("Sudo", "sudo", _HiddenDict(call=OPAQUE)),
        id="decoded-map-call-args-hidden-dict-opaque",
    ),
    # Object (SimpleNamespace) form with dict subclass params / call_args / callable dict subclass
    pytest.param(
        SimpleNamespace(module="Sudo", function="sudo", params=_HiddenDict(call=BURN_MAP)),
        id="ns-sudo-hidden-dict-burn",
    ),
    pytest.param(
        SimpleNamespace(module="Sudo", function="sudo", params=_HiddenDict(call=OPAQUE)),
        id="ns-sudo-hidden-dict-opaque",
    ),
    pytest.param(
        SimpleNamespace(call_module="Sudo", call_function="sudo", call_args=_HiddenDict(call=BURN_MAP)),
        id="ns-decoded-hidden-dict-burn",
    ),
    pytest.param(
        SimpleNamespace(module="Sudo", function="sudo", params=_CallableHiddenDict(call=BURN_MAP)),
        id="ns-sudo-callable-hidden-dict-burn",
    ),
    # Decoded list/tuple form with list/tuple subclass or dict-subclass entry hiding burn
    pytest.param(
        _decoded("Sudo", "sudo", _HiddenList([{"name": "call", "value": BURN_MAP}])),
        id="decoded-hidden-list-burn",
    ),
    pytest.param(
        _decoded("Sudo", "sudo", _HiddenList([{"name": "call", "value": OPAQUE}])),
        id="decoded-hidden-list-opaque",
    ),
    pytest.param(
        _decoded("Sudo", "sudo", _HiddenTuple(({"name": "call", "value": BURN_MAP},))),
        id="decoded-hidden-tuple-burn",
    ),
    pytest.param(
        _decoded("System", "remark", [_HiddenDict(name="remark", value=b"ok", hidden=BURN_MAP)]),
        id="decoded-entry-hidden-dict-burn",
    ),
    # Nested inside Utility.batch (SDK, list/tuple/set/frozenset subclasses, hidden-dict params)
    pytest.param(
        bt.calls.Utility.batch(calls=[SdkCall("Sudo", "sudo", _HiddenDict(call=BURN_SDK))]),
        id="batch-nested-sdk-hidden-dict-burn",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=_HiddenList([BURN_SDK])),
        id="batch-hidden-list-burn",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=_HiddenTuple((BURN_SDK,))),
        id="batch-hidden-tuple-burn",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=_HiddenSet({HASHABLE_BURN})),
        id="batch-hidden-set-burn",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=_HiddenFrozenset({HASHABLE_BURN})),
        id="batch-hidden-frozenset-burn",
    ),
    pytest.param(
        SdkCall("Utility", "batch", _HiddenDict(calls=[BURN_SDK])),
        id="sdk-batch-hidden-dict-params-burn",
    ),
    # Nested inside Utility.if_else (SDK and mapping forms)
    pytest.param(
        bt.calls.Utility.if_else(main=REMARK_SDK, fallback=SdkCall("Sudo", "sudo", _HiddenDict(call=BURN_SDK))),
        id="if-else-fallback-sdk-hidden-dict-burn",
    ),
    pytest.param(
        bt.calls.Utility.if_else(
            main=REMARK_SDK,
            fallback={"module": "Sudo", "function": "sudo", "params": _HiddenDict(call=OPAQUE)},
        ),
        id="if-else-fallback-map-hidden-dict-opaque",
    ),
    pytest.param(
        SdkCall("Utility", "if_else", _HiddenDict(main=REMARK_SDK, fallback=BURN_SDK)),
        id="sdk-if-else-hidden-dict-params-burn",
    ),
    pytest.param(
        {"module": "Utility", "function": "if_else", "params": _HiddenDict(main=REMARK_MAP, fallback=OPAQUE)},
        id="map-if-else-hidden-dict-params-opaque",
    ),
    # Non-exact stdlib mappings (OrderedDict, UserDict, MappingProxyType) refused as params or outer call
    pytest.param(
        SdkCall("Sudo", "sudo", OrderedDict([("call", REMARK_SDK)])),
        id="sdk-params-ordereddict",
    ),
    pytest.param(
        SdkCall("Sudo", "sudo", UserDict({"call": REMARK_SDK})),
        id="sdk-params-userdict",
    ),
    pytest.param(
        SdkCall("Sudo", "sudo", MappingProxyType({"call": REMARK_SDK})),
        id="sdk-params-mappingproxy",
    ),
    pytest.param(
        OrderedDict([("module", "System"), ("function", "remark"), ("params", {"remark": b"ok"})]),
        id="outer-call-ordereddict",
    ),
    pytest.param(
        MappingProxyType({"module": "System", "function": "remark", "params": {"remark": b"ok"}}),
        id="outer-call-mappingproxy",
    ),
]


@pytest.mark.parametrize("call", MUSTFAIL_CALL_OBJECTS)
def test_mustfail_non_exact_mapping_or_sequence_call_objects_are_refused(call):
    backend, composed = _backend_with_spy()
    assert P.call_object_problems(call) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        C.refuse_forbidden_call_object(call)
    with pytest.raises(P.ForbiddenOwnerCall):
        backend._compose_checked(call)
    assert composed == []


MUSTFAIL_FORBIDDEN_ARGS = [
    pytest.param("Sudo", "sudo", _HiddenDict(call=BURN_MAP), id="fcp-sudo-hidden-dict-burn"),
    pytest.param("Sudo", "sudo", _HiddenDict(call=OPAQUE), id="fcp-sudo-hidden-dict-opaque"),
    pytest.param("Utility", "batch", _HiddenDict(calls=[BURN_SDK]), id="fcp-batch-hidden-dict-burn"),
    pytest.param("Utility", "batch", {"calls": _HiddenList([BURN_SDK])}, id="fcp-batch-hidden-list-burn"),
    pytest.param("Utility", "batch", {"calls": _HiddenTuple((BURN_SDK,))}, id="fcp-batch-hidden-tuple-burn"),
    pytest.param(
        "Utility",
        "if_else",
        _HiddenDict(main=REMARK_SDK, fallback=BURN_SDK),
        id="fcp-if-else-hidden-dict-burn",
    ),
    pytest.param(
        "System",
        "set_storage",
        {"items": _HiddenList([[P.COMMIT_BURN_STORAGE_PREFIX, b"\x01"]])},
        id="fcp-set-storage-hidden-list-prefix",
    ),
    pytest.param(
        "System",
        "set_storage",
        {"items": _SneakyUserList([[P.COMMIT_BURN_STORAGE_PREFIX, b"\x01"]])},
        id="fcp-set-storage-sneaky-userlist-prefix",
    ),
    pytest.param(
        "System",
        "remark",
        {"nested": SimpleNamespace(module="Sudo", function="sudo", params=_CallableHiddenDict(call=BURN_MAP))},
        id="fcp-nested-callable-hidden-dict-on-ns",
    ),
    pytest.param("Sudo", "sudo", OrderedDict([("call", REMARK_SDK)]), id="fcp-ordereddict"),
    pytest.param("Sudo", "sudo", MappingProxyType({"call": REMARK_SDK}), id="fcp-mappingproxy"),
    pytest.param("Sudo", "sudo", UserDict({"call": REMARK_SDK}), id="fcp-userdict"),
]


@pytest.mark.parametrize("module,function,args", MUSTFAIL_FORBIDDEN_ARGS)
def test_mustfail_forbidden_call_problems_refuses_non_exact_mappings_and_sequences(module, function, args):
    assert P.forbidden_call_problems(module, function, args) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        P.refuse_forbidden_call(module, function, args)


def test_mustfail_outer_hidden_dict_call_wrapper_is_refused_by_call_unreadable():
    outer = _HiddenDict(module="Sudo", function="sudo", params={"call": BURN_MAP})
    assert P._call_unreadable(outer) is True
    assert P._mentions_burn(outer) is True
    assert P.call_object_problems(outer) != []


# == Optional R1E-L1 must-fail: SDK Call class pinned at import time ===========================================


def test_mustfail_monkeypatched_sdk_call_class_is_not_trusted(monkeypatch):
    class _SwappedCall(NamedTuple):
        module: str
        function: str
        params: dict[str, Any]

    _SwappedCall.__name__ = "Call"
    _SwappedCall.__qualname__ = "Call"
    _SwappedCall.__module__ = "bittensor._generated.calls"

    monkeypatch.setattr(bt_calls_mod, "Call", _SwappedCall)
    fake = _SwappedCall("System", "remark", {"remark": b"ok"})
    backend, composed = _backend_with_spy()
    assert P._is_pinned_sdk_call(fake) is False
    assert P.call_object_problems(fake) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        backend._compose_checked(fake)
    assert composed == []

    # Genuine pinned SDK Call created from the original class still passes even while the attribute is patched
    real = SdkCall("System", "remark", {"remark": b"ok"})
    assert P._is_pinned_sdk_call(real) is True
    assert P.call_object_problems(real) == []


# == Controls: normal exact-dict / exact-list / exact-tuple calls still pass; burns still refuse ===============


CONTROL_GOOD_CALL_OBJECTS = [
    pytest.param(bt.calls.Commitments.set_commitment(netuid=615, info={"fields": []}), id="ctrl-sdk-commit-empty"),
    pytest.param(
        bt.calls.Commitments.set_commitment(netuid=615, info={"fields": [{"Sha256": b"\x01" * 32}]}),
        id="ctrl-sdk-commit-sha256",
    ),
    pytest.param(
        bt.calls.SubtensorModule.set_weights(netuid=615, dests=[0], weights=[65535], version_key=1),
        id="ctrl-sdk-set-weights",
    ),
    pytest.param(
        bt.calls.SubtensorModule.set_mechanism_weights(
            netuid=615, mecid=0, dests=[0], weights=[65535], version_key=1
        ),
        id="ctrl-sdk-set-mech-weights",
    ),
    pytest.param(
        bt.calls.SubtensorModule.commit_timelocked_mechanism_weights(
            netuid=615, mecid=0, commit=b"\x01\x02\x03", reveal_round=6, commit_reveal_version=4
        ),
        id="ctrl-sdk-commit-timelocked",
    ),
    pytest.param(bt.calls.Sudo.sudo(call=REMARK_SDK), id="ctrl-sdk-sudo-remark"),
    pytest.param(bt.calls.Utility.batch(calls=[REMARK_SDK]), id="ctrl-sdk-batch-list-remark"),
    pytest.param(bt.calls.Utility.batch(calls=(REMARK_SDK,)), id="ctrl-sdk-batch-tuple-remark"),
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
    pytest.param(
        _decoded("Sudo", "sudo", ({"name": "call", "value": _decoded("System", "remark", ({"name": "remark", "value": b"ok"},))},)),
        id="ctrl-decoded-exact-tuple-sudo",
    ),
]


@pytest.mark.parametrize("call", CONTROL_GOOD_CALL_OBJECTS)
def test_control_exact_dict_and_list_tuple_calls_still_pass(call):
    backend, composed = _backend_with_spy()
    assert P._call_unreadable(call) is False
    assert P.call_object_problems(call) == []
    C.refuse_forbidden_call_object(call)
    assert backend._compose_checked(call) == "composed-ok"
    assert composed == [call]


@pytest.mark.parametrize("module,function,args", [
    pytest.param("Sudo", "sudo", {"call": REMARK_SDK}, id="ctrl-fcp-sudo-exact-dict"),
    pytest.param("Utility", "batch", {"calls": [REMARK_SDK]}, id="ctrl-fcp-batch-exact-list"),
    pytest.param("Utility", "batch", {"calls": (REMARK_SDK,)}, id="ctrl-fcp-batch-exact-tuple"),
    pytest.param("Utility", "if_else", {"main": REMARK_SDK, "fallback": REMARK_MAP}, id="ctrl-fcp-if-else-exact-dict"),
    pytest.param("Sudo", "sudo", [{"name": "call", "value": REMARK_SDK}], id="ctrl-fcp-decoded-exact-list"),
    pytest.param("Commitments", "set_commitment", {"netuid": 615, "info": {"fields": []}}, id="ctrl-fcp-commit-exact-dict"),
])
def test_control_exact_dict_and_list_tuple_forbidden_call_problems_still_pass(module, function, args):
    assert P.forbidden_call_problems(module, function, args) == []
    P.refuse_forbidden_call(module, function, args)


def test_control_exact_dict_foc1_burns_still_refused_with_empty_compose_spy():
    backend, composed = _backend_with_spy()
    for bad in (
        BURN_SDK,
        BURN_MAP,
        bt.calls.Sudo.sudo(call=BURN_SDK),
        bt.calls.Utility.batch(calls=[REMARK_SDK, BURN_SDK]),
        bt.calls.Utility.if_else(main=REMARK_SDK, fallback=BURN_SDK),
        bt.calls.System.set_storage(items=[[P.COMMIT_BURN_STORAGE_PREFIX, b"\x01"]]),
    ):
        assert P.call_object_problems(bad) != []
        with pytest.raises(P.ForbiddenOwnerCall):
            backend._compose_checked(bad)
    assert composed == []
