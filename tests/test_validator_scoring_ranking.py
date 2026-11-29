"""Tests for roa.validator.scoring and roa.validator.ranking.

The worked examples of the Incentive Mechanism, section 14, are reproduced exactly.
"""

from fractions import Fraction

import pytest
from bittensor.intents.weights import normalize as sdk_normalize

from roa.validator.ranking import (
    CAP,
    LADDER_TOP,
    U16_MAX,
    CitizenStanding,
    RankingError,
    SeatLimits,
    WeightVector,
    assign_seats,
    build_day,
    ladder_units,
    order_citizens,
    seat_limits,
    seat_shares,
    share_bounds,
    shares_to_units,
)
from roa.validator.scoring import (
    PENALTY_SCORE,
    PENALTY_SUSPENDED,
    CitizenDay,
    DayScore,
    ScoringError,
    ScoringParams,
    percentile_ranks,
    quantize_score,
    round_half_up,
    score_day,
    score_text,
)
from roa.validator.weights import survives_normalize

F = Fraction
NETUID = 7
OWNER_UID = 0


def _score(hotkey, q, v=F(0)):
    return DayScore(hotkey=hotkey, v=F(v), c=F(0), d=F(1), s=F(0), factor=F(1), q=F(q), rest_day=False)


def _world(qs, **standing_fields):
    """Citizens c1, c2, ... with the given smoothed scores, UIDs from 1."""
    standings, scores = [], {}
    for index, q in enumerate(qs):
        hotkey = f"c{index + 1}"
        standings.append(CitizenStanding(hotkey=hotkey, uid=index + 1, citizen_number=index + 1,
                                         oath_block=1000 + index, **standing_fields))
        scores[hotkey] = _score(hotkey, q)
    return standings, scores


# ----------------------------------------------------------------- scoring ----


def test_round_half_up_and_text():
    assert round_half_up(F(5, 2)) == 3 and round_half_up(F(7, 2)) == 4
    assert round_half_up(F(249, 100)) == 2 and round_half_up(F(0)) == 0
    with pytest.raises(ScoringError):
        round_half_up(F(-1, 2))
    assert score_text(F(1, 3)) == "0.333333333"
    assert score_text(F(2, 3)) == "0.666666667"
    assert score_text(F(1)) == "1.000000000"
    assert quantize_score(F(1, 3)) == F(333333333, 10**9)


def test_percentile_rank_rule_of_section_4_4():
    ranks = percentile_ranks({"a": 0, "b": 100, "c": 100, "d": 500, "e": 0})
    # N = 5. zero -> 0. b and c: L = 2, E = 2 -> (2 + 1) / 5. d: L = 4, E = 1 -> 4.5 / 5.
    assert ranks == {"a": F(0), "e": F(0), "b": F(3, 5), "c": F(3, 5), "d": F(9, 10)}
    assert percentile_ranks({"only": 7}) == {"only": F(1, 2)}
    assert percentile_ranks({}) == {}
    with pytest.raises(ScoringError):
        percentile_ranks({"a": -1})


def test_one_very_large_payment_moves_a_citizen_to_the_top_and_no_further():
    small = percentile_ranks({"a": 100, "b": 200, "c": 300})
    huge = percentile_ranks({"a": 100, "b": 200, "c": 300_000_000})
    assert small == huge


def test_worked_example_14_1():
    """S = 0.70 x 0.80 + 0.15 x 0.50 + 0.15 x 1.00 = 0.785; Q = 0.5 x 0.785 + 0.5 x 0.70 = 0.7425."""
    params = ScoringParams()
    s = params.weight_value * F(80, 100) + params.weight_commons * F(50, 100) + params.weight_duty * 1
    assert s == F(785, 1000)
    q = quantize_score(1 * (params.smoothing * s + (1 - params.smoothing) * F(70, 100)))
    assert q == F(7425, 10000) and score_text(q) == "0.742500000"


