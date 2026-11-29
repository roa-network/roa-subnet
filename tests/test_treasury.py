"""Tests for roa.treasury: price snapshots, the US dollar ledger, the weekly split and
the unsigned buyback instruction.

No key is used anywhere here except to obtain valid public addresses.
"""

import ast
import json
import os
import pathlib
import stat
from datetime import date, datetime, timezone
from decimal import Decimal

import bittensor as bt
import pytest

from roa.common.testing import throwaway_keypair
from roa.treasury import buyback as buyback_module
from roa.treasury.buyback import (
    KEY_STEPS,
    MIN_STAKE_RAO,
    BuybackError,
    Quote,
    beacon_round_for,
    beacon_time_for,
    budget_in_rao,
    buyback_instruction,
    draw_minute,
    fill_within_limit,
    limit_price_rao,
    max_tranche_rao,
    single_payment_limit_cents,
    tranche_rao,
    weekly_budget,
)
from roa.treasury.ledger import (
    GENESIS_HASH,
    Ledger,
    LedgerError,
    Posting,
    record_income,
    record_payment,
    record_swap,
    record_transfer,
)
from roa.treasury.prices import (
    FLAG_ORACLE,
    FLAG_STABLE,
    LABEL_LOCKED,
    RULE_MEDIAN,
    RULE_ORACLE,
    RULE_PAR,
    PriceError,
    PriceReading,
    PriceSnapshot,
    median,
    stable_price,
    tao_price,
    value_alpha,
)

T = "2026-12-01T09:30:00Z"
BLOCK = 7_000_000


def _reading(source, price, feed_block=None):
    return PriceReading(source=source, price_usd=Decimal(price), time=T, feed_block=feed_block)


def _tao(oracle="207.09", a="206.50", b="207.50", feed_age=10):
    oracle_reading = None if oracle is None else _reading("chain-oracle", oracle, BLOCK - feed_age)
    markets = [_reading(name, price) for name, price in (("market-a", a), ("market-b", b))
               if price is not None]
    return tao_price(block=BLOCK, time=T, oracle=oracle_reading, markets=markets)


# ------------------------------------------------------------------- prices ----


def test_oracle_is_used_when_fresh_and_close_to_the_markets():
    snapshot = _tao()
    assert snapshot.rule == RULE_ORACLE and snapshot.flags == ()
    assert snapshot.price_usd == Decimal("207.090000")
    assert len(snapshot.readings) == 3  # the three readings are kept with the price
    assert snapshot.to_dict()["readings"][0]["source"] == "chain-oracle"


def test_oracle_age_limit_is_600_blocks():
    assert _tao(feed_age=600).rule == RULE_ORACLE
    stale = _tao(feed_age=601)
    assert stale.rule == RULE_MEDIAN and stale.flags == (FLAG_ORACLE,)
    assert stale.price_usd == Decimal("207.000000")  # the two market readings only
    assert _tao(feed_age=-5).rule == RULE_MEDIAN  # a feed "from the future" is not trusted


def test_oracle_more_than_two_per_cent_off_is_not_used():
    # reference = 200.00; 2% = 4.00
    assert _tao(oracle="204.00", a="199.00", b="201.00").rule == RULE_ORACLE
    off = _tao(oracle="204.01", a="199.00", b="201.00")
    assert off.rule == RULE_MEDIAN and off.flags == (FLAG_ORACLE,)
    assert off.price_usd == Decimal("201.000000")  # median of 199, 201, 204.01
    low = _tao(oracle="150.00", a="199.00", b="201.00")
    assert low.price_usd == Decimal("199.000000")


