"""The reference miner end to end against a stand-in board: intake, work, signed record, receipt."""

from __future__ import annotations

import json

import httpx
import pytest

from _ops_miner_util import NETUID, FakeBoard, make_task, make_world
from roa.common.canonical import sha256_hex
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.miner import evidence as ev
from roa.miner.agent import decide_offer
from roa.miner.client import BoardClient, BoardError, HotkeyAuth
from roa.miner.config import MinerConfig, check_service_url
from roa.miner.records import DOMAIN_TASK, parse_envelope, seal, verify_receipt, verify_work
from roa.miner.store import STATE_DECLINED, STATE_DONE, STATE_FAILED, STATE_OFFERED, STATE_SENT
from roa.miner.worker import check_digest_delivery


def test_default_step_signs_the_record_and_sends_nothing():
    agent, board, validator, citizen = make_world()
    board.post_task(make_task(validator))
    summary = agent.step()
    assert summary["send"] is False and summary["pulled"] == {"seen": 1, "kept": 1} and summary["worked"] == ["T-1"]
    assert summary["sent"] == [] and board.claims == [] and board.work == []
    assert [r.method for r in board.requests] == ["GET"]  # only the read of the open tasks
    row = agent.store.get("T-1")
    assert row.state == STATE_DONE and row.receipt_envelope is None
    record = verify_work(parse_envelope(row.work_envelope), key_type="sr25519", netuid=NETUID)
    assert record["citizen_hotkey"] == citizen.ss58_address


def test_full_round_with_send_claims_works_submits_and_keeps_the_receipt():
    agent, board, validator, citizen = make_world()
    offer = board.post_task(make_task(validator))
    summary = agent.step(send=True)
    assert summary["worked"] == ["T-1"] and summary["sent"] == [{"task_id": "T-1", "status": "received"}] and summary["failed"] == []
    assert board.claims == ["T-1"] and len(board.work) == 1 and board.auth_failures == []
    record = board.work[0]
    assert record["task_sha256"] == offer["payload_sha256"]  # the work is bound to the exact task text
    assert record["usd_evidence"] == [ev.task_posted_value("T-1", 1500, offer["payload_sha256"])]
    assert record["declarations"] == {"self_funded": False, "related_payer_refs": [], "data_public": True}
    assert record["created_utc"] == "2026-11-12T17:00:00Z" and record["share_bp"] == 10_000
    task_text = json.loads(offer["payload"])["task_text"]
    assert check_digest_delivery(task_text, record["delivery"]["text"])
    assert record["delivery"]["sha256"] == sha256_hex(record["delivery"]["text"].encode())
    row = agent.store.get("T-1")
    assert row.state == STATE_SENT
    receipt = verify_receipt(parse_envelope(row.receipt_envelope), key_type="sr25519", validator_hotkey=validator.ss58_address, work_sha256=row.work_sha256)
    assert receipt["status"] == "received"
    again = agent.step(send=True)
    assert again["worked"] == [] and again["sent"] == [] and len(board.work) == 1  # nothing is sent twice


def test_every_request_to_the_board_is_signed_for_the_validator():
    agent, board, validator, citizen = make_world()
    board.post_task(make_task(validator))
    agent.step(send=True)
    for request in board.requests:
        assert request.headers["x-bittensor-hotkey"] == citizen.ss58_address
        assert request.headers["x-bittensor-receiver"] == validator.ss58_address
        assert request.headers["x-bittensor-signature"].startswith("0x")
    nonces = [r.headers["x-bittensor-nonce"] for r in board.requests]
    assert len(set(nonces)) == len(nonces)


def test_a_miner_the_board_does_not_know_gets_nothing():
    validator, stranger = throwaway_keypair(), throwaway_keypair()
    board = FakeBoard(validator, {})
    config = MinerConfig(netuid=NETUID, validator_url="https://board.test", validator_hotkey=validator.ss58_address)
    with pytest.raises(BoardError, match="answered 403"):
        BoardClient(config, stranger, board.client()).open_tasks()
    assert board.auth_failures == ["UnknownSender"]


