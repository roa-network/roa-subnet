"""R13 rules of the Gamma Clerk (papers frozen at R13; rulings after R8, after R9, G5 correction).

Every test here must FAIL on the G-B2 Clerk of 23 November (patch 252b9a8c) and pass
on the R13 Clerk.  Fake read-only chain, no network, no keys.  Time is in seconds.
"""

from __future__ import annotations

import inspect
import sys
from itertools import combinations_with_replacement
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _gamma_decider as D  # noqa: E402
import test_gamma_clerk as T  # noqa: E402
from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError, GammaClerk, JobIntent  # noqa: E402

U = GAMMA
raises = T.raises
FAMS = ["anthropic", "openai", "google", "zai", "deepseek"]
BIG = 10**18


def hours(n):
    return n * 3600


VT = hours(1)  # verdict time in the helpers (the refusal is filed at 0)
AT = hours(2)  # appeal filed
DL = hours(10)  # appeal deadline (set by the published dispute procedure)


def disputed(v=100 * U, accepted=20 * U, share=50, stated=100, median=80, sp=2000 * U):
    ch, ck = T.funded(sp=sp)
    ck.reserve(T.intent(v=v), 0)
    ck.open_dispute("j1", accepted, now=0)
    ck.record_verdict("j1", share, now=VT, supplier_stated=stated, median_mark=median)
    return ck


def panel():
    return [{"judge": f"J{i}", "family": FAMS[i]} for i in range(5)]


def appeal(ck, party="supplier", request=100):
    r = ck.file_appeal("j1", party, request, now=AT, deadline=DL)
    ck.seat_appeal_panel("j1", panel(), now=AT)
    return r


def votes(shares, at=None, marks=None, judges=None):
    at = hours(3) if at is None else at
    judges = judges or [f"J{i}" for i in range(len(shares))]
    marks = marks if marks is not None else [80] * len(shares)
    return [{"judge": j, "share": s, "at": at, "mark": m} for j, s, m in zip(judges, shares, marks)]


def seeded(co=(30 * U, 20 * U), v=100 * U):
    ch, ck = T.funded()
    ck.reserve(JobIntent("j1", "p1", v, 0, 500_000, "v1", co), 0)
    return ck


def recovered_job(written=30, signed=20, accepted=20 * U):
    """A refusal filed at 0; the verdict signed at `signed` h (inside the 24 h) and written
    by the Clerk at `written` h, after a restart.  The 168 h cutoff is at hours(168)."""
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    ck.open_dispute("j1", accepted, now=0)
    r = ck.record_verdict("j1", 50, now=hours(written), supplier_stated=100, median_mark=80,
                          signed_at=hours(signed))
    assert r["recovered"] and r["appeal_until"] is None
    return ch, ck


def closed(hk):
    return {"name": GC.EV_CLOSED, "fields": {"netuid": 57, "hotkey": hk}}


# ------------------------------------------------------------ Option A appeal
def test_r13_optA_median_of_five_upheld_only_when_median_moved():
    ck = disputed()  # accepted 20, verdict 50, Supplier stated 100
    appeal(ck, "supplier", 100)
    s = ck.decide_appeal("j1", votes([50, 50, 75, 75, 100]), now=hours(3))
    assert s["appeal"] == "UPHELD" and s["panel_share"] == 75 and s["verdict_share"] == 50
    assert ck.s["jobs"]["j1"]["appeal"]["upholding"] == 3
    assert s["used_part"] == 75 * U and s["disputed_paid"] == 55 * U
    assert s["loser"] == "payer" and s["lock_cancelled"] == 5 * U  # 20 is further from 75 than 100
    assert s["supplier_withheld"] == 0 and s["refund_credit"] == 25 * U
    assert ck.balance("p1") == {"credit": 1920 * U, "backing": 960 * U}
    j = ck.s["jobs"]["j1"]
    behind = sum(p["backing"] for p in j["parts"].values())
    assert ck.balance("p1")["backing"] + behind + ck.s["cancelled_backing"] == 1000 * U


def test_r13_optA_two_of_five_is_lost_and_verdict_stands():
    ck = disputed()
    appeal(ck, "supplier", 100)
    s = ck.decide_appeal("j1", votes([50, 50, 50, 75, 100]), now=hours(3))
    assert s["appeal"] == "LOST" and s["panel_share"] == 50
    assert ck.s["jobs"]["j1"]["appeal"]["upholding"] == 2
    # the Supplier lost the dispute (100 is further from 50 than 20) and its appeal: 5 + 5
    assert s["loser"] == "supplier" and s["supplier_withheld"] == 10 * U
    assert s["lock_cancelled"] == 0 and ck.balance("p1")["credit"] == 1950 * U


def test_r13_optA_vote_outside_verdict_to_request_is_not_valid():
    for bad in ([75, 75, 75, 75, 100], [25, 75, 75, 75, 75]):  # beyond the request / below the verdict
        ck = disputed()
        appeal(ck, "supplier", 75)
        raises(ClerkError, ck.decide_appeal, "j1", votes(bad), hours(3))  # 4 valid: not decided yet
        s = ck.decide_appeal("j1", votes(bad), now=DL + 1)
        assert s["appeal"] == "NO_DECISION" and s["panel_share"] == 50  # no partial median of 75


def test_r13_optA_payer_appeal_moves_down_and_lock_is_returned():
    ck = disputed()
    r = appeal(ck, "payer", 0)
    assert r["amount"] == 5 * U and r["lock_free"] == 5 * U
    assert ck.balance("p1")["credit"] == 1890 * U  # dispute-fee lock and appeal lock, both locked
    s = ck.decide_appeal("j1", votes([0, 25, 25, 50, 50]), now=hours(3))
    assert s["appeal"] == "UPHELD" and s["panel_share"] == 25
    assert s["used_part"] == 25 * U and s["lock_cancelled"] == 0 and s["loser"] == "supplier"
    assert ck.balance("p1")["credit"] == 1975 * U


# ----------------------------------------------------------------------- G1
def test_r13_g1_upheld_appeal_never_worsens_the_share():
    grid = (25, 50, 75)
    for combo in combinations_with_replacement(grid, 5):
        ck = disputed(share=25)
        appeal(ck, "supplier", 75)
        s = ck.decide_appeal("j1", votes(list(combo)), now=hours(3))
        med = sorted(combo)[2]
        assert s["panel_share"] == med and 25 <= s["panel_share"] <= 75
        assert (s["appeal"] == "UPHELD") == (med != 25)
        ck = disputed(share=75)
        appeal(ck, "payer", 25)
        s = ck.decide_appeal("j1", votes(list(combo)), now=hours(3))
        assert s["panel_share"] == med and 25 <= s["panel_share"] <= 75
        assert (s["appeal"] == "UPHELD") == (med != 75)