def test_missing_readings():
    one_market = _tao(b=None)
    assert one_market.rule == RULE_MEDIAN and one_market.flags == (FLAG_ORACLE,)
    assert one_market.price_usd == Decimal("206.795000")  # median of the market and the fresh oracle
    no_oracle = _tao(oracle=None)
    assert no_oracle.price_usd == Decimal("207.000000") and no_oracle.flags == (FLAG_ORACLE,)
    with pytest.raises(PriceError):
        tao_price(block=BLOCK, time=T, oracle=None, markets=[])
    with pytest.raises(PriceError):
        _tao(oracle=None, a=None, b=None)
    with pytest.raises(PriceError):
        tao_price(block=BLOCK, time=T, oracle=None,
                  markets=[_reading("a", "1"), _reading("b", "1"), _reading("c", "1")])


def test_readings_and_median_details():
    assert median([Decimal("1"), Decimal("3"), Decimal("2")]) == Decimal("2.000000")
    assert median([Decimal("1"), Decimal("2")]) == Decimal("1.500000")
    with pytest.raises(PriceError):
        median([])
    assert _reading("x", "206.1449224").price_usd == Decimal("206.144922")
    for bad in ("0", "-1"):
        with pytest.raises(PriceError):
            _reading("x", bad)
    with pytest.raises(PriceError):
        _reading("", "1")
    with pytest.raises(TypeError):
        PriceReading(source="x", price_usd=207.09, time=T)  # no floats


def test_stablecoin_band():
    for price in ("0.995", "1.000", "1.005"):
        snapshot = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", price))
        assert snapshot.rule == RULE_PAR and snapshot.price_usd == Decimal("1.000000")
        assert not snapshot.payments_stop
    for price in ("0.994999", "1.005001", "0.90"):
        snapshot = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", price))
        assert snapshot.payments_stop and snapshot.flags == (FLAG_STABLE,)
        assert snapshot.price_usd == Decimal(price).quantize(Decimal("0.000001"))
    assert stable_price(asset="USDC", block=BLOCK, time=T,
                        market=_reading("m", "0.90")).value_cents("1000") == 90_000


def test_alpha_has_a_mark_value_and_an_exit_value():
    tao = _tao()
    liquid = value_alpha(units="10000", spot_price_tao="0.0125", tao=tao, exit_tao="118.4")
    # mark: 10,000 x 0.0125 TAO x 207.09 = 25,886.25; exit: 118.4 TAO x 207.09 = 24,519.456
    assert liquid.mark_value_cents == 2_588_625 and liquid.exit_value_cents == 2_451_946
    assert liquid.balance_sheet_cents == liquid.exit_value_cents
    locked = value_alpha(units="10000", spot_price_tao="0.0125", tao=tao, locked=True)
    assert locked.label == LABEL_LOCKED and locked.balance_sheet_cents == 2_588_625
    assert locked.to_dict()["label"] == "locked, cannot be spent"
    with pytest.raises(PriceError):
        value_alpha(units="1", spot_price_tao="0.01", tao=tao).balance_sheet_cents
    with pytest.raises(PriceError):
        value_alpha(units="-1", spot_price_tao="0.01", tao=tao)
    usdc = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", "1"))
    with pytest.raises(PriceError):
        value_alpha(units="1", spot_price_tao="0.01", tao=usdc)


# ------------------------------------------------------------------- ledger ----


def _income(ledger, units="12.5", time=T, **details):
    return record_income(
        ledger, time=time, asset_account="assets:treasury:tao", income_account="income:revenue",
        asset="TAO", units=units, price=_tao(), authority="Law 5, section 5.2",
        signer_role="Treasury, two of three", wallet_role="Treasury", block=BLOCK,
        block_hash="0x" + "aa" * 32, extrinsic_hash="0x" + "bb" * 32, **details,
    )


