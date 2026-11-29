"""CANONICAL-V3 alignment tests (memory/r99/CANONICAL-V3.md).

The core one: the self-dealing invariant holds at canonical values - a member that
trades with itself ALWAYS loses money, on both rails, at every Welfare return the WF
rules allow.
"""

from __future__ import annotations

import datetime as _dt
import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from _eco_util import make_world
from test_eco_scoring import sj
from roa.common.errors import ConfigError
from roa.economy import burn as B
from roa.economy import contribution as C
from roa.economy import invariant as I
from roa.economy import selfdeal as D
from roa.economy import split as SP
from roa.economy import welfare as W
from roa.economy.oracle import MICRO
from roa.economy.params import RAIL_BURN, RAIL_ESCROW, launch_params

ROOT = Path(__file__).resolve().parents[1]
USD = MICRO
DAY = "2026-11-13"


# ---------------------------------------------------------------- the invariant


def test_canonical_numbers_are_the_launch_numbers() -> None:
    p = launch_params()
    assert (p.job_tax_bp, p.emission_tax_bp) == (1000, 1000)
    assert (p.kappa_bp(RAIL_ESCROW), p.kappa_bp(RAIL_BURN)) == (7000, 8000)
    assert p.quality_gate_bp == 5000 and p.seed_draw_shares_bp == (6000, 3000, 1000)
    assert p.unplaced_policy == "burn" and p.split_target_bp == (1100, 0, 1500, 4100, 3300)


def test_self_deal_result_matches_the_published_worked_numbers() -> None:
    p = launch_params()
    assert I.self_deal_result(p) == Fraction(-37, 1000)  # -3.7% at c = 0
    assert I.self_deal_result(p, c=Fraction(3, 10)) == Fraction(-2095, 100000)  # published as -2.1%  # -2.1% at WF3 cap
    assert I.self_deal_result(p, c=Fraction(4, 10)) == Fraction(-156, 10000)  # published as -1.6%  # -1.6% at WF8 cap
    assert I.self_deal_result(p, fee=I.JUDGE_FEE) == Fraction(-42, 1000)  # judge fee takes another 0.5%
    assert I.burn_rail_back(p) == Fraction(72, 100)  # burn rail: 0.72 N back after tax
    assert I.extended_return(p, Fraction(3, 10)) == Fraction(7905, 10000)  # 0.63 + 0.16 = 0.79
    assert I.extended_return(p, Fraction(4, 10)) == Fraction(844, 1000)  # aggregate cap 0.844 < 0.85
    assert I.invariant_holds(p)


@pytest.mark.parametrize("levy_bp", [500, 750, 1000, 1250, 1500])
@pytest.mark.parametrize("tau_bp", [500, 1000, 1500])
@pytest.mark.parametrize("c", [Fraction(0), Fraction(1, 10), Fraction(3, 10), Fraction(4, 10)])
@pytest.mark.parametrize("h", [Fraction(0), Fraction(1, 2), Fraction(1)])
def test_self_trade_always_loses_across_the_allowed_bands(levy_bp, tau_bp, c, h) -> None:
    p = replace(launch_params(), job_tax_bp=levy_bp, emission_tax_bp=tau_bp)
    assert I.self_deal_result(p, c=c, h=h) < 0
    assert I.burn_rail_back(p) < 1


@pytest.mark.parametrize("kappa_bp", [1, 5000, 7000, 8000, 9999])
def test_any_allowed_kappa_keeps_a_self_trade_at_a_loss_at_c_zero(kappa_bp) -> None:
    # v3.1: kD + kS must equal kappa on each rail (params check); keep the published split's proportions
    dc_e, dc_b = kappa_bp * 2500 // 7000, kappa_bp * 1000 // 8000
    p = replace(launch_params(), credit_ceiling_escrow_bp=kappa_bp, credit_ceiling_burn_bp=kappa_bp, credit_dc_escrow_bp=dc_e,
                credit_sp_escrow_bp=kappa_bp - dc_e, credit_dc_burn_bp=dc_b, credit_sp_burn_bp=kappa_bp - dc_b)  # fmt: skip
    assert I.self_deal_result(p) < 0 and I.burn_rail_back(p) < 1


def _earned_over_window(world, jobs, params, row_usd):
    counted = D.count_jobs(jobs, world.members, params)
    start = _dt.date.fromisoformat(DAY)
    totals: dict[str, Fraction] = {}
    for offset in range(params.window_days + 2):
        day = (start + _dt.timedelta(days=offset)).isoformat()
        scores = C.score_members(counted, world.members, params, day)
        shares = C.row_shares(scores, {}, params, has_treasury_uid=True, miner_row_usd_micro=row_usd)
        for address, item in shares.members.items():
            totals[address] = totals.get(address, Fraction(0)) + (item.supply + item.demand) * row_usd
        assert shares.total() == 1
    return totals