def test_r13_g1_protects_the_share_only_credit_follows_the_marks():
    late = hours(168) + 1
    # no appeal: verdict 25 on a median mark of 95; the accepted 20 is released and counted on it
    ck = disputed(share=25, median=95)
    ck.close_dispute("j1", now=VT + hours(72) + 1)
    e = ck.enter_score("j1", "accepted", late, BIG, BIG, basis="day7")
    assert e["gross_alpha"] == 8 * U
    # upheld appeal 25 -> 75, the appeal panel's own median mark is 40: the share is better,
    # the credit is 0 (the Clerk never puts a factor of 1 in the place of the mark)
    ck = disputed(share=25, median=95)
    appeal(ck, "supplier", 75)
    s = ck.decide_appeal("j1", votes([75] * 5, marks=[40] * 5), now=hours(3))
    assert s["appeal"] == "UPHELD" and s["panel_share"] == 75
    assert ck.s["jobs"]["j1"]["appeal"]["median_mark"] == 40
    assert ck.enter_score("j1", "disputed", late, BIG, basis="day7")["gross_alpha"] == 0
    assert ck.enter_score("j1", "accepted", late, BIG, BIG, basis="day7")["gross_alpha"] == 0


# ----------------------------------------------------------------------- G2
def test_r13_g2_equal_or_wrong_side_request_refused_at_filing_nothing_touched():
    ck = disputed()  # verdict 50
    before = ck.state()
    for party, req in (("supplier", 50), ("supplier", 25), ("supplier", 0),
                       ("payer", 50), ("payer", 75), ("payer", 100)):
        e = raises(ClerkError, ck.file_appeal, "j1", party, req, AT, DL)
        assert "refused at filing" in str(e)
        assert ck.state() == before  # no lock, no draw, the one appeal not used
    assert ck.s["jobs"]["j1"]["appeal"] is None
    # the 72 hours run on unchanged, and inside them the party may still file its one appeal
    # (an owner ruling: the last instant in time is one second before the 72-hour mark)
    r = ck.file_appeal("j1", "supplier", 75, now=VT + hours(72) - 1, deadline=VT + hours(80))
    assert r["amount"] == 5 * U
    raises(ClerkError, ck.file_appeal, "j1", "payer", 25, VT + hours(72) - 1, VT + hours(80))  # one in all
    ck = disputed()
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 50, AT, DL)
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 75, VT + hours(72), VT + hours(80))


# ----------------------------------------------------------------------- G3
def test_r13_g3_four_valid_votes_is_no_decision_lock_returned_verdict_stands():
    ck = disputed()
    appeal(ck, "payer", 0)
    four = votes([0, 0, 0, 0]) + votes([0], at=DL + 1, judges=["J4"])  # the fifth comes late
    raises(ClerkError, ck.decide_appeal, "j1", four, hours(3))
    s = ck.decide_appeal("j1", four, now=DL + 1)
    assert s["appeal"] == "NO_DECISION" and s["panel_share"] == 50  # no partial median
    assert s["lock_cancelled"] == 0 and s["open_fee"] == 0  # the appeal has not been lost
    assert s["loser"] == "supplier" and s["supplier_withheld"] == 5 * U  # the verdict's fee only
    assert ck.balance("p1")["credit"] == 1950 * U  # both locks back, 50 refunded
    raises(ClerkError, ck.file_appeal, "j1", "payer", 0, DL + 2, DL + 9)  # final for the job


def test_r13_g3_five_different_families_and_one_vote_per_seated_judge():
    ck = disputed()
    ck.file_appeal("j1", "supplier", 100, now=AT, deadline=DL)
    twice = panel()
    twice[4]["family"] = FAMS[0]
    raises(ClerkError, ck.seat_appeal_panel, "j1", twice, AT)  # same family twice
    raises(ClerkError, ck.seat_appeal_panel, "j1", panel()[:4], AT)
    ck.seat_appeal_panel("j1", panel(), now=AT)
    # J0 votes twice, JX was never drawn: 4 valid votes, however many ballots arrive
    v = votes([100, 100, 100, 100], judges=["J0", "J1", "J2", "J3"]) + \
        votes([100, 100], judges=["J0", "JX"])
    raises(ClerkError, ck.decide_appeal, "j1", v, hours(3))
    s = ck.decide_appeal("j1", v, now=DL + 1)
    assert s["appeal"] == "NO_DECISION" and s["panel_share"] == 50 and s["supplier_withheld"] == 5 * U


def test_r13_g3_one_replacement_draw_only():
    ck = disputed()
    appeal(ck, "supplier", 100)
    raises(ClerkError, ck.redraw_appeal_panel, "j1", ["J4"], [{"judge": "J5", "family": FAMS[0]}], AT)
    ck.redraw_appeal_panel("j1", ["J4"], [{"judge": "J5", "family": "moonshot"}], now=hours(4))
    raises(ClerkError, ck.redraw_appeal_panel, "j1", ["J3"], [{"judge": "J6", "family": "mistral"}],
           hours(5))
    old5 = votes([100] * 5, at=hours(5))  # J4 was replaced: its vote is not counted
    raises(ClerkError, ck.decide_appeal, "j1", old5, hours(6))
    new5 = votes([100] * 5, at=hours(5), judges=["J0", "J1", "J2", "J3", "J5"])
    s = ck.decide_appeal("j1", new5, now=hours(6))
    assert s["appeal"] == "UPHELD" and s["panel_share"] == 100


def test_r13_g3_moved_median_needs_five_valid_marks_by_the_deadline():
    ck = disputed()
    appeal(ck, "supplier", 100)
    v = votes([100] * 5, marks=[80, 80, 80, 80, None])
    raises(ClerkError, ck.decide_appeal, "j1", v, hours(3))
    s = ck.decide_appeal("j1", v, now=DL + 1)
    assert s["appeal"] == "NO_DECISION" and s["panel_share"] == 50
    assert s["supplier_withheld"] == 5 * U  # the appeal lock is returned: only the verdict's fee
    ck = disputed()
    appeal(ck, "supplier", 100)
    v = votes([100] * 5)
    v[2]["mark_at"] = DL + 1  # the vote came in time, its mark did not
    s = ck.decide_appeal("j1", v, now=DL + 2)
    assert s["appeal"] == "NO_DECISION" and s["panel_share"] == 50
    ck = disputed()
    appeal(ck, "supplier", 100)
    s = ck.decide_appeal("j1", votes([100] * 5, marks=[60, 70, 80, 90, 100]), now=hours(3))
    assert s["appeal"] == "UPHELD" and ck.s["jobs"]["j1"]["appeal"]["median_mark"] == 80


