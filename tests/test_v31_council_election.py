"""Council election + appeal rule engine (an owner ruling, an owner ruling item 6): T-CE1..T-CE9 and E/N12/N20 rules."""

from __future__ import annotations

import pytest

from roa.governance import council as CE
from roa.governance import sealed_vote as SV

TODAY = "2027-03-01"
SEED = "drand-round-1234-signature"
HASH = "ab" * 32


def cand(cid, cluster, seat=CE.SEAT_OVERSIGHT, **kw):
    base = dict(candidate_id=cid, cluster=cluster, seat=seat, work_cycles=(True,) * 6, declaration_day="2027-02-20",
                bond_posted_usd=100, bond_wallet_sha256=HASH, human_check_passed=True)
    base.update(kw)
    return CE.Candidate(**base)


def bench(n):
    return {f"b{i}": f"k{i}" for i in range(n)}


# T-CE1 nomination + bond ---------------------------------------------------------------
def test_tce1_only_a_checked_bonded_working_human_may_stand():
    assert CE.eligibility(cand("c1", "k1"), TODAY, first_election=False) == []
    assert any("E2: bond" in r for r in CE.eligibility(cand("c1", "k1", bond_posted_usd=99), TODAY, False))
    assert any("E2: bond" in r for r in CE.eligibility(cand("c1", "k1", bond_wallet_sha256=None), TODAY, False))
    assert any("E2: declarations" in r for r in CE.eligibility(cand("c1", "k1", declaration_day="2027-01-01"), TODAY, False))
    assert any("E3" in r for r in CE.eligibility(cand("c1", "k1", human_check_passed=False), TODAY, False))
    two_of_four = (False, False, True, False, True, False)
    assert CE.eligibility(cand("c1", "k1", work_cycles=two_of_four), TODAY, first_election=True) == []
    assert any("3 of the last 6" in r for r in CE.eligibility(cand("c1", "k1", work_cycles=two_of_four), TODAY, False))
    assert CE.bond_forfeit("vote-buying") and not CE.bond_forfeit("lost the election")


def test_e1_an_ai_never_stands_never_sits_and_never_signs():
    assert any("only humans" in r for r in CE.eligibility(cand("ai1", "k1", kind=CE.KIND_AI), TODAY, False))
    assert not CE.may_sign(CE.Member("j1", CE.SEAT_OVERSIGHT, True, kind=CE.KIND_AI))
    members = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True) for i in range(3)] + [CE.Member("ai", CE.SEAT_OMBUD, True, kind=CE.KIND_AI)]
    seated, reasons = CE.council_seated(members)
    assert not seated and any("AI" in r for r in reasons)
    assert any("Verifier seats are drawn" in r for r in CE.eligibility(cand("v", "k1", seat=CE.SEAT_VERIFIER), TODAY, False))


# T-CE2 two counts + sybil split ---------------------------------------------------------------
def _election(approvals, contribution, candidates, **kw):
    # an owner ruling: the active roll is now required; these tests put every contributing cluster on it.
    # Fix pass 3 (CG3-7): active_roll_clusters must equal len(active_roll), so the roll is
    # filled up to the stated size with clusters that do not vote.
    active = kw.pop("active", 16)
    roll = list(kw.pop("roll", list(contribution)))
    roll += [f"idle{i}" for i in range(active - len(roll))]
    return CE.count_approvals(candidates, approvals, contribution, full_roll_clusters=kw.pop("full", 16),
                              active_roll=roll, active_roll_clusters=active, **kw)


