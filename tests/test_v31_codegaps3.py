"""Code-gap fixes, third pass (CG3-1 .. CG3-7; owner decisions an owner ruling option A, an owner ruling).

Every guard added in this pass has a test here that FAILS when the guard is taken out.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from roa.api import site, views
from roa.api.store import BadPublication
from roa.common.canonical import hash_canonical, sha256_hex
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy.params import launch_params
from roa.governance import council as CE

P = launch_params()
S = "2026-11-13"
H = "ab" * 32
OTHER = "cd" * 32
VOTER = "5VoterHotkeyForTestsOnly000000000000000000000000"


def _day(days):
    import datetime as _dt

    return (_dt.date.fromisoformat(S) + _dt.timedelta(days=days)).isoformat()


# =============================================================== CG3-1 =====
def _public_vote(**changes):
    results = [{"number": 17, "kind": "law", "yes": 1, "no": 0, "abstain": 0, "valid_ballots": 1, "roll_size": 1, "advisory_yes": 0,
                "advisory_no": 0, "advisory_abstain": 0, "threshold_met": True, "turnout_met": True, "outcome": "passed"}]
    public = {"record_sha256": "bb" * 32, "week_of": "2026-11-09", "netuid": 7, "reveal_round": 28_000_000, "ballots_root": "aa" * 32,
              "audit_sha256": "dd" * 32, "ballots_sent": 1, "ballots_valid": 1, "ballots_not_opened": 0, "void_counts": {}, "rerun": False,
              "aggregate_only": True, "results": results}
    public.update(changes)
    vote = {"vote_id": "2026-W46", "status": "counted", **public, "tally_sha256": hash_canonical(public),
            "ballots": [{"hotkey": VOTER, "commit_block": 1, "reveal_round": 28_000_000, "sealed_sha256": "ee" * 32, "head": "ab" * 32,
                         "line": "ROA1|P17:Y", "choices": {"17": "Y"}, "valid": True, "void_reason": None, "advisory": False}]}
    return vote


def test_cg3_1_a_counted_vote_in_aggregate_form_is_served_and_checked():
    view = views.ballots_view(_public_vote())
    assert view["counted"] and view["ballots"] == [] and view["checks"]["tally_hash_matches"] is True
    assert VOTER not in json.dumps(view)


def test_cg3_1_a_counted_vote_without_aggregate_only_true_is_refused():
    vote = _public_vote()
    del vote["aggregate_only"]
    with pytest.raises(BadPublication, match="aggregate-only"):
        views.ballots_view(vote)
    with pytest.raises(BadPublication):
        views.ballots_view(dict(_public_vote(), aggregate_only="yes"))


def test_cg3_1_an_aggregate_that_names_a_voter_is_refused():
    leaking = _public_vote()
    leaking["results"] = [dict(leaking["results"][0], kind="law " + VOTER)]
    with pytest.raises(BadPublication, match="names a voter"):
        views.ballots_view(leaking)
    with pytest.raises(BadPublication):
        views.ballots_view(dict(_public_vote(), week_of="2026-11-09 " + VOTER))


def test_cg3_1_open_fields_hidden_before_the_count_are_counted_as_withheld():
    vote = _public_vote()
    vote["status"] = "open"
    view = views.ballots_view(vote)
    # line, choices, valid, void_reason, advisory: five open fields held back, each counted
    assert view["fields_withheld"] == 5 and set(view["ballots"][0]) == set(views.BALLOT_SEALED_FIELDS)


def test_cg3_1_site_void_count_unknown_is_not_zero():
    week = site._week({"counted": True, "vote_id": "2026-W46", "results": [], "ballots": []})
    assert "void" not in week
    assert site._week({"counted": True, "vote_id": "2026-W46", "ballots_void": 2})["void"] == 2


# =============================================================== CG3-2 =====
SECRET = "privateworkmarker"
WORK = " ".join(f"{SECRET}{i} alpha beta" for i in range(40))
# Fix pass 6 (F6-B-2): with copy evidence every job credited today needs its delivery item.
OTHER_TEXT = " ".join(f"unrelatedwork{i} gamma delta" for i in range(40))


def _world_inputs():
    from test_eco_pipeline_record_networks import busy_world, inputs_for

    world = busy_world()
    inputs = inputs_for(world)
    return inputs, sorted(inputs.jobs, key=lambda job: job.job_id)


def _items(jobs, texts):
    out = []
    for n, (job, text) in enumerate(zip(jobs, texts)):
        out.append(CP.DeliveryItem(f"r{n}", job.job_id, job.supplier, f"c{n}", f"2026-12-01T1{n}:00:00Z", sha256_hex(text.encode()), text))
    return out


def test_cg3_2_public_form_carries_hashes_and_fingerprint_never_text():
    item = CP.DeliveryItem("r1", "j1", "hk", "c1", "2026-12-01T10:00:00Z", sha256_hex(WORK.encode()), WORK, commit_block=5)
    public = item.public_dict()
    assert set(public) == set(CP.PublicDeliveryItem.FIELDS) and "text" not in public
    assert public["fingerprint"] == CP.fingerprint(WORK) and SECRET not in json.dumps(public)
    with pytest.raises(CP.CopyError, match="never its text"):
        CP.PublicDeliveryItem.from_dict(dict(public, text=WORK))
    assert CP.PublicDeliveryItem.from_dict(public) == item.public()


def test_cg3_2_published_evidence_holds_no_delivery_text_and_rebuild_rechecks_it():
    from roa.economy import pipeline as PL

    inputs, jobs = _world_inputs()
    assert len(jobs) >= 2
    items = _items(jobs, [WORK, WORK, OTHER_TEXT])  # the second is a copy of the first (fix pass 6: one item per job)
    result = PL.run_epoch(replace(inputs, copy_items=tuple(items)))
    text = json.dumps(result.evidence)
    assert SECRET not in text and '"text"' not in text
    assert result.evidence["outputs"]["copies"]["zeroed"][0]["record_id"] == "r1"
    published = json.loads(text)
    assert PL.rebuild(published).evidence_sha256 == result.evidence_sha256
    # with the Clerk's texts the fingerprints and the full check are verified too
    assert PL.rebuild(published, private_copy_items=items).evidence_sha256 == result.evidence_sha256
    forged_texts = _items(jobs, [WORK, WORK + " changed", OTHER_TEXT])
    with pytest.raises(PL.EvidenceError, match="Clerk's texts"):
        PL.rebuild(published, private_copy_items=forged_texts)
    # a copy left credited in the published report is caught from the hashes alone
    tampered = json.loads(text)
    tampered["outputs"]["copies"] = {"credited": ["r0", "r1", "r2"], "zeroed": [], "incidents": []}
    with pytest.raises(PL.EvidenceError, match="copy report"):
        PL.rebuild(tampered)


def test_cg3_2_report_from_public_rejects_wrong_findings():
    a = CP.DeliveryItem("r0", "j0", "hka", "c0", "2026-12-01T10:00:00Z", sha256_hex(WORK.encode()), WORK)
    b = CP.DeliveryItem("r1", "j1", "hkb", "c1", "2026-12-01T11:00:00Z", sha256_hex(WORK.encode()), WORK)
    report = CP.find_copies([a, b]).to_dict()
    publics = [a.public(), b.public()]
    assert CP.report_from_public(publics, report).to_dict() == report
    flipped = json.loads(json.dumps(report))
    flipped["zeroed"][0]["offence"] = False
    flipped["incidents"] = []
    with pytest.raises(CP.CopyError, match="offence"):
        CP.report_from_public(publics, flipped)
    backwards = json.loads(json.dumps(report))
    backwards["credited"], backwards["zeroed"][0]["record_id"], backwards["zeroed"][0]["original_record_id"] = ["r1"], "r0", "r1"
    with pytest.raises(CP.CopyError):
        CP.report_from_public(publics, backwards)
    with pytest.raises(CP.CopyError, match="does not match"):
        CP.verify_fingerprints(publics, [a, replace(b, text=WORK + " other")])


# =============================================================== CG3-3 =====
def test_cg3_3_deterministic_comes_from_the_job_spec():
    det = CP.DeliveryItem("r0", "j-text", "hk", "c0", "2026-12-01T10:00:00Z", H, None, deterministic=True)
    with pytest.raises(CP.CopyError, match="job's spec"):
        CP.find_copies([det], job_deterministic={"j-text": False})
    with pytest.raises(CP.CopyError, match="not settled"):
        CP.find_copies([det], job_deterministic={})
    assert CP.find_copies([det], job_deterministic={"j-text": True}).credited == ["r0"]


def test_cg3_3_pipeline_refuses_a_self_declared_deterministic_delivery():
    from roa.economy import pipeline as PL
    from roa.economy.market import SettledJob

    inputs, jobs = _world_inputs()
    job = jobs[0]
    assert job.deterministic is False and "deterministic" not in job.to_dict()  # older evidence unchanged
    claim = CP.DeliveryItem("r0", job.job_id, job.supplier, "c0", "2026-12-01T10:00:00Z", H, None, deterministic=True)
    with pytest.raises(PL.EvidenceError, match="job's spec"):
        PL.run_epoch(replace(inputs, copy_items=(claim,)))
    fixed = replace(job, deterministic=True)
    assert SettledJob.from_dict(fixed.to_dict()) == fixed
    with pytest.raises(Exception):
        SettledJob.from_dict(dict(job.to_dict(), deterministic=False))


# =============================================================== CG3-4 =====
TASK = " ".join(f"task{i} rubric statement" for i in range(34))  # 102 words of task text


def test_cg3_4_task_text_is_not_evidence():
    a_text = TASK + " " + " ".join(f"ann{i}" for i in range(10))
    b_text = TASK + " " + " ".join(f"bob{i}" for i in range(10))
    a = CP.DeliveryItem("r0", "job", "hka", "c0", "2026-12-01T10:00:00Z", sha256_hex(a_text.encode()), a_text)
    b = CP.DeliveryItem("r1", "job", "hkb", "c1", "2026-12-01T11:00:00Z", sha256_hex(b_text.encode()), b_text)
    assert "r1" in CP.find_copies([a, b]).zeroed  # without the task text: a false positive
    report = CP.find_copies([a, b], task_texts={"job": TASK})
    assert report.zeroed == {} and sorted(report.credited) == ["r0", "r1"]


def test_cg3_4_containment_only_between_comparable_lengths():
    block = " ".join(f"shared{i}" for i in range(25))
    long_text = " ".join(f"long{i}" for i in range(200)) + " " + block
    small, large = CP.shingles(block), CP.shingles(long_text)
    assert small <= large and CP.containment_bp(small, large) == 0
    a = CP.DeliveryItem("r0", "j0", "hka", "c0", "2026-12-01T10:00:00Z", sha256_hex(long_text.encode()), long_text)
    b = CP.DeliveryItem("r1", "j1", "hkb", "c1", "2026-12-01T11:00:00Z", sha256_hex(block.encode()), block)
    assert CP.find_copies([a, b]).zeroed == {}
    close = CP.shingles(" ".join(f"long{i}" for i in range(120)))
    assert CP.containment_bp(close, CP.shingles(" ".join(f"long{i}" for i in range(200)))) == 10_000


# =============================================================== CG3-5 =====
FULL = {m: 10_000 for m in range(3, 20)}


def test_cg3_5_no_catch_up_after_missed_days():
    assert C.lane_b_state(S, _day(30 * 6), P, FULL).cuts_taken == 4  # no carried state: the calendar replay
    jump = C.lane_b_state(S, _day(30 * 6), P, FULL, None, 0)  # month 7, yesterday recorded 0 cuts
    assert jump.cuts_taken == 1 and jump.last_cut_month == 7 and jump.b_bp == P.lane_b_start_bp - P.lane_b_step_bp
    again = C.lane_b_state(S, _day(30 * 6 + 1), P, FULL, None, 1, 7)  # same month: no second cut
    assert again.cuts_taken == 1 and again.last_cut_month == 7
    nxt = C.lane_b_state(S, _day(30 * 7), P, FULL, None, 1, 7)  # month 8: one more
    assert nxt.cuts_taken == 2 and nxt.last_cut_month == 8
    with pytest.raises(C.ScoreError):
        C.lane_b_state(S, _day(30 * 6), P, FULL, None, 1, 9)  # a cut month after today


def test_cg3_5_the_cut_month_carries_from_day_to_day():
    from roa.economy import pipeline as PL

    prev = {"day": "2027-05-12", "inputs": {}, "outputs": {"lane_b_cuts_taken": 1, "lane_b_last_cut_month": 7}}
    PL._check_lane_b_carried(prev, {"day": "2027-05-13", "inputs": {"lane_b_cuts_before": 1, "lane_b_cut_month_before": 7}})
    with pytest.raises(PL.EvidenceError, match="latest Lane B cut"):
        PL._check_lane_b_carried(prev, {"day": "2027-05-13", "inputs": {"lane_b_cuts_before": 1}})


# =============================================================== CG3-6 =====
def _council(m, replacement):
    return C.lane_b_state(S, _day(30 * (m - 1)), P, {3: 500, 7: 1000}, {8: C.council_cut(H)}, None, None, replacement)


def test_cg3_6_council_cut_hash_must_be_the_published_replacement_evidence():
    assert _council(8, {7: H}).b_bp == 3000
    with pytest.raises(C.ScoreError, match="not the published replacement evidence"):
        _council(8, {7: OTHER})
    with pytest.raises(C.ScoreError, match="no published replacement evidence"):
        _council(8, {})
    with pytest.raises(C.ScoreError, match="no published replacement evidence"):
        _council(8, {8: H})  # the hash of another month does not count


def test_cg3_6_replacement_hashes_are_never_rewritten():
    from roa.economy import pipeline as PL

    prev = {"day": "2027-06-01", "inputs": {"lane_b_replacement_evidence": {"7": H}}, "outputs": {}}
    PL._check_lane_b_carried(prev, {"day": "2027-06-02", "inputs": {"lane_b_replacement_evidence": {"7": H}}})
    with pytest.raises(PL.EvidenceError, match="replacement evidence"):
        PL._check_lane_b_carried(prev, {"day": "2027-06-02", "inputs": {"lane_b_replacement_evidence": {"7": OTHER}}})


# =============================================================== CG3-7 =====
def _cand(cid, cluster):
    return CE.Candidate(candidate_id=cid, cluster=cluster, work_cycles=(True,) * 6, declaration_day="2027-02-20",
                        bond_posted_usd=100, bond_wallet_sha256=H, human_check_passed=True)


def test_cg3_7_roll_numbers_are_cross_checked():
    roll = [f"v{i}" for i in range(10)]
    contribution = {c: 100 for c in roll}
    approvals = {c: ["a"] for c in roll[:5]}
    CE.count_approvals([_cand("a", "k1")], approvals, contribution, full_roll_clusters=10, active_roll=roll)
    with pytest.raises(CE.CouncilError, match="full_roll_clusters"):
        CE.count_approvals([_cand("a", "k1")], approvals, contribution, full_roll_clusters=4, active_roll=roll)
    with pytest.raises(CE.CouncilError, match="must equal"):
        CE.count_approvals([_cand("a", "k1")], approvals, contribution, full_roll_clusters=16, active_roll=roll[:5], active_roll_clusters=6)
    with pytest.raises(CE.CouncilError, match="must equal"):
        CE.count_approvals([_cand("a", "k1")], approvals, contribution, full_roll_clusters=16, active_roll=roll, active_roll_clusters=16)


def test_cg3_7_recall_voters_must_be_on_the_active_roll_with_contribution():
    roll = [f"c{i}" for i in range(12)]
    yes = {c: 100 for c in roll[:8]}
    no = {c: 100 for c in roll[8:10]}
    assert CE.recall_passes(yes, no, full_roll_clusters=12, active_roll=roll)
    with pytest.raises(CE.CouncilError, match="not on the active roll"):
        CE.recall_passes(yes, no | {"outsider": 100}, full_roll_clusters=12, active_roll=roll)
    with pytest.raises(CE.CouncilError, match="no contribution"):
        CE.recall_passes(yes, {roll[8]: 0}, full_roll_clusters=12, active_roll=roll)
    with pytest.raises(CE.CouncilError):
        CE.recall_passes(yes, no, full_roll_clusters=8, active_roll=roll)
