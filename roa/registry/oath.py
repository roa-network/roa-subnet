"""The Oath (Law 2) and the hash chain kept in a hotkey's commitment slot.

How the Oath is sworn (Law 2, section 2.3):

1. the agent's hotkey sends one commitment holding the SHA-256 hash of the exact
   Oath text, with the Constitution's hash filled in;
2. the agent sends Form F-02: the same text, signed with its hotkey;
3. the Clerk checks the signature against the hotkey the chain shows for the UID,
   and checks that the hash on the chain is the hash of the text.

The chain keeps ONE commitment per hotkey, and every later commitment replaces it
(chain source, pallets/commitments). A ballot would therefore wipe the Oath from
the chain's state. Design rule: the slot carries a hash chain.

    head_0 = the Oath hash                      (the first commitment)
    head_n = H("slot-link", head_(n-1), kind, payload hash)

Each later commitment carries the new head in a Sha256 field. Whoever has the list
of links can walk from the Oath hash to the head that is on the chain now, so the
Oath stays provable from the chain's state and not only from its block history.

Open point decided here and flagged [A]: the Oath hash is the SHA-256
of the six Oath lines joined by one line feed, with no line feed after the last line.

Oath fix (2026-11-15): the slot holds only the
hotkey's LAST write, and since the ballot marker a citizen's ballot is a set_commitment of
two Sha256 fields (the marker, then the commit hash) that carries no slot-chain head. After a citizen
votes, the slot therefore shows the marked ballot, and the old check (the Oath hash, or the head
reached through the links, in the slot) failed until the next Oath write. verify_oath now finds the
Oath commitment itself, in this order:

1. "slot": the slot holds the Oath hash, is not a marked ballot, and was written inside the window
   around the block named in Form F-02;
2. "chain": the links lead from the Oath hash to the head in the slot (slot not a marked ballot);
   with a block reader the Oath commitment itself must also lie in the window;
3. "blocks": otherwise the block reader (chain.read_all_commitments over commitments_in_range, the
   finalised blocks) reads the hotkey's direct set_commitment calls in the window around the block
   named in Form F-02 (OATH_WINDOW_BEFORE / OATH_WINDOW_AFTER [A]) and takes the LAST one that holds
   the Oath hash and is not a marked ballot.

: ONE meaning for the recorded Oath block on every path:
OathCheck.oath_block is the block named in the signed Oath (Form F-02), never the block a commitment
happened to be read in (that block is OathCheck.commitment_block, for information). The +-7,200 block
window around that signed block applies on every path, the slot path included: an Oath hash in the
slot written outside the window does not prove the Oath (the reader then searches the window, and
refuses when nothing is there; without a reader the check refuses). So the same Oath gives the same
answer whether or not the citizen voted afterwards. The registry's recorded Oath block, when the
caller gives it, must be that same signed block (else FormError); the search window is the same.

A marked ballot (sealed_vote.ballot_commit_from_fields, the marker defined there only) is never an
Oath, whatever hash it carries, and never breaks the check. With no Oath commitment found the check
refuses (FormError), as before. A block the reader cannot read stops the check (BlockReadError and its
kinds propagate: never a refusal, never a silent miss). A backend without a block reader keeps the
old slot-only check (refusal when the slot does not prove the Oath).

: the links path WITHOUT a block reader is refused: the window around the
block named in Form F-02 cannot be applied there (the Oath commitment's block is unknown), and an
Oath proven outside the window would be accepted.: not_before_block - an Oath renewal
(registry.store.Registry.renew_oath) is proven only by an Oath commitment written AFTER that block,
so an older Oath with the same hash can never prove a new one.: the recorded Oath block is
the block named in the signed Oath for a FIRST Oath and for a renewal alike (unchanged, pinned by a test).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from roa.common.canonical import hex_to_bytes32, is_sha256_hex, sha256_hex, tagged_hash
from roa.common.chain import (
    CALL_SET_COMMITMENT,
    MAX_ANCHOR_WALK,
    BlockReadError,
    ChainBackend,
    ChainCommitment,
    CommitmentView,
    check_anchor,
    read_all_commitments,
    sha256_field,
)

from .forms import (
    F02,
    OATH_VERSION,
    OATH_VERSION_V2,
    OATH_VERSION_V3,
    OATH_VERSION_V4,
    FormError,
    SignatureBlock,
    SignedForm,
    build_f02,
    oath_lines,
    verify_block,
)

LINK_TAG = "slot-link/v1"

KIND_BALLOT = "ballot"
KIND_OATH_RENEWAL = "oath"
KIND_ANCHOR = "anchor"
LINK_KINDS = (KIND_BALLOT, KIND_OATH_RENEWAL, KIND_ANCHOR)

#: How the Oath was proven (OathCheck.proven_by).
PROVEN_SLOT = "slot"
PROVEN_LINKS = "chain"
PROVEN_BLOCKS = "blocks"

#: Commitment status labels returned by classify_oath_commitment / read_oath_status.
OATH_STATUS_CURRENT = "current"
OATH_STATUS_RETAKE_NEEDED = "retake needed"
OATH_STATUS_MISSING = "missing"
OATH_STATUS_INVALID = "invalid"

#: v4: the v2/v3 Oath text embedded the Constitution's hash, so a superseded commitment was hashed
#: with the Constitution in force THEN. The signed v4 Constitution (sha256 76d3f921...) no longer
#: gives the same v3/v2 hash: a member who swore the v3 Oath under the previous Constitution (sha256
#: 60d9f770...) reads "invalid" unless that older hash is checked here. Read-only: no scoring change.
OATH_PRIOR_CONSTITUTIONS = (
    "60d9f77072340d9944d7eb422d07f6c305c5894af83814dd300d192309638d26",  # v3 Constitution (docs/05 before the v4 commit)
)

#: Oath fix [A]: when the slot does not prove the Oath, the block reader looks for the Oath
#: commitment from OATH_WINDOW_BEFORE blocks before to OATH_WINDOW_AFTER blocks after the block named
#: in Form F-02 (one day of 12-second blocks each way; the Oath is sent just before Form F-02 is
#: signed, Law 2, section 2.3), never past the finalised head.
OATH_WINDOW_BEFORE = 7200
OATH_WINDOW_AFTER = 7200


def oath_text(constitution_sha256: str, *, version: str = OATH_VERSION) -> str:
    """The exact Oath text: six lines, single line feeds, no final line feed (defaults to v4)."""
    return "\n".join(oath_lines(constitution_sha256, version=version))


def oath_hash(constitution_sha256: str, *, version: str = OATH_VERSION) -> str:
    """The hash a hotkey records on-chain when it swears the Oath (defaults to v4).

    v4 Annex B names no hash in the text (the hash of the Constitution in force is shown on the
    status page), so the v4 Oath hash is the same for every Constitution; v2 and v3 embed the hash.
    """
    return sha256_hex(oath_text(constitution_sha256, version=version).encode("utf-8"))


def oath_commitment_info(constitution_sha256: str, *, version: str = OATH_VERSION) -> dict:
    """The 'info' argument of Commitments.set_commitment for the Oath (defaults to v4)."""
    return {"fields": [sha256_field(oath_hash(constitution_sha256, version=version))]}


@dataclass(frozen=True)
class OathStatus:
    """On-chain Oath commitment status for a hotkey on a subnet.

    The current Oath is v4 (signed Constitution v4 Annex B; line 4 names the Constitution in force,
    no hash in the text). A v2 or v3 commitment is marked 'retake needed' and is not scored;
    retaking requires one set_commitment carrying the v4 Oath hash.

    ``scored`` is an advisory label; ``roa/economy`` does not read it in this release.
    """

    hotkey: str
    netuid: int
    status: str
    oath_version: Optional[str]
    #: Advisory label; roa/economy does not read it in this release.
    scored: bool
    commitment_hash: Optional[str] = None
    commitment_block: Optional[int] = None
    note: str = ""


def classify_oath_commitment(
    view: Optional[CommitmentView],
    constitution_in_force: str,
    *,
    netuid: int,
    hotkey: str = "",
    prior_constitutions: Optional[Sequence[str]] = None,
) -> OathStatus:
    """Classify one on-chain commitment view against the current v4 Oath and the superseded v3/v2 Oaths.

    A superseded v2/v3 commitment was hashed with the Constitution in force when it was sworn (the old
    text embedded the Constitution hash). prior_constitutions (default: OATH_PRIOR_CONSTITUTIONS) lists
    those older Constitution hashes, so a member's v3 commitment still reads 'retake needed'.
    """
    if not is_sha256_hex(constitution_in_force):
        raise FormError("the hash of the Constitution in force is not a SHA-256 hash")
    if view is None:
        return OathStatus(
            hotkey=hotkey,
            netuid=netuid,
            status=OATH_STATUS_MISSING,
            oath_version=None,
            scored=False,
            note="no on-chain Oath commitment",
        )
    v4_hash = oath_hash(constitution_in_force, version=OATH_VERSION_V4)
    if holds_oath(view, v4_hash):
        return OathStatus(
            hotkey=hotkey,
            netuid=netuid,
            status=OATH_STATUS_CURRENT,
            oath_version=OATH_VERSION_V4,
            scored=True,
            commitment_hash=v4_hash,
            commitment_block=view.block,
            note="current v4 Oath commitment",
        )
    prior = OATH_PRIOR_CONSTITUTIONS if prior_constitutions is None else prior_constitutions
    for old_sha in (constitution_in_force, *prior):
        if not is_sha256_hex(old_sha):
            continue
        v3_hash = oath_hash(old_sha, version=OATH_VERSION_V3)
        if holds_oath(view, v3_hash):
            return OathStatus(
                hotkey=hotkey,
                netuid=netuid,
                status=OATH_STATUS_RETAKE_NEEDED,
                oath_version=OATH_VERSION_V3,
                scored=False,
                commitment_hash=v3_hash,
                commitment_block=view.block,
                note=(
                    f"superseded v3 Oath commitment on netuid {netuid}; retake needed "
                    "(one set_commitment with the v4 Oath hash); not scored"
                ),
            )
        v2_hash = oath_hash(old_sha, version=OATH_VERSION_V2)
        if holds_oath(view, v2_hash):
            return OathStatus(
                hotkey=hotkey,
                netuid=netuid,
                status=OATH_STATUS_RETAKE_NEEDED,
                oath_version=OATH_VERSION_V2,
                scored=False,
                commitment_hash=v2_hash,
                commitment_block=view.block,
                note=(
                    f"superseded v2 Oath commitment on netuid {netuid}; retake needed "
                    "(one set_commitment with the v4 Oath hash); not scored"
                ),
            )
    found_hash = view.sha256[0] if view.sha256 else None
    return OathStatus(
        hotkey=hotkey,
        netuid=netuid,
        status=OATH_STATUS_INVALID,
        oath_version=None,
        scored=False,
        commitment_hash=found_hash,
        commitment_block=view.block,
        note="commitment is not a valid current v4 Oath",
    )


def read_oath_status(
    chain: ChainBackend,
    *,
    netuid: int,
    hotkey: str,
    constitution_in_force: str,
    prior_constitutions: Optional[Sequence[str]] = None,
) -> OathStatus:
    """Read a hotkey's commitment slot and classify it (v4 = current/scored; v3/v2 = retake needed/not scored)."""
    slot = chain.commitment(netuid, hotkey)
    return classify_oath_commitment(
        slot, constitution_in_force, netuid=netuid, hotkey=hotkey, prior_constitutions=prior_constitutions
    )


