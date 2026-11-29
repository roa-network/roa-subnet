"""Code-gap fixes, fifth pass (CG5-1 .. CG5-6 and the per-reason void counts).

Every guard added in this pass has a test here that FAILS when the guard is taken out.
CG5-6 is a documented limit: its test proves the documented behaviour (short copies are
not flagged).
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from roa.common.canonical import hash_canonical, sha256_hex
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy import pipeline as PL
from roa.economy.params import launch_params
from roa.governance import council as CE
from roa.governance import sealed_vote as SV
from roa.governance.tally import VOID_REVEAL_FAILED, VOID_UNREADABLE, count_commit_reveal

P = launch_params()
S = "2026-11-13"
H = "ab" * 32
UTC = "2027-01-01T00:00:00Z"
LONG = "the answer explains the whole method step by step with enough words to be evidence of the work"


def _day(days):
    import datetime as _dt

    return (_dt.date.fromisoformat(S) + _dt.timedelta(days=days)).isoformat()


def _stamped(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here (the same helper as _published() in test_governance_tally)."""
    return replace(result, ballot_format=SV.BALLOT_FORMAT)


# ============================================================ void reasons ===
def test_cg5_void_counts_are_kept_per_reason():
    from test_governance_tally import Week, _cr_commits, _registered

    week = Week()
    commits, reveals = _cr_commits(week, "YYYYYYYYYY")
    deadline = week.record.window_last_block + 100
    reveals = {voter: replace(item, received_block=deadline) for voter, item in reveals.items()}
    late_key, missing, wrong, broken = (week.keys[i].ss58_address for i in (6, 7, 8, 9))
    reveals[late_key] = replace(reveals[late_key], received_block=deadline + 1)  # late
    del reveals[missing]  # never revealed
    reveals[wrong] = replace(reveals[wrong], line="ROA1|P17:N")  # does not open the commitment
    salt, bad = bytes([10]) * 32, "this is not a ballot line"  # opens, but the payload is no ballot
    commits = [c for c in commits if c.voter != broken] + [
        SV.Commit(broken, SV.commitment(week.record.sha256, broken, salt, bad), week.record.window_first_block + 5)]
    reveals[broken] = SV.Reveal(broken, salt, bad, deadline)
    tally = count_commit_reveal(week.record, commits, reveals, list(_registered(week)), reveal_deadline_block=deadline)
    void = _stamped(tally).public_dict()["void_counts"]
    assert void == {SV.VOID_REVEAL_LATE: 1, SV.VOID_NOT_REVEALED: 1, SV.VOID_REVEAL_MISMATCH: 1, VOID_UNREADABLE: 1}
    assert VOID_REVEAL_FAILED not in void
    assert not tally.rerun and tally.ballots_not_opened == 0
    assert tally.result(17).yes == 6


# ================================================================== CG5-1 ===
def _item(rid, hotkey, text, block):
    return CP.DeliveryItem(rid, "job-" + rid, hotkey, "cluster-" + hotkey, UTC, sha256_hex(text.encode("utf-8")), text,
                           False, block)


def _published(items):
    report = CP.find_copies(items)
    return [item.public() for item in items], report.to_dict()


def test_cg5_1_the_original_must_be_the_true_earlier_match():
    items = [_item("r0", "ka", LONG, 0), _item("r9", "kc", LONG.replace("answer", "reply") + " and more", 1),
             _item("r1", "kb", LONG, 2)]
    public, report = _published(items)
    CP.report_from_public(public, report)
    framed = {**report, "zeroed": [dict(row) for row in report["zeroed"]], "incidents": [dict(i) for i in report["incidents"]]}
    for row in framed["zeroed"] + framed["incidents"]:
        if row["record_id"] == "r1":
            row["original_record_id"] = "r9"  # an innocent earlier delivery named as the original
    with pytest.raises(CP.CopyError, match="true earlier match"):
        CP.report_from_public(public, framed)


def test_cg5_1_same_text_needs_a_fingerprint_hit():
    short = [_item("r0", "ka", "42 apples", 0), _item("r1", "kb", "42 apples", 1)]  # same bytes, no fingerprint
    public, report = _published(short)
    assert report["zeroed"][0]["reason"] == CP.REASON_SAME_BYTES
    relabelled = {**report, "zeroed": [{**report["zeroed"][0], "reason": CP.REASON_SAME_TEXT}]}
    with pytest.raises(CP.CopyError, match="must give the reason"):
        CP.report_from_public(public, relabelled)
    long_items = [_item("r0", "ka", LONG, 0), _item("r1", "kb", LONG, 1)]  # byte hit: SAME_BYTES, not SAME_TEXT
    public, report = _published(long_items)
    relabelled = {**report, "zeroed": [{**report["zeroed"][0], "reason": CP.REASON_SAME_TEXT}]}
    with pytest.raises(CP.CopyError, match="must give the reason"):
        CP.report_from_public(public, relabelled)


def test_cg5_1_a_fingerprint_only_match_is_same_text_and_accepted():
    items = [_item("r0", "ka", LONG, 0), _item("r1", "kb", LONG.upper() + "!", 1)]
    public, report = _published(items)
    assert report["zeroed"][0]["reason"] == CP.REASON_SAME_TEXT and report["zeroed"][0]["original_record_id"] == "r0"
    CP.report_from_public(public, report)


