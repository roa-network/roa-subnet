"""The scripts: a pinned local chain, a mainnet check that cannot write, and unit templates without secrets."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.testing import throwaway_keypair

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
UNITS = SCRIPTS / "systemd"
IMAGE = "ghcr.io/raofoundation/subtensor-localnet"


def load_dryrun():
    spec = importlib.util.spec_from_file_location("roa_ring3_script", SCRIPTS / "dryrun_mainnet_readonly.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dryrun = load_dryrun()


# -- localnet ---------------------------------------------------------------


def localnet(*args: str, **env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("ROA_LOCALNET_")}
    clean.update(env)
    return subprocess.run(["bash", str(SCRIPTS / "localnet_up.sh"), *args], env=clean, capture_output=True, text=True, timeout=30)


def test_local_chain_uses_the_official_image_at_the_pinned_tag_on_loopback_only():
    result = localnet("--print")
    assert result.returncode == 0, result.stderr
    command = result.stdout.strip()
    assert command == f"docker run -d --rm --name roa-localnet -p 127.0.0.1:9944:9944 -p 127.0.0.1:9945:9945 {IMAGE}:v490"
    assert "0.0.0.0" not in command
    lock = (SCRIPTS / "localnet.lock").read_text(encoding="utf-8")
    assert re.search(r"^TAG=v490$", lock, re.M) and re.search(r"^DIGEST=$", lock, re.M)
    assert "NOT CONFIRMED against the registry" in lock  # the honest state of the pin


@pytest.mark.parametrize("tag", ["devnet", "testnet", "main", "latest", "v490-rc1", "490", "V490", "sha-xyz"])
def test_a_tag_that_can_move_is_refused(tag):
    result = localnet("--print", ROA_LOCALNET_TAG=tag)
    assert result.returncode == 2 and "not pinned" in result.stderr and result.stdout == ""


def test_exact_commit_tags_and_digests_are_accepted():
    assert localnet("--print", ROA_LOCALNET_TAG="sha-0123abc").stdout.strip().endswith(f"{IMAGE}:sha-0123abc")
    digest = "sha256:" + "ab" * 32
    pinned = localnet("--print", ROA_LOCALNET_DIGEST=digest)
    assert pinned.returncode == 0 and pinned.stdout.strip().endswith(f"{IMAGE}@{digest}")
    bad = localnet("--print", ROA_LOCALNET_DIGEST="sha256:1234")
    assert bad.returncode == 2 and "digest must look like" in bad.stderr


def test_block_speed_and_state_volume_follow_the_official_guide():
    real = localnet("--print", ROA_LOCALNET_BLOCKS="real").stdout.strip()
    assert real.endswith(f"{IMAGE}:v490 False")
    kept = localnet("--print", ROA_LOCALNET_VOLUME="roa-localnet-data").stdout.strip()
    assert kept.endswith(f"-v roa-localnet-data:/tmp {IMAGE}:v490 True --no-purge")
    both = localnet("--print", ROA_LOCALNET_VOLUME="roa-localnet-data", ROA_LOCALNET_BLOCKS="real").stdout.strip()
    assert both.endswith(f"{IMAGE}:v490 False --no-purge")
    assert localnet("--print", ROA_LOCALNET_BLOCKS="warp").returncode == 2


@pytest.mark.parametrize("name, value", [("ROA_LOCALNET_NAME", "bad name; rm -rf /"), ("ROA_LOCALNET_VOLUME", "../etc"), ("ROA_LOCALNET_NAME", "-v")])
def test_names_that_could_be_misread_by_the_shell_are_refused(name, value):
    result = localnet("--print", **{name: value})
    assert result.returncode == 2 and result.stdout == ""


@pytest.mark.parametrize("script", ["localnet_up.sh", "localnet_down.sh"])
def test_shell_scripts_parse_and_never_touch_keys_or_public_chains(script):
    path = SCRIPTS / script
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True).returncode == 0
    source = path.read_text(encoding="utf-8")
    assert "set -euo pipefail" in source
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    for banned in ("btcli", ".bittensor", "finney", "entrypoint-finney", "wallet", "mnemonic", "sudo ", "curl ", "eval "):
        assert banned not in code, (script, banned)
    assert not re.search(r"^\s*(source|\.)\s+\S*lock", code, re.M)  # the lock file is read, never run


def test_stopping_needs_two_words_to_delete_a_volume():
    source = (SCRIPTS / "localnet_down.sh").read_text(encoding="utf-8")
    assert "--remove-volume" in source and "--yes" in source and "Nothing was deleted" in source
    assert source.count("docker volume rm") == 1 and "docker system prune" not in source and "rm -rf" not in source


# -- the mainnet read-only check --------------------------------------------


class Bal:
    def __init__(self, rao: int):
        self.rao = rao

    def __str__(self) -> str:
        return f"t{self.rao / 1e9:.9f}"


class FakeLive:
    """A stand-in for a live chain client. Writing methods exist and must never be reached."""

    def __init__(self, genesis: str = MAINNET_GENESIS_HASH, spec: int = 490, fail: tuple[str, ...] = ()):
        self.genesis, self.spec_version, self.block, self.fail = genesis, spec, 9_491_165, fail
        self.queries: list[tuple] = []
        self.planned: list[tuple] = []
        self.wrote = False
        self.closed = False
        self.subnets = SimpleNamespace(
            subnet_registration_cost=lambda: Bal(85_940_000_000),
            all=lambda: list(range(129)),
            subnet_hyperparameters=lambda netuid: {"tempo": 360, "immunity_period": 5000},
            commit_reveal_enabled=lambda netuid: True,
        )
        self.balances = SimpleNamespace(balance=lambda address: Bal(1_500_000_000))
        self.chain = SimpleNamespace(mev_shield_next_key=lambda: "0x" + "aa" * 32, is_fast_blocks=lambda: False)
        self.gamma = SimpleNamespace(tao_usd_price=lambda: {"price_usd": "207.09", "block": 9_491_000})

    def block_info(self, number: int):
        return SimpleNamespace(hash=self.genesis, number=number)

    def query(self, item, params=None):
        self.queries.append((item, params))
        if item[1] in self.fail:
            raise RuntimeError("storage read failed")
        if item == ("Drand", "LastStoredRound"):
            return 28_000_123
        if item == ("Drand", "Pulses"):
            return {"round": params[0], "signature": "0x" + "5a" * 48, "randomness": "0x" + "6b" * 32}
        return 7

    def constant(self, item):
        return 3

    def plan(self, intent, signer, **kw):
        self.planned.append((intent, signer))
        return SimpleNamespace(ok=True, to_dict=lambda: {"op": "serve_axon", "signer_address": signer.ss58_address})

    def execute(self, *args, **kw):
        self.wrote = True

    def submit_call(self, *args, **kw):
        self.wrote = True

    def close(self):
        self.closed = True


def run(argv: list[str], client: FakeLive, capsys) -> tuple[int, dict]:
    code = dryrun.main(argv, client_factory=lambda network: client)
    return code, json.loads(capsys.readouterr().out)


def test_ring3_report_covers_the_checklist_and_writes_nothing(capsys, tmp_path):
    client = FakeLive()
    w1 = throwaway_keypair().ss58_address
    out = tmp_path / "ring3.json"
    code, report = run(["--network", "finney", "--expect-spec", "490", "--netuid", "64", "--address", w1, "--out", str(out)], client, capsys)
    assert code == 0 and report["failed"] == [] and report["wrote_to_chain"] is False and report["schema"] == "roa.ring3-report/1"
    by_id = {entry["id"]: entry for entry in report["checks"]}
    assert {"M1.spec", "M1.block", "M1.genesis", "M2.lock-now", "M2.lock-last", "M2.rate-limit", "M3.limit", "M3.total", "M3.listed",
            "M4.immunity", "M4.stake-threshold", "M4.tao-weight", "M4.shield-key", "M4.commit-space", "M4.commit-fields", "M4.fast-blocks",
            "M4.hyper.64", "M4.commit-reveal.64", "M6.balance.1", "M7.oracle", "D1.last-round", "D1.pulse"} <= set(by_id)
    assert by_id["M1.spec"]["value"] == 490 and by_id["M1.genesis"]["value"]["hash"] == MAINNET_GENESIS_HASH
    assert by_id["M2.lock-now"]["value"]["rao"] == 85_940_000_000 and by_id["M3.listed"]["value"] == 129
    assert by_id["M6.balance.1"]["what"].endswith(w1) and by_id["M7.oracle"]["value"]["price_usd"] == "207.09"
    assert by_id["D1.pulse"]["value"]["signature"] == "0x" + "5a" * 48
    assert (("Drand", "Pulses"), [28_000_123]) in client.queries
    assert client.wrote is False and client.closed is True and client.planned == []
    assert json.loads(out.read_text()) == report
    assert any("M5" in line for line in report["not_covered"])


def test_the_client_wrapper_refuses_everything_that_is_not_a_read():
    client = FakeLive()
    guarded = dryrun.read_only_client(client)
    assert guarded.spec_version == 490 and guarded.query(("System", "Number")) == 7
    for name in ("execute", "submit_call", "sign", "wallet", "_client", "client", "compose", "transfer", "__dict__"):
        with pytest.raises(PermissionError):
            getattr(guarded, name)
    with pytest.raises(PermissionError):
        guarded.block = 1
    with pytest.raises(PermissionError):
        guarded._client = FakeLive()
    assert not hasattr(type(guarded), "_client") and type(guarded).__slots__ == ()  # no path back to the real client
    assert client.wrote is False
    assert {"execute", "submit_call"}.isdisjoint(dryrun.ALLOWED)


def test_a_chain_that_is_not_the_one_named_is_flagged(capsys):
    code, report = run(["--network", "finney"], FakeLive(genesis="0x" + "11" * 32), capsys)
    assert code == 3 and report["failed"] == ["M1.genesis"]
    assert "not mainnet's" in next(e for e in report["checks"] if e["id"] == "M1.genesis")["problem"]
    code, report = run(["--network", "local"], FakeLive(genesis=MAINNET_GENESIS_HASH), capsys)
    assert code == 3 and "IS mainnet" in next(e for e in report["checks"] if e["id"] == "M1.genesis")["problem"]
    code, report = run(["--network", "local"], FakeLive(genesis="0x" + "11" * 32), capsys)
    assert code == 0


def test_a_new_runtime_is_flagged(capsys):
    code, report = run(["--network", "finney", "--expect-spec", "490"], FakeLive(spec=491), capsys)
    entry = next(e for e in report["checks"] if e["id"] == "M1.spec")
    assert code == 3 and entry["ok"] is False and entry["value"] == 491 and "Ring 1 again" in entry["problem"]


def test_one_failed_read_is_reported_and_the_rest_still_run(capsys):
    code, report = run(["--network", "finney"], FakeLive(fail=("NetworkLastLockCost", "LastStoredRound")), capsys)
    assert code == 3 and report["failed"] == ["M2.lock-last", "D1.last-round"]
    failed = next(e for e in report["checks"] if e["id"] == "M2.lock-last")
    assert failed["error"].startswith("RuntimeError") and "value" not in failed
    assert "D1.pulse" not in {e["id"] for e in report["checks"]}  # no round, so no pulse is asked for
    assert next(e for e in report["checks"] if e["id"] == "M7.oracle")["ok"] is True


def test_the_plan_step_uses_an_address_that_cannot_sign(capsys):
    client = FakeLive()
    hotkey = throwaway_keypair().ss58_address
    argv = ["--network", "finney", "--netuid", "64", "--plan-serve-hotkey", hotkey, "--plan-serve-ip", "203.0.113.10", "--plan-serve-port", "8091"]
    code, report = run(argv, client, capsys)
    entry = next(e for e in report["checks"] if e["id"] == "P1.plan-serve")
    assert code == 0 and entry["ok"] is True and entry["value"]["sent"] is False and entry["value"]["signer_address"] == hotkey
    intent, signer = client.planned[0]
    with pytest.raises(Exception):
        signer.sign(b"x")
    assert client.wrote is False


def test_bad_command_lines_stop_before_any_connection(capsys):
    def never(network):
        raise AssertionError("no connection may be opened")

    assert dryrun.main(["--network", "finney", "--address", "not-an-address"], client_factory=never) == 2
    hotkey = throwaway_keypair().ss58_address
    assert dryrun.main(["--network", "finney", "--plan-serve-hotkey", hotkey], client_factory=never) == 2
    with pytest.raises(SystemExit):
        dryrun.main([], client_factory=never)  # the network is always named, never guessed
    capsys.readouterr()


def test_the_script_has_no_code_that_loads_a_key_or_sends():
    source = (SCRIPTS / "dryrun_mainnet_readonly.py").read_text(encoding="utf-8")
    banned = re.compile(r"\.execute\(|submit_call\(|\.sign\(|Keypair|Keyfile|Wallet\(|create_from_|set_weights|load_operator_key|mnemonic|--live")
    assert not banned.search(source)
    assert "bt.Subtensor(network)" in source and "bt.Subtensor()" not in source  # the target is always named


def test_plain_turns_sdk_values_into_exact_json():
    assert dryrun.plain(Bal(5)) == {"rao": 5, "text": "t0.000000005"}
    assert dryrun.plain(b"\x01\x02") == "0x0102" and dryrun.plain(0.1) == "0.1"
    assert dryrun.plain({"a": (1, None, True)}) == {"a": [1, None, True]}
    assert dryrun.plain(SimpleNamespace(value={"x": 1})) == {"x": 1}
    json.dumps(dryrun.plain(SimpleNamespace(hash="0xab", _private=1)), allow_nan=False)


# -- systemd unit templates -------------------------------------------------

HARDENING = (
    "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes", "CapabilityBoundingSet=",
    "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "SystemCallFilter=@system-service", "UMask=0077", "RestrictSUIDSGID=yes",
)


def services() -> list[Path]:
    return sorted(UNITS.glob("*.service"))


def test_expected_unit_templates_exist():
    assert [p.name for p in services()] == ["roa-judges-gateway.service", "roa-miner-step@.service", "roa-miner@.service", "roa-public-api.service"]
    assert (UNITS / "roa-miner-step@.timer").is_file() and (UNITS / "README.md").is_file()


@pytest.mark.parametrize("unit", [p.name for p in sorted(UNITS.glob("*.service"))])
def test_every_unit_is_hardened_and_runs_as_its_own_user(unit):
    text = (UNITS / unit).read_text(encoding="utf-8")
    for line in HARDENING:
        assert re.search(rf"^{re.escape(line)}$", text, re.M), (unit, line)
    user = re.search(r"^User=(\S+)$", text, re.M).group(1)
    assert user.startswith("roa-") and user != "root"
    assert "TEMPLATE" in text and "Nothing in this folder is installed by this repository" in text
    if "%i.hotkey" in text:  # a citizen's key reaches only its own instance (FC-18)
        assert "LoadCredential=roa-hotkey:/etc/roa/keys/%i.hotkey" in text and "--hotkey-path %d/roa-hotkey" in text


@pytest.mark.parametrize("unit", [p.name for p in sorted(UNITS.glob("*.service"))])
def test_no_unit_can_write_to_a_chain_or_send_work_by_itself(unit):
    text = (UNITS / unit).read_text(encoding="utf-8")
    commands = "\n".join(line for line in text.splitlines() if line.startswith("ExecStart="))
    assert commands.count("ExecStart=") == 1
    for banned in ("--live", "--i-understand-mainnet", "--send", "--key-path", "publish-endpoint", "finney", "0.0.0.0", "API_KEY", "sudo"):
        assert banned not in commands, (unit, banned)
    assert commands.startswith("ExecStart=/opt/roa/venv/bin/python -m roa.")
    if "--host" in commands:
        assert "--host 127.0.0.1" in commands


def test_secrets_are_in_a_root_only_file_and_never_on_a_command_line():
    gateway = (UNITS / "roa-judges-gateway.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/roa/judges.env" in gateway
    command = next(line for line in gateway.splitlines() if line.startswith("ExecStart="))
    assert re.findall(r"\$\{(\w+)\}", command) == ["ROA_GATEWAY_HOTKEY", "ROA_VALIDATOR_HOTKEY"]  # public addresses only
    example = (UNITS / "judges.env.example").read_text(encoding="utf-8")
    keys = re.findall(r"^(ROA_JUDGE_\w+_API_KEY)=(.*)$", example, re.M)
    assert len(keys) == 9 and all(value == "" for _, value in keys)
    assert "mode 0600" in example and "NEVER put this file in git" in example
    for name in ("judges.env.example", "miner.env.example"):
        for line in (UNITS / name).read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                key, _, value = line.partition("=")
                assert value in ("", "sr25519", "127.0.0.1", "8091", "0", "5"), (name, key)


def test_env_examples_name_every_setting_the_schedule_needs():
    from roa.judges.families import load_schedule

    from roa.judges.keyfiles import read_models

    example = (UNITS / "judges.env.example").read_text(encoding="utf-8")
    named = set(re.findall(r"^(ROA_\w+)=", example, re.M))
    # v3.1 routing update: a family with a key file takes its key from that private file,
    # and the public models config (roa/judges/config/models.json) supplies the OpenRouter
    # address and model ids; every OTHER setting must still be named in the example.
    configured = set(read_models())
    for family in load_schedule().families:
        needed = {family.api_key_env, family.base_url_env} | {spec.model_env for spec in family.tiers.values()}
        if family.key_file is not None:
            needed.discard(family.api_key_env)
        needed -= configured
        if family.route == "openrouter":
            needed -= {spec.model_env for spec in family.tiers.values()}  # vendor/model ids: models config or key file
        assert needed <= named, (family.family_id, sorted(needed - named))
    miner = set(re.findall(r"^(ROA_\w+)=", (UNITS / "miner.env.example").read_text(encoding="utf-8"), re.M))
    assert {"ROA_NETUID", "ROA_VALIDATOR_URL", "ROA_VALIDATOR_HOTKEY", "ROA_MINER_BIND", "ROA_MINER_PORT"} <= miner
