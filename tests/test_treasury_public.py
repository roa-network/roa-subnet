"""roa.treasury.public: the two records the Treasury publishes, made from real books."""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal

import pytest

from roa.common import schemas
from roa.common.canonical import canonical_json, hash_canonical
from roa.treasury import public
from roa.treasury.ledger import GENESIS_HASH, Ledger, Posting
from roa.treasury.prices import LABEL_LIQUID, LABEL_LOCKED, PriceReading, tao_price, value_alpha
from test_treasury_public_books import (
    CLOSE,
    CLOSE_BLOCK,
    COMMON,
    PRIVATE_NOTE,
    SIGNER_NAME,
    close_alpha,
    close_prices,
    make_books,
    usdc,
    week_budget,
)


def statement(ledger=None, **changes):
    fields = dict(time=CLOSE, block=CLOSE_BLOCK, prices=close_prices(), alpha=close_alpha(), week=week_budget(),
                  income_period=("2026-11-24T00:00:00Z", "2026-11-30T23:59:59Z"))
    fields.update(changes)
    return public.daily_statement(ledger or make_books(), **fields)


# ------------------------------------------------------- the ledger by month ----


def test_each_month_is_one_unbroken_run_of_the_hash_chain():
    ledger = make_books()
    months = public.ledger_months(ledger)
    assert list(months) == ["2026-11", "2026-12"]
    november, december = months["2026-11"], months["2026-12"]
    assert [entry["number"] for entry in november["entries"]] == [1, 2]
    assert [entry["number"] for entry in december["entries"]] == [3, 4, 5]
    assert november["opening_hash"] == GENESIS_HASH and november["closing_hash"] == ledger.entries[1].hash
    assert december["opening_hash"] == november["closing_hash"] and december["closing_hash"] == ledger.head_hash()
    assert set(november) == {"accounts", "entries", "opening_hash", "closing_hash"}
    for month in months.values():
        previous = month["opening_hash"]
        for entry in month["entries"]:
            schemas.LedgerEntryPublicModel.model_validate(entry)  # the core seat's model of a public entry
            assert entry["previous_hash"] == previous
            assert hash_canonical({name: value for name, value in entry.items() if name != "hash"}) == entry["hash"]
            previous = entry["hash"]
    assert public.ledger_month(ledger, "2026-12") == december
    canonical_json(months)  # no float anywhere


def test_a_months_accounts_are_the_ones_its_entries_use():
    months = public.ledger_months(make_books())
    assert months["2026-11"]["accounts"] == {
        "assets:treasury:stable": "asset", "assets:treasury:tao": "asset", "income:gifts": "income", "income:revenue": "income",
    }
    assert set(months["2026-12"]["accounts"]) == {
        "assets:treasury:alpha-liquid", "assets:treasury:alpha-locked", "assets:treasury:tao", "expenses:operations", "income:tithe",
    }


def test_the_public_month_has_no_private_note_and_no_name():
    ledger = make_books()
    assert PRIVATE_NOTE in json.dumps(ledger.to_dict()) and SIGNER_NAME in json.dumps(ledger.to_dict())  # the Entity's own copy has them
    text = json.dumps(public.ledger_months(ledger))
    assert "PRIVATE" not in text and "private_note" not in text and "signer_name" not in text
    assert "Treasury, two of three" in text  # the signer's role stays


def test_a_correction_with_an_earlier_time_is_filed_with_the_entry_before_it():
    ledger = make_books()
    ledger.reverse(1, time="2026-11-29T00:00:00Z", reason="12.5 TAO was typed for 1.25", authority="Papers P-3, section 10", signer_role="Clerk")
    assert public.filing_months(ledger) == ["2026-11", "2026-11", "2026-12", "2026-12", "2026-12", "2026-12"]
    months = public.ledger_months(ledger)
    assert [entry["number"] for entry in months["2026-11"]["entries"]] == [1, 2]  # November's file does not change
    last = months["2026-12"]["entries"][-1]
    assert last["number"] == 6 and last["corrects"] == 1 and last["time"] == "2026-11-29T00:00:00Z"
    assert months["2026-12"]["closing_hash"] == ledger.head_hash()


def test_months_that_cannot_be_published():
    ledger = make_books()
    for bad in ("2026-13", "2026-1", "december", None, "2026-12-01"):
        with pytest.raises(public.PublicViewError, match="YYYY-MM"):
            public.ledger_month(ledger, bad)
    with pytest.raises(public.PublicViewError, match="no entry is filed"):
        public.ledger_month(ledger, "2027-01")
    assert public.ledger_months(Ledger()) == {}
    changed = make_books()
    changed.entries[0] = dataclasses.replace(changed.entries[0], note="changed afterwards")
    with pytest.raises(public.PublicViewError, match="does not verify"):
        public.ledger_months(changed)
    with pytest.raises(public.PublicViewError, match="does not verify"):
        public.ledger_month(changed, "2026-11")


