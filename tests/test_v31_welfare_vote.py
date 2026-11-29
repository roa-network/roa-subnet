"""v3.1 (BUILD-NOTES item 7): a Welfare vote from proposal to payment."""

from __future__ import annotations

import datetime as _dt

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import welfare as WF
from roa.economy import welfare_vote as WV
from roa.economy.members import Member, Members
from roa.economy.params import launch_params

OPENS, CLOSES = "2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"
# FIX ROUND 3 (an owner ruling): a proposal is built and counted against the evidence of the days whose
# Welfare money it spends. One earned day at the launch parameters: the cap in force is the full 40%.
MONTH_START = "2026-11-30"  # FIX ROUND 4 (R4): a funded month is 30 days, every one of them evidenced
# FIX ROUND 5 (F1): the vote rebuilds every day file from its own inputs, so the month is made of files the
# pipeline computed (tests/_month_util.py), at the launch parameters: each publishes the cap 2/5.
from _month_util import earned_month  # noqa: E402

MONTH = earned_month(MONTH_START)
assert len(MONTH) == WF.MONTH_DAYS and all(item["outputs"]["invariant"]["welfare_cap_in_force"] == "2/5" for item in MONTH)
assert launch_params().sha256 == MONTH[0]["params_sha256"] and _dt.date.fromisoformat(MONTH_START)


def _setup(clusters: int = 12):
    keys = [throwaway_keypair() for _ in range(clusters)]
    members = Members(
        Member(uid=index + 1, hotkey=key.ss58_address, coldkey=throwaway_keypair().ss58_address, admitted_day="2026-01-01")
        for index, key in enumerate(keys)
    )
    roll = {member.coldkey: 1_000 for member in members}
    lines = [WF.SpendLine(usd=600, category=WF.CAT_SHARED), WF.SpendLine(usd=400, category=WF.CAT_OTHER)]
    proposal = WV.build_proposal("wf-2026-12", lines, 5_000, OPENS, CLOSES, opener=keys[0].ss58_address, month_evidence=MONTH, funded_month_start=MONTH_START)
    return keys, members, roll, proposal


def _grad(roll):
    """G2 S7 (L110): count() now requires each cluster's graduation days; every cluster here has a
    member graduated well over 30 days before the close, so the old cases keep their meaning."""
    return {cluster: ["2026-10-01"] for cluster in roll}


def test_a_vote_runs_end_to_end_and_pays_only_when_fully_signed_and_unchallenged() -> None:
    keys, members, roll, proposal = _setup()
    ballots = [WV.cast_ballot(proposal, key, yes=index < 10, cast_utc="2026-12-02T10:00:00Z") for index, key in enumerate(keys)]
    record = WV.count(proposal, ballots, members, roll, council_seated=True, graduations=_grad(roll), month_evidence=MONTH)
    assert record["voters"] == 12 and record["refused"] == [] and record["result"] == "passed"
    clerk, opener, v1, v2 = (throwaway_keypair() for _ in range(4))
    roles = {clerk.ss58_address: "clerk", opener.ss58_address: "opener", v1.ss58_address: "verifier", v2.ss58_address: "verifier"}
    three = [WV.sign_tally(record, key) for key in (clerk, opener, v1)]
    four = three + [WV.sign_tally(record, v2)]
    later = "2026-12-11T00:00:01Z"
    assert not WV.payout_allowed(record, three, roles, True, "2026-12-08T00:00:00Z", later)  # 1 Verifier only
    assert not WV.payout_allowed(record, four, roles, False, "2026-12-08T00:00:00Z", later)  # hash not on chain
    assert not WV.payout_allowed(record, four, roles, True, "2026-12-08T00:00:00Z", "2026-12-10T23:00:00Z")  # 72 h
    assert WV.payout_allowed(record, four, roles, True, "2026-12-08T00:00:00Z", later)
    twice = three + [WV.sign_tally(record, v1)]
    assert not WV.payout_allowed(record, twice, roles, True, "2026-12-08T00:00:00Z", later)  # the same Verifier twice