# -------------------------------------------------------- G4 + Verifier hold
def test_r13_g4_first_usd_1_gets_the_full_hold_no_exception():
    ch, ck = T.funded()
    ck.reserve(T.intent(v=U), 0)  # a first job of USD 1
    s = ck.settle("j1", U, BIG, now=1000)
    assert s["hold_closes"] == 1000 + hours(72)
    raises(ClerkError, ck.release_payout, "j1", "accepted", 1000)
    raises(ClerkError, ck.release_payout, "j1", "accepted", 1000 + hours(72) - 1)
    assert ck.release_payout("j1", "accepted", 1000 + hours(72))["payout_released"]
    # nothing in the Clerk can shorten a hold: no role and no first-amount argument
    assert list(inspect.signature(GammaClerk.release_payout).parameters) == ["self", "job_id", "part", "now"]
    for name, fn in inspect.getmembers(GammaClerk, inspect.isfunction):
        words = name.lower() + " " + " ".join(inspect.signature(fn).parameters).lower()
        assert not any(w in words for w in ("entrant", "zero_hold", "skip_hold", "no_hold"))
    assert GC.HOLD == hours(72)


def test_r13_hold_closes_72h_after_the_later_of_settlement_and_score_entry():
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    s = ck.settle("j1", 100 * U, None, now=1000)  # ledger settlement; the credit is entered later
    assert s["gross_alpha"] == 0 and s["hold_closes"] is None
    assert ck.hold_status("j1", "accepted") == {"opens": 1000, "entered_at": None, "closes": None,
                                                "payout_released": False}
    raises(ClerkError, ck.release_payout, "j1", "accepted", 1000 + hours(500))  # no score entry yet
    t2 = 1000 + hours(50)
    e = ck.enter_score("j1", "accepted", t2, BIG)
    assert e["gross_alpha"] == 40 * U and e["hold_closes"] == t2 + hours(72)
    again = ck.enter_score("j1", "accepted", t2 + 5, 1)  # a repeat changes nothing
    assert again["replay"] and again["gross_alpha"] == 40 * U and again["hold_closes"] == t2 + hours(72)
    raises(ClerkError, ck.release_payout, "j1", "accepted", 1000 + hours(72) + 1)  # flat 72 h is not enough
    raises(ClerkError, ck.release_payout, "j1", "accepted", t2 + hours(72) - 1)
    assert ck.release_payout("j1", "accepted", t2 + hours(72))["payout_released"]
    raises(ClerkError, ck.enter_score, "j1", "disputed", t2, BIG)  # a part must be settled first


# ------------------------------------------------------------- 24 h timeout
def test_r13_24h_timeout_settles_in_the_ledger_and_pays_nothing_yet():
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    ck.open_dispute("j1", 20 * U, now=0)
    raises(ClerkError, ck.timeout_dispute, "j1", hours(24))  # a verdict at 24 h exactly is in time
    raises(ClerkError, ck.record_verdict, "j1", 50, hours(24) + 1)  # after it: no verdict
    s = ck.timeout_dispute("j1", now=hours(24) + 1)
    assert s["outcome"] == "timeout" and s["paid_value"] == 20 * U and s["refund_credit"] == 80 * U
    assert s["lock_cancelled"] == 0 and s["supplier_withheld"] == 0 and s["open_fee"] == 0
    assert ck.balance("p1")["credit"] == 1980 * U
    p = ck.s["jobs"]["j1"]["parts"]["accepted"]
    assert p["settled_at"] == hours(24) + 1 and p["entered_at"] is None and p["gross_alpha"] == 0
    raises(ClerkError, ck.release_payout, "j1", "accepted", hours(24) + 1 + hours(72))
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 100, hours(25), hours(30))  # not appealable
    raises(ClerkError, ck.enter_score, "j1", "accepted", hours(168), BIG, 0, "day7")  # still waited for
    e = ck.enter_score("j1", "accepted", hours(168) + 1, BIG, basis="day7")
    assert e["gross_alpha"] == 8 * U and e["hold_closes"] == hours(168) + 1 + hours(72)


# ------------------------------------------------------------------ G5, cutoff
def test_r13_g5_mark_cutoff_is_refusal_filing_plus_168h_cutoff_included():
    def timed_out():
        ch, ck = T.funded()
        ck.reserve(T.intent(v=100 * U), 0)
        ck.open_dispute("j1", 20 * U, now=0)
        ck.timeout_dispute("j1", now=hours(25))
        return ck
    ck = timed_out()
    e = ck.enter_score("j1", "accepted", hours(168), 3 * U, basis="mark", mark_at=hours(168))
    assert e["gross_alpha"] == 3 * U and e["basis"] == "mark"
    ck = timed_out()
    raises(ClerkError, ck.enter_score, "j1", "accepted", hours(168) + 1, 3 * U, 0, "mark", hours(168) + 1)
    e = ck.enter_score("j1", "accepted", hours(168) + 1, BIG, basis="day7")
    late = ck.enter_score("j1", "accepted", hours(200), 3 * U, basis="mark", mark_at=hours(200))
    assert late["replay"] and late["gross_alpha"] == e["gross_alpha"] == 8 * U  # final
    # the 168 h run from the filing of the refusal, not from the verdict
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    ck.open_dispute("j1", 20 * U, now=0)
    ck.record_verdict("j1", 50, now=hours(20), median_mark=80)
    raises(ClerkError, ck.enter_score, "j1", "accepted", hours(170), BIG, BIG, "mark", hours(170))
    assert GC.MARK_WAIT == hours(168)


def test_r13_g5_timeout_pays_no_co_result():
    ck = seeded()  # lead 50, co-results 30 and 20
    assert ck.s["jobs"]["j1"]["lead_value"] == 50 * U
    ck.open_dispute("j1", 10 * U, now=0)
    s = ck.timeout_dispute("j1", now=hours(24) + 1)
    assert s["paid_value"] == 10 * U and s["refund_credit"] == 90 * U
    assert [c["state"] for c in ck.s["jobs"]["j1"]["co"]] == ["RETURNED", "RETURNED"]
    assert ck.balance("p1")["credit"] == 1990 * U
    r = ck.settle_co_result("j1", 0, hours(30), mark=95, mark_at=hours(30), policy_alpha=BIG)
    assert r["replay"] and r["state"] == "RETURNED"  # a later mark changes nothing
    assert sorted(ck.s["jobs"]["j1"]["parts"]) == ["accepted"]


