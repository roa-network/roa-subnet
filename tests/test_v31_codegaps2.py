"""Code-gap fixes, second pass (owner decisions 2026-11-14)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from roa.common.canonical import sha256_hex
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy.params import launch_params
from roa.governance import council as CE
from roa.governance import sealed_vote as SV

P = launch_params()
S = "2026-11-13"
H = "ab" * 32


def _day(days):
    import datetime as _dt

    return (_dt.date.fromisoformat(S) + _dt.timedelta(days=days)).isoformat()


# ---------------------------------------------------------------- item 1 -----
def _raw(network, reveal):
    from roa.common.testing import throwaway_keypair
    from roa.economy import networks as NW

    return NW, {
        "schema": NW.CONFIG_SCHEMA, "network": network, "endpoint": "ws://localhost:9944" if network == "local" else None,
        "netuid": 300, "validator_hotkey": throwaway_keypair().ss58_address, "treasury_uid": 1, "burn_uid": 2,
        "oversight_address": throwaway_keypair().ss58_address, "expect_epoch_consensus": "Null",
        "expect_max_allowed_uids": 2500, "expect_commit_reveal": reveal, "allow_direct_hotkey": False,
        "params_file": None, "judge_schedule": None, "data_dir": "./data/x",
    }


@pytest.mark.parametrize("network", ["test"])
def test_item1_test_and_finney_refuse_commit_reveal_false(network):
    # an owner ruling item 4: finney left this rule (mainnet OFF); see test_item1_finney_refuses_commit_reveal_true.
    from roa.common.errors import ConfigError

    NW, raw = _raw(network, False)
    with pytest.raises(ConfigError, match="expect_commit_reveal must be true"):
        NW.parse_config(raw)
    NW, raw = _raw(network, True)
    assert NW.parse_config(raw).expect_commit_reveal is True


def test_item1_finney_refuses_commit_reveal_true():
    # an owner ruling item 4 (2026-11-17): commit-reveal stays OFF on mainnet.
    from roa.common.errors import ConfigError

    NW, raw = _raw("finney", True)
    with pytest.raises(ConfigError, match="expect_commit_reveal must be false for finney"):
        NW.parse_config(raw)
    NW, raw = _raw("finney", False)
    assert NW.parse_config(raw).expect_commit_reveal is False


def test_item1_local_may_say_false_and_send_rules_come_from_the_file():
    NW, raw = _raw("local", False)
    config = NW.parse_config(raw)
    assert config.send_rules().expect_commit_reveal is False
    NW, raw = _raw("test", True)
    assert NW.parse_config(raw).send_rules().expect_commit_reveal is True


def test_item1_the_validator_command_builds_send_rules_from_the_config_not_the_chain():
    from pathlib import Path

    import roa.economy.__main__ as M

    text = Path(M.__file__).read_text()
    assert "SendRules(expect_commit_reveal=config.expect_commit_reveal)" in text
    assert "SendRules(expect_commit_reveal=chain_settings.commit_reveal)" not in text


# ---------------------------------------------------------------- item 2 -----
def _m(m, history, council=None, before=None, month_before=None, replacement=None):
    # CG3-6: a Council cut must name the published replacement evidence; H for month 7 here
    replacement = {7: H} if replacement is None else replacement
    return C.lane_b_state(S, _day(30 * (m - 1)), P, history, council, before, month_before, replacement)


def test_item2_council_decisions_before_three_waiting_months_are_refused():
    history = {3: 500}  # month 4 cut; months 5, 6, 7 wait
    for month in (5, 6, 7):
        for decision in (C.COUNCIL_WAIT, C.council_cut(H)):
            with pytest.raises(C.ScoreError, match="3 waiting months"):
                _m(month, history, {month: decision})
    assert _m(8, history, {8: C.COUNCIL_WAIT}).waiting_months == 0


def test_item2_council_cut_needs_replacement_and_evidence_hash():
    with pytest.raises(C.ScoreError, match="not replaced"):
        _m(8, {3: 500}, {8: C.council_cut(H)})
    with pytest.raises(C.ScoreError, match="evidence hash"):
        _m(8, {3: 500, 7: 1000}, {8: C.COUNCIL_CUT})
    with pytest.raises(C.ScoreError):
        C.council_cut("not-a-hash")
    assert _m(8, {3: 500, 7: 1000}, {8: C.council_cut(H)}).b_bp == 3000


def test_item2_lane_a_above_10000_bp_is_refused():
    with pytest.raises(C.ScoreError, match="10000"):
        _m(5, {3: 10_001})
    assert _m(5, {3: 10_000, 4: 10_000}).b_bp == 3000


def test_item2_cuts_taken_persist_so_b_never_rises():
    full = {3: 500, 4: 1000}
    assert _m(5, full).cuts_taken == 2
    with pytest.raises(C.ScoreError, match="never rises"):
        _m(5, {3: 500}, before=2)  # yesterday recorded 2 cuts; inputs that give 1 are refused
    assert _m(5, full, before=2).b_bp == 3000


def test_item2_pipeline_chain_of_days_carries_lane_b_cuts():
    from roa.economy import pipeline as PL

    prev = {"day": "2027-03-01", "inputs": {"lane_a_bp_by_month": {"3": 500}}, "outputs": {"lane_b_cuts_taken": 1}}
    PL._check_lane_b_carried(prev, {"day": "2027-03-02", "inputs": {"lane_b_cuts_before": 1, "lane_a_bp_by_month": {"3": 500}}})
    with pytest.raises(PL.EvidenceError, match="carry"):
        PL._check_lane_b_carried(prev, {"day": "2027-03-02", "inputs": {"lane_a_bp_by_month": {"3": 500}}})
    with pytest.raises(PL.EvidenceError, match="rewrites Lane A"):
        PL._check_lane_b_carried(prev, {"day": "2027-03-02", "inputs": {"lane_b_cuts_before": 1, "lane_a_bp_by_month": {"3": 9000}}})


# ---------------------------------------------------------------- item 3 -----
WORK = " ".join(f"word{i} alpha beta" for i in range(40))


def item(rid, hk, cl, utc, text=WORK, **kw):
    digest = kw.pop("digest", None) or sha256_hex((text or rid).encode())
    return CP.DeliveryItem(rid, "job-" + rid, hk, cl, utc, digest, text, **kw)


def test_item3_timestamps_must_be_utc_and_are_compared_as_times():
    with pytest.raises(CP.CopyError, match="UTC"):
        item("r1", "a", "c", "2026-12-01T10:00:00+01:00")
    with pytest.raises(CP.CopyError, match="UTC"):
        item("r1", "a", "c", "2026-12-01T10:00:00")
    early = item("r9", "a", "c1", "2026-12-01T09:59:00+00:00")
    late = item("r1", "b", "c2", "2026-12-01T10:00:00Z")
    assert CP.find_copies([late, early]).credited == ["r9"]


def test_item3_chain_commit_block_decides_the_original():
    a = item("r1", "a", "c1", "2026-12-01T08:00:00Z", commit_block=500)  # earlier stated time, later block
    b = item("r2", "b", "c2", "2026-12-01T09:00:00Z", commit_block=400)
    c = item("r0", "c", "c3", "2026-11-01T00:00:00Z")  # no chain block: after every on-chain delivery
    report = CP.find_copies([a, b, c])
    assert report.credited == ["r2"] and report.zeroed["r1"].original_record_id == "r2"
    assert report.zeroed["r0"].original_record_id == "r2"


def test_item3_text_is_required_unless_deterministic():
    with pytest.raises(CP.CopyError, match="text"):
        CP.DeliveryItem("r1", "j", "a", "c", "2026-12-01T10:00:00Z", H)
    CP.DeliveryItem("r1", "j", "a", "c", "2026-12-01T10:00:00Z", H, deterministic=True)


def test_item3_padding_does_not_hide_a_copy():
    # Fix pass 3 (CG3-4): containment counts only between texts of comparable length (the
    # smaller holds >= 50% of the larger's shingles); padding within that range is still caught.
    padded = WORK + " " + " ".join(f"novel{i} filler{i}" for i in range(30))
    report = CP.find_copies([item("r1", "a", "c1", "2026-12-01T10:00:00Z"), item("r2", "b", "c2", "2026-12-01T11:00:00Z", padded)])
    assert report.zeroed["r2"].reason == CP.REASON_NEAR_TEXT and CP.similarity_bp(CP.shingles(WORK), CP.shingles(padded)) < 9000


def test_item3_drift_chains_lead_back_to_the_first_original():
    words = WORK.split()
    texts = [WORK]
    for step in range(1, 8):
        w = list(texts[-1].split())
        w[step * 10] = f"changed{step}"
        texts.append(" ".join(w))
    items = [item(f"r{i}", f"h{i}", f"c{i}", f"2026-12-01T1{i}:00:00Z", t) for i, t in enumerate(texts)]
    report = CP.find_copies(items, near_bp=9000)
    assert report.credited == ["r0"] and all(f.original_record_id == "r0" for f in report.zeroed.values())
    assert len(words) == 120


def test_item3_deterministic_duplicates_are_capped():
    same = [item(f"r{i}", f"h{i}", f"c{i % 7}", f"2026-12-01T10:{i:02d}:00Z", None, digest=H, deterministic=True) for i in range(9)]
    report = CP.find_copies(same, deterministic_cap=5)
    assert len(report.credited) == 5 and not report.incidents
    assert report.zeroed["r7"].reason == CP.REASON_DETERMINISTIC_CLUSTER  # cluster c0 already paid
    assert all(not f.offence for f in report.zeroed.values())


def test_item3_report_publishes_the_cluster():
    report = CP.find_copies([item("r1", "a", "c1", "2026-12-01T10:00:00Z"), item("r2", "b", "c2", "2026-12-01T11:00:00Z")])
    assert report.to_dict()["incidents"][0]["cluster"] == "c2"


def test_item3_items_round_trip_for_rebuild_and_pipeline_zeroes_supply():
    from roa.economy import pipeline as PL

    a = item("r1", "a", "c1", "2026-12-01T10:00:00Z", commit_block=3)
    assert CP.DeliveryItem.from_dict(a.to_dict()) == a

    class Job:
        def __init__(self, job_id):
            self.job_id = job_id

    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Counted:
        job: object
        supply_usd_micro: int
        demand_usd_micro: int
        reasons: tuple

    b = item("r2", "b", "c2", "2026-12-01T11:00:00Z")
    report = CP.find_copies([a, b])
    out = PL.apply_copy_report([Counted(Job("job-r1"), 10, 5, ()), Counted(Job("job-r2"), 10, 5, ())], report, [a, b])
    assert [(x.supply_usd_micro, x.demand_usd_micro) for x in out] == [(10, 5), (0, 5)]
    assert out[1].reasons == (CP.ZEROED_JOB_REASON,)


# ---------------------------------------------------------------- item 4 -----
HK = "5" + "F" * 47  # a hotkey-shaped id


def test_item4_value_scan_finds_a_hotkey_inside_a_string():
    assert SV.is_aggregate_only({"note": "fine"}, [HK])
    assert not SV.is_aggregate_only({"note": "voted by " + HK}, [HK])
    assert not SV.is_aggregate_only({HK: 1}, [HK])
    with pytest.raises(SV.SealedVoteError):
        SV.assert_aggregate_only([{"x": HK}], [HK])


def test_item4_public_dict_refuses_to_leak_a_voter():
    from roa.governance.tally import BallotRecord, ProposalResult, Tally

    ballot = BallotRecord(hotkey=HK, commit_block=1, reveal_round=1, sealed_sha256=None, head=None, line=None, valid=False,
                          void_reason="x", advisory=False)
    result = ProposalResult(17, "law", 0, 0, 0, 0, 1, 0, 0, 0, False, False, "lapsed")
    tally = Tally("bb" * 32, "2026-11-09", 7, 1, (ballot,), (result,), 1, 0, False, ballot_format=SV.BALLOT_FORMAT)
    assert SV.is_aggregate_only(tally.public_dict(), [HK])
    leaky_result = ProposalResult(17, "law " + HK, 0, 0, 0, 0, 1, 0, 0, 0, False, False, "lapsed")
    leaky = Tally("bb" * 32, "2026-11-09", 7, 1, (ballot,), (leaky_result,), 1, 0, False, ballot_format=SV.BALLOT_FORMAT)
    with pytest.raises(SV.SealedVoteError):
        leaky.public_dict()


def _commits(scope, voter, lines_blocks):
    salt = bytes([7]) * 32
    return [SV.Commit(voter, SV.commitment(scope, voter, salt, line), block) for line, block in lines_blocks], salt


def test_item4_same_block_tie_break_is_order_free_and_late_commits_keep_the_last():
    scope = "s"
    commits, salt = _commits(scope, "v1", [("a", 100), ("b", 100)])
    # an owner ruling option A (CR2 fix): same block -> the EARLIER extrinsic index counts, whatever the hashes
    for a_index, b_index in ((2, 3), (3, 2)):
        indexed = [replace(commits[0], extrinsic_index=a_index), replace(commits[1], extrinsic_index=b_index)]
        first, first_line = (indexed[0], "a") if a_index < b_index else (indexed[1], "b")
        for order in (indexed, list(reversed(indexed))):
            opened = SV.open_ballots(scope, order, {"v1": SV.Reveal("v1", salt, first_line)}, roll=["v1"],
                                     first_block=50, last_block=150)
            assert opened[0].valid and opened[0].commit_sha256 == first.commit_sha256
    winner = min(commits, key=lambda c: c.commit_sha256)  # no index on either: the fallback, the lower hash counts
    line = "a" if winner is commits[0] else "b"
    for order in (commits, list(reversed(commits))):
        opened = SV.open_ballots(scope, order, {"v1": SV.Reveal("v1", salt, line)}, roll=["v1"], first_block=50, last_block=150)
        assert opened[0].valid and opened[0].commit_sha256 == winner.commit_sha256
    late, _ = _commits(scope, "v2", [("a", 200), ("b", 300)])
    opened = SV.open_ballots(scope, late, {}, roll=["v2"], first_block=50, last_block=150)
    assert opened[0].block == 300 and opened[0].void_reason == SV.VOID_LATE_COMMIT
    with pytest.raises(SV.SealedVoteError):
        SV.Commit("v", H, -1)


def test_item4_reveal_after_the_deadline_is_void():
    scope = "s"
    commits, salt = _commits(scope, "v1", [("a", 100)])
    on_time = SV.Reveal("v1", salt, "a", received_block=160)
    late = SV.Reveal("v1", salt, "a", received_block=999)
    assert SV.open_ballots(scope, commits, {"v1": on_time}, roll=["v1"], first_block=50, last_block=150, reveal_deadline_block=200)[0].valid
    void = SV.open_ballots(scope, commits, {"v1": late}, roll=["v1"], first_block=50, last_block=150, reveal_deadline_block=200)
    assert void[0].void_reason == SV.VOID_REVEAL_LATE


# ---------------------------------------------------------------- item 5 -----
def cand(cid, cluster, **kw):
    base = dict(candidate_id=cid, cluster=cluster, work_cycles=(True,) * 6, declaration_day="2027-02-20",
                bond_posted_usd=100, bond_wallet_sha256=H, human_check_passed=True)
    base.update(kw)
    return CE.Candidate(**base)


def test_item5_only_the_active_roll_votes_and_void_counts_are_published():
    contribution = {f"v{i}": 100 for i in range(10)}
    approvals = {f"v{i}": ["a"] for i in range(10)} | {"ghost": ["a"]}
    # CG3-7: active_roll_clusters == len(active_roll); the roll is filled to 16 with clusters that do not vote
    result = CE.count_approvals([cand("a", "k1")], approvals, contribution, full_roll_clusters=16,
                                active_roll=[f"v{i}" for i in range(6)] + ["ghost"] + [f"idle{i}" for i in range(9)], active_roll_clusters=16)
    assert result.votes_counted == 6 and dict(result.void_counts) == {CE.VOID_NOT_ACTIVE: 4, CE.VOID_NO_CONTRIBUTION: 1}
    assert _published(result).public_dict()["void_ballots"] == {CE.VOID_NOT_ACTIVE: 4, CE.VOID_NO_CONTRIBUTION: 1}


def test_item5_quorum_exactly_30_percent_is_met():
    # CG3-7: full_roll_clusters >= active roll, so the case is 20 clusters: 6 voting is exactly
    # 30% (threshold ceil(sqrt(20)) = 5 is met); 5 voting is 25%.
    roll = [f"v{i}" for i in range(20)]
    contribution = {c: 100 for c in roll}
    three = CE.count_approvals([cand("a", "k1")], {c: ["a"] for c in roll[:6]}, contribution, full_roll_clusters=20, active_roll=roll)
    two = CE.count_approvals([cand("a", "k1")], {c: ["a"] for c in roll[:5]}, contribution, full_roll_clusters=20, active_roll=roll)
    assert three.quorum_met and not two.quorum_met


def test_item5_first_election_exactly_20_percent_passes_and_future_report_is_invalid():
    ten = {f"k{i}": 100 for i in range(10)}
    exact = ten | {"k0": 225}  # 225 of 1125 = exactly 20%
    assert CE.first_election(exact, "2027-01-01", "2027-03-15", None).may_hold
    assert not CE.first_election(ten | {"k0": 226}, "2027-01-01", "2027-03-15", None).may_hold
    with pytest.raises(CE.CouncilError):
        CE.first_election(ten, "2027-01-01", "2027-03-15", "2027-04-01")


def test_item5_party_votes_do_not_count_in_an_appeal():
    council = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True) for i in range(5)]
    bench = {f"b{i}": f"k{i}" for i in range(8)}
    appeal = CE.Appeal("a1", parties=("m1", "m2"))
    votes = {"m0": True, "m1": True, "m2": True, "m3": False, "m4": False}
    route = CE.appeal_route(appeal, seated=True, interim_holder=None, council=council, council_votes=votes, bench=bench, seed="s")
    assert route.decided_by == "bench-panel"  # only 1 vote for among non-parties


def test_item5_panel_excludes_party_clusters_and_owner_linked_bench():
    bench = {f"b{i}": f"k{i}" for i in range(8)}
    appeal = CE.Appeal("a1", parties=("k1", "k2"), owner_linked_case=True)
    for seed in ("s1", "s2", "s3", "s4", "s5"):
        route = CE.appeal_route(appeal, seated=False, interim_holder="owner", council=[], council_votes=None, bench=bench, seed=seed,
                                bench_owner_linked=["b3", "b4"])
        assert route.decided_by == "bench-panel" and not set(route.deciders) & {"b1", "b2", "b3", "b4", "owner"}


def test_item5_removal_works_with_a_vacant_seat():
    assert CE.removal_for_cause(2, 3, 0) and not CE.removal_for_cause(1, 3, 0)
    assert CE.removal_for_cause(2, 3, 1)  # 2 of the 2 who may vote
    assert CE.removal_for_cause(3, 4, 0) and CE.removal_for_cause(2, 4, 1) and not CE.removal_for_cause(2, 4, 0)
    with pytest.raises(CE.CouncilError):
        CE.removal_for_cause(1, 2, 0)

def _published(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here."""
    import dataclasses

    from roa.governance import sealed_vote as _SV

    return dataclasses.replace(result, ballot_format=_SV.BALLOT_FORMAT)
