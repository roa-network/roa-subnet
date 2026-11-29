"""The citizen's HTTP service: liveness, signed task intake, signed read of a work record."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from _ops_miner_util import NETUID, NOW, make_task, make_world
from roa.common.http_signing import sign_request
from roa.common.testing import throwaway_keypair
from roa.miner.records import DOMAIN_TASK, DOMAIN_WORK, parse_envelope, seal, verify_liveness, verify_work
from roa.miner.server import MAX_BODY_BYTES, RateLimiter, create_app
from roa.miner.store import STATE_OFFERED


def make(**kw):
    agent, board, validator, citizen = make_world()
    return TestClient(create_app(agent, clock=lambda: NOW, **kw)), agent, validator, citizen


def signed(signer, receiver, method: str, path: str, body: bytes = b"") -> dict[str, str]:
    return sign_request(signer, method=method, path=path, body=body, receiver_ss58=receiver.ss58_address)


def offer_body(validator, task_id: str = "T-1", signer=None, **changes) -> bytes:
    return seal(make_task(validator, task_id, **changes), DOMAIN_TASK, signer or validator).to_bytes()


def test_health_and_info_are_open_and_hold_only_public_facts():
    client, agent, _, citizen = make()
    assert client.get("/health").json() == {"status": "ok"}
    info = client.get("/v1/info").json()
    assert info == {"schema": "roa.miner-info/1", "hotkey": citizen.ss58_address, "key_type": "sr25519", "netuid": NETUID, "version": info["version"], "kinds": []}
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_liveness_answer_is_signed_by_the_hotkey_for_that_challenge():
    client, _, _, citizen = make()
    challenge = "9f" * 32
    response = client.post("/v1/liveness", json={"challenge": challenge})
    assert response.status_code == 200
    envelope = parse_envelope(response.json())
    answer = verify_liveness(envelope, key_type="sr25519", hotkey=citizen.ss58_address, challenge=challenge, netuid=NETUID)
    assert answer["time_utc"] == "2026-11-12T17:00:00Z"
    import pytest

    from roa.miner.records import RecordError

    with pytest.raises(RecordError):  # a liveness answer can never pass as a work record
        verify_work(envelope, key_type="sr25519", netuid=NETUID)


def test_liveness_refuses_bad_challenges_and_is_rate_limited():
    client, *_ = make(liveness_per_minute=3)
    assert client.post("/v1/liveness", json={"challenge": "zz"}).status_code == 400
    assert client.post("/v1/liveness", json={"challenge": "ab" * 16, "sign_this": "x"}).status_code == 400
    assert client.post("/v1/liveness", content=b"not json").status_code == 400
    assert client.post("/v1/liveness", json={"challenge": "ab" * 16}).status_code == 429  # three were used above


def test_rate_limiter_window_moves():
    now = [0.0]
    limiter = RateLimiter(2, seconds=60.0, clock=lambda: now[0])
    assert limiter.allow() and limiter.allow() and not limiter.allow()
    now[0] = 61.0
    assert limiter.allow()


def test_a_trusted_validator_can_push_a_signed_task_offer():
    client, agent, validator, citizen = make()
    body = offer_body(validator)
    response = client.post("/v1/tasks", content=body, headers=signed(validator, citizen, "POST", "/v1/tasks", body))
    assert response.status_code == 200 and response.json() == {"accepted": True, "reason": "accepted"}
    assert agent.store.get("T-1").state == STATE_OFFERED
    again = offer_body(validator)
    response = client.post("/v1/tasks", content=again, headers=signed(validator, citizen, "POST", "/v1/tasks", again))
    assert response.json() == {"accepted": True, "reason": "already on file"}


def test_task_intake_refuses_unsigned_unknown_and_misdirected_requests():
    client, agent, validator, citizen = make()
    stranger, other_miner = throwaway_keypair(), throwaway_keypair()
    body = offer_body(validator)
    assert client.post("/v1/tasks", content=body).status_code == 401
    assert client.post("/v1/tasks", content=body, headers=signed(stranger, citizen, "POST", "/v1/tasks", body)).status_code == 403
    wrong = client.post("/v1/tasks", content=body, headers=signed(validator, other_miner, "POST", "/v1/tasks", body))
    assert wrong.status_code == 401 and wrong.json()["detail"] == "WrongReceiver"
    headers = signed(validator, citizen, "POST", "/v1/tasks", body)
    assert client.post("/v1/tasks", content=body + b" ", headers=headers).status_code == 401  # body changed after signing
    assert agent.store.get("T-1") is None


def test_a_signed_request_cannot_be_replayed():
    client, _, validator, citizen = make()
    body = offer_body(validator)
    headers = signed(validator, citizen, "POST", "/v1/tasks", body)
    assert client.post("/v1/tasks", content=body, headers=headers).status_code == 200
    replay = client.post("/v1/tasks", content=body, headers=headers)
    assert replay.status_code == 401 and replay.json()["detail"] == "ReplayedRequest"


def test_the_offer_inside_must_itself_be_signed_by_a_trusted_issuer():
    client, agent, validator, citizen = make()
    impostor = throwaway_keypair()
    forged = offer_body(validator, signer=impostor)  # the request is the validator's, the offer inside is not
    response = client.post("/v1/tasks", content=forged, headers=signed(validator, citizen, "POST", "/v1/tasks", forged))
    assert response.status_code == 200 and response.json() == {"accepted": False, "reason": "the issuer is not a hotkey this miner trusts"}
    junk = b'{"schema": "roa.signed/1"}'
    assert client.post("/v1/tasks", content=junk, headers=signed(validator, citizen, "POST", "/v1/tasks", junk)).status_code == 400
    late = offer_body(validator, "T-late", deadline_utc="2026-11-01T00:00:00Z")
    response = client.post("/v1/tasks", content=late, headers=signed(validator, citizen, "POST", "/v1/tasks", late))
    assert response.json() == {"accepted": False, "reason": "deadline has passed"}
    assert agent.store.count(STATE_OFFERED) == 0


def test_oversize_bodies_are_refused():
    client, _, validator, citizen = make()
    body = b"x" * (MAX_BODY_BYTES + 1)
    assert client.post("/v1/tasks", content=body, headers=signed(validator, citizen, "POST", "/v1/tasks", body)).status_code == 413
    assert client.post("/v1/liveness", content=body).status_code in (413, 429)


def test_the_validator_can_read_the_signed_work_record_and_nobody_else_can():
    client, agent, validator, citizen = make()
    body = offer_body(validator)
    client.post("/v1/tasks", content=body, headers=signed(validator, citizen, "POST", "/v1/tasks", body))
    path = "/v1/submissions/T-1"
    assert client.get(path, headers=signed(validator, citizen, "GET", path)).status_code == 404  # no work yet
    agent.work_one("T-1")
    response = client.get(path, headers=signed(validator, citizen, "GET", path))
    assert response.status_code == 200
    record = verify_work(parse_envelope(response.json()), key_type="sr25519", netuid=NETUID)
    assert record["task_id"] == "T-1" and record["citizen_hotkey"] == citizen.ss58_address
    assert client.get(path).status_code == 401
    assert client.get(path, headers=signed(throwaway_keypair(), citizen, "GET", path)).status_code == 403
    missing = "/v1/submissions/T-404"
    assert client.get(missing, headers=signed(validator, citizen, "GET", missing)).status_code == 404


def test_the_service_has_no_route_that_writes_or_reveals_anything_else():
    client, *_ = make()
    routes = sorted((route.path, tuple(sorted(route.methods))) for route in client.app.routes)
    assert routes == [
        ("/health", ("GET",)),
        ("/v1/info", ("GET",)),
        ("/v1/liveness", ("POST",)),
        ("/v1/submissions/{task_id}", ("GET",)),
        ("/v1/tasks", ("POST",)),
    ]
    assert json.dumps(client.get("/v1/info").json()).count("0x") == 0