def test_r13_g5_co_result_mark_waits_168h_from_plain_acceptance():
    ck = seeded()
    t0 = 1000
    ck.settle("j1", 50 * U, BIG, now=t0)  # the requester accepts the lead's delivery
    raises(ClerkError, ck.settle_co_result, "j1", 0, t0 + hours(10))  # still inside its 7 days
    cut = t0 + hours(168)
    a = ck.settle_co_result("j1", 0, cut, mark=80, mark_at=cut, policy_alpha=BIG)  # cutoff included
    assert a["state"] == "USED" and a["gross_alpha"] == 12 * U
    assert ck.s["jobs"]["j1"]["parts"]["co1"]["hold_closes"] == cut + hours(72)
    raises(ClerkError, ck.settle_co_result, "j1", 1, cut + 1, 80, cut + 1, BIG)  # the mark came late
    b = ck.settle_co_result("j1", 1, cut + 1)
    assert b["state"] == "RETURNED" and b["gross_alpha"] == 0
    again = ck.settle_co_result("j1", 1, cut + 9, mark=99, mark_at=cut + 9, policy_alpha=BIG)
    assert again["replay"] and again["state"] == "RETURNED"
    assert ck.balance("p1")["credit"] == 1920 * U  # only the 20 of the unmarked part came back
    ck = seeded()
    ck.settle("j1", 50 * U, BIG, now=t0)
    c = ck.settle_co_result("j1", 0, t0 + 5, mark=50, mark_at=t0 + 5, policy_alpha=BIG)
    assert c["state"] == "RETURNED"  # a mark of exactly 50: credit 0, nothing used up


def test_r13_g5_leftovers_are_rounded_down_and_never_paid_out():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 7, 3 * U))
    ch.add(T.spend("p1", T.PUB, 3 * U))
    ch.finalize(); ck.sync()
    ck.reserve(JobIntent("j1", "p1", 3 * U, 0, 0, "v1", (U, U)), 0)
    j = ck.s["jobs"]["j1"]
    backs = [j["lead_backing"]] + [c["backing"] for c in j["co"]]
    assert backs == [2, 2, 2] and ck.s["rounding_alpha"] == 1  # 7 = 2 + 2 + 2, 1 behind no part
    g = ck.settle("j1", U, BIG, now=0)["gross_alpha"]
    g += ck.settle_co_result("j1", 0, 5, mark=90, mark_at=5, policy_alpha=BIG)["gross_alpha"]
    g += ck.settle_co_result("j1", 1, 5, mark=90, mark_at=5, policy_alpha=BIG)["gross_alpha"]
    assert g == 3  # each part under floor(0.80 x 2) = 1; never floor(0.80 x 7) = 5
    assert ck.balance("p1") == {"credit": 0, "backing": 0}  # the leftover is nobody's
    assert ck.s["treasury_alpha"] == 0  # 10% of 1, rounded down


def test_r13_caps_are_per_slice_no_slice_uses_room_another_leaves():
    ck = disputed(accepted=50 * U, share=25, median=30)  # 25 released, 25 accepted but not released
    e = ck.enter_score("j1", "accepted", hours(168) + 1, BIG, BIG, basis="day7")
    sl = {x["slice"]: x for x in e["slices"]}
    assert sl["released"]["gross_alpha"] == 0  # counted on the panel's median of 30
    assert sl["unreleased"]["cap"] == 10 * U and sl["unreleased"]["gross_alpha"] == 10 * U
    assert e["gross_alpha"] == 10 * U and e["cap"] == 20 * U  # the 10 the other slice left is not used


# ------------------------------------------------- ONE STEP, locks, open fee
def test_r13_disputed_part_is_held_then_settled_in_one_step():
    ck = disputed()
    j = ck.s["jobs"]["j1"]
    assert j["parts"]["accepted"]["settled_at"] == VT and "disputed" not in j["parts"]
    assert ck.balance("p1")["credit"] == 1895 * U  # nothing refunded, the lock stays locked
    raises(ClerkError, ck.close_dispute, "j1", VT + hours(72) - 1)  # an appeal may still come
    s = ck.close_dispute("j1", now=VT + hours(72) + 1)
    j = ck.s["jobs"]["j1"]
    assert j["parts"]["disputed"]["settled_at"] == VT + hours(72) + 1
    assert j["parts"]["disputed"]["value"] == 30 * U and j["parts"]["disputed"]["entered_at"] is None
    assert s["refund_credit"] == 50 * U and ck.balance("p1")["credit"] == 1950 * U
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 100, VT + hours(72) + 2, VT + hours(90))
    raises(ClerkError, ck.release_payout, "j1", "disputed", VT + hours(500))  # to settle is not to pay
    e = ck.enter_score("j1", "disputed", VT + hours(80), BIG, basis="mark", mark_at=hours(70))
    assert e["hold_closes"] == VT + hours(80) + hours(72)
    ck = disputed()
    appeal(ck, "supplier", 100)
    raises(ClerkError, ck.close_dispute, "j1", VT + hours(72) + 1)  # an open appeal ends first
    s = ck.decide_appeal("j1", votes([50] * 5), now=hours(3))  # ended before the 72 h are over
    assert ck.s["jobs"]["j1"]["parts"]["disputed"]["settled_at"] == hours(3)  # none of it waits longer
    assert ck.balance("p1")["credit"] == 1950 * U


def test_r13_lost_payer_appeal_fee_first_appeal_lock_second_then_open_fee():
    ck = disputed(accepted=0, share=75, sp=100 * U)  # a payer with no free service credit
    r = appeal(ck, "payer", 50)
    assert r["lock_free"] == 0 and r["lock_job"] == 5 * U and r["uncovered"] == 0
    s = ck.decide_appeal("j1", votes([75] * 5), now=hours(3))
    assert s["appeal"] == "LOST" and s["loser"] == "payer"
    assert s["lock_cancelled"] == 10 * U and s["refund_credit"] == 15 * U and s["open_fee"] == 0
    assert ck.balance("p1")["credit"] == 15 * U
    ch, ck = T.funded(sp=100 * U)
    ck.reserve(T.intent(v=100 * U), 0)
    ck.open_dispute("j1", 0, now=0)
    ck.record_verdict("j1", 100, now=VT)
    appeal(ck, "payer", 75)
    s = ck.decide_appeal("j1", votes([100] * 5), now=hours(3))
    assert s["refund_credit"] == 0 and s["open_fee"] == 10 * U and ck.open_fee("p1") == 10 * U
    assert ck.balance("p1")["credit"] == 0  # a record, never a negative balance
    ch.add(T.spend("p1", T.PUB, 30 * U))
    ch.finalize(); ck.sync()
    raises(ClerkError, ck.reserve, T.intent("j2", v=30 * U), 0)  # only 20 left after the fee
    assert ck.open_fee("p1") == 0 and ck.balance("p1")["credit"] == 20 * U
    assert ck.reserve(T.intent("j2", v=10 * U), 0)["state"] == "POSTED"


