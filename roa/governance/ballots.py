"""Ballots (Form F-05; Law 4, sections 4.6 to 4.8).

A ballot is one line covering all of the week's proposals, in the order of
Monday's record:

    ROA1|P17:Y|P18:N|P19:A

Ballots go on-chain through Commitments.set_commitment with a
drand timelock, chained as a hash chain because each call overwrites the hotkey's
slot; ballots are public after the count.

How a ballot is cast here:

1. the citizen seals the line to the drand round R of Monday's record
   (bittensor.timelock.encrypt, local, no network);
2. it reads the head of its own slot chain from the chain (after the Oath, the
   head is the Oath hash);
3. it sends ONE commitment with two fields:
       TimelockEncrypted { encrypted, reveal_round = R }
       Sha256 ( new head = H(old head, "ballot", SHA-256 of the sealed bytes) )
4. at round R the chain opens the sealed field itself and keeps the Sha256 field
   (chain source, pallets/commitments). The slot then holds the head again, so the
   Oath and every earlier ballot stay provable from the slot.

"Signed": a ballot has no separate signature block. Sending it from the hotkey is
the signature (Form F-05): the chain accepts a commitment only from the hotkey
that signs the transaction, and only from a hotkey registered on the subnet.

Sizes (chain source): a sealed field holds at most 1,024 bytes; the timelock adds
about 244 bytes. A ballot line is limited to 512 bytes here.

Two ballot paths (caller switch, #6616/#6622; chain-reader fix pass 3):

- The weekly vote is counted from COMMIT-REVEAL ballots (#6351 E4, #6387 item 2). A voter's
  client builds one with commit_reveal_ballot() and sends it with CommitRevealCaster: the
  commitment is sealed_vote.ballot_info(commit) - the ballot marker first, then the commit hash,
  nothing else (the marked format, sealed_vote.BALLOT_FORMAT). That is the only form this module
  builds for a commit-reveal ballot, and require_marked_ballot_info() is checked again right
  before every send, so no unmarked ballot (the old format, one Sha256 field) leaves here. The
  counter (tally.count_commit_reveal_from_chain) reads marked ballots only, with the block
  reader; the first marked ballot of a voter inside the window counts (#6506).
- The TIMELOCK path below (seal_ballot, ballot_commitment, BallotCaster: a sealed field plus a
  head hash) is the earlier design. Its tally is never published (F6-A-3) and the weekly
  commit-reveal count does not count it: such a write is listed as "not a ballot" and voids
  nobody. Note: after a marked ballot is a hotkey's latest write, its slot holds two Sha256
  fields, so current_head() returns None until the next Oath or head write (a slot reader, not a
  count).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from roa.common.canonical import is_sha256_hex, sha256_hex
from roa.common.chain import (
    ACTION_SET_COMMITMENT,
    COMMITMENT_MAX_TIMELOCK_BYTES,
    ChainBackend,
    sha256_field,
    timelocked_field,
)
from roa.common.config import Settings
from roa.common.errors import RoaError
from roa.common.guard import WriteGuard, load_operator_key
from roa.registry.oath import KIND_BALLOT, SlotLink, next_head

from . import sealed_vote as SV

BALLOT_PREFIX = "ROA1"
YES, NO, ABSTAIN = "Y", "N", "A"
CHOICES = (YES, NO, ABSTAIN)
MAX_BALLOT_BYTES = 512


class BallotError(RoaError):
    """A ballot is not well formed, or cannot be cast."""


def ballot_line(choices: Sequence[tuple[int, str]]) -> str:
    """The ballot line for (proposal number, choice) pairs, in the order of Monday's record."""
    if not choices:
        raise BallotError("a ballot covers at least one proposal")
    parts = [BALLOT_PREFIX]
    seen = set()
    for number, choice in choices:
        if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
            raise BallotError("a proposal number is a whole number above zero")
        if number in seen:
            raise BallotError("a proposal appears twice on the ballot")
        if choice not in CHOICES:
            raise BallotError("a choice is Y, N or A")
        seen.add(number)
        parts.append(f"P{number}:{choice}")
    line = "|".join(parts)
    if len(line.encode("utf-8")) > MAX_BALLOT_BYTES:
        raise BallotError("the ballot line is longer than 512 bytes")
    return line