def test_ballots_are_checked_one_per_cluster_members_only_inside_the_window() -> None:
    keys, members, roll, proposal = _setup()
    stranger = throwaway_keypair()
    ballots = [
        WV.cast_ballot(proposal, keys[0], True, "2026-12-02T10:00:00Z"),
        WV.cast_ballot(proposal, keys[0], False, "2026-12-03T10:00:00Z"),  # second ballot, same cluster
        WV.cast_ballot(proposal, stranger, True, "2026-12-02T10:00:00Z"),  # not a member
        WV.cast_ballot(proposal, keys[1], True, "2026-12-09T10:00:00Z"),  # after the close
        WV.cast_ballot(dict(proposal, proposal_id="other"), keys[2], True, "2026-12-02T10:00:00Z"),
    ]
    record = WV.count(proposal, ballots, members, roll, council_seated=True, graduations=_grad(roll), month_evidence=MONTH)
    reasons = sorted(item["reason"] for item in record["refused"])
    assert reasons == sorted([
        "one ballot per Operator cluster", "not a member", "outside the voting window",
        "ballot for another proposal or voter",
    ])  # fmt: skip
    assert record["voters"] == 1 and record["counted"][0]["yes"] is True


def test_without_a_seated_council_a_pass_is_advisory_and_pays_nothing() -> None:
    keys, members, roll, proposal = _setup()
    ballots = [WV.cast_ballot(proposal, key, True, "2026-12-02T10:00:00Z") for key in keys]
    record = WV.count(proposal, ballots, members, roll, council_seated=False, graduations=_grad(roll), month_evidence=MONTH)
    assert record["result"] == "advisory-pass"
    signers = [throwaway_keypair() for _ in range(4)]
    roles = dict(zip((key.ss58_address for key in signers), ("clerk", "opener", "verifier", "verifier")))
    signatures = [WV.sign_tally(record, key) for key in signers]
    assert not WV.payout_allowed(record, signatures, roles, True, "2026-12-08T00:00:00Z", "2026-12-20T00:00:00Z")


def test_g2_s7_only_clusters_with_a_member_graduated_30_days_vote() -> None:
    keys, members, roll, proposal = _setup(3)
    ballots = [WV.cast_ballot(proposal, key, True, "2026-12-02T10:00:00Z") for key in keys]
    clusters = sorted(roll)
    graduations = {clusters[0]: ["2026-11-08"], clusters[1]: ["2026-11-09", None]}  # close day 2026-12-08
    record = WV.count(proposal, ballots, members, roll, council_seated=True, graduations=graduations, month_evidence=MONTH)
    assert record["voters"] == 1
    assert sorted(item["reason"] for item in record["refused"]) == ["no member of the cluster graduated 30 days ago (S7)"] * 2
    with pytest.raises(TypeError):
        WV.count(proposal, ballots, members, roll, council_seated=True, month_evidence=MONTH)  # the rule cannot be skipped


def test_a_proposal_breaking_the_welfare_rules_is_refused() -> None:
    with pytest.raises(WV.VoteError, match="WF1"):
        WV.build_proposal("wf-x", [WF.SpendLine(usd=100, category=WF.CAT_SHARED, per_head=True)], 1_000, OPENS, CLOSES, "x", month_evidence=MONTH, funded_month_start=MONTH_START)
    with pytest.raises(WV.VoteError, match="WF6"):
        WV.build_proposal("wf-y", [WF.SpendLine(usd=100, category=WF.CAT_SHARED)], 50, OPENS, CLOSES, "x", month_evidence=MONTH, funded_month_start=MONTH_START)


def test_tenure_grows_to_full_weight_over_180_days() -> None:
    member = Member(uid=1, hotkey=throwaway_keypair().ss58_address, coldkey=throwaway_keypair().ss58_address, admitted_day="2026-06-01")
    assert WV.tenure_bp(member, "2026-06-01") == 0
    assert WV.tenure_bp(member, "2026-08-30") == 5000
    assert WV.tenure_bp(member, "2027-06-01") == 10_000
