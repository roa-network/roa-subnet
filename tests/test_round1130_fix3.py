"""Code round 2026-11-30, fix pass 3: large signing payloads, and the runtime read from our own node.

Part 1 - large payloads (no hash check). CheckedSigner.sign_unhashed reads and checks the call at the start of the
WHOLE signing payload, and only then makes the bytes the key signs (blake2b-256 when the payload is longer than 256
bytes). sign() and sign_unhashed() both refuse a 32-byte hash, also the hash of a payload that would pass: no hash
is accepted in place of the payload it stands for. Fix pass 5 (owner #13064 decision 1) BUILT the backend side of
that route with the SDK 11.3.2 names (chair's excerpt of executor.prepare_call / submit_signature and
codec.signature_payload_parts): BittensorBackend prepares the unsigned extrinsic of the checked send-time plan's call,
rebuilds the WHOLE payload from the codec's parts (call ++ extra ++ additional), lets CheckedSigner compare the call
part with the checked call BEFORE the payload longer than 256 bytes is hashed, and submits the signature with the
same prepared extrinsic. test_a_large_commit_is_sent_through_the_offline_signing_route is no longer xfail. Controls:
a small commit through execute() (a client without the route) is signed as before; a large commit through execute()
is still refused (nothing signed). The route's refusals are tested before any key signs. [A] Real SDK: OWED.

Part 2 - the runtime read on finney. Settings.runtime_read_endpoint (from the network file, listed in its
runtime_read_allowlist) is the node the runtime spec version is read from, on any network, finney included. The
node must be on mainnet's chain (its block-0 hash); not listed, not reachable, another chain or no version = no
runtime, so the call is not read and nothing is sent. Without a listed node, finney stays refused (fix pass 2).

Byte fixtures use the numbers of runtime spec 497 (TEST DATA). A fake node (rpc_request only), a stand-in SDK
client, throwaway keys in memory: no network, no key file. The node address is a reserved .invalid name.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from roa.common import Settings
from roa.common.chain import BittensorBackend
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.errors import ConfigError
from roa.common.keys import public_key_of
from roa.common.plancall import (
    COMMIT_FUNCTION,
    UNREADABLE,
    CallTable,
    CheckedSigner,
    PlanChangedAtSend,
    describe,
    signing_bytes,
    weights_call_problems,
)
from roa.common.testing import throwaway_keypair
from roa.economy.networks import parse_config

NETUID = 7
NODE = "wss://runtime-node.invalid:443"
OTHER_NODE = "wss://other-node.invalid:443"
FINNEY_FILE = Path(__file__).resolve().parents[1] / "config" / "networks" / "finney.json"

# -- spec 497 numbers: test data only --------------------------------------------------------------
PROXY, WEIGHTS_TYPE, SUBTENSOR, COMMIT_NO, PLAIN_NO = 16, 20, 7, 118, 119
#: Bytes after the call in a signing payload (era, nonce, tip, the signed extensions): their content is not read.
EXTENSIONS = bytes(78)
BIG = bytes(300)  # a commit this long makes the signing payload longer than 256 bytes
SMALL = bytes(40)


def _compact(count: int) -> bytes:
    if count < 64:
        return bytes([count << 2])
    assert count < 1 << 14
    return ((count << 2) | 1).to_bytes(2, "little")


def commit_call(netuid=NETUID, commit=SMALL, reveal_round=25_123_456, mecid=0) -> bytes:
    return (bytes([SUBTENSOR, COMMIT_NO]) + netuid.to_bytes(2, "little") + bytes([mecid]) + _compact(len(commit)) + commit
            + reveal_round.to_bytes(8, "little") + (4).to_bytes(2, "little"))


def plain_call(netuid=NETUID, dests=(1, 2), weights=(3, 4), version_key=5) -> bytes:
    return (bytes([SUBTENSOR, PLAIN_NO]) + netuid.to_bytes(2, "little") + b"\x00"
            + _compact(len(dests)) + b"".join(d.to_bytes(2, "little") for d in dests)
            + _compact(len(weights)) + b"".join(w.to_bytes(2, "little") for w in weights)
            + version_key.to_bytes(8, "little"))


def proxied(real: bytes, inner: bytes) -> bytes:
    return bytes([PROXY, 0, 0]) + real + bytes([1, WEIGHTS_TYPE]) + inner


def references(netuid, real_ss58):
    """What the chain's metadata would encode for plancall.reference_args(netuid)."""
    commit = commit_call(netuid, commit=b"\x01\x02\x03", reveal_round=6)
    return commit, plain_call(netuid), proxied(public_key_of(real_ss58), commit)


