"""Signed envelopes, work records, US-dollar evidence, the store and the reference worker."""

from __future__ import annotations

import copy
import json

import pytest

from roa.common.canonical import canonical_json, sha256_hex
from roa.common.keys import verify_signature, signature_from_hex
from roa.common.testing import throwaway_keypair
from roa.miner import evidence as ev
from roa.miner.records import (
    DOMAIN_LIVENESS,
    DOMAIN_RECEIPT,
    DOMAIN_TASK,
    DOMAIN_WORK,
    Envelope,
    RecordError,
    build_delivery,
    build_liveness,
    check_task,
    check_work,
    parse_envelope,
    seal,
    signing_message,
    verify_envelope,
    verify_liveness,
    verify_receipt,
    verify_task,
    verify_work,
)
from roa.miner.store import STATE_DONE, STATE_OFFERED, STATE_SENT, MinerStore
from roa.miner.worker import REF_DIGEST_KIND, DigestWorker, WorkError, check_digest_delivery, digest_delivery

NETUID = 7
H = "ab" * 32


def make_task(issuer, task_id: str = "T-1", **changes) -> dict:
    task = {
        "schema": "roa.task/1",
        "netuid": NETUID,
        "task_id": task_id,
        "kind": REF_DIGEST_KIND,
        "title": "Count and hash a text",
        "task_text": "The quick brown fox\njumps over the lazy dog.",
        "rubric_text": "Exact counts and the exact SHA-256.",
        "posted_value_cents": 1500,
        "tier": "A",
        "deadline_utc": "2026-12-01T00:00:00Z",
        "issuer_hotkey": issuer.ss58_address,
        "data_public": True,
    }
    task.update(changes)
    return task


def make_work(citizen, **changes) -> dict:
    record = {
        "schema": "roa.work/1",
        "netuid": NETUID,
        "task_id": "T-1",
        "task_sha256": H,
        "citizen_hotkey": citizen.ss58_address,
        "submission_nonce": "0123456789abcdef0123456789abcdef",
        "created_utc": "2026-11-12T17:00:00Z",
        "share_bp": 10_000,
        "delivery": build_delivery("the delivered text"),
        "usd_evidence": [ev.task_posted_value("T-1", 1500, H)],
        "declarations": {"self_funded": False, "related_payer_refs": [], "data_public": True},
    }
    record.update(changes)
    return record


# -- envelopes --------------------------------------------------------------


def test_the_signed_message_is_one_short_line_anyone_can_check():
    citizen = throwaway_keypair()
    envelope = seal(make_work(citizen), DOMAIN_WORK, citizen)
    message = f"ROA-WORK/1 {envelope.payload_sha256}".encode()
    assert signing_message(DOMAIN_WORK, envelope.payload_sha256) == message
    assert envelope.payload_sha256 == sha256_hex(envelope.payload.encode())
    assert envelope.payload.encode() == canonical_json(make_work(citizen))
    assert verify_signature(message, signature_from_hex(envelope.signature), citizen.ss58_address, "sr25519")
    assert envelope.signer == citizen.ss58_address and envelope.key_type == "sr25519"


def test_envelope_round_trip_and_verification():
    citizen = throwaway_keypair()
    envelope = seal(make_work(citizen), DOMAIN_WORK, citizen)
    again = parse_envelope(json.dumps(envelope.to_dict()))
    assert again == envelope and parse_envelope(envelope.to_bytes()) == envelope
    record = verify_work(again, key_type="sr25519", netuid=NETUID)
    assert record == make_work(citizen)


def test_ed25519_citizen_works_and_key_type_comes_from_the_checker():
    citizen = throwaway_keypair("ed25519")
    envelope = seal(make_work(citizen), DOMAIN_WORK, citizen)
    assert envelope.key_type == "ed25519"
    assert verify_work(envelope, key_type="ed25519", netuid=NETUID)["citizen_hotkey"] == citizen.ss58_address
    with pytest.raises(RecordError, match="signature is not valid"):
        verify_work(envelope, key_type="sr25519", netuid=NETUID)  # the registry says sr25519: refused


