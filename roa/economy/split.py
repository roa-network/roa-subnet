"""The emission split vector and the root baseline gate.

The chain shares a subnet's emission by a vector of five parts that the subnet owner
may set:

    [burn, recycle, owner, validator, miner]        default [0, 0, 0.18, 0.41, 0.41]

Chain limits [chain source, read 2026-11-13]: owner at most 33%; validator at most 50%
and STRICTLY above the root baseline; miner at least 33%; burn + recycle at most 33%.

The owner's target for this subnet is [0, 0, 0.15, 0.35, 0.50]: miners half, the
validator 35%, the owner 15%.

THE GATE. The validator part must stay above the "root baseline" r, the share that
root-stake validators are paid:

    r = V0 * x / (x + A)          V0 = the chain's default validator part (about 41%)
                                  x  = root TAO times the global TAO weight
                                  A  = the alpha this subnet has issued so far

A new subnet has little alpha, so r starts close to 41% and falls as alpha is issued.
A vector whose validator part is not above r is REFUSED by the chain. So the target
cannot be set on day one. This module computes, from x and A read on the day:

    whether the target can be set now, and if not
    the closest vector that can: validator just above r, owner as targeted, the rest
    to miners

WHAT THE VALIDATOR PART REALLY PAYS [installed SDK 11.3.2, emission_weights.py, read
2026-11-13]. Root is paid the baseline r OFF THE TOP of the validator part, every
block. The subnet's own validator - and everyone staked on it - receives only what is
left: V - r. With the target of 35% and a baseline just under 35%, the subnet's own
validator side is paid almost nothing; its part grows only as the baseline falls. The
plan below states that net figure for both the target and the proposed vector, because
"validator 35%" does not mean the operator's side receives 35%.

The validator part is paid as dividends to every UID that has stake, in proportion to
stake - not to the operator alone.

The owner may change the vector once per 50,400 blocks (about 7 days); a subnet's first
change is never rate-limited. The change is a sparse update (slots that are not named
keep their value), made with "btcli subnets emission set" and signed by the owner's
coldkey [chain documentation, emission weights page, read 2026-11-13]. This module only
computes and explains; this program never signs that call.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from roa.common.errors import RoaError
from roa.economy.params import (
    BP,
    CHAIN_BURN_RECYCLE_MAX_BP,
    CHAIN_MINER_MIN_BP,
    CHAIN_OWNER_MAX_BP,
    CHAIN_VALIDATOR_MAX_BP,
    EconomyParams,
)

# The chain's default owner part is 11796/65535 (about 18%); the default validator part
# V0 is half of the rest (about 41.0002%). The baseline is anchored to V0.
DEFAULT_OWNER = Fraction(11796, 65535)
V0 = (1 - DEFAULT_OWNER) / 2
CHAIN_DEFAULT_BP = (0, 0, 1800, 4100, 4100)  # the default vector, to the nearest basis point
OWNER_RATE_LIMIT_BLOCKS = 50_400  # one change per about 7 days; the first change is always allowed
# The installed SDK 11.3.2 names the call without a suffix; the chain documentation read
# on 2026-11-13 names it with the suffix _v2. The owner uses the CLI command, which
# follows whichever the chain runs.
SET_CALL = "AdminUtils.sudo_set_subnet_emission_weights"
NAMES = ("burn", "recycle", "owner", "validator", "miner")


class SplitError(RoaError):
    """This split vector cannot be set."""


@dataclass(frozen=True)
class SplitVector:
    burn_bp: int
    recycle_bp: int
    owner_bp: int
    validator_bp: int
    miner_bp: int

    def __post_init__(self) -> None:
        for name, value in zip(NAMES, self.as_tuple()):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= BP:
                raise SplitError(f"{name} must be a whole number of basis points from 0 to 10000")
        if sum(self.as_tuple()) != BP:
            raise SplitError("the five parts must add up to 10000 basis points")

    @classmethod
    def of(cls, parts: tuple[int, int, int, int, int]) -> "SplitVector":
        if len(parts) != 5:
            raise SplitError("a split vector has five parts: burn, recycle, owner, validator, miner")
        return cls(*parts)

    def as_tuple(self) -> tuple[int, int, int, int, int]:
        return (self.burn_bp, self.recycle_bp, self.owner_bp, self.validator_bp, self.miner_bp)

    def chain_limit_breaks(self) -> list[str]:
        """Which of the chain's fixed limits this vector breaks (empty = none)."""
        breaks = []
        if self.owner_bp > CHAIN_OWNER_MAX_BP:
            breaks.append("owner above 33%")
        if self.validator_bp > CHAIN_VALIDATOR_MAX_BP:
            breaks.append("validator above 50%")
        if self.miner_bp < CHAIN_MINER_MIN_BP:
            breaks.append("miner below 33%")
        if self.burn_bp + self.recycle_bp > CHAIN_BURN_RECYCLE_MAX_BP:
            breaks.append("burn + recycle above 33%")
        return breaks

    def text(self) -> str:
        return "[" + ", ".join(f"{name} {percent_text(value)}" for name, value in zip(NAMES, self.as_tuple())) + "]"

    def decimals(self) -> list[str]:
        """The five parts as decimal text for a command line: '0.1500', '0.3500', ..."""
        return [f"{value // BP}.{value % BP:04d}" for value in self.as_tuple()]

    def to_dict(self) -> dict[str, int]:
        return dict(zip((f"{name}_bp" for name in NAMES), self.as_tuple()))


