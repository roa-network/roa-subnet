"""The weekly jobs (BUILD-NOTES items 5 and 6): burn reconciliation and the vector step.

1. burn_week - read the week's published evidence files, take each day's burned share of
   the miner row, multiply by that day's miner emission, and compare with what the chain
   shows as burned (Option B: the MinerBurned counter for the owner-coldkey burn UID;
   Option A: the Reserve UIDs' burn receipts). In pre-validation burn-all mode every day's
   burned share is 1, so the week's whole miner emission must show as burned.
2. split_step - the weekly step rule of the emission vector: last week's earned share of
   ALL emission (the share of the miner row paid for earned work, times the miner part in
   force; v3.1 fix pass, audits C3 and EC-2) and the daily root baselines give the next
   vector (economy/split.py step_vector). The job prints the one sudo call; the owner
   signs it (never an agent); the chain allows one change per 50,400 blocks.
3. check_burn_uid - at registration: the burn UID must exist, be owned by the subnet
   owner's coldkey (Option B) and be one of the owner's immune UIDs, so pruning can never
   take it and a stranger can never hold it.

Each job reads only published files and chain readings given to it; each refuses a file
that does not rebuild (economy/pipeline.py rebuild).
"""

from __future__ import annotations

import datetime as _dt
from fractions import Fraction
from typing import Any, Mapping, Sequence

from roa.common.errors import RoaError
from roa.economy import burn as B
from roa.economy import pipeline as PL
from roa.economy import split as SP
from roa.economy import validation_start as VS

STEP_SCHEMA = "roa.split-step/1"
FULL_ROW_PRICE_SCHEMA = "roa.full-row-price/1"
BURN_UID_SCHEMA = "roa.burn-uid-check/1"


