"""v3.1 code alignment to the v3.1 documents (seat "v3.1 code align to docs", 2026-11-13).

One test (or a few) per difference listed in memory/r99/v31/ALIGN-REPORT.md (C1-C17) and the
extra ones this seat found. Document 00 (canonical numbers) governs; the code follows it.
"""

from __future__ import annotations

import pytest

from _eco_util import H, make_world
from _ops_util import APPROVED
from roa.economy import policing as P
from roa.economy.params import MICRO, EconomyParams
from roa.judges import panel
from roa.judges.budget import Caps
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED
from test_eco_tax_policing_split import _appeal, _book, _endorse_fully, _review
from test_judges_service import PULSE, SEED, build, item, preload
from test_eco_scoring import counted_map, no_pair_cap, sj
from roa.economy import selfdeal as D
from dataclasses import replace


# ---------------------------------------------------------------------------
# C9 appeal timing (CN-PN8): Review FILED within 72 h of the notice, DECIDED in 7 days
# ---------------------------------------------------------------------------


def _p3(world, book):
    bob = world.addr("bob")
    for day in ("2026-11-10", "2026-11-11", "2026-11-12"):
        _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, day))
    p3 = _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-13"))
    assert p3.name == "P3"
    return p3


def test_c9_review_is_filed_within_72_hours_of_the_notice() -> None:
    params = make_world().params
    assert params.review_file_hours == 72 and params.review_decide_days == 7
    assert not hasattr(params, "appeal_hours") and not hasattr(params, "review_file_days")
    world = make_world()
    book, _ = _book(world, bench=True, clusters=21)
    p3 = _p3(world, book)
    start = world.clock.now
    world.clock.now = P.add_hours(start, 72)
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))  # at exactly 72 h: still open
    filed = book.get(p3.decision_id)
    assert filed.decide_by_utc == P.add_hours(world.clock.now, 24 * 7)
    assert filed.to_dict()["decide_by_utc"] == filed.decide_by_utc


def test_c9_review_window_closes_after_72_hours() -> None:
    world = make_world()
    book, _ = _book(world, bench=True, clusters=21)
    p3 = _p3(world, book)
    world.clock.now = P.add_hours(world.clock.now, 73)
    with pytest.raises(P.PolicingError, match="review window has closed"):
        book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))


def test_c9_review_after_a_recompute_counts_from_the_recompute_outcome() -> None:
    world = make_world()
    book, _ = _book(world, bench=True, clusters=21)
    p3 = _p3(world, book)
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_RECOMPUTE))
    assert book.get(p3.decision_id).decide_by_utc is None  # stage 1 has no separate clock
    world.clock.now = P.add_hours(world.clock.now, 24 * 10)  # the recompute is answered 10 days later
    book.review(_review(world, world.desk, p3.decision_id, P.OUTCOME_UPHOLD))
    assert book.get(p3.decision_id).notice == world.clock.now
    world.clock.now = P.add_hours(world.clock.now, 48)
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))  # 48 h after the new notice
    assert book.get(p3.decision_id).status == P.STATUS_UNDER_APPEAL


def test_c9_overdue_reviews_and_the_final_window() -> None:
    world = make_world()
    book, _ = _book(world, bench=True, clusters=21)
    p3 = _p3(world, book)
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))
    decide_by = book.get(p3.decision_id).decide_by_utc
    assert book.overdue_appeals(decide_by) == []
    assert book.overdue_appeals(P.add_hours(decide_by, 1)) == [p3.decision_id]
    world.clock.now = P.add_hours(decide_by, 1)  # decided one hour late: accepted, it was listed as overdue
    book.review([_review(world, book.keys[f"verifiers{i}"], p3.decision_id, P.OUTCOME_UPHOLD) for i in range(3)])
    assert book.overdue_appeals(world.clock.now) == []
    world.clock.now = P.add_hours(world.clock.now, 24 * 7 + 1)  # CN-PN9: the Final is filed within 7 days
    with pytest.raises(P.PolicingError, match="final-appeal window has closed"):
        book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_FINAL))