def _hash(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


class _Key:
    """The send's key: a throwaway address that records every payload it is asked to sign."""

    def __init__(self):
        self.ss58_address = throwaway_keypair().ss58_address
        self.public_key = public_key_of(self.ss58_address)
        self.signed: list = []

    def sign(self, payload):
        self.signed.append(bytes(payload))
        return b"\x00" * 64


# =========================================== part 1: large payloads, no hash check ================


def _signer(commit=BIG):
    validator = throwaway_keypair().ss58_address
    commit_ref, plain_ref, proxy_ref = references(NETUID, validator)
    table = CallTable.from_references(commit=commit_ref, plain=plain_ref, proxy=proxy_ref,
                                      real_public_key=public_key_of(validator), netuid=NETUID, spec_version=497)
    call = proxied(public_key_of(validator), commit_call(commit=commit))
    key = _Key()
    signer = CheckedSigner(key, table=table, checked=describe(call, table), proxy_for=validator)
    return signer, key, call, validator


def test_signing_bytes_follow_the_256_byte_rule():
    assert signing_bytes(bytes(256)) == bytes(256)
    assert signing_bytes(bytes(257)) == _hash(bytes(257))


def test_a_large_payload_is_checked_before_it_is_hashed():
    signer, key, call, _validator = _signer(BIG)
    payload = call + EXTENSIONS
    assert len(payload) > 256
    signer.sign_unhashed(payload)
    assert key.signed == [_hash(payload)], "the key must sign the hash of the WHOLE payload whose call was read"
    assert signer.signed == 1 and signer.refused == []


def test_a_small_payload_is_signed_as_it_is():
    signer, key, call, _validator = _signer(SMALL)
    payload = call + EXTENSIONS
    assert len(payload) <= 256
    signer.sign_unhashed(payload)
    assert key.signed == [payload]


@pytest.mark.parametrize("make", [
    pytest.param(lambda real: proxied(public_key_of(throwaway_keypair().ss58_address), commit_call(commit=BIG)),
                 id="another account"),
    pytest.param(lambda real: proxied(real, commit_call(netuid=8, commit=BIG)), id="another subnet"),
    pytest.param(lambda real: proxied(real, plain_call(dests=tuple(range(100)), weights=tuple(range(100)))),
                 id="the plain call"),
    pytest.param(lambda real: commit_call(commit=BIG), id="no proxy"),
])
def test_a_large_payload_with_another_call_is_refused_before_hashing(make):
    signer, key, _call, validator = _signer(BIG)
    payload = make(public_key_of(validator)) + EXTENSIONS
    assert len(payload) > 256
    with pytest.raises(PlanChangedAtSend):
        signer.sign_unhashed(payload)
    assert key.signed == [] and signer.refused, "a large payload that is not the checked call was signed"


def test_no_hash_is_accepted_in_place_of_the_payload():
    """The weaker check is not used: even the hash of a payload that WOULD pass is refused by both entries."""
    signer, key, call, _validator = _signer(BIG)
    hashed = _hash(call + EXTENSIONS)
    with pytest.raises(PlanChangedAtSend):
        signer.sign(hashed)
    with pytest.raises(PlanChangedAtSend):
        signer.sign_unhashed(hashed)
    assert key.signed == [] and signer.signed == 0


class _SdkClient:
    """A stand-in SDK 11.3.2 client (as in test_round1130_fix2_regress): plan() hands out plan_calls in turn;
    execute() builds its own call, asks the signer to sign the payload that starts with it (a payload longer than
    256 bytes is handed over as its 32-byte hash, as the substrate interface does), then submits.
    Fix pass 5: this class has NO offline-signing route (the backend sends through execute()); _OfflineSdkClient
    below has it, with the SDK's names."""

    def __init__(self, *plan_calls, execute_call=None):
        self.plan_calls = list(plan_calls)
        self.execute_call = execute_call
        self.planned = 0
        self.executed = 0
        self.submitted: list = []
        self.closed = False

    def plan(self, intent, signer, **kwargs):
        call = self.plan_calls[min(self.planned, len(self.plan_calls) - 1)]
        self.planned += 1
        return SimpleNamespace(ok=True, call=call, to_dict=lambda: {"op": "set_weights", "ok": True, "violations": []})

    def execute(self, intent, signer, **kwargs):
        self.executed += 1
        call = self.execute_call if self.execute_call is not None else self.plan_calls[-1]
        payload = bytes(call) + EXTENSIONS
        if len(payload) > 256:
            payload = _hash(payload)
        signer.sign(payload)
        self.submitted.append(call)
        return SimpleNamespace(success=True, message=None, block_hash="0x01", extrinsic_id="1-1", error=None)

    def close(self):
        self.closed = True


from _fix6_unsigned import ERA_HASH, make_unsigned, whole_payload  # noqa: E402  (fix pass 6: real UnsignedExtrinsic shape)


# fix pass 6: the _Codec stand-in is gone (the real SDK 11.3.2 UnsignedExtrinsic route has no codec to find).


class _OfflineSdkClient(_SdkClient):
    """Fix pass 6: the stand-in with the SDK 11.3.2 offline-signing route, by the SDK's names and keywords:
    prepare_call(call, *, address, crypto_type, nonce, period, tip, metadata_hash) -> an UnsignedExtrinsic with EXACTLY
    the real fields (tests/_fix6_unsigned.FakeUnsignedExtrinsic: call_data, NO .call, NO codec), and
    submit_signature(unsigned, signature, *, policy, wait_for_inclusion, wait_for_finalization).
    (Fix pass 5's stand-in carried .call and a .codec on the client: the real SDK has neither - T5b run 2.)
    prepared_call: the SDK prepares another call than the one handed in; changes / drop: edit the unsigned fields
    AFTER its payload is made; pieces: replace (extra, additional) BEFORE the payload is made."""

    def __init__(self, *plan_calls, prepared_call=None, changes=None, drop=(), pieces=None):
        super().__init__(*plan_calls)
        self.prepared_call = prepared_call
        self.changes = dict(changes or {})
        self.drop = tuple(drop)
        self.pieces = pieces
        self.prepared: list = []
        self.unsigned: list = []
        self.signatures: list = []
        self.policies: list = []

    def prepare_call(self, call, *, address, crypto_type=1, nonce=None, period=64, tip=0, metadata_hash=None):
        self.prepared.append({"call": bytes(call), "address": address, "crypto_type": crypto_type, "tip": tip,
                              "period": period})
        chosen = bytes(call) if self.prepared_call is None else self.prepared_call
        extra, additional = self.pieces if self.pieces is not None else (None, None)
        options = {"address": address, "public_key": public_key_of(address), "period": period, "extra": extra,
                   "additional": additional, "tip": tip, "metadata_hash": metadata_hash}
        options.update(self.changes)  # an override replaces the default instead of being passed twice
        unsigned = make_unsigned(chosen, **options)
        for name in self.drop:
            delattr(unsigned, name)
        self.unsigned.append(unsigned)
        return unsigned

    def submit_signature(self, unsigned, signature, *, policy=None, wait_for_inclusion=True,
                         wait_for_finalization=True):
        self.submitted.append(unsigned.call_data)
        self.signatures.append(signature)
        self.policies.append(policy)
        return SimpleNamespace(success=True, message=None, block_hash="0x01", extrinsic_id="1-1", error=None)


def _backend(client, settings=None, *, runtime=497):
    backend = BittensorBackend(settings or Settings(network="local", netuid=NETUID), client=client)
    backend._weights_intent = lambda *args: "intent"
    backend._weights_policy = lambda netuid: "policy"
    backend._weights_raw_policy = lambda netuid: "raw-policy"
    backend._reference_calls = references
    if runtime is not None:
        backend._runtime_identity = lambda: runtime
    return backend


def _plan_and_send(commit, client_cls=_SdkClient, **options):
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=commit))
    client = client_cls(call, **options)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    assert report["call"] is not None, report.get("call_unreadable")
    outcome = backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    return outcome, client, key, call


