"""Price oracle abstraction: US dollar display for multi-asset holdings.

The ledger holds TAO, subnet alphas and other assets; it SHOWS US dollars only. The
dollar figure comes from a dated quote, and every quote says where it came from and
by which rule it was made, so that a reader can make the same figure again.

A quote is a whole number of micro-dollars for ONE WHOLE unit of the asset (for one
TAO, not for one rao). Nothing here is a float.

Rules that protect money
    no quote, no settlement   a job cannot be settled, taxed or slashed in an asset
                              that has no fresh quote; holdings stay untouched and are
                              shown as "unpriced"
    two sources or more       the median source needs at least two readings that agree
                              within a set spread, or it refuses
    thin pools are marked     an alpha is valued through its pool; a haircut for the
    down                      loss on exit is part of the quote, never hidden

This module makes no network call. Readings are handed to it by the caller (a chain
reader or a market reader); in tests and on the local chain they are fixed numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Callable, Mapping, Protocol, Sequence

from roa.common.errors import RoaError
from roa.economy import assets as A

MICRO = 1_000_000
BP = 10_000
MAX_PRICE_MICRO = 10**15  # USD 1 billion for one unit: a sanity bound

RULE_STATIC = "static"
RULE_MEDIAN = "median"
RULE_POOL = "pool-spot-times-tao"
RULE_PAR = "stable-at-par"


class PriceUnavailable(RoaError):
    """No trustworthy price for this asset right now. Money movements in it must wait."""


def _round_half_up(value: Fraction) -> int:
    if value >= 0:
        return (2 * value.numerator + value.denominator) // (2 * value.denominator)
    return -((2 * -value.numerator + value.denominator) // (2 * value.denominator))


def usd_text(usd_micro: int) -> str:
    """Micro-dollars as text with two decimals, rounded half up: 1234560000 -> '1234.56'."""
    if isinstance(usd_micro, bool) or not isinstance(usd_micro, int):
        raise TypeError("usd_micro must be a whole number")
    cents = _round_half_up(Fraction(abs(usd_micro), 10_000))
    sign = "-" if usd_micro < 0 and cents else ""
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def usd_text_fine(usd_micro: int) -> str:
    """Micro-dollars as text with all six decimals: 50000 -> '0.050000'."""
    if isinstance(usd_micro, bool) or not isinstance(usd_micro, int):
        raise TypeError("usd_micro must be a whole number")
    sign = "-" if usd_micro < 0 else ""
    whole, part = divmod(abs(usd_micro), MICRO)
    return f"{sign}{whole}.{part:06d}"


@dataclass(frozen=True)
class Quote:
    """A dated US dollar price of one whole unit of an asset."""

    asset: str
    usd_micro_per_unit: int
    time: str
    rule: str
    sources: tuple[str, ...] = ()
    block: int | None = None
    haircut_bp: int = 0
    flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        A.check_asset(self.asset)
        if isinstance(self.usd_micro_per_unit, bool) or not isinstance(self.usd_micro_per_unit, int):
            raise PriceUnavailable("a price must be a whole number of micro-dollars")
        if not 0 <= self.usd_micro_per_unit <= MAX_PRICE_MICRO:
            raise PriceUnavailable("a price is out of range")
        if not 0 <= self.haircut_bp <= BP:
            raise PriceUnavailable("haircut_bp must be between 0 and 10000")

    def value_usd_micro(self, base_units: int) -> int:
        """The dollar value of a holding at this quote (rounded half up, sign kept)."""
        A.check_units(base_units, "units", allow_negative=True)
        return _round_half_up(Fraction(base_units * self.usd_micro_per_unit, A.base_per_whole(self.asset)))

    def units_for_usd_micro(self, usd_micro: int) -> int:
        """How many base units are worth this many micro-dollars (rounded up, never short)."""
        if isinstance(usd_micro, bool) or not isinstance(usd_micro, int) or usd_micro < 0:
            raise PriceUnavailable("usd_micro must be a whole number, 0 or more")
        if self.usd_micro_per_unit == 0:
            raise PriceUnavailable(f"{self.asset} is quoted at zero; nothing can be sized in it")
        value = Fraction(usd_micro * A.base_per_whole(self.asset), self.usd_micro_per_unit)
        return -((-value.numerator) // value.denominator)

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "usd_micro_per_unit": self.usd_micro_per_unit,
            "time": self.time,
            "rule": self.rule,
            "sources": list(self.sources),
            "block": self.block,
            "haircut_bp": self.haircut_bp,
            "flags": list(self.flags),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Quote":
        wanted = {"asset", "usd_micro_per_unit", "time", "rule", "sources", "block", "haircut_bp", "flags"}
        if not isinstance(raw, Mapping) or set(raw) != wanted:
            raise PriceUnavailable("a quote must hold exactly: " + ", ".join(sorted(wanted)))
        return cls(
            asset=raw["asset"],
            usd_micro_per_unit=raw["usd_micro_per_unit"],
            time=raw["time"],
            rule=raw["rule"],
            sources=tuple(raw["sources"]),
            block=raw["block"],
            haircut_bp=raw["haircut_bp"],
            flags=tuple(raw["flags"]),
        )


class PriceOracle(Protocol):
    def quote(self, asset: str) -> Quote: ...


# ---------------------------------------------------------------------------
# Fixed prices: tests, the local chain, and a rebuild from published quotes
# ---------------------------------------------------------------------------


class StaticOracle:
    """Fixed quotes. Used in tests, on the local chain, and to replay a published epoch."""

    def __init__(self, quotes: Mapping[str, int] | Sequence[Quote] = (), time: str = "1970-01-01T00:00:00Z") -> None:
        self._quotes: dict[str, Quote] = {}
        if isinstance(quotes, Mapping):
            for asset, price in quotes.items():
                self._quotes[asset] = Quote(
                    asset=asset, usd_micro_per_unit=price, time=time, rule=RULE_STATIC, sources=("static",)
                )
        else:
            for quote in quotes:
                self._quotes[quote.asset] = quote

    def set(self, asset: str, usd_micro_per_unit: int, time: str | None = None) -> None:
        when = time or (next(iter(self._quotes.values())).time if self._quotes else "1970-01-01T00:00:00Z")
        self._quotes[asset] = Quote(
            asset=asset, usd_micro_per_unit=usd_micro_per_unit, time=when, rule=RULE_STATIC, sources=("static",)
        )

    def drop(self, asset: str) -> None:
        self._quotes.pop(asset, None)

    def quote(self, asset: str) -> Quote:
        A.check_asset(asset)
        if asset not in self._quotes:
            raise PriceUnavailable(f"no price for {asset}")
        return self._quotes[asset]


# ---------------------------------------------------------------------------
# Median of independent readings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """One source's price of one whole unit, with the age of the reading in seconds."""

    source: str
    usd_micro_per_unit: int
    age_seconds: int = 0


