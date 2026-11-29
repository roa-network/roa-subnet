"""The miner's one chain write stays behind the guard; the command line never arms it by itself."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from _ops_miner_util import NETUID, make_task
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.errors import ConfigError, DryRunOnly, GuardError, KeyPathMissing
from roa.common.fakechain import FAKE_GENESIS_HASH
from roa.common.testing import test_permit as permit_for, throwaway_keypair
from roa.miner import __main__ as cli
from roa.miner.chainops import ACTION_SERVE_AXON, plan_serve_endpoint, serve_endpoint
from roa.miner.records import DOMAIN_TASK, DOMAIN_WORK, seal


class FakeClient:
    """Stands in for a bittensor client. Records what it was asked; holds no key."""

    def __init__(self, genesis: str = FAKE_GENESIS_HASH, plan_ok: bool = True):
        self.genesis = genesis
        self.plan_ok = plan_ok
        self.planned: list[tuple] = []
        self.executed: list[tuple] = []
        self.closed = False

    def plan(self, intent, signer, **kw):
        self.planned.append((intent, signer, kw))
        return SimpleNamespace(ok=self.plan_ok, to_dict=lambda: {"op": "serve_axon", "signer_address": signer.ss58_address})

    def execute(self, intent, signer, **kw):
        self.executed.append((intent, signer, kw))
        return SimpleNamespace(success=True, message="ok", block_hash="0x" + "11" * 32, extrinsic_id="100-2", error=None)

    def block_info(self, number):
        assert number == 0
        return SimpleNamespace(hash=self.genesis)

    def close(self):
        self.closed = True


class FakeChain:
    def genesis_hash(self) -> str:
        return FAKE_GENESIS_HASH


def test_plan_needs_only_an_address_and_sends_nothing():
    client = FakeClient()
    citizen = throwaway_keypair()
    report = plan_serve_endpoint(client, netuid=NETUID, ip="203.0.113.10", port=8091, hotkey_ss58=citizen.ss58_address)
    assert report == {"op": "serve_axon", "signer_address": citizen.ss58_address, "ok": True, "action": "serve_axon", "sent": False}
    intent, signer, kw = client.planned[0]
    assert (intent.netuid, intent.ip, intent.port) == (NETUID, "203.0.113.10", 8091)
    with pytest.raises(GuardError):
        signer.sign(b"anything")  # the plan was made with an address that cannot sign
    assert client.executed == []
    spend_limit = kw["policy"].max_spend_tao  # the SDK keeps it as a Balance
    assert kw["policy"].allowed_netuids == [NETUID] and int(getattr(spend_limit, "rao", spend_limit)) == 0
    assert kw["policy"].allow_raw_calls is False


@pytest.mark.parametrize("ip", ["127.0.0.1", "0.0.0.0", "::1", "169.254.1.1", "224.0.0.1", "miner.example", ""])
def test_an_address_validators_cannot_reach_is_refused(ip):
    with pytest.raises(ConfigError):
        plan_serve_endpoint(FakeClient(), netuid=NETUID, ip=ip, port=8091, hotkey_ss58=throwaway_keypair().ss58_address)


def test_bad_port_and_netuid_are_refused():
    address = throwaway_keypair().ss58_address
    for port in (0, 70_000, True, "8091"):
        with pytest.raises(ConfigError):
            plan_serve_endpoint(FakeClient(), netuid=NETUID, ip="203.0.113.10", port=port, hotkey_ss58=address)
    with pytest.raises(ConfigError):
        plan_serve_endpoint(FakeClient(), netuid=70_000, ip="203.0.113.10", port=8091, hotkey_ss58=address)


def test_sending_needs_a_permit_for_exactly_this_action():
    client = FakeClient()
    citizen = throwaway_keypair()
    for not_a_permit in (None, object(), "yes"):
        with pytest.raises(DryRunOnly):
            serve_endpoint(client, not_a_permit, citizen, netuid=NETUID, ip="203.0.113.10", port=8091)
    with pytest.raises(GuardError, match="not for 'serve_axon'"):
        serve_endpoint(client, permit_for(FakeChain(), "set_weights", NETUID), citizen, netuid=NETUID, ip="203.0.113.10", port=8091)
    assert client.executed == []
    result = serve_endpoint(client, permit_for(FakeChain(), ACTION_SERVE_AXON, NETUID), citizen, netuid=NETUID, ip="203.0.113.10", port=8091)
    assert result["sent"] is True and result["success"] is True and result["extrinsic_id"] == "100-2"
    assert len(client.executed) == 1 and client.executed[0][1] is citizen


def run_publish(argv: list[str], client: FakeClient, capsys) -> tuple[int, dict | None, str]:
    args = cli.build_parser().parse_args(["publish-endpoint", *argv])
    try:
        code = cli.cmd_publish_endpoint(args, client_factory=lambda settings: client)
    except Exception as exc:  # the real main() turns these into exit code 1
        return 1, None, f"{type(exc).__name__}: {exc}"
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else None, ""


def test_command_line_default_is_a_plan(capsys):
    client = FakeClient()
    address = throwaway_keypair().ss58_address
    code, out, _ = run_publish(["--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", address], client, capsys)
    assert code == 0 and out["mode"] == "dry-run" and out["plan"]["sent"] is False and "nothing was signed or sent" in out["note"]
    assert client.executed == [] and client.closed is True


def test_live_without_a_key_path_is_refused(capsys):
    client = FakeClient()
    address = throwaway_keypair().ss58_address
    code, _, error = run_publish(["--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", address, "--live"], client, capsys)
    assert code == 1 and error.startswith("KeyPathMissing") and client.executed == []


def test_mainnet_needs_the_network_named_and_the_acknowledgement(capsys):
    address = throwaway_keypair().ss58_address
    base = ["--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", address, "--live", "--key-path", "/nonexistent/hotkey"]
    mainnet = FakeClient(genesis=MAINNET_GENESIS_HASH)
    code, _, error = run_publish(base, mainnet, capsys)  # connected chain is mainnet, network not named
    assert code == 1 and error.startswith("MainnetNotAcknowledged") and mainnet.executed == []
    code, _, error = run_publish(base + ["--network", "finney"], mainnet, capsys)
    assert code == 1 and error.startswith("MainnetNotAcknowledged") and "--i-understand-mainnet" in error
    not_mainnet = FakeClient()
    code, _, error = run_publish(base + ["--network", "finney", "--i-understand-mainnet"], not_mainnet, capsys)
    assert code == 1 and error.startswith("UnknownChain") and not_mainnet.executed == []
    assert mainnet.executed == []


def test_live_on_a_local_chain_signs_with_the_key_from_the_given_path(capsys, monkeypatch):
    citizen = throwaway_keypair()
    client = FakeClient()
    loaded: list[str] = []

    def fake_loader(permit, *, action, loader=None):
        loaded.append(permit.key_path)
        assert action == ACTION_SERVE_AXON and permit.is_mainnet is False
        return citizen

    monkeypatch.setattr(cli, "load_operator_key", fake_loader)
    argv = ["--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", citizen.ss58_address, "--live", "--key-path", "memory://test"]
    code, out, _ = run_publish(argv, client, capsys)
    assert code == 0 and out["mode"] == "live" and out["result"]["success"] is True
    assert loaded == ["memory://test"] and len(client.executed) == 1

    other = throwaway_keypair()
    argv[argv.index(citizen.ss58_address)] = other.ss58_address
    code, _, error = run_publish(argv, client, capsys)
    assert code == 1 and "another address" in error and len(client.executed) == 1  # wrong key file: nothing sent


def test_a_plan_that_is_not_ok_is_never_sent(capsys, monkeypatch):
    citizen = throwaway_keypair()
    client = FakeClient(plan_ok=False)
    monkeypatch.setattr(cli, "load_operator_key", lambda permit, *, action, loader=None: citizen)
    argv = ["--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", citizen.ss58_address, "--live", "--key-path", "memory://test"]
    code, _, error = run_publish(argv, client, capsys)
    assert code == 1 and "plan is not ok" in error and client.executed == []


def test_no_netuid_no_plan(capsys):
    code, _, error = run_publish(["--ip", "203.0.113.10", "--port", "8091", "--hotkey", throwaway_keypair().ss58_address], FakeClient(), capsys)
    assert code == 1 and error.startswith("ConfigError")


def test_hotkey_loader_never_guesses_a_path_and_refuses_locked_files(tmp_path):
    with pytest.raises(KeyPathMissing):
        cli.load_hotkey(None)
    with pytest.raises(KeyPathMissing):
        cli.load_hotkey("")
    with pytest.raises(ConfigError, match="no readable key file"):
        cli.load_hotkey(str(tmp_path / "missing"))
    citizen = throwaway_keypair()
    assert cli.load_hotkey("memory://x", loader=lambda path: citizen) is citizen


def test_verify_command_checks_an_envelope_offline(tmp_path, capsys):
    citizen, validator = throwaway_keypair(), throwaway_keypair()
    envelope = seal(make_task(validator), DOMAIN_TASK, validator)
    path = tmp_path / "task.json"
    path.write_text(json.dumps(envelope.to_dict()), encoding="utf-8")
    assert cli.main(["verify", "--file", str(path), "--key-type", "sr25519", "--domain", "ROA-TASK/1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is True and out["signer"] == validator.ss58_address and out["record"]["task_id"] == "T-1"
    assert cli.main(["verify", "--file", str(path), "--key-type", "sr25519", "--domain", "ROA-WORK/1"]) == 1
    assert cli.main(["verify", "--file", str(path), "--key-type", "sr25519", "--domain", "ROA-TASK/1", "--signer", citizen.ss58_address]) == 1
    assert cli.main(["verify", "--file", str(path), "--key-type", "ed25519", "--domain", "ROA-TASK/1"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.count("error:") == 3


def test_info_and_add_receipt_commands(tmp_path, capsys, monkeypatch):
    validator = throwaway_keypair()
    db = str(tmp_path / "miner.sqlite")
    for name, value in {"ROA_NETUID": "7", "ROA_VALIDATOR_URL": "https://board.example", "ROA_VALIDATOR_HOTKEY": validator.ss58_address, "ROA_MINER_DB": db}.items():
        monkeypatch.setenv(name, value)
    assert cli.main(["info"]) == 0
    assert json.loads(capsys.readouterr().out)["validator_hotkey"] == validator.ss58_address
    argv = ["add-receipt", "--task-id", "T-1", "--asset", "USDC", "--amount", "40", "--claimed-usd-cents", "4000", "--reference", "ROA-T-1",
            "--received-utc", "2026-11-12T16:30:00Z", "--network", "base", "--block-number", "5", "--tx-hash", "0x" + "cd" * 32, "--payer-ref", "customer-9"]
    assert cli.main(argv) == 1 and "not on file" in capsys.readouterr().err
    from roa.miner.store import MinerStore

    store = MinerStore(db)
    store.add_offer("T-1", "ab" * 32, "{}")
    store.close()
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["evidence"]["claimed_usd_cents"] == 4000
    store = MinerStore(db)
    assert json.loads(store.claimed_receipts("T-1")[0])["asset"] == "USDC"
    store.close()
    bad = list(argv)
    bad[bad.index("40")] = "-40"
    assert cli.main(bad) == 1


def test_miner_package_never_calls_the_sdk_helpers_that_default_to_mainnet():
    import re
    from pathlib import Path

    root = Path(cli.__file__).resolve().parent
    for path in sorted(root.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"\bbt\.set_weights\s*\(|\bbittensor\.set_weights\s*\(", source), path
        assert not re.search(r"bt\.Subtensor\(\s*\)", source), path  # never the default target
        assert "create_from_mnemonic" not in source and "generate_mnemonic" not in source, path
