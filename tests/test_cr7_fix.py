"""tests (2026-11-16): the audits (two audits) and the open review
items.

Binding (unchanged by): commit-reveal stays ON; the first marked ballot counts;
in one block the earlier extrinsic index wins (option A); an identical copy counts once;
old-format ballots are refused on their own; the Oath rules; the Council
ballot line; public output is aggregate-only.

NOT RUN by the writer (no host commands there): the test suite runs the full suite.
"""

from __future__ import annotations

import hashlib
import inspect
from dataclasses import replace

import pytest

import test_ballot_marker as BM
import test_chain_reader as CR
import test_cr3_fix as C3
import test_cr5_fix as C5
import test_cr6_fix as C6
import test_oath_after_ballot as OA
from roa.common import chain as CH
from roa.common.chain import BlockReadError, read_finalised_head, scan_commitments
from roa.common.config import Settings
from roa.governance import ballots as B
from roa.governance import sealed_vote as SV
from roa.governance import tally as T
from roa.registry import oath as O

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)
FAR = C6.FAR


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class Counting(C5.ForkSource):
    """Blocks 1..N (head N); counts the block bodies read."""

    reads = 0

    def read_block(self, block_hash):
        self.reads += 1
        return super().read_block(block_hash)


def _week(*votes, deadline=None, registered=BM.ROLL):
    """A week: votes = (hotkey, choice, received_block); counted at once after the close."""
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {hotkey: replace(BM.vote(chain, record, hotkey, choice), received_block=got)
               for hotkey, choice, got in votes}
    BM.close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, registered, deadline)
    return record, chain, reveals, tally, reading


# ------------------------------------------------------------------ (1) registered set


