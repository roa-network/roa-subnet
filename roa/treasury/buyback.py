"""The 50:50 Buyback / Welfare split and the buyback instruction (docs 12, 13; plan 7.4).

This module computes and writes instructions. It never signs and never sends:
there is no key, no wallet and no chain write anywhere in it. Every key step of a
buyback (B2, B3, B5, B7, B8) is done by the Keeper on his own device.

The rule (7.4.4):

- each tranche spends at most 0.5% of the TAO in the Republic's pool at the quote;
- limit price = quoted price x 1.01; no partial fill;
- the order goes as an encrypted submission;
- the minute is drawn from a public drand value that did not exist when the rule
  was published, inside signing hours that are not published;
- a tranche that fails twice is not tried again: the week's remainder is carried over.

The split (v3.1; docs 12 s2, docs 13; CANONICAL-V31 row 14; fixed by the v3.1 fix pass,
audit T1): every unit that enters the Treasury is split at the next daily close, 50% to
the Buyback account and 50% to the Miner Welfare Fund. There is no operations half and
no spending limit on the split: it is compulsory. Of the ALPHA inflow, the Buyback half
is BURNED (CANONICAL-V3 row 15: bought or kept-for-buyback alpha is burned, NEVER locked
toward any hotkey) and the Welfare half is held; Welfare alpha is sold or converted only
for a voted Welfare spend, inside the shared monthly cap where Welfare has the first
claim (owner decision #5947 Q1). Of the inflow that is NOT ROA alpha, the Buyback half buys alpha
on the market by the tranche rule below - only once the six conditions of docs 12 s3
hold, otherwise it waits as the backlog - and the Welfare half is held.

SDK names used in the instruction, read in the installed package (bittensor
11.3.2, intents/staking.py): AddStakeLimit(hotkey_ss58, netuid, amount_tao,
limit_price_rao, allow_partial) where the limit is in rao per one alpha, and
TransferStake(dest_coldkey_ss58, hotkey_ss58, origin_netuid, dest_netuid, amount_alpha).

Readings flagged [A]: an odd cent goes to the buyback side of a
split; the limit price is rounded down to a whole rao.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Optional

from roa.common.canonical import hash_canonical, tagged_hash
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.common.money import RAO_PER_TAO, rao_to_tao_text

from .prices import ASSET_TAO, PriceSnapshot

TRANCHE_PER_MILLE_OF_POOL = 5  # 0.5%
LIMIT_TOLERANCE = Decimal("1.01")
MAX_FAILS = 2
MIN_STAKE_RAO = 2_000_000  # 0.002 TAO, the chain's smallest stake
SINGLE_PAYMENT_PER_MILLE = 5  # 0.5% of the liquid treasury
SINGLE_PAYMENT_FLOOR_CENTS = 25_000  # USD 250
MINUTE_TAG = "buyback-minute/v1"

#: The procedure of 7.4.5. "J" marks a key step: always the Keeper's own.
STEPS = (
    ("B1", "bot, read-only", "Compute the week's buyback amount in dollars from the ledger. Post it in the Gazette."),
    ("B2", "J", "Take the next account on the buyback device. Enter its address in the wallet register (the Entity's once it exists; until then the interim holder's published register)."),
    ("B3", "J", "Fund it with TAO: by withdrawal from the licensed exchange or desk to that declared address, or from the Treasury multisig when the TAO is already there."),
    ("B4", "bot, read-only", "At the drawn minute, simulate the purchase (quote-stake) and compute the limit price."),
    ("B5", "J", "Sign add_stake_limit (our netuid, the Republic's Validator hotkey, amount, limit price, no partial fill) as an encrypted submission: two approvals on the device inside 8 blocks."),
    ("B6", "bot, read-only", "Confirm inclusion. Read the alpha received and the price paid. Write the ledger entry."),
    ("B7", "J", "Send all the alpha to the Treasury wallet with transfer-stake, same hotkey. Send any TAO left back."),
    ("B8", "J, two of three", "The Treasury BURNS the alpha bought (never locks it toward any hotkey; CANONICAL-V3 row 15)."),
    ("B9", "bot", "Publish the address, the extrinsic hashes, amounts, prices and dollar values. The account number is retired."),
)
KEY_STEPS = ("B2", "B3", "B5", "B7", "B8")


class BuybackError(RoaError):
    """The budget or the instruction would break the published rule. Nothing was produced."""


def _cents(value: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BuybackError(f"{what} must be whole cents, zero or more")
    return value


# ----------------------------------------------------------------------------
# The Buyback / Welfare split (docs 12 s2; v3.1 fix pass, audit T1)
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class WeeklyBudget:
    """The week's sum of the daily 50:50 splits.

    alpha_set_aside_cents / other_set_aside_cents: the inflow split this week that arrived
    as ROA alpha / as anything else. carry_in_cents: inflow that arrived after the last
    daily close of the week before (split now). carry_out_cents: inflow not yet split
    (it arrived after this week's last daily close)."""

    week_of: str
    income_cents: int
    carry_in_cents: int
    liquid_treasury_cents: int
    alpha_set_aside_cents: int
    other_set_aside_cents: int
    alpha_to_burn_cents: int
    welfare_alpha_cents: int
    market_purchase_cents: int
    welfare_other_cents: int
    carry_out_cents: int

    @property
    def buyback_cents(self) -> int:
        """The Buyback half: alpha burned, plus TAO for market purchases (that alpha is burned too)."""
        return self.alpha_to_burn_cents + self.market_purchase_cents

    @property
    def welfare_cents(self) -> int:
        """The Welfare half: held by the Miner Welfare Fund; spent only by its own vote."""
        return self.welfare_alpha_cents + self.welfare_other_cents

    def to_dict(self) -> dict:
        return {
            "week_of": self.week_of,
            "income_cents": self.income_cents,
            "carry_in_cents": self.carry_in_cents,
            "liquid_treasury_cents": self.liquid_treasury_cents,
            "alpha_set_aside_cents": self.alpha_set_aside_cents,
            "other_set_aside_cents": self.other_set_aside_cents,
            "alpha_to_burn_cents": self.alpha_to_burn_cents,
            "welfare_alpha_cents": self.welfare_alpha_cents,
            "market_purchase_cents": self.market_purchase_cents,
            "welfare_other_cents": self.welfare_other_cents,
            "buyback_cents": self.buyback_cents,
            "welfare_cents": self.welfare_cents,
            "carry_out_cents": self.carry_out_cents,
        }


def weekly_budget(
    *,
    week_of: str,
    income_cents: int,
    carry_in_cents: int,
    liquid_treasury_cents: int,
    alpha_set_aside_cents: int,
    other_set_aside_cents: int,
) -> WeeklyBudget:
    """Split the week's inflow 50:50 between the Buyback account and the Welfare Fund.

    'alpha_set_aside_cents' is the inflow that arrived as ROA alpha; 'other_set_aside_cents'
    the inflow that is not ROA alpha. Every unit that arrived is split; nothing may be
    split that did not arrive. An odd cent goes to the Buyback side.
    """
    income = _cents(income_cents, "income")
    carry_in = _cents(carry_in_cents, "the inflow carried in")
    _cents(liquid_treasury_cents, "liquid treasury")
    alpha = _cents(alpha_set_aside_cents, "the alpha inflow")
    other = _cents(other_set_aside_cents, "the other inflow")
    if alpha + other > income + carry_in:
        raise BuybackError("the split is above the inflow: only what arrived (this week's income plus the inflow carried in) is split")
    alpha_to_burn = (alpha + 1) // 2
    market_purchase = (other + 1) // 2
    return WeeklyBudget(
        week_of=week_of,
        income_cents=income,
        carry_in_cents=carry_in,
        liquid_treasury_cents=liquid_treasury_cents,
        alpha_set_aside_cents=alpha,
        other_set_aside_cents=other,
        alpha_to_burn_cents=alpha_to_burn,
        welfare_alpha_cents=alpha - alpha_to_burn,
        market_purchase_cents=market_purchase,
        welfare_other_cents=other - market_purchase,
        carry_out_cents=income + carry_in - alpha - other,
    )


def single_payment_limit_cents(liquid_treasury_cents: int) -> int:
    """The largest single payment without a vote of its own: 0.5% of the liquid treasury,
    and at least USD 250."""
    liquid = _cents(liquid_treasury_cents, "liquid treasury")
    return max(liquid * SINGLE_PAYMENT_PER_MILLE // 1000, SINGLE_PAYMENT_FLOOR_CENTS)


# ----------------------------------------------------------------------------
# 7.4.4 The minute
# ----------------------------------------------------------------------------


def beacon_time_for(day: date) -> datetime:
    """18:00 UTC on the day before: the moment whose drand round feeds the draw."""
    return datetime.combine(day - timedelta(days=1), time(18, 0), tzinfo=timezone.utc)


def beacon_round_for(day: date) -> int:
    """The drand round of 18:00 UTC on the day before (local arithmetic of the SDK)."""
    from bittensor import timelock

    return int(timelock.round_at(beacon_time_for(day)))


def draw_minute(randomness: bytes, day: date, first_minute: int, last_minute: int) -> int:
    """The minute of the day (0 = 00:00 UTC) at which the tranche is quoted and signed.

    'randomness' is the public drand value of beacon_round_for(day). The signing
    hours first_minute..last_minute are the Keeper's and are not published.
    """
    if not isinstance(randomness, (bytes, bytearray)) or len(randomness) < 16:
        raise BuybackError("the drand value must be at least 16 bytes")
    if not 0 <= first_minute <= last_minute <= 1439:
        raise BuybackError("the signing hours must lie inside one day")
    span = last_minute - first_minute + 1
    number = int.from_bytes(tagged_hash(MINUTE_TAG, bytes(randomness), day.isoformat().encode()), "big")
    return first_minute + number % span


# ----------------------------------------------------------------------------
# 7.4.4 and 7.4.5 The tranche and its unsigned instruction
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    """What the chain's quote-stake said at the drawn minute (read-only)."""

    tao_in_rao: int
    alpha_out_rao: int
    pool_tao_rao: int
    block: int

    def __post_init__(self) -> None:
        for name in ("tao_in_rao", "alpha_out_rao", "pool_tao_rao", "block"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise BuybackError(f"{name} must be a whole number above zero")

    @property
    def price_rao_per_alpha(self) -> Decimal:
        """The quoted price: rao of TAO paid for one alpha."""
        return Decimal(self.tao_in_rao) * RAO_PER_TAO / Decimal(self.alpha_out_rao)

    def to_dict(self) -> dict:
        return {
            "tao_in_rao": self.tao_in_rao,
            "alpha_out_rao": self.alpha_out_rao,
            "pool_tao_rao": self.pool_tao_rao,
            "block": self.block,
            "price_rao_per_alpha": str(self.price_rao_per_alpha.quantize(Decimal("0.000001"))),
        }


def max_tranche_rao(pool_tao_rao: int) -> int:
    """The largest tranche: 0.5% of the TAO in the pool."""
    return pool_tao_rao * TRANCHE_PER_MILLE_OF_POOL // 1000


def budget_in_rao(budget_cents: int, tao: PriceSnapshot) -> int:
    """A dollar budget in rao of TAO at the snapshot's price, rounded down."""
    if tao.asset != ASSET_TAO:
        raise BuybackError("the budget is turned into TAO with a TAO/USD snapshot")
    tao_amount = (Decimal(_cents(budget_cents, "the budget")) / 100) / tao.price_usd
    return int((tao_amount * RAO_PER_TAO).to_integral_value(rounding=ROUND_DOWN))


def tranche_rao(budget_cents: int, tao: PriceSnapshot, pool_tao_rao: int) -> int:
    """The size of the next tranche: what is left of the budget, capped at 0.5% of the pool."""
    return min(budget_in_rao(budget_cents, tao), max_tranche_rao(pool_tao_rao))


def limit_price_rao(quote: Quote) -> int:
    """Quoted price x 1.01, in rao per one alpha, rounded down."""
    return int((quote.price_rao_per_alpha * LIMIT_TOLERANCE).to_integral_value(rounding=ROUND_DOWN))


@dataclass(frozen=True)
class BuybackInstruction:
    """One tranche, ready for the Keeper. Unsigned. It holds addresses, never keys."""

    netuid: int
    week_of: str
    tranche_number: int
    buyback_wallet: str
    treasury_wallet: str
    validator_hotkey: str
    amount_rao: int
    limit_price_rao: int
    quote: Quote
    tao_price: dict
    usd_cents: int
    remaining_cents_after: int
    drawn_minute: Optional[int] = None

    allow_partial = False
    encrypted_submission = True
    signed = False

    def add_stake_limit_args(self) -> dict:
        """Arguments of the SDK intent AddStakeLimit for step B5."""
        return {
            "hotkey_ss58": self.validator_hotkey,
            "netuid": self.netuid,
            "amount_tao": rao_to_tao_text(self.amount_rao),
            "limit_price_rao": self.limit_price_rao,
            "allow_partial": False,
        }

    def transfer_stake_args(self) -> dict:
        """Arguments of the SDK intent TransferStake for step B7: all the alpha, same hotkey."""
        return {
            "dest_coldkey_ss58": self.treasury_wallet,
            "hotkey_ss58": self.validator_hotkey,
            "origin_netuid": self.netuid,
            "dest_netuid": self.netuid,
            "amount_alpha": "all",
        }

    def to_dict(self) -> dict:
        return {
            "unsigned": True,
            "netuid": self.netuid,
            "week_of": self.week_of,
            "tranche_number": self.tranche_number,
            "buyback_wallet": self.buyback_wallet,
            "treasury_wallet": self.treasury_wallet,
            "validator_hotkey": self.validator_hotkey,
            "amount_rao": self.amount_rao,
            "amount_tao": rao_to_tao_text(self.amount_rao),
            "limit_price_rao": self.limit_price_rao,
            "allow_partial": False,
            "encrypted_submission": True,
            "quote": self.quote.to_dict(),
            "tao_price": self.tao_price,
            "usd_cents": self.usd_cents,
            "remaining_cents_after": self.remaining_cents_after,
            "drawn_minute": self.drawn_minute,
            "steps": [
                {"step": step, "who": who, "what": what, "key_step": step in KEY_STEPS}
                for step, who, what in STEPS
            ],
            "intents": {
                "B5": {"intent": "AddStakeLimit", "signer": "the buyback wallet (coldkey)",
                       "args": self.add_stake_limit_args()},
                "B7": {"intent": "TransferStake", "signer": "the buyback wallet (coldkey)",
                       "args": self.transfer_stake_args()},
            },
        }

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())


def buyback_instruction(
    *,
    netuid: int,
    week_of: str,
    tranche_number: int,
    remaining_budget_cents: int,
    tao: PriceSnapshot,
    quote: Quote,
    buyback_wallet: str,
    treasury_wallet: str,
    validator_hotkey: str,
    failures_this_week: int = 0,
    drawn_minute: Optional[int] = None,
) -> BuybackInstruction:
    """Write the unsigned instruction for one tranche, or raise BuybackError.

    'quote' must be the chain's quote for exactly the tranche this function works
    out; if it is for another amount the instruction is refused, so that the limit
    price always belongs to the amount.
    """
    for name, address in (("buyback wallet", buyback_wallet), ("Treasury wallet", treasury_wallet),
                          ("validator hotkey", validator_hotkey)):
        if not is_valid_ss58(address):
            raise BuybackError(f"the {name} is not a valid address")
    if len({buyback_wallet, treasury_wallet, validator_hotkey}) != 3:
        raise BuybackError(
            "the buyback wallet, the Treasury wallet and the validator hotkey are three different addresses"
        )
    if failures_this_week >= MAX_FAILS:
        raise BuybackError(
            "the tranche failed twice this week: the remainder is carried over to next week"
        )
    if tranche_number < 1:
        raise BuybackError("tranches are numbered from 1")
    amount = tranche_rao(remaining_budget_cents, tao, quote.pool_tao_rao)
    if amount < MIN_STAKE_RAO:
        raise BuybackError(
            "the tranche is below the chain's smallest stake of 0.002 TAO: the remainder is carried over"
        )
    if quote.tao_in_rao != amount:
        raise BuybackError(
            f"the quote is for {quote.tao_in_rao} rao and the tranche is {amount} rao: quote again"
        )
    spent_cents = tao.value_cents(Decimal(amount) / RAO_PER_TAO)
    return BuybackInstruction(
        netuid=netuid,
        week_of=week_of,
        tranche_number=tranche_number,
        buyback_wallet=buyback_wallet,
        treasury_wallet=treasury_wallet,
        validator_hotkey=validator_hotkey,
        amount_rao=amount,
        limit_price_rao=limit_price_rao(quote),
        quote=quote,
        tao_price=tao.to_dict(),
        usd_cents=spent_cents,
        remaining_cents_after=max(remaining_budget_cents - spent_cents, 0),
        drawn_minute=drawn_minute,
    )


def fill_within_limit(instruction: BuybackInstruction, tao_paid_rao: int, alpha_received_rao: int) -> bool:
    """Step B6: was the fill inside the instruction? (the amount, and the price at or under the limit)"""
    if tao_paid_rao <= 0 or alpha_received_rao <= 0 or tao_paid_rao > instruction.amount_rao:
        return False
    paid_price = Decimal(tao_paid_rao) * RAO_PER_TAO / Decimal(alpha_received_rao)
    return paid_price <= instruction.limit_price_rao