def test_tce2_both_counts_are_needed_and_a_split_or_a_whale_buys_nothing():
    candidates = [cand("honest", "k1"), cand("whale", "k2"), cand("other", "k3")]
    # 16 clusters on the roll -> 4 approving clusters needed; quorum 30% of 16 = 4.8 -> 5 voting
    contribution = {f"v{i}": 100 for i in range(6)} | {"big": 1_000_000}
    approvals = {f"v{i}": ["honest", "other"] for i in range(6)} | {"big": ["whale"]}
    result = _election(approvals, contribution, candidates)
    by = {c.candidate_id: c for c in result.counts}
    assert result.quorum_met
    assert by["whale"].weighted == 1000 and by["whale"].clusters == 1 and not by["whale"].passes  # weight alone fails
    assert by["honest"].passes and ("oversight", "honest") in result.elected
    # the same operator split over 50 hotkeys is still ONE cluster with ONE ballot
    assert CE.cluster_weight(50 * 100) == CE.cluster_weight(5000)


def test_tce2_no_quorum_elects_nobody():
    result = _election({"v0": ["a"], "v1": ["a"]}, {"v0": 100, "v1": 100}, [cand("a", "k1")])
    assert not result.quorum_met and result.elected == ()


# T-CE3 owner-linked skip ---------------------------------------------------------------
def test_tce3_a_second_owner_linked_winner_is_passed_over():
    linked = CE.LinkFacts(contributor=True)
    candidates = [cand("l1", "k1", links=linked), cand("l2", "k2", links=CE.LinkFacts(paid_by_owner_12m=True)),
                  cand("free", "k3"), cand("omb", "k4", seat=CE.SEAT_OMBUD)]
    contribution = {f"v{i}": 400 for i in range(8)}
    # l1: 8 clusters, l2: 7, free: 6 -> l1 elected, l2 passed over (2nd owner-linked), free elected
    approvals = {f"v{i}": ["l1", "omb"] + (["l2"] if i < 7 else []) + (["free"] if i < 6 else []) for i in range(8)}
    result = _election(approvals, contribution, candidates)
    seats = dict((cid, seat) for seat, cid in result.elected)
    assert "l1" in seats and "l2" not in seats and "free" in seats and seats["omb"] == CE.SEAT_OMBUD
    assert result.skipped_owner_linked == ("l2",)
    assert CE.LinkFacts(linked_to_linked=True).owner_linked and not CE.LinkFacts().owner_linked


# T-CE4 recall + removal for cause ---------------------------------------------------------------
def test_tce4_recall_needs_two_thirds_on_both_counts_and_quorum():
    yes = {f"y{i}": 100 for i in range(8)}
    no = {f"n{i}": 100 for i in range(4)}
    roll = list(yes) + list(no) + ["n9", "z1", "z2", "z3"]  # CG3-7: the active roll itself, 16 clusters
    assert CE.recall_passes(yes, no, full_roll_clusters=16, active_roll=roll)
    assert not CE.recall_passes(dict(list(yes.items())[:7]), no | {"n9": 100}, full_roll_clusters=16, active_roll=roll)
    whale_no = no | {"n9": 10_000_000}
    assert not CE.recall_passes(yes, whale_no, full_roll_clusters=16, active_roll=roll)  # weighted count fails
    assert not CE.recall_passes({"z1": 100, "z2": 100, "z3": 100}, {}, full_roll_clusters=16, active_roll=roll)  # quorum
    assert CE.removal_for_cause(3, 4, 0) and not CE.removal_for_cause(2, 4, 0) and CE.removal_for_cause(2, 4, 1)


# T-CE5 vacancy ---------------------------------------------------------------
def test_tce5_vacancy_goes_to_the_runner_up_else_a_by_election_never_to_the_interim_holder():
    cands = {"r1": cand("r1", "k1"), "r2": cand("r2", "k2", links=CE.LinkFacts(contributor=True)), "owner": cand("owner", "k0")}
    assert CE.fill_vacancy(CE.SEAT_OVERSIGHT, ["owner", "r2", "r1"], cands, interim_holder="owner", seated_owner_linked=1)["filled_by"] == "r1"
    assert CE.fill_vacancy(CE.SEAT_OMBUD, ["r1"], cands, interim_holder="owner", seated_owner_linked=0) == {
        "seat": CE.SEAT_OMBUD, "filled_by": None, "by_election": True}


