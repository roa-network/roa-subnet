"""Code round 2026-11-30: the validator unit's key comes through LoadCredential (item 2), and
scripts/start.sh says which validator program it runs and reads the 615 settings for --network test (item 1).

Fix pass 1 (review M1): the shipped validator unit is a keyless preview and requests NO credential; only the
live drop-in in docs/DEPLOY.md requests the key (LoadCredential=) and names %d/roa-weights-proxy.
Fix pass 1 (review M7): pyproject.toml names no BLS library; the judging-host step is in DEPLOY.md.

No unit is installed and no chain is read: the files are read as text, the start script stops before any chain read.
What systemd itself does (a keyless start, %d, the copy's owner and mode, a missing key under the live drop-in) is
not run here: it is owed to the test host (OWED.md).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from roa.common.errors import KeyFileRefused
from roa.common.guard import check_key_file

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR_UNIT = ROOT / "deploy" / "systemd" / "roa-validator.service"
DEPLOY = ROOT / "docs" / "DEPLOY.md"
START = ROOT / "scripts" / "start.sh"
CREDENTIAL = "LoadCredential=roa-weights-proxy:/etc/roa/keys/weights-proxy.json"


def _start(*args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    env["ROA_PYTHON"] = sys.executable
    return subprocess.run(["bash", str(START), *args], capture_output=True, text=True, env=env, timeout=120, cwd="/")


# -- item 2: LoadCredential ----------------------------------------------------------------------


def _deploy_drop_in() -> list[str]:
    """The lines of the live drop-in block of DEPLOY.md section 5 (from its [Service] line to the end of the block)."""
    lines = DEPLOY.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "# systemctl edit roa-validator.service")
    block = []
    for line in lines[start + 1:]:
        if not line.strip():
            break
        block.append(line.strip())
    return block


def test_the_shipped_validator_unit_requests_no_credential():
    text = VALIDATOR_UNIT.read_text(encoding="utf-8")
    assert not [line for line in text.splitlines() if line.strip().startswith(("LoadCredential", "SetCredential", "ImportCredential"))]


def test_only_the_live_drop_in_requests_the_proxy_key_as_the_units_credential():
    block = _deploy_drop_in()
    assert block[0] == "[Service]"
    assert [line for line in block if line.startswith("LoadCredential=")] == [CREDENTIAL]
    commands = [line for line in block if line.startswith("ExecStart=")]
    assert commands[0] == "ExecStart=" and len(commands) == 2
    assert commands[1].endswith("--live --key-path %d/roa-weights-proxy")


def test_the_shipped_validator_unit_stays_a_preview_and_names_no_key_path():
    text = VALIDATOR_UNIT.read_text(encoding="utf-8")
    commands = [line for line in text.splitlines() if line.startswith("ExecStart=")]
    assert len(commands) == 1
    for banned in ("--live", "--key-path", "--i-understand-mainnet", "weights-proxy"):
        assert banned not in commands[0], banned
    settings = [line for line in text.splitlines() if line.startswith(("Environment=", "EnvironmentFile="))]
    assert settings and not any("keys" in line or "weights-proxy" in line for line in settings)
    assert "KEY_PATH" not in text


def test_the_deploy_guide_names_the_credential_and_the_live_drop_in_key_path():
    text = DEPLOY.read_text(encoding="utf-8")
    assert CREDENTIAL.split("=", 1)[1] in text
    assert "--live --key-path %d/roa-weights-proxy" in text
    assert "--key-path /etc/roa/keys" not in text  # the key is named by its credential, never by its file path
    assert "Without the key file" in text and "243/CREDENTIALS" in text  # the missing-key behaviour is written down


def test_no_bls_extra_is_claimed_and_the_judging_host_step_is_written_down():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "drandverify" not in pyproject and "py-ecc" not in pyproject and "py_ecc" not in pyproject
    drand = (ROOT / "roa" / "judges" / "drand.py").read_text(encoding="utf-8")
    assert "drandverify" not in drand
    text = DEPLOY.read_text(encoding="utf-8")
    assert "py-ecc" in text and "default_pulse_verifier()" in text


def test_a_key_in_the_credential_folder_passes_only_when_others_cannot_reach_it(tmp_path, monkeypatch):
    folder = tmp_path / "credentials"
    folder.mkdir()
    key = folder / "roa-weights-proxy"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(folder))
    key.chmod(0o400)
    check_key_file(str(key))
    key.chmod(0o440)
    check_key_file(str(key))  # a group-readable credential file is the credential folder's own rule
    key.chmod(0o404)
    with pytest.raises(KeyFileRefused, match="other users"):
        check_key_file(str(key))
    key.chmod(0o400)
    link = folder / "roa-link"
    link.symlink_to(key)
    with pytest.raises(KeyFileRefused, match="symbolic link"):
        check_key_file(str(link))


# -- item 1: the start script --------------------------------------------------------------------


def test_start_help_says_which_validator_program_runs_and_which_file_test_reads():
    shown = _start("--help")
    assert shown.returncode == 0
    assert "python -m roa.economy validator" in shown.stdout
    assert "--publish-dir" in shown.stdout and "takes no --inputs" in shown.stdout
    assert "test-615.json" in shown.stdout
    assert "Exit:" not in shown.stdout  # the help ends where it always did, before the exit line


def test_start_reads_the_615_settings_for_the_testnet_and_stops_before_any_chain_read():
    result = _start("validator", "--network", "test", "--inputs", "/nonexistent", "--day", "2026-11-30")
    assert result.returncode == 1
    assert "The test configuration is not complete" in result.stdout
    assert "netuid (the subnet is not registered yet)" not in result.stdout
    assert "validator_hotkey" in result.stdout


def test_the_v3_validator_command_takes_inputs_and_the_older_sender_takes_a_publish_folder():
    from roa.economy.__main__ import build_parser as economy_parser
    from roa.validator.__main__ import build_parser as validator_parser

    args = economy_parser().parse_args(["validator", "--config", "x.json", "--inputs", "dir", "--day", "2026-11-30"])
    assert args.inputs == "dir" and args.day == "2026-11-30"
    older = validator_parser()
    assert older.parse_args(["--publish-dir", "pub"]).publish_dir == "pub"
    with pytest.raises(SystemExit):
        older.parse_args(["--inputs", "dir"])


def test_the_readme_says_the_same():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "config/networks/test-615.json" in text
    assert "python -m roa.validator" in text and "takes no `--inputs`" in text
