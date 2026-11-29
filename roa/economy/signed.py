"""Signed records of the ROA-Economy.

The envelope is the one the miner records already use (schema roa.signed/1):

    message = DOMAIN + " " + sha256(payload text)      one ASCII line, for example
    "ROA-JOB/1 3f2a...9c"

so any record can be checked with the network's own tools
(btcli wallet verify --message "ROA-JOB/1 <hash>"). The payload is the canonical JSON
text of the record (roa.common.canonical): whole numbers and text only, never a float.

The domain word stops a signature made for one purpose from passing as another: a bid
can never pass as an acceptance. The checker takes the signer's key type from ITS OWN
member list, never from the envelope.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from roa.common.canonical import canonical_json, is_sha256_hex, sha256_hex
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

ENVELOPE_SCHEMA = "roa.signed/1"

DOMAIN_MEMBER = "ROA-MEMBER/1"
DOMAIN_JOB = "ROA-JOB/1"
DOMAIN_BID = "ROA-BID/1"
DOMAIN_AWARD = "ROA-AWARD/1"
DOMAIN_DELIVERY = "ROA-DELIVERY/1"
DOMAIN_ACCEPT = "ROA-ACCEPT/1"
DOMAIN_DISPUTE = "ROA-DISPUTE/1"
DOMAIN_VERDICT = "ROA-VERDICT/1"
DOMAIN_SETTLE = "ROA-SETTLE/1"
DOMAIN_PENALTY = "ROA-PENALTY/1"
DOMAIN_APPEAL = "ROA-APPEAL/1"
DOMAIN_EVIDENCE = "ROA-EPOCH-EVIDENCE/1"
DOMAIN_MONTHLY = "ROA-MONTHLY-RECORD/1"
# v3.1 (owner decision 2026-11-13): the start of validation, the mission budget, seating, welfare votes
DOMAIN_VALIDATION_START = "ROA-VALIDATION-START/1"
DOMAIN_MISSION = "ROA-MISSION/1"
DOMAIN_SEATING = "ROA-SEATING/1"
DOMAIN_BALLOT = "ROA-WELFARE-BALLOT/1"
DOMAIN_TALLY = "ROA-WELFARE-TALLY/1"
# G11 (an owner ruling): a poster cancels its job (before bid close: full refund; after: the Treasury fee is owed)
DOMAIN_CANCEL = "ROA-CANCEL/1"
# G13 (G12-02): the buyer binds one Rail F fee transfer (block + tx hash) to one of its jobs
DOMAIN_FEE_CLAIM = "ROA-FEE-CLAIM/1"
# DEFS J4 / J7: the signed category decision (which categories are open, which are enforced)
DOMAIN_CATEGORIES = "ROA-CATEGORIES/1"
# DEFS r16: the signed decision of a person on a HELD escrow lock (an owner ruling: the requester's eligibility
# at a window end that no running process observed). Its own domain: no other signed record can pass as one
DOMAIN_HELD_LOCK = "ROA-HELD-LOCK-DECISION/1"
# FIX-AA2 item 1 (an owner ruling; RC3 audits review H2, review M2): ONE tier-S judge's own signed answer of one judging of a
# dispute / appeal (roa.judges.market_verdict). Its own domain: no verdict, decision or other record passes as one
DOMAIN_PANEL_ANSWER = "ROA-PANEL-ANSWER/1"
# FIX-AC1 H1 (RC4 audit finding H1; an owner ruling): this Desk's own signed statement, written when settle() stages a
# person's pay/refund decision, of the exact ledger movement it makes (payee, units, tax, split rows, lock, wait) and the
# job facts it was worked out from. A restart that has no journal checks it before moving anything. Its own domain
DOMAIN_RECOVERY_MOVEMENT = "ROA-RECOVERY-MOVEMENT/1"
# FIX-AD1 H1: this Desk's own signed CLASSIFICATION of a settlement plan settle() stages WITHOUT a person's decision
# ("no person decision", the job, the outcome, the plan hash, the payer, the open lock). A restart recovery that has no
# live job moves money from a staged plan only when it is classified: a person's decision by its binding, proof and
# movement statement, an ordinary plan by this statement. Its own domain
DOMAIN_RECOVERY_STAGE = "ROA-RECOVERY-STAGE/1"
DOMAINS = (
    DOMAIN_MEMBER,
    DOMAIN_JOB,
    DOMAIN_BID,
    DOMAIN_AWARD,
    DOMAIN_DELIVERY,
    DOMAIN_ACCEPT,
    DOMAIN_DISPUTE,
    DOMAIN_VERDICT,
    DOMAIN_SETTLE,
    DOMAIN_PENALTY,
    DOMAIN_APPEAL,
    DOMAIN_EVIDENCE,
    DOMAIN_MONTHLY,
    DOMAIN_VALIDATION_START,
    DOMAIN_MISSION,
    DOMAIN_SEATING,
    DOMAIN_BALLOT,
    DOMAIN_TALLY,
    DOMAIN_CANCEL,
    DOMAIN_FEE_CLAIM,
    DOMAIN_CATEGORIES,
    DOMAIN_HELD_LOCK,
    DOMAIN_PANEL_ANSWER,
    DOMAIN_RECOVERY_MOVEMENT,
    DOMAIN_RECOVERY_STAGE,
)

MAX_PAYLOAD_BYTES = 256 * 1024


class SignedError(RoaError):
    """A signed record breaks the format, or its signature does not hold."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise SignedError(message)