# T-CE6 appeal path (E8, N20) ---------------------------------------------------------------
def test_tce6_appeals_interim_then_council_then_bench_panel():
    appeal = CE.Appeal("a1", parties=("m1", "k5"))
    route = CE.appeal_route(appeal, seated=False, interim_holder="interim", council=[], council_votes=None, bench=bench(6), seed=SEED)
    assert route.decided_by == "interim-holder" and "interim act" in route.published_as
    council = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True) for i in range(5)]
    votes = {"m0": True, "m2": True, "m3": True, "m1": False, "m4": False}  # an owner ruling: votes by member, the party's set aside
    route = CE.appeal_route(appeal, seated=True, interim_holder=None, council=council, council_votes=votes, bench=bench(6), seed=SEED)
    assert route.decided_by == "council" and "m1" not in route.deciders
    route = CE.appeal_route(appeal, seated=True, interim_holder=None, council=council, council_votes=None, bench=bench(8), seed=SEED,
                            appointees={"b2": "m1"})
    assert route.decided_by == "bench-panel" and len(route.deciders) == 3
    assert "b2" not in route.deciders and "b5" not in route.deciders  # party's appointee; party's own cluster member id
    again = CE.appeal_route(appeal, seated=True, interim_holder=None, council=council, council_votes=None, bench=bench(8), seed=SEED,
                            appointees={"b2": "m1"})
    assert again == route  # reproducible from the published seed
    # an owner ruling (was: raises): an owner-linked case while interim goes to a bench panel, never to the interim holder
    route = CE.appeal_route(CE.Appeal("a2", ("x",), owner_linked_case=True), seated=False, interim_holder="interim", council=[],
                            council_votes=None, bench=bench(6), seed=SEED)
    assert route.decided_by == "bench-panel" and "interim" not in route.deciders and len(route.deciders) == 3


def test_e8_owner_veto_only_on_the_written_list():
    assert CE.owner_veto_allowed("key-compromise", overrides_welfare_vote=False, published_within_hours=10) == []
    assert CE.owner_veto_allowed("disagree", overrides_welfare_vote=False, published_within_hours=10)
    assert CE.owner_veto_allowed("chain-incident", overrides_welfare_vote=True, published_within_hours=10)
    assert CE.owner_veto_allowed("chain-incident", overrides_welfare_vote=False, published_within_hours=30)


# T-CE7 privacy ---------------------------------------------------------------
def test_tce7_only_aggregates_and_hashes_are_published():
    summary = CE.public_check_summary([True, True, False, True])
    assert summary == {"checked": 4, "passed": 3} and SV.is_aggregate_only(summary)
    candidates = [cand("c1", "k1"), cand("c2", "k2")]
    result = _election({f"v{i}": ["c1"] for i in range(6)}, {f"v{i}": 100 for i in range(6)}, candidates)
    public = _published(result).public_dict()
    assert SV.is_aggregate_only(public)
    assert all(f"v{i}" not in str(public) for i in range(6))
    checkers = CE.human_checkers(SEED, candidates[0], {"b1": "k1", "b2": "k2", "b3": "k3", "b4": "k3"})
    assert len(checkers) == 2 and "b1" not in checkers and {"b3", "b4"} != set(checkers)
    for name in ("name", "email", "handle", "phone"):
        assert name not in CE.Candidate.__dataclass_fields__