# ---------------------------------------------------------------------------
# C10 judge panels by job size (CN-JG6..JG8, JG10, JG17, JG18) and C11 samples (CN-JG11, JG12)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value_usd_micro, kw, size, tiers",
    [
        (19_999_999, {}, "micro", ("S", "A", "A")),
        (20 * MICRO, {}, "standard", ("S", "S", "A")),
        (500 * MICRO, {}, "standard", ("S", "S", "A")),
        (500 * MICRO + 1, {}, "large", ("S",) * 5),
        (1 * MICRO, {"dispute": True}, "large", ("S",) * 5),
        (1 * MICRO, {"appeal": True}, "large", ("S",) * 5),
        (5 * MICRO, {"cap_used_bp": 8000}, "micro", ("A", "A", "A")),
        (50 * MICRO, {"cap_used_bp": 8000}, "standard", ("S", "S", "A")),
    ],
)
def test_c10_the_panel_follows_the_job_size(value_usd_micro, kw, size, tiers) -> None:
    plan = panel.panel_plan(value_usd_micro, **kw)
    assert (plan.size, plan.tiers, plan.judged) == (size, tiers, True)


def test_c10_at_the_cap_only_large_jobs_disputes_and_appeals_are_judged() -> None:
    assert not panel.panel_plan(5 * MICRO, cap_used_bp=10_000).judged
    assert not panel.panel_plan(400 * MICRO, cap_used_bp=10_000).judged
    assert panel.panel_plan(501 * MICRO, cap_used_bp=10_000).judged
    assert panel.panel_plan(5 * MICRO, dispute=True, cap_used_bp=10_000).judged
    assert panel.panel_plan(5 * MICRO, appeal=True, cap_used_bp=10_000).judged


def test_c10_fixed_tiers_spread_rule_and_median_of_five() -> None:
    draw = panel.draw_panel("job-9", SEED, APPROVED, tiers=panel.TIERS_LARGE)
    assert len(draw.seats) == 5 and len({s.family_id for s in draw.seats}) == 5
    assert [s.tier for s in draw.seats] == ["S"] * 5 and draw.to_dict()["fixed_tiers"] == ["S"] * 5
    standard = panel.draw_panel("job-9", SEED, APPROVED, tiers=panel.TIERS_STANDARD)
    assert [s.tier for s in standard.seats] == ["S", "S", "A"]
    assert panel.needs_repanel([9000, 6000, 7000]) and not panel.needs_repanel([8500, 6000, 7000])
    assert not panel.needs_repanel([9000, 6000, 7000, 7000, 7000])  # only a 3-seat panel is re-panelled
    assert panel.median_bp([9000, 1000, 5000, 7000, 3000]) == 5000
    with pytest.raises(panel.PanelError):
        panel.median_bp([1, 2, 3, 4])
    params = EconomyParams()
    assert (params.judge_micro_below_usd_micro, params.judge_large_above_usd_micro) == (panel.MICRO_BELOW_USD_MICRO, panel.LARGE_ABOVE_USD_MICRO)


def test_c11_verifier_rescore_and_gold_samples_are_5_percent() -> None:
    params = EconomyParams()
    assert (params.verifier_remark_sample_bp, params.gold_task_bp) == (500, 500)
    assert not hasattr(params, "judge_audit_sample_bp") and not hasattr(params, "judge_single_max_usd_micro")


def _marks(fake, marks: dict[str, float]) -> None:
    for family in APPROVED:
        fake.set(family, {"mark": marks.get(family, 0.7)})


def test_c10_service_standard_job_gets_two_s_and_one_a() -> None:
    service, fake, _, _ = build()
    _marks(fake, {})
    result = service.judge(item("job-1", value_usd_micro=100 * MICRO), PULSE)
    assert result.status == STATUS_JUDGED and result.plan.size == "standard"
    assert [s.tier for s in result.draw.seats] == ["S", "S", "A"] and len(fake.requests) == 3
    assert result.to_dict()["plan"] == {"size": "standard", "tiers": ["S", "S", "A"], "judged": True, "why": "usd-20-to-500"}


def test_c10_service_large_job_and_dispute_get_five_tier_s() -> None:
    service, fake, _, _ = build()
    _marks(fake, {})
    result = service.judge(item("job-2", value_usd_micro=900 * MICRO), PULSE)
    assert result.status == STATUS_JUDGED and len(result.seats) == 5 and result.why == "median-of-five"
    assert {s.tier for s in result.draw.seats} == {"S"}
    dispute = service.judge(item("job-3", value_usd_micro=5 * MICRO, dispute=True), PULSE)
    assert dispute.plan.size == "large" and len(dispute.seats) == 5


