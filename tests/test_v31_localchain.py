"""Final pass, owner decision an owner ruling c (2026-11-13): the private local chain runs as native v490 binaries in
the systemd unit roa-localchain@ on the build host, loopback only, no Docker. These tests keep the pins of
roa/cli/localchain.py equal in the fetch script, the unit and the checks, and test the local-only btcli wrapper.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

from roa.cli import localchain as LC

ROOT = Path(__file__).resolve().parents[1]
FETCH = (ROOT / "scripts" / "localchain_fetch.sh").read_text(encoding="utf-8")
CHECK = (ROOT / "scripts" / "localchain_check.sh").read_text(encoding="utf-8")
UNIT = (ROOT / "deploy" / "localchain" / "roa-localchain@.service").read_text(encoding="utf-8")  # not a role unit: deploy/systemd keeps the four roles


def _wrapper():
    spec = importlib.util.spec_from_file_location("roa_btcli_local", ROOT / "scripts" / "roa_btcli_local.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _var(text: str, name: str) -> str:
    match = re.search(rf"^{name}=(\S+)$", text, re.M)
    assert match, name
    return match.group(1)


def test_the_fetch_script_carries_the_same_pins_as_the_module() -> None:
    assert _var(FETCH, "INDEX") == LC.INDEX_DIGEST
    assert _var(FETCH, "L_FAST") == LC.LAYER_FAST and _var(FETCH, "L_REAL") == LC.LAYER_REAL
    assert _var(FETCH, "BIN_FAST") == LC.BIN_FAST_SHA256 and _var(FETCH, "BIN_REAL") == LC.BIN_REAL_SHA256
    assert _var(FETCH, "WASM") == LC.WASM_SHA256 and LC.WASM_URL in FETCH
    assert _var(FETCH, "REPO") == LC.IMAGE_REPO and _var(FETCH, "DEST") == LC.FOLDER
    assert "manifests/" + LC.IMAGE_TAG in FETCH


def test_the_fetch_script_checks_everything_and_keeps_the_token_out_of_argv() -> None:
    assert "set -euo pipefail" in FETCH and "umask 077" in FETCH
    assert 'test ! -e "$DEST"' in FETCH  # refuses to overwrite an existing folder
    assert FETCH.count("sha256sum -c -") == 3  # layers, binaries, wasm
    assert '-H @"$H"' in FETCH and "unset TOKEN" in FETCH
    assert not re.search(r"^\s*(sudo\s+)?docker\b", FETCH, re.M | re.I)  # no Docker command is ever run


def test_the_unit_binds_the_loopback_only_and_is_never_enabled_at_boot() -> None:
    assert f"--rpc-port {LC.RPC_PORT}" in UNIT and f"/ip4/127.0.0.1/tcp/{LC.P2P_PORT}" in UNIT
    for flag in ("--chain dev", "--no-mdns", "--reserved-only", "--no-telemetry", "--no-prometheus"):
        assert flag in UNIT
    assert not re.search(r"^\[Install\]", UNIT, re.M) and "WantedBy" not in UNIT and "Restart=no" in UNIT
    assert "IPAddressDeny=any" in UNIT and "IPAddressAllow=localhost" in UNIT
    assert "ProtectHome=tmpfs" in UNIT and f"ReadWritePaths={LC.FOLDER}" in UNIT
    assert "--rpc-external" not in UNIT and "--unsafe-rpc-external" not in UNIT and "0.0.0.0" not in UNIT
    assert "docker" not in UNIT.lower()
    assert re.search(r"^ExecStart=/root/roa-localchain/bin/%i/node-subtensor ", UNIT, re.M)


def test_the_checks_read_the_local_endpoint_only() -> None:
    hosts = set(re.findall(r"https?://([^/:\s\"']+)", CHECK))
    assert hosts == {LC.RPC_HOST}
    assert LC.HTTP_ENDPOINT in CHECK and "roa-localchain@" in CHECK


@pytest.mark.parametrize("name", ["localchain_fetch.sh", "localchain_check.sh"])
def test_the_scripts_parse(name: str) -> None:
    result = subprocess.run(["bash", "-n", str(ROOT / "scripts" / name)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_the_module_pins() -> None:
    assert LC.ENDPOINT == "ws://127.0.0.1:19944" and LC.MODES == ("fast", "real", "exact")
    assert LC.unit_name("exact") == "roa-localchain@exact.service"
    with pytest.raises(ValueError):
        LC.unit_name("mainnet")
    assert LC.RUNTIME_SPEC == 490 and LC.CHAIN == "dev"


def test_the_local_wrapper_forces_the_local_endpoint() -> None:
    w = _wrapper()
    assert w.ENDPOINT == LC.ENDPOINT and w.WALLETS == LC.WALLETS and w.HOME == LC.BTCLI_HOME
    assert w.check_args(["subnets", "list"]) == ["subnets", "list", "--network", LC.ENDPOINT]
    assert w.check_args(["subnets", "list", "--network", LC.ENDPOINT]) == ["subnets", "list", "--network", LC.ENDPOINT]
    assert w.check_args(["wallet", "balance", "--wallet-path", LC.WALLETS + "/alice"])[-1] == LC.ENDPOINT


@pytest.mark.parametrize("argv", [
    ["subnets", "list", "--network", "finney"],
    ["subnets", "list", "--network", "test"],
    ["subnets", "list", "--network=wss://entrypoint-finney.opentensor.ai:443"],
    ["subnets", "list", "--subtensor.chain_endpoint", "ws://192.0.2.10:9944"],
    ["subnets", "list", "--chain", "ws://127.0.0.1:9944"],
    ["subnets", "show", "--netuid", "117"],
    ["subnets", "show", "--netuids", "1,117"],
    ["wallet", "balance", "--wallet-path", "/root/.bittensor/wallets"],
    ["wallet", "balance", "--wallet.path=/root/roa-localchain/wallets/../../.bittensor"],
    ["config", "set"],
    ["ledger"],
    ["--network", LC.ENDPOINT],
    [],
])
def test_the_local_wrapper_refuses(argv) -> None:
    w = _wrapper()
    with pytest.raises(w.Refused):
        w.check_args(argv)
