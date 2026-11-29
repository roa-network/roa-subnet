"""Tests for roa.governance.tally: which ballots are valid, and how a vote is counted."""

from dataclasses import replace

import pytest

from core_helpers import (
    NETUID,
    REVEAL_ROUND,
    FakeSealer,
    cast,
    citizens_world,
    digest,
    monday_record,
)
from roa.common.chain import ACTION_SET_COMMITMENT, timelocked_field
from roa.common.testing import test_permit as permit_for
from roa.common.testing import throwaway_keypair
from roa.governance import sealed_vote as SV
from roa.governance.proposals import KIND_BUDGET, KIND_CONSTITUTION, KIND_LAW, ProposalRef
from roa.governance.proposals import ProposalError
from roa.governance.tally import (
    CAUSE_SEALED,
    OUTCOME_FAILED,
    OUTCOME_KEEPER_DECIDES,
    OUTCOME_LAPSED,
    OUTCOME_NEEDS_CONSENT,
    OUTCOME_PASSED,
    OUTCOME_RERUN,
    VOID_NOT_CHAINED,
    VOID_NOT_ON_ROLL,
    VOID_NOT_OPENED,
    VOID_NOT_REGISTERED,
    VOID_OUTSIDE_WINDOW,
    VOID_REVEAL_FAILED,
    VOID_REWRITTEN,
    VOID_UNREADABLE,
    VOID_WRONG_ROUND,
    count,
    count_commit_reveal,
    observe_ballots,
    snapshot_ballots,
)

ONE = (ProposalRef(17, digest("proposal 17"), KIND_LAW),)


class Week:
    """One voting week on the fake chain."""

    def __init__(self, citizens=10, founding_period=False, founder_run=(), proposals=ONE):
        self.chain, self.registry, self.keys = citizens_world(citizens, founding_period, founder_run)
        self.record = monday_record(self.chain, self.registry, proposals=proposals)
        self.sealer = FakeSealer(self.chain)
        self.chain.advance(10)  # inside the window

    def close(self):
        """The window is over and its last block is finalised. The block reader (R5-05) reads
        finalised blocks only, so the Clerk takes the snapshot after this, never inside the
        window (a snapshot there is refused with BlockNotFinalisedError, as in production)."""
        gap = self.record.window_last_block + 1 - self.chain.finalised_head()
        if gap > 0:
            self.chain.advance(gap)

    def vote(self, index, line, **kwargs):
        return cast(self.chain, self.keys[index], line, self.record,
                    kwargs.pop("sealer", self.sealer), **kwargs)

    def votes(self, choices):
        """choices: text like "YYYNNA--" - one letter per citizen, '-' for no ballot."""
        for index, choice in enumerate(choices):
            if choice != "-":
                self.vote(index, f"ROA1|P17:{choice}")

    def snapshot(self):
        """The Clerk's snapshot. Call it after the close (close(), or an advance past the window)."""
        return snapshot_ballots(self.chain, self.record)

    def tally(self, snapshots=None, opener=None):
        if snapshots is None:
            self.chain.advance(7_300)  # past the window: its last block is finalised
            snapshots = self.snapshot()  # taken after the close, as the Clerk does
        self.close()  # no-op when the window is already closed
        self.chain.reveal(REVEAL_ROUND)
        return count(self.record, observe_ballots(self.chain, self.record, snapshots, opener))


# ------------------------------------------------------------- the count ----


@pytest.mark.parametrize(
    "choices, yes, no, abstain, outcome",
    [
        ("YYYYYYYYNN", 8, 2, 0, OUTCOME_PASSED),  # 80%
        ("YYYYYYNN--", 6, 2, 0, OUTCOME_PASSED),  # exactly 75%, turnout 8 of 10
        ("YYYYYYYNNN", 7, 3, 0, OUTCOME_KEEPER_DECIDES),  # 70%: the Keeper decides
        ("YYYAA-----", 3, 0, 2, OUTCOME_PASSED),  # abstentions count for turnout: 5 of 10
        ("YYYY------", 4, 0, 0, OUTCOME_LAPSED),  # 4 of 10: no turnout
        ("NNNNNNNNNN", 0, 10, 0, OUTCOME_KEEPER_DECIDES),
        ("AAAAAAAAAA", 0, 0, 10, OUTCOME_KEEPER_DECIDES),  # no yes vote does not pass
        ("----------", 0, 0, 0, OUTCOME_LAPSED),
    ],
)
def test_the_75_per_cent_rule_and_the_turnout(choices, yes, no, abstain, outcome):
    week = Week()
    week.votes(choices)
    result = week.tally().result(17)
    assert (result.yes, result.no, result.abstain) == (yes, no, abstain)
    assert result.valid_ballots == yes + no + abstain and result.roll_size == 10
    assert result.outcome == outcome
    assert result.threshold_met == (yes > 0 and 4 * yes >= 3 * (yes + no))
    assert result.turnout_met == (2 * (yes + no + abstain) >= 10)