def test_a_signature_for_one_purpose_cannot_be_used_for_another():
    citizen = throwaway_keypair()
    liveness = seal(build_liveness("ab" * 16, hotkey=citizen.ss58_address, netuid=NETUID, time_utc="2026-11-12T17:00:00Z"), DOMAIN_LIVENESS, citizen)
    with pytest.raises(RecordError, match="not ROA-WORK/1"):
        verify_envelope(liveness, domain=DOMAIN_WORK, key_type="sr25519")
    relabelled = Envelope(**{**liveness.__dict__, "domain": DOMAIN_WORK})
    with pytest.raises(RecordError, match="signature is not valid"):
        verify_envelope(relabelled, domain=DOMAIN_WORK, key_type="sr25519")


def test_any_change_to_the_payload_breaks_the_envelope():
    citizen = throwaway_keypair()
    envelope = seal(make_work(citizen), DOMAIN_WORK, citizen)
    data = envelope.to_dict()
    changed = dict(data, payload=data["payload"].replace("1500", "9500"))
    with pytest.raises(RecordError, match="payload_sha256 does not match"):
        parse_envelope(changed)
    rehashed = dict(changed, payload_sha256=sha256_hex(changed["payload"].encode()))
    with pytest.raises(RecordError, match="signature is not valid"):
        verify_work(parse_envelope(rehashed), key_type="sr25519", netuid=NETUID)


def test_someone_else_cannot_sign_a_record_in_a_citizens_name():
    citizen, thief = throwaway_keypair(), throwaway_keypair()
    forged = seal(make_work(citizen), DOMAIN_WORK, thief)
    with pytest.raises(RecordError, match="another citizen than its signer"):
        verify_work(forged, key_type="sr25519", netuid=NETUID)
    with pytest.raises(RecordError, match="another subnet"):
        verify_work(seal(make_work(citizen), DOMAIN_WORK, citizen), key_type="sr25519", netuid=8)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(schema="roa.signed/2"), "schema"),
        (lambda d: d.update(domain="ROA-OTHER/1"), "unknown signing domain"),
        (lambda d: d.update(extra=1), "unknown fields"),
        (lambda d: d.pop("signature"), "lacks fields"),
        (lambda d: d.update(signature="0x1234"), "signature must be"),
        (lambda d: d.update(signer="not-an-address"), "not a valid address"),
        (lambda d: d.update(key_type="ecdsa"), "key_type"),
    ],
)
def test_malformed_envelopes_are_refused(mutate, message):
    citizen = throwaway_keypair()
    data = seal(make_work(citizen), DOMAIN_WORK, citizen).to_dict()
    mutate(data)
    with pytest.raises(RecordError, match=message):
        parse_envelope(data)


def test_payload_must_be_canonical_json_and_not_too_large():
    citizen = throwaway_keypair()
    data = seal(make_work(citizen), DOMAIN_WORK, citizen).to_dict()
    spaced = json.dumps(json.loads(data["payload"]), indent=1)
    with pytest.raises(RecordError, match="not canonical JSON"):
        parse_envelope(dict(data, payload=spaced, payload_sha256=sha256_hex(spaced.encode())))
    with pytest.raises(RecordError, match="not JSON"):
        parse_envelope(b"{not json")
    with pytest.raises(RecordError, match="canonical JSON"):
        seal({"amount": 1.5}, DOMAIN_WORK, citizen)  # floats are refused
    with pytest.raises(RecordError, match="larger than"):
        seal({"blob": "x" * 70_000}, DOMAIN_WORK, citizen)


# -- tasks, receipts, liveness ----------------------------------------------


