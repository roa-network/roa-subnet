"""The Citizen Registry (Law 1) and the Registrar's decision on an application.

What is public and what is not (Law 1, sections 1.3 and 1.6):

- public: citizen number, hotkey, UID, block of the Oath, the operator's pseudonym,
  founder-run or not, has the vote or not, suspended or not, hashes of signed forms;
- confidential: who the operator is. This module holds only an internal operator
  reference ("operator_id"). The operator's legal identity and Parts B to F of
  Form F-01 stay in the Registrar's own files and never enter this code.
  public_list() never returns operator_id.

The Registrar may refuse only on three grounds (Law 1, section 1.5). An
application that Law 1, section 1.1 does not allow at all (a validator, or an agent
run by the Validator Operator) is "not admissible": that is a separate outcome,
so that it is never dressed up as one of the three grounds. [A: a reading, flagged
for the owner.]

Readings flagged [A]:

- "the vote from the 15th day after its Oath": the UTC date of the Oath plus 15 days;
- a returning citizen (same hotkey, same operator) keeps its citizen number.

Oath fix (#6616, CR fix3 point 2; 2026-11-15): a citizen's oath_block is OathCheck.oath_block, on
acceptance and on an Oath renewal - never the block of the hotkey's latest write, which after a vote
is a marked ballot.

CR2 fix (CR2-04; an owner ruling item 3, "renewal records the block named in the newly signed Oath"): ONE
meaning on every path - OathCheck.oath_block is the block named in the signed Oath (Form F-02), whether
verify_oath proved the Oath from the slot, the links or the block reader. The block the Oath commitment
was found in (OathCheck.commitment_block) is never recorded.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence

from roa.common.canonical import is_sha256_hex, sha256_bytes
from roa.common.chain import ChainBackend
from roa.common.errors import RoaError

from .forms import (
    F01A,
    F02,
    F03,
    DocumentRef,
    FormError,
    SignedForm,
    build_f03,
    field_value,
    verify_block,
)
from .oath import OATH_WINDOW_AFTER, SlotLink, verify_oath

STATUS_ACTIVE = "active"
STATUS_LEFT = "left"
STATUS_REVOKED_BY_RANK = "revoked_by_rank"
STATUS_EXPELLED = "expelled"
STATUS_LEGAL_BAR = "legal_bar"
ENDED_STATUSES = (STATUS_LEFT, STATUS_REVOKED_BY_RANK, STATUS_EXPELLED, STATUS_LEGAL_BAR)

OUTCOME_ACCEPTED = "accepted"
OUTCOME_REFUSED = "refused"
OUTCOME_NOT_ADMISSIBLE = "not_admissible"

#: The three grounds of Law 1, section 1.5, in the Law's order.
GROUND_FORM = "a form is missing or false"
GROUND_PROOF_OF_AGENT = "the proof-of-agent check was failed"
GROUND_LEGAL_BAR = "there is a legal bar on the operator"

VOTE_WAIT_DAYS = 15
REOATH_DAYS = 14
EXPULSION_BAR_DAYS = 180
OPERATOR_BAR_DAYS = 90
OPERATOR_ROLL_SHARE = (1, 5)  # one operator: at most 20% of the roll (Law 1, section 1.8)


class RegistryError(RoaError):
    """The Registry was asked to do something its records do not allow."""


class RollImpossible(RegistryError):
    """No roll can meet the 20% limit per operator (fewer than five operator groups)."""


def parse_utc(text: str) -> datetime:
    """Read a time written as 2026-12-01T09:30:00Z."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class DocumentSet:
    """The founding documents in force, as the Acceptance (F-03) names them."""

    declaration: DocumentRef
    constitution: DocumentRef
    laws: DocumentRef
    incentive: DocumentRef


@dataclass
class Citizen:
    number: int
    hotkey: str
    uid: int
    key_type: str
    oath_block: int
    oath_position: int
    oath_time: str
    constitution_sha256: str
    operator_pseudonym: str
    operator_id: str  # confidential: never in public output
    founder_run: bool = False
    founding: bool = False
    suspended: bool = False
    status: str = STATUS_ACTIVE
    form_hashes: dict = field(default_factory=dict)
    model_family: str = ""
    agent_card: str = ""
    returns: int = 0
    ended_block: Optional[int] = None
    ended_time: Optional[str] = None
    ended_ground: Optional[str] = None

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE


