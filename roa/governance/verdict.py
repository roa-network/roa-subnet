"""The Keeper's part in a vote: the verdict when a proposal does not reach 75%, the
veto, and the consent to an amendment of the Constitution.

Constitution VII.4: if a proposal does not reach 75%, the Keeper decides within 7
days and publishes the reasons. Until then nothing changes.

Constitution VII.6: the Keeper may veto a passed proposal only if it (a) breaks the
law, (b) breaks Articles I-V or IX.2, (c) was carried by proven manipulation,
(d) endangers the Treasury's solvency, or (e) endangers security. The veto is
published with reasons within 48 hours.

Constitution VII.7: an amendment of the protected articles needs 90% of all
eligible citizens and the Keeper.

This module never signs for the Keeper. It writes the text the Keeper signs with
his own key on his own device, checks the signature that comes back, and works
out where a proposal stands.

Reading flagged [A]: when the Keeper gives no
verdict within the 7 days, the proposal is not carried ("until then nothing
changes" and the Law names no other outcome).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import (
    is_valid_ss58,
    sign_message,
    signature_from_hex,
    signature_to_hex,
    signer_key_type,
    verify_signature,
)

from .tally import (
    OUTCOME_FAILED,
    OUTCOME_KEEPER_DECIDES,
    OUTCOME_LAPSED,
    OUTCOME_NEEDS_CONSENT,
    OUTCOME_PASSED,
    OUTCOME_RERUN,
    ProposalResult,
)

DECISION_ADOPT = "adopt"
DECISION_REJECT = "reject"
DECISION_VETO = "veto"
DECISION_CONSENT = "consent"
DECISIONS = (DECISION_ADOPT, DECISION_REJECT, DECISION_VETO, DECISION_CONSENT)

#: The five grounds of Constitution VII.6, in the Constitution's order.
VETO_GROUNDS = {
    "a": "it breaks the law",
    "b": "it breaks Articles I-V or IX.2",
    "c": "it was carried by proven manipulation",
    "d": "it endangers the Treasury's solvency",
    "e": "it endangers security",
}

DECISION_DAYS = 7
VETO_HOURS = 48
VERDICT_DOMAIN = "ROA-KEEPER-VERDICT/1"

STATUS_IN_FORCE = "carried"
STATUS_VETO_WINDOW = "passed_veto_window_open"
STATUS_VETOED = "vetoed"
STATUS_AWAITING_KEEPER = "awaiting_keeper"
STATUS_ADOPTED = "adopted_by_keeper"
STATUS_REJECTED = "rejected_by_keeper"
STATUS_NO_VERDICT = "not_carried_no_verdict"
STATUS_AWAITING_CONSENT = "awaiting_keeper_consent"
STATUS_LAPSED = "lapsed"
STATUS_FAILED = "failed"
STATUS_RERUN = "rerun"


class VerdictError(RoaError):
    """A verdict is not well formed, not signed by the Keeper, or not allowed."""


def _time_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class KeeperVerdict:
    netuid: int
    proposal_number: int
    tally_sha256: str
    decision: str
    reasons: str
    time: str
    keeper: str
    ground: Optional[str] = None
    key_type: Optional[str] = None
    signature: Optional[str] = None

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise VerdictError("the decision must be adopt, reject, veto or consent")
        if not is_sha256_hex(self.tally_sha256):
            raise VerdictError("the tally hash must be a SHA-256 hash in lower-case hex")
        if not self.reasons or not self.reasons.strip():
            raise VerdictError("a verdict is published with written reasons")
        if self.decision == DECISION_VETO:
            if self.ground not in VETO_GROUNDS:
                raise VerdictError(
                    "a veto names one of the five grounds of Constitution VII.6 (a to e)"
                )
        elif self.ground is not None:
            raise VerdictError("only a veto names a ground")
        if not is_valid_ss58(self.keeper):
            raise VerdictError("the Keeper's address is not a valid address")
        _parse_time(self.time)

    def body(self) -> dict:
        """The part that is signed."""
        return {
            "domain": VERDICT_DOMAIN,
            "netuid": self.netuid,
            "proposal_number": self.proposal_number,
            "tally_sha256": self.tally_sha256,
            "decision": self.decision,
            "ground": self.ground,
            "ground_text": VETO_GROUNDS.get(self.ground) if self.ground else None,
            "reasons": self.reasons,
            "time": self.time,
            "keeper": self.keeper,
        }

    def signing_bytes(self) -> bytes:
        """The exact bytes the Keeper signs: the canonical JSON of body()."""
        return canonical_json(self.body())

    def to_dict(self) -> dict:
        document = self.body()
        document.update({"key_type": self.key_type, "signature": self.signature})
        return document

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())


def draft_verdict(
    *,
    netuid: int,
    proposal_number: int,
    tally_sha256: str,
    decision: str,
    reasons: str,
    now: datetime,
    keeper: str,
    ground: Optional[str] = None,
) -> KeeperVerdict:
    """An unsigned verdict. The Keeper signs signing_bytes() with his own key."""
    return KeeperVerdict(
        netuid=netuid,
        proposal_number=proposal_number,
        tally_sha256=tally_sha256,
        decision=decision,
        reasons=reasons,
        time=_time_text(now),
        keeper=keeper,
        ground=ground,
    )


def attach_signature(verdict: KeeperVerdict, signature_hex: str, key_type: str) -> KeeperVerdict:
    """The verdict with the signature the Keeper made on his own device."""
    signed = KeeperVerdict(**{**verdict.__dict__, "signature": signature_hex, "key_type": key_type})
    verify_verdict(signed, keeper_address=verdict.keeper)
    return signed


def sign_verdict(verdict: KeeperVerdict, signer: Any) -> KeeperVerdict:
    """Sign with a signer object. For tests and for a Keeper who runs this himself;
    the ROA servers never hold the Keeper's key."""
    if signer.ss58_address != verdict.keeper:
        raise VerdictError("the signer is not the Keeper named in the verdict")
    signature = signature_to_hex(sign_message(signer, verdict.signing_bytes()))
    return attach_signature(verdict, signature, signer_key_type(signer))


