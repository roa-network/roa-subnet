"""Code round 2026-11-30, fix pass 3: regressions that run on BOTH trees.

This file imports ONLY names that work-fp2-snapshot/ (the fix-pass-2 tree) already has, so it runs unchanged on
both: copy it into a scratch copy of work-fp2-snapshot/ and run it there, then run it in work/. The settings are a
plain object with the two fix-pass-3 names (fix pass 2's Settings does not take them), and the fake node is set
on the backend as a plain attribute (_runtime_substrate_factory), which fix pass 2 never reads.

Expected (per test; "fp2" = work-fp2-snapshot/, "work" = this pass):

| Test | fp2 | work | The fp2 behaviour it catches |
|---|---|---|---|
| test_finney_runtime_is_read_from_the_listed_node | FAILS: (None, reason) | passes | finney had no way to read the runtime: every finney send refused |
| test_a_finney_plan_call_is_read_with_the_listed_node | FAILS: call is None | passes | same, through the real plan path |
| test_a_large_payload_has_a_route_that_reads_the_call_before_hashing | FAILS: no such route | passes | a payload over 256 bytes could only be refused |
| test_control_finney_without_a_listed_node_is_refused | passes | passes | control: no listed node = nothing read (fail closed) |
| test_control_a_hash_is_never_signed | passes | passes | control: the hash of a good payload is refused at sign() |

An ERROR (not an assertion failure) on either tree is a fault of this harness: report it as one.
Byte fixtures use the numbers of runtime spec 497 (TEST DATA). No network, no key file.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from roa.common.chain import BittensorBackend
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.keys import public_key_of
from roa.common.plancall import COMMIT_FUNCTION, CallTable, CheckedSigner, PlanChangedAtSend, describe
from roa.common.testing import throwaway_keypair

NETUID = 7
NODE = "wss://runtime-node.invalid:443"
PROXY, WEIGHTS_TYPE, SUBTENSOR, COMMIT_NO, PLAIN_NO = 16, 20, 7, 118, 119
EXTENSIONS = bytes(78)


def _compact(count: int) -> bytes:
    if count < 64:
        return bytes([count << 2])
    return ((count << 2) | 1).to_bytes(2, "little")


def commit_call(netuid=NETUID, commit=bytes(40), reveal_round=25_123_456) -> bytes:
    return (bytes([SUBTENSOR, COMMIT_NO]) + netuid.to_bytes(2, "little") + b"\x00" + _compact(len(commit)) + commit
            + reveal_round.to_bytes(8, "little") + (4).to_bytes(2, "little"))


def plain_call(netuid=NETUID) -> bytes:
    return (bytes([SUBTENSOR, PLAIN_NO]) + netuid.to_bytes(2, "little") + b"\x00" + _compact(2) + (1).to_bytes(2, "little")
            + (2).to_bytes(2, "little") + _compact(2) + (3).to_bytes(2, "little") + (4).to_bytes(2, "little")
            + (5).to_bytes(8, "little"))


def proxied(real: bytes, inner: bytes) -> bytes:
    return bytes([PROXY, 0, 0]) + real + bytes([1, WEIGHTS_TYPE]) + inner


def references(netuid, real_ss58):
    commit = commit_call(netuid, commit=b"\x01\x02\x03", reveal_round=6)
    return commit, plain_call(netuid), proxied(public_key_of(real_ss58), commit)


class _Key:
    def __init__(self):
        self.ss58_address = throwaway_keypair().ss58_address
        self.public_key = public_key_of(self.ss58_address)
        self.signed: list = []

    def sign(self, payload):
        self.signed.append(bytes(payload))
        return b"\x00" * 64


class _Node:
    def __init__(self):
        self.calls: list = []

    def rpc_request(self, method, params):
        self.calls.append(method)
        if method == "chain_getBlockHash" and list(params) == [0]:
            return {"result": MAINNET_GENESIS_HASH}
        if method == "state_getRuntimeVersion":
            return {"result": {"specVersion": 497}}
        return {"error": "not served"}

    def close(self):
        pass


class _Client:
    def __init__(self, call=None):
        self.call = call

    def plan(self, intent, signer, **kwargs):
        return SimpleNamespace(ok=True, call=self.call, to_dict=lambda: {"op": "set_weights", "ok": True})

    def close(self):
        pass


def _finney_backend(listed=True, call=None):
    settings = SimpleNamespace(network="finney", endpoint=None, netuid=NETUID,
                               runtime_read_endpoint=NODE if listed else None,
                               runtime_read_allowlist=(NODE,) if listed else ())
    backend = BittensorBackend(settings, client=_Client(call))
    backend._runtime_substrate_factory = lambda url: _Node()
    backend._weights_intent = lambda *args: "intent"
    backend._weights_policy = lambda netuid: "policy"
    backend._reference_calls = references
    return backend


def test_finney_runtime_is_read_from_the_listed_node():
    assert _finney_backend()._read_identity() == (497, None)


def test_a_finney_plan_call_is_read_with_the_listed_node():
    validator = throwaway_keypair().ss58_address
    backend = _finney_backend(call=proxied(public_key_of(validator), commit_call()))
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=_Key(), proxy_for=validator)
    assert report["call"] is not None and report["call"]["function"] == COMMIT_FUNCTION


def test_control_finney_without_a_listed_node_is_refused():
    validator = throwaway_keypair().ss58_address
    backend = _finney_backend(listed=False, call=proxied(public_key_of(validator), commit_call()))
    assert backend._read_identity()[0] is None
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=_Key(), proxy_for=validator)
    assert report["call"] is None


def _signer():
    validator = throwaway_keypair().ss58_address
    commit_ref, plain_ref, proxy_ref = references(NETUID, validator)
    table = CallTable.from_references(commit=commit_ref, plain=plain_ref, proxy=proxy_ref,
                                      real_public_key=public_key_of(validator), netuid=NETUID, spec_version=497)
    call = proxied(public_key_of(validator), commit_call(commit=bytes(300)))
    key = _Key()
    return CheckedSigner(key, table=table, checked=describe(call, table), proxy_for=validator), key, call


def test_a_large_payload_has_a_route_that_reads_the_call_before_hashing():
    signer, key, call = _signer()
    payload = call + EXTENSIONS
    route = getattr(signer, "sign_unhashed", None)
    assert route is not None, "no signing route reads the call of a payload longer than 256 bytes before hashing"
    route(payload)
    assert key.signed == [hashlib.blake2b(payload, digest_size=32).digest()]


def test_control_a_hash_is_never_signed():
    signer, key, call = _signer()
    with pytest.raises(PlanChangedAtSend):
        signer.sign(hashlib.blake2b(call + EXTENSIONS, digest_size=32).digest())
    assert key.signed == []
