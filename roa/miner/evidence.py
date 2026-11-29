"""US-dollar evidence: what a citizen may claim, and in which form.

The value part of the score counts verified US dollars (plan v2 5.3, Incentive
Mechanism section 4): 1 value unit = 1 US dollar of verified net value. A citizen
CLAIMS value in its work record; the validator CHECKS every claim against the
Treasury ledger and the chain before a single cent counts. Nothing here grants value.

Three kinds of evidence

task-posted-value   work value. The task was posted on the board with a dollar value
                    from the public rate card. Counted as posted value x quality x share.
treasury-receipt    cash value. Money that reached the Treasury because of this work
                    (TAO, USDC, another subnet's alpha, or a bank payment), with the
                    payment reference that names the citizen. Counted after the hold
                    (7 days on-chain, 30 days for reversible payments).
attestation         a signed statement by a third party (for example the auditor)
                    that names a dollar value.

Amounts are whole US cents. There is no currency field, because there is no other
currency: an amount in any other unit must be converted by the Treasury's published
price method first, and the citizen states the dollar figure it expects.

What never counts (the validator refuses it; listed here so a citizen does not try):
the Republic's own alpha bought on the market, the 10% tithe, and money that came
from the Treasury itself.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from roa.common.canonical import is_sha256_hex
from roa.common.keys import ALLOWED_KEY_TYPES, is_valid_ss58, signature_from_hex, signature_to_hex, sign_message, signer_key_type, verify_signature
from roa.miner.records import DOMAIN_ATTEST, RecordError, cents, signing_message

KIND_TASK_VALUE = "task-posted-value"
KIND_TREASURY_RECEIPT = "treasury-receipt"
KIND_ATTESTATION = "attestation"
KINDS = (KIND_TASK_VALUE, KIND_TREASURY_RECEIPT, KIND_ATTESTATION)

#: What the Treasury can receive (plan v2 section 7). Its own alpha is not in the list.
ASSETS = ("TAO", "USDC", "ALPHA", "BANK-USD")
NETWORKS = ("finney", "base", "bank")

_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_TX = re.compile(r"^0x[0-9a-f]{64}$")
_AMOUNT = re.compile(r"^[0-9]{1,18}(\.[0-9]{1,18})?$")


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise RecordError(message)


def _fields(item: Mapping[str, Any], allowed: set[str], where: str) -> None:
    _need(isinstance(item, Mapping), f"{where} must be an object")
    extra, missing = set(item) - allowed, allowed - set(item)
    _need(not extra, f"{where} has unknown fields: {', '.join(sorted(extra))}")
    _need(not missing, f"{where} lacks fields: {', '.join(sorted(missing))}")


def task_posted_value(task_id: str, posted_value_cents: int, task_sha256: str) -> dict[str, Any]:
    """Claim the posted dollar value of a task from the board."""
    item = {"kind": KIND_TASK_VALUE, "task_id": task_id, "posted_value_cents": posted_value_cents, "task_sha256": task_sha256}
    check_evidence(item, "evidence")
    return item


def treasury_receipt(
    *,
    asset: str,
    amount: str,
    claimed_usd_cents: int,
    reference: str,
    received_utc: str,
    network: str,
    block_number: int | None,
    tx_hash: str | None,
    payer_ref: str,
    alpha_netuid: int | None = None,
) -> dict[str, Any]:
    """Claim money that reached the Treasury because of this work.

    amount             the amount in the asset's own unit, as decimal text ("12.5").
    claimed_usd_cents  the dollar value the citizen expects; the validator recomputes it.
    reference          the payment reference that names the citizen (plan v2 5.3).
    payer_ref          the payer's public reference or pseudonym.
    """
    item = {
        "kind": KIND_TREASURY_RECEIPT,
        "asset": asset,
        "alpha_netuid": alpha_netuid,
        "amount": amount,
        "claimed_usd_cents": claimed_usd_cents,
        "reference": reference,
        "received_utc": received_utc,
        "network": network,
        "block_number": block_number,
        "tx_hash": tx_hash,
        "payer_ref": payer_ref,
    }
    check_evidence(item, "evidence")
    return item


def attestation_message(statement_sha256: str) -> bytes:
    """The exact bytes a third party signs to attest a statement."""
    return signing_message(DOMAIN_ATTEST, statement_sha256)


def attestation(signer: Any, *, statement_sha256: str, claimed_usd_cents: int) -> dict[str, Any]:
    """Build an attestation signed by a third party (for example the auditor's key)."""
    signature = sign_message(signer, attestation_message(statement_sha256))
    item = {
        "kind": KIND_ATTESTATION,
        "attestor": str(signer.ss58_address),
        "key_type": signer_key_type(signer),
        "statement_sha256": statement_sha256,
        "claimed_usd_cents": claimed_usd_cents,
        "signature": signature_to_hex(signature),
    }
    check_evidence(item, "evidence")
    return item


def verify_attestation(item: Mapping[str, Any], *, key_type: str) -> bool:
    """True when the attestor's signature is good. key_type comes from the checker's records."""
    check_evidence(item, "evidence")
    if item["kind"] != KIND_ATTESTATION:
        return False
    return verify_signature(attestation_message(item["statement_sha256"]), signature_from_hex(item["signature"]), item["attestor"], key_type)


def check_evidence(item: Mapping[str, Any], where: str = "evidence") -> None:
    """Check the form of one evidence item. Raises RecordError."""
    _need(isinstance(item, Mapping), f"{where} must be an object")
    kind = item.get("kind")
    _need(kind in KINDS, f"{where}: kind must be one of {', '.join(KINDS)}")
    for name in item:
        lowered = str(name).lower()
        _need("eur" not in lowered and lowered != "currency", f"{where}: amounts are US dollars only; no currency field")
    if kind == KIND_TASK_VALUE:
        _fields(item, {"kind", "task_id", "posted_value_cents", "task_sha256"}, where)
        _need(isinstance(item["task_id"], str) and bool(_ID.match(item["task_id"])), f"{where}: task_id has an unexpected form")
        cents(item["posted_value_cents"], f"{where}.posted_value_cents")
        _need(is_sha256_hex(item["task_sha256"]), f"{where}: task_sha256 must be 64 lower-case hex characters")
        return
    if kind == KIND_TREASURY_RECEIPT:
        _fields(
            item,
            {"kind", "asset", "alpha_netuid", "amount", "claimed_usd_cents", "reference", "received_utc", "network", "block_number", "tx_hash", "payer_ref"},
            where,
        )
        _need(item["asset"] in ASSETS, f"{where}: asset must be one of {', '.join(ASSETS)}")
        netuid = item["alpha_netuid"]
        if item["asset"] == "ALPHA":
            _need(not isinstance(netuid, bool) and isinstance(netuid, int) and 1 <= netuid <= 65535, f"{where}: alpha_netuid is needed for ALPHA")
        else:
            _need(netuid is None, f"{where}: alpha_netuid is only for ALPHA")
        amount = item["amount"]
        _need(isinstance(amount, str) and bool(_AMOUNT.match(amount)), f"{where}: amount must be decimal text such as 12.5")
        try:
            _need(Decimal(amount) > 0, f"{where}: amount must be above 0")
        except InvalidOperation:
            raise RecordError(f"{where}: amount must be decimal text") from None
        cents(item["claimed_usd_cents"], f"{where}.claimed_usd_cents")
        for name in ("reference", "payer_ref"):
            value = item[name]
            _need(isinstance(value, str) and 1 <= len(value.strip()) and len(value.encode("utf-8")) <= 120, f"{where}: {name} must be a text of 1 to 120 bytes")
        _need(isinstance(item["received_utc"], str) and bool(_UTC.match(item["received_utc"])), f"{where}: received_utc must be UTC time")
        _need(item["network"] in NETWORKS, f"{where}: network must be one of {', '.join(NETWORKS)}")
        block, tx_hash = item["block_number"], item["tx_hash"]
        if item["network"] == "bank":
            _need(item["asset"] == "BANK-USD", f"{where}: a bank payment has the asset BANK-USD")
            _need(block is None and tx_hash is None, f"{where}: a bank payment has no block and no transaction hash")
        else:
            _need(item["asset"] != "BANK-USD", f"{where}: BANK-USD goes with the network bank")
            _need(not isinstance(block, bool) and isinstance(block, int) and block >= 0, f"{where}: block_number is needed for an on-chain payment")
            _need(isinstance(tx_hash, str) and bool(_TX.match(tx_hash)), f"{where}: tx_hash must be 0x and 64 lower-case hex characters")
        return
    _fields(item, {"kind", "attestor", "key_type", "statement_sha256", "claimed_usd_cents", "signature"}, where)
    _need(is_valid_ss58(item["attestor"]), f"{where}: attestor is not a valid address")
    _need(item["key_type"] in ALLOWED_KEY_TYPES, f"{where}: key_type must be sr25519 or ed25519")
    _need(is_sha256_hex(item["statement_sha256"]), f"{where}: statement_sha256 must be 64 lower-case hex characters")
    cents(item["claimed_usd_cents"], f"{where}.claimed_usd_cents")
    try:
        signature_from_hex(item["signature"])
    except (ValueError, TypeError):
        raise RecordError(f"{where}: signature must be 0x followed by 128 hex characters") from None


def claimed_total_cents(evidence: list[Mapping[str, Any]]) -> int:
    """The sum a record CLAIMS, in cents. A claim is not a credit: the validator decides."""
    total = 0
    for item in evidence:
        check_evidence(item)
        total += item["posted_value_cents"] if item["kind"] == KIND_TASK_VALUE else item["claimed_usd_cents"]
    return total
