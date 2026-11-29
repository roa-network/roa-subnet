"""The citizen's own HTTP service: liveness and task intake.

Routes
    GET  /health                       open; "ok" and nothing else
    GET  /v1/info                      open; the citizen's public address, subnet and task kinds
    POST /v1/liveness                  open, rate limited; signs a challenge to prove the hotkey is live
    POST /v1/tasks                     signed request from a trusted validator, carrying a signed task offer
    GET  /v1/submissions/{task_id}     signed request from a trusted validator; the signed work record

Signed requests use the network's format btauth/1 (roa.common.http_signing): the
sender must be a hotkey this miner trusts, the request must be signed FOR this
miner's hotkey, fresh, and not seen before.

The liveness answer is signed in its own domain ("ROA-LIVENESS/1 <hash>"), so it can
never be mistaken for a work record, a request signature or a chain transaction.

The service never does work inside a request and never returns anything private:
task offers are public, and signed work records are published by the validator anyway.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request

from roa import __version__
from roa.common.http_signing import AuthError, RequestVerifier, UnknownSender
from roa.common.keys import signer_key_type
from roa.miner.agent import MinerAgent
from roa.miner.records import DOMAIN_LIVENESS, RecordError, build_liveness, parse_envelope, seal

MAX_BODY_BYTES = 160 * 1024
INFO_SCHEMA = "roa.miner-info/1"


class RateLimiter:
    """At most "limit" events in any window of "seconds". One counter for the whole service."""

    def __init__(self, limit: int, seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._limit, self._seconds, self._clock = limit, seconds, clock
        self._events: list[float] = []
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = self._clock()
            self._events = [t for t in self._events if now - t < self._seconds]
            if len(self._events) >= self._limit:
                return False
            self._events.append(now)
            return True


def create_app(agent: MinerAgent, *, liveness_per_minute: int = 30, clock: Callable[[], datetime] | None = None) -> FastAPI:
    config, signer, store = agent.config, agent.signer, agent.store
    hotkey = agent.hotkey
    now = clock or (lambda: datetime.now(timezone.utc))
    verifier = RequestVerifier(self_hotkey_ss58=hotkey, key_type_of=config.trusted.get)
    limiter = RateLimiter(liveness_per_minute)
    app = FastAPI(title="ROA reference miner", docs_url=None, redoc_url=None, openapi_url=None)

    async def read_body(request: Request) -> bytes:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="body too large")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="body too large")
        return body

    async def verified_body(request: Request) -> bytes:
        body = await read_body(request)
        target = request.scope["raw_path"].decode()
        query = request.scope.get("query_string") or b""
        if query:
            target += "?" + query.decode()
        try:
            verifier.verify(request.headers, body, method=request.method, path=target)
        except UnknownSender:
            raise HTTPException(status_code=403, detail="sender not allowed") from None
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=type(exc).__name__) from None
        return body

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/info")
    async def info() -> dict[str, Any]:
        return {
            "schema": INFO_SCHEMA,
            "hotkey": hotkey,
            "key_type": signer_key_type(signer),
            "netuid": config.netuid,
            "version": __version__,
            "kinds": list(config.kinds),
        }

    @app.post("/v1/liveness")
    async def liveness(request: Request) -> dict[str, Any]:
        if not limiter.allow():
            raise HTTPException(status_code=429, detail="too many liveness checks; try again in a minute")
        body = await read_body(request)
        try:
            data = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400, detail="body is not JSON") from None
        if not isinstance(data, dict) or set(data) != {"challenge"}:
            raise HTTPException(status_code=400, detail="send one field: challenge")
        stamp = now().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            answer = build_liveness(data["challenge"], hotkey=hotkey, netuid=config.netuid, time_utc=stamp)
        except RecordError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return seal(answer, DOMAIN_LIVENESS, signer).to_dict()

    @app.post("/v1/tasks")
    async def offer(request: Request) -> dict[str, Any]:
        body = await verified_body(request)
        try:
            envelope = parse_envelope(body)
            accepted, reason = agent.consider(envelope)
        except RecordError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"accepted": accepted, "reason": reason}

    @app.get("/v1/submissions/{task_id}")
    async def submission(task_id: str, request: Request) -> dict[str, Any]:
        await verified_body(request)
        row = store.get(task_id)
        if row is None or row.work_envelope is None:
            raise HTTPException(status_code=404, detail="no signed work record for this task")
        return json.loads(row.work_envelope)

    return app
