"""The monthly signed record.

One document per month, signed by the owner's record key, says what the subnet did in
that month and pins every detail by hash:

    the parameter file in force and the emission split in force
    every epoch: the hash of its evidence and the hash of the row that was set
    the head of the escrow ledger and the Treasury's statement
    the penalty decisions (counts and the root of their hashes)
    what the judges cost, by model family
    the owner's review of the validator operator, and the operator's repayment
    the hash of the month before

This replaces the daily on-chain anchor of the earlier design (owner decision: sign
the monthly record instead). What that changes, said plainly:

    still true      every epoch's evidence is published on the day, names the hash of
                    the evidence before it, and can be recomputed by anyone
    new             one signature a month covers all of it; the record's hash MAY also
                    be written to the chain once a month (an unsigned instruction is
                    produced; the owner decides and signs)
    weaker          between two month-ends, nothing on chain pins the daily files. A
                    reader who wants proof inside a month keeps the daily files: each
                    names the one before it, and the month's record names them all.

Signers (CANONICAL-V3 row 13):

    target   the record's hash comes from the Treasury multisig (its signer key signs
             the record), 2 Verifiers sign, the validator Operator signs the weight
             section. The owner never signs alone.
    interim  until the multisig and the bench exist: ONE hardware-key signer, and the
             record carries the label "Interim record - one signer - not independently
             reconciled". A record without that label is refused with one signer.

Every signature can be checked offline with the network's own tools.
"""

from __future__ import annotations

import calendar
import datetime as _dt
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.common.merkle import merkle_root
from roa.economy import signed as S
from roa.economy.params import EconomyParams
from roa.economy.split import SplitVector

