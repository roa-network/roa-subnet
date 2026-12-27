"""FLOORFIX (owner item an owner ruling, 2026-11-21): credit + alive floor + Welfare return share ONE
budget of 0.85 per USD of Treasury fee (Constitution Art 2.5, CN-MI25, doc 09 s10.5).

Before the fix: floor multiple = 0.85 - 0.63 = 0.22 (credit only) and the Welfare return was
checked against the credit only (0.63 + 0.16 = 0.79). One fee could bring back
0.63 + 0.22 + 0.1605 = 1.0105. Every number below is an exact Fraction.
"""

from __future__ import annotations

import datetime as _dt
import io
from dataclasses import replace
from fractions import Fraction as F

import pytest

from roa.common.errors import ConfigError
from roa.economy import admission as AD
from roa.economy import invariant as I
from roa.economy.market import CLASS_OPEN, CLASS_SEED, SettledJob
from roa.economy.params import BP, LOW_TE_REFUSE, MICRO, RAIL_ESCROW, launch_params

LIMIT = F(85, 100)
WF3, WF8 = F(30, 100), F(40, 100)
H = "ab" * 32


def _old_floor_fee_multiple(params):
    """The rule before the fix (live admission.py 5eb235b4..., lines 281-288), kept for the regression tests."""
    credit = F(params.kappa_bp(RAIL_ESCROW), BP) * (1 - F(params.emission_tax_bp, BP))
    return max(F(0), LIMIT - credit)


# ---------------------------------------------------------------- constants


def test_constants_are_the_published_ones() -> None:
    assert I.WELFARE_CAP_WF3 == WF3 and I.WELFARE_CAP_WF8 == WF8
    assert I.FLOOR_WELFARE_CAP == I.WELFARE_CAP_WF8 == WF8  # owner decision an owner ruling: the strictest bound
    assert I.EXTENDED_LIMIT == LIMIT == AD.FLOOR_INVARIANT_LIMIT
    assert (I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP, I.FLOOR_TE_BASIS_BP) == (500, 1500, 500)
    # the derived Welfare term is the published 0.535 at the launch numbers (doc 09 s10.5)
    assert I.welfare_return_per_fee(launch_params(), 1000) == I.WELFARE_RETURN_PER_LEVY == F(535, 1000)


def test_lawful_te_bounds_are_the_bounds_the_parameters_enforce() -> None:
    p = launch_params()
    for te in (I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP):
        assert replace(p, emission_tax_bp=te).emission_tax_bp == te
    for te in (I.LAWFUL_TE_MIN_BP - 1, I.LAWFUL_TE_MAX_BP + 1):
        with pytest.raises(ConfigError):
            replace(p, emission_tax_bp=te)


# ---------------------------------------------------------------- exact arithmetic, te 5 / 10 / 15 %, both Welfare caps

# (te bp, c) -> (credit, Welfare return, floor room), launch kappa 0.70
EXACT = [
    # te 5%: the Welfare figure is max(0.535, 1/2 x (1 + 0.05 x 0.70) = 0.5175) = 0.535 (fix round 2)
    (500, WF3, F(133, 200), F(321, 2000), F(49, 2000)),  # 0.665 + 0.1605 -> 0.0245
    (1000, WF3, F(63, 100), F(321, 2000), F(119, 2000)),  # 0.63 + 0.1605 -> 0.0595
    (1500, WF3, F(119, 200), F(663, 4000), F(357, 4000)),  # 0.595 + 0.16575 -> 0.08925
    (500, WF8, F(133, 200), F(107, 500), F(0)),  # 0.665 + 0.214 = 0.879 > 0.85 -> 0
    (1000, WF8, F(63, 100), F(107, 500), F(3, 500)),  # 0.63 + 0.214 -> 0.006
    (1500, WF8, F(119, 200), F(221, 1000), F(17, 500)),  # 0.595 + 0.221 -> 0.034
]


@pytest.mark.parametrize("te_bp,c,credit,welfare,room", EXACT)
def test_exact_terms_at_each_te_and_welfare_cap(te_bp, c, credit, welfare, room) -> None:
    p = launch_params()
    assert I.max_credit_after_allocation(p, te_bp) == credit
    assert I.max_welfare_return(p, te_bp, c) == welfare
    assert I.floor_room(p, c=c, te_bp=te_bp) == room
    assert room == max(F(0), LIMIT - credit - welfare)
    total = I.combined_return(p, room, c=c, te_bp=te_bp)
    if room > 0:
        assert total == LIMIT  # the floor takes exactly the room left
    else:
        assert total == credit + welfare > LIMIT  # no room at all: credit + Welfare alone are over