@dataclass(frozen=True)
class Signed:
    domain: str
    payload: str
    payload_sha256: str
    signer: str
    key_type: str
    signature: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": ENVELOPE_SCHEMA,
            "domain": self.domain,
            "payload": self.payload,
            "payload_sha256": self.payload_sha256,
            "signer": self.signer,
            "key_type": self.key_type,
            "signature": self.signature,
        }

    def record(self) -> dict[str, Any]:
        """The record inside the envelope (checked to be canonical JSON when parsed)."""
        return json.loads(self.payload)


def signing_message(domain: str, payload_sha256: str) -> bytes:
    """The exact bytes a key signs."""
    _need(domain in DOMAINS, "unknown signing domain")
    _need(is_sha256_hex(payload_sha256), "payload_sha256 must be 64 lower-case hex characters")
    return f"{domain} {payload_sha256}".encode("ascii")


def seal(record: Mapping[str, Any], domain: str, signer: Any) -> Signed:
    """Sign a record. signer is any object with sign(bytes), ss58_address and crypto_type."""
    _need(domain in DOMAINS, "unknown signing domain")
    try:
        payload = canonical_json(dict(record))
    except TypeError as exc:
        raise SignedError(f"the record cannot be written as canonical JSON: {exc}") from None
    _need(len(payload) <= MAX_PAYLOAD_BYTES, f"the record is larger than {MAX_PAYLOAD_BYTES} bytes")
    digest = sha256_hex(payload)
    signature = sign_message(signer, signing_message(domain, digest))
    return Signed(
        domain=domain,
        payload=payload.decode("utf-8"),
        payload_sha256=digest,
        signer=str(signer.ss58_address),
        key_type=signer_key_type(signer),
        signature=signature_to_hex(signature),
    )


def parse(data: Any) -> Signed:
    """Read an envelope from JSON data and check its form (not yet its signature)."""
    if isinstance(data, Signed):
        data = data.to_dict()
    if isinstance(data, (bytes, bytearray, str)):
        _need(len(data) <= 2 * MAX_PAYLOAD_BYTES, "the envelope is too large")
        try:
            data = json.loads(data)
        except ValueError:
            raise SignedError("the envelope is not JSON") from None
    _need(isinstance(data, Mapping), "the envelope must be an object")
    wanted = {"schema", "domain", "payload", "payload_sha256", "signer", "key_type", "signature"}
    _need(set(data) == wanted, "the envelope must hold exactly: " + ", ".join(sorted(wanted)))
    _need(data["schema"] == ENVELOPE_SCHEMA, f"envelope schema must be {ENVELOPE_SCHEMA}")
    _need(data["domain"] in DOMAINS, "unknown signing domain")
    payload = data["payload"]
    _need(isinstance(payload, str), "payload must be text")
    raw = payload.encode("utf-8")
    _need(len(raw) <= MAX_PAYLOAD_BYTES, f"the record is larger than {MAX_PAYLOAD_BYTES} bytes")
    _need(is_sha256_hex(data["payload_sha256"]), "payload_sha256 must be 64 lower-case hex characters")
    _need(data["payload_sha256"] == sha256_hex(raw), "payload_sha256 does not match the payload")
    try:
        record = json.loads(payload)
        canonical = canonical_json(record)
    except (ValueError, TypeError):
        raise SignedError("the payload is not canonical JSON") from None
    _need(isinstance(record, dict) and canonical == raw, "the payload is not canonical JSON")
    _need(is_valid_ss58(data["signer"]), "signer is not a valid address")
    _need(data["key_type"] in ALLOWED_KEY_TYPES, "unknown key type")
    try:
        signature_from_hex(data["signature"])
    except Exception:
        raise SignedError("signature has an unexpected form") from None
    return Signed(
        domain=data["domain"],
        payload=payload,
        payload_sha256=data["payload_sha256"],
        signer=data["signer"],
        key_type=data["key_type"],
        signature=data["signature"],
    )


def verify(signed: Signed, key_type: str | None = None) -> bool:
    """True when the signature holds. key_type should come from the checker's own records."""
    kind = key_type or signed.key_type
    if kind not in ALLOWED_KEY_TYPES:
        return False
    try:
        signature = signature_from_hex(signed.signature)
        message = signing_message(signed.domain, signed.payload_sha256)
    except Exception:
        return False
    if sha256_hex(signed.payload.encode("utf-8")) != signed.payload_sha256:
        return False
    return bool(verify_signature(message, signature, signed.signer, kind))


def open_signed(
    data: Any,
    domain: str,
    key_type_of: Callable[[str], str | None] | None = None,
    signer: str | None = None,
) -> dict[str, Any]:
    """Parse, check the domain, the signer and the signature; return the record.

    key_type_of maps an address to the key type the checker has on file; an address it
    does not know (None) is refused. Without key_type_of the envelope's own key type is
    used, which is acceptable only for records whose signer address is pinned by the
    caller (signer=...).
    """
    signed = parse(data)
    _need(signed.domain == domain, f"this record is signed for {signed.domain}, not for {domain}")
    if signer is not None:
        _need(signed.signer == signer, "this record is not signed by the expected address")
    kind: str | None
    if key_type_of is not None:
        kind = key_type_of(signed.signer)
        _need(kind is not None, "the signer is not known to the checker")
    else:
        _need(signer is not None, "a checker needs either its own key list or a pinned signer")
        kind = signed.key_type
    _need(verify(signed, kind), "the signature does not hold")
    return signed.record()