def test_the_first_ballot_inside_the_window_counts():
    """an owner ruling (was test_the_last_ballot_inside_the_window_counts): a citizen who sends a second
    and a third ballot inside the window keeps its FIRST ballot; the later ones never count.
    On the timelock path the chain opens only the last write in the slot, so the first ballot
    is opened by an independent opener; without one it is void as rewritten."""
    week = Week()
    week.votes("YYYYYYYYYY")
    week.chain.advance(5)
    week.vote(0, "ROA1|P17:N")
    week.chain.advance(5)
    week.vote(0, "ROA1|P17:A")
    week.chain.advance(7_300)  # past the window: its last block is finalised
    snapshots = week.snapshot()
    opened = {bytes(s.encrypted): week.chain.plaintexts[bytes(s.encrypted)] for s in snapshots}
    tally = week.tally(snapshots, opener=lambda data, r: opened.get(bytes(data)))
    result = tally.result(17)
    assert (result.yes, result.no, result.abstain) == (10, 0, 0)
    record = [b for b in tally.ballots if b.hotkey == week.keys[0].ss58_address][0]
    assert record.line == "ROA1|P17:Y" and record.valid
    # without an opener the first ballot cannot be opened (the slot was written again);
    # the later ballots still never count
    again = count(week.record, observe_ballots(week.chain, week.record, snapshots))
    record = [b for b in again.ballots if b.hotkey == week.keys[0].ss58_address][0]
    assert not record.valid and record.void_reason == VOID_REWRITTEN
    result = again.result(17)
    assert (result.yes, result.no, result.abstain) == (9, 0, 0)


def test_only_the_aggregate_is_published_after_the_count():
    # an owner ruling item 2 (was: test_every_ballot_is_public_after_the_count).
    # Fix pass 6 (F6-A-3), changed on purpose: a tally of timelock ballots is never published
    # as aggregate-only (the chain opens every timelock ballot at round R); the aggregate is
    # published for a commit-reveal count.
    week = Week()
    week.votes("YNA-------")
    timelock = week.tally()
    assert len(timelock.ballots) == 3  # the Clerk's private audit record keeps every ballot
    # chain-reader fix pass 2 (review CR-05): the private audit record also keeps the fixed end block
    assert timelock.audit_dict() == {**timelock.to_dict(), "observed_until_block": timelock.observed_until_block}
    assert timelock.observed_until_block is not None and "observed_until_block" not in timelock.to_dict()
    with pytest.raises(SV.SealedVoteError, match="timelock"):
        timelock.public_dict()
    commits, reveals = _cr_commits(week, "YNA-------")
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    lines = {ballot.hotkey: ballot.line for ballot in tally.ballots}
    assert lines[week.keys[1].ss58_address] == "ROA1|P17:N"
    public = _published(tally).public_dict()
    assert SV.is_aggregate_only(public) and public["aggregate_only"] is True
    assert public["ballots_root"] == tally.ballots_root() and public["audit_sha256"] == tally.sha256
    assert public["record_sha256"] == week.record.sha256
    assert (public["ballots_sent"], public["ballots_valid"]) == (3, 3)
    result = public["results"][0]
    assert (result["yes"], result["no"], result["abstain"]) == (1, 1, 1)
    text = str(public)
    assert all(key.ss58_address not in text for key in week.keys) and "ROA1|" not in text
    assert tally.ballots == tuple(sorted(tally.ballots, key=lambda b: b.hotkey))


def _cr_commits(week, choices, block=None, scope=None):
    """Commit-reveal ballots: one letter per citizen, '-' for none. Returns (commits, reveals)."""
    commits, reveals = [], {}
    block = week.record.window_first_block + 5 if block is None else block
    for index, choice in enumerate(choices):
        if choice == "-":
            continue
        voter = week.keys[index].ss58_address
        salt = bytes([index + 1]) * 32
        line = f"ROA1|P17:{choice}"
        commits.append(SV.Commit(voter, SV.commitment(scope or week.record.sha256, voter, salt, line), block))
        reveals[voter] = SV.Reveal(voter, salt, line)
    return commits, reveals


