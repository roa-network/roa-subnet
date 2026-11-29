"""Shared helpers for the tests of the judges, the miner and the public API.

Nothing here touches a network or a key file. Provider "keys" below are fixed fake
texts; hotkeys are throwaway in-memory keys from roa.common.testing.
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from roa.judges.drand import DrandPulse
from roa.judges.families import DEFAULT_CONFIG_PATH, Schedule, parse_schedule

ROOT = Path(__file__).resolve().parents[1]
# The shipped draw pool: every outside family (v3: OpenAI and review are enabled by the
# owner's decision recorded in the schedule's approval_ref).
APPROVED = ("claude", "deepseek", "gemini", "kimi", "minimax", "openai", "qwen", "zai")


# v3.1: the shipped schedule now routes four families through OpenRouter (one shared key
# and address; tested in test_v31_judge_routing.py). The adapter, service, router and
# gateway mechanics are tested on the v3 direct-route schedule kept as a fixture, where
# every family has its own address - the fake providers tell families apart by it.
DIRECT_SCHEDULE_PATH = ROOT / "tests" / "fixtures" / "judge-schedule-direct.json"


def raw_schedule() -> dict[str, Any]:
    """A fresh copy of the direct-route Judge Schedule (the v3 template, kept as a fixture)."""
    assert DEFAULT_CONFIG_PATH.exists()  # the shipped schedule is tested on its own
    return json.loads(DIRECT_SCHEDULE_PATH.read_text(encoding="utf-8"))


def make_schedule(confirm: bool = True, mutate: Callable[[dict[str, Any]], None] | None = None) -> Schedule:
    """The shipped schedule, with prices marked as confirmed for the test."""
    raw = copy.deepcopy(raw_schedule())
    if confirm:
        for family in raw["families"]:
            if family["family_id"] != "local":
                family["prices_confirmed_utc"] = "2026-11-12 test"
    if mutate:
        mutate(raw)
    return parse_schedule(raw, source="<test>")


def fake_env(schedule: Schedule, skip: tuple[str, ...] = ()) -> dict[str, str]:
    """An environment with a fake address, a fake key and model names for every family."""
    env: dict[str, str] = {}
    for family in schedule.families:
        if family.family_id in skip:
            continue
        if family.is_local:
            env[family.base_url_env] = "http://127.0.0.1:8888/v1"
        elif family.adapter == "openai_compatible":
            env[family.base_url_env] = f"https://{family.family_id}.judge.test/v1"
        else:
            env[family.base_url_env] = f"https://{family.family_id}.judge.test"
        if not family.is_local:
            env[family.api_key_env] = f"FAKE-TEST-KEY-{family.family_id}-0000"
        for tier, spec in family.tiers.items():
            name = f"model-{family.family_id}-{tier.lower()}"
            # v3.1: an OpenRouter family's model id is vendor/model
            env[spec.model_env] = f"vendor/{name}" if getattr(family, "route", "direct") == "openrouter" else name
    return env


def pulse(round_number: int = 1000) -> DrandPulse:
    """A made-up drand round (48 bytes) for tests."""
    digest = hashlib.sha256(f"test-round-{round_number}".encode()).digest()
    return DrandPulse(round=round_number, signature=(digest + digest)[:48])


class FixedClock:
    """A clock the test can move."""

    def __init__(self, start: str = "2026-11-12T10:00:00+00:00"):
        self.now = datetime.fromisoformat(start).astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def set(self, text: str) -> None:
        self.now = datetime.fromisoformat(text).astimezone(timezone.utc)


class FakeProviders:
    """Stands in for every model provider. Use .transport with httpx.Client.

    Behaviour per family is a list of steps used in order (the last one repeats):
        {"mark": 0.8}                      a good reply (optional: "in", "out", "steering", "reason")
        {"text": "..."}                    a reply with this raw text
        {"status": 500}                    an HTTP error (optional "body")
        {"raise": httpx.ReadTimeout}       a transport error
        {"no_usage": True, "mark": 0.5}    a good reply without token counts
    """

    def __init__(self) -> None:
        self.requests: list[tuple[str, httpx.Request]] = []
        self.steps: dict[str, list[dict[str, Any]]] = {}
        self.transport = httpx.MockTransport(self._handle)

    def set(self, family_id: str, *steps: dict[str, Any]) -> None:
        self.steps[family_id] = list(steps)

    def calls(self, family_id: str) -> int:
        return sum(1 for name, _ in self.requests if name == family_id)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport, follow_redirects=False)

    @staticmethod
    def _family(request: httpx.Request) -> str:
        host = request.url.host
        return "local" if host in ("127.0.0.1", "localhost") else host.split(".")[0]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        family = self._family(request)
        self.requests.append((family, request))
        queue = self.steps.get(family) or [{"mark": 0.8}]
        step = queue.pop(0) if len(queue) > 1 else queue[0]
        if "raise" in step:
            raise step["raise"]("simulated", request=request)
        if "status" in step:
            return httpx.Response(step["status"], text=step.get("body", "simulated error"))
        if "text" in step:
            text = step["text"]
        else:
            text = json.dumps({"mark": step["mark"], "reason": step.get("reason", "meets the rubric"), "steering": step.get("steering", False)})
        tokens_in, tokens_out = step.get("in", 5000), step.get("out", 100)
        path = request.url.path
        if path.endswith("/v1/messages"):
            body: dict[str, Any] = {"model": "reported-model", "content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
            if not step.get("no_usage"):
                body["usage"] = {"input_tokens": tokens_in, "output_tokens": tokens_out}
        elif path.endswith(":generateContent"):
            body = {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}], "modelVersion": "reported-model"}
            if not step.get("no_usage"):
                body["usageMetadata"] = {"promptTokenCount": tokens_in, "candidatesTokenCount": tokens_out}
        else:
            body = {"model": "reported-model", "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
            if not step.get("no_usage"):
                body["usage"] = {"prompt_tokens": tokens_in, "completion_tokens": tokens_out}
        return httpx.Response(200, json=body)
