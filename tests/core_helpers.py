"""Shared helpers for the validator, Registry and governance tests: a fake chain and sworn throwaway citizens.

Every key is made in memory by roa.common.testing.throwaway_keypair() and is gone
when the test ends. Nothing here reads or writes a key file.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from roa.common.canonical import sha256_hex
from roa.common.chain import ACTION_SET_COMMITMENT
from roa.common.fakechain import FakeChain
from roa.common.testing import test_permit as permit_for
from roa.common.testing import throwaway_keypair
from roa.registry.forms import (
    F01A,
    F02,
    F03,
    DocumentRef,
    SignedForm,
    build_f01a,
    build_f02,
    build_f03,
    oath_record_line,
    sign_text,
)
from roa.registry.oath import oath_commitment_info
from roa.registry.store import Application, DocumentSet, Registry

NETUID = 7
T0 = datetime(2026, 12, 1, 9, 30, 0, tzinfo=timezone.utc)
T0_TEXT = "2026-12-01T09:30:00Z"


def digest(label: str) -> str:
    return sha256_hex(label.encode("utf-8"))


def document_set(constitution_label: str = "constitution v1", version: str = "1.0") -> DocumentSet:
    return DocumentSet(
        declaration=DocumentRef("1.0", digest("declaration v1")),
        constitution=DocumentRef(version, digest(constitution_label)),
        laws=DocumentRef("1.0", digest("laws v1")),
        incentive=DocumentRef("1.0", digest("incentive v1")),
    )


DOCS = document_set()


def new_world(founding_period: bool = True):
    chain = FakeChain(netuid=NETUID)
    registry = Registry(
        netuid=NETUID,
        documents=DOCS,
        constitution_in_force_from=date(2026, 11, 1),
        founding_period=founding_period,
    )
    return chain, registry


def swear(chain, key, documents: DocumentSet = DOCS) -> None:
    """The hotkey writes its Oath commitment on the fake chain."""
    chain.send_commitment(
        netuid=NETUID,
        info=oath_commitment_info(documents.constitution.sha256),
        signer=key,
        permit=permit_for(chain, ACTION_SET_COMMITMENT),
    )


def signed(text: str, key, form: str, uid, chain, time: str = T0_TEXT, trailer=()) -> SignedForm:
    block = sign_text(text, key, form=form, netuid=NETUID, uid=uid, block=chain.block, time=time)
    return SignedForm(text=text, signatures=(block,), trailer=tuple(trailer))


def oath_form(chain, key, uid, documents: DocumentSet = DOCS) -> SignedForm:
    text = build_f02(documents.constitution.sha256)
    return signed(text, key, F02, uid, chain, trailer=(oath_record_line(chain.block, 0),))


def application_form(chain, key, uid, documents: DocumentSet = DOCS,
                     pseudonym: str = "Operator One") -> SignedForm:
    text = build_f01a(
        netuid=NETUID,
        hotkey=key.ss58_address,
        uid=uid,
        operator_pseudonym=pseudonym,
        model_family="test-family",
        agent_card="https://agent.example/card.json",
        constitution_version=documents.constitution.version,
        constitution_sha256=documents.constitution.sha256,
        oath_block=chain.block,
        oath_position=0,
    )
    return signed(text, key, F01A, uid, chain)


def acceptance_form(chain, key, uid, documents: DocumentSet = DOCS) -> SignedForm:
    text = build_f03(
        netuid=NETUID,
        hotkey=key.ss58_address,
        declaration=documents.declaration,
        constitution=documents.constitution,
        laws=documents.laws,
        incentive=documents.incentive,
    )
    return signed(text, key, F03, uid, chain)


def application_for(chain, key, uid, *, operator_id: str = "op-1", pseudonym: str = "Operator One",
                    documents: DocumentSet = DOCS, **overrides) -> Application:
    """A complete, good application. Pass overrides to break one thing."""
    fields = dict(
        f02=oath_form(chain, key, uid, documents),
        f01a=application_form(chain, key, uid, documents, pseudonym),
        f03=acceptance_form(chain, key, uid, documents),
        operator_id=operator_id,
        operator_forms_on_file=True,
        proof_of_agent_passed=True,
    )
    fields.update(overrides)
    return Application(**fields)


def admit(chain, registry, uid, *, now=T0, key_type: str = "sr25519", **overrides):
    """Register a new throwaway hotkey on the fake chain, swear, apply. Returns (key, decision)."""
    key = throwaway_keypair(key_type)
    chain.register(uid, key.ss58_address)
    swear(chain, key, registry.documents)
    application = application_for(chain, key, uid, documents=registry.documents, **overrides)
    decision = registry.apply(application, chain=chain, now=now)
    return key, decision


# ----------------------------------------------------------------------------
# Governance helpers
# ----------------------------------------------------------------------------

import hashlib  # noqa: E402
import os  # noqa: E402

from roa.common.testing import live_test_settings  # noqa: E402
from roa.governance.ballots import BallotCaster  # noqa: E402
from roa.governance.proposals import (  # noqa: E402
    KIND_BUDGET,
    KIND_CONSTITUTION,
    KIND_LAW,
    MondayRecord,
    ProposalRef,
)

REVEAL_ROUND = 5_000


class FakeSealer:
    """Stands in for the drand timelock in tests.

    It returns bytes of a realistic size that are different on every call, and it
    tells the fake chain what they hold, so that the fake chain can "open" them at
    the round. With tell_chain=False the chain cannot open the payload: a corrupt ballot.
    """

    def __init__(self, chain, tell_chain: bool = True) -> None:
        self.chain = chain
        self.tell_chain = tell_chain
        self.calls = 0
        # two sealers never produce the same bytes, as two real encryptions never do
        self.salt = os.urandom(8).hex()

    def __call__(self, line: str, reveal_round: int):
        self.calls += 1
        seed = hashlib.sha256(
            f"{self.salt}|{self.calls}|{reveal_round}|{line}".encode("utf-8")
        ).digest()
        encrypted = (seed * 40)[: 244 + len(line.encode("utf-8"))]
        if self.tell_chain:
            self.chain.note_plaintext(encrypted, line.encode("utf-8"))
        return encrypted, reveal_round


def citizens_world(count: int, founding_period: bool = True, founder_run=()):
    """A fake chain and a Registry with 'count' sworn citizens that have the vote.

    Each citizen has its own operator. After the founding period (founding_period=False)
    the 20% limit per operator needs at least five citizens."""
    chain, registry = new_world(founding_period)
    keys = []
    for index in range(count):
        key, decision = admit(chain, registry, index + 1, operator_id=f"op-{index}",
                              pseudonym=f"Operator {index}", founding=True,
                              founder_run=index in founder_run)
        assert decision.accepted
        keys.append(key)
    return chain, registry, keys


def monday_record(chain, registry, proposals=None, **changes) -> MondayRecord:
    proposals = proposals or (
        ProposalRef(17, digest("proposal 17"), KIND_LAW),
        ProposalRef(18, digest("proposal 18"), KIND_BUDGET),
    )
    roll = tuple(registry.voters_roll(T0.date(), b"public random value"))
    founder = tuple(sorted(c.hotkey for c in registry.active() if c.founder_run and c.hotkey in roll))
    fields = dict(
        netuid=NETUID,
        week_of="2026-11-30",
        proposals=tuple(proposals),
        roll=roll,
        roll_block=chain.block,
        reveal_round=REVEAL_ROUND,
        window_first_block=chain.block + 1,
        window_last_block=chain.block + 7_200,
        founder_run=founder,
        founding_period=registry.founding_period,
    )
    fields.update(changes)
    return MondayRecord(**fields)


def caster_for(chain, key, sealer) -> BallotCaster:
    return BallotCaster(live_test_settings(NETUID), chain, key_loader=lambda path: key, sealer=sealer)


def cast(chain, key, line: str, record: MondayRecord, sealer, reveal_round=None) -> dict:
    return caster_for(chain, key, sealer).cast(
        line=line,
        reveal_round=record.reveal_round if reveal_round is None else reveal_round,
        proposal_numbers=record.proposal_numbers,
    )