def _registered(week):
    return list(week.chain.uid_hotkeys(NETUID).values())


def test_commit_reveal_ballots_are_counted_like_sealed_ones():
    week = Week()
    commits, reveals = _cr_commits(week, "YYYYYYNN--")
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    result = tally.result(17)
    assert (result.yes, result.no, result.outcome) == (6, 2, OUTCOME_PASSED)
    assert SV.is_aggregate_only(_published(tally).public_dict())


def test_a_missing_or_wrong_reveal_is_void_and_never_forces_a_rerun():
    week = Week()
    commits, reveals = _cr_commits(week, "YYYYYYYYNN")
    voter_a, voter_b = week.keys[8].ss58_address, week.keys[9].ss58_address
    del reveals[voter_a]  # never revealed
    reveals[voter_b] = SV.Reveal(voter_b, reveals[voter_b].salt, "ROA1|P17:Y")  # tries to change the vote
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    result = tally.result(17)
    assert (result.yes, result.no) == (8, 0)
    assert not tally.rerun and tally.ballots_not_opened == 0
    # fix pass 5: void counts per real reason, never folded into VOID_REVEAL_FAILED
    assert _published(tally).public_dict()["void_counts"] == {SV.VOID_NOT_REVEALED: 1, SV.VOID_REVEAL_MISMATCH: 1}


def test_a_commitment_for_another_vote_or_outside_the_window_does_not_count():
    week = Week()
    commits, reveals = _cr_commits(week, "Y---------", scope="another-vote")
    late, late_reveals = _cr_commits(week, "-N--------", block=week.record.window_last_block + 1)
    tally = count_commit_reveal(week.record, commits + late, {**reveals, **late_reveals}, _registered(week))
    voids = {ballot.void_reason for ballot in tally.ballots}
    assert voids == {SV.VOID_REVEAL_MISMATCH, VOID_OUTSIDE_WINDOW}  # fix pass 5: the real reason
    assert tally.result(17).valid_ballots == 0


def test_a_commitment_alone_says_nothing_about_the_vote():
    voter = throwaway_keypair().ss58_address
    salt_one, salt_two = bytes([1]) * 32, bytes([2]) * 32
    assert SV.commitment("w", voter, salt_one, "ROA1|P17:Y") != SV.commitment("w", voter, salt_two, "ROA1|P17:Y")
    with pytest.raises(SV.SealedVoteError):
        SV.commitment("w", voter, b"short", "ROA1|P17:Y")


def test_the_count_is_the_same_whatever_the_order_of_the_observations():
    week = Week()
    week.votes("YYNYAYNYYY")
    week.chain.advance(7_300)  # past the window: its last block is finalised
    snapshots = week.snapshot()
    week.chain.reveal(REVEAL_ROUND)
    observations = observe_ballots(week.chain, week.record, snapshots)
    first = count(week.record, observations)
    second = count(week.record, list(reversed(observations)))
    assert first == second and first.sha256 == second.sha256
    with pytest.raises(ValueError):
        count(week.record, observations + observations[:1])


def test_nothing_can_be_read_before_the_round():
    week = Week()
    week.votes("YYYYYYYYYY")
    week.close()  # the window is over; round R has not come
    snapshots = week.snapshot()
    # before round R the chain has opened nothing
    early = count(week.record, observe_ballots(week.chain, week.record, snapshots))
    assert all(ballot.line is None and not ballot.valid for ballot in early.ballots)
    assert early.result(17).yes == 0


# ----------------------------------------------------------- void ballots ----


def _only(tally, key):
    return [ballot for ballot in tally.ballots if ballot.hotkey == key.ss58_address][0]


def test_a_ballot_from_a_hotkey_that_is_not_on_the_roll_is_void_and_listed():
    week = Week()
    outsider = throwaway_keypair()
    week.chain.register(60, outsider.ss58_address)
    from core_helpers import swear

    swear(week.chain, outsider)
    week.votes("YYYYYY----")
    cast(week.chain, outsider, "ROA1|P17:N", week.record, week.sealer)
    tally = week.tally()
    listed = _only(tally, outsider)
    assert not listed.valid and listed.void_reason == VOID_NOT_ON_ROLL
    assert listed.line == "ROA1|P17:N"
    assert tally.result(17).no == 0 and tally.result(17).valid_ballots == 6