def median_int(values: Sequence[int]) -> int:
    ordered = sorted(values)
    if not ordered:
        raise PriceUnavailable("no readings")
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return _round_half_up(Fraction(ordered[middle - 1] + ordered[middle], 2))


class MedianOracle:
    """The median of fresh, agreeing readings from independent sources.

    readers maps an asset to callables that each return one Reading (or raise). A
    source that fails or is stale is left out and named in the flags. Fewer than
    min_sources good readings, or readings further apart than max_spread_bp of the
    median, means no price.
    """

    def __init__(
        self,
        readers: Mapping[str, Sequence[Callable[[], Reading]]],
        clock: Callable[[], str],
        min_sources: int = 2,
        max_spread_bp: int = 300,
        max_age_seconds: int = 900,
    ) -> None:
        if min_sources < 1:
            raise ValueError("min_sources must be at least 1")
        self._readers = {asset: tuple(items) for asset, items in readers.items()}
        self._clock = clock
        self._min_sources = min_sources
        self._max_spread_bp = max_spread_bp
        self._max_age_seconds = max_age_seconds

    def quote(self, asset: str) -> Quote:
        A.check_asset(asset)
        good: list[Reading] = []
        flags: list[str] = []
        for index, reader in enumerate(self._readers.get(asset, ())):
            try:
                reading = reader()
            except Exception as exc:  # a source that is down is left out, by name
                flags.append(f"source-{index}-failed:{type(exc).__name__}")
                continue
            if (
                isinstance(reading.usd_micro_per_unit, bool)
                or not isinstance(reading.usd_micro_per_unit, int)
                or reading.usd_micro_per_unit <= 0
            ):
                flags.append(f"{reading.source}:bad-price")
                continue
            if reading.age_seconds > self._max_age_seconds:
                flags.append(f"{reading.source}:stale")
                continue
            good.append(reading)
        if len(good) < self._min_sources:
            raise PriceUnavailable(
                f"{asset}: {len(good)} good price source(s), {self._min_sources} needed ({', '.join(flags) or 'none configured'})"
            )
        prices = [reading.usd_micro_per_unit for reading in good]
        middle = median_int(prices)
        spread = max(prices) - min(prices)
        if spread * BP > self._max_spread_bp * middle:
            raise PriceUnavailable(f"{asset}: price sources disagree by more than {self._max_spread_bp} basis points")
        return Quote(
            asset=asset,
            usd_micro_per_unit=middle,
            time=self._clock(),
            rule=RULE_MEDIAN,
            sources=tuple(sorted(reading.source for reading in good)),
            flags=tuple(flags),
        )


