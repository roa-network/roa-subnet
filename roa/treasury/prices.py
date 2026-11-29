"""Price snapshots (Treasury plan, sections 7.1.2 and 7.1.3).

The ledger is in US dollars. Every movement is valued once, at its finalised
block, from a price snapshot that keeps the readings it was made from.

TAO/USD (7.1.3): three readings are taken, the chain's own oracle and two market
readings.

- The oracle is used when its last feed is at most 600 blocks old AND it lies
  within 2% of the median of the two market readings.
- Otherwise the median of the available readings is used, with the flag
  "oracle stale or off".

Stablecoin (7.1.2): counted at 1.00 while its market price is between 0.995 and
1.005. Outside that band it is counted at the market price and payments in that
coin stop.

ROA alpha (7.1.2): two values are shown. The mark value is units x the chain's
spot price x TAO/USD. The exit value is what selling the whole liquid position
would return now, from a quote. The balance sheet uses the exit value for liquid
alpha; locked alpha is shown apart at mark value, labelled "locked, cannot be spent".

No floating point: prices are Decimal with 6 decimals, values are whole cents.

Reading flagged [A]: "the available readings" are the two market
readings, plus the oracle when its feed is at most 600 blocks old. A stale oracle
is not a reading.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Sequence

from roa.common.errors import RoaError
from roa.common.money import Number, quantize_price, to_decimal, value_in_cents

ASSET_TAO = "TAO"
ASSET_ALPHA = "ALPHA"
ASSET_USD = "USD"

SOURCE_ORACLE = "chain-oracle"

ORACLE_MAX_AGE_BLOCKS = 600
ORACLE_MAX_DEVIATION = Decimal("0.02")
STABLE_LOW = Decimal("0.995")
STABLE_HIGH = Decimal("1.005")

RULE_ORACLE = "chain oracle"
RULE_MEDIAN = "median of the available readings"
RULE_PAR = "stablecoin inside its band: 1.00"
RULE_MARKET = "market price"

FLAG_ORACLE = "oracle stale or off"
FLAG_STABLE = "stablecoin outside 0.995-1.005: payments in this coin stop"

LABEL_LOCKED = "locked, cannot be spent"
LABEL_LIQUID = "liquid, at exit value"


class PriceError(RoaError):
    """No usable price could be made from the readings."""


@dataclass(frozen=True)
class PriceReading:
    """One reading: where it came from, the price, and when it was read."""

    source: str
    price_usd: Decimal
    time: str
    #: For the chain oracle: the block of its last feed.
    feed_block: Optional[int] = None

    def __post_init__(self) -> None:
        price = quantize_price(self.price_usd)
        if price <= 0:
            raise PriceError("a price must be above zero")
        object.__setattr__(self, "price_usd", price)
        if not self.source:
            raise PriceError("a reading names its source")

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "price_usd": str(self.price_usd),
            "time": self.time,
            "feed_block": self.feed_block,
        }


@dataclass(frozen=True)
class PriceSnapshot:
    asset: str
    block: int
    time: str
    readings: tuple
    price_usd: Decimal
    rule: str
    flags: tuple = ()

    @property
    def payments_stop(self) -> bool:
        return FLAG_STABLE in self.flags

    def value_cents(self, units: Number) -> int:
        """units x price, in whole cents, rounded half-up."""
        return value_in_cents(units, self.price_usd)

    def to_dict(self) -> dict:
        return {
            "asset": self.asset,
            "block": self.block,
            "time": self.time,
            "readings": [reading.to_dict() for reading in self.readings],
            "price_usd": str(self.price_usd),
            "rule": self.rule,
            "flags": list(self.flags),
        }


def median(values: Sequence[Decimal]) -> Decimal:
    """Median with 6 decimals. For an even count: the mean of the two middle values."""
    if not values:
        raise PriceError("no reading to take a median of")
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return quantize_price(ordered[middle])
    return quantize_price((ordered[middle - 1] + ordered[middle]) / 2)


def tao_price(
    *,
    block: int,
    time: str,
    oracle: Optional[PriceReading],
    markets: Sequence[PriceReading],
) -> PriceSnapshot:
    """The TAO/USD price for one block, by the rule of 7.1.3."""
    markets = tuple(markets)
    if len(markets) > 2:
        raise PriceError("the rule uses two market readings")
    readings = tuple(([oracle] if oracle is not None else []) + list(markets))
    fresh = (
        oracle is not None
        and oracle.feed_block is not None
        and 0 <= block - oracle.feed_block <= ORACLE_MAX_AGE_BLOCKS
    )
    if fresh and len(markets) == 2:
        reference = median([reading.price_usd for reading in markets])
        if abs(oracle.price_usd - reference) <= ORACLE_MAX_DEVIATION * reference:
            return PriceSnapshot(ASSET_TAO, block, time, readings, oracle.price_usd, RULE_ORACLE)
    available = [reading.price_usd for reading in markets]
    if fresh:
        available.append(oracle.price_usd)
    if not available:
        raise PriceError("no TAO/USD reading is available: the movement cannot be valued")
    return PriceSnapshot(
        ASSET_TAO, block, time, readings, median(available), RULE_MEDIAN, (FLAG_ORACLE,)
    )


def stable_price(*, asset: str, block: int, time: str, market: PriceReading) -> PriceSnapshot:
    """A stablecoin: 1.00 inside the band, else the market price and payments stop."""
    if STABLE_LOW <= market.price_usd <= STABLE_HIGH:
        return PriceSnapshot(asset, block, time, (market,), quantize_price(1), RULE_PAR)
    return PriceSnapshot(asset, block, time, (market,), market.price_usd, RULE_MARKET, (FLAG_STABLE,))


@dataclass(frozen=True)
class AlphaValuation:
    units: Decimal
    spot_price_tao: Decimal
    tao_usd: Decimal
    mark_value_cents: int
    exit_tao: Optional[Decimal]
    exit_value_cents: Optional[int]
    locked: bool

    @property
    def label(self) -> str:
        return LABEL_LOCKED if self.locked else LABEL_LIQUID

    @property
    def balance_sheet_cents(self) -> int:
        """Locked alpha at mark value; liquid alpha at exit value."""
        if self.locked:
            return self.mark_value_cents
        if self.exit_value_cents is None:
            raise PriceError("liquid alpha needs an exit quote for the balance sheet")
        return self.exit_value_cents

    def to_dict(self) -> dict:
        return {
            "units": str(self.units),
            "spot_price_tao": str(self.spot_price_tao),
            "tao_usd": str(self.tao_usd),
            "mark_value_cents": self.mark_value_cents,
            "exit_tao": None if self.exit_tao is None else str(self.exit_tao),
            "exit_value_cents": self.exit_value_cents,
            "locked": self.locked,
            "label": self.label,
        }


def value_alpha(
    *,
    units: Number,
    spot_price_tao: Number,
    tao: PriceSnapshot,
    exit_tao: Optional[Number] = None,
    locked: bool = False,
) -> AlphaValuation:
    """Mark value and exit value of an alpha position.

    'exit_tao' is the TAO a quote says selling the whole position would return now.
    """
    if tao.asset != ASSET_TAO:
        raise PriceError("alpha is valued through a TAO/USD snapshot")
    amount = to_decimal(units)
    spot = to_decimal(spot_price_tao)
    if amount < 0 or spot < 0:
        raise PriceError("units and spot price cannot be negative")
    mark = value_in_cents(amount * spot, tao.price_usd)
    exit_amount = None if exit_tao is None else to_decimal(exit_tao)
    if exit_amount is not None and exit_amount < 0:
        raise PriceError("an exit quote cannot be negative")
    return AlphaValuation(
        units=amount,
        spot_price_tao=spot,
        tao_usd=tao.price_usd,
        mark_value_cents=mark,
        exit_tao=exit_amount,
        exit_value_cents=None if exit_amount is None else value_in_cents(exit_amount, tao.price_usd),
        locked=locked,
    )