RECORD_SCHEMA = "roa.monthly-record/1"
BUNDLE_SCHEMA = "roa.monthly-record-bundle/1"
ROLE_OWNER = "owner"  # v2 name of the record signer; kept for readers of old files
ROLE_SIGNER = "record-signer"
ROLE_OPERATOR = "operator"
ROLE_VERIFIER = "verifier"
MODE_TARGET = "target"
MODE_INTERIM = "interim"
INTERIM_LABEL = "Interim record - one signer - not independently reconciled"
TARGET_VERIFIERS = 2
ZERO_HASH = "0" * 64
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class RecordError(RoaError):
    """The monthly record could not be made or does not hold."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise RecordError(message)


def month_bounds(month: str) -> tuple[str, str]:
    """('2026-11-01', '2026-12-01') for '2026-11': first day, and first day after."""
    _need(isinstance(month, str) and bool(_MONTH.match(month)), "a month is written YYYY-MM")
    year, number = int(month[:4]), int(month[5:])
    first = _dt.date(year, number, 1)
    last = calendar.monthrange(year, number)[1]
    return first.isoformat(), (first + _dt.timedelta(days=last)).isoformat()


def previous_month(month: str) -> str:
    first = _dt.date.fromisoformat(month_bounds(month)[0])
    before = first - _dt.timedelta(days=1)
    return f"{before.year:04d}-{before.month:02d}"


@dataclass(frozen=True)
class EpochLine:
    """One epoch as published: its day, its evidence, the row that was set."""

    day: str
    evidence_sha256: str
    vector_sha256: str | None  # None = an empty row (every UID paid the same)
    weights_block: int | None  # None = the row was not set on chain

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "evidence_sha256": self.evidence_sha256,
            "vector_sha256": self.vector_sha256,
            "weights_block": self.weights_block,
        }


def _root(hashes: Sequence[str]) -> str:
    return merkle_root([bytes.fromhex(item) for item in hashes]).hex() if hashes else ZERO_HASH


def build_record(
    *,
    netuid: int,
    network: str,
    month: str,
    made_utc: str,
    params: EconomyParams,
    split_in_force: SplitVector,
    epochs: Sequence[EpochLine],
    escrow_ledger_head: str,
    treasury_statement: Mapping[str, Any],
    penalties: Mapping[str, Any],
    penalty_decisions_root: str,
    judge_spend_microusd: Mapping[str, int],
    operator_review: Mapping[str, Any] | None,
    operator_repayment: Mapping[str, Any] | None,
    previous_record_sha256: str | None,
    through_day: str | None = None,
    interim: bool = True,
) -> dict[str, Any]:
    """Make the month's record (not yet signed). Raises when an input does not belong."""
    first_day, after_last = month_bounds(month)
    ordered = sorted(epochs, key=lambda line: line.day)
    days = [line.day for line in ordered]
    _need(len(set(days)) == len(days), "two epochs name the same day")
    for line in ordered:
        _need(first_day <= line.day < after_last, f"the epoch of {line.day} is not in {month}")
        _need(is_sha256_hex(line.evidence_sha256), "an epoch's evidence hash must be 64 lower-case hex characters")
        _need(line.vector_sha256 is None or is_sha256_hex(line.vector_sha256), "a row hash must be 64 lower-case hex characters")
    _need(is_sha256_hex(escrow_ledger_head), "the escrow ledger head must be a hash")
    _need(is_sha256_hex(penalty_decisions_root), "the penalty root must be a hash")
    _need(
        previous_record_sha256 is None or is_sha256_hex(previous_record_sha256),
        "the previous record's hash must be a hash, or null for the first month",
    )
    _need(treasury_statement.get("period") == month, "the Treasury statement is for another period")
    _need(is_sha256_hex(treasury_statement.get("sha256")), "the Treasury statement carries no hash")
    for family, spent in judge_spend_microusd.items():
        _need(isinstance(family, str) and not isinstance(spent, bool) and isinstance(spent, int) and spent >= 0, "judge spend is whole micro-dollars by family")

    end = after_last if through_day is None else min(after_last, (_dt.date.fromisoformat(through_day) + _dt.timedelta(days=1)).isoformat())
    expected = []
    cursor = _dt.date.fromisoformat(first_day)
    while cursor.isoformat() < end:
        expected.append(cursor.isoformat())
        cursor += _dt.timedelta(days=1)
    missing = [day for day in expected if day not in set(days)]
    not_set = [line.day for line in ordered if line.weights_block is None]

    return {
        "schema": RECORD_SCHEMA,
        "netuid": netuid,
        "network": network,
        "month": month,
        "made_utc": made_utc,
        "params_sha256": params.sha256,
        "split_in_force": split_in_force.to_dict(),
        "epochs": {
            "count": len(ordered),
            "first_day": days[0] if days else None,
            "last_day": days[-1] if days else None,
            "evidence_root": _root([line.evidence_sha256 for line in ordered]),
            "vectors_root": _root([line.vector_sha256 or ZERO_HASH for line in ordered]),
            "days_without_evidence": missing,
            "days_without_weights": not_set,
            "lines": [line.to_dict() for line in ordered],
        },
        "escrow_ledger_head": escrow_ledger_head,
        "treasury": {
            "statement_sha256": treasury_statement["sha256"],
            "display_currency": "USD",
            "income_usd_micro": treasury_statement["income"]["total_usd_micro"],
            "income_by_source_usd_micro": dict(treasury_statement["income"]["usd_micro"]),
            "spending_usd_micro": treasury_statement["spending"]["total_usd_micro"],
            "net_usd_micro": treasury_statement["net_usd_micro"],
            "holdings_usd_micro": treasury_statement["holdings"]["total_usd_micro"],
            "unpriced_assets": list(treasury_statement["holdings"]["unpriced_assets"]),
        },
        "penalties": {"summary": dict(penalties), "decisions_root": penalty_decisions_root},
        "judges": {
            "spend_microusd_by_family": dict(sorted(judge_spend_microusd.items())),
            "total_microusd": sum(judge_spend_microusd.values()),
        },
        "operator": {
            "review": None if operator_review is None else dict(operator_review),
            "repayment": None if operator_repayment is None else dict(operator_repayment),
        },
        "previous_record_sha256": previous_record_sha256,
        "signing": (
            {"mode": MODE_INTERIM, "label": INTERIM_LABEL}
            if interim
            else {"mode": MODE_TARGET, "label": None, "verifiers_required": TARGET_VERIFIERS, "operator_signs": "weight section"}
        ),
    }


def record_sha256(record: Mapping[str, Any]) -> str:
    return hash_canonical(dict(record))


def sign_record(record: Mapping[str, Any], signer: Any) -> dict[str, Any]:
    """One signature over the record's exact text (domain ROA-MONTHLY-RECORD/1)."""
    _need(record.get("schema") == RECORD_SCHEMA, f"not a {RECORD_SCHEMA} document")
    return S.seal(record, S.DOMAIN_MONTHLY, signer).to_dict()


