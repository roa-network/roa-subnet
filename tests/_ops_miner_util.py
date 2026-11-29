"""A stand-in for the validator's task board, for the miner tests. No network, no key file."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx

from roa.common.http_signing import AuthError, RequestVerifier, UnknownSender
from roa.common.testing import throwaway_keypair
from roa.miner.agent import MinerAgent
from roa.miner.client import BoardClient
from roa.miner.config import MinerConfig
from roa.miner.records import DOMAIN_RECEIPT, DOMAIN_TASK, parse_envelope, seal, verify_work
from roa.miner.store import MinerStore
from roa.miner.worker import REF_DIGEST_KIND, DigestWorker

NETUID = 7
NOW = datetime(2026, 11, 12, 17, 0, 0, tzinfo=timezone.utc)


def make_task(issuer: Any, task_id: str = "T-1", **changes: Any) -> dict[str, Any]:
    task = {
        "schema": "roa.task/1",
        "netuid": NETUID,
        "task_id": task_id,
        "kind": REF_DIGEST_KIND,
        "title": "Count and hash a text",
        "task_text": f"Text of task {task_id}.\nSecond line.",
        "rubric_text": "Exact counts and the exact SHA-256.",
        "posted_value_cents": 1500,
        "tier": "A",
        "deadline_utc": "2026-12-01T00:00:00Z",
        "issuer_hotkey": issuer.ss58_address,
        "data_public": True,
    }
    task.update(changes)
    return task


class FakeBoard:
    """Checks signed requests the way a validator would and answers in the agreed formats."""

    def __init__(self, validator: Any, citizens: dict[str, str]):
        self.validator = validator
        self.verifier = RequestVerifier(self_hotkey_ss58=validator.ss58_address, key_type_of=citizens.get)
        self.citizens = citizens
        self.open: list[dict[str, Any]] = []
        self.claims: list[str] = []
        self.refuse_claims: set[str] = set()
        self.work: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.auth_failures: list[str] = []
        self.receipt_status = "received"
        self.receipt_signer = validator
        self.down = False
        self.transport = httpx.MockTransport(self._handle)

    def post_task(self, task: dict[str, Any], signer: Any | None = None) -> dict[str, Any]:
        envelope = seal(task, DOMAIN_TASK, signer or self.validator).to_dict()
        self.open.append(envelope)
        return envelope

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport, follow_redirects=False)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("board down", request=request)
        try:
            caller = self.verifier.verify(request.headers, request.content, method=request.method, path=request.url.raw_path.decode())
        except UnknownSender:
            self.auth_failures.append("UnknownSender")
            return httpx.Response(403, json={"detail": "sender not allowed"})
        except AuthError as exc:
            self.auth_failures.append(type(exc).__name__)
            return httpx.Response(401, json={"detail": type(exc).__name__})
        path = request.url.path
        if request.method == "GET" and path == "/v1/tasks/open":
            return httpx.Response(200, json={"tasks": self.open})
        if request.method == "POST" and path.startswith("/v1/tasks/") and path.endswith("/claim"):
            task_id = path.split("/")[3]
            if task_id in self.refuse_claims:
                return httpx.Response(200, json={"claimed": False, "reason": "taken by another citizen"})
            self.claims.append(task_id)
            return httpx.Response(200, json={"claimed": True, "reason": ""})
        if request.method == "POST" and path == "/v1/work":
            envelope = parse_envelope(request.content)
            record = verify_work(envelope, key_type=self.citizens[caller.hotkey_ss58], netuid=NETUID)
            assert record["citizen_hotkey"] == caller.hotkey_ss58
            self.work.append(record)
            receipt = {
                "schema": "roa.receipt/1",
                "work_sha256": envelope.payload_sha256,
                "received_utc": "2026-11-12T17:00:05Z",
                "status": self.receipt_status,
                "reason": "" if self.receipt_status == "received" else "duplicate submission",
            }
            return httpx.Response(200, json=seal(receipt, DOMAIN_RECEIPT, self.receipt_signer).to_dict())
        return httpx.Response(404, json={"detail": "no such route"})


def make_world(db_path: str = ":memory:", **config_changes: Any):
    """A validator with a board, and one citizen with an agent that talks to it."""
    validator = throwaway_keypair()
    citizen = throwaway_keypair()
    board = FakeBoard(validator, {citizen.ss58_address: "sr25519"})
    settings = dict(netuid=NETUID, validator_url="https://board.test", validator_hotkey=validator.ss58_address, db_path=db_path)
    settings.update(config_changes)
    config = MinerConfig(**settings)
    store = MinerStore(config.db_path)
    client = BoardClient(config, citizen, board.client())
    counter = iter(range(1, 10_000))
    agent = MinerAgent(config, citizen, store, DigestWorker(), client, clock=lambda: NOW, nonce=lambda: f"{next(counter):032x}")
    return agent, board, validator, citizen
