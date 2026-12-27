"""The posting record of an escrow job posted before the cut-over day (FIX ROUND 4, R3; owner item
#9351 d). Replaces the bare day list (FIX ROUND 3: job id -> posted day), which was an operator's
word and let any escrow job settle on the old terms.

Under the rule floorfix/2 a job keeps the OLD rule's terms (admission.job_rule) only when it has
ONE record of this exact form, signed by the Clerk the reader names (network file: clerk_ss58):

    record     {"schema": "roa.posted-before-cutover/1", "netuid", "job_id", "settlement_sha256",
                "poster", "posting_sha256", "posted_day", "decided_day"}
    entry      {"record": <record>, "clerk_ss58", "key_type", "signature"}
    signature  over the one ASCII line "ROA-POSTED-BEFORE-CUTOVER/1 <sha256 of the canonical
               JSON of the record>"

posting_sha256 is the hash of the Desk's posting record of the job (the signed demand posting);
the Clerk attests it together with the posting day read from that record. FIX ROUND 5 (F2): it must
equal the job_sha256 of the Desk's settlement of the job (SettledJob.job_sha256, the posting hash the
signed settlement commits to); a job whose settlement gives no such hash, or another one, is refused.
The record is bound to
the job by its settlement hash and poster, and to the network by its netuid. The posting day must
lie before the cut-over day and the job must settle on or after it. A plain string, a day written
by hand, or an entry that does not hold stops the day (it is never skipped).
"""

from __future__ import annotations

from typing import Any, Mapping

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.economy.params import is_day

RECORD_SCHEMA = "roa.posted-before-cutover/1"
SIGNING_TAG = "ROA-POSTED-BEFORE-CUTOVER/1"
RECORD_FIELDS = ("schema", "netuid", "job_id", "settlement_sha256", "poster", "posting_sha256", "posted_day", "decided_day")
ENTRY_FIELDS = ("record", "clerk_ss58", "key_type", "signature")


class PostingError(RoaError):
    """A posting record is malformed, is for another job, or is not signed by the Clerk."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise PostingError(message)


def build_record(job: Any, netuid: int, posting_sha256: str, posted_day: str, decided_day: str) -> dict[str, Any]:
    """The record for one escrow job posted before the cut-over day (to be signed by the Clerk)."""
    return {
        "schema": RECORD_SCHEMA,
        "netuid": netuid,
        "job_id": job.job_id,
        "settlement_sha256": job.settlement_sha256,
        "poster": job.poster,
        "posting_sha256": posting_sha256,
        "posted_day": posted_day,
        "decided_day": decided_day,
    }


def signing_message(record: Mapping[str, Any]) -> bytes:
    """The exact bytes the Clerk signs for one record."""
    return f"{SIGNING_TAG} {hash_canonical(dict(record))}".encode("ascii")


def check_entry(entry: Any, job: Any, netuid: int, day: str, clerk_ss58: str | None, cutover: str | None) -> str:
    """Raise PostingError unless entry is a held posting record for THIS job, on THIS network,
    showing a posting before the cut-over day, decided on or before day and signed by the Clerk
    the reader names. Returns the posting day (the day the job keeps the old terms from)."""
    _need(cutover is not None and is_day(cutover), "a posting record needs the cut-over day (invariant_rule_from_day) of the parameters")
    _need(isinstance(entry, Mapping) and set(entry) == set(ENTRY_FIELDS), "a posting entry holds exactly: " + ", ".join(ENTRY_FIELDS))
    record = entry["record"]
    _need(isinstance(record, Mapping) and set(record) == set(RECORD_FIELDS), "a posting record holds exactly: " + ", ".join(RECORD_FIELDS))
    _need(record["schema"] == RECORD_SCHEMA, f"not a {RECORD_SCHEMA} record")
    _need(getattr(job, "posted_utc", None) is None, "this job carries its own posting time: it needs no posting record")
    _need(not isinstance(record["netuid"], bool) and record["netuid"] == netuid, "the posting record is for another network")
    _need(record["job_id"] == job.job_id and is_sha256_hex(record["settlement_sha256"])
          and record["settlement_sha256"] == job.settlement_sha256, "the posting record is for another job or settlement")
    _need(record["poster"] == job.poster, "the posting record names another poster than the job")
    _need(is_sha256_hex(record["posting_sha256"]), "the posting record names no hash of the Desk's posting record")
    # FIX ROUND 5 (F2): the attested posting is the one the Desk settled. No hash on the job = no comparison = refused.
    settled_posting = getattr(job, "job_sha256", None)
    _need(isinstance(settled_posting, str) and is_sha256_hex(settled_posting),
          "the settlement of the job gives no hash of its posting (job_sha256): the posting record cannot be checked against the Desk")
    _need(record["posting_sha256"] == settled_posting,
          "the posting record names another posting than the Desk's settlement of the job (posting_sha256 is not its job_sha256)")
    _need(is_day(record["posted_day"]) and record["posted_day"] < cutover,
          f"the job was posted on or after the cut-over day {cutover}: it keeps the new terms")
    _need(job.settled_day >= cutover, f"the job settled before the cut-over day {cutover}: it needs no posting record")
    _need(is_day(record["decided_day"]) and record["decided_day"] <= day, "the posting record is dated after the day it is used on")
    _need(all(isinstance(entry[name], str) and entry[name] for name in ENTRY_FIELDS[1:]), "a posting entry names its Clerk, key type and signature")
    _need(clerk_ss58 is not None, "a posting record is checked against the Clerk named in the network file (clerk_ss58); none is named")
    _need(entry["clerk_ss58"] == clerk_ss58, "the posting record is signed by another Clerk than the one named in the network file")
    from roa.common import keys as K  # key code only when there is something to verify

    try:
        ok = K.verify_signature(signing_message(record), K.signature_from_hex(entry["signature"]), entry["clerk_ss58"], entry["key_type"])
    except Exception:  # a malformed signature, address or key type fails closed
        ok = False
    _need(ok is True, "the posting record is not signed by the named Clerk")
    return record["posted_day"]
