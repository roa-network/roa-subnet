"""v3.1: miners register by proof of work (no TAO); the subnet treats both routes alike."""

from __future__ import annotations

import io
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import networks as NW
from roa.economy.__main__ import EXIT_ERROR, EXIT_OK, EXIT_REFUSED, main
from roa.miner import register_pow as RP

ROOT = Path(__file__).resolve().parents[1]
START = ROOT / "scripts" / "start.sh"


def test_work_bytes_match_the_installed_sdk() -> None:
    sdk = pytest.importorskip("bittensor.pow_registration")
    rng = random.Random(7)
    for _ in range(5):
        hot, cold = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
        block = "0x" + bytes(rng.getrandbits(8) for _ in range(32)).hex()
        netuid = rng.randint(1, 65535)
        ours = RP.work_prefix(netuid, block, hot, cold)
        assert ours == sdk.registration_prefix(netuid, block, hot, cold)
        nonce = rng.getrandbits(64)
        assert RP.seal(ours, nonce) == sdk.registration_seal(ours, nonce)
    for value, low, high in ((0, 0, None), (5, 10, 8), (50, 10, 40), (20, 10, 40), (None, None, None)):
        assert RP.effective_difficulty(value, low, high) == sdk.effective_difficulty(value, low, high)


def test_a_found_solution_checks_and_a_wrong_one_does_not() -> None:
    hot, cold = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    block = "0x" + "11" * 32
    prefix = RP.work_prefix(3, block, hot, cold)
    difficulty = 64
    nonce = next(n for n in range(100_000) if RP.meets(RP.seal(prefix, n), difficulty))
    work = RP.seal(prefix, nonce).hex()
    assert RP.check_work(3, block, hot, cold, nonce, work, difficulty)
    assert not RP.check_work(3, block, hot, cold, nonce + 1, work, difficulty)
    assert not RP.check_work(4, block, hot, cold, nonce, work, difficulty)  # bound to the netuid
    assert RP.meets(RP.seal(prefix, 0), 1)  # difficulty 1 accepts any work
    assert RP.expected_seconds(10_000_000, 2_000_000) == 5


def test_work_prefix_refuses_root_and_bad_inputs() -> None:
    hot, cold = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    with pytest.raises(RP.PowError, match="non-root"):
        RP.work_prefix(0, "0x" + "11" * 32, hot, cold)
    with pytest.raises(RP.PowError, match="32-byte"):
        RP.work_prefix(3, "0x" + "11" * 31, hot, cold)
    with pytest.raises(RP.PowError, match="valid addresses"):
        RP.work_prefix(3, "0x" + "11" * 32, "not-an-address", cold)


