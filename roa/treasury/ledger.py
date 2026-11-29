"""The US dollar ledger (Treasury plan 7.1.1; Papers, P-3).

Rules built in:

- US dollars. Amounts are whole cents. Unit prices have 6 decimals.
- Double entry: every entry has two or more postings, and its debits equal its
  credits to the cent. A debit is a positive number of cents, a credit negative.
- Every entry carries what the plan lists: UTC time, block number and block hash,
  extrinsic hash, wallet role and address, asset, amount, the price readings, the
  US dollar value, a category, the vote or rule that allowed it, who signed, a note.
- A movement is valued once, at its finalised block, and never revalued. Holdings
  are revalued daily in a separate snapshot, outside this ledger.
- Nothing is ever deleted or changed. A correction is a new entry that reverses
  the old one and gives the reason.
- Entries are chained by hash: each entry holds the hash of the one before it, so
  an entry that was changed afterwards is detected by anyone.
- The public copy carries no personal data: the private note and the signer's
  name stay out; the signer's role stays in.

Units. Postings on asset accounts also carry the asset and the units moved, so
that the ledger gives the holdings in units next to the dollar flows.

Open point for the accountant, flagged [A]: because every movement is valued at
its own block, the dollar balance of an asset account is the sum of the flows at
their historical values. It is not the value of the holding (that is the daily
snapshot), and price differences realised when an asset leaves are not booked
here. The rule for them is the accountant's.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence

from roa.common.canonical import hash_canonical
from roa.common.errors import RoaError
from roa.common.money import Number, cents_to_usd_text, to_decimal

from .prices import PriceSnapshot

TYPE_ASSET = "asset"
TYPE_LIABILITY = "liability"
TYPE_EQUITY = "equity"
TYPE_INCOME = "income"
TYPE_EXPENSE = "expense"
ACCOUNT_TYPES = (TYPE_ASSET, TYPE_LIABILITY, TYPE_EQUITY, TYPE_INCOME, TYPE_EXPENSE)

#: The chart of accounts at launch. The Assembly's budget may add accounts.
DEFAULT_ACCOUNTS = {
    "assets:treasury:tao": TYPE_ASSET,
    "assets:treasury:alpha-liquid": TYPE_ASSET,
    "assets:treasury:alpha-locked": TYPE_ASSET,
    "assets:treasury:stable": TYPE_ASSET,
    "assets:buyback:tao": TYPE_ASSET,
    "assets:buyback:alpha": TYPE_ASSET,
    # v3.1 (A3 as corrected 2026-11-13): owner emission lands here only; never sold for personal gain, sold or converted only by the mission book's published rules
    "assets:mission:alpha": TYPE_ASSET,
    "liabilities:operator-repayment": TYPE_LIABILITY,
    "equity:opening": TYPE_EQUITY,
    "income:owner-emission": TYPE_INCOME,
    "income:tithe": TYPE_INCOME,
    "income:revenue": TYPE_INCOME,
    "income:operator-repayment": TYPE_INCOME,
    "income:gifts": TYPE_INCOME,
    "expenses:operations": TYPE_EXPENSE,
    "expenses:services-other-subnets": TYPE_EXPENSE,
    "expenses:awards": TYPE_EXPENSE,
    "expenses:fees": TYPE_EXPENSE,
}

GENESIS_HASH = "0" * 64
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


MISSION_ACCOUNT = "assets:mission:alpha"
OWNER_EMISSION_INCOME = "income:owner-emission"


def _check_mission_rule(accounts: dict, postings: tuple, corrects: object) -> None:
    """owner decision 2026-11-13 (A3, owner correction 2026-11-13): owner emission is never sold for personal gain; mission
    conversions (purpose code + monthly cap) are recorded by roa/economy/mission.py, not by this book.

    - owner-emission income is recorded into the mission account and nowhere else;
    - nothing leaves the mission account into another asset account (no swap, no move
      to a Treasury account where it could be swapped); it leaves only as an expense;
    - the mission account receives owner emission only (a correction may reverse).
    """
    names = {posting.account for posting in postings}
    if OWNER_EMISSION_INCOME in names and not names <= {OWNER_EMISSION_INCOME, MISSION_ACCOUNT}:
        raise LedgerError("owner emission is recorded into assets:mission:alpha only")
    if MISSION_ACCOUNT not in names:
        return
    outgoing = any(p.account == MISSION_ACCOUNT and p.cents < 0 for p in postings)
    other_assets = any(accounts.get(p.account) == TYPE_ASSET and p.account != MISSION_ACCOUNT for p in postings)
    if outgoing and other_assets:
        raise LedgerError("owner emission is never sold, swapped or moved into another asset account here; mission conversions are recorded by the mission budget (purpose code + monthly cap, A3)")
    incoming = any(p.account == MISSION_ACCOUNT and p.cents > 0 for p in postings)
    if incoming and OWNER_EMISSION_INCOME not in names and corrects is None:
        raise LedgerError("the mission account receives owner emission only")


class LedgerError(RoaError):
    """An entry breaks a rule of the ledger. Nothing was written."""


@dataclass(frozen=True)
class Posting:
    account: str
    cents: int
    asset: Optional[str] = None
    units: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.cents, bool) or not isinstance(self.cents, int):
            raise LedgerError("a posting is in whole cents")
        if self.cents == 0 and self.units is None:
            raise LedgerError("a posting of zero cents with no units says nothing")
        if (self.asset is None) != (self.units is None):
            raise LedgerError("a posting names an asset and its units together, or neither")
        if self.units is not None:
            try:
                to_decimal(self.units)
            except (TypeError, ValueError) as exc:
                raise LedgerError(f"units must be decimal text: {exc}") from None

    def to_dict(self) -> dict:
        return {"account": self.account, "cents": self.cents, "asset": self.asset,
                "units": self.units}


@dataclass(frozen=True)
class Entry:
    number: int
    time: str
    block: Optional[int]
    block_hash: Optional[str]
    extrinsic_hash: Optional[str]
    wallet_role: str
    wallet_address: Optional[str]
    asset: str
    amount: str
    price: Optional[dict]
    usd_cents: int
    category: str
    authority: str
    signer_role: str
    note: str
    postings: tuple
    previous_hash: str
    corrects: Optional[int] = None
    #: Kept in the Entity's own copy only. Never in the public copy.
    private_note: str = ""
    signer_name: str = ""

    def public_dict(self) -> dict:
        """The entry as published: no private note, no personal name."""
        return {
            "number": self.number,
            "time": self.time,
            "block": self.block,
            "block_hash": self.block_hash,
            "extrinsic_hash": self.extrinsic_hash,
            "wallet_role": self.wallet_role,
            "wallet_address": self.wallet_address,
            "asset": self.asset,
            "amount": self.amount,
            "price": self.price,
            "usd_cents": self.usd_cents,
            "usd": cents_to_usd_text(self.usd_cents),
            "category": self.category,
            "authority": self.authority,
            "signer_role": self.signer_role,
            "note": self.note,
            "postings": [posting.to_dict() for posting in self.postings],
            "previous_hash": self.previous_hash,
            "corrects": self.corrects,
        }

    @property
    def hash(self) -> str:
        """Hash of the public form. The chain of hashes can be checked from the public copy."""
        return hash_canonical(self.public_dict())

    def to_dict(self) -> dict:
        """The Entity's own copy: the public form plus the private fields and the hash."""
        document = self.public_dict()
        document.update({"private_note": self.private_note, "signer_name": self.signer_name,
                         "hash": self.hash})
        return document