def test_c10_service_spread_above_25_points_repanels_with_five_tier_s() -> None:
    service, fake, ledger, _ = build(caps=Caps(item_microusd=600_000))
    first = panel.draw_panel("job-4", SEED, APPROVED, tiers=panel.TIERS_STANDARD)
    spread = dict(zip([s.family_id for s in first.seats], (0.95, 0.55, 0.65)))
    _marks(fake, spread)
    result = service.judge(item("job-4", value_usd_micro=100 * MICRO), PULSE)
    assert result.first_draw is not None and len(result.first_seats) == 3 and len(result.seats) == 5
    repanel = [s.family_id for s in result.seats]
    expected = sorted(int(round(spread.get(f, 0.7) * 10_000)) for f in repanel)[2]
    assert (result.status, result.q_bp, result.why) == (STATUS_JUDGED, expected, "spread-above-25: two tier-S added; median-of-five"), [
        (s.family_id, s.mark_bp, s.source) for s in result.seats
    ]
    assert all(s.source == "drawn" for s in result.seats)
    # owner decision an owner ruling: the first three marks are kept; two further tier-S families are added
    assert [s.family_id for s in result.seats[:3]] == [s.family_id for s in first.seats]
    assert len({s.family_id for s in result.seats}) == 5 and all(s.tier == "S" for s in result.seats[3:])
    record = result.to_dict()
    assert record["first_panel"]["draw"]["item_id"] == "job-4" and len(record["first_panel"]["seats"]) == 3
    assert record["draw"]["item_id"] == "job-4/repanel"
    assert result.cost_microusd == ledger.spent_month()


def test_c10_service_at_80_percent_micro_jobs_get_three_tier_a() -> None:
    caps = Caps(month_microusd=3 * MICRO, day_microusd=3 * MICRO, family_month_bp=10_000)
    service, fake, ledger, _ = build(caps=caps)
    preload(ledger, 2_400_000)
    _marks(fake, {})
    result = service.judge(item("job-5", value_usd_micro=5 * MICRO), PULSE)
    assert result.status == STATUS_JUDGED and [s.tier for s in result.draw.seats] == ["A", "A", "A"]


def test_c10_service_at_the_cap_small_and_large_jobs_wait() -> None:
    caps = Caps(month_microusd=3 * MICRO, day_microusd=3 * MICRO, family_month_bp=10_000)
    service, fake, ledger, _ = build(caps=caps)
    preload(ledger, 2_900_000)
    fake.set("local", {"mark": 0.65})
    small = service.judge(item("job-6", value_usd_micro=5 * MICRO), PULSE)
    assert small.status == STATUS_QUEUED and small.plan is not None and not small.plan.judged
    large = service.judge(item("job-7", value_usd_micro=900 * MICRO), PULSE)
    assert large.status == STATUS_QUEUED and large.q_bp is None and "waits" in large.why
    assert fake.requests == []


# ---------------------------------------------------------------------------
# C8 netting (CN-MI19): rings of up to 4 Operator clusters are netted out
# ---------------------------------------------------------------------------


def test_c8_four_party_ring_is_netted() -> None:
    world = make_world(names=("ann", "bob", "cy", "dee", "eve"))
    jobs = [
        sj(world, "ab", "ann", "bob", usd=100),
        sj(world, "bc", "bob", "cy", usd=90),
        sj(world, "cd", "cy", "dee", usd=80),
        sj(world, "da", "dee", "ann", usd=70),
        sj(world, "ae", "ann", "eve", usd=10),
    ]
    params = no_pair_cap()
    assert params.cycle_max_len == 4
    out = counted_map(D.count_jobs(jobs, world.members, params))
    assert out["ab"][:2] == (30, 30) and out["bc"][:2] == (20, 20) and out["cd"][:2] == (10, 10) and out["da"][:2] == (0, 0)
    assert out["ae"] == (10, 10, ())
    three_only = counted_map(D.count_jobs(jobs, world.members, replace(params, cycle_max_len=3)))
    assert three_only["ab"] == (100, 100, ())  # the v3 code saw no ring here


