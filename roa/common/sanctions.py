"""The sanctions gate, version 2 (core build round 1, module R1-B).

What the frozen core design asks of it, and what this module does:

- The check is made by a PUBLISHED RULE and by nothing else. The rule names which lists are read, when they are read,
  what counts as a match and what the gate answers on a match. PublishedRule.load accepts a rule document only when
  its sha256 is the published one and every part is present; no entry is ever added to or taken out of a list by
  hand (SanctionsGate.manual_add / manual_remove always refuse). The words of the rule itself are a legal-round point
  and are not written here: this module only enforces that a published, hash-verified rule exists and is applied.
- Address checks read OUR OWN node's data, on the main network AND on the test network alike. A reader that is not
  our own node, a reader that fails, or an answer that is not a plain yes/no is a refusal: the gate never passes
  on missing data. There is no switch that skips a network.
- One declaration from every job poster, buyer, payer, seller and AI-service user, kept as hashes only on the
  'Keys and declarations' page (no raw personal data), valid on every rail and never asked again per act. The
  establishment test: without the declaration nothing is prepared (prepare_after_checks runs the preparation only
  after the declaration and the address check pass).
- The region block applies to real-value rails only; a region block on a zero-value (practice) rail is refused.
- A ban stays a human decision: a ban without a recorded human-decision reference is refused.
- The miner keys of each weight row are checked before the row is signed (check_hotkeys; the validator's side is
  roa.economy.nullweights).

The gate holds no key and moves no value: it answers allow or refuse.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence

from .errors import RoaError

ROLES = frozenset({"job_poster", "buyer", "payer", "seller", "ai_service_user"})
DECLARATION_PAGE = "Keys and declarations"
MATCH_MODES = frozenset({"exact"})
ON_MATCH = frozenset({"refuse"})
RULE_FIELDS = ("version", "lists", "read_when", "match", "on_match", "published_record")

_HASH = re.compile(r"\A0x[0-9a-f]{64}\Z")


class SanctionsRefused(RoaError):
    """The gate refused. reasons lists every reason."""

    def __init__(self, reasons: Sequence[str] | str) -> None:
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("sanctions gate: " + "; ".join(self.reasons))


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason: str = ""


def _refuse(reason: str) -> Decision:
    return Decision(False, reason)


def rule_sha256(document: Mapping[str, Any]) -> str:
    """The sha256 of a rule document in canonical JSON (sorted keys, no spaces), as 0x-hex. Fix round 1b (review L1):
    a document that cannot be written as plain JSON is refused (SanctionsRefused), never a raw TypeError."""
    try:
        text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise SanctionsRefused(f"the rule is not a plain document ({type(exc).__name__})") from None
    return "0x" + hashlib.sha256(text.encode()).hexdigest()


def _clean_text(value: Any) -> bool:
    """Fix round 1b (review L1): non-empty text with no surrounding white space."""
    return isinstance(value, str) and bool(value) and value == value.strip()


@dataclass(frozen=True)
class PublishedRule:
    version: int
    lists: tuple[str, ...]
    read_when: str
    match: str
    on_match: str
    published_record: str
    sha256: str
    #: fix round 1b: True only after verify_publication read the published record back through a trusted
    #: reader on our own node. The digest matching the given hash proves self-consistency only, not publication.
    publication_read: bool = False

    @classmethod
    def load(cls, document: Mapping[str, Any], published_sha256: str) -> "PublishedRule":
        """The rule, only when its hash is the published hash and every part is present and known."""
        if not isinstance(document, Mapping):
            raise SanctionsRefused("the rule is not a document")
        if set(document) != set(RULE_FIELDS):
            raise SanctionsRefused("the rule does not carry exactly its parts")
        digest = rule_sha256(document)
        if not isinstance(published_sha256, str) or digest != published_sha256.lower():
            raise SanctionsRefused("the rule's hash is not the published hash")
        version = document["version"]
        lists = document["lists"]
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise SanctionsRefused("the rule has no version")
        if not isinstance(lists, (list, tuple)) or not lists or not all(_clean_text(x) for x in lists):
            raise SanctionsRefused("the rule names no list to read")
        if len(set(lists)) != len(lists):
            raise SanctionsRefused("the rule names a list twice")
        if not _clean_text(document["read_when"]):
            raise SanctionsRefused("the rule does not say when the lists are read")
        # fix round 1d (R1C-L2): a non-text (possibly unhashable) mode is refused, never a raw TypeError
        if not isinstance(document["match"], str) or document["match"] not in MATCH_MODES:
            raise SanctionsRefused("the rule's match mode is not one this gate applies")
        if not isinstance(document["on_match"], str) or document["on_match"] not in ON_MATCH:
            raise SanctionsRefused("the rule's answer on a match is not a refusal")
        record = document["published_record"]
        if not isinstance(record, str) or not _HASH.fullmatch(record):
            raise SanctionsRefused("the rule names no published record")
        return cls(version, tuple(lists), document["read_when"], document["match"], document["on_match"], record,
                   digest)

    def verify_publication(self, reader: Any) -> "PublishedRule":
        """Fix round 1b: read the published record back on our own node. reader.read_published(record_hash)
        must answer a mapping with source 'own_node', the same record hash and this rule's sha256. Anything else is
        SanctionsRefused. Returns the rule marked publication_read=True."""
        try:
            got = reader.read_published(self.published_record)
        except Exception as exc:  # noqa: BLE001 - no readback = not published
            raise SanctionsRefused(f"the published rule record could not be read back ({type(exc).__name__})") from None
        if (not isinstance(got, Mapping) or got.get("source") != "own_node"
                or got.get("record") != self.published_record or got.get("rule_sha256") != self.sha256):
            raise SanctionsRefused("the published rule record read back on our own node is not this rule")
        return replace(self, publication_read=True)


class ListSource(Protocol):
    """A reader of the lists' data on our own node."""

    own_node: bool
    network: str

    def is_listed(self, address: str, list_id: str) -> bool: ...