def test_task_offer_must_be_signed_by_the_issuer_it_names():
    board, other = throwaway_keypair(), throwaway_keypair()
    good = seal(make_task(board), DOMAIN_TASK, board)
    assert verify_task(good, key_type="sr25519", netuid=NETUID)["posted_value_cents"] == 1500
    with pytest.raises(RecordError, match="another issuer"):
        verify_task(seal(make_task(board), DOMAIN_TASK, other), key_type="sr25519", netuid=NETUID)
    with pytest.raises(RecordError, match="another subnet"):
        verify_task(good, key_type="sr25519", netuid=9)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"posted_value_cents": 15.0}, "whole number"),
        ({"posted_value_cents": -1}, "between 0"),
        ({"posted_value_cents": True}, "whole number"),
        ({"tier": "D"}, "tier"),
        ({"kind": "No Kind"}, "kind"),
        ({"deadline_utc": "tomorrow"}, "UTC time"),
        ({"task_text": "x" * 3001}, "longer than 3000"),
        ({"data_public": "yes"}, "data_public"),
        ({"posted_value_eur": 5}, "unknown fields"),
    ],
)
def test_bad_task_offers(changes, message):
    with pytest.raises(RecordError, match=message):
        check_task(make_task(throwaway_keypair(), **changes))


def test_receipt_is_bound_to_the_validator_and_to_the_work():
    validator, other = throwaway_keypair(), throwaway_keypair()
    receipt = {"schema": "roa.receipt/1", "work_sha256": H, "received_utc": "2026-11-12T17:01:00Z", "status": "received", "reason": ""}
    envelope = seal(receipt, DOMAIN_RECEIPT, validator)
    assert verify_receipt(envelope, key_type="sr25519", validator_hotkey=validator.ss58_address, work_sha256=H) == receipt
    with pytest.raises(RecordError, match="another work record"):
        verify_receipt(envelope, key_type="sr25519", validator_hotkey=validator.ss58_address, work_sha256="cd" * 32)
    with pytest.raises(RecordError, match="another hotkey"):
        verify_receipt(seal(receipt, DOMAIN_RECEIPT, other), key_type="sr25519", validator_hotkey=validator.ss58_address, work_sha256=H)
    with pytest.raises(RecordError, match="status"):
        verify_receipt(seal(dict(receipt, status="paid"), DOMAIN_RECEIPT, validator), key_type="sr25519", validator_hotkey=validator.ss58_address, work_sha256=H)


def test_liveness_answer():
    citizen = throwaway_keypair()
    challenge = "5c" * 32
    answer = build_liveness(challenge, hotkey=citizen.ss58_address, netuid=NETUID, time_utc="2026-11-12T17:00:00Z")
    envelope = seal(answer, DOMAIN_LIVENESS, citizen)
    assert verify_liveness(envelope, key_type="sr25519", hotkey=citizen.ss58_address, challenge=challenge, netuid=NETUID) == answer
    with pytest.raises(RecordError, match="another challenge"):
        verify_liveness(envelope, key_type="sr25519", hotkey=citizen.ss58_address, challenge="5d" * 32, netuid=NETUID)
    for bad in ("zz" * 16, "ab" * 8, "ab" * 65, "abc" * 11, 12345):
        with pytest.raises(RecordError, match="challenge"):
            build_liveness(bad, hotkey=citizen.ss58_address, netuid=NETUID, time_utc="2026-11-12T17:00:00Z")


# -- work records -----------------------------------------------------------


def test_work_record_needs_dollar_evidence():
    citizen = throwaway_keypair()
    assert check_work(make_work(citizen))["share_bp"] == 10_000
    with pytest.raises(RecordError, match="usd_evidence needs 1 to 16 items"):
        check_work(make_work(citizen, usd_evidence=[]))


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"share_bp": 0}, "share_bp"),
        ({"share_bp": 10_001}, "share_bp"),
        ({"submission_nonce": "xyz"}, "submission_nonce"),
        ({"created_utc": "2026-11-12 17:00"}, "UTC time"),
        ({"task_sha256": "AB" * 32}, "task_sha256"),
        ({"citizen_hotkey": "nobody"}, "not a valid address"),
        ({"netuid": 70000}, "netuid"),
        ({"bonus": 1}, "unknown fields"),
        ({"declarations": {"self_funded": "no", "related_payer_refs": [], "data_public": True}}, "self_funded"),
        ({"declarations": {"self_funded": False, "related_payer_refs": [], "data_public": True, "note": "x"}}, "unknown fields"),
    ],
)
def test_bad_work_records(changes, message):
    with pytest.raises(RecordError, match=message):
        check_work(make_work(throwaway_keypair(), **changes))