@pytest.mark.parametrize("usd", [100, 1000, 20_000])
@pytest.mark.parametrize("row_usd", [1000 * USD, 300_000 * USD])
def test_end_to_end_self_trade_over_the_whole_window_earns_at_most_kappa_times_the_levy(usd, row_usd) -> None:
    world = make_world()
    params = replace(launch_params(), pair_cap_bp=10000)
    job = sj(world, "wash", "ann", "bob", usd=usd)  # ann pays bob: one owner behind both
    levy = Fraction(usd * USD * params.job_tax_bp, 10_000)
    totals = _earned_over_window(world, [job], params, row_usd)
    # v3.1 lanes: a job is credited once (when its hold ends) and the member's share is already
    # after the Treasury allocation te (CN-TX2), so what the pair earns is at most kappa x levy x (1 - te)
    earned = totals.get(world.addr("ann"), 0) + totals.get(world.addr("bob"), 0)
    kappa = Fraction(params.kappa_bp(RAIL_ESCROW), 10_000)
    after_emission_levy = kappa * levy * (1 - Fraction(params.emission_tax_bp, 10_000))
    assert 0 < earned <= after_emission_levy
    assert earned - levy < 0  # the pair always loses
    assert (levy - earned) / (usd * USD) >= Fraction(37, 1000)  # -3.7% at c = 0, the published worked number


def test_the_ceiling_can_never_reach_one_or_be_switched_off() -> None:
    for name in ("credit_ceiling_escrow_bp", "credit_ceiling_burn_bp"):
        for value in (0, 10000):
            with pytest.raises(ConfigError):
                replace(launch_params(), **{name: value})


# ---------------------------------------------------------------- burn + reconciliation


def test_unearned_emission_is_burned_and_reconciled_weekly() -> None:
    world = make_world()
    shares = C.row_shares(C.score_members([], world.members, launch_params(), DAY), {}, launch_params(), has_treasury_uid=True)
    # v3.1 (CN-MI10, CN-TX2): with no credit nothing goes to the Treasury and all but the alive floor is burned
    members = len(shares.members)
    assert shares.burned == 1 - Fraction(members, 320_000) and shares.treasury_tax == 0 and shares.treasury_unplaced == 0
    lines = [B.BurnLine(f"2026-11-{9 + d:02d}", 1_000_000, Fraction(81, 100), "ab" * 32) for d in range(7)]  # a typical day
    ok = B.weekly_reconciliation(lines, 7 * 810_000, B.OPTION_B, "2026-11-09")
    assert ok["status"] == "reconciled" and ok["kept_units"] == 0 and ok["source"].startswith("MinerBurned")
    bad = B.weekly_reconciliation(lines, 7 * 700_000, B.OPTION_B, "2026-11-09")
    assert bad["status"].startswith("FINDING")
    a = B.weekly_reconciliation(lines, 7 * 810_000, B.OPTION_A, "2026-11-09")
    assert a["instruction"]["signed"] is False
    with pytest.raises(B.BurnError):
        B.weekly_reconciliation(lines + lines[:1], 0, B.OPTION_B, "2026-11-09")


# ---------------------------------------------------------------- split


def test_launch_vector_and_step_rule() -> None:
    assert SP.launch_vector(Fraction(40, 100)).as_tuple() == (1100, 0, 1500, 4100, 3300)
    assert SP.launch_vector(Fraction(4051, 10000)).as_tuple() == (1000, 0, 1500, 4200, 3300)
    assert SP.required_validator_bp(Fraction(30, 100)) == 3500
    assert SP.required_validator_bp(Fraction(3960, 10000)) == 4100  # 0.401 rounds up to 0.41
    launch = SP.launch_vector(Fraction(40, 100))
    up = SP.step_vector(launch, [Fraction(4120, 10000)], Fraction(10, 100))
    assert up.validator_bp == 4200  # raised at once
    six = SP.step_vector(launch, [Fraction(30, 100)] * 6, Fraction(10, 100))
    assert six.validator_bp == 4100  # not lowered on fewer than 7 readings
    # G1 (N02): the lead is g = 0.02 (not + 0.10), so the end state needs 0.48 earned
    seven = SP.step_vector(launch, [Fraction(30, 100)] * 7, Fraction(48, 100))
    assert seven.as_tuple() == (0, 0, 1500, 3500, 5000)  # the end state
    assert SP.step_vector(launch, [Fraction(30, 100)] * 7, Fraction(45, 100)).miner_bp == 4700  # 0.45 + 0.02
    mid = SP.step_vector(launch, [Fraction(30, 100)] * 7, Fraction(20, 100))
    assert mid.miner_bp == 3300 and mid.recycle_bp == 0 and mid.burn_bp == 1700  # M = clamp(0.33, 0.50, 0.20 + 0.02)
    assert sum(mid.as_tuple()) == 10000 and mid.owner_bp == 1500