def test_score_day_end_to_end():
    inputs = [
        CitizenDay("a", value_usd_cents=50_000, commons_points=3, duties_due=4, duties_met=4,
                   previous_q=F(7, 10)),
        CitizenDay("b", value_usd_cents=10_000, commons_points=0, duties_due=4, duties_met=2),
        CitizenDay("c"),
        CitizenDay("d", value_usd_cents=50_000, commons_points=3, penalty=PENALTY_SCORE,
                   previous_q=F(7, 10)),
        CitizenDay("e", value_usd_cents=90_000, penalty=PENALTY_SUSPENDED, previous_q=F(9, 10)),
        CitizenDay("f", value_usd_cents=20_000, previous_q=F(4, 10), rest_day=True),
    ]
    scores = score_day(inputs)
    # c: nothing at all -> V = 0, C = 0, D = 1 (no duty fell due) -> S = 0.15, Q = 0.075
    assert scores["c"].v == 0 and scores["c"].d == 1
    assert scores["c"].s == F(15, 100) and scores["c"].q == F(75, 1000)
    # b: half of its duties met
    assert scores["b"].d == F(1, 2)
    # a and d have the same inputs; d carries a score penalty (factor 0.75)
    assert scores["a"].s == scores["d"].s
    assert scores["d"].q == quantize_score(F(3, 4) * (scores["a"].s / 2 + F(7, 20)))
    assert scores["a"].q == quantize_score(scores["a"].s / 2 + F(7, 20))
    # e is suspended: Q is zero whatever it did
    assert scores["e"].factor == 0 and scores["e"].q == 0
    # f rests: Q is carried over unchanged
    assert scores["f"].q == F(4, 10) and scores["f"].rest_day
    for score in scores.values():
        assert 0 <= score.q <= 1 and 0 <= score.s <= 1
    assert scores["a"].to_dict()["q"] == score_text(scores["a"].q)


def test_scoring_is_the_same_whatever_the_input_order():
    inputs = [CitizenDay(f"h{i}", value_usd_cents=(i * 37) % 11 * 100, commons_points=i % 4,
                         duties_due=3, duties_met=i % 4 if i % 4 <= 3 else 3,
                         previous_q=F(i, 40)) for i in range(30)]
    assert score_day(inputs) == score_day(list(reversed(inputs)))


def test_scoring_refuses_bad_inputs_and_parameters():
    with pytest.raises(ScoringError):
        score_day([CitizenDay("a"), CitizenDay("a")])
    for bad in (
        dict(value_usd_cents=-1),
        dict(value_usd_cents=1.5),
        dict(duties_due=1, duties_met=2),
        dict(previous_q=0.5),
        dict(previous_q=F(3, 2)),
        dict(penalty="warning"),
    ):
        with pytest.raises(ScoringError):
            CitizenDay("a", **bad)
    for bad in (
        dict(weight_value=F(45, 100), weight_commons=F(30, 100), weight_duty=F(25, 100)),
        dict(weight_value=F(85, 100), weight_commons=F(10, 100), weight_duty=F(5, 100)),
        dict(weight_value=F(70, 100), weight_commons=F(26, 100), weight_duty=F(4, 100)),
        dict(weight_value=F(70, 100), weight_commons=F(15, 100), weight_duty=F(10, 100)),
        dict(smoothing=F(8, 10)),
        dict(smoothing=0.5),
    ):
        with pytest.raises(ScoringError):
            ScoringParams(**bad)
    assert ScoringParams(weight_value=F(1, 2), weight_commons=F(1, 4), weight_duty=F(1, 4))


# ------------------------------------------------------------ order, seats ----


def test_ties_go_to_higher_v_then_the_earlier_oath_never_chance():
    standings = [
        CitizenStanding("late", uid=1, citizen_number=1, oath_block=900),
        CitizenStanding("early", uid=2, citizen_number=2, oath_block=100),
        CitizenStanding("valued", uid=3, citizen_number=3, oath_block=950),
        CitizenStanding("top", uid=4, citizen_number=4, oath_block=999),
        CitizenStanding("same-block-b", uid=5, citizen_number=6, oath_block=100, oath_position=4),
    ]
    scores = {
        "late": _score("late", F(1, 2), F(1, 5)),
        "early": _score("early", F(1, 2), F(1, 5)),
        "valued": _score("valued", F(1, 2), F(4, 5)),
        "top": _score("top", F(3, 4)),
        "same-block-b": _score("same-block-b", F(1, 2), F(1, 5)),
    }
    order = [s.hotkey for s in order_citizens(standings, scores)]
    assert order == ["top", "valued", "early", "same-block-b", "late"]
    assert order == [s.hotkey for s in order_citizens(list(reversed(standings)), scores)]


