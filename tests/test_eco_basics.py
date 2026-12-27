"""ROA-Economy basics: signed records, assets, parameters, prices."""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import assets as A
from roa.economy import oracle as O
from roa.economy import signed as S
from roa.economy.params import (
    DEFAULT_LADDER,
    PARAMS_SCHEMA,
    EconomyParams,
    PenaltyStep,
    launch_params,
)

# ---------------------------------------------------------------------------
# signed records
# ---------------------------------------------------------------------------


def test_seal_and_open_round_trip() -> None:
    key = throwaway_keypair()
    signed = S.seal({"schema": "x/1", "n": 3}, S.DOMAIN_JOB, key)
    record = S.open_signed(signed.to_dict(), S.DOMAIN_JOB, key_type_of=lambda address: "sr25519")
    assert record == {"schema": "x/1", "n": 3}
    assert S.open_signed(json.dumps(signed.to_dict()), S.DOMAIN_JOB, signer=key.ss58_address) == record


def test_a_signature_for_one_purpose_does_not_pass_as_another() -> None:
    key = throwaway_keypair()
    signed = S.seal({"n": 1}, S.DOMAIN_BID, key)
    with pytest.raises(S.SignedError, match="not for ROA-ACCEPT/1"):
        S.open_signed(signed.to_dict(), S.DOMAIN_ACCEPT, signer=key.ss58_address)
    forged = dict(signed.to_dict(), domain=S.DOMAIN_ACCEPT)
    with pytest.raises(S.SignedError, match="signature does not hold"):
        S.open_signed(forged, S.DOMAIN_ACCEPT, signer=key.ss58_address)


def test_changed_payload_or_wrong_signer_is_refused() -> None:
    key, other = throwaway_keypair(), throwaway_keypair()
    signed = S.seal({"n": 1}, S.DOMAIN_JOB, key).to_dict()
    changed = dict(signed, payload='{"n":2}')
    with pytest.raises(S.SignedError, match="payload_sha256 does not match"):
        S.parse(changed)
    with pytest.raises(S.SignedError, match="expected address"):
        S.open_signed(signed, S.DOMAIN_JOB, signer=other.ss58_address)
    with pytest.raises(S.SignedError, match="not known"):
        S.open_signed(signed, S.DOMAIN_JOB, key_type_of=lambda address: None)
    with pytest.raises(S.SignedError, match="either its own key list or a pinned signer"):
        S.open_signed(signed, S.DOMAIN_JOB)


def test_envelope_form_is_strict() -> None:
    key = throwaway_keypair()
    signed = S.seal({"n": 1}, S.DOMAIN_JOB, key).to_dict()
    with pytest.raises(S.SignedError, match="exactly"):
        S.parse(dict(signed, extra=1))
    with pytest.raises(S.SignedError, match="not canonical JSON"):
        spaced = '{"n": 1}'
        from roa.common.canonical import sha256_hex

        S.parse(dict(signed, payload=spaced, payload_sha256=sha256_hex(spaced.encode())))
    with pytest.raises(S.SignedError, match="unknown signing domain"):
        S.seal({"n": 1}, "ROA-WORK/1", key)
    with pytest.raises(S.SignedError, match="canonical JSON"):
        S.seal({"n": 1.5}, S.DOMAIN_JOB, key)
    assert S.verify(S.parse(signed), "sr25519") is True
    assert S.verify(S.parse(signed), "ed25519") is False


def test_key_type_comes_from_the_checker_not_the_envelope() -> None:
    key = throwaway_keypair()
    signed = S.seal({"n": 1}, S.DOMAIN_JOB, key).to_dict()
    with pytest.raises(S.SignedError, match="signature does not hold"):
        S.open_signed(signed, S.DOMAIN_JOB, key_type_of=lambda address: "ed25519")


# ---------------------------------------------------------------------------
# assets
# ---------------------------------------------------------------------------