def test_income_by_stream_is_as_booked():
    ledger = make_books()
    assert public.income_by_stream(ledger, "2026-11-24T00:00:00Z", "2026-11-30T23:59:59Z") == {"income:gifts": 100_000, "income:revenue": 258_863}
    assert public.income_by_stream(ledger, "2026-12-01T00:00:00Z", "2026-12-07T23:59:59Z") == {"income:tithe": 258_863}
    assert public.income_by_stream(ledger, "2027-01-01T00:00:00Z", "2027-01-07T23:59:59Z") == {}
    with pytest.raises(public.PublicViewError, match="ends before"):
        public.income_by_stream(ledger, "2026-12-07T00:00:00Z", "2026-12-01T00:00:00Z")
    with pytest.raises(public.PublicViewError, match="UTC times"):
        public.income_by_stream(ledger, "2026-12-01", "2026-12-07")


# ------------------------------------------------------- the daily statement ----


def test_the_statement_revalues_every_holding_at_the_close():
    ledger = make_books()
    document = statement(ledger)
    rows = {(row["account"], row["asset"]): row for row in document["holdings"]}
    assert list(rows) == [
        ("assets:treasury:alpha-liquid", "ALPHA"), ("assets:treasury:alpha-locked", "ALPHA"),
        ("assets:treasury:stable", "USDC"), ("assets:treasury:tao", "TAO"),
    ]
    liquid_alpha = rows[("assets:treasury:alpha-liquid", "ALPHA")]
    # 500 alpha: mark 500 x 0.0125 TAO x 207.09 = 1,294.31; a sale would return 5.9 TAO = 1,221.83
    assert liquid_alpha["units"] == "500" and liquid_alpha["basis"] == "exit value" and liquid_alpha["value_cents"] == 122_183
    assert liquid_alpha["valuation"]["mark_value_cents"] == 129_431 and liquid_alpha["label"] == LABEL_LIQUID and liquid_alpha["locked"] is False
    locked_alpha = rows[("assets:treasury:alpha-locked", "ALPHA")]
    assert locked_alpha["basis"] == "mark value" and locked_alpha["value_cents"] == 129_431 and locked_alpha["locked"] is True
    assert locked_alpha["label"] == LABEL_LOCKED == "locked, cannot be spent"
    stable = rows[("assets:treasury:stable", "USDC")]
    assert stable["units"] == "1000" and stable["unit_price_usd"] == "1.000000" and stable["value_usd"] == "1000.00" and stable["valuation"] is None
    held_tao = rows[("assets:treasury:tao", "TAO")]
    assert held_tao["units"] == "10.5" and held_tao["unit_price_usd"] == "207.090000" and held_tao["value_cents"] == 217_445
    assert held_tao["basis"] == "price" and held_tao["label"] == "liquid" and held_tao["flags"] == []
    # liquid = TAO + stablecoin + unlocked alpha at exit value (Papers P-2, section 3); locked alpha is apart
    assert document["liquid_treasury_cents"] == 122_183 + 100_000 + 217_445 == 439_628 and document["liquid_treasury_usd"] == "4396.28"
    assert document["locked_alpha_cents"] == 129_431 and document["locked_alpha_usd"] == "1294.31"
    assert document["single_payment_limit_cents"] == 25_000  # the floor of USD 250
    assert document["time"] == CLOSE and document["day"] == "2026-12-03" and document["block"] == CLOSE_BLOCK
    assert document["ledger"] == {"entries": 5, "head_hash": ledger.head_hash()}
    assert document["prices"]["TAO"]["rule"] == "chain oracle" and len(document["prices"]["TAO"]["readings"]) == 3
    assert sorted(document["prices"]) == ["TAO", "USDC"]
    canonical_json(document)  # no float anywhere


def test_the_statement_carries_the_weeks_budget_and_the_income_it_rests_on():
    document = statement()
    week = document["week"]
    schemas.WeeklyBudgetModel.model_validate(week)
    assert week["buyback_cents"] == 4_000 == week["welfare_cents"]
    assert week["alpha_to_burn_cents"] == 2_000 and week["market_purchase_cents"] == 2_000 and week["carry_out_cents"] == 350_863
    assert document["income"] == {
        "first_time": "2026-11-24T00:00:00Z", "last_time": "2026-11-30T23:59:59Z",
        "streams": {"income:gifts": 100_000, "income:revenue": 258_863}, "total_cents": 358_863,
    }
    bare = statement(week=None, income_period=None)
    assert bare["week"] is None and bare["income"] is None


