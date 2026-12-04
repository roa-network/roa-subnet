"""Tests for GitHub issue #1 (a) and (b): start.sh test-615 + --inputs, 615 validator_hotkey/validator_endpoint."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import networks as NW

ROOT = Path(__file__).resolve().parent.parent
START = ROOT / "scripts" / "start.sh"
TEST_615_PATH = ROOT / "config" / "networks" / "test-615.json"


def _start(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["ROA_PYTHON"] = sys.executable
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        ["bash", str(START), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        cwd="/",
    )


def _raw_615() -> dict:
    return json.loads(TEST_615_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ #1(a) ----


def test_start_script_help_lists_test_615_and_clarifies_inputs() -> None:
    res = _start("--help")
    assert res.returncode == 0
    assert "test-615" in res.stdout
    assert "--inputs" in res.stdout
    assert "roa.economy" in res.stdout
    assert "roa.validator" in res.stdout


def test_start_script_selects_test_615_for_register_pow_dry_run() -> None:
    hotkey = throwaway_keypair().ss58_address
    res = _start(
        "register-pow",
        "--network",
        "test-615",
        "--hotkey",
        hotkey,
        "--wallet",
        "testwallet",
        "--wallet-hotkey",
        "testhotkey",
        "--no-preflight",
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "netuid 615" in res.stdout
    assert "--netuid 615" in res.stdout
    assert "dry run: nothing was run" in res.stdout


def test_start_script_validator_test_615_accepts_inputs_and_loads_615(tmp_path: Path) -> None:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    # Contrast with generic --network test (which has netuid: null)
    res_generic = _start("validator", "--network", "test", "--inputs", str(inputs_dir), "--day", "2026-12-04")
    assert res_generic.returncode == 1
    assert "netuid" in res_generic.stdout

    for args in (
        ("validator", "--network", "test-615", "--inputs", str(inputs_dir), "--day", "2026-12-04"),
        ("validator", "--network=test-615", "--inputs", str(inputs_dir), "--day", "2026-12-04"),
    ):
        res = _start(*args)
        # test-615.json has netuid 615, while validator_hotkey and oversight_address stay empty until T5-T9
        assert res.returncode == 1, f"expected rc 1, got {res.returncode}: {res.stderr}\n{res.stdout}"
        assert "configuration is not complete" in res.stdout
        assert "validator_hotkey" in res.stdout
        assert "netuid" not in res.stdout

    # Positive check: inspect exact argv dispatched by start.sh to confirm test-615.json selection
    probe_py = tmp_path / "probe_py.sh"
    probe_py.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ ${1:-} == -c ]]; then exit 0; fi\n"
        "printf '%s\\n' \"$@\"\n",
        encoding="utf-8",
    )
    probe_py.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["ROA_PYTHON"] = str(probe_py)
    probe = subprocess.run(
        ["bash", str(START), "validator", "--network", "test-615", "--inputs", str(inputs_dir), "--day", "2026-12-04"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        cwd="/",
    )
    assert probe.returncode == 0, probe.stderr
    dispatched = probe.stdout.splitlines()
    assert dispatched[:3] == ["-m", "roa.economy", "validator"]
    cfg_idx = dispatched.index("--config")
    assert Path(dispatched[cfg_idx + 1]).resolve() == TEST_615_PATH.resolve()
    assert "--inputs" in dispatched and str(inputs_dir) in dispatched


def test_default_config_path_accepts_test_615() -> None:
    assert NW.default_config_path("test-615", ROOT) == TEST_615_PATH


def test_readme_documents_test_615_inputs_and_links_exist() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "--network test-615" in readme
    assert "Known gap in this release" not in readme
    assert "roa.economy validator" in readme
    assert "roa.validator" in readme
    assert "docs/TESTNET-615-STATUS.md" in readme
    for rel in set(re.findall(r"docs/[A-Za-z0-9_.-]+\.md", readme)):
        assert (ROOT / rel).is_file(), f"broken README doc link: {rel}"


# ------------------------------------------------------------------ #1(b) ----


def test_test_615_settings_have_empty_validator_hotkey_and_endpoint() -> None:
    raw = _raw_615()
    assert "validator_hotkey" in raw and raw["validator_hotkey"] is None
    assert "validator_endpoint" in raw and raw["validator_endpoint"] is None
    cfg = NW.load_config(TEST_615_PATH)
    assert cfg.netuid == 615
    assert cfg.validator_hotkey is None
    assert cfg.validator_endpoint is None
    assert cfg.to_dict() == raw


def test_validator_endpoint_accepts_valid_urls() -> None:
    raw = _raw_615()
    for ep in (
        None,
        "https://validator.roa.network",
        "https://validator.roa.network:8443/intake",
        "wss://validator.roa.network:443",
        "https://192.0.2.10:8443",
        "https://[2001:db8::1]:8443",
    ):
        cfg = NW.parse_config({**raw, "validator_endpoint": ep})
        assert cfg.validator_endpoint == ep
        assert NW.parse_config(cfg.to_dict()) == cfg
    local_raw = json.loads((ROOT / "config" / "networks" / "local.json").read_text(encoding="utf-8"))
    for ep in ("http://127.0.0.1:8080", "ws://127.0.0.1:9945"):
        cfg = NW.parse_config({**local_raw, "validator_endpoint": ep})
        assert cfg.validator_endpoint == ep


@pytest.mark.parametrize(
    "bad_hotkey",
    [
        "",
        "   ",
        "not-a-valid-ss58",
        12345,
        True,
        ["5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"],
        " 5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY ",
    ],
)
def test_rejects_malformed_validator_hotkey(bad_hotkey) -> None:
    raw = _raw_615()
    with pytest.raises(ConfigError):
        NW.parse_config({**raw, "validator_hotkey": bad_hotkey})


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "",
        "   ",
        12345,
        True,
        ["https://validator.roa.network"],
        "validator.roa.network",
        "ftp://validator.roa.network",
        "http://validator.roa.network",
        "ws://validator.roa.network:9944",
        "https://",
        "https:///path-only",
        "https://alice@validator.roa.network",
        "https://alice:" + "placeholder" + "@validator.roa.network",
        "https://validator.roa.network/path with spaces",
        "https://validator.roa.network:99999",
        "https://validator.roa.network?foo=bar",
        "https://validator.roa.network#frag",
        "https://" + ("a" * 260) + ".example",
        "https://999.999.1.1",
        "https://256.0.0.1",
        "https://1.2.3.4.5",
        "https://12345",
        "https://[not:an:ipv6]",
    ],
)
def test_rejects_malformed_validator_endpoint_on_615(bad_endpoint) -> None:
    raw = _raw_615()
    with pytest.raises(ConfigError) as exc:
        NW.parse_config({**raw, "validator_endpoint": bad_endpoint})
    assert "unknown names" not in str(exc.value)
    assert "validator_endpoint" in str(exc.value)


def test_docs_document_validator_endpoint_and_hotkey() -> None:
    networks_doc = (ROOT / "docs" / "NETWORKS.md").read_text(encoding="utf-8")
    status_doc = (ROOT / "docs" / "TESTNET-615-STATUS.md").read_text(encoding="utf-8")
    assert "validator_endpoint" in networks_doc
    assert "validator_hotkey" in networks_doc
    assert "test-615" in networks_doc
    assert "validator_endpoint" in status_doc
    assert "validator_hotkey" in status_doc


def test_mining_guide_uses_test_615_not_generic_test() -> None:
    mining_doc = (ROOT / "docs" / "MINING.md").read_text(encoding="utf-8")
    assert not re.search(r"scripts/start\.sh\s+(?:register-pow|miner)\s+--network\s+test(?:\s|$)", mining_doc)
    assert mining_doc.count("scripts/start.sh register-pow --network test-615") >= 2
    assert mining_doc.count("scripts/start.sh miner --network test-615") >= 2
    assert "replace `test-615` with `finney`" in mining_doc
    assert "replace `test` with `finney`" not in mining_doc


def test_readme_has_no_stale_hardcoded_test_counts() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "5,227" not in readme
    assert "release test runs" not in readme
    assert "scripts/start.sh check" in readme
    assert "pytest -q" in readme
