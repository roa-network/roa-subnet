"""Counting the vote (Law 4, sections 4.7 to 4.11 and 4.14).

A ballot is valid when it was sent inside the window, by a hotkey on Monday's roll
that is still registered at round R, encrypted to exactly round R, and readable in
the fixed format. Anything else is void and is listed as void.

A proposal passes when BOTH are true:

    4 x yes >= 3 x (yes + no)            at least 75% of the ballots cast for or against
    2 x valid ballots >= roll            at least half of the roll sent a valid ballot
                                         (abstentions count for turnout)

- Turnout met, under 75%: the Keeper decides within 7 days, with written reasons.
- No turnout: the proposal lapses.
- Founding period: ballots of founder-run citizens are recorded and published, and
  are advisory. Where the ballots that count do not pass a proposal, the Keeper decides.
- Amendment of the Constitution: yes from 90% of all eligible citizens, counted
  against the whole roll, and the Keeper's written consent.
- More than 10% of the ballots sent cannot be opened through no fault of the sender
  (the sealed bytes are still in the slot after round R: the chain did not open
  them): the vote is run again. A ballot whose bytes the chain tried and could not
  open (the sender's payload), and a slot the sender wrote again after the window,
  are void, are listed, and do not count toward the 10%, so no one can force a
  rerun with ballots made unreadable on purpose.
- Founding period, at least 5 independent operators: the ballots that count pass a
  measure only when the Monday record states that at least 5 operators who run no
  founder-run citizen are on the roll. Otherwise the Keeper decides; one outside
  citizen is never the whole Assembly.

Readings flagged [A]:

1. A proposal with no yes vote does not pass. (With yes = no = 0 the Law's formula
   4 x 0 >= 3 x 0 would be true.)
2. In the founding period the turnout of "the ballots that count" is measured
   against the roll without its founder-run citizens.
3. A ballot is counted only in the chained form: one sealed line and one head
   hash in the same commitment. Any other form is void and listed.
4. How the Clerk ties an opened line to the sealed ballot it saw inside the window:
   the slot must not have been written again after the window (the slot's block is
   unchanged) - since the block reader (2026-11-15): after the ballot that counts, in
   the chain's order (block, extrinsic index). If it was, the chain's opened line belongs
   to a later commitment and is not counted; the ballot inside the window can then only be opened by an
   independent opener (decrypting the snapshot with the public drand signature).
   No default opener is shipped: it must be proven on the local chain first.

Owner decision #6351 E4 / #6387 item 2: ballots are NOT public after the count. The
Clerk keeps the full tally (to_dict / audit_dict: every ballot, its block, line and void
reason) as a private audit record; only public_dict() is published: totals per
proposal, ballot counts, void counts per reason and the Merkle root over the private
records. count_commit_reveal() counts commit-reveal ballots (sealed_vote.py): the chain
holds only a salted hash, the line is revealed privately to the Clerk.

Fix pass 6 (#6416/#6442/#6447):

- F6-A-1: every commit-reveal ballot record keeps a secret (the voter's salt, or the
  Clerk's nonce for a void ballot, from leaf_secret), so the published ballots_root
  cannot be rebuilt from public data and a guessed set of lines.
- F6-A-2: Tally.ballot_proof() gives one voter, privately, the proof that its ballot is
  in the record under the published root (verify_ballot_proof checks it), and
  audit_commit_reveal() lets an auditor holding the Clerk's record prove the count.
- F6-A-3: a tally counted from timelock ballots (count()) is stamped "timelock" and is
  never published as aggregate-only: its ballots are opened on the chain at round R.
  Only a tally from count_commit_reveal() ("commit-reveal") is published.

First ballot (#6506): when a voter commits more than once inside the window, its FIRST
commitment counts (the earliest block; on the same block the earlier extrinsic index, #6659
option A - with no index on either, the lower commit hash; the order of the input never matters).
Every later commitment inside the window is ignored
and recorded as a duplicate (DuplicateBallot, in the Clerk's private record; only their
number is published). An identical ballot re-sent in a later block (the same commit hash) is a
later commitment, so a duplicate (decided, #6566); the same commitment read twice is one, and so
is the same ballot sent twice in the same block (one commitment, not a duplicate; round 7, R7-03;
test fx15). The Council path records its duplicates by the same rule
(sealed_vote.roll_duplicates and open_ballots_counted; R5-08). Outside the window nothing
changed. The chain reader (R5-05/R7-04; block reader added 2026-11-15): the commits given to
count_commit_reveal must be every commitment inside the window with its own block, not the
slot at the close. read_window_commits() gives exactly that: every successful set_commitment
extrinsic of the window, read from FINALISED blocks by chain.commitments_in_range(), each with
its block and extrinsic index; count_commit_reveal_from_chain() and
audit_commit_reveal_from_chain() count and audit from it, so the Clerk and every auditor read
the same list. On the private chain (2026-11-15) the slot gave 1 of 6 commitments and a
block reader gave all of them; the direct-call reader then passed 54/54 on the archive chain
(2026-11-15). Still open: carried calls and event names at spec 490 (CR2-03). The commit-reveal rule is not
changed: an identical ballot sent twice in one block is two reader entries (two extrinsic
indexes) but one Commit, as decided (#6604, R7-03/R7-06, test fx15; the Commit keeps the earlier index, #6659). A record counted under the old rule (the last ballot
counted) fails audit_commit_reveal when it holds a double commitment (R5-B06): such
test-network tallies are superseded, not re-audited. The timelock path (count() from snapshots): snapshot_ballots() now takes each hotkey's FIRST
sealed commitment inside the window from the block reader (it used the slot, which holds only
the last write), and observe_ballots() marks a ballot rewritten when any later commitment of
the hotkey exists (block reader) or the slot's block moved. That path is still never
published (F6-A-3); the weekly vote is counted from commit-reveal ballots.

Chain-reader fix pass 2 (#6604/#6616):

- The ballot marker (#6616): read_commits counts ONLY set_commitments that carry the fixed
  ballot marker (sealed_vote.BALLOT_MARKER, then one commit hash: is_ballot_shape). Every
  other write of a hotkey - an Oath or Oath renewal, a head or anchor hash, any other single
  hash, a sealed field - is listed in CommitReading.not_ballots, never counted, never a
  duplicate and never voids a voter. A write in the old unmarked format (one Sha256 field) is
  also listed in CommitReading.old_format; it is never counted, and when the voter's own
  reveal opens one and the voter sent no marked ballot, its record is void with
  VOID_OLD_FORMAT (the old format named; the voter's fault, never a rerun). A tally counted
  from the chain is stamped ballot_format = sealed_vote.BALLOT_FORMAT; the audit from the
  chain refuses any other (sealed_vote.OldBallotFormatError names the old format).
- Wrapped calls are matched by BLOCK (review CR-02): snapshot_ballots excuses a slot written
  inside the window only when a carried set_commitment in that block may have written it
  (never one known to have failed; when the chain's own event names the account, it must be
  this hotkey). A multisig or derived account can no longer halt the snapshot. A carried call
  counts as a later write only when its inner call is known to have written this hotkey.
- The fixed end (review CR-05): observe_ballots reads later writes up to until_block (the
  finalised head when not given, read once), every observation carries it, and the Tally
  keeps it (observed_until_block, in audit_dict), so a re-check reads the same range. A slot
  written after that end is read from the revealed list only, else the check stops.
- Council path: council_count_from_chain / council_audit_from_chain feed
  sealed_vote.open_ballots_counted / audit_council_record from the same reader.

Caller switch (#6622; chain-reader fix pass 3): the old-format rule is ONE rule for both paths
(sealed_vote.old_format_opened; _old_format_opened here calls it). council_count_from_chain passes the
reader's old-format writes to open_ballots_counted, so a Council voter on the roll whose own reveal
opens an old-format ballot (and who sent no marked one) is recorded void with VOID_OLD_FORMAT in the
Clerk's private OpenedCount, exactly as the weekly tally records it (that ballot only; the others
count), and council_audit_from_chain passes the auditor's own old-format list to the audit.

CR2 fix (2026-11-15; #6604, #6616, #6622, #6636, #6659):

- #6659 option A (CR2-01): read_commits keeps each ballot's extrinsic index in its SV.Commit, so a
  voter's two different ballots in ONE block are ordered by position: the ballot at the earlier
  extrinsic index counts, whatever the hashes; identical ballots in one block still count once
  (#6604). Weekly votes and Council elections alike (_council_commits keeps the index).
- CR2-02: the private record of a ballot void as VOID_OLD_FORMAT keeps the line of the reveal that
  opened it (BallotObservation.void_line; private, never counted) with its salt; audit_commit_reveal
  and the Council audit refuse an old-format record unless that line and salt open exactly that
  commitment. read_commits(oath_hashes=...) lists Oath writes apart (CommitReading.oath_writes): an
  Oath write is never an old-format ballot.
- CR2-10: one roll treatment - an old-format ballot of a voter not on the roll gets no record on
  either path (sealed_vote.old_format_opened(roll=...)).
- CR2-09: a known limit of the timelock path is stated in _later_writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex, sha256_hex
from roa.common.chain import (
    CALL_SET_COMMITMENT,
    DEFAULT_BLOCKS_PER_CALL,
    BlockNotFinalisedError,
    BlockReadError,
    ChainBackend,
    ChainCommitment,
    PruningNodeError,
    check_anchor,
    read_all_commitments,
)
from roa.common.merkle import merkle_proof, merkle_root, verify_proof

from . import sealed_vote as SV
from .ballots import ABSTAIN, NO, YES, BallotError, parse_ballot_line, read_opened_payload
from .proposals import MondayRecord

VOID_NOT_ON_ROLL = "not on Monday's roll"
VOID_OUTSIDE_WINDOW = "sent outside the window"
VOID_NOT_REGISTERED = "the hotkey was no longer registered at round R"
VOID_WRONG_ROUND = "not encrypted to round R"
VOID_NOT_CHAINED = "the commitment does not carry one sealed line and one head hash"
VOID_NOT_OPENED = "the ballot could not be opened"  # chain side: counts toward the 10% rerun rule
VOID_REVEAL_FAILED = "the sealed bytes do not open at round R (the sender's payload)"
VOID_REWRITTEN = "the slot was written again after the window"
VOID_UNREADABLE = "not readable in the ballot format"
#: an owner ruling: a ballot sent in the old unmarked format (sealed_vote.VOID_OLD_FORMAT names it).
VOID_OLD_FORMAT = SV.VOID_OLD_FORMAT

#: Why a ballot was not opened, as the chain shows it after round R.
CAUSE_SEALED = "sealed"  # the sealed field is still in the slot: the chain did not open it
CAUSE_FAILED = "failed"  # the chain tried round R and could not open the bytes
CAUSE_REWRITTEN = "rewritten"  # the slot was written again, or emptied, after the window

#: Founding period: ballots that count pass a measure only with this many independent operators.
MIN_INDEPENDENT_OPERATORS = 5

OUTCOME_PASSED = "passed"
OUTCOME_KEEPER_DECIDES = "keeper_decides"
OUTCOME_LAPSED = "lapsed"
OUTCOME_RERUN = "rerun"
OUTCOME_NEEDS_CONSENT = "passed_needs_keeper_consent"
OUTCOME_FAILED = "failed"

#: Fix pass 6 (F6-A-3): how the ballots of a tally were cast. Only commit-reveal is published.
BALLOT_MODE_TIMELOCK = "timelock"
BALLOT_MODE_COMMIT_REVEAL = "commit-reveal"

#: an owner ruling: why a later commitment inside the window was not counted.
DUPLICATE_LATER_BALLOT = SV.DUPLICATE_LATER_BALLOT


@dataclass(frozen=True)
class BallotSnapshot:
    """One hotkey's slot as the chain showed it at the close of the window, before round R."""

    hotkey: str
    commit_block: int
    sealed_fields: int
    head_fields: int
    reveal_round: Optional[int]
    encrypted: Optional[bytes]
    head: Optional[str]
    #: Block reader (2026-11-15): the extrinsic index of the ballot in its block; None when
    #: the snapshot came from the slot (a ballot outside the window) or was built by hand.
    extrinsic_index: Optional[int] = None

    @property
    def chained_form(self) -> bool:
        return self.sealed_fields == 1 and self.head_fields == 1