class SanctionsGate:
    """Applies one published rule to addresses, read on our own node. Holds no key."""

    def __init__(self, rule: Optional[PublishedRule], source: Optional[ListSource], *,
                 network: Optional[str] = None, require_publication_read: Optional[bool] = None) -> None:
        self._rule = rule
        self._source = source
        # fix round 1b: the network the gate is bound to; the reader must name the same one
        self._network = network
        # fix round 1c: a gate bound to any network but the local chain requires the publication readback unless
        # told otherwise; only an explicit False turns it off (an unbound helper gate keeps the old default)
        if require_publication_read is None:
            require_publication_read = network is not None and network != "local"
        self._require_publication_read = require_publication_read is not False

    @property
    def rule(self) -> Optional[PublishedRule]:
        return self._rule

    def manual_add(self, address: str) -> None:
        raise SanctionsRefused("no entry is added to a list by hand: only the published rule applies")

    def manual_remove(self, address: str) -> None:
        raise SanctionsRefused("no entry is taken out of a list by hand: only the published rule applies")

    def skip_network(self, network: str) -> None:
        raise SanctionsRefused(f"the check is never skipped on {network}: it runs on every network")

    def _setup_problem(self) -> Optional[str]:
        """Fix round 1b (review M2): the gate's own set-up, checked before anything is looked at."""
        rule, source = self._rule, self._source
        if not isinstance(rule, PublishedRule):
            return "no published rule is loaded: nothing is checked, so nothing is allowed"
        if self._require_publication_read and rule.publication_read is not True:
            return "the rule's publication was not read back on our own node: refused"
        if source is None:
            return "no reader of our own node's list data: refused"
        if getattr(source, "own_node", False) is not True:
            return "the list data is not read on our own node: refused"
        network = getattr(source, "network", None)
        if not _clean_text(network):
            return "the reader names no network: refused"
        if self._network is not None and network != self._network:
            return f"the reader is for network {network!r}, not {self._network!r}: refused"
        return None

    def check_address(self, address: Any) -> Decision:
        problem = self._setup_problem()
        if problem:
            return _refuse(problem)
        rule, source = self._rule, self._source
        if not _clean_text(address):
            return _refuse("no address to check")
        for list_id in rule.lists:
            try:
                answer = source.is_listed(address, list_id)
            except Exception as exc:  # noqa: BLE001 - a reader that fails refuses (fail closed)
                return _refuse(f"our own node gave no answer for list {list_id} ({type(exc).__name__})")
            if answer is True:
                return _refuse(f"{address} matches list {list_id} under the published rule")
            if answer is not False:
                return _refuse(f"our own node's answer for list {list_id} is not readable")
        return Decision(True, "no match under the published rule")

    def check_hotkeys(self, hotkeys: Iterable[str]) -> Decision:
        """The miner keys of a weight row, all of them; the first refusal names its key. Fix round 1b (review M2): an
        unconfigured gate refuses even an empty list; a bare string (or bytes) is refused, never read letter by
        letter; an unreadable list is refused. A configured gate with nothing to check answers allow (a weight row
        always names at least one key, the burn row included, so the sender never hands an empty list)."""
        problem = self._setup_problem()
        if problem:
            return _refuse(problem)
        if hotkeys is None or isinstance(hotkeys, (str, bytes, bytearray, memoryview, Mapping)):
            return _refuse("the keys to check are not a list of addresses")
        try:
            keys = list(hotkeys)
        except TypeError:
            return _refuse("the keys to check are not a list of addresses")
        for hotkey in keys:
            decision = self.check_address(hotkey)
            if not decision.allow:
                return Decision(False, f"{hotkey}: {decision.reason}")
        return Decision(True, "every key passed")