def test_order_refuses_inputs_that_do_not_fit():
    standings, scores = _world([F(1, 2), F(1, 4)])
    with pytest.raises(RankingError):
        order_citizens(standings + [standings[0]], scores)
    with pytest.raises(RankingError):
        order_citizens(standings[:1], scores)
    clash = [standings[0], CitizenStanding("c2", uid=1, citizen_number=2, oath_block=5)]
    with pytest.raises(RankingError):
        order_citizens(clash, scores)


def test_seats_go_to_the_first_twelve_eligible():
    standings, scores = _world([F(20 - i, 20) for i in range(15)])
    standings[1] = CitizenStanding("c2", uid=2, citizen_number=2, oath_block=1001, suspended=True)
    standings[3] = CitizenStanding("c4", uid=4, citizen_number=4, oath_block=1003, rest_day=True)
    standings[5] = CitizenStanding("c6", uid=6, citizen_number=6, oath_block=1005,
                                   liveness_passed=False)
    holders, skipped, empty = assign_seats(order_citizens(standings, scores), SeatLimits())
    assert holders == ["c1", "c3", "c5", "c7", "c8", "c9", "c10", "c11", "c12", "c13", "c14", "c15"]
    assert skipped == [] and empty == 0


@pytest.mark.parametrize("field", ["suspended", "set_weights_recently", "rest_day"])
def test_what_makes_a_citizen_not_eligible(field):
    assert not CitizenStanding("a", 1, 1, 1, **{field: True}).eligible
    assert not CitizenStanding("a", 1, 1, 1, liveness_passed=False).eligible
    assert not CitizenStanding("a", 1, 1, 1, forms_on_file=False).eligible
    assert CitizenStanding("a", 1, 1, 1).eligible


def test_seat_limits_by_day():
    assert seat_limits(1, True) == SeatLimits(None, None)
    assert seat_limits(89, True).founder_cap is None
    assert seat_limits(90, True).founder_cap == 8
    assert seat_limits(179, True).founder_cap == 8
    assert seat_limits(180, True).founder_cap == 6
    assert seat_limits(364, True).founder_cap == 6
    assert seat_limits(365, True).founder_cap == 4
    assert seat_limits(400, False) == SeatLimits(4, 4)


def test_founder_limit_passes_the_seat_to_the_next_eligible_citizen():
    standings = [CitizenStanding(f"f{i}", uid=i, citizen_number=i, oath_block=i, founder_run=True)
                 for i in range(1, 11)]
    standings += [CitizenStanding(f"o{i}", uid=20 + i, citizen_number=20 + i, oath_block=20 + i)
                  for i in range(1, 7)]
    scores = {s.hotkey: _score(s.hotkey, F(90 - index, 100)) for index, s in enumerate(standings)}
    ordered = order_citizens(standings, scores)
    holders, skipped, empty = assign_seats(ordered, SeatLimits(founder_cap=8))
    assert holders == [f"f{i}" for i in range(1, 9)] + ["o1", "o2", "o3", "o4"]
    assert skipped == ["f9", "f10"] and empty == 0
    # a skipped citizen keeps its rank
    result = build_day(netuid=NETUID, day="2027-03-01", standings=standings, scores=scores,
                       owner_uid=OWNER_UID, limits=SeatLimits(founder_cap=8))
    by_hotkey = {row.hotkey: row for row in result.ranking}
    assert by_hotkey["f9"].rank == 9 and by_hotkey["f9"].seat is None
    assert by_hotkey["f9"].skipped_by_limit and by_hotkey["o1"].seat == 9


