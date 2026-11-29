"""The three request shapes, and the rule that a key value never leaves its one header."""

from __future__ import annotations

import json

import httpx
import pytest

from _ops_util import FakeProviders, fake_env, make_schedule
from roa.judges.adapters import (
    AnthropicAdapter,
    GeminiAdapter,
    JudgeCall,
    OpenAICompatibleAdapter,
    ProviderError,
    default_adapters,
    scrub,
)

CALL = JudgeCall(system="SYSTEM RULES", user="THE ITEM", max_out_tokens=2000)


def enabled_all():
    def mutate(raw):
        for family in raw["families"]:
            if family["family_id"] in ("openai", "gemini"):
                family["enabled"] = True
                family["approval_ref"] = "test only"

    return make_schedule(mutate=mutate)


def test_openai_compatible_request_and_reply():
    schedule = enabled_all()
    env = fake_env(schedule)
    fake = FakeProviders()
    fake.set("deepseek", {"mark": 0.75, "in": 4321, "out": 87})
    family = schedule.get("deepseek")
    reply = OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["A"], CALL, env)
    assert json.loads(reply.text)["mark"] == 0.75
    assert (reply.in_tokens, reply.out_tokens, reply.http_status, reply.finish) == (4321, 87, 200, "stop")
    _, request = fake.requests[0]
    assert str(request.url) == "https://deepseek.judge.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer FAKE-TEST-KEY-deepseek-0000"
    body = json.loads(request.content)
    assert body == {
        "model": "model-deepseek-a",
        "messages": [{"role": "system", "content": "SYSTEM RULES"}, {"role": "user", "content": "THE ITEM"}],
        "max_tokens": 2000,
    }


def test_openai_family_uses_the_documented_role_and_token_field():
    schedule = enabled_all()
    env = fake_env(schedule)
    fake = FakeProviders()
    family = schedule.get("openai")
    OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["S"], CALL, env)
    body = json.loads(fake.requests[0][1].content)
    assert body["messages"][0]["role"] == "developer"
    assert body["max_completion_tokens"] == 2000 and "max_tokens" not in body


def test_anthropic_request_and_reply():
    schedule = enabled_all()
    env = fake_env(schedule)
    fake = FakeProviders()
    fake.set("claude", {"mark": 0.9, "in": 6000, "out": 150})
    family = schedule.get("claude")
    reply = AnthropicAdapter(fake.client()).call(family, family.tiers["S"], CALL, env)
    assert (reply.in_tokens, reply.out_tokens, reply.finish) == (6000, 150, "end_turn")
    _, request = fake.requests[0]
    assert str(request.url) == "https://claude.judge.test/v1/messages"
    assert request.headers["authorization"] == "Bearer FAKE-TEST-KEY-claude-0000"
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert json.loads(request.content) == {
        "model": "model-claude-s",
        "max_tokens": 2000,
        "system": "SYSTEM RULES",
        "messages": [{"role": "user", "content": "THE ITEM"}],
    }


def test_anthropic_counts_cached_input_and_can_use_x_api_key():
    def mutate(raw):
        raw["families"][0]["auth_scheme"] = "x-api-key"

    schedule = make_schedule(mutate=mutate)
    env = fake_env(schedule)

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "FAKE-TEST-KEY-claude-0000" and "authorization" not in request.headers
        usage = {"input_tokens": 10, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 7, "output_tokens": 3}
        return httpx.Response(200, json={"content": [{"type": "thinking", "thinking": "x"}, {"type": "text", "text": "A"}, {"type": "text", "text": "B"}], "usage": usage})

    family = schedule.get("claude")
    reply = AnthropicAdapter(httpx.Client(transport=httpx.MockTransport(handle))).call(family, family.tiers["A"], CALL, env)
    assert reply.text == "AB" and reply.in_tokens == 22 and reply.out_tokens == 3


def test_gemini_request_and_reply():
    schedule = enabled_all()
    env = fake_env(schedule)

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://gemini.judge.test/v1beta/models/model-gemini-a:generateContent"
        assert request.headers["x-goog-api-key"] == "FAKE-TEST-KEY-gemini-0000" and "authorization" not in request.headers
        assert json.loads(request.content) == {
            "systemInstruction": {"parts": [{"text": "SYSTEM RULES"}]},
            "contents": [{"role": "user", "parts": [{"text": "THE ITEM"}]}],
            "generationConfig": {"maxOutputTokens": 2000},
        }
        usage = {"promptTokenCount": 900, "candidatesTokenCount": 40, "thoughtsTokenCount": 60, "totalTokenCount": 1000}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "X"}, {"text": "Y"}]}, "finishReason": "STOP"}], "usageMetadata": usage})

    family = schedule.get("gemini")
    reply = GeminiAdapter(httpx.Client(transport=httpx.MockTransport(handle))).call(family, family.tiers["A"], CALL, env)
    assert reply.text == "XY" and reply.in_tokens == 900 and reply.out_tokens == 100 and reply.finish == "STOP"