class RefusingGate:
    """Fix round 1c: what the real sender holds when its sanctions gate cannot be set up: it refuses everything,
    naming why. Holds no key."""

    rule = None

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def check_address(self, address: Any) -> Decision:
        return _refuse(self.reason)

    def check_hotkeys(self, hotkeys: Any) -> Decision:
        return _refuse(self.reason)


#: Fix round 1c: the file in a network's data folder that holds the published rule and its published hash:
#: {"rule": <the rule document>, "published_sha256": "0x..."}.
RULE_FILE_NAME = "sanctions-rule.json"


def gate_for_network(network: Any, rule_file: Any, reader: Any) -> Any:
    """Fix round 1c: the sanctions gate of the real (non-local) sender. The rule is read from rule_file and loaded
    only when its hash is the published hash; its publication is read back on our own node through reader (which
    must also be the own-node reader of the lists' data for this same network); the gate is bound to network and
    requires that readback. Anything missing or wrong gives a RefusingGate (fail closed), never an exception."""
    if not _clean_text(network):
        return RefusingGate("the sender names no network: refused")
    try:
        with open(rule_file, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError, TypeError) as exc:
        return RefusingGate(f"no published sanctions rule could be read ({type(exc).__name__}): refused")
    if not isinstance(document, Mapping) or set(document) != {"rule", "published_sha256"}:
        return RefusingGate("the sanctions rule file does not hold exactly the rule and its published hash: refused")
    if reader is None:
        return RefusingGate("no reader of our own node's list data for this network: refused")
    try:
        rule = PublishedRule.load(document["rule"], document["published_sha256"]).verify_publication(reader)
    except SanctionsRefused as exc:
        return RefusingGate("; ".join(exc.reasons))
    return SanctionsGate(rule, reader, network=network, require_publication_read=True)


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH.fullmatch(value))


@dataclass(frozen=True)
class Declaration:
    user_ref: str  # sha256 of the user's reference, never the reference itself
    role: str
    text_sha256: str  # sha256 of the declaration text the user accepted