def parse_ballot_line(line: str, proposal_numbers: Sequence[int]) -> dict[int, str]:
    """Read a ballot line. It must cover exactly the week's proposals, in the record's order."""
    if not isinstance(line, str) or len(line.encode("utf-8")) > MAX_BALLOT_BYTES:
        raise BallotError("not a ballot line")
    parts = line.split("|")
    if parts[0] != BALLOT_PREFIX:
        raise BallotError('a ballot line starts with "ROA1"')
    if len(parts) - 1 != len(proposal_numbers):
        raise BallotError("the ballot does not cover exactly the week's proposals")
    choices: dict[int, str] = {}
    for part, expected in zip(parts[1:], proposal_numbers):
        if not part.startswith("P") or ":" not in part:
            raise BallotError("a ballot entry has the form P17:Y")
        number_text, choice = part[1:].split(":", 1)
        if not number_text.isdigit() or str(int(number_text)) != number_text:
            raise BallotError("a ballot entry has the form P17:Y")
        if int(number_text) != expected:
            raise BallotError("the ballot is not in the order of Monday's record")
        if choice not in CHOICES:
            raise BallotError("a choice is Y, N or A")
        choices[expected] = choice
    return choices


def strip_scale_prefix(data: bytes) -> Optional[bytes]:
    """Remove a SCALE compact length prefix, if the bytes carry one that fits exactly.

    Some tools store an opened payload with its length in front. The prefix is only
    removed when the length it states is exactly the length of what follows.
    """
    if not data:
        return None
    mode = data[0] & 0b11
    if mode == 0:
        width, length = 1, data[0] >> 2
    elif mode == 1 and len(data) >= 2:
        width, length = 2, int.from_bytes(data[:2], "little") >> 2
    elif mode == 2 and len(data) >= 4:
        width, length = 4, int.from_bytes(data[:4], "little") >> 2
    else:
        return None
    rest = data[width:]
    return rest if len(rest) == length else None


def read_opened_payload(data: bytes) -> Optional[str]:
    """The ballot line inside an opened payload, or None when it is not a ballot.

    Accepts the line as it was sealed, or the same line with a SCALE length prefix.
    """
    marker = (BALLOT_PREFIX + "|").encode("utf-8")
    candidates = [bytes(data)]
    stripped = strip_scale_prefix(bytes(data))
    if stripped is not None:
        candidates.append(stripped)
    for candidate in candidates:
        if candidate.startswith(marker):
            try:
                return candidate.decode("utf-8")
            except UnicodeDecodeError:
                return None
    return None


@dataclass(frozen=True)
class SealedBallot:
    """A ballot line sealed to a drand round. 'encrypted' is what goes on the chain."""

    encrypted: bytes
    reveal_round: int

    def __post_init__(self) -> None:
        if not self.encrypted or len(self.encrypted) > COMMITMENT_MAX_TIMELOCK_BYTES:
            raise BallotError("the sealed ballot does not fit the chain's limit of 1,024 bytes")
        if self.reveal_round <= 0:
            raise BallotError("the drand round must be above zero")

    @property
    def payload_sha256(self) -> str:
        return sha256_hex(self.encrypted)


def _sdk_seal(line: str, reveal_round: int) -> tuple[bytes, int]:
    """Seal with the SDK (bittensor.timelock.encrypt). Local: needs no network."""
    from bittensor import timelock

    sealed = timelock.encrypt(line, reveal_round=reveal_round)
    return bytes(sealed.encrypted), int(sealed.reveal_round)


def seal_ballot(
    line: str,
    reveal_round: int,
    proposal_numbers: Sequence[int],
    sealer: Optional[Callable[[str, int], tuple[bytes, int]]] = None,
) -> SealedBallot:
    """Seal a ballot line to round R. The line is checked first."""
    parse_ballot_line(line, proposal_numbers)
    encrypted, sealed_round = (sealer or _sdk_seal)(line, reveal_round)
    if sealed_round != reveal_round:
        raise BallotError("the sealer used another round than the one asked for")
    return SealedBallot(encrypted=encrypted, reveal_round=reveal_round)