# ------------------------------------ payout: after the close, over 20 tempos
def test_r13_payout_only_after_close_in_20_equal_parts_leftover_never_paid():
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    s = ck.settle("j1", 100 * U, 1_000_000_007, now=0)
    assert s["treasury_alpha"] == 100_000_000 and s["supplier_alpha"] == 900_000_007
    raises(ClerkError, ck.payout_due, "j1", "accepted", 1)  # hold open: nothing is due
    raises(ClerkError, ck.release_payout, "j1", "accepted", hours(72) - 1)
    raises(ClerkError, ck.payout_due, "j1", "accepted", 20)
    p = ck.release_payout("j1", "accepted", hours(72))
    assert p["payout_per_tempo"] == 45_000_000 and p["payout_tempos"] == 20 == GC.PAYOUT_TEMPOS
    assert p["payout_total"] == 900_000_000 and p["payout_leftover"] == 7
    assert ck.s["payout_leftover_alpha"] == 7
    assert ck.payout_due("j1", "accepted", 0)["due"] == 0  # not all at once at the close
    assert ck.payout_due("j1", "accepted", 1)["due"] == 45_000_000
    assert ck.payout_due("j1", "accepted", 19)["due"] == 855_000_000
    assert ck.payout_due("j1", "accepted", 20)["due"] == 900_000_000
    d = ck.payout_due("j1", "accepted", 500)  # never more than the 20 parts
    assert d["due"] == 900_000_000 and d["tempos_paid"] == 20 and d["leftover_never_paid"] == 7
    assert ck.release_payout("j1", "accepted", hours(99))["replay"]
    assert ck.s["payout_leftover_alpha"] == 7  # a repeat adds nothing
    raises(ClerkError, ck.payout_due, "j1", "accepted", -1)
    # a credit below 20 units: every part is 0 and the whole of it is leftover, never paid
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    assert ck.settle("j1", 100 * U, 21, now=0)["supplier_alpha"] == 19
    p = ck.release_payout("j1", "accepted", hours(72))
    assert p["payout_per_tempo"] == 0 and p["payout_total"] == 0 and p["payout_leftover"] == 19
    assert ck.payout_due("j1", "accepted", 20)["due"] == 0


# ------------------------- recovered verdict: appeal window from the notice
def test_r13_recovered_verdict_appeal_window_runs_from_notice_of_both_parties():
    # R13b: the times below were moved (written at 30 h, notices at 32 h / 40 h) so that the
    # recovered window ends before the refusal-filing + 168 h cutoff; with the old times
    # (notices after 100 h) the job is HELD for a person (an owner ruling O-G1b, tested further down)
    # signed at 20 h (inside the 24 h), written by the Clerk at 30 h, after a restart
    ch, ck = recovered_job()
    j = ck.s["jobs"]["j1"]
    assert j["verdict"]["at"] == hours(20) and j["parts"]["accepted"]["settled_at"] == hours(30)
    # not from the signed time: nothing closes and no appeal is taken before both are notified
    assert "recovered" in str(raises(ClerkError, ck.close_dispute, "j1", hours(93)))
    assert "recovered" in str(raises(ClerkError, ck.file_appeal, "j1", "supplier", 100,
                                     hours(31), hours(120)))
    assert ck.s["jobs"]["j1"]["appeal"] is None and ck.s["jobs"]["j1"]["state"] == "VERDICT"
    raises(ClerkError, ck.notify_verdict, "j1", "payer", hours(29))  # a notice comes after the restart
    raises(ClerkError, ck.notify_verdict, "j1", "verifier", hours(32))
    assert ck.notify_verdict("j1", "payer", hours(32))["appeal_base"] is None
    # one party notified is not both (R13e: probed before 96 h; later, the missing notice
    # can no longer fit and the job goes on hold, see the O-G1b tests)
    raises(ClerkError, ck.close_dispute, "j1", hours(93))
    n = ck.notify_verdict("j1", "supplier", hours(40))
    assert n["appeal_base"] == hours(40) and n["appeal_until"] == hours(112)  # the later notice
    again = ck.notify_verdict("j1", "supplier", hours(60))  # recorded once, never moved
    assert again["replay"] and again["at"] == hours(40) and again["appeal_base"] == hours(40)
    raises(ClerkError, ck.close_dispute, "j1", hours(112) - 1)  # held until that window has closed
    assert ck.balance("p1")["credit"] == 1895 * U  # nothing refunded, the lock still locked
    assert ck.file_appeal("j1", "supplier", 100, now=hours(112) - 1,
                          deadline=hours(120))["amount"] == 5 * U
    ch, ck = recovered_job()
    ck.notify_verdict("j1", "supplier", hours(31))
    ck.notify_verdict("j1", "payer", hours(35))
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 100, hours(107), hours(120))  # exactly 72 h: late
    s = ck.close_dispute("j1", now=hours(107))
    assert s["outcome"] == "verdict" and s["panel_share"] == 50 and s["refund_credit"] == 50 * U
    assert ck.s["jobs"]["j1"]["parts"]["disputed"]["settled_at"] == hours(107)
    # the signed time itself must lie within the 24 h and is never after the Clerk's writing
    ch, ck = T.funded()
    ck.reserve(T.intent(v=100 * U), 0)
    ck.open_dispute("j1", 20 * U, now=0)
    raises(ClerkError, ck.record_verdict, "j1", 50, hours(100), 100, 80, hours(24) + 1)
    raises(ClerkError, ck.record_verdict, "j1", 50, hours(10), 100, 80, hours(11))
    assert ck.record_verdict("j1", 50, hours(100), 100, 80, hours(24))["recovered"]
    # an ordinary verdict: 72 h from the verdict, and it takes no notice
    ck = disputed()
    assert not ck.s["jobs"]["j1"]["verdict"]["recovered"]
    assert ck.s["jobs"]["j1"]["verdict"]["appeal_base"] == VT
    raises(ClerkError, ck.notify_verdict, "j1", "payer", hours(5))
    assert ck.close_dispute("j1", now=VT + hours(72) + 1)["outcome"] == "verdict"