def test_the_statement_has_nothing_private_and_nothing_about_a_coming_buyback():
    text = json.dumps(statement())
    assert "PRIVATE" not in text
    for word in ("drawn_minute", "buyback_wallet", "limit_price", "tranche", "private_note", "signer_name", "unsigned"):
        assert word not in text, word


def test_a_statement_can_stop_at_an_earlier_entry():
    ledger = make_books()
    document = public.daily_statement(ledger, time="2026-11-30T23:59:59Z", block=CLOSE_BLOCK, prices=close_prices(), through=2)
    assert [(row["asset"], row["units"]) for row in document["holdings"]] == [("USDC", "1000"), ("TAO", "12.5")]
    assert document["ledger"] == {"entries": 2, "head_hash": ledger.entries[1].hash}
    empty = public.daily_statement(Ledger(), time=CLOSE, block=0, prices={})
    assert empty["holdings"] == [] and empty["liquid_treasury_cents"] == 0 and empty["ledger"] == {"entries": 0, "head_hash": GENESIS_HASH}
    assert empty["single_payment_limit_cents"] == 25_000


def test_a_valuation_for_another_number_of_units_is_flagged_not_hidden():
    document = statement(alpha=close_alpha(liquid_units="499.5"))
    row = document["holdings"][0]
    assert row["units"] == "500" and row["valuation"]["units"] == "499.5"
    assert row["flags"] == ["valued for another number of units than the books hold"]


def test_a_stablecoin_outside_its_band_is_flagged_in_the_statement():
    prices = dict(close_prices(), USDC=usdc(CLOSE, "0.97"))
    document = statement(prices=prices)
    row = [row for row in document["holdings"] if row["asset"] == "USDC"][0]
    assert row["unit_price_usd"] == "0.970000" and row["value_cents"] == 97_000
    assert row["flags"] == ["stablecoin outside 0.995-1.005: payments in this coin stop"]


def test_statements_that_are_refused():
    ledger = make_books()
    with pytest.raises(public.PublicViewError, match="no price was given for USDC"):
        statement(ledger, prices={"TAO": close_prices()["TAO"]})
    with pytest.raises(public.PublicViewError, match="not a snapshot of TAO"):
        statement(ledger, prices={"TAO": usdc(), "USDC": usdc()})
    with pytest.raises(public.PublicViewError, match="no valuation was given"):
        statement(ledger, alpha={})
    other_tao = tao_price(  # another reading of the chain's feed: USD 200.00
        block=CLOSE_BLOCK, time=CLOSE, oracle=PriceReading("chain-oracle", Decimal("200.00"), CLOSE, feed_block=CLOSE_BLOCK - 10),
        markets=[PriceReading("market-a", Decimal("199.50"), CLOSE), PriceReading("market-b", Decimal("200.50"), CLOSE)],
    )
    assert other_tao.price_usd != close_prices()["TAO"].price_usd
    stale = dict(close_alpha())
    stale["assets:treasury:alpha-locked"] = value_alpha(units="500", spot_price_tao="0.0125", tao=other_tao, locked=True)
    with pytest.raises(public.PublicViewError, match="another TAO price"):
        statement(ledger, alpha=stale)
    extra = dict(close_alpha())
    extra["assets:buyback:alpha"] = value_alpha(units="1", spot_price_tao="0.0125", tao=close_prices()["TAO"], exit_tao="0.01")
    with pytest.raises(public.PublicViewError, match="holds no alpha in the books"):
        statement(ledger, alpha=extra)
    with pytest.raises(public.PublicViewError, match="later than the statement"):
        statement(ledger, time="2026-12-02T00:00:00Z")
    for bad in (-1, 6, True, "5"):
        with pytest.raises(public.PublicViewError, match="through"):
            statement(ledger, through=bad)
    with pytest.raises(public.PublicViewError, match="UTC"):
        statement(ledger, time="2026-12-03")
    with pytest.raises(public.PublicViewError, match="block"):
        statement(ledger, block=-5)
    with pytest.raises(public.PublicViewError, match="income period"):
        statement(ledger, income_period=("2026-11-24T00:00:00Z",))


def test_books_with_a_holding_below_zero_are_not_published_as_a_statement():
    ledger = make_books()
    ledger.post(time="2026-12-02T13:00:00Z", asset="TAO", amount="20", category="operations", note="booked by mistake",
                postings=(Posting("expenses:operations", 414_180), Posting("assets:treasury:tao", -414_180, "TAO", "-20")), **COMMON)
    assert ledger.units("assets:treasury:tao", "TAO") == Decimal("-9.5")
    with pytest.raises(public.PublicViewError, match="less than zero TAO"):
        statement(ledger)
