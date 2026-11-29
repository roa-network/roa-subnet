"""Signed envelopes, task offers, work records and receipts.

What is signed, exactly

    message = DOMAIN + " " + sha256(payload text)        for example
    "ROA-WORK/1 3f2a...9c"                                (one ASCII line)

The payload is the canonical JSON text of the record (roa.common.canonical). The
envelope carries that exact text, so a checker never has to rebuild it:

    {"schema": "roa.signed/1", "domain": "ROA-WORK/1", "payload": "<text>",
     "payload_sha256": "<hex>", "signer": "<address>", "key_type": "sr25519",
     "signature": "0x..."}

Anyone can check an envelope with the network's own tools, because the signed
message is one short line (btcli wallet verify --message "ROA-WORK/1 <hash>").

The domain word stops a signature made for one purpose from being used for another:
a liveness answer can never pass as a work record. The checker takes the signer's key
type from ITS OWN records (the Citizen Registry), never from the envelope.

Money in every record is whole US cents. No other currency exists in these formats.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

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
WORK_SCHEMA = "roa.work/1"
TASK_SCHEMA = "roa.task/1"
RECEIPT_SCHEMA = "roa.receipt/1"
LIVENESS_SCHEMA = "roa.liveness/1"

DOMAIN_WORK = "ROA-WORK/1"
DOMAIN_TASK = "ROA-TASK/1"
DOMAIN_RECEIPT = "ROA-RECEIPT/1"
DOMAIN_LIVENESS = "ROA-LIVENESS/1"
DOMAIN_ATTEST = "ROA-ATTEST/1"
DOMAINS = (DOMAIN_WORK, DOMAIN_TASK, DOMAIN_RECEIPT, DOMAIN_LIVENESS, DOMAIN_ATTEST)

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_DELIVERY_TEXT_BYTES = 20_000  # the judges' limit for one delivery (Judge Schedule)
MAX_TASK_TEXT_BYTES = 3_000
MAX_RUBRIC_TEXT_BYTES = 2_000
MAX_ARTIFACTS = 16
MAX_EVIDENCE_ITEMS = 16
MAX_CENTS = 10_000_000_00  # USD 10 million: a sanity bound, not a rule of the Republic

TIERS = ("A", "B", "C")  # A: checked by a program; B: model judges; C: citizen jury (plan v2 5.4)
RECEIPT_STATUSES = ("received", "refused")

_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_HEX = re.compile(r"^[0-9a-f]+$")
_KIND = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}/[0-9]{1,4}$")


class RecordError(RoaError):
    """A record or an envelope breaks the format. Nothing was signed or accepted."""


# ---------------------------------------------------------------------------
# Small checks
# ---------------------------------------------------------------------------


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise RecordError(message)


def _text(value: Any, what: str, max_bytes: int, allow_empty: bool = False) -> str:
    _need(isinstance(value, str), f"{what} must be text")
    _need(allow_empty or bool(value.strip()), f"{what} is empty")
    _need(len(value.encode("utf-8")) <= max_bytes, f"{what} is longer than {max_bytes} bytes")
    return value


def _whole(value: Any, what: str, low: int, high: int) -> int:
    _need(not isinstance(value, bool) and isinstance(value, int), f"{what} must be a whole number")
    _need(low <= value <= high, f"{what} must be between {low} and {high}")
    return value


def cents(value: Any, what: str) -> int:
    """A US-dollar amount in whole cents, 0 or more."""
    return _whole(value, what, 0, MAX_CENTS)


def _utc(value: Any, what: str) -> str:
    _need(isinstance(value, str) and bool(_UTC.match(value)), f"{what} must be UTC time like 2026-11-12T17:00:00Z")
    return value


def _hash(value: Any, what: str) -> str:
    _need(is_sha256_hex(value), f"{what} must be 64 lower-case hex characters")
    return value


def _address(value: Any, what: str) -> str:
    _need(is_valid_ss58(value), f"{what} is not a valid address")
    return value


def _ident(value: Any, what: str) -> str:
    _need(isinstance(value, str) and bool(_ID.match(value)), f"{what} has an unexpected form")
    return value


def _only(record: Mapping[str, Any], allowed: set[str], what: str) -> None:
    _need(isinstance(record, Mapping), f"{what} must be an object")
    extra = set(record) - allowed
    _need(not extra, f"{what} has unknown fields: {', '.join(sorted(extra))}")
    missing = allowed - set(record)
    _need(not missing, f"{what} lacks fields: {', '.join(sorted(missing))}")


# ---------------------------------------------------------------------------
# Envelopes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Envelope:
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
        """The record inside the envelope (already checked to be canonical JSON)."""
        return json.loads(self.payload)

    def to_bytes(self) -> bytes:
        return canonical_json(self.to_dict())


def signing_message(domain: str, payload_sha256: str) -> bytes:
    """The exact bytes a hotkey signs."""
    _need(domain in DOMAINS, "unknown signing domain")
    _hash(payload_sha256, "payload_sha256")
    return f"{domain} {payload_sha256}".encode("ascii")


def seal(record: Mapping[str, Any], domain: str, signer: Any) -> Envelope:
    """Sign a record. signer is any object with sign(bytes), ss58_address and crypto_type."""
    _need(domain in DOMAINS, "unknown signing domain")
    try:
        payload = canonical_json(dict(record))
    except TypeError as exc:
        raise RecordError(f"the record cannot be written as canonical JSON: {exc}") from None
    _need(len(payload) <= MAX_PAYLOAD_BYTES, f"the record is larger than {MAX_PAYLOAD_BYTES} bytes")
    digest = sha256_hex(payload)
    signature = sign_message(signer, signing_message(domain, digest))
    return Envelope(
        domain=domain,
        payload=payload.decode("utf-8"),
        payload_sha256=digest,
        signer=str(signer.ss58_address),
        key_type=signer_key_type(signer),
        signature=signature_to_hex(signature),
    )


def parse_envelope(data: Any) -> Envelope:
    """Read an envelope from JSON data and check its form (not yet its signature)."""
    if isinstance(data, (bytes, bytearray, str)):
        _need(len(data) <= 2 * MAX_PAYLOAD_BYTES, "the envelope is too large")
        try:
            data = json.loads(data)
        except ValueError:
            raise RecordError("the envelope is not JSON") from None
    _only(data, {"schema", "domain", "payload", "payload_sha256", "signer", "key_type", "signature"}, "envelope")
    _need(data["schema"] == ENVELOPE_SCHEMA, f"envelope schema must be {ENVELOPE_SCHEMA}")
    _need(data["domain"] in DOMAINS, "unknown signing domain")
    payload = data["payload"]
    _need(isinstance(payload, str), "payload must be text")
    raw = payload.encode("utf-8")
    _need(len(raw) <= MAX_PAYLOAD_BYTES, f"the record is larger than {MAX_PAYLOAD_BYTES} bytes")
    _need(_hash(data["payload_sha256"], "payload_sha256") == sha256_hex(raw), "payload_sha256 does not match the payload")
    try:
        record = json.loads(payload)
        canonical = canonical_json(record)
    except (ValueError, TypeError):
        raise RecordError("the payload is not canonical JSON") from None
    _need(isinstance(record, dict) and canonical == raw, "the payload is not canonical JSON")
    _address(data["signer"], "signer")
    _need(data["key_type"] in ALLOWED_KEY_TYPES, "key_type must be sr25519 or ed25519")
    try:
        signature_from_hex(data["signature"])
    except (ValueError, TypeError):
        raise RecordError("signature must be 0x followed by 128 hex characters") from None
    return Envelope(
        domain=data["domain"],
        payload=payload,
        payload_sha256=data["payload_sha256"],
        signer=data["signer"],
        key_type=data["key_type"],
        signature=data["signature"],
    )


def verify_envelope(envelope: Envelope, *, domain: str, key_type: str, signer: str | None = None) -> dict[str, Any]:
    """Check an envelope and return the record inside.

    domain    the purpose the caller expects (a work record, a task, ...).
    key_type  the signer's key type from the CALLER'S records, never from the envelope.
    signer    when given, the address the envelope must be signed by.
    """
    _need(envelope.domain == domain, f"the envelope is for {envelope.domain}, not {domain}")
    _need(signer is None or envelope.signer == signer, "the envelope is signed by another hotkey")
    _need(key_type in ALLOWED_KEY_TYPES, "key_type must be sr25519 or ed25519")
    try:
        signature = signature_from_hex(envelope.signature)
    except (ValueError, TypeError):
        raise RecordError("signature must be 0x followed by 128 hex characters") from None
    message = signing_message(envelope.domain, envelope.payload_sha256)
    _need(sha256_hex(envelope.payload.encode("utf-8")) == envelope.payload_sha256, "payload_sha256 does not match the payload")
    _need(verify_signature(message, signature, envelope.signer, key_type), "the signature is not valid")
    return envelope.record()


# ---------------------------------------------------------------------------
# Task offers (signed by the board)
# ---------------------------------------------------------------------------

_TASK_FIELDS = {
    "schema",
    "netuid",
    "task_id",
    "kind",
    "title",
    "task_text",
    "rubric_text",
    "posted_value_cents",
    "tier",
    "deadline_utc",
    "issuer_hotkey",
    "data_public",
}


def check_task(task: Mapping[str, Any]) -> dict[str, Any]:
    """Check a task offer. Returns it as a plain dict."""
    _only(task, _TASK_FIELDS, "task")
    _need(task["schema"] == TASK_SCHEMA, f"task schema must be {TASK_SCHEMA}")
    _whole(task["netuid"], "netuid", 0, 65535)
    _ident(task["task_id"], "task_id")
    _need(isinstance(task["kind"], str) and bool(_KIND.match(task["kind"])), "kind must look like name/1")
    _text(task["title"], "title", 200)
    _text(task["task_text"], "task_text", MAX_TASK_TEXT_BYTES)
    _text(task["rubric_text"], "rubric_text", MAX_RUBRIC_TEXT_BYTES)
    cents(task["posted_value_cents"], "posted_value_cents")
    _need(task["tier"] in TIERS, "tier must be A, B or C")
    _utc(task["deadline_utc"], "deadline_utc")
    _address(task["issuer_hotkey"], "issuer_hotkey")
    _need(isinstance(task["data_public"], bool), "data_public must be true or false")
    return dict(task)


def verify_task(envelope: Envelope, *, key_type: str, netuid: int) -> dict[str, Any]:
    """Check a signed task offer: signature, form, and that the issuer signed it itself."""
    task = check_task(verify_envelope(envelope, domain=DOMAIN_TASK, key_type=key_type))
    _need(task["issuer_hotkey"] == envelope.signer, "the task names another issuer than its signer")
    _need(task["netuid"] == netuid, "the task is for another subnet")
    return task


# ---------------------------------------------------------------------------
# Work records (signed by the citizen)
# ---------------------------------------------------------------------------

_WORK_FIELDS = {
    "schema",
    "netuid",
    "task_id",
    "task_sha256",
    "citizen_hotkey",
    "submission_nonce",
    "created_utc",
    "share_bp",
    "delivery",
    "usd_evidence",
    "declarations",
}
_DELIVERY_FIELDS = {"media_type", "text", "sha256", "bytes", "artifacts"}
_ARTIFACT_FIELDS = {"name", "sha256", "bytes", "uri"}
_DECLARATION_FIELDS = {"self_funded", "related_payer_refs", "data_public"}


def build_delivery(text: str | None, *, media_type: str = "text/plain; charset=utf-8", artifacts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The delivery part of a work record. The hash is over the UTF-8 bytes of the text."""
    raw = (text or "").encode("utf-8")
    return {
        "media_type": media_type,
        "text": text,
        "sha256": sha256_hex(raw),
        "bytes": len(raw),
        "artifacts": list(artifacts or []),
    }