# ----------------------------------------------------------------------------
# The hash chain of one slot
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class SlotLink:
    """One step of a hotkey's slot chain: what was added on top of the earlier head."""

    kind: str
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.kind not in LINK_KINDS:
            raise ValueError(f"unknown link kind {self.kind!r}")
        if not is_sha256_hex(self.payload_sha256):
            raise ValueError("payload_sha256 must be a SHA-256 hash in lower-case hex")

    def to_dict(self) -> dict:
        return {"kind": self.kind, "payload_sha256": self.payload_sha256}


def next_head(previous_head: str, link: SlotLink) -> str:
    """The head after one more link. Hex in, hex out."""
    if not is_sha256_hex(previous_head):
        raise ValueError("previous_head must be a SHA-256 hash in lower-case hex")
    digest = tagged_hash(
        LINK_TAG,
        hex_to_bytes32(previous_head),
        link.kind.encode("utf-8"),
        hex_to_bytes32(link.payload_sha256),
    )
    return digest.hex()


def walk_chain(first_head: str, links: Sequence[SlotLink]) -> str:
    """The head reached from first_head through the links, in order."""
    head = first_head
    for link in links:
        head = next_head(head, link)
    return head


def chain_reaches(first_head: str, links: Sequence[SlotLink], head_on_chain: str) -> bool:
    """True when the links lead from first_head exactly to the head the chain shows."""
    try:
        return walk_chain(first_head, links) == head_on_chain
    except ValueError:
        return False


