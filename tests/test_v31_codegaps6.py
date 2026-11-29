"""Fix pass 6 (an owner ruling): one test per fix. Ids as in FIX-LOG6.md.

Round-6 audits: AUDIT-FABLE6 (F6-*), AUDIT-GLM6 (G6-*), AUDIT-DEEPSEEK6 (DS6-*).
Written without a test run (the fix seat cannot run tests): the test server runs the full suite.
CR10 (an owner ruling STRICT AUDITS, test contract, L110): every audit is given the official registered set of the round,
the set its count used: _registered(week), the hotkeys the chain registers.
"""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import date, timedelta
from itertools import product

import pytest

from roa.common.canonical import hash_canonical, tagged_hash
from roa.common.testing import throwaway_keypair
from roa.economy import copies as CP
from roa.economy import networks as NW
from roa.economy import pipeline as PL
from roa.governance import council as CE
from roa.governance import sealed_vote as SV
from roa.governance.tally import (
    VOID_NOT_REGISTERED,
    VOID_OUTSIDE_WINDOW,
    audit_commit_reveal,
    count_commit_reveal,
    verify_ballot_proof,
)

S = "2026-11-13"  # the same start day as the CG4 / CG5 chain helpers
H = "ab" * 32


def _day(days: int) -> str:
    return (date.fromisoformat(S) + timedelta(days=days)).isoformat()


def _ballot(tally, hotkey):
    return [ballot for ballot in tally.ballots if ballot.hotkey == hotkey][0]