def test_asset_names() -> None:
    assert A.kind_of("TAO") == A.KIND_TAO
    assert A.alpha(27) == "ALPHA:27"
    assert A.kind_of("ALPHA:27") == A.KIND_ALPHA
    assert A.kind_of("GAMMA:pool-3") == A.KIND_GAMMA
    assert A.kind_of("STABLE:USDC") == A.KIND_STABLE
    for bad in ("tao", "ALPHA", "ALPHA:", "ALPHA:007", "ALPHA:70000", "BTC", "STABLE:", "GAMMA:a b", 7):
        with pytest.raises(A.AssetError):
            A.kind_of(bad)  # type: ignore[arg-type]
    with pytest.raises(A.AssetError):
        A.alpha(-1)


def test_units_are_whole_numbers_and_never_floats() -> None:
    assert A.parse_units("1.5", "TAO") == 1_500_000_000
    assert A.parse_units(2, "ALPHA:5") == 2_000_000_000
    assert A.parse_units("0.000001", "STABLE:USDC") == 1
    assert A.format_units(1_500_000_000, "TAO") == "1.500000000"
    assert A.format_units(-1, "TAO") == "-0.000000001"
    assert A.format_units(1, "STABLE:USDC") == "0.000001"
    with pytest.raises(A.AssetError, match="more than 9 decimals"):
        A.parse_units("0.0000000001", "TAO")
    with pytest.raises(A.AssetError, match="never a float"):
        A.parse_units(1.5, "TAO")  # type: ignore[arg-type]
    with pytest.raises(A.AssetError):
        A.parse_units("abc", "TAO")
    with pytest.raises(A.AssetError):
        A.check_units(-1)
    with pytest.raises(A.AssetError):
        A.check_units(True)  # type: ignore[arg-type]
    amount = A.Amount.of("0.25", "TAO")
    assert amount.units == 250_000_000 and amount.text() == "0.250000000 TAO"
    assert amount.to_dict() == {"asset": "TAO", "units": 250_000_000}


# ---------------------------------------------------------------------------
# parameters
# ---------------------------------------------------------------------------


def test_launch_params_hold_the_owner_targets() -> None:
    params = launch_params()
    assert params.max_uids == 2500
    assert params.split_target_bp == (1100, 0, 1500, 4100, 3300)  # CANONICAL-V3 row 1
    # v3.1 lanes (doc 09 s5.2/8; CN-MI6..MI12): b 40% months 1-3 then -5 points a month to 10%;
    # alive floor at most 1% of M; Operator caps Lane A 15% (waived < 20) and Lane B max(5%, 1.5/n)
    assert (params.lane_b_start_bp, params.lane_b_flat_months, params.lane_b_step_bp, params.lane_b_floor_bp) == (4000, 3, 500, 1000)
    assert (params.alive_floor_max_bp, params.alive_floor_row_units, params.hold_days) == (100, 320_000, 3)
    assert (params.lane_a_operator_cap_bp, params.lane_a_cap_min_operators) == (1500, 20)
    assert (params.lane_b_operator_cap_bp, params.lane_b_operator_cap_n_bp) == (500, 15_000)
    assert (params.credit_dc_escrow_bp, params.credit_sp_escrow_bp, params.credit_dc_burn_bp, params.credit_sp_burn_bp) == (2500, 4500, 1000, 7000)
    assert params.cycle_max_len == 4
    assert params.ladder == DEFAULT_LADDER
    assert [step.name for step in params.ladder] == ["P0", "P1", "P2", "P3", "P4"]
    assert params.ladder[2] == PenaltyStep(name="P2", weight_factor_bp=5000, days=14)
    assert params.ladder[3] == PenaltyStep(name="P3", weight_factor_bp=0, days=30)
    assert params.ladder[-1] == PenaltyStep(name="P4", weight_factor_bp=0, days=0)
    assert all("bond_slash_bp" not in step.to_dict() for step in params.ladder)  # bonds never seized
    assert (params.job_tax_bp, params.emission_tax_bp) == (1000, 1000)
    assert (params.credit_ceiling_escrow_bp, params.credit_ceiling_burn_bp) == (7000, 8000)
    assert (params.demand_bond_usd_micro, params.supplier_bond_usd_micro, params.verifier_bond_usd_micro) == (
        50_000_000, 100_000_000, 1_000_000_000)
    assert params.quality_gate_bp == 5000 and params.seed_draw_shares_bp == (6000, 3000, 1000)
    assert params.unplaced_policy == "burn"