# ================================================================== CG5-2 ===
def _ev(day, previous=None, replacement=None):
    inputs = {"start_day": S}
    # Fix pass 6 (F6-C-3 a): an earned-mode file claims every month that has ended (0 here:
    # every day of this chain has lane_a_bp 0).
    month = C.days_between(S, day) // 30 + 1
    if month > 1:
        inputs["lane_a_bp_by_month"] = {str(m): 0 for m in range(1, month)}
    if replacement:
        inputs["lane_b_replacement_evidence"] = {str(m): v for m, v in replacement.items()}
    return {"day": day, "previous_evidence_sha256": None if previous is None else hash_canonical(dict(previous)),
            "inputs": inputs, "outputs": {"lane_a_bp": 0}}


def test_cg5_2_replacement_hash_must_be_the_final_evidence_of_its_month():
    a = _ev(_day(0))
    b = _ev(_day(1), a)
    PL.check_chain_of_days([a, b, _ev(_day(30), b, {1: hash_canonical(dict(b))})])
    with pytest.raises(PL.EvidenceError, match="not the hash of month 1's final evidence file"):
        PL.check_chain_of_days([a, b, _ev(_day(30), b, {1: H})])  # self-certified hash
    with pytest.raises(PL.EvidenceError, match="not the hash of month 1's final evidence file"):
        PL.check_chain_of_days([a, b, _ev(_day(30), b, {1: hash_canonical(dict(a))})])  # not the final file
    with pytest.raises(PL.EvidenceError, match="has not ended"):
        PL.check_chain_of_days([a, b, _ev(_day(30), b, {2: H})])
    # Fix pass 6 (DS6-c2), changed on purpose: a chain whose first file is in month 2 is
    # refused before any claim is read (check the chain from day S).
    late = _ev(_day(30))
    with pytest.raises(PL.EvidenceError, match="check the chain from day S"):
        PL.check_chain_of_days([late, _ev(_day(31), late, {1: H})])
    # the CG5-2 refusal itself: month 2 has no file in a chain that starts in month 1
    with pytest.raises(PL.EvidenceError, match="no evidence file in this chain"):
        PL.check_chain_of_days([a, _ev(_day(65), a, {2: H})])


# ================================================================== CG5-3 ===
def test_cg5_3_a_council_decision_for_a_future_month_is_refused():
    history = {3: 500, 7: 1000}
    assert C.lane_b_state(S, _day(30 * 7), P, history, {8: C.council_cut(H)}, None, None, {7: H}).b_bp == 3000
    with pytest.raises(C.ScoreError, match="after this month"):
        C.lane_b_state(S, _day(30 * 7), P, history, {9: C.council_cut(H)}, None, None, {8: H})
    with pytest.raises(C.ScoreError, match="after this month"):
        C.lane_b_state(S, _day(30 * 7), P, history, {15: "wait"})


# ================================================================== CG5-4 ===
def test_cg5_4_a_month_claim_needs_every_day_of_the_month():
    # Fix pass 6 (F6-C-3 b), changed on purpose: a day with no evidence file counts as 0, so
    # a month's figure is its days' sum over 30. Publishing only the high days lowers the
    # figure (it can never raise it), and one lost day no longer blocks the month for ever.
    from test_v31_codegaps4 import _chain, _file

    PL.check_chain_of_days(_chain([500] * 30, 500))
    with pytest.raises(PL.EvidenceError, match="that month's evidence gives 900"):
        PL.check_chain_of_days(_chain([9000] * 3, 9000))  # only the high days published
    PL.check_chain_of_days(_chain([9000] * 3, 900))  # 27000 // 30
    with pytest.raises(PL.EvidenceError, match="that month's evidence gives 483"):
        PL.check_chain_of_days(_chain([500] * 29, 500))
    PL.check_chain_of_days(_chain([500] * 29, 483))  # 14500 // 30
    # Fix pass 6 (DS6-c2), changed on purpose: a chain that starts in month 2 is refused
    first = _file(_day(30), 0)
    with pytest.raises(PL.EvidenceError, match="check the chain from day S"):
        PL.check_chain_of_days([first, _file(_day(60), 0, {1: 0}, first)])


# ================================================================== CG5-5 ===
def test_cg5_5_first_election_refuses_malformed_contributions():
    ten = {f"k{i}": 100 for i in range(10)}
    assert CE.first_election(ten, "2027-01-01", "2027-03-15", None).may_hold
    for bad in (-100_000, "100", True, 1.5):
        with pytest.raises(CE.CouncilError, match="whole number"):
            CE.first_election(ten | {"dominant": bad}, "2027-01-01", "2027-03-15", None)


def _cand(**changes):
    base = dict(candidate_id="c1", cluster="k1", work_cycles=(True,) * 6, declaration_day="2027-02-20",
                bond_posted_usd=100, bond_wallet_sha256=H, human_check_passed=True)
    base.update(changes)
    return CE.Candidate(**base)


def test_cg5_5_eligibility_needs_a_real_bond_hash_and_a_whole_bond():
    def bond_refused(candidate):
        return any("E2: bond" in r for r in CE.eligibility(candidate, "2027-03-01", False))

    assert not bond_refused(_cand())
    for changes in ({"bond_wallet_sha256": "not-a-hash"}, {"bond_wallet_sha256": "AB" * 32},
                    {"bond_posted_usd": "100"}, {"bond_posted_usd": True}, {"bond_posted_usd": 100.5}):
        assert bond_refused(_cand(**changes)), changes


# ================================================================== CG5-6 ===
def test_cg5_6_short_copies_are_not_flagged_documented_limit():
    items = [_item("r0", "ka", "Answer: 42 apples.", 0), _item("r1", "kb", "answer 42 apples", 1)]
    assert CP.fingerprint(items[0].text) is None and CP.fingerprint(items[1].text) is None
    report = CP.find_copies(items)
    assert report.zeroed == {} and sorted(report.credited) == ["r0", "r1"]
    assert CP.MIN_FINGERPRINT_CHARS == 40 and "Known limit" in CP.__doc__
