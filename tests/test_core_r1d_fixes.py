"""Core build round 1d fix tests (review r1c: R1C-H1, R1C-L1, R1C-L2, R1C-L3).

Each must-fail case reproduces a reviewed pass-through on round 1c; the controls prove readable normal weights and
commitment calls still pass. No network, chain, keys or servers are touched.
"""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from roa.common import gate_rv as G
from roa.common import plancall as P
from test_core_r1c_fixes import KEY_A, _opened, _rec, _scope, _sign, _RaisingFunction, RULE_DOC, _Reader

OPAQUE = b"\x2d\x05\x01"


def _decoded(module, function, args):
    return {"call_module": module, "call_function": function, "call_args": args}


NESTED_OPAQUE = [OPAQUE, "0x2d0501", None, 0, SimpleNamespace(value=OPAQUE), {"params": {}}, _RaisingFunction()]

H1_CALLS = (
    [pytest.param(_decoded("Sudo", "sudo", [{"name": "call", "value": v}]), id=f"sudo-{i}")
     for i, v in enumerate(NESTED_OPAQUE)]
    + [pytest.param(_decoded("Utility", "batch", [{"name": "calls", "value": [OPAQUE]}]), id="batch-bytes"),
       pytest.param(_decoded("Utility", "batch", [{"name": "calls", "value": ["0x2d0501"]}]), id="batch-hex"),
       pytest.param(_decoded("Utility", "if_else", [
           {"name": "main", "value": _decoded("System", "remark", [{"name": "remark", "value": b"x"}])},
           {"name": "fallback", "value": OPAQUE}]), id="if-else-fallback"),
       pytest.param(_decoded("Sudo", "sudo", [{"name": "CALL", "value": OPAQUE}]), id="sudo-upper-name"),
       pytest.param(_decoded("Sudo", "sudo", [{"name": "call", "value": _decoded(
           "Sudo", "sudo", [{"name": "call", "value": OPAQUE}])}]), id="sudo-in-sudo"),
       pytest.param(SimpleNamespace(call_module="Sudo", call_function="sudo",
                                    call_args=[{"name": "call", "value": OPAQUE}]), id="namespace-decoded"),
       pytest.param(SimpleNamespace(module="Sudo", function="sudo",
                                    params=[{"name": "call", "value": OPAQUE}]), id="namespace-params-list")])


@pytest.mark.parametrize("call", H1_CALLS)
def test_mustfail_a_nested_opaque_call_in_decoded_call_args_is_refused(call):
    assert P.call_object_problems(call) != []


@pytest.mark.parametrize("args", [
    [{"name": "call", "value": OPAQUE}], [{"name": "call", "value": "0x2d0501"}],
    [{"name": "call", "value": None}], [{"name": "calls", "value": [OPAQUE]}],
    [{"name": "fallback", "value": OPAQUE}], {"call": OPAQUE},
])
def test_mustfail_forbidden_call_problems_refuses_an_opaque_nested_value(args):
    assert P.forbidden_call_problems("Sudo", "sudo", args) != []
    with pytest.raises(P.ForbiddenOwnerCall):
        P.refuse_forbidden_call("Sudo", "sudo", args)


def test_mustfail_compose_is_never_reached_for_a_decoded_nested_opaque_call():
    from roa.common import chain as C

    composed = []
    backend = object.__new__(C.BittensorBackend)
    backend.client = lambda: SimpleNamespace(compose=lambda call: composed.append(call) or "sentinel")
    for call in (_decoded("Sudo", "sudo", [{"name": "call", "value": OPAQUE}]),
                 _decoded("Utility", "batch", [{"name": "calls", "value": ["0x2d0501"]}])):
        with pytest.raises(P.ForbiddenOwnerCall):
            backend._compose_checked(call)
    assert composed == []


class _RaisingAttrWrapper:
    """An object whose nested-call attribute raises when read (must not be skipped)."""
    module = "Sudo"
    function = "sudo"
    params = {}

    @property
    def call(self):
        raise RuntimeError("unreadable")


def test_mustfail_object_mentions_burn_does_not_swallow_a_raising_attribute():
    assert P._object_mentions_burn(_RaisingAttrWrapper(), 0) is True
    assert P.call_object_problems(_RaisingAttrWrapper()) != []


# -- controls: readable normal calls still pass ---------------------------------------------------------------


