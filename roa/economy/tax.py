"""Compulsory tax and Treasury accounting.

Two taxes, both taken before the taxed party is paid, so neither can be dodged by
simply not paying:

    job tax        a share of every settled job, withheld from the job's escrow lock at
                   settlement (roa.economy.escrow). Seeded jobs are Treasury money and
                   are not taxed.
    emission tax   a share of the miner row, withheld at source: the one validator's
                   weights give it to the Treasury UID (roa.economy.contribution). It
                   needs a Treasury UID whose coldkey is NOT the subnet owner's coldkey;
                   without one the emission tax is zero and the evidence says so.

The Treasury holds two things: the subnet's own alpha (the Treasury allocation on
credited emission, and owner alpha passed to it as a published mission transfer), and
TAO (Treasury fees). Anything else that arrives - another
subnet's alpha, a stablecoin - is queued for conversion to TAO. The queue is a list of
UNSIGNED instructions; the people who hold the Treasury keys sign, and the swap is
entered here after it is seen on chain.

The statement shows US dollars only as a display. Income is valued at the quote of the
moment it was booked; holdings are valued at the quote of the statement's moment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from roa.common.canonical import hash_canonical
from roa.economy import assets as A
from roa.economy import escrow as E
from roa.economy.oracle import Quote, usd_text
from roa.economy.params import BP, EconomyParams

STATEMENT_SCHEMA = "roa.treasury-statement/1"

INCOME_JOB_TAX = "job-tax"
INCOME_PENALTIES = "penalties"
SPEND_SEED_JOBS = "seeded-jobs"


def job_tax_usd_micro(gross_usd_micro: int, params: EconomyParams) -> int:
    """The job tax on a gross amount in micro-dollars, rounded half up (for display)."""
    return (2 * gross_usd_micro * params.job_tax_bp + BP) // (2 * BP)


@dataclass(frozen=True)
class TreasuryBook:
    """A reader of the Treasury's side of the escrow ledger. It writes nothing."""

    ledger: E.EscrowLedger
    own_netuid: int
    clock: Callable[[], str]

    # ------------------------------------------------------------------ income and spending

    def _in_period(self, entry: E.Entry, start_utc: str, end_utc: str) -> bool:
        return start_utc <= entry.time < end_utc

    def income(self, start_utc: str, end_utc: str) -> dict[str, Any]:
        """Income by source for entries with start <= time < end, at booking-time quotes."""
        by_source: dict[str, int] = {}
        units: dict[str, dict[str, int]] = {}
        unpriced = 0

        def add(source: str, asset: str, amount: int, usd: int | None) -> None:
            nonlocal unpriced
            units.setdefault(source, {})
            units[source][asset] = units[source].get(asset, 0) + amount
            if usd is None:
                unpriced += 1
            else:
                by_source[source] = by_source.get(source, 0) + usd

        for entry in self.ledger.entries:
            if not self._in_period(entry, start_utc, end_utc):
                continue
            if entry.kind == E.KIND_SETTLE and entry.ref.get("tax_units", 0) > 0:
                quote = Quote.from_dict(entry.quotes[0])
                tax = entry.ref["tax_units"]
                add(INCOME_JOB_TAX, quote.asset, tax, quote.value_usd_micro(tax))
            elif entry.kind == E.KIND_BOND_SLASH:
                move = next(move for move in entry.moves if move.account == E.TREASURY_PENALTIES)
                add(INCOME_PENALTIES, move.asset, move.units, entry.usd_micro)
            elif entry.kind == E.KIND_DEPOSIT and "source" in entry.ref:
                move = next(move for move in entry.moves if move.account != E.WORLD)
                add(entry.ref["source"], move.asset, move.units, entry.usd_micro)
        return {
            "usd_micro": dict(sorted(by_source.items())),
            "units": {source: dict(sorted(held.items())) for source, held in sorted(units.items())},
            "total_usd_micro": sum(by_source.values()),
            "unpriced_entries": unpriced,
        }

    def spending(self, start_utc: str, end_utc: str) -> dict[str, Any]:
        """Spending by category for entries with start <= time < end, at booking-time quotes."""
        by_category: dict[str, int] = {}
        unpriced = 0
        for entry in self.ledger.entries:
            if not self._in_period(entry, start_utc, end_utc):
                continue
            if entry.kind == E.KIND_SETTLE and entry.ref.get("payer") == E.TREASURY_SEED:
                quote = Quote.from_dict(entry.quotes[0])
                paid = entry.ref["gross_units"] - entry.ref["tax_units"]
                by_category[SPEND_SEED_JOBS] = by_category.get(SPEND_SEED_JOBS, 0) + quote.value_usd_micro(paid)
            elif entry.kind == E.KIND_SPEND:
                if entry.usd_micro is None:
                    unpriced += 1
                else:
                    category = entry.ref["category"]
                    by_category[category] = by_category.get(category, 0) + entry.usd_micro
        return {
            "usd_micro": dict(sorted(by_category.items())),
            "total_usd_micro": sum(by_category.values()),
            "unpriced_entries": unpriced,
        }

    def conversions(self, start_utc: str, end_utc: str) -> dict[str, Any]:
        """Swaps booked in the period, with the dollar value lost or gained in them."""
        count = 0
        before = after = 0
        for entry in self.ledger.entries:
            if entry.kind != E.KIND_CONVERT or not self._in_period(entry, start_utc, end_utc):
                continue
            count += 1
            before += entry.ref.get("value_before_usd_micro", 0)
            after += entry.ref.get("value_after_usd_micro", 0)
        return {"count": count, "value_before_usd_micro": before, "value_after_usd_micro": after, "slippage_usd_micro": before - after}

    # ------------------------------------------------------------------ holdings and the queue

    def keeps(self, asset: str) -> bool:
        """Whether the Treasury keeps this asset as it is: TAO and the subnet's own alpha."""
        return asset == A.TAO or asset == A.alpha(self.own_netuid)

    def conversion_queue(self) -> list[dict[str, Any]]:
        """UNSIGNED instructions to turn every other holding into TAO. Signing is done elsewhere."""
        queue = []
        for account in E.TREASURY_ACCOUNTS:
            if account == E.TREASURY_MISSION:
                continue  # never converted by this queue: owner emission is sold or converted only by the mission book's published rules (A3 as corrected 2026-11-13)
            for asset, units in self.ledger.holdings(account).items():
                if not self.keeps(asset) and units > 0:
                    queue.append(
                        {
                            "instruction": "convert-to-TAO",
                            "account": account,
                            "asset": asset,
                            "units": units,
                            "amount": A.format_units(units, asset),
                            "signed": False,
                        }
                    )
        return queue

    # ------------------------------------------------------------------ the statement

    def statement(self, period: str, start_utc: str, end_utc: str) -> dict[str, Any]:
        """The Treasury's statement for a period: income, spending, swaps, holdings now."""
        income = self.income(start_utc, end_utc)
        spending = self.spending(start_utc, end_utc)
        holdings = self.ledger.statement(prefix="treasury:")
        body = {
            "schema": STATEMENT_SCHEMA,
            "period": period,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "made_utc": self.clock(),
            "display_currency": "USD",
            "income": income,
            "spending": spending,
            "net_usd_micro": income["total_usd_micro"] - spending["total_usd_micro"],
            "conversions": self.conversions(start_utc, end_utc),
            "holdings": holdings,
            "conversion_queue": self.conversion_queue(),
            "ledger_head": self.ledger.head_hash(),
        }
        body["sha256"] = hash_canonical(body)
        return body