@dataclass(frozen=True)
class BallotObservation:
    """A snapshot together with what was opened after round R."""

    snapshot: BallotSnapshot
    plaintext: Optional[bytes]
    registered_at_round: bool
    opened_by: Optional[str] = None  # "chain" or "opener"
    cause: Optional[str] = None  # when not opened: CAUSE_SEALED, CAUSE_FAILED or CAUSE_REWRITTEN
    #: Fix pass 5: commit-reveal only. The sealed-vote void reason (not revealed, reveal
    #: mismatch, revealed late) kept as it is, so void counts are published per real reason.
    reveal_reason: Optional[str] = None
    #: Fix pass 6 (F6-A-1): commit-reveal only. The secret kept in the private record (the
    #: voter's salt in hex, or the Clerk's nonce for a void ballot).
    salt: Optional[str] = None
    #: Chain-reader fix pass 2 (review CR-05): the finalised block up to which later writes were
    #: read (observe_ballots); the same for every observation of one count.
    observed_until: Optional[int] = None
    #: CR2-02 (commit-reveal only): the line of the reveal that opened an OLD-FORMAT commitment. It
    #: is kept in the private record (BallotRecord.line) of a ballot that is void, so an audit can
    #: check that the reveal opens exactly that commitment; it is never counted.
    void_line: Optional[str] = None


@dataclass(frozen=True)
class BallotRecord:
    """One ballot in the Clerk's private audit record (never published since #6351 E4)."""

    hotkey: str
    commit_block: int
    reveal_round: Optional[int]
    sealed_sha256: Optional[str]
    head: Optional[str]
    line: Optional[str]
    valid: bool
    void_reason: Optional[str]
    advisory: bool
    choices: dict = field(default_factory=dict)
    #: Fix pass 6 (F6-A-1): the record's secret (commit-reveal only). Part of the leaf, so
    #: the published root cannot be rebuilt from public data and guessed lines.
    salt: Optional[str] = None

    def to_dict(self) -> dict:
        document = {
            "hotkey": self.hotkey,
            "commit_block": self.commit_block,
            "reveal_round": self.reveal_round,
            "sealed_sha256": self.sealed_sha256,
            "head": self.head,
            "line": self.line,
            "valid": self.valid,
            "void_reason": self.void_reason,
            "advisory": self.advisory,
            "choices": {str(number): choice for number, choice in sorted(self.choices.items())},
        }
        if self.salt is not None:
            document["salt"] = self.salt
        return document


@dataclass(frozen=True)
class DuplicateBallot:
    """#6506: a later commitment of a voter inside the window. Ignored, because the voter's
    first ballot counts; kept in the Clerk's private record (it names the voter), never
    published (public_dict carries only how many there were)."""

    hotkey: str
    commit_block: int
    commit_sha256: str
    #: The commitment that counts for the same voter (its first one inside the window).
    counted_block: int
    counted_sha256: str
    reason: str = DUPLICATE_LATER_BALLOT

    def to_dict(self) -> dict:
        return {
            "hotkey": self.hotkey,
            "commit_block": self.commit_block,
            "commit_sha256": self.commit_sha256,
            "counted_block": self.counted_block,
            "counted_sha256": self.counted_sha256,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ProposalResult:
    number: int
    kind: str
    yes: int
    no: int
    abstain: int
    valid_ballots: int
    roll_size: int
    advisory_yes: int
    advisory_no: int
    advisory_abstain: int
    threshold_met: bool
    turnout_met: bool
    outcome: str

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "kind": self.kind,
            "yes": self.yes,
            "no": self.no,
            "abstain": self.abstain,
            "valid_ballots": self.valid_ballots,
            "roll_size": self.roll_size,
            "advisory_yes": self.advisory_yes,
            "advisory_no": self.advisory_no,
            "advisory_abstain": self.advisory_abstain,
            "threshold_met": self.threshold_met,
            "turnout_met": self.turnout_met,
            "outcome": self.outcome,
        }


@dataclass(frozen=True)
class Tally:
    record_sha256: str
    week_of: str
    netuid: int
    reveal_round: int
    ballots: tuple
    results: tuple
    ballots_sent: int
    ballots_not_opened: int
    rerun: bool
    #: Fix pass 6 (F6-A-3): BALLOT_MODE_TIMELOCK (count) or BALLOT_MODE_COMMIT_REVEAL
    #: (count_commit_reveal). None only for a tally built by hand. Not part of the record.
    ballot_mode: Optional[str] = None
    #: an owner ruling: the later commitments inside the window that were ignored (DuplicateBallot,
    #: in hotkey, block, hash order). Part of the private record only when there is one, so
    #: a tally with no double ballot keeps the same record and hash as before.
    duplicates: tuple = ()
    #: Chain-reader fix pass 2 (an owner ruling): sealed_vote.BALLOT_FORMAT for a tally counted from the
    #: chain (count_commit_reveal_from_chain). CR3-FIX (2): SV.LIST_BALLOT_FORMAT for one counted
    #: from a list (count_commit_reveal: internal only, never published); None only for a tally
    #: built by hand (never published, refused by every audit). Kept in audit_dict, not in to_dict
    #: (the published record hash is unchanged).
    ballot_format: Optional[str] = None
    #: Chain-reader fix pass 2 (review CR-05): the finalised block up to which observe_ballots read
    #: later writes (timelock path). Kept in audit_dict, so a re-check reads the same range.
    observed_until_block: Optional[int] = None
    #: CR6 (review CR5-04, review CR5-03): the reveal deadline the commit-reveal count applied (None = none),
    #: recorded by count_commit_reveal (reveal_deadline_recorded). Kept in audit_dict, not in to_dict (the
    #: published record hash is unchanged), so the audit applies the same deadline.
    reveal_deadline_block: Optional[int] = None
    reveal_deadline_recorded: bool = False
    #: CR7 (review CR6-01, review CR6-05): the voters with a ballot record who were registered at round R, as
    #: the count was given them (count_commit_reveal records it; None = not recorded: a tally counted before
    #: CR7 or built by hand). In to_dict, so it is bound by the record hash (audit_sha256), and the audit
    #: judges the registration reason from it, never from the label it checks.
    registered_voters: Optional[tuple] = None
    #: CR7 (review CR6-08): the finalised (number, hash) the window end was tied to when the count read it
    #: (chain.CommitmentPage.anchor; None when the window ended at the head). In audit_dict only. An auditor
    #: who audits more than chain.MAX_ANCHOR_WALK blocks after the window passes it as 'anchor'; the reader
    #: checks it against the auditor's own node.
    #: CR8 (review CR7-05): not part of Tally equality (compare=False): two counts of one window at different heads
    #: are the same record.
    finalised_anchor: Optional[tuple] = field(default=None, compare=False)

    def ballots_root(self) -> str:
        """Merkle root over the Clerk's private ballot records, in hotkey order (only the root is
        published; R6 text fix)."""
        return merkle_root([canonical_json(ballot.to_dict()) for ballot in self.ballots]).hex()

    def to_dict(self) -> dict:
        document = {
            "record_sha256": self.record_sha256,
            "week_of": self.week_of,
            "netuid": self.netuid,
            "reveal_round": self.reveal_round,
            "ballots": [ballot.to_dict() for ballot in self.ballots],
            "ballots_root": self.ballots_root(),
            "results": [result.to_dict() for result in self.results],
            "ballots_sent": self.ballots_sent,
            "ballots_not_opened": self.ballots_not_opened,
            "rerun": self.rerun,
        }
        if self.duplicates:
            document["duplicates"] = [duplicate.to_dict() for duplicate in self.duplicates]
        if self.reveal_deadline_recorded:
            # CR7 (review CR6-02, review CR6-05): the deadline the count applied (null = none) is INSIDE the record
            # hash (audit_sha256 is published), so it cannot be changed after publication; an auditor compares
            # it with the election's official deadline (audit_commit_reveal refuses a different one).
            document["reveal_deadline_block"] = self.reveal_deadline_block
        if self.registered_voters is not None:
            # CR7 (review CR6-01, review CR6-05): bound by the record hash too.
            document["registered_at_round"] = list(self.registered_voters)
        return document

    def audit_dict(self) -> dict:
        """The Clerk's private audit record (every ballot). Never published. Fix pass 2: it also
        keeps the ballot format and the fixed end block of the rewritten check, when set."""
        document = self.to_dict()
        if self.ballot_format is not None:
            document["ballot_format"] = self.ballot_format
        if self.observed_until_block is not None:
            document["observed_until_block"] = self.observed_until_block
        if self.finalised_anchor is not None:
            document["finalised_anchor"] = list(self.finalised_anchor)  # CR7: for a late audit (anchor=)
        return document

    def ballot_proof(self, hotkey: str) -> dict:
        """Fix pass 6 (F6-A-2): the proof given privately to one voter that its ballot is in
        the Clerk's record under the published ballots_root: its own record, its place and
        the Merkle path. Never published (it holds the voter's line and salt)."""
        hotkeys = [ballot.hotkey for ballot in self.ballots]
        if hotkey not in hotkeys:
            raise KeyError(hotkey)
        index = hotkeys.index(hotkey)
        leaves = [canonical_json(ballot.to_dict()) for ballot in self.ballots]
        return {
            "ballot": self.ballots[index].to_dict(),
            "index": index,
            "size": len(leaves),
            "proof": [item.hex() for item in merkle_proof(leaves, index)],
            "root": self.ballots_root(),
        }

    def public_dict(self) -> dict:
        """What is published after the count: aggregate only, no voter, line or choice."""
        if self.ballot_mode == BALLOT_MODE_TIMELOCK:
            # Fix pass 6 (F6-A-3): timelock ballots are opened on the chain at round R, so
            # this tally can never honestly be stamped aggregate-only.
            raise SV.SealedVoteError(
                "refused: a tally of timelock ballots cannot be published as aggregate-only (the chain opens every "
                "ballot at round R); the weekly vote is counted from commit-reveal ballots (#6387 item 2)"
            )
        # CR3-FIX (2) (an owner ruling): only a tally counted from the chain in the marked ballot format is
        # published. A tally counted from a list (SV.LIST_BALLOT_FORMAT), built by hand (None) or
        # counted from old unmarked writes is refused with SV.OldBallotFormatError.
        SV.require_ballot_format(self.ballot_format, "the tally to publish")
        void: dict = {}
        for ballot in self.ballots:
            if ballot.void_reason is not None:
                void[ballot.void_reason] = void.get(ballot.void_reason, 0) + 1
        document = {
            "record_sha256": self.record_sha256,
            "week_of": self.week_of,
            "netuid": self.netuid,
            "reveal_round": self.reveal_round,
            "ballots_root": self.ballots_root(),
            "audit_sha256": self.sha256,
            "results": [result.to_dict() for result in self.results],
            "ballots_sent": self.ballots_sent,
            "ballots_valid": len([ballot for ballot in self.ballots if ballot.valid]),
            "ballots_not_opened": self.ballots_not_opened,
            "void_counts": dict(sorted(void.items())),
            "rerun": self.rerun,
            "aggregate_only": True,
        }
        # an owner ruling: a number only, no voter; absent when 0 so old tally hashes stay the same. It counts
        # every later commitment inside the window, also the same hash sent again in a later block (R6;
        # decided, an owner ruling: an identical ballot re-sent later is a duplicate).
        if self.duplicates:
            document["duplicates_ignored"] = len(self.duplicates)
        # Fix pass 2 (an owner ruling): checked before it leaves - no private name and no voter hotkey
        # anywhere in it, keys or values.
        SV.assert_aggregate_only(document, [ballot.hotkey for ballot in self.ballots])
        return document

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())

    def result(self, number: int) -> ProposalResult:
        for result in self.results:
            if result.number == number:
                return result
        raise KeyError(number)


