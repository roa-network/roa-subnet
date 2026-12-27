"""CR8 fix tests (2026-11-16): the CR7 audits (two CR7 audits). One group per item of
CHANGE-LOG-CR8.md; review's CR7 test list items are marked FT1..FT10.

Binding owner decisions (unchanged by CR8): commit-reveal stays ON; the first marked ballot counts (an owner ruling);
in one block the earlier extrinsic index wins (an owner ruling option A); an identical copy counts once (an owner ruling);
old-format ballots are refused on their own (an owner ruling); the Oath rules (an owner ruling); the Council
ballot line (an owner ruling); public output is aggregate-only.

NOT RUN by the writer (no host commands there): the test server runs the full suite.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

import test_ballot_marker as BM
import test_cr3_fix as C3
import test_cr5_fix as C5
import test_cr7_fix as C7
from roa.common import chain as CH
from roa.common.chain import read_all_commitments
from roa.common.config import Settings
from roa.governance import ballots as B
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)


# ------------------------------------------------------------------ (1) the auditor's own inputs (review CR7-01)


def test_FT1_a_clerk_who_left_a_registered_voter_out_before_publication_is_caught():
    others = [BM.HK2, BM.HK3, BM.HK4]  # the Clerk's set: HK1 left out
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500, registered=others)
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {BM.HK1: T.VOID_NOT_REGISTERED}
    with pytest.raises(SV.SealedVoteError, match="give registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, tally)  # without the auditor's set: refused, never passed
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500)
    with pytest.raises(SV.SealedVoteError, match="not the set registered at round R"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                         registered_at_round=BM.ROLL)


def test_FT1_a_clerk_who_applied_a_later_deadline_is_caught_only_with_the_official_one():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1600), deadline=1700)
    with pytest.raises(SV.SealedVoteError, match="OFFICIAL reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, registered_at_round=BM.ROLL)
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                         registered_at_round=BM.ROLL)


def test_an_honest_audit_with_all_inputs_passes():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), (BM.HK2, "N", 1600), deadline=1500)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                     registered_at_round=BM.ROLL)
    # CR10 (an owner ruling STRICT AUDITS, L110): without reveals too, the official set the count used (BM.ROLL) is given
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=BM.ROLL)


# ------------------------------------------------------------------ (2) the deadline without reveals (review CR7-02)


def test_FT2_weekly_the_official_deadline_is_compared_without_reveals():
    record, chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1700)
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveal_deadline_block=1500)
    with pytest.raises(SV.SealedVoteError, match="the count recorded the reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, tally, no_reveal_deadline=True)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveal_deadline_block=1700, registered_at_round=BM.ROLL)


def test_FT2_council_the_official_deadline_is_compared_without_reveals():
    chain = BM.make_chain()
    chain.advance(2)
    on_time = replace(C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")), received_block=1200)
    BM.close(chain)
    reveals = {"cluster-a": on_time}
    counted = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                         reveal_deadline_block=1700, **WINDOW).counted
    stored = counted.private_dict()
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        C5._council_audit(chain, counted.opened, stored, reveal_deadline_block=1500)
    C5._council_audit(chain, counted.opened, stored, reveal_deadline_block=1700)


# ------------------------------------------------------------------ (3) observe_ballots default end (review CR7-03)


def _sealed_week():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    chain.include_commitment(BM.HK1, {"fields": [CH.timelocked_field(b"sealed-ballot", 50), CH.sha256_field(C7.h("hd"))]})
    BM.close(chain)
    return record, chain, T.snapshot_ballots(chain, record)


def test_FT3_an_anchor_above_the_head_is_refused_even_when_the_opener_opens_everything():
    record, chain, snapshots = _sealed_week()
    head = chain.finalised_head()
    with pytest.raises(T.BlockNotFinalisedError):
        T.observe_ballots(chain, record, snapshots, opener=lambda data, rnd: b"ROA1|P17:Y",
                          anchor=(head + 50, "0x%064x" % (head + 50)))


def test_an_anchor_at_or_below_the_window_end_gives_no_shorter_observation():
    record, chain, snapshots = _sealed_week()
    last = record.window_last_block
    with pytest.raises(ValueError, match="window's last block"):
        T.observe_ballots(chain, record, snapshots, anchor=(last, "0x%064x" % last))


# ------------------------------------------------------------------ (4) the registered set is materialised once (review CR7-04)


def test_a_generator_or_a_set_gives_the_same_registered_voters():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: BM.vote(chain, record, BM.HK1, "Y"), BM.HK2: BM.vote(chain, record, BM.HK2, "N")}
    BM.close(chain)
    as_set, _r1 = T.count_commit_reveal_from_chain(chain, record, reveals, set(BM.ROLL))
    as_gen, _r2 = T.count_commit_reveal_from_chain(chain, record, reveals, (key for key in BM.ROLL))
    assert as_gen.registered_voters == as_set.registered_voters == tuple(sorted((BM.HK1, BM.HK2)))
    assert as_gen.sha256 == as_set.sha256


# ------------------------------------------------------------------ (5) Tally equality and the anchor (review CR7-05)


def test_FT4_two_counts_at_different_heads_are_equal():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200))
    other = replace(tally, finalised_anchor=(1150, "0x%064x" % 1150))
    assert other == tally and other.sha256 == tally.sha256
    assert other.audit_dict() != tally.audit_dict()  # still kept in the private record


# ------------------------------------------------------------------ (6) a paged read to the head with an anchor (review CR7-06)


class _PagedReader:
    """Pages of 4 blocks over 1..10; records the anchor each page was asked with."""

    def __init__(self):
        self.anchors: list = []

    def commitments_in_range(self, netuid, hotkeys, first, last=None, **kwargs):
        self.anchors.append(kwargs.get("anchor"))
        end = 10 if last is None else last
        stop = min(first + 3, end)
        return CH.CommitmentPage(
            entries=(), wrapped=(), first_block=first, last_scanned=stop, range_last=end,
            next_block=None if stop == end else stop + 1, finalised_head=10, last_hash="0x%064x" % stop,
            spec_versions=(), anchor=None,
        )


def test_FT5_a_paged_read_to_the_head_passes_the_anchor_to_the_first_page_only():
    anchor = (7, "0x%064x" % 7)
    to_head = _PagedReader()
    page = read_all_commitments(to_head, NET, ["hk"], 1, None, max_blocks=4, anchor=anchor)
    assert page.last_scanned == 10 and to_head.anchors == [anchor, None, None]
    fixed = _PagedReader()
    read_all_commitments(fixed, NET, ["hk"], 1, 10, max_blocks=4, anchor=anchor)
    assert fixed.anchors == [anchor, anchor, anchor]


# ------------------------------------------------------------------ (7) public output (review CR7-09, review FT8)


def test_FT8_public_dict_has_no_registered_set_deadline_or_anchor():
    _record, _chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    public = tally.public_dict()
    for key in ("registered_at_round", "reveal_deadline_block", "finalised_anchor"):
        assert key not in public
    assert "registered_at_round" in tally.to_dict() and "reveal_deadline_block" in tally.to_dict()


# ------------------------------------------------------------------ (8) the Council caster (review CR7-02/05, review FT9)


def _caster(chain, **extra):
    return B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing=["c1", "c2"], **extra)


def _prepare(caster):
    return caster.prepare(hotkey_ss58=BM.HK1, scope=C3.SCOPE, cluster_id="cluster-a", salt=C5.salt_of("x"),
                          approved=["c1"])


def test_FT9_the_contribution_check_is_the_counts_own():
    chain = BM.make_chain()
    for bad in (True, 1.0, 100.0, "5", 0, -3, None):
        with pytest.raises(B.BallotError, match="no contribution record"):
            _prepare(_caster(chain, contribution={"cluster-a": bad}))
    assert _prepare(_caster(chain, contribution={"cluster-a": 100}))["ok"]


def test_FT9_the_window_check_uses_the_landing_block_at_both_ends():
    chain = BM.make_chain()  # block 1000
    assert _prepare(_caster(chain, window=(1001, 1100)))["ok"]  # lands in 1001: inside
    chain.advance(1099 - chain.block)
    assert _prepare(_caster(chain, window=(1001, 1100)))["ok"]  # current = last - 1: lands in 1100
    chain.advance(1)
    with pytest.raises(B.BallotError, match="not inside the voting window"):
        _prepare(_caster(chain, window=(1001, 1100)))  # current = last: lands in 1101


# ------------------------------------------------------------------ (9) a plan must say yes exactly (review CR7-08)


def test_a_plan_ok_must_be_true_or_the_text_ok():
    for value, expected in ((True, True), ("ok", True), ("false", False), ("no", False), (1, False), (None, False)):
        assert B._plan_says_yes({"ok": value}) is expected
    assert B._plan_says_yes({"composed": True}) is True
    assert B._plan_says_yes({}) is False
    chain = BM.make_chain()
    chain.plan_commitment = lambda **kw: {"ok": "false"}
    prepared = B.CommitRevealCaster(Settings(netuid=NET), chain).prepare(
        hotkey_ss58=BM.HK1, scope=C7.h("s"), salt=C5.salt_of("x"), line="ROA1|P17:Y", proposal_numbers=(17,))
    assert prepared["ok"] is False