def test_delivery_hash_must_match_the_text_and_size_is_limited():
    citizen = throwaway_keypair()
    delivery = build_delivery("hello")
    assert delivery["sha256"] == sha256_hex(b"hello") and delivery["bytes"] == 5
    with pytest.raises(RecordError, match="sha256 does not match"):
        check_work(make_work(citizen, delivery=dict(delivery, sha256="cd" * 32)))
    with pytest.raises(RecordError, match="bytes does not match"):
        check_work(make_work(citizen, delivery=dict(delivery, bytes=6)))
    with pytest.raises(RecordError, match="longer than 20000"):
        check_work(make_work(citizen, delivery=build_delivery("x" * 20_001)))
    with pytest.raises(RecordError, match="a text or at least one artifact"):
        check_work(make_work(citizen, delivery={"media_type": "text/plain", "text": None, "sha256": H, "bytes": 0, "artifacts": []}))
    artifact = {"name": "report.pdf", "sha256": H, "bytes": 1234, "uri": "https://files.example/report.pdf"}
    by_hash = {"media_type": "application/pdf", "text": None, "sha256": H, "bytes": 1234, "artifacts": [artifact]}
    assert check_work(make_work(citizen, delivery=by_hash))["delivery"]["artifacts"] == [artifact]
    with pytest.raises(RecordError, match="https address"):
        check_work(make_work(citizen, delivery=dict(by_hash, artifacts=[dict(artifact, uri="http://files.example/r.pdf")])))


# -- US-dollar evidence -----------------------------------------------------


def test_the_three_kinds_of_evidence_and_the_claimed_total():
    auditor = throwaway_keypair()
    posted = ev.task_posted_value("T-1", 1500, H)
    onchain = ev.treasury_receipt(
        asset="TAO", amount="12.5", claimed_usd_cents=258_862, reference="ROA-T-1-citizen-12", received_utc="2026-11-12T16:00:00Z",
        network="finney", block_number=9_491_165, tx_hash="0x" + "cd" * 32, payer_ref="customer-771",
    )
    bank = ev.treasury_receipt(
        asset="BANK-USD", amount="100.00", claimed_usd_cents=10_000, reference="ROA-T-1", received_utc="2026-11-12T16:00:00Z",
        network="bank", block_number=None, tx_hash=None, payer_ref="customer-771",
    )
    alpha = ev.treasury_receipt(
        asset="ALPHA", alpha_netuid=64, amount="3", claimed_usd_cents=900, reference="ROA-T-1", received_utc="2026-11-12T16:00:00Z",
        network="finney", block_number=1, tx_hash="0x" + "ef" * 32, payer_ref="p",
    )
    attested = ev.attestation(auditor, statement_sha256=H, claimed_usd_cents=5_000)
    assert ev.verify_attestation(attested, key_type="sr25519") is True
    assert ev.verify_attestation(dict(attested, statement_sha256="cd" * 32), key_type="sr25519") is False
    assert ev.verify_attestation(posted, key_type="sr25519") is False
    assert ev.claimed_total_cents([posted, onchain, bank, alpha, attested]) == 1500 + 258_862 + 10_000 + 900 + 5_000
    citizen = throwaway_keypair()
    record = check_work(make_work(citizen, usd_evidence=[posted, onchain, bank, alpha, attested]))
    assert verify_work(seal(record, DOMAIN_WORK, citizen), key_type="sr25519", netuid=NETUID) == record