# ----------------------------------------------------------------------------
# Reading the chain: before round R, and after it
# ----------------------------------------------------------------------------


def _snapshot_from(hotkey: str, block: int, view: Any, extrinsic_index: Optional[int]) -> BallotSnapshot:
    """A snapshot from one commitment's fields (a CommitmentView with a sealed field)."""
    first = view.timelocked[0]
    return BallotSnapshot(
        hotkey=hotkey,
        commit_block=block,
        sealed_fields=len(view.timelocked),
        head_fields=len(view.sha256),
        reveal_round=first.reveal_round,
        encrypted=first.encrypted,
        head=view.sha256[0] if len(view.sha256) == 1 else None,
        extrinsic_index=extrinsic_index,
    )


def snapshot_ballots(
    chain: ChainBackend,
    record: MondayRecord,
    hotkeys: Optional[Iterable[str]] = None,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    anchor: Optional[tuple] = None,
) -> list[BallotSnapshot]:
    """At the close of the window (its last block finalised) and before round R: the
    sealed ballot of every hotkey.

    Block reader (R5-05/R7-04, 2026-11-15): a hotkey's ballot is its FIRST commitment with
    a sealed field inside the window, in the chain's order (block, extrinsic index), read
    from finalised blocks - not the slot, which holds only the last write. For a hotkey
    with no sealed commitment inside the window the slot is read only to list a ballot sent
    outside the window as void (it never counts). A slot written inside the window that
    the block reader did not see stops the count (BlockReadError), unless a carried call in
    that block explains it (a carried call is never a ballot). Fix pass 2 (review CR-02): that
    match is by block (_wrapped_write_at), so a multisig, derived or sudo-as account, which
    matches neither the signer nor 'real', can no longer halt the snapshot.

    By default every hotkey registered on the subnet is read, so that a ballot from
    a hotkey that is not on the roll is seen and can be listed as void.

    CR6: anchor (chain.check_anchor, refused at entry when malformed) is passed to the block reader for a
    window that ends more than chain.MAX_ANCHOR_WALK blocks below the finalised head.
    """
    anchor = check_anchor(anchor)
    require_archive_node(chain)  # CR5 (review CR4-01, review CR4-05): every count refuses a pruning node first
    if hotkeys is None:
        hotkeys = chain.uid_hotkeys(record.netuid).values()
    elif isinstance(hotkeys, str):
        hotkeys = [hotkeys]  # one address, never its characters
    wanted = sorted(set(hotkeys))
    if not wanted:
        return []
    page = read_all_commitments(
        chain, record.netuid, wanted, record.window_first_block, record.window_last_block, max_blocks=max_blocks,
        anchor=anchor,
    )
    first_sealed: dict = {}
    for entry in page.entries:  # (block, extrinsic index) order: the first one is kept
        if entry.call == CALL_SET_COMMITMENT and entry.view is not None and entry.view.timelocked:
            first_sealed.setdefault(entry.hotkey, entry)
    snapshots: list[BallotSnapshot] = []
    for hotkey in wanted:
        entry = first_sealed.get(hotkey)
        if entry is not None:
            snapshots.append(_snapshot_from(hotkey, entry.block, entry.view, entry.extrinsic_index))
            continue
        slot = chain.commitment(record.netuid, hotkey)  # listing a ballot outside the window only
        if slot is None or not slot.timelocked:
            continue
        if record.window_first_block <= slot.block <= record.window_last_block:
            if _wrapped_write_at(page.wrapped, slot.block, hotkey):
                continue  # written by a carried call: not a ballot (listed in page.wrapped)
            raise BlockReadError(
                f"the slot of {hotkey} was written at block {slot.block}, inside the window, but the block "
                "reader found no sealed commitment there",
                slot.block,
            )
        snapshots.append(_snapshot_from(hotkey, slot.block, slot, None))
    return snapshots


def _wrapped_write_at(wrapped: Sequence, block: int, hotkey: str) -> bool:
    """Fix pass 2 (review CR-02, review CR-06/CR-07): a carried set_commitment in this block that
    wrote this hotkey's slot. Matched by BLOCK, not by signer, so a multisig, derived or sudo-as
    account can be matched; a carried call known to have failed never explains a slot.

    CR3-FIX (9): fail closed. Only a carried call KNOWN to have written (WrappedCommitment.wrote:
    the chain's own Commitments event for the subnet) whose event names this hotkey explains a
    slot write. An unknown inner outcome (no event either way, or a batch where one carried call
    wrote and another failed) explains nothing, so the snapshot stops (BlockReadError) instead of
    guessing."""
    for item in wrapped:
        if item.block == block and item.wrote and hotkey in item.written:
            return True
    return False


def _finalised_head(chain: ChainBackend) -> int:
    reader = getattr(chain, "finalised_head", None)
    if reader is None:
        raise BlockReadError("the chain backend gives no finalised head (the rewritten check needs a fixed end)")
    return int(reader())


def _later_writes(
    chain: ChainBackend,
    record: MondayRecord,
    snapshots: Sequence[BallotSnapshot],
    max_blocks: int,
    until_block: int,
    anchor: Optional[tuple] = None,
) -> set:
    """Hotkeys whose slot was written again after the ballot that counts: any later
    commitment in the chain's order (block, extrinsic index), read from finalised blocks up
    to until_block - a FIXED end, kept in the record (fix pass 2, review CR-05), so two readers
    at different times read the same range. A carried call counts as a write only when the
    chain's own event shows that its inner call wrote this hotkey's slot (review CR-04, review
    CR-07: a failed proxy or batch item never voids a ballot).

    Known limit (CR2-09, stated, not changed): on this timelock path ANY later set_commitment of the
    hotkey counts as a rewrite, so an Oath renewal or an anchor sent after the ballot makes it
    VOID_REWRITTEN unless an independent opener opened the sealed bytes first (observe_ballots tries
    the opener before this check). The commit-reveal path, which the weekly vote and the Council use,
    has no such limit: there no other write ever takes a ballot's place (#6616). This path is never
    published (F6-A-3)."""
    indexed = [snapshot for snapshot in snapshots if snapshot.extrinsic_index is not None]
    if not indexed:
        return set()
    position = {snapshot.hotkey: (snapshot.commit_block, snapshot.extrinsic_index) for snapshot in indexed}
    first = min(snapshot.commit_block for snapshot in indexed)
    if until_block < first:
        raise ValueError("the rewritten check cannot end before the ballots it checks")
    page = read_all_commitments(chain, record.netuid, sorted(position), first, until_block, max_blocks=max_blocks,
                                anchor=anchor)
    later: set = set()
    for entry in page.entries:
        if entry.hotkey in position and entry.position > position[entry.hotkey]:
            later.add(entry.hotkey)
    for item in page.wrapped:
        if item.wrote:
            keys = item.written or tuple(key for key in (item.real or item.signer,) if key)
        elif item.may_have_written:
            # CR3-FIX (9): fail closed - an inner outcome that is unknown (silent events, or a partly
            # failed batch) may have rewritten the slot of every account the events name and of the
            # carrier's own account ('real', else the signer).
            keys = tuple(item.written) + tuple(key for key in (item.real or item.signer,) if key)
        else:
            continue
        for key in keys:
            if key in position and (item.block, item.extrinsic_index) > position[key]:
                later.add(key)
    return later