def test_build_command_is_the_documented_btcli_line() -> None:
    command = RP.build_command(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1")
    assert command[:5] == ["btcli", "subnets", "register", "--netuid", "301"] and "--pow" in command
    assert command[-2:] == ["--network", "test"]
    assert "--wallet" in command and "--wallet-hotkey" in command
    local = RP.build_command(network="local", netuid=2, wallet="w", hotkey_name="h", endpoint="ws://127.0.0.1:9944")
    assert local[-2:] == ["--network", "ws://127.0.0.1:9944"] and "--pow-device" not in local
    text = RP.command_text(command)
    assert text.startswith("btcli subnets register --netuid 301 --pow")
    assert command[command.index("--pow-backend") + 1] == "cpu"


@pytest.mark.parametrize("backend", ["auto", "gpu"])
def test_pow_is_cpu_only_gpu_and_auto_are_refused(backend) -> None:
    """v3.1 fix pass PK-1: the tool never lets btcli take a graphics card."""
    with pytest.raises(RP.PowError, match="CPU only"):
        RP.build_command(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1", backend=backend)
    with pytest.raises(RP.PowError, match="graphics device"):
        RP.build_command(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1", device=0)
    assert RP.BACKENDS == ("cpu",) and RP.DEFAULT_BACKEND == "cpu"


def test_pow_child_environment_hides_every_graphics_device() -> None:
    env = RP.pow_env({"PATH": "/usr/bin", "CUDA_VISIBLE_DEVICES": "0", "OCL_ICD_VENDORS": "/etc/OpenCL/vendors"})
    assert env["PATH"] == "/usr/bin"
    assert env["CUDA_VISIBLE_DEVICES"] == "" and env["HIP_VISIBLE_DEVICES"] == "" and env["ROCR_VISIBLE_DEVICES"] == ""
    assert env["OCL_ICD_VENDORS"].startswith("/nonexistent") and RP.POW_NICE == 19


def test_register_refuses_a_hand_made_gpu_command() -> None:
    command = RP.build_command(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1")
    gpu = list(command)
    gpu[gpu.index("--pow-backend") + 1] = "gpu"
    with pytest.raises(RP.PowError, match="CPU proof of work"):
        RP.register(gpu, live=True, runner=lambda argv: 0)
    with pytest.raises(RP.PowError, match="CPU proof of work"):
        RP.register(list(command) + ["--pow-device", "0"], live=True, runner=lambda argv: 0)
    missing = [part for part in command if part not in ("--pow-backend", "cpu")]
    with pytest.raises(RP.PowError, match="CPU proof of work"):
        RP.register(missing, live=False)


@pytest.mark.parametrize(
    "over, message",
    [
        ({"wallet": "w; rm -rf /"}, "letters, digits"),
        ({"hotkey_name": ""}, "empty"),
        ({"workers": 0}, "workers"),
        ({"workers": 33}, "workers"),
        ({"backend": "fpga"}, "backend"),
        ({"timeout_seconds": 0}, "timeout"),
        ({"network": "moon"}, "network"),
        ({"netuid": 0}, "netuid"),
    ],
)
def test_build_command_refuses_what_it_cannot_say_safely(over, message) -> None:
    base = dict(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1")
    base.update(over)
    with pytest.raises(RP.PowError, match=message):
        RP.build_command(**base)


def test_register_is_a_dry_run_unless_live_and_runs_only_btcli() -> None:
    command = RP.build_command(network="test", netuid=301, wallet="miner1", hotkey_name="hk-1")
    calls: list[list[str]] = []
    assert RP.register(command, live=False, runner=lambda argv: calls.append(argv) or 0)["ran"] is False and calls == []
    result = RP.register(command, live=True, runner=lambda argv: calls.append(argv) or 0)
    assert result["ran"] and result["exit_code"] == 0 and calls == [command]
    with pytest.raises(RP.PowError, match="only a btcli"):
        RP.register(["bash", "-c", "true"], live=True, runner=lambda argv: 0)


class FakePowChain:
    def __init__(self, allowed: bool = True, registered: tuple[str, ...] = ()) -> None:
        self.allowed = allowed
        self.registered = set(registered)

    def pow_state(self, netuid: int) -> RP.PowState:
        return RP.PowState(
            pow_allowed=self.allowed, burn_allowed=True, difficulty=4_000_000, min_difficulty=1_000_000,
            max_difficulty=RP.U64_MAX, registrations_this_block=0, max_registrations_per_block=1, block=1234,
        )  # fmt: skip

    def is_registered(self, netuid: int, hotkey: str) -> bool:
        return hotkey in self.registered


def test_preflight_reads_and_refuses_plainly() -> None:
    hot = throwaway_keypair().ss58_address
    ok = RP.preflight(FakePowChain(), 301, hot)
    assert ok["ok"] and ok["facts"]["effective_difficulty"] == 4_000_000 and ok["facts"]["expected_seconds_at_rate"] == 2
    off = RP.preflight(FakePowChain(allowed=False), 301, hot)
    assert not off["ok"] and "OFF" in off["problems"][0]
    again = RP.preflight(FakePowChain(registered=(hot,)), 301, hot)
    assert not again["ok"] and "already registered" in again["problems"][0]
    assert not RP.preflight(FakePowChain(), None, hot)["ok"]
    assert not RP.preflight(FakePowChain(), 301, "nope")["ok"]


def _config(tmp_path, network: str = "test", netuid: int | None = 301) -> Path:
    raw = json.loads((ROOT / "config" / "networks" / f"{network}.json").read_text())
    raw["netuid"] = netuid
    target = tmp_path / f"{network}.json"
    target.write_text(json.dumps(raw))
    return target


def _run(argv, chain=None, runner=None):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdout=out, stderr=err, chain_factory=(lambda settings: chain), runner=runner)
    return code, out.getvalue(), err.getvalue()


def _args(config: Path, hot: str, *more: str) -> list[str]:
    return ["register-pow", "--config", str(config), "--hotkey", hot, "--wallet", "miner1", "--wallet-hotkey", "hk-1", *more]


def test_cli_register_pow_dry_run_prints_the_command_and_runs_nothing(tmp_path) -> None:
    hot, calls = throwaway_keypair().ss58_address, []
    code, out, err = _run(_args(_config(tmp_path), hot), chain=FakePowChain(), runner=lambda argv: calls.append(argv) or 0)
    assert code == EXIT_OK, err
    assert "command: btcli subnets register --netuid 301 --pow" in out and "dry run" in out and calls == []
    assert "effective_difficulty" in out


def test_cli_register_pow_live_runs_btcli_once(tmp_path) -> None:
    hot, calls = throwaway_keypair().ss58_address, []
    code, out, err = _run(_args(_config(tmp_path), hot, "--live"), chain=FakePowChain(), runner=lambda argv: calls.append(argv) or 0)
    assert code == EXIT_OK, err
    assert len(calls) == 1 and calls[0][:3] == ["btcli", "subnets", "register"] and "--pow" in calls[0]


def test_cli_register_pow_refusals(tmp_path) -> None:
    hot = throwaway_keypair().ss58_address
    code, out, _ = _run(_args(_config(tmp_path, netuid=None), hot), chain=FakePowChain())
    assert code == EXIT_ERROR and "not registered on test yet" in out
    code, out, _ = _run(_args(_config(tmp_path), hot), chain=FakePowChain(allowed=False))
    assert code == EXIT_REFUSED and "OFF" in out
    code, out, _ = _run(_args(_config(tmp_path, network="finney"), hot, "--live"), chain=FakePowChain())
    assert code == EXIT_REFUSED and "--i-understand-mainnet" in out
    calls: list = []
    code, out, _ = _run(
        _args(_config(tmp_path, network="finney"), hot, "--live", "--i-understand-mainnet"),
        chain=FakePowChain(), runner=lambda argv: calls.append(argv) or 0,
    )  # fmt: skip
    assert code == EXIT_OK and calls and calls[0][-2:] == ["--network", "finney"]
    code, _, err = _run(_args(_config(tmp_path), hot, "--wallet", "bad name"), chain=FakePowChain())
    assert code == EXIT_ERROR and "letters" in err


def _start(*args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    env["ROA_PYTHON"] = sys.executable
    return subprocess.run(["bash", str(START), *args], capture_output=True, text=True, env=env, timeout=120, cwd="/")


def test_start_register_pow_on_mainnet_before_the_subnet_exists_stops() -> None:
    hot = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
    result = _start("register-pow", "--network", "finney", "--hotkey", hot, "--wallet", "miner1", "--wallet-hotkey", "hk-1")
    assert result.returncode == 1
    assert "MAINNET" in result.stderr and "not registered on finney yet" in result.stdout
    shown = _start("--help")
    assert shown.returncode == 0 and "scripts/start.sh register-pow --network test|finney" in shown.stdout


def test_register_pow_guide_names_the_command_and_the_equal_treatment() -> None:
    text = (ROOT / "docs" / "REGISTER-POW.md").read_text(encoding="utf-8")
    for needle in ("btcli subnets register", "--pow", "network_pow_registration_allowed", "scripts/start.sh register-pow", "same rules"):
        assert needle in text, needle
    assert "REGISTER-POW.md" in (ROOT / "docs" / "MINING.md").read_text(encoding="utf-8")