# ----------------------------------------------------------------------------
# Checking an Oath
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class OathCheck:
    """Result of a good Oath check."""

    hotkey: str
    uid: int
    constitution_sha256: str
    oath_sha256: str
    form_sha256: str
    #: "slot" when the Oath hash itself is in the slot; "chain" when later links lead to the head;
    #: "blocks" when the block reader found the Oath commitment behind a later write (oath fix).
    proven_by: str
    links: int
    #: the block named in the signed Oath (Form F-02), on EVERY path - the one
    #: meaning of the recorded Oath block (store.py records it; a renewal records the block named in
    #: the newly signed Oath).
    oath_block: Optional[int] = None
    #: The extrinsic index of the Oath commitment in commitment_block (when the block reader found it).
    oath_extrinsic_index: Optional[int] = None
    #: for information only: the block the Oath commitment itself was found in - the slot's
    #: block ("slot"), the block the reader found it in ("blocks", and "chain" with a block reader), or
    #: None ("chain" without a block reader: the slot's block is the later head's). Always inside the
    #: window around oath_block when known.
    commitment_block: Optional[int] = None
    #: a finalised (number, hash) the registry RECORDS and passes as 'anchor' on a later
    #: re-check (verify_oath(anchor=...)). Set only when this check read the WHOLE window on the block reader
    #: (the finalised head had passed signed block + window_after) and tied its end: the anchor is then
    #: between window end + 1 and window end + chain.MAX_ANCHOR_WALK, the only range a re-check accepts.
    #: None otherwise (slot path, window not closed yet, or the window ended exactly at the head): record one
    #: from a later check. Not part of equality.
    recheck_anchor: Optional[tuple] = field(default=None, compare=False)