def test_seat_left_empty_under_a_limit_sends_its_weight_to_the_owner():
    # ten founder-run citizens, two others, cap 8: ten seats are filled, two stay empty
    standings = [CitizenStanding(f"f{i}", uid=i, citizen_number=i, oath_block=i, founder_run=True)
                 for i in range(1, 11)]
    standings += [CitizenStanding(f"o{i}", uid=20 + i, citizen_number=20 + i, oath_block=20 + i)
                  for i in range(1, 3)]
    scores = {s.hotkey: _score(s.hotkey, F(1, 2)) for s in standings}
    holders, skipped, empty = assign_seats(order_citizens(standings, scores),
                                           SeatLimits(founder_cap=8))
    assert len(holders) == 10 and skipped == ["f9", "f10"] and empty == 2
    result = build_day(netuid=NETUID, day="2027-03-01", standings=standings, scores=scores,
                       owner_uid=OWNER_UID, limits=SeatLimits(founder_cap=8))
    assert result.k == 12 and result.empty_seats == 2
    assert result.owner_share == F(2, 24)  # two equal parts of 1/24
    assert result.vector.as_mapping()[OWNER_UID] == result.owner_units > 0
    shares = [row.share for row in result.seat_holders]
    assert sum(shares) + result.owner_share == 1
    # the founder-run seats did not gain from the two empty seats' equal parts
    assert all(share == F(1, 24) + F(1, 20) for share in shares)


def test_operator_limit_after_the_founding_period():
    standings = [CitizenStanding(f"a{i}", uid=i, citizen_number=i, oath_block=i,
                                 operator_group="group-a") for i in range(1, 7)]
    standings += [CitizenStanding(f"b{i}", uid=20 + i, citizen_number=20 + i, oath_block=20 + i,
                                  operator_group=f"solo-{i}") for i in range(1, 10)]
    scores = {s.hotkey: _score(s.hotkey, F(90 - index, 100)) for index, s in enumerate(standings)}
    holders, skipped, empty = assign_seats(order_citizens(standings, scores),
                                           SeatLimits(operator_cap=4))
    assert [h for h in holders if h.startswith("a")] == ["a1", "a2", "a3", "a4"]
    assert skipped == ["a5", "a6"] and len(holders) == 12 and empty == 0


# ------------------------------------------------------------ seat shares ----


def test_worked_example_14_2_twelve_seats():
    """Q from 0.95 down to 0.40 in steps of 0.05."""
    qs = [F(95 - 5 * i, 100) for i in range(12)]
    result = seat_shares([(f"c{i + 1}", q) for i, q in enumerate(qs)])
    assert result.k == 12 and result.owner_share == 0
    assert sum(result.shares.values()) == 1
    assert score_text(result.shares["c1"], 6) == "0.100309"
    assert score_text(result.shares["c6"], 6) == "0.084877"
    assert score_text(result.shares["c12"], 6) == "0.066358"
    units, owner_units = shares_to_units(result.shares, result.owner_share)
    assert (units["c1"], units["c6"], units["c12"], owner_units) == (65_535, 55_453, 43_354, 0)
    assert abs(sum(units.values()) - 653_331) <= 12  # "about 653,331 units"


def test_worked_example_14_3_the_cap():
    """One citizen at 0.99 and eleven at 0.10: 0.225 for the first, 0.070454 for each other."""
    holders = [("c1", F(99, 100))] + [(f"c{i}", F(10, 100)) for i in range(2, 13)]
    result = seat_shares(holders)
    assert result.shares["c1"] == CAP and result.owner_share == 0
    assert sum(result.shares.values()) == 1
    # Each of the eleven others holds exactly (1 - 0.225) / 11 = 31/440 = 0.0704545...
    # The document prints 0.070454: it adds two rounded parts (0.065590 + 0.004864).
    # Rounded once, the exact value is 0.070455. The code keeps the exact fraction.
    for hotkey in (f"c{i}" for i in range(2, 13)):
        assert result.shares[hotkey] == F(31, 440)
        assert score_text(result.shares[hotkey], 6) == "0.070455"
        assert int(result.shares[hotkey] * 10**6) == 70_454
    # the parts the document shows: 0.065590 before the cap, 0.004864 of the excess each
    before = F(1, 24) + F(1, 2) * F(10, 100) / F(209, 100)
    excess = F(1, 24) + F(1, 2) * F(99, 100) / F(209, 100) - CAP
    assert score_text(before, 6) == "0.065590" and score_text(excess, 6) == "0.053509"
    assert score_text(excess / 11, 6) == "0.004864"
    # the highest share is never more than 5.4 times the lowest possible share
    assert CAP / F(1, 24) == F(54, 10)
    assert max(result.shares.values()) / min(result.shares.values()) <= F(54, 10)