def check_work(record: Mapping[str, Any]) -> dict[str, Any]:
    """Check a work record. Returns it as a plain dict.

    A record must carry at least one item of US-dollar evidence: work without a
    dollar value earns nothing in the value part of the score (plan v2 5.3).
    """
    from roa.miner.evidence import check_evidence  # local import: evidence imports this module

    _only(record, _WORK_FIELDS, "work record")
    _need(record["schema"] == WORK_SCHEMA, f"work schema must be {WORK_SCHEMA}")
    _whole(record["netuid"], "netuid", 0, 65535)
    _ident(record["task_id"], "task_id")
    _hash(record["task_sha256"], "task_sha256")
    _address(record["citizen_hotkey"], "citizen_hotkey")
    nonce = record["submission_nonce"]
    _need(isinstance(nonce, str) and len(nonce) == 32 and bool(_HEX.match(nonce)), "submission_nonce must be 32 hex characters")
    _utc(record["created_utc"], "created_utc")
    _whole(record["share_bp"], "share_bp", 1, 10_000)

    delivery = record["delivery"]
    _only(delivery, _DELIVERY_FIELDS, "delivery")
    _text(delivery["media_type"], "media_type", 100)
    text = delivery["text"]
    if text is not None:
        _text(text, "delivery text", MAX_DELIVERY_TEXT_BYTES)
        raw = text.encode("utf-8")
        _need(delivery["sha256"] == sha256_hex(raw), "delivery sha256 does not match the text")
        _need(delivery["bytes"] == len(raw), "delivery bytes does not match the text")
    else:
        _hash(delivery["sha256"], "delivery sha256")
        _whole(delivery["bytes"], "delivery bytes", 0, 10**12)
    artifacts = delivery["artifacts"]
    _need(isinstance(artifacts, list) and len(artifacts) <= MAX_ARTIFACTS, f"at most {MAX_ARTIFACTS} artifacts")
    _need(text is not None or len(artifacts) > 0, "a delivery needs a text or at least one artifact")
    for index, artifact in enumerate(artifacts):
        _only(artifact, _ARTIFACT_FIELDS, f"artifact {index}")
        _text(artifact["name"], f"artifact {index} name", 200)
        _hash(artifact["sha256"], f"artifact {index} sha256")
        _whole(artifact["bytes"], f"artifact {index} bytes", 0, 10**12)
        uri = artifact["uri"]
        _need(uri is None or (isinstance(uri, str) and uri.startswith("https://") and len(uri) <= 500), f"artifact {index} uri must be an https address or null")

    evidence = record["usd_evidence"]
    _need(isinstance(evidence, list) and 1 <= len(evidence) <= MAX_EVIDENCE_ITEMS, f"usd_evidence needs 1 to {MAX_EVIDENCE_ITEMS} items")
    for index, item in enumerate(evidence):
        check_evidence(item, f"usd_evidence[{index}]")

    declarations = record["declarations"]
    _only(declarations, _DECLARATION_FIELDS, "declarations")
    _need(isinstance(declarations["self_funded"], bool), "self_funded must be true or false")
    _need(isinstance(declarations["data_public"], bool), "data_public must be true or false")
    refs = declarations["related_payer_refs"]
    _need(isinstance(refs, list) and len(refs) <= 32, "related_payer_refs must be a list of at most 32 references")
    for ref in refs:
        _text(ref, "a related payer reference", 120)
    return dict(record)