class WeeklyError(RoaError):
    """A weekly job cannot run on what it was given."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise WeeklyError(message)


def _week_days(week_of: str) -> list[str]:
    try:
        start = _dt.date.fromisoformat(week_of)
    except (TypeError, ValueError):
        raise WeeklyError("week_of is a day written YYYY-MM-DD") from None
    return [(start + _dt.timedelta(days=offset)).isoformat() for offset in range(7)]


def _checked(evidence_files: Sequence[Mapping[str, Any]], week_of: str,
             legacy_before_day: str | None = None, clerk_ss58: str | None = None,
             vetted_rule_approved: bool = False, rebuild_kwargs: Mapping[str, Any] | None = None) -> list[Mapping[str, Any]]:
    """FIX ROUND 2: every file goes through pipeline.rebuild, so through invariant.epoch_gate:
    an earned day whose parameters break the 0.85 budget is never used. legacy_before_day is
    the network's cut-over day (network file); without it an earned day published under the
    old floor rule is refused. FIX ROUND 5 (F4): vetted_rule_approved is the network file's switch
    (#9370); a file that states the approval itself is refused without it.
    Rail F build: rebuild_kwargs (network, treasury_fee_address, fee_source from the reader's own
    network file and chain) go to every rebuild, so a week with credited Rail F fee rows is checked
    in full; without them such a file is refused (fail closed)."""
    days = set(_week_days(week_of))
    kept = []
    # Rail F FIX-2 (RF-06): one fee transfer credits one job across ALL the files given, and each
    # file is rebuilt knowing the transfers credited on earlier days
    try:
        ordered = sorted(evidence_files, key=lambda item: str(item["day"]))
        PL._check_fee_tx_reuse(ordered)
    except Exception as exc:
        raise WeeklyError(f"the evidence files do not hold together: {exc}") from None
    earlier_of = {id(item): PL.prior_fee_txs(ordered[:index]) for index, item in enumerate(ordered)}
    for evidence in evidence_files:
        try:
            PL.rebuild(evidence, clerk_ss58=clerk_ss58, legacy_before_day=legacy_before_day,
                       vetted_rule_approved=vetted_rule_approved, prior_fee_txs=earlier_of.get(id(evidence)),
                       **dict(rebuild_kwargs or {}))
        except Exception as exc:  # a file that does not rebuild is never used
            raise WeeklyError(f"an evidence file does not rebuild: {exc}") from None
        if evidence["day"] in days:
            kept.append(evidence)
    _need(len({item["day"] for item in kept}) == len(kept), "two evidence files for one day")
    _need(bool(kept), "no evidence file of that week")
    return sorted(kept, key=lambda item: item["day"])


def burn_week(
    evidence_files: Sequence[Mapping[str, Any]],
    miner_emission_units: Mapping[str, int],
    chain_burned_units: int,
    option: str,
    week_of: str,
    tolerance_bp: int = B.DEFAULT_TOLERANCE_BP,
    legacy_before_day: str | None = None,
    clerk_ss58: str | None = None,
    vetted_rule_approved: bool = False,
    rebuild_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The weekly MinerBurned reconciliation, from published evidence and chain readings."""
    lines = []
    checked = _checked(evidence_files, week_of, legacy_before_day, clerk_ss58, vetted_rule_approved, rebuild_kwargs)
    for evidence in checked:
        day = evidence["day"]
        _need(day in miner_emission_units, f"no miner emission reading for {day}")
        lines.append(
            B.BurnLine(
                day=day,
                miner_emission_units=miner_emission_units[day],
                burned_share=Fraction(evidence["outputs"]["burned"]),
                evidence_sha256=PL.hash_canonical(dict(evidence)),
            )
        )
    report = B.weekly_reconciliation(lines, chain_burned_units, option, week_of, tolerance_bp)
    modes = sorted({evidence["outputs"].get("mode", VS.MODE_EARNED) for evidence in checked})
    report["modes"] = modes
    return report


def earned_share_of(evidence: Mapping[str, Any]) -> Fraction:
    """The share of one day's miner row paid for earned work (members' shares plus the
    Treasury allocation carved from them): 1 - burned - Treasury unplaced - stranded.

    GFIX2 review GF-11 (rule text): a share HELD under #6836 counts as earned in its week; if the
    hold is later lost, the burned part was still counted as earned that week (the hold payout
    record, policing.pay_hold, shows the burn).
    GFIX3 (review GF2-04, review GF2-10): this holds on owed-reserve days too (#6852, no Treasury
    UID yet): the held share sits in outputs.burned there, so outputs.held_owed is added back -
    a burned-and-owed share counts as earned in its week, like a share held on the Treasury UID."""
    outputs = evidence["outputs"]
    if outputs.get("mode") == VS.MODE_BURN_ALL:
        return Fraction(0)
    share = (1 - Fraction(outputs["burned"]) - Fraction(outputs["treasury_unplaced"]) - Fraction(outputs["stranded"])
             + Fraction(outputs.get("held_owed") or 0))
    _need(0 <= share <= 1, "an evidence file's shares do not add up")
    return share


def earned_total_share(earned_row_share: Fraction, current: SP.SplitVector) -> Fraction:
    """The step rule's "earned share" (CANONICAL-V31 row 2, fixed by the v3.1 fix pass): earned
    alpha divided by ALL emission = the earned share of the miner row times the miner part
    of the vector in force. Taking the miner row alone would raise M while most of the row
    is still unearned, moving alpha from the vector's burn slot to the owner-UID burn,
    which the chain counts in MinerBurned (audit C3)."""
    _need(0 <= earned_row_share <= 1, "the earned share of the miner row must be between 0 and 1")
    return earned_row_share * Fraction(current.miner_bp, SP.BP)


def lane_a_over_budget_from(evidence_files: Sequence[Mapping[str, Any]]) -> bool:
    """G9 (review G-09, review G-14): N02 COMPUTED, never typed: True when Lane A was scaled down
    to its budget (s < 1) on any day of the week (outputs.lane_a_scaled in the published
    evidence; absent = not scaled)."""
    flag = False
    for item in evidence_files:
        value = ((item or {}).get("outputs") or {}).get("lane_a_scaled", False) if isinstance(item, Mapping) else False
        _need(isinstance(value, bool), "outputs.lane_a_scaled is true or false")
        flag = flag or value
    return flag


def split_step(
    current: SP.SplitVector,
    daily_baselines: Sequence[Fraction],
    evidence_files: Sequence[Mapping[str, Any]],
    week_of: str,
    netuid: int,
    lane_a_over_budget: bool | None = None,
    price_line: Mapping[str, int] | None = None,
    legacy_before_day: str | None = None,
    clerk_ss58: str | None = None,
    vetted_rule_approved: bool = False,
    rebuild_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Next week's emission vector by the step rule, and the one call the owner signs.

    lane_a_over_budget (N02): True when last week's Lane A demand outran its budget (Lane A
    was scaled by s); the lead g is then 0.05 instead of 0.02. It is read from the week's
    published readings, never typed by the owner.

    price_line (N19): {week_value_usd_micro, row_alpha_units, price_usd_micro}; when given,
    the record carries the full-row price line."""
    kept = _checked(evidence_files, week_of, legacy_before_day, clerk_ss58, vetted_rule_approved, rebuild_kwargs)
    # G9: computed from the week's evidence; a given value must equal it (never a typed override)
    computed = lane_a_over_budget_from(kept)
    if lane_a_over_budget is not None:
        _need(isinstance(lane_a_over_budget, bool), "lane_a_over_budget is true or false")
        _need(lane_a_over_budget == computed, "lane_a_over_budget is computed from the week's evidence (outputs.lane_a_scaled); the given value differs")
    lane_a_over_budget = computed
    earned_row = sum((earned_share_of(item) for item in kept), Fraction(0)) / len(kept)
    earned = earned_total_share(earned_row, current)
    proposed = SP.step_vector(current, list(daily_baselines), earned, lane_a_over_budget)
    return {
        "schema": STEP_SCHEMA,
        "week_of": week_of,
        "days_read": [item["day"] for item in kept],
        "earned_share_last_week": f"{earned.numerator}/{earned.denominator}",
        "earned_share_of_miner_row": f"{earned_row.numerator}/{earned_row.denominator}",
        "earned_share_base": "all emission (earned share of the miner row x the miner part in force)",
        "lane_a_over_budget": lane_a_over_budget,
        "lead_bp": SP.step_lead_bp(lane_a_over_budget),
        "current": current.to_dict(),
        "proposed": proposed.to_dict(),
        "changed": proposed != current,
        "call": SP.command_text(proposed, str(netuid)) if proposed != current else None,
        "rule": "the owner signs the call; the chain allows one change per 50,400 blocks",
        "full_row_price": None if price_line is None else _price_line(price_line),
    }


def _price_line(price_line: Any) -> dict[str, Any]:
    """N19: a malformed price_line gives a clean error (GFIX X15), never KeyError/TypeError."""
    names = ("week_value_usd_micro", "row_alpha_units", "price_usd_micro")
    _need(isinstance(price_line, Mapping) and set(price_line) == set(names),
          "N19: price_line holds exactly week_value_usd_micro, row_alpha_units and price_usd_micro")
    return full_row_price(*(price_line[name] for name in names))


def full_row_price(week_value_usd_micro: int, row_alpha_units: int, price_usd_micro: int) -> dict[str, Any]:
    """N19 (#6340 X-12, #6817): the full-row price line of the weekly record. "Full-row price:
    the alpha price at which last week's credit and seeded value would have filled the
    miner row. Today's price above it means the difference is burned."

    week_value_usd_micro: last week's credit plus seeded value, in USD micro; row_alpha_units:
    last week's miner row in alpha units (10**9 = 1 alpha); price_usd_micro: the price the
    scorer used, per whole alpha. Aggregates only."""
    for name, value in (("week_value_usd_micro", week_value_usd_micro), ("row_alpha_units", row_alpha_units),
                        ("price_usd_micro", price_usd_micro)):
        _need(isinstance(value, int) and not isinstance(value, bool) and value >= 0, f"{name} is a whole number, 0 or more")
    _need(row_alpha_units > 0 and price_usd_micro > 0, "the miner row and the price are above zero")
    full_row = Fraction(week_value_usd_micro * 10**9, row_alpha_units)
    filled = min(Fraction(1), full_row / price_usd_micro)
    return {
        "schema": FULL_ROW_PRICE_SCHEMA,
        "full_row_price_usd_micro": f"{full_row.numerator}/{full_row.denominator}",
        "price_usd_micro": price_usd_micro,
        "row_filled_share": f"{filled.numerator}/{filled.denominator}",
        "burned_share_from_price": f"{(1 - filled).numerator}/{(1 - filled).denominator}",
        "line": "Full-row price: the alpha price at which last week's credit and seeded value would have filled "
                "the miner row. Today's price above it means the difference is burned.",
    }


def check_burn_uid(
    burn_uid: int | None,
    uid_hotkeys: Mapping[int, str],
    uid_coldkeys: Mapping[int, str],
    owner_coldkey: str,
    immune_uids: Sequence[int],
    option: str = B.OPTION_B,
) -> dict[str, Any]:
    """Read-only checks of the burn UID right after it is registered. [] problems = fine."""
    problems: list[str] = []
    if burn_uid is None:
        problems.append("no burn UID is configured")
    elif burn_uid not in uid_hotkeys:
        problems.append(f"UID {burn_uid} is not registered on the subnet")
    else:
        if option == B.OPTION_B and uid_coldkeys.get(burn_uid) != owner_coldkey:
            problems.append(f"UID {burn_uid} is not owned by the subnet owner's coldkey: its pay would not be burned")
        if burn_uid not in set(immune_uids):
            problems.append(f"UID {burn_uid} is not one of the owner's immune UIDs: pruning could take it")
    return {"schema": BURN_UID_SCHEMA, "burn_uid": burn_uid, "option": option, "ok": not problems, "problems": problems}