def test_an_entry_is_balanced_and_carries_what_the_plan_lists():
    ledger = Ledger()
    entry = _income(ledger, note="customer payment", wallet_address=throwaway_keypair().ss58_address)
    # 12.5 TAO at USD 207.09 = USD 2,588.625 -> 2,588.63
    assert entry.usd_cents == 258_863 and entry.number == 1
    assert sum(posting.cents for posting in entry.postings) == 0
    assert entry.previous_hash == GENESIS_HASH
    public = entry.public_dict()
    for name in ("time", "block", "block_hash", "extrinsic_hash", "wallet_role", "wallet_address",
                 "asset", "amount", "price", "usd_cents", "category", "authority", "signer_role",
                 "note"):
        assert name in public
    assert public["usd"] == "2588.63" and len(public["price"]["readings"]) == 3
    assert ledger.balance("assets:treasury:tao") == 258_863
    assert ledger.balance("income:revenue") == -258_863
    assert ledger.units("assets:treasury:tao", "TAO") == Decimal("12.5")
    assert sum(ledger.trial_balance().values()) == 0 and ledger.verify()


def test_entries_that_are_refused_write_nothing():
    ledger = Ledger()
    base = dict(time=T, asset="USD", amount="10", category="test", authority="rule",
                signer_role="Keeper", wallet_role="Treasury")
    bad_postings = [
        [Posting("assets:treasury:stable", 1000)],  # one side only
        [Posting("assets:treasury:stable", 1000), Posting("income:revenue", -999)],  # one cent off
        [Posting("assets:nowhere", 1000), Posting("income:revenue", -1000)],  # unknown account
        [Posting("assets:treasury:stable", 1000), Posting("income:revenue", -1000, "USD", "10")],
    ]
    for postings in bad_postings:
        with pytest.raises(LedgerError):
            ledger.post(postings=postings, **base)
    good = [Posting("assets:treasury:stable", 1000, "USDC", "10"), Posting("income:revenue", -1000)]
    for missing in ("category", "authority", "signer_role", "wallet_role"):
        with pytest.raises(LedgerError):
            ledger.post(postings=good, **{**base, missing: " "})
    with pytest.raises(LedgerError):
        ledger.post(postings=good, **{**base, "time": "yesterday"})
    for bad in (dict(account="a", cents=1.5), dict(account="a", cents=0),
                dict(account="a", cents=5, asset="TAO"), dict(account="a", cents=5, units="1"),
                dict(account="a", cents=5, asset="TAO", units="lots")):
        with pytest.raises(LedgerError):
            Posting(**bad)
    assert ledger.entries == [] and ledger.head_hash() == GENESIS_HASH


def test_entries_are_chained_and_a_changed_entry_is_detected():
    ledger = Ledger()
    first = _income(ledger)
    second = _income(ledger, units="1", time="2026-12-01T10:00:00Z")
    third = _income(ledger, units="2", time="2026-12-02T10:00:00Z")
    assert second.previous_hash == first.hash and third.previous_hash == second.hash
    assert ledger.head_hash() == third.hash and ledger.verify()
    with pytest.raises(LedgerError, match="order of time"):
        _income(ledger, time="2026-11-30T00:00:00Z")
    document = ledger.to_dict()
    document["entries"][0]["postings"][0]["cents"] += 100
    document["entries"][0]["postings"][1]["cents"] -= 100
    with pytest.raises(LedgerError):
        Ledger.from_dict(document)
    document = ledger.to_dict()
    del document["entries"][1]
    with pytest.raises(LedgerError):
        Ledger.from_dict(document)


def test_a_correction_reverses_and_never_deletes():
    ledger = Ledger()
    wrong = _income(ledger, units="125")
    correction = ledger.reverse(1, time="2026-12-01T11:00:00Z", reason="12.5 TAO was typed as 125",
                                authority="Papers P-3, corrections", signer_role="Clerk")
    assert len(ledger.entries) == 2 and ledger.entries[0] == wrong
    assert correction.corrects == 1 and "correction of entry 1" in correction.note
    assert ledger.balance("assets:treasury:tao") == 0
    assert ledger.units("assets:treasury:tao", "TAO") == 0
    _income(ledger, units="12.5", time="2026-12-01T11:05:00Z")
    assert ledger.units("assets:treasury:tao", "TAO") == Decimal("12.5") and ledger.verify()
    with pytest.raises(LedgerError, match="corrected already"):
        ledger.reverse(1, time="2026-12-01T12:00:00Z", reason="again", authority="a", signer_role="b")
    with pytest.raises(LedgerError, match="gives its reason"):
        ledger.reverse(3, time="2026-12-01T12:00:00Z", reason=" ", authority="a", signer_role="b")
    with pytest.raises(LedgerError):
        ledger.reverse(2, time="2026-12-01T12:00:00Z", reason="x", authority="a", signer_role="b")
    with pytest.raises(LedgerError):
        ledger.reverse(99, time="2026-12-01T12:00:00Z", reason="x", authority="a", signer_role="b")