# ---------------------------------------------------------------- welfare WF1-WF8


def test_welfare_rules_wf1_to_wf8() -> None:
    clean = [W.SpendLine(600, W.CAT_SHARED), W.SpendLine(100, W.CAT_GRANT, cluster="c1"), W.SpendLine(300, W.CAT_OTHER)]
    assert W.check_month(clean, 1000) == []
    found = " ".join(W.check_month([
        W.SpendLine(300, W.CAT_SHARED, per_head=True),
        W.SpendLine(400, W.CAT_ACTIVITY, cluster="c1", cash=True),
        W.SpendLine(300, W.CAT_GRANT, cluster="c2", from_unsold_alpha=True),
    ], 500, grants_this_quarter={"c2": 1900}))
    for rule in ("WF1", "WF2", "WF3", "WF4", "WF5", "WF6", "WF8"):
        assert rule in found
    assert W.wf7_overdue("2026-11-01", "2026-11-12", executed=False)
    assert not W.wf7_overdue("2026-11-01", "2026-11-11", executed=False)


def test_welfare_vote_tally_and_payment_gate() -> None:
    roll = {f"c{i}": 100 for i in range(12)}
    yes = [W.Ballot(f"c{i}", 100, 10000, True) for i in range(8)]
    no = [W.Ballot(f"c{i}", 100, 10000, False) for i in range(8, 12)]
    result = W.tally(yes + no, roll, council_seated=True)
    assert result["passes"] and result["binding"] and result["result"] == "passed"
    assert W.tally(yes + no, roll, council_seated=False)["result"] == "advisory-pass"
    small = {f"c{i}": 100 for i in range(9)}
    assert W.tally([W.Ballot(f"c{i}", 100, 10000, True) for i in range(9)], small, True)["binding"] is False
    assert W.tally(yes[:2], roll, True)["quorum"] is False
    assert W.payment_allowed(["clerk", "opener", "verifier", "verifier"], True, "2026-11-10T00:00:00Z", "2026-11-13T00:00:00Z")
    assert not W.payment_allowed(["clerk", "opener", "verifier"], True, "2026-11-10T00:00:00Z", "2026-11-13T00:00:00Z")
    assert not W.payment_allowed(["clerk", "opener", "verifier", "verifier"], True, "2026-11-10T00:00:00Z", "2026-11-12T23:00:00Z")
    assert not W.payment_allowed(["clerk", "opener", "verifier", "verifier"], False, "2026-11-10T00:00:00Z", "2026-11-14T00:00:00Z")


# ---------------------------------------------------------------- configs


@pytest.mark.parametrize("name", ["test"])
def test_commit_reveal_is_on_in_network_configs(name) -> None:
    # an owner ruling item 1, testnet 615 only since an owner ruling item 4 (C1/V3 run on testnet 615 only).
    raw = json.loads((ROOT / "config" / "networks" / f"{name}.json").read_text())
    assert raw["expect_commit_reveal"] is True and "burn_uid" in raw


@pytest.mark.parametrize("name", ["test"])
def test_the_loader_takes_commit_reveal_on(name) -> None:
    from roa.economy import networks as NW

    config = NW.load_config(ROOT / "config" / "networks" / f"{name}.json")
    assert config.expect_commit_reveal is True


@pytest.mark.parametrize("name", ["finney"])
def test_commit_reveal_is_off_in_network_configs(name) -> None:
    # an owner ruling item 4 (2026-11-17): commit-reveal stays OFF on mainnet.
    raw = json.loads((ROOT / "config" / "networks" / f"{name}.json").read_text())
    assert raw["expect_commit_reveal"] is False and "burn_uid" in raw


@pytest.mark.parametrize("name", ["finney"])
def test_the_loader_takes_commit_reveal_off_on_mainnet(name) -> None:
    from roa.economy import networks as NW

    config = NW.load_config(ROOT / "config" / "networks" / f"{name}.json")
    assert config.expect_commit_reveal is False and config.send_rules().expect_commit_reveal is False


def test_judge_caps_match_canonical_row_10() -> None:
    raw = json.loads((ROOT / "roa" / "judges" / "config" / "caps.json").read_text())
    assert sum(raw["month_usd"].values()) + raw["reserve_usd"] == 300
    assert max(raw["month_usd"].values()) <= 90