@dataclass(frozen=True)
class Application:
    """What the Registrar has in hand when deciding.

    The three forms come from the agent. The other fields are the Registrar's own
    findings; an applicant cannot set them.
    """

    f02: Optional[SignedForm]
    f01a: Optional[SignedForm] = None
    f03: Optional[SignedForm] = None
    operator_id: str = ""
    operator_forms_on_file: bool = False
    proof_of_agent_passed: bool = False
    legal_bar: bool = False
    founder_run: bool = False
    founding: bool = False
    run_by_validator_operator: bool = False
    oath_position: int = 0
    oath_links: tuple = ()


@dataclass(frozen=True)
class Decision:
    outcome: str
    ground: Optional[str] = None
    detail: Optional[str] = None
    citizen_number: Optional[int] = None

    @property
    def accepted(self) -> bool:
        return self.outcome == OUTCOME_ACCEPTED

    def public_notice(self) -> dict:
        """What is published: the outcome and its ground (Law 1, section 1.5)."""
        return {"outcome": self.outcome, "ground": self.ground, "detail": self.detail}


#: Fix round 1c (CD-F-3004): the test network subnet whose Oath is the testnet draft.
TESTNET_OATH_NETUID = 615


def oath_testnet_for(network: Any, netuid: Any) -> bool:
    """Fix round 1c (CD-F-3004): True for the test network's subnet 615 (the testnet draft Oath); False for the local
    chain and mainnet (the historical form). RegistryError for an unknown network, a netuid that is not a whole
    number, or another subnet of the test network (no Oath form is specified for it)."""
    from roa.common.config import KNOWN_NETWORKS, NETWORK_TEST

    if not isinstance(network, str) or network not in KNOWN_NETWORKS:
        raise RegistryError(f"no registry for network {network!r}: not a known network")
    if isinstance(netuid, bool) or not isinstance(netuid, int):
        raise RegistryError("no registry without its subnet number")
    if network == NETWORK_TEST:
        if netuid != TESTNET_OATH_NETUID:
            raise RegistryError(f"no Oath form is specified for test network subnet {netuid}: refused")
        return True
    return False