def test_a_late_ballot_relabelled_not_registered_is_refused():
    record, chain, reveals, tally, _r = _week((BM.HK1, "Y", 1600), deadline=1500)
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {BM.HK1: SV.VOID_REVEAL_LATE}
    assert tally.registered_voters == (BM.HK1,) and tally.to_dict()["registered_at_round"] == [BM.HK1]
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    relabel = replace(tally, ballots=tuple(replace(b, void_reason=T.VOID_NOT_REGISTERED) for b in tally.ballots))
    with pytest.raises(SV.SealedVoteError, match="registered set of the count"):
        T.audit_commit_reveal_from_chain(chain, record, relabel, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    # (contract changed): a "not registered" record needs the auditor's own set, also
    # without reveals - the stored set alone is the Clerk's word
    with pytest.raises(SV.SealedVoteError, match="give registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, relabel)
    with pytest.raises(SV.SealedVoteError, match="registered set of the count"):
        T.audit_commit_reveal_from_chain(chain, record, relabel, registered_at_round=BM.ROLL)


def test_a_tally_without_a_registered_set_needs_the_auditors_set_for_that_reason():
    record, chain, reveals, tally, _r = _week((BM.HK1, "Y", 1600), deadline=1500)
    honest_old = replace(tally, registered_voters=None)  # counted before
    # with reveals the auditor's own set is always required (it was optional for this record before)
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, honest_old, reveals=reveals, reveal_deadline_block=1500)
    T.audit_commit_reveal_from_chain(chain, record, honest_old, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    relabel_old = replace(honest_old, ballots=tuple(
        replace(b, void_reason=T.VOID_NOT_REGISTERED) for b in tally.ballots))
    with pytest.raises(SV.SealedVoteError, match="give registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, relabel_old)
    with pytest.raises(SV.SealedVoteError, match="registered set of the count"):
        T.audit_commit_reveal_from_chain(chain, record, relabel_old, reveals=reveals, reveal_deadline_block=1500,
                                         registered_at_round=BM.ROLL)


def test_a_voter_really_unregistered_passes_and_cannot_be_relabelled_otherwise():
    others = [BM.HK2, BM.HK3, BM.HK4]
    record, chain, reveals, tally, _r = _week((BM.HK1, "Y", 1200), deadline=1500, registered=others)
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {BM.HK1: T.VOID_NOT_REGISTERED}
    assert tally.registered_voters == ()
    with pytest.raises(SV.SealedVoteError, match="give registered_at_round"):  # the auditor's set is needed
        T.audit_commit_reveal_from_chain(chain, record, tally)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                     registered_at_round=others)
    with pytest.raises(SV.SealedVoteError, match="not the set registered at round R"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    relabel = replace(tally, ballots=tuple(replace(b, void_reason=SV.VOID_REVEAL_LATE) for b in tally.ballots))
    with pytest.raises(SV.SealedVoteError):  # given the official set the count used (others)
        T.audit_commit_reveal_from_chain(chain, record, relabel, registered_at_round=others)


# ------------------------------------------------------------------ (2) deadline in the record hash


def test_the_recorded_deadline_is_hashed_and_the_official_one_is_compared():
    record, chain, reveals, tally, _r = _week((BM.HK1, "Y", 1200), (BM.HK2, "N", 1600), deadline=1700)
    assert tally.to_dict()["reveal_deadline_block"] == 1700  # the Clerk applied 1700
    assert replace(tally, reveal_deadline_block=1500).sha256 != tally.sha256  # bound by the published hash
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    # (this pinned the old pass): without the official deadline the audit refuses to run
    with pytest.raises(SV.SealedVoteError, match="OFFICIAL reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, registered_at_round=BM.ROLL)
    # compared without reveals too
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveal_deadline_block=1500)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1700, registered_at_round=BM.ROLL)


# ------------------------------------------------------------------ (3) a late reveal is never a counted vote


def test_weekly_a_late_reveal_recorded_as_a_vote_is_refused():
    record, chain, reveals, tally, _r = _week((BM.HK1, "Y", 1600), deadline=1500)
    late = reveals[BM.HK1]
    forged = replace(tally, ballots=tuple(
        replace(b, line=late.line, salt=bytes(late.salt).hex(), valid=True, void_reason=None, choices={17: "Y"})
        for b in tally.ballots))
    with pytest.raises(SV.SealedVoteError, match="no reveal of its voter opens it in time"):
        T.audit_commit_reveal_from_chain(chain, record, forged, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)


def test_council_a_late_reveal_recorded_as_a_vote_is_refused():
    chain = BM.make_chain()
    chain.advance(2)
    late = replace(C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")), received_block=1600)
    BM.close(chain)
    reveals = {"cluster-a": late}
    counted = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                         reveal_deadline_block=1500, **WINDOW).counted
    C5._council_audit(chain, counted.opened, counted.private_dict(), reveals=reveals)
    forged = [replace(b, line=late.line, salt=bytes(late.salt).hex(), void_reason=None) for b in counted.opened]
    stored = {"ballots_root": SV.ballots_root(forged), "void_counts": SV.void_counts(forged),
              "reveal_deadline_block": 1500}
    with pytest.raises(SV.SealedVoteError, match="no reveal of its voter opens it in time"):
        C5._council_audit(chain, forged, stored, reveals=reveals)


# ------------------------------------------------------------------ (4) the Oath anchor


def test_the_oath_anchor_of_the_first_check_is_refused_at_entry_and_the_recheck_anchor_works(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)
    chain = OA.new_chain()
    OA.send_oath(chain)  # block 1000
    chain.advance(40)
    OA.send_ballot(chain)  # the slot shows a marked ballot: the blocks path
    form = OA.f02(OA.CONST_A, 1000)
    first = OA.check(chain, form)  # the first verification, window still open
    assert first.proven_by == O.PROVEN_BLOCKS and first.recheck_anchor is None
    early_anchor = chain.finalised_anchor()  # the head at the first verification: below the window end
    upper = 1000 + O.OATH_WINDOW_AFTER
    chain.advance(O.OATH_WINDOW_AFTER + 1000)
    reads: list = []
    real = O.read_all_commitments
    monkeypatch.setattr(O, "read_all_commitments", lambda *a, **k: reads.append(1) or real(*a, **k))
    with pytest.raises(BlockReadError, match="Oath window"):
        OA.check(chain, form, anchor=early_anchor)
    assert reads == []  # refused before any read
    later = OA.check(chain, form)  # within MAX_ANCHOR_WALK of the window end: no anchor needed
    assert later.recheck_anchor is not None and upper + 1 <= later.recheck_anchor[0] <= upper + CH.MAX_ANCHOR_WALK
    assert later.oath_block == first.oath_block
    assert replace(later, recheck_anchor=None) == later  # (review test 10): recheck_anchor is not part of equality
    chain.advance(FAR)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        OA.check(chain, form)
    again = OA.check(chain, form, anchor=later.recheck_anchor)  # record-and-reuse
    assert again.proven_by == O.PROVEN_BLOCKS and again.oath_block == 1000


# ------------------------------------------------------------------ (5) anchor range checked before reading


def test_an_anchor_off_by_one_or_too_far_is_refused_before_any_read(monkeypatch):
    monkeypatch.setattr(CH, "MAX_ANCHOR_WALK", 10)
    source = Counting(30)
    with pytest.raises(BlockReadError, match="not between"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(5, "0x%064x" % 5))  # the end itself: off by one
    with pytest.raises(BlockReadError, match="not between"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(3, "0x%064x" % 3))  # below the end
    with pytest.raises(BlockReadError, match="more than 10"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(20, "0x%064x" % 20))
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        scan_commitments(source, NET, CR.HK, 1, 5)  # no anchor, 25 below the head
    assert source.reads == 0
    assert scan_commitments(source, NET, CR.HK, 1, 5, anchor=(15, "0x%064x" % 15)).anchor == (15, "0x%064x" % 15)


def test_an_anchor_given_when_the_range_ends_at_the_head_is_checked_then_unused():
    source = C5.ForkSource(10)
    page = scan_commitments(source, NET, CR.HK, 1, 10, anchor=(7, "0x%064x" % 7))
    assert page.last_scanned == 10 and page.anchor is None
    with pytest.raises(BlockReadError, match="not the node's hash"):
        scan_commitments(source, NET, CR.HK, 1, 10, anchor=(7, "0x" + "ee" * 32))


def test_a_paged_read_with_an_anchor_gives_the_one_page_result():
    record, chain, _reveals, _tally, reading = C6._old_week()
    anchor = C6.anchor_at(chain, record.window_last_block + 50)
    one = T.read_window_commits(chain, record, anchor=anchor)
    paged = T.read_window_commits(chain, record, anchor=anchor, max_blocks=7)
    assert paged.commits == one.commits == reading.commits
    assert paged.anchor == one.anchor == anchor
    with pytest.raises(BlockReadError, match="not the node's hash"):
        T.read_window_commits(chain, record, anchor=(anchor[0], "0x" + "ee" * 32), max_blocks=7)


# ------------------------------------------------------------------ (6) observe_ballots with an anchor


def test_observe_ballots_far_below_the_head_with_an_anchor():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    chain.include_commitment(BM.HK1, {"fields": [CH.timelocked_field(b"sealed-ballot", 50), CH.sha256_field(h("hd"))]})
    BM.close(chain)
    snapshots = T.snapshot_ballots(chain, record)
    assert len(snapshots) == 1
    anchor = chain.finalised_anchor()
    chain.advance(FAR)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        T.observe_ballots(chain, record, snapshots, until_block=record.window_last_block)
    seen = T.observe_ballots(chain, record, snapshots, anchor=anchor)  # until_block left out: anchor - 1
    assert seen[0].observed_until == anchor[0] - 1 and seen[0].cause == T.CAUSE_SEALED
    given = T.observe_ballots(chain, record, snapshots, until_block=record.window_last_block, anchor=anchor)
    assert given[0].cause == T.CAUSE_SEALED


# ------------------------------------------------------------------ (7) one hash shape


def test_the_head_reading_contract_and_its_shapes():
    class Fresh(C5.ForkSource):
        def finalised_head(self):
            return 10

        def finalised_head_hash(self):
            return "0x%064x" % 11  # breaks the contract: a fresh read of a newer head

    with pytest.raises(BlockReadError, match="not the hash of the finalised head"):
        scan_commitments(Fresh(11), NET, CR.HK, 1, 10)  # fails closed

    class NoneHash(C5.ForkSource):
        def finalised_head_pair(self):
            return 10, None

    assert read_finalised_head(NoneHash(10)) == (10, None)
    with pytest.raises(BlockReadError, match="no hash for the finalised head"):
        scan_commitments(NoneHash(10), NET, CR.HK, 1, 5)

    class BytesHash(C5.ForkSource):
        def finalised_head_pair(self):
            return 10, bytes.fromhex("%064x" % 10)

    assert read_finalised_head(BytesHash(10)) == (10, "0x%064x" % 10)
    assert scan_commitments(BytesHash(10), NET, CR.HK, 1, 5).last_scanned == 5

    class ShortHash(C5.ForkSource):
        def finalised_head_pair(self):
            return 10, b"\x01"

    with pytest.raises(BlockReadError, match="not 32 bytes"):
        read_finalised_head(ShortHash(10))


def test_bare_hex_hashes_compare_by_value_in_the_walk_and_with_an_anchor():
    class Bare(C5.ForkSource):
        def block_hash(self, number):
            got = super().block_hash(number)
            return None if got is None else got[2:].upper()  # bare, upper-case hex

    assert scan_commitments(Bare(10), NET, CR.HK, 1, 5).last_scanned == 5
    assert scan_commitments(Bare(10), NET, CR.HK, 1, 5, anchor=(6, "0x%064x" % 6)).anchor == (6, "0x%064x" % 6)


def test_the_backend_protocol_takes_an_anchor():
    assert "anchor" in inspect.signature(CH.ChainBackend.commitments_in_range).parameters


# ------------------------------------------------------------------ (8) the Council caster's other checks


def test_the_council_caster_refuses_off_roll_no_contribution_and_outside_the_window():
    chain = BM.make_chain()  # block 1000
    planned: list = []
    real = chain.plan_commitment
    chain.plan_commitment = lambda **kw: planned.append(kw) or real(**kw)

    def caster(**extra):
        return B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing=["c1", "c2"], **extra)

    def prepare(c):
        return c.prepare(hotkey_ss58=BM.HK1, scope=C3.SCOPE, cluster_id="cluster-a", salt=C5.salt_of("x"),
                         approved=["c1"])

    with pytest.raises(B.BallotError, match="not on the active roll"):
        prepare(caster(active_roll=["cluster-b"]))
    with pytest.raises(B.BallotError, match="no contribution record"):
        prepare(caster(contribution={"cluster-a": 0}))
    with pytest.raises(B.BallotError, match="not inside the voting window"):
        prepare(caster(window=(1002, 1100)))  # block 1000, the ballot lands in 1001 < 1002
    assert planned == []
    chain.advance(5)
    assert prepare(caster(active_roll=C3.CLUSTERS, contribution={"cluster-a": 100}, window=(1001, 1100)))["ok"]
    chain.advance(1100 - chain.block)  # the next block would be after the window
    with pytest.raises(B.BallotError, match="not inside the voting window"):
        prepare(caster(window=(1001, 1100)))
    for bad in (dict(window=(5,)), dict(window=(9, 3)), dict(active_roll="cluster-a"), dict(contribution=[1])):
        with pytest.raises(B.BallotError):
            caster(**bad)


def test_a_plan_that_does_not_say_yes_is_not_ok():
    chain = BM.make_chain()
    chain.plan_commitment = lambda **kw: {"ok": None}
    prepared = B.CommitRevealCaster(Settings(netuid=NET), chain).prepare(
        hotkey_ss58=BM.HK1, scope=h("s"), salt=C5.salt_of("x"), line="ROA1|P17:Y", proposal_numbers=(17,))
    assert prepared["ok"] is False


# ------------------------------------------------------------------ (9) pre- records and the stored anchor (08)


def test_a_record_made_before_cr6_is_audited_with_reveals_and_no_deadline():
    record, chain, reveals, untimed, _r = _week((BM.HK1, "Y", 1200))
    bare = replace(untimed, reveal_deadline_block=None, reveal_deadline_recorded=False)
    with pytest.raises(SV.SealedVoteError, match="needs the reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, bare, reveals=reveals, registered_at_round=BM.ROLL)
    T.audit_commit_reveal_from_chain(chain, record, bare, reveals=reveals, no_reveal_deadline=True, registered_at_round=BM.ROLL)
    with pytest.raises(SV.SealedVoteError, match="not both"):
        T.audit_commit_reveal_from_chain(chain, record, bare, reveals=reveals, no_reveal_deadline=True,
                                         reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    _r2, _c2, _v2, timed, _x = _week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="the count recorded the reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, timed, reveals=reveals, no_reveal_deadline=True, registered_at_round=BM.ROLL)
    council_chain, council_reveals = C5._council_chain()
    counted = C5._council_count(council_chain, council_reveals)
    old = {key: value for key, value in counted.private_dict().items() if key != "reveal_deadline_block"}
    C5._council_audit(council_chain, counted.opened, old, reveals=council_reveals, no_reveal_deadline=True)


def test_the_count_keeps_its_anchor_and_a_late_audit_reuses_it():
    record, chain, reveals, tally, reading = _week((BM.HK1, "Y", 1200), (BM.HK2, "N", 1200))
    assert tally.finalised_anchor == reading.anchor == (1101, "0x%064x" % 1101)
    assert tally.audit_dict()["finalised_anchor"] == [1101, "0x%064x" % 1101]
    assert "finalised_anchor" not in tally.public_dict()
    chain.advance(FAR)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, anchor=tally.finalised_anchor, registered_at_round=BM.ROLL,
                                     no_reveal_deadline=True)


# ------------------------------------------------------------------ (10) /


def test_a_council_ballot_with_a_bad_line_passes_the_audit_with_reveals():
    chain = BM.make_chain()
    chain.advance(2)
    reveals = {
        "cluster-a": C3.council_vote(chain, BM.HK1, "cluster-a", "ROA-C1|c2,c1"),  # not sorted: not readable
        "cluster-b": C3.council_vote(chain, BM.HK2, "cluster-b", C3.line("c1")),
    }
    BM.close(chain)
    counted = C5._council_count(chain, reveals)
    assert {b.voter: b.void_reason for b in counted.opened} == {"cluster-a": None, "cluster-b": None}
    C5._council_audit(chain, counted.opened, counted.private_dict(), reveals=reveals)
    assert dict(C3.elect(chain, reveals).result.void_counts) == {SV.VOID_BAD_LINE: 1}


def test_an_audit_with_reveals_refuses_an_empty_roll():
    salt = C5.salt_of("v1")
    commit = SV.Commit("v1", SV.commitment("s", "v1", salt, "a"), 150)
    reveal = SV.Reveal("v1", salt, "a", received_block=160)
    opened = SV.open_ballots("s", [commit], {"v1": reveal}, roll=["v1"], first_block=100, last_block=200)
    with pytest.raises(SV.SealedVoteError, match="non-empty roll"):
        SV.audit_opened([commit], opened, first_block=100, last_block=200, roll=[], scope="s",
                        reveals={"v1": reveal}, no_reveal_deadline=True)


def test_published_oath_record_uses_its_recheck_anchor_for_a_late_chain_recheck(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)
    chain = OA.new_chain()
    OA.send_oath(chain)  # block 1000
    chain.advance(40)
    OA.send_ballot(chain)  # the slot shows a marked ballot: the blocks path
    form = OA.f02(OA.CONST_A, 1000)
    chain.advance(O.OATH_WINDOW_AFTER + 1000)
    later = OA.check(chain, form)  # within MAX_ANCHOR_WALK of the window end: no anchor needed
    assert later.recheck_anchor is not None
    record = O.published_oath_record(form, later, netuid=NET)
    assert record["recheck_anchor"] is not None
    chain.advance(FAR)
    no_anchor = dict(record, recheck_anchor=None)
    with pytest.raises(BlockReadError):
        O.verify_published_oath(no_anchor, netuid=NET, constitution_in_force=OA.CONST_A, chain=chain)
    # the record's own stored anchor makes the late re-check read again
    O.verify_published_oath(record, netuid=NET, constitution_in_force=OA.CONST_A, chain=chain)
