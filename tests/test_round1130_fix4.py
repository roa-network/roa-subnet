"""Code round 2026-11-30, fix pass 4: our own finney node for the runtime read AND the send, gated.

On finney the node named in Settings.runtime_read_endpoint (from the network file, listed in its
runtime_read_allowlist) is now also the node the SDK client plans and sends through (Settings.chain_endpoint) and the
block reader's node. It is used only when it passes BittensorBackend.own_node_gate: it is listed, it can be reached,
its block-0 hash (read again at every gate) is mainnet's genesis as pinned in the code (FINNEY_GENESIS_PINNED, which
must also equal the installed SDK's value), its runtime version is readable, and at send time it runs exactly the
runtime the checked planned call was read at. Every other case is refused before the SDK client connects (client())
or before anything is planned again or signed (_execute_checked: PlanChangedAtSend). Any other finney endpoint is
refused by Settings as before.

This file imports ONLY names the fix-pass-3 tree already has (the pinned genesis is written here as a literal), so it
runs unchanged on both trees. Expected ("fp3" = a copy of the fix-pass-3 tree, "work" = this pass):

| Test | fp3 | work |
|---|---|---|
| test_the_pinned_genesis_is_mainnets | FAILS (no pinned constant) | passes |
| test_settings_take_a_finney_endpoint_only_as_the_listed_own_node | FAILS (ConfigError) | passes |
| test_control_settings_refuse_any_other_finney_endpoint[2 cases] | passes x2 | passes x2 |
| test_reports_never_show_the_own_nodes_address | FAILS (ConfigError) | passes |
| test_correct_genesis_allowed_the_client_connects_to_the_own_node | FAILS (client opens the SDK's finney) | passes |
| test_wrong_genesis_refused_before_the_client_connects | FAILS (no gate) | passes |
| test_unreachable_refused_before_the_client_connects | FAILS (no gate) | passes |
| test_the_clients_own_connection_must_show_the_pinned_genesis | FAILS (no check) | passes |
| test_control_finney_without_an_own_node_uses_the_sdk_endpoint | passes | passes |
| test_the_gate_allows_the_correct_genesis | FAILS (no own_node_gate) | passes |
| test_the_gate_refuses[5 cases] | FAILS x5 (no own_node_gate) | passes x5 |
| test_a_send_through_the_own_node_with_the_correct_genesis | FAILS (no own_node in the outcome) | passes |
| test_a_send_is_refused_when_the_node_shows_another_genesis_after_the_plan | FAILS (sent) | passes |
| test_a_send_is_refused_when_the_node_is_unreachable_after_the_plan | passes (refused later) | passes |
| test_a_send_is_refused_before_any_plan_when_the_runtime_moved | FAILS (planned again first) | passes |
| test_a_send_is_refused_when_the_checked_call_names_no_runtime | FAILS (planned again first) | passes |
| test_a_plan_through_a_wrong_genesis_node_reads_no_call | passes (fp3 already) | passes |
| test_the_block_reader_on_finney_reads_the_gated_node | FAILS (ChainUnavailable) | passes |
| test_deploy_names_the_one_line_and_it_loads | FAILS (no line, no chain_endpoint) | passes |
| test_control_the_shipped_mainnet_file_names_no_node | passes | passes |

fp3: 19 failed, 6 passed (parametrized cases counted one by one); work: 25 passed. An ERROR (not an assertion failure)
on either tree is a fault of this harness: report it as one.
A fake node (rpc_request only), a stand-in SDK client, a stand-in bt.Subtensor (monkeypatch), throwaway keys in
memory: no network, no key file. The node address is a reserved .invalid name. Byte fixtures use the numbers of
runtime spec 497 (TEST DATA).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import bittensor
import pytest

import roa.common.chain as chain_module
import roa.common.config as config_module
from roa.common import Settings
from roa.common.chain import BittensorBackend
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.errors import ChainUnavailable, ConfigError
from roa.common.keys import public_key_of
from roa.common.plancall import PlanChangedAtSend
from roa.common.testing import throwaway_keypair
from roa.economy.networks import parse_config

#: Mainnet's genesis hash as the owner's brief gives it (a public chain constant).
PINNED = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
NETUID = 7
NODE = "wss://own-finney-node.invalid:443"
OTHER_NODE = "wss://other-node.invalid:443"
ROOT = Path(__file__).resolve().parents[1]
FINNEY_FILE = ROOT / "config" / "networks" / "finney.json"
DEPLOY = ROOT / "docs" / "DEPLOY.md"
#: The one line DEPLOY.md tells the operator to add to the server's copy of the mainnet file (placeholder address).
DEPLOY_LINE = ('"runtime_read_endpoint": "wss://OWN-FINNEY-NODE:PORT", '
               '"runtime_read_allowlist": ["wss://OWN-FINNEY-NODE:PORT"],')

# -- spec 497 numbers: test data only --------------------------------------------------------------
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


class _FakeNode:
    """Our own node as the substrate interface shows it to SubstrateBlockSource: rpc_request only."""

    def __init__(self, genesis=PINNED, spec=497):
        self.genesis = genesis
        self.spec = spec
        self.down = False
        self.calls: list = []
        self.closed = False

    def rpc_request(self, method, params):
        self.calls.append(method)
        if self.down:
            raise ConnectionError("the node stopped answering")
        if method == "chain_getBlockHash" and list(params) == [0]:
            return {"result": self.genesis}
        if method == "state_getRuntimeVersion":
            return {"result": {} if self.spec is None else {"specVersion": self.spec}}
        return {"error": f"{method} is not served by this fake"}

    def close(self):
        self.closed = True


class _SdkClient:
    """A stand-in SDK client: plan() hands out the call; execute() asks the signer to sign a payload that starts with
    the call (<= 256 bytes here), then submits."""

    def __init__(self, call):
        self.call = call
        self.planned = 0
        self.executed = 0
        self.submitted: list = []

    def plan(self, intent, signer, **kwargs):
        self.planned += 1
        return SimpleNamespace(ok=True, call=self.call, to_dict=lambda: {"op": "set_weights", "ok": True, "violations": []})

    def execute(self, intent, signer, **kwargs):
        self.executed += 1
        signer.sign(bytes(self.call) + EXTENSIONS)
        self.submitted.append(self.call)
        return SimpleNamespace(success=True, message=None, block_hash="0x01", extrinsic_id="1-1", error=None)

    def close(self):
        pass


def _finney_settings():
    return Settings(network="finney", netuid=NETUID, runtime_read_endpoint=NODE, runtime_read_allowlist=(NODE,))


def _backend(node=None, *, client=None, settings=None, unreachable=False):
    backend = BittensorBackend(settings or _finney_settings(), client=client)
    backend._weights_intent = lambda *args: "intent"
    backend._weights_policy = lambda netuid: "policy"
    backend._reference_calls = references
    opened: list = []

    def factory(url):
        opened.append(url)
        if unreachable:
            raise ConnectionError("no route to the node")
        return node

    backend._runtime_substrate_factory = factory  # on the instance (fix pass 3 Q4(c))
    return backend, opened


def _patch_subtensor(monkeypatch, genesis=PINNED):
    made: list = []

    class _FakeSubtensor:
        def __init__(self, target):
            self.target = target
            self.closed = False
            made.append(self)

        def block_info(self, number):
            assert number == 0
            return SimpleNamespace(hash=genesis)

        def close(self):
            self.closed = True

    monkeypatch.setattr(bittensor, "Subtensor", _FakeSubtensor)
    return made


# =========================================== settings ================================================


def test_the_pinned_genesis_is_mainnets():
    assert getattr(config_module, "FINNEY_GENESIS_PINNED", None) == PINNED
    assert MAINNET_GENESIS_HASH == PINNED, "the installed SDK's mainnet genesis is not the pinned one"


def test_settings_take_a_finney_endpoint_only_as_the_listed_own_node():
    settings = Settings(network="finney", endpoint=NODE, runtime_read_endpoint=NODE, runtime_read_allowlist=(NODE,))
    assert settings.chain_endpoint == NODE
    assert _finney_settings().chain_endpoint == NODE  # the file's endpoint stays null; the own node is used
    assert Settings(network="finney").chain_endpoint is None  # no own node: the SDK's own endpoint
    assert Settings(network="local", endpoint="ws://127.0.0.1:9944").chain_endpoint == "ws://127.0.0.1:9944"


@pytest.mark.parametrize("extra", [
    pytest.param({}, id="no own node"),
    pytest.param({"runtime_read_endpoint": NODE, "runtime_read_allowlist": (NODE,)}, id="another address"),
])
def test_control_settings_refuse_any_other_finney_endpoint(extra):
    with pytest.raises(ConfigError):
        Settings(network="finney", endpoint=OTHER_NODE, **extra)


def test_reports_never_show_the_own_nodes_address():
    settings = Settings(network="finney", endpoint=NODE, runtime_read_endpoint=NODE, runtime_read_allowlist=(NODE,))
    assert NODE not in json.dumps(settings.public_summary())
    assert settings.public_summary()["endpoint"] is not None


# =========================================== the SDK client ==========================================


def test_correct_genesis_allowed_the_client_connects_to_the_own_node(monkeypatch):
    made = _patch_subtensor(monkeypatch)
    backend, opened = _backend(_FakeNode())
    client = backend.client()
    assert [one.target for one in made] == [NODE] and client is made[0]
    assert opened == [NODE]


def test_wrong_genesis_refused_before_the_client_connects(monkeypatch):
    made = _patch_subtensor(monkeypatch)
    backend, _opened = _backend(_FakeNode(genesis="0x" + "11" * 32))
    with pytest.raises(ChainUnavailable):
        backend.client()
    assert made == [], "the SDK client connected to a node that is not on mainnet's chain"


def test_unreachable_refused_before_the_client_connects(monkeypatch):
    made = _patch_subtensor(monkeypatch)
    backend, _opened = _backend(None, unreachable=True)
    with pytest.raises(ChainUnavailable):
        backend.client()
    assert made == []


def test_the_clients_own_connection_must_show_the_pinned_genesis(monkeypatch):
    made = _patch_subtensor(monkeypatch, genesis="0x" + "22" * 32)
    backend, _opened = _backend(_FakeNode())
    with pytest.raises(ChainUnavailable):
        backend.client()
    assert len(made) == 1 and made[0].closed is True and backend._client is None


def test_control_finney_without_an_own_node_uses_the_sdk_endpoint(monkeypatch):
    made = _patch_subtensor(monkeypatch)
    backend = BittensorBackend(Settings(network="finney", netuid=NETUID))
    backend.client()
    assert [one.target for one in made] == ["finney"]


# =========================================== the gate =================================================


def test_the_gate_allows_the_correct_genesis():
    node = _FakeNode()
    backend, _opened = _backend(node)
    assert backend.own_node_gate() == 497
    assert backend.own_node_gate(expected_spec=497) == 497
    assert set(node.calls) <= {"chain_getBlockHash", "state_getRuntimeVersion"}, "the gate only reads"


@pytest.mark.parametrize("case", ["wrong genesis", "unreachable", "not listed", "no version", "sdk genesis not pinned"])
def test_the_gate_refuses(case, monkeypatch):
    node = _FakeNode()
    options: dict = {}
    if case == "wrong genesis":
        node.genesis = "0x" + "11" * 32
    elif case == "unreachable":
        options["unreachable"] = True
    elif case == "not listed":
        options["settings"] = SimpleNamespace(network="finney", endpoint=None, netuid=NETUID,
                                              runtime_read_endpoint=NODE, runtime_read_allowlist=(OTHER_NODE,))
    elif case == "no version":
        node.spec = None
    else:
        monkeypatch.setattr(chain_module, "MAINNET_GENESIS_HASH", "0x" + "33" * 32)
    backend, _opened = _backend(node, **options)
    with pytest.raises(ChainUnavailable):
        backend.own_node_gate()


# =========================================== plan and send ============================================


def _plan(node):
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call())
    client = _SdkClient(call)
    backend, _opened = _backend(node, client=client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    return backend, client, key, validator, call, report


def _send(backend, key, validator, checked):
    return backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=checked)


def test_a_send_through_the_own_node_with_the_correct_genesis():
    backend, client, key, validator, call, report = _plan(_FakeNode())
    assert report["call"] is not None, report.get("call_unreadable")
    outcome = _send(backend, key, validator, report["call"])
    assert outcome["success"] is True and client.submitted == [call] and key.signed == [call + EXTENSIONS]
    assert outcome["own_node"] == {"genesis": PINNED, "spec_version": 497}
    assert NODE not in json.dumps(outcome, default=str)


def test_a_send_is_refused_when_the_node_shows_another_genesis_after_the_plan():
    node = _FakeNode()
    backend, client, key, validator, _call, report = _plan(node)
    assert report["call"] is not None
    node.genesis = "0x" + "44" * 32  # the same address now answers for another chain
    with pytest.raises(PlanChangedAtSend):
        _send(backend, key, validator, report["call"])
    assert client.executed == 0 and key.signed == [] and client.submitted == []


def test_a_send_is_refused_when_the_node_is_unreachable_after_the_plan():
    node = _FakeNode()
    backend, client, key, validator, _call, report = _plan(node)
    node.down = True
    with pytest.raises(PlanChangedAtSend):
        _send(backend, key, validator, report["call"])
    assert client.executed == 0 and key.signed == []


def test_a_send_is_refused_before_any_plan_when_the_runtime_moved():
    node = _FakeNode()
    backend, client, key, validator, _call, report = _plan(node)
    assert client.planned == 1
    node.spec = 498  # a runtime upgrade after the call was checked at 497
    with pytest.raises(PlanChangedAtSend):
        _send(backend, key, validator, report["call"])
    assert client.planned == 1, "the gate must refuse before the send-time plan"
    assert client.executed == 0 and key.signed == []


def test_a_send_is_refused_when_the_checked_call_names_no_runtime():
    backend, client, key, validator, _call, report = _plan(_FakeNode())
    checked = dict(report["call"])
    checked.pop("spec_version", None)
    with pytest.raises(PlanChangedAtSend):
        _send(backend, key, validator, checked)
    assert client.planned == 1 and client.executed == 0 and key.signed == []


def test_a_plan_through_a_wrong_genesis_node_reads_no_call():
    _backend_, _client, _key, _validator, _call, report = _plan(_FakeNode(genesis="0x" + "55" * 32))
    assert report["call"] is None and report["call_unreadable"]


def test_the_block_reader_on_finney_reads_the_gated_node():
    node = _FakeNode()
    backend, opened = _backend(node, client=_SdkClient(None))
    source = backend.block_source()
    assert source is backend.runtime_source() and opened == [NODE], "one gated connection to the own node"
    assert backend.genesis_hash() == PINNED
    backend.close()
    assert node.closed is True


# =========================================== the documented line ======================================


def test_deploy_names_the_one_line_and_it_loads():
    assert DEPLOY_LINE in DEPLOY.read_text(encoding="utf-8")
    raw = json.loads(FINNEY_FILE.read_text(encoding="utf-8"))
    line = json.loads("{" + DEPLOY_LINE.rstrip(",").replace("wss://OWN-FINNEY-NODE:PORT", NODE) + "}")
    config = parse_config(dict(raw, **line))
    settings = config.settings()
    assert settings.endpoint is None and settings.chain_endpoint == NODE


def test_control_the_shipped_mainnet_file_names_no_node():
    raw = json.loads(FINNEY_FILE.read_text(encoding="utf-8"))
    assert "runtime_read_endpoint" not in raw and "runtime_read_allowlist" not in raw and raw["endpoint"] is None
