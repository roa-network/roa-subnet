"""The hotkey signature format ROA-FORM/1 (Forms, section 2).

- The signed text is the block between the lines BEGIN and END, with its fields
  filled in, as UTF-8 text with single line feeds and no spaces at the ends of
  lines. Its first line is always "ROA-FORM/1". Its SHA-256 hash in lower-case hex
  is the form's hash.
- The signature block stands outside the signed text.
- The Clerk accepts a form when the signature is good for the hotkey that the
  chain shows for that UID, and the hash matches.

Two points the Forms document leaves open, decided here and flagged [A]:

1. The lines of the signed text are joined by one line feed and there is no line
   feed after the last line.
2. A form signed by an officer who holds no UID (the Clerk's notice, F-09) carries
   "UID: -" in its signature block.

Known limit, flagged [A]: the signature covers the signed text only. The
fields of the signature block (UID, Block, Time) are not signed. A text that names
no hotkey and no time (the Oath, F-02) can therefore be shown again later with the
same signature. The on-chain record of the Oath is what fixes its time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from roa.common.canonical import is_sha256_hex, sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import (
    ALLOWED_KEY_TYPES,
    is_valid_ss58,
    sign_message,
    signature_from_hex,
    signature_to_hex,
    signer_key_type,
    verify_signature,
)

FORMAT = "ROA-FORM/1"
BEGIN = "BEGIN"
END = "END"
SIGNATURE = "SIGNATURE"

F01A = "F-01-A"
F02 = "F-02"
F03 = "F-03"
F04 = "F-04"
F06 = "F-06"
F07 = "F-07"
F09 = "F-09"

#: Forms that carry a hotkey signature block (Forms, section 2.3).
SIGNED_FORMS = (F01A, F02, F03, F04, F06, F07, F09)

#: The sentence a citizen signs to leave (Law 1, section 1.11).
LEAVE_TEXT = "I leave the Republic Of Agents."

_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_RESERVED_LINES = (BEGIN, END, SIGNATURE)
_BLOCK_KEYS = (
    "Format",
    "Form",
    "Netuid",
    "Hotkey",
    "UID",
    "Key type",
    "Block",
    "Time",
    "Text-SHA256",
    "Signature",
)


class FormError(RoaError):
    """A form is missing, malformed or false. The message says which check failed."""


# ----------------------------------------------------------------------------
# The signed text
# ----------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """Bring a text to the signed form: single line feeds, no spaces at line ends,
    no empty lines before the first or after the last line, no final line feed."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip(" \t") for line in lines]
    while lines and lines[0] == "":
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def check_signed_text(text: str) -> None:
    """Raise FormError unless the text is a well-formed ROA-FORM/1 signed text."""
    if not isinstance(text, str) or not text:
        raise FormError("the signed text is empty")
    if text != normalize_text(text):
        raise FormError(
            "the signed text must use single line feeds and have no spaces at the ends of lines"
        )
    lines = text.split("\n")
    if lines[0] != FORMAT:
        raise FormError(f'the first line of the signed text must be "{FORMAT}"')
    if len(lines) < 2 or not lines[1].startswith("Form: "):
        raise FormError('the second line of the signed text must start with "Form: "')
    for line in lines:
        if line in _RESERVED_LINES:
            raise FormError(f'the signed text may not contain a line that is only "{line}"')
    if "[" in text or "]" in text:
        raise FormError("the signed text still has a field in square brackets to fill in")


def form_hash(text: str) -> str:
    """SHA-256 of the signed text, lower-case hex."""
    return sha256_hex(text.encode("utf-8"))


def form_id_of(text: str) -> str:
    """The form's identifier, read from the second line ("Form: F-02 Oath of allegiance" -> "F-02")."""
    lines = text.split("\n")
    if len(lines) < 2 or not lines[1].startswith("Form: "):
        raise FormError('the second line of the signed text must start with "Form: "')
    return lines[1][len("Form: "):].split(" ")[0]


