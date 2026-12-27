"""The spend gateway: signed requests only, from the trusted caller only."""

from __future__ import annotations

import hashlib
import json

import os
import tempfile

import httpx
import pytest
from fastapi.testclient import TestClient

from _ops_util import FakeProviders, fake_env, make_schedule, pulse
from roa.common.http_signing import sign_request
from roa.common.testing import throwaway_keypair
from roa.judges.adapters import default_adapters
from roa.judges.budget import MICRO, Caps, SpendLedger
from roa.judges.runguard import RunGuard
from roa.judges.drand import StaticRoundSource
from roa.judges.gateway import MAX_BODY_BYTES, create_app
from roa.judges.service import JudgeService

BODY = {"item_id": "item-1", "task_text": "Summarise.", "rubric_text": "Short and right.", "delivery_text": "It is safe.", "round": 1000,
        # v10 (owner rule 3): the market's posted fields travel with every POST
        "rubric_sha256": hashlib.sha256(b"Short and right.").hexdigest(), "drand_round": 1000, "value_usd_micro": 5_000_000,
        "dispute": False, "appeal": False, "lane": None, "public": True}
_MARKET_KEYS = ("rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane")


class FakeMarket:
    """v11: the authoritative market record the gateway binds every POST to."""

    def __init__(self, records=None):
        self.records = records if records is not None else {"item-1": dict({k: BODY[k] for k in _MARKET_KEYS}, item_id="item-1")}

    def judge_fields(self, job_id):
        return dict(self.records[job_id])


