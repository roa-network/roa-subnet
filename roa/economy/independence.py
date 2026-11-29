"""The independence record of a vetted buyer's job (FIX ROUND 3, owner item #9351 e).

Under the rule floorfix/2 the supplier of a vetted buyer's job keeps the normal (uncapped)
alive floor only when the job has ONE record of this exact form, signed by the Clerk the
reader names (network file: clerk_ss58):

    record     {"schema": "roa.vetted-independence/1", "netuid", "job_id",
                "settlement_sha256", "buyer", "supplier", "credit_to", "finding": "independent",
                "decided_day"}
    entry      {"record": <record>, "clerk_ss58", "key_type", "signature"}
    signature  over the one ASCII line "ROA-VETTED-INDEPENDENCE/1 <sha256 of the canonical
               JSON of the record>"

The record states the finding that the buyer, the supplier and the credit_to of that one
settled job are separate parties. It is bound to the job by its settlement hash and to the
network by its netuid, so it cannot be moved to another job or network. Everything else is
refused: a vetted job with no entry is capped by its fee like open work
(admission.floor_fee_caps); an entry that does not hold stops the day (it is never skipped).

Who signs is the Clerk because the Clerk is the one signer every reader already pins
(pipeline.check_near_signature). [proposed] A rule that the Verifiers sign instead changes
check_entry and the tag, nothing else.
"""

from __future__ import annotations

from typing import Any, Mapping

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.economy.market import CLASS_VETTED
from roa.economy.params import is_day

RECORD_SCHEMA = "roa.vetted-independence/1"
SIGNING_TAG = "ROA-VETTED-INDEPENDENCE/1"
FINDING_INDEPENDENT = "independent"
RECORD_FIELDS = ("schema", "netuid", "job_id", "settlement_sha256", "buyer", "supplier", "credit_to", "finding", "decided_day")
ENTRY_FIELDS = ("record", "clerk_ss58", "key_type", "signature")


class IndependenceError(RoaError):
    """An independence record is malformed, is for another job, or is not signed by the Clerk."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise IndependenceError(message)


def build_record(job: Any, netuid: int, decided_day: str) -> dict[str, Any]:
    """The record for one settled vetted job (to be signed by the Clerk)."""
    return {
        "schema": RECORD_SCHEMA,
        "netuid": netuid,
        "job_id": job.job_id,
        "settlement_sha256": job.settlement_sha256,
        "buyer": job.poster,
        "supplier": job.supplier,
        "credit_to": job.credit_to,
        "finding": FINDING_INDEPENDENT,
        "decided_day": decided_day,
    }


def signing_message(record: Mapping[str, Any]) -> bytes:
    """The exact bytes the Clerk signs for one record."""
    return f"{SIGNING_TAG} {hash_canonical(dict(record))}".encode("ascii")


def check_entry(entry: Any, job: Any, netuid: int, day: str, clerk_ss58: str | None) -> None:
    """Raise IndependenceError unless entry is a held independence record for THIS job, on
    THIS network, decided on or before day, signed by the Clerk the reader names."""
    _need(isinstance(entry, Mapping) and set(entry) == set(ENTRY_FIELDS), "an independence entry holds exactly: " + ", ".join(ENTRY_FIELDS))
    record = entry["record"]
    _need(isinstance(record, Mapping) and set(record) == set(RECORD_FIELDS), "an independence record holds exactly: " + ", ".join(RECORD_FIELDS))
    _need(record["schema"] == RECORD_SCHEMA, f"not a {RECORD_SCHEMA} record")
    _need(record["finding"] == FINDING_INDEPENDENT, "the record does not state the finding 'independent'")
    _need(job.demand_class == CLASS_VETTED, "an independence record is for a vetted buyer's job")
    _need(not isinstance(record["netuid"], bool) and record["netuid"] == netuid, "the independence record is for another network")
    _need(record["job_id"] == job.job_id and is_sha256_hex(record["settlement_sha256"])
          and record["settlement_sha256"] == job.settlement_sha256, "the independence record is for another job or settlement")
    _need(record["buyer"] == job.poster and record["supplier"] == job.supplier and record["credit_to"] == job.credit_to,
          "the independence record names other parties than the job")
    _need(job.supplier != job.poster and job.supplier != job.credit_to, "the supplier of the job is its buyer or its credit_to")
    _need(is_day(record["decided_day"]) and record["decided_day"] <= day, "the independence record is dated after the day it is used on")
    _need(all(isinstance(entry[name], str) and entry[name] for name in ENTRY_FIELDS[1:]), "an independence entry names its Clerk, key type and signature")
    _need(clerk_ss58 is not None, "an independence record is checked against the Clerk named in the network file (clerk_ss58); none is named")
    _need(entry["clerk_ss58"] == clerk_ss58, "the independence record is signed by another Clerk than the one named in the network file")
    from roa.common import keys as K  # key code only when there is something to verify

    try:
        ok = K.verify_signature(signing_message(record), K.signature_from_hex(entry["signature"]), entry["clerk_ss58"], entry["key_type"])
    except Exception:  # a malformed signature, address or key type fails closed
        ok = False
    _need(ok is True, "the independence record is not signed by the named Clerk")