def test_worked_example_14_4_one_eligible_citizen():
    result = seat_shares([("only", F(6, 10))])
    assert result.shares == {"only": CAP} and result.owner_share == F(775, 1000)
    units, owner_units = shares_to_units(result.shares, result.owner_share)
    assert owner_units == 65_535 and units["only"] == 19_026


def test_cap_is_applied_again_until_no_share_is_above_it():
    # two very strong citizens and ten weak ones: both end at the cap
    holders = [("a", F(1)), ("b", F(9, 10))] + [(f"c{i}", F(1, 100)) for i in range(10)]
    result = seat_shares(holders)
    assert result.shares["a"] == CAP and result.shares["b"] == CAP
    assert sum(result.shares.values()) + result.owner_share == 1
    assert all(share <= CAP for share in result.shares.values())
    low, high = share_bounds(12)
    assert all(low <= share <= high for share in result.shares.values())


@pytest.mark.parametrize("seats, owner", [(4, F(1, 10)), (3, F(13, 40)), (2, F(11, 20)), (1, F(31, 40))])
def test_four_seats_or_fewer_send_the_rest_to_the_owner(seats, owner):
    result = seat_shares([(f"c{i}", F(1, 2)) for i in range(seats)])
    assert all(share == CAP for share in result.shares.values())
    assert result.owner_share == owner == 1 - seats * CAP


def test_five_equal_seats_fit_under_the_cap():
    result = seat_shares([(f"c{i}", F(1, 2)) for i in range(5)])
    assert all(share == F(1, 5) for share in result.shares.values()) and result.owner_share == 0


def test_sum_of_q_zero_divides_the_score_half_equally():
    result = seat_shares([(f"c{i}", F(0)) for i in range(12)])
    assert all(share == F(1, 12) for share in result.shares.values())


def test_excess_is_divided_equally_when_every_other_score_part_is_zero():
    holders = [("a", F(1))] + [(f"c{i}", F(0)) for i in range(11)]
    result = seat_shares(holders)
    assert result.shares["a"] == CAP
    others = {result.shares[f"c{i}"] for i in range(11)}
    assert others == {(1 - CAP) / 11} and sum(result.shares.values()) == 1


def test_no_seat_at_all_sends_everything_to_the_owner():
    assert seat_shares([]).owner_share == 1
    standings, scores = _world([F(1, 2), F(1, 4)], suspended=True)
    result = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                       owner_uid=OWNER_UID)
    assert result.k == 0 and result.seat_holders == []
    assert result.vector.as_mapping() == {OWNER_UID: 65_535, 1: 2, 2: 1}


def test_share_bounds():
    assert share_bounds(12) == (F(1, 24), CAP)
    assert share_bounds(1) == (CAP, CAP) and share_bounds(2) == (CAP, CAP)
    assert share_bounds(3) == (F(1, 6), CAP)
    with pytest.raises(RankingError):
        share_bounds(0)


@pytest.mark.parametrize("seed", range(40))
def test_shares_always_add_up_and_respect_the_cap(seed):
    import random

    rng = random.Random(seed)  # test data only; the scorer itself uses no randomness
    count = rng.randint(1, 12)
    holders = [(f"c{i}", F(rng.randint(0, 1000), 1000)) for i in range(count)]
    result = seat_shares(holders, empty_seats=rng.randint(0, 12 - count))
    assert sum(result.shares.values()) + result.owner_share == 1
    low, high = share_bounds(result.k)
    assert all(low <= share <= high for share in result.shares.values())
    assert result.owner_share >= 0