def current_head(chain: ChainBackend, netuid: int, hotkey_ss58: str) -> Optional[str]:
    """The head of a hotkey's slot chain as the chain shows it, or None if there is none."""
    slot = chain.commitment(netuid, hotkey_ss58)
    if slot is None or len(slot.sha256) != 1:
        return None
    return slot.sha256[0]


def ballot_commitment(sealed: SealedBallot, previous_head: str) -> tuple[dict, str, SlotLink]:
    """The commitment for a sealed ballot: (info, new head, link)."""
    if not is_sha256_hex(previous_head):
        raise BallotError("the previous head must be a SHA-256 hash in lower-case hex")
    link = SlotLink(KIND_BALLOT, sealed.payload_sha256)
    head = next_head(previous_head, link)
    info = {
        "fields": [
            timelocked_field(sealed.encrypted, sealed.reveal_round),
            sha256_field(head),
        ]
    }
    return info, head, link


def _plan_says_yes(plan: Any) -> bool:
    """CR8 (review CR7-08): a plan is ok only when its "ok" (else "composed") is exactly True or the text "ok"; a
    string such as "false" or "no", a 1, None or a missing key is a refusal."""
    if not isinstance(plan, Mapping):
        return False
    value = plan.get("ok", plan.get("composed", False))
    return value is True or (isinstance(value, str) and value == "ok")


def _plan_violations(plan: Any) -> list:
    """CR9 (review CR8 tests, review CR8 test 7): the reasons a refused plan gives, as text. A plan that is not a
    mapping (None, a list) is named as such, so cast() raises BallotError, never AttributeError."""
    if not isinstance(plan, Mapping):
        return [f"the chain plan is not a mapping ({type(plan).__name__})"]
    reasons = plan.get("violations", ["no reason given"])
    if isinstance(reasons, str) or not isinstance(reasons, (list, tuple)) or not reasons:
        return ["no reason given" if not reasons else str(reasons)]
    return [str(reason) for reason in reasons]


