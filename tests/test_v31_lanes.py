"""v3.1 scoring by lanes (doc 09 sections 4.2, 5.2 and 8; CN-MI5..MI13, MI24, CN-TX2, CN-JG9).

Replaces the v3 pool tests (floor/supply/demand pools, member cap, 30-day fade, tax withheld from
the whole row): ALIGN-REPORT C6, C7, C13 and the extra differences X1 (te on credit only) and X2
(q formula) found by the v3.1 code-align seat.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import make_world
from roa.economy import contribution as C
from roa.economy import selfdeal as D
from roa.economy.params import RAIL_BURN, RAIL_ESCROW, launch_params
from test_eco_scoring import CREDIT_DAY, DAY, USD, no_pair_cap, shares_for, sj

P = launch_params()
ROW = 1000 * USD  # the dollar value of the day's miner row in these tests


def _scores(**credits):
    """Synthetic day scores: name -> dict of MemberScore fields in USD."""
    out = {}
    for uid, (name, fields) in enumerate(sorted(credits.items()), start=1):
        out[name] = C.MemberScore(hotkey=name, uid=uid, **{k: Fraction(v) * USD for k, v in fields.items()})
    return out


def test_x2_quality_factor_is_zero_below_50_and_full_at_90() -> None:
    q = lambda m: C.quality_factor(m, P)  # noqa: E731
    assert (q(4999), q(5000), q(7000), q(7800), q(9000), q(10000)) == (0, 0, Fraction(1, 2), Fraction(7, 10), 1, 1)


def test_a_job_is_credited_once_when_its_72_hour_hold_ends() -> None:
    world = make_world()
    counted = D.count_jobs([sj(world, "ab", "ann", "bob", usd=100)], world.members, no_pair_cap())
    for day, sp, dc in ((DAY, 0, 0), (CREDIT_DAY, Fraction(45, 10), Fraction(25, 10)), ("2026-11-17", 0, 0)):
        scores = C.score_members(counted, world.members, P, day)
        assert scores[world.addr("bob")].work_open == sp * USD and scores[world.addr("ann")].contribution_open == dc * USD


def test_lane_a_credit_kd_ks_on_both_rails() -> None:
    assert C.lane_a_credit(10 * USD, 1, Fraction(1), RAIL_ESCROW, P) == (Fraction(25, 10) * USD, Fraction(45, 10) * USD)
    assert C.lane_a_credit(10 * USD, 1, Fraction(1, 2), RAIL_BURN, P) == (1 * USD, Fraction(35, 10) * USD)  # C13: 0.10 / 0.70
    assert C.lane_a_credit(10 * USD, 1, Fraction(0), RAIL_ESCROW, P) == (0, 0)  # no DC credit when q = 0
    for rail, kappa in ((RAIL_ESCROW, Fraction(7, 10)), (RAIL_BURN, Fraction(8, 10))):  # kappa < 1: self-trade always loses
        dc, sp = C.lane_a_credit(100 * USD, 1, Fraction(1), rail, P)
        assert dc + sp == kappa * 100 * USD and (dc + sp) * (1 - Fraction(P.emission_tax_bp, 10_000)) < 100 * USD


def test_seeded_tasks_are_lane_b_sp_credit_only() -> None:
    world = make_world()
    scores = C.score_members(D.count_jobs([sj(world, "s1", "ann", "bob", usd=10, cls="seed", quality=9000)], world.members, P), world.members, P, CREDIT_DAY)
    assert scores[world.addr("bob")].work_trusted == 10 * USD
    assert all(s.contribution == 0 for s in scores.values())


def test_x1_the_treasury_gets_te_of_paid_credit_only_and_the_rest_burns() -> None:
    world = make_world()
    empty = shares_for(world, [])
    assert empty.treasury_tax == 0 and empty.burned == 1 - sum(m.share for m in empty.members.values())
    assert any("burned" in note for note in empty.notes)
    one = shares_for(world, [sj(world, "ab", "ann", "bob", usd=100)], params=no_pair_cap())
    paid = Fraction(7, 1000)  # USD 7 of credit on a USD 1,000 row
    assert one.treasury_tax == paid / 10 and one.total() == 1
    bob = one.members[world.addr("bob")]
    assert bob.supply == Fraction(45, 10_000) * Fraction(9, 10) and bob.share == bob.supply + bob.floor
    none = shares_for(world, [sj(world, "ab", "ann", "bob", usd=100)], params=no_pair_cap(), treasury=False)
    assert none.treasury_tax == 0 and any("no Treasury UID" in n for n in none.notes) and none.total() == 1


def test_c6_alive_floor_is_one_unit_each_and_at_most_one_percent() -> None:
    few = C.row_shares(_scores(a={}, b={}), {}, P, True, ROW)
    assert few.members["a"].floor == Fraction(1, 320_000)
    many = {f"m{i}": C.MemberScore(hotkey=f"m{i}", uid=i) for i in range(5000)}
    crowd = C.row_shares(many, {}, P, True, ROW)
    assert sum(m.floor for m in crowd.members.values()) == Fraction(1, 100)
    bonded = C.row_shares(_scores(a={}, b={}), {}, P, True, ROW, floor_eligible=["a"])
    assert bonded.members["b"].floor == 0 and bonded.members["a"].floor > 0
    nobody = C.row_shares(_scores(a={}), {}, P, True, ROW, floor_eligible=[])
    assert any("AF2" in n for n in nobody.notes)


def test_c7_lanes_are_scaled_down_to_their_budgets_never_up() -> None:
    big = C.row_shares(_scores(a={"work_open": 900}, b={"contribution_open": 500}), {}, P, True, ROW)
    a_budget = 1 - Fraction(40, 100) - Fraction(1, 100)
    paid = sum(m.supply + m.demand for m in big.members.values()) / Fraction(9, 10)
    assert paid == a_budget and big.members["a"].cut_open_ceiling > 0
    seeded = C.row_shares(_scores(a={"work_trusted": 900}), {}, P, True, ROW, lane_b_bp=1000)
    assert seeded.members["a"].supply == Fraction(1, 10) * Fraction(9, 10)  # b = 10% in month 9+
    small = C.row_shares(_scores(a={"work_open": 1}), {}, P, True, ROW)
    assert small.members["a"].cut_open_ceiling == 0  # never scaled up


def test_c7_operator_caps_per_cluster() -> None:
    credits = {f"m{i:02d}": {"work_open": 1} for i in range(18)}
    credits["big"] = {"work_open": 300}  # 19 active Operators: the Lane A cap is waived
    waived = C.row_shares(_scores(**credits), {}, P, True, ROW)
    assert waived.members["big"].cut_member_cap == 0 and any("waived" in n for n in waived.notes)
    credits["m18"] = {"work_open": 1}  # the 20th active Operator: the 15% cap binds
    capped = C.row_shares(_scores(**credits), {}, P, True, ROW)
    cap = (1 - Fraction(41, 100)) * Fraction(15, 100)
    assert capped.members["big"].supply == cap * Fraction(9, 10)
    two = C.row_shares(_scores(a={"work_trusted": 350}, b={"work_trusted": 10}), {}, P, True, ROW)
    assert two.members["a"].supply == Fraction(4, 10) * Fraction(3, 4) * Fraction(9, 10)  # max(5%, 1.5/2) of b
    same_operator = C.row_shares(_scores(a={"work_trusted": 350}, b={"work_trusted": 10}), {}, P, True, ROW, clusters={"a": "op", "b": "op"})
    # one active Operator: max(5%, 1.5/1) = 150% of b, so the cap does not bind (the lane budget does)
    assert same_operator.members["a"].cut_member_cap == 0 and same_operator.members["a"].supply == Fraction(35, 100) * Fraction(9, 10)


def test_c12_entrant_lane_cluster_cap_and_task_size() -> None:
    world = make_world()
    jobs = [sj(world, "e1", "ann", "bob", usd=5, cls="seed"), sj(world, "e2", "ann", "bob", usd=6, cls="seed"),
            sj(world, "e3", "ann", "bob", usd=50)]  # fmt: skip
    scores = C.score_members(D.count_jobs(jobs, world.members, P), world.members, P, CREDIT_DAY, entrants=[world.addr("bob")])
    bob = scores[world.addr("bob")]
    assert bob.work_entrant == 5 * USD and bob.work_trusted == 0 and bob.work_open == 0  # USD 6 task and Lane A refused
    entrants = C.row_shares(_scores(a={"work_entrant": 8}, b={"work_entrant": 8}), {}, P, True, ROW, clusters={"a": "op", "b": "op"})
    total = sum(m.supply for m in entrants.members.values()) / Fraction(9, 10)
    assert total == Fraction(10, 1000)  # one cluster of Entrants: USD 10 a day on a USD 1,000 row
    lane = C.row_shares(_scores(a={"work_entrant": 9}, b={"work_entrant": 9}), {}, P, True, 20 * USD)
    assert sum(m.supply for m in lane.members.values()) / Fraction(9, 10) == Fraction(4, 100)  # 10% of b = 4% of M


def test_probation_penalty_and_refusal_without_a_row_value() -> None:
    probation = C.row_shares(_scores(a={"work_open": 80}), {}, P, True, ROW, probation=["addr:a"])
    assert probation.members["a"].supply == Fraction(50, 1000) * Fraction(9, 10)  # USD 50 a day (CN-MI14)
    half = C.row_shares(_scores(a={"work_open": 10}), {"a": 5000}, P, True, ROW)
    assert half.members["a"].supply == Fraction(5, 1000) * Fraction(9, 10) and half.members["a"].cut_penalty == Fraction(5, 1000)
    out = C.row_shares(_scores(a={"work_open": 10}), {"a": 0}, P, True, ROW)
    assert out.members["a"].share == 0 and out.members["a"].floor == 0
    with pytest.raises(C.ScoreError, match="refusing to guess"):
        C.row_shares(_scores(a={"work_open": 10}), {}, P, True, None)


def test_lane_b_share_schedule_from_day_s() -> None:
    # CN-MI8 option C (an owner ruling): the calendar gives only the earliest dates; a cut waits
    # until Lane A has replaced it. Month 4 starts on 2027-02-11 (day 90 from S).
    s = "2026-11-13"
    # no Lane A: b never falls, whatever the calendar says
    for day in ("2026-11-13", "2027-02-10", "2027-02-11", "2027-06-11", "2027-07-11", "2029-01-01"):
        assert C.lane_b_share_bp(s, day, P) == 4000, day
    assert C.lane_b_share_bp(None, "2030-01-01", P) == 4000
    # Lane A replaces it step by step: 5, 10, 15 ... points of the row in the month before
    full = {m: min(10_000, 500 * (m - 2)) for m in range(3, 40)}  # an owner ruling: a month's Lane A is at most 10000 bp
    days = {"2026-11-13": 4000, "2027-02-10": 4000, "2027-02-11": 3500, "2027-06-11": 1500, "2027-07-11": 1000, "2029-01-01": 1000}
    for day, bp in days.items():
        assert C.lane_b_share_bp(s, day, P, full) == bp, day
    # Lane A credit before day S's month 3 cannot pull a cut earlier than the calendar
    assert C.lane_b_share_bp(s, "2027-02-10", P, {1: 9000, 2: 9000, 3: 9000}) == 4000


def test_lane_b_option_c_waits_never_rises_and_calls_the_council() -> None:
    s = "2026-11-13"
    # CG3-6: the month-8 Council cut names the published replacement evidence of month 7
    month = lambda m: C.lane_b_state(s, C_day(s, 30 * (m - 1)), P, history, council, None, None, {7: "ab" * 32})  # noqa: E731
    history, council = {3: 500, 4: 900}, {}  # month 4 cut taken; month 5 needs 1000, has 900
    assert (month(4).b_bp, month(5).b_bp) == (3500, 3500)
    assert [month(m).waiting_months for m in (5, 6, 7)] == [1, 2, 3]
    assert not month(6).council_notice and month(7).council_notice
    assert all(month(m).b_bp >= month(m + 1).b_bp for m in range(1, 12))  # never rises
    # an owner ruling (was: Council decision in month 7, and a bare "cut"): the Council decides only
    # after 3 waiting months (5, 6, 7 -> month 8), and a cut names its evidence hash.
    council = {8: C.COUNCIL_WAIT}
    assert month(8).b_bp == 3500 and month(8).waiting_months == 0 and not month(8).council_notice
    council = {8: C.council_cut("ab" * 32)}
    with pytest.raises(C.ScoreError, match="not replaced"):  # an owner ruling: Council cut without replacement -> refused
        month(8)
    history = {3: 500, 4: 900, 7: 1000}  # replacement met in month 7 -> the month-8 cut with its hash is honoured
    assert month(8).b_bp == 3000 and month(8).waiting_months == 0
    history = {3: 500, 4: 900}
    for early in ({7: C.COUNCIL_WAIT}, {7: C.council_cut("ab" * 32)}):
        council = early
        with pytest.raises(C.ScoreError):
            month(7)
    council = {8: C.COUNCIL_CUT}
    with pytest.raises(C.ScoreError):
        month(8)
    with pytest.raises(C.ScoreError):
        C.lane_b_state(s, s, P, {}, {5: "raise"})


def C_day(start: str, days: int) -> str:
    import datetime as _dt

    return (_dt.date.fromisoformat(start) + _dt.timedelta(days=days)).isoformat()