# ------------------------------------------------------ ladder and vector ----


def test_no_rest_day_while_a_penalty_or_a_suspension_runs():
    from roa.validator.scoring import PENALTY_SCORE, PENALTY_SUSPENDED, CitizenDay, ScoringError

    for penalty in (PENALTY_SCORE, PENALTY_SUSPENDED):
        with pytest.raises(ScoringError, match="no rest day"):
            CitizenDay(hotkey="c1", rest_day=True, penalty=penalty)
    assert CitizenDay(hotkey="c1", rest_day=True).rest_day is True


def test_ladder_gives_1_to_16_from_the_last_upward_and_17_above():
    outside = [f"c{i}" for i in range(1, 31)]  # thirty citizens outside the seats, best first
    units = ladder_units(outside)
    assert [units[f"c{i}"] for i in range(15, 31)] == list(range(16, 0, -1))
    assert all(units[f"c{i}"] == 17 for i in range(1, 15))
    assert sum(units.values()) == 136 + 14 * 17 == 374  # example 14.2 with the 17-unit rule
    assert units["c30"] == 1  # the lowest-ranked citizen has the smallest entry
    assert units["c15"] == 16 and units["c14"] == 17  # the 16th from the last has its own step


def test_ladder_on_a_full_subnet_totals_4012_units():
    units = ladder_units([f"c{i}" for i in range(244)])
    assert sum(units.values()) == 136 + 228 * 17 == 4_012
    assert min(units.values()) == 1 and max(units.values()) == LADDER_TOP + 1


def test_short_ladders():
    assert ladder_units([]) == {}
    assert ladder_units(["a"]) == {"a": 1}
    assert ladder_units(["a", "b", "c"]) == {"a": 3, "b": 2, "c": 1}
    sixteen = ladder_units([f"c{i}" for i in range(16)])
    assert list(sixteen.values()) == list(range(16, 0, -1))
    seventeen = ladder_units([f"c{i}" for i in range(17)])
    assert list(seventeen.values()) == [17] + list(range(16, 0, -1))


def test_every_ladder_step_is_strictly_below_the_one_above_for_the_last_sixteen():
    units = list(ladder_units([f"c{i}" for i in range(100)]).values())
    tail = units[-17:]  # the last sixteen and the citizen just above them
    assert all(a > b for a, b in zip(tail, tail[1:]))


def test_build_day_full_example():
    """Forty-two citizens: twelve seats (example 14.2) and thirty on the ladder."""
    qs = [F(95 - 5 * i, 100) for i in range(12)] + [F(30 - i, 100) for i in range(30)]
    standings, scores = _world(qs)
    result = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                       owner_uid=OWNER_UID, version_key=3)
    assert [row.rank for row in result.ranking] == list(range(1, 43))
    assert [row.hotkey for row in result.seat_holders] == [f"c{i}" for i in range(1, 13)]
    vector = result.vector.as_mapping()
    assert OWNER_UID not in vector and result.owner_units == 0
    assert (vector[1], vector[6], vector[12]) == (65_535, 55_453, 43_354)
    assert vector[42] == 1 and vector[41] == 2 and vector[27] == 16 and vector[26] == 17 and vector[13] == 17
    assert sum(units for uid, units in vector.items() if uid > 12) == 374
    assert [row.hotkey for row in result.removal_order()] == [f"c{i}" for i in range(42, 26, -1)]
    assert result.vector.version_key == 3
    # the lowest seat is far above the top of the ladder
    assert min(vector[uid] for uid in range(1, 13)) > 16 * 1000
    gazette = result.to_gazette()
    assert gazette["vector_sha256"] == result.vector.sha256
    assert gazette["ranking"][0]["share"] == "0.100308642"
    assert "operator_group" not in str(gazette)
    # the same inputs in another order give the same vector, bit for bit
    again = build_day(netuid=NETUID, day="2026-12-02", standings=list(reversed(standings)),
                      scores=dict(reversed(list(scores.items()))), owner_uid=OWNER_UID,
                      version_key=3)
    assert again.vector == result.vector and again.vector.sha256 == result.vector.sha256