def test_a_sealed_payload_of_a_stranger_that_is_not_a_ballot_is_not_listed():
    week = Week()
    miner = throwaway_keypair()
    week.chain.register(61, miner.ss58_address)
    sealed = b"some other use of timelocked commitments"
    week.chain.note_plaintext(sealed, b"model=xyz;endpoint=host.example")
    week.chain.send_commitment(netuid=NETUID, info={"fields": [timelocked_field(sealed, REVEAL_ROUND)]},
                               signer=miner, permit=permit_for(week.chain, ACTION_SET_COMMITMENT))
    week.votes("YYYYYY----")
    tally = week.tally()
    assert miner.ss58_address not in [ballot.hotkey for ballot in tally.ballots]
    assert tally.ballots_sent == 6


def test_a_ballot_sent_after_the_window_is_void():
    week = Week()
    week.votes("YYYYYY----")
    week.chain.advance(7_300)  # the window is over
    week.vote(9, "ROA1|P17:Y")
    snapshots = week.snapshot()
    week.chain.reveal(REVEAL_ROUND)
    tally = count(week.record, observe_ballots(week.chain, week.record, snapshots))
    late = _only(tally, week.keys[9])
    assert not late.valid and late.void_reason == VOID_OUTSIDE_WINDOW
    assert tally.result(17).yes == 6


def test_a_ballot_sealed_to_another_round_is_void():
    week = Week()
    week.votes("YYYYYY----")
    week.vote(9, "ROA1|P17:Y", reveal_round=REVEAL_ROUND - 1)
    tally = week.tally()
    wrong = _only(tally, week.keys[9])
    assert not wrong.valid and wrong.void_reason == VOID_WRONG_ROUND
    assert tally.result(17).yes == 6


def test_a_citizen_removed_before_the_round_has_no_vote():
    week = Week()
    week.votes("YYYYYYY---")
    week.close()  # the window is over and its last block is finalised
    snapshots = week.snapshot()
    week.chain.remove(1)  # the chain removes the first citizen's UID before round R
    tally = week.tally(snapshots)
    gone = _only(tally, week.keys[0])
    assert not gone.valid and gone.void_reason == VOID_NOT_REGISTERED
    assert tally.result(17).yes == 6


def test_a_ballot_whose_bytes_the_chain_cannot_open_is_void_and_is_the_senders():
    week = Week(citizens=20)
    week.votes("Y" * 19 + "-")
    week.vote(19, "ROA1|P17:N", sealer=FakeSealer(week.chain, tell_chain=False))
    tally = week.tally()
    corrupt = _only(tally, week.keys[19])
    assert not corrupt.valid and corrupt.void_reason == VOID_REVEAL_FAILED and corrupt.line is None
    assert tally.ballots_not_opened == 0 and tally.ballots_sent == 20 and not tally.rerun
    assert tally.result(17).outcome == OUTCOME_PASSED


def test_ballots_made_unreadable_by_their_senders_cannot_force_a_rerun():
    """FC-5: a group must not be able to veto a vote with bytes it broke on purpose."""
    week = Week()
    week.votes("YYYYYYYY--")
    broken = FakeSealer(week.chain, tell_chain=False)
    week.vote(8, "ROA1|P17:N", sealer=broken)
    week.vote(9, "ROA1|P17:N", sealer=broken)
    tally = week.tally()
    assert tally.ballots_not_opened == 0 and tally.ballots_sent == 10 and not tally.rerun
    assert {_only(tally, week.keys[index]).void_reason for index in (8, 9)} == {VOID_REVEAL_FAILED}
    assert tally.result(17).outcome == OUTCOME_PASSED


def _unopened(observations, how_many):
    """The chain did not open the first ballots: their sealed bytes are still in the slot."""
    return [
        replace(item, plaintext=None, opened_by=None, cause=CAUSE_SEALED) if index < how_many else item
        for index, item in enumerate(observations)
    ]


