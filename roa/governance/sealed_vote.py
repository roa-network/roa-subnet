"""Commit-reveal ballots and aggregate-only results (owner decisions #6351 E4, #6387 item 2).

Why: a ballot that becomes public after the count can be shown to a buyer, so votes can
be bought. Under commit-reveal the chain holds only a salted hash; the line itself is
revealed privately to the Clerk (the counting service) after the window closes. The
Clerk checks every reveal against its commitment, counts, and publishes ONLY:

- the totals per proposal or candidate,
- how many ballots were sent, valid, void (per reason) and not revealed,
- the Merkle root over the Clerk's private ballot records (so a later audit can prove
  the count without anyone publishing a single ballot).

Nothing in a published result names a voter, a cluster, a line or a choice.

The commitment (all parts length-prefixed by tagged_hash, so no two inputs collide):

    commit = tagged_hash("ballot-commit", scope, voter, salt, line)

scope  = the election or vote id (the Monday record hash for the weekly vote),
voter  = the hotkey (weekly vote) or the cluster id (Council election, one per cluster),
salt   = 32 random bytes the voter keeps until the reveal (without it the few possible
         lines could be tried one by one against the public hash),
line   = the ballot line in its fixed format.

A missing or wrong reveal is the voter's own fault: the ballot is void and does not
count toward any rerun rule (a voter cannot force a rerun by not revealing).

Fix pass 6 (#6416/#6442/#6447; the earlier code-gap series, not the first-ballot fix passes of
#6506-#6566, see the first-ballot CHANGE-LOG6 to CHANGE-LOG8):

- Every valid ballot's private record carries the voter's salt, and a void ballot's record
  carries a Clerk nonce when the Clerk gives a leaf secret (always in production), so the
  published Merkle root is a commitment that nobody can rebuild from public data and a
  guessed set of lines (F6-A-1).
- A voter may have several candidate reveals: the first that opens the commitment in
  time counts, so a junk reveal sent in a voter's name cannot void its ballot (F6-D-1).
- The Clerk signs a receipt for every reveal she receives (receipt_message /
  verify_receipt), so a voter can prove that it revealed in time (F6-D-2).

First ballot (#6506): when a voter commits more than once inside the window, its FIRST
commitment counts (the earliest block; on the same block the ballot at the EARLIER extrinsic
index, #6659 option A; see _first_key). Every later commitment inside the window is ignored and
recorded as a duplicate. One rule for both paths (#6523): the weekly tally keeps its
duplicates in the Clerk's private record (tally.Tally.duplicates) and the Council path in
OpenedCount.duplicates (open_ballots_counted: ready for the Council path, which records
duplicates once council.py calls it - not wired yet, a gate before the first count); both list only voters on the roll
(roll_duplicates), publish only their number (duplicates_ignored, absent when 0) and are
audited against the chain (tally.audit_commit_reveal; audit_duplicates and
audit_council_record, which also check that every opened ballot is the commitment that
counted, R6). The same hash sent again in a later block (an identical ballot re-sent later)
is a later commitment, so it is a duplicate and counted in duplicates_ignored (R6; decided,
#6566). The rule is deterministic: the same commitment (voter, hash, block) read twice is one
commitment, and the order of the input never changes the result. The same ballot sent twice
in the SAME block is one commitment too, not a duplicate (#6604; round 7, R7-03/R7-06; test
fx15): since #6659 a Commit carries its extrinsic index, but the index is not part of its
identity, so the two sends are still one commitment (kept at the earlier index). A ballot
cannot be changed once it is on the chain, so the old safeguard of
voting again until the close is gone. Outside the window nothing changed: with no commitment
inside it, the last commitment outside it is kept and is void (VOID_LATE_COMMIT); commitments
outside the window are never listed as duplicates.

The voter's client (R5-B05): it keeps every salt of the window, refuses to send a second
commitment inside it, and sends the reveals of all its commitments (pick_reveal takes a
list), so a retry that did reach the chain never voids the voter's ballot.

The chain reader (R5-05) - LOCAL-CHAIN PROOF REQUIRED: the rule needs every commitment
inside the window, each with its own block (block history or events), not the slot read
at the close, which holds only the last write. This module counts the list it is given;
that the reader returns every commitment is not shown here and must be proven on the local
chain before the first count under the rule. Round 7 (R7-04): the reader and every auditor
read commitment extrinsics or events from finalised blocks, never storage diffs (an identical
re-send writes the same stored value, so a diff never shows it, and the duplicates would
differ); trial case: the same hash re-sent in a later block is reported once per block, and
whether the chain accepts or refuses an identical re-commit is recorded. The reader method is
published with the audit procedure.

Limit (stated, not fixed; F6-A-4): commit-reveal is not proof against vote selling. A
voter can show a buyer its salt and line, and the buyer can check them against the public
commitment. What commit-reveal stops is a buyer reading every ballot after the count
without the voter's help. Since #6506 a voter under pressure can no longer vote again
before the close to undo a bought or forced ballot: the first ballot counts.

The ballot marker (#6616; chain-reader fix pass 2): a commit-reveal ballot on the chain is a
direct set_commitment with exactly two Sha256 fields and nothing else - first the fixed
BALLOT_MARKER (defined here and only here), then the commit hash (ballot_fields /
ballot_info: the fields the voter's client sends). The counter and every audit count ONLY
commitments that carry the marker. Every other write of the hotkey - an Oath or an Oath
renewal, a head or anchor hash, a sealed timelock field, any other hash - is ignored: it is
never a ballot, never a duplicate and never voids a voter, whether it comes before or after
the ballot. The old format (OLD_BALLOT_FORMAT_TEXT: one Sha256 field, no marker) is refused:
such a ballot is never counted; when the voter's own reveal opens one and the voter sent no
marked ballot, its record is void with VOID_OLD_FORMAT, which names the old format; and a
tally that was not counted in BALLOT_FORMAT is refused by the audit (OldBallotFormatError,
require_ballot_format). One old-format ballot never stops the count of the others.

Caller switch (#6622; chain-reader fix pass 3): the Council path refuses an old-format ballot by the
SAME rule as the weekly count. old_format_opened is shared by both (the weekly count through
tally._old_format_opened); open_ballots_counted(old_format=...) records a voter on the roll whose own
reveal opens an old-format commitment, and who has no commitment kept, as void with VOID_OLD_FORMAT
(that ballot only; every other ballot is counted), exactly as the weekly tally records it; and
audit_opened / audit_duplicates / audit_council_record(old_format=...) accept such a record only when
it is an old-format commitment of that voter inside the window, on the roll, whose kept line and salt
open it (CR2-02, below). With old_format empty (the default) every result is the same as before.

Same-block order (#6659 option A; CR2 fix, CR2-01): inside one block, the ballot at the EARLIER
extrinsic index counts, whatever the commit hashes; identical ballots (the same voter, hash and block)
still count once (#6604). One rule for weekly votes and Council elections (#6523).
Commit.extrinsic_index carries the position from the block reader (tally.read_commits); it is not part
of a Commit's equality. A list built by hand (no index on either commitment) falls back to the lower
commit hash (_first_key). A block where only some of a voter's commitments carry an index, or where two
different commitments claim one index, is refused (SealedVoteError), never ordered by guess.

Old-format records are checked (CR2-02): the private record of a ballot void as VOID_OLD_FORMAT keeps
the line of the reveal that opened it (private, never counted) with its salt, and every audit refuses
such a record unless that line and salt open exactly that old-format commitment. An Oath or any other
one-hash write is opened by no reveal, so it can never be passed off as an old-format ballot; the
reader also lists Oath writes apart (tally.CommitReading.oath_writes) when the caller names the Oath
hashes. One roll treatment for both paths (CR2-10): old_format_opened(roll=...) skips a voter that is
not on the roll, on the weekly and the Council path alike.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional, Sequence, Union

from roa.common.canonical import canonical_json, is_sha256_hex, tagged_hash
from roa.common.errors import RoaError
from roa.common.merkle import merkle_root

COMMIT_TAG = "ballot-commit"
SALT_BYTES = 32
LEAF_NONCE_TAG = "ballot-leaf-nonce"  # fix pass 6 (F6-A-1): the Clerk's nonce for a void ballot's record
RECEIPT_TAG = "roa-reveal-receipt"  # fix pass 6 (F6-D-2): the message the Clerk signs is RECEIPT_TAG + ":" + canonical JSON
RECEIPT_FIELDS = ("scope", "voter", "commit_sha256", "received_block", "clerk_ss58", "key_type", "signature")

VOID_NOT_REVEALED = "not revealed"
VOID_REVEAL_MISMATCH = "the reveal does not match the commitment"
VOID_LATE_COMMIT = "committed outside the window"
VOID_NOT_ON_ROLL = "not on the roll"
VOID_BAD_LINE = "not readable in the ballot format"
VOID_REVEAL_LATE = "revealed after the reveal deadline"

#: an owner ruling: a later commitment of a voter inside the window. Not a ballot: it is ignored and
#: recorded as a duplicate, because the voter's first ballot counts.
DUPLICATE_LATER_BALLOT = "a later ballot inside the window: the first ballot counts"

#: an owner ruling: the fixed marker field every ballot commitment carries, defined here ONLY. A ballot on
#: the chain is a set_commitment with exactly two Sha256 fields and nothing else: this marker
#: first, then the commit hash (ballot_fields). The counter and every audit count only those.
BALLOT_MARKER_TEXT = "roa-ballot-marker-v2"
BALLOT_MARKER = hashlib.sha256(BALLOT_MARKER_TEXT.encode("ascii")).hexdigest()
#: The ballot format the counter accepts, and the old one it refuses (named in every refusal).
BALLOT_FORMAT = "marked-v2"
OLD_BALLOT_FORMAT = "unmarked-v1"
BALLOT_FORMAT_TEXT = (
    BALLOT_FORMAT + ": a set_commitment with two Sha256 fields, first the ballot marker (sha256 of '"
    + BALLOT_MARKER_TEXT + "'), then the commit hash"
)
OLD_BALLOT_FORMAT_TEXT = (
    OLD_BALLOT_FORMAT + ": a set_commitment with one Sha256 field holding the commit hash and no ballot marker "
    "(the format before #6616)"
)
#: CR3-FIX (2) (an owner ruling): the stamp of a tally or Council result counted from a list of Commits handed
#: in by a caller (tally.count_commit_reveal, council.count_approvals) instead of read from the chain.
#: Such a list carries no proof that its ballots were MARKED on the chain, so the result is internal
#: only: the list audit accepts it, but publishing (Tally.public_dict, ElectionResult.public_dict)
#: requires BALLOT_FORMAT, which only the chain path stamps (count_commit_reveal_from_chain,
#: council.count_election_from_chain).
LIST_BALLOT_FORMAT = "list-not-read-from-chain"
#: an owner ruling: the void reason of a ballot sent in the old format (the voter's own reveal opens it and
#: the voter sent no marked ballot). It names the old format; such a ballot is never counted.
VOID_OLD_FORMAT = "sent in the old ballot format " + OLD_BALLOT_FORMAT + " (no ballot marker): not counted"

#: Shorter sensitive values are not scanned for (a real hotkey is a 47-48 character
#: address; a 1-3 character test id would match inside any hash).
MIN_SENSITIVE_CHARS = 8

#: Names that must never appear in a published result (checked by is_aggregate_only). R6 (review
#: R6-13): "duplicates", the private list of later ballots, is named too, so that it can never reach a
#: public document, even with its voter keys stripped; the number duplicates_ignored is allowed.
PRIVATE_NAMES = frozenset(
    {"hotkey", "voter", "cluster", "line", "choices", "salt", "ballots", "candidate_votes_by_voter", "duplicates"}
)


class SealedVoteError(RoaError):
    """A commitment or reveal is not well formed."""


class OldBallotFormatError(SealedVoteError):
    """#6616: refused - ballots, a reading or a tally in the old unmarked format
    (OLD_BALLOT_FORMAT_TEXT). The message names the old format and the format required."""


def ballot_fields(commit_sha256: str) -> list:
    """#6616: the two commitment fields a voter's client sends for one ballot - the ballot marker,
    then the commit hash - in the shape of chain.sha256_field ({"Sha256": "0x" + hex})."""
    if not is_sha256_hex(commit_sha256):
        raise SealedVoteError("a commitment is a SHA-256 hash in lower-case hex")
    if commit_sha256 == BALLOT_MARKER:
        raise SealedVoteError("a commit hash can never be the ballot marker")
    return [{"Sha256": "0x" + BALLOT_MARKER}, {"Sha256": "0x" + commit_sha256}]


def ballot_info(commit_sha256: str) -> dict:
    """#6616: the commitment info of one ballot (what the voter's client puts on the chain)."""
    return {"fields": ballot_fields(commit_sha256)}


