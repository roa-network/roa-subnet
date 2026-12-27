"""Launch parameters of the ROA-Economy, in one published file.

Every number the mechanism uses is here and nowhere else. The file is published with
its hash; an epoch's evidence names the hash it was computed under, so a change of a
number is visible to everyone on the day it takes effect.

All shares are basis points (10,000 = 100%). All dollar figures are whole micro-dollars
(1,000,000 = USD 1.00). Nothing is a float.

The numbers below are LAUNCH PROPOSALS. The owner decides them; a change is made by
publishing a new file, never by editing code on the validator.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Mapping

from roa.common.canonical import hash_canonical
from roa.common.errors import ConfigError

PARAMS_SCHEMA = "roa.economy-params/2"
#: v3.1 fix pass (audit L12, charge words of CANONICAL-V31): the published parameter file never
#: says "tax". Python attribute name -> published name. The two charges are the Treasury fee (on
#: every settled job) and the Treasury allocation (on credited emission).
PUBLISHED_NAMES = {"emission_tax_bp": "treasury_allocation_bp", "job_tax_bp": "treasury_fee_bp"}
_ATTRIBUTE_NAMES = {published: name for name, published in PUBLISHED_NAMES.items()}
BP = 10_000
#: v15r5o (audits V15R5N review L-4 / review L-4): how many rank shares a seeded task's draw may hold (seed_draw_shares_bp),
#: ONE pair for the start check below and for the pay plan a person's pay decision keeps (roa.economy.market)
SEED_DRAW_SHARES_MIN = 1
SEED_DRAW_SHARES_MAX = 5
#: v15r5r (audit V15R5Q review L-2 / review L-1): the published quality gate (CANONICAL-V3: panel median below 50 =
#: zero credit). The default of quality_gate_bp, and the floor a pay plan kept in the Desk file is held to at replay
#: (roa.economy.market): a kept gate below both this and the gate of the start is refused.
QUALITY_GATE_PUBLISHED_BP = 5000
MICRO = 1_000_000

# FLOORFIX round 2 (an owner ruling): the rule the extended Invariant (Art 2.5, CN-MI25) is
# computed under is PUBLISHED with the parameters, so a day's evidence names its rule.
#   RULE_LEGACY    the rule of every file published before the fix: alive floor bought per USD
#                  of Treasury fee = 0.85 - credit, no combined check. A parameter file WITHOUT
#                  the three names below is read as this rule and written back without them,
#                  so its hash and every published day stay byte-identical. It is for
#                  re-checking published days only: no new day is computed under it
#                  (invariant.epoch_gate).
#   RULE_FLOORFIX  credit + fee-bought floor + Welfare return + Introduction share <= 0.85,
#                  checked on every path that computes an earned day (economy/invariant.py).
RULE_LEGACY = "sd1-f1b/1"
RULE_FLOORFIX = "floorfix/2"
INVARIANT_RULES = (RULE_LEGACY, RULE_FLOORFIX)
# What happens when the Treasury allocation (te) is so low that credit + the full Welfare cap
# pass 0.85 (below 9.15% at kappa 0.70). Owner ruling (D-F1 = B):
#   LOW_TE_SCALE_WELFARE  (B, the default) the Welfare cap in force is scaled down for that day,
#                         so the whole 5-15% band of Art 7.4 stays usable;
#   LOW_TE_REFUSE         (A) such a te is refused. Only by writing it in the parameter file.
#   LOW_TE_LEGACY         the value of a RULE_LEGACY file (the old rule knew neither).
LOW_TE_SCALE_WELFARE = "scale-welfare"
LOW_TE_REFUSE = "refuse"
LOW_TE_LEGACY = "none"
LOW_TE_RULES = (LOW_TE_SCALE_WELFARE, LOW_TE_REFUSE)
#: The names a RULE_LEGACY parameter file does not carry.
RULE_FIELDS = ("invariant_rule", "invariant_rule_from_day", "low_te_rule")


def is_day(value: Any) -> bool:
    """True for a day written YYYY-MM-DD."""
    import datetime as _dt

    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        return _dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


UNPLACED_TREASURY = "treasury"
UNPLACED_FLOOR = "floor"
UNPLACED_BURN = "burn"
UNPLACED_POLICIES = (UNPLACED_BURN, UNPLACED_TREASURY, UNPLACED_FLOOR)

# The chain's own limits (subnet emission vector), kept here so that a parameter file
# that could never be set on chain is refused when it is loaded.
CHAIN_MAX_UIDS_NULL = 2500
CHAIN_OWNER_MAX_BP = 3300
CHAIN_VALIDATOR_MAX_BP = 5000
CHAIN_MINER_MIN_BP = 3300
CHAIN_BURN_RECYCLE_MAX_BP = 3300


def _whole(value: Any, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{what} must be a whole number")
    if not low <= value <= high:
        raise ConfigError(f"{what} must be between {low} and {high}")
    return value


def _bp(value: Any, what: str) -> int:
    return _whole(value, what, 0, BP)


@dataclass(frozen=True)
class PenaltyStep:
    """One rung of the ladder.

    name              P0 .. P4 (CANONICAL-V3 row 8)
    weight_factor_bp  the member's weight is multiplied by this while the step runs
    days              how long the step runs; 0 means until the member is re-admitted
                      (only allowed for exclusion) or, for P0/P1, no time-bound cut

    Nothing is ever seized: a bond is FROZEN while a sanction or an appeal runs and is
    returned afterwards (CANONICAL-V3 row 7). There is no forfeiture field.
    """

    name: str
    weight_factor_bp: int
    days: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ConfigError("a ladder step needs a name")
        _bp(self.weight_factor_bp, "weight_factor_bp")
        _whole(self.days, "days", 0, 3650)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "weight_factor_bp": self.weight_factor_bp, "days": self.days}


# CANONICAL-V3 row 8: P0 Notice, P1 Void, P2 factor 0.5 for 14 d, P3 suspension 30 d,
# P4 exclusion. Nothing seized on-chain; no owner countersign.
DEFAULT_LADDER = (
    PenaltyStep(name="P0", weight_factor_bp=10000, days=0),  # Notice
    PenaltyStep(name="P1", weight_factor_bp=10000, days=0),  # Void (the job's credit is voided)
    PenaltyStep(name="P2", weight_factor_bp=5000, days=14),
    PenaltyStep(name="P3", weight_factor_bp=0, days=30),
    PenaltyStep(name="P4", weight_factor_bp=0, days=0),  # exclusion
)

# CANONICAL-V3 row 5: credit ceilings per rail. Software refuses to start if any
# ceiling is >= 1 (10,000 bp); there is no uncapped class.
RAIL_ESCROW = "escrow"
RAIL_BURN = "burn"
# N09 (an owner ruling approved, an owner ruling; new CN-JB2a): Rail F, fee only. Payer and Supplier settle
# between themselves; the poster sends the Treasury fee (job_tax_bp of the declared value,
# in TAO) with the job id. Credit, judging and ceilings are those of the escrow rail. It
# opens with a configured treasury_fee_address only (owner HARD RULE an owner ruling: never gated on the
# Entity; supersedes "opens once the Entity holds the Treasury"), before any contract audit. The Republic holds
# nobody's money.
RAIL_FEE = "fee"
RAILS = (RAIL_ESCROW, RAIL_BURN, RAIL_FEE)


PRICE_7D_DAYS = 7


def price_7d_avg(daily_prices_usd_micro) -> int:
    """#6826 item 6 / N11: the 7-day average price, one shared rule for the bond (N11) and
    Rail F (N09). Exactly PRICE_7D_DAYS daily readings (USD micro per whole unit, each a whole
    number above 0), oldest first; the average is rounded down. Fewer days are refused: a
    "7-day" average is never taken over fewer days. The caller publishes the readings."""
    prices = list(daily_prices_usd_micro)
    if len(prices) != PRICE_7D_DAYS:
        raise ValueError(f"the 7-day average needs exactly {PRICE_7D_DAYS} daily prices, not {len(prices)}")
    for value in prices:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("a daily price is a whole number above 0 (USD micro per whole unit)")
    return sum(prices) // PRICE_7D_DAYS


PRICE_ASSETS = ("alpha", "tao")


def price_7d_from_readings(readings, *, asset, want_asset: str, fix_day: str) -> int:
    """GFIX2 review GF-09: the 7-day average from DATED readings of a NAMED asset. readings is
    [{"day": YYYY-MM-DD, "usd_micro": n}] x 7, oldest first, on 7 consecutive days ending the day
    before fix_day or on fix_day itself; asset must be want_asset ("alpha" for the bond, "tao"
    for Rail F). The average itself is price_7d_avg."""
    import datetime as _dt

    if asset not in PRICE_ASSETS or asset != want_asset:
        raise ValueError(f"the readings are for {asset!r}; this price needs {want_asset!r}")
    if not isinstance(readings, (list, tuple)) or not all(isinstance(r, dict) and set(r) == {"day", "usd_micro"} for r in readings):
        raise ValueError('each reading is {"day": YYYY-MM-DD, "usd_micro": n}')
    try:
        days = [_dt.date.fromisoformat(str(r["day"])) for r in readings]
        fix = _dt.date.fromisoformat(str(fix_day))
    except ValueError:
        raise ValueError("days are written YYYY-MM-DD") from None
    if len(days) != PRICE_7D_DAYS:
        raise ValueError(f"the 7-day average needs exactly {PRICE_7D_DAYS} daily prices, not {len(days)}")
    if any((b - a).days != 1 for a, b in zip(days, days[1:])):
        raise ValueError("the readings are 7 consecutive days, oldest first")
    if days[-1] not in (fix, fix - _dt.timedelta(days=1)):
        raise ValueError("the readings end the day before the fix day, or on it")
    return price_7d_avg([r["usd_micro"] for r in readings])


def rail_open_problems(rail: str, *, contract_audits_done: bool, entity_holds_treasury: bool | None = None) -> list[str]:
    """Whether a rail may take jobs now. [] = open. Rail G (burn) needs no condition here;
    the escrow rail needs the contract audits; Rail F needs nothing here (its only condition is a
    configured treasury_fee_address: networks.rail_f_problems).
    RAIL-F (owner HARD RULE #6926): no mechanism is gated on the Entity. entity_holds_treasury is
    kept as a parameter for older callers and is ignored (supersedes the CN-JB2a Entity gate).
    G11 (#6926 sweep): it is now OPTIONAL (default None, ignored), so no caller has to state an
    Entity fact to open a rail."""
    if rail not in RAILS:
        return ["rail must be escrow, burn or fee"]
    del entity_holds_treasury  # an owner ruling: never a gate
    problems = []
    if rail == RAIL_ESCROW and contract_audits_done is not True:
        problems.append("the escrow rail opens only after the contract audits")
    return problems


@dataclass(frozen=True)
class EconomyParams:
    # --- slots: Null consensus, one validator, as many members as the chain allows ---
    max_uids: int = 2500

    # --- the miner row (v3.1: doc 09 sections 4.2, 5.2, 8; CN-MI5..MI13, CN-TX2) ---
    # The Treasury allocation te: this share of every PAID credit goes to the Treasury UID
    # (CN-TX2: "Treasury UID units = 10% of awarded units"; the v3 code took it from the whole row).
    emission_tax_bp: int = 1000
    # Lane B (Seeded Work) budget b x M: 40% in months 1-3 counted from day S, then 5 points
    # less each month down to a 10% floor (CN-MI7, MI8). Lane A (Open Market) budget: what
    # is awarded, at most M x (1 - b - 1%) (CN-MI6).
    lane_b_start_bp: int = 4000
    lane_b_flat_months: int = 3
    lane_b_step_bp: int = 500
    lane_b_floor_bp: int = 1000
    # The alive floor (CN-MI9, canonical row 30): 1 unit of a row of alive_floor_row_units
    # (doc 09 4.3: S = 320,000) per active UID with a full role bond, at most 1% of M in all.
    alive_floor_max_bp: int = 100
    alive_floor_row_units: int = 320_000
    # Operator caps (CN-MI11, MI12; CN-MI2: per Operator cluster, summed over its UIDs):
    # Lane A 15% of the day's Lane A budget, waived while fewer than 20 Operators are active;
    # Lane B max(5%, 1.5 / n) of the day's Lane B budget, n = Operators with Lane B credit.
    lane_a_operator_cap_bp: int = 1500
    lane_a_cap_min_operators: int = 20
    lane_b_operator_cap_bp: int = 500
    lane_b_operator_cap_n_bp: int = 15_000
    # What nobody earned, and what the caps or the scale-down remove, is BURNED (CN-MI10;
    # burn slot first, remainder via the burn UID, reconciled weekly against MinerBurned).
    unplaced_policy: str = UNPLACED_BURN

    # --- timing ---
    window_days: int = 30  # CN-MI19: flows between Operator clusters are netted over a rolling 30 days
    hold_days: int = 3  # CN-MI13: a credit is held 72 hours, then paid over the next 20 tempos (one day)

    # --- jobs ---
    job_tax_bp: int = 1000  # CANONICAL-V3 row 3: the Treasury fee (an owner ruling), 10% at settlement (bounds 5-15%)
    # Lane A credit of one job (doc 09 8.1; CN-MI24): DC = kD x I x a x n x [q > 0] and
    # SP = kS x I x a x n x q, with I the Treasury fee (escrow rail, Rail E) or the whole
    # spend (burn rail, Rail G). kD + kS = kappa of the rail (checked below).
    credit_dc_escrow_bp: int = 2500
    credit_sp_escrow_bp: int = 4500
    credit_dc_burn_bp: int = 1000  # C13: Rail G 0.10 / 0.70
    credit_sp_burn_bp: int = 7000
    quality_gate_bp: int = QUALITY_GATE_PUBLISHED_BP  # CANONICAL-V3: panel median below 50 = zero credit for SP and DC
    min_job_usd_micro: int = 1 * MICRO
    max_job_usd_micro: int = 100_000 * MICRO
    accept_hours: int = 72  # a buyer who stays silent this long after delivery has accepted
    seed_open_awards_cap: int = 3  # seeded jobs one member may hold at the same time
    # CANONICAL-V3: a seeded job draws 3 suppliers by public randomness and pays them
    # 0.6 / 0.3 / 0.1 of the job's value.
    seed_draw_shares_bp: tuple[int, ...] = (6000, 3000, 1000)

    # --- anti-self-dealing (CANONICAL-V3 row 5) ---
    # Credit ceiling kappa: open demand can earn at most kappa x the money irrecoverably
    # given up (the Treasury fee on the escrow rail, the whole spend on the burn rail). kappa < 1
    # always, so a member that trades with itself always loses. Zero is refused: there is
    # no uncapped class.
    credit_ceiling_escrow_bp: int = 7000
    credit_ceiling_burn_bp: int = 8000
    # One counterparty's share of a member's counted value. At 2,500 a member needs four
    # unrelated counterparties before all of its open trade counts.
    pair_cap_bp: int = 2500
    cycle_max_len: int = 4  # CN-MI19 (v3.1): rings of up to 4 Operator clusters are netted out
    rate_ceiling_multiple_bp: int = 30000  # a job is counted up to 3 x its kind's rate

    # --- bond and penalties ---
    # CANONICAL-V3 row 7: role bonds, frozen during sanction/appeal, NEVER seized.
    demand_bond_usd_micro: int = 50 * MICRO
    supplier_bond_usd_micro: int = 100 * MICRO
    verifier_bond_usd_micro: int = 1000 * MICRO
    ladder: tuple[PenaltyStep, ...] = DEFAULT_LADDER
    penalty_lookback_days: int = 90
    # CN-PN8 (v3.1 alignment): stage 2 (Review) is FILED within 72 hours of the notice and DECIDED
    # within 7 days. (The v3 code had the two clocks the other way round.)
    review_file_hours: int = 72  # stage 2 filing window, counted from the notice
    recompute_appeal_days: int = 30  # stage 1: free recompute, filed within 30 d
    review_decide_days: int = 7  # stage 2 decision time, counted from the filing
    final_file_days: int = 7  # stage 3 (P3/P4 only) filing window
    final_decide_days: int = 14
    jury_size: int = 7
    jury_min_clusters: int = 21  # no jury until 21 clusters exist
    review_verifiers: int = 3
    review_tier_s_judges: int = 5

    # --- emission split [burn, recycle, owner, validator, miner] ---
    # CANONICAL-V3 row 1: launch vector [0.11, 0, 0.15, 0.41, 0.33]; if the chain baseline
    # at the call is above 0.4050, [0.10, 0, 0.15, 0.42, 0.33] (split.launch_vector).
    split_target_bp: tuple[int, int, int, int, int] = (1100, 0, 1500, 4100, 3300)
    split_margin_bp: int = 50  # the validator share must stay this far above the root baseline

    # --- judges (v3.1, doc 09 section 7.3; the panel itself is drawn in roa/judges/panel.py) ---
    # Every job is judged by a blind panel that follows its size: micro below USD 20 = 1S + 2A,
    # standard USD 20-500 = 2S + 1A, large above USD 500 / dispute / appeal = 5S (CN-JG6..JG8).
    judge_micro_below_usd_micro: int = 20 * MICRO  # CN-JG6
    judge_large_above_usd_micro: int = 500 * MICRO  # CN-JG8
    verifier_remark_sample_bp: int = 500  # CN-JG12: the Verifier bench re-scores a random 5% sample
    gold_task_bp: int = 500  # CN-JG11: gold tasks are 5% of judge calls

    # --- the delegated validator operator ---
    operator_repayment_due_day: int = 10  # day of the month by which infrastructure costs are repaid
    operator_missed_epochs_notice: int = 2
    operator_missed_epochs_major: int = 6

    # --- v3.1 admission: one set of rules for proof-of-work and burned registrations ---
    # owner decision 2026-11-13 (J2, item 1): registration by proof of work is open (no TAO). No rule here
    # reads how a UID was registered; every rule keys on bonds, judged work and time
    # (economy/admission.py). Registration alone earns nothing.
    floor_requires_bond: bool = True  # the alive floor goes only to UIDs with a full role bond (row 30)
    floor_active_days: int = 7  # "active" = a settled, accepted job as supplier or demand creator (CN-MI9)
    # v3.1 THE ENTRANT (CN-MI28, canonical row 29; the three amounts are [A], open as P2):
    entrant_task_max_usd_micro: int = 5 * MICRO  # an Entrant-lane task is worth at most USD 5
    entrant_lane_bp: int = 1000  # the Entrant lane is 10% of the Lane B budget
    entrant_cluster_day_max_usd_micro: int = 10 * MICRO  # all Entrants of one Operator cluster: USD 10 a day
    entrant_bond_fill_bp: int = 10000  # an Entrant's first credit fills its Supplier bond (all of it, until full)
    graduation_clean_days: int = 7  # graduation: the bond full and 7 days without a sanction
    probation_days: int = 30  # CN-MI14: the first 30 days of an Operator...
    probation_day_max_usd_micro: int = 50 * MICRO  # ...credit at most USD 50 a day
    welfare_vote_graduated_days: int = 30  # a cluster votes once a member has been graduated 30 days
    bids_per_day: int = 20  # per member, both routes alike (code-only anti-flood limit)
    posts_per_day: int = 10  # job postings per member per day
    qualification_valid_days: int = 30  # a passed known-answer task opens the seeded draws this long
    seed_draw_one_per_cluster: bool = True  # one place per coldkey cluster among a seeded job's draw

    # --- FLOORFIX round 2: the extended-Invariant rule in force (see RULE_* above) ---
    invariant_rule: str = RULE_FLOORFIX
    # The first day this file's rule applies to (YYYY-MM-DD); a day before it is refused under
    # this file. None = from the first day (a network with no published day under the old rule).
    invariant_rule_from_day: str | None = None
    low_te_rule: str = LOW_TE_SCALE_WELFARE  # an owner ruling D-F1 = B

    def __post_init__(self) -> None:
        _whole(self.max_uids, "max_uids", 1, CHAIN_MAX_UIDS_NULL)
        for name in (
            "emission_tax_bp",
            "credit_ceiling_escrow_bp",
            "credit_ceiling_burn_bp",
            "lane_b_start_bp",
            "lane_b_step_bp",
            "lane_b_floor_bp",
            "alive_floor_max_bp",
            "lane_a_operator_cap_bp",
            "lane_b_operator_cap_bp",
            "credit_dc_escrow_bp",
            "credit_sp_escrow_bp",
            "credit_dc_burn_bp",
            "credit_sp_burn_bp",
            "job_tax_bp",
            "quality_gate_bp",
            "pair_cap_bp",
            "verifier_remark_sample_bp",
            "gold_task_bp",
            "split_margin_bp",
        ):
            _bp(getattr(self, name), name)
        if self.lane_b_floor_bp > self.lane_b_start_bp:
            raise ConfigError("lane_b_floor_bp is above lane_b_start_bp")
        if self.lane_b_start_bp + self.alive_floor_max_bp >= BP:
            raise ConfigError("lane_b_start_bp + alive_floor_max_bp must leave room for Lane A")
        _whole(self.lane_b_flat_months, "lane_b_flat_months", 0, 120)
        _whole(self.alive_floor_row_units, "alive_floor_row_units", 1, 10**12)
        _whole(self.lane_a_cap_min_operators, "lane_a_cap_min_operators", 0, 100_000)
        _whole(self.lane_b_operator_cap_n_bp, "lane_b_operator_cap_n_bp", 0, 10**6)
        _whole(self.hold_days, "hold_days", 0, 30)
        if self.emission_tax_bp > 5000:
            raise ConfigError("emission_tax_bp above 5000 would take most of the miner row")
        if self.job_tax_bp > 3000:
            raise ConfigError("job_tax_bp above 3000 is refused")
        if self.pair_cap_bp < 1:
            raise ConfigError("pair_cap_bp must be at least 1")
        if self.unplaced_policy not in UNPLACED_POLICIES:
            raise ConfigError("unplaced_policy must be one of: " + ", ".join(UNPLACED_POLICIES))
        _whole(self.window_days, "window_days", 1, 366)
        _whole(self.min_job_usd_micro, "min_job_usd_micro", 0, 10**15)
        _whole(self.max_job_usd_micro, "max_job_usd_micro", 1, 10**15)
        if self.min_job_usd_micro > self.max_job_usd_micro:
            raise ConfigError("min_job_usd_micro is above max_job_usd_micro")
        _whole(self.accept_hours, "accept_hours", 1, 24 * 60)
        _whole(self.seed_open_awards_cap, "seed_open_awards_cap", 1, 1000)
        for name in ("credit_ceiling_escrow_bp", "credit_ceiling_burn_bp"):
            value = getattr(self, name)
            if value >= BP:
                raise ConfigError(f"{name} must be below 10000 (kappa < 1): refusing to start")
            if value <= 0:
                raise ConfigError(f"{name} must be above 0: there is no uncapped class")
        if self.credit_dc_escrow_bp + self.credit_sp_escrow_bp != self.credit_ceiling_escrow_bp:
            raise ConfigError("credit_dc_escrow_bp + credit_sp_escrow_bp must equal credit_ceiling_escrow_bp")
        if self.credit_dc_burn_bp + self.credit_sp_burn_bp != self.credit_ceiling_burn_bp:
            raise ConfigError("credit_dc_burn_bp + credit_sp_burn_bp must equal credit_ceiling_burn_bp")
        if not 500 <= self.job_tax_bp <= 1500:
            raise ConfigError("job_tax_bp must stay within the 5-15% bounds")
        if not 500 <= self.emission_tax_bp <= 1500:
            raise ConfigError("emission_tax_bp must stay within the 5-15% bounds")
        shares = self.seed_draw_shares_bp
        if (not isinstance(shares, tuple) or not SEED_DRAW_SHARES_MIN <= len(shares) <= SEED_DRAW_SHARES_MAX
                or sum(shares) != BP):
            raise ConfigError(f"seed_draw_shares_bp must hold {SEED_DRAW_SHARES_MIN} to {SEED_DRAW_SHARES_MAX} shares "
                              "adding up to 10000")
        for share in shares:
            _whole(share, "seed_draw_shares_bp", 1, BP)
        if list(shares) != sorted(shares, reverse=True):
            raise ConfigError("seed_draw_shares_bp must not grow down the draw")
        _whole(self.cycle_max_len, "cycle_max_len", 2, 4)
        _whole(self.rate_ceiling_multiple_bp, "rate_ceiling_multiple_bp", BP, 100 * BP)
        for name in ("demand_bond_usd_micro", "supplier_bond_usd_micro", "verifier_bond_usd_micro"):
            _whole(getattr(self, name), name, 0, 10**12)
        for name in ("recompute_appeal_days", "review_decide_days", "final_file_days", "final_decide_days"):
            _whole(getattr(self, name), name, 1, 366)
        _whole(self.jury_size, "jury_size", 3, 99)
        _whole(self.jury_min_clusters, "jury_min_clusters", 1, 10_000)
        _whole(self.review_verifiers, "review_verifiers", 1, 99)
        _whole(self.review_tier_s_judges, "review_tier_s_judges", 0, 99)
        if not isinstance(self.ladder, tuple) or not 1 <= len(self.ladder) <= 8:
            raise ConfigError("ladder must hold 1 to 8 steps")
        for step in self.ladder:
            if not isinstance(step, PenaltyStep):
                raise ConfigError("ladder steps must be PenaltyStep")
        factors = [step.weight_factor_bp for step in self.ladder]
        if factors != sorted(factors, reverse=True):
            raise ConfigError("ladder steps must not get milder as they climb")
        for step in self.ladder[:-1]:
            if step.weight_factor_bp < BP and step.days == 0:
                raise ConfigError("only the last ladder step (exclusion) may run without an end date")
        if self.ladder[-1].weight_factor_bp != 0 or self.ladder[-1].days != 0:
            raise ConfigError("the last ladder step must be exclusion (factor 0, no end date)")
        _whole(self.penalty_lookback_days, "penalty_lookback_days", 1, 3650)
        _whole(self.review_file_hours, "review_file_hours", 1, 24 * 60)
        split = self.split_target_bp
        if not isinstance(split, tuple) or len(split) != 5:
            raise ConfigError("split_target_bp must hold five shares: burn, recycle, owner, validator, miner")
        for index, share in enumerate(split):
            _bp(share, f"split_target_bp[{index}]")
        if sum(split) != BP:
            raise ConfigError("split_target_bp must add up to 10000")
        burn, recycle, owner, validator, miner = split
        if owner > CHAIN_OWNER_MAX_BP:
            raise ConfigError("the chain allows the owner at most 33%")
        if validator > CHAIN_VALIDATOR_MAX_BP:
            raise ConfigError("the chain allows validators at most 50%")
        if miner < CHAIN_MINER_MIN_BP:
            raise ConfigError("the chain requires at least 33% for miners")
        if burn + recycle > CHAIN_BURN_RECYCLE_MAX_BP:
            raise ConfigError("the chain allows burn + recycle at most 33%")
        _whole(self.judge_micro_below_usd_micro, "judge_micro_below_usd_micro", 1, 10**15)
        _whole(self.judge_large_above_usd_micro, "judge_large_above_usd_micro", 1, 10**15)
        if self.judge_micro_below_usd_micro > self.judge_large_above_usd_micro:
            raise ConfigError("judge_micro_below_usd_micro is above judge_large_above_usd_micro")
        _whole(self.operator_repayment_due_day, "operator_repayment_due_day", 1, 28)
        _whole(self.operator_missed_epochs_notice, "operator_missed_epochs_notice", 1, 1000)
        _whole(self.operator_missed_epochs_major, "operator_missed_epochs_major", 1, 1000)
        if self.operator_missed_epochs_major < self.operator_missed_epochs_notice:
            raise ConfigError("operator_missed_epochs_major is below operator_missed_epochs_notice")
        for name in ("floor_requires_bond", "seed_draw_one_per_cluster"):
            if not isinstance(getattr(self, name), bool):
                raise ConfigError(f"{name} must be true or false")
        _whole(self.floor_active_days, "floor_active_days", 1, 366)
        _whole(self.entrant_task_max_usd_micro, "entrant_task_max_usd_micro", 1, 10**15)
        _whole(self.entrant_cluster_day_max_usd_micro, "entrant_cluster_day_max_usd_micro", 0, 10**15)
        _bp(self.entrant_lane_bp, "entrant_lane_bp")
        _bp(self.entrant_bond_fill_bp, "entrant_bond_fill_bp")
        _whole(self.graduation_clean_days, "graduation_clean_days", 0, 366)
        _whole(self.probation_days, "probation_days", 0, 366)
        _whole(self.probation_day_max_usd_micro, "probation_day_max_usd_micro", 0, 10**15)
        _whole(self.welfare_vote_graduated_days, "welfare_vote_graduated_days", 0, 3650)
        _whole(self.bids_per_day, "bids_per_day", 1, 100_000)
        _whole(self.posts_per_day, "posts_per_day", 1, 100_000)
        _whole(self.qualification_valid_days, "qualification_valid_days", 1, 366)
        if self.invariant_rule not in INVARIANT_RULES:
            raise ConfigError("invariant_rule must be one of: " + ", ".join(INVARIANT_RULES))
        if self.invariant_rule == RULE_LEGACY:
            if self.invariant_rule_from_day is not None or self.low_te_rule != LOW_TE_LEGACY:
                raise ConfigError(f"the {RULE_LEGACY} rule carries no start day and no low_te_rule (it is the rule of files published before the fix)")
        else:
            if self.invariant_rule_from_day is not None and not is_day(self.invariant_rule_from_day):
                raise ConfigError("invariant_rule_from_day is a day written YYYY-MM-DD, or null")
            if self.low_te_rule not in LOW_TE_RULES:
                raise ConfigError("low_te_rule must be one of: " + ", ".join(LOW_TE_RULES))

    def kappa_bp(self, rail: str) -> int:
        """The credit ceiling of one payment rail, in basis points (always < 10,000)."""
        if rail in (RAIL_ESCROW, RAIL_FEE):  # N09: Rail F has the escrow rail's ceiling
            return self.credit_ceiling_escrow_bp
        if rail == RAIL_BURN:
            return self.credit_ceiling_burn_bp
        raise ConfigError("rail must be escrow, burn or fee")

    def rule_for_posted_day(self, posted_day: str | None) -> str:
        """FIX ROUND 3 (#9351 d, grandfathering): the extended-Invariant rule a JOB settles under
        is the rule in force on the day it was POSTED. Under a floorfix/2 file with a start day
        (invariant_rule_from_day), a job posted before that day keeps the old rule's terms; every
        other job, and every job whose posting day is not known, has the rule of the file. A
        file with no start day (a network with no day published under the old rule) has no old
        jobs at all."""
        if self.invariant_rule == RULE_LEGACY:
            return RULE_LEGACY
        start = self.invariant_rule_from_day
        if start is None or posted_day is None:
            return self.invariant_rule
        if not is_day(posted_day):
            raise ConfigError("a posting day is written YYYY-MM-DD")
        return RULE_LEGACY if posted_day < start else self.invariant_rule

    # ------------------------------------------------------------------ published form

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"schema": PARAMS_SCHEMA}
        for item in fields(self):
            if item.name in RULE_FIELDS and self.invariant_rule == RULE_LEGACY:
                continue  # a file from before the fix never held these names: same bytes, same hash
            value = getattr(self, item.name)
            key = PUBLISHED_NAMES.get(item.name, item.name)
            if item.name == "ladder":
                out[key] = [step.to_dict() for step in value]
            elif isinstance(value, tuple):
                out[key] = list(value)
            else:
                out[key] = value
        return out

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "EconomyParams":
        """Read a published parameter file. Unknown or missing names are refused."""
        if not isinstance(raw, Mapping):
            raise ConfigError("the parameter file must be an object")
        if raw.get("schema") != PARAMS_SCHEMA:
            raise ConfigError(f"the parameter file must say schema {PARAMS_SCHEMA}")
        published = {PUBLISHED_NAMES.get(item.name, item.name) for item in fields(cls)}
        given = set(raw) - {"schema"}
        legacy = not given & set(RULE_FIELDS)
        if legacy:
            # FLOORFIX round 2: a file published before the fix. Read as the old rule; never
            # upgraded in silence (a day computed under it must keep rebuilding to the same bytes).
            published -= set(RULE_FIELDS)
        if given - published:
            raise ConfigError("unknown parameters: " + ", ".join(sorted(given - published)))
        if published - given:
            raise ConfigError("missing parameters: " + ", ".join(sorted(published - given)))
        values: dict[str, Any] = {}
        for key in published:
            name = _ATTRIBUTE_NAMES.get(key, key)
            value = raw[key]
            if name == "ladder":
                if not isinstance(value, list):
                    raise ConfigError("ladder must be a list")
                steps = []
                for step in value:
                    if not isinstance(step, Mapping) or set(step) != {"name", "weight_factor_bp", "days"}:
                        raise ConfigError("a ladder step must hold name, weight_factor_bp, days")
                    steps.append(PenaltyStep(**{key: step[key] for key in step}))
                values[name] = tuple(steps)
            elif name in ("split_target_bp", "seed_draw_shares_bp"):
                if not isinstance(value, list):
                    raise ConfigError(f"{name} must be a list")
                values[name] = tuple(value)
            else:
                values[name] = value
        if legacy:
            values.update(invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)
        return cls(**values)


def launch_params() -> EconomyParams:
    """The proposed launch numbers."""
    return EconomyParams()
