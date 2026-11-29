"""v3.1 (BUILD-NOTES item 8): the target-mode monthly record, signed by several keys.

Target mode: the record signer, the Operator and at least 2 Verifiers sign the same
record; the hash is then anchored on chain by their multisig (an unsigned instruction;
the owner submits). Every signature is checked as it is added.
"""

from __future__ import annotations

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import record as R
from roa.economy import tax as T
from roa.economy.split import SplitVector
from test_eco_pipeline_record_networks import NETUID, busy_world


def _target_record():
    world = busy_world()
    book = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock)
    start, end = R.month_bounds("2026-11")
    return R.build_record(
        netuid=NETUID, network="test", month="2026-11", made_utc="2026-12-01T06:00:00Z",
        params=world.params, split_in_force=SplitVector.of((0, 0, 1500, 4069, 4431)),
        epochs=[R.EpochLine("2026-11-13", "aa" * 32, "bb" * 32, 1000)],
        escrow_ledger_head=world.ledger.head_hash(),
        treasury_statement=book.statement("2026-11", start + "T00:00:00Z", end + "T00:00:00Z"),
        penalties={"decisions": 0, "by_step": {}, "by_offence": {}, "overturned": 0},
        penalty_decisions_root="0" * 64, judge_spend_microusd={"claude": 0},
        operator_review={"findings": [], "action": "none", "instruction": None},
        operator_repayment={"month": "2026-10", "due_usd_micro": 0, "paid_usd_micro": 0},
        previous_record_sha256=None, through_day="2026-11-30", interim=False,
    )  # fmt: skip


def _keys():
    return {role: throwaway_keypair() for role in ("signer", "operator", "v1", "v2")}


def _request(record, keys):
    roles = {keys["signer"].ss58_address: R.ROLE_SIGNER, keys["operator"].ss58_address: R.ROLE_OPERATOR,
             keys["v1"].ss58_address: R.ROLE_VERIFIER, keys["v2"].ss58_address: R.ROLE_VERIFIER}  # fmt: skip
    return R.signing_request(record, roles)


def test_target_record_collects_every_signature_then_verifies() -> None:
    record, keys = _target_record(), _keys()
    assert record["signing"]["mode"] == R.MODE_TARGET
    request = _request(record, keys)
    published = R.bundle(record, [])
    assert len(R.missing_signatures(published, request)) == 4
    for name in ("signer", "operator", "v1"):
        published = R.add_signature(published, R.sign_record(record, keys[name]), request)
    assert [item["role"] for item in R.missing_signatures(published, request)] == [R.ROLE_VERIFIER]
    with pytest.raises(R.RecordError, match="2 Verifiers"):
        R.verify_bundle(published, keys["signer"].ss58_address, operator_address=keys["operator"].ss58_address,
                        verifier_addresses=[keys["v1"].ss58_address, keys["v2"].ss58_address])  # fmt: skip
    published = R.add_signature(published, R.sign_record(record, keys["v2"]), request)
    assert R.missing_signatures(published, request) == []
    assert R.verify_bundle(
        published, keys["signer"].ss58_address, operator_address=keys["operator"].ss58_address,
        verifier_addresses=[keys["v1"].ss58_address, keys["v2"].ss58_address],
    ) == record  # fmt: skip


def test_add_signature_refuses_strangers_twice_and_other_texts() -> None:
    record, keys = _target_record(), _keys()
    request = _request(record, keys)
    published = R.add_signature(R.bundle(record, []), R.sign_record(record, keys["signer"]), request)
    with pytest.raises(R.RecordError, match="signed already"):
        R.add_signature(published, R.sign_record(record, keys["signer"]), request)
    with pytest.raises(R.RecordError, match="not one of the record's signers"):
        R.add_signature(published, R.sign_record(record, throwaway_keypair()), request)
    other = dict(record, made_utc="2026-12-02T06:00:00Z")
    with pytest.raises(R.RecordError, match="another record"):
        R.add_signature(published, R.sign_record(other, keys["operator"]), request)


def test_signing_request_needs_the_target_cast() -> None:
    record, keys = _target_record(), _keys()
    with pytest.raises(R.RecordError, match="at least 2 Verifiers"):
        R.signing_request(record, {keys["signer"].ss58_address: R.ROLE_SIGNER, keys["operator"].ss58_address: R.ROLE_OPERATOR,
                                   keys["v1"].ss58_address: R.ROLE_VERIFIER})  # fmt: skip
    with pytest.raises(R.RecordError, match="exactly one Operator"):
        R.signing_request(record, {keys["signer"].ss58_address: R.ROLE_SIGNER, keys["v1"].ss58_address: R.ROLE_VERIFIER,
                                   keys["v2"].ss58_address: R.ROLE_VERIFIER})  # fmt: skip


def test_multisig_anchor_binds_hash_signatories_and_threshold() -> None:
    record, keys = _target_record(), _keys()
    request = _request(record, keys)
    published = R.bundle(record, [])
    for name in ("signer", "operator", "v1", "v2"):
        published = R.add_signature(published, R.sign_record(record, keys[name]), request)
    signatories = [keys[name].ss58_address for name in ("signer", "operator", "v1", "v2")]
    anchor = R.multisig_anchor(published, signatories, threshold=3)
    assert anchor["record_sha256"] == published["record_sha256"] and anchor["signed"] is False
    assert anchor["signatories"] == sorted(signatories) and anchor["threshold"] == 3
    again = R.multisig_anchor(published, list(reversed(signatories)), threshold=3)
    assert again["anchor_sha256"] == anchor["anchor_sha256"]  # order does not matter
    assert R.multisig_anchor(published, signatories, threshold=2)["anchor_sha256"] != anchor["anchor_sha256"]
    with pytest.raises(R.RecordError, match="threshold"):
        R.multisig_anchor(published, signatories, threshold=5)
    with pytest.raises(R.RecordError, match="signed the record first"):
        R.multisig_anchor(published, [*signatories, throwaway_keypair().ss58_address], threshold=3)
