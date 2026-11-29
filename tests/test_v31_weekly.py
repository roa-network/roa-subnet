"""v3.1 weekly jobs: MinerBurned reconciliation, the vector step, the burn UID check."""

from __future__ import annotations

import json
from fractions import Fraction

import pytest

from _eco_util import make_world
from roa.common.testing import throwaway_keypair
from roa.economy import burn as B
from roa.economy import pipeline as PL
from roa.economy import split as SP
from roa.economy import weekly as W
from roa.economy.params import launch_params

WEEK = "2026-11-09"


def _evidence(world, day: str, burn_all: bool, jobs=()) -> dict:
    registered = {member.uid: member.hotkey for member in world.members}
    registered[9], registered[50] = world.treasury_hotkey, world.burn_hotkey
    inputs = PL.EpochInputs(
        netuid=77, day=day, version_key=0, params=launch_params(), members=world.members,
        registered=registered, jobs=list(jobs), treasury_uid=9, burn_uid=50,
        miner_row_usd_micro=500 * 10**6, burn_all=burn_all,
        validation_start_sha256=None if burn_all else "cd" * 32,
    )  # fmt: skip
    return json.loads(json.dumps(PL.run_epoch(inputs).evidence))


def _world():
    world = make_world(names=("ann", "bob", "cy"))
    world.treasury_hotkey = throwaway_keypair().ss58_address
    world.burn_hotkey = throwaway_keypair().ss58_address
    return world


def test_burn_week_reconciles_a_burn_all_week() -> None:
    world = _world()
    days = ["2026-11-09", "2026-11-10", "2026-11-11"]
    files = [_evidence(world, day, burn_all=True) for day in days]
    emission = {day: 1_000_000 for day in days}
    report = W.burn_week(files, emission, 3_000_000, B.OPTION_B, WEEK)
    assert report["status"] == "reconciled" and report["expected_burn_units"] == 3_000_000
    assert report["modes"] == ["pre-validation-burn-all"]
    short = W.burn_week(files, emission, 2_000_000, B.OPTION_B, WEEK)
    assert short["status"].startswith("FINDING")


def test_burn_week_refuses_forged_or_missing_inputs() -> None:
    world = _world()
    good = _evidence(world, "2026-11-10", burn_all=True)
    forged = json.loads(json.dumps(good))
    forged["outputs"]["burned"] = "0/1"
    with pytest.raises(W.WeeklyError, match="does not rebuild"):
        W.burn_week([forged], {"2026-11-10": 10}, 0, B.OPTION_B, WEEK)
    with pytest.raises(W.WeeklyError, match="no miner emission reading"):
        W.burn_week([good], {}, 0, B.OPTION_B, WEEK)
    with pytest.raises(W.WeeklyError, match="no evidence file of that week"):
        W.burn_week([good], {"2026-11-10": 10}, 0, B.OPTION_B, "2026-11-16")
    with pytest.raises(W.WeeklyError, match="two evidence files"):
        W.burn_week([good, good], {"2026-11-10": 10}, 10, B.OPTION_B, WEEK)


def test_earned_share_is_zero_in_burn_all_and_adds_up_in_earned_mode() -> None:
    world = _world()
    assert W.earned_share_of(_evidence(world, "2026-11-10", burn_all=True)) == 0
    world.fund("ann", 100)
    world.trade("ann", "bob", "job-1", 2)  # settled on 2026-11-13 (the test clock)
    jobs = world.market.settled_jobs()
    # FLOORFIX round 2b (an owner ruling, rule floorfix/2): this world gives no bond list, so nobody draws an
    # alive floor (before the fix every member in good standing got one, and that floor was the
    # only reason the share of the settle day was above 0). On the settle day the job's 72-hour
    # hold has not ended (CN-MI13), so nothing is earned at all.
    held = _evidence(world, "2026-11-13", burn_all=False, jobs=jobs)
    assert W.earned_share_of(held) == 0
    assert all(Fraction(item["floor"]) == 0 for item in held["outputs"]["shares"])
    # the credit day (settled day + hold_days 3): the share is earned credit, and it adds up
    earned = _evidence(world, "2026-11-16", burn_all=False, jobs=jobs)
    share = W.earned_share_of(earned)
    members = sum(Fraction(item["share"]) for item in earned["outputs"]["shares"])
    assert 0 < share <= 1 and share == members + Fraction(earned["outputs"]["treasury_tax"])
    assert all(Fraction(item["floor"]) == 0 for item in earned["outputs"]["shares"])
    assert any(Fraction(item["supply"]) > 0 for item in earned["outputs"]["shares"])  # bob's SP credit