@pytest.mark.parametrize("live_te_bp", [500, 1000, 1500])
def test_the_live_rule_uses_the_lowest_lawful_te_whatever_the_live_te(live_te_bp) -> None:
    p = replace(launch_params(), emission_tax_bp=live_te_bp)
    assert I.floor_te_bp(p) == 500
    assert AD.floor_fee_multiple(p) == I.floor_room(p) == I.floor_room(p, c=I.FLOOR_WELFARE_CAP, te_bp=500)


def test_the_live_rule_at_launch_with_the_constant_as_shipped() -> None:
    p = launch_params()
    # WF8 at the lowest lawful te: credit 0.665 + Welfare 0.214 = 0.879, so a fee buys no floor
    assert AD.floor_fee_multiple(p) == F(0)
    assert I.combined_return(p, F(0)) == F(879, 1000)


@pytest.mark.parametrize("live_te_bp,total", [(1000, F(844, 1000)), (1500, F(816, 1000))])
def test_combined_total_at_the_live_te_as_shipped(live_te_bp, total) -> None:
    """WF8, floor 0: 0.63 + 0.214 = 0.844 at te 10% (today), 0.595 + 0.221 = 0.816 at te 15%."""
    p = replace(launch_params(), emission_tax_bp=live_te_bp)
    assert AD.floor_fee_multiple(p) == F(0)
    assert I.combined_return(p, AD.floor_fee_multiple(p), te_bp=live_te_bp) == total < LIMIT
    I.require_combined_invariant(p)


def test_option_a_a_live_te_below_915_bp_refuses_to_start() -> None:
    """low_te_rule "refuse" (option A, only by explicit parameter since an owner ruling). With the Welfare
    figure max(0.535, formula) the safe point is 0.70 x (1 - te) <= 0.636: te >= 9.15%."""
    p = replace(launch_params(), low_te_rule=LOW_TE_REFUSE)
    I.require_combined_invariant(replace(p, emission_tax_bp=915))
    for te_bp in (914, 893, 500):
        with pytest.raises(ConfigError, match="above 17/20"):
            I.require_combined_invariant(replace(p, emission_tax_bp=te_bp))


@pytest.mark.parametrize("live_te_bp,total", [(500, F(85, 100)), (1000, F(163, 200)), (1500, F(3141, 4000))])
def test_combined_total_at_the_live_te_with_the_wf3_floor(live_te_bp, total) -> None:
    """The WF3 variant (not shipped). Floor 0.0245 (te 5%, WF3): 0.85 at te 5%, 0.815 at te 10%, 0.78525 at te 15%."""
    p = replace(launch_params(), emission_tax_bp=live_te_bp)
    floor = I.floor_room(p, c=WF3)
    assert floor == F(49, 2000)
    assert I.combined_return(p, floor, c=WF3, te_bp=live_te_bp) == total <= LIMIT
    assert I.combined_problems(p, floor=floor, c=WF3) == []


@pytest.mark.parametrize("c", [WF3, WF8])
def test_the_lowest_te_is_the_worst_case_over_the_whole_lawful_band(c) -> None:
    """credit + Welfare falls as te rises, at every basis point from 5% to 15%. (Below te 10% the
    Welfare figure is the flat 0.535, above it 1/2 x (1 + te x kappa): the sum falls in both parts.)"""
    p = launch_params()
    previous = None
    for te_bp in range(I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP + 1):
        now = I.combined_return(p, F(0), c=c, te_bp=te_bp)
        assert previous is None or now < previous
        previous = now
    worst = I.combined_return(p, F(0), c=c, te_bp=I.LAWFUL_TE_MIN_BP)
    floor = I.floor_room(p, c=c, te_bp=I.LAWFUL_TE_MIN_BP)
    for te_bp in range(I.LAWFUL_TE_MIN_BP, I.LAWFUL_TE_MAX_BP + 1):
        assert I.combined_return(p, floor, c=c, te_bp=te_bp) <= worst + floor


