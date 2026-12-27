"""Test-only stand-in for the sr25519 decision verifier of the Gamma Clerk (R13e, an owner ruling).

No key and no cryptography here: a "signature" is sha512 over a fixed test tag, the
address and the signed bytes (64 bytes, the size of an sr25519 signature; R13f).  It only lets the tests produce records that the injected
verifier accepts or refuses; production injects a real sr25519 verifier.
"""

from __future__ import annotations

import hashlib

DECIDERS = ("decider-addr-A", "decider-addr-B")
OUTSIDER = "not-a-decider-addr"


def fake_sig(address: str, payload: bytes) -> str:
    return hashlib.sha512(b"test-only|" + address.encode() + b"|" + payload).hexdigest()


def fake_verifier(address: str, payload: bytes, signature: bytes) -> bool:
    return signature.hex() == fake_sig(address, payload)


def arm(ck, deciders=DECIDERS):
    """Configure the stand-in verifier and decider list on a Clerk (as at construction)."""
    ck.decision_verifier = fake_verifier
    ck.deciders = tuple(deciders)
    return ck


def record(ck, job_id, signed_at, record_id="rec-1", decision="verdict_stands",
           signer=DECIDERS[0], sign_as=None):
    """A decision record over the job's CURRENT hold; sign_as signs as another address."""
    payload = ck.decision_bytes(job_id, decision, record_id, signer, signed_at)
    return {"record_id": record_id, "decision": decision, "signer": signer,
            "signed_at": signed_at, "signature": fake_sig(sign_as or signer, payload)}


def decide(ck, job_id, at, record_id="rec-1", signed_at=None, **kw):
    arm(ck)
    rec = record(ck, job_id, at if signed_at is None else signed_at, record_id, **kw)
    return ck.record_person_decision(job_id, rec, at)