def test_split_step_matches_the_step_rule_and_names_the_owner_call() -> None:
    world = _world()
    files = [_evidence(world, day, burn_all=True) for day in ("2026-11-09", "2026-11-10")]
    current = SP.SplitVector.of(SP.LAUNCH_BP)
    baselines = [Fraction(30, 100)] * 7
    out = W.split_step(current, baselines, files, WEEK, netuid=77)
    expected = SP.step_vector(current, baselines, Fraction(0))
    assert out["earned_share_last_week"] == "0/1" and out["proposed"] == expected.to_dict()
    assert out["changed"] == (expected != current)
    assert (out["call"] is None) == (not out["changed"])
    if out["changed"]:
        assert out["call"].startswith("btcli ") and "--netuid 77" in out["call"]
    assert out["proposed"]["miner_bp"] >= SP.STEP_M_MIN_BP  # burn-all keeps the miner slot at its floor


def test_burn_uid_check() -> None:
    owner = throwaway_keypair().ss58_address
    other = throwaway_keypair().ss58_address
    hotkeys = {50: throwaway_keypair().ss58_address, 51: throwaway_keypair().ss58_address}
    good = W.check_burn_uid(50, hotkeys, {50: owner, 51: other}, owner, immune_uids=[0, 50])
    assert good["ok"] and good["problems"] == []
    stranger = W.check_burn_uid(51, hotkeys, {50: owner, 51: other}, owner, immune_uids=[0, 51])
    assert not stranger["ok"] and "owner's coldkey" in stranger["problems"][0]
    prunable = W.check_burn_uid(50, hotkeys, {50: owner}, owner, immune_uids=[0])
    assert not prunable["ok"] and "pruning" in prunable["problems"][0]
    assert not W.check_burn_uid(None, hotkeys, {}, owner, [])["ok"]
    assert not W.check_burn_uid(99, hotkeys, {}, owner, [99])["ok"]
    reserve = W.check_burn_uid(51, hotkeys, {51: other}, owner, immune_uids=[51], option=B.OPTION_A)
    assert reserve["ok"]  # Option A: a Reserve UID's stake is burned weekly instead


def test_cli_burn_week_after_a_burn_all_epoch(tmp_path, monkeypatch) -> None:
    from test_eco_demo_cli import EXIT_OK, EXIT_REFUSED, Net, run

    net = Net(tmp_path, network="local", started=False)  # v3.1: the epoch runs on 2026-11-16, the credit day (CN-MI13)
    # FIX ROUND 5 (F3, option A): the weekly jobs read the network's evidence folder, which holds the record of
    # LIVE days only. A dry run leaves it empty, so the week has no evidence; the live run of the day gives it.
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and not (tmp_path / "data" / "evidence").exists(), err
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    code, out, err = run(net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key")), chain_factory=net.factory)
    assert code == EXIT_OK and len(net.chain.weight_calls) == 1, err
    readings = tmp_path / "readings.json"
    readings.write_text(json.dumps({"miner_emission_units": {"2026-11-16": 1000}, "chain_burned_units": 1000}))
    args = ["burn-week", "--config", str(net.config), "--week-of", "2026-11-16", "--readings", str(readings)]
    code, out, err = run(args)
    assert code == EXIT_OK, err
    assert '"status": "reconciled"' in out and (tmp_path / "data" / "weekly" / "burn-week-2026-11-16.json").exists()
    readings.write_text(json.dumps({"miner_emission_units": {"2026-11-16": 1000}, "chain_burned_units": 0}))
    code, out, _ = run(args)
    assert code == EXIT_REFUSED and "FINDING" in out