# ---------------------------------------------------------------- the one named constant


def test_one_constant_moves_the_floor_rule_and_the_start_up_check(monkeypatch) -> None:
    p = replace(launch_params(), low_te_rule=LOW_TE_REFUSE)  # option A: the check itself decides
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)
    assert AD.floor_fee_multiple(p) == F(49, 2000)
    I.require_combined_invariant(p)  # WF3: starts
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF8)
    assert AD.floor_fee_multiple(p) == F(0)  # WF8: no room at the lowest lawful te
    I.require_combined_invariant(p)  # live te 10%: 0.63 + 0 + 0.214 = 0.844: starts, with no floor
    assert I.combined_return(p, F(0), te_bp=1000) == F(844, 1000)
    # WF8 with the live te lowered to 5%: credit 0.665 + Welfare 0.214 = 0.879 with NO floor: refused
    with pytest.raises(ConfigError, match="above 17/20"):
        I.require_combined_invariant(replace(p, emission_tax_bp=500))
    # the lowest live te that still starts under WF8, option A, is 915 bp (0.70 x (1 - te) <= 0.636)
    assert I.combined_problems(replace(p, emission_tax_bp=915)) == []
    assert I.combined_problems(replace(p, emission_tax_bp=914)) != []


def test_wf8_with_the_te_basis_pinned_at_the_live_te(monkeypatch) -> None:
    """Variant (not shipped): with the te basis pinned at 10%, WF8 leaves a multiple of 0.006."""
    p = replace(launch_params(), low_te_rule=LOW_TE_REFUSE)
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF8)
    monkeypatch.setattr(I, "FLOOR_TE_BASIS_BP", 1000)
    assert AD.floor_fee_multiple(p) == F(3, 500)  # 0.85 - 0.63 - 0.214 = 0.006
    I.require_combined_invariant(p)
    # a pinned basis never under-counts: a live te below the pin is used instead
    low = replace(p, emission_tax_bp=500)
    assert I.floor_te_bp(low) == 500 and AD.floor_fee_multiple(low) == F(0)
    with pytest.raises(ConfigError):
        I.require_combined_invariant(low)


# ---------------------------------------------------------------- regression: the old 0.22 fails


def test_the_old_rule_was_022_and_broke_the_line() -> None:
    p = launch_params()
    old = _old_floor_fee_multiple(p)
    assert old == F(22, 100)
    assert AD.floor_fee_multiple(p) != old and AD.floor_fee_multiple(p) < old
    # 0.63 + 0.22 + 0.1605 = 1.0105 at the live te; 0.665 + 0.22 + 0.1605 = 1.0455 at te 5%
    assert I.combined_return(p, old, c=WF3, te_bp=1000) == F(2021, 2000)
    assert I.combined_return(p, old, c=WF3, te_bp=500) == F(2091, 2000)
    # option A: the drift guard names the multiple (0.22 against a room of 0.0245 under WF3), and
    # the full sum is named as well
    a = replace(p, low_te_rule=LOW_TE_REFUSE)
    drift, total = I.combined_problems(a, floor=old, c=WF3)
    assert "in use, 11/50" in drift and "49/2000" in drift and "drifted" in drift
    assert "alive floor 11/50" in total and "= 2021/2000" in total and "above 17/20" in total
    with pytest.raises(ConfigError, match="refusing to start"):
        I.require_combined_invariant(a, floor=old, c=WF3)
    # option B (default). FIX ROUND 3 (an owner ruling): credit 0.63 + floor 0.22 = 0.85 does not pass
    # 0.85, and before the drift guard this was accepted with a Welfare cap in force of 0. It
    # is refused now: 0.22 is above the room the rule leaves for a fee-bought floor (0 under WF8).
    (drift,) = I.combined_problems(p, floor=old)
    assert "in use, 11/50" in drift and "fee-bought floor, 0:" in drift
    assert I.welfare_cap_in_force(p, floor=old) == 0  # what the scaling alone would have done
    assert I.welfare_cap_in_force(p) == WF8
    # one basis point less te and the old floor is over the line under B as well
    with pytest.raises(ConfigError, match="before any Welfare return"):
        I.require_combined_invariant(replace(p, emission_tax_bp=999), floor=old)


