"""Code-gap fixes, ninth pass: weights commit-reveal per network (owner decision an owner ruling item 4).

an owner ruling item 4 (2026-11-17): commit-reveal stays OFF on mainnet; the commit-reveal rows run on
testnet 615 only. an owner ruling item 1 (ON) still holds for the testnet. Every guard below has a test
that FAILS when the guard is taken out.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from roa.common.errors import ConfigError
from roa.economy import networks as NW

ROOT = Path(__file__).resolve().parent.parent


def _raw(network: str, reveal: bool) -> dict:
    from roa.common.testing import throwaway_keypair

    return {
        "schema": NW.CONFIG_SCHEMA, "network": network,
        "endpoint": "ws://127.0.0.1:9944" if network == "local" else None,
        "netuid": 300, "validator_hotkey": throwaway_keypair().ss58_address, "treasury_uid": 1, "burn_uid": 2,
        "oversight_address": throwaway_keypair().ss58_address, "expect_epoch_consensus": "Null",
        "expect_max_allowed_uids": 2500, "expect_commit_reveal": reveal, "allow_direct_hotkey": False,
        "params_file": None, "judge_schedule": None, "data_dir": "./data/x",
    }


def test_cg9_the_law_per_network_is_testnet_on_and_mainnet_off():
    assert NW.EXPECT_COMMIT_REVEAL == {"local": None, "test": True, "finney": False}
    assert set(NW.EXPECT_COMMIT_REVEAL) == set(NW.PROFILES)


@pytest.mark.parametrize("network, expected", [("test", True), ("finney", False)])
def test_cg9_shipped_files_follow_the_law(network, expected):
    raw = json.loads((ROOT / "config" / "networks" / f"{network}.json").read_text())
    assert raw["expect_commit_reveal"] is expected
    config = NW.load_config(ROOT / "config" / "networks" / f"{network}.json")
    assert config.expect_commit_reveal is expected
    assert config.send_rules().expect_commit_reveal is expected


def test_cg9_mainnet_on_is_refused_at_load():
    with pytest.raises(ConfigError, match=r"expect_commit_reveal must be false for finney") as info:
        NW.parse_config(_raw("finney", True))
    assert "#7257" in str(info.value)
    assert NW.parse_config(_raw("finney", False)).expect_commit_reveal is False


def test_cg9_testnet_off_is_still_refused_at_load():
    with pytest.raises(ConfigError, match=r"expect_commit_reveal must be true for test"):
        NW.parse_config(_raw("test", False))
    assert NW.parse_config(_raw("test", True)).expect_commit_reveal is True


@pytest.mark.parametrize("reveal", [True, False])
def test_cg9_a_local_chain_may_say_either(reveal):
    assert NW.parse_config(_raw("local", reveal)).send_rules().expect_commit_reveal is reveal


@pytest.mark.parametrize(
    "network, flag, expected",
    [
        ("finney", None, False),  # an owner ruling item 4
        ("test", None, True),  # an owner ruling item 1
        ("local", None, True),  # unchanged: the local fake chain runs with commit-reveal on
        ("finney", "on", True),  # an explicit flag still wins (and the chain check then refuses)
        ("test", "off", False),
    ],
)
def test_cg9_the_validator_command_default_follows_the_network(network, flag, expected):
    from roa.validator import __main__ as V

    argv = [] if flag is None else ["--commit-reveal", flag]
    args = V.build_parser().parse_args(argv)
    assert args.commit_reveal == flag
    assert V.expected_commit_reveal(args, SimpleNamespace(network=network)) is expected
    assert V._rules(args, SimpleNamespace(network=network)).expect_commit_reveal is expected


def test_cg9_a_mainnet_rule_refuses_a_chain_with_commit_reveal_on_and_passes_one_with_it_off():
    from test_eco_nullweights import Stage

    from roa.economy import nullweights as N

    rules = NW.load_config(ROOT / "config" / "networks" / "finney.json").send_rules()
    stage = Stage(commit_reveal=True)
    vector = stage.row().vector
    sender = N.NullWeightSender(stage.settings, stage.chain, rules=rules, key_loader=lambda path: stage.operator)
    plan = sender.plan(vector)
    assert plan["ok"] is False
    assert "chain: commit-reveal is on, and the scoring law expects it off" in plan["failures"]
    with pytest.raises(N.NullRefused):
        sender.send(vector)
    stage = Stage(commit_reveal=False)
    vector = stage.row().vector
    sender = N.NullWeightSender(stage.settings, stage.chain, rules=rules, key_loader=lambda path: stage.operator)
    plan = sender.plan(vector)
    assert plan["ok"] is True and plan["commit_reveal"] is False


def test_cg9_ballots_keep_their_own_commit_reveal_on_every_network():
    # The network field is the chain's WEIGHTS setting only. Council and weekly ballots
    # (an owner ruling item 2) never read it, so mainnet keeps sealed ballots (an owner ruling).
    governance = ROOT / "roa" / "governance"
    for name in ("sealed_vote.py", "tally.py", "council.py", "ballots.py"):
        text = (governance / name).read_text()
        assert "expect_commit_reveal" not in text, name
        assert "EXPECT_COMMIT_REVEAL" not in text, name