@pytest.mark.parametrize("call", [
    _decoded("SubtensorModule", "set_weights", [
        {"name": "netuid", "value": 615}, {"name": "dests", "value": [1, 2]}, {"name": "weights", "value": [3, 4]},
        {"name": "version_key", "value": 5}]),
    _decoded("SubtensorModule", "commit_timelocked_mechanism_weights", [
        {"name": "netuid", "value": 615}, {"name": "mecid", "value": 0}, {"name": "commit", "value": b"\x01\x02"},
        {"name": "reveal_round", "value": 6}, {"name": "commit_reveal_version", "value": 4}]),
    _decoded("Commitments", "set_commitment", [{"name": "netuid", "value": 615}, {"name": "info", "value": {}}]),
    _decoded("Sudo", "sudo", [{"name": "call", "value": _decoded(
        "System", "remark", [{"name": "remark", "value": b"hello"}])}]),
    _decoded("Utility", "batch", [{"name": "calls", "value": [
        _decoded("System", "remark", [{"name": "remark", "value": b"a"}])]}]),
    SimpleNamespace(module="SubtensorModule", function="set_weights",
                    params={"netuid": 615, "dests": [1], "weights": [1], "version_key": 5}),
])
def test_control_a_readable_normal_call_still_passes(call):
    assert P.call_object_problems(call) == []
    assert P.forbidden_call_problems("SubtensorModule", "set_weights", call.get("call_args")
                                     if isinstance(call, dict) else call.params) == []


def test_control_burn_still_refused_in_decoded_args():
    call = _decoded("Sudo", "sudo", [{"name": "call", "value": _decoded(
        "Commitments", "sudo_set_commit_burn_config", [{"name": "netuid", "value": 57}])}])
    assert P.call_object_problems(call) != []


# == R1C-L1: duplicate case-folded call keys are refused =========================================================


@pytest.mark.parametrize("call", [
    {"call_module": "System", "CALL_MODULE": 123, "call_function": "remark", "call_args": []},
    {"call_module": "System", "call_function": "remark", "Call_Function": "remark", "call_args": []},
    {"call_module": "System", "call_function": "remark", "call_args": [], "Call_Args": {}},
])
def test_mustfail_duplicate_case_folded_call_keys_are_refused(call):
    assert P.call_object_problems(call) != []


# == R1C-L2: an unhashable match / on_match gives a RefusingGate, never a raw TypeError ============================


@pytest.mark.parametrize("field,value", [("match", ["exact"]), ("on_match", ["refuse"]), ("match", {"a": 1}),
                                         ("on_match", {"x": 1}), ("match", 1), ("on_match", None)])
def test_mustfail_an_unhashable_match_mode_gives_a_refusing_gate(tmp_path, field, value):
    from roa.common import sanctions as S

    doc = dict(RULE_DOC, **{field: value})
    data = tmp_path / "data"
    data.mkdir()
    rule_file = data / S.RULE_FILE_NAME
    rule_file.write_text(json.dumps({"rule": doc, "published_sha256": S.rule_sha256(doc)}))
    gate = S.gate_for_network("test", str(rule_file), _Reader())
    assert isinstance(gate, S.RefusingGate)
    with pytest.raises(S.SanctionsRefused):
        S.PublishedRule.load(doc, S.rule_sha256(doc))


# == R1C-L3: a known base_hash with the wrong base_version is refused at submit ==================================


def test_mustfail_a_one_key_narrow_with_a_known_base_hash_and_wrong_version_is_refused():
    gv, _, first = _opened()
    good = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first)
    bad = replace(good, signatures=(), base_version=2)
    bad = bad.with_signatures((_sign(KEY_A, bad),))
    before = set(gv.one_key_hashes("R1"))
    assert gv.submit(bad).applied is False
    assert set(gv.one_key_hashes("R1")) == before
    assert gv.effective_scope("R1") is not None  # v1 still in force; nothing was fenced


def test_control_a_truly_unknown_base_is_still_an_unknown_base_fence():
    gv, _, first = _opened()
    good = _rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first)
    bad = replace(good, signatures=(), base_hash="0x" + "ab" * 32)
    bad = bad.with_signatures((_sign(KEY_A, bad),))
    assert gv.submit(bad).applied is True and gv.effective_scope("R1") is None


def test_control_a_correct_one_key_narrow_still_applies():
    gv, _, first = _opened()
    assert gv.submit(_rec(2, "narrow", _scope(limit=50), keys=(KEY_A,), base=first)).applied is True
