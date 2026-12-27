"""Core build round 1e fix tests (review r1d: R1D-M1, R1D-L1, R1D-L2).

Must-fail tests use REAL pinned SDK generated Call objects (bittensor._generated.calls.Call) proving round 1d
refuses every real generated Call (commitments, weights, Sudo(remark), Utility.batch(remark)) and breaks depth
consistency at mapping nested-call positions. Controls prove plain tuples, look-alike NamedTuples, Call subclasses,
opaque/nested/unreadable values, FOC-1 burn calls, depth-17 chains, and cycles remain refused, and that the R1D-L2
pre-production boundaries fail closed. No servers, chain, keys or network are touched.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import bittensor as bt
from bittensor._generated.calls import Call as SdkCall
from bittensor._transport.contract import CallBytes
import pytest

from roa.common import chain as C
from roa.common import plancall as P
from test_core_r1c_fixes import (
    _Reader,
    _RaisingFunction,
    _cli_live,
    _cli_net,
    _docs,
    _no_side_effects,
    _rule_files,
    _tn_apply,
    _tn_commit,
    _tn_f03,
    _tn_signed,
    _tn_world,
)

OPAQUE = b"\x2d\x05\x01"


class _LookalikeCall(NamedTuple):
    module: str
    function: str
    params: dict[str, Any]


class _ForgedModuleCall(NamedTuple):
    module: str
    function: str
    params: dict[str, Any]


_ForgedModuleCall.__name__ = "Call"
_ForgedModuleCall.__qualname__ = "Call"
_ForgedModuleCall.__module__ = "bittensor._generated.calls"


class _SdkCallSubclass(SdkCall):
    pass


class _EmptyNamedTuple(NamedTuple):
    pass


def _decoded(module: str, function: str, args: Any) -> dict[str, Any]:
    return {"call_module": module, "call_function": function, "call_args": args}


def _chain(kind: str, depth: int, *, burn_leaf: bool = False) -> Any:
    if burn_leaf:
        if kind == "decoded":
            leaf: Any = _decoded("AdminUtils", "sudo_set_commit_burn_enabled", [
                {"name": "netuid", "value": 57}, {"name": "enabled", "value": True}])
        elif kind == "sdk":
            leaf = SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": True})
        else:
            leaf = {"module": "AdminUtils", "function": "sudo_set_commit_burn_enabled",
                    "params": {"netuid": 57, "enabled": True}}
    else:
        if kind == "decoded":
            leaf = _decoded("System", "remark", [{"name": "remark", "value": b"ok"}])
        elif kind == "sdk":
            leaf = bt.calls.System.remark(remark=b"ok")
        else:
            leaf = {"module": "System", "function": "remark", "params": {"remark": b"ok"}}
    node = leaf
    for step in range(depth):
        if kind == "mapping":
            node = {"module": "Sudo", "function": "sudo", "params": {"call": node}}
        elif kind == "decoded":
            node = _decoded("Sudo", "sudo", [{"name": "call", "value": node}])
        elif kind == "sdk":
            node = bt.calls.Sudo.sudo(call=node)
        elif kind == "mixed":
            mode = step % 4
            if mode == 0:
                node = {"module": "Sudo", "function": "sudo", "params": {"call": node}}
            elif mode == 1:
                node = _decoded("Sudo", "sudo", [{"name": "call", "value": node}])
            elif mode == 2:
                node = bt.calls.Sudo.sudo(call=node)
            else:
                node = bt.calls.Utility.batch(calls=[node])
        else:  # pragma: no cover
            raise ValueError(kind)
    return node


def _chain_map_decoded(depth: int) -> Any:
    """Alternating mapping + decoded wrappers (no SDK Call), isolating R1D-L1 depth reset from R1D-M1."""
    node: Any = {"module": "System", "function": "remark", "params": {"remark": b"ok"}}
    for step in range(depth):
        if step % 2 == 0:
            node = {"module": "Sudo", "function": "sudo", "params": {"call": node}}
        else:
            node = _decoded("Sudo", "sudo", [{"name": "call", "value": node}])
    return node


# == R1D-M1 must-fail: real pinned SDK generated Call objects must be accepted ==================================


REAL_SDK_GOOD_CALLS = [
    pytest.param(bt.calls.Commitments.set_commitment(netuid=615, info={"fields": []}), id="sdk-commitment-empty"),
    pytest.param(
        bt.calls.Commitments.set_commitment(netuid=615, info={"fields": [{"Sha256": b"\x01" * 32}]}),
        id="sdk-commitment-sha256",
    ),
    pytest.param(
        bt.calls.SubtensorModule.set_weights(netuid=615, dests=[0], weights=[65535], version_key=1),
        id="sdk-set-weights",
    ),
    pytest.param(
        bt.calls.SubtensorModule.set_mechanism_weights(
            netuid=615, mecid=0, dests=[0], weights=[65535], version_key=1
        ),
        id="sdk-set-mechanism-weights",
    ),
    pytest.param(
        bt.calls.SubtensorModule.commit_timelocked_mechanism_weights(
            netuid=615, mecid=0, commit=b"\x01\x02\x03", reveal_round=6, commit_reveal_version=4
        ),
        id="sdk-commit-timelocked",
    ),
    pytest.param(
        bt.calls.Sudo.sudo(call=bt.calls.System.remark(remark=b"ok")),
        id="sdk-sudo-remark",
    ),
    pytest.param(
        bt.calls.Utility.batch(calls=[bt.calls.System.remark(remark=b"ok")]),
        id="sdk-batch-remark",
    ),
    pytest.param(
        bt.calls.Utility.batch_all(
            calls=[
                bt.calls.System.remark(remark=b"a"),
                bt.calls.SubtensorModule.set_weights(netuid=615, dests=[0], weights=[65535], version_key=1),
            ]
        ),
        id="sdk-batch-all-mixed",
    ),
    pytest.param(
        bt.calls.Utility.if_else(
            main=bt.calls.System.remark(remark=b"a"),
            fallback=bt.calls.System.remark(remark=b"b"),
        ),
        id="sdk-if-else-remark",
    ),
]


@pytest.mark.parametrize("call", REAL_SDK_GOOD_CALLS)
def test_mustfail_real_sdk_generated_calls_are_accepted(call):
    assert type(call) is SdkCall
    assert P.call_object_problems(call) == []
    C.refuse_forbidden_call_object(call)


@pytest.mark.parametrize("module,function,args", [
    pytest.param("Sudo", "sudo", {"call": bt.calls.System.remark(remark=b"ok")}, id="sudo-map-sdk-remark"),
    pytest.param("Utility", "batch", {"calls": [bt.calls.System.remark(remark=b"ok")]}, id="batch-list-sdk-remark"),
    pytest.param("Utility", "batch", {"calls": (bt.calls.System.remark(remark=b"ok"),)}, id="batch-tuple-sdk-remark"),
    pytest.param("Sudo", "sudo", [{"name": "call", "value": bt.calls.System.remark(remark=b"ok")}],
                 id="sudo-decoded-sdk-remark"),
])
def test_mustfail_real_sdk_nested_calls_pass_forbidden_call_problems(module, function, args):
    assert P.forbidden_call_problems(module, function, args) == []
    P.refuse_forbidden_call(module, function, args)


def test_mustfail_real_sdk_calls_pass_compose_checked_and_plan_commitment_once():
    composed = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "composed-ok")
    calls = [
        bt.calls.Commitments.set_commitment(netuid=615, info={"fields": []}),
        bt.calls.SubtensorModule.set_weights(netuid=615, dests=[0], weights=[65535], version_key=1),
        bt.calls.Sudo.sudo(call=bt.calls.System.remark(remark=b"ok")),
        bt.calls.Utility.batch(calls=[bt.calls.System.remark(remark=b"ok")]),
    ]
    for call in calls:
        assert backend._compose_checked(call) == "composed-ok"
    assert composed == calls

    composed.clear()
    planned = backend.plan_commitment(netuid=615, info={"fields": []}, signer_address="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY")
    assert planned["module"] == "Commitments" and planned["function"] == "set_commitment" and planned["composed"] is True
    assert len(composed) == 1 and type(composed[0]) is SdkCall


# == R1D-L1 must-fail: depth preserved consistently across mapping / decoded / sdk / mixed chains ===============


@pytest.mark.parametrize("kind", ["mapping", "decoded", "sdk", "mixed"])
@pytest.mark.parametrize("depth", [8, 15, 16])
def test_mustfail_readable_nested_call_chains_up_to_max_depth_16_are_accepted(kind, depth):
    nested = _chain(kind, depth)
    assert P._call_unreadable(nested) is False
    assert P.call_object_problems(nested) == []


@pytest.mark.parametrize("kind", ["mapping", "map-decoded"])
def test_mustfail_mapping_and_mixed_chains_at_depth_17_are_caught_by_call_unreadable(kind):
    nested = _chain("mapping", 17) if kind == "mapping" else _chain_map_decoded(17)
    assert P._call_unreadable(nested) is True


def test_mustfail_empty_tuple_or_list_under_singular_nested_call_key_is_refused():
    for empty in ((), [], _EmptyNamedTuple()):
        assert P.call_object_problems(SimpleNamespace(module="Sudo", function="sudo", params={"call": empty})) != []


# == R1D-M1 controls: plain tuples, look-alike NamedTuples, Call subclasses, opaque and FOC-1 burn calls refused =


@pytest.mark.parametrize("bad", [
    pytest.param(("Commitments", "set_commitment", {"netuid": 615, "info": {"fields": []}}), id="plain-3-tuple"),
    pytest.param(_LookalikeCall("Commitments", "set_commitment", {"netuid": 615, "info": {"fields": []}}),
                 id="lookalike-namedtuple"),
    pytest.param(_ForgedModuleCall("Commitments", "set_commitment", {"netuid": 615, "info": {"fields": []}}),
                 id="forged-module-namedtuple"),
    pytest.param(_SdkCallSubclass("Commitments", "set_commitment", {"netuid": 615, "info": {"fields": []}}),
                 id="sdk-call-subclass"),
    pytest.param(bt.calls.Sudo.sudo(call=("System", "remark", {"remark": b"ok"})), id="sudo-plain-tuple"),
    pytest.param(bt.calls.Sudo.sudo(call=_LookalikeCall("System", "remark", {"remark": b"ok"})),
                 id="sudo-lookalike-namedtuple"),
    pytest.param(bt.calls.Sudo.sudo(call=_SdkCallSubclass("System", "remark", {"remark": b"ok"})),
                 id="sudo-sdk-subclass"),
    pytest.param(bt.calls.Utility.batch(calls=[("System", "remark", {"remark": b"ok"})]), id="batch-plain-tuple"),
    pytest.param(bt.calls.Utility.batch(calls=[_LookalikeCall("System", "remark", {"remark": b"ok"})]),
                 id="batch-lookalike-namedtuple"),
    pytest.param(bt.calls.Utility.batch(calls=[_SdkCallSubclass("System", "remark", {"remark": b"ok"})]),
                 id="batch-sdk-subclass"),
])
def test_control_plain_tuple_lookalike_namedtuple_and_sdk_subclass_are_refused(bad):
    assert P.call_object_problems(bad) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        C.refuse_forbidden_call_object(bad)


@pytest.mark.parametrize("bad", [
    pytest.param(SdkCall(123, "remark", {}), id="sdk-bad-module-type"),
    pytest.param(SdkCall("", "remark", {}), id="sdk-empty-module"),
    pytest.param(SdkCall("System", None, {}), id="sdk-none-function"),
    pytest.param(SdkCall("System", "remark", None), id="sdk-none-params"),
    pytest.param(SdkCall("System", "remark", OPAQUE), id="sdk-bytes-params"),
    pytest.param(bt.calls.Sudo.sudo(call=OPAQUE), id="sdk-sudo-bytes"),
    pytest.param(bt.calls.Sudo.sudo(call="0x2d0501"), id="sdk-sudo-hex"),
    pytest.param(bt.calls.Sudo.sudo(call=None), id="sdk-sudo-none"),
    pytest.param(bt.calls.Sudo.sudo(call=0), id="sdk-sudo-int"),
    pytest.param(bt.calls.Sudo.sudo(call=CallBytes(data=OPAQUE, spec_version=497)), id="sdk-sudo-callbytes"),
    pytest.param(bt.calls.Sudo.sudo(call={"params": {}}), id="sdk-sudo-params-only"),
    pytest.param(bt.calls.Sudo.sudo(call=_RaisingFunction()), id="sdk-sudo-raising"),
    pytest.param(bt.calls.Utility.batch(calls=[OPAQUE]), id="sdk-batch-bytes"),
    pytest.param(bt.calls.Utility.batch(calls=[bt.calls.System.remark(remark=b"ok"), OPAQUE]),
                 id="sdk-batch-mixed-opaque"),
    pytest.param(bt.calls.Utility.if_else(main=bt.calls.System.remark(remark=b"ok"), fallback=OPAQUE),
                 id="sdk-if-else-opaque-fallback"),
    pytest.param(bt.calls.Sudo.sudo(call=bt.calls.Sudo.sudo(call=OPAQUE)), id="sdk-nested-sudo-bytes"),
])
def test_control_real_sdk_call_with_invalid_or_opaque_nested_fields_is_refused(bad):
    composed = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "sentinel")
    assert P.call_object_problems(bad) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        backend._compose_checked(bad)
    assert composed == []


@pytest.mark.parametrize("burn_call", [
    pytest.param(SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": True}),
                 id="sdk-burn-on"),
    pytest.param(SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": False}),
                 id="sdk-burn-off"),
    pytest.param(bt.calls.System.set_storage(items=[[P.COMMIT_BURN_STORAGE_PREFIX + b"\x00" * 8, b"\x01"]]),
                 id="sdk-set-storage-burn-prefix"),
    pytest.param(bt.calls.Sudo.sudo(call=SdkCall("Commitments", "sudo_set_commit_burn_config", {"netuid": 615})),
                 id="sdk-sudo-burn"),
    pytest.param(
        bt.calls.Utility.batch(
            calls=[
                bt.calls.System.remark(remark=b"ok"),
                SdkCall("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 615, "enabled": True}),
            ]
        ),
        id="sdk-batch-burn",
    ),
    pytest.param(
        bt.calls.Commitments.set_commitment(netuid=615, info={"fields": [{"Raw": P.COMMIT_BURN_STORAGE_PREFIX.hex()}]}),
        id="sdk-commitment-burn-prefix-hex",
    ),
])
def test_control_real_sdk_foc1_burn_calls_are_refused_before_compose(burn_call):
    composed = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "sentinel")
    assert P.call_object_problems(burn_call) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        backend._compose_checked(burn_call)
    assert composed == []


# == R1D-L1 controls: depth 17 refused, burn at depth 16 refused, cycles and deep non-call data refused =========


@pytest.mark.parametrize("kind", ["mapping", "decoded", "sdk", "mixed"])
def test_control_depth_17_and_burn_at_depth_16_are_refused(kind):
    assert P.call_object_problems(_chain(kind, 17)) != []
    assert P.call_object_problems(_chain(kind, 16, burn_leaf=True)) != []


def test_control_cycles_and_deep_non_call_data_stay_refused():
    cyc_map: dict[str, Any] = {"module": "Sudo", "function": "sudo", "params": {}}
    cyc_map["params"]["call"] = cyc_map
    assert P.call_object_problems(cyc_map) != []

    cyc_dec: dict[str, Any] = {"call_module": "Sudo", "call_function": "sudo", "call_args": []}
    cyc_dec["call_args"].append({"name": "call", "value": cyc_dec})
    assert P.call_object_problems(cyc_dec) != []

    deep_info: Any = b"ok"
    for _ in range(20):
        deep_info = {"nested": deep_info}
    assert P.call_object_problems(bt.calls.Commitments.set_commitment(netuid=615, info=deep_info)) != []


# == R1D-L2 controls: pre-production fail-closed boundaries (sanctions adapter + 615 Registry boundary) =========


def test_control_real_backend_has_no_sanctions_reader_and_fails_closed(tmp_path):
    from roa.common import sanctions as S
    from roa.economy import nullweights as N

    config = _rule_files(tmp_path)
    backend = object.__new__(C.BittensorBackend)
    assert not hasattr(backend, "sanctions_reader")
    gate = N.sanctions_gate_for(config, backend)
    assert isinstance(gate, S.RefusingGate)
    assert gate.check_hotkeys(["5-addr-ok"]).allow is False


@pytest.mark.parametrize("answer", [0, "no", object()], ids=["zero", "str-no", "object"])
def test_control_non_local_cli_refuses_non_bool_sanctions_answers_with_zero_sign_side_effects(
    tmp_path, monkeypatch, answer
):
    from roa.economy.__main__ import EXIT_REFUSED

    reader = _Reader(network="test")
    reader.is_listed = lambda address, list_id: answer
    net, events = _cli_net(tmp_path, monkeypatch, reader=reader, rule=True)
    signed = []

    class _KeySpy:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def sign(self, payload):
            signed.append(payload)
            return self._inner.sign(payload)

    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: _KeySpy(net.operator))
    code, out, err = _cli_live(net, tmp_path)
    assert code == EXIT_REFUSED, (out, err)
    assert "sanctions" in (out + err).lower()
    _no_side_effects(net, tmp_path, events)
    assert signed == []
    assert not list((tmp_path / "data").glob("**/sent*"))


def test_control_615_registry_refuses_folded_rank_line_and_supports_ballot_before_renewal():
    from core_helpers import T0
    from roa.governance import sealed_vote as SV
    from roa.registry import forms as F
    from roa.registry import oath as O
    from roa.registry.oath import OATH_WINDOW_AFTER

    chain, reg = _tn_world()
    h = _docs().constitution.sha256
    # O2.5: folded-case / whitespace rank-line variant refused on 615 testnet Registry
    folded_rank = reg.f02_text() + "\n  the   LOWEST-RANKED   citizen may lose it."
    key_bad, dec_bad = _tn_apply(chain, reg, 4, f02_text=folded_rank, info=reg.oath_commitment_info())
    assert not dec_bad.accepted
    assert reg.by_hotkey(key_bad.ss58_address) is None

    # O3.6: admit on 615, vote (ballot overwrites slot), renew with testnet draft Oath, vote again before recording
    key, dec = _tn_apply(chain, reg, 3, f02_text=reg.f02_text(), info=reg.oath_commitment_info())
    assert dec.accepted, dec
    first_block = reg.by_hotkey(key.ss58_address).oath_block
    chain.advance(50)
    chain.include_commitment(key.ss58_address, SV.ballot_info(hashlib.sha256(b"ballot-1").hexdigest()))
    chain.advance(OATH_WINDOW_AFTER + 2)
    _tn_commit(chain, key, reg.oath_commitment_info())
    renew_block = chain.block
    f02_new = _tn_signed(reg.f02_text(), key, F.F02, 3, chain, trailer=(F.oath_record_line(renew_block, 0),))
    chain.advance(10)
    chain.include_commitment(key.ss58_address, SV.ballot_info(hashlib.sha256(b"ballot-2").hexdigest()))
    renewed = reg.renew_oath(f02_new, _tn_f03(chain, key, 3), chain=chain, now=T0 + timedelta(days=1))
    assert renewed.oath_block == renew_block > first_block
    # Historical form still refused after ballot
    chain.advance(OATH_WINDOW_AFTER + 2)
    _tn_commit(chain, key, O.oath_commitment_info(h))
    old_block = chain.block
    old_f02 = _tn_signed(F.build_f02(h), key, F.F02, 3, chain, trailer=(F.oath_record_line(old_block, 0),))
    with pytest.raises(Exception):
        reg.renew_oath(old_f02, _tn_f03(chain, key, 3), chain=chain, now=T0 + timedelta(days=2))
    assert reg.by_hotkey(key.ss58_address).oath_block == renew_block