# --------------------------------- CN-JB9 day 7: the record that stood (T4)
def test_r13_day7_reads_the_record_that_stood_at_filing_plus_168h():
    def upheld(decided_at, dated=None):
        ck = disputed(accepted=50 * U, share=25, median=95)
        ck.file_appeal("j1", "supplier", 75, now=AT, deadline=hours(200))
        ck.seat_appeal_panel("j1", panel(), now=AT)
        s = ck.decide_appeal("j1", votes([75] * 5, at=hours(100), marks=[40] * 5),
                             now=decided_at, dated=dated)
        assert s["appeal"] == "UPHELD" and s["panel_share"] == 75
        return ck
    # decision dated after the end of day 7: the verdict (25%, median 95) stood then.
    # 25 released on the median of 95, 25 accepted but not released at factor 1: 10 + 10
    ck = upheld(hours(170))
    e = ck.enter_score("j1", "accepted", hours(171), BIG, BIG, basis="day7")
    assert [x["slice"] for x in e["slices"]] == ["released", "unreleased"]
    assert e["gross_alpha"] == 20 * U
    # decision dated at the cutoff exactly: it is in time and it stands (75%, median 40)
    ck = upheld(hours(168))
    e = ck.enter_score("j1", "accepted", hours(171), BIG, BIG, basis="day7")
    assert [x["slice"] for x in e["slices"]] == ["released"] and e["gross_alpha"] == 0
    # one second after the cutoff: it does not count for this entry
    ck = upheld(hours(168) + 1)
    assert ck.enter_score("j1", "accepted", hours(171), BIG, BIG, basis="day7")["gross_alpha"] == 20 * U
    # received late but dated in time: the Date line of the decision decides
    ck = upheld(hours(170), dated=hours(160))
    assert ck.enter_score("j1", "accepted", hours(171), BIG, BIG, basis="day7")["gross_alpha"] == 0
    # a Date line is never after the receipt and never before the filing of the appeal
    ck = disputed()
    appeal(ck, "supplier", 100)
    raises(ClerkError, ck.decide_appeal, "j1", votes([100] * 5), hours(3), hours(4))
    raises(ClerkError, ck.decide_appeal, "j1", votes([100] * 5), hours(3), AT - 1)


# ------------------------------ an owner ruling O-G1a: exactly 72 hours is LATE
def test_r13_og1a_appeal_filed_at_exactly_the_72_hour_mark_is_late():
    end = VT + hours(72)  # the verdict was written at VT
    assert GC.APPEAL_WINDOW == hours(72)
    ck = disputed()
    assert ck.file_appeal("j1", "supplier", 75, now=end - 1, deadline=end + hours(8))["amount"] == 5 * U
    for late in (end, end + 1):  # the deadline instant itself is out of time
        ck = disputed()
        before = ck.state()
        e = raises(ClerkError, ck.file_appeal, "j1", "supplier", 75, late, end + hours(8))
        assert "72 hours" in str(e) and ck.state() == before
        e = raises(ClerkError, ck.file_appeal, "j1", "payer", 25, late, end + hours(8))
        assert "72 hours" in str(e) and ck.state() == before
    # the window is closed from that instant: the disputed part is settled at it, not before it
    ck = disputed()
    raises(ClerkError, ck.close_dispute, "j1", end - 1)
    assert ck.close_dispute("j1", now=end)["outcome"] == "verdict"
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 75, end, end + hours(8))
    # the same on a recovered verdict, counted from the later of the two notices (35 h)
    for at, in_time in ((hours(107) - 1, True), (hours(107), False), (hours(107) + 1, False)):
        ch, ck = recovered_job()
        ck.notify_verdict("j1", "supplier", hours(31))
        ck.notify_verdict("j1", "payer", hours(35))
        if in_time:
            assert ck.file_appeal("j1", "payer", 25, now=at, deadline=hours(120))["amount"] == 5 * U
        else:
            raises(ClerkError, ck.file_appeal, "j1", "payer", 25, at, hours(120))
            assert ck.s["jobs"]["j1"]["appeal"] is None