def observe_ballots(
    chain: ChainBackend,
    record: MondayRecord,
    snapshots: Sequence[BallotSnapshot],
    opener: Optional[Callable[[bytes, int], Optional[bytes]]] = None,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    until_block: Optional[int] = None,
    anchor: Optional[tuple] = None,
) -> list[BallotObservation]:
    """After round R: what was opened for every snapshot.

    'opener' is an independent way to open a sealed ballot from the public drand
    signature (encrypted bytes, round) -> plaintext or None. When given, it is used
    first, because it opens exactly the bytes that were in the slot inside the window.

    Block reader (2026-11-15): a ballot is rewritten when the hotkey made any later
    commitment (block reader, finalised blocks) or the slot's block moved. The slot and the
    revealed list are still read for the reveal state after round R (sealed, failed or
    opened), which only they hold: the chain's reveal is not an extrinsic.

    Fix pass 2 (review CR-05): later writes are read up to until_block, a FIXED end - the
    finalised head when not given (read once), never past it (BlockNotFinalisedError), never
    before the window's last block. Every observation carries it (observed_until) and the
    Tally keeps it (observed_until_block, in audit_dict), so a re-check passes the same
    until_block and reads the same range. A slot written again AFTER until_block no longer
    shows the reveal state at that end: the ballot is then opened from the revealed list (a
    reveal between its block and until_block), else the check stops (BlockReadError) rather
    than give another answer than the first reading.

    CR6: anchor (chain.check_anchor) is passed to the block reader of the later writes.
    CR7 (review CR6-02): with an anchor and no until_block, the fixed end is the block BEFORE the anchor
    (anchor number - 1), so the anchor ties exactly that end (it must be end + 1 or more); the finalised head
    as the end could never be tied by an anchor at or below it. Pass the same until_block on a re-check.
    CR8 (review CR7-03, review CR7-03): that default end is refused past the finalised head (BlockNotFinalisedError)
    and before the window's last block (ValueError), like a given one. Runbook: a re-check passes
    tally.observed_until_block as until_block, so the first reading and the re-check read the same range.
    CR9 (review CR8-04): an anchor above the finalised head is refused at entry (BlockNotFinalisedError), before
    anything else, even when the opener opens every ballot and the later writes are never read.
    """
    anchor = check_anchor(anchor)
    require_archive_node(chain)  # CR5 (review CR4-01, review CR4-05): every count refuses a pruning node first
    head = _finalised_head(chain)
    if anchor is not None and anchor[0] > head:
        # CR9 (review CR8-04): an anchor is a finalised block; one above the head is never accepted unchecked.
        raise BlockNotFinalisedError(
            f"the anchor {anchor[0]} is not finalised yet (finalised head {head}): an anchor is a finalised block",
            anchor[0],
        )
    if until_block is None:
        until_block = head if anchor is None else anchor[0] - 1
    elif isinstance(until_block, bool) or not isinstance(until_block, int) or until_block < 0:
        raise ValueError("until_block is a whole number, zero or more")
    # CR8 (review CR7-03, review CR7-03): the default end (anchor - 1) gets the same checks as a given one: never
    # past the finalised head, never before the window's last block (below).
    if until_block > head:
        raise BlockNotFinalisedError(f"block {until_block} is not finalised yet (finalised head {head})", until_block)
    if until_block < record.window_last_block:
        raise ValueError("the rewritten check ends at or after the window's last block")
    registered = set(chain.uid_hotkeys(record.netuid).values())
    rewritten_keys: Optional[set] = None  # read once, on the first ballot that needs it
    observations: list[BallotObservation] = []
    for snapshot in snapshots:
        plaintext: Optional[bytes] = None
        opened_by: Optional[str] = None
        if opener is not None and snapshot.encrypted is not None and snapshot.reveal_round:
            plaintext = opener(snapshot.encrypted, snapshot.reveal_round)
            opened_by = "opener" if plaintext is not None else None
        cause: Optional[str] = None
        if plaintext is None:
            if rewritten_keys is None:
                rewritten_keys = _later_writes(chain, record, snapshots, max_blocks, until_block, anchor)
            slot = chain.commitment(record.netuid, snapshot.hotkey)  # the reveal state after round R
            moved_after_end = slot is not None and slot.block != snapshot.commit_block and slot.block > until_block
            if (
                snapshot.hotkey in rewritten_keys
                or slot is None
                or (slot.block != snapshot.commit_block and not moved_after_end)
            ):
                cause = CAUSE_REWRITTEN
            elif moved_after_end:
                # CR3-FIX (8): the reveal must provably be THIS ballot's. Substrate opens timelocked
                # fields at the start of a block, before its extrinsics, so a reveal at the ballot's own
                # block belongs to an earlier write; after it, and up to until_block (no later write of
                # this hotkey up to there: _later_writes), the slot holds only this ballot. So the
                # ballot must have exactly one sealed field and exactly one reveal must fall in
                # (commit_block, until_block]; anything else stops the check.
                opened = [
                    item
                    for item in chain.revealed(record.netuid, snapshot.hotkey)
                    if snapshot.commit_block < item.block <= until_block
                ]
                if not opened:
                    raise BlockReadError(
                        f"a slot was written again at block {slot.block}, after the fixed end block {until_block}: "
                        "the reveal state at that end can no longer be read from the slot; observe before the "
                        "next write, or open the ballot with an independent opener",
                        slot.block,
                    )
                if len(opened) != 1 or snapshot.sealed_fields != 1:
                    raise BlockReadError(
                        f"a slot was written again at block {slot.block}, after the fixed end block {until_block}, "
                        f"and {len(opened)} reveal(s) of a ballot with {snapshot.sealed_fields} sealed field(s) fall "
                        "between the ballot and that end: which reveal is this ballot's cannot be proven; open the "
                        "ballot with an independent opener",
                        slot.block,
                    )
                plaintext = opened[0].data
                opened_by = "chain"
            elif slot.failed_rounds:
                cause = CAUSE_FAILED
            elif slot.timelocked:
                cause = CAUSE_SEALED
            else:
                later = [
                    item
                    for item in chain.revealed(record.netuid, snapshot.hotkey)
                    if item.block >= snapshot.commit_block
                ]
                if later:
                    plaintext = later[0].data
                    opened_by = "chain"
                else:
                    cause = CAUSE_SEALED
        observations.append(
            BallotObservation(
                snapshot=snapshot,
                plaintext=plaintext,
                registered_at_round=snapshot.hotkey in registered,
                opened_by=opened_by,
                cause=cause,
                observed_until=until_block,
            )
        )
    return observations


# ----------------------------------------------------------------------------
# The count
# ----------------------------------------------------------------------------

def _judge(observation: BallotObservation, record: MondayRecord) -> BallotRecord:
    snapshot = observation.snapshot
    # CR2-02: an old-format ballot keeps the line its reveal opened (void_line) in the private record; it
    # is void below (plaintext None), so it is never counted.
    line = read_opened_payload(observation.plaintext) if observation.plaintext is not None else observation.void_line
    choices: dict = {}
    reason: Optional[str] = None
    if snapshot.hotkey not in record.roll:
        reason = VOID_NOT_ON_ROLL
    elif not record.window_first_block <= snapshot.commit_block <= record.window_last_block:
        reason = VOID_OUTSIDE_WINDOW
    elif not observation.registered_at_round:
        reason = VOID_NOT_REGISTERED
    elif not snapshot.chained_form:
        reason = VOID_NOT_CHAINED
    elif snapshot.reveal_round != record.reveal_round:
        reason = VOID_WRONG_ROUND
    elif observation.plaintext is None and observation.reveal_reason is not None:
        # Fix pass 5: a commit-reveal ballot keeps its own reason; never folded into
        # VOID_REVEAL_FAILED (which stays for a sealed payload the chain could not open).
        reason = observation.reveal_reason
    elif observation.plaintext is None:
        reason = {CAUSE_FAILED: VOID_REVEAL_FAILED, CAUSE_REWRITTEN: VOID_REWRITTEN}.get(
            observation.cause, VOID_NOT_OPENED
        )
    elif line is None:
        reason = VOID_UNREADABLE
    else:
        try:
            choices = parse_ballot_line(line, record.proposal_numbers)
        except BallotError:
            reason = VOID_UNREADABLE
    advisory = record.founding_period and snapshot.hotkey in record.founder_run
    return BallotRecord(
        hotkey=snapshot.hotkey,
        commit_block=snapshot.commit_block,
        reveal_round=snapshot.reveal_round,
        sealed_sha256=sha256_hex(snapshot.encrypted) if snapshot.encrypted is not None else None,
        head=snapshot.head,
        line=line,
        valid=reason is None,
        void_reason=reason,
        advisory=advisory and reason is None,
        choices=choices,
        salt=observation.salt,
    )


def count(record: MondayRecord, observations: Sequence[BallotObservation]) -> Tally:
    """Count the week's vote. Pure: the same record and observations give the same tally."""
    hotkeys = [observation.snapshot.hotkey for observation in observations]
    if len(set(hotkeys)) != len(hotkeys):
        raise ValueError("a hotkey appears twice in the observations")
    untils = {observation.observed_until for observation in observations}
    if len(untils) > 1:
        raise ValueError("the observations were read up to different end blocks")
    observed_until = next(iter(untils)) if untils else None
    ballots = tuple(
        _judge(observation, record)
        for observation in sorted(observations, key=lambda item: item.snapshot.hotkey)
    )
    # A slot that holds a sealed payload from a key that is not on the roll, and that
    # does not open as a ballot, is some other use of the chain: it is not a ballot at all.
    ballots = tuple(
        ballot
        for ballot in ballots
        if not (ballot.void_reason == VOID_NOT_ON_ROLL and ballot.line is None)
    )
    on_roll = [ballot for ballot in ballots if ballot.void_reason != VOID_NOT_ON_ROLL]
    sent = len(on_roll)
    not_opened = len([ballot for ballot in on_roll if ballot.void_reason == VOID_NOT_OPENED])
    rerun = sent > 0 and 10 * not_opened > sent
    founder_run = set(record.founder_run) if record.founding_period else set()
    counting_roll = len(record.roll) - len(founder_run)
    independent_enough = (record.independent_operators or 0) >= MIN_INDEPENDENT_OPERATORS
    results = []
    for proposal in record.proposals:
        yes = no = abstain = 0
        advisory = {YES: 0, NO: 0, ABSTAIN: 0}
        valid_ballots = 0
        for ballot in ballots:
            if not ballot.valid:
                continue
            choice = ballot.choices[proposal.number]
            if ballot.advisory:
                advisory[choice] += 1
                continue
            valid_ballots += 1
            if choice == YES:
                yes += 1
            elif choice == NO:
                no += 1
            else:
                abstain += 1
        if proposal.constitutional:
            # 90% of all eligible citizens, against the whole roll; advisory ballots do not count
            threshold_met = yes > 0 and 10 * yes >= 9 * len(record.roll)
            turnout_met = threshold_met
            outcome = OUTCOME_NEEDS_CONSENT if threshold_met else OUTCOME_FAILED
        else:
            threshold_met = yes > 0 and 4 * yes >= 3 * (yes + no)
            turnout_met = counting_roll > 0 and 2 * valid_ballots >= counting_roll
            if threshold_met and turnout_met and (independent_enough or not record.founding_period):
                outcome = OUTCOME_PASSED
            elif record.founding_period or turnout_met:
                outcome = OUTCOME_KEEPER_DECIDES
            else:
                outcome = OUTCOME_LAPSED
        if rerun:
            outcome = OUTCOME_RERUN
        results.append(
            ProposalResult(
                number=proposal.number,
                kind=proposal.kind,
                yes=yes,
                no=no,
                abstain=abstain,
                valid_ballots=valid_ballots,
                roll_size=len(record.roll) if proposal.constitutional else counting_roll,
                advisory_yes=advisory[YES],
                advisory_no=advisory[NO],
                advisory_abstain=advisory[ABSTAIN],
                threshold_met=threshold_met,
                turnout_met=turnout_met,
                outcome=outcome,
            )
        )
    return Tally(
        record_sha256=record.sha256,
        week_of=record.week_of,
        netuid=record.netuid,
        reveal_round=record.reveal_round,
        ballots=ballots,
        results=tuple(results),
        ballots_sent=sent,
        ballots_not_opened=not_opened,
        rerun=rerun,
        ballot_mode=BALLOT_MODE_TIMELOCK,
        observed_until_block=observed_until,
    )


# ----------------------------------------------------------------------------
# Commit-reveal ballots (an owner ruling item 2)
# ----------------------------------------------------------------------------


def _choose_commits(record: MondayRecord, commits: Iterable["SV.Commit"]) -> tuple:
    """#6506: (voter -> the commitment kept, the duplicates). The commitment that counts for
    each voter is the FIRST one inside the window (same block: the earlier extrinsic index, #6659;
    with no index on either, the lower commit hash), else
    the last one outside it (void as outside the window). Every later commitment inside the
    window of a voter on Monday's roll is a DuplicateBallot (ignored, recorded). A key that
    is not on the roll is not a citizen's ballot, so its extra commitments are not listed
    (SV.roll_duplicates, shared with the Council path; R5-08)."""
    kept = SV.counted_commits(commits, record.window_first_block, record.window_last_block)
    duplicates = tuple(
        DuplicateBallot(
            hotkey=commit.voter,
            commit_block=commit.block,
            commit_sha256=commit.commit_sha256,
            counted_block=kept.inside[commit.voter].block,
            counted_sha256=kept.inside[commit.voter].commit_sha256,
        )
        for commit in SV.roll_duplicates(kept, record.roll)
    )
    return kept.counted(), duplicates


def _counted_commits(record: MondayRecord, commits: Iterable["SV.Commit"]) -> dict:
    """The commitment that counts for each voter: the FIRST one inside the window (#6506; same
    block: the earlier extrinsic index, #6659; with no index on either, the lower commit hash), else the
    last one outside it (void as outside the window)."""
    return _choose_commits(record, commits)[0]