def bundle(record: Mapping[str, Any], signatures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The published file: the record's hash and every signature over it."""
    return {
        "schema": BUNDLE_SCHEMA,
        "record_sha256": record_sha256(record),
        "signatures": [dict(item) for item in signatures],
    }


def verify_bundle(
    published: Mapping[str, Any],
    owner_address: str,
    owner_key_type: str = "sr25519",
    operator_address: str | None = None,
    operator_key_type: str = "sr25519",
    verifier_addresses: Sequence[str] = (),
    verifier_key_type: str = "sr25519",
) -> dict[str, Any]:
    """Check a published record offline. Returns the record; raises RecordError on any break.

    owner_address is the RECORD SIGNER: the multisig's signer key (target) or the interim
    hardware-key holder (interim). Its signature is always required. An interim record
    must carry INTERIM_LABEL; a target record also needs the Operator's signature and 2
    Verifiers' signatures. When operator_address is given it is required in both modes.
    Addresses and key types come from the reader's own notes, never from the file.
    """
    _need(isinstance(published, Mapping) and published.get("schema") == BUNDLE_SCHEMA, f"not a {BUNDLE_SCHEMA} file")
    _need(is_valid_ss58(owner_address), "the record signer's address is not a valid address")
    signatures = published.get("signatures")
    _need(isinstance(signatures, list) and bool(signatures), "the file carries no signature")
    wanted = {owner_address: (ROLE_OWNER, owner_key_type)}
    if operator_address is not None:
        _need(operator_address != owner_address, "owner and operator must be different keys")
        wanted[operator_address] = (ROLE_OPERATOR, operator_key_type)
    verifiers_found: set[str] = set()
    for address in verifier_addresses:
        _need(address not in wanted, "a Verifier must be a different key from the record signer and the operator")
        wanted[address] = (ROLE_VERIFIER, verifier_key_type)
    found: dict[str, dict[str, Any]] = {}
    for item in signatures:
        try:
            signed = S.parse(item)
        except S.SignedError as exc:
            raise RecordError(f"a signature is malformed: {exc}") from None
        _need(signed.domain == S.DOMAIN_MONTHLY, "a signature is for another kind of record")
        _need(signed.payload_sha256 == published.get("record_sha256"), "a signature is over another record")
        if signed.signer in wanted:
            role, key_type = wanted[signed.signer]
            _need(S.verify(signed, key_type), f"the {role}'s signature does not hold")
            found[role] = signed.record()
            if role == ROLE_VERIFIER:
                verifiers_found.add(signed.signer)
    _need(ROLE_OWNER in found, "the record signer's signature is missing")
    if operator_address is not None:
        _need(ROLE_OPERATOR in found, "the operator's signature is missing")
    record = found[ROLE_OWNER]
    _need(record.get("schema") == RECORD_SCHEMA, f"the signed text is not a {RECORD_SCHEMA} document")
    signing = record.get("signing")
    _need(isinstance(signing, Mapping) and signing.get("mode") in (MODE_TARGET, MODE_INTERIM), "the record does not say how it is signed")
    if signing["mode"] == MODE_INTERIM:
        _need(signing.get("label") == INTERIM_LABEL, "an interim record must carry the label: " + INTERIM_LABEL)
    else:
        _need(ROLE_OPERATOR in found, "a target record needs the Operator's signature (weight section)")
        _need(len(verifiers_found) >= TARGET_VERIFIERS, "a target record needs 2 Verifiers' signatures")
    lines = record["epochs"]["lines"]
    _need(record["epochs"]["count"] == len(lines), "the epoch count does not match the lines")
    _need(
        record["epochs"]["evidence_root"] == _root([line["evidence_sha256"] for line in lines]),
        "the evidence root does not match the epoch lines",
    )
    _need(
        record["epochs"]["vectors_root"] == _root([line["vector_sha256"] or ZERO_HASH for line in lines]),
        "the vectors root does not match the epoch lines",
    )
    return record


def check_month_chain(records: Sequence[Mapping[str, Any]]) -> None:
    """Records in month order: each must name the hash of the one before it."""
    previous: Mapping[str, Any] | None = None
    for record in records:
        if previous is None:
            previous = record
            continue
        _need(record["month"] == _next_month(previous["month"]), f"{record['month']} does not follow {previous['month']}")
        _need(
            record["previous_record_sha256"] == record_sha256(previous),
            f"the record of {record['month']} does not name the record of {previous['month']}",
        )
        previous = record


def _next_month(month: str) -> str:
    after = _dt.date.fromisoformat(month_bounds(month)[1])
    return f"{after.year:04d}-{after.month:02d}"


def anchor_instruction(record: Mapping[str, Any]) -> dict[str, Any]:
    """An UNSIGNED instruction to write the record's hash on chain once. Optional; the
    owner decides and signs. [A] The call (a remark or a commitment) and its fee must be
    confirmed on the day."""
    return {
        "instruction": "anchor-monthly-record",
        "month": record["month"],
        "netuid": record["netuid"],
        "text": f"{S.DOMAIN_MONTHLY} {record_sha256(record)}",
        "call": "System.remark",
        "signed": False,
    }


# ---------------------------------------------------------------------------
# v3.1 (BUILD-NOTES item 8): the target-mode signing flow and the multisig anchor
# ---------------------------------------------------------------------------

SIGNING_REQUEST_SCHEMA = "roa.monthly-signing-request/1"
ANCHOR_SCHEMA = "roa.monthly-anchor/1"
_SIGNER_ROLES = (ROLE_SIGNER, ROLE_OPERATOR, ROLE_VERIFIER)


def signing_request(record: Mapping[str, Any], signers: Mapping[str, str]) -> dict[str, Any]:
    """What every signer receives: the record, its hash, and who must sign it.

    signers maps address -> role (record-signer, operator, verifier). A target record
    names one record signer, one Operator and at least 2 Verifiers, all different keys;
    an interim record names the record signer (and may name the Operator).
    """
    _need(isinstance(record, Mapping) and record.get("schema") == RECORD_SCHEMA, f"not a {RECORD_SCHEMA} document")
    mode = record["signing"]["mode"]
    for address, role in signers.items():
        _need(is_valid_ss58(address), "a signer's address is not valid")
        _need(role in _SIGNER_ROLES, "a signer's role is record-signer, operator or verifier")
    roles = list(signers.values())
    _need(roles.count(ROLE_SIGNER) == 1, "exactly one record signer")
    if mode == MODE_TARGET:
        _need(roles.count(ROLE_OPERATOR) == 1, "a target record needs exactly one Operator")
        _need(roles.count(ROLE_VERIFIER) >= TARGET_VERIFIERS, "a target record needs at least 2 Verifiers")
    return {
        "schema": SIGNING_REQUEST_SCHEMA,
        "record_sha256": record_sha256(record),
        "mode": mode,
        "signers": [{"address": address, "role": role} for address, role in sorted(signers.items())],
        "record": dict(record),
    }


def add_signature(published: Mapping[str, Any], signature: Mapping[str, Any], request: Mapping[str, Any]) -> dict[str, Any]:
    """Add one signer's signature to the bundle after checking it. Returns a new bundle."""
    _need(published.get("schema") == BUNDLE_SCHEMA, f"not a {BUNDLE_SCHEMA} file")
    _need(request.get("schema") == SIGNING_REQUEST_SCHEMA, f"not a {SIGNING_REQUEST_SCHEMA} file")
    _need(published.get("record_sha256") == request.get("record_sha256"), "the bundle and the request are for different records")
    try:
        signed = S.parse(signature)
    except S.SignedError as exc:
        raise RecordError(f"the signature is malformed: {exc}") from None
    roles = {item["address"]: item["role"] for item in request["signers"]}
    _need(signed.domain == S.DOMAIN_MONTHLY, "the signature is for another kind of record")
    _need(signed.payload_sha256 == published["record_sha256"], "the signature is over another record")
    _need(signed.signer in roles, "this key is not one of the record's signers")
    _need(S.verify(signed, signed.key_type), "the signature does not hold")
    _need(signed.record() == request["record"], "the signed text is not the requested record")
    present = {S.parse(item).signer for item in published.get("signatures", [])}
    _need(signed.signer not in present, "this signer has signed already")
    return {**published, "signatures": [*published.get("signatures", []), dict(signature)]}


def missing_signatures(published: Mapping[str, Any], request: Mapping[str, Any]) -> list[dict[str, str]]:
    """The signers still to sign (address and role)."""
    present = {S.parse(item).signer for item in published.get("signatures", [])}
    return [dict(item) for item in request["signers"] if item["address"] not in present]


def multisig_anchor(published: Mapping[str, Any], signatories: Sequence[str], threshold: int) -> dict[str, Any]:
    """An UNSIGNED instruction: write the record's hash on chain from the signers' multisig.

    threshold-of-n of the record's signers approve one remark that names the record hash.
    anchor_sha256 binds the hash, the sorted signatories and the threshold, so every
    signer approves the same thing. [A] The chain's own multisig call hash is computed by
    the wallet tool when the owner submits; the call and its fee are confirmed on the day.
    """
    _need(published.get("schema") == BUNDLE_SCHEMA, f"not a {BUNDLE_SCHEMA} file")
    accounts = sorted(signatories)
    _need(len(set(accounts)) == len(accounts) and len(accounts) >= 2, "a multisig needs two or more different signatories")
    _need(all(is_valid_ss58(address) for address in accounts), "a signatory's address is not valid")
    _need(isinstance(threshold, int) and 2 <= threshold <= len(accounts), "the threshold is 2 to the number of signatories")
    signed_by = {S.parse(item).signer for item in published.get("signatures", [])}
    _need(set(accounts) <= signed_by, "every signatory must have signed the record first")
    body = {"record_sha256": published["record_sha256"], "signatories": accounts, "threshold": threshold}
    return {
        "schema": ANCHOR_SCHEMA,
        "instruction": "anchor-monthly-record-multisig",
        **body,
        "anchor_sha256": hash_canonical(body),
        "remark": f"{S.DOMAIN_MONTHLY} {published['record_sha256']}",
        "call": "Multisig.as_multi(System.remark_with_event)",
        "signed": False,
    }