def verify_work(envelope: Envelope, *, key_type: str, netuid: int) -> dict[str, Any]:
    """Check a signed work record: signature, form, and that the citizen signed its own record."""
    record = check_work(verify_envelope(envelope, domain=DOMAIN_WORK, key_type=key_type))
    _need(record["citizen_hotkey"] == envelope.signer, "the record names another citizen than its signer")
    _need(record["netuid"] == netuid, "the record is for another subnet")
    return record


# ---------------------------------------------------------------------------
# Receipts (signed by the validator) and liveness answers (signed by the citizen)
# ---------------------------------------------------------------------------


def check_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    _only(receipt, {"schema", "work_sha256", "received_utc", "status", "reason"}, "receipt")
    _need(receipt["schema"] == RECEIPT_SCHEMA, f"receipt schema must be {RECEIPT_SCHEMA}")
    _hash(receipt["work_sha256"], "work_sha256")
    _utc(receipt["received_utc"], "received_utc")
    _need(receipt["status"] in RECEIPT_STATUSES, "receipt status must be received or refused")
    _text(receipt["reason"], "reason", 500, allow_empty=True)
    return dict(receipt)


def verify_receipt(envelope: Envelope, *, key_type: str, validator_hotkey: str, work_sha256: str) -> dict[str, Any]:
    receipt = check_receipt(verify_envelope(envelope, domain=DOMAIN_RECEIPT, key_type=key_type, signer=validator_hotkey))
    _need(receipt["work_sha256"] == work_sha256, "the receipt is for another work record")
    return receipt