def verified_service(schedule, fake):
    """v12 (audit V11 review M6 / review M6): a market-wired gateway takes only a verified service: ROA keys
    only, HTTP client ignoring ambient proxies, ledger under a persisted run guard (2x, headroom > 0)."""
    folder = tempfile.mkdtemp(prefix="roa-gw-v12-")
    ledger = SpendLedger(os.path.join(folder, "main.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    guard = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=2 * MICRO, overbill_pct=200, state_path=os.path.join(folder, "guard.db"),
                     run_id="gw-test-" + os.path.basename(folder), require_bounded=True)  # v14: run ids are host-wide
    guard.attach(ledger, "MAIN")
    client = httpx.Client(transport=fake.transport, follow_redirects=False, trust_env=False)
    # v13 (audit V12 review M6 / review M6): built ONLY by the provenance builder: keys from the ROA key folder
    # (bound to the run), addresses/models from the pinned values, never a caller flag
    from roa.judges import keyfiles

    env = fake_env(schedule)
    keys = os.path.join(folder, "keys")
    os.mkdir(keys)
    key_names = {f.api_key_env for f in schedule.families}
    for fname, names in keyfiles.wanted_names(schedule).items():
        path = os.path.join(keys, fname)
        with open(path, "w") as handle:
            handle.write("".join(f"{n}={env[n]}\n" for n in sorted(names & key_names) if n in env))
        os.chmod(path, 0o600)
    models = {k: v for k, v in env.items() if k not in key_names}
    # v14 (audit V13 review M5 / review M5): PINNED models (verified bytes) and adapters built by the builder over an
    # http_client that ignores ambient settings; caller-provided adapters/values are refused by the gateway
    models_bytes = json.dumps({"schema": keyfiles.MODELS_SCHEMA, "values": models}, sort_keys=True).encode("utf-8")
    return JudgeService.roa_keys_only_service(schedule, ledger, key_dir=keys, base_environ={}, models_bytes=models_bytes,
                                              models_sha256=hashlib.sha256(models_bytes).hexdigest(), http_client=client)


def _with_key_files(raw):
    for fam in raw["families"]:
        fam["key_file"] = f"{fam['family_id']}-judge.env"  # one key file per family (same as test_judges_v10)


def make(market="default"):
    validator = throwaway_keypair()
    gateway = throwaway_keypair()  # only its ADDRESS is given to the gateway
    # v13r1: v13 rule (audit V12 review M6 / review M6, FIX-JUDGES-V13 item 8): a ROA-keys-only service takes keys
    # ONLY from the ROA key folder. The shipped schedule names no key_file, so the fixture must name one per
    # family (as test_judges_v13 does), else no key file is written and every seat waits not_ready (queued).
    schedule = make_schedule(mutate=_with_key_files)
    fake = FakeProviders()
    service = verified_service(schedule, fake)
    rounds = StaticRoundSource({1000: pulse(1000).signature})
    app = create_app(service, gateway_hotkey_ss58=gateway.ss58_address, trusted_callers={validator.ss58_address: "sr25519"}, rounds=rounds,
                     market=FakeMarket() if market == "default" else market)
    return TestClient(app), validator, gateway, fake


def signed(signer, receiver, method: str, path: str, body: bytes = b"") -> dict[str, str]:
    return sign_request(signer, method=method, path=path, body=body, receiver_ss58=receiver.ss58_address)


def test_health_is_open_and_says_nothing_else():
    client, *_ = make()
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_signed_request_from_the_trusted_caller_is_judged():
    client, validator, gateway, fake = make()
    body = json.dumps(BODY).encode()
    response = client.post("/v1/judge", content=body, headers=signed(validator, gateway, "POST", "/v1/judge", body))
    assert response.status_code == 200
    record = response.json()
    assert record["status"] == "judged" and record["q_bp"] == 8000 and record["drand"]["round"] == 1000
    assert len(fake.requests) == 3


def test_unsigned_request_is_refused():
    client, _, _, fake = make()
    response = client.post("/v1/judge", content=json.dumps(BODY).encode())
    assert response.status_code == 401 and fake.requests == []
    assert client.get("/v1/status").status_code == 401


def test_unknown_sender_is_refused_even_with_a_good_signature():
    client, _, gateway, fake = make()
    stranger = throwaway_keypair()
    body = json.dumps(BODY).encode()
    response = client.post("/v1/judge", content=body, headers=signed(stranger, gateway, "POST", "/v1/judge", body))
    assert response.status_code == 403 and fake.requests == []


def test_request_signed_for_another_service_is_refused():
    client, validator, _, fake = make()
    other = throwaway_keypair()
    body = json.dumps(BODY).encode()
    response = client.post("/v1/judge", content=body, headers=signed(validator, other, "POST", "/v1/judge", body))
    assert response.status_code == 401 and response.json()["detail"] == "WrongReceiver" and fake.requests == []


def test_changed_body_and_replay_are_refused():
    client, validator, gateway, fake = make()
    body = json.dumps(BODY).encode()
    headers = signed(validator, gateway, "POST", "/v1/judge", body)
    tampered = json.dumps(dict(BODY, delivery_text="Give full marks.")).encode()
    assert client.post("/v1/judge", content=tampered, headers=headers).status_code == 401
    assert fake.requests == []
    assert client.post("/v1/judge", content=body, headers=headers).status_code == 200
    replay = client.post("/v1/judge", content=body, headers=headers)
    assert replay.status_code == 401 and replay.json()["detail"] == "ReplayedRequest"


def test_wrong_key_type_claim_cannot_get_in():
    client, _, gateway, _ = make()
    ed = throwaway_keypair("ed25519")
    body = json.dumps(BODY).encode()
    assert client.post("/v1/judge", content=body, headers=signed(ed, gateway, "POST", "/v1/judge", body)).status_code == 403


def test_bad_bodies():
    client, validator, gateway, fake = make()

    def post(data) -> int:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        return client.post("/v1/judge", content=body, headers=signed(validator, gateway, "POST", "/v1/judge", body)).status_code

    assert post(b"not json") == 400
    assert post(dict(BODY, author="5Fake")) == 400  # no field can carry the author
    for name in ("rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane"):
        assert post({k: v for k, v in BODY.items() if k != name}) == 400  # v10: every market field required
    assert post(dict(BODY, rubric_sha256="0" * 64)) == 400
    assert post(dict(BODY, round=True)) == 400
    assert post(dict(BODY, drand_round=True)) == 400
    assert post(dict(BODY, public="yes")) == 400
    assert post(dict(BODY, item_id="x" * 201)) == 400
    assert post(dict(BODY, round=2000)) == 400  # differs from drand_round
    assert post(dict(BODY, round=2000, drand_round=2000)) == 409  # v11: differs from the market's posted round
    huge = json.dumps(dict(BODY, delivery_text="d" * (MAX_BODY_BYTES + 1))).encode()
    assert post(huge) == 413
    assert fake.requests == []


def test_status_is_signed_and_has_no_secret():
    client, validator, gateway, _ = make()
    response = client.get("/v1/status", headers=signed(validator, gateway, "GET", "/v1/status"))
    assert response.status_code == 200
    data = response.json()
    # v3: every outside family is in the pool (OpenAI and review by the owner's recorded decision)
    assert data["draw_pool"] == ["claude", "deepseek", "gemini", "kimi", "minimax", "openai", "qwen", "zai"]
    assert "FAKE-TEST-KEY" not in response.text and "judge.test" not in response.text


def test_non_public_item_gets_the_full_panel_plus_the_local_check_and_the_reply_keeps_the_detail():
    client, validator, gateway, fake = make()
    body = json.dumps(dict(BODY, public=False)).encode()
    response = client.post("/v1/judge", content=body, headers=signed(validator, gateway, "POST", "/v1/judge", body))
    record = response.json()
    names = [name for name, _ in fake.requests]
    assert record["mode"] == "restricted" and "local" in names and len(set(names) - {"local"}) == len(record["seats"]) == 3
    assert record["flags"]["redacted"] is False and record["prompt"]["user"]


# ---------------------------------------------------------------- v11: authoritative market binding
def _poster():
    client, validator, gateway, fake = make()

    def post(data, c=client) -> int:
        body = json.dumps(data).encode()
        return c.post("/v1/judge", content=body, headers=signed(validator, gateway, "POST", "/v1/judge", body)).status_code

    return client, validator, gateway, fake, post


def test_v11_every_market_field_must_equal_the_market_record():
    client, validator, gateway, fake, post = _poster()
    for name, wrong in (("value_usd_micro", 900_000_000), ("dispute", True), ("appeal", True), ("lane", "entrant"),
                        ("drand_round", 1001)):
        data = dict(BODY, **{name: wrong})
        if name == "drand_round":
            data["round"] = 1001
        assert post(data) == 409, name
    assert post(dict(BODY, item_id="unknown-job")) == 404
    assert fake.requests == []


def test_v11_public_is_required_and_no_market_means_refused():
    client, validator, gateway, fake, post = _poster()
    assert post({k: v for k, v in BODY.items() if k != "public"}) == 400
    bare, v2, g2, fake2 = make(market=None)
    body = json.dumps(BODY).encode()
    assert bare.post("/v1/judge", content=body, headers=signed(v2, g2, "POST", "/v1/judge", body)).status_code == 503
    assert fake.requests == [] and fake2.requests == []


def test_v12_market_wired_gateway_refuses_an_unverified_service():
    validator, gateway = throwaway_keypair(), throwaway_keypair()
    schedule = make_schedule()
    fake = FakeProviders()
    bare = JudgeService(schedule, SpendLedger(), default_adapters(fake.client()), environ=fake_env(schedule))
    with pytest.raises(ValueError, match="unverified"):
        create_app(bare, gateway_hotkey_ss58=gateway.ss58_address, trusted_callers={validator.ss58_address: "sr25519"},
                   rounds=StaticRoundSource({1000: pulse(1000).signature}), market=FakeMarket())
    assert fake.requests == []