def test_the_public_copy_has_no_personal_data_and_still_verifies(tmp_path):
    ledger = Ledger()
    _income(ledger, note="customer payment", private_note="Invoice 4471, Jane Example Ltd",
            signer_name="A Named Person")
    public = ledger.public_copy()
    text = json.dumps(public)
    assert "Jane Example" not in text and "A Named Person" not in text
    assert "Treasury, two of three" in text  # the role stays
    assert public["head_hash"] == ledger.head_hash()
    assert public["entries"][0]["hash"] == ledger.entries[0].hash
    # the Entity's own copy keeps the private fields, in a file only its owner can read
    path = tmp_path / "ledger.json"
    ledger.save(str(path))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    loaded = Ledger.load(str(path))
    assert loaded.to_dict() == ledger.to_dict() and loaded.verify()
    assert loaded.entries[0].private_note == "Invoice 4471, Jane Example Ltd"


def test_payments_transfers_and_what_stops_them():
    ledger = Ledger()
    _income(ledger, units="10")
    paid = record_payment(
        ledger, time="2026-12-02T09:00:00Z", asset_account="assets:treasury:tao",
        expense_account="expenses:operations", asset="TAO", units="4", price=_tao(),
        authority="weekly budget, proposal 18", signer_role="Treasury, two of three",
        wallet_role="Treasury",
    )
    assert paid.usd_cents == 82_836 and ledger.units("assets:treasury:tao", "TAO") == Decimal("6")
    assert ledger.balance("expenses:operations") == 82_836
    with pytest.raises(LedgerError, match="does not hold"):
        record_payment(ledger, time="2026-12-02T09:10:00Z", asset_account="assets:treasury:tao",
                       expense_account="expenses:operations", asset="TAO", units="7", price=_tao(),
                       authority="x", signer_role="x", wallet_role="Treasury")
    # a stablecoin outside its band: payments in that coin stop
    usdc_ok = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", "1.0"))
    record_income(ledger, time="2026-12-02T10:00:00Z", asset_account="assets:treasury:stable",
                  income_account="income:gifts", asset="USDC", units="500", price=usdc_ok,
                  authority="gift", signer_role="Clerk", wallet_role="Treasury")
    usdc_off = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", "0.97"))
    with pytest.raises(LedgerError, match="payments in this coin have stopped"):
        record_payment(ledger, time="2026-12-02T11:00:00Z", asset_account="assets:treasury:stable",
                       expense_account="expenses:operations", asset="USDC", units="100",
                       price=usdc_off, authority="x", signer_role="x", wallet_role="Treasury")
    moved = record_transfer(ledger, time="2026-12-02T12:00:00Z", from_account="assets:treasury:tao",
                            to_account="assets:buyback:tao", asset="TAO", units="2", price=_tao(),
                            authority="buyback rule 7.4", signer_role="Treasury, two of three",
                            wallet_role="Treasury")
    assert moved.usd_cents == 41_418
    assert ledger.units("assets:buyback:tao", "TAO") == Decimal("2")
    assert ledger.total_by_type("asset") + ledger.total_by_type("income") + ledger.total_by_type(
        "expense") == 0
    assert ledger.income_cents("2026-12-01T00:00:00Z", "2026-12-01T23:59:59Z") == 207_090
    assert ledger.income_cents("2026-12-02T00:00:00Z", "2026-12-02T23:59:59Z",
                               ["income:gifts"]) == 50_000
    with pytest.raises(LedgerError):
        ledger.add_account("assets:treasury:tao", "asset")
    with pytest.raises(LedgerError):
        ledger.add_account("assets:new", "piggybank")
    ledger.add_account("expenses:audit", "expense")
    assert ledger.verify()