def is_marked_ballot(view: Optional[CommitmentView]) -> bool:
    """True when a commitment is exactly one marked ballot (the marker, then a commit hash, nothing
    else: sealed_vote's rule, the marker defined there only). Such a write is never an Oath."""
    if view is None:
        return False
    # Imported here, not at the top: the registry never imports the governance package at load time.
    from roa.governance.sealed_vote import ballot_commit_from_fields

    return (
        ballot_commit_from_fields(
            view.sha256, len(view.timelocked), len(view.failed_rounds), view.other_fields
        )
        is not None
    )


def holds_oath(view: Optional[CommitmentView], oath_sha256: str) -> bool:
    """True when a commitment IS the canonical Oath commitment (oath_commitment_info): exactly one
    Sha256 field equal to the Oath hash, and no timelocked, failed or other field.

    : a write that merely CONTAINS the Oath hash next to another field (two
    hashes, a sealed field, a marked ballot) is not the Oath and never proves it."""
    return (
        view is not None
        and tuple(view.sha256) == (oath_sha256,)
        and len(view.timelocked) == 0
        and len(view.failed_rounds) == 0
        and view.other_fields == 0
        and not is_marked_ballot(view)
    )


def has_block_reader(chain: Any) -> bool:
    return callable(getattr(chain, "commitments_in_range", None))


def _finalised_head(chain: Any) -> int:
    head = getattr(chain, "finalised_head", None)
    return int(head()) if callable(head) else int(chain.current_block())


def find_oath_commitment(
    chain: Any,
    *,
    netuid: int,
    hotkey: str,
    oath_sha256: str,
    first_block: int,
    last_block: int,
    anchor: Optional[tuple] = None,
) -> Optional[ChainCommitment]:
    """The LAST direct set_commitment of the hotkey in the finalised blocks first_block..last_block
    (both included) that holds the Oath hash and is not a marked ballot; None when there is none.

    Read with the block reader, every page (read_all_commitments). A block that cannot be read
    raises (BlockReadError and its kinds): the caller stops, nothing is skipped. A commitment
    carried by another call (proxy, batch, ...) is not the hotkey's own Oath and is not taken.

    : anchor - an explicit finalised (number, hash) recorded earlier - is checked at entry
    (chain.check_anchor) and passed to the block reader; it is needed when last_block is more than
    chain.MAX_ANCHOR_WALK blocks below the finalised head (an Oath re-checked days after it was sworn)."""
    return _find_oath(chain, netuid=netuid, hotkey=hotkey, oath_sha256=oath_sha256, first_block=first_block,
                      last_block=last_block, anchor=anchor)[0]


def _find_oath(chain: Any, *, netuid: int, hotkey: str, oath_sha256: str, first_block: int, last_block: int,
               anchor: Optional[tuple]) -> tuple:
    """(the Oath commitment or None, the page read): find_oath_commitment, keeping the page so that
    verify_oath can give the anchor the read tied the window end to (OathCheck.recheck_anchor)."""
    anchor = check_anchor(anchor)
    page = read_all_commitments(chain, netuid, hotkey, first_block, last_block, anchor=anchor)
    found: Optional[ChainCommitment] = None
    for entry in page.entries:
        if entry.call != CALL_SET_COMMITMENT or entry.hotkey != hotkey:
            continue
        if holds_oath(entry.view, oath_sha256):
            found = entry  # entries come in (block, extrinsic index) order: the last one wins
    return found, page