def ballot_commit_from_fields(
    sha256: Sequence[str], timelocked: int = 0, failed: int = 0, other: int = 0
) -> Optional[str]:
    """#6616: the commit hash when a commitment's fields are exactly one ballot (the marker first,
    then one commit hash, nothing else), else None. None is never an error: any other write is
    simply not a ballot. sha256: the Sha256 fields in chain order (lower-case hex, no 0x);
    timelocked / failed / other: how many fields of the other kinds the commitment holds."""
    sha256 = tuple(sha256)
    if timelocked or failed or other or len(sha256) != 2:
        return None
    marker, commit = sha256
    if marker != BALLOT_MARKER or commit == BALLOT_MARKER or not is_sha256_hex(commit):
        return None
    return commit


def is_old_format_fields(sha256: Sequence[str], timelocked: int = 0, failed: int = 0, other: int = 0) -> bool:
    """#6616: one Sha256 field and nothing else - the old unmarked ballot shape. An Oath, an Oath
    renewal or a head write has the same shape, so this alone never makes a ballot and never
    voids anyone: only the voter's own reveal shows that such a write was an old-format ballot. CR2-02:
    an Oath write is never an old-format ballot - the reader lists it apart when the Oath hashes are
    named (tally.read_commits(oath_hashes=...)), and every audit refuses an old-format record whose
    kept reveal does not open it."""
    sha256 = tuple(sha256)
    return not (timelocked or failed or other) and len(sha256) == 1 and sha256[0] != BALLOT_MARKER


def require_ballot_format(found: Optional[str], what: str) -> None:
    """#6616: raise OldBallotFormatError unless 'found' is BALLOT_FORMAT. The message names the
    old format, so an operator sees at once why a tally or a reading is refused."""
    if found != BALLOT_FORMAT:
        raise OldBallotFormatError(
            f"refused: {what} was not counted in the ballot format {BALLOT_FORMAT_TEXT} (found: {found!r}). "
            f"Ballots in the old format {OLD_BALLOT_FORMAT_TEXT} are never counted or audited under the "
            "ballot-marker rule (#6616); such a tally is superseded, not re-audited"
        )


def require_scope(scope: Optional[str]) -> str:
    """CR5 (review CR4-02): every Council audit needs the scope (the election id): without it no
    stored line and salt can be checked against its commitment, so a changed approval line would pass.
    Raises SealedVoteError when the scope is absent or empty."""
    if not isinstance(scope, str) or not scope:
        raise SealedVoteError(
            "the Council audit needs the scope (the election id): without it no stored line and salt can be "
            "checked against its commitment"
        )
    return scope


#: CR6 (review CR5-04, review CR5-03): why an audit with reveals refuses to run without a deadline.
REVEAL_DEADLINE_MISSING = (
    "an audit with reveals needs the reveal deadline the count used: pass reveal_deadline_block, or audit a "
    "record that states it (the count records it); without it a late reveal would look on time and an honest "
    "record would be refused as relabelled, so the audit refuses to run instead"
)


def _check_deadline_value(value: Optional[int]) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise SealedVoteError("reveal_deadline_block is a whole number, zero or more")


#: CR9 (review CR8-01): the Council audit with reveals takes the OFFICIAL deadline, as the weekly audit does.
COUNCIL_OFFICIAL_DEADLINE_MISSING = (
    "a Council audit with reveals needs the OFFICIAL reveal deadline (the election notice) as reveal_deadline_block, "
    "or no_reveal_deadline=True when the election set none: the deadline stored in the Council record is only what "
    "the Clerk applied (CR9)"
)


def check_no_reveal_deadline_flag(value: object) -> None:
    """CR9 (review CR8-07): no_reveal_deadline is exactly True or False; any other value (the text "False", 1,
    None) is refused, never read by truthiness."""
    if not isinstance(value, bool):
        raise SealedVoteError("no_reveal_deadline is exactly True or False")


#: CR10 (owner decision an owner ruling, STRICT AUDITS): "every vote-count audit (weekly + Council) must be given the
#: official registered-voter set of the round (registered_at_round) or it refuses".
REGISTERED_SET_MISSING = (
    "every vote-count audit needs the auditor's own registered_at_round: the OFFICIAL set of voters registered at "
    "the round, read from her own archive node (#6760 strict audits, CR10)"
)
COUNCIL_REGISTERED_MISSING = (
    "the Council audit needs the auditor's own registered_at_round: the OFFICIAL set of voters registered at the "
    "election's round, read from her own archive node (#6760 strict audits, CR10)"
)
REGISTERED_SET_EMPTY = (
    "registered_at_round is empty (an empty set or a used-up generator?): give the voters registered at the round, "
    "or no_registered_voters=True when the round truly had none (CR10)"
)
REGISTERED_SET_AND_FLAG = (
    "no_registered_voters=True is only for a round with no registered voter: give it with an empty "
    "registered_at_round, never with a list of voters (CR10)"
)
COUNTED_NOT_REGISTERED = (
    "a counted vote's voter is not in the official registered set of the round (registered_at_round): a voter not "
    "registered at the round is never counted (#6760, CR10)"
)