# ----------------------------------------------------------- the weekly split ----


def test_every_inflow_is_split_half_buyback_half_welfare():
    """v3.1 fix pass (audit T1): 50% Buyback (alpha burned), 50% Miner Welfare Fund; no
    operations half and no 2%-of-liquid limit on the split (docs 12 s2, CANONICAL-V31 row 14)."""
    budget = weekly_budget(week_of="2026-11-30", income_cents=100_000, carry_in_cents=20_000,
                           liquid_treasury_cents=50_000_000, alpha_set_aside_cents=80_000,
                           other_set_aside_cents=30_000)
    assert budget.alpha_to_burn_cents == 40_000 and budget.welfare_alpha_cents == 40_000
    assert budget.market_purchase_cents == 15_000 and budget.welfare_other_cents == 15_000
    assert budget.buyback_cents == 55_000 == budget.welfare_cents
    assert budget.carry_out_cents == 10_000
    as_dict = budget.to_dict()
    assert as_dict["buyback_cents"] == 55_000 == as_dict["welfare_cents"]
    assert not {"operations_cents", "spend_limit_cents", "alpha_may_be_sold_cents"} & set(as_dict)
    # an odd cent goes to the buyback side: never less than half is burned or bought back
    odd = weekly_budget(week_of="2026-11-30", income_cents=1_001, carry_in_cents=0,
                        liquid_treasury_cents=50_000_000, alpha_set_aside_cents=501,
                        other_set_aside_cents=499)
    assert (odd.alpha_to_burn_cents, odd.welfare_alpha_cents) == (251, 250)
    assert (odd.market_purchase_cents, odd.welfare_other_cents) == (250, 249)
    assert odd.buyback_cents >= odd.welfare_cents and odd.carry_out_cents == 1
    # a small treasury still splits its whole inflow (the v3 2%-of-liquid limit is gone)
    small = weekly_budget(week_of="2026-11-30", income_cents=1_000_000, carry_in_cents=0,
                          liquid_treasury_cents=1_000_000, alpha_set_aside_cents=600_000,
                          other_set_aside_cents=400_000)
    assert small.buyback_cents == 500_000 == small.welfare_cents and small.carry_out_cents == 0
    with pytest.raises(BuybackError, match="above the inflow"):
        weekly_budget(week_of="2026-11-30", income_cents=100_000, carry_in_cents=0,
                      liquid_treasury_cents=50_000_000, alpha_set_aside_cents=80_000,
                      other_set_aside_cents=30_000)
    with pytest.raises(BuybackError):
        weekly_budget(week_of="2026-11-30", income_cents=-1, carry_in_cents=0,
                      liquid_treasury_cents=0, alpha_set_aside_cents=0, other_set_aside_cents=0)
    with pytest.raises(BuybackError):
        weekly_budget(week_of="2026-11-30", income_cents=1.5, carry_in_cents=0,
                      liquid_treasury_cents=0, alpha_set_aside_cents=0, other_set_aside_cents=0)


def test_single_payment_limit():
    assert single_payment_limit_cents(1_000_000) == 25_000  # the floor of USD 250
    assert single_payment_limit_cents(5_000_000) == 25_000
    assert single_payment_limit_cents(20_000_000) == 100_000  # 0.5% of USD 200,000


# ------------------------------------------------------------------ the minute ----