def test_local_model_needs_no_key_and_may_use_plain_http_on_loopback():
    schedule = make_schedule()
    env = fake_env(schedule)
    assert "ROA_JUDGE_LOCAL_API_KEY" not in env
    fake = FakeProviders()
    family = schedule.get("local")
    OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["S"], CALL, env)
    name, request = fake.requests[0]
    assert name == "local" and str(request.url) == "http://127.0.0.1:8888/v1/chat/completions"
    assert "authorization" not in request.headers


def test_outside_address_must_be_https():
    schedule = make_schedule()
    env = fake_env(schedule)
    env["ROA_JUDGE_ZAI_BASE_URL"] = "http://zai.judge.test/v1"
    family = schedule.get("zai")
    with pytest.raises(ProviderError) as info:
        OpenAICompatibleAdapter(FakeProviders().client()).call(family, family.tiers["A"], CALL, env)
    assert info.value.code == "address-must-be-https-or-loopback" and info.value.billed_unknown is False


@pytest.mark.parametrize("missing", ["ROA_JUDGE_KIMI_BASE_URL", "ROA_JUDGE_KIMI_API_KEY", "ROA_JUDGE_KIMI_S_MODEL"])
def test_missing_setting_is_named_and_costs_nothing(missing):
    schedule = make_schedule()
    env = fake_env(schedule)
    del env[missing]
    fake = FakeProviders()
    family = schedule.get("kimi")
    with pytest.raises(ProviderError) as info:
        OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["S"], CALL, env)
    assert info.value.code == f"not-configured:{missing}" and info.value.billed_unknown is False
    assert fake.requests == []


@pytest.mark.parametrize(
    "step, code, billed_unknown",
    [
        ({"status": 500}, "http-status", True),
        ({"status": 429}, "http-status", True),
        ({"status": 401}, "http-status", False),
        ({"status": 400}, "http-status", True),  # v14: an undocumented 400 is booked at the worst case
        ({"raise": httpx.ReadTimeout}, "transport:ReadTimeout", True),
        ({"raise": httpx.ConnectError}, "connect:ConnectError", False),
        ({"raise": httpx.ConnectTimeout}, "connect:ConnectTimeout", False),
    ],
)
def test_errors_say_whether_the_call_may_have_been_billed(step, code, billed_unknown):
    schedule = make_schedule()
    env = fake_env(schedule)
    fake = FakeProviders()
    fake.set("qwen", step)
    family = schedule.get("qwen")
    with pytest.raises(ProviderError) as info:
        OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["A"], CALL, env)
    assert info.value.code == code and info.value.billed_unknown is billed_unknown


def test_reply_that_is_not_json_or_has_the_wrong_shape():
    schedule = make_schedule()
    env = fake_env(schedule)
    family = schedule.get("minimax")
    for body, code in ((b"<html>", "reply-not-json"), (b'{"choices": []}', "reply-shape"), (b'{"choices": [{"message": {"content": null}}]}', "reply-no-text")):
        client = httpx.Client(transport=httpx.MockTransport(lambda request, body=body: httpx.Response(200, content=body)))
        with pytest.raises(ProviderError) as info:
            OpenAICompatibleAdapter(client).call(family, family.tiers["A"], CALL, env)
        assert info.value.code == code and info.value.billed_unknown is True


def test_the_key_value_is_never_in_an_error():
    schedule = make_schedule()
    env = fake_env(schedule)
    secret = env["ROA_JUDGE_ZAI_API_KEY"]
    fake = FakeProviders()
    fake.set("zai", {"status": 401, "body": f"invalid key {secret} supplied"})
    family = schedule.get("zai")
    with pytest.raises(ProviderError) as info:
        OpenAICompatibleAdapter(fake.client()).call(family, family.tiers["A"], CALL, env)
    error = info.value
    assert secret not in str(error) and secret not in error.excerpt and "[removed]" in error.excerpt
    assert secret not in repr(error.__dict__)
    assert scrub("abc", None) == "abc" and scrub("has SECRETVALUE inside", "SECRETVALUE") == "has [removed] inside"


def test_the_key_is_read_at_call_time_and_sent_only_as_a_header():
    schedule = make_schedule()
    env = fake_env(schedule)
    fake = FakeProviders()
    family = schedule.get("deepseek")
    adapter = OpenAICompatibleAdapter(fake.client())
    adapter.call(family, family.tiers["A"], CALL, env)
    env["ROA_JUDGE_DEEPSEEK_API_KEY"] = "FAKE-ROTATED-KEY-1111"
    adapter.call(family, family.tiers["A"], CALL, env)
    first, second = fake.requests[0][1], fake.requests[1][1]
    assert first.headers["authorization"].endswith("deepseek-0000") and second.headers["authorization"] == "Bearer FAKE-ROTATED-KEY-1111"
    for request in (first, second):
        assert b"FAKE-" not in request.content and "FAKE-" not in str(request.url)
    assert "FAKE-" not in repr(vars(adapter)) and "FAKE-" not in repr(family)


def test_default_adapters_cover_every_shape_in_the_schedule():
    schedule = make_schedule()
    adapters = default_adapters(FakeProviders().client())
    assert {f.adapter for f in schedule.families} <= set(adapters)