def verify_verdict(verdict: KeeperVerdict, *, keeper_address: str) -> None:
    """Raise VerdictError unless the verdict is signed by the published Keeper address."""
    if verdict.keeper != keeper_address:
        raise VerdictError("the verdict does not name the published Keeper address")
    if not verdict.signature or not verdict.key_type:
        raise VerdictError("the verdict is not signed")
    try:
        signature = signature_from_hex(verdict.signature)
    except ValueError as exc:
        raise VerdictError(f"the signature is not well formed: {exc}") from None
    if not verify_signature(verdict.signing_bytes(), signature, keeper_address, verdict.key_type):
        raise VerdictError("the signature is not the Keeper's signature over this verdict")


@dataclass(frozen=True)
class Standing:
    """Where a proposal stands."""

    proposal_number: int
    status: str
    carried: bool
    note: str

    def to_dict(self) -> dict:
        return {"proposal_number": self.proposal_number, "status": self.status,
                "carried": self.carried, "note": self.note}


def standing(
    result: ProposalResult,
    *,
    tally_sha256: str,
    tally_time: datetime,
    now: datetime,
    keeper_address: str,
    verdict: Optional[KeeperVerdict] = None,
) -> Standing:
    """Work out where a proposal stands, from the count and the Keeper's verdict if there is one.

    A verdict that is not signed by the Keeper, is for another proposal or tally, or
    is not of the kind the outcome allows, raises VerdictError: it is never ignored.
    """
    number = result.number
    if verdict is not None:
        verify_verdict(verdict, keeper_address=keeper_address)
        if verdict.proposal_number != number or verdict.tally_sha256 != tally_sha256:
            raise VerdictError("the verdict is for another proposal or another tally")
        given = _parse_time(verdict.time)
        if given < tally_time:
            raise VerdictError("the verdict is dated before the tally")
    else:
        given = None

    if result.outcome == OUTCOME_RERUN:
        return Standing(number, STATUS_RERUN, False, "the vote is run again")
    if result.outcome == OUTCOME_LAPSED:
        return Standing(number, STATUS_LAPSED, False, "no turnout: the proposal lapses")
    if result.outcome == OUTCOME_FAILED:
        return Standing(number, STATUS_FAILED, False,
                        "an amendment of the Constitution needs yes from 90% of the whole roll")

    if result.outcome == OUTCOME_PASSED:
        veto_deadline = tally_time + timedelta(hours=VETO_HOURS)
        if verdict is not None:
            if verdict.decision != DECISION_VETO:
                raise VerdictError("a passed proposal can only be met with a veto")
            if given > veto_deadline:
                raise VerdictError("the veto came after the 48 hours")
            return Standing(number, STATUS_VETOED, False,
                            f"vetoed on ground ({verdict.ground}): {VETO_GROUNDS[verdict.ground]}")
        if now <= veto_deadline:
            return Standing(number, STATUS_VETO_WINDOW, False,
                            "passed; the 48 hours for a veto still run")
        return Standing(number, STATUS_IN_FORCE, True,
                        "passed and not vetoed: in force the following Monday")

    if result.outcome == OUTCOME_KEEPER_DECIDES:
        deadline = tally_time + timedelta(days=DECISION_DAYS)
        if verdict is not None:
            if verdict.decision not in (DECISION_ADOPT, DECISION_REJECT):
                raise VerdictError("the Keeper's verdict here is adopt or reject")
            if given > deadline:
                raise VerdictError("the verdict came after the 7 days")
            if verdict.decision == DECISION_ADOPT:
                return Standing(number, STATUS_ADOPTED, True, "adopted by the Keeper, with reasons")
            return Standing(number, STATUS_REJECTED, False, "rejected by the Keeper, with reasons")
        if now <= deadline:
            return Standing(number, STATUS_AWAITING_KEEPER, False,
                            "under 75%: the Keeper decides within 7 days; nothing changes until then")
        return Standing(number, STATUS_NO_VERDICT, False,
                        "no verdict within 7 days: the proposal is not carried")

    if result.outcome == OUTCOME_NEEDS_CONSENT:
        if verdict is not None:
            if verdict.decision == DECISION_CONSENT:
                return Standing(number, STATUS_IN_FORCE, True,
                                "90% of the whole roll and the Keeper's written consent")
            if verdict.decision == DECISION_REJECT:
                return Standing(number, STATUS_REJECTED, False, "the Keeper did not consent")
            raise VerdictError("the Keeper's answer to an amendment is consent or reject")
        return Standing(number, STATUS_AWAITING_CONSENT, False,
                        "90% of the whole roll reached; the Keeper's written consent is needed")

    raise VerdictError(f"unknown outcome {result.outcome!r}")