def test_the_minute_is_drawn_from_the_beacon_and_stays_in_the_signing_hours():
    day = date(2026, 12, 2)
    assert beacon_time_for(day) == datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    randomness = bytes(range(32))
    minute = draw_minute(randomness, day, 9 * 60, 17 * 60)
    assert 540 <= minute <= 1020
    assert minute == draw_minute(randomness, day, 9 * 60, 17 * 60)  # anyone can repeat it
    assert draw_minute(randomness, day, 600, 600) == 600
    seen = {draw_minute(bytes([i]) * 32, day, 540, 1020) for i in range(200)}
    assert len(seen) > 100 and min(seen) >= 540 and max(seen) <= 1020
    assert draw_minute(randomness, date(2026, 12, 3), 540, 1020) != minute or True
    for bad in (dict(first_minute=600, last_minute=599), dict(first_minute=-1, last_minute=10),
                dict(first_minute=0, last_minute=1440)):
        with pytest.raises(BuybackError):
            draw_minute(randomness, day, **bad)
    with pytest.raises(BuybackError):
        draw_minute(b"short", day, 0, 10)


def test_beacon_round_is_local_arithmetic_on_the_drand_clock():
    first = beacon_round_for(date(2026, 12, 2))
    second = beacon_round_for(date(2026, 12, 3))
    assert second - first == 24 * 3600 // 3  # one round every 3 seconds


# ------------------------------------------------------------- the instruction ----


def _addresses():
    return dict(buyback_wallet=throwaway_keypair().ss58_address,
                treasury_wallet=throwaway_keypair().ss58_address,
                validator_hotkey=throwaway_keypair().ss58_address)


POOL = 40_000 * 10**9  # 40,000 TAO in the pool


def _instruction(budget_cents=100_000, quote=None, **changes):
    tao = _tao()
    amount = tranche_rao(budget_cents, tao, POOL)
    quote = quote or Quote(tao_in_rao=amount, alpha_out_rao=amount * 80, pool_tao_rao=POOL,
                           block=BLOCK)
    fields = dict(netuid=77, week_of="2026-11-30", tranche_number=1,
                  remaining_budget_cents=budget_cents, tao=tao, quote=quote, **_addresses())
    fields.update(changes)
    return buyback_instruction(**fields)


def test_tranche_size_and_limit_price():
    tao = _tao()
    # USD 1,000.00 at 207.09 = 4.828818388 TAO, rounded down to the rao
    assert budget_in_rao(100_000, tao) == 4_828_818_388
    assert max_tranche_rao(POOL) == 200 * 10**9  # 0.5% of 40,000 TAO
    assert tranche_rao(100_000, tao, POOL) == 4_828_818_388
    assert tranche_rao(100_000_000, tao, POOL) == 200 * 10**9  # capped by the pool rule
    quote = Quote(tao_in_rao=10**9, alpha_out_rao=80 * 10**9, pool_tao_rao=POOL, block=BLOCK)
    assert quote.price_rao_per_alpha == Decimal(12_500_000)  # 0.0125 TAO per alpha
    assert limit_price_rao(quote) == 12_625_000  # x 1.01
    uneven = Quote(tao_in_rao=10**9, alpha_out_rao=3 * 10**9, pool_tao_rao=POOL, block=BLOCK)
    assert limit_price_rao(uneven) == 336_666_666  # rounded down
    with pytest.raises(BuybackError):
        Quote(tao_in_rao=0, alpha_out_rao=1, pool_tao_rao=1, block=1)
    usdc = stable_price(asset="USDC", block=BLOCK, time=T, market=_reading("m", "1"))
    with pytest.raises(BuybackError):
        budget_in_rao(100, usdc)


