"""G13 owner rulings: kappa 0.70 with the alive floor from the admission floor function
(FLOORFIX an owner ruling: no longer 0.22; the floor now shares the 0.85 budget with the Welfare return),
the fee priced at the LOWER of spot and 7-day average, spent = sent to someone else, and the
draw pair rule (a poster's dust alone drops no bidder)."""
from fractions import Fraction

from roa.economy.admission import floor_fee_multiple
from roa.economy.params import MICRO, launch_params
from roa.economy import market as M
from roa.economy import selfdeal
from roa.economy.contribution import read_fee_transfer as _rft
from roa.economy.members import Members

USD = MICRO


def test_kappa_escrow_is_070_and_the_floor_function_shares_the_085_budget():
    # FLOORFIX (an owner ruling): was 0.22 = 0.85 - 0.70 x (1 - 0.10), credit only. Now credit, floor and
    # Welfare return share the 0.85, at the lowest lawful Treasury allocation (5%).
    from roa.economy import invariant as I

    p = launch_params()
    assert (p.credit_dc_escrow_bp, p.credit_sp_escrow_bp, p.credit_ceiling_escrow_bp) == (2500, 4500, 7000)
    floor = floor_fee_multiple(p)
    assert floor != Fraction(22, 100)
    # fix round 2: the Welfare figure is max(0.535, 1/2 x (1 + te x kappa)); at te 5% that is 0.535
    welfare_per_fee = max(Fraction(535, 1000), Fraction(1, 2) * (1 + Fraction(5, 100) * Fraction(7000, 10_000)))
    assert floor == max(Fraction(0), Fraction(85, 100) - Fraction(7000, 10_000) * Fraction(95, 100)
                        - welfare_per_fee * I.FLOOR_WELFARE_CAP)
    assert I.FLOOR_WELFARE_CAP == Fraction(40, 100)  # owner decision an owner ruling: WF8
    assert floor == Fraction(0)  # 0.665 + 0.214 = 0.879: no room for a fee-bought floor
    assert I.combined_problems(p) == []
    # the refusal is pinned here too (review LOW-3): option A at te 5% does not start
    from dataclasses import replace

    from roa.economy.params import LOW_TE_REFUSE

    assert I.combined_problems(replace(p, emission_tax_bp=500, low_te_rule=LOW_TE_REFUSE)) != []
    # option B (default, an owner ruling): te 5% starts, with the Welfare cap in force scaled to 37/107
    assert I.combined_problems(replace(p, emission_tax_bp=500)) == []
    assert I.welfare_cap_in_force(replace(p, emission_tax_bp=500)) == Fraction(37, 107)


def _read(spot):
    p = launch_params()
    return _rft(job_id="j1", declared_value_usd_micro=1000_000_000, memo_job_id="j1",
                received_rao=10**9, params=p, tao_prices_7d=[100_000_000] * 7, tao_spot_usd_micro=spot)


def test_fee_is_priced_at_the_lower_of_spot_and_7_day_average():
    # fee due USD 100 (10% of USD 1,000); 1 TAO sent; 7-day average USD 100
    low = _read(50_000_000)  # spot USD 50: 1 TAO is worth USD 50 -> refused
    assert not low["ok"] and low["price_usd_micro"] == 50_000_000
    assert low["price_source"] == "spot-below-7-day-average"
    assert "the fee transfer is below the Treasury fee due" in low["problems"]
    high = _read(200_000_000)  # spot USD 200: priced at the average USD 100 -> 1 TAO covers USD 100
    assert high["ok"] and high["price_usd_micro"] == 100_000_000
    assert high["price_source"] == "7-day-average-not-above-spot"


def test_bounce_back_is_not_spent():
    a, b, c = "A", "B", "C"
    edge = (a, b, "2026-11-10T00:00:00Z", 30_000_000)
    back = (b, a, "2026-11-11T00:00:00Z", 30_000_000)
    onward = (b, c, "2026-11-11T00:00:00Z", 30_000_000)
    assert selfdeal._received_counts(edge, [edge, back]) is False
    assert selfdeal._received_counts(edge, [edge, onward]) is True


# ---------------------------------------------------------------- draw pair rule
POSTER, B1, B2, B3, MID = "P" * 8, "B" * 8, "C" * 8, "D" * 8, "M" * 8
CLOSE = "2026-11-10T12:00:00Z"
BIDS = {B1: 1, B2: 1, B3: 1}


def _excluded(edges):
    cluster, poster_cluster = M._award_clusters(BIDS, Members([]), POSTER, edges, CLOSE)
    return sorted(s for s in BIDS if cluster[s] == poster_cluster)


def test_poster_dust_drops_no_bidder():
    dust = [[POSTER, B1, "2026-11-09T00:00:00Z", 1 * USD],  # dust straight to a bidder
            [POSTER, MID, "2026-11-09T00:00:00Z", 1 * USD],  # dust to a wallet strongly tied to B2
            [MID, B2, "2026-11-09T01:00:00Z", 30 * USD], [B2, B3, "2026-11-09T02:00:00Z", 1 * USD]]
    assert _excluded(dust) == []


def test_a_transfer_from_the_bidder_to_the_poster_links_it():
    assert _excluded([[B1, POSTER, "2026-11-09T00:00:00Z", 1 * USD]]) == [B1]


def test_poster_to_bidder_of_usd_25_links_it():
    assert _excluded([[POSTER, B2, "2026-11-09T00:00:00Z", 25 * USD]]) == [B2]
    slices = [[POSTER, B3, "2026-11-09T00:00:00Z", 15 * USD], [POSTER, B3, "2026-11-09T01:00:00Z", 10 * USD]]
    assert _excluded(slices) == [B3]  # summed per pair
    assert _excluded([[POSTER, B2, "2026-11-09T00:00:00Z", 25 * USD - 1]]) == []
