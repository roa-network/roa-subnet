"""v3.1 fix pass (PK-2, PK-3, S2, S5): btcli on the build host runs only through the
testnet-only wrapper scripts/roa_btcli_test.py."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("roa_btcli_test", ROOT / "scripts" / "roa_btcli_test.py")
W = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(W)


def _run(argv, env=None):
    calls = []
    err = io.StringIO()
    code = W.main(argv, env or {"PATH": "/usr/bin"}, exec_fn=lambda path, args, child: calls.append((path, args, child)) or 0, err=err)
    return code, calls, err.getvalue()


def test_adds_the_testnet_and_runs_the_venv_btcli() -> None:
    code, calls, _ = _run(["subnets", "list"])
    assert code == 0 and len(calls) == 1
    path, args, env = calls[0]
    assert path == W.BTCLI_DEFAULT and args[0] == path
    assert args[1:] == ["subnets", "list", "--network", "test"]
    assert env["HOME"] == W.HOME_DEFAULT and env["CUDA_VISIBLE_DEVICES"] == ""


def test_an_explicit_testnet_is_kept_as_it_is() -> None:
    for net in (["-n", "test"], ["--network", "test"], ["--network=wss://test.finney.opentensor.ai:443"]):
        code, calls, _ = _run(["subnets", "show", "--netuid", "301"] + net)
        assert code == 0 and calls[0][1][1:] == ["subnets", "show", "--netuid", "301"] + net


@pytest.mark.parametrize(
    "argv, rule",
    [
        (["subnets", "list", "--network", "finney"], "N2"),
        (["subnets", "list", "-n", "finney"], "N2"),
        (["subnets", "list", "--subtensor.network", "archive"], "N1"),
        (["subnets", "list", "--network", "local"], "N1"),
        (["subnets", "list", "--network", "ws://127.0.0.1:9944"], "N1"),
        (["subnets", "list", "--subtensor.chain_endpoint", "wss://entrypoint-finney.opentensor.ai:443"], "N2"),
        (["tx", "register-subnet", "-w", "roa-testnet", "-H", "validator", "--ledger"], "N3"),
        (["stake", "add", "--wallet-name", "default", "-H", "miner1"], "W1"),
        (["stake", "add", "-w", "other-subnet", "-H", "miner"], "W1"),
        (["stake", "add", "--wallet.name", "my-main", "-H", "x"], "W1"),
        (["stake", "add", "-H", "miner1"], "W1"),
        (["wallet", "overview", "-w", "roa-testnet", "--wallet-path", "/home/other/.bittensor/wallets"], "W2"),
        (["wallet", "overview", "-w", "roa-testnet", "-p", "/root/elsewhere"], "W2"),
        (["subnets", "register", "--netuid", "117", "-w", "roa-testnet", "-H", "miner1"], "S1"),
        (["subnets", "register", "--netuid=117", "-w", "roa-testnet", "-H", "miner1"], "S1"),
        (["weights", "commit", "--netuids", "3,117", "-w", "roa-testnet", "-H", "validator"], "S1"),
        (["config", "set", "--wallet-name", "roa-testnet"], "S2"),
        (["c", "set"], "S2"),
    ],
)
def test_refuses_mainnet_foreign_wallets_and_the_other_subnet(argv, rule) -> None:
    code, calls, err = _run(argv)
    assert code == W.EXIT_REFUSED and calls == [] and f"({rule})" in err and "REFUSED" in err


def test_roa_test_wallets_and_allowed_paths_pass() -> None:
    for name in ("roa-testnet", "roa-ops-test", "roa-standby-test", "roa-founder-test", "roa-treasury-test", "roa-entrant-1"):
        code, calls, _ = _run(["subnets", "register", "--netuid", "301", "--wallet-name", name, "-H", "h1",
                               "--wallet-path", "/root/roa-testnet-wallets"])
        assert code == 0 and calls[0][1][-2:] == ["--network", "test"], name
    code, calls, _ = _run(["wallet", "overview", "-w", "roa-testnet", "-p", "/root/.bittensor/wallets/"])
    assert code == 0


def test_local_wallet_commands_get_no_network_option() -> None:
    code, calls, _ = _run(["wallet", "create", "--wallet-name", "roa-ops-test", "--wallet-path", "/root/roa-testnet-wallets"])
    assert code == 0 and "--network" not in calls[0][1]
    code, calls, _ = _run(["w", "list", "--wallet-path", "/root/roa-testnet-wallets"])
    assert code == 0 and "--network" not in calls[0][1]


def test_help_passes_and_the_environment_is_clean() -> None:
    code, calls, _ = _run(["subnets", "register", "--help"])
    assert code == 0 and calls[0][1][1:] == ["subnets", "register", "--help"]
    env = W.child_env({"PATH": "/usr/bin", "BT_SUBTENSOR_NETWORK": "finney", "bt_wallet_name": "x",
                       "ROA_BTCLI_HOME": "/root/roa-btcli-home-2", "HOME": "/root"})
    assert "BT_SUBTENSOR_NETWORK" not in env and "bt_wallet_name" not in env
    assert env["HOME"] == "/root/roa-btcli-home-2" and env["PATH"] == "/usr/bin"


def test_a_missing_option_value_is_refused() -> None:
    code, calls, err = _run(["subnets", "list", "--network"])
    assert code == W.EXIT_REFUSED and calls == [] and "needs a value" in err