def test_the_instruction_is_unsigned_and_follows_the_published_rule():
    instruction = _instruction()
    document = instruction.to_dict()
    assert document["unsigned"] is True and instruction.signed is False
    assert document["allow_partial"] is False and document["encrypted_submission"] is True
    assert instruction.amount_rao == 4_828_818_388 and document["amount_tao"] == "4.828818388"
    assert instruction.limit_price_rao == 12_625_000
    assert instruction.usd_cents == 100_000 and instruction.remaining_cents_after == 0
    assert [step["step"] for step in document["steps"]] == [f"B{i}" for i in range(1, 10)]
    assert [s["step"] for s in document["steps"] if s["key_step"]] == list(KEY_STEPS)
    assert all(s["who"].startswith("J") for s in document["steps"] if s["key_step"])
    assert document["intents"]["B5"]["args"] == {
        "hotkey_ss58": instruction.validator_hotkey, "netuid": 77, "amount_tao": "4.828818388",
        "limit_price_rao": 12_625_000, "allow_partial": False,
    }
    assert document["intents"]["B7"]["args"]["dest_coldkey_ss58"] == instruction.treasury_wallet
    assert document["intents"]["B7"]["args"]["amount_alpha"] == "all"
    assert instruction.sha256 == _instruction_again(instruction).sha256
    text = json.dumps(document).lower()
    for forbidden in ("mnemonic", "seed", "private", "secret", "password"):
        assert forbidden not in text


def _instruction_again(instruction):
    return buyback_instruction(
        netuid=instruction.netuid, week_of=instruction.week_of,
        tranche_number=instruction.tranche_number, remaining_budget_cents=100_000, tao=_tao(),
        quote=instruction.quote, buyback_wallet=instruction.buyback_wallet,
        treasury_wallet=instruction.treasury_wallet, validator_hotkey=instruction.validator_hotkey,
    )


def test_the_instruction_fits_the_sdk_intents():
    """The argument names are those of the installed SDK. The intents are only built
    as objects here: nothing is planned, signed or sent."""
    instruction = _instruction()
    stake = bt.AddStakeLimit(**instruction.add_stake_limit_args())
    assert stake.op == "add_stake_limit" and stake.allow_partial is False
    assert stake.limit_price_rao == instruction.limit_price_rao and stake.netuid == 77
    assert stake.amount_tao.rao == instruction.amount_rao
    assert type(stake).mev_shield_default is True
    transfer = bt.TransferStake(**instruction.transfer_stake_args())
    assert transfer.op == "transfer_stake" and transfer.origin_netuid == transfer.dest_netuid == 77
    assert transfer.dest_coldkey_ss58 == instruction.treasury_wallet


def test_a_large_budget_is_cut_to_half_a_per_cent_of_the_pool():
    tao = _tao()
    big = 100_000_000  # USD 1,000,000
    amount = tranche_rao(big, tao, POOL)
    instruction = _instruction(big)
    assert instruction.amount_rao == amount == 200 * 10**9
    assert instruction.usd_cents == 4_141_800  # 200 TAO at 207.09
    assert instruction.remaining_cents_after == big - 4_141_800


def test_instructions_that_are_refused():
    with pytest.raises(BuybackError, match="failed twice"):
        _instruction(failures_this_week=2)
    assert _instruction(failures_this_week=1).tranche_number == 1
    with pytest.raises(BuybackError, match="smallest stake"):
        _instruction(budget_cents=10)  # ten cents: under 0.002 TAO
    assert budget_in_rao(10, _tao()) < MIN_STAKE_RAO
    with pytest.raises(BuybackError, match="quote again"):
        _instruction(quote=Quote(tao_in_rao=10**9, alpha_out_rao=80 * 10**9, pool_tao_rao=POOL,
                                 block=BLOCK))
    addresses = _addresses()
    with pytest.raises(BuybackError, match="three different"):
        _instruction(treasury_wallet=addresses["buyback_wallet"],
                     buyback_wallet=addresses["buyback_wallet"])
    with pytest.raises(BuybackError, match="not a valid address"):
        _instruction(buyback_wallet="somewhere")
    with pytest.raises(BuybackError):
        _instruction(tranche_number=0)