def test_params_round_trip_and_hash_changes_with_any_number() -> None:
    params = launch_params()
    raw = params.to_dict()
    assert raw["schema"] == PARAMS_SCHEMA
    assert json.loads(json.dumps(raw)) == raw
    again = EconomyParams.from_dict(raw)
    assert again == params and again.sha256 == params.sha256
    changed = replace(params, job_tax_bp=600)
    assert changed.sha256 != params.sha256


def test_params_file_is_strict() -> None:
    raw = launch_params().to_dict()
    with pytest.raises(ConfigError, match="unknown parameters: surprise"):
        EconomyParams.from_dict(dict(raw, surprise=1))
    assert "job_tax_bp" not in raw and "emission_tax_bp" not in raw  # v3.1 fix pass (L12): no "tax" in the file
    assert raw["treasury_fee_bp"] == 1000 and raw["treasury_allocation_bp"] == 1000
    with pytest.raises(ConfigError, match="unknown parameters: job_tax_bp"):
        EconomyParams.from_dict(dict(raw, job_tax_bp=1000))
    missing = dict(raw)
    del missing["treasury_fee_bp"]
    with pytest.raises(ConfigError, match="missing parameters: treasury_fee_bp"):
        EconomyParams.from_dict(missing)
    with pytest.raises(ConfigError, match="schema"):
        EconomyParams.from_dict(dict(raw, schema="other/1"))
    with pytest.raises(ConfigError, match="whole number"):
        EconomyParams.from_dict(dict(raw, treasury_fee_bp="500"))