def percent_text(bp: int) -> str:
    """Basis points as a percentage with two decimals: 3500 -> '35.00%'."""
    return f"{bp // 100}.{bp % 100:02d}%"


def root_baseline(root_term: int, alpha_issued: int) -> Fraction:
    """r = V0 * x / (x + A), exact. x is root TAO times the global TAO weight, A the alpha
    the subnet has issued; both in the same unit (whole coins or base units)."""
    for name, value in (("root_term", root_term), ("alpha_issued", alpha_issued)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SplitError(f"{name} must be a whole number, 0 or more")
    if root_term + alpha_issued == 0:
        raise SplitError("the root term and the alpha issued cannot both be zero")
    return V0 * Fraction(root_term, root_term + alpha_issued)


def validator_net(validator_bp: int, baseline: Fraction) -> Fraction:
    """What the subnet's own validator side is paid: the validator part less root's
    baseline, which is taken off the top (never below zero)."""
    return max(Fraction(0), Fraction(validator_bp, BP) - baseline)


def alpha_needed_for(validator_bp: int, margin_bp: int, root_term: int) -> int:
    """The alpha that must be issued before a validator part of validator_bp clears the gate."""
    need = Fraction(validator_bp - margin_bp, BP)  # r must be at or below this
    if need <= 0:
        raise SplitError("the validator part less the margin must be more than zero")
    top = V0
    if need >= top:
        return 0
    value = root_term * (top - need) / need
    return -((-value.numerator) // value.denominator)


def _percent3(share: Fraction) -> str:
    """A share as a percentage with three decimals, rounded half up: 0.40234 -> '40.234'."""
    scaled = share * 100_000
    whole = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    return f"{whole // 1000}.{whole % 1000:03d}"


@dataclass(frozen=True)
class SplitPlan:
    target: SplitVector
    baseline: Fraction
    floor_validator_bp: int  # the smallest validator part that clears the gate with the margin
    target_allowed: bool
    proposed: SplitVector  # the target when it is allowed, else the closest vector that is
    alpha_needed: int  # alpha to be issued before the target clears the gate
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target.to_dict(),
            "baseline": f"{self.baseline.numerator}/{self.baseline.denominator}",
            "baseline_percent": _percent3(self.baseline),
            "floor_validator_bp": self.floor_validator_bp,
            "target_allowed": self.target_allowed,
            "proposed": self.proposed.to_dict(),
            "proposed_validator_net_percent": _percent3(validator_net(self.proposed.validator_bp, self.baseline)),
            "target_validator_net_percent": _percent3(validator_net(self.target.validator_bp, self.baseline)),
            "root_paid_percent": _percent3(min(self.baseline, Fraction(self.proposed.validator_bp, BP))),
            "alpha_needed": self.alpha_needed,
            "call": SET_CALL,
            "rate_limit_blocks": OWNER_RATE_LIMIT_BLOCKS,
            "command": command_text(self.proposed),
            "signed": False,
            "notes": list(self.notes),
        }


def plan_split(params: EconomyParams, root_term: int, alpha_issued: int) -> SplitPlan:
    """Whether the owner's target can be set today, and the closest vector that can."""
    target = SplitVector.of(params.split_target_bp)
    breaks = target.chain_limit_breaks()
    if breaks:
        raise SplitError("the target breaks the chain's limits: " + "; ".join(breaks))
    baseline = root_baseline(root_term, alpha_issued)
    # The validator part must be STRICTLY above the baseline; we also keep a margin so that
    # a block's worth of drift between reading and setting does not make the call fail.
    need = baseline * BP + params.split_margin_bp
    floor_bp = need.numerator // need.denominator + 1
    notes: list[str] = []
    alpha_needed = alpha_needed_for(target.validator_bp, params.split_margin_bp, root_term)
    net_note = (
        "root is paid the baseline off the top of the validator part; the subnet's own validator side "
        "receives only the part above the baseline"
    )
    if target.validator_bp >= floor_bp:
        return SplitPlan(target, baseline, floor_bp, True, target, max(0, alpha_needed - alpha_issued), (net_note,))
    if floor_bp > CHAIN_VALIDATOR_MAX_BP:
        raise SplitError("the root baseline is above the chain's 50% ceiling for validators; no vector can be set")
    validator = floor_bp
    fixed = target.burn_bp + target.recycle_bp + target.owner_bp
    miner = BP - fixed - validator
    owner = target.owner_bp
    if miner < CHAIN_MINER_MIN_BP:
        # Keep the miners at the chain's minimum and take the difference from the owner.
        short = CHAIN_MINER_MIN_BP - miner
        owner -= short
        miner = CHAIN_MINER_MIN_BP
        notes.append("the owner part was lowered to keep miners at the chain's minimum")
        if owner < 0:
            raise SplitError("no vector clears the gate with these burn and recycle parts")
    proposed = SplitVector(target.burn_bp, target.recycle_bp, owner, validator, miner)
    notes.append(
        f"the target's validator part ({percent_text(target.validator_bp)}) is not above the root baseline "
        f"plus margin ({percent_text(floor_bp)}); the proposed vector holds until enough alpha is issued"
    )
    notes.append(net_note)
    return SplitPlan(target, baseline, floor_bp, False, proposed, max(0, alpha_needed - alpha_issued), tuple(notes))


def command_text(vector: SplitVector, netuid: str = "<NETUID>") -> str:
    """The owner's command, as text to read and check. This program does not run it.

    The form "btcli subnets emission set --netuid N --owner X --validator Y --miner Z" is
    the one the chain documentation gives (read 2026-11-13). The update is sparse, so
    burn and recycle are named only when they are not zero; [A] the flag names --burn and
    --recycle were not in the lines read and must be confirmed with
    "btcli subnets emission set --help". Run "btcli subnets emission show" first: it
    prints the live baseline, every allowed range and the next change window."""
    burn, recycle, owner, validator, miner = vector.decimals()
    parts = [f"btcli subnets emission set --netuid {netuid}"]
    if vector.burn_bp:
        parts.append(f"--burn {burn}")
    if vector.recycle_bp:
        parts.append(f"--recycle {recycle}")
    parts += [f"--owner {owner}", f"--validator {validator}", f"--miner {miner}"]
    return " ".join(parts)


# ---------------------------------------------------------------------------
# CANONICAL-V3 rows 1-2: the launch vector and the step rule
# ---------------------------------------------------------------------------

LAUNCH_BP = (1100, 0, 1500, 4100, 3300)  # [0.11, 0, 0.15, 0.41, 0.33]
LAUNCH_HIGH_BASELINE_BP = (1000, 0, 1500, 4200, 3300)  # if the baseline is above 0.4050
LAUNCH_SWITCH_BASELINE = Fraction(4050, 10_000)
END_STATE_BP = (0, 0, 1500, 3500, 5000)
STEP_V_FLOOR_BP = 3500
STEP_V_MARGIN_BP = 50  # V = max(0.35, baseline + 0.005, rounded up to 0.01)
STEP_M_MIN_BP = 3300
STEP_M_MAX_BP = 5000
# N02 (an owner ruling, approved an owner ruling): the lead above last week's earned share is g = 0.02, or
# g = 0.05 in the week after Lane A demand was above its budget (credits were scaled by s).
# It replaces the fixed + 0.10: every point of lead that is not earned is counted by the
# chain as MinerBurned (09 s3.6), so the lead is kept small on purpose.
STEP_M_LEAD_BP = 200  # g = 0.02
STEP_M_LEAD_DEMAND_BP = 500  # g = 0.05 after a week of proven demand (Lane A over budget)
STEP_LOWER_READINGS = 7  # V is lowered only after 7 consecutive daily readings allow it


def launch_vector(baseline: Fraction) -> SplitVector:
    """The vector set at registration, by the chain baseline read at the call."""
    return SplitVector.of(LAUNCH_HIGH_BASELINE_BP if baseline > LAUNCH_SWITCH_BASELINE else LAUNCH_BP)


def required_validator_bp(baseline: Fraction) -> int:
    """max(0.35, baseline + 0.005), rounded UP to a whole percent (100 bp)."""
    raw = baseline * BP + STEP_V_MARGIN_BP
    whole = -((-raw.numerator) // raw.denominator)
    return max(STEP_V_FLOOR_BP, -((-whole) // 100) * 100)


def step_lead_bp(lane_a_over_budget: bool) -> int:
    """N02: the lead g in basis points: 0.05 after a week in which Lane A demand outran its
    budget, else 0.02."""
    _need_bool(lane_a_over_budget)
    return STEP_M_LEAD_DEMAND_BP if lane_a_over_budget else STEP_M_LEAD_BP


def _need_bool(value: object) -> None:
    if not isinstance(value, bool):
        raise SplitError("lane_a_over_budget is true or false")


def step_vector(
    current: SplitVector,
    daily_baselines: list[Fraction],
    earned_share_last_week: Fraction,
    lane_a_over_budget: bool = False,
) -> SplitVector:
    """The weekly step (CANONICAL-V3 row 2). Owner fixed at 0.15, recycle 0, burn takes
    the rest. V rises at once when the latest baseline needs it; it is lowered only when
    the last 7 consecutive daily readings all allow the lower value.

    earned_share_last_week is earned alpha over ALL of last week's emission (v3.1 fix pass,
    audits C3/EC-2; economy/weekly.py earned_total_share), not over the miner row. M =
    clamp(0.33, min(0.50, 1 - 0.15 - V), earned share + g), g = 0.02, or 0.05 when
    lane_a_over_budget (N02; the fixed + 0.10 is withdrawn)."""
    if not daily_baselines:
        raise SplitError("the step rule needs at least one daily baseline reading")
    latest_need = required_validator_bp(daily_baselines[-1])
    validator = current.validator_bp
    if latest_need > validator:
        validator = latest_need
    elif len(daily_baselines) >= STEP_LOWER_READINGS:
        window_need = max(required_validator_bp(b) for b in daily_baselines[-STEP_LOWER_READINGS:])
        validator = min(validator, window_need)
    lead = earned_share_last_week * BP + step_lead_bp(lane_a_over_budget)
    miner = min(STEP_M_MAX_BP, max(STEP_M_MIN_BP, lead.numerator // lead.denominator))
    owner = 1500
    miner = min(miner, BP - owner - validator)
    if miner < STEP_M_MIN_BP:
        raise SplitError("the validator share needed leaves too little for the miners: hold and report")
    return SplitVector.of((BP - owner - validator - miner, 0, owner, validator, miner))
