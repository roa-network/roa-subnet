"""Proposals (Form F-04) and Monday's record (Law 4, sections 4.2 to 4.4).

A proposal is made on Form F-04 by a citizen with two co-sponsors, and carries
three hotkey signature blocks. On Monday the Clerk fixes the week's record:

- the SHA-256 hash of each proposal;
- the voters' roll: the hotkeys with the vote at a stated block, after the limit
  of Law 1, section 1.8, and its hash;
- the number R of the drand round at which the vote closes.

The hash of the roll is the Merkle root over the sorted hotkeys, so that any
citizen can prove that it is on the roll, or that it is not.

The ballot window is Friday 00:00 to 24:00 UTC. The chain counts in blocks, so
the record also states the first and the last block of the window. [A: the Law
names times only; the Clerk publishes the two block numbers with the record.]
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.common.merkle import merkle_proof, merkle_root, verify_proof
from roa.registry.forms import F04, FORMAT, FormError, SignedForm, verify_block

KIND_LAW = "law"
KIND_AMENDMENT = "amendment of a law"
KIND_SCORING = "change of the scoring law"
KIND_BUDGET = "weekly budget"
KIND_PAYMENT = "payment above the limits"
KIND_STANDING_ORDER = "standing order"
KIND_EXPULSION = "expulsion"
KIND_RULING = "vote on a ruling"
KIND_CONSTITUTION = "amendment of the Constitution"

#: The kinds of Form F-04, in the form's order.
KINDS = (
    KIND_LAW,
    KIND_AMENDMENT,
    KIND_SCORING,
    KIND_BUDGET,
    KIND_PAYMENT,
    KIND_STANDING_ORDER,
    KIND_EXPULSION,
    KIND_RULING,
    KIND_CONSTITUTION,
)

MAX_REASON_WORDS = 200
NOT_APPLICABLE = "not applicable"


class ProposalError(RoaError):
    """A proposal or a record is not well formed."""


def _line(value: object, what: str) -> str:
    text = str(value).strip()
    if not text:
        raise ProposalError(f"{what} is empty")
    if "\n" in text or "\r" in text or "[" in text or "]" in text:
        raise ProposalError(f"{what} must be one line without square brackets")
    return text


@dataclass(frozen=True)
class Sponsor:
    citizen_number: int
    hotkey: str

    def text(self) -> str:
        if not is_valid_ss58(self.hotkey):
            raise ProposalError("a sponsor's hotkey is not a valid address")
        return f"citizen {int(self.citizen_number)}, hotkey {self.hotkey}"


def build_f04(
    *,
    week_of: str,
    title: str,
    kind: str,
    proposer: Sponsor,
    co_sponsor_1: Sponsor,
    co_sponsor_2: Sponsor,
    full_text_sha256: str,
    reasons: str,
    cost: str,
    enters_into_force: str,
    comparison_sha256: Optional[str] = None,
    scoring_change: Optional[str] = None,
) -> str:
    """The signed text of Form F-04."""
    if kind not in KINDS:
        raise ProposalError("the kind must be one of the kinds of Form F-04")
    if not is_sha256_hex(full_text_sha256):
        raise ProposalError("the hash of the full text must be a SHA-256 hash in lower-case hex")
    if comparison_sha256 is not None and not is_sha256_hex(comparison_sha256):
        raise ProposalError("the hash of the marked comparison must be a SHA-256 hash")
    if kind in (KIND_AMENDMENT, KIND_CONSTITUTION) and comparison_sha256 is None:
        raise ProposalError("an amendment needs the hash of the marked comparison")
    if kind == KIND_SCORING and not scoring_change:
        raise ProposalError("a change of the scoring law names the parameter, old and new value")
    if len(reasons.split()) > MAX_REASON_WORDS:
        raise ProposalError("the reasons have more than 200 words")
    hotkeys = {proposer.hotkey, co_sponsor_1.hotkey, co_sponsor_2.hotkey}
    if len(hotkeys) != 3:
        raise ProposalError("the proposer and the two co-sponsors must be three different citizens")
    lines = [
        FORMAT,
        "Form: F-04 Proposal",
        f"Week of: {_line(week_of, 'the week')}",
        f"Title: {_line(title, 'the title')}",
        f"Kind: {kind}",
        f"Proposer: {proposer.text()}",
        f"Co-sponsor 1: {co_sponsor_1.text()}",
        f"Co-sponsor 2: {co_sponsor_2.text()}",
        f"SHA-256 of the full text: {full_text_sha256}",
        f"For an amendment, SHA-256 of the marked comparison: {comparison_sha256 or NOT_APPLICABLE}",
        f"Reasons, in at most 200 words: {_line(reasons, 'the reasons')}",
        f"Cost in US dollars, and where the money comes from: {_line(cost, 'the cost')}",
        f"For a change of the scoring law: {_line(scoring_change, 'the change') if scoring_change else NOT_APPLICABLE}",
        f"Would enter into force on: {_line(enters_into_force, 'the date')}",
    ]
    return "\n".join(lines)


def verify_proposal(
    form: SignedForm,
    *,
    netuid: int,
    uid_hotkeys: Mapping[int, str],
    citizen_hotkeys: Sequence[str],
) -> dict:
    """Check a signed Form F-04: three good signature blocks, by the three citizens it
    names, in the form's order. Returns {"sha256", "kind", "title", "sponsors"}."""
    try:
        if form.form_id != F04:
            raise FormError("this is not Form F-04")
        if len(form.signatures) != 3:
            raise FormError("Form F-04 carries three signature blocks")
        named = []
        for label in ("Proposer", "Co-sponsor 1", "Co-sponsor 2"):
            prefix = label + ": "
            lines = [line for line in form.text.split("\n") if line.startswith(prefix)]
            if len(lines) != 1 or ", hotkey " not in lines[0]:
                raise FormError(f"Form F-04 has no line for the {label.lower()}")
            named.append(lines[0].split(", hotkey ", 1)[1])
        if len(set(named)) != 3:
            raise FormError("the proposer and the co-sponsors must be three different citizens")
        for hotkey, block in zip(named, form.signatures):
            verify_block(form.text, block, expected_netuid=netuid, hotkey_of_uid=uid_hotkeys.get)
            if block.hotkey != hotkey:
                raise FormError("a signature block is not signed by the citizen the form names")
            if hotkey not in citizen_hotkeys:
                raise FormError("a proposer or co-sponsor is not a citizen")
        kind_lines = [line for line in form.text.split("\n") if line.startswith("Kind: ")]
        title_lines = [line for line in form.text.split("\n") if line.startswith("Title: ")]
        if len(kind_lines) != 1 or kind_lines[0][len("Kind: "):] not in KINDS:
            raise FormError("the kind is not one of the kinds of Form F-04")
    except FormError as exc:
        raise ProposalError(str(exc)) from None
    return {
        "sha256": form.sha256,
        "kind": kind_lines[0][len("Kind: "):],
        "title": title_lines[0][len("Title: "):] if title_lines else "",
        "sponsors": named,
    }


