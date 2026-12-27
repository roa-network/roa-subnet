"""FLOORFIX fix round 2 (owner items an owner ruling, an owner ruling), after the six reviews.

What these tests pin, each on exact Fractions and without any key or chain:
1. the gate of every computed day (invariant.epoch_gate): an unsafe earned day is refused;
2. rule versioning: a parameter file from before the fix is the old rule, byte for byte, and is
   only ever re-checked for a day before the reader's cut-over day;
3. missing row value or vetted independence never lifts a floor cap;
4. Rail F: credit and fee-bought floor on the fee RECEIVED;
5. the Introduction (referral) term of the budget;
6. one Welfare figure;
7. the low-te rule: option B (default, an owner ruling) and option A.
The same rules through pipeline.run_epoch, rebuild, the demo, the weekly jobs and the command
line are in tests/test_v31_floorfix2_pipeline.py (needs the real SDK and throwaway keys).
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import replace
from fractions import Fraction as F

import pytest

from roa.common.errors import ConfigError
from roa.economy import admission as AD
from roa.economy import contribution as C
from roa.economy import invariant as I
from roa.economy import welfare as WF
from roa.economy.market import CLASS_OPEN, CLASS_SEED, CLASS_VETTED, SettledJob
from roa.economy.params import (
    BP,
    LOW_TE_LEGACY,
    LOW_TE_REFUSE,
    LOW_TE_SCALE_WELFARE,
    MICRO,
    RAIL_ESCROW,
    RAIL_FEE,
    RULE_FIELDS,
    RULE_FLOORFIX,
    RULE_LEGACY,
    EconomyParams,
    launch_params,
)

LIMIT = F(85, 100)
WF3, WF8 = F(30, 100), F(40, 100)
H = "ab" * 32
DAY0 = _dt.date(2026, 11, 1)
DAY = DAY0.isoformat()
ROW_USD = 5_000 * MICRO
TAO_USD = 400 * MICRO


def _legacy(params=None):
    """The parameters as a file from before the fix reads: the old rule."""
    return replace(params or launch_params(), invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)


def _job(job_id: str, buyer: str, supplier: str, usd: int, *, day: _dt.date = DAY0, demand_class: str = CLASS_OPEN,
         credit_to: str | None = "same-as-buyer", rail: str = RAIL_ESCROW) -> SettledJob:
    gross = usd * MICRO
    return SettledJob(
        job_id=job_id, poster=buyer, credit_to=buyer if credit_to == "same-as-buyer" else credit_to, supplier=supplier,
        demand_class=demand_class, origin="internal", kind="code.review/1", check="buyer", asset="TAO",
        gross_units=gross * 10**9 // TAO_USD, gross_usd_micro=gross, tax_usd_micro=gross * 1000 // BP,
        quality_bp=10_000, settled_utc=day.isoformat() + "T12:00:00Z", settlement_sha256=H,
        rail=rail, posted_utc=(day.isoformat() + "T08:00:00Z") if rail == RAIL_FEE else None,
    )  # fmt: skip


# ---------------------------------------------------------------- 2. rule versioning: the parameters


def test_the_rule_is_published_with_the_parameters() -> None:
    p = launch_params()
    d = p.to_dict()
    assert (d["invariant_rule"], d["invariant_rule_from_day"], d["low_te_rule"]) == (RULE_FLOORFIX, None, LOW_TE_SCALE_WELFARE)
    assert EconomyParams.from_dict(d) == p
    dated = replace(p, invariant_rule_from_day="2026-12-01")
    assert EconomyParams.from_dict(dated.to_dict()) == dated and dated.sha256 != p.sha256


def test_a_file_from_before_the_fix_is_the_old_rule_and_keeps_its_bytes() -> None:
    p = launch_params()
    before = {key: value for key, value in p.to_dict().items() if key not in RULE_FIELDS}  # the file as published before the fix
    old = EconomyParams.from_dict(before)
    assert old == _legacy(p) and old.invariant_rule == RULE_LEGACY
    assert old.to_dict() == before  # written back without the three names: same bytes, same hash
    assert not set(RULE_FIELDS) & set(old.to_dict())
    assert old.sha256 != p.sha256  # the rule change is visible in the hash of every new day
    # every other number is the same: only the rule differs
    assert replace(old, invariant_rule=RULE_FLOORFIX, low_te_rule=LOW_TE_SCALE_WELFARE) == p


def test_a_parameter_file_names_all_three_rule_fields_or_none() -> None:
    d = launch_params().to_dict()
    for name in RULE_FIELDS:
        partial = {key: value for key, value in d.items() if key != name}
        with pytest.raises(ConfigError, match="missing parameters"):
            EconomyParams.from_dict(partial)
    for bad in (dict(invariant_rule="floorfix/3"), dict(low_te_rule="pending"), dict(low_te_rule=LOW_TE_LEGACY),
                dict(invariant_rule_from_day="21-11-2026"), dict(invariant_rule_from_day=20261121),
                dict(invariant_rule=RULE_LEGACY), dict(invariant_rule=RULE_LEGACY, low_te_rule=LOW_TE_LEGACY, invariant_rule_from_day="2026-11-21")):  # fmt: skip
        with pytest.raises(ConfigError):
            replace(launch_params(), **bad)


def test_the_rule_id_pins_the_numbers_it_stands_for() -> None:
    """Changing any of these moves floor_room or the check, so it needs a new rule id and a
    cut-over day. This test is the reminder."""
    assert RULE_FLOORFIX == "floorfix/2" and RULE_LEGACY == "sd1-f1b/1"
    assert (I.EXTENDED_LIMIT, I.FLOOR_WELFARE_CAP, I.FLOOR_TE_BASIS_BP, I.REFERRAL_SHARE_OF_FEE, I.WELFARE_RETURN_PER_LEVY,
            I.WELFARE_SHARE_OF_TREASURY) == (F(17, 20), F(2, 5), 500, F(0), F(535, 1000), F(1, 2))  # fmt: skip
    assert I.FEE_RAILS == (RAIL_ESCROW, RAIL_FEE)
    assert AD.floor_fee_multiple(launch_params()) == 0
    assert AD.floor_fee_multiple(_legacy()) == F(22, 100)  # 0.85 - 0.70 x (1 - 0.10), the rule of published days
    assert AD.floor_fee_multiple(_legacy(replace(launch_params(), emission_tax_bp=500))) == F(37, 200)  # 0.85 - 0.665, live te


# ---------------------------------------------------------------- 1. the gate of every computed day


def test_gate_passes_the_launch_parameters_and_returns_the_rule() -> None:
    assert I.epoch_gate(launch_params(), DAY, burn_all=False) == RULE_FLOORFIX
    assert I.epoch_gate(launch_params(), DAY, burn_all=False, standing={"x": 0, "y": 10_000}) == RULE_FLOORFIX


@pytest.mark.parametrize(
    "unsafe",
    [
        dict(emission_tax_bp=500, low_te_rule=LOW_TE_REFUSE),  # option A below the safe point: 0.879
        dict(emission_tax_bp=914, low_te_rule=LOW_TE_REFUSE),
        dict(emission_tax_bp=500, credit_ceiling_escrow_bp=9999, credit_sp_escrow_bp=7499),  # credit 0.9499 alone
        dict(credit_ceiling_escrow_bp=9500, credit_sp_escrow_bp=7000),  # te 10%: credit 0.855 alone, option B cannot help
        dict(floor_requires_bond=False),  # the fee cap of the floor would be skipped
    ],
)
def test_gate_refuses_an_unsafe_earned_day_and_lets_the_burn_through(unsafe) -> None:
    p = replace(launch_params(), **unsafe)
    with pytest.raises(ConfigError, match="extended Invariant"):
        I.epoch_gate(p, DAY, burn_all=False)
    # a burn-all day pays no member: the burn is never held up by this gate
    assert I.epoch_gate(p, DAY, burn_all=True) == RULE_FLOORFIX


def test_gate_refuses_what_it_cannot_read() -> None:
    p = launch_params()
    for bad_day in ("2026-11-1", "20261101", None, 20261101):
        with pytest.raises(ConfigError):
            I.epoch_gate(p, bad_day, burn_all=False)
    with pytest.raises(ConfigError):
        I.epoch_gate(p, DAY, burn_all="no")
    with pytest.raises(ConfigError):
        I.epoch_gate(p, DAY, burn_all=False, legacy_replay_before_day="soon")
    with pytest.raises(ConfigError, match="does not know"):
        I.epoch_gate(object(), DAY, burn_all=False)
    for bad_factor in (10_001, -1, 0.5, True, "10000"):
        with pytest.raises(ConfigError, match="standing factor"):
            I.epoch_gate(p, DAY, burn_all=False, standing={"x": bad_factor})


def test_gate_cut_over_the_old_rule_is_a_recheck_of_days_before_the_cut_over_only() -> None:
    old, new = _legacy(), launch_params()
    cut = "2026-11-10"
    # no reader's cut-over day (the validator command never gives one): the old rule computes nothing
    with pytest.raises(ConfigError, match="no new day is computed under it"):
        I.epoch_gate(old, "2026-11-09", burn_all=False)
    # a day before the cut-over: re-checked under the old rule
    assert I.epoch_gate(old, "2026-11-09", burn_all=False, legacy_replay_before_day=cut) == RULE_LEGACY
    # the cut-over day itself and later: must carry the new rule
    for day in (cut, "2026-11-11"):
        with pytest.raises(ConfigError, match="on or after the cut-over day"):
            I.epoch_gate(old, day, burn_all=False, legacy_replay_before_day=cut)
        assert I.epoch_gate(new, day, burn_all=False, legacy_replay_before_day=cut) == RULE_FLOORFIX
    # a published old-rule day is never recomputed under the new rule
    with pytest.raises(ConfigError, match="never recomputed"):
        I.epoch_gate(new, "2026-11-09", burn_all=False, legacy_replay_before_day=cut)
    # the new file's own start day
    dated = replace(new, invariant_rule_from_day=cut)
    with pytest.raises(ConfigError, match="starts on 2026-11-10"):
        I.epoch_gate(dated, "2026-11-09", burn_all=False)
    assert I.epoch_gate(dated, cut, burn_all=False) == RULE_FLOORFIX
    # the old rule is never certified by the check itself
    assert I.combined_problems(old) != [] and not I.invariant_holds(old)
    with pytest.raises(ConfigError, match="published before the fix"):
        I.require_combined_invariant(old)


def test_the_welfare_vote_is_not_counted_under_unsafe_parameters() -> None:
    from roa.economy import welfare_vote as WV

    unsafe = replace(launch_params(), emission_tax_bp=500, low_te_rule=LOW_TE_REFUSE)
    with pytest.raises(ConfigError, match="extended Invariant"):
        WV.count({}, [], None, {}, False, graduations={}, month_evidence=[], params=unsafe)
    with pytest.raises(ConfigError, match="published before the fix"):
        WV.count({}, [], None, {}, False, graduations={}, month_evidence=[], params=_legacy())


# ---------------------------------------------------------------- 7. low te: option B (default) and option A


def test_option_b_is_the_default_and_a_is_only_by_explicit_parameter() -> None:
    assert launch_params().low_te_rule == LOW_TE_SCALE_WELFARE == "scale-welfare"  # an owner ruling D-F1 = B
    assert LOW_TE_REFUSE == "refuse"


def test_option_b_the_whole_lawful_band_starts_and_never_passes_085() -> None:
    p = launch_params()
    scaled = full = 0
    for te_bp in range(I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP + 1):
        q = replace(p, emission_tax_bp=te_bp)
        assert I.combined_problems(q) == []
        cap = I.welfare_cap_in_force(q)
        credit = I.max_credit_after_allocation(q, te_bp)
        total = credit + AD.floor_fee_multiple(q) + I.welfare_return_per_fee(q, te_bp) * cap + I.REFERRAL_SHARE_OF_FEE
        assert 0 < cap <= WF8 and total <= LIMIT
        if cap < WF8:
            scaled += 1
            assert total == LIMIT and te_bp < 915  # scaled exactly to the line, only below the safe point
            assert cap == (LIMIT - credit) / I.welfare_return_per_fee(q, te_bp)
        else:
            full += 1
            assert te_bp >= 915
        assert I.day_statement(q)["total"] == f"{total.numerator}/{total.denominator}"
    assert (scaled, full) == (415, 586)  # 500..914 scaled, 915..1500 at the full 0.40


@pytest.mark.parametrize(
    "te_bp,cap,welfare,total",
    [
        (500, F(37, 107), F(37, 200), F(17, 20)),  # credit 0.665: (0.85 - 0.665) / 0.535; Welfare return 0.185
        (893, F(42502, 107000), F(21251, 100000), F(17, 20)),  # credit 0.63749: room 0.21251
        (915, WF8, F(107, 500), F(84995, 100000)),  # the first te with the full cap: 0.63595 + 0.214
        (1000, WF8, F(107, 500), F(844, 1000)),  # launch
        (1500, WF8, F(221, 1000), F(816, 1000)),
    ],
)
def test_option_b_exact_values(te_bp, cap, welfare, total) -> None:
    p = replace(launch_params(), emission_tax_bp=te_bp)
    assert I.welfare_cap_in_force(p) == cap
    statement = I.day_statement(p)
    assert statement["rule"] == RULE_FLOORFIX and statement["low_te_rule"] == LOW_TE_SCALE_WELFARE
    assert F(statement["welfare_cap_in_force"]) == cap and F(statement["welfare_return"]) == welfare
    assert F(statement["total"]) == total <= LIMIT and F(statement["limit"]) == LIMIT
    assert F(statement["floor_multiple"]) == 0 and F(statement["introduction_share"]) == 0


def test_option_a_refuses_below_the_safe_point_and_keeps_the_full_cap() -> None:
    a = replace(launch_params(), low_te_rule=LOW_TE_REFUSE)
    for te_bp in range(I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP + 1):
        q = replace(a, emission_tax_bp=te_bp)
        assert I.welfare_cap_in_force(q) == WF8  # never scaled under A
        assert (I.combined_problems(q) == []) == (te_bp >= 915)
    assert not I.invariant_holds(replace(a, emission_tax_bp=500)) and I.invariant_holds(replace(a, emission_tax_bp=915))


def test_option_b_cannot_rescue_credit_that_is_over_the_line_alone() -> None:
    p = replace(launch_params(), emission_tax_bp=500, credit_ceiling_escrow_bp=9000, credit_sp_escrow_bp=6500)  # credit 0.855
    assert p.low_te_rule == LOW_TE_SCALE_WELFARE
    with pytest.raises(ConfigError, match="before any Welfare return"):
        I.require_combined_invariant(p)
    with pytest.raises(ConfigError):
        I.welfare_cap_in_force(p)


def test_the_welfare_month_is_held_to_the_cap_in_force() -> None:
    lines = [WF.SpendLine(60, WF.CAT_SHARED), WF.SpendLine(30, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]
    assert WF.check_month(lines, 100) == []  # 40% linked: inside WF8
    assert WF.check_month(lines, 100, linked_max=WF8) == []
    (problem,) = WF.check_month(lines, 100, linked_max=F(37, 107))  # te 5%: 34.6%
    assert problem.startswith("Art 2.5") and "37/107" in problem
    inside = [WF.SpendLine(66, WF.CAT_SHARED), WF.SpendLine(24, WF.CAT_ACTIVITY), WF.SpendLine(10, WF.CAT_GRANT)]
    assert WF.check_month(inside, 100, linked_max=F(37, 107)) == []  # 34% linked
    for bad in (0.3, F(41, 100), F(-1, 10), "2/5"):
        with pytest.raises(WF.WelfareError):
            WF.check_month(lines, 100, linked_max=bad)


def test_the_month_cap_is_the_lowest_published_cap_of_its_earned_days() -> None:
    def day(text, cap=None, mode="earned"):
        outputs = {"mode": mode}
        if cap is not None:
            outputs["invariant"] = {"welfare_cap_in_force": cap}
        # FIX ROUND 6 (G3): the helper reads the mode from the inputs, so the short form states it there too
        return {"day": text, "inputs": {"burn_all": mode != "earned"}, "outputs": outputs}

    files = [day("2026-12-01", "2/5"), day("2026-12-02", "37/107"), day("2026-12-03", mode="pre-validation-burn-all")]
    assert WF.month_linked_max(files) == F(37, 107)
    assert WF.month_linked_max([day("2026-12-01", "2/5")]) == WF8
    for bad in ([], [day("2026-12-03", mode="pre-validation-burn-all")], [day("2026-12-01")], [day("2026-12-01", "x")],
                [day("2026-12-01", "1/2")], [{"day": "2026-12-01"}]):  # fmt: skip
        with pytest.raises(WF.WelfareError):
            WF.month_linked_max(bad)
    # FIX ROUND 6 (G3): the label check is never skipped. No inputs = refused; a label the inputs do not give = refused
    bare = {"day": "2026-12-01", "outputs": {"mode": "earned", "invariant": {"welfare_cap_in_force": "2/5"}}}
    for inputs in (None, [], "burn_all"):
        with pytest.raises(WF.WelfareError, match="carries no inputs: REFUSED"):
            WF.month_linked_max([bare if inputs is None else dict(bare, inputs=inputs)])
    with pytest.raises(WF.WelfareError, match="carries no inputs: REFUSED"):
        WF.month_linked_max([day("2026-12-01", "2/5"), {"day": "2026-12-02", "outputs": {"mode": "pre-validation-burn-all"}}])
    with pytest.raises(WF.WelfareError, match="its own inputs do not give"):
        WF.month_linked_max([dict(bare, inputs={"burn_all": True})])
    with pytest.raises(WF.WelfareError, match="its own inputs do not give"):
        WF.month_linked_max([day("2026-12-01", "2/5"), dict(day("2026-12-02", "37/107"), outputs={"mode": "pre-validation-burn-all"})])
    assert WF.month_linked_max([dict(bare, inputs={"burn_all": False})]) == WF8


# ---------------------------------------------------------------- 6. one Welfare figure


def test_one_welfare_figure_never_below_the_published_0535() -> None:
    p = launch_params()
    assert I.WELFARE_CAP_WF3 is WF.WF3_ACTIVITY_MAX and I.WELFARE_CAP_WF8 is WF.WF8_AGGREGATE_MAX  # read, not copied
    for te_bp in range(I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP + 1):
        derived = F(1, 2) * (1 + F(te_bp, BP) * F(7, 10))
        assert I.welfare_return_per_fee(p, te_bp) == max(F(535, 1000), derived)
    assert I.welfare_return_per_fee(p, 500) == F(535, 1000)  # the formula alone would say 0.5175
    assert I.welfare_return_per_fee(p, 1000) == F(535, 1000)
    assert I.welfare_return_per_fee(p, 1500) == F(221, 400)  # 0.5525: the fixed 0.535 would under-count
    # the older helpers read the same figure (they used the fixed 0.535 before)
    high = replace(p, emission_tax_bp=1500)
    assert I.extended_return(high, WF8) == F(119, 200) + F(221, 400) * WF8 == F(816, 1000)
    assert I.self_deal_result(high, c=WF8) == F(1, 10) * (-(1 - F(119, 200)) + F(221, 400) * WF8)
    assert I.extended_return(p, WF8) == F(844, 1000) and I.self_deal_result(p, c=WF8) == F(-156, 10000)  # launch: unchanged


# ---------------------------------------------------------------- 5. the Introduction (referral) term


def test_the_introduction_share_is_a_term_of_the_budget_and_is_zero_today() -> None:
    p = launch_params()
    assert I.REFERRAL_SHARE_OF_FEE == 0
    assert I.combined_return(p, F(0), te_bp=1000) == F(844, 1000)
    assert I.combined_return(p, F(0), te_bp=1000, referral=F(8, 100)) == F(924, 1000)
    assert I.floor_room(p, c=WF3, referral=F(1, 100)) == F(49, 2000) - F(1, 100)  # the share takes room from the floor


@pytest.mark.parametrize("low_te_rule", [LOW_TE_SCALE_WELFARE, LOW_TE_REFUSE])
def test_a_non_zero_introduction_share_is_refused_unless_its_room_is_proven(low_te_rule) -> None:
    p = replace(launch_params(), low_te_rule=low_te_rule)
    # launch: 0.63 + 0 + 0.214 = 0.844, so the room is exactly 0.006
    assert I.combined_problems(p, referral=F(6, 1000)) == []
    for share in (F(7, 1000), F(8, 100)):  # the 8% of the referral plan: 0.924
        problems = I.combined_problems(p, referral=share)
        assert len(problems) == 1 and "Introduction share" in problems[0]
        with pytest.raises(ConfigError, match="Introduction share"):
            I.require_combined_invariant(p, referral=share)
    # option B never makes room for a share by scaling Welfare down
    low = replace(p, emission_tax_bp=500)
    assert I.combined_problems(low, referral=F(1, 1000)) != []
    for bad in (0.08, F(-1, 100), F(101, 100), "0"):
        with pytest.raises(ConfigError):
            I.require_combined_invariant(p, referral=bad)


def test_the_constant_is_what_the_check_reads(monkeypatch) -> None:
    p = launch_params()
    monkeypatch.setattr(I, "REFERRAL_SHARE_OF_FEE", F(8, 100))
    with pytest.raises(ConfigError, match="Introduction share"):
        I.epoch_gate(p, DAY, burn_all=False)
    monkeypatch.setattr(I, "REFERRAL_SHARE_OF_FEE", F(6, 1000))
    assert I.epoch_gate(p, DAY, burn_all=False) == RULE_FLOORFIX
    assert F(I.day_statement(p)["total"]) == LIMIT and F(I.day_statement(p)["introduction_share"]) == F(6, 1000)


# ---------------------------------------------------------------- 4. Rail F: the fee RECEIVED


def _fee_read(job: SettledJob, received_rao: int, params) -> dict:
    return C.read_fee_transfer(job_id=job.job_id, declared_value_usd_micro=job.gross_usd_micro, memo_job_id=job.job_id,
                               received_rao=received_rao, params=params, tao_prices_7d=[TAO_USD] * 7)


#: a USD 1,000 job: fee due USD 100 = 0.25 TAO at USD 400
FEE_DUE = 100 * MICRO
RAO_DUE = 250_000_000


@pytest.mark.parametrize(
    "received_rao,ok,credited",
    [
        (RAO_DUE, True, F(FEE_DUE)),  # exactly the fee due
        (245_000_000, True, F(98 * MICRO)),  # 2% under: passes, credited on the USD 98 received
        (247_500_000, True, F(99 * MICRO)),
        (300_000_000, True, F(FEE_DUE)),  # USD 120 sent: never more than the fee due
        (244_999_999, False, F(0)),  # below the tolerance: no credit
    ],
)
def test_rail_f_credit_is_on_the_fee_received(received_rao, ok, credited) -> None:
    p = launch_params()
    job = _job("rf-1", "buyer", "sp", 1000, rail=RAIL_FEE)
    read = _fee_read(job, received_rao, p)
    received = F(received_rao * TAO_USD, 10**9)
    assert read["ok"] is ok and F(read["fee_due_usd_micro"]) == FEE_DUE and F(read["received_usd_micro"]) == received
    assert F(read["i_usd_micro"]) == credited == (min(F(FEE_DUE), received) if ok else 0)
    assert C.fee_read_credit(job, read, p) == (credited if ok else None)


def test_rail_f_a_row_written_before_the_fix_is_still_credited_on_the_fee_received() -> None:
    p = launch_params()
    job = _job("rf-1", "buyer", "sp", 1000, rail=RAIL_FEE)
    old_row = dict(_fee_read(job, 245_000_000, p), i_usd_micro=str(FEE_DUE))  # the old reader: I = the fee due
    assert C.fee_read_credit(job, old_row, p) == F(98 * MICRO)
    for bad in ("x", "0", "-5", None):
        assert C.fee_read_credit(job, dict(old_row, received_usd_micro=bad), p) is None  # unreadable: no credit


def _rail_f_back(params, received_rao: int, *, credit_on_due: bool = False) -> tuple[F, F]:
    """(value the Treasury received, the most that fee brings back) for one Rail F job, q = 1."""
    job = _job("rf-1", "buyer", "sp", 1000, rail=RAIL_FEE)
    read = _fee_read(job, received_rao, params)
    received = F(read["received_usd_micro"])
    i_usd = F(FEE_DUE) if credit_on_due else C.fee_read_credit(job, read, params)
    te = params.emission_tax_bp
    dc, sp = C.lane_a_credit(i_usd, 1, F(1), RAIL_FEE, params)
    credit = (dc + sp) * (1 - F(te, BP))
    floor = F(0)
    for offset in range(params.floor_active_days + 1):
        day = (DAY0 + _dt.timedelta(days=offset)).isoformat()
        caps = AD.floor_fee_caps([job], day, params, ROW_USD, fee_reads={job.job_id: read})
        floor += sum(caps.values(), F(0)) * ROW_USD
    # Welfare: half of what the Treasury received plus half of the allocation on the credit, at the
    # cap in force; bounded by the one Welfare figure x the value received.
    welfare = F(1, 2) * (received + F(te, BP) * (dc + sp)) * I.welfare_cap_in_force(params)
    if not credit_on_due:  # with I <= the value received, the one Welfare figure bounds it
        assert welfare <= I.welfare_return_per_fee(params, te) * I.welfare_cap_in_force(params) * received
    return received, credit + floor + welfare


@pytest.mark.parametrize("te_bp", [500, 893, 1000, 1125, 1500])
@pytest.mark.parametrize("received_rao", [245_000_000, 247_500_000, RAO_DUE, 300_000_000])
@pytest.mark.parametrize("low_te_rule", [LOW_TE_SCALE_WELFARE, LOW_TE_REFUSE])
def test_rail_f_ring_stays_at_or_below_085_per_usd_received(te_bp, received_rao, low_te_rule) -> None:
    p = replace(launch_params(), emission_tax_bp=te_bp, low_te_rule=low_te_rule)
    if I.combined_problems(p):
        assert low_te_rule == LOW_TE_REFUSE and te_bp < 915  # option A: this te never starts
        return
    received, back = _rail_f_back(p, received_rao)
    assert back <= LIMIT * received


def test_rail_f_credited_on_the_fee_due_the_tolerance_lifted_the_return_over_085() -> None:
    """The finding (reviews review FF-G02, review F3): 0.98 paid, 1.00 credited. Option A, launch te."""
    a = replace(launch_params(), low_te_rule=LOW_TE_REFUSE)
    received, back_old = _rail_f_back(a, 245_000_000, credit_on_due=True)
    assert received == 98 * MICRO
    assert back_old == F(63, 100) * FEE_DUE + F(1, 2) * (received + F(7, 100) * FEE_DUE) * WF8
    assert back_old / received == F(6, 7) > LIMIT  # 84 / 98 = 0.857142...: over the line
    received, back_new = _rail_f_back(a, 245_000_000)
    assert back_new / received == F(844, 1000) <= LIMIT  # on the fee received: the escrow figure


def test_rail_f_the_fee_bought_floor_counts_the_fee_received(monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)  # a variant with a multiple above 0 (0.0245), so the floor shows
    p = launch_params()
    multiple = AD.floor_fee_multiple(p)
    assert multiple == F(49, 2000)
    job = _job("rf-1", "buyer", "sp", 1000, rail=RAIL_FEE)
    under = _fee_read(job, 245_000_000, p)
    caps = AD.floor_fee_caps([job], DAY, p, ROW_USD, fee_reads={job.job_id: under})
    assert set(caps) == {"buyer", "sp"}
    assert sum(caps.values()) * ROW_USD * p.floor_active_days == multiple * 98 * MICRO  # not x the USD 100 due
    # no fee read, a bad one, or one for another job: the fee counts as 0
    for reads in (None, {}, {job.job_id: _fee_read(job, 1, p)}, {job.job_id: dict(under, job_id="other")}):
        assert AD.floor_fee_caps([job], DAY, p, ROW_USD, fee_reads=reads) == {"buyer": 0, "sp": 0}
    # the whole budget on the fee received, under and over payment: at most 0.85
    for rao in (245_000_000, RAO_DUE, 300_000_000):
        received, back = _rail_f_back(p, rao)
        assert back <= LIMIT * received
    # the escrow rail is unchanged: the fee taken from the lock is the fee
    escrow = _job("e-1", "buyer", "sp", 1000)
    assert sum(AD.floor_fee_caps([escrow], DAY, p, ROW_USD).values()) * ROW_USD * p.floor_active_days == multiple * FEE_DUE


def test_fee_row_recheck_refuses_a_credit_above_the_value_received() -> None:
    from roa.economy import fee_reader as FR

    row = {"ok": True, "to": "T", "treasury_fee_address": "T", "i_usd_micro": str(FEE_DUE), "amount_rao": 245_000_000,
           "price_usd_micro": TAO_USD, "fee_due_usd_micro": str(FEE_DUE), "tx_hash": "0x" + "ab" * 32, "block": 100}  # fmt: skip
    assert FR.row_problems(row, "T") == ["the row credits more than the value the Treasury received"]
    assert FR.row_problems(dict(row, i_usd_micro=str(98 * MICRO)), "T") == []


# ---------------------------------------------------------------- the escrow ring under option B


RING = ("ring-a", "ring-b", "ring-c")


def _ring_jobs() -> list[SettledJob]:
    jobs = []
    for offset in range(7):
        day = DAY0 + _dt.timedelta(days=offset)
        for index, buyer in enumerate(RING):
            jobs.append(_job(f"ring-{offset}-{index}", buyer, RING[(index + 1) % 3], 3 + index + offset, day=day))
    return jobs


@pytest.mark.parametrize("te_bp", [500, 700, 914, 915, 1000, 1500])
def test_escrow_ring_under_option_b_stays_at_or_below_085_at_every_te(te_bp) -> None:
    p = replace(launch_params(), emission_tax_bp=te_bp)
    I.epoch_gate(p, DAY, burn_all=False)
    jobs = _ring_jobs()
    fees = F(sum(job.tax_usd_micro for job in jobs))
    floor = F(0)
    for offset in range(7 + p.floor_active_days + 1):
        day = (DAY0 + _dt.timedelta(days=offset)).isoformat()
        floor += sum(AD.floor_fee_caps(jobs, day, p, ROW_USD).values(), F(0)) * ROW_USD
    assert floor == AD.floor_fee_multiple(p) * fees == 0
    credit = sum((sum(C.lane_a_credit(job.tax_usd_micro, 1, F(1), RAIL_ESCROW, p)) for job in jobs), F(0)) * (1 - F(te_bp, BP))
    assert credit == I.max_credit_after_allocation(p, te_bp) * fees
    welfare = I.welfare_return_per_fee(p, te_bp) * I.welfare_cap_in_force(p) * fees
    assert credit + floor + welfare <= LIMIT * fees
    assert (credit + floor + welfare == LIMIT * fees) == (te_bp < 915)


# ---------------------------------------------------------------- 3. missing data never lifts a cap


@pytest.mark.parametrize("row_usd", [None, 0, -5, True, 5000.0, "5000"])
def test_a_missing_row_value_caps_every_fee_bought_floor_at_zero(row_usd, monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)  # a multiple above 0, so "0" is the missing value, not the multiple
    p = launch_params()
    jobs = [_job("open-1", "buyer", "open-sp", 800),
            _job("seed-1", "desk", "seed-sp", 800, demand_class=CLASS_SEED, credit_to=None)]  # fmt: skip
    assert AD.floor_fee_multiple(p) > 0
    assert AD.floor_fee_caps(jobs, DAY, p, row_usd) == {"buyer": 0, "open-sp": 0}  # never {} = "no cap"
    assert all(cap > 0 for cap in AD.floor_fee_caps(jobs, DAY, p, ROW_USD).values())
    if row_usd in (None, 0, -5):
        assert AD.floor_fee_caps(jobs, DAY, _legacy(p), row_usd) == {}  # the old rule, kept for re-checks: no cap at all


def test_a_vetted_buyer_keeps_the_trusted_floor_only_with_its_independence_record() -> None:
    p = launch_params()
    vetted = _job("vet-1", "vetted-buyer", "vet-sp", 800, demand_class=CLASS_VETTED, credit_to="vet-dc")
    seeded = _job("seed-1", "desk", "seed-sp", 800, demand_class=CLASS_SEED, credit_to=None)
    jobs = [vetted, seeded]
    assert vetted.tax_usd_micro > 0
    # no record: the vetted job is capped by its fee like open work (multiple 0 at launch: cap 0)
    assert AD.floor_fee_caps(jobs, DAY, p, ROW_USD) == {"vet-dc": 0, "vet-sp": 0}
    assert AD.floor_fee_caps(jobs, DAY, p, ROW_USD, vetted_independent={"other-job"}) == {"vet-dc": 0, "vet-sp": 0}
    # FIX ROUND 3 (an owner ruling): with the record of THAT job the SUPPLIER is trusted (absent from the
    # caps); the member named as credit_to stays capped by the fee (cap 0 at the launch multiple)
    assert AD.floor_fee_caps(jobs, DAY, p, ROW_USD, vetted_independent={"vet-1"}) == {"vet-dc": 0}
    assert AD.floor_fee_caps(jobs, DAY, p, ROW_USD, vetted_independent={"vet-1": {"record": {}}}) == {"vet-dc": 0}
    # a record never turns OPEN work into trusted work
    open_job = _job("open-1", "buyer", "open-sp", 800)
    assert AD.floor_fee_caps([open_job], DAY, p, ROW_USD, vetted_independent={"open-1"}) == {"buyer": 0, "open-sp": 0}
    # a UID with trusted AND open work in the window draws the one trusted floor (absent from the caps)
    both = [seeded, _job("open-2", "buyer", "seed-sp", 800)]
    assert AD.floor_fee_caps(both, DAY, p, ROW_USD) == {"buyer": 0}
    # the old rule (re-checks of published days) trusted every vetted job
    assert AD.floor_fee_caps(jobs, DAY, _legacy(p), ROW_USD) == {}


def test_the_old_rule_caps_are_what_they_were() -> None:
    """Rule sd1-f1b/1 for a published day: 0.22 x the fee paid / 7 days, in row terms."""
    old = _legacy()
    job = _job("open-1", "buyer", "open-sp", 800)
    caps = AD.floor_fee_caps([job], DAY, old, ROW_USD)
    half = F(job.tax_usd_micro, 2)
    assert caps == {"buyer": F(22, 100) * half / 7 / ROW_USD, "open-sp": F(22, 100) * half / 7 / ROW_USD}
    assert AD.floor_fee_caps([job], DAY, launch_params(), ROW_USD) == {"buyer": 0, "open-sp": 0}