def test_c8_rings_are_found_between_operator_clusters_not_single_keys() -> None:
    # bob and cy are run by one Operator (one declared group): ann -> bob, cy -> ann is a two-cluster ring
    world = make_world(groups={"bob": "op1", "cy": "op1"})
    jobs = [sj(world, "ab", "ann", "bob", usd=100), sj(world, "ca", "cy", "ann", usd=60)]
    out = counted_map(D.count_jobs(jobs, world.members, no_pair_cap()))
    assert out["ab"] == (40, 40, ("R5-ring",)) and out["ca"] == (0, 0, ("R5-ring",))


# ---------------------------------------------------------------------------
# owner decision an owner ruling items 2-3: the Operator's repayment nets judge fees, is capped at its fee,
# carries a shortfall at most six months, then lapses into contributions; nothing else repays one
# ---------------------------------------------------------------------------

U = MICRO


def test_5968_repayment_nets_judge_fees_for_the_same_calls_and_is_capped_at_the_fee() -> None:
    first = P.repayment_statement("2026-12", infrastructure_usd_micro=130 * U, judge_calls_usd_micro=300 * U,
                                  judge_fees_same_calls_usd_micro=120 * U, operator_fee_usd_micro=165 * U)  # fmt: skip
    assert (first.judge_fees_netted_usd_micro, first.list_usd_micro) == (120 * U, 310 * U)
    assert first.due_usd_micro == 165 * U and first.carried_out == (("2026-12", 145 * U),)
    assert first.repayment(165 * U, "2027-01-10").due_usd_micro == 165 * U
    second = P.repayment_statement("2027-01", infrastructure_usd_micro=130 * U, judge_calls_usd_micro=300 * U,
                                   judge_fees_same_calls_usd_micro=120 * U, operator_fee_usd_micro=165 * U,
                                   carried_in=first.carried_out)  # fmt: skip
    assert second.due_usd_micro == 165 * U  # never more than the fee
    assert second.carried_out == (("2027-01", 290 * U),)  # the oldest shortfall was paid first
    rich = P.repayment_statement("2027-02", infrastructure_usd_micro=130 * U, judge_calls_usd_micro=50 * U,
                                 judge_fees_same_calls_usd_micro=80 * U, operator_fee_usd_micro=1000 * U)  # fmt: skip
    assert (rich.judge_fees_netted_usd_micro, rich.list_usd_micro, rich.due_usd_micro) == (50 * U, 130 * U, 130 * U)
    assert rich.to_dict()["schema"] == "roa.operator-repayment/1"


def test_5968_a_shortfall_lapses_into_contributions_after_six_months() -> None:
    statement = P.repayment_statement("2027-07", infrastructure_usd_micro=0, judge_calls_usd_micro=0,
                                      judge_fees_same_calls_usd_micro=0, operator_fee_usd_micro=10 * U,
                                      carried_in=[("2026-12", 50 * U), ("2027-01", 40 * U), ("2027-03", 5 * U)])  # fmt: skip
    # 2026-12 is 7 months old: lapsed before paying; 2027-01 (6 months) is paid 10 and its rest lapses now
    assert statement.due_usd_micro == 10 * U
    assert statement.lapsed_to_contributions == (("2026-12", 50 * U), ("2027-01", 30 * U))
    assert statement.carried_out == (("2027-03", 5 * U),)
    with pytest.raises(P.PolicingError, match="earlier month"):
        P.repayment_statement("2027-07", infrastructure_usd_micro=0, judge_calls_usd_micro=0, judge_fees_same_calls_usd_micro=0,
                              operator_fee_usd_micro=0, carried_in=[("2027-07", 1)])  # fmt: skip


def test_5968_no_roa_account_repays_a_contribution() -> None:
    from roa.economy import escrow as E
    from roa.economy import mission as MB

    world = make_world()
    world.ledger.deposit(E.TREASURY_MAIN, "TAO", 10**9, world.ref(), source=E.SOURCE_OTHER)
    for category in ("contribution-repayment", "repay contributor costs"):
        with pytest.raises(E.EscrowError, match="never repaid"):
            world.ledger.spend(E.TREASURY_MAIN, "TAO", 1, world.ref(), category, "decision-1")
    with pytest.raises(MB.MissionError, match="never repaid"):
        MB.MissionBudget(77).repay_contribution()