def test_treasury_receipts_noted_by_the_operator_are_claimed_with_the_work():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    agent.pull()
    paid = ev.treasury_receipt(
        asset="USDC", amount="40", claimed_usd_cents=4000, reference="ROA-T-1-citizen", received_utc="2026-11-12T16:30:00Z",
        network="base", block_number=123, tx_hash="0x" + "cd" * 32, payer_ref="customer-9",
    )
    agent.store.add_claimed_receipt("T-1", json.dumps(paid))
    agent.step(send=True)
    evidence = board.work[0]["usd_evidence"]
    assert [item["kind"] for item in evidence] == ["task-posted-value", "treasury-receipt"] and evidence[1] == paid
    assert ev.claimed_total_cents(evidence) == 5500


def test_offers_with_a_bad_signature_or_from_another_issuer_are_dropped():
    agent, board, validator, _ = make_world()
    impostor = throwaway_keypair()
    board.post_task(make_task(validator, "T-good"))
    board.post_task(make_task(impostor, "T-impostor"), signer=impostor)  # signed by a hotkey the miner does not trust
    forged = seal(make_task(validator, "T-forged"), DOMAIN_TASK, impostor).to_dict()  # names the validator, signed by another
    board.open.append(forged)
    tampered = dict(board.open[0], payload=board.open[0]["payload"].replace("1500", "999900"))
    board.open.append(tampered)
    board.open.append({"schema": "nonsense"})
    assert agent.pull() == {"seen": 1, "kept": 1}
    assert [r.task_id for r in agent.store.by_state(STATE_OFFERED)] == ["T-good"]


def test_a_changed_task_under_a_known_id_is_refused():
    agent, board, validator, _ = make_world()
    first = parse_envelope(board.post_task(make_task(validator)))
    assert agent.consider(first) == (True, "accepted")
    assert agent.consider(first) == (True, "already on file")
    changed = seal(make_task(validator, posted_value_cents=999_900), DOMAIN_TASK, validator)
    assert agent.consider(changed) == (False, "a different task with this id is already on file")
    assert json.loads(parse_envelope(agent.store.get("T-1").task_envelope).payload)["posted_value_cents"] == 1500


def test_the_miners_own_policy_decides_which_tasks_it_takes():
    agent, board, validator, _ = make_world(min_value_cents=1000, max_open_tasks=2)
    now = agent._clock()
    ok = make_task(validator)
    assert decide_offer(ok, agent.config, agent.store, agent.worker, now) == (True, "accepted")
    assert decide_offer(dict(ok, posted_value_cents=999), agent.config, agent.store, agent.worker, now)[1] == "posted value below the miner's minimum"
    assert decide_offer(dict(ok, kind="essay/1"), agent.config, agent.store, agent.worker, now)[1] == "the worker cannot do this kind"
    assert decide_offer(dict(ok, deadline_utc="2026-11-12T17:00:00Z"), agent.config, agent.store, agent.worker, now)[1] == "deadline has passed"
    assert decide_offer(dict(ok, netuid=8), agent.config, agent.store, agent.worker, now)[1] == "another subnet"
    for index in range(3):
        board.post_task(make_task(validator, f"T-{index}"))
    assert agent.pull() == {"seen": 3, "kept": 2}  # it holds at most two open tasks


def test_a_refused_claim_means_no_work_and_no_record():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    board.refuse_claims.add("T-1")
    summary = agent.step(send=True)
    assert summary["worked"] == [] and board.work == []
    row = agent.store.get("T-1")
    assert row.state == STATE_DECLINED and "taken by another citizen" in row.note and row.work_envelope is None


def test_a_receipt_from_the_wrong_key_is_not_accepted():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    board.receipt_signer = throwaway_keypair()
    summary = agent.step(send=True)
    assert summary["sent"] == [] and summary["failed"][0]["step"] == "send" and "receipt is not valid" in summary["failed"][0]["error"]
    assert agent.store.get("T-1").state == STATE_DONE and agent.store.get("T-1").receipt_envelope is None


def test_a_refusal_by_the_validator_is_kept_with_its_reason():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    board.receipt_status = "refused"
    summary = agent.step(send=True)
    assert summary["sent"] == [{"task_id": "T-1", "status": "refused"}]
    assert agent.store.get("T-1").note == "duplicate submission"