def test_more_than_ten_per_cent_unopened_ballots_means_the_vote_is_run_again():
    week = Week()
    week.votes("YYYYYYYYYY")
    week.chain.advance(7_300)  # past the window: its last block is finalised
    snapshots = week.snapshot()
    week.chain.reveal(REVEAL_ROUND)
    seen = observe_ballots(week.chain, week.record, snapshots)
    tally = count(week.record, _unopened(seen, 2))
    assert tally.ballots_not_opened == 2 and tally.ballots_sent == 10 and tally.rerun
    assert tally.result(17).outcome == OUTCOME_RERUN
    assert {ballot.void_reason for ballot in tally.ballots if not ballot.valid} == {VOID_NOT_OPENED}
    # exactly 10% is not "more than 10%"
    assert not count(week.record, _unopened(seen, 1)).rerun


def test_when_the_chain_does_not_open_the_ballots_at_round_r_the_vote_is_run_again():
    week = Week()
    week.votes("YYYYYYYYYY")
    week.chain.advance(7_300)  # the window closes and round R passes, but the chain does not open the ballots
    snapshots = week.snapshot()
    tally = count(week.record, observe_ballots(week.chain, week.record, snapshots))
    assert tally.ballots_not_opened == 10 and tally.rerun


def test_an_unreadable_ballot_is_void():
    week = Week(proposals=(ProposalRef(17, digest("p17"), KIND_LAW),
                           ProposalRef(18, digest("p18"), KIND_BUDGET)))
    for index in range(6):
        week.vote(index, "ROA1|P17:Y|P18:N")

    def raw_sealer(text):
        def seal(line, reveal_round):
            encrypted = digest(text).encode() * 4
            week.chain.note_plaintext(encrypted, text.encode())
            return encrypted, reveal_round

        return seal

    # sealed correctly, but what is inside is not a ballot for this week
    week.vote(6, "ROA1|P17:Y|P18:N", sealer=raw_sealer("ROA1|P17:Y"))
    week.vote(7, "ROA1|P17:Y|P18:N", sealer=raw_sealer("ROA1|P18:N|P17:Y"))
    week.vote(8, "ROA1|P17:Y|P18:N", sealer=raw_sealer("I vote yes"))
    tally = week.tally()
    for index in (6, 7, 8):
        bad = _only(tally, week.keys[index])
        assert not bad.valid and bad.void_reason == VOID_UNREADABLE
    assert _only(tally, week.keys[6]).line == "ROA1|P17:Y"  # published as it was
    assert _only(tally, week.keys[8]).line is None
    assert tally.result(17).yes == 6 and tally.result(18).no == 6


def test_a_ballot_without_the_head_hash_is_void():
    week = Week()
    week.votes("YYYYYY----")
    key = week.keys[9]
    sealed, _ = week.sealer("ROA1|P17:Y", REVEAL_ROUND)
    week.chain.send_commitment(netuid=NETUID, info={"fields": [timelocked_field(sealed, REVEAL_ROUND)]},
                               signer=key, permit=permit_for(week.chain, ACTION_SET_COMMITMENT))
    tally = week.tally()
    bare = _only(tally, key)
    assert not bare.valid and bare.void_reason == VOID_NOT_CHAINED
    assert tally.result(17).yes == 6


def test_a_slot_written_again_after_the_window_does_not_change_the_vote():
    """The citizen votes yes inside the window, and after the window writes a new
    sealed "no" to the same round. The late one is not counted."""
    week = Week()
    week.votes("YYYYYY----")
    week.chain.advance(7_300)  # the window is over and its last block is finalised
    snapshots = week.snapshot()  # taken at the close of the window
    week.vote(0, "ROA1|P17:N")  # after the window, before round R
    week.chain.reveal(REVEAL_ROUND)
    tally = count(week.record, observe_ballots(week.chain, week.record, snapshots))
    record = _only(tally, week.keys[0])
    # without an independent opener the ballot inside the window cannot be opened; it is
    # the sender's own doing, so it does not count toward the rerun rule
    assert not record.valid and record.void_reason == VOID_REWRITTEN
    assert tally.ballots_not_opened == 0
    assert tally.result(17).no == 0 and tally.result(17).yes == 5
    # with an opener, the ballot that was in the slot inside the window is opened and counted
    opened = {bytes(s.encrypted): week.chain.plaintexts[bytes(s.encrypted)] for s in snapshots}
    again = count(week.record, observe_ballots(week.chain, week.record, snapshots,
                                               opener=lambda data, r: opened.get(bytes(data))))
    assert _only(again, week.keys[0]).line == "ROA1|P17:Y" and _only(again, week.keys[0]).valid
    assert again.result(17).yes == 6 and again.result(17).no == 0