def test_the_start_up_check_reads_the_rule_the_pipeline_uses(monkeypatch) -> None:
    """The check reads admission.floor_fee_multiple itself (no floor is passed in), so a floor
    rule that drifts is judged as the pipeline would use it.

    FIX ROUND 2b (hand-recomputed, the scratch run showed the first version of this test wrong):
    the OLD FORMULA is max(0, 0.85 - credit) at the live te, so credit + floor is EXACTLY 0.85 at
    every te. It is never 'above 0.85 before any Welfare return'. What happens instead:
    - option A (refuse): refused at every te, because the full Welfare return no longer fits;
    - option B (default, an owner ruling): the scaling alone would put the Welfare cap in force at 0 at
      every te (total exactly 17/20). FIX ROUND 3 (an owner ruling): the drift guard refuses it, because
      the multiple is above floor_room (0 under WF8);
    - a CONSTANT 0.22 (a floor that does not follow te) is refused under B at every te as well:
      below 10% for two reasons (the guard, and credit + 0.22 above 0.85), at 10% by the guard."""
    p = launch_params()
    I.require_combined_invariant(p)
    monkeypatch.setattr(AD, "floor_fee_multiple", _old_floor_fee_multiple)
    with pytest.raises(ConfigError, match="alive floor 11/50"):
        I.require_combined_invariant(replace(p, low_te_rule=LOW_TE_REFUSE))
    assert I.day_statement(p)["welfare_cap_in_force"] == "0/1" and I.day_statement(p)["floor_multiple"] == "11/50"
    # te 9.99%: credit 0.7 x 0.9001 = 63007/100000, old formula floor = 21993/100000, sum exactly 17/20
    low = replace(p, emission_tax_bp=999)
    assert _old_floor_fee_multiple(low) == F(21993, 100000)
    assert I.max_credit_after_allocation(low, 999) + _old_floor_fee_multiple(low) == LIMIT
    with pytest.raises(ConfigError, match="alive floor 21993/100000"):  # option A still refuses
        I.require_combined_invariant(replace(low, low_te_rule=LOW_TE_REFUSE))
    # FIX ROUND 3 (an owner ruling): option B refuses it too. The total is exactly 0.85, but the floor
    # would be paid for by Welfare; the drift guard names the multiple.
    (drift,) = I.combined_problems(low)
    assert "in use, 21993/100000" in drift and "drifted" in drift
    with pytest.raises(ConfigError, match="drifted from the budget"):
        I.require_combined_invariant(p)  # and at the launch te, where the old formula gives 0.22
    statement = I.day_statement(low)  # (the statement itself is only arithmetic; the gate runs before it)
    assert statement["welfare_cap_in_force"] == "0/1" and statement["welfare_return"] == "0/1"
    assert statement["floor_multiple"] == "21993/100000" and statement["total"] == "17/20"
    # a floor that does not follow te (the constant 0.22) is over the line under B below te 10%:
    # 63007/100000 + 22/100 = 85007/100000 > 17/20, read through the same pipeline rule
    monkeypatch.setattr(AD, "floor_fee_multiple", lambda params: F(22, 100))
    with pytest.raises(ConfigError, match="alive floor 11/50.*before any Welfare return"):
        I.require_combined_invariant(low)
    # FIX ROUND 3 (an owner ruling): at te 10% the constant gives exactly 0.85. Round 2 let it start with
    # a Welfare cap in force of 0; the drift guard refuses it.
    with pytest.raises(ConfigError, match="in use, 11/50.*drifted from the budget"):
        I.require_combined_invariant(p)
    assert I.welfare_cap_in_force(p) == 0


def test_the_cli_refuses_to_start_on_the_old_rule(monkeypatch) -> None:
    # the CLI module loads the chain code, which needs the real bittensor SDK (skipped where it is absent)
    pytest.importorskip("bittensor.intents", reason="the CLI needs the real bittensor SDK")
    from roa.economy import __main__ as CLI

    out, err = io.StringIO(), io.StringIO()
    assert CLI.main(["params"], stdout=out, stderr=err) == CLI.EXIT_OK and err.getvalue() == ""
    # the old rule read 0.85 - credit at the LIVE te; with a Welfare cap of at least 0 it is over the
    # line whenever te is below 10% (option B) and always under option A. Patch both, as a drift would.
    monkeypatch.setattr(AD, "floor_fee_multiple", lambda params: F(23, 100))
    out, err = io.StringIO(), io.StringIO()
    assert CLI.main(["params"], stdout=out, stderr=err) == CLI.EXIT_ERROR
    assert "extended Invariant" in err.getvalue() and "refusing to start" in err.getvalue()
    assert out.getvalue() == ""