def statement_text(statement: dict[str, Any]) -> str:
    """The statement in plain lines, dollars with two decimals."""
    lines = [f"Treasury statement {statement['period']} (US dollars; holdings at today's quotes)"]
    lines.append("Income")
    for source, value in statement["income"]["usd_micro"].items():
        lines.append(f"  {source:<22} {usd_text(value):>14}")
    lines.append(f"  {'total':<22} {usd_text(statement['income']['total_usd_micro']):>14}")
    lines.append("Spending")
    for category, value in statement["spending"]["usd_micro"].items():
        lines.append(f"  {category:<22} {usd_text(value):>14}")
    lines.append(f"  {'total':<22} {usd_text(statement['spending']['total_usd_micro']):>14}")
    lines.append(f"Net {usd_text(statement['net_usd_micro'])}")
    lines.append("Holdings")
    for line in statement["holdings"]["lines"]:
        lines.append(f"  {line['account']:<20} {line['amount']:>24} {line['asset']:<12} {line['usd']:>14}")
    lines.append(f"  total {statement['holdings']['total_usd']}")
    if statement["holdings"]["unpriced_assets"]:
        lines.append("  unpriced: " + ", ".join(statement["holdings"]["unpriced_assets"]))
    if statement["conversion_queue"]:
        lines.append(f"To convert to TAO: {len(statement['conversion_queue'])} holding(s) (unsigned instructions)")
    return "\n".join(lines)
