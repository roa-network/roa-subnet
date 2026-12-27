"""scripts/start.sh: one command for the demo, a miner, a validator and the tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START = ROOT / "scripts" / "start.sh"


def start(*args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    env["ROA_PYTHON"] = sys.executable
    return subprocess.run(["bash", str(START), *args], capture_output=True, text=True, env=env, timeout=120, cwd="/")


def test_start_demo_runs_from_any_folder() -> None:
    result = start("demo")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ROA-Economy demo") and "Evidence hash" in result.stdout


def test_start_help_and_usage_errors() -> None:
    assert start().returncode == 2
    shown = start("--help")
    assert shown.returncode == 0 and "scripts/start.sh validator --network" in shown.stdout
    unknown = start("dance")
    assert unknown.returncode == 2 and "unknown role" in unknown.stderr
    no_network = start("miner", "--hotkey", "x")
    assert no_network.returncode == 2 and "say which network" in no_network.stderr
    bad_network = start("validator", "--network", "moon")
    assert bad_network.returncode == 2 and "unknown network" in bad_network.stderr
    own_config = start("validator", "--network", "test", "--config", "elsewhere.json")
    assert own_config.returncode == 2 and "follows from --network" in own_config.stderr


def test_start_validator_on_an_unfilled_network_says_what_is_missing_and_connects_to_nothing() -> None:
    # Code round 2026-11-30: --network test reads test-615.json (netuid 615 filled in), so what is still
    # missing there is the validator hotkey and the oversight address, not the netuid.
    result = start("validator", "--network=test", "--inputs", "/nonexistent", "--day", "2026-11-13")
    assert result.returncode == 1
    assert "configuration is not complete" in result.stdout and "validator_hotkey" in result.stdout
    assert "netuid (the subnet is not registered yet)" not in result.stdout


def test_start_miner_on_mainnet_before_registration_warns_and_stops() -> None:
    result = start("miner", "--network", "finney", "--hotkey", "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY")
    assert result.returncode == 1
    assert "MAINNET" in result.stderr and "not registered on finney yet" in result.stdout


def test_start_script_holds_no_address_and_no_key() -> None:
    text = START.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    for word in ("ss58", "mnemonic", "seed", "password", "secret", "token", "wss://", "ws://"):
        assert word not in text.lower(), word
    assert os.access(START, os.R_OK)