def check_no_registered_voters_flag(value: object) -> None:
    """CR10: no_registered_voters is exactly True or False (never read by truthiness)."""
    if value is not True and value is not False:
        raise SealedVoteError("no_registered_voters is exactly True or False")


def official_registered_set(registered_at_round: Optional[Iterable[str]], no_registered_voters: bool = False, *,
                            missing: str = REGISTERED_SET_MISSING, empty: str = REGISTERED_SET_EMPTY) -> frozenset:
    """CR10 (#6760 STRICT AUDITS): the official registered-voter set an audit is given, materialised once.

    Refused: no set at all (missing); bytes; an entry that is not non-empty text; an empty set (or a used-up
    generator) unless no_registered_voters=True says the round truly had no registered voter (empty); and
    no_registered_voters=True together with a non-empty set. One string is one voter, never its characters."""
    check_no_registered_voters_flag(no_registered_voters)
    if registered_at_round is None:
        raise SealedVoteError(missing)
    if isinstance(registered_at_round, (bytes, bytearray)):
        raise SealedVoteError("registered_at_round is a collection of voter ids, not bytes")
    if isinstance(registered_at_round, str):
        registered_at_round = (registered_at_round,)  # one voter, never its characters
    voters = frozenset(registered_at_round)
    if any(not isinstance(voter, str) or not voter for voter in voters):
        raise SealedVoteError("a voter in registered_at_round is non-empty text")
    if not voters and not no_registered_voters:
        raise SealedVoteError(empty)
    if voters and no_registered_voters:
        raise SealedVoteError(REGISTERED_SET_AND_FLAG)
    return voters


def check_counted_registered(counted_voters: Iterable[str], registered: frozenset) -> None:
    """CR10: every voter whose vote is counted is in the official registered set of the round."""
    if any(voter not in registered for voter in counted_voters):
        raise SealedVoteError(COUNTED_NOT_REGISTERED)


def resolve_reveal_deadline(given: Optional[int], recorded_present: bool, recorded: Optional[int],
                            no_reveal_deadline: bool = False) -> Optional[int]:
    """CR6 (review CR5-04, review CR5-03): the reveal deadline an audit with reveals applies - the SAME one the
    count used. When the record states it (recorded_present: the count recorded its deadline, None meaning
    the count applied none), that one is used; a different deadline given by the auditor is refused. When the
    record does not state it, the auditor must give it; with neither, SealedVoteError (REVEAL_DEADLINE_MISSING),
    never a false 'relabelled' refusal of an honest record.

    CR7 (review CR6-07): no_reveal_deadline=True says the count applied NO deadline, for a record that does not
    state it (made before CR6): None is then applied. Refused together with a deadline, and refused when the
    record states a deadline. CR7 (review CR6-02): the auditor should always give the OFFICIAL deadline (the
    election notice): a record that applied another one is refused; the recorded value alone is only what the
    Clerk applied. CR9 (review CR8-07): no_reveal_deadline is exactly True or False.
    """
    check_no_reveal_deadline_flag(no_reveal_deadline)
    _check_deadline_value(given)
    if no_reveal_deadline and given is not None:
        raise SealedVoteError("give the count's reveal deadline or no_reveal_deadline=True, not both")
    if recorded_present:
        _check_deadline_value(recorded)
        if no_reveal_deadline and recorded is not None:
            raise SealedVoteError(
                f"no_reveal_deadline=True, but the count recorded the reveal deadline {recorded}: the audit applies it"
            )
        if given is not None and given != recorded:
            raise SealedVoteError(
                f"the reveal deadline given ({given}) is not the one the count recorded ({recorded}): the audit applies "
                "the count's own deadline"
            )
        return recorded
    if no_reveal_deadline:
        return None
    if given is None:
        raise SealedVoteError(REVEAL_DEADLINE_MISSING)
    return given


def new_salt() -> bytes:
    return secrets.token_bytes(SALT_BYTES)