@dataclass
class DeclarationStore:
    """The declarations on the 'Keys and declarations' page: hashes only, one per user and role, every rail."""

    page: str = DECLARATION_PAGE
    _records: dict[tuple[str, str], Declaration] = field(default_factory=dict)

    def record(self, user_ref: Any, role: Any, text_sha256: Any) -> Declaration:
        if not _is_hash(user_ref):
            raise SanctionsRefused("a declaration names its user by a sha256 hash only (no raw personal data)")
        if not _is_hash(text_sha256):
            raise SanctionsRefused("a declaration names its text by a sha256 hash only (no raw personal data)")
        if not isinstance(role, str) or role not in ROLES:
            raise SanctionsRefused(f"the role {role!r} is not one that declares")
        key = (user_ref, role)
        if key in self._records:
            raise SanctionsRefused("this user already declared for this role: a declaration is not asked again")
        declaration = Declaration(user_ref, role, text_sha256)
        self._records[key] = declaration
        return declaration

    def has(self, user_ref: Any, role: Any) -> bool:
        """Fix round 1b: a declaration counts only when the user is named by a hash, the role is one that
        declares, and the stored record is a Declaration of that same user and role with a hashed text."""
        if not _is_hash(user_ref) or not isinstance(role, str) or role not in ROLES:
            return False
        found = self._records.get((user_ref, role))
        return (isinstance(found, Declaration) and found.user_ref == user_ref and found.role == role
                and _is_hash(found.text_sha256))

    def records(self) -> list[Declaration]:
        return list(self._records.values())


@dataclass(frozen=True)
class Rail:
    name: str
    real_value: bool


def entry_check(gate: SanctionsGate, store: DeclarationStore, *, user_ref: Any, role: Any, rail: Rail,
                address: Any) -> Decision:
    """Entry to a rail or an AI service: the declaration first (the establishment test), then the address."""
    if not isinstance(rail, Rail) or not _clean_text(rail.name) or not isinstance(rail.real_value, bool):
        return _refuse("no rail named")
    if not isinstance(role, str) or role not in ROLES:
        return _refuse(f"the role {role!r} is not one that enters")
    if not isinstance(store, DeclarationStore) or store.page != DECLARATION_PAGE:
        return _refuse("no declaration store on the 'Keys and declarations' page")
    if not _is_hash(user_ref):
        return _refuse("the user is named by a sha256 hash only")
    if not store.has(user_ref, role):
        return _refuse("no declaration on record for this user and role: nothing is prepared")
    if gate is None or not callable(getattr(gate, "check_address", None)):
        return _refuse("no sanctions gate")
    return gate.check_address(address)


def prepare_after_checks(gate: SanctionsGate, store: DeclarationStore, *, user_ref: Any, role: Any, rail: Rail,
                         address: Any, prepare: Callable[[], Any]) -> Any:
    """Runs prepare (a hand-over, an order, a transaction) only after entry_check allows; else SanctionsRefused and
    prepare is never called."""
    decision = entry_check(gate, store, user_ref=user_ref, role=role, rail=rail, address=address)
    if not decision.allow:
        raise SanctionsRefused(decision.reason)
    return prepare()


@dataclass(frozen=True)
class RegionBlock:
    rail: str
    region: str


def region_block(rail: Rail, region: str) -> RegionBlock:
    """A region block, on a real-value rail only."""
    if not isinstance(rail, Rail) or rail.real_value is not True:
        raise SanctionsRefused("a region block applies to real-value rails only")
    if not _clean_text(region):
        raise SanctionsRefused("no region named")
    return RegionBlock(rail.name, region)


@dataclass(frozen=True)
class BanRecord:
    address: str
    human_decision_ref: str


def record_ban(address: str, *, human_decision_ref: Optional[str], decided_by_human: bool) -> BanRecord:
    """A ban is a human decision: refused without a recorded human-decision reference, or when not decided by a human."""
    if decided_by_human is not True:
        raise SanctionsRefused("a ban is a human decision; an automated or unreviewed ban is refused")
    if not _is_hash(human_decision_ref):
        raise SanctionsRefused("a ban needs the reference (sha256) of the recorded human decision")
    if not _clean_text(address):
        raise SanctionsRefused("no address named")
    return BanRecord(address, human_decision_ref)
