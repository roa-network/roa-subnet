"""Null-consensus weights: one validator, raw u16 rows, up to 2,500 UIDs."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from roa.common.chain import ACTION_SET_WEIGHTS
from roa.common.config import MAINNET_GENESIS_HASH, Mode
from roa.common.errors import DryRunOnly, GuardError
from roa.common.fakechain import FakeChainError
from roa.common.testing import live_test_settings, test_permit, throwaway_keypair
from roa.economy import contribution as C
from roa.economy import nullweights as N
from roa.economy.params import launch_params

NETUID = 7
DAY = "2026-11-13"


def member_share(hotkey: str, uid: int, share: Fraction) -> C.MemberShare:
    zero = Fraction(0)
    return C.MemberShare(hotkey, uid, zero, share, zero, zero, zero, zero, zero, share)


def shares_of(parts: dict[int, Fraction], hotkeys: dict[int, str], tax: Fraction = Fraction(0), unplaced: Fraction = Fraction(0)) -> C.RowShares:
    return C.RowShares(
        members={hotkeys[uid]: member_share(hotkeys[uid], uid, share) for uid, share in parts.items()},
        treasury_tax=tax,
        treasury_unplaced=unplaced,
        stranded=Fraction(0),
    )


class Stage:
    """A Null subnet on the fake chain: UID 0 is the validator, UID 1 the Treasury, the rest members."""

    def __init__(self, members: int = 4, commit_reveal: bool = False) -> None:
        self.validator = throwaway_keypair()
        self.operator = throwaway_keypair()
        self.treasury = throwaway_keypair()
        self.keys = {uid: throwaway_keypair() for uid in range(2, 2 + members)}
        self.chain = N.FakeNullChain(netuid=NETUID, commit_reveal=commit_reveal)
        self.chain.register(0, self.validator.ss58_address)
        self.chain.register(1, self.treasury.ss58_address)
        for uid, key in self.keys.items():
            self.chain.register(uid, key.ss58_address)
        self.chain.stake = {0: 1_000_000, 2: 10}
        self.chain.grant_weights_proxy(self.validator.ss58_address, self.operator.ss58_address)
        self.hotkeys = {uid: key.ss58_address for uid, key in self.keys.items()}
        self.settings = replace(live_test_settings(netuid=NETUID), validator_hotkey_ss58=self.validator.ss58_address)

    def sender(self, signer=None, settings=None, **more) -> N.NullWeightSender:
        key = signer or self.operator
        rules = N.SendRules(expect_commit_reveal=self.chain.commit_reveal)
        return N.NullWeightSender(settings or self.settings, self.chain, rules=rules, key_loader=lambda path: key, **more)

    def row(self, parts: dict[int, Fraction] | None = None, tax: Fraction = Fraction(1, 10)) -> N.RowBuild:
        parts = parts or {2: Fraction(4, 10), 3: Fraction(3, 10), 4: Fraction(1, 10), 5: Fraction(1, 10)}
        shares = shares_of(parts, self.hotkeys, tax=tax)
        return N.build_row(shares, dict(self.chain.uids), NETUID, DAY, version_key=3, treasury_uid=1)


# ---------------------------------------------------------------------------
# shares -> raw units
# ---------------------------------------------------------------------------


def test_row_scales_the_largest_share_to_65535_and_keeps_ratios() -> None:
    stage = Stage()
    build = stage.row()
    vector = build.vector
    assert vector.uids == (1, 2, 3, 4, 5)
    assert vector.units == (16384, 65535, 49151, 16384, 16384)
    assert build.treasury_uid == 1 and build.treasury_units == 16384
    assert build.max_rounding_error < Fraction(1, 100_000)
    assert build.to_dict()["vector_sha256"] == vector.sha256


def test_a_tiny_share_is_carried_never_rounded_up() -> None:
    """v3.1 fix pass (EC-1): a share below one unit is not rounded up to a unit; it goes to
    the carry ledger and is paid when the carried amount reaches a unit."""
    stage = Stage()
    tiny = Fraction(1, 10**9)
    build = stage.row({2: Fraction(9, 10) - tiny, 3: tiny}, tax=Fraction(1, 10))
    assert 3 not in build.vector.uids
    assert build.carry_out[stage.hotkeys[3]] == tiny
    assert build.to_dict()["carry_out"][stage.hotkeys[3]] == "1/1000000000"


def _floor_stage(floor_uids: int = 2000):
    registered = {uid: f"hk{uid}" for uid in range(0, floor_uids + 10)}
    zero = Fraction(0)
    floor = Fraction(1, 320_000)
    members = {f"hk{uid}": member_share(f"hk{uid}", uid, floor) for uid in range(10, 10 + floor_uids)}
    members["hk2"] = member_share("hk2", 2, Fraction(20, 100))
    treasury = Fraction(2, 100)
    burned = 1 - floor * floor_uids - Fraction(20, 100) - treasury
    shares = C.RowShares(members=members, treasury_tax=treasury, treasury_unplaced=zero, stranded=zero, burned=burned)
    return registered, shares, floor


def test_the_alive_floor_costs_its_cap_on_every_row_and_is_paid_in_full_over_time() -> None:
    """v3.1 fix pass (EC-1): 2,000 floor UIDs at 1/320,000 of the row each. Rounding each up
    to one unit made the floor about 2.26% of the row (cap 1%); with the carry ledger every
    entry is within one unit of what it is owed, each row's floor stays within a few units
    of 0.625% (under the 1% cap), the burn keeps 65,535 units, and over ten rows every UID's
    pay plus its carry equals its shares."""
    registered, shares, floor = _floor_stage()
    carry: dict = {}
    paid = {uid: Fraction(0) for uid in range(10, 2010)}
    days = 10
    for day in range(days):
        build = N.build_row(shares, registered, NETUID, f"2026-12-{10 + day:02d}", 3, treasury_uid=1, burn_uid=9, carry_in=carry)
        units = dict(zip(build.vector.uids, build.vector.units))
        total = sum(units.values())
        assert units[9] == N.U16_MAX
        floor_units = sum(units.get(uid, 0) for uid in range(10, 2010))
        assert abs(Fraction(floor_units, total) - floor * 2000) <= Fraction(5, total)
        assert Fraction(floor_units, total) < Fraction(1, 100)
        assert all(abs(value) < Fraction(2, total) for value in build.carry_out.values())
        for uid in range(10, 2010):
            paid[uid] += Fraction(units.get(uid, 0), total)
        carry = dict(build.carry_out)
    for uid in range(10, 2010):
        assert abs(paid[uid] + carry.get(f"hk{uid}", 0) - days * floor) < Fraction(days, 10**12)
    assert all(paid[uid] > 0 for uid in paid)  # every floor UID was paid at least once in ten rows


def test_the_carry_ledger_round_trips_and_refuses_nonsense() -> None:
    carry = {"hkA": Fraction(3, 10**12), N.TREASURY_CARRY_KEY: Fraction(-1, 10**12)}
    assert N.carry_from_dict(N.carry_to_dict(carry)) == carry
    assert N.carry_to_dict({"hkB": Fraction(0)}) == {}
    with pytest.raises(N.NullRefused, match="not a fraction"):
        N.carry_from_dict({"hkA": "one third"})
    with pytest.raises(N.NullRefused, match="not a part of the row"):
        N.carry_from_dict({"hkA": "3/2"})


def test_a_carry_of_a_hotkey_that_left_its_uid_is_forfeited() -> None:
    stage = Stage()
    gone = throwaway_keypair().ss58_address
    build = N.build_row(shares_of({2: Fraction(9, 10)}, stage.hotkeys, tax=Fraction(1, 10)), dict(stage.chain.uids), NETUID, DAY,
                        version_key=3, treasury_uid=1, carry_in={gone: Fraction(1, 10**6), stage.hotkeys[4]: Fraction(1, 10**6)})
    assert {"uid": None, "hotkey": gone, "reason": "carry forfeited: the hotkey holds no UID"} in build.dropped
    assert gone not in build.carry_out


def test_members_whose_hotkey_left_its_uid_are_dropped_with_a_reason() -> None:
    stage = Stage()
    newcomer = throwaway_keypair()
    stage.chain.swap_hotkey(3, newcomer.ss58_address)
    build = stage.row()
    assert 3 not in build.vector.uids
    assert build.dropped == ({"uid": 3, "hotkey": stage.hotkeys[3], "reason": "the hotkey no longer holds this UID"},)


def test_treasury_share_needs_a_registered_treasury_uid_that_is_not_a_member() -> None:
    stage = Stage()
    shares = shares_of({2: Fraction(9, 10)}, stage.hotkeys, tax=Fraction(1, 10))
    registered = dict(stage.chain.uids)
    with pytest.raises(N.NullRefused, match="no Treasury UID is configured"):
        N.build_row(shares, registered, NETUID, DAY, 3, treasury_uid=None)
    with pytest.raises(N.NullRefused, match="not registered"):
        N.build_row(shares, registered, NETUID, DAY, 3, treasury_uid=99)
    with pytest.raises(N.NullRefused, match="both a member and the Treasury"):
        N.build_row(shares, registered, NETUID, DAY, 3, treasury_uid=2)
    no_tax = shares_of({2: Fraction(1)}, stage.hotkeys)
    assert N.build_row(no_tax, registered, NETUID, DAY, 3).vector.uids == (2,)


def test_no_shares_means_an_empty_row() -> None:
    stage = Stage()
    build = N.build_row(shares_of({}, stage.hotkeys), dict(stage.chain.uids), NETUID, DAY, 3)
    assert build.vector is None and build.to_dict()["vector"] is None


def test_a_full_house_of_2500_fits_one_row() -> None:
    hotkeys = {uid: f"hk{uid}" for uid in range(2500)}
    parts = {uid: Fraction(1, 2500) for uid in range(2500)}
    build = N.build_row(shares_of(parts, hotkeys), hotkeys, NETUID, DAY, 3)
    assert len(build.vector.uids) == 2500 and set(build.vector.units) == {65535}
    with pytest.raises(N.NullRefused, match="the limit is 2500"):
        more = {uid: f"hk{uid}" for uid in range(2501)}
        N.build_row(shares_of({uid: Fraction(1, 2501) for uid in range(2501)}, more), more, NETUID, DAY, 3)


# ---------------------------------------------------------------------------
# checks before signing
# ---------------------------------------------------------------------------


def test_consensus_name() -> None:
    assert N.consensus_name("Null") == "Null" and N.consensus_name({"Null": None}) == "Null" and N.consensus_name(1) == "Null"
    assert N.consensus_name("Yuma") == "Yuma" and N.consensus_name(0) == "Yuma" and N.consensus_name(True) == "Yuma"


def test_checks_pass_on_a_healthy_null_subnet() -> None:
    stage = Stage()
    vector = stage.row().vector
    view = stage.chain.null_view(NETUID)
    assert view.permit_uids == (0,)
    assert N.check_null(view, stage.validator.ss58_address, vector) == []
    assert N.check_limits(stage.chain.weights_settings(NETUID), vector) == []


def test_refuses_when_another_hotkey_holds_the_permit() -> None:
    stage = Stage()
    stage.chain.stake[2] = 5_000_000  # a member's stake has overtaken the validator's
    failures = N.check_null(stage.chain.null_view(NETUID), stage.validator.ss58_address, stage.row().vector)
    assert len(failures) == 1 and "UID 2 holds the sole validator permit, not our UID 0" in failures[0]
    with pytest.raises(N.NullRefused, match="tell the owner"):
        stage.sender().send(stage.row().vector)
    assert stage.chain.weight_calls == []


def test_refuses_on_yuma_or_on_more_than_one_mechanism_or_too_many_uids() -> None:
    stage = Stage()
    vector = stage.row().vector
    stage.chain.consensus = "Yuma"
    assert "not Null" in N.check_null(stage.chain.null_view(NETUID), stage.validator.ss58_address, vector)[0]
    stage.chain.consensus = "Null"
    stage.chain.mechanism_count = 2
    stage.chain.max_allowed_uids = 2500
    failures = N.check_null(stage.chain.null_view(NETUID), stage.validator.ss58_address, vector)
    assert any("exactly one" in item for item in failures) and any("above the Null budget of 1250" in item for item in failures)


def test_refuses_a_row_that_pays_the_validator_or_an_unregistered_uid() -> None:
    stage = Stage()
    view = stage.chain.null_view(NETUID)
    own = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=(0, 2), units=(1, 65535))
    assert "validator is not a miner" in N.check_null(view, stage.validator.ss58_address, own)[0]
    ghost = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=(2, 77), units=(1, 65535))
    assert "not registered: [77]" in N.check_null(view, stage.validator.ss58_address, ghost)[0]
    assert "not registered on the subnet" in N.check_null(view, throwaway_keypair().ss58_address, None)[0]


def test_chain_limits_for_a_raw_row() -> None:
    stage = Stage(commit_reveal=True)
    vector = stage.row().vector
    settings = stage.chain.weights_settings(NETUID)
    assert N.check_limits(settings, vector) == []
    assert "min_allowed_weights is 9" in N.check_limits(replace(settings, min_allowed_weights=9), vector)[0]
    assert "above max_weight_limit" in N.check_limits(replace(settings, max_weight_limit=1000), vector)[0]
    big = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=tuple(range(2500)), units=(65535,) * 2500)
    assert N.check_limits(settings, big) == []  # 2,500 entries fit one mechanism's commit
    assert "commit limit is 8192" in N.check_limits(settings, big, mechanism_count=4)[0]


# ---------------------------------------------------------------------------
# the sender
# ---------------------------------------------------------------------------


def test_plan_reads_and_signs_nothing() -> None:
    stage = Stage()
    vector = stage.row().vector
    plan = stage.sender().plan(vector)
    assert plan["ok"] is True and plan["due"] is True and plan["entries"] == 5
    assert plan["epoch_consensus"] == "Null" and plan["permit_uids"] == [0]
    assert plan["vector_sha256"] == vector.sha256 and stage.chain.weight_calls == []


def test_send_through_the_operators_weights_proxy_sets_the_exact_row() -> None:
    stage = Stage()
    vector = stage.row().vector
    sender = stage.sender()
    result = sender.send(vector)
    assert result["sent"] is True
    (call,) = stage.chain.weight_calls
    assert call["chain_uids"] == list(vector.uids) and call["chain_values"] == list(vector.units)
    assert call["raw_u16"] is True and call["proxy_type"] == "Weights"
    assert call["origin"] == stage.validator.ss58_address and call["signer_address"] == stage.operator.ss58_address
    assert call["call"]["function"] == "set_mechanism_weights"
    payout = stage.chain.payout()
    assert payout[2] == Fraction(65535, sum(vector.units)) and sum(payout.values()) == 1
    assert sender.state.last_vector_sha256 == vector.sha256
    again = sender.send(vector)  # the same row inside the rate limit is not sent twice
    assert again["sent"] is False and "rate limit" in again["reason"]
    assert N.NullSenderState.from_dict(sender.state.to_dict()).last_block == sender.state.last_block


def test_dry_run_sends_nothing() -> None:
    stage = Stage()
    settings = replace(stage.settings, mode=Mode.DRY_RUN)
    result = stage.sender(settings=settings).send(stage.row().vector)
    assert result == {"sent": False, "reason": "dry run: nothing is signed", "vector_sha256": stage.row().vector.sha256}
    assert stage.chain.weight_calls == []


def test_the_validator_hotkey_itself_is_refused_as_the_signing_key() -> None:
    stage = Stage()
    with pytest.raises(GuardError, match="Weights proxy"):
        stage.sender(signer=stage.validator).send(stage.row().vector)
    direct = stage.sender(signer=stage.validator, allow_direct_hotkey=True).send(stage.row().vector)
    assert direct["sent"] is True and stage.chain.weight_calls[-1]["proxy_type"] is None  # local chain and testnet only


def test_direct_hotkey_is_never_accepted_on_mainnet() -> None:
    stage = Stage()
    stage.chain.genesis = MAINNET_GENESIS_HASH
    unconfirmed = replace(stage.settings, network="finney", i_understand_mainnet=True)
    with pytest.raises(GuardError, match="typed on the command line"):  # the write guard comes first
        stage.sender(signer=stage.validator, settings=unconfirmed, allow_direct_hotkey=True).send(stage.row().vector)
    settings = replace(unconfirmed, network_explicit=True)
    sender = stage.sender(signer=stage.validator, settings=settings, allow_direct_hotkey=True)
    with pytest.raises(GuardError, match="on mainnet nothing else is accepted"):
        sender.send(stage.row().vector)
    assert stage.chain.weight_calls == []


def test_a_key_without_the_proxy_is_stopped_by_the_chain_plan() -> None:
    stage = Stage()
    stranger = throwaway_keypair()
    with pytest.raises(N.NullRefused, match="NotProxy"):
        stage.sender(signer=stranger).send(stage.row().vector)


def test_send_refuses_a_row_for_another_subnet_or_without_a_validator_address() -> None:
    stage = Stage()
    other = N.WeightVector(netuid=9, day=DAY, version_key=3, uids=(2,), units=(65535,))
    with pytest.raises(N.NullRefused, match="the settings say 7"):
        stage.sender().send(other)
    settings = replace(stage.settings, validator_hotkey_ss58=None)
    with pytest.raises(N.NullRefused, match="no validator hotkey address"):
        stage.sender(settings=settings).send(stage.row().vector)


def test_commit_reveal_row_is_committed_and_takes_effect_later() -> None:
    stage = Stage(commit_reveal=True)
    result = stage.sender().send(stage.row().vector)
    assert result["sent"] is True
    call = stage.chain.weight_calls[-1]
    assert call["call"]["function"] == "commit_timelocked_mechanism_weights"
    assert call["effective_block"] == call["block"] + 360


def test_fake_null_chain_rules() -> None:
    stage = Stage()
    permit = test_permit(stage.chain, ACTION_SET_WEIGHTS, netuid=NETUID)
    member = stage.keys[2]
    with pytest.raises(FakeChainError, match="NotAuthorized"):
        stage.chain.send_raw_weights(netuid=NETUID, uids=[3], units=[5], version_key=0, signer=member, proxy_for=None, permit=permit)
    plan = stage.chain.plan_raw_weights(netuid=NETUID, uids=[2, 3], units=[0, 70000], version_key=0, signer=stage.validator, proxy_for=None)
    assert any("0 to 65535" in item for item in plan["violations"])
    zeros = stage.chain.plan_raw_weights(netuid=NETUID, uids=[2], units=[0], version_key=0, signer=stage.validator, proxy_for=None)
    assert any("all weights are zero" in item for item in zeros["violations"])
    ghost = stage.chain.plan_raw_weights(netuid=NETUID, uids=[77], units=[1], version_key=0, signer=stage.validator, proxy_for=None)
    assert any("not registered" in item for item in ghost["violations"])
    stage.chain.consensus = "Yuma"
    yuma = stage.chain.plan_raw_weights(netuid=NETUID, uids=[2], units=[1], version_key=0, signer=stage.validator, proxy_for=None)
    assert any("requires a subnet running Null" in item for item in yuma["violations"])


def test_an_empty_history_pays_every_uid_the_same_and_permit_ties_go_to_the_lowest_uid() -> None:
    stage = Stage(members=2)
    payout = stage.chain.payout()
    assert payout == {uid: Fraction(1, 4) for uid in range(4)}
    stage.chain.stake = {2: 50, 3: 50}
    assert stage.chain.permit_uid() == 2
    stage.chain.stake = {}
    assert stage.chain.permit_uid() is None and stage.chain.null_view(NETUID).permit_uids == ()
    failures = N.check_null(stage.chain.null_view(NETUID), stage.validator.ss58_address, None)
    assert "0 UIDs hold a validator permit" in failures[0]


def test_row_from_real_scores_end_to_end() -> None:
    """Scores -> shares -> row -> chain payout: the Treasury UID receives te of the paid credit."""
    stage = Stage()
    params = launch_params()
    scores = {
        hotkey: C.MemberScore(hotkey=hotkey, uid=uid, work_trusted=Fraction(100 * (uid - 1) * 10**6))  # USD of Lane B credit
        for uid, hotkey in stage.hotkeys.items()
    }
    # v3.1 lanes: credit in USD on a USD 10,000 row; the Treasury UID gets te of the paid credit (CN-TX2)
    shares = C.row_shares(scores, {}, params, has_treasury_uid=True, miner_row_usd_micro=10_000 * 10**6)
    with pytest.raises(N.NullRefused, match="no burn UID"):
        N.build_row(shares, dict(stage.chain.uids), NETUID, DAY, 3, treasury_uid=1)
    stage.chain.register(90, throwaway_keypair().ss58_address)  # the burn UID
    build = N.build_row(shares, dict(stage.chain.uids), NETUID, DAY, 3, treasury_uid=1, burn_uid=90)
    stage.sender().send(build.vector)
    payout = stage.chain.payout()
    assert shares.treasury > 0 and abs(payout[1] - shares.treasury) < Fraction(1, 10_000)  # 10% of the paid credit
    assert shares.burned > 0 and abs(payout[90] - shares.burned) < Fraction(1, 10_000)  # unearned: burned, never kept
    assert payout[5] > payout[4] > payout[3] > payout[2] > 0
    with pytest.raises(DryRunOnly):
        from roa.common.guard import WriteGuard

        WriteGuard(replace(stage.settings, mode=Mode.DRY_RUN)).check_write(
            action=ACTION_SET_WEIGHTS, chain_genesis_hash=stage.chain.genesis_hash()
        )