def _text(value: str, name: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise SealedVoteError(f"{name} must be non-empty text")
    return value.encode("utf-8")


def commitment(scope: str, voter: str, salt: bytes, line: str) -> str:
    """The salted hash a voter puts on the chain (lower-case hex)."""
    if not isinstance(salt, (bytes, bytearray)) or len(salt) != SALT_BYTES:
        raise SealedVoteError("the salt must be exactly 32 bytes")
    return tagged_hash(COMMIT_TAG, _text(scope, "scope"), _text(voter, "voter"), bytes(salt), _text(line, "line")).hex()


@dataclass(frozen=True)
class Commit:
    voter: str
    commit_sha256: str
    block: int
    #: an owner ruling option A: the extrinsic index of the commitment inside its block, as the block reader
    #: read it (tally.read_commits). It orders a voter's commitments inside one block (_first_key) and
    #: is NOT part of equality or the hash: the same ballot (voter, hash, block) sent twice in one block
    #: is ONE commitment (an owner ruling, test fx15). None for a list built by hand (the fake chain's old
    #: callers, tests, stored records).
    extrinsic_index: Optional[int] = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if not is_sha256_hex(self.commit_sha256):
            raise SealedVoteError("a commitment is a SHA-256 hash in lower-case hex")
        if isinstance(self.block, bool) or not isinstance(self.block, int) or self.block < 0:
            raise SealedVoteError("a commitment's block is a whole number, zero or more")
        index = self.extrinsic_index
        if index is not None and (isinstance(index, bool) or not isinstance(index, int) or index < 0):
            raise SealedVoteError("a commitment's extrinsic index is a whole number, zero or more, or None")


@dataclass(frozen=True)
class Reveal:
    """Sent privately to the Clerk after the window. Never published."""

    voter: str
    salt: bytes
    line: str
    #: The block (or Clerk receipt block) at which the reveal reached the Clerk. Checked
    #: against the reveal deadline when one is set; None = unknown, late under a deadline.
    received_block: Optional[int] = None

    def __post_init__(self) -> None:
        # Fix pass 6 (F6-D-5): a received block is a whole number, zero or more (never a bool).
        block = self.received_block
        if block is not None and (isinstance(block, bool) or not isinstance(block, int) or block < 0):
            raise SealedVoteError("a reveal's received block is a whole number, zero or more, or None")


def _first_key(commit: Commit) -> tuple:
    """#6506/#6659: the chain's order of one voter's commitments. The earlier block comes first; on the
    same block the EARLIER extrinsic index comes first (#6659 option A: the ballot sent first in the
    block counts, whatever the commit hashes). When neither commitment carries its extrinsic index (a
    list built by hand: the fake chain's old callers, tests, stored records), the lower commit hash
    comes first - a FALLBACK that is order-free and deterministic; a reading from the chain always
    carries the index (tally.read_commits). _check_positions refuses a block where only some
    commitments carry an index, so the fallback never mixes with the index."""
    index = -1 if commit.extrinsic_index is None else commit.extrinsic_index
    return (commit.block, index, commit.commit_sha256)


def _better(new: Commit, current: Optional[Commit]) -> bool:
    """The later commitment in the chain's order (_first_key) wins: the later block; on the same block
    the later extrinsic index (#6659; with no index on either, the higher commit hash).

    Since #6506 used only OUTSIDE the window: with no commitment inside it, the last
    commitment outside it is the one kept (and it is void)."""
    if current is None:
        return True
    return _first_key(new) > _first_key(current)


def _earlier_index(new: Commit, current: Commit) -> bool:
    """For two EQUAL commitments (the same voter, hash and block): True when 'new' names an earlier
    extrinsic position than 'current' (a known index beats none)."""
    if new.extrinsic_index is None:
        return False
    return current.extrinsic_index is None or new.extrinsic_index < current.extrinsic_index


def _one_per_commitment(commits: Iterable[Commit]) -> list:
    """#6604/#6659: equal commitments (the same voter, hash and block: a re-read, or the same ballot
    sent twice in one block) are ONE commitment; the copy kept carries the earliest extrinsic index
    known, so the order of the input never matters."""
    kept: dict = {}
    for commit in commits:
        current = kept.get(commit)
        if current is None or _earlier_index(commit, current):
            kept[commit] = commit
    return list(kept.values())


def _check_positions(items: Sequence[Commit]) -> None:
    """#6659: the distinct commitments of ONE voter (after _one_per_commitment). Inside one block,
    either every commitment carries its extrinsic index or none does (then the hash fallback of
    _first_key orders them), and no two different commitments claim the same index. Anything else
    cannot be put in the chain's order: refused (SealedVoteError), never ordered by guess."""
    by_block: dict = {}
    for commit in items:
        by_block.setdefault(commit.block, []).append(commit)
    for block, group in by_block.items():
        if len(group) < 2:
            continue
        known = [commit.extrinsic_index for commit in group if commit.extrinsic_index is not None]
        if known and len(known) != len(group):
            raise SealedVoteError(
                f"block {block}: some commitments of one voter carry their extrinsic index and some do not, so "
                "their order inside the block cannot be read (#6659)"
            )
        if len(set(known)) != len(known):
            raise SealedVoteError(f"block {block}: two different commitments of one voter at one extrinsic index")


@dataclass(frozen=True)
class CountedCommits:
    """#6506: which commitment counts for each voter, and the duplicates that were ignored."""

    #: voter -> its FIRST commitment inside the window (the one that counts).
    inside: dict
    #: voter -> its LAST commitment outside the window, only for a voter with none inside
    #: (kept so that it can be listed as void; unchanged by an owner ruling).
    outside: dict
    #: Every later commitment inside the window of a voter whose first one counts, in
    #: (voter, block, commit hash) order. Never counted; recorded as duplicates.
    duplicates: tuple

    def counted(self) -> dict:
        """voter -> the commitment kept for it (inside first, else the last outside)."""
        return {**self.outside, **self.inside}


def counted_commits(commits: Iterable[Commit], first_block: int, last_block: int) -> CountedCommits:
    """#6506: the first commitment inside the window counts for each voter (same block: the EARLIER
    extrinsic index, #6659 option A; with no index on either, the lower commit hash - see _first_key).
    Every later one inside the window is a duplicate: ignored and recorded. With no commitment inside
    the window, the last one outside it (in the same order) is kept (void as outside the window; never
    a duplicate). The same commitment (voter, hash, block) read twice is one commitment; the same hash
    re-sent in a later block is a later commitment, so a duplicate (decided, #6566). An identical ballot
    sent twice in the SAME block is one commitment, not a duplicate (#6604; round 7, R7-03/R7-06; test
    fx15): the extrinsic index is not part of a Commit's equality, and the copy kept carries the earlier
    index. The duplicates are listed in (voter, block, commit hash) order. The input order never
    matters. Raises SealedVoteError when one voter's commitments in one block cannot be put in the
    chain's order (_check_positions)."""
    inside_all: dict = {}
    outside_all: dict = {}
    for commit in _one_per_commitment(commits):
        if first_block <= commit.block <= last_block:
            inside_all.setdefault(commit.voter, []).append(commit)
        else:
            outside_all.setdefault(commit.voter, []).append(commit)
    inside: dict = {}
    duplicates: list = []
    for voter, items in inside_all.items():
        _check_positions(items)
        ordered = sorted(items, key=_first_key)
        inside[voter] = ordered[0]
        duplicates.extend(ordered[1:])
    duplicates.sort(key=lambda commit: (commit.voter, commit.block, commit.commit_sha256))
    outside: dict = {}
    for voter, items in outside_all.items():
        if voter in inside:
            continue
        _check_positions(items)
        for commit in items:
            if _better(commit, outside.get(voter)):
                outside[voter] = commit
    return CountedCommits(inside=inside, outside=outside, duplicates=tuple(duplicates))


def roll_duplicates(kept: CountedCommits, roll: Iterable[str]) -> tuple:
    """#6506 (R5-08): the duplicates that are recorded - the later commitments inside the window
    of voters on the roll, in (voter, block, commit hash) order. A key that is not on the roll
    is not a voter's ballot, so its extra commitments are not listed. Shared by the weekly
    tally (tally._choose_commits) and the Council path (open_ballots_counted), so both record,
    publish and audit the same duplicates."""
    roll_set = set(roll)
    return tuple(commit for commit in kept.duplicates if commit.voter in roll_set)


def reveal_in_time(reveal: Optional[Reveal], deadline_block: Optional[int]) -> bool:
    if reveal is None or deadline_block is None:
        return True
    return reveal.received_block is not None and reveal.received_block <= deadline_block


def verify_reveal(scope: str, commit: Commit, reveal: Optional[Reveal]) -> Optional[str]:
    """None when the reveal opens the commitment, else the void reason."""
    if reveal is None:
        return VOID_NOT_REVEALED
    if reveal.voter != commit.voter:
        return VOID_REVEAL_MISMATCH
    try:
        expected = commitment(scope, reveal.voter, reveal.salt, reveal.line)
    except SealedVoteError:
        return VOID_REVEAL_MISMATCH
    return None if expected == commit.commit_sha256 else VOID_REVEAL_MISMATCH


RevealsFor = Union[Reveal, Sequence[Reveal], None]


def candidate_reveals(value: RevealsFor) -> tuple:
    """A voter's candidate reveals: one Reveal, a list of them, or none (fix pass 6, F6-D-1)."""
    if value is None:
        return ()
    if isinstance(value, Reveal):
        return (value,)
    if isinstance(value, (list, tuple)) and all(isinstance(item, Reveal) for item in value):
        return tuple(value)
    raise SealedVoteError("a voter's reveals are one Reveal or a list of Reveals")


def pick_reveal(scope: str, commit: Commit, value: RevealsFor,
                deadline_block: Optional[int] = None) -> tuple[Optional[Reveal], Optional[str]]:
    """Fix pass 6 (F6-D-1): (the reveal that counts, None) or (None, the void reason).

    The first candidate that opens the commitment in time counts, so a junk reveal sent in
    a voter's name can no longer void that voter's ballot. With no candidate the ballot is
    not revealed; when every candidate came after the deadline, or the one that opens the
    commitment came late, it is late; otherwise the reveal does not match. With one
    candidate this is exactly the rule before fix pass 6."""
    candidates = candidate_reveals(value)
    if not candidates:
        return None, VOID_NOT_REVEALED
    opens_late = False
    for reveal in candidates:
        opens = verify_reveal(scope, commit, reveal) is None
        if opens and reveal_in_time(reveal, deadline_block):
            return reveal, None
        opens_late = opens_late or opens
    if opens_late or not any(reveal_in_time(reveal, deadline_block) for reveal in candidates):
        return None, VOID_REVEAL_LATE
    return None, VOID_REVEAL_MISMATCH


def leaf_nonce(leaf_secret: bytes, scope: str, voter: str) -> str:
    """Fix pass 6 (F6-A-1): the Clerk's private nonce for one void ballot's record (hex).

    leaf_secret is a secret the Clerk keeps with her audit record; the nonce makes the
    record's leaf impossible to rebuild from public data (a void ballot has no salt)."""
    if not isinstance(leaf_secret, (bytes, bytearray)) or len(leaf_secret) < SALT_BYTES:
        raise SealedVoteError("the Clerk's leaf secret must be at least 32 bytes")
    return tagged_hash(LEAF_NONCE_TAG, bytes(leaf_secret), _text(scope, "scope"), _text(voter, "voter")).hex()


def record_secret(reveal: Optional[Reveal], leaf_secret: Optional[bytes], scope: str, voter: str) -> Optional[str]:
    """The secret kept in a private ballot record: the voter's salt (hex) when its reveal
    opened the commitment, else the Clerk's nonce when she gave a leaf secret, else None."""
    if reveal is not None:
        return bytes(reveal.salt).hex()
    if leaf_secret is not None:
        return leaf_nonce(leaf_secret, scope, voter)
    return None


@dataclass(frozen=True)
class OpenedBallot:
    """The Clerk's private record of one ballot."""

    voter: str
    commit_sha256: str
    block: int
    line: Optional[str]
    void_reason: Optional[str]
    #: Fix pass 6 (F6-A-1): the private secret in this record (the voter's salt in hex, or
    #: the Clerk's nonce for a void ballot). Never published; it blinds the leaf.
    salt: Optional[str] = None

    @property
    def valid(self) -> bool:
        return self.void_reason is None

    def leaf(self) -> bytes:
        body = {"voter": self.voter, "commit_sha256": self.commit_sha256, "block": self.block,
                "line": self.line, "void_reason": self.void_reason}
        if self.salt is not None:
            body["salt"] = self.salt
        return canonical_json(body)


@dataclass(frozen=True)
class OpenedCount:
    """#6506 (R5-08): the Council path's private result - the opened ballots and the duplicates
    of voters on the roll (the first ballot counts; a later one inside the window is ignored and
    recorded, exactly as in the weekly tally). Kept by the Clerk; only public_counts() is
    published."""

    opened: tuple
    #: The later commitments inside the window of voters on the roll (roll_duplicates).
    duplicates: tuple
    #: voter -> the commitment that counts (its first inside the window).
    counted: dict
    #: CR5 (review CR4-05): BALLOT_FORMAT when counted from the chain (tally.council_count_from_chain);
    #: LIST_BALLOT_FORMAT from open_ballots_counted (a list handed in: internal only); None by hand.
    ballot_format: Optional[str] = None
    #: CR6 (review CR5-04, review CR5-03): the reveal deadline the count applied (None = none), recorded by
    #: open_ballots_counted (reveal_deadline_recorded) and kept in private_dict(), so an auditor applies the
    #: same one (resolve_reveal_deadline). A count built by hand records nothing.
    reveal_deadline_block: Optional[int] = None
    reveal_deadline_recorded: bool = False

    def duplicate_records(self) -> list:
        """The private duplicate records, as tally.DuplicateBallot.to_dict() (with "voter" for
        "hotkey"). They name the voter: never published."""
        return [
            {
                "voter": commit.voter,
                "commit_block": commit.block,
                "commit_sha256": commit.commit_sha256,
                "counted_block": self.counted[commit.voter].block,
                "counted_sha256": self.counted[commit.voter].commit_sha256,
                "reason": DUPLICATE_LATER_BALLOT,
            }
            for commit in self.duplicates
        ]

    def private_dict(self) -> dict:
        """The Clerk's private record of the Council count: the root over the opened ballots,
        the void counts and, only when there is one, the duplicates. Never published."""
        document = {"ballots_root": ballots_root(self.opened), "void_counts": void_counts(self.opened)}
        if self.duplicates:
            document["duplicates"] = self.duplicate_records()
        if self.reveal_deadline_recorded:
            # CR6: the deadline the count applied (null = none), so the audit uses the same one.
            document["reveal_deadline_block"] = self.reveal_deadline_block
        return document

    def public_counts(self) -> dict:
        """What a Council result publishes about duplicates: their number only, and only when
        there is one (absent when 0, as in tally.Tally.public_dict).

        CR5 (review CR4-05): refused (OldBallotFormatError) unless the count was read from the chain
        in the marked format (ballot_format == BALLOT_FORMAT), as Tally.public_dict and
        ElectionResult.public_dict are."""
        require_ballot_format(self.ballot_format, "the Council duplicate count to publish")
        return {"duplicates_ignored": len(self.duplicates)} if self.duplicates else {}


def _open(
    scope: str,
    kept: CountedCommits,
    reveals: Mapping[str, RevealsFor],
    roll_set: set,
    reveal_deadline_block: Optional[int],
    leaf_secret: Optional[bytes],
) -> list:
    """The opened ballots for the commitments kept (the body of open_ballots before R5-08)."""
    latest: dict[str, Commit] = kept.inside  # name kept from before an owner ruling: the FIRST inside the window
    late: dict[str, Commit] = kept.outside
    opened: list[OpenedBallot] = []
    for voter in sorted(set(latest) | set(late)):
        commit = latest.get(voter) or late[voter]
        chosen: Optional[Reveal] = None
        if voter not in latest:
            reason: Optional[str] = VOID_LATE_COMMIT
        elif voter not in roll_set:
            reason = VOID_NOT_ON_ROLL
        else:
            chosen, reason = pick_reveal(scope, commit, reveals.get(voter), reveal_deadline_block)
        line = chosen.line if chosen is not None else None
        opened.append(OpenedBallot(voter, commit.commit_sha256, commit.block, line, reason,
                                   record_secret(chosen, leaf_secret, scope, voter)))
    return opened


def old_format_opened(
    scope: str,
    first_block: int,
    last_block: int,
    counted: Iterable[str],
    old_format: Iterable[Commit],
    reveals: Mapping[str, RevealsFor],
    roll: Optional[Iterable[str]] = None,
) -> list:
    """#6616/#6622 (caller switch, fix pass 3): (voter, old-format commitment, reveal) for every
    voter with no commitment kept ('counted': the voters of counted_commits(...).counted()) whose
    own reveal opens one of its old-format commitments inside the window (the first, in the chain's
    order: _first_key, #6659). One rule for both paths: the weekly count (tally._old_format_opened)
    and the Council path (open_ballots_counted) both call it. Any other one-hash write (an Oath, an
    Oath renewal, a head) is opened by no reveal and is ignored: it never voids a voter.

    CR2-10: roll, when given - a voter not on the roll is skipped, so both paths treat an off-roll
    voter the same way (no record). The weekly count and the Council path both pass their roll."""
    counted_set = set(counted)
    roll_set = None if roll is None else set(roll)
    by_voter: dict = {}
    for commit in _one_per_commitment(old_format):
        if not first_block <= commit.block <= last_block or commit.voter in counted_set:
            continue
        if roll_set is not None and commit.voter not in roll_set:
            continue
        by_voter.setdefault(commit.voter, []).append(commit)
    out: list = []
    for voter in sorted(by_voter):
        items = by_voter[voter]
        _check_positions(items)
        for commit in sorted(items, key=_first_key):
            reveal = next(
                (candidate for candidate in candidate_reveals(reveals.get(voter))
                 if verify_reveal(scope, commit, candidate) is None),
                None,
            )
            if reveal is not None:
                out.append((voter, commit, reveal))
                break
    return out


def first_old_format_opened_by(
    scope: Optional[str],
    voter: str,
    salt_hex: Optional[str],
    line: Optional[str],
    old_format: Iterable[Commit],
    first_block: int,
    last_block: int,
) -> Optional[Commit]:
    """CR3-FIX (5): the FIRST old-format commitment of 'voter' inside the window, in the chain's order
    (_first_key, #6659), that a private record's line and salt open. The same old ballot sent again
    (the same hash in a later block, or later in the same block) is opened by the same reveal; the
    count keeps the first copy (old_format_opened), so an audit pins the record to exactly that one.
    None when no copy is opened."""
    if scope is None or line is None or salt_hex is None:
        return None
    items = [commit for commit in _one_per_commitment(old_format)
             if commit.voter == voter and first_block <= commit.block <= last_block]
    _check_positions(items)
    for commit in sorted(items, key=_first_key):
        if _record_opens(scope, voter, commit.commit_sha256, salt_hex, line):
            return commit
    return None


def check_old_format_omissions(
    scope: str,
    first_block: int,
    last_block: int,
    counted: Iterable[str],
    old_format: Iterable[Commit],
    reveals: Mapping[str, RevealsFor],
    recorded: Mapping[str, tuple],
    roll: Optional[Iterable[str]] = None,
) -> None:
    """CR3-FIX (5): an audit that holds reveals (the Clerk's reveal file, or one voter's own reveal)
    recomputes the old-format void records (old_format_opened, the count's own rule) and, for every
    voter whose reveal it holds, requires the record to hold exactly that one: an old-format ballot
    opened by its voter's reveal and left out of the record is an OMISSION and is refused, and so is
    a record the reveal does not give. recorded: voter -> (commit hash, block) of its old-format
    record. Raises SealedVoteError."""
    expected = {
        voter: (commit.commit_sha256, commit.block)
        for voter, commit, _reveal in old_format_opened(
            scope, first_block, last_block, counted, old_format, reveals, roll=roll
        )
    }
    for voter in sorted(reveals):
        if expected.get(voter) != recorded.get(voter):
            if voter in expected and voter not in recorded:
                raise SealedVoteError(
                    "an old-format ballot that its voter's own reveal opens is missing from the record "
                    "(omission; #6622: it is recorded void as the old format)"
                )
            raise SealedVoteError(
                "an old-format record is not the one the voter's own reveal gives (the first copy it opens)"
            )


def open_ballots_counted(
    scope: str,
    commits: Iterable[Commit],
    reveals: Mapping[str, RevealsFor],
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
    old_format: Iterable[Commit] = (),
) -> OpenedCount:
    """#6506 (R5-08): open_ballots with the duplicates recorded, for the Council path. The
    opened ballots are exactly those of open_ballots; the duplicates are those of voters on the
    roll (roll_duplicates), as in the weekly tally.

    Caller switch (#6622, fix pass 3): old_format = the old one-hash writes the block reader read in
    the window (tally.CommitReading.old_format, under the Council's voter ids). A voter on the roll
    with no commitment kept whose own reveal opens one of them (old_format_opened) is recorded void
    with VOID_OLD_FORMAT, as the weekly tally records it; that ballot only is refused. CR2-02: the
    record keeps the line of that reveal (private, never counted) and its salt, so an audit can check
    that the reveal opens exactly that commitment. A voter not on the roll is ignored (CR2-10: the
    same roll rule, old_format_opened(roll=...), on both paths). Empty old_format (the default): the
    result is as before."""
    _check_deadline_value(reveal_deadline_block)
    roll_list = list(roll)
    roll_set = set(roll_list)
    kept = counted_commits(commits, first_block, last_block)
    opened = _open(scope, kept, reveals, roll_set, reveal_deadline_block, leaf_secret)
    for voter, commit, reveal in old_format_opened(scope, first_block, last_block, kept.counted(), old_format, reveals,
                                                   roll=roll_list):
        opened.append(OpenedBallot(voter, commit.commit_sha256, commit.block, reveal.line, VOID_OLD_FORMAT,
                                   record_secret(reveal, leaf_secret, scope, voter)))
    opened.sort(key=lambda ballot: ballot.voter)  # one record per voter: the order of open_ballots
    return OpenedCount(opened=tuple(opened), duplicates=roll_duplicates(kept, roll_list), counted=dict(kept.inside),
                       ballot_format=LIST_BALLOT_FORMAT,  # CR5: a list handed in; the chain path re-stamps it
                       reveal_deadline_block=reveal_deadline_block, reveal_deadline_recorded=True)  # CR6


def duplicates_from_records(records: Iterable[Mapping]) -> tuple:
    """R6 (review R6-B3): the duplicates of a stored private record (OpenedCount.private_dict()
    ["duplicates"]; "hotkey" is read when "voter" is absent) as Commits, in the stored order, so
    that the Council audit runs from the stored record. Raises SealedVoteError on a malformed
    record."""
    out = []
    for record in records:
        if not isinstance(record, Mapping):
            raise SealedVoteError("a stored duplicate is a mapping")
        voter = record.get("voter", record.get("hotkey"))
        if not isinstance(voter, str) or not voter or not isinstance(record.get("commit_sha256"), str):
            raise SealedVoteError("a stored duplicate names its voter and its commitment")
        out.append(Commit(voter, record["commit_sha256"], record.get("commit_block")))
    return tuple(out)


def _record_opens(scope: Optional[str], voter: str, commit_sha256: str, salt_hex: Optional[str],
                  line: Optional[str]) -> bool:
    """CR2-02: True when a private record's line and salt (hex) open its commitment for the scope."""
    if scope is None or line is None or salt_hex is None:
        return False
    try:
        return commitment(scope, voter, bytes.fromhex(salt_hex), line) == commit_sha256
    except (ValueError, TypeError, SealedVoteError):
        return False


def audit_opened(
    commits: Iterable[Commit],
    opened: Iterable[OpenedBallot],
    *,
    first_block: int,
    last_block: int,
    old_format: Iterable[Commit] = (),
    roll: Optional[Iterable[str]] = None,
    scope: Optional[str] = None,
    reveals: Optional[Mapping[str, RevealsFor]] = None,
    reveal_deadline_block: Optional[int] = None,
    no_reveal_deadline: bool = False,
    registered_at_round: Optional[Iterable[str]] = None,
    no_registered_voters: bool = False,
) -> None:
    """R6 (review R6-10): every opened ballot is the commitment that counted for its voter (its
    commit hash and block equal counted_commits(...).counted()[voter]), no voter is opened twice,
    and no voter with a counted commitment is missing. Without this check a record could open a
    later commitment and still list the right duplicates, and the duplicate audit alone would pass.

    Caller switch (#6622, fix pass 3): a record void with VOID_OLD_FORMAT is accepted only when it is
    an old-format commitment of its voter inside the window (old_format, as the auditor's own block
    reader read it), of a voter with no commitment kept, on the roll (when roll is given); and an
    old-format commitment of such a voter is never recorded with another reason.
    CR2-02: such a record must also hold the line and salt of the voter's reveal, and they must open
    exactly that old-format commitment for 'scope' (the election id); without scope an old-format
    record is refused. So no Oath, Oath renewal or other one-hash write can be passed off as an
    old-format ballot: no reveal opens it. When scope is given, every other record that holds a line
    must open its commitment too. Raises SealedVoteError on a difference.

    CR3-FIX (5): an old-format record must name the FIRST copy (in the chain's order) of the old
    ballot its kept line and salt open (first_old_format_opened_by), never a later copy of the same
    hash. reveals, when given (with scope): the old-format records are recomputed from them and an
    old-format ballot left out of the record (an omission) is refused (check_old_format_omissions).
    Without reveals an omission cannot be seen: the auditor holds no reveal of a voter who was left out.

    CR5 (review CR4-02): scope is REQUIRED (require_scope): every record that holds a line must open
    its commitment for it. CR5 (review CR4-01): reveals, when given, are applied to every counted
    marked commitment inside the window of a voter on the roll: when a supplied reveal opens it in time
    (pick_reveal with reveal_deadline_block - pass the deadline the count used), the record must hold
    exactly that reveal's line and salt and be valid; a revealed ballot recorded as not revealed is
    refused. WITHOUT reveals this relabelling CANNOT be detected (a record with no line is not checked
    against anything), so a complete audit holds the Clerk's reveal file. CR5 (review CR4-04): an audit
    with reveals needs the roll (without it off-roll voters would be expected and reported as omitted).

    CR6 (review CR5-04, review CR5-03): an audit with reveals needs the count's deadline: reveal_deadline_block,
    or no_reveal_deadline=True when the count's record states that it applied none (audit_council_record
    resolves it from the stored record, resolve_reveal_deadline). With neither: SealedVoteError
    (REVEAL_DEADLINE_MISSING), never a false relabel refusal.
    CR6 (review CR5-03, review CR5-03, one rule with the weekly audit): when the auditor holds reveals for a
    voter and none opens the counted commitment in time, a record without a line must carry exactly the void
    reason pick_reveal gives (not revealed / late / mismatch). The auditor must then hold that voter's whole
    candidate list (the Clerk's reveal file, or the voter's own reveals).
    CR6 (review CR5-05): the old 'scope is None' branches are gone (scope is required first).
    CR7 (review CR5-06): an audit with reveals needs a NON-EMPTY roll (an empty one would skip every reveal
    check). CR7 (review CR6-03, one rule with the weekly audit): a record WITH a line whose voter is in the
    auditor's reveals, and whose reveals open the counted commitment in time by none (late, mismatch), is
    refused: a late reveal is never a counted vote.
    review CR5-03 (checked in CR7, not a defect here): an OpenedBallot never carries VOID_BAD_LINE - the line
    reader (council.count_election_from_chain) voids an unreadable line AFTER this layer, so an honest ballot
    with a bad line is recorded here with its line and no void reason, and the reveal check passes.
    CR10b (an owner ruling "include them", same rule as #6760): this partial audit is also given the OFFICIAL
    registered-voter set of the round as registered_at_round, or it refuses (REGISTERED_SET_MISSING); an empty
    set only with no_registered_voters=True (exact bool); every opened ballot counted (no void reason) must be
    of a voter in the set (COUNTED_NOT_REGISTERED). Checked after the scope, roll and deadline checks."""
    require_scope(scope)
    if roll is not None:
        roll = list(roll)
    if reveals is not None and roll is None:
        raise SealedVoteError("an audit with reveals needs the roll (CR5)")
    if reveals is not None and not roll:
        raise SealedVoteError("an audit with reveals needs a non-empty roll (an empty roll would skip every reveal check)")
    _check_deadline_value(reveal_deadline_block)
    check_no_reveal_deadline_flag(no_reveal_deadline)  # CR9 (review CR8-07)
    if reveals is not None:
        if reveal_deadline_block is None and not no_reveal_deadline:
            raise SealedVoteError(REVEAL_DEADLINE_MISSING)
        if reveal_deadline_block is not None and no_reveal_deadline:
            raise SealedVoteError("give the count's reveal deadline or no_reveal_deadline=True, not both")
    # CR10b (an owner ruling): the official registered set, then every counted voter is in it.
    registered = official_registered_set(registered_at_round, no_registered_voters)
    opened = list(opened)
    check_counted_registered((ballot.voter for ballot in opened if ballot.void_reason is None), registered)
    old_format = list(old_format)
    kept_all = counted_commits(commits, first_block, last_block)
    counted = kept_all.counted()
    old = {(commit.voter, commit.commit_sha256, commit.block)
           for commit in old_format if first_block <= commit.block <= last_block}
    recorded_old: dict = {}
    roll_set = None if roll is None else set(roll)
    seen: set = set()
    for ballot in opened:
        if ballot.voter in seen:
            raise SealedVoteError("a voter is opened twice")
        seen.add(ballot.voter)
        in_old = ballot.voter not in counted and (ballot.voter, ballot.commit_sha256, ballot.block) in old
        if in_old or ballot.void_reason == VOID_OLD_FORMAT:
            if (not in_old or ballot.void_reason != VOID_OLD_FORMAT
                    or (roll_set is not None and ballot.voter not in roll_set)):
                raise SealedVoteError(
                    "a ballot recorded in the old format is not an old-format commitment of a voter on the roll "
                    "with no marked ballot")
            if not _record_opens(scope, ballot.voter, ballot.commit_sha256, ballot.salt, ballot.line):
                raise SealedVoteError(
                    "the reveal kept in a ballot recorded in the old format does not open that commitment (CR2-02): "
                    "an Oath or any other one-hash write is never an old-format ballot")
            first = first_old_format_opened_by(scope, ballot.voter, ballot.salt, ballot.line, old_format,
                                               first_block, last_block)
            if first is None or (first.commit_sha256, first.block) != (ballot.commit_sha256, ballot.block):
                raise SealedVoteError(
                    "a ballot recorded in the old format names a later copy of that old ballot: the record names "
                    "the first copy in the chain's order (CR3-FIX (5))")
            recorded_old[ballot.voter] = (ballot.commit_sha256, ballot.block)
            continue
        kept = counted.get(ballot.voter)
        if kept is None or (ballot.commit_sha256, ballot.block) != (kept.commit_sha256, kept.block):
            raise SealedVoteError("an opened ballot is not the commitment that counted (the first ballot counts)")
        if ballot.line is not None and not _record_opens(
                scope, ballot.voter, ballot.commit_sha256, ballot.salt, ballot.line):
            raise SealedVoteError("an opened ballot's line and salt do not open its commitment")
        if (reveals is not None and ballot.voter in kept_all.inside
                and (roll_set is None or ballot.voter in roll_set)):
            # CR5 (review CR4-01): the count's own rule (_open) on the auditor's reveals.
            chosen, reason = pick_reveal(scope, kept, reveals.get(ballot.voter), reveal_deadline_block)
            if chosen is not None and (ballot.void_reason is not None or ballot.line != chosen.line
                                       or ballot.salt != bytes(chosen.salt).hex()):
                raise SealedVoteError(
                    "a ballot that its voter's reveal opens is not recorded with that reveal's line and salt "
                    "(a revealed ballot recorded as not revealed is refused)")
            if chosen is None and ballot.line is not None and ballot.voter in reveals:
                # CR7 (review CR6-03): the count records a line only from a reveal that opens in time.
                raise SealedVoteError(
                    f"a ballot is recorded with a line, but no reveal of its voter opens it in time ({reason}): "
                    "a late or mismatched reveal is never a counted vote")
            if (chosen is None and ballot.line is None and ballot.voter in reveals
                    and ballot.void_reason != reason):
                # CR6: the void reason is the count's own (pick_reveal), not one swapped for another.
                raise SealedVoteError(
                    f"a ballot's void reason ({ballot.void_reason!r}) is not the one the count gives for its "
                    f"voter's reveals ({reason!r})")
    if set(counted) - seen:
        raise SealedVoteError("a counted commitment was not opened")
    if reveals is not None:
        check_old_format_omissions(scope, first_block, last_block, counted, old_format, reveals, recorded_old,
                                   roll=roll_set)


def audit_duplicates(
    commits: Iterable[Commit],
    recorded: Iterable,
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    opened: Iterable[OpenedBallot],
    old_format: Iterable[Commit] = (),
    scope: Optional[str] = None,
    reveals: Optional[Mapping[str, RevealsFor]] = None,
    reveal_deadline_block: Optional[int] = None,
    no_reveal_deadline: bool = False,
    registered_at_round: Optional[Iterable[str]] = None,
    no_registered_voters: bool = False,
) -> None:
    """#6506 (R5-08), R6: the Council audit. It recomputes the duplicates from the chain's
    commitments and refuses a record whose duplicates differ (one hidden, added or moved), and it
    checks that every opened ballot is the commitment that counted (audit_opened; R6, so a record
    that opened a later ballot fails even when its duplicates are right). recorded is a sequence of
    Commits or the stored duplicate records (duplicates_from_records). Raises SealedVoteError on
    a difference. Fix pass 3 (#6622): old_format is passed to audit_opened with the roll (a record
    void as VOID_OLD_FORMAT must be an old-format commitment of a voter on the roll). CR2-02: scope (the
    election id) goes to audit_opened, which checks the reveal kept in an old-format record. CR5: scope is
    required (require_scope); reveals + reveal_deadline_block go to audit_opened (review CR4-01).
    CR10 (#6760): a component check of the Council audit (duplicates and opened ballots only; no roots, void counts
    or registration). The vote-count audit that requires the official registered set is audit_council_record
    (tally.council_audit_from_chain from the chain); never use this function alone as the Council audit.
    CR10b (an owner ruling "include them"): this component check also requires the OFFICIAL registered set of the
    election's round (registered_at_round, voter ids as in the roll) or it refuses (COUNCIL_REGISTERED_MISSING),
    checked at entry after the scope; empty only with no_registered_voters=True; passed on to audit_opened,
    which refuses a counted ballot of a voter outside the set."""
    require_scope(scope)
    registered = official_registered_set(registered_at_round, no_registered_voters, missing=COUNCIL_REGISTERED_MISSING)
    commits = list(commits)
    recorded = list(recorded)
    roll_list = list(roll)
    if recorded and all(isinstance(item, Mapping) for item in recorded):
        recorded = list(duplicates_from_records(recorded))
    expected = roll_duplicates(counted_commits(commits, first_block, last_block), roll_list)
    if tuple(recorded) != expected:
        raise SealedVoteError("the duplicates in the record do not match the chain (the first ballot counts)")
    audit_opened(commits, opened, first_block=first_block, last_block=last_block, old_format=old_format,
                 roll=roll_list, scope=scope, reveals=reveals, reveal_deadline_block=reveal_deadline_block,
                 no_reveal_deadline=no_reveal_deadline, registered_at_round=registered,
                 no_registered_voters=no_registered_voters)


def audit_council_record(
    commits: Iterable[Commit],
    opened: Iterable[OpenedBallot],
    record: Mapping,
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    old_format: Iterable[Commit] = (),
    scope: Optional[str] = None,
    reveals: Optional[Mapping[str, RevealsFor]] = None,
    reveal_deadline_block: Optional[int] = None,
    no_reveal_deadline: bool = False,
    registered_at_round: Optional[Iterable[str]] = None,
    no_registered_voters: bool = False,
) -> None:
    """R6 (review R6-B3): the Council audit run from the Clerk's stored private record
    (OpenedCount.private_dict()) and her private opened ballots: the root and the void counts are
    those of the opened ballots, the duplicates list is absent when there is none, every stored
    duplicate names the commitment that counted for its voter, and audit_duplicates passes.
    Fix pass 3 (#6622): old_format (the auditor's own reading, tally.CommitReading.old_format under the
    Council's voter ids) is passed on, so a voter's old-format ballot recorded void is checked by the
    weekly rule. CR2-02: scope (the election id) is passed on, so the reveal kept in an old-format record
    is checked; without it such a record is refused. Raises SealedVoteError on a difference.
    CR5 (review CR4-02): scope is required (require_scope), checked first; reveals and
    reveal_deadline_block are passed on (review CR4-01).
    CR6 (review CR5-04, review CR5-03): with reveals, the deadline is the one the stored record states
    (OpenedCount.private_dict()["reveal_deadline_block"], null = none); a different one given is refused, and
    with a record that states none the auditor must give it (resolve_reveal_deadline).
    CR7 (review CR6-07): no_reveal_deadline=True audits with reveals a record made before CR6 (no
    "reveal_deadline_block" key) that applied no deadline; refused when the record states one.
    CR7 (review CR6-02): the Council private record is not published under a hash; the auditor passes the
    election's OFFICIAL deadline as reveal_deadline_block, and a record that applied another is refused.
    CR8 (review CR7-02): that comparison is made even without reveals.
    CR9 (review CR8-01): WITH reveals the audit refuses to run unless the auditor gives the official deadline
    (reveal_deadline_block) or no_reveal_deadline=True (COUNCIL_OFFICIAL_DEADLINE_MISSING; REVEAL_DEADLINE_MISSING
    for a record that states none), the same rule as the weekly audit: the stored deadline alone is never used.
    CR9 (review CR8-07): no_reveal_deadline is exactly True or False.
    CR10 (owner decision #6760, STRICT AUDITS): the audit is given the OFFICIAL registered-voter set of the
    election's round as registered_at_round (the voter ids as in the roll; tally.council_audit_from_chain maps
    the hotkeys the auditor reads to them) or it refuses (COUNCIL_REGISTERED_MISSING). An empty set is refused
    unless no_registered_voters=True (the round truly had no registered voter; then no vote can be counted).
    Every counted ballot (no void reason) must be of a voter in the set (COUNTED_NOT_REGISTERED). The Council
    count has no "not registered" void reason, so the rule that such a voter is absent from the set has nothing
    to check here (the weekly audit checks it)."""
    require_scope(scope)
    commits = list(commits)
    opened = list(opened)
    if not isinstance(record, Mapping):
        raise SealedVoteError("the Council record is a mapping")
    check_no_reveal_deadline_flag(no_reveal_deadline)
    no_deadline = False
    if reveals is not None:
        # CR9 (review CR8-01): the official deadline (or an explicit no_reveal_deadline=True) is required.
        if reveal_deadline_block is None and not no_reveal_deadline:
            if "reveal_deadline_block" not in record:
                raise SealedVoteError(REVEAL_DEADLINE_MISSING)
            raise SealedVoteError(COUNCIL_OFFICIAL_DEADLINE_MISSING)
        reveal_deadline_block = resolve_reveal_deadline(
            reveal_deadline_block, "reveal_deadline_block" in record, record.get("reveal_deadline_block"),
            no_reveal_deadline=no_reveal_deadline)
        no_deadline = reveal_deadline_block is None
    elif reveal_deadline_block is not None or no_reveal_deadline:
        # CR8 (review CR7-02): an official deadline given is compared with the recorded one even without reveals.
        resolve_reveal_deadline(
            reveal_deadline_block, "reveal_deadline_block" in record, record.get("reveal_deadline_block"),
            no_reveal_deadline=no_reveal_deadline)
    # CR10 (an owner ruling STRICT AUDITS): the official registered set, then every counted voter is in it.
    registered = official_registered_set(registered_at_round, no_registered_voters, missing=COUNCIL_REGISTERED_MISSING)
    check_counted_registered((ballot.voter for ballot in opened if ballot.void_reason is None), registered)
    if record.get("ballots_root") != ballots_root(opened):
        raise SealedVoteError("the ballots root in the record is not the root of the opened ballots")
    if record.get("void_counts") != void_counts(opened):
        raise SealedVoteError("the void counts in the record are not those of the opened ballots")
    stored = record.get("duplicates", [])
    if "duplicates" in record and (not isinstance(stored, (list, tuple)) or not stored):
        raise SealedVoteError("a stored duplicates list is a non-empty list (absent when there is none)")
    inside = counted_commits(commits, first_block, last_block).inside
    for item in stored:
        if not isinstance(item, Mapping) or item.get("reason") != DUPLICATE_LATER_BALLOT:
            raise SealedVoteError("a stored duplicate carries the duplicate reason")
        kept = inside.get(item.get("voter"))
        if kept is None or (item.get("counted_sha256"), item.get("counted_block")) != (kept.commit_sha256, kept.block):
            raise SealedVoteError("a stored duplicate does not name the commitment that counted")
    audit_duplicates(commits, duplicates_from_records(stored), roll=roll, first_block=first_block,
                     last_block=last_block, opened=opened, old_format=old_format, scope=scope, reveals=reveals,
                     reveal_deadline_block=reveal_deadline_block, no_reveal_deadline=no_deadline,
                     registered_at_round=registered, no_registered_voters=no_registered_voters)


def open_ballots(
    scope: str,
    commits: Iterable[Commit],
    reveals: Mapping[str, RevealsFor],
    *,
    roll: Iterable[str],
    first_block: int,
    last_block: int,
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
) -> list[OpenedBallot]:
    """Check every commitment against its reveal. The FIRST commitment inside the window counts
    (#6506; same block: the earlier extrinsic index, #6659 option A - with no index on either, the lower
    commit hash; the input order never matters); a later one
    inside the window is a duplicate and is never opened (open_ballots_counted records
    the duplicates of voters on the roll; R5-08). With no commitment inside the window, the last one outside it is kept, and
    is void. A reveal received after reveal_deadline_block is void (VOID_REVEAL_LATE, the
    sender's fault).

    Fix pass 6: a voter may have several candidate reveals (pick_reveal); every record keeps
    its secret (record_secret: the salt of the reveal that counted, or the Clerk's nonce from
    leaf_secret for a void ballot)."""
    return list(open_ballots_counted(scope, commits, reveals, roll=roll, first_block=first_block, last_block=last_block,
                                     reveal_deadline_block=reveal_deadline_block, leaf_secret=leaf_secret).opened)


def ballots_root(opened: Iterable[OpenedBallot]) -> str:
    leaves = [ballot.leaf() for ballot in sorted(opened, key=lambda b: b.voter)]
    return merkle_root(leaves).hex()


def void_counts(opened: Iterable[OpenedBallot]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ballot in opened:
        if ballot.void_reason is not None:
            counts[ballot.void_reason] = counts.get(ballot.void_reason, 0) + 1
    return dict(sorted(counts.items()))


# ------------------------------------------------- reveal receipts (F6-D-2) ----


def receipt_message(scope: str, voter: str, commit_sha256: str, received_block: int) -> bytes:
    """Fix pass 6 (F6-D-2): the bytes the Clerk signs when a reveal reaches her.

    The receipt names the vote (scope), the voter, the commitment the reveal is for and the
    block at which it arrived; it never holds the salt or the line. A voter keeps it as
    proof that it revealed in time; it is shown only if the voter disputes a void."""
    if not is_sha256_hex(commit_sha256):
        raise SealedVoteError("a receipt names the commitment as a SHA-256 hash in lower-case hex")
    if isinstance(received_block, bool) or not isinstance(received_block, int) or received_block < 0:
        raise SealedVoteError("a receipt's block is a whole number, zero or more")
    body = canonical_json({"scope": _text(scope, "scope").decode("utf-8"), "voter": _text(voter, "voter").decode("utf-8"),
                           "commit_sha256": commit_sha256, "received_block": received_block})
    return RECEIPT_TAG.encode("utf-8") + b":" + body


def make_receipt(signer: object, scope: str, voter: str, commit_sha256: str, received_block: int) -> dict:
    """The Clerk's signed receipt for one reveal (signer: any object with sign(bytes))."""
    from roa.common import keys  # key code only where a receipt is made

    message = receipt_message(scope, voter, commit_sha256, received_block)
    return {"scope": scope, "voter": voter, "commit_sha256": commit_sha256, "received_block": received_block,
            "clerk_ss58": getattr(signer, "ss58_address"), "key_type": keys.signer_key_type(signer),
            "signature": keys.signature_to_hex(keys.sign_message(signer, message))}


def verify_receipt(receipt: Mapping, clerk_ss58: str) -> bool:
    """True only when the receipt is well formed and signed by the named Clerk (fails closed)."""
    if not isinstance(receipt, Mapping) or set(receipt) != set(RECEIPT_FIELDS):
        return False
    if not isinstance(clerk_ss58, str) or receipt.get("clerk_ss58") != clerk_ss58:
        return False
    from roa.common import keys

    try:
        message = receipt_message(receipt["scope"], receipt["voter"], receipt["commit_sha256"], receipt["received_block"])
        return bool(keys.verify_signature(message, keys.signature_from_hex(receipt["signature"]), clerk_ss58, receipt["key_type"]))
    except Exception:  # a malformed receipt, signature, address or key type fails closed
        return False


def is_aggregate_only(document: object, sensitive_values: Iterable[str] = ()) -> bool:
    """True when no private name appears anywhere in a document meant for publication, and
    (fix pass 2, #6400) no sensitive value - a roll hotkey, a voter or cluster id - appears
    inside any key or string value."""
    values = tuple(v for v in sensitive_values if isinstance(v, str) and len(v) >= MIN_SENSITIVE_CHARS)
    return _aggregate_only(document, values)


def _leaks(text: str, values: tuple) -> bool:
    return any(value in text for value in values)


def _aggregate_only(document: object, values: tuple) -> bool:
    if isinstance(document, Mapping):
        for key, value in document.items():
            if key in PRIVATE_NAMES or (isinstance(key, str) and _leaks(key, values)) or not _aggregate_only(value, values):
                return False
        return True
    if isinstance(document, (list, tuple)):
        return all(_aggregate_only(item, values) for item in document)
    if isinstance(document, str):
        return not _leaks(document, values)
    return True


def assert_aggregate_only(document: object, sensitive_values: Iterable[str] = ()) -> object:
    """Raise unless the document may be published; return it unchanged."""
    if not is_aggregate_only(document, sensitive_values):
        raise SealedVoteError("refused: the document names a voter, a cluster or a ballot")
    return document
