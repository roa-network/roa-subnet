"""Code-gap fixes, fourth pass (CG4-1 .. CG4-8; owner decisions an owner ruling option A, an owner ruling).

Every guard added in this pass has a test here that FAILS when the guard is taken out.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from roa.api import views
from roa.api.store import BadPublication
from roa.common.canonical import hash_canonical, sha256_hex
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy.params import launch_params
from roa.governance import council as CE

P = launch_params()
S = "2026-11-13"
H = "ab" * 32
VOTER = "5VoterHotkeyForTestsOnly000000000000000000000000"


def _day(days):
    import datetime as _dt

    return (_dt.date.fromisoformat(S) + _dt.timedelta(days=days)).isoformat()


# =============================================================== CG4-1 =====
def _public_vote(**changes):
    results = [{"number": 17, "kind": "law", "yes": 1, "no": 0, "abstain": 0, "valid_ballots": 1, "roll_size": 1, "advisory_yes": 0,
                "advisory_no": 0, "advisory_abstain": 0, "threshold_met": True, "turnout_met": True, "outcome": "passed"}]
    public = {"record_sha256": "bb" * 32, "week_of": "2026-11-09", "netuid": 7, "reveal_round": 28_000_000, "ballots_root": "aa" * 32,
              "audit_sha256": "dd" * 32, "ballots_sent": 1, "ballots_valid": 1, "ballots_not_opened": 0, "void_counts": {}, "rerun": False,
              "aggregate_only": True, "results": results}
    public.update(changes)
    public = {key: value for key, value in public.items() if value is not None}
    return {"vote_id": "2026-W46", "status": "counted", **public, "tally_sha256": hash_canonical(public),
            "ballots": [{"hotkey": VOTER, "commit_block": 1, "reveal_round": 28_000_000, "sealed_sha256": "ee" * 32, "head": "ab" * 32,
                         "line": "ROA1|P17:Y", "choices": {"17": "Y"}, "valid": True, "void_reason": None, "advisory": False}]}


def test_cg4_1_counted_vote_without_void_counts_is_refused_never_zero():
    assert views.ballots_view(_public_vote())["ballots_void"] == 0  # an explicit empty count is 0
    assert views.ballots_view(_public_vote(void_counts={"the ballot could not be opened": 2}))["ballots_void"] == 2
    vote = _public_vote()
    del vote["void_counts"]
    with pytest.raises(BadPublication, match="void_counts"):
        views.ballots_view(vote)
    vote_no_rows = dict(vote, ballots=[])  # no rows either: the old code served void = 0 here
    with pytest.raises(BadPublication, match="void_counts"):
        views.ballots_view(vote_no_rows)
    for bad in ({"x": "2"}, {"x": -1}, {"x": True}, ["x"]):
        with pytest.raises(BadPublication):
            views.ballots_view(_public_vote(void_counts=bad))


# =============================================================== CG4-2 =====
def _record(**changes):
    inner = {"netuid": 7, "week_of": "2026-11-09", "proposals": [{"number": 17, "sha256": "17" * 32, "kind": "law"}],
             "roll_root": "ab" * 32, "roll_size": 1, "roll_block": 9_400_000, "reveal_round": 28_000_000,
             "window_first_block": 9_400_001, "window_last_block": 9_450_000, "founder_run_count": 0, "founding_period": False}
    inner.update(changes)
    return {"record": inner}


def test_cg4_2_whole_served_document_is_scanned_including_the_record():
    view = views.ballots_view(_public_vote(), _record())
    assert view["record"] is not None and VOTER not in json.dumps(view)
    with pytest.raises(BadPublication, match="names a voter"):
        views.ballots_view(_public_vote(), _record(roll_root="root-" + VOTER))


def test_cg4_2_record_field_formats_are_validated():
    for proposal in (
        {"number": 17, "sha256": VOTER, "kind": "law"},  # not 64-hex
        {"number": 17, "sha256": "AB" * 32, "kind": "law"},  # upper-case hex
        {"number": 17, "sha256": "17" * 32, "kind": VOTER},  # an address is not a kind
        {"number": 17, "sha256": "17" * 32, "kind": "law " + "x" * 70},  # too long
        {"number": "17", "sha256": "17" * 32, "kind": "law"},  # number not whole
    ):
        view = views.ballots_view(_public_vote(), _record(proposals=[proposal]))
        assert view["record"] is None and view["fields_withheld"] >= 1 and VOTER not in json.dumps(view)
    ok = views.ballots_view(_public_vote(), _record(proposals=[{"number": 19, "sha256": "19" * 32, "kind": "amendment of the Constitution"}]))
    assert ok["record"] is not None


# =============================================================== CG4-3 =====
SECRET = "privateworkmarker"
WORK = " ".join(f"{SECRET}{i} alpha beta" for i in range(40))  # 120 words
NEAR = WORK.replace(f"{SECRET}20 ", "changedword ")  # one word changed: Jaccard about 0.92
# Fix pass 6 (F6-B-2): with copy evidence every job credited today needs its delivery item,
# so the pipeline tests below give the third job of the busy world an unrelated text.
OTHER = " ".join(f"unrelatedwork{i} gamma delta" for i in range(40))


def _world_inputs():
    from test_eco_pipeline_record_networks import busy_world, inputs_for

    inputs = inputs_for(busy_world())
    return inputs, sorted(inputs.jobs, key=lambda job: job.job_id)


def _items(jobs, texts):
    return [CP.DeliveryItem(f"r{n}", job.job_id, job.supplier, f"c{n}", f"2026-12-01T1{n}:00:00Z", sha256_hex(text.encode()), text)
            for n, (job, text) in enumerate(zip(jobs, texts))]


def _sign(signer, root):
    from roa.common import keys

    return {"clerk_ss58": signer.ss58_address, "key_type": keys.signer_key_type(signer),
            "signature": keys.signature_to_hex(keys.sign_message(signer, CP.near_audit_message(root)))}


def test_cg4_3_near_findings_carry_hashes_and_a_root():
    a, b = _items([type("J", (), {"job_id": "j0", "supplier": "hka"}), type("J", (), {"job_id": "j1", "supplier": "hkb"})], [WORK, NEAR])
    report = CP.find_copies([a, b])
    finding = report.zeroed["r1"]
    assert finding.reason == CP.REASON_NEAR_TEXT and len(finding.shared_shingle_hashes) >= CP.NEAR_MIN_SHARED_SHINGLES
    published = report.to_dict()
    assert published["near_audit_root"] == CP.near_audit_root([finding]) and SECRET not in json.dumps(published)
    assert CP.report_from_public([a.public(), b.public()], published).to_dict() == published
    dropped = json.loads(json.dumps(published))
    dropped["zeroed"][0]["shared_shingle_hashes"] = dropped["zeroed"][0]["shared_shingle_hashes"][1:]
    with pytest.raises(CP.CopyError, match="audit root"):
        CP.report_from_public([a.public(), b.public()], dropped)
    rootless = {key: value for key, value in published.items() if key != "near_audit_root"}
    with pytest.raises(CP.CopyError, match="audit root"):
        CP.report_from_public([a.public(), b.public()], rootless)
    no_hashes = json.loads(json.dumps(published))
    del no_hashes["zeroed"][0]["shared_shingle_hashes"]
    with pytest.raises(CP.CopyError):
        CP.report_from_public([a.public(), b.public()], no_hashes)


def test_cg4_3_public_rebuild_needs_the_clerk_signed_root():
    from roa.common.testing import throwaway_keypair
    from roa.economy import pipeline as PL

    inputs, jobs = _world_inputs()
    items = _items(jobs, [WORK, NEAR, OTHER])  # fix pass 6: one item per credited job
    with pytest.raises(PL.EvidenceError, match="signed audit root"):
        PL.run_epoch(replace(inputs, copy_items=tuple(items)))  # the Clerk must sign before the file exists
    clerk, other = throwaway_keypair(), throwaway_keypair()
    root = CP.find_copies(items, job_deterministic=PL._job_deterministic(jobs)).near_audit_root()
    result = PL.run_epoch(replace(inputs, copy_items=tuple(items), near_audit_signature=_sign(clerk, root)))
    published = json.loads(json.dumps(result.evidence))
    assert SECRET not in json.dumps(published) and published["outputs"]["copies"]["near_audit_root"] == root
    with pytest.raises(PL.EvidenceError, match="clerk_ss58"):
        PL.rebuild(published)  # no Clerk named, no texts: a near finding is refused
    with pytest.raises(PL.EvidenceError, match="not signed by the Clerk"):
        PL.rebuild(published, clerk_ss58=other.ss58_address)
    assert PL.rebuild(published, clerk_ss58=clerk.ss58_address).evidence_sha256 == result.evidence_sha256
    assert PL.rebuild(published, private_copy_items=items).evidence_sha256 == result.evidence_sha256  # full re-derivation
    # a signature by another key that names the Clerk fails
    forged = json.loads(json.dumps(published))
    forged["inputs"]["near_audit_signature"] = dict(_sign(other, root), clerk_ss58=clerk.ss58_address)
    with pytest.raises(PL.EvidenceError, match="not signed by the named Clerk"):
        PL.rebuild(forged, clerk_ss58=clerk.ss58_address)
    # a shared-shingle hash taken out: the recomputed root no longer matches
    trimmed = json.loads(json.dumps(published))
    trimmed["outputs"]["copies"]["zeroed"][0]["shared_shingle_hashes"].pop()
    with pytest.raises(PL.EvidenceError, match="audit root"):
        PL.rebuild(trimmed, clerk_ss58=clerk.ss58_address)


def test_cg4_3_a_fabricated_near_finding_does_not_pass_a_public_rebuild():
    from roa.common.testing import throwaway_keypair
    from roa.economy import pipeline as PL

    inputs, jobs = _world_inputs()
    other_work = " ".join(f"distinct{i} gamma delta" for i in range(40))
    items = _items(jobs, [WORK, other_work, OTHER])  # different works: nothing to zero (fix pass 6: one item per job)
    result = PL.run_epoch(replace(inputs, copy_items=tuple(items)))
    clerk = throwaway_keypair()
    fake = json.loads(json.dumps(result.evidence))
    finding = CP.CopyFinding("r1", "r0", CP.REASON_NEAR_TEXT, True, 9500, ("ee" * 32,))
    fake["outputs"]["copies"] = {
        "credited": ["r0", "r2"], "zeroed": [finding.to_dict()],
        "incidents": [{"kind": CP.INCIDENT_COPIED, "hotkey": items[1].hotkey, "cluster": "c1", "record_id": "r1",
                       "original_record_id": "r0", "same_cluster": False}],
        "near_audit_root": CP.near_audit_root([finding]),
    }
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(fake)
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(fake, clerk_ss58=clerk.ss58_address)  # unsigned
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(fake, private_copy_items=items)  # the texts show no copy


# =============================================================== CG4-4 =====
def test_cg4_4_deterministic_findings_name_the_exact_original():
    same = [CP.DeliveryItem(f"r{i}", f"j{i}", f"h{i}", "c0" if i < 2 else f"c{i}", f"2026-12-01T10:0{i}:00Z", H, None, deterministic=True)
            for i in range(4)]
    report = CP.find_copies(same, deterministic_cap=2).to_dict()
    publics = [item.public() for item in same]
    assert CP.report_from_public(publics, report, deterministic_cap=2).to_dict() == report
    reasons = {row["record_id"]: (row["reason"], row["original_record_id"]) for row in report["zeroed"]}
    assert reasons["r1"] == (CP.REASON_DETERMINISTIC_CLUSTER, "r0") and reasons["r3"] == (CP.REASON_DETERMINISTIC_CAP, "r0")
    for rid, wrong in (("r1", "r2"), ("r3", "r2"), ("r3", "nobody")):
        bad = json.loads(json.dumps(report))
        next(row for row in bad["zeroed"] if row["record_id"] == rid)["original_record_id"] = wrong
        with pytest.raises(CP.CopyError):
            CP.report_from_public(publics, bad, deterministic_cap=2)


# =============================================================== CG4-5 =====
def _plain(rid, hotkey, text, utc):
    return CP.DeliveryItem(rid, "job-" + rid, hotkey, "c-" + rid, utc, sha256_hex(text.encode()), text)


def test_cg4_5_a_copy_padded_three_times_is_caught():
    padded = WORK + " " + " ".join(f"filler{i} padding{i}" for i in range(120))  # 120 + 240 words
    assert len(CP.shingles(padded)) >= 3 * len(CP.shingles(WORK))
    assert CP.containment_bp(CP.shingles(WORK), CP.shingles(padded)) == 0  # the comparable-length guard alone misses it
    report = CP.find_copies([_plain("r1", "a", WORK, "2026-12-01T10:00:00Z"), _plain("r2", "b", padded, "2026-12-01T11:00:00Z")])
    assert report.zeroed["r2"].reason == CP.REASON_NEAR_TEXT and report.zeroed["r2"].original_record_id == "r1"
    front = " ".join(f"filler{i} padding{i}" for i in range(120)) + " " + WORK  # padding in front works the same
    report = CP.find_copies([_plain("r1", "a", WORK, "2026-12-01T10:00:00Z"), _plain("r2", "b", front, "2026-12-01T11:00:00Z")])
    assert "r2" in report.zeroed


def test_cg4_5_a_quoted_block_in_a_long_original_is_not_a_copy():
    block = " ".join(f"quoted{i}" for i in range(60))
    long_original = " ".join(f"long{i}" for i in range(400)) + " " + block
    report = CP.find_copies([_plain("r0", "a", long_original, "2026-12-01T10:00:00Z"), _plain("r1", "b", block, "2026-12-01T11:00:00Z")])
    assert report.zeroed == {}
    # the absolute floor: a short earlier text found inside a long later one with < 30 shared shingles is not enough
    short = " ".join(f"short{i}" for i in range(25))  # 21 shingles
    later = short + " " + " ".join(f"other{i}" for i in range(200))
    assert CP.window_containment(CP.shingles(short), CP.shingle_list(later)) == (10_000, 21)
    report = CP.find_copies([_plain("r0", "a", short, "2026-12-01T10:00:00Z"), _plain("r1", "b", later, "2026-12-01T11:00:00Z")])
    assert report.zeroed == {}


# =============================================================== CG4-6 =====
def _cand(cid, cluster):
    return CE.Candidate(candidate_id=cid, cluster=cluster, work_cycles=(True,) * 6, declaration_day="2027-02-20",
                        bond_posted_usd=100, bond_wallet_sha256=H, human_check_passed=True)


def test_cg4_6_zero_contribution_clusters_are_void_and_never_count():
    real = [f"real-cluster-{i}" for i in range(2)]
    empty = [f"empty-cluster-{i}" for i in range(10)]
    contribution = {c: 100 for c in real} | {c: 0 for c in empty[:7]} | {empty[7]: -5, empty[8]: "100", empty[9]: True}
    approvals = {c: ["a"] for c in real + empty}
    result = CE.count_approvals([_cand("a", "k1")], approvals, contribution, full_roll_clusters=16, active_roll=real + empty)
    assert dict(result.void_counts) == {CE.VOID_NO_CONTRIBUTION: 10} and result.votes_counted == 2
    assert result.quorum_met is False and result.elected == ()
    assert result.counts[0].clusters == 2  # the empty clusters added nothing to the candidate's cluster count


# =============================================================== CG4-7 =====
def _file(day, lane_a_bp, claims=None, previous=None):
    item = {"day": day, "previous_evidence_sha256": None if previous is None else hash_canonical(previous),
            "inputs": {"start_day": S, **({"lane_a_bp_by_month": {str(m): v for m, v in claims.items()}} if claims else {})},
            "outputs": {"lane_a_bp": lane_a_bp}}
    return item


def _chain(month1, claim):
    files, previous = [], None
    for n, value in enumerate(month1):
        previous = _file(_day(n), value, previous=previous)
        files.append(previous)
    files.append(_file(_day(30), 0, {1: claim}, previous))  # month 2 claims month 1
    return files


def test_cg4_7_lane_a_history_must_equal_the_months_own_evidence():
    from roa.economy import pipeline as PL

    # fix pass 5 (CG5-4): a claimed month needs all 30 of its days in the chain
    PL.check_chain_of_days(_chain([400, 600, 500] * 10, 500))
    with pytest.raises(PL.EvidenceError, match="that month's evidence gives 500"):
        PL.check_chain_of_days(_chain([400, 600, 500] * 10, 10_000))  # inflated to force a cut
    with pytest.raises(PL.EvidenceError, match="has not ended"):
        PL.check_chain_of_days([_file(_day(0), 0, {1: 0})])
    gap = [_file(_day(0), 100)]
    gap.append(_file(_day(65), 0, {2: 700}, gap[0]))  # month 2 has no evidence day
    with pytest.raises(PL.EvidenceError, match="no evidence day"):
        PL.check_chain_of_days(gap)


def test_cg4_7_every_evidence_file_records_its_lane_a_bp():
    from roa.economy import pipeline as PL

    inputs, _ = _world_inputs()
    result = PL.run_epoch(inputs)
    value = result.evidence["outputs"]["lane_a_bp"]
    assert isinstance(value, int) and value == int(result.shares.lane_a * 10_000) and 0 <= value <= 10_000



# =============================================================== CG4-8 =====
def test_cg4_8_council_cut_after_the_floor_is_refused():
    full = {m: 10_000 for m in range(1, 30)}
    assert C.lane_b_state(S, _day(30 * 11), P, full).b_bp == P.lane_b_floor_bp  # month 12, floor reached at month 9
    with pytest.raises(C.ScoreError, match="at its floor in month 11"):
        C.lane_b_state(S, _day(30 * 11), P, full, {11: C.council_cut(H)}, None, None, {10: H})
    with pytest.raises(C.ScoreError, match="at its floor"):
        C.lane_b_state(S, _day(30 * 11), P, full, {12: "wait"})


def test_cg4_8_chain_commit_reveal_off_while_the_config_expects_on_is_refused():
    from test_eco_nullweights import Stage

    from roa.economy import nullweights as N

    stage = Stage(commit_reveal=False)
    vector = stage.row().vector
    sender = N.NullWeightSender(stage.settings, stage.chain, rules=N.SendRules(expect_commit_reveal=True),
                                key_loader=lambda path: stage.operator)
    plan = sender.plan(vector)
    assert plan["ok"] is False and any("commit-reveal is off" in item for item in plan["failures"])
    with pytest.raises(N.NullRefused):
        sender.send(vector)


def test_cg4_8_the_validator_command_has_no_dead_chain_read():
    from pathlib import Path

    import roa.economy.__main__ as M

    assert "chain_settings = chain.weights_settings" not in Path(M.__file__).read_text()