@dataclass
class Ledger:
    accounts: dict = field(default_factory=lambda: dict(DEFAULT_ACCOUNTS))
    entries: list = field(default_factory=list)

    # -- writing --------------------------------------------------------------

    def add_account(self, name: str, kind: str) -> None:
        if kind not in ACCOUNT_TYPES:
            raise LedgerError(f"unknown kind of account {kind!r}")
        if name in self.accounts:
            raise LedgerError(f"account {name!r} exists already")
        self.accounts[name] = kind

    def post(
        self,
        *,
        time: str,
        postings: Sequence[Posting],
        asset: str,
        amount: Number,
        category: str,
        authority: str,
        signer_role: str,
        wallet_role: str,
        note: str = "",
        block: Optional[int] = None,
        block_hash: Optional[str] = None,
        extrinsic_hash: Optional[str] = None,
        wallet_address: Optional[str] = None,
        price: Optional[PriceSnapshot] = None,
        corrects: Optional[int] = None,
        private_note: str = "",
        signer_name: str = "",
    ) -> Entry:
        """Add one entry. Raises LedgerError, and writes nothing, if a rule is broken."""
        postings = tuple(postings)
        if len(postings) < 2:
            raise LedgerError("an entry has at least two postings")
        for posting in postings:
            if posting.account not in self.accounts:
                raise LedgerError(f"unknown account {posting.account!r}")
            is_asset = self.accounts[posting.account] == TYPE_ASSET
            if posting.units is not None and not is_asset:
                raise LedgerError("only postings on asset accounts carry units")
        total = sum(posting.cents for posting in postings)
        if total != 0:
            raise LedgerError(
                f"debits and credits differ by {cents_to_usd_text(total)} US dollars"
            )
        _check_mission_rule(self.accounts, postings, corrects)
        if not _TIME_RE.match(time):
            raise LedgerError("the time must be UTC in the form 2026-12-01T09:30:00Z")
        if self.entries and time < self.entries[-1].time and corrects is None:
            raise LedgerError("entries are written in the order of time")
        for name, value in (("category", category), ("authority", authority),
                            ("signer_role", signer_role), ("wallet_role", wallet_role),
                            ("asset", asset)):
            if not isinstance(value, str) or not value.strip():
                raise LedgerError(f"an entry needs its {name}: nothing moves without one")
        if corrects is not None and not 1 <= corrects <= len(self.entries):
            raise LedgerError("the entry to correct does not exist")
        entry = Entry(
            number=len(self.entries) + 1,
            time=time,
            block=block,
            block_hash=block_hash,
            extrinsic_hash=extrinsic_hash,
            wallet_role=wallet_role,
            wallet_address=wallet_address,
            asset=asset,
            amount=str(to_decimal(amount)),
            price=None if price is None else price.to_dict(),
            usd_cents=sum(posting.cents for posting in postings if posting.cents > 0),
            category=category,
            authority=authority,
            signer_role=signer_role,
            note=note,
            postings=postings,
            previous_hash=self.entries[-1].hash if self.entries else GENESIS_HASH,
            corrects=corrects,
            private_note=private_note,
            signer_name=signer_name,
        )
        self.entries.append(entry)
        return entry

    def reverse(self, number: int, *, time: str, reason: str, authority: str,
                signer_role: str) -> Entry:
        """Correct an entry by reversing it. The old entry stays; the reason is recorded."""
        if not 1 <= number <= len(self.entries):
            raise LedgerError("the entry to correct does not exist")
        if not reason.strip():
            raise LedgerError("a correction gives its reason")
        if any(entry.corrects == number for entry in self.entries):
            raise LedgerError(f"entry {number} was corrected already")
        old = self.entries[number - 1]
        if old.corrects is not None:
            raise LedgerError("a correcting entry is not reversed: write a new entry")
        mirrored = tuple(
            Posting(
                account=posting.account,
                cents=-posting.cents,
                asset=posting.asset,
                units=None if posting.units is None else str(-to_decimal(posting.units)),
            )
            for posting in old.postings
        )
        return self.post(
            time=time,
            postings=mirrored,
            asset=old.asset,
            amount=old.amount,
            category=old.category,
            authority=authority,
            signer_role=signer_role,
            wallet_role=old.wallet_role,
            wallet_address=old.wallet_address,
            note=f"correction of entry {number}: {reason}",
            block=old.block,
            block_hash=old.block_hash,
            extrinsic_hash=old.extrinsic_hash,
            corrects=number,
        )

    # -- reading --------------------------------------------------------------

    def balance(self, account: str) -> int:
        """Dollar balance of an account in cents (debits minus credits)."""
        if account not in self.accounts:
            raise LedgerError(f"unknown account {account!r}")
        return sum(
            posting.cents
            for entry in self.entries
            for posting in entry.postings
            if posting.account == account
        )

    def units(self, account: str, asset: str) -> Decimal:
        """Holding of one asset on one account, in units."""
        if account not in self.accounts:
            raise LedgerError(f"unknown account {account!r}")
        total = Decimal(0)
        for entry in self.entries:
            for posting in entry.postings:
                if posting.account == account and posting.asset == asset:
                    total += to_decimal(posting.units)
        return total

    def trial_balance(self) -> dict:
        """Every account with a balance. The balances add up to zero."""
        balances = {name: self.balance(name) for name in sorted(self.accounts)}
        return {name: cents for name, cents in balances.items() if cents != 0}

    def total_by_type(self, kind: str) -> int:
        return sum(self.balance(name) for name, value in self.accounts.items() if value == kind)

    def income_cents(self, first_time: str, last_time: str, accounts: Optional[Sequence[str]] = None) -> int:
        """Income booked from first_time to last_time, both included, as a positive number."""
        names = set(accounts) if accounts is not None else {
            name for name, kind in self.accounts.items() if kind == TYPE_INCOME
        }
        total = 0
        for entry in self.entries:
            if first_time <= entry.time <= last_time:
                total += sum(-p.cents for p in entry.postings if p.account in names)
        return total

    def verify(self) -> bool:
        """True when the numbering, the hash chain and every entry's balance hold."""
        previous = GENESIS_HASH
        for index, entry in enumerate(self.entries):
            if entry.number != index + 1 or entry.previous_hash != previous:
                return False
            if sum(posting.cents for posting in entry.postings) != 0:
                return False
            if any(posting.account not in self.accounts for posting in entry.postings):
                return False
            previous = entry.hash
        return True

    def head_hash(self) -> str:
        return self.entries[-1].hash if self.entries else GENESIS_HASH

    # -- output ---------------------------------------------------------------

    def public_copy(self) -> dict:
        """The ledger as published. No private note and no personal name."""
        return {
            "accounts": dict(sorted(self.accounts.items())),
            "entries": [dict(entry.public_dict(), hash=entry.hash) for entry in self.entries],
            "head_hash": self.head_hash(),
        }

    def to_dict(self) -> dict:
        return {
            "accounts": dict(sorted(self.accounts.items())),
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Ledger":
        ledger = cls(accounts=dict(data["accounts"]))
        for row in data["entries"]:
            fields = {key: value for key, value in row.items() if key not in ("hash", "usd")}
            fields["postings"] = tuple(Posting(**posting) for posting in row["postings"])
            entry = Entry(**fields)
            if "hash" in row and row["hash"] != entry.hash:
                raise LedgerError(f"entry {entry.number} does not match its recorded hash")
            ledger.entries.append(entry)
        if not ledger.verify():
            raise LedgerError("the ledger file does not verify: an entry was changed")
        return ledger

    def save(self, path: str) -> None:
        text = json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        temporary = path + ".tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)

    @classmethod
    def load(cls, path: str) -> "Ledger":
        with open(path, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


# ----------------------------------------------------------------------------
# The common movements
# ----------------------------------------------------------------------------


def record_income(
    ledger: Ledger,
    *,
    time: str,
    asset_account: str,
    income_account: str,
    asset: str,
    units: Number,
    price: PriceSnapshot,
    authority: str,
    signer_role: str,
    wallet_role: str,
    **details: Any,
) -> Entry:
    """Money in: the asset account is debited and the income account credited, at the
    dollar value of the units at this block."""
    amount = to_decimal(units)
    if amount <= 0:
        raise LedgerError("income is a positive amount")
    cents = price.value_cents(amount)
    return ledger.post(
        time=time,
        postings=(
            Posting(asset_account, cents, asset, str(amount)),
            Posting(income_account, -cents),
        ),
        asset=asset,
        amount=amount,
        price=price,
        category=details.pop("category", "income"),
        authority=authority,
        signer_role=signer_role,
        wallet_role=wallet_role,
        **details,
    )


def record_payment(
    ledger: Ledger,
    *,
    time: str,
    asset_account: str,
    expense_account: str,
    asset: str,
    units: Number,
    price: PriceSnapshot,
    authority: str,
    signer_role: str,
    wallet_role: str,
    **details: Any,
) -> Entry:
    """Money out: the expense account is debited and the asset account credited.
    Refused when the coin's price snapshot says that payments in it have stopped,
    and when the account does not hold the units."""
    amount = to_decimal(units)
    if amount <= 0:
        raise LedgerError("a payment is a positive amount")
    if price.payments_stop:
        raise LedgerError("payments in this coin have stopped: it is outside its band")
    if ledger.units(asset_account, asset) < amount:
        raise LedgerError("the account does not hold that many units")
    cents = price.value_cents(amount)
    return ledger.post(
        time=time,
        postings=(
            Posting(expense_account, cents),
            Posting(asset_account, -cents, asset, str(-amount)),
        ),
        asset=asset,
        amount=amount,
        price=price,
        category=details.pop("category", "payment"),
        authority=authority,
        signer_role=signer_role,
        wallet_role=wallet_role,
        **details,
    )


def record_transfer(
    ledger: Ledger,
    *,
    time: str,
    from_account: str,
    to_account: str,
    asset: str,
    units: Number,
    price: PriceSnapshot,
    authority: str,
    signer_role: str,
    wallet_role: str,
    **details: Any,
) -> Entry:
    """The same asset moves between two of the Entity's own accounts."""
    amount = to_decimal(units)
    if amount <= 0:
        raise LedgerError("a transfer is a positive amount")
    if ledger.units(from_account, asset) < amount:
        raise LedgerError("the account does not hold that many units")
    cents = price.value_cents(amount)
    return ledger.post(
        time=time,
        postings=(
            Posting(to_account, cents, asset, str(amount)),
            Posting(from_account, -cents, asset, str(-amount)),
        ),
        asset=asset,
        amount=amount,
        price=price,
        category=details.pop("category", "transfer"),
        authority=authority,
        signer_role=signer_role,
        wallet_role=wallet_role,
        **details,
    )


def record_swap(
    ledger: Ledger,
    *,
    time: str,
    pay_account: str,
    pay_asset: str,
    pay_units: Number,
    receive_account: str,
    receive_asset: str,
    receive_units: Number,
    price: PriceSnapshot,
    authority: str,
    signer_role: str,
    wallet_role: str,
    fee_cents: int = 0,
    fee_account: str = "expenses:fees",
    **details: Any,
) -> Entry:
    """One asset is paid and another received (a buyback: TAO paid, alpha received).

    The dollar value is that of what was paid, at this block. A fee, if any, is part
    of what was paid and is shown as an expense.
    """
    paid = to_decimal(pay_units)
    received = to_decimal(receive_units)
    if paid <= 0 or received <= 0:
        raise LedgerError("a swap pays and receives positive amounts")
    if ledger.units(pay_account, pay_asset) < paid:
        raise LedgerError("the account does not hold that many units")
    cents = price.value_cents(paid)
    if isinstance(fee_cents, bool) or not isinstance(fee_cents, int) or not 0 <= fee_cents <= cents:
        raise LedgerError("the fee is between zero and the amount paid, in whole cents")
    postings = [
        Posting(receive_account, cents - fee_cents, receive_asset, str(received)),
        Posting(pay_account, -cents, pay_asset, str(-paid)),
    ]
    if fee_cents:
        postings.append(Posting(fee_account, fee_cents))
    return ledger.post(
        time=time,
        postings=postings,
        asset=pay_asset,
        amount=paid,
        price=price,
        category=details.pop("category", "swap"),
        authority=authority,
        signer_role=signer_role,
        wallet_role=wallet_role,
        **details,
    )