@dataclass(frozen=True)
class CommitReading:
    """What the block reader found inside one window (R5-05/R7-04, 2026-11-15). Kept by the
    Clerk with her private record (it names hotkeys): never published."""

    first_block: int
    last_block: int
    #: SV.Commit, one per MARKED ballot commitment (an owner ruling), in the chain's order (block, extrinsic index).
    #: Each carries its extrinsic index (an owner ruling option A: the order inside a block).
    commits: tuple
    #: Every chain.ChainCommitment read, in (block, extrinsic index) order.
    entries: tuple
    #: set_commitment entries that are not marked ballots (an owner ruling): listed, never counted, never a
    #: duplicate, never a reason to void a voter.
    not_ballots: tuple
    #: chain.WrappedCommitment: a target call carried by another call: listed, never a ballot
    #: (a ballot is a direct set_commitment signed by the hotkey).
    wrapped: tuple
    #: an owner ruling: SV.Commit of every not_ballots entry in the OLD unmarked shape (one Sha256 field).
    #: Never counted. Used only to name the void reason of a voter whose own reveal opens one and
    #: who sent no marked ballot (SV.VOID_OLD_FORMAT); an Oath or head write has the same shape
    #: and is opened by no reveal, so it voids nobody.
    old_format: tuple = ()
    #: an owner ruling: the ballot format the commits were read in.
    ballot_format: str = SV.BALLOT_FORMAT
    #: CR2-02: SV.Commit of every one-hash write whose hash is one of the Oath hashes the caller named
    #: (read_commits(oath_hashes=...)): an Oath or an Oath renewal. Never a ballot, never counted, and
    #: never in old_format, so it can never be recorded as an old-format ballot.
    oath_writes: tuple = ()
    #: CR7 (review CR6-08): the finalised (number, hash) the window end was tied to (chain.CommitmentPage.anchor;
    #: None when the window ended at the head). Kept with the Clerk's record; a late audit passes it as anchor.
    anchor: Optional[tuple] = None


def ballot_commit_hash(entry: ChainCommitment) -> Optional[str]:
    """#6616: the commit hash of a MARKED ballot (SV.ballot_fields: the marker, then one commit
    hash, nothing else), else None (any other write: never an error, never a ballot)."""
    view = entry.view
    if entry.call != CALL_SET_COMMITMENT or view is None:
        return None
    return SV.ballot_commit_from_fields(view.sha256, len(view.timelocked), len(view.failed_rounds), view.other_fields)


def is_ballot_shape(entry: ChainCommitment) -> bool:
    """A commit-reveal ballot on the chain. #6616: a set_commitment that carries the ballot marker
    and one commit hash and nothing else (SV.ballot_info). Until #6616 it was any set_commitment
    with exactly one Sha256 field - the shape of an Oath or head write too (review CR-01)."""
    return ballot_commit_hash(entry) is not None


def is_old_format_shape(entry: ChainCommitment) -> bool:
    """#6616: a set_commitment in the old unmarked ballot shape (one Sha256 field, nothing else)."""
    view = entry.view
    return (
        entry.call == CALL_SET_COMMITMENT
        and view is not None
        and SV.is_old_format_fields(view.sha256, len(view.timelocked), len(view.failed_rounds), view.other_fields)
    )


def read_commits(
    chain: ChainBackend,
    netuid: int,
    first_block: int,
    last_block: int,
    *,
    hotkeys: Optional[Iterable[str]] = None,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    oath_hashes: Iterable[str] = (),
    anchor: Optional[tuple] = None,
) -> CommitReading:
    """Every MARKED commit-reveal ballot (#6616) sent in blocks first_block..last_block
    (finalised), from the block reader (chain.commitments_in_range, all pages): one SV.Commit
    per successful extrinsic, with its own block. Every other set_commitment goes to
    not_ballots (and, in the old one-hash shape, to old_format): never counted. hotkeys None =
    every signer, so a ballot from a key not on the roll is seen and listed as void. Raises
    chain.BlockReadError when a block cannot be read (never skipped) or the window is not
    finalised yet.

    CR2 fix: every SV.Commit (ballot or old format) carries the entry's extrinsic index (#6659).
    oath_hashes: the Oath hashes in force (registry.oath.oath_hash of each Constitution the window may
    see); a one-hash write that holds one of them goes to oath_writes, never to old_format (CR2-02).
    With none named, an Oath write stays in old_format and is still never recorded, because no reveal
    opens it and every audit checks the reveal kept in an old-format record.

    CR6 (review CR5-02, review CR5-01): anchor - an explicit finalised (number, hash) recorded earlier
    (backend.finalised_anchor()) - is checked at entry (chain.check_anchor: ValueError before any read)
    and passed to the block reader, which checks it against the node. It is needed when the window ends
    more than chain.MAX_ANCHOR_WALK blocks below the finalised head (a late count, audit or dispute)."""
    anchor = check_anchor(anchor)
    if last_block is None:
        raise ValueError("a window has a last block")
    if isinstance(oath_hashes, str):
        oath_hashes = (oath_hashes,)  # one hash, never its characters
    oath_set = frozenset(oath_hashes or ())
    if any(not is_sha256_hex(value) for value in oath_set):
        raise ValueError("an Oath hash is a SHA-256 hash in lower-case hex")
    require_archive_node(chain)
    page = read_all_commitments(chain, netuid, hotkeys, first_block, last_block, max_blocks=max_blocks, anchor=anchor)
    commits: list = []
    not_ballots: list = []
    old_format: list = []
    oath_writes: list = []
    for entry in page.entries:
        commit_hash = ballot_commit_hash(entry)
        if commit_hash is not None:
            commits.append(SV.Commit(voter=entry.hotkey, commit_sha256=commit_hash, block=entry.block,
                                     extrinsic_index=entry.extrinsic_index))
            continue
        not_ballots.append(entry)
        if is_old_format_shape(entry):
            write = SV.Commit(voter=entry.hotkey, commit_sha256=entry.view.sha256[0], block=entry.block,
                              extrinsic_index=entry.extrinsic_index)
            (oath_writes if write.commit_sha256 in oath_set else old_format).append(write)
    return CommitReading(
        first_block=first_block,
        last_block=last_block,
        commits=tuple(commits),
        entries=page.entries,
        not_ballots=tuple(not_ballots),
        wrapped=page.wrapped,
        old_format=tuple(old_format),
        ballot_format=SV.BALLOT_FORMAT,
        oath_writes=tuple(oath_writes),
        anchor=getattr(page, "anchor", None),
    )


def require_archive_node(chain: ChainBackend) -> None:
    """CR3-FIX (3): every count and every audit of a count (read_commits: the weekly count, its audit,
    the Council count and audit) first refuses a node that is not an archive node, with a clear
    chain.PruningNodeError, before it reads a ballot. A backend that cannot show it (no
    require_archive_node) is refused too: fail closed."""
    probe = getattr(chain, "require_archive_node", None)
    if not callable(probe):
        raise PruningNodeError(
            "the chain backend cannot show that its node is an archive node (no require_archive_node): "
            "counting and auditing refuse it"
        )
    probe()


def read_window_commits(
    chain: ChainBackend,
    record: MondayRecord,
    *,
    hotkeys: Optional[Iterable[str]] = None,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    oath_hashes: Iterable[str] = (),
    anchor: Optional[tuple] = None,
) -> CommitReading:
    """read_commits for the voting window of a Monday record (CR6: anchor passed on)."""
    return read_commits(
        chain,
        record.netuid,
        record.window_first_block,
        record.window_last_block,
        hotkeys=hotkeys,
        max_blocks=max_blocks,
        oath_hashes=oath_hashes,
        anchor=anchor,
    )


def _old_format_opened(
    scope: str,
    first_block: int,
    last_block: int,
    counted: Any,
    old_format: Iterable["SV.Commit"],
    reveals: "Mapping[str, SV.RevealsFor]",
    roll: Optional[Iterable[str]] = None,
) -> list:
    """#6616: (voter, old-format commitment, reveal) for every voter with no marked ballot kept
    ('counted') whose own reveal opens one of its old-format commitments inside the window (the
    first, in the chain's order: block, then extrinsic index, #6659). Any other one-hash write (an Oath, an Oath renewal, a head)
    is opened by no reveal and is ignored: it never voids a voter. Fix pass 3 (#6622): the body
    moved to sealed_vote.old_format_opened, which the Council path calls too (one rule)."""
    return SV.old_format_opened(scope, first_block, last_block, counted, old_format, reveals, roll=roll)


def count_commit_reveal(
    record: MondayRecord,
    commits: Sequence["SV.Commit"],
    reveals: "Mapping[str, SV.RevealsFor]",
    registered_at_round: Iterable[str],
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
    old_format: Sequence["SV.Commit"] = (),
) -> Tally:
    """Count a week of commit-reveal ballots with the same rules as count().

    commits: every commitment read from the chain (voter = hotkey). reveals: the lines and
    salts the voters sent privately to the Clerk. A ballot whose reveal is missing or does
    not open its commitment is void as the sender's fault: it never counts toward the 10%
    rerun rule. Fix pass 5: the void reason is kept per reason - SV.VOID_NOT_REVEALED,
    SV.VOID_REVEAL_MISMATCH, SV.VOID_REVEAL_LATE - and a reveal that opens but is not a
    readable ballot is VOID_UNREADABLE (payload failure).

    #6506 (was fix pass 2, #6400: the last one): the commitment that counts is the FIRST one
    inside the window (same block: the earlier extrinsic index, #6659; with no index on either, the
    lower commit hash), else the last one outside it
    (void as outside the window). A later commitment inside the window is never opened: it
    is recorded in Tally.duplicates and only their number is published.
    reveal_deadline_block (E6: tally within 24 h): a reveal received after it is
    void as the sender's fault and never forces a rerun.

    Fix pass 6: a voter's reveals may be one Reveal or a list of candidates (the first that
    opens the commitment in time counts, SV.pick_reveal: F6-D-1). Every record keeps its
    secret: the voter's salt, or a nonce from the Clerk's leaf_secret for a void ballot
    (F6-A-1). The tally is stamped commit-reveal (F6-A-3).

    Chain-reader fix pass 2 (#6616): 'commits' are MARKED ballots only (read_commits). old_format
    (CommitReading.old_format) names the old one-hash writes inside the window; a voter with no
    marked ballot kept whose own reveal opens one of them is listed void as VOID_OLD_FORMAT
    (never counted, the voter's fault, never a rerun). Every other write is ignored.

    CR2-02/CR2-10: that void record keeps the line of the reveal that opened it (private, never
    counted) with its salt, so the audit can check it; a voter not on Monday's roll gets no
    old-format record (the Council path's rule).

    CR3-FIX (2) (#6616): this is the LIST API - 'commits' are handed in, so nothing proves they were
    marked ballots on the chain. The tally is stamped SV.LIST_BALLOT_FORMAT: internal only (the list
    audit accepts it), never published (Tally.public_dict requires SV.BALLOT_FORMAT, which only
    count_commit_reveal_from_chain stamps).

    CR6 (review CR5-04, review CR5-03): the deadline applied (None = none) is recorded in the tally
    (reveal_deadline_block), so the audit applies the same one. CR7 (review CR6-02): it is in to_dict, so the
    published record hash binds it.
    CR7 (review CR6-01, review CR6-05): the registered set the count used is recorded too
    (Tally.registered_voters: the voters with a record who were registered at round R), bound by the hash.
    """
    if reveal_deadline_block is not None and (
        isinstance(reveal_deadline_block, bool) or not isinstance(reveal_deadline_block, int) or reveal_deadline_block < 0
    ):
        raise SV.SealedVoteError("reveal_deadline_block is a whole number, zero or more")
    if isinstance(registered_at_round, str):
        registered_at_round = (registered_at_round,)  # CR8: one address, never its characters
    registered = frozenset(registered_at_round)  # CR8 (review CR7-04): materialised once, at entry
    latest, duplicates = _choose_commits(record, commits)
    observations = []
    for voter, commit in sorted(latest.items()):
        chosen, reason = SV.pick_reveal(record.sha256, commit, reveals.get(voter), reveal_deadline_block)
        plaintext = chosen.line.encode("utf-8") if chosen is not None else None
        observations.append(
            BallotObservation(
                snapshot=BallotSnapshot(
                    hotkey=voter,
                    commit_block=commit.block,
                    sealed_fields=1,
                    head_fields=1,
                    reveal_round=record.reveal_round,
                    encrypted=bytes.fromhex(commit.commit_sha256),
                    head=commit.commit_sha256,
                ),
                plaintext=plaintext,
                registered_at_round=voter in registered,
                opened_by="clerk" if plaintext is not None else None,
                cause=None if plaintext is not None else CAUSE_FAILED,
                reveal_reason=reason,
                salt=SV.record_secret(chosen, leaf_secret, record.sha256, voter),
            )
        )
    for voter, commit, reveal in _old_format_opened(
        record.sha256, record.window_first_block, record.window_last_block, latest, old_format, reveals,
        roll=record.roll,
    ):
        observations.append(
            BallotObservation(
                snapshot=BallotSnapshot(
                    hotkey=voter,
                    commit_block=commit.block,
                    sealed_fields=1,
                    head_fields=1,
                    reveal_round=record.reveal_round,
                    encrypted=bytes.fromhex(commit.commit_sha256),
                    head=commit.commit_sha256,
                ),
                plaintext=None,
                registered_at_round=voter in registered,
                opened_by=None,
                cause=CAUSE_FAILED,
                reveal_reason=VOID_OLD_FORMAT,
                salt=SV.record_secret(reveal, leaf_secret, record.sha256, voter),
                void_line=reveal.line,
            )
        )
    counted = count(record, observations)
    return replace(
        counted,
        ballot_mode=BALLOT_MODE_COMMIT_REVEAL,
        duplicates=duplicates,
        ballot_format=SV.LIST_BALLOT_FORMAT,
        reveal_deadline_block=reveal_deadline_block,
        reveal_deadline_recorded=True,
        registered_voters=tuple(sorted(ballot.hotkey for ballot in counted.ballots if ballot.hotkey in registered)),
    )