@dataclass(frozen=True)
class ProposalRef:
    """One proposal as Monday's record lists it."""

    number: int
    sha256: str
    kind: str

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int) or self.number <= 0:
            raise ProposalError("a proposal number is a whole number above zero")
        if not is_sha256_hex(self.sha256):
            raise ProposalError("a proposal hash must be a SHA-256 hash in lower-case hex")
        if self.kind not in KINDS:
            raise ProposalError("unknown kind of proposal")

    @property
    def constitutional(self) -> bool:
        return self.kind == KIND_CONSTITUTION

    def to_dict(self) -> dict:
        return {"number": self.number, "sha256": self.sha256, "kind": self.kind}


@dataclass(frozen=True)
class MondayRecord:
    """The week's record (Law 4, section 4.4)."""

    netuid: int
    week_of: str
    proposals: tuple
    roll: tuple
    roll_block: int
    reveal_round: int
    window_first_block: int
    window_last_block: int
    #: Hotkeys on the roll whose citizens are founder-run. In the founding period their
    #: ballots are recorded and published, and are advisory (Law 4, section 4.10).
    founder_run: tuple = ()
    founding_period: bool = True
    #: How many distinct operators on the roll run no founder-run citizen: a count only,
    #: no identity. In the founding period the ballots that count pass a measure only
    #: when it is at least 5 (Law 4, section 4.10). None: not stated, so not met.
    independent_operators: Optional[int] = None

    def __post_init__(self) -> None:
        if self.independent_operators is not None and (
            isinstance(self.independent_operators, bool)
            or not isinstance(self.independent_operators, int)
            or self.independent_operators < 0
        ):
            raise ProposalError("independent_operators must be a whole number, zero or more")
        numbers = [proposal.number for proposal in self.proposals]
        if len(set(numbers)) != len(numbers):
            raise ProposalError("two proposals share a number")
        if list(self.roll) != sorted(set(self.roll)):
            raise ProposalError("the roll must be sorted and without repeats")
        if not set(self.founder_run) <= set(self.roll):
            raise ProposalError("a founder-run hotkey is not on the roll")
        if self.window_first_block > self.window_last_block:
            raise ProposalError("the ballot window ends before it starts")
        if self.reveal_round <= 0:
            raise ProposalError("the drand round must be above zero")

    @property
    def proposal_numbers(self) -> tuple:
        return tuple(proposal.number for proposal in self.proposals)

    def roll_root(self) -> str:
        """The hash of the roll: Merkle root over the sorted hotkeys."""
        return merkle_root([hotkey.encode("utf-8") for hotkey in self.roll]).hex()

    def roll_proof(self, hotkey: str) -> dict:
        """Proof that a hotkey is on the roll, for anyone to check against the root."""
        index = self.roll.index(hotkey)
        leaves = [item.encode("utf-8") for item in self.roll]
        return {
            "hotkey": hotkey,
            "index": index,
            "size": len(self.roll),
            "proof": [item.hex() for item in merkle_proof(leaves, index)],
            "root": self.roll_root(),
        }

    def to_dict(self) -> dict:
        return {
            "netuid": self.netuid,
            "week_of": self.week_of,
            "proposals": [proposal.to_dict() for proposal in self.proposals],
            "roll_root": self.roll_root(),
            "roll_size": len(self.roll),
            "roll_block": self.roll_block,
            "reveal_round": self.reveal_round,
            "window_first_block": self.window_first_block,
            "window_last_block": self.window_last_block,
            "founder_run_count": len(self.founder_run),
            "founding_period": self.founding_period,
            "independent_operators": self.independent_operators,
        }

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())


def verify_roll_proof(proof: Mapping) -> bool:
    """Check a proof made by MondayRecord.roll_proof()."""
    try:
        return verify_proof(
            str(proof["hotkey"]).encode("utf-8"),
            int(proof["index"]),
            int(proof["size"]),
            [bytes.fromhex(item) for item in proof["proof"]],
            bytes.fromhex(proof["root"]),
        )
    except (KeyError, ValueError, TypeError):
        return False