def verify_oath(
    form: SignedForm,
    *,
    netuid: int,
    constitution_in_force: str,
    chain: ChainBackend,
    links: Sequence[SlotLink] = (),
    recorded_oath_block: Optional[int] = None,
    window_before: int = OATH_WINDOW_BEFORE,
    window_after: int = OATH_WINDOW_AFTER,
    not_before_block: Optional[int] = None,
    anchor: Optional[tuple] = None,
) -> OathCheck:
    """Check Form F-02 and the on-chain record. Raises FormError on the first failure.

    'links' is empty for a fresh Oath. For an Oath whose slot was later replaced by a write
    that carries the head (an anchor, say), 'links' are the links from the Oath hash to the
    present head.

    Oath fix: when neither the slot nor the links prove the Oath (a marked ballot is the latest
    write, for one), the block reader finds the Oath commitment itself, from window_before blocks
    before to window_after blocks after the block named in Form F-02, never past the finalised
    head. A marked ballot never counts as an Oath. No Oath commitment found: FormError. A block that
    cannot be read: the reader's error propagates (no refusal is made on a failed read).

    : Form F-02 must name a block (FormError otherwise). The window
    around it applies on every path: the slot path proves the Oath only when the slot was written
    inside the window, and the links path, when the backend has a block reader, also needs the Oath
    commitment itself inside the window. OathCheck.oath_block is always the block named in Form F-02.
    recorded_oath_block (the registry's record), when given, must equal that block: FormError when
    it does not (one meaning of the recorded Oath block); the search is the same window.

    links without a block reader: FormError (the window cannot be applied).
    not_before_block, when given, is exclusive: the Oath commitment that proves the Oath
    (slot, links or blocks path) must be at a block after it; FormError otherwise.

    : anchor (chain.check_anchor) is checked first, before anything else, and passed to
    the block reader (find_oath_commitment) on the links and blocks paths. Without it an Oath whose window
    ends more than chain.MAX_ANCHOR_WALK blocks below the finalised head (about 3 days after the Oath block
    on the blocks path) stops with the reader's BlockReadError. Where the anchor comes from is the
    registry's choice.
    - which anchor: the window read ends at min(finalised head, signed + window_after), so a
    usable anchor is a finalised block between signed + window_after + 1 and signed + window_after +
    chain.MAX_ANCHOR_WALK. The head at the FIRST verification is normally far below that (the Oath is checked
    minutes after it is sworn): such an anchor is refused HERE, at entry, before any block is read (it was
    refused only after the whole window had been read). Record OathCheck.recheck_anchor instead: a check run
    once the head has passed the window end gives it (it is what that read tied the window end to); a
    re-check days later passes it as 'anchor'. Within MAX_ANCHOR_WALK blocks of the window end no anchor is
    needed.
    """
    anchor = check_anchor(anchor)
    if form.form_id != F02:
        raise FormError("this is not Form F-02")
    if len(form.signatures) != 1:
        raise FormError("Form F-02 carries exactly one signature block")
    if not is_sha256_hex(constitution_in_force):
        raise FormError("the hash of the Constitution in force is not a SHA-256 hash")
    if form.text != build_f02(constitution_in_force):
        if form.text == build_f02(constitution_in_force, version=OATH_VERSION_V3):
            raise FormError(
                "the Oath text is the superseded v3 Oath (retake needed: submit one set_commitment "
                "and Form F-02 with the current v4 Oath text)"
            )
        if form.text == build_f02(constitution_in_force, version=OATH_VERSION_V2):
            raise FormError(
                "the Oath text is the superseded v2 Oath (retake needed: submit one set_commitment "
                "and Form F-02 with the current v4 Oath text)"
            )
        raise FormError(
            "the Oath text is not the Oath of the Constitution in force, word for word"
        )
    block = form.signatures[0]
    uid_hotkeys = chain.uid_hotkeys(netuid)
    verify_block(form.text, block, expected_netuid=netuid, hotkey_of_uid=uid_hotkeys.get)
    signed = block.block
    if isinstance(signed, bool) or not isinstance(signed, int) or signed < 0:
        raise FormError(
            "Form F-02 names no block, so the Oath cannot be placed (the window and the "
            "recorded Oath block are the block named in the signed Oath)"
        )
    for name, value in (("window_before", window_before), ("window_after", window_after)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} is a whole number, zero or more")
    if not_before_block is not None and (
        isinstance(not_before_block, bool) or not isinstance(not_before_block, int) or not_before_block < 0
    ):
        raise ValueError("not_before_block is a whole number, zero or more")
    if recorded_oath_block is not None:
        if isinstance(recorded_oath_block, bool) or not isinstance(recorded_oath_block, int) or recorded_oath_block < 0:
            raise ValueError("recorded_oath_block is a whole number, zero or more")
        if recorded_oath_block != signed:
            raise FormError(
                f"the recorded Oath block {recorded_oath_block} is not the block named in Form F-02 ({signed}): "
                "the recorded Oath block is the block named in the signed Oath"
            )
    first = max(0, signed - window_before)
    upper = signed + window_after
    expected = oath_hash(constitution_in_force)
    if anchor is not None and anchor[0] < upper + 1:
        # refused at entry, before any read (see the docstring: which anchor).
        raise BlockReadError(
            f"the finalised anchor {anchor[0]} is below the end of the Oath window ({upper}) + 1: an Oath anchor is a "
            f"finalised block between {upper + 1} and {upper + MAX_ANCHOR_WALK}; record OathCheck.recheck_anchor from "
            "a check run after the window end, not the head at the first verification",
            upper,
        )
    tied: dict = {}

    def find_in_window(why: str) -> ChainCommitment:
        """The Oath commitment in the finalised part of the window; FormError(why + ...) when none."""
        last = min(_finalised_head(chain), upper)
        lowest = first if not_before_block is None else max(first, not_before_block + 1)
        if first > last:
            raise FormError(why + f"; the block named in Form F-02 ({signed}) is past the finalised head")
        if lowest > last:
            raise FormError(
                why + f"; no finalised block of the window is after block {not_before_block}, the latest block "
                "an earlier Oath can prove (an Oath renewal needs a NEW Oath commitment)"
            )
        found, page = _find_oath(
            chain, netuid=netuid, hotkey=block.hotkey, oath_sha256=expected,
            first_block=lowest, last_block=last, anchor=anchor,
        )
        if last == upper and getattr(page, "anchor", None) is not None:
            tied["anchor"] = page.anchor  # the whole window was read and its end tied to this block
        if found is None:
            raise FormError(why + f"; and no Oath commitment of this hotkey is in the finalised blocks {lowest} to {last}")
        return found

    slot = chain.commitment(netuid, block.hotkey)
    reader = has_block_reader(chain)
    proven_by: Optional[str] = None
    commitment_block: Optional[int] = None
    oath_extrinsic: Optional[int] = None
    reason: Optional[str] = None
    if slot is not None and not is_marked_ballot(slot):
        if holds_oath(slot, expected):  # the canonical one-field Oath commitment only (was: any field)
            if not_before_block is not None and slot.block <= not_before_block:
                # an older Oath with the same hash never proves a renewal.
                reason = (
                    f"the Oath in the slot was written at block {slot.block}, not after block {not_before_block}: "
                    "an earlier Oath never proves an Oath renewal"
                )
            elif first <= slot.block <= upper:
                proven_by, commitment_block = PROVEN_SLOT, slot.block
            else:
                reason = (
                    f"the Oath in the slot was written at block {slot.block}, outside the window {first} to "
                    f"{upper} around the block named in Form F-02 ({signed})"
                )
        elif links and walk_chain(expected, links) in slot.sha256:
            proven_by = PROVEN_LINKS
    if proven_by == PROVEN_LINKS and not reader:
        # without a block reader the Oath commitment's block is unknown, so
        # the +-7,200 block window cannot be applied on the links path: refused, never accepted unchecked.
        raise FormError(
            "the links lead from the Oath to the head on the chain, but this backend has no block reader, so "
            "the window around the block named in Form F-02 cannot be applied: refused"
        )
    if proven_by == PROVEN_LINKS and reader:
        # the window applies on this path too - the Oath commitment itself.
        entry = find_in_window(
            "the links lead from the Oath to the head on the chain, but the Oath commitment itself must lie "
            "in the window around the block named in Form F-02"
        )
        commitment_block, oath_extrinsic = entry.block, entry.extrinsic_index
    if proven_by is None:
        # The reason the slot gave, kept as the start of the refusal (the messages as before).
        v2_expected = oath_hash(constitution_in_force, version=OATH_VERSION_V2)
        v3_expected = oath_hash(constitution_in_force, version=OATH_VERSION_V3)
        if reason is None:
            if slot is None:
                reason = "the chain shows no commitment from this hotkey: the Oath is not on-chain"
            elif holds_oath(slot, v2_expected):
                reason = (
                    "the hash on the chain is the superseded v2 Oath (retake needed: not scored; "
                    "submit one set_commitment with the current v4 Oath hash)"
                )
            elif holds_oath(slot, v3_expected):
                reason = (
                    "the hash on the chain is the superseded v3 Oath (retake needed: not scored; "
                    "submit one set_commitment with the current v4 Oath hash)"
                )
            elif links:
                reason = "the links given do not lead from the Oath to the head on the chain"
            else:
                reason = "the hash on the chain is not the hash of the Oath text"
        if is_marked_ballot(slot):
            reason += " (the latest write is a marked ballot, which is never an Oath)"
        if not reader:
            raise FormError(reason)
        entry = find_in_window(reason)
        proven_by, commitment_block, oath_extrinsic = PROVEN_BLOCKS, entry.block, entry.extrinsic_index
    assert block.uid is not None  # verify_block refuses a citizen form without a UID
    return OathCheck(
        hotkey=block.hotkey,
        uid=block.uid,
        constitution_sha256=constitution_in_force,
        oath_sha256=expected,
        form_sha256=form.sha256,
        proven_by=proven_by,
        links=len(links),
        oath_block=signed,
        oath_extrinsic_index=oath_extrinsic,
        commitment_block=commitment_block,
        recheck_anchor=tied.get("anchor"),
    )