class BallotCaster:
    """Casts one citizen's TIMELOCK ballot from its own hotkey. Dry run by default.

    Caller switch (#6616): not the weekly vote's sender - the weekly vote counts commit-reveal
    ballots in the marked format only (CommitRevealCaster); a timelock ballot is never counted
    there and voids nobody."""

    def __init__(
        self,
        settings: Settings,
        chain: ChainBackend,
        key_loader: Optional[Callable[[str], Any]] = None,
        sealer: Optional[Callable[[str, int], tuple[bytes, int]]] = None,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.netuid = settings.require_netuid()
        self._key_loader = key_loader
        self._sealer = sealer

    def prepare(
        self, *, hotkey_ss58: str, line: str, reveal_round: int, proposal_numbers: Sequence[int]
    ) -> dict:
        """Seal the line and build the commitment. Signs nothing, sends nothing."""
        head = current_head(self.chain, self.netuid, hotkey_ss58)
        if head is None:
            raise BallotError(
                "this hotkey's slot holds no head: it has not sworn the Oath on this subnet"
            )
        sealed = seal_ballot(line, reveal_round, proposal_numbers, self._sealer)
        info, new_head, link = ballot_commitment(sealed, head)
        plan = self.chain.plan_commitment(netuid=self.netuid, info=info, signer_address=hotkey_ss58)
        return {
            "mode": "dry-run",
            "hotkey": hotkey_ss58,
            "reveal_round": reveal_round,
            "previous_head": head,
            "new_head": new_head,
            "link": link.to_dict(),
            "sealed_sha256": sealed.payload_sha256,
            "sealed_bytes": len(sealed.encrypted),
            "info": info,
            "chain_plan": plan,
            # CR7 (review CR5 list), CR8 (review CR7-08): only a plan that says yes is ok (_plan_says_yes).
            "ok": _plan_says_yes(plan),
        }

    def cast(self, *, line: str, reveal_round: int, proposal_numbers: Sequence[int]) -> dict:
        """Cast the ballot with the key the operator gave for this run. Needs the write guard."""
        permit = WriteGuard(self.settings).check_write(
            action=ACTION_SET_COMMITMENT, chain_genesis_hash=self.chain.genesis_hash()
        )
        signer = load_operator_key(permit, action=ACTION_SET_COMMITMENT, loader=self._key_loader)
        prepared = self.prepare(
            hotkey_ss58=signer.ss58_address,
            line=line,
            reveal_round=reveal_round,
            proposal_numbers=proposal_numbers,
        )
        if not prepared["ok"]:
            raise BallotError("the chain refused the plan: " + "; ".join(
                _plan_violations(prepared["chain_plan"])))
        outcome = self.chain.send_commitment(
            netuid=self.netuid, info=prepared["info"], signer=signer, permit=permit
        )
        prepared.update({"mode": "live", "sent": bool(outcome.get("success")),
                         "chain_result": outcome, "is_mainnet": permit.is_mainnet})
        return prepared


# ----------------------------------------------------------------------------
# Commit-reveal ballots in the marked format (an owner ruling; chain-reader fix pass 3)
# ----------------------------------------------------------------------------


def require_marked_ballot_info(info: Any) -> str:
    """The gate every commit-reveal ballot passes before it is planned or sent (#6616/#6622).

    Returns the commit hash when info is exactly one ballot in the marked format
    (sealed_vote.ballot_info: a list of two Sha256 fields, the ballot marker first, then the
    commit hash, and nothing else). Anything else - the old unmarked format (one Sha256 field),
    the marker second, a third field, a sealed field, another key - raises BallotError, which
    names the format required and the old format refused: the counter would never count it."""
    commit: Optional[str] = None
    if isinstance(info, Mapping) and set(info) == {"fields"}:
        fields = info["fields"]
        if isinstance(fields, list) and len(fields) == 2 and isinstance(fields[1], Mapping) \
                and set(fields[1]) == {"Sha256"}:
            value = fields[1]["Sha256"]
            if isinstance(value, str) and value.startswith("0x"):
                commit = value[2:]
    try:
        if commit is not None and dict(info) == SV.ballot_info(commit):
            return commit
    except SV.SealedVoteError:
        pass
    raise BallotError(
        f"refused: a commit-reveal ballot is sent only in the ballot format {SV.BALLOT_FORMAT_TEXT}; "
        f"the old format {SV.OLD_BALLOT_FORMAT_TEXT}, or any other shape, is never counted (#6616)"
    )


def commit_reveal_ballot(
    scope: str, hotkey_ss58: str, salt: bytes, line: str, proposal_numbers: Sequence[int]
) -> tuple[dict, str]:
    """The commitment of one commit-reveal ballot: (info, commit hash). Signs nothing, sends nothing.

    info is sealed_vote.ballot_info(commit) - the marked format, the only one built here.
    scope: the vote id (the Monday record hash for the weekly vote); salt: the voter's 32 random
    bytes (sealed_vote.new_salt()), kept privately by the voter until the reveal and never
    published; the reveal is sealed_vote.Reveal(hotkey_ss58, salt, line). The line is checked
    against the week's proposals first."""
    parse_ballot_line(line, proposal_numbers)
    try:
        commit = SV.commitment(scope, hotkey_ss58, salt, line)
        info = SV.ballot_info(commit)
    except SV.SealedVoteError as exc:
        raise BallotError(str(exc)) from None
    require_marked_ballot_info(info)
    return info, commit


class CommitRevealCaster:
    """Casts one citizen's commit-reveal ballot from its own hotkey, in the marked format only.
    Dry run by default (prepare); cast() needs the write guard and the key the operator gave.

    The salt belongs to the caller: it is never returned, printed or stored here. One ballot per
    window: the first marked ballot of a voter inside the window counts and a later one is only a
    duplicate (#6506), so a client keeps every salt it used and sends the reveals of all of them."""

    def __init__(
        self,
        settings: Settings,
        chain: ChainBackend,
        key_loader: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.netuid = settings.require_netuid()
        self._key_loader = key_loader

    def prepare(
        self, *, hotkey_ss58: str, scope: str, salt: bytes, line: str, proposal_numbers: Sequence[int]
    ) -> dict:
        """Build the marked commitment and plan it. Signs nothing, sends nothing."""
        info, commit = commit_reveal_ballot(scope, hotkey_ss58, salt, line, proposal_numbers)
        plan = self.chain.plan_commitment(netuid=self.netuid, info=info, signer_address=hotkey_ss58)
        return {
            "mode": "dry-run",
            "hotkey": hotkey_ss58,
            "scope": scope,
            "commit_sha256": commit,
            "ballot_format": SV.BALLOT_FORMAT,
            "info": info,
            "chain_plan": plan,
            # CR7 (review CR5 list), CR8 (review CR7-08): only a plan that says yes is ok (_plan_says_yes).
            "ok": _plan_says_yes(plan),
        }

    def cast(self, *, scope: str, salt: bytes, line: str, proposal_numbers: Sequence[int]) -> dict:
        """Cast the ballot with the key the operator gave for this run. Needs the write guard.
        The info is checked again (require_marked_ballot_info) right before the send."""
        permit = WriteGuard(self.settings).check_write(
            action=ACTION_SET_COMMITMENT, chain_genesis_hash=self.chain.genesis_hash()
        )
        signer = load_operator_key(permit, action=ACTION_SET_COMMITMENT, loader=self._key_loader)
        prepared = self.prepare(
            hotkey_ss58=signer.ss58_address, scope=scope, salt=salt, line=line, proposal_numbers=proposal_numbers
        )
        if not prepared["ok"]:
            raise BallotError("the chain refused the plan: " + "; ".join(
                _plan_violations(prepared["chain_plan"])))
        info = prepared["info"]
        require_marked_ballot_info(info)  # nothing unmarked is ever sent as a ballot
        outcome = self.chain.send_commitment(netuid=self.netuid, info=info, signer=signer, permit=permit)
        prepared.update({"mode": "live", "sent": bool(outcome.get("success")),
                         "chain_result": outcome, "is_mainnet": permit.is_mainnet})
        return prepared



# ----------------------------------------------------------------------------
# Council ballots (CR5: review CR4-01 / review CR4-01; owner rule an owner ruling item 1)
# ----------------------------------------------------------------------------


def council_commit_reveal_ballot(scope: str, cluster_id: str, salt: bytes, approved: Sequence[str]) -> tuple[dict, str, str]:
    """The commitment of one Council ballot: (info, commit hash, line). Signs nothing, sends nothing.

    Owner rule #6695 item 1: "Council ballot line format 'ROA-C1|<sorted candidate ids,
    comma-separated>' (prefix alone = abstain)" - the line is council.council_ballot_line(approved);
    an empty 'approved' gives the prefix alone (an abstention, which counts for quorum).

    The commit hash binds the CLUSTER ID, not the signing hotkey: SV.commitment(scope, cluster_id,
    salt, line), because the Council count (tally.council_count_from_chain, voter_of) renames each
    commitment's voter to its cluster and opens it with the reveal SV.Reveal(cluster_id, salt, line).
    scope: the election id. info is SV.ballot_info(commit), the marked format, checked by
    require_marked_ballot_info like every commit-reveal ballot."""
    from . import council as _council  # council.py is pure rules and never imports this module

    if not isinstance(cluster_id, str) or not cluster_id:
        raise BallotError("a Council ballot names its cluster id (the voter of a Council ballot)")
    try:
        line = _council.council_ballot_line(approved)
    except _council.CouncilError as exc:
        raise BallotError(str(exc)) from None
    if len(line.encode("utf-8")) > MAX_BALLOT_BYTES:
        raise BallotError("the Council ballot line is longer than 512 bytes")
    try:
        commit = SV.commitment(scope, cluster_id, salt, line)
        info = SV.ballot_info(commit)
    except SV.SealedVoteError as exc:
        raise BallotError(str(exc)) from None
    require_marked_ballot_info(info)
    return info, commit, line


class CouncilBallotCaster:
    """Casts one cluster's Council ballot from the cluster's ONE voting hotkey (PC-17, #6604 item 1),
    in the marked format only. Dry run by default (prepare); cast() needs the write guard and the key
    the operator gave. The commit binds the cluster id (council_commit_reveal_ballot). The salt is the
    caller's: never returned, printed or stored here; the reveal is SV.Reveal(cluster_id, salt, line).

    CR6 (review CR5-01, review CR5-02): a cluster's FIRST marked ballot is its only one (#6506/#6523), so
    nothing that the count would void is ever sent. Both are required (the election's own lists):
    - voting_keys: cluster id -> its ONE voting hotkey (the map count_election_from_chain takes). The
      signer must be the cluster's voting key: voter_of(signer) == cluster_id, where voter_of is the
      count's own rename (hotkey -> cluster). Else BallotError before any plan or send: a ballot signed by
      another cluster's key would be that cluster's first ballot, void, and its vote lost.
    - standing: the candidate ids standing in this election. Every approved id must be standing; else
      BallotError (the count would void it as not standing, council.VOID_NOT_STANDING).

    CR7 (review CR6-06): the count also voids a cluster off the active roll (council.VOID_NOT_ACTIVE / the
    sealed layer's not-on-roll), a cluster with no contribution (council.VOID_NO_CONTRIBUTION), and does not
    count a ballot outside the window. The caster checks these when the election's data is given (optional,
    keyword): active_roll (the cluster ids on the active roll), contribution (cluster id -> contribution, a
    whole number above zero) and window ((first block, last block)). The window check reads the chain's
    current block: the current block must be at or after the first block and the NEXT block at or before the
    last block (a ballot is included in a later block; inclusion after the last block is still possible on a
    busy chain, so send well before the close). When the data is not given, these are NOT checked: the
    operator's client must give them to be protected; the count's own rules are unchanged."""

    def __init__(
        self,
        settings: Settings,
        chain: ChainBackend,
        key_loader: Optional[Callable[[str], Any]] = None,
        *,
        voting_keys: Mapping[str, str],
        standing: Iterable[str],
        active_roll: Optional[Iterable[str]] = None,
        contribution: Optional[Mapping[str, int]] = None,
        window: Optional[Sequence[int]] = None,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.netuid = settings.require_netuid()
        self._key_loader = key_loader
        if not isinstance(voting_keys, Mapping):
            raise BallotError("voting_keys maps each cluster id to its one voting hotkey")
        owners: dict = {}
        for cluster, hotkey in voting_keys.items():
            if not isinstance(cluster, str) or not cluster or not isinstance(hotkey, str) or not hotkey:
                raise BallotError("voting_keys maps each cluster id to its one voting hotkey")
            if hotkey in owners:
                raise BallotError("one hotkey is the voting key of two clusters (PC-17: one key each)")
            owners[hotkey] = cluster
        self._voter_of = owners.get  # the count's own rename: hotkey -> cluster id
        if standing is None or isinstance(standing, (str, bytes, bytearray)):
            raise BallotError("standing is a collection of candidate ids, not one string")
        standing_ids = frozenset(standing)
        if any(not isinstance(cid, str) or not cid for cid in standing_ids):
            raise BallotError("a standing candidate id is non-empty text")
        self._standing = standing_ids
        # CR7 (review CR6-06): the election's optional lists, checked only when given.
        if active_roll is not None and isinstance(active_roll, (str, bytes, bytearray)):
            raise BallotError("active_roll is a collection of cluster ids, not one string")
        self._active_roll = None if active_roll is None else frozenset(active_roll)
        if contribution is not None and not isinstance(contribution, Mapping):
            raise BallotError("contribution maps each cluster id to its contribution")
        self._contribution = None if contribution is None else dict(contribution)
        self._window: Optional[tuple] = None
        if window is not None:
            try:
                first, last = window
            except (TypeError, ValueError):
                raise BallotError("window is (first block, last block)") from None
            for value in (first, last):
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise BallotError("window is (first block, last block): whole numbers, zero or more")
            if first > last:
                raise BallotError("window is (first block, last block): the first is not after the last")
            self._window = (first, last)

    def _check_voter_and_candidates(self, hotkey_ss58: str, cluster_id: str, line: str) -> None:
        """CR6: the signer is the cluster's voting key, and every approved id is standing."""
        from . import council as _council  # council.py is pure rules and never imports this module

        if self._voter_of(hotkey_ss58) != cluster_id:
            raise BallotError(
                f"refused: the signing hotkey is not the voting key of cluster {cluster_id!r} (the count names the "
                "voter from the signer, so this ballot would be another cluster's first ballot and void; #6506, "
                "PC-17 #6604 item 1)"
            )
        not_standing = sorted(set(_council.parse_council_line(line)) - self._standing)
        if not_standing:
            raise BallotError(
                f"refused: {', '.join(not_standing)} not standing in this election (the count would void the "
                "ballot as not standing, and a cluster's first ballot is its only one; #6506)"
            )
        # CR7 (review CR6-06): the other voids of the count, when the election's data was given.
        if self._active_roll is not None and cluster_id not in self._active_roll:
            raise BallotError(
                f"refused: cluster {cluster_id!r} is not on the active roll (the count would void its ballot, and a "
                "cluster's first ballot is its only one; #6506)"
            )
        if self._contribution is not None:
            value = self._contribution.get(cluster_id)
            # CR8 (review CR7-05): the count's own test (council._positive_whole), so the caster refuses exactly
            # what the count voids (a float such as 100.0 included: the count voids it, VOID_NO_CONTRIBUTION).
            if not _council._positive_whole(value):
                raise BallotError(
                    f"refused: cluster {cluster_id!r} has no contribution record (the count would void its ballot; "
                    "#6506)"
                )
        if self._window is not None:
            first, last = self._window
            current = int(self.chain.current_block())
            landing = current + 1  # CR8 (review CR7-02): the ballot lands in the next block; both ends use it
            if landing < first or landing > last:
                raise BallotError(
                    f"refused: block {current} is not inside the voting window {first} to {last} (the next block must "
                    "be inside it): a ballot outside the window is never counted"
                )

    def prepare(
        self, *, hotkey_ss58: str, scope: str, cluster_id: str, salt: bytes, approved: Sequence[str]
    ) -> dict:
        """Build the marked Council commitment, check the signer and the candidates (CR6), and plan it.
        Signs nothing, sends nothing."""
        info, commit, line = council_commit_reveal_ballot(scope, cluster_id, salt, approved)
        self._check_voter_and_candidates(hotkey_ss58, cluster_id, line)
        plan = self.chain.plan_commitment(netuid=self.netuid, info=info, signer_address=hotkey_ss58)
        return {
            "mode": "dry-run",
            "hotkey": hotkey_ss58,
            "scope": scope,
            "cluster_id": cluster_id,
            "line": line,
            "commit_sha256": commit,
            "ballot_format": SV.BALLOT_FORMAT,
            "info": info,
            "chain_plan": plan,
            # CR7 (review CR5 list), CR8 (review CR7-08): only a plan that says yes is ok (_plan_says_yes).
            "ok": _plan_says_yes(plan),
        }

    def cast(self, *, scope: str, cluster_id: str, salt: bytes, approved: Sequence[str]) -> dict:
        """Cast the Council ballot with the key the operator gave for this run (the cluster's voting
        key). Needs the write guard; the info is checked again right before the send."""
        permit = WriteGuard(self.settings).check_write(
            action=ACTION_SET_COMMITMENT, chain_genesis_hash=self.chain.genesis_hash()
        )
        signer = load_operator_key(permit, action=ACTION_SET_COMMITMENT, loader=self._key_loader)
        prepared = self.prepare(
            hotkey_ss58=signer.ss58_address, scope=scope, cluster_id=cluster_id, salt=salt, approved=approved
        )
        if not prepared["ok"]:
            raise BallotError("the chain refused the plan: " + "; ".join(
                _plan_violations(prepared["chain_plan"])))
        info = prepared["info"]
        require_marked_ballot_info(info)  # nothing unmarked is ever sent as a ballot
        outcome = self.chain.send_commitment(netuid=self.netuid, info=info, signer=signer, permit=permit)
        prepared.update({"mode": "live", "sent": bool(outcome.get("success")),
                         "chain_result": outcome, "is_mainnet": permit.is_mainnet})
        return prepared