# ----------------------------------------------------------------------------
# Proofs and the audit (fix pass 6, F6-A-2)
# ----------------------------------------------------------------------------


def verify_ballot_proof(proof: Mapping, root: str) -> bool:
    """Check a proof made by Tally.ballot_proof() against the published ballots_root."""
    try:
        return proof["root"] == root and verify_proof(
            canonical_json(proof["ballot"]),
            int(proof["index"]),
            int(proof["size"]),
            [bytes.fromhex(item) for item in proof["proof"]],
            bytes.fromhex(root),
        )
    except (KeyError, ValueError, TypeError):
        return False


#: CR8 (review CR7-01, review CR7-01): the refusals of an audit that lacks the auditor's own inputs.
OFFICIAL_DEADLINE_MISSING = (
    "an audit with reveals needs the OFFICIAL reveal deadline (the election notice) as reveal_deadline_block, or "
    "no_reveal_deadline=True when the election set none: the deadline recorded in the tally is only what the Clerk "
    "applied (CR8)"
)
AUDITOR_REGISTERED_MISSING = (
    "every audit, with or without reveals, needs the auditor's own registered_at_round (the OFFICIAL set of hotkeys "
    "registered at round R, read from her own archive node): the set recorded in the tally is only what the Clerk "
    "applied (CR8; #6760 strict audits, CR10)"
)
AUDITOR_REGISTERED_EMPTY = (
    "registered_at_round is empty (an empty set or a used-up generator?): give the hotkeys registered at round R, "
    "read from the auditor's own archive node, or no_registered_voters=True when the round truly had none (CR9/CR10)"
)
NOT_REGISTERED_UNPROVEN = (
    "a ballot is recorded as no longer registered at round R: give registered_at_round (the auditor's own set) to "
    "audit it; the set recorded in the tally is only the Clerk's word (CR8)"
)