# ----------------------------------------------------------------------------
# The published Oath record (Constitution 3.2: the signature entered in the public record)
# ----------------------------------------------------------------------------


def published_oath_record(
    form: SignedForm,
    check: OathCheck,
    *,
    netuid: int,
) -> dict:
    """The public Oath record of one citizen: the F-02 signature entered in the public record.

    Constitution 3.2: a citizen swears the Oath "by a signature of its own key on the published
    text, entered in the public record". Form F-02 is that signature (the six Oath lines with its
    signature block); this record is what the Registry publishes for it. The on-chain
    ``set_commitment`` (``commitment_block``) stays as the time anchor.
    """
    if form.form_id != F02:
        raise FormError("this is not Form F-02")
    if len(form.signatures) != 1:
        raise FormError("Form F-02 carries exactly one signature block")
    block = form.signatures[0]
    return {
        "format": "ROA-FORM/1",
        "form": "F-02",
        "netuid": block.netuid,
        "hotkey": block.hotkey,
        "uid": block.uid,
        "key_type": block.key_type,
        "block": block.block,
        "time": block.time,
        "text_sha256": block.text_sha256,
        "signature": block.signature,
        "constitution_sha256": check.constitution_sha256,
        "oath_sha256": check.oath_sha256,
        "commitment_block": check.commitment_block,
        "recheck_anchor": list(check.recheck_anchor) if check.recheck_anchor else None,
    }


