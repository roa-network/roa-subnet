"""A small set of books used by the tests of roa.treasury.public and of the public API.

Five entries over two months, made with the Treasury's own functions, so that the tests
of the public records run on real ledger entries and not on a guessed shape.

    1  2026-11-28  12.5 TAO      revenue           (with a private note and a signer's name)
    2  2026-11-30  1,000 USDC    gift
    3  2026-12-01  1,000 alpha   tithe
    4  2026-12-02  500 alpha     moved to the locked reserve (the week's buyback, kind A)
    5  2026-12-02  2 TAO         paid for operations

No key is made or used here. The module also holds two tests of the books themselves.
"""

from __future__ import annotations

from decimal import Decimal

from roa.common.canonical import canonical_json
from roa.treasury.buyback import weekly_budget
from roa.treasury.ledger import Ledger, record_income, record_payment, record_transfer
from roa.treasury.prices import PriceReading, PriceSnapshot, stable_price, tao_price, value_alpha

BLOCK = 7_000_000
CLOSE = "2026-12-03T00:00:00Z"
CLOSE_BLOCK = BLOCK + 7_200
WALLET = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"  # the chain's public development address
PRIVATE_NOTE = "PRIVATE-NOTE invoice 4471, Jane Example Ltd"
SIGNER_NAME = "PRIVATE-NAME A Named Person"
COMMON = dict(authority="Law 5, section 5.2", signer_role="Treasury, two of three", wallet_role="Treasury")


def tao(time: str = CLOSE, block: int = BLOCK) -> PriceSnapshot:
    """TAO at USD 207.09 by the chain's oracle, with two market readings beside it."""
    return tao_price(
        block=block,
        time=time,
        oracle=PriceReading("chain-oracle", Decimal("207.09"), time, feed_block=block - 10),
        markets=[PriceReading("market-a", Decimal("206.50"), time), PriceReading("market-b", Decimal("207.50"), time)],
    )


def usdc(time: str = CLOSE, price: str = "1.0") -> PriceSnapshot:
    return stable_price(asset="USDC", block=BLOCK, time=time, market=PriceReading("market-a", Decimal(price), time))


def alpha_price(time: str) -> PriceSnapshot:
    """The Republic's alpha at 0.0125 TAO: USD 2.588625 for one alpha."""
    reading = PriceReading("pool price x TAO price", Decimal("2.588625"), time)
    return PriceSnapshot("ALPHA", BLOCK, time, (reading,), reading.price_usd, "pool price x TAO price")


def make_books() -> Ledger:
    ledger = Ledger()
    record_income(ledger, time="2026-11-28T10:00:00Z", asset_account="assets:treasury:tao", income_account="income:revenue",
                  asset="TAO", units="12.5", price=tao("2026-11-28T10:00:00Z"), category="revenue", note="customer payment",
                  block=BLOCK, block_hash="0x" + "aa" * 32, extrinsic_hash="0x" + "bb" * 32, wallet_address=WALLET,
                  private_note=PRIVATE_NOTE, signer_name=SIGNER_NAME, **COMMON)
    record_income(ledger, time="2026-11-30T09:00:00Z", asset_account="assets:treasury:stable", income_account="income:gifts",
                  asset="USDC", units="1000", price=usdc("2026-11-30T09:00:00Z"), category="gift", note="gift from an identified giver",
                  private_note=PRIVATE_NOTE, signer_name=SIGNER_NAME, **COMMON)
    record_income(ledger, time="2026-12-01T10:00:00Z", asset_account="assets:treasury:alpha-liquid", income_account="income:tithe",
                  asset="ALPHA", units="1000", price=alpha_price("2026-12-01T10:00:00Z"), category="tithe", note="tithe of the week",
                  block=BLOCK + 100, extrinsic_hash="0x" + "cc" * 32, **COMMON)
    record_transfer(ledger, time="2026-12-02T10:00:00Z", from_account="assets:treasury:alpha-liquid",
                    to_account="assets:treasury:alpha-locked", asset="ALPHA", units="500", price=alpha_price("2026-12-02T10:00:00Z"),
                    category="buyback-kept", note="half of the alpha set aside, moved to the locked reserve",
                    block=BLOCK + 200, extrinsic_hash="0x" + "dd" * 32, **COMMON)
    record_payment(ledger, time="2026-12-02T12:00:00Z", asset_account="assets:treasury:tao", expense_account="expenses:operations",
                   asset="TAO", units="2", price=tao("2026-12-02T12:00:00Z"), category="operations", note="model access for the citizens",
                   block=BLOCK + 300, extrinsic_hash="0x" + "ee" * 32, **COMMON)
    return ledger


def close_prices() -> dict:
    return {"TAO": tao(CLOSE, CLOSE_BLOCK), "USDC": usdc(CLOSE)}


def close_alpha(liquid_units: str = "500") -> dict:
    snapshot = tao(CLOSE, CLOSE_BLOCK)
    return {
        "assets:treasury:alpha-liquid": value_alpha(units=liquid_units, spot_price_tao="0.0125", tao=snapshot, exit_tao="5.9"),
        "assets:treasury:alpha-locked": value_alpha(units="500", spot_price_tao="0.0125", tao=snapshot, locked=True),
    }


def week_budget():
    """Income of the week before: USD 3,588.63. The 2% cap on USD 4,396.28 is USD 87.92."""
    return weekly_budget(week_of="2026-11-30", income_cents=358_863, carry_in_cents=0, liquid_treasury_cents=439_628,
                         alpha_set_aside_cents=4_000, other_set_aside_cents=4_000)


def test_the_books_verify_and_add_up():
    ledger = make_books()
    assert ledger.verify() and len(ledger.entries) == 5
    assert [entry.usd_cents for entry in ledger.entries] == [258_863, 100_000, 258_863, 129_431, 41_418]
    assert sum(ledger.trial_balance().values()) == 0
    assert ledger.units("assets:treasury:tao", "TAO") == Decimal("10.5")
    assert ledger.units("assets:treasury:alpha-locked", "ALPHA") == Decimal("500")


def test_the_books_hold_no_float():
    ledger = make_books()
    canonical_json(ledger.to_dict())  # raises TypeError on a float
    canonical_json(week_budget().to_dict())