def audit_commit_reveal(
    record: MondayRecord,
    commits: Sequence["SV.Commit"],
    tally: Tally,
    old_format: Sequence["SV.Commit"] = (),
    *,
    reveals: "Optional[Mapping[str, SV.RevealsFor]]" = None,
    reveal_deadline_block: Optional[int] = None,
    registered_at_round: Optional[Iterable[str]] = None,
    no_reveal_deadline: bool = False,
    no_registered_voters: bool = False,
) -> None:
    """Fix pass 6 (F6-A-2): an auditor who holds the Clerk's private record proves the count.

    - every ballot record is for the commitment that counts for its voter on the chain
      (the same window rule as the count), and no counted commitment of a voter on the
      roll is missing from the record;
    - the duplicates in the record are exactly the later commitments inside the window
      of voters on the roll (#6506: the first ballot counts);
    - every record with a line carries the salt that opens its commitment;
    - counting the records again gives the published results, ballot counts and void
      reasons.

    Chain-reader fix pass 2 (#6616): a tally stamped with another ballot format than
    SV.BALLOT_FORMAT is refused (SV.OldBallotFormatError names the old format). A record void as
    VOID_OLD_FORMAT must be an old-format commitment of its voter inside the window (old_format,
    as the block reader read it), of a voter with no marked ballot kept, and (CR2-02/CR2-10) of a voter on
    Monday's roll whose record keeps the line and salt that open exactly that commitment: an Oath or
    any other one-hash write is opened by no reveal, so it never passes.

    CR3-FIX (2): the list audit accepts a tally stamped SV.BALLOT_FORMAT (from the chain) or
    SV.LIST_BALLOT_FORMAT (the list API, internal only); any other stamp - None (built by hand) or the
    old format - is refused (SV.OldBallotFormatError).
    CR3-FIX (5): an old-format record must be void as VOID_OLD_FORMAT (or VOID_NOT_REGISTERED, the only
    earlier reason _judge can give it) and must name the FIRST copy, in the chain's order, of the old
    ballot its line and salt open. reveals, when given (the Clerk's reveal file, or a voter's own
    reveal): the old-format records are recomputed by the count's rule and an omitted one is refused.

    CR5 (review CR4-01): reveals, when given, are also applied to every MARKED commitment kept for a
    voter: when a supplied reveal opens it in time by the count's own rule (SV.pick_reveal with
    reveal_deadline_block - pass the deadline the count used), the record must hold exactly that
    reveal's line and salt. A revealed ballot recorded as not revealed (line None, VOID_NOT_REVEALED,
    say) is refused. WITHOUT reveals the audit cannot detect that relabelling: it checks only the
    records that hold a line, so a complete audit holds the Clerk's reveal file.

    CR6 (review CR5-04, review CR5-03): with reveals, the deadline is the one the tally recorded
    (count_commit_reveal records it; None = none applied); a different one given is refused; for a tally that
    records none (built by hand) the auditor must give it - with neither, SV.SealedVoteError
    (SV.REVEAL_DEADLINE_MISSING), never a false relabel refusal (SV.resolve_reveal_deadline).
    CR6 (review CR5-03, review CR5-03, as the Council audit): when the auditor holds reveals for a voter and none
    opens the counted commitment in time, a record with no line must carry exactly the void reason the count
    gives with pick_reveal's reason (_judge: not revealed / late / mismatch, after the roll, window and
    registration reasons). The auditor then holds that voter's whole candidate list.

    CR7 (review CR6-01, review CR6-05): the registration flag of every record comes from the registered set
    the count recorded (Tally.registered_voters) or from the auditor's own registered_at_round (the hotkeys
    registered at round R, as she reads them; when both are there they must agree on the voters with a
    record), never from the void label being checked: a voter in that set recorded "no longer registered at
    round R" is refused, and a voter outside it recorded with any other reason fails the re-count. A tally
    that records no set (counted before CR7) keeps the old reading WITHOUT reveals; WITH reveals a record void
    as "no longer registered" is refused unless the auditor gives registered_at_round (it cannot be proven).
    CR7 (review CR6-02, review CR6-05): the recorded deadline is inside the record hash (Tally.to_dict). The
    auditor passes the OFFICIAL deadline (the election notice / Monday record) as reveal_deadline_block: a
    record that applied another one is refused.
    CR8 (review CR7-01, review CR7-01): WITH reveals the audit refuses to run without the official deadline
    (reveal_deadline_block, or no_reveal_deadline=True when the election set none) and without the auditor's own
    registered_at_round (OFFICIAL_DEADLINE_MISSING, AUDITOR_REGISTERED_MISSING). With or without reveals, a record
    void as "no longer registered at round R" is refused unless registered_at_round is given
    (NOT_REGISTERED_UNPROVEN). CR8 (review CR7-02): a deadline given without reveals is still compared with the
    recorded one. Runbook: reveals = the Clerk's FULL reveal file (review CR7-06 scope).
    CR7 (review CR6-03): with reveals, a record WITH a line whose voter is in the auditor's reveals and whose
    reveals open the counted commitment in time by none (late, mismatch) is refused: a late reveal is never a
    counted vote. As for the void reasons, the auditor then holds that voter's whole candidate list.
    CR7 (review CR6-07): no_reveal_deadline=True audits with reveals a tally that does not state its deadline
    (counted before CR6) and was counted with none; refused when the tally states a deadline, and with
    reveal_deadline_block (not both).
    CR9 (review CR8-02): WITHOUT registered_at_round the audit does not check registration against the chain. The
    Clerk's recorded set is taken as given, so a voter NOT registered at round R whom the Clerk put in her set and
    counted passes. Only the auditor's own registered_at_round catches it (runbook: always give it; with reveals
    it is required).
    CR9 (review CR8-03): a registered_at_round that is empty (or a used-up generator) while the tally has a vote that
    is not void is refused (AUDITOR_REGISTERED_EMPTY). CR9 (review CR8-07): no_reveal_deadline is exactly True or
    False.
    CR10 (owner decision #6760, STRICT AUDITS; supersedes the CR9 documented limit above): EVERY audit, with or
    without reveals, is given the OFFICIAL registered-voter set of the round as registered_at_round or it refuses
    (AUDITOR_REGISTERED_MISSING; NOT_REGISTERED_UNPROVEN when a record is void as not registered). An empty set is
    refused (AUDITOR_REGISTERED_EMPTY) unless no_registered_voters=True says the round truly had no registered
    voter (exactly True or False; refused together with a non-empty set). Every counted voter (a record with no
    void reason) must be in the set (SV.COUNTED_NOT_REGISTERED) and every record void as "no longer registered"
    must be of a voter absent from it. The set recorded in the tally must equal the auditor's set on the voters
    with a record. The Clerk's recorded set is never used in place of the auditor's.

    Raises SV.SealedVoteError on the first difference."""
    if tally.ballot_mode != BALLOT_MODE_COMMIT_REVEAL:
        raise SV.SealedVoteError("only a tally of commit-reveal ballots can be audited this way")
    if tally.ballot_format != SV.LIST_BALLOT_FORMAT:
        SV.require_ballot_format(tally.ballot_format, "the tally")
    if tally.record_sha256 != record.sha256:
        raise SV.SealedVoteError("the tally is for another Monday record")
    SV.check_no_reveal_deadline_flag(no_reveal_deadline)  # CR9 (review CR8-07)
    SV.check_no_registered_voters_flag(no_registered_voters)  # CR10
    deadline: Optional[int] = None
    if reveals is not None:
        # CR8 (review CR7-01, review CR7-01): an audit with reveals takes the OFFICIAL deadline (or an explicit
        # no_reveal_deadline=True) and the auditor's own registered set. The values recorded in the tally are
        # only what the Clerk applied: the record hash proves they did not change after publication, nothing more.
        if reveal_deadline_block is None and not no_reveal_deadline:
            if not tally.reveal_deadline_recorded:
                raise SV.SealedVoteError(SV.REVEAL_DEADLINE_MISSING)
            raise SV.SealedVoteError(OFFICIAL_DEADLINE_MISSING)
        if registered_at_round is None:
            raise SV.SealedVoteError(AUDITOR_REGISTERED_MISSING)
        deadline = SV.resolve_reveal_deadline(
            reveal_deadline_block, tally.reveal_deadline_recorded, tally.reveal_deadline_block,
            no_reveal_deadline=no_reveal_deadline)
    elif reveal_deadline_block is not None or no_reveal_deadline:
        # CR8 (review CR7-02): an official deadline given is compared with the recorded one even without reveals.
        SV.resolve_reveal_deadline(
            reveal_deadline_block, tally.reveal_deadline_recorded, tally.reveal_deadline_block,
            no_reveal_deadline=no_reveal_deadline)
    if registered_at_round is None and any(ballot.void_reason == VOID_NOT_REGISTERED for ballot in tally.ballots):
        # CR8 (review CR7-01, review CR7-01): a Clerk who leaves a registered voter out of her set voids that voter
        # as not registered and the re-count agrees; only the auditor's own set can show it.
        raise SV.SealedVoteError(NOT_REGISTERED_UNPROVEN)
    # CR10 (an owner ruling STRICT AUDITS): the official registered set is required by every audit (missing, empty without
    # the explicit flag, the flag with voters: refused). One string is one address, never its characters.
    auditor_registered = SV.official_registered_set(
        registered_at_round, no_registered_voters, missing=AUDITOR_REGISTERED_MISSING, empty=AUDITOR_REGISTERED_EMPTY)
    # CR7 (review CR6-01, review CR6-05): the registered set, never read from the label being checked.
    record_voters = {ballot.hotkey for ballot in tally.ballots}
    stored_registered = None if tally.registered_voters is None else set(tally.registered_voters)
    if stored_registered is not None and not stored_registered <= record_voters:
        raise SV.SealedVoteError("the registered set in the record names a voter with no ballot record")
    if stored_registered is not None and stored_registered != {key for key in record_voters
                                                               if key in auditor_registered}:
        raise SV.SealedVoteError(
            "the registered set in the record is not the set registered at round R that the auditor gives"
        )
    # CR10: every counted voter is in the official set (a tally with no recorded set is checked here too).
    SV.check_counted_registered((ballot.hotkey for ballot in tally.ballots if ballot.void_reason is None),
                                auditor_registered)
    known_registered = auditor_registered
    latest, duplicates = _choose_commits(record, commits)
    if tuple(tally.duplicates) != duplicates:
        raise SV.SealedVoteError("the duplicates in the record do not match the chain (the first ballot counts)")
    seen = set()
    observations = []
    old_format = list(old_format)
    recorded_old: dict = {}
    old = {
        (commit.voter, commit.commit_sha256, commit.block)
        for commit in old_format
        if record.window_first_block <= commit.block <= record.window_last_block
    }
    for ballot in tally.ballots:
        # an old-format commitment of a voter with no marked ballot kept (void as VOID_OLD_FORMAT, or
        # earlier in _judge's order, e.g. no longer registered)
        in_old = ballot.hotkey not in latest and (ballot.hotkey, ballot.head, ballot.commit_block) in old
        if ballot.void_reason == VOID_OLD_FORMAT and not in_old:
            raise SV.SealedVoteError(
                "a ballot recorded in the old format is not an old-format commitment of a voter with no marked ballot"
            )
        if in_old:
            # CR2-02/CR2-10: a voter on the roll, never valid, and the reveal kept in the record (its line and
            # salt) opens exactly this old-format commitment; an Oath write is opened by no reveal.
            if ballot.hotkey not in record.roll or ballot.valid or ballot.choices:
                raise SV.SealedVoteError(
                    "a ballot recorded in the old format is not an old-format commitment of a voter on the roll"
                )
            try:
                opens = ballot.salt is not None and ballot.line is not None and SV.commitment(
                    record.sha256, ballot.hotkey, bytes.fromhex(ballot.salt), ballot.line) == ballot.head
            except (ValueError, TypeError, SV.SealedVoteError):
                opens = False
            if not opens:
                raise SV.SealedVoteError(
                    "the reveal kept in a ballot recorded in the old format does not open that commitment (CR2-02): "
                    "an Oath or any other one-hash write is never an old-format ballot"
                )
            if ballot.void_reason not in (VOID_OLD_FORMAT, VOID_NOT_REGISTERED):
                # CR3-FIX (5) (review CR3-08): _judge can give an opened old-format ballot of a voter on the
                # roll inside the window no other reason.
                raise SV.SealedVoteError(
                    "an old-format commitment is recorded under a void reason the count never gives it"
                )
            first = SV.first_old_format_opened_by(
                record.sha256, ballot.hotkey, ballot.salt, ballot.line, old_format,
                record.window_first_block, record.window_last_block,
            )
            if first is None or (first.commit_sha256, first.block) != (ballot.head, ballot.commit_block):
                raise SV.SealedVoteError(
                    "a ballot recorded in the old format names a later copy of that old ballot: the record names "
                    "the first copy in the chain's order (CR3-FIX (5))"
                )
            recorded_old[ballot.hotkey] = (ballot.head, ballot.commit_block)
            commit = SV.Commit(voter=ballot.hotkey, commit_sha256=ballot.head, block=ballot.commit_block)
        else:
            commit = latest.get(ballot.hotkey)
        if commit is None or ballot.head != commit.commit_sha256 or ballot.commit_block != commit.block:
            raise SV.SealedVoteError("a ballot in the record is not the commitment that counts on the chain")
        seen.add(ballot.hotkey)
        registered = ballot.hotkey in known_registered  # CR10: always the auditor's official set
        if registered and ballot.void_reason == VOID_NOT_REGISTERED:
            raise SV.SealedVoteError(
                "a ballot is recorded as no longer registered at round R, but its voter is in the registered "
                "set of the count (CR7: a relabelled void reason)"
            )
        check_reason: Optional[str] = None
        if reveals is not None and not in_old:
            # CR5 (review CR4-01): a reveal that opens the counted commitment (in time, the count's rule)
            # must be the one recorded; a revealed ballot is never recorded as not revealed.
            chosen, pick_reason = SV.pick_reveal(record.sha256, commit, reveals.get(ballot.hotkey), deadline)
            if chosen is not None and (ballot.line != chosen.line or ballot.salt != bytes(chosen.salt).hex()):
                raise SV.SealedVoteError(
                    "a ballot that its voter's reveal opens is not recorded with that reveal's line and salt "
                    "(a revealed ballot recorded as not revealed is refused)"
                )
            if chosen is None and ballot.line is None and ballot.hotkey in reveals:
                check_reason = pick_reason  # CR6: the void reason must be the count's own (below)
            if chosen is None and ballot.line is not None and ballot.hotkey in reveals:
                # CR7 (review CR6-03): the count records a line only from a reveal that opens in time.
                raise SV.SealedVoteError(
                    f"a ballot is recorded with a line, but no reveal of its voter opens it in time ({pick_reason}): "
                    "a late or mismatched reveal is never a counted vote"
                )
        if ballot.line is not None and not in_old:
            try:
                opens = ballot.salt is not None and SV.commitment(
                    record.sha256, ballot.hotkey, bytes.fromhex(ballot.salt), ballot.line) == commit.commit_sha256
            except (ValueError, SV.SealedVoteError):
                opens = False
            if not opens:
                raise SV.SealedVoteError("a ballot's line and salt do not open its commitment")
        opened_line = None if in_old else ballot.line

        def observation(reason: Optional[str]) -> BallotObservation:
            return BallotObservation(
                snapshot=BallotSnapshot(
                    hotkey=ballot.hotkey,
                    commit_block=commit.block,
                    sealed_fields=1,
                    head_fields=1,
                    reveal_round=record.reveal_round,
                    encrypted=bytes.fromhex(commit.commit_sha256),
                    head=commit.commit_sha256,
                ),
                plaintext=opened_line.encode("utf-8") if opened_line is not None else None,
                registered_at_round=registered,
                opened_by="clerk" if opened_line is not None else None,
                cause=None if opened_line is not None else CAUSE_FAILED,
                reveal_reason=reason if opened_line is None else None,
                void_line=ballot.line if in_old else None,
            )

        if check_reason is not None:
            # CR6 (review CR5-03): the count's verdict for this voter with pick_reveal's reason (_judge keeps the
            # roll, window and registration reasons first, as the count does).
            expected = _judge(observation(check_reason), record).void_reason
            if ballot.void_reason != expected:
                raise SV.SealedVoteError(
                    f"a ballot's void reason ({ballot.void_reason!r}) is not the one the count gives for its "
                    f"voter's reveals ({expected!r})"
                )
        observations.append(observation(ballot.void_reason))
    if any(voter in record.roll for voter in set(latest) - seen):
        raise SV.SealedVoteError("a counted commitment of a voter on the roll is missing from the record")
    if reveals is not None:
        SV.check_old_format_omissions(
            record.sha256, record.window_first_block, record.window_last_block, latest, old_format, reveals,
            recorded_old, roll=record.roll,
        )
    again = count(record, observations)
    if again.results != tally.results or (again.ballots_sent, again.ballots_not_opened, again.rerun) != (
        tally.ballots_sent, tally.ballots_not_opened, tally.rerun) or [
            (b.hotkey, b.valid, b.void_reason) for b in again.ballots] != [(b.hotkey, b.valid, b.void_reason) for b in tally.ballots]:
        raise SV.SealedVoteError("counting the record again does not give the published results")


# ----------------------------------------------------------------------------
# From the chain: the block reader feeds the count and the audit (R5-05/R7-04)
# ----------------------------------------------------------------------------


def count_commit_reveal_from_chain(
    chain: ChainBackend,
    record: MondayRecord,
    reveals: "Mapping[str, SV.RevealsFor]",
    registered_at_round: Iterable[str],
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    oath_hashes: Iterable[str] = (),
    anchor: Optional[tuple] = None,
) -> tuple:
    """(Tally, CommitReading): count_commit_reveal on every MARKED ballot of the window (#6616),
    read by the block reader from finalised blocks (read_window_commits), never from the slot.
    Every other write is ignored; an old-format ballot that its voter's own reveal opens is void
    as VOID_OLD_FORMAT. The tally is stamped ballot_format = SV.BALLOT_FORMAT. The reading goes
    into the Clerk's private record with the tally. CR6: anchor (chain.check_anchor) is passed to the
    reader; the deadline is recorded in the tally (count_commit_reveal)."""
    reading = read_window_commits(chain, record, max_blocks=max_blocks, oath_hashes=oath_hashes, anchor=anchor)
    SV.require_ballot_format(reading.ballot_format, "the reading")
    tally = count_commit_reveal(
        record,
        list(reading.commits),
        reveals,
        registered_at_round,
        reveal_deadline_block,
        leaf_secret,
        old_format=reading.old_format,
    )
    # CR7 (review CR6-08): the anchor the window end was tied to is kept with the record (audit_dict).
    return replace(tally, ballot_format=reading.ballot_format, finalised_anchor=reading.anchor), reading