def test_control_a_small_commit_is_signed_at_the_sdk_step():
    """The harness of the placeholder below: with a payload of 256 bytes or less the same send goes through today."""
    outcome, client, key, call = _plan_and_send(SMALL)
    assert outcome["success"] is True and outcome["signed_calls_checked"] == 1
    assert key.signed == [call + EXTENSIONS] and client.submitted == [call]


def test_control_a_large_commit_through_execute_is_still_refused():
    """Fix pass 5 control: a client WITHOUT the offline-signing route hands the key a 32-byte hash: refused as before."""
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _SdkClient(call)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PlanChangedAtSend):
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == []


def test_a_large_commit_is_sent_through_the_offline_signing_route():
    """Fix pass 5: was a strict xfail placeholder (fix pass 3 Q1); the route is built, so the mark is removed."""
    outcome, client, key, call = _plan_and_send(BIG, _OfflineSdkClient)
    assert len(call + EXTENSIONS) > 256
    whole = whole_payload(client.unsigned[0])
    assert len(whole) > 256 and whole.startswith(call)
    assert key.signed == [_hash(whole)], "the key signs the hash of the whole payload whose call was read"
    assert client.submitted == [call] and outcome["success"] is True
    assert outcome["signed_calls_checked"] == 1 and client.executed == 0, "execute() is not used on the route"
    assert client.prepared == [{"call": call, "address": key.ss58_address, "crypto_type": 1, "tip": 0, "period": 64}], \
        "the checked send-time plan's own call is prepared for the send key's address, with no tip, era period 64"
    assert client.unsigned[0].era_block_hash == ERA_HASH and client.unsigned[0].payload == _hash(whole)
    assert client.signatures == [b"\x00" * 64] and client.policies == ["raw-policy"]


