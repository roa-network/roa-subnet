"""The spend gateway: a small internal HTTP service in front of the judge families.

Why a service: the provider keys live on one machine (Live-C in plan v2 section 10)
and the validator on another. The validator sends an item; the gateway draws the
panel, enforces the money rules, calls the judges and returns the record.

Who may call: only hotkeys in the trusted list, with a signed request in the
network's own format (btauth/1, through roa.common.http_signing). The gateway
itself holds NO private key: checking a signature needs only addresses.

Routes
    GET  /health       open; says "ok" and nothing else
    GET  /v1/status    signed; readiness of each family (names only) and the spend report
    POST /v1/judge     signed; judge one item

Bind this service to the loopback address or a private network. It is not the
public transparency API (that is roa.api).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from roa.common.http_signing import AuthError, RequestVerifier, UnknownSender
from roa.common.keys import ALLOWED_KEY_TYPES, is_valid_ss58
from roa.judges.drand import DrandError, RoundSource
from roa.judges.service import JudgeItem, JudgeService, bind_market

MAX_BODY_BYTES = 64 * 1024
_FIELDS = {"item_id", "task_text", "rubric_text", "delivery_text", "public", "critical", "round",
           "rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane"}
#: v10 (owner rule 3, audit V9 review M2 / review M1 / review INFO-3): a POST must carry the market's
#: posted fields; a request missing any of them is refused before any call.
REQUIRED_MARKET_FIELDS = ("rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane")
#: v11 (audit V10 review H3 / review H3 / review M3): every one of them must EQUAL the authoritative market
#: record (market.judge_fields(item_id)); 'public' is required too (review INFO-2 / review INFO-2).
BOUND_FIELDS = REQUIRED_MARKET_FIELDS


def verify_service(service: Any) -> None:
    """v12 (audit V11 review M6 / review M6): a market-wired gateway takes only a verified service: a
    JudgeService built ROA-keys-only, whose HTTP clients ignore ambient proxies, whose ledger is guarded
    by a PERSISTED run guard (state on disk, open calls counted at >= 2x, headroom > 0). Names only."""
    problems = []
    if not isinstance(service, JudgeService):
        raise ValueError("the gateway takes a JudgeService only")
    # v13 (audit V12 review M6 / review M6 / review INFO3): PROVENANCE, not a caller flag: only
    # JudgeService.roa_keys_only_service() marks a service, and its key folder must be the one BOUND to
    # the run in the guard (same run id and guard file)
    prov = service.provenance if isinstance(service, JudgeService) else None
    if prov is None:
        problems.append("not-built-roa-keys-only")
    for name, adapter in sorted(getattr(service, "_adapters", {}).items()):
        client = getattr(adapter, "_client", None)
        if client is None or getattr(client, "trust_env", True) is not False:
            problems.append(f"adapter-trusts-ambient-env:{name}")
    guard = getattr(getattr(service, "ledger", None), "guard", None)
    from roa.judges.runguard import RunGuard

    if not isinstance(guard, RunGuard):
        problems.append("no-run-guard")
    else:
        if not guard.state_path:
            problems.append("run-guard-not-persisted")
        if guard.overbill_pct < 200:
            problems.append("run-guard-overbill-below-200")
        if guard.headroom_microusd <= 0:
            problems.append("run-guard-no-headroom")
        from roa.judges.runguard import ABORT_615_MICROUSD, HARD_615_MICROUSD

        if guard.hard_microusd > HARD_615_MICROUSD or guard.abort_microusd > ABORT_615_MICROUSD:
            problems.append("run-guard-limits-above-10-8")
        if not guard.require_bounded:
            problems.append("run-guard-allows-unbounded-calls")
        if prov is not None:
            if guard.pin("key_dir") != prov["key_dir"]:
                problems.append("key-folder-not-bound-to-this-run")
            if guard.run_key != prov["run_id"] or guard.guard_uid != prov["guard_uid"]:
                problems.append("service-built-for-another-run")
            # v14 (audit V13 review M5 / review M5 / review L4): PINNED models (verified bytes, bound in the guard)
            # and TRUSTED adapters (built by the provenance builder), never caller-provided ones
            if not prov.get("models_sha256") or guard.pin("models_sha256") != prov["models_sha256"]:
                problems.append("models-not-pinned")
            if prov.get("adapters") != "trusted":
                problems.append("adapters-not-built-by-the-builder")
    from roa.judges.adapters import AnthropicAdapter, GeminiAdapter, OpenAICompatibleAdapter

    trusted_types = (OpenAICompatibleAdapter, AnthropicAdapter, GeminiAdapter)
    for name, adapter in sorted(getattr(service, "_adapters", {}).items()):
        if type(adapter) not in trusted_types:
            problems.append(f"untrusted-adapter:{name}")
        client = getattr(adapter, "_client", None)
        if client is not None and getattr(client, "follow_redirects", True) is not False:
            problems.append(f"adapter-follows-redirects:{name}")
        if client is not None:
            # v15 (audit V14 review L2 / review M5): the client's transport, not two flags only (exactly httpx.Client,
            # no mount, the library's own transport: service.http_client_problems); the two flags keep their names
            from roa.judges.service import http_client_problems

            problems.extend(f"adapter-client-{problem}:{name}" for problem in http_client_problems(client)
                            if problem not in ("trusts-ambient-env", "follows-redirects"))
    if problems:
        raise ValueError("unverified judge service for a market-wired gateway: " + ", ".join(sorted(set(problems))))


def create_app(
    service: JudgeService,
    *,
    gateway_hotkey_ss58: str,
    trusted_callers: Mapping[str, str],
    rounds: RoundSource,
    market: Any = None,
) -> FastAPI:
    """Build the gateway.

    gateway_hotkey_ss58  the public address requests must be signed FOR (receiver binding).
    trusted_callers      address -> key type ("sr25519" or "ed25519") of each allowed caller.
    rounds               where drand rounds come from.
    market               v11: the authoritative market (judge_fields(job_id)). Without it every POST
                         /v1/judge is refused (503): a caller can never assert a job's fields alone.
    """
    if not trusted_callers:
        raise ValueError("the gateway needs at least one trusted caller")
    if market is not None:
        verify_service(service)
    for address, key_type in trusted_callers.items():
        if not is_valid_ss58(address) or key_type not in ALLOWED_KEY_TYPES:
            raise ValueError("trusted_callers maps a valid address to sr25519 or ed25519")
    trusted = dict(trusted_callers)
    verifier = RequestVerifier(self_hotkey_ss58=gateway_hotkey_ss58, key_type_of=trusted.get)
    app = FastAPI(title="ROA spend gateway", docs_url=None, redoc_url=None, openapi_url=None)

    async def verified_body(request: Request) -> bytes:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="body too large")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="body too large")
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

    @app.get("/v1/status")
    async def status(request: Request) -> dict[str, Any]:
        await verified_body(request)
        return await run_in_threadpool(service.status)

    @app.post("/v1/judge")
    async def judge(request: Request) -> dict[str, Any]:
        body = await verified_body(request)
        try:
            data = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400, detail="body is not JSON") from None
        if not isinstance(data, dict) or not set(data) <= _FIELDS:
            raise HTTPException(status_code=400, detail="unknown field")
        for name in ("item_id", "task_text", "rubric_text", "delivery_text"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise HTTPException(status_code=400, detail=f"{name} must be a non-empty text")
        if len(data["item_id"].encode("utf-8")) > 200:
            raise HTTPException(status_code=400, detail="item_id is at most 200 bytes")
        missing = [name for name in REQUIRED_MARKET_FIELDS if name not in data]
        if missing:
            raise HTTPException(status_code=400, detail="missing market field: " + ", ".join(missing))
        if "public" not in data:
            raise HTTPException(status_code=400, detail="public is required (true or false)")
        public = data["public"]
        critical = data.get("critical", False)
        dispute, appeal = data["dispute"], data["appeal"]
        if not all(isinstance(v, bool) for v in (public, critical, dispute, appeal)):
            raise HTTPException(status_code=400, detail="public, critical, dispute and appeal are true or false")
        round_number = data["drand_round"]
        if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
            raise HTTPException(status_code=400, detail="drand_round must be the drand round posted with the job")
        if "round" in data and data["round"] != round_number:
            raise HTTPException(status_code=400, detail="round differs from drand_round")
        value = data["value_usd_micro"]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise HTTPException(status_code=400, detail="value_usd_micro must be a whole number above 0")
        if data["lane"] not in (None, "entrant"):
            raise HTTPException(status_code=400, detail="lane is null or 'entrant'")
        posted = data["rubric_sha256"]
        if not isinstance(posted, str) or hashlib.sha256(data["rubric_text"].encode("utf-8")).hexdigest() != posted.lower():
            raise HTTPException(status_code=400, detail="rubric_text does not match rubric_sha256")
        if market is None:
            raise HTTPException(status_code=503, detail="no market record source: market jobs are refused")
        try:
            posted_fields = await run_in_threadpool(market.judge_fields, data["item_id"])
        except Exception:
            raise HTTPException(status_code=404, detail="no such market job") from None
        if not isinstance(posted_fields, dict):
            raise HTTPException(status_code=404, detail="no such market job")
        absent = [name for name in BOUND_FIELDS if name not in posted_fields]
        if absent:
            raise HTTPException(status_code=409, detail="the market record lacks: " + ", ".join(absent))
        differ = [name for name in BOUND_FIELDS
                  if (str(data[name]).lower() if name == "rubric_sha256" else data[name])
                  != (str(posted_fields[name]).lower() if name == "rubric_sha256" else posted_fields[name])
                  or type(data[name]) is not type(posted_fields[name])]
        if differ:
            raise HTTPException(status_code=409, detail="differs from the market record: " + ", ".join(differ))
        try:
            pulse = await run_in_threadpool(rounds.pulse, round_number)
        except DrandError as exc:
            raise HTTPException(status_code=503, detail=f"drand round unavailable: {exc}") from None
        item = JudgeItem(
            item_id=data["item_id"],
            task_text=data["task_text"],
            rubric_text=data["rubric_text"],
            delivery_text=data["delivery_text"],
            public=public,
            critical=critical,
            value_usd_micro=value,
            dispute=dispute,
            appeal=appeal,
            lane=data["lane"],
            drand_round=round_number,
        )
        bind_market(item)  # v13: market_bound is set by the market path only (not an init field)
        from roa.judges.runguard import RunAborted

        try:
            result = await run_in_threadpool(service.judge, item, pulse)
        except RunAborted as exc:
            # v14: the run guard STOPPED (latched): every later request is refused too (never a vacancy)
            raise HTTPException(status_code=503, detail=f"judging stopped by the run guard ({exc.kind})") from None
        return result.to_dict(include_private=True)

    return app