# ------------------------------------------ founding period, constitution ----


def test_founder_run_ballots_are_recorded_and_advisory_in_the_founding_period():
    week = Week(citizens=10, founding_period=True, founder_run=(0, 1, 2, 3, 4, 5))
    week.record = replace(week.record, independent_operators=5)
    assert len(week.record.founder_run) == 6
    week.votes("NNNNNNYYYN")  # the six founder-run citizens vote no; the others 3 yes, 1 no
    tally = week.tally()
    result = tally.result(17)
    assert (result.yes, result.no) == (3, 1)
    assert (result.advisory_yes, result.advisory_no) == (0, 6)
    assert result.roll_size == 4 and result.valid_ballots == 4
    assert result.outcome == OUTCOME_PASSED  # 75% of the ballots that count, turnout 4 of 4
    advisory = [ballot for ballot in tally.ballots if ballot.advisory]
    assert len(advisory) == 6 and all(ballot.line == "ROA1|P17:N" for ballot in advisory)


def test_in_the_founding_period_counting_ballots_need_five_independent_operators():
    """FC-6: one outside citizen is never the whole Assembly."""
    for stated, outcome in ((None, OUTCOME_KEEPER_DECIDES), (1, OUTCOME_KEEPER_DECIDES),
                            (4, OUTCOME_KEEPER_DECIDES), (5, OUTCOME_PASSED)):
        week = Week(citizens=10, founding_period=True, founder_run=tuple(range(9)))
        week.record = replace(week.record, independent_operators=stated)
        week.votes("NNNNNNNNNY")  # the nine founder-run citizens vote no; the one outside citizen yes
        result = week.tally().result(17)
        assert (result.yes, result.valid_ballots, result.roll_size) == (1, 1, 1)
        assert result.outcome == outcome, stated
    week = Week(citizens=10, founding_period=False)  # after the founding period the floor does not apply
    week.votes("YYYYYYYYNN")
    assert week.tally().result(17).outcome == OUTCOME_PASSED
    with pytest.raises(ProposalError):
        replace(week.record, independent_operators=-1)
    with pytest.raises(ProposalError):
        replace(week.record, independent_operators=True)
    assert replace(week.record, independent_operators=7).to_dict()["independent_operators"] == 7


def test_in_the_founding_period_a_proposal_that_does_not_pass_goes_to_the_keeper():
    week = Week(citizens=10, founding_period=True, founder_run=(0, 1, 2, 3, 4, 5))
    week.votes("YYYYYYYNN-")  # counting ballots: 1 yes, 2 no
    assert week.tally().result(17).outcome == OUTCOME_KEEPER_DECIDES
    week = Week(citizens=10, founding_period=True, founder_run=tuple(range(10)))
    week.votes("YYYYYYYYYY")  # every citizen is founder-run: nothing counts
    result = week.tally().result(17)
    assert result.valid_ballots == 0 and result.advisory_yes == 10
    assert result.outcome == OUTCOME_KEEPER_DECIDES


def test_after_the_founding_period_founder_run_ballots_count():
    week = Week(citizens=10, founding_period=False, founder_run=(0, 1))
    assert week.record.founder_run == () or not week.record.founding_period
    week.votes("YYYYYYYYNN")
    result = week.tally().result(17)
    assert (result.yes, result.no, result.advisory_yes) == (8, 2, 0)


def test_amendment_of_the_constitution_needs_ninety_per_cent_of_the_whole_roll():
    proposals = (ProposalRef(19, digest("amendment"), KIND_CONSTITUTION),)
    week = Week(proposals=proposals)
    for index in range(9):
        week.vote(index, "ROA1|P19:Y")
    result = week.tally().result(19)
    assert result.yes == 9 and result.roll_size == 10
    assert result.outcome == OUTCOME_NEEDS_CONSENT
    week = Week(proposals=proposals)
    for index in range(8):
        week.vote(index, "ROA1|P19:Y")  # 8 of 8 ballots say yes, but that is 80% of the roll
    result = week.tally().result(19)
    assert result.yes == 8 and result.outcome == OUTCOME_FAILED


def _published(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here."""
    import dataclasses

    from roa.governance import sealed_vote as _SV

    return dataclasses.replace(result, ballot_format=_SV.BALLOT_FORMAT)