# ---------------------------------------------------------------- fail closed


def test_bad_inputs_refuse() -> None:
    p = launch_params()
    for bad_c in (0.3, 3, F(-1, 10), F(11, 10), "0.30"):
        with pytest.raises(ConfigError):
            I.floor_room(p, c=bad_c)
        with pytest.raises(ConfigError):
            I.require_combined_invariant(p, c=bad_c)
    for bad_te in (499, 1501, 500.0, True, "500"):
        with pytest.raises(ConfigError):
            I.floor_room(p, te_bp=bad_te)
    for bad_floor in (0.02975, F(-1, 100), "0"):
        with pytest.raises(ConfigError):
            I.require_combined_invariant(p, floor=bad_floor)
    with pytest.raises(ConfigError, match="could not be computed"):
        I.require_combined_invariant(object())  # parameters that cannot be read


def test_a_bad_constant_refuses(monkeypatch) -> None:
    p = launch_params()
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", None)
    with pytest.raises(ConfigError):
        AD.floor_fee_multiple(p)
    with pytest.raises(ConfigError):
        I.require_combined_invariant(p)
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", WF3)
    monkeypatch.setattr(I, "FLOOR_TE_BASIS_BP", 400)  # below the lawful minimum
    with pytest.raises(ConfigError):
        AD.floor_fee_multiple(p)


def test_a_higher_kappa_leaves_no_room_for_a_floor() -> None:
    """kappa 0.75 (WF3), option A: at te 5% credit 0.7125 + Welfare 0.1605 = 0.873, so the floor is 0.
    At the live te 10% it still starts (0.675 + 0 + 0.16125 = 0.83625); at a live te of 5% it is refused."""
    p = replace(launch_params(), credit_ceiling_escrow_bp=7500, credit_sp_escrow_bp=5000, low_te_rule=LOW_TE_REFUSE)
    assert I.floor_room(p, c=WF3) == F(0)
    assert I.combined_return(p, F(0), c=WF3) == F(873, 1000)  # at the floor's te basis, 5%
    assert I.combined_return(p, F(0), c=WF3, te_bp=1000) == F(669, 800)
    I.require_combined_invariant(p, floor=F(0), c=WF3)
    with pytest.raises(ConfigError):
        I.require_combined_invariant(replace(p, emission_tax_bp=500), floor=F(0), c=WF3)


# ---------------------------------------------------------------- the ring

DAY0 = _dt.date(2026, 11, 1)
RING = ("ring-a", "ring-b", "ring-c")
ROW_USD = 5_000 * MICRO


def _job(job_id: str, buyer: str, supplier: str, day: _dt.date, usd: int) -> SettledJob:
    gross = usd * MICRO
    return SettledJob(
        job_id=job_id, poster=buyer, credit_to=buyer, supplier=supplier, demand_class=CLASS_OPEN,
        origin="internal", kind="code.review/1", check="buyer", asset="TAO",
        gross_units=gross * 10**9 // (400 * MICRO), gross_usd_micro=gross, tax_usd_micro=gross * 1000 // BP,
        quality_bp=10_000, settled_utc=day.isoformat() + "T12:00:00Z", settlement_sha256=H,
    )  # fmt: skip


def _ring_jobs() -> list[SettledJob]:
    """Three UIDs trade in a ring (a pays b, b pays c, c pays a) every day for 7 days."""
    jobs = []
    for offset in range(7):
        day = DAY0 + _dt.timedelta(days=offset)
        for index, buyer in enumerate(RING):
            supplier = RING[(index + 1) % 3]
            jobs.append(_job(f"ring-{offset}-{index}", buyer, supplier, day, usd=3 + index + offset))
    return jobs