@pytest.mark.parametrize(
    "change, message",
    [
        ({"lane_b_floor_bp": 5000}, "lane_b_floor_bp is above lane_b_start_bp"),
        ({"credit_sp_escrow_bp": 4000}, "must equal credit_ceiling_escrow_bp"),
        ({"max_uids": 2501}, "max_uids"),
        ({"emission_tax_bp": 6000}, "most of the miner row"),
        ({"job_tax_bp": 4000}, "above 3000"),
        ({"unplaced_policy": "owner"}, "unplaced_policy"),
        ({"split_target_bp": (0, 0, 1500, 3500, 4000)}, "add up to 10000"),
        ({"split_target_bp": (0, 0, 3400, 3300, 3300)}, "owner at most 33%"),
        ({"split_target_bp": (0, 0, 1000, 5100, 3900)}, "validators at most 50%"),
        ({"split_target_bp": (0, 0, 3000, 4000, 3000)}, "at least 33% for miners"),
        ({"split_target_bp": (2000, 1400, 0, 3300, 3300)}, "burn \\+ recycle"),
        ({"min_job_usd_micro": 10**13, "max_job_usd_micro": 10**12}, "above max_job_usd_micro"),
        ({"ladder": ()}, "1 to 8 steps"),
        ({"ladder": (PenaltyStep("a", 5000, 7), PenaltyStep("b", 7500, 7), PenaltyStep("c", 0, 0))}, "milder"),
        ({"ladder": (PenaltyStep("a", 5000, 7),)}, "last ladder step"),
        ({"ladder": (PenaltyStep("a", 5000, 0), PenaltyStep("b", 0, 0))}, "without an end date"),
        ({"credit_ceiling_escrow_bp": 10000}, "kappa < 1|between 0 and 10000"),
        ({"credit_ceiling_burn_bp": 12000}, "kappa < 1|between 0 and 10000"),
        ({"credit_ceiling_burn_bp": 10000}, "kappa < 1|between 0 and 10000"),
        ({"credit_ceiling_escrow_bp": 0}, "no uncapped class"),
        ({"job_tax_bp": 400}, "5-15%"),
        ({"job_tax_bp": 1600}, "5-15%"),
        ({"seed_draw_shares_bp": (5000, 3000)}, "adding up to 10000"),
        ({"operator_missed_epochs_major": 1}, "below operator_missed_epochs_notice"),
    ],
)
def test_params_refuse_numbers_that_cannot_hold(change: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        replace(launch_params(), **change)


# ---------------------------------------------------------------------------
# prices
# ---------------------------------------------------------------------------

NOW = "2026-11-13T00:00:00Z"


def test_usd_text() -> None:
    assert O.usd_text(1_234_560_000) == "1234.56"
    assert O.usd_text(5_000) == "0.01"  # half a cent rounds up
    assert O.usd_text(4_999) == "0.00"
    assert O.usd_text(-4_999) == "0.00"
    assert O.usd_text(-1_500_000) == "-1.50"
    assert O.usd_text_fine(50_000) == "0.050000"
    assert O.usd_text_fine(-1) == "-0.000001"
    with pytest.raises(TypeError):
        O.usd_text(1.5)  # type: ignore[arg-type]


def test_quote_values_and_sizes() -> None:
    quote = O.Quote(asset="TAO", usd_micro_per_unit=400 * O.MICRO, time=NOW, rule=O.RULE_STATIC)
    assert quote.value_usd_micro(1_500_000_000) == 600 * O.MICRO
    assert quote.value_usd_micro(-1_500_000_000) == -600 * O.MICRO
    assert quote.value_usd_micro(1) == 0  # one rao at USD 400 is 0.4 micro-dollars
    assert quote.value_usd_micro(2) == 1
    assert quote.units_for_usd_micro(600 * O.MICRO) == 1_500_000_000
    assert quote.units_for_usd_micro(1) == 3  # rounded up: never short
    assert O.Quote.from_dict(quote.to_dict()) == quote
    zero = O.Quote(asset="ALPHA:9", usd_micro_per_unit=0, time=NOW, rule=O.RULE_STATIC)
    with pytest.raises(O.PriceUnavailable, match="quoted at zero"):
        zero.units_for_usd_micro(1)
    with pytest.raises(O.PriceUnavailable):
        O.Quote(asset="TAO", usd_micro_per_unit=-1, time=NOW, rule=O.RULE_STATIC)


def test_static_oracle() -> None:
    oracle = O.StaticOracle({"TAO": 400 * O.MICRO}, time=NOW)
    assert oracle.quote("TAO").usd_micro_per_unit == 400 * O.MICRO
    with pytest.raises(O.PriceUnavailable, match="no price for ALPHA:3"):
        oracle.quote("ALPHA:3")
    oracle.set("ALPHA:3", 2 * O.MICRO)
    assert oracle.quote("ALPHA:3").time == NOW
    oracle.drop("ALPHA:3")
    assert O.try_quote(oracle, "ALPHA:3") is None
    assert O.try_quote(oracle, "TAO") is not None


def _reader(source: str, price: int, age: int = 0):
    return lambda: O.Reading(source=source, usd_micro_per_unit=price, age_seconds=age)


def test_median_oracle_needs_two_fresh_agreeing_sources() -> None:
    def down() -> O.Reading:
        raise OSError("down")

    oracle = O.MedianOracle(
        {"TAO": [_reader("a", 400_000_000), _reader("b", 402_000_000), _reader("c", 404_000_000), down]},
        clock=lambda: NOW,
    )
    quote = oracle.quote("TAO")
    assert quote.usd_micro_per_unit == 402_000_000
    assert quote.sources == ("a", "b", "c") and quote.rule == O.RULE_MEDIAN
    assert quote.flags == ("source-3-failed:OSError",)

    even = O.MedianOracle({"TAO": [_reader("a", 400_000_001), _reader("b", 400_000_002)]}, clock=lambda: NOW)
    assert even.quote("TAO").usd_micro_per_unit == 400_000_002  # the middle, rounded half up

    one = O.MedianOracle({"TAO": [_reader("a", 400_000_000), _reader("b", 401_000_000, age=5000)]}, clock=lambda: NOW)
    with pytest.raises(O.PriceUnavailable, match="1 good price source"):
        one.quote("TAO")

    apart = O.MedianOracle({"TAO": [_reader("a", 400_000_000), _reader("b", 440_000_000)]}, clock=lambda: NOW)
    with pytest.raises(O.PriceUnavailable, match="disagree"):
        apart.quote("TAO")

    with pytest.raises(O.PriceUnavailable, match="none configured"):
        oracle.quote("ALPHA:1")

    bad = O.MedianOracle({"TAO": [_reader("a", 0), _reader("b", 400_000_000)]}, clock=lambda: NOW, min_sources=1)
    assert bad.quote("TAO").flags == ("a:bad-price",)


def test_alpha_is_valued_through_its_pool_with_a_haircut_for_size() -> None:
    tao = O.StaticOracle({"TAO": 400 * O.MICRO}, time=NOW)
    pool = O.PoolState(netuid=9, tao_reserve=1_000 * 10**9, alpha_reserve=50_000 * 10**9, block=123)
    oracle = O.AlphaPoolOracle(tao, lambda netuid: pool, clock=lambda: NOW)
    quote = oracle.quote("ALPHA:9")
    assert quote.usd_micro_per_unit == 8 * O.MICRO  # 1000/50000 TAO per alpha x USD 400
    assert quote.block == 123 and quote.rule == O.RULE_POOL and quote.haircut_bp == 0

    small = oracle.exit_quote("ALPHA:9", 50 * 10**9)  # 0.1% of the pool
    assert small.haircut_bp == 10 and "thin-pool" not in small.flags
    assert small.usd_micro_per_unit == 7_992_000
    large = oracle.exit_quote("ALPHA:9", 50_000 * 10**9)  # as large as the pool: half is lost
    assert large.haircut_bp == 5000 and "thin-pool" in large.flags
    assert large.usd_micro_per_unit == 4 * O.MICRO

    with pytest.raises(O.PriceUnavailable, match="not an alpha"):
        oracle.quote("TAO")
    empty = O.AlphaPoolOracle(tao, lambda netuid: O.PoolState(netuid, 0, 0), clock=lambda: NOW)
    with pytest.raises(O.PriceUnavailable, match="empty"):
        empty.quote("ALPHA:9")

    def broken(netuid: int) -> O.PoolState:
        raise KeyError(netuid)

    with pytest.raises(O.PriceUnavailable, match="could not be read"):
        O.AlphaPoolOracle(tao, broken, clock=lambda: NOW).quote("ALPHA:9")
    no_tao = O.AlphaPoolOracle(O.StaticOracle({}), lambda netuid: pool, clock=lambda: NOW)
    with pytest.raises(O.PriceUnavailable, match="no price for TAO"):
        no_tao.quote("ALPHA:9")


def test_pool_haircut_edges() -> None:
    pool = O.PoolState(netuid=1, tao_reserve=10, alpha_reserve=1000)
    assert O.pool_haircut_bp(pool, 0) == 0
    assert O.pool_haircut_bp(pool, 1) == 10  # 1/1001 of 10000, rounded up
    assert O.pool_haircut_bp(O.PoolState(1, 10, 0), 5) == 10000


def test_routing_and_par() -> None:
    tao = O.StaticOracle({"TAO": 400 * O.MICRO}, time=NOW)
    par = O.ParOracle(["STABLE:USDC"], clock=lambda: NOW)
    router = O.RoutingOracle(by_kind={A.KIND_TAO: tao, A.KIND_STABLE: par})
    assert router.quote("TAO").usd_micro_per_unit == 400 * O.MICRO
    stable = router.quote("STABLE:USDC")
    assert stable.usd_micro_per_unit == O.MICRO and stable.flags == ("assumed-at-par",)
    with pytest.raises(O.PriceUnavailable, match="not a listed stablecoin"):
        router.quote("STABLE:XYZ")
    with pytest.raises(O.PriceUnavailable, match="no price source is configured"):
        router.quote("GAMMA:x")
    special = O.RoutingOracle(by_kind={}, by_asset={"GAMMA:x": O.StaticOracle({"GAMMA:x": 5})})
    assert special.quote("GAMMA:x").usd_micro_per_unit == 5


def test_median_int() -> None:
    assert O.median_int([3]) == 3
    assert O.median_int([1, 2]) == 2
    assert O.median_int([5, 1, 3]) == 3
    with pytest.raises(O.PriceUnavailable):
        O.median_int([])
    assert Fraction(1, 2) == Fraction(2, 4)  # exact arithmetic is what this package relies on