def test_a_small_commit_on_the_route_is_signed_as_it_is():
    outcome, client, key, call = _plan_and_send(SMALL, _OfflineSdkClient)
    assert key.signed == [whole_payload(client.unsigned[0])] and client.submitted == [call] and outcome["success"] is True


def _other_call():
    return proxied(public_key_of(throwaway_keypair().ss58_address), commit_call(commit=BIG))


@pytest.mark.parametrize("options", [
    pytest.param(lambda: {"prepared_call": _other_call()}, id="the SDK prepares another account's call"),
    pytest.param(lambda: {"prepared_call": proxied(bytes(32), commit_call(netuid=8, commit=BIG))}, id="another subnet"),
    pytest.param(lambda: {"changes": {"call_data": _other_call()}}, id="call_data swapped after the payload was made"),
    pytest.param(lambda: {"changes": {"included_in_extrinsic": "0x00"}}, id="a piece that is not bytes"),
    pytest.param(lambda: {"changes": {"included_in_signed_data": b""}}, id="the signed data piece emptied"),
    pytest.param(lambda: {"changes": {"payload": _hash(b"another payload" * 30)}},
                 id="the SDK's own payload is not its pieces"),
    pytest.param(lambda: {"changes": {"era": {"current": 1_000, "period": 128}}}, id="era period 128"),
    pytest.param(lambda: {"changes": {"era": "00"}}, id="an immortal era"),
    pytest.param(lambda: {"changes": {"tip": 5}}, id="a tip"),
    pytest.param(lambda: {"changes": {"nonce": None}}, id="no nonce value"),
    pytest.param(lambda: {"drop": ("era_block_hash",)}, id="no era block hash"),
    pytest.param(lambda: {"changes": {"call_data": None}}, id="no call_data"),
    pytest.param(lambda: {"drop": ("included_in_signed_data",)}, id="no signed data piece"),
])
def test_the_route_refuses_before_any_key_signs(options):
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _OfflineSdkClient(call, **options())
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    assert report["call"] is not None, report.get("call_unreadable")
    with pytest.raises(PlanChangedAtSend) as caught:
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == [] and client.executed == 0, "signed or sent after a refusal"
    assert "nothing is signed" in str(caught.value)


def test_the_route_refuses_pieces_that_do_not_carry_the_genesis():
    """Fix pass 6 (was: refuses without a codec; the route no longer looks for one): pieces whose signed data does
    not carry the prepared genesis hash are refused, even when the SDK's own payload matches them."""
    from _fix6_unsigned import extension_bytes, signed_data
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _OfflineSdkClient(call, pieces=(extension_bytes(), signed_data(genesis="0x" + "33" * 32)))
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PlanChangedAtSend):
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == [] and client.executed == 0


class _AsyncOfflineClient(_OfflineSdkClient):
    async def prepare_call(self, call, **kwargs):  # fix pass 6: awaited now; a None result is still refused
        return None


def test_an_asynchronous_route_is_refused_before_signing():
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _AsyncOfflineClient(call)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PlanChangedAtSend):
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == [] and client.executed == 0