def receipt(**changes) -> dict:
    item = {
        "kind": "treasury-receipt", "asset": "USDC", "alpha_netuid": None, "amount": "25", "claimed_usd_cents": 2500,
        "reference": "ROA-T-1", "received_utc": "2026-11-12T16:00:00Z", "network": "base", "block_number": 5,
        "tx_hash": "0x" + "cd" * 32, "payer_ref": "customer-1",
    }
    item.update(changes)
    return item


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"asset": "EUR"}, "asset must be one of"),
        ({"asset": "ROA-ALPHA"}, "asset must be one of"),
        ({"currency": "EUR"}, "US dollars only"),
        ({"claimed_eur_cents": 5}, "US dollars only"),
        ({"claimed_usd_cents": 25.0}, "whole number"),
        ({"claimed_usd_cents": -5}, "between 0"),
        ({"amount": 25}, "decimal text"),
        ({"amount": "0"}, "above 0"),
        ({"amount": "-3"}, "decimal text"),
        ({"amount": "1e3"}, "decimal text"),
        ({"tx_hash": None}, "tx_hash"),
        ({"block_number": None}, "block_number"),
        ({"network": "ethereum"}, "network must be one of"),
        ({"network": "bank"}, "BANK-USD"),
        ({"asset": "BANK-USD"}, "BANK-USD goes with the network bank"),
        ({"asset": "ALPHA"}, "alpha_netuid is needed"),
        ({"alpha_netuid": 5}, "only for ALPHA"),
        ({"reference": ""}, "reference"),
        ({"received_utc": "today"}, "received_utc"),
        ({"note": "x"}, "unknown fields"),
    ],
)
def test_bad_treasury_receipts(changes, message):
    with pytest.raises(RecordError, match=message):
        ev.check_evidence(receipt(**changes))


def test_other_bad_evidence():
    with pytest.raises(RecordError, match="kind must be one of"):
        ev.check_evidence({"kind": "promise", "claimed_usd_cents": 5})
    with pytest.raises(RecordError, match="must be an object"):
        ev.check_evidence("1500 dollars")
    with pytest.raises(RecordError, match="whole number"):
        ev.task_posted_value("T-1", "1500", H)
    with pytest.raises(RecordError, match="signature must be"):
        ev.check_evidence({"kind": "attestation", "attestor": throwaway_keypair().ss58_address, "key_type": "sr25519", "statement_sha256": H, "claimed_usd_cents": 1, "signature": "0xzz"})


# -- store and worker -------------------------------------------------------


def test_store_keeps_offers_work_and_receipts_and_never_replaces_them(tmp_path):
    path = str(tmp_path / "miner.sqlite")
    store = MinerStore(path)
    assert store.add_offer("T-1", H, "{task}") is True
    assert store.add_offer("T-1", "cd" * 32, "{other}") is False  # an offer is never overwritten
    row = store.get("T-1")
    assert (row.state, row.task_sha256, row.task_envelope, row.work_envelope) == (STATE_OFFERED, H, "{task}", None)
    store.save_work("T-1", "ef" * 32, "{work}")
    assert store.get("T-1").state == STATE_DONE and store.count(STATE_DONE) == 1
    with pytest.raises(ValueError, match="already has a signed work record"):
        store.save_work("T-1", "00" * 32, "{second}")
    store.save_receipt("T-1", "{receipt}")
    assert store.get("T-1").state == STATE_SENT and store.get("T-1").receipt_envelope == "{receipt}"
    store.add_claimed_receipt("T-1", '{"a":1}')
    store.close()
    again = MinerStore(path)
    assert again.get("T-1").work_envelope == "{work}" and again.claimed_receipts("T-1") == ['{"a":1}']
    assert [r.task_id for r in again.by_state(STATE_SENT)] == ["T-1"] and again.get("T-9") is None
    with pytest.raises(KeyError):
        again.save_work("T-9", H, "{}")
    with pytest.raises(KeyError):
        again.set_state("T-9", STATE_DONE)
    with pytest.raises(ValueError):
        again.set_state("T-1", "lost")
    again.close()


def test_reference_worker_output_can_be_checked_by_a_program():
    worker = DigestWorker()
    task = make_task(throwaway_keypair())
    assert worker.can_do(task) and not worker.can_do(dict(task, kind="essay/1"))
    result = worker.run(task)
    report = json.loads(result.text)
    assert report == {"kind": "ref.digest/1", "characters": 44, "words": 9, "lines": 2, "sha256": sha256_hex(task["task_text"].encode())}
    assert result.text == digest_delivery(task["task_text"]) and check_digest_delivery(task["task_text"], result.text)
    assert not check_digest_delivery(task["task_text"], result.text.replace("44", "45"))
    with pytest.raises(WorkError):
        worker.run(dict(task, kind="essay/1"))
    assert copy.deepcopy(task) == task