# ----------- an owner ruling O-G1b: recovered window past refusal + 168 h = HELD
def test_r13_og1b_recovered_window_past_refusal_plus_168h_is_held_for_a_person():
    cut = hours(168)  # the refusal was filed at 0
    edge = cut - hours(72)  # a later notice at 96 h: the window ends at the cutoff itself
    # the window ends one second before the cutoff: an ordinary window
    ch, ck = recovered_job()
    ck.notify_verdict("j1", "payer", hours(40))
    n = ck.notify_verdict("j1", "supplier", edge - 1)
    assert not n["held_for_person"] and n["appeal_until"] == cut - 1
    assert ck.s["jobs"]["j1"]["state"] == "VERDICT"
    # it ends at the cutoff itself: not past it, still ordinary; an appeal at that instant is late
    ch, ck = recovered_job()
    ck.notify_verdict("j1", "payer", hours(40))
    n = ck.notify_verdict("j1", "supplier", edge)
    assert not n["held_for_person"] and n["appeal_until"] == cut
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 100, cut, cut + hours(8))
    assert ck.close_dispute("j1", now=cut)["refund_credit"] == 50 * U
    # one second past the cutoff: HELD for a person (the late second receipt sets the start)
    ch, ck = recovered_job()
    assert not ck.notify_verdict("j1", "payer", hours(40))["held_for_person"]  # one receipt: no start
    # the accepted part was settled at the verdict; its credit is entered BEFORE the hold
    e = ck.enter_score("j1", "accepted", hours(50), BIG, BIG, basis="mark", mark_at=hours(50))
    assert e["gross_alpha"] == 8 * U and e["hold_closes"] == hours(122)
    n = ck.notify_verdict("j1", "supplier", edge + 1)
    assert n["held_for_person"] and n["appeal_until"] is None and n["appeal_base"] == edge + 1
    j = ck.s["jobs"]["j1"]
    assert j["state"] == GC.HELD_FOR_PERSON == "HELD_FOR_PERSON"
    assert j["held_for_person"]["window_end"] == cut + 1 and j["held_for_person"]["cutoff"] == cut
    assert j["verdict"]["appeal_base"] == edge + 1 and j["filed_at"] == 0  # neither clock is moved
    # its Verifier hold closes at 122 h, yet it is not paid while the job is held
    before = ck.state()

    def nothing_moves(c):
        for t in (edge + 2, hours(122), cut, cut + 1, hours(5000)):  # at no clock's end
            assert "held for a person" in str(raises(ClerkError, c.close_dispute, "j1", t))
            assert "held for a person" in str(raises(ClerkError, c.release_payout, "j1", "accepted", t))
            assert "held for a person" in str(raises(ClerkError, c.file_appeal, "j1", "supplier",
                                                     100, t, t + hours(8)))
        raises(ClerkError, c.payout_due, "j1", "accepted", 20)  # no payout
        raises(ClerkError, c.decide_appeal, "j1", votes([100] * 5), hours(200))  # no decision by itself
        raises(ClerkError, c.timeout_dispute, "j1", hours(200))
        assert c.state() == before
        assert c.balance("p1")["credit"] == 1895 * U  # no refund, the lock still locked
        assert "disputed" not in c.s["jobs"]["j1"]["parts"]

    nothing_moves(ck)
    dup = ck.notify_verdict("j1", "supplier", hours(150))  # a duplicate receipt moves nothing
    assert dup["replay"] and dup["at"] == edge + 1 and dup["held_for_person"]
    ck2 = D.arm(GammaClerk(ch, [], 0, state=ck.state()))  # a restart: still held, same record
    nothing_moves(ck2)
    assert ck2.notify_verdict("j1", "payer", hours(160))["held_for_person"]
    # only a SIGNED, verified decision record of a person ends the hold (R13e, an owner ruling)
    good = D.record(ck2, "j1", hours(600), "ruling-1")
    raises(ClerkError, ck2.record_person_decision, "j1", dict(good, decision="pay_supplier"), hours(600))
    raises(ClerkError, ck2.record_person_decision, "j1", dict(good, record_id=" "), hours(600))
    raises(ClerkError, ck2.record_person_decision, "j1", dict(good, signer=D.OUTSIDER), hours(600))
    assert ck2.state() == before
    s = ck2.record_person_decision("j1", good, hours(600))
    assert s["outcome"] == "verdict" and s["panel_share"] == 50 and s["refund_credit"] == 50 * U
    assert s["person_decision"] == "verdict_stands" and not s["replay"]
    assert ck2.balance("p1")["credit"] == 1950 * U
    assert ck2.record_person_decision("j1", good, hours(700))["replay"]
    assert ck2.balance("p1")["credit"] == 1950 * U
    assert ck2.release_payout("j1", "accepted", hours(600))["payout_released"]
    ck = D.arm(disputed())  # a job that is not held takes no person's decision
    raises(ClerkError, ck.record_person_decision, "j1", dict(good), hours(5))
    # a payout released BEFORE the hold is not reopened; nothing more is released or refunded.
    # R13e: written at 10 h so the part's hold closes (82 h) before the missing notice
    # forces the job's hold (96 h); the instalments named while held are those due AT the
    # hold: (96 h + 1 s - 82 h) // tempo = 11 tempos of 72 min
    ch, ck = recovered_job(written=10, signed=5)
    ck.enter_score("j1", "accepted", hours(10), BIG, BIG, basis="mark", mark_at=hours(10))
    ck.notify_verdict("j1", "payer", hours(40))
    p = ck.release_payout("j1", "accepted", hours(82))
    assert p["payout_per_tempo"] == 360_000_000
    assert ck.payout_due("j1", "accepted", 3)["due"] == 3 * 360_000_000  # before the hold
    assert ck.notify_verdict("j1", "supplier", hours(96) + 1)["held_for_person"]
    again = ck.release_payout("j1", "accepted", hours(300))  # the record stands, unchanged
    assert again["replay"] and again["payout_released_at"] == hours(82)
    # an owner ruling: no NEW instalment while held; those due at the hold stay
    assert ck.payout_due("j1", "accepted", 4)["due"] == 4 * 360_000_000
    assert ck.payout_due("j1", "accepted", 99)["due"] == 11 * 360_000_000  # not grown past the hold
    raises(ClerkError, ck.close_dispute, "j1", hours(300))  # the held part: no refund
    assert ck.balance("p1")["credit"] == 1895 * U and "disputed" not in ck.s["jobs"]["j1"]["parts"]
    # R13d (an owner ruling): while the job is held the WHOLE job freezes, co-results
    # included; nothing settles, nothing returns; the lead's held part does not move
    ch, ck = T.funded()
    ck.reserve(JobIntent("j1", "p1", 100 * U, 0, 500_000, "v1", (30 * U, 20 * U)), 0)
    ck.open_dispute("j1", 10 * U, now=0)
    ck.record_verdict("j1", 50, now=hours(30), median_mark=80, signed_at=hours(20))
    ck.notify_verdict("j1", "payer", hours(40))
    assert ck.notify_verdict("j1", "supplier", hours(110))["held_for_person"]
    assert ck.balance("p1")["credit"] == 1895 * U
    frozen = ck.state()
    raises(ClerkError, ck.settle_co_result, "j1", 0, hours(120), 80, hours(120), BIG)
    raises(ClerkError, ck.settle_co_result, "j1", 1, hours(169))  # its own 168 h, no mark
    assert ck.state() == frozen
    j = ck.s["jobs"]["j1"]
    assert j["state"] == "HELD_FOR_PERSON" and ck.balance("p1")["credit"] == 1895 * U
    assert j["held_c"] == 40 * U and "disputed" not in j["parts"]  # the lead's held part: untouched
    raises(ClerkError, ck.close_dispute, "j1", hours(300))
    raises(ClerkError, ck.release_payout, "j1", "accepted", hours(300))


# ------------------------------------- plan v4 Clerk gate G1.1 (index side)
def test_r13_g11a_over_index_spend_at_a_listed_service_earns_no_credit():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 50 * U, 100 * U))
    n = ch.add(T.spend("p1", T.PUB, 500 * U))  # finalized GammaSpent above the indexed 100
    ch.finalize(); ck.sync()
    assert ck.balance("p1") == {"credit": 0, "backing": 0}  # ZERO credit, listed service or not
    assert ck.s["spends"] == {} and ck.s["frozen_hotkeys"]["p1"].startswith("spend-over-balance")
    (r,) = ck.quarantine_journal()
    assert r["event_id"] == f"h{n}:0" and r["kind"] == "spend-over-index" and r["state"] == "QUARANTINED"
    assert r["payer"] == "p1" and r["service"] == T.PUB and r["allowlisted"] and r["block"] == n
    assert r["gamma"] == 500 * U and r["indexed_gamma"] == 100 * U and r["backing"] == 50 * U
    assert r["credit"] == 0 and ck.s["deposits"]["p1"] == {"g": 0, "a": 0}  # never negative
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)  # the payer is frozen
    # positive control: a spend inside the balance at a listed service is credited exactly once
    ch.add(T.mint("p2", 50 * U, 100 * U))
    ch.add(T.spend("p2", T.PUB, 40 * U))
    ch.finalize(); ck.sync(); ck.sync()
    assert ck.balance("p2") == {"credit": 40 * U, "backing": 20 * U}
    assert len(ck.quarantine_journal()) == 1 and "p2" not in ck.s["frozen_hotkeys"]
    assert ck.balance("p1")["credit"] == 0


def test_r13_g11b_spend_at_a_non_allowlisted_service_is_quarantined_and_flagged():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    n = ch.add(dict(T.spend("p1", T.OTHER, 200 * U), phase="ApplyExtrinsic(3)"))
    ch.finalize(); ck.sync()
    assert ck.balance("p1") == {"credit": 0, "backing": 0}
    (r,) = ck.quarantine_journal()
    assert r["event_id"] == f"h{n}:0" and r["kind"] == "spend-not-allowlisted"
    assert r["state"] == "QUARANTINED" and r["gamma"] == 200 * U and r["service"] == T.OTHER
    assert r["payer"] == "p1" and r["block"] == n and r["phase"] == "ApplyExtrinsic(3)"
    assert r["backing"] == 100 * U and r["credit"] == 0 and not r["allowlisted"]
    assert ck.s["flagged_hotkeys"]["p1"].startswith("spend-not-allowlisted")
    assert "p1" not in ck.s["frozen_hotkeys"]  # flagged, not frozen
    assert ck.s["deposits"]["p1"] == {"g": 1800 * U, "a": 900 * U} and ck.checkpoint()["ok"]
    raises(ClerkError, ck.release_quarantine, f"h{n}:0")  # it never earns credit
    # a later spend at the listed service is credited as usual; the journal keeps its one record
    ch.add(T.spend("p1", T.PUB, 300 * U))
    ch.finalize(); ck.sync()
    assert ck.balance("p1") == {"credit": 300 * U, "backing": 150 * U}
    assert len(ck.quarantine_journal()) == 1