def build_liveness(challenge: str, *, hotkey: str, netuid: int, time_utc: str) -> dict[str, Any]:
    _need(isinstance(challenge, str) and 32 <= len(challenge) <= 128 and len(challenge) % 2 == 0 and bool(_HEX.match(challenge)), "challenge must be 32 to 128 hex characters")
    return {
        "schema": LIVENESS_SCHEMA,
        "challenge": challenge,
        "hotkey": _address(hotkey, "hotkey"),
        "netuid": _whole(netuid, "netuid", 0, 65535),
        "time_utc": _utc(time_utc, "time_utc"),
    }


def verify_liveness(envelope: Envelope, *, key_type: str, hotkey: str, challenge: str, netuid: int) -> dict[str, Any]:
    answer = verify_envelope(envelope, domain=DOMAIN_LIVENESS, key_type=key_type, signer=hotkey)
    _only(answer, {"schema", "challenge", "hotkey", "netuid", "time_utc"}, "liveness answer")
    _need(answer["schema"] == LIVENESS_SCHEMA and answer["challenge"] == challenge, "the answer is for another challenge")
    _need(answer["hotkey"] == hotkey and answer["netuid"] == netuid, "the answer names another hotkey or subnet")
    _utc(answer["time_utc"], "time_utc")
    return answer