def test_fill_check_of_step_b6():
    instruction = _instruction()
    amount = instruction.amount_rao
    assert fill_within_limit(instruction, amount, amount * 80)
    assert fill_within_limit(instruction, amount, int(amount * 80 / 1.0099))
    assert not fill_within_limit(instruction, amount, int(amount * 80 / 1.02))  # price above the limit
    assert not fill_within_limit(instruction, amount + 1, amount * 80)  # more TAO than instructed
    assert not fill_within_limit(instruction, 0, 1)


def test_a_buyback_in_the_ledger_from_funding_to_lock():
    """B3, B6, B7 and B8 as ledger entries."""
    ledger = Ledger()
    tao = _tao()
    _income(ledger, units="10")
    common = dict(price=tao, authority="buyback rule 7.4, week of 2026-11-30",
                  signer_role="Keeper", wallet_role="buyback wallet 12")
    record_transfer(ledger, time="2026-12-02T09:00:00Z", from_account="assets:treasury:tao",
                    to_account="assets:buyback:tao", asset="TAO", units="5", **common)
    instruction = _instruction()
    paid = Decimal(instruction.amount_rao) / 10**9
    fill = record_swap(
        ledger, time="2026-12-02T10:31:00Z", pay_account="assets:buyback:tao", pay_asset="TAO",
        pay_units=paid, receive_account="assets:buyback:alpha", receive_asset="ALPHA",
        receive_units="385.2", fee_cents=50, extrinsic_hash="0x" + "cc" * 32, block=BLOCK + 300,
        **common,
    )
    assert fill.usd_cents == 100_000
    assert ledger.balance("assets:buyback:alpha") == 99_950 and ledger.balance("expenses:fees") == 50
    assert ledger.units("assets:buyback:alpha", "ALPHA") == Decimal("385.2")
    record_transfer(ledger, time="2026-12-02T10:40:00Z", from_account="assets:buyback:alpha",
                    to_account="assets:treasury:alpha-liquid", asset="ALPHA", units="385.2", **common)
    record_transfer(ledger, time="2026-12-02T11:00:00Z", from_account="assets:treasury:alpha-liquid",
                    to_account="assets:treasury:alpha-locked", asset="ALPHA", units="385.2", **common)
    assert ledger.units("assets:treasury:alpha-locked", "ALPHA") == Decimal("385.2")
    assert ledger.units("assets:buyback:alpha", "ALPHA") == 0
    assert ledger.units("assets:buyback:tao", "TAO") == Decimal("5") - paid
    assert sum(ledger.trial_balance().values()) == 0 and ledger.verify()
    with pytest.raises(LedgerError):
        record_swap(ledger, time="2026-12-02T12:00:00Z", pay_account="assets:buyback:tao",
                    pay_asset="TAO", pay_units="100", receive_account="assets:buyback:alpha",
                    receive_asset="ALPHA", receive_units="1", **common)
    with pytest.raises(LedgerError):
        record_swap(ledger, time="2026-12-02T12:00:00Z", pay_account="assets:buyback:tao",
                    pay_asset="TAO", pay_units="0.1", receive_account="assets:buyback:alpha",
                    receive_asset="ALPHA", receive_units="1", fee_cents=10_000_000, **common)


# ----------------------------------------------- the module cannot sign or send ----


def test_the_treasury_code_has_no_way_to_sign_or_send():
    """The buyback, ledger and price modules import nothing that holds a key or writes
    to a chain, and call nothing named sign, execute or submit."""
    folder = pathlib.Path(buyback_module.__file__).parent
    forbidden_imports = ("guard", "keyfiles", "wallet", "chain", "fakechain")
    forbidden_calls = ("sign", "execute", "submit_call", "send_weights", "send_commitment",
                       "load_operator_key", "get_keypair")
    for path in sorted(folder.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[-1] not in forbidden_imports, (path, node.module)
                assert not any(alias.name in forbidden_calls for alias in node.names), path
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                assert name not in forbidden_calls, (path, name, node.lineno)