def test_the_route_still_reads_the_call_at_the_signing_step():
    """The send-time plan and the prepared call agree, but they are not the checked call: CheckedSigner refuses
    before hashing (the preflight is bypassed here to reach the signing step alone)."""
    validator = throwaway_keypair().ss58_address
    checked = proxied(public_key_of(validator), commit_call(commit=BIG))
    other = proxied(public_key_of(validator), commit_call(netuid=8, commit=BIG))
    client = _OfflineSdkClient(checked)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    commit_ref, plain_ref, proxy_ref = references(NETUID, validator)
    table = CallTable.from_references(commit=commit_ref, plain=plain_ref, proxy=proxy_ref,
                                      real_public_key=public_key_of(validator), netuid=NETUID, spec_version=497)
    backend._check_call_at_send = lambda *args, **kwargs: (table, SimpleNamespace(call=other))
    with pytest.raises(PlanChangedAtSend) as caught:
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == [] and client.executed == 0
    assert client.prepared and "not the call that was checked" in str(caught.value), "refused at the signing step"


# =========================================== part 2: the runtime read from our own node ===========


class _FakeNode:
    """A node as the substrate interface shows it to SubstrateBlockSource: rpc_request only."""

    def __init__(self, genesis=MAINNET_GENESIS_HASH, spec=497):
        self.genesis = genesis
        self.spec = spec
        self.down = False
        self.calls: list = []
        self.closed = False

    def rpc_request(self, method, params):
        self.calls.append((method, list(params)))
        if self.down:
            raise ConnectionError("the node stopped answering")
        if method == "chain_getBlockHash" and list(params) == [0]:
            return {"result": self.genesis}
        if method == "state_getRuntimeVersion":
            return {"result": {} if self.spec is None else {"specVersion": self.spec}}
        return {"error": f"{method} is not served by this fake"}

    def close(self):
        self.closed = True


def _finney(read_node=True, allowlist=None):
    extra = {}
    if read_node:
        extra = {"runtime_read_endpoint": NODE, "runtime_read_allowlist": (NODE,) if allowlist is None else allowlist}
    return Settings(network="finney", netuid=NETUID, **extra)


def _finney_backend(node=None, *, read_node=True, unreachable=False, client=None):
    backend = _backend(client or _SdkClient(None), _finney(read_node), runtime=None)  # the REAL runtime read
    opened: list = []

    def factory(url):
        opened.append(url)
        if unreachable:
            raise ConnectionError("no route to the node")
        return node

    backend._runtime_substrate_factory = factory
    return backend, opened


def test_settings_take_the_read_node_only_from_the_allow_list():
    settings = Settings(network="finney", runtime_read_endpoint=NODE, runtime_read_allowlist=[NODE, OTHER_NODE])
    assert settings.runtime_read_allowlist == (NODE, OTHER_NODE)
    with pytest.raises(ConfigError):
        Settings(network="finney", runtime_read_endpoint=NODE)  # no allow-list
    with pytest.raises(ConfigError):
        Settings(network="finney", runtime_read_endpoint=NODE, runtime_read_allowlist=(OTHER_NODE,))
    with pytest.raises(ConfigError):
        Settings(network="finney", runtime_read_allowlist=("https://runtime-node.invalid",))
    with pytest.raises(ConfigError):
        Settings(network="finney", runtime_read_allowlist=NODE)  # one text, not a list
    with pytest.raises(ConfigError):
        Settings(network="finney", endpoint=NODE)  # fix pass 4: a finney endpoint only as the listed own node


def _finney_raw() -> dict:
    return json.loads(FINNEY_FILE.read_text(encoding="utf-8"))


def test_the_shipped_mainnet_file_names_no_read_node():
    config = parse_config(_finney_raw())
    assert config.runtime_read_endpoint is None and config.runtime_read_allowlist == ()
    out = config.to_dict()
    assert "runtime_read_endpoint" not in out and "runtime_read_allowlist" not in out


def test_the_network_file_carries_the_read_node_and_its_allow_list():
    raw = dict(_finney_raw(), runtime_read_endpoint=NODE, runtime_read_allowlist=[NODE])
    config = parse_config(raw)
    settings = config.settings()
    assert settings.runtime_read_endpoint == NODE and settings.runtime_read_allowlist == (NODE,)
    assert settings.endpoint is None  # the file's endpoint stays null on finney
    # fix pass 4 (CHANGED BY DESIGN): the plan and the send now go through the listed own node too (gated)
    assert settings.chain_endpoint == NODE
    assert parse_config(config.to_dict()) == config


