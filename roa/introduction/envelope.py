"""Signed envelopes of the Introduction register.

Same bytes as roa.economy.signed (schema roa.signed/1):

    message = DOMAIN + " " + sha256(canonical JSON payload)

but with this package's OWN domain list, so that roa.economy.signed (which the scorer
imports) is not changed. A signature made for any economy domain can never pass here, and
one made here can never pass there, because neither list holds the other's words.

The key check is injected (a Verifier). The default verifier uses roa.common.keys (the
network's sr25519 / ed25519 check), imported only when first used. Tests inject a verifier
with throwaway keys generated inside the test; no key file is ever read by this package.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from roa.common.canonical import canonical_json, is_sha256_hex, sha256_hex

from .errors import IntroError

ENVELOPE_SCHEMA = "roa.signed/1"
DOMAIN_INTRO_CARD = "ROA-INTRO-CARD/1"
DOMAIN_INTRO_ACCEPT = "ROA-INTRO-ACCEPT/1"
DOMAIN_INTRO_CANCEL = "ROA-INTRO-CANCEL/1"
DOMAIN_INTRO_CLERK = "ROA-INTRO-CLERK/1"  # the Clerk's attestation of one chained entry
DOMAIN_INTRO_CHECKPOINT = "ROA-INTRO-CHECKPOINT/1"  # the Clerk's signed checkpoint of one day file
DOMAIN_INTRO_MAINNET = "ROA-INTRO-MAINNET/1"  # the Clerk's signature over the mainnet public file
INTRO_DOMAINS = (DOMAIN_INTRO_CARD, DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CANCEL, DOMAIN_INTRO_CLERK,
                 DOMAIN_INTRO_CHECKPOINT, DOMAIN_INTRO_MAINNET)
MAX_PAYLOAD_BYTES = 16 * 1024
_ENVELOPE_KEYS = frozenset({"schema", "domain", "payload", "payload_sha256", "signer", "key_type", "signature"})


class Verifier(Protocol):
    def address_ok(self, address: str) -> bool: ...

    def check(self, message: bytes, signature_hex: str, signer: str, key_type: str) -> bool: ...


class NetworkVerifier:
    """The production check: roa.common.keys (bittensor sp_core), imported lazily."""

    def address_ok(self, address: str) -> bool:
        from roa.common.keys import is_valid_ss58

        return bool(is_valid_ss58(address))

    def check(self, message: bytes, signature_hex: str, signer: str, key_type: str) -> bool:
        from roa.common.keys import ALLOWED_KEY_TYPES, signature_from_hex, verify_signature

        if key_type not in ALLOWED_KEY_TYPES:
            return False
        try:
            signature = signature_from_hex(signature_hex)
        except Exception:
            return False
        return bool(verify_signature(message, signature, signer, key_type))


def signing_message(domain: str, payload_sha256: str) -> bytes:
    if domain not in INTRO_DOMAINS:
        raise IntroError("wrong-domain", f"unknown introduction domain {domain!r}")
    if not is_sha256_hex(payload_sha256):
        raise IntroError("bad-envelope", "payload_sha256 must be 64 lower-case hex characters")
    return f"{domain} {payload_sha256}".encode("ascii")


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
        return json.loads(self.payload)


def seal(record: Mapping[str, Any], domain: str, *, signer: str, key_type: str,
         sign: Callable[[bytes], str]) -> Envelope:
    """Wrap and sign a record. sign(message) returns the signature as hex text."""
    try:
        payload = canonical_json(dict(record))
    except TypeError as exc:
        raise IntroError("bad-schema", f"not canonical JSON: {exc}") from None
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise IntroError("bad-envelope", "payload too large")
    digest = sha256_hex(payload)
    signature = sign(signing_message(domain, digest))
    return Envelope(domain, payload.decode("utf-8"), digest, signer, key_type, signature)


def parse(data: Any) -> Envelope:
    if isinstance(data, Envelope):
        data = data.to_dict()
    if isinstance(data, (str, bytes, bytearray)):
        if len(data) > 4 * MAX_PAYLOAD_BYTES:
            raise IntroError("bad-envelope", "envelope too large")
        try:
            data = json.loads(data)
        except ValueError:
            raise IntroError("bad-envelope", "not JSON") from None
    if not isinstance(data, Mapping) or set(data) != _ENVELOPE_KEYS:
        raise IntroError("bad-envelope", "an envelope holds exactly: " + ", ".join(sorted(_ENVELOPE_KEYS)))
    if not all(isinstance(data[k], str) for k in _ENVELOPE_KEYS):
        raise IntroError("bad-envelope", "every envelope field is text")
    if data["schema"] != ENVELOPE_SCHEMA:
        raise IntroError("bad-envelope", f"schema must be {ENVELOPE_SCHEMA}")
    if data["domain"] not in INTRO_DOMAINS:
        raise IntroError("wrong-domain", f"{data['domain']!r} is not an introduction domain")
    raw = data["payload"].encode("utf-8")
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise IntroError("bad-envelope", "payload too large")
    if not is_sha256_hex(data["payload_sha256"]) or data["payload_sha256"] != sha256_hex(raw):
        raise IntroError("bad-envelope", "payload_sha256 does not match the payload")
    try:
        record = json.loads(raw)
        canonical = canonical_json(record)
    except (ValueError, TypeError):
        raise IntroError("bad-envelope", "payload is not canonical JSON") from None
    if not isinstance(record, dict) or canonical != raw:
        raise IntroError("bad-envelope", "payload is not canonical JSON")
    return Envelope(data["domain"], data["payload"], data["payload_sha256"], data["signer"],
                    data["key_type"], data["signature"])


def open_envelope(data: Any, domain: str, *, signer: str, key_type_of: Callable[[str], str | None],
                  verifier: Verifier) -> tuple[Envelope, dict[str, Any]]:
    """Parse; check domain, pinned signer, key type from the checker's own list, signature.

    The key type the envelope names must equal the checker's (no misleading metadata is
    archived). On replay the checker passes pinned_key_type (the Clerk-recorded type), and the
    verifier itself refuses any key type outside its allowed list."""
    env = parse(data)
    if env.domain != domain:
        raise IntroError("wrong-domain", f"signed for {env.domain}, expected {domain}")
    if env.signer != signer:
        raise IntroError("signer-mismatch", "the envelope is not signed by the address named in the record")
    if not verifier.address_ok(env.signer):
        raise IntroError("bad-signature", "signer is not a valid address")
    kind = key_type_of(env.signer)
    if kind is None:
        raise IntroError("bad-signature", "the signer is not known to the checker")
    if env.key_type != kind:
        raise IntroError("bad-signature", "the envelope names another key type than the checker holds")
    if not verifier.check(signing_message(env.domain, env.payload_sha256), env.signature, env.signer, kind):
        raise IntroError("bad-signature", "the signature does not hold")
    return env, env.record()


def pinned_key_type(kind: str) -> Callable[[str], str | None]:
    """key_type_of for replay: the key type the Clerk recorded (signed) when the envelope
    was filed. The envelope's own key_type must equal it; it is never taken from the envelope."""
    return lambda _address: kind