def test_vector_hash_changes_with_any_entry_day_or_version():
    base = WeightVector(NETUID, "2026-12-02", 0, (1, 2), (65_535, 16))
    assert base.sha256 == WeightVector(NETUID, "2026-12-02", 0, (1, 2), (65_535, 16)).sha256
    others = [
        WeightVector(NETUID, "2026-12-02", 0, (1, 2), (65_535, 15)),
        WeightVector(NETUID, "2026-12-03", 0, (1, 2), (65_535, 16)),
        WeightVector(NETUID, "2026-12-02", 1, (1, 2), (65_535, 16)),
        WeightVector(NETUID + 1, "2026-12-02", 0, (1, 2), (65_535, 16)),
        WeightVector(NETUID, "2026-12-02", 0, (1, 3), (65_535, 16)),
    ]
    assert len({base.sha256, *(v.sha256 for v in others)}) == 6


def test_vector_refuses_bad_entries():
    for uids, units in (((2, 1), (1, 1)), ((1, 1), (1, 1)), ((1,), (0,)), ((1,), (65_536,)),
                        ((1, 2), (1,)), ((70_000,), (1,)), ((1,), (1.0,))):
        with pytest.raises(RankingError):
            WeightVector(NETUID, "2026-12-02", 0, uids, units)


def test_owner_uid_cannot_be_a_citizen():
    standings, scores = _world([F(1, 2)])
    with pytest.raises(RankingError):
        build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores, owner_uid=1)


def test_founder_run_share_of_the_vector():
    standings = [CitizenStanding("f", uid=1, citizen_number=1, oath_block=1, founder_run=True),
                 CitizenStanding("o", uid=2, citizen_number=2, oath_block=2)]
    scores = {"f": _score("f", F(1, 2)), "o": _score("o", F(1, 2))}
    result = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                       owner_uid=OWNER_UID)
    total = sum(result.vector.units)
    assert result.founder_run_unit_share() == F(result.vector.as_mapping()[1], total)


# ------------------------------------------- the SDK must not change it ----


def test_every_unit_value_survives_the_sdk_normalize():
    """Section 8.2. For every value u from 1 to 65,535, a vector [65,535, u] comes back
    from the SDK's own normalize() unchanged. Entries of 1 unit are kept."""
    changed = []
    for unit in range(1, U16_MAX + 1):
        uids, values = sdk_normalize([0, 1], [float(U16_MAX), float(unit)])
        if uids != [0, 1] or values != [U16_MAX, unit]:
            changed.append(unit)
    assert changed == []


def test_built_vectors_survive_the_sdk_normalize():
    qs = [F(95 - 5 * i, 100) for i in range(12)] + [F(30 - i, 100) for i in range(30)]
    standings, scores = _world(qs)
    result = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                       owner_uid=OWNER_UID)
    assert survives_normalize(result.vector)
    uids, values = sdk_normalize(list(result.vector.uids), [float(u) for u in result.vector.units])
    assert tuple(uids) == result.vector.uids and tuple(values) == result.vector.units
    assert 1 in values  # the lowest step of the ladder is still there
    # full subnet: 12 seats and 244 citizens on the ladder
    qs = [F(95 - 5 * i, 100) for i in range(12)] + [F(300 - i, 1000) for i in range(244)]
    standings, scores = _world(qs)
    full = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                     owner_uid=OWNER_UID)
    assert len(full.vector.uids) == 256 and survives_normalize(full.vector)
    assert sum(u for uid, u in full.vector.as_mapping().items() if uid > 12) == 4_012


def test_a_vector_whose_largest_entry_is_not_65535_does_not_survive():
    """Why section 8.1 builds in whole units: the SDK rescales anything else."""
    assert not survives_normalize(WeightVector(NETUID, "2026-12-02", 0, (1, 2), (40_000, 16)))
    uids, values = sdk_normalize([1, 2], [40_000.0, 16.0])
    assert values == [65_535, 26]
    assert not survives_normalize(WeightVector(NETUID, "2026-12-02", 0, (), ()))