def audit_commit_reveal_from_chain(
    chain: ChainBackend,
    record: MondayRecord,
    tally: Tally,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    oath_hashes: Iterable[str] = (),
    reveals: "Optional[Mapping[str, SV.RevealsFor]]" = None,
    reveal_deadline_block: Optional[int] = None,
    anchor: Optional[tuple] = None,
    registered_at_round: Optional[Iterable[str]] = None,
    no_reveal_deadline: bool = False,
    no_registered_voters: bool = False,
) -> CommitReading:
    """audit_commit_reveal on the commitments an auditor reads herself with the same block
    reader (read_window_commits). Fix pass 2 (#6616): only a tally stamped SV.BALLOT_FORMAT is
    audited; any other - counted from old unmarked ballots, or from a list by hand - is refused
    with SV.OldBallotFormatError, which names the old format. Returns the reading; raises
    SV.SealedVoteError on a difference and chain.BlockReadError when a block cannot be read.
    CR3-FIX (5): reveals (optional) lets the audit see an omitted old-format record.
    CR6: anchor (chain.check_anchor, refused at entry when malformed) for an audit run more than
    chain.MAX_ANCHOR_WALK blocks after the window. CR9 (review CR8-05): with reveals the auditor gives the OFFICIAL
    deadline (reveal_deadline_block, or no_reveal_deadline=True) and her own registered_at_round; the values recorded
    in the tally are only what the Clerk applied (audit_commit_reveal).
    CR7: the anchor the count recorded is tally.finalised_anchor (pass it; it is checked against this node).
    registered_at_round and no_reveal_deadline go to audit_commit_reveal (review CR6-01, review CR6-07).
    CR10 (#6760 STRICT AUDITS): registered_at_round (the OFFICIAL hotkeys registered at round R) is required with or
    without reveals; no_registered_voters=True only with an empty set, for a round with no registered voter. Both go
    to audit_commit_reveal, which refuses without them."""
    anchor = check_anchor(anchor)
    SV.require_ballot_format(tally.ballot_format, "the tally")
    reading = read_window_commits(chain, record, max_blocks=max_blocks, oath_hashes=oath_hashes, anchor=anchor)
    audit_commit_reveal(record, list(reading.commits), tally, old_format=reading.old_format, reveals=reveals,
                        reveal_deadline_block=reveal_deadline_block, registered_at_round=registered_at_round,
                        no_reveal_deadline=no_reveal_deadline, no_registered_voters=no_registered_voters)
    return reading


# ----------------------------------------------------------------------------
# The Council path from the chain (review CR-11, review CR-02): the same reader and marker rule
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class CouncilReading:
    """The Council count from the chain: the Clerk's private OpenedCount, the reading, and the
    old-format ballots (#6616). Never published (OpenedCount.public_counts() and the aggregate
    results are)."""

    counted: "SV.OpenedCount"
    reading: CommitReading
    #: (voter, SV.Commit) of EVERY voter, on the roll or not, whose own reveal opens an old-format
    #: commitment and who sent no marked ballot: never counted. Fix pass 3 (an owner ruling): those on the roll
    #: are ALSO recorded void with SV.VOID_OLD_FORMAT in counted.opened (as the weekly tally does);
    #: those not on the roll are listed here only and get no record on either path (CR2-10; docstring
    #: corrected: it said on-roll voters were not listed here).
    old_format: tuple


def _council_commits(commits: Iterable["SV.Commit"], voter_of: Optional[Callable[[str], Optional[str]]]) -> list:
    """The reader's commits (voter = the signing hotkey) under the Council's voter ids. voter_of
    maps a hotkey to its voter id (the cluster id); a hotkey it maps to None is not a Council
    voter and is left out. None = the hotkey is the voter id. #6659: each keeps its extrinsic index, so
    two ballots of one voter id in one block (two hotkeys of one cluster, say) are ordered by position."""
    out: list = []
    for commit in commits:
        voter = commit.voter if voter_of is None else voter_of(commit.voter)
        if voter:
            out.append(SV.Commit(voter=voter, commit_sha256=commit.commit_sha256, block=commit.block,
                                 extrinsic_index=commit.extrinsic_index))
    return out


def council_count_from_chain(
    chain: ChainBackend,
    scope: str,
    netuid: int,
    reveals: "Mapping[str, SV.RevealsFor]",
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    voter_of: Optional[Callable[[str], Optional[str]]] = None,
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    oath_hashes: Iterable[str] = (),
    anchor: Optional[tuple] = None,
) -> CouncilReading:
    """SV.open_ballots_counted on every MARKED ballot of the Council window, read by the block
    reader from finalised blocks (read_commits, every signer), never from the slot: the same
    rules as the weekly count (the first ballot counts, a later one is a duplicate, every other
    write is ignored). Fix pass 3 (#6622): an old-format ballot that its voter's own reveal opens is
    recorded void with SV.VOID_OLD_FORMAT for a voter on the roll with no marked ballot - the weekly
    rule - and only that ballot is refused. CR3-FIX (1): council.count_election_from_chain (the
    Council election engine) counts through this function; a Council result counted any other way is
    never published (council.ElectionResult.public_dict requires the marked format stamp).
    CR3-FIX (review CR3-10): the voters with a ballot kept are those of counted_commits(...).counted() -
    the weekly rule - so an off-roll voter with a marked ballot is never listed in old_format."""
    roll_list = list(roll)
    # CR6: anchor checked at entry (read_commits) and passed to the reader; the deadline is recorded in
    # counted (SV.OpenedCount.reveal_deadline_block, in private_dict()).
    reading = read_commits(chain, netuid, first_block, last_block, max_blocks=max_blocks, oath_hashes=oath_hashes,
                           anchor=anchor)
    SV.require_ballot_format(reading.ballot_format, "the reading")
    commits = _council_commits(reading.commits, voter_of)
    old_commits = _council_commits(reading.old_format, voter_of)
    counted = SV.open_ballots_counted(
        scope,
        commits,
        reveals,
        roll=roll_list,
        first_block=first_block,
        last_block=last_block,
        reveal_deadline_block=reveal_deadline_block,
        leaf_secret=leaf_secret,
        old_format=old_commits,
    )
    # CR5 (review CR4-05): read from the chain in the marked format - the only stamp public_counts() accepts.
    counted = replace(counted, ballot_format=reading.ballot_format)
    kept = SV.counted_commits(commits, first_block, last_block).counted()
    old = _old_format_opened(scope, first_block, last_block, kept, old_commits, reveals)
    return CouncilReading(
        counted=counted, reading=reading, old_format=tuple((voter, commit) for voter, commit, _reveal in old)
    )


def council_audit_from_chain(
    chain: ChainBackend,
    netuid: int,
    opened: Iterable["SV.OpenedBallot"],
    stored_record: Mapping,
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    voter_of: Optional[Callable[[str], Optional[str]]] = None,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    scope: Optional[str] = None,
    oath_hashes: Iterable[str] = (),
    reveals: "Optional[Mapping[str, SV.RevealsFor]]" = None,
    reveal_deadline_block: Optional[int] = None,
    anchor: Optional[tuple] = None,
    no_reveal_deadline: bool = False,
    registered_at_round: Optional[Iterable[str]] = None,
    no_registered_voters: bool = False,
) -> CommitReading:
    """SV.audit_council_record on the commitments an auditor reads herself with the same block
    reader (read_commits, marked ballots only). Returns the reading; raises SV.SealedVoteError
    on a difference and chain.BlockReadError when a block cannot be read. Fix pass 3 (#6622): the
    auditor's own old-format list goes to the audit, so a record void as SV.VOID_OLD_FORMAT is
    checked by the weekly rule (sealed_vote.audit_opened). CR2-02: scope (the election id) is passed on,
    so the reveal kept in an old-format record is checked; without it such a record is refused.

    CR5 (review CR4-02): scope is REQUIRED (SV.SealedVoteError when absent, before anything is read):
    without it no stored line and salt can be checked against its commitment. CR5 (review CR4-01):
    reveals + reveal_deadline_block go to SV.audit_opened, which refuses a revealed ballot recorded as
    not revealed; without reveals that relabelling cannot be detected.
    CR6: anchor (chain.check_anchor, refused at entry) for an audit run more than chain.MAX_ANCHOR_WALK blocks
    after the window. CR9 (review CR8-01): with reveals the auditor gives the OFFICIAL deadline
    (reveal_deadline_block, or no_reveal_deadline=True); the stored deadline alone is refused (SV.audit_council_record).
    CR7 (review CR6-08): the anchor the count tied the window to is CouncilReading.reading.anchor - the Clerk keeps
    it with her record and an auditor passes it here. CR7 (review CR6-07): no_reveal_deadline goes to
    SV.audit_council_record (a record made before CR6 that applied no deadline).
    CR10 (owner decision #6760, STRICT AUDITS): registered_at_round is REQUIRED: the OFFICIAL set of hotkeys
    registered at the election's round, as the auditor reads them from her own archive node (refused at entry,
    before anything is read, when absent, empty without no_registered_voters=True, or given with that flag). The
    hotkeys go to SV.audit_council_record under the Council's voter ids (voter_of), and the hotkey that SIGNED each
    counted ballot must itself be in the set (_check_council_signers)."""
    SV.require_scope(scope)
    anchor = check_anchor(anchor)
    registered_keys = SV.official_registered_set(registered_at_round, no_registered_voters,
                                                 missing=SV.COUNCIL_REGISTERED_MISSING)
    opened = list(opened)
    reading = read_commits(chain, netuid, first_block, last_block, max_blocks=max_blocks, oath_hashes=oath_hashes,
                           anchor=anchor)
    registered_ids = frozenset(
        voter for voter in (key if voter_of is None else voter_of(key) for key in registered_keys) if voter
    )
    SV.audit_council_record(
        _council_commits(reading.commits, voter_of),
        opened,
        stored_record,
        roll=list(roll),
        first_block=first_block,
        last_block=last_block,
        old_format=_council_commits(reading.old_format, voter_of),
        scope=scope,
        reveals=reveals,
        reveal_deadline_block=reveal_deadline_block,
        no_reveal_deadline=no_reveal_deadline,
        registered_at_round=registered_ids,
        no_registered_voters=not registered_ids,
    )
    _check_council_signers(reading.commits, opened, voter_of, registered_keys)
    return reading


def _check_council_signers(
    commits: Iterable["SV.Commit"],
    opened: Sequence["SV.OpenedBallot"],
    voter_of: Optional[Callable[[str], Optional[str]]],
    registered_keys: frozenset,
) -> None:
    """CR10 (#6760): the hotkey that signed each counted Council ballot (the reader's commit with the same voter id,
    hash and block) is in the official registered set. A ballot with no such commit was already refused by
    SV.audit_council_record (not the commitment that counted)."""
    commits = list(commits)
    for ballot in opened:
        if ballot.void_reason is not None:
            continue
        for commit in commits:
            voter = commit.voter if voter_of is None else voter_of(commit.voter)
            same = (voter, commit.commit_sha256, commit.block) == (ballot.voter, ballot.commit_sha256, ballot.block)
            if same and commit.voter not in registered_keys:
                raise SV.SealedVoteError(SV.COUNTED_NOT_REGISTERED)