def test_r13_g11c_nonzero_deposit_close_is_frozen_and_quarantined_never_dust():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    ch.add(T.spend("p1", T.PUB, 500 * U))
    n = ch.add(closed("p1"))  # the chain closes at zero only: 1500 still indexed is unexplained
    ch.finalize(); ck.sync()
    assert ck.s["dust_alpha"] == 0  # never written off
    (r,) = ck.quarantine_journal()
    assert r["event_id"] == f"h{n}:0" and r["kind"] == "close-nonzero" and r["state"] == "QUARANTINED"
    assert r["payer"] == "p1" and r["gamma"] == 1500 * U and r["backing"] == 750 * U
    assert r["block"] == n and r["event"] == GC.EV_CLOSED and r["credit"] == 0
    assert ck.s["frozen_hotkeys"]["p1"].startswith("close-nonzero") and "p1" not in ck.s["deposits"]
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}  # nothing new, nothing lost
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)
    raises(ClerkError, ck.release_quarantine, f"h{n}:0")
    # a close at zero closes: no record, no freeze
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    ch.add(T.spend("p1", T.PUB, 2000 * U))
    ch.add(closed("p1"))
    ch.finalize(); ck.sync()
    assert ck.quarantine_journal() == [] and ck.s["frozen_hotkeys"] == {}
    assert "p1" not in ck.s["deposits"] and ck.s["dust_alpha"] == 0 and ck.checkpoint()["ok"]
    assert ck.balance("p1") == {"credit": 2000 * U, "backing": 1000 * U}


def test_r13_g11f_restart_replay_and_crash_before_commit_never_count_twice():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    a = ch.add(T.spend("p1", T.PUB, 500 * U), T.spend("p1", T.OTHER, 100 * U))
    b = ch.add(T.spend("p1", T.PUB, 5000 * U))  # over the index
    ch.dup.add(a); ch.dup.add(b)  # every event of these blocks is delivered twice
    ch.finalize(); ck.sync(); ck.sync()

    def check(c):
        assert c.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
        assert [q["event_id"] for q in c.quarantine_journal()] == [f"h{a}:1", f"h{b}:0"]
        assert all(d["g"] >= 0 and d["a"] >= 0 for d in c.s["deposits"].values())
        assert all(x["c"] >= 0 and x["b"] >= 0 for x in c.s["accounts"].values())

    check(ck)
    journal = ck.quarantine_journal()
    assert journal[1]["indexed_gamma"] == 1400 * U and journal[1]["backing"] == 700 * U
    st = ck.state()
    ck2 = GammaClerk(ch, [], 0, state=st)  # a restart from the durable state: +0
    assert ck2.sync()["blocks"] == 0 and ck2.state() == st
    check(ck2)
    ck2.rebuild()  # a full replay of the index: the same records, no second credit
    check(ck2)
    assert ck2.quarantine_journal() == journal
    assert "p1" in ck2.s["frozen_hotkeys"]
    # a crash inside a block, before its commit: nothing of that block is kept, and the
    # block is then processed exactly once
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    torn = {"name": GC.EV_SPENT, "fields": {"netuid": 57}}  # the read breaks inside the block
    n = ch.add(T.spend("p1", T.PUB, 500 * U), T.spend("p1", T.OTHER, 100 * U), torn)
    ch.finalize()
    raises(KeyError, ck.sync)
    assert ck.s["next_block"] == n and ck.s["spends"] == {} and ck.quarantine_journal() == []
    assert ck.balance("p1")["credit"] == 0 and ck.s["deposits"]["p1"] == {"g": 2000 * U, "a": 1000 * U}
    ch.blocks[n] = (ch.blocks[n][0], ch.blocks[n][1][:2])  # the same block, read whole this time
    ck.sync(); ck.sync()
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
    assert [q["event_id"] for q in ck.quarantine_journal()] == [f"h{n}:1"]
    assert ck.s["deposits"]["p1"] == {"g": 1400 * U, "a": 700 * U} and ck.checkpoint()["ok"]


def test_r13_g11g_quarantine_release_only_after_a_full_replay_once_by_event_id():
    # a true over-index spend: the full replay shows it over the balance again: never released
    ch, ck = T.setup()
    ch.add(T.mint("p1", 50 * U, 100 * U))
    n = ch.add(T.spend("p1", T.PUB, 500 * U))
    ch.finalize(); ck.sync()
    raises(ClerkError, ck.release_quarantine, f"h{n}:0")
    raises(ClerkError, ck.release_quarantine, "h0:0")  # no such record
    assert ck.balance("p1")["credit"] == 0 and ck.quarantine_journal()[0]["state"] == "QUARANTINED"
    # the live index had lost part of a mint; the chain itself holds enough for the spend
    ch, ck = T.setup()
    ch.add(T.mint("p1", 1000 * U, 2000 * U))
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 100 * U, "a": 50 * U}
    n = ch.add(T.spend("p1", T.PUB, 500 * U))
    ch.finalize(); ck.sync()
    eid = f"h{n}:0"
    assert ck.balance("p1")["credit"] == 0 and "p1" in ck.s["frozen_hotkeys"]
    ch.add(); ch.finalize()  # the finalized head is ahead of the index: no full replay to compare
    raises(ClerkError, ck.release_quarantine, eid)
    assert ck.balance("p1")["credit"] == 0
    ck.sync()
    r = ck.release_quarantine(eid)
    assert r["state"] == "RELEASED" and r["credit"] == 500 * U and not r["replay"]
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
    assert ck.release_quarantine(eid)["replay"]  # applied once by its event id
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
    assert "p1" in ck.s["frozen_hotkeys"]  # the freeze is cleared only by a rebuild that reconciles
    rb = ck.rebuild()
    assert rb["checkpoint"]["ok"] and ck.s["frozen_hotkeys"] == {}
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
    assert ck.quarantine_journal()[0]["state"] == "RELEASED" and len(ck.quarantine_journal()) == 1
    assert ck.reserve(T.intent(v=10 * U), 0)["state"] == "POSTED"


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