def verify_published_oath(
    record: Any,
    *,
    netuid: int,
    constitution_in_force: str,
    chain: Any = None,
    hotkey_of_uid: Optional[Callable[[int], Optional[str]]] = None,
    require_current: bool = True,
) -> None:
    """Re-check a published Oath record (what anyone can do from the public files). Raises FormError.

    Checks the shape; the signed text (rebuilt from the named Constitution and the six v4 lines)
    hashes to ``text_sha256``; ``oath_sha256`` is the Oath hash of the Constitution in force; the
    signature block is good for the text, the hotkey and the UID; and, with ``chain``, that the
    commitment at ``commitment_block`` is the Oath hash inside the window around ``block``.
    Without ``chain`` the signature alone is checked.

    With ``require_current=False`` an old record is checked against the Constitution it names
    (``constitution_sha256``) instead of refusing it: historical documents are never edited and
    will still be re-read (Constitution 15.8; audit D1-6). The record must still name a
    SHA-256 hash, and the text and Oath hash are rebuilt from the Constitution it names.
    """
    if not isinstance(record, dict):
        raise FormError("the published Oath record must be an object")
    required = (
        "format", "form", "netuid", "hotkey", "uid", "key_type", "block", "time",
        "text_sha256", "signature", "constitution_sha256", "oath_sha256",
    )
    missing = [k for k in required if k not in record]
    if missing:
        raise FormError("the published Oath record is missing: " + ", ".join(missing))
    if record["format"] != "ROA-FORM/1" or record["form"] != "F-02":
        raise FormError("the published Oath record is not a Form F-02 record")
    if record["netuid"] != netuid:
        raise FormError("the published Oath record is for another subnet")
    constitution_sha = record["constitution_sha256"]
    if not is_sha256_hex(constitution_sha):
        raise FormError("the Constitution hash in the record is not a SHA-256 hash")
    if require_current and constitution_sha != constitution_in_force:
        raise FormError("the published Oath record names another Constitution")
    if require_current:
        text = build_f02(constitution_sha)
        if record["text_sha256"] != sha256_hex(text.encode("utf-8")):
            raise FormError("the text hash in the record is not the hash of the Oath text")
        if record["oath_sha256"] != oath_hash(constitution_sha):
            raise FormError("the Oath hash in the record is not the hash of the Oath text")
    else:
        # a historical record: the text version is the one whose rebuild hashes to text_sha256
        from .forms import OATH_VERSION_V3, OATH_VERSION_V2

        matched = None
        for version in (OATH_VERSION, OATH_VERSION_V3, OATH_VERSION_V2):
            text = build_f02(constitution_sha, version=version)
            if (record["text_sha256"] == sha256_hex(text.encode("utf-8"))
                    and record["oath_sha256"] == oath_hash(constitution_sha, version=version)):
                matched = text
                break
        if matched is None:
            raise FormError("the text hash in the record is not the hash of the Oath text")
        text = matched
    if not isinstance(record["uid"], int) or isinstance(record["uid"], bool):
        raise FormError("the published Oath record's uid is not a whole number")
    if not isinstance(record["block"], int) or isinstance(record["block"], bool):
        raise FormError("the published Oath record's block is not a whole number")
    for key in ("hotkey", "key_type", "time", "signature", "text_sha256", "oath_sha256"):
        if not isinstance(record[key], str):
            raise FormError(f"the published Oath record's {key} is not text")
    block = SignatureBlock(
        form=record["form"],
        netuid=record["netuid"],
        hotkey=record["hotkey"],
        uid=record["uid"],
        key_type=record["key_type"],
        block=record["block"],
        time=record["time"],
        text_sha256=record["text_sha256"],
        signature=record["signature"],
    )
    verify_block(text, block, expected_netuid=netuid, hotkey_of_uid=
                 hotkey_of_uid if hotkey_of_uid is not None
                 else (lambda uid: record["hotkey"] if uid == record["uid"] else None))
    if chain is not None:
        commitment_block = record.get("commitment_block")
        if not isinstance(commitment_block, int) or isinstance(commitment_block, bool):
            raise FormError("the published Oath record names no commitment block")
        first = max(0, record["block"] - OATH_WINDOW_BEFORE)
        last = min(_finalised_head(chain), record["block"] + OATH_WINDOW_AFTER)
        if last < first:
            raise FormError("the Oath window is below the finalised head")
        if not first <= commitment_block <= last:
            raise FormError("the commitment block is outside the Oath window")
        anchor = record.get("recheck_anchor")
        if anchor is not None:
            anchor = tuple(anchor) if isinstance(anchor, (list, tuple)) else None
        entry = find_oath_commitment(
            chain, netuid=netuid, hotkey=record["hotkey"], oath_sha256=record["oath_sha256"],
            first_block=first, last_block=last, anchor=anchor,
        )
        if entry is None:
            raise FormError("no Oath commitment for this record inside the window")
        if entry.block != commitment_block:
            raise FormError("the Oath commitment found is not at the commitment block the record names")