@pytest.mark.parametrize("change", [
    pytest.param({"runtime_read_endpoint": NODE}, id="no allow-list"),
    pytest.param({"runtime_read_endpoint": NODE, "runtime_read_allowlist": [OTHER_NODE]}, id="not listed"),
    pytest.param({"runtime_read_allowlist": ["http://runtime-node.invalid"]}, id="not a ws address"),
    pytest.param({"runtime_read_allowlist": [NODE, NODE]}, id="listed twice"),
    pytest.param({"runtime_read_allowlist": NODE}, id="one text, not a list"),
])
def test_the_network_file_refuses_a_read_node_outside_its_allow_list(change):
    with pytest.raises(ConfigError):
        parse_config(dict(_finney_raw(), **change))


def test_finney_runtime_is_read_from_the_listed_node_only():
    node = _FakeNode()
    backend, opened = _finney_backend(node)
    assert backend._read_identity() == (497, None)
    assert backend._read_identity() == (497, None)
    assert opened == [NODE], "the listed node is opened once"
    assert {method for method, _params in node.calls} <= {"chain_getBlockHash", "state_getRuntimeVersion"}, \
        "the read node is used for the genesis check and the runtime version only"
    backend.close()
    assert node.closed is True


@pytest.mark.parametrize("case", ["no listed node", "node unreachable", "another chain", "no version"])
def test_finney_runtime_is_unknown_without_a_good_listed_node(case):
    node = _FakeNode()
    options = {}
    if case == "no listed node":
        options["read_node"] = False
    elif case == "node unreachable":
        options["unreachable"] = True
    elif case == "another chain":
        node.genesis = "0x" + "11" * 32
    else:
        node.spec = None
    backend, _opened = _finney_backend(node, **options)
    value, reason = backend._read_identity()
    assert value is None and reason


def test_a_local_read_node_must_be_on_the_backends_chain():
    genesis = "0x" + "ab" * 32
    node = _FakeNode(genesis=genesis)
    settings = Settings(network="local", netuid=NETUID, runtime_read_endpoint=NODE, runtime_read_allowlist=(NODE,))
    backend = _backend(_SdkClient(None), settings, runtime=None)
    backend._runtime_substrate_factory = lambda url: node
    backend.genesis_hash = lambda: genesis
    assert backend._read_identity() == (497, None)
    other = _backend(_SdkClient(None), settings, runtime=None)
    other._runtime_substrate_factory = lambda url: _FakeNode(genesis="0x" + "cd" * 32)
    other.genesis_hash = lambda: genesis
    assert other._read_identity()[0] is None


def _finney_plan(read_node=True, node=None, commit=SMALL):
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=commit))
    client = _SdkClient(call)
    backend, _opened = _finney_backend(node or _FakeNode(), read_node=read_node, client=client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    return backend, client, key, validator, call, report


def test_a_finney_plan_call_is_read_with_the_listed_node():
    _backend_, _client, _key, validator, _call, report = _finney_plan()
    assert report["call"] is not None, report.get("call_unreadable")
    assert report["call"]["function"] == COMMIT_FUNCTION and report["call"]["spec_version"] == 497
    assert weights_call_problems(report["call"], expected_function=COMMIT_FUNCTION, proxy_for=validator,
                                 expected_args={"netuid": NETUID, "mecid": 0}) == []


def test_a_finney_plan_without_the_read_node_is_refused():
    _backend_, _client, _key, validator, _call, report = _finney_plan(read_node=False)
    assert report["call"] is None and report["call_unreadable"]
    assert weights_call_problems(report["call"], expected_function=COMMIT_FUNCTION, proxy_for=validator) == [UNREADABLE]


def test_a_finney_send_goes_through_with_the_listed_node():
    backend, client, key, validator, call, report = _finney_plan()
    outcome = backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert outcome["success"] is True and client.submitted == [call] and key.signed == [call + EXTENSIONS]


def test_a_finney_send_is_refused_when_the_read_node_stops_answering():
    node = _FakeNode()
    backend, client, key, validator, _call, report = _finney_plan(node=node)
    assert report["call"] is not None
    node.down = True
    with pytest.raises(PlanChangedAtSend):
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert client.executed == 0 and key.signed == [] and client.submitted == []