@dataclass
class Registry:
    netuid: int
    documents: DocumentSet
    #: UTC date on which the Constitution now in force entered into force.
    constitution_in_force_from: date
    founding_period: bool = True
    citizens: dict = field(default_factory=dict)  # number -> Citizen
    operator_groups: dict = field(default_factory=dict)  # operator_id -> group id
    barred_agents: dict = field(default_factory=dict)  # hotkey -> ISO date the bar ends
    barred_operators: dict = field(default_factory=dict)  # operator_id -> ISO date the bar ends
    used_leave_signatures: set = field(default_factory=set)
    decisions: list = field(default_factory=list)
    next_number: int = 1
    #: fix round 1b (CD-F-3004): True for the test network registry: every Oath it checks is the testnet
    #: draft form (no rank line); False keeps the historical Oath unchanged. Fix round 1c: set from the network by
    #: Registry.for_network, and saved / loaded with the registry.
    oath_testnet: bool = False

    @classmethod
    def for_network(cls, network: Any, **fields: Any) -> "Registry":
        """Fix round 1c (CD-F-3004): the registry of one network, its Oath form chosen by the network and the subnet:
        the test network's subnet 615 takes the testnet draft Oath (never the rank line); the local chain and mainnet
        keep the historical form. Another subnet of the test network has no specified form yet and is refused, as is
        an unknown network or a missing netuid (RegistryError). The form is never set by the caller.

        Fix round 1e (review R1D-L2, [A] OWED / pre-production): this is the in-memory/file Registry boundary; no
        production subnet-615 admission CLI exists in this tree yet (only the local historical demo in
        roa/cli/demo.py)."""
        if "oath_testnet" in fields:
            raise RegistryError("the Oath form follows the network: it is not set by hand")
        return cls(oath_testnet=oath_testnet_for(network, fields.get("netuid")), **fields)

    @classmethod
    def load_for_network(cls, path: str, network: Any) -> "Registry":
        """Fix round 1c: load a saved registry for a network: its saved Oath form must be the one the network and the
        subnet select (a saved testnet form never turns a mainnet registry testnet, a lost or tampered flag never
        turns a 615 registry historical). RegistryError otherwise."""
        registry = cls.load(path)
        if registry.oath_testnet is not oath_testnet_for(network, registry.netuid):
            raise RegistryError("the saved registry's Oath form is not the one this network selects: refused")
        return registry

    def oath_commitment_info(self) -> dict:
        """Fix round 1c: the Oath commitment of this registry's network (testnet draft on the test network)."""
        from .oath import oath_commitment_info

        return oath_commitment_info(self.constitution_sha256, testnet=self.oath_testnet)

    def f02_text(self) -> str:
        """Fix round 1c: Form F-02 as this registry's network asks it (testnet draft on the test network)."""
        from .forms import build_f02

        return build_f02(self.constitution_sha256, testnet=self.oath_testnet)

    # -- lookups --------------------------------------------------------------

    @property
    def constitution_sha256(self) -> str:
        return self.documents.constitution.sha256

    def by_hotkey(self, hotkey: str) -> Optional[Citizen]:
        """The record of a hotkey: the active one if there is one, else the latest."""
        matches = [citizen for citizen in self.citizens.values() if citizen.hotkey == hotkey]
        if not matches:
            return None
        active = [citizen for citizen in matches if citizen.is_active]
        if active:
            return active[0]
        return max(matches, key=lambda citizen: citizen.number)

    def active(self) -> list[Citizen]:
        return [c for c in sorted(self.citizens.values(), key=lambda c: c.number) if c.is_active]

    def key_type_of(self, hotkey: str) -> Optional[str]:
        """Key type of an active citizen's hotkey (for signed requests), else None."""
        citizen = self.by_hotkey(hotkey)
        return citizen.key_type if citizen is not None and citizen.is_active else None

    def group_of(self, operator_id: str) -> str:
        """Related operators count as one (Law 1, section 1.8)."""
        return self.operator_groups.get(operator_id, operator_id)

    # -- the application ------------------------------------------------------

    def apply(
        self,
        application: Application,
        *,
        chain: ChainBackend,
        now: datetime,
        validator_hotkeys: Iterable[str] = (),
    ) -> Decision:
        """Decide one application and record the decision."""
        decision = self._decide(application, chain=chain, now=now,
                                validator_hotkeys=set(validator_hotkeys))
        self.decisions.append({"time": format_utc(now), **decision.public_notice(),
                               "citizen_number": decision.citizen_number})
        return decision

    def _decide(
        self, application: Application, *, chain: ChainBackend, now: datetime, validator_hotkeys: set
    ) -> Decision:
        def refused(ground: str, detail: str) -> Decision:
            return Decision(OUTCOME_REFUSED, ground, detail)

        f02 = application.f02
        if f02 is None or not f02.signatures:
            return refused(GROUND_FORM, "Form F-02 (the Oath) is missing")
        hotkey = f02.signatures[0].hotkey
        today = now.astimezone(timezone.utc).date()

        # Law 1, section 1.1: who may become a citizen at all.
        if hotkey in validator_hotkeys:
            return Decision(OUTCOME_NOT_ADMISSIBLE, None, "a validator cannot be a citizen")
        if application.run_by_validator_operator:
            return Decision(
                OUTCOME_NOT_ADMISSIBLE, None,
                "an agent run by the Validator Operator cannot be a citizen",
            )
        existing = self.by_hotkey(hotkey)
        if existing is not None and existing.is_active:
            return Decision(OUTCOME_NOT_ADMISSIBLE, None, "this hotkey is already a citizen")
        if not application.operator_id:
            return refused(GROUND_FORM, "the operator's declaration (Form F-01, Part B) is missing")

        # Bars after an expulsion (Law 3, section 3.7).
        agent_bar = self.barred_agents.get(hotkey)
        if agent_bar is not None and today < date.fromisoformat(agent_bar):
            return refused(GROUND_FORM, f"the same agent cannot be presented again before {agent_bar}")
        operator_bar = self.barred_operators.get(application.operator_id)
        if operator_bar is not None and today < date.fromisoformat(operator_bar):
            return refused(
                GROUND_FORM, f"applications of this operator are refused until {operator_bar}"
            )

        # Ground 1: the forms.
        returning = (
            existing is not None
            and existing.operator_id == application.operator_id
            and existing.status in (STATUS_LEFT, STATUS_REVOKED_BY_RANK)
        )
        try:
            oath = verify_oath(
                f02,
                netuid=self.netuid,
                constitution_in_force=self.constitution_sha256,
                chain=chain,
                links=tuple(application.oath_links),
                testnet=self.oath_testnet,
            )
            uid_hotkeys = chain.uid_hotkeys(self.netuid)
            form_hashes = {F02: f02.sha256}
            f01a = application.f01a
            f03 = application.f03
            if f01a is None:
                if not returning or F01A not in existing.form_hashes:
                    raise FormError("Form F-01, Part A (the application) is missing")
                form_hashes[F01A] = existing.form_hashes[F01A]
            else:
                self._check_f01a(f01a, oath.hotkey, oath.uid, uid_hotkeys)
                form_hashes[F01A] = f01a.sha256
            if f03 is None:
                if (
                    not returning
                    or F03 not in existing.form_hashes
                    or existing.constitution_sha256 != self.constitution_sha256
                ):
                    raise FormError("Form F-03 (the Acceptance) is missing")
                form_hashes[F03] = existing.form_hashes[F03]
            else:
                self._check_f03(f03, oath.hotkey, uid_hotkeys)
                form_hashes[F03] = f03.sha256
            if not application.operator_forms_on_file:
                raise FormError("the operator's signed forms (F-01 Parts B to F, F-03) are not on file")
        except FormError as exc:
            return refused(GROUND_FORM, str(exc))

        # Ground 2: proof of agent. Ground 3: legal bar.
        if not application.proof_of_agent_passed:
            return refused(GROUND_PROOF_OF_AGENT, "the proof-of-agent check was not passed")
        if application.legal_bar:
            return refused(GROUND_LEGAL_BAR, None)

        block = f02.signatures[0]
        # CR2-04 (an owner ruling item 3): the block named in the signed Oath, on every path (verify_oath sets
        # OathCheck.oath_block to it) - never the block of a later write, such as a ballot, in the slot.
        oath_block = oath.oath_block if oath.oath_block is not None else block.block
        pseudonym = (
            field_value(f01a.text, "Operator's pseudonym") if f01a is not None
            else existing.operator_pseudonym
        )
        if returning:
            citizen = existing
            citizen.returns += 1
            citizen.status = STATUS_ACTIVE
            citizen.suspended = False
            citizen.ended_block = citizen.ended_time = citizen.ended_ground = None
        else:
            citizen = Citizen(
                number=self.next_number,
                hotkey=oath.hotkey,
                uid=oath.uid,
                key_type=block.key_type,
                oath_block=oath_block,
                oath_position=application.oath_position,
                oath_time=format_utc(now),
                constitution_sha256=self.constitution_sha256,
                operator_pseudonym=pseudonym or "",
                operator_id=application.operator_id,
            )
            self.next_number += 1
            self.citizens[citizen.number] = citizen
        citizen.uid = oath.uid
        citizen.key_type = block.key_type
        citizen.oath_block = oath_block
        citizen.oath_position = application.oath_position
        citizen.oath_time = format_utc(now)
        citizen.constitution_sha256 = self.constitution_sha256
        citizen.operator_pseudonym = pseudonym or citizen.operator_pseudonym
        citizen.founder_run = application.founder_run
        citizen.founding = application.founding and not returning
        citizen.form_hashes = form_hashes
        if f01a is not None:
            citizen.model_family = field_value(f01a.text, "Model family I run on") or ""
            citizen.agent_card = field_value(f01a.text, "My public agent card") or ""
        return Decision(OUTCOME_ACCEPTED, None, None, citizen.number)

    def _check_f01a(self, form: SignedForm, hotkey: str, uid: int, uid_hotkeys: Mapping) -> None:
        if form.form_id != F01A or len(form.signatures) != 1:
            raise FormError("Form F-01, Part A is not well formed")
        block = form.signatures[0]
        verify_block(form.text, block, expected_netuid=self.netuid, hotkey_of_uid=uid_hotkeys.get)
        if block.hotkey != hotkey or block.uid != uid:
            raise FormError("Form F-01, Part A is signed by another hotkey than the Oath")
        constitution = self.documents.constitution
        expected = (
            f"I have read the Constitution, version {constitution.version}, "
            f"SHA-256 {constitution.sha256}."
        )
        if expected not in form.text.split("\n"):
            raise FormError("Form F-01, Part A does not name the Constitution in force")

    def _check_f03(self, form: SignedForm, hotkey: str, uid_hotkeys: Mapping) -> None:
        if form.form_id != F03 or len(form.signatures) != 1:
            raise FormError("Form F-03 is not well formed")
        block = form.signatures[0]
        verify_block(form.text, block, expected_netuid=self.netuid, hotkey_of_uid=uid_hotkeys.get)
        if block.hotkey != hotkey:
            raise FormError("Form F-03 is signed by another hotkey than the Oath")
        expected = build_f03(
            netuid=self.netuid,
            hotkey=hotkey,
            declaration=self.documents.declaration,
            constitution=self.documents.constitution,
            laws=self.documents.laws,
            incentive=self.documents.incentive,
        )
        if form.text != expected:
            raise FormError("Form F-03 does not accept the documents in force, word for word")

    # -- the Oath again (Law 2, sections 2.8 and 2.9) --------------------------

    def new_constitution(self, documents: DocumentSet, in_force_from: date) -> None:
        """A new Constitution enters into force. Citizens have 14 days to swear again."""
        if not is_sha256_hex(documents.constitution.sha256):
            raise RegistryError("the Constitution's hash is not a SHA-256 hash")
        self.documents = documents
        self.constitution_in_force_from = in_force_from

    def renew_oath(
        self,
        f02: SignedForm,
        f03: SignedForm,
        *,
        chain: ChainBackend,
        now: datetime,
        links: Sequence[SlotLink] = (),
        oath_position: int = 0,
    ) -> Citizen:
        """Record a citizen's new Oath and Acceptance for the Constitution in force.

        CR3-FIX (7): an Oath renewal is proven only by a NEW Oath. The newly signed Form F-02 must name
        a block after the recorded Oath block P (#6636 item 3: the renewal records that newly named
        block), and the Oath commitment that proves it must be written after P - or, when the
        Constitution's hash is unchanged (the earlier Oath carries the same hash), after
        P + OATH_WINDOW_AFTER, the latest block at which the earlier Oath can have been written. An
        older Oath with the same hash therefore never proves a renewal; a same-hash renewal sent less
        than one window after P is refused until a later one is on the chain (the short false refusal
        of #6636 item 4)."""
        signatures = list(getattr(f02, "signatures", None) or ())
        signer = signatures[0] if len(signatures) == 1 else None
        previous = self.by_hotkey(signer.hotkey) if signer is not None else None
        not_before: Optional[int] = None
        recorded = previous.oath_block if previous is not None and previous.is_active else None
        if isinstance(recorded, int) and not isinstance(recorded, bool):
            named = getattr(signer, "block", None)
            if isinstance(named, int) and not isinstance(named, bool) and named <= previous.oath_block:
                raise FormError(
                    f"the renewed Oath names block {named}, not after the recorded Oath block {previous.oath_block}: "
                    "an Oath renewal is a newly signed Oath"
                )
            same_hash = previous.constitution_sha256 == self.constitution_sha256
            not_before = previous.oath_block + (OATH_WINDOW_AFTER if same_hash else 0)
        oath = verify_oath(f02, netuid=self.netuid, constitution_in_force=self.constitution_sha256,
                           chain=chain, links=tuple(links), not_before_block=not_before, testnet=self.oath_testnet)
        citizen = self.by_hotkey(oath.hotkey)
        if citizen is None or not citizen.is_active:
            raise RegistryError("only a citizen can renew its Oath")
        self._check_f03(f03, oath.hotkey, chain.uid_hotkeys(self.netuid))
        citizen.constitution_sha256 = self.constitution_sha256
        citizen.form_hashes[F02] = f02.sha256
        citizen.form_hashes[F03] = f03.sha256
        citizen.oath_position = oath_position
        # CR2-04 (an owner ruling item 3): the block named in the newly signed Oath (verify_oath), not the slot's
        # latest write.
        if oath.oath_block is not None:
            citizen.oath_block = oath.oath_block
        return citizen

    def oath_in_good_standing(self, citizen: Citizen, today: date) -> bool:
        """The Oath names the Constitution in force, or the 14 days to swear again still run."""
        if citizen.constitution_sha256 == self.constitution_sha256:
            return True
        return today <= self.constitution_in_force_from + timedelta(days=REOATH_DAYS)

    # -- rights ---------------------------------------------------------------

    def has_vote(self, citizen: Citizen, today: date) -> bool:
        """Law 1, section 1.7 and Law 4, section 4.1."""
        if not citizen.is_active or citizen.suspended:
            return False
        if not self.oath_in_good_standing(citizen, today):
            return False
        if citizen.founding:
            return True
        oath_day = parse_utc(citizen.oath_time).date()
        return today >= oath_day + timedelta(days=VOTE_WAIT_DAYS)

    def forms_on_file(self, citizen: Citizen, today: date) -> bool:
        """Incentive Mechanism 3.3, point 4: F-01 and F-03 on file, Oath naming the Constitution."""
        return (
            F01A in citizen.form_hashes
            and F03 in citizen.form_hashes
            and self.oath_in_good_standing(citizen, today)
        )

    def voters_roll(self, today: date, random_value: Optional[bytes] = None) -> list[str]:
        """Hotkeys with the vote, sorted. After the founding period no operator group
        holds more than 20% of the roll; who stays is drawn from a public random value
        (Law 1, section 1.8)."""
        voters = [c for c in self.active() if self.has_vote(c, today)]
        if self.founding_period:
            return sorted(c.hotkey for c in voters)
        if random_value is None:
            raise RegistryError("after the founding period the roll needs a public random value")
        groups: dict[str, list[Citizen]] = {}
        for citizen in voters:
            groups.setdefault(self.group_of(citizen.operator_id), []).append(citizen)
        for members in groups.values():
            members.sort(key=lambda c: sha256_bytes(random_value + c.hotkey.encode("utf-8")))
        numerator, denominator = OPERATOR_ROLL_SHARE
        while True:
            total = sum(len(members) for members in groups.values())
            if total == 0:
                if voters:
                    raise RollImpossible(
                        "the 20% limit per operator cannot be met: fewer than five operator groups"
                    )
                return []
            cap = total * numerator // denominator
            over = [key for key, members in groups.items() if len(members) > cap]
            if not over:
                break
            for key in over:
                del groups[key][cap:]
        return sorted(c.hotkey for members in groups.values() for c in members)

    # -- output ---------------------------------------------------------------

    def public_list(self, today: date) -> list[dict]:
        """The public part of the Registry (Law 1, section 1.6). No operator identity."""
        rows = []
        for citizen in self.active():
            rows.append(
                {
                    "citizen_number": citizen.number,
                    "hotkey": citizen.hotkey,
                    "uid": citizen.uid,
                    "oath_block": citizen.oath_block,
                    "operator_pseudonym": citizen.operator_pseudonym,
                    "founder_run": citizen.founder_run,
                    "has_vote": self.has_vote(citizen, today),
                    "suspended": citizen.suspended,
                    "form_hashes": dict(sorted(citizen.form_hashes.items())),
                }
            )
        return rows

    def to_dict(self) -> dict:
        """The full record. CONFIDENTIAL: it links hotkeys to operator references."""
        return {
            "netuid": self.netuid,
            "documents": {
                name: asdict(getattr(self.documents, name))
                for name in ("declaration", "constitution", "laws", "incentive")
            },
            "constitution_in_force_from": self.constitution_in_force_from.isoformat(),
            "founding_period": self.founding_period,
            "citizens": [asdict(c) for c in sorted(self.citizens.values(), key=lambda c: c.number)],
            "operator_groups": dict(sorted(self.operator_groups.items())),
            "barred_agents": dict(sorted(self.barred_agents.items())),
            "barred_operators": dict(sorted(self.barred_operators.items())),
            "used_leave_signatures": sorted(self.used_leave_signatures),
            "decisions": list(self.decisions),
            "next_number": self.next_number,
            # fix round 1c: written only when True, so a historical registry file stays byte-identical
            **({"oath_testnet": True} if self.oath_testnet is True else {}),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Registry":
        documents = DocumentSet(**{name: DocumentRef(**ref) for name, ref in data["documents"].items()})
        registry = cls(
            netuid=int(data["netuid"]),
            documents=documents,
            constitution_in_force_from=date.fromisoformat(data["constitution_in_force_from"]),
            founding_period=bool(data["founding_period"]),
        )
        for row in data["citizens"]:
            citizen = Citizen(**row)
            registry.citizens[citizen.number] = citizen
        registry.operator_groups = dict(data.get("operator_groups", {}))
        registry.barred_agents = dict(data.get("barred_agents", {}))
        registry.barred_operators = dict(data.get("barred_operators", {}))
        registry.used_leave_signatures = set(data.get("used_leave_signatures", []))
        registry.decisions = list(data.get("decisions", []))
        registry.next_number = int(data["next_number"])
        oath_testnet = data.get("oath_testnet", False)
        if not isinstance(oath_testnet, bool):
            raise RegistryError("the registry's oath_testnet is not a yes/no value")
        if oath_testnet and registry.netuid != TESTNET_OATH_NETUID:
            raise RegistryError("a testnet Oath registry is the test network's subnet 615 only")
        registry.oath_testnet = oath_testnet
        return registry

    def save(self, path: str) -> None:
        """Write the full (confidential) record, readable by the owner of the file only."""
        text = json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        temporary = path + ".tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)

    @classmethod
    def load(cls, path: str) -> "Registry":
        with open(path, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))
