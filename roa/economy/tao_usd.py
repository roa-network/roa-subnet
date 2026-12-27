"""Rail F FIX-5: the TAO/USD price of a fee, read by the verifier itself from fixed public sources.

A Rail F fee row is valued at the TAO/USD price of its OWN payment block: the lower of the price at
the block time (the spot) and the average of the 7 UTC days before the payment day (the reading of
a day is the price at the end of that day, 24:00 UTC). Nothing here trusts a published number: the
daily run publishes what it reads here, and every rebuild (verify --config, miner --evidence,
burn-week, split-step) reads the same sources again; fee_reader.public_price_problems refuses a row
whose published spot or 7-day average is more than 5% from the verifier's own reading.

The sources are FIXED in this module: public, keyless, read-only HTTPS GETs; no key or token is ever
sent or written. A network file only picks which of them to use (fee_price_sources, at least 2) and
how many must answer and agree (fee_price_min_sources, at least 2):

    coinbase    Coinbase Exchange public candles, TAO-USD, 1-minute buckets: the close of the last
                whole minute that ends at or before the time (looks back 1 hour)
    kraken      Kraken public trades, TAOUSD: the price of the last trade at or before the time
                (looks back 1 hour; pages followed with the cursor the answer returns)
    coingecko   CoinGecko public market chart range, bittensor in usd: the last point at or before
                the time (looks back 2 hours; hourly points for a past range; the keyless API keeps
                365 days of history)

For one time every chosen source is asked. A source that fails, has no point in its look-back window
or gives a price of 0 or less is left out. The median of the answers is taken; an answer more than 5%
from it is left out as an outlier, and the median of the rest is the reading. Fewer than
min_sources answers left = PriceSourcesUnavailable: the row is NOT credited (fail closed).

FIX-6 (availability, still fail closed):
- every real GET keeps a minimum gap per host (HOST_MIN_GAP_SECONDS) and waits 2 s, 5 s, 10 s
  before asking a busy server again (429, 5xx, timeout; a Retry-After of up to 30 s is honoured);
- Kraken's rate-limit and busy errors inside an HTTP 200 body are asked again with the same waits;
- a source that failed SOURCE_SKIP_AFTER_FAILURES times in a row, or used SOURCE_TIME_BUDGET_SECONDS
  of this run, is skipped for the rest of the run (so one stalled host cannot stall the day);
- a reader may keep a small on-disk cache of its OWN answers (source + time -> USD micro), only for
  times older than CACHE_MIN_AGE_SECONDS (vendors may still revise the last 2 days). The cache is
  never published and never read from evidence; moving the file aside forces a fresh read.
- PriceSourcesUnavailable always says "price service outage": retry later, it is NOT a price
  mismatch. A mismatch (published price more than 5% from the sources) is refused by fee_reader.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from fractions import Fraction
from typing import Any, Callable, Mapping, Sequence

from roa.common.errors import RoaError

MICRO = 1_000_000
BP = 10_000
#: the 7-day average takes the 7 UTC days before the payment day (params.PRICE_7D_DAYS)
DAYS = 7
#: an answer more than this far from the median of all answers is left out as an outlier
SOURCE_SPREAD_BP = 500
SOURCE_NAMES = ("coinbase", "coingecko", "kraken")
DEFAULT_SOURCES = SOURCE_NAMES
DEFAULT_MIN_SOURCES = 2
HTTP_TIMEOUT_SECONDS = 10
#: waits before asking a busy server again (backoff); the same waits for Kraken's in-body limits
HTTP_RETRY_WAIT_SECONDS = (2, 5, 10)
RETRY_AFTER_MAX_SECONDS = 30
#: the least time between two real GETs to the same host
HOST_MIN_GAP_SECONDS = 1.0
#: a source is skipped for the rest of a run after this many failed times in a row ...
SOURCE_SKIP_AFTER_FAILURES = 3
#: ... or once it has used this many seconds of the run
SOURCE_TIME_BUDGET_SECONDS = 120
#: the reader's own cache: only times at least this old are kept; at most this many answers
CACHE_FILE = "tao-usd-cache.json"
CACHE_MIN_AGE_SECONDS = 3 * 86_400
CACHE_MAX_ENTRIES = 20_000
OUTAGE = "price service outage - retry later; this is not a price mismatch"
USER_AGENT = "roa-fee-price-check/1"
_UTC = "%Y-%m-%dT%H:%M:%SZ"


class PriceSourcesUnavailable(RoaError):
    """Not enough of the fixed public sources gave an agreeing TAO/USD price for a time."""


class PriceSourceError(RoaError):
    """One source did not answer with a usable price list (that source is left out for that time)."""


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or "?"


_LAST_GET: dict[str, float] = {}


def _pace(host: str) -> None:
    """Keep HOST_MIN_GAP_SECONDS between two real GETs to one host."""
    last = _LAST_GET.get(host)
    if last is not None:
        gap = HOST_MIN_GAP_SECONDS - (CLOCK() - last)
        if gap > 0:
            SLEEP(gap)
    _LAST_GET[host] = CLOCK()


def _retry_after(exc: urllib.error.HTTPError) -> float:
    try:
        value = float((exc.headers or {}).get("Retry-After") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0
    return value if 0 < value <= RETRY_AFTER_MAX_SECONDS else 0


def _http_get_json(url: str) -> Any:
    """One public GET (no key, no cookie); JSON read with exact decimals; paced per host. A busy or
    failing server (429, 5xx, timeout, no answer) is asked again after 2 s, 5 s and 10 s (or its
    Retry-After, up to 30 s); any other answer is final."""
    host = _host(url)
    last: Exception | None = None
    wait: float = 0
    for attempt in range(len(HTTP_RETRY_WAIT_SECONDS) + 1):
        if attempt:
            SLEEP(max(HTTP_RETRY_WAIT_SECONDS[attempt - 1], wait))
        _pace(host)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        wait = 0
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8"), parse_float=Decimal)
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code != 429 and exc.code < 500:
                break
            wait = _retry_after(exc)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = exc
    raise PriceSourceError(f"{host} did not answer ({type(last).__name__})")


#: the HTTP GET every source uses. Tests replace it with a stand-in that answers from memory, so no
#: test ever reads the network.
FETCH: Callable[[str], Any] = _http_get_json
SLEEP: Callable[[float], None] = _time.sleep
CLOCK: Callable[[], float] = _time.monotonic
NOW: Callable[[], float] = _time.time


def to_seconds(utc: str) -> int:
    """A chain block time (YYYY-MM-DDTHH:MM:SSZ) as UNIX seconds."""
    return int(_dt.datetime.strptime(str(utc), _UTC).replace(tzinfo=_dt.timezone.utc).timestamp())


def to_utc(seconds: int) -> str:
    return _dt.datetime.fromtimestamp(int(seconds), _dt.timezone.utc).strftime(_UTC)


def _number(value: Any, what: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal, float)):
        raise PriceSourceError(f"{what} is not a number")
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise PriceSourceError(f"{what} is not a number") from None


class CoinbaseCandles:
    """Coinbase Exchange public candles, TAO-USD, 1-minute buckets [start, low, high, open, close, volume].
    The price at t: the close of the newest bucket that ENDS at or before t (no trade after t is used)."""

    name = "coinbase"
    URL = "https://api.exchange.coinbase.com/products/TAO-USD/candles?granularity=60&start={start}&end={end}"
    LOOK_BACK = 3600

    def price_at(self, t: int) -> Fraction | None:
        data = FETCH(self.URL.format(start=to_utc(t - self.LOOK_BACK), end=to_utc(t)))
        if not isinstance(data, list):
            raise PriceSourceError("coinbase: the answer is not a list of candles")
        best: tuple[Fraction, Fraction] | None = None
        for candle in data:
            if not isinstance(candle, (list, tuple)) or len(candle) < 5:
                raise PriceSourceError("coinbase: a candle is malformed")
            start = _number(candle[0], "coinbase: a candle time")
            if t - self.LOOK_BACK <= start and start + 60 <= t and (best is None or start > best[0]):
                best = (start, _number(candle[4], "coinbase: a candle close"))
        return None if best is None else best[1]


class KrakenTrades:
    """Kraken public trades, TAOUSD: [price, volume, time, buy/sell, market/limit, misc, trade id].
    The price at t: the last trade at or before t, at most 1 hour old. Pages are followed with the
    returned cursor (result.last) until a trade after t is seen or no full page is left."""

    name = "kraken"
    URL = "https://api.kraken.com/0/public/Trades?pair=TAOUSD&since={since}&count=1000"
    LOOK_BACK = 3600
    PAGE = 1000
    MAX_PAGES = 20
    #: Kraken reports these inside an HTTP 200 body: asked again with HTTP_RETRY_WAIT_SECONDS
    BUSY = ("EAPI:Rate limit", "EGeneral:Too many requests", "EService:Unavailable", "EService:Busy",
            "EGeneral:Temporary lockout")

    def _page(self, since: Any) -> Mapping[str, Any]:
        for attempt in range(len(HTTP_RETRY_WAIT_SECONDS) + 1):
            if attempt:
                SLEEP(HTTP_RETRY_WAIT_SECONDS[attempt - 1])
            data = FETCH(self.URL.format(since=since))
            said = data.get("error") if isinstance(data, Mapping) else None
            said = [str(e) for e in said] if isinstance(said, list) else []
            if said and any(e.startswith(self.BUSY) for e in said):
                continue
            if not isinstance(data, Mapping) or not isinstance(data.get("result"), Mapping) or said:
                raise PriceSourceError("kraken: " + ("; ".join(said) if said else "no trade list"))
            return data
        raise PriceSourceError("kraken: still rate limited after waiting")

    def price_at(self, t: int) -> Fraction | None:
        since: Any = t - self.LOOK_BACK
        price: Fraction | None = None
        for _ in range(self.MAX_PAGES):
            data = self._page(since)
            result = data["result"]
            lists = [value for key, value in result.items() if key != "last"]
            if len(lists) != 1 or not isinstance(lists[0], list):
                raise PriceSourceError("kraken: the answer holds no trade list")
            trades = lists[0]
            for trade in trades:
                if not isinstance(trade, (list, tuple)) or len(trade) < 3:
                    raise PriceSourceError("kraken: a trade is malformed")
                when = _number(trade[2], "kraken: a trade time")
                if when > t:
                    return price
                if when >= t - self.LOOK_BACK:
                    price = _number(trade[0], "kraken: a trade price")
            cursor = result.get("last")
            if len(trades) < self.PAGE or cursor is None or str(cursor) == str(since):
                return price
            since = cursor
        return None  # more trades than MAX_PAGES pages before t: no reading from this source


class CoinGeckoRange:
    """CoinGecko public market chart range, bittensor in usd: {"prices": [[ms, price], ...]}.
    The price at t: the last point at or before t, at most 2 hours old."""

    name = "coingecko"
    URL = ("https://api.coingecko.com/api/v3/coins/bittensor/market_chart/range"
           "?vs_currency=usd&from={start}&to={end}&precision=full")
    LOOK_BACK = 7200

    def price_at(self, t: int) -> Fraction | None:
        data = FETCH(self.URL.format(start=t - self.LOOK_BACK, end=t))
        points = data.get("prices") if isinstance(data, Mapping) else None
        if not isinstance(points, list):
            raise PriceSourceError("coingecko: the answer holds no price list")
        best: tuple[Fraction, Fraction] | None = None
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise PriceSourceError("coingecko: a price point is malformed")
            when = _number(point[0], "coingecko: a point time") / 1000
            if t - self.LOOK_BACK <= when <= t and (best is None or when > best[0]):
                best = (when, _number(point[1], "coingecko: a price"))
        return None if best is None else best[1]


#: the fixed catalogue: a network file names sources from here, never a URL
SOURCES: dict[str, Callable[[], Any]] = {"coinbase": CoinbaseCandles, "coingecko": CoinGeckoRange, "kraken": KrakenTrades}


def source_problems(names: Any, min_sources: Any) -> list[str]:
    """[] when names is a list of at least 2 different source names from the catalogue and
    min_sources is a whole number from 2 to the number of names."""
    problems = []
    if (not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names)
            or len(set(names)) != len(names) or set(names) - set(SOURCE_NAMES) or len(names) < 2):
        problems.append("fee_price_sources is a list of at least 2 different names from: " + ", ".join(SOURCE_NAMES))
    count = len(names) if isinstance(names, (list, tuple)) else 0
    if isinstance(min_sources, bool) or not isinstance(min_sources, int) or not 2 <= min_sources <= max(count, 2):
        problems.append("fee_price_min_sources is a whole number from 2 to the number of fee_price_sources")
    return problems


def _round_half_up(value: Fraction) -> int:
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def _median(values: Sequence[int]) -> int:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return _round_half_up(Fraction(ordered[middle - 1] + ordered[middle], 2))


class ReadingCache:
    """FIX-6: the reader's OWN past answers on its own disk: {"source:unix seconds": usd micro}.
    Only times at least CACHE_MIN_AGE_SECONDS old; at most CACHE_MAX_ENTRIES (the oldest times go
    first). A missing, damaged or unwritable file is never an error: the sources are asked."""

    def __init__(self, path: Any) -> None:
        self.path = os.fspath(path)
        self._data: dict[str, int] | None = None

    def _load(self) -> dict[str, int]:
        if self._data is None:
            self._data = {}
            try:
                with open(self.path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                for key, value in (raw.get("answers") or {}).items() if isinstance(raw, dict) else ():
                    name, _, when = str(key).partition(":")
                    if name in SOURCE_NAMES and when.isdigit() and isinstance(value, int) and not isinstance(value, bool)                             and value > 0:
                        self._data[key] = value
            except (OSError, ValueError, AttributeError):
                pass
        return self._data

    @staticmethod
    def _key(name: str, t: int) -> str:
        return f"{name}:{int(t)}"

    def get(self, name: str, t: int) -> int | None:
        return self._load().get(self._key(name, t))

    def put(self, name: str, t: int, micro: int) -> None:
        if t > NOW() - CACHE_MIN_AGE_SECONDS or micro <= 0:
            return
        data = self._load()
        data[self._key(name, t)] = int(micro)
        if len(data) > CACHE_MAX_ENTRIES:
            for key in sorted(data, key=lambda k: int(k.partition(":")[2]))[: len(data) - CACHE_MAX_ENTRIES]:
                del data[key]
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"schema": "tao-usd-cache/1", "answers": dict(sorted(data.items()))}, fh, indent=0)
            os.replace(tmp, self.path)
        except OSError:
            pass  # the cache only saves GETs; a read-only disk still verifies


class TaoUsdReader:
    """The verifier's own TAO/USD: the median of the agreeing answers of the given sources (USD micro
    per whole TAO). Each time is read once per run (memo), so a day and its re-check use one answer.
    FIX-6: a source that keeps failing or stalls is skipped for the rest of the run; an optional
    ReadingCache keeps this reader's own answers for older times."""

    def __init__(self, sources: Sequence[Any], min_sources: int = DEFAULT_MIN_SOURCES,
                 cache: ReadingCache | None = None) -> None:
        names = [getattr(source, "name", None) for source in sources]
        if len(set(names)) != len(names) or isinstance(min_sources, bool) or not isinstance(min_sources, int) \
                or not 2 <= min_sources <= len(names):
            raise ValueError("a TAO/USD reader needs different sources and min_sources from 2 to their number")
        self._sources = tuple(sources)
        self._min = min_sources
        self._memo: dict[int, tuple[int | None, str]] = {}
        self._cache = cache
        self._fails: dict[str, int] = {}
        self._spent: dict[str, float] = {}

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(source.name for source in self._sources)

    @property
    def min_sources(self) -> int:
        return self._min

    def price_at(self, utc: str) -> int:
        """USD micro per TAO at a block time (YYYY-MM-DDTHH:MM:SSZ), or PriceSourcesUnavailable."""
        t = to_seconds(utc)
        if t not in self._memo:
            self._memo[t] = self._read(t)
        value, why = self._memo[t]
        if value is None:
            raise PriceSourcesUnavailable(f"{OUTAGE}: TAO/USD at {to_utc(t)}: {why}")
        return value

    def _read(self, t: int) -> tuple[int | None, str]:
        answers: dict[str, int] = {}
        left_out: list[str] = []
        for source in self._sources:
            name = source.name
            cached = self._cache.get(name, t) if self._cache is not None else None
            if cached is not None:
                answers[name] = cached
                continue
            if self._fails.get(name, 0) >= SOURCE_SKIP_AFTER_FAILURES or self._spent.get(name, 0) >= SOURCE_TIME_BUDGET_SECONDS:
                left_out.append(f"{name} skipped for the rest of this run (it failed or stalled)")
                continue
            began = CLOCK()
            try:
                got = source.price_at(t)
            except Exception as exc:  # a source that is down or answers junk is left out, by name
                left_out.append(f"{name} failed ({type(exc).__name__})")
                self._fails[name] = self._fails.get(name, 0) + 1
                continue
            finally:
                self._spent[name] = self._spent.get(name, 0) + max(0.0, CLOCK() - began)
            self._fails[name] = 0
            micro = None if got is None else _round_half_up(Fraction(got) * MICRO)
            if micro is None or micro <= 0:
                left_out.append(f"{name} has no price in its window")
                continue
            answers[name] = micro
            if self._cache is not None:
                self._cache.put(name, t, micro)
        agreeing: dict[str, int] = {}
        if answers:
            middle = _median(list(answers.values()))
            agreeing = {n: v for n, v in answers.items() if abs(v - middle) * BP <= SOURCE_SPREAD_BP * middle}
            left_out += [f"{n} is more than 5% from the median" for n in sorted(set(answers) - set(agreeing))]
        if len(agreeing) < self._min:
            why = (f"{len(agreeing)} of {len(self._sources)} public sources gave an agreeing price, {self._min} needed"
                   + (f" ({'; '.join(left_out)})" if left_out else ""))
            return None, why
        return _median(list(agreeing.values())), ""

    def dated(self, payment_utc: str) -> dict[str, Any]:
        """The dated TAO/USD readings of a fee paid at payment_utc (the block time):
        {"asset": "tao", "readings": [{"day", "usd_micro"} x 7: the 7 UTC days before the payment day,
        oldest first, each the price at the end of that day], "spot": {"utc": payment_utc, "usd_micro"}}."""
        pay_day = _dt.datetime.fromtimestamp(to_seconds(payment_utc), _dt.timezone.utc).date()
        readings = []
        for back in range(DAYS, 0, -1):
            day = pay_day - _dt.timedelta(days=back)
            end = _dt.datetime.combine(day + _dt.timedelta(days=1), _dt.time(), _dt.timezone.utc)
            readings.append({"day": day.isoformat(), "usd_micro": self.price_at(end.strftime(_UTC))})
        return {"asset": "tao", "readings": readings, "spot": {"utc": str(payment_utc), "usd_micro": self.price_at(payment_utc)}}


def reader_for(config: Any, cache_dir: Any = None) -> TaoUsdReader:
    """The reader a network file asks for (fee_price_sources, fee_price_min_sources; absent = all
    three sources, 2 needed). Opens nothing until a price is asked for. cache_dir (FIX-6, rebuilds
    only) = keep this reader's own older answers in cache_dir/CACHE_FILE."""
    names = getattr(config, "fee_price_sources", None)
    names = list(DEFAULT_SOURCES) if names is None else list(names)
    min_sources = getattr(config, "fee_price_min_sources", None)
    min_sources = DEFAULT_MIN_SOURCES if min_sources is None else min_sources
    problems = source_problems(names, min_sources)
    if problems:
        raise PriceSourcesUnavailable("; ".join(problems))
    cache = None if cache_dir is None else ReadingCache(os.path.join(os.fspath(cache_dir), CACHE_FILE))
    return TaoUsdReader([SOURCES[name]() for name in names], min_sources, cache)