# ---------------------------------------------------------------------------
# Alphas, valued through their pool
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PoolState:
    """One subnet pool as read from the chain at a block: reserves in base units."""

    netuid: int
    tao_reserve: int
    alpha_reserve: int
    block: int | None = None


def pool_haircut_bp(pool: PoolState, position_units: int) -> int:
    """The loss, in basis points, of selling position_units of alpha into the pool at once.

    Constant-product pool: selling a gives a * T / (A + a) TAO against a spot value of
    a * T / A, so the loss is a / (A + a). A position that is small against the pool
    loses almost nothing; one as large as the pool loses half. Rounded up.
    """
    if position_units <= 0:
        return 0
    if pool.alpha_reserve <= 0:
        return BP
    loss = Fraction(position_units * BP, pool.alpha_reserve + position_units)
    return min(BP, -((-loss.numerator) // loss.denominator))


class AlphaPoolOracle:
    """An alpha's dollar price: pool spot price in TAO, times the TAO price.

    pools(netuid) returns the pool at the valuation block. The quote carries the spot
    price; the haircut for the size of the Treasury's own position is computed by
    exit_quote(), and the ledger shows both figures.
    """

    def __init__(self, tao: PriceOracle, pools: Callable[[int], PoolState], clock: Callable[[], str]) -> None:
        self._tao = tao
        self._pools = pools
        self._clock = clock

    def _spot(self, asset: str) -> tuple[Quote, PoolState, Fraction]:
        if A.kind_of(asset) != A.KIND_ALPHA:
            raise PriceUnavailable(f"{asset} is not an alpha")
        netuid = int(asset.split(":", 1)[1])
        try:
            pool = self._pools(netuid)
        except PriceUnavailable:
            raise
        except Exception as exc:
            raise PriceUnavailable(f"{asset}: the pool could not be read ({type(exc).__name__})") from None
        if pool.tao_reserve <= 0 or pool.alpha_reserve <= 0:
            raise PriceUnavailable(f"{asset}: the pool is empty")
        tao = self._tao.quote(A.TAO)
        # Both reserves are in base units of 9 decimals, so their ratio is TAO per alpha.
        price = Fraction(tao.usd_micro_per_unit * pool.tao_reserve, pool.alpha_reserve)
        return tao, pool, price

    def quote(self, asset: str) -> Quote:
        tao, pool, price = self._spot(asset)
        return Quote(
            asset=asset,
            usd_micro_per_unit=_round_half_up(price),
            time=self._clock(),
            rule=RULE_POOL,
            sources=("pool",) + tuple(tao.sources),
            block=pool.block,
            flags=tuple(tao.flags),
        )

    def exit_quote(self, asset: str, position_units: int) -> Quote:
        """The price a position of this size would really fetch: spot less the pool loss."""
        tao, pool, price = self._spot(asset)
        haircut = pool_haircut_bp(pool, position_units)
        marked = price * (BP - haircut) / BP
        return Quote(
            asset=asset,
            usd_micro_per_unit=_round_half_up(marked),
            time=self._clock(),
            rule=RULE_POOL,
            sources=("pool",) + tuple(tao.sources),
            block=pool.block,
            haircut_bp=haircut,
            flags=tuple(tao.flags) + (("thin-pool",) if haircut >= 500 else ()),
        )


class ParOracle:
    """A listed dollar stablecoin at USD 1.00, flagged as an assumption."""

    def __init__(self, listed: Sequence[str], clock: Callable[[], str]) -> None:
        self._listed = tuple(listed)
        self._clock = clock

    def quote(self, asset: str) -> Quote:
        if A.kind_of(asset) != A.KIND_STABLE or asset not in self._listed:
            raise PriceUnavailable(f"{asset} is not a listed stablecoin")
        return Quote(
            asset=asset,
            usd_micro_per_unit=MICRO,
            time=self._clock(),
            rule=RULE_PAR,
            sources=("par",),
            flags=("assumed-at-par",),
        )


@dataclass
class RoutingOracle:
    """Sends each asset to the oracle that knows its kind."""

    by_kind: Mapping[str, PriceOracle] = field(default_factory=dict)
    by_asset: Mapping[str, PriceOracle] = field(default_factory=dict)

    def quote(self, asset: str) -> Quote:
        kind = A.kind_of(asset)
        oracle = self.by_asset.get(asset) or self.by_kind.get(kind)
        if oracle is None:
            raise PriceUnavailable(f"no price source is configured for {asset}")
        return oracle.quote(asset)


def try_quote(oracle: PriceOracle, asset: str) -> Quote | None:
    """A quote, or None when the asset has no trustworthy price (shown as 'unpriced')."""
    try:
        return oracle.quote(asset)
    except PriceUnavailable:
        return None