# T-CE8 commit-reveal ballots (anti-bribery) ---------------------------------------------------------------
def test_tce8_ballots_are_commit_reveal_and_a_changed_or_missing_reveal_does_not_count():
    scope = "council-election-2027-1"
    roll = [f"k{i}" for i in range(6)]
    salts = {k: bytes([i + 1]) * 32 for i, k in enumerate(roll)}
    lines = {k: "c1" if i < 5 else "c2" for i, k in enumerate(roll)}
    commits = [SV.Commit(k, SV.commitment(scope, k, salts[k], lines[k]), 100) for k in roll]
    reveals = {k: SV.Reveal(k, salts[k], lines[k]) for k in roll}
    reveals["k0"] = SV.Reveal("k0", salts["k0"], "c2")  # bought vote tries to change after commit
    del reveals["k1"]
    opened = SV.open_ballots(scope, commits, reveals, roll=roll, first_block=50, last_block=150)
    valid = {b.voter: b.line for b in opened if b.valid}
    assert set(valid) == {"k2", "k3", "k4", "k5"}
    assert SV.void_counts(opened) == {SV.VOID_NOT_REVEALED: 1, SV.VOID_REVEAL_MISMATCH: 1}
    approvals = {v: [line] for v, line in valid.items()}
    result = _election(approvals, {k: 100 for k in roll}, [cand("c1", "x1"), cand("c2", "x2")], full=9, active=9)
    assert dict(result.elected and [(c, s) for s, c in result.elected]).get("c1") == CE.SEAT_OVERSIGHT
    public = {"ballots_root": SV.ballots_root(opened), "void_counts": SV.void_counts(opened), **_published(result).public_dict()}
    assert SV.is_aggregate_only(public)
    late = SV.open_ballots(scope, [SV.Commit("k2", commits[2].commit_sha256, 999)], reveals, roll=roll, first_block=50, last_block=150)
    assert late[0].void_reason == SV.VOID_LATE_COMMIT


# T-CE9 first-election trigger (E5, E6) ---------------------------------------------------------------
def test_tce9_first_election_waits_for_ten_clusters_and_no_dominant_cluster():
    nine = {f"k{i}": 100 for i in range(9)}
    state = CE.first_election(nine, day_v="2027-01-01", today="2027-03-15", last_report=None)
    assert not state.may_hold and state.interim_report_due and not state.extension_statement_due
    ten = {f"k{i}": 100 for i in range(10)}
    assert CE.first_election(ten, "2027-01-01", "2027-03-15", None).may_hold
    dominant = ten | {"k0": 400}  # 400 of 1300 = 30.8%
    assert not CE.first_election(dominant, "2027-01-01", "2027-03-15", "2027-03-01").may_hold
    late = CE.first_election(nine, "2027-01-01", "2027-07-05", "2027-07-01")
    assert late.extension_statement_due and not late.interim_report_due
    assert CE.timetable("2027-04-01") == {"nomination_opens": "2027-04-01", "vote_opens": "2027-04-15",
                                          "vote_closes": "2027-04-29", "tally_within_hours": 24}
    assert CE.may_open_election(key_handover_in_progress=True, bonds_and_checks_done=True)


# N12 interim never seated ---------------------------------------------------------------
def test_n12_an_interim_holder_alone_is_never_seated_and_four_elected_members_are():
    assert not CE.council_seated([CE.Member("interim", CE.SEAT_OVERSIGHT, elected=False, owner_linked=True)])[0]
    four = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True, owner_linked=(i == 0)) for i in range(4)]
    assert CE.council_seated(four)[0]
    two_linked = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True, owner_linked=(i < 2)) for i in range(4)]
    assert not CE.council_seated(two_linked)[0]


def test_draws_are_reproducible_and_one_per_cluster():
    b = {"b1": "k1", "b2": "k1", "b3": "k2", "b4": "k3"}
    first = CE.draw_one_per_cluster(SEED, "verifier", b, 3)
    assert first == CE.draw_one_per_cluster(SEED, "verifier", b, 3) and len({b[m] for m in first}) == 3
    with pytest.raises(CE.CouncilError):
        CE.draw_one_per_cluster(SEED, "verifier", b, 4)

def _published(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here."""
    import dataclasses

    from roa.governance import sealed_vote as _SV

    return dataclasses.replace(result, ballot_format=_SV.BALLOT_FORMAT)