def _stamped(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here (the same helper as _published() in test_governance_tally)."""
    return replace(result, ballot_format=SV.BALLOT_FORMAT)


class _Job:
    """Just enough of a settled job for the delivery-item helper of the CG4 tests."""

    def __init__(self, job_id: str, supplier: str) -> None:
        self.job_id = job_id
        self.supplier = supplier


# ------------------------------------------------------------ ballots (A, D, G6-1) ----


def test_f6_a1_the_ballot_root_cannot_be_rebuilt_from_public_data_and_guessed_lines():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YNYNYYNN--")
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    published = _stamped(tally).public_dict()["ballots_root"]
    assert len(tally.ballots) == 8 and all(ballot.salt is not None for ballot in tally.ballots)
    assert all("salt" in ballot.to_dict() for ballot in tally.ballots)  # in the private record only
    hits = 0
    for guess in product("YN", repeat=len(tally.ballots)):  # every set of lines a voter roll allows
        ballots = tuple(replace(ballot, line=f"ROA1|P17:{choice}", choices={17: choice}, salt=None)
                        for ballot, choice in zip(tally.ballots, guess))
        hits += replace(tally, ballots=ballots).ballots_root() == published
    assert hits == 0
    # the true lines without the secrets do not give the root either (the leak before pass 6)
    stripped = tuple(replace(ballot, salt=None) for ballot in tally.ballots)
    assert replace(tally, ballots=stripped).ballots_root() != published


def test_f6_a1_a_void_ballot_record_keeps_the_clerks_nonce():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YN--------")
    voter = week.keys[1].ss58_address
    del reveals[voter]
    secret = bytes(range(32))
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week), leaf_secret=secret)
    void = _ballot(tally, voter)
    assert void.void_reason == SV.VOID_NOT_REVEALED
    assert void.salt == SV.leaf_nonce(secret, week.record.sha256, voter) and void.to_dict()["salt"] == void.salt
    without = count_commit_reveal(week.record, commits, reveals, _registered(week))
    assert _ballot(without, voter).salt is None and "salt" not in _ballot(without, voter).to_dict()
    with pytest.raises(SV.SealedVoteError):
        SV.leaf_nonce(b"short", week.record.sha256, voter)


def test_f6_a2_a_voter_gets_a_proof_and_an_auditor_can_recount():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YYNA------")
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    root = _stamped(tally).public_dict()["ballots_root"]
    for ballot in tally.ballots:
        proof = tally.ballot_proof(ballot.hotkey)
        assert proof["ballot"]["line"] == ballot.line and verify_ballot_proof(proof, root)
        assert verify_ballot_proof(json.loads(json.dumps(proof)), root)  # survives being stored as JSON
    proof = tally.ballot_proof(tally.ballots[0].hotkey)
    bad = "ROA1|P17:Y" if proof["ballot"]["line"] == "ROA1|P17:N" else "ROA1|P17:N"  # always a CHANGED line (the voter order is random)
    assert not verify_ballot_proof(dict(proof, ballot=dict(proof["ballot"], line=bad)), root)
    assert not verify_ballot_proof(proof, "00" * 32)
    with pytest.raises(KeyError):
        tally.ballot_proof("not-a-voter")
    audit_commit_reveal(week.record, commits, tally, registered_at_round=_registered(week))  # the honest record passes
    yes_voter = week.keys[0].ss58_address
    moved = tuple(replace(b, line="ROA1|P17:N", choices={17: "N"}) if b.hotkey == yes_voter else b for b in tally.ballots)
    with pytest.raises(SV.SealedVoteError, match="do not open"):
        audit_commit_reveal(week.record, commits, replace(tally, ballots=moved), registered_at_round=_registered(week))
    wrong = replace(tally, results=tuple(replace(result, yes=result.yes + 1) for result in tally.results))
    with pytest.raises(SV.SealedVoteError, match="counting the record again"):
        audit_commit_reveal(week.record, commits, wrong, registered_at_round=_registered(week))
    # CR7: the record now carries the count's registered set, so a dropped ballot is refused one check earlier
    # ("the registered set ... names a voter with no ballot record"); either refusal is the same contract.
    with pytest.raises(SV.SealedVoteError,
                       match="missing from the record|registered set in the record names a voter with no ballot record"):
        audit_commit_reveal(week.record, commits, replace(tally, ballots=tally.ballots[1:]),
                            registered_at_round=_registered(week))
    with pytest.raises(SV.SealedVoteError, match="commit-reveal"):
        audit_commit_reveal(week.record, commits, week.tally(), registered_at_round=_registered(week))


def test_f6_a3_a_timelock_tally_is_never_published_as_aggregate_only():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    week.votes("YN--------")
    timelock = week.tally()
    assert timelock.ballot_mode == "timelock"
    with pytest.raises(SV.SealedVoteError, match="timelock"):
        timelock.public_dict()
    commits, reveals = _cr_commits(week, "YN--------")
    counted = count_commit_reveal(week.record, commits, reveals, _registered(week))
    assert counted.ballot_mode == "commit-reveal" and _stamped(counted).public_dict()["aggregate_only"] is True
    # CR3-FIX (2) (an owner ruling): the list count itself is internal only and is refused for publishing.
    assert counted.ballot_format == SV.LIST_BALLOT_FORMAT
    with pytest.raises(SV.OldBallotFormatError):
        counted.public_dict()


def test_f6_d1_a_junk_reveal_in_a_voters_name_does_not_void_its_ballot():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YY--------")
    voter = week.keys[0].ss58_address
    junk = SV.Reveal(voter, bytes([99]) * 32, "ROA1|P17:N")
    reveals[voter] = [junk, reveals[voter]]
    ballot = _ballot(count_commit_reveal(week.record, commits, reveals, _registered(week)), voter)
    assert ballot.valid and ballot.line == "ROA1|P17:Y"
    reveals[voter] = [junk]
    assert _ballot(count_commit_reveal(week.record, commits, reveals, _registered(week)), voter).void_reason == SV.VOID_REVEAL_MISMATCH
    # the same rule for opened ballots (the Council election)
    salt = bytes([1]) * 32
    commit = SV.Commit("v1", SV.commitment("scope", "v1", salt, "a"), 150)
    window = dict(roll=["v1"], first_block=100, last_block=200, reveal_deadline_block=250)
    candidates = [SV.Reveal("v1", bytes([2]) * 32, "b", received_block=155), SV.Reveal("v1", salt, "a", received_block=160)]
    opened = SV.open_ballots("scope", [commit], {"v1": candidates}, **window)
    assert opened[0].valid and opened[0].line == "a" and opened[0].salt == salt.hex()
    late = SV.open_ballots("scope", [commit], {"v1": [SV.Reveal("v1", salt, "a", received_block=300)]}, **window)
    assert late[0].void_reason == SV.VOID_REVEAL_LATE
    with pytest.raises(SV.SealedVoteError):
        SV.candidate_reveals(["not a reveal"])


def test_f6_d2_the_clerk_signs_a_receipt_a_voter_can_show():
    clerk, other = throwaway_keypair(), throwaway_keypair()
    head = SV.commitment("scope", "v1", bytes([1]) * 32, "a")
    receipt = SV.make_receipt(clerk, "scope", "v1", head, 160)
    assert set(receipt) == set(SV.RECEIPT_FIELDS) and "line" not in receipt and "salt" not in receipt
    assert SV.verify_receipt(receipt, clerk.ss58_address)
    assert SV.verify_receipt(json.loads(json.dumps(receipt)), clerk.ss58_address)
    assert not SV.verify_receipt(receipt, other.ss58_address)
    assert not SV.verify_receipt(dict(receipt, received_block=161), clerk.ss58_address)
    assert not SV.verify_receipt(dict(receipt, voter="v2"), clerk.ss58_address)
    assert not SV.verify_receipt(dict(receipt, line="a"), clerk.ss58_address)
    forged = dict(SV.make_receipt(other, "scope", "v1", head, 160), clerk_ss58=clerk.ss58_address)
    assert not SV.verify_receipt(forged, clerk.ss58_address)
    with pytest.raises(SV.SealedVoteError):
        SV.receipt_message("scope", "v1", "not-a-hash", 160)


def test_f6_d5_a_received_block_is_a_whole_number():
    for bad in (True, -1, "160", 1.5):
        with pytest.raises(SV.SealedVoteError):
            SV.Reveal("v1", bytes([1]) * 32, "a", received_block=bad)
    assert SV.Reveal("v1", bytes([1]) * 32, "a", received_block=0).received_block == 0


def test_g6_1_registration_deadline_and_window_on_the_commit_reveal_path():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YYN-------")
    gone = week.keys[2].ss58_address  # deregistered before round R
    registered = [hotkey for hotkey in _registered(week) if hotkey != gone]
    assert _ballot(count_commit_reveal(week.record, commits, reveals, registered), gone).void_reason == VOID_NOT_REGISTERED
    voter = week.keys[0].ss58_address
    for block, reason in ((500, None), (501, SV.VOID_REVEAL_LATE)):  # the deadline block itself is in time
        timed = {hotkey: replace(reveal, received_block=0) for hotkey, reveal in reveals.items()}
        timed[voter] = replace(reveals[voter], received_block=block)
        counted = count_commit_reveal(week.record, commits, timed, _registered(week), reveal_deadline_block=500)
        assert _ballot(counted, voter).void_reason == reason
    late, late_reveals = _cr_commits(week, "---N------", block=week.record.window_last_block + 1)
    counted = count_commit_reveal(week.record, list(commits) + list(late), {**reveals, **late_reveals}, _registered(week))
    assert _stamped(counted).public_dict()["void_counts"].get(VOID_OUTSIDE_WINDOW) == 1


# ------------------------------------------------------------- Council (E, DS6-e, G6-8) ----


def _contribution(n: int) -> dict:
    return {f"k{i}": 100 for i in range(n)}


def test_f6_e1_published_totals_hold_no_weighted_figure():
    from test_v31_council_election import cand

    contribution = _contribution(6)
    approvals = {f"k{i}": ["c1"] for i in range(5)}
    approvals["k5"] = ["c2"]
    result = CE.count_approvals([cand("c1", "k1"), cand("c2", "k2")], approvals, contribution,
                                full_roll_clusters=6, active_roll=list(contribution))
    public = _stamped(result).public_dict()
    assert all(set(total) == {"candidate_id", "approving_clusters_count", "passes_both_counts"} for total in public["totals"])
    assert "weighted" not in json.dumps(public)
    assert result.counts[0].weighted > 0  # kept in the Clerk's private record


def test_f6_e3_seats_are_filled_in_the_order_of_the_count():
    from test_v31_council_election import cand

    linked = CE.LinkFacts(contributor=True)
    candidates = [cand("v1", "k1", links=linked), cand("o1", "k2", seat=CE.SEAT_OMBUD, links=linked), cand("v2", "k3")]
    contribution = _contribution(12)
    approvals = {f"k{i}": (["v1", "o1", "v2"] if i < 9 else ["v1"]) for i in range(12)}
    result = CE.count_approvals(candidates, approvals, contribution, full_roll_clusters=12, active_roll=list(contribution),
                                seats_open={CE.SEAT_OVERSIGHT: 2, CE.SEAT_OMBUD: 1})
    assert result.counts[0].candidate_id == "v1"  # first in the count
    seats = {cid: seat for seat, cid in result.elected}
    assert seats == {"v1": CE.SEAT_OVERSIGHT, "v2": CE.SEAT_OVERSIGHT}  # before pass 6: o1 took the ombud seat, v1 was skipped
    assert result.skipped_owner_linked == ("o1",)
    assert "o1" in result.runners_up  # still on the E7 vacancy list
    by_id = {c.candidate_id: c for c in candidates}
    assert CE.fill_vacancy(CE.SEAT_OMBUD, result.runners_up, by_id, interim_holder=None, seated_owner_linked=0)["filled_by"] == "o1"
    assert CE.fill_vacancy(CE.SEAT_OMBUD, result.runners_up, by_id, interim_holder=None, seated_owner_linked=1)["filled_by"] is None


def test_f6_e4_a_councillor_from_a_partys_cluster_steps_aside():
    from test_v31_council_election import SEED, bench

    appeal = CE.Appeal("a1", parties=("m1", "k5"))
    votes = {"m0": True, "m2": True, "m3": True, "m1": False, "m4": False}
    plain = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True) for i in range(5)]
    route = CE.appeal_route(appeal, seated=True, interim_holder=None, council=plain, council_votes=votes, bench=bench(6), seed=SEED)
    assert route.decided_by == "council"
    clustered = [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True, cluster=("k5" if i == 0 else f"q{i}")) for i in range(5)]
    route = CE.appeal_route(appeal, seated=True, interim_holder=None, council=clustered, council_votes=votes, bench=bench(6), seed=SEED)
    assert route.decided_by == "bench-panel" and "m0" not in route.deciders  # m0 is from the party's cluster k5
    shared = [CE.Member("m1", CE.SEAT_OVERSIGHT, True, cluster="q1"), CE.Member("m2", CE.SEAT_OVERSIGHT, True, cluster="q1")]
    shared += [CE.Member(f"m{i}", CE.SEAT_OVERSIGHT, True, cluster=f"q{i}") for i in (0, 3, 4)]
    route = CE.appeal_route(CE.Appeal("a3", parties=("m1",)), seated=True, interim_holder=None, council=shared,
                            council_votes={"m0": True, "m2": True, "m3": True}, bench=bench(6), seed=SEED)
    assert route.decided_by == "bench-panel"  # m2 shares the party's cluster: only 2 votes for remain
    with_interim = dict(bench(6), interim="k9")
    for n in range(12):  # the interim holder never sits on an owner-linked case, seated or not
        route = CE.appeal_route(CE.Appeal(f"o{n}", ("x",), owner_linked_case=True), seated=True, interim_holder="interim",
                                council=plain, council_votes=None, bench=with_interim, seed=SEED)
        assert route.decided_by == "bench-panel" and "interim" not in route.deciders


def test_ds6_e1_seated_owner_linked_is_zero_or_one():
    from test_v31_council_election import cand

    candidate = cand("c1", "k1")
    contribution = _contribution(4)
    approvals = {f"k{i}": ["c1"] for i in range(4)}
    for bad in (-1, 2, True, "0"):
        with pytest.raises(CE.CouncilError, match="seated_owner_linked"):
            CE.count_approvals([candidate], approvals, contribution, full_roll_clusters=4, active_roll=list(contribution),
                               seated_owner_linked=bad)
        with pytest.raises(CE.CouncilError, match="seated_owner_linked"):
            CE.fill_vacancy(CE.SEAT_OVERSIGHT, ["c1"], {"c1": candidate}, interim_holder=None, seated_owner_linked=bad)


def test_ds6_e2_a_ballot_naming_someone_not_standing_is_void():
    from test_v31_council_election import cand

    contribution = _contribution(10)
    approvals = {"k0": ["c1"], "k1": ["c1"], "k2": ["ghost"], "k3": ["c1", "ghost"], "k4": []}
    result = CE.count_approvals([cand("c1", "k1")], approvals, contribution, full_roll_clusters=10, active_roll=list(contribution))
    assert result.votes_counted == 3  # k0, k1 and the abstaining k4
    assert dict(result.void_counts)[CE.VOID_NOT_STANDING] == 2
    assert result.counts[0].clusters == 2


def test_ds6_e3_removal_counts_are_whole_numbers():
    assert CE.removal_for_cause(3, 4, 0)
    for args in ((True, 4, 0), (3, 4, True), (3, 4.0, 0)):
        with pytest.raises(CE.CouncilError, match="whole numbers"):
            CE.removal_for_cause(*args)


def test_g6_8_owner_veto_check_summary_and_signing():
    assert CE.owner_veto_allowed("key-compromise", overrides_welfare_vote=False, published_within_hours=24) == []
    assert len(CE.owner_veto_allowed("disagree", overrides_welfare_vote=True, published_within_hours=25)) == 3
    assert CE.public_check_summary([True, False, True]) == {"checked": 3, "passed": 2}
    assert CE.public_check_summary([]) == {"checked": 0, "passed": 0}
    assert not CE.may_sign(CE.Member("ai", CE.SEAT_OMBUD, True, kind=CE.KIND_AI))
    assert CE.may_sign(CE.Member("h", CE.SEAT_OMBUD, True))


# --------------------------------------------------------------- copies (B, G6-2) ----


def test_f6_b1_published_shingle_hashes_are_keyed_with_the_days_texts():
    from test_v31_codegaps4 import NEAR, WORK, _items

    jobs = [_Job("j0", "hka"), _Job("j1", "hkb")]
    a, b = _items(jobs, [WORK, NEAR])
    finding = CP.find_copies([a, b]).zeroed["r1"]
    published = set(finding.shared_shingle_hashes)
    shared = CP.shingles(WORK) & CP.shingles(NEAR)
    assert shared and len(published) == len(shared)
    unkeyed = {tagged_hash("delivery-shingle", s.encode("utf-8")).hex() for s in shared}
    assert not unkeyed & published  # a guessed phrase can no longer be tested against them
    key = CP.shingle_key([a, b])
    assert {CP.shingle_hash(s, key) for s in shared} == published  # whoever holds the texts re-derives them
    assert CP.shingle_key([a, _items(jobs, [WORK, NEAR + " extra"])[1]]) != key
    with pytest.raises(CP.CopyError):
        CP.shingle_hash("one two three four five", b"short")


def test_f6_b5_a_near_finding_must_name_a_first_original():
    from test_v31_codegaps4 import NEAR, WORK, _items

    a, b, c = _items([_Job(f"j{n}", f"hk{n}") for n in range(3)], [WORK, WORK, NEAR])  # b copies a; c is near
    report = CP.find_copies([a, b, c])
    near = report.zeroed["r2"]
    assert near.reason == CP.REASON_NEAR_TEXT and near.original_record_id == "r0"
    publics = [item.public() for item in (a, b, c)]
    published = report.to_dict()
    assert CP.report_from_public(publics, published).to_dict() == published
    moved = replace(near, original_record_id="r1")  # name the copy as the original, root made to match
    forged = json.loads(json.dumps(published))
    forged["zeroed"] = [moved.to_dict() if f["record_id"] == "r2" else f for f in forged["zeroed"]]
    forged["near_audit_root"] = CP.near_audit_root([moved])
    with pytest.raises(CP.CopyError, match="first original"):
        CP.report_from_public(publics, forged)


# ------------------------------------------------------------- pipeline (B, C, DS6-c) ----


def test_f6_b2_every_job_credited_today_needs_its_delivery_item():
    from test_v31_codegaps4 import OTHER, WORK, _items, _world_inputs

    inputs, jobs = _world_inputs()
    with pytest.raises(PL.EvidenceError, match="every job credited today needs its delivery item"):
        PL.run_epoch(replace(inputs, copy_items=tuple(_items(jobs[:2], [WORK, OTHER]))))
    third = " ".join(f"thirdwork{i} kappa lambda" for i in range(40))
    result = PL.run_epoch(replace(inputs, copy_items=tuple(_items(jobs, [WORK, OTHER, third]))))
    assert PL.rebuild(json.loads(json.dumps(result.evidence))).evidence_sha256 == result.evidence_sha256


def test_f6_b2_the_command_counts_the_jobs_due_today(tmp_path):
    from test_eco_pipeline_record_networks import busy_world, inputs_for

    from roa.economy import __main__ as CLI

    inputs = inputs_for(busy_world())
    (tmp_path / "settled-jobs.json").write_text(json.dumps([job.to_dict() for job in inputs.jobs]))
    due = sum(1 for job in inputs.jobs if PL.C.days_between(job.settled_day, inputs.day) == inputs.params.hold_days)
    assert due > 0 and CLI._jobs_due_today(tmp_path, inputs.params, inputs.day) == due
    assert CLI._jobs_due_today(tmp_path, inputs.params, "2030-01-01") == 0


def test_f6_b4_a_near_finding_must_be_signed_by_the_clerk_in_the_network_file():
    from test_eco_pipeline_record_networks import config
    from test_v31_codegaps4 import NEAR, OTHER, WORK, _items, _sign, _world_inputs

    inputs, jobs = _world_inputs()
    items = _items(jobs, [WORK, NEAR, OTHER])
    clerk, validator = throwaway_keypair(), throwaway_keypair()
    root = CP.find_copies(items, job_deterministic=PL._job_deterministic(jobs)).near_audit_root()
    self_signed = replace(inputs, copy_items=tuple(items), near_audit_signature=_sign(validator, root))
    PL.run_epoch(self_signed)  # with no Clerk named, any valid signature passes (the gap)
    with pytest.raises(PL.EvidenceError, match="another Clerk"):
        PL.run_epoch(replace(self_signed, clerk_ss58=clerk.ss58_address))
    good = PL.run_epoch(replace(self_signed, near_audit_signature=_sign(clerk, root), clerk_ss58=clerk.ss58_address))
    assert "clerk_ss58" not in good.evidence["inputs"]  # the reader's trust anchor is never part of the evidence
    published = json.loads(json.dumps(good.evidence))
    assert PL.rebuild(published, clerk_ss58=clerk.ss58_address).evidence_sha256 == good.evidence_sha256
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(json.loads(json.dumps(PL.run_epoch(self_signed).evidence)), clerk_ss58=clerk.ss58_address)
    raw = config(clerk_ss58=clerk.ss58_address)
    parsed = NW.parse_config(raw)
    assert parsed.clerk_ss58 == clerk.ss58_address and parsed.to_dict()["clerk_ss58"] == clerk.ss58_address
    assert "clerk_ss58" not in NW.parse_config(config()).to_dict()  # older files round-trip unchanged
    with pytest.raises(NW.ConfigError, match="clerk_ss58"):
        NW.parse_config(config(clerk_ss58="not-an-address"))
    with pytest.raises(NW.ConfigError, match="different keys"):
        NW.parse_config(config(clerk_ss58=clerk.ss58_address, validator_hotkey=clerk.ss58_address))


def test_f6_c3_every_ended_month_is_claimed_and_one_start_day_holds():
    from test_v31_codegaps4 import _file

    first = _file(_day(0), 300)
    with pytest.raises(PL.EvidenceError, match="unclaimed"):
        PL.check_chain_of_days([first, _file(_day(65), 0, {2: 0}, first)])  # month 1 left out
    PL.check_chain_of_days([first, _file(_day(65), 0, {1: 10, 2: 0}, first)])  # 300 // 30; month 2 had no day
    other = _file(_day(1), 0, None, first)
    other["inputs"]["start_day"] = _day(1)
    with pytest.raises(PL.EvidenceError, match="more than one start_day"):
        PL.check_chain_of_days([first, other])


def test_ds6_c1_c2_a_chain_names_its_start_day_and_is_checked_from_month_1():
    from test_v31_codegaps4 import _file

    unnamed = {"day": _day(0), "previous_evidence_sha256": None, "inputs": {"validation_start_sha256": H},
               "outputs": {"lane_a_bp": 0}}
    with pytest.raises(PL.EvidenceError, match="names no start_day"):
        PL.check_chain_of_days([unnamed])
    with pytest.raises(PL.EvidenceError, match="check the chain from day S"):
        PL.check_chain_of_days([_file(_day(30), 0)])
    burn = {"day": _day(-3), "previous_evidence_sha256": None, "inputs": {"burn_all": True}, "outputs": {"lane_a_bp": 0}}
    PL.check_chain_of_days([burn, _file(_day(0), 0, None, burn)])  # a burn-all day before the start is not month 1's


# ------------------------------------------------------- the commands (B-2, C-2, G6-3) ----


def test_f6_c2_the_validator_command_takes_lane_b_facts_from_the_chain(tmp_path):
    from roa.economy import __main__ as CLI

    evidence = tmp_path / "evidence"
    inputs = tmp_path / "inputs"
    evidence.mkdir()
    inputs.mkdir()
    files = []
    for n in range(30):
        item = {"day": _day(n), "previous_evidence_sha256": None, "inputs": {"start_day": S}, "outputs": {"lane_a_bp": 600}}
        (evidence / f"evidence-{item['day']}.json").write_text(json.dumps(item))
        files.append(item)
    burn = {"day": _day(-1), "inputs": {"burn_all": True}, "outputs": {"lane_a_bp": 9999}}
    (evidence / f"evidence-{burn['day']}.json").write_text(json.dumps(burn))
    previous = {"day": _day(29), "outputs": {"lane_b_cuts_taken": 0}}
    facts = CLI._lane_b_facts(evidence, inputs, previous, S, _day(30))
    assert facts["lane_a_bp_by_month"] == {1: 600}  # the burn-all day is not counted
    assert facts["lane_b_replacement_evidence"] == {1: hash_canonical(files[-1])}
    assert facts["lane_b_cuts_before"] == 0 and "lane_b_cut_month_before" not in facts
    (evidence / f"evidence-{_day(29)}.json").unlink()  # a lost day counts as 0
    assert CLI._lane_b_facts(evidence, inputs, previous, S, _day(30))["lane_a_bp_by_month"] == {1: 580}
    assert CLI._lane_b_facts(evidence, inputs, previous, None, _day(30)) == {}
    (inputs / "lane-b-council.json").write_text(json.dumps({"4": "wait"}))
    assert CLI._lane_b_facts(evidence, inputs, None, S, _day(5)) == {"lane_b_council": {4: "wait"}}


def test_f6_c2_verify_checks_a_whole_chain_of_evidence_files(tmp_path):
    from test_eco_pipeline_record_networks import busy_world, inputs_for

    from roa.economy.__main__ import EXIT_ERROR, EXIT_OK, main

    world = busy_world()
    one = PL.run_epoch(inputs_for(world))
    two = PL.run_epoch(inputs_for(world, day="2026-11-17", previous_evidence_sha256=one.evidence_sha256))
    folder = tmp_path / "evidence"
    folder.mkdir()
    for result in (one, two):
        (folder / f"evidence-{result.evidence['day']}.json").write_text(json.dumps(result.evidence))
    out, err = io.StringIO(), io.StringIO()
    assert main(["verify", "--evidence-dir", str(folder)], stdout=out, stderr=err) == EXIT_OK
    assert "2 evidence files chain" in out.getvalue()
    loose = PL.run_epoch(inputs_for(world, day="2026-11-18", previous_evidence_sha256=H))
    (folder / "evidence-2026-11-18.json").write_text(json.dumps(loose.evidence))
    out, err = io.StringIO(), io.StringIO()
    assert main(["verify", "--evidence-dir", str(folder)], stdout=out, stderr=err) == EXIT_ERROR
    assert err.getvalue()


# ------------------------------------------------------------ weights (DS6-d, G6-5) ----


def test_ds6_d_chain_commit_reveal_on_while_the_rules_expect_off_is_refused():
    from test_eco_nullweights import Stage

    from roa.economy import nullweights as N

    stage = Stage(commit_reveal=True)
    vector = stage.row().vector
    sender = N.NullWeightSender(stage.settings, stage.chain, rules=N.SendRules(expect_commit_reveal=False),
                                key_loader=lambda path: stage.operator)
    plan = sender.plan(vector)
    assert plan["ok"] is False and any("commit-reveal is on" in item for item in plan["failures"])
    with pytest.raises(N.NullRefused):
        sender.send(vector)