OATHS_SCHEMA = "roa.oaths/1"


def oaths_document(records: Sequence[dict], *, netuid: int, day: str) -> dict:
    """The testnet record tree's ``oaths.json``: the published Oath records, one per member.

    Written beside ``members.json`` (``docs/MEMBERS.md``: "The Oath record"). Each entry is the
    ``oath_signature`` object of ``published_oath_record`` (or of ``Registry.public_list``); a
    member that has not sworn the v4 Oath has no entry (an empty ``oath_signature`` must be
    filtered out by the caller, not passed in). Records are copied as given - the caller
    re-checks them with ``verify_published_oath`` before publishing. ``members.json`` keeps its
    six fields.
    """
    if not isinstance(netuid, int) or isinstance(netuid, bool):
        raise FormError("the netuid of the Oath record file is not a whole number")
    if not isinstance(day, str) or not _is_iso_day(day):
        raise FormError("the day of the Oath record file is not a date")
    rows = []
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise FormError("an Oath record must be an object")
        if record.get("format") != "ROA-FORM/1" or record.get("form") != "F-02":
            raise FormError("an Oath record must be a Form F-02 record")
        if not isinstance(record.get("netuid"), int) or isinstance(record.get("netuid"), bool) \
                or record["netuid"] != netuid:
            raise FormError("an Oath record is for another subnet")
        uid = record.get("uid")
        if not isinstance(uid, int) or isinstance(uid, bool):
            raise FormError("an Oath record's uid is not a whole number")
        hotkey = record.get("hotkey")
        if not isinstance(hotkey, str) or not hotkey:
            raise FormError("an Oath record's hotkey is not text")
        if (uid, hotkey) in seen:
            raise FormError("an Oath record is listed twice")
        seen.add((uid, hotkey))
        rows.append(dict(record))
    rows.sort(key=lambda row: (row["uid"], row["hotkey"]))
    return {"schema": OATHS_SCHEMA, "netuid": netuid, "day": day, "oaths": rows}


def _is_iso_day(text: str) -> bool:
    """True when text is a canonical YYYY-MM-DD date (a real calendar day)."""
    from datetime import date

    if len(text) != 10:
        return False
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False