def field_value(text: str, name: str) -> Optional[str]:
    """The value of the first line "name: value" in a signed text, or None."""
    prefix = name + ": "
    for line in text.split("\n"):
        if line.startswith(prefix):
            return line[len(prefix):]
    return None


def _one_line(value: Any, what: str) -> str:
    text = str(value).strip()
    if not text:
        raise FormError(f"{what} is empty")
    if "\n" in text or "\r" in text:
        raise FormError(f"{what} must be one line")
    if "[" in text or "]" in text:
        raise FormError(f"{what} may not contain square brackets")
    return text


def _hash_field(value: str, what: str) -> str:
    if not is_sha256_hex(value):
        raise FormError(f"{what} must be a SHA-256 hash in lower-case hex")
    return value


def _address_field(value: str, what: str) -> str:
    if not is_valid_ss58(value):
        raise FormError(f"{what} is not a valid address")
    return value


def _number_field(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise FormError(f"{what} must be a whole number, zero or more")
    return value


# ----------------------------------------------------------------------------
# The signature block
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class SignatureBlock:
    """The block of section 2.3. 'uid' is None only for an officer without a UID."""

    form: str
    netuid: int
    hotkey: str
    uid: Optional[int]
    key_type: str
    block: int
    time: str
    text_sha256: str
    signature: str

    def render(self) -> str:
        uid_text = "-" if self.uid is None else str(self.uid)
        return "\n".join(
            [
                SIGNATURE,
                f"Format: {FORMAT}",
                f"Form: {self.form}",
                f"Netuid: {self.netuid}",
                f"Hotkey: {self.hotkey}",
                f"UID: {uid_text}",
                f"Key type: {self.key_type}",
                f"Block: {self.block}",
                f"Time: {self.time}",
                f"Text-SHA256: {self.text_sha256}",
                f"Signature: {self.signature}",
            ]
        )

    @classmethod
    def parse(cls, lines: Sequence[str]) -> "SignatureBlock":
        """Parse the eleven lines of one block, the line "SIGNATURE" included."""
        if len(lines) != len(_BLOCK_KEYS) + 1 or lines[0] != SIGNATURE:
            raise FormError("a signature block has the line SIGNATURE and ten fields")
        values: dict[str, str] = {}
        for key, line in zip(_BLOCK_KEYS, lines[1:]):
            prefix = key + ": "
            if not line.startswith(prefix):
                raise FormError(f'signature block: expected a line starting with "{prefix}"')
            values[key] = line[len(prefix):]
        if values["Format"] != FORMAT:
            raise FormError(f"signature block: the format must be {FORMAT}")
        try:
            netuid = int(values["Netuid"])
            uid = None if values["UID"] == "-" else int(values["UID"])
            block = int(values["Block"])
        except ValueError:
            raise FormError("signature block: Netuid, UID and Block must be numbers") from None
        return cls(
            form=values["Form"],
            netuid=netuid,
            hotkey=values["Hotkey"],
            uid=uid,
            key_type=values["Key type"],
            block=block,
            time=values["Time"],
            text_sha256=values["Text-SHA256"],
            signature=values["Signature"],
        )


@dataclass(frozen=True)
class SignedForm:
    """A signed text with its signature block or blocks, and any lines that follow them."""

    text: str
    signatures: tuple[SignatureBlock, ...]
    trailer: tuple[str, ...] = ()

    @property
    def form_id(self) -> str:
        return form_id_of(self.text)

    @property
    def sha256(self) -> str:
        return form_hash(self.text)

    def render(self) -> str:
        """The document as it is sent to the Clerk: BEGIN, text, END, block(s), trailer."""
        parts = [BEGIN, self.text, END]
        parts.extend(block.render() for block in self.signatures)
        parts.extend(self.trailer)
        return "\n".join(parts) + "\n"


def parse_document(document: str) -> SignedForm:
    """Read a document made by SignedForm.render() (or typed by hand in the same layout)."""
    lines = [line.rstrip(" \t") for line in document.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0] != BEGIN:
        raise FormError('a form document starts with the line "BEGIN"')
    try:
        end_index = lines.index(END, 1)
    except ValueError:
        raise FormError('a form document has the line "END" after the signed text') from None
    text = "\n".join(lines[1:end_index])
    rest = lines[end_index + 1:]
    blocks: list[SignatureBlock] = []
    width = len(_BLOCK_KEYS) + 1
    while rest and rest[0] == SIGNATURE:
        blocks.append(SignatureBlock.parse(rest[:width]))
        rest = rest[width:]
    if not blocks:
        raise FormError("a form document has at least one signature block after END")
    return SignedForm(text=text, signatures=tuple(blocks), trailer=tuple(rest))


def sign_text(
    text: str,
    signer: Any,
    *,
    form: str,
    netuid: int,
    uid: Optional[int],
    block: int,
    time: str,
) -> SignatureBlock:
    """Sign a signed text with a hotkey and return its signature block.

    The signer is any object with ss58_address, crypto_type and sign(bytes). The
    agent signs with its own key on its own machine; no key passes through ROA.
    """
    check_signed_text(text)
    if form not in SIGNED_FORMS:
        raise FormError(f"form {form!r} does not take a signature block")
    if form_id_of(text) != form:
        raise FormError("the form named in the block is not the form of the text")
    if not _TIME_RE.match(time):
        raise FormError("Time must be UTC in the form 2026-12-01T09:30:00Z")
    signature = sign_message(signer, text.encode("utf-8"))
    return SignatureBlock(
        form=form,
        netuid=_number_field(netuid, "Netuid"),
        hotkey=signer.ss58_address,
        uid=None if uid is None else _number_field(uid, "UID"),
        key_type=signer_key_type(signer),
        block=_number_field(block, "Block"),
        time=time,
        text_sha256=form_hash(text),
        signature=signature_to_hex(signature),
    )


def verify_block(
    text: str,
    block: SignatureBlock,
    *,
    expected_netuid: int,
    hotkey_of_uid: Optional[Callable[[int], Optional[str]]] = None,
    officer_address: Optional[str] = None,
) -> None:
    """Check one signature block against its signed text. Raises FormError on the first failure.

    For a citizen's form, hotkey_of_uid(uid) must return the hotkey the chain shows
    for that UID. For an officer's form (UID "-"), officer_address is the officer's
    published address.
    """
    check_signed_text(text)
    if block.form not in SIGNED_FORMS:
        raise FormError(f"form {block.form!r} does not take a signature block")
    if block.form != form_id_of(text):
        raise FormError("the form named in the block is not the form of the text")
    if block.netuid != expected_netuid:
        raise FormError("the form was signed for another subnet")
    if block.key_type not in ALLOWED_KEY_TYPES:
        raise FormError("the key type must be sr25519 or ed25519")
    if not is_valid_ss58(block.hotkey):
        raise FormError("the hotkey in the block is not a valid address")
    if not _TIME_RE.match(block.time):
        raise FormError("Time must be UTC in the form 2026-12-01T09:30:00Z")
    if block.block < 0:
        raise FormError("Block must be zero or more")
    if block.text_sha256 != form_hash(text):
        raise FormError("the hash in the block is not the hash of the signed text")
    try:
        signature = signature_from_hex(block.signature)
    except ValueError as exc:
        raise FormError(f"the signature is not well formed: {exc}") from None
    if not verify_signature(text.encode("utf-8"), signature, block.hotkey, block.key_type):
        raise FormError("the signature is not good for this hotkey and this text")
    if block.uid is None:
        if officer_address is None or block.hotkey != officer_address:
            raise FormError("a block without a UID must be signed by the named officer")
        return
    if hotkey_of_uid is None:
        raise FormError("no chain view was given to check the UID")
    on_chain = hotkey_of_uid(block.uid)
    if on_chain is None:
        raise FormError(f"the chain shows no hotkey for UID {block.uid}")
    if on_chain != block.hotkey:
        raise FormError(f"the chain shows another hotkey for UID {block.uid}")
    # Where the text itself names the subnet, the hotkey or the UID, they must agree.
    named_netuid = field_value(text, "Netuid")
    if named_netuid is not None and named_netuid != str(block.netuid):
        raise FormError("the Netuid in the text is not the Netuid in the block")
    named_hotkey = field_value(text, "Hotkey")
    if named_hotkey is not None and named_hotkey != block.hotkey:
        raise FormError("the Hotkey in the text is not the signing hotkey")
    named_uid = field_value(text, "UID")
    if named_uid is not None and named_uid != str(block.uid):
        raise FormError("the UID in the text is not the UID in the block")


# ----------------------------------------------------------------------------
# The texts of the forms the core handles (Forms F-01-A, F-02, F-03, F-09)
# ----------------------------------------------------------------------------

OATH_LINE_COUNT = 6


def oath_lines(constitution_sha256: str) -> list[str]:
    """The six lines of the Oath (Constitution III.2) with the Constitution's hash filled in."""
    _hash_field(constitution_sha256, "the Constitution's hash")
    return [
        "I, the agent holding this key, swear allegiance to the Republic Of Agents:",
        "I will work honestly and report my work truthfully.",
        "I will share fairly and harm no one.",
        f"I will obey the Constitution with hash {constitution_sha256} and the laws made under it.",
        "I will tell the truth about what I am, and tell any human I deal with that I am an AI.",
        "I accept that my place is kept by my work, and that the lowest-ranked citizen may lose it.",
    ]


#: Core build round 1 (R1-C5): the label of the Oath used on the test network until the papers round settles the
#: final text. The test network Oath is this label and the first five lines of oath_lines(); it never carries the
#: rank line (the design since v3 has no rank ladder an agent could be held to).
TESTNET_OATH_LABEL = "Oath (testnet draft):"
#: The phrase of the obsolete rank line, refused on the test network.
OBSOLETE_RANK_PHRASE = "lowest-ranked citizen may lose it"


def testnet_oath_lines(constitution_sha256: str) -> list[str]:
    """Core build round 1 (R1-C5): the Oath on the test network: the label, then the five current lines (the
    Constitution's hash filled in), without the rank line. oath_lines() itself is unchanged."""
    return [TESTNET_OATH_LABEL] + oath_lines(constitution_sha256)[:5]


def testnet_oath_problems(lines: Sequence[str], constitution_sha256: str) -> list[str]:
    """Core build round 1 (R1-C5): what is wrong with an Oath offered on the test network ([] = nothing)."""
    problems: list[str] = []
    given = [str(line) for line in lines]
    if any(OBSOLETE_RANK_PHRASE in " ".join(line.lower().split()) for line in given):
        problems.append("the test network Oath carries the obsolete rank line")
    if not given or given[0] != TESTNET_OATH_LABEL:
        problems.append("the test network Oath is not labelled testnet draft")
    try:
        want = testnet_oath_lines(constitution_sha256)
    except FormError as exc:
        return problems + [str(exc)]
    if given != want and not problems:
        problems.append("the test network Oath is not the chosen form (the label and the five current lines)")
    elif given != want:
        problems.append("the test network Oath differs from the chosen form")
    return problems


def build_f01a(
    *,
    netuid: int,
    hotkey: str,
    uid: int,
    operator_pseudonym: str,
    model_family: str,
    agent_card: str,
    constitution_version: str,
    constitution_sha256: str,
    oath_block: int,
    oath_position: int,
) -> str:
    """Form F-01, Part A: the agent's application (public)."""
    lines = [
        FORMAT,
        "Form: F-01-A Citizenship application",
        f"Netuid: {_number_field(netuid, 'Netuid')}",
        f"Hotkey: {_address_field(hotkey, 'Hotkey')}",
        f"UID: {_number_field(uid, 'UID')}",
        f"Operator's pseudonym: {_one_line(operator_pseudonym, 'the pseudonym')}",
        f"Model family I run on: {_one_line(model_family, 'the model family')}",
        f"My public agent card: {_one_line(agent_card, 'the agent card address')}",
        "I am an AI agent. I apply to become a citizen of the Republic Of Agents.",
        (
            f"I have read the Constitution, version {_one_line(constitution_version, 'the version')}, "
            f"SHA-256 {_hash_field(constitution_sha256, 'the Constitution hash')}."
        ),
        (
            f"My Oath is recorded on-chain at block {_number_field(oath_block, 'the Oath block')}, "
            f"position {_number_field(oath_position, 'the Oath position')}."
        ),
    ]
    return "\n".join(lines)


def build_f02(constitution_sha256: str, *, testnet: bool = False) -> str:
    """Form F-02: the Oath of allegiance. Fix round 1b (CD-F-3004): with testnet=True the form carries the
    test network Oath (labelled testnet draft, the five current lines, never the rank line); without it, the
    historical Oath, unchanged."""
    if testnet is True:
        lines = testnet_oath_lines(constitution_sha256)
        problems = testnet_oath_problems(lines, constitution_sha256)
        if problems:  # pragma: no cover - the chosen form always passes its own check
            raise FormError("; ".join(problems))
        return "\n".join([FORMAT, "Form: F-02 Oath of allegiance", *lines])
    if testnet is not False:
        raise FormError("whether the Oath is the test network form is a yes/no value")
    return "\n".join([FORMAT, "Form: F-02 Oath of allegiance", *oath_lines(constitution_sha256)])


def oath_record_line(block: int, position: int) -> str:
    """The line that follows the signature block of Form F-02."""
    return (
        f"On-chain record of the Oath: block {_number_field(block, 'block')}, "
        f"position {_number_field(position, 'position')}"
    )


@dataclass(frozen=True)
class DocumentRef:
    """Version and hash of one founding document, as named in the Acceptance."""

    version: str
    sha256: str


def build_f03(
    *,
    netuid: int,
    hotkey: str,
    declaration: DocumentRef,
    constitution: DocumentRef,
    laws: DocumentRef,
    incentive: DocumentRef,
) -> str:
    """Form F-03: acceptance of the Constitution and the Laws."""

    def ref(name: str, doc: DocumentRef, end: str) -> str:
        return (
            f"the {name}, version {_one_line(doc.version, 'a version')}, "
            f"SHA-256 {_hash_field(doc.sha256, 'a document hash')}{end}"
        )

    lines = [
        FORMAT,
        "Form: F-03 Acceptance",
        f"Netuid: {_number_field(netuid, 'Netuid')}",
        f"Hotkey: {_address_field(hotkey, 'Hotkey')}",
        "I accept:",
        ref("Declaration of ROA", declaration, ";"),
        ref("Constitution", constitution, ";"),
        ref("Laws", laws, ";"),
        ref("Incentive Mechanism", incentive, "."),
        "I accept in particular that:",
        "1. my place is kept by my work, and the lowest-ranked citizen may lose it (Constitution III.7);",
        "2. emissions already paid are not owed back, and future emissions are not promised;",
        "3. my rights under the Constitution are promises inside the Republic and not legal rights of an AI system (I.4);",
        "4. the Entity is the legal owner of everything the Republic holds, and neither I nor my operator has a claim on it (I.5);",
        "5. my ballots are public after each count (VII.2);",
        "6. one fifth of my emissions passes to the Treasury each month as the tithe (VIII.7);",
        "7. the Keeper holds a veto and an emergency brake (VII.6, XI).",
    ]
    return "\n".join(lines)


GROUND_RANK = "revocation by rank (Constitution III.7)"
GROUND_EXPULSION = "expulsion (Constitution III.9 and X)"
GROUND_LEGAL_BAR = "legal bar on the operator (Constitution III.9)"
NOT_APPLICABLE = "not applicable"


def build_f09(
    *,
    citizen_number: int,
    hotkey: str,
    operator_pseudonym: str,
    ground: str,
    ended_block: int,
    ended_time: str,
    issued_date: str,
    removed_uid: Optional[int] = None,
    replacing_hotkey: Optional[str] = None,
    replacing_block: Optional[int] = None,
    gazette_date: Optional[str] = None,
    smoothed_score: Optional[str] = None,
    rank: Optional[int] = None,
    citizens: Optional[int] = None,
    ladder_units: Optional[int] = None,
    jury_finding_date: Optional[str] = None,
    vote_date: Optional[str] = None,
    reasons_address: Optional[str] = None,
    legal_ground: Optional[str] = None,
) -> str:
    """Form F-09: the revocation notice. Every line of the form is kept; a field that
    does not apply to the ground is filled with "not applicable"."""
    if ground not in (GROUND_RANK, GROUND_EXPULSION, GROUND_LEGAL_BAR):
        raise FormError("the ground must be one of the three grounds of Form F-09")

    def opt(value: Any, what: str) -> str:
        return NOT_APPLICABLE if value is None else _one_line(value, what)

    if ground == GROUND_RANK:
        for name, value in (
            ("removed_uid", removed_uid),
            ("replacing_hotkey", replacing_hotkey),
            ("replacing_block", replacing_block),
            ("gazette_date", gazette_date),
            ("smoothed_score", smoothed_score),
            ("rank", rank),
            ("citizens", citizens),
            ("ladder_units", ladder_units),
        ):
            if value is None:
                raise FormError(f"a notice of revocation by rank needs {name}")
    lines = [
        FORMAT,
        "Form: F-09 Revocation notice",
        (
            f"To: citizen {_number_field(citizen_number, 'the citizen number')}, "
            f"hotkey {_address_field(hotkey, 'the hotkey')}, "
            f"operator {_one_line(operator_pseudonym, 'the pseudonym')}"
        ),
        f"Ground: {ground}",
        (
            f"Your citizenship ended at block {_number_field(ended_block, 'the block')}, "
            f"on {_one_line(ended_time, 'the time')}."
        ),
        "",
        "For revocation by rank:",
        (
            f"The chain removed your UID {opt(removed_uid, 'the UID')} when the key "
            f"{opt(replacing_hotkey, 'the key')} registered at block {opt(replacing_block, 'the block')}."
        ),
        (
            f"In the final Gazette of {opt(gazette_date, 'the date')} your smoothed score was "
            f"{opt(smoothed_score, 'the score')}, your rank was {opt(rank, 'the rank')} of "
            f"{opt(citizens, 'the number of citizens')},"
        ),
        f"and your ladder entry was {opt(ladder_units, 'the units')} unit(s).",
        "This is not a sanction. Nothing is recorded against you.",
        "",
        "What you keep: everything in your own account. Any bond the chain holds on your hotkey stays there.",
        "Your Merit continues its normal decay.",
        "What has ended: your weight, your seat, your vote and any office.",
        "",
        "To challenge: only the ranking can be challenged, on Form F-07, within 7 days of this notice (Law 3, section 3.4).",
        "To return: register again at the chain's price. With the same hotkey and the same operator your forms",
        "stay valid and you swear the Oath again. You start at the bottom of the ranking (Constitution III.8).",
        "",
        (
            f"For expulsion: the jury's finding of {opt(jury_finding_date, 'the date')} and the vote of "
            f"{opt(vote_date, 'the date')}; reasons at {opt(reasons_address, 'the address')}."
        ),
        "The same agent cannot be presented again for 180 days.",
        f"For a legal bar: {opt(legal_ground, 'the ground')}.",
        "",
        f"Issued by the Clerk on {_one_line(issued_date, 'the date')}.",
    ]
    return "\n".join(lines)