def _ring_floor_usd(params) -> tuple[F, F]:
    """(all Treasury fees of the ring, the most alive floor those fees can ever buy), in USD micro.
    The floor is summed over every day on which any ring fee is still inside the window."""
    jobs = _ring_jobs()
    fees = F(sum(job.tax_usd_micro for job in jobs))
    floor = F(0)
    for offset in range(7 + params.floor_active_days):
        day = (DAY0 + _dt.timedelta(days=offset)).isoformat()
        caps = AD.floor_fee_caps(jobs, day, params, ROW_USD)
        assert set(caps) <= set(RING)
        floor += sum(caps.values(), F(0)) * ROW_USD
    last = (DAY0 + _dt.timedelta(days=7 + params.floor_active_days)).isoformat()
    assert sum(AD.floor_fee_caps(jobs, last, params, ROW_USD).values(), F(0)) == 0  # nothing left in the window
    return fees, floor


@pytest.mark.parametrize("live_te_bp", [500, 1000, 1500])
@pytest.mark.parametrize("c", [WF3, WF8])
def test_ring_credit_plus_floor_plus_welfare_stays_at_or_below_085(live_te_bp, c, monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", c)
    p = replace(launch_params(), emission_tax_bp=live_te_bp, low_te_rule=LOW_TE_REFUSE)  # option A, full cap
    fees, floor = _ring_floor_usd(p)
    assert fees > 0
    assert floor == AD.floor_fee_multiple(p) * fees  # each fee buys the multiple once, never twice
    credit = I.max_credit_after_allocation(p, live_te_bp) * fees  # the most Lane A credit, q = 1, s = 1
    welfare = I.max_welfare_return(p, live_te_bp, c) * fees
    back = credit + floor + welfare
    if c == WF8 and live_te_bp == 500:
        # no floor is paid, but credit + Welfare alone are 0.879: under option A this parameter set never starts
        assert floor == 0 and back == F(879, 1000) * fees
        with pytest.raises(ConfigError):
            I.require_combined_invariant(p)
    else:
        assert back <= LIMIT * fees
        I.require_combined_invariant(p)


def test_ring_on_the_old_rule_was_over_the_line(monkeypatch) -> None:
    p = launch_params()
    monkeypatch.setattr(AD, "floor_fee_multiple", _old_floor_fee_multiple)
    fees, floor = _ring_floor_usd(p)
    assert floor == F(22, 100) * fees
    back = I.max_credit_after_allocation(p, 1000) * fees + floor + I.max_welfare_return(p, 1000, WF3) * fees
    assert back == F(2021, 2000) * fees > LIMIT * fees  # 1.0105 per USD of fee


# ---------------------------------------------------------------- AF2 under WF8: who still draws a floor


def test_af2_under_wf8_the_floor_left_is_the_trusted_one_and_still_needs_bond_and_work() -> None:
    """The arithmetic behind tests/test_v31_admission.py::test_af2_floor_goes_only_to_bonded_...:
    with a multiple of 0 an open-work UID is capped at 0, a seeded-work UID is not capped at all,
    and AF2 (bond AND accepted work lately) still decides who is eligible in the first place."""
    p = launch_params()
    day = DAY0.isoformat()
    open_job = _job("open-1", "buyer", "open-sp", DAY0, usd=800)
    seeded = [replace(_job(f"seed-{name}", "desk", name, DAY0, usd=800), demand_class=CLASS_SEED, credit_to=None, check="judges",
                      tax_usd_micro=0) for name in ("seed-sp", "seed-sp-unbonded")]  # fmt: skip
    jobs = [open_job, *seeded]
    assert AD.floor_fee_multiple(p) == 0 and open_job.tax_usd_micro > 0
    caps = AD.floor_fee_caps(jobs, day, p, ROW_USD)
    assert caps == {"buyer": F(0), "open-sp": F(0)}  # fee-capped at 0; the seeded suppliers are not named
    bonded = ("open-sp", "seed-sp", "idle-bonded")
    assert AD.floor_eligible(bonded, jobs, day, p) == ["open-sp", "seed-sp"]  # no bond or no work: not eligible
    assert AD.floor_eligible((), jobs, day, p) == []
    stale = (DAY0 + _dt.timedelta(days=p.floor_active_days)).isoformat()
    assert AD.floor_eligible(bonded, jobs, stale, p) == []  # the work must be recent
    below_gate = [replace(job, quality_bp=p.quality_gate_bp - 1) for job in jobs]
    assert AD.floor_eligible(bonded, below_gate, day, p) == []  # and accepted