def test_board_down_fails_softly_and_the_signed_record_waits():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    agent.step()  # pulled and signed while the board was up
    board.down = True
    summary = agent.step(send=True)
    assert [f["step"] for f in summary["failed"]] == ["pull", "send"] and agent.store.get("T-1").state == STATE_DONE
    board.down = False
    assert agent.step(send=True)["sent"] == [{"task_id": "T-1", "status": "received"}]


def test_a_task_the_worker_cannot_finish_is_marked_failed():
    agent, board, validator, _ = make_world()
    board.post_task(make_task(validator))
    agent.pull()

    class Broken:
        def can_do(self, task):
            return True

        def run(self, task):
            from roa.miner.worker import WorkError

            raise WorkError("model unavailable")

    agent.worker = Broken()
    summary = agent.step()
    assert summary["failed"] == [{"task_id": "T-1", "step": "work", "error": "model unavailable"}]
    assert agent.store.get("T-1").state == STATE_FAILED


def test_a_task_past_its_deadline_is_dropped():
    agent, board, validator, _ = make_world()
    envelope = seal(make_task(validator, deadline_utc="2026-11-12T17:00:01Z"), DOMAIN_TASK, validator)
    assert agent.consider(envelope) == (True, "accepted")
    from datetime import datetime, timezone

    agent._clock = lambda: datetime(2026, 11, 12, 18, 0, 0, tzinfo=timezone.utc)
    agent.step()
    assert agent.store.get("T-1").state == STATE_DECLINED


def test_addresses_must_be_https_or_loopback():
    assert check_service_url("https://board.example/", "x") == "https://board.example"
    assert check_service_url("http://127.0.0.1:8090", "x") == "http://127.0.0.1:8090"
    for bad in ("http://board.example", "ftp://board.example", "board.example", ""):
        with pytest.raises(ConfigError):
            check_service_url(bad, "the validator address")
    validator = throwaway_keypair()
    with pytest.raises(ConfigError, match="https"):
        MinerConfig(netuid=NETUID, validator_url="http://board.example", validator_hotkey=validator.ss58_address)
    with pytest.raises(ConfigError, match="not a valid address"):
        MinerConfig(netuid=NETUID, validator_url="https://board.example", validator_hotkey="5nope")
    with pytest.raises(ConfigError, match="netuid"):
        MinerConfig(netuid=70_000, validator_url="https://board.example", validator_hotkey=validator.ss58_address)


def test_config_from_environment_names_what_is_missing():
    validator = throwaway_keypair()
    env = {"ROA_NETUID": "7", "ROA_VALIDATOR_URL": "https://board.example", "ROA_VALIDATOR_HOTKEY": validator.ss58_address, "ROA_MINER_PORT": "8099"}
    config = MinerConfig.from_env(env)
    assert (config.netuid, config.port, config.bind, config.validator_key_type) == (7, 8099, "127.0.0.1", "sr25519")
    assert config.trusted == {validator.ss58_address: "sr25519"}
    with pytest.raises(ConfigError, match="ROA_VALIDATOR_URL is not set"):
        MinerConfig.from_env({k: v for k, v in env.items() if k != "ROA_VALIDATOR_URL"})
    with pytest.raises(ConfigError, match="ROA_MINER_PORT is not a number"):
        MinerConfig.from_env(dict(env, ROA_MINER_PORT="eighty"))


def test_hotkey_auth_signs_the_raw_path_with_its_query():
    validator, citizen = throwaway_keypair(), throwaway_keypair()
    from roa.common.http_signing import RequestVerifier

    verifier = RequestVerifier(self_hotkey_ss58=validator.ss58_address, key_type_of={citizen.ss58_address: "sr25519"}.get)
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(verifier.verify(request.headers, request.content, method=request.method, path=request.url.raw_path.decode()).hotkey_ss58)
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    client.post("https://board.test/v1/x?day=2026-11-12&q=a%20b", content=b'{"k":1}', auth=HotkeyAuth(citizen, validator.ss58_address))
    assert seen == [citizen.ss58_address]
