"""What the Treasury publishes, as plain data (Papers P-3, sections 2, 4, 5 and 7).

The modules beside this one keep the books and work out
the rules. This one turns them into the two records that go to the publish folder:

- the public copy of the ledger, one file per month (ledger_month, ledger_months);
- the daily statement: every holding revalued at the daily close, the liquid
  treasury, the week's budget and the newest hash of the ledger (daily_statement).

The read-only service (roa.api) serves them at /v1/ledger and /v1/treasury.

Like the rest of roa.treasury this module holds no key and writes to no chain. Every
value that comes from a chain or a market (prices, quotes) is handed in by the caller
as a PriceSnapshot or an AlphaValuation, so each published figure carries the readings
it was made from. Nothing here is a float: amounts are whole cents, units and prices
are decimal text.

What is never in these records: the private note and the signer's name of an entry
(Entry.public_dict() leaves them out), and anything about a buyback that has not
happened yet. An unsigned buyback instruction is not a public record: its minute and
its wallet are published only after the purchase (Buyback Program, section 10).

Readings flagged [A] for the accountant and the owner:

1. "Liquid treasury" (Papers P-2, section 3: TAO, US dollar stablecoins and unlocked
   alpha at its exit value) is summed over every asset account of the ledger. TAO that
   sits in a single-use buyback wallet while a tranche is under way is therefore
   counted. The rows name the account, so a reader can take it out.
2. A month's file holds the entries filed in that month. An entry is filed under the
   month of its time; a correction that carries an earlier time is filed with the
   entry before it, so that each month is one unbroken run of the hash chain.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Mapping, Optional, Sequence

from roa.common.errors import RoaError
from roa.common.money import cents_to_usd_text, to_decimal

from .buyback import WeeklyBudget, single_payment_limit_cents
from .ledger import GENESIS_HASH, TYPE_ASSET, TYPE_INCOME, Ledger
from .prices import ASSET_ALPHA, ASSET_TAO, AlphaValuation, PriceSnapshot

BASIS_PRICE = "price"
BASIS_EXIT = "exit value"
BASIS_MARK = "mark value"
LABEL_HELD = "liquid"

_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class PublicViewError(RoaError):
    """The record asked for cannot be made from the books as they are. Nothing was produced."""


# ----------------------------------------------------------------------------
# The public copy of the ledger, by month
# ----------------------------------------------------------------------------


def filing_months(ledger: Ledger) -> list:
    """The month ("YYYY-MM") each entry is filed under, in the order of the entries."""
    months, latest = [], ""
    for entry in ledger.entries:
        latest = max(latest, entry.time[:7])
        months.append(latest)
    return months


def _checked(ledger: Ledger) -> None:
    if not ledger.verify():
        raise PublicViewError("the ledger does not verify: nothing is published from it")


def ledger_month(ledger: Ledger, month: str) -> dict:
    """The public copy of one month, in the form roa.api.publish.Publisher.ledger() takes.

    'entries' are the month's entries in order, each as Entry.public_dict() plus its
    hash. 'opening_hash' is the hash of the entry before the first one (64 zeros for
    the first entry of the ledger) and 'closing_hash' the hash of the last one, so the
    months join into one chain. 'accounts' are the accounts these entries use.
    """
    if not isinstance(month, str) or not _MONTH.match(month):
        raise PublicViewError("a month is written YYYY-MM")
    _checked(ledger)
    rows = [entry for entry, filed in zip(ledger.entries, filing_months(ledger)) if filed == month]
    if not rows:
        raise PublicViewError(f"no entry is filed in {month}")
    used = sorted({posting.account for entry in rows for posting in entry.postings})
    return {
        "accounts": {name: ledger.accounts[name] for name in used},
        "entries": [dict(entry.public_dict(), hash=entry.hash) for entry in rows],
        "opening_hash": rows[0].previous_hash,
        "closing_hash": rows[-1].hash,
    }


def ledger_months(ledger: Ledger) -> dict:
    """Every month that has an entry, oldest first: {"YYYY-MM": ledger_month(...)}."""
    _checked(ledger)
    return {month: ledger_month(ledger, month) for month in sorted(set(filing_months(ledger)))}


def income_by_stream(ledger: Ledger, first_time: str, last_time: str) -> dict:
    """Income booked from first_time to last_time, both included, by income account.

    The figures are the US dollar values at which each entry was booked (valued once,
    at its own block). Accounts with no income in the period are left out.
    """
    for value in (first_time, last_time):
        if not isinstance(value, str) or not _TIME.match(value):
            raise PublicViewError("a period is given by two UTC times in the form 2026-12-01T00:00:00Z")
    if first_time > last_time:
        raise PublicViewError("the period ends before it starts")
    streams = {}
    for name in sorted(name for name, kind in ledger.accounts.items() if kind == TYPE_INCOME):
        cents = ledger.income_cents(first_time, last_time, [name])
        if cents:
            streams[name] = cents
    return streams


# ----------------------------------------------------------------------------
# The daily statement
# ----------------------------------------------------------------------------


def _holdings(ledger: Ledger, through: int) -> dict:
    """Units of each asset on each asset account after the first 'through' entries."""
    held: dict = {}
    for entry in ledger.entries[:through]:
        for posting in entry.postings:
            if posting.asset is None or ledger.accounts.get(posting.account) != TYPE_ASSET:
                continue
            key = (posting.account, posting.asset)
            held[key] = held.get(key, Decimal(0)) + to_decimal(posting.units)
    return held


def _units_text(units: Decimal) -> str:
    """Decimal text without an exponent, so that it matches the pattern of the schemas."""
    return format(units, "f")


def daily_statement(
    ledger: Ledger,
    *,
    time: str,
    block: int,
    prices: Mapping[str, PriceSnapshot],
    alpha: Optional[Mapping[str, AlphaValuation]] = None,
    week: Optional[WeeklyBudget] = None,
    income_period: Optional[Sequence[str]] = None,
    through: Optional[int] = None,
    alpha_asset: str = ASSET_ALPHA,
) -> dict:
    """Every holding of the books revalued at one moment (Papers P-3, 4.3 and section 7).

    'time' and 'block' are the daily close. 'prices' maps an asset ("TAO", a stablecoin)
    to its snapshot at the close. 'alpha' maps an account that holds the Republic's
    alpha to its valuation (roa.treasury.prices.value_alpha): liquid alpha goes into
    the statement at exit value, locked alpha at mark value with its label.
    'week' is the week's budget, once the Assembly has set it. 'income_period' is
    (first_time, last_time) for an income-by-stream section. 'through' is the number
    of the last ledger entry the statement counts (default: the newest).

    Raises PublicViewError, and produces nothing, when an asset has no price, when an
    account balance is below zero, or when an alpha valuation was made with another
    TAO price than the statement's.
    """
    if not isinstance(time, str) or not _TIME.match(time):
        raise PublicViewError("the time must be UTC in the form 2026-12-01T00:00:00Z")
    if isinstance(block, bool) or not isinstance(block, int) or block < 0:
        raise PublicViewError("the block is a whole number, zero or more")
    _checked(ledger)
    count = len(ledger.entries) if through is None else through
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= len(ledger.entries):
        raise PublicViewError("'through' is the number of an entry of this ledger")
    for entry in ledger.entries[:count]:
        if entry.time > time:
            raise PublicViewError(f"entry {entry.number} is later than the statement's time")
    for asset, snapshot in prices.items():
        if not isinstance(snapshot, PriceSnapshot) or snapshot.asset != asset:
            raise PublicViewError(f"the price given for {asset} is not a snapshot of {asset}")
    valuations = dict(alpha or {})
    tao = prices.get(ASSET_TAO)

    rows = []
    for (account, asset), units in sorted(_holdings(ledger, count).items()):
        if units == 0:
            continue
        if units < 0:
            raise PublicViewError(f"{account} holds less than zero {asset}: reconcile the books first")
        if asset == alpha_asset:
            valuation = valuations.pop(account, None)
            if not isinstance(valuation, AlphaValuation):
                raise PublicViewError(f"no valuation was given for the alpha on {account}")
            if tao is None or valuation.tao_usd != tao.price_usd:
                raise PublicViewError(f"the alpha on {account} was valued with another TAO price than the statement's")
            value = valuation.balance_sheet_cents
            row = {
                "basis": BASIS_MARK if valuation.locked else BASIS_EXIT,
                "unit_price_usd": None,
                "valuation": valuation.to_dict(),
                "locked": valuation.locked,
                "label": valuation.label,
                "flags": [] if valuation.units == units else ["valued for another number of units than the books hold"],
            }
        else:
            snapshot = prices.get(asset)
            if snapshot is None:
                raise PublicViewError(f"no price was given for {asset}: the holding cannot be valued")
            value = snapshot.value_cents(units)
            row = {
                "basis": BASIS_PRICE,
                "unit_price_usd": str(snapshot.price_usd),
                "valuation": None,
                "locked": False,
                "label": LABEL_HELD,
                "flags": list(snapshot.flags),
            }
        rows.append({"account": account, "asset": asset, "units": _units_text(units), **row,
                     "value_cents": value, "value_usd": cents_to_usd_text(value)})
    if valuations:
        raise PublicViewError(f"a valuation was given for {sorted(valuations)[0]}, which holds no alpha in the books")

    liquid = sum(row["value_cents"] for row in rows if not row["locked"])
    locked = sum(row["value_cents"] for row in rows if row["locked"])
    statement = {
        "time": time,
        "day": time[:10],
        "block": block,
        "prices": {asset: prices[asset].to_dict() for asset in sorted(prices)},
        "holdings": rows,
        "liquid_treasury_cents": liquid,
        "liquid_treasury_usd": cents_to_usd_text(liquid),
        "locked_alpha_cents": locked,
        "locked_alpha_usd": cents_to_usd_text(locked),
        "single_payment_limit_cents": single_payment_limit_cents(liquid),
        "week": None if week is None else week.to_dict(),
        "income": None,
        "ledger": {
            "entries": count,
            "head_hash": ledger.entries[count - 1].hash if count else GENESIS_HASH,
        },
    }
    if income_period is not None:
        if len(income_period) != 2:
            raise PublicViewError("an income period is (first_time, last_time)")
        first_time, last_time = income_period
        streams = income_by_stream(ledger, first_time, last_time)
        statement["income"] = {
            "first_time": first_time,
            "last_time": last_time,
            "streams": streams,
            "total_cents": sum(streams.values()),
        }
    return statement
