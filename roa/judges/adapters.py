"""HTTP adapters for the judge families.

Three request shapes cover every family the owner named:

- openai_compatible   POST {base}/chat/completions       (OpenAI, z.ai, review, MiniMax,
                                                          review, Qwen, and the local review server)
- anthropic           POST {base}/v1/messages             (Claude)
- gemini              POST {base}/v1beta/models/{model}:generateContent   (review)

Request and reply fields were read from the providers' own reference pages on
2026-11-12 (the build's own notes keep the URLs and times):
platform.claude.com/docs/en/api/messages, developers.openai.com/api/reference/resources/chat,
ai.google.dev/api/generate-content.

Keys: an adapter is given the NAME of an environment variable and reads the value at
the moment of the call. The value is put in one request header and nowhere else. It
is never logged, never stored on an object and never part of an error message.

No adapter here follows redirects or retries on its own. The retry rule (one retry,
then the seat is vacant and the item waits; the local model never fills it) belongs to the service, where the spend ledger can see it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

import httpx

from roa.judges.families import Family, TierSpec

DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_ERROR_EXCERPT = 300


class ProviderError(RuntimeError):
    """A call failed.

    billed_unknown  True when the request may have reached the provider, so it may be
                    billed. The ledger then keeps the worst case booked.
    """

    def __init__(self, code: str, *, billed_unknown: bool, status: int | None = None, excerpt: str = "",
                 provider_code: str | None = None, provider_message: str | None = None):
        super().__init__(f"{code}" + (f" (http {status})" if status is not None else ""))
        self.code = code
        self.billed_unknown = billed_unknown
        self.status = status
        self.excerpt = excerpt
        #: v13 (audit V12 review M7 / review M7): the provider's STRUCTURED error code/message, when its error
        #: body is a JSON object ({"error": {"code", "message"}} or top-level); None otherwise.
        self.provider_code = provider_code
        self.provider_message = provider_message


def _structured_error(text: str) -> tuple[str | None, str | None]:
    """v13: (code, message) from a provider's JSON error body; (None, None) when it is not one."""
    try:
        body = json.loads(text)
    except ValueError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    inner = body.get("error") if isinstance(body.get("error"), dict) else body
    code, message = inner.get("code"), inner.get("message")
    code = None if code is None or isinstance(code, (bool, dict, list)) else str(code)[:40]
    return code, (message[:300] if isinstance(message, str) else None)


#: v14 (audit V13 review L2 / review L2 / review INFO1 / review INFO3): an HTTP 400 or 404 answer is booked as
#: FREE (not billed) only when the provider's own documentation says such an answer is not billed. Key:
#: (family_id, route) -> the statuses documented as free, with the source. EMPTY until a person has read the
#: provider docs (docs-first rule): until then every 400/404 is booked at the call's worst case (billed
#: unknown). 401/403/413/422 keep the old rule (refused before any work); 5xx/429 stay billed unknown.
DOCUMENTED_FREE_4XX: dict[tuple[str, str], frozenset[int]] = {}
WORST_CASE_4XX = frozenset({400, 404})


def billed_unknown_for(family: Any, status: int) -> bool:
    """v14: True when a non-200 answer may be billed (book the worst case)."""
    if status >= 500 or status == 429:
        return True
    if status in WORST_CASE_4XX:
        documented = DOCUMENTED_FREE_4XX.get((getattr(family, "family_id", ""), getattr(family, "route", "")), frozenset())
        return status not in documented
    return False


@dataclass(frozen=True)
class JudgeCall:
    system: str
    user: str
    max_out_tokens: int
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    #: v14 (audit V13 review M1 / review M1): called by the adapter right before the request is sent: the run
    #: guard's LAST RE-CHECK of the latch; raising stops the send (nothing leaves this machine).
    #: v15 wording (audit V14 review M2): a re-check, not an atomic step with the send. A latch set after the
    #: gate returned does not stop this one request; it is already counted at its maximum bill.
    gate: Callable[[], None] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ProviderReply:
    text: str
    in_tokens: int | None
    out_tokens: int | None
    model_reported: str | None
    finish: str | None
    http_status: int
    cached_in_tokens: int | None = None  # judge-fix 2026-11-14 (prompt_tokens_details.cached_tokens)


class Adapter(Protocol):
    def call(self, family: Family, spec: TierSpec, call: JudgeCall, environ: Mapping[str, str]) -> ProviderReply: ...


def scrub(text: str, secret: str | None) -> str:
    """Remove a secret from a text, in case a provider echoes it back."""
    if secret and len(secret) >= 6:
        text = text.replace(secret, "[removed]")
    return text


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _add(*values: int | None) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _auth_headers(family: Family, secret: str | None) -> dict[str, str]:
    if family.auth_scheme == "none" or not secret:
        return {}
    if family.auth_scheme == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    if family.auth_scheme == "x-api-key":
        return {"x-api-key": secret}
    if family.auth_scheme == "x-goog-api-key":
        return {"x-goog-api-key": secret}
    raise ProviderError("unknown-auth-scheme", billed_unknown=False)


class _HttpAdapter:
    """Shared plumbing: read the names from the environment, send, map the errors."""

    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(follow_redirects=False)

    def _settings(self, family: Family, spec: TierSpec, environ: Mapping[str, str]) -> tuple[str, str, str | None]:
        base_url = (environ.get(family.base_url_env) or "").strip().rstrip("/")
        model = (environ.get(spec.model_env) or "").strip()
        secret = (environ.get(family.api_key_env) or "").strip() or None
        if not base_url:
            raise ProviderError(f"not-configured:{family.base_url_env}", billed_unknown=False)
        if not model:
            raise ProviderError(f"not-configured:{spec.model_env}", billed_unknown=False)
        if family.auth_scheme != "none" and not family.is_local and not secret:
            raise ProviderError(f"not-configured:{family.api_key_env}", billed_unknown=False)
        if not base_url.startswith("https://") and not _is_loopback(base_url):
            raise ProviderError("address-must-be-https-or-loopback", billed_unknown=False)
        return base_url, model, secret

    def _post(self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float, secret: str | None,
              gate: Callable[[], None] | None = None, family: Any = None) -> tuple[int, Any]:
        if gate is not None:
            gate()  # v14: the run guard's latch is re-read right before the bytes leave (v15: the last
            # re-check, not an atomic step with the send below: see runguard.RunGuard.recheck)
        try:
            response = self._client.post(url, headers={"Content-Type": "application/json", **headers}, json=body, timeout=timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
            # The request did not leave this machine: nothing can be billed.
            raise ProviderError(f"connect:{type(exc).__name__}", billed_unknown=False) from None
        except httpx.HTTPError as exc:
            # Sent, or partly sent: the provider may bill it.
            raise ProviderError(f"transport:{type(exc).__name__}", billed_unknown=True) from None
        if response.status_code != 200:
            excerpt = scrub(response.text[:MAX_ERROR_EXCERPT], secret)
            # v14: 5xx/429 and an undocumented 400/404 count as billed unknown (worst case booked)
            billed_unknown = billed_unknown_for(family, response.status_code)
            pcode, pmessage = _structured_error(excerpt)
            raise ProviderError("http-status", billed_unknown=billed_unknown, status=response.status_code, excerpt=excerpt,
                                provider_code=pcode, provider_message=pmessage)
        try:
            return response.status_code, response.json()
        except ValueError:
            raise ProviderError("reply-not-json", billed_unknown=True, status=response.status_code) from None


def _is_loopback(base_url: str) -> bool:
    try:
        host = httpx.URL(base_url).host
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


# OpenRouter provider names (openrouter.ai/docs provider selection), checked 2026-11-14
# against the provider each family answered from on testnet 615 T17.
OPENROUTER_PROVIDER = {"openai": "OpenAI", "gemini": "Google AI Studio", "kimi": "Moonshot AI", "qwen": "Alibaba"}


class OpenAICompatibleAdapter(_HttpAdapter):
    """POST {base}/chat/completions with a bearer key."""

    def call(self, family: Family, spec: TierSpec, call: JudgeCall, environ: Mapping[str, str]) -> ProviderReply:
        base_url, model, secret = self._settings(family, spec, environ)
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": family.system_role, "content": call.system},
                {"role": "user", "content": call.user},
            ],
            family.max_tokens_param: call.max_out_tokens,
        }
        if family.temperature is not None:
            body["temperature"] = float(family.temperature)
        pinned = OPENROUTER_PROVIDER.get(family.family_id) if family.route == "openrouter" else None
        if pinned:
            # Judge-fix 2026-11-14 (an owner ruling: no ZDR requirement): the vendor's own
            # endpoint only, no silent fallback to another host, so price and terms match J-T.
            body["provider"] = {"order": [pinned], "allow_fallbacks": False}
        status, data = self._post(f"{base_url}/chat/completions", _auth_headers(family, secret), body, call.timeout_seconds, secret,
                                  call.gate, family)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("reply-shape", billed_unknown=True, status=status) from None
        if not isinstance(text, str):
            raise ProviderError("reply-no-text", billed_unknown=True, status=status)
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        return ProviderReply(
            text=text,
            in_tokens=_whole(usage.get("prompt_tokens")),
            out_tokens=_whole(usage.get("completion_tokens")),
            model_reported=data.get("model") if isinstance(data.get("model"), str) else None,
            finish=choice.get("finish_reason") if isinstance(choice, dict) and isinstance(choice.get("finish_reason"), str) else None,
            http_status=status,
            cached_in_tokens=_whole((usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
            if isinstance(usage.get("prompt_tokens_details"), dict)
            else None,
        )


class AnthropicAdapter(_HttpAdapter):
    """POST {base}/v1/messages."""

    def call(self, family: Family, spec: TierSpec, call: JudgeCall, environ: Mapping[str, str]) -> ProviderReply:
        base_url, model, secret = self._settings(family, spec, environ)
        headers = _auth_headers(family, secret)
        if family.api_version:
            headers["anthropic-version"] = family.api_version
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": call.max_out_tokens,
            "system": call.system,
            "messages": [{"role": "user", "content": call.user}],
        }
        if family.temperature is not None:
            body["temperature"] = float(family.temperature)
        status, data = self._post(f"{base_url}/v1/messages", headers, body, call.timeout_seconds, secret, call.gate, family)
        try:
            blocks = data["content"]
            text = "".join(block["text"] for block in blocks if isinstance(block, dict) and block.get("type") == "text")
        except (KeyError, TypeError):
            raise ProviderError("reply-shape", billed_unknown=True, status=status) from None
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        # Cached input is billed too; we never ask for caching, but count it if it appears.
        in_tokens = _add(
            _whole(usage.get("input_tokens")),
            _whole(usage.get("cache_creation_input_tokens")),
            _whole(usage.get("cache_read_input_tokens")),
        )
        return ProviderReply(
            text=text,
            in_tokens=in_tokens if _whole(usage.get("input_tokens")) is not None else None,
            out_tokens=_whole(usage.get("output_tokens")),
            model_reported=data.get("model") if isinstance(data.get("model"), str) else None,
            finish=data.get("stop_reason") if isinstance(data.get("stop_reason"), str) else None,
            http_status=status,
        )


class GeminiAdapter(_HttpAdapter):
    """POST {base}/v1beta/models/{model}:generateContent with the x-goog-api-key header."""

    def call(self, family: Family, spec: TierSpec, call: JudgeCall, environ: Mapping[str, str]) -> ProviderReply:
        base_url, model, secret = self._settings(family, spec, environ)
        if "/" in model or ":" in model or "?" in model:
            raise ProviderError("model-name-form", billed_unknown=False)
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": call.system}]},
            "contents": [{"role": "user", "parts": [{"text": call.user}]}],
            "generationConfig": {"maxOutputTokens": call.max_out_tokens},
        }
        if family.temperature is not None:
            body["generationConfig"]["temperature"] = float(family.temperature)
        url = f"{base_url}/v1beta/models/{model}:generateContent"
        status, data = self._post(url, _auth_headers(family, secret), body, call.timeout_seconds, secret, call.gate, family)
        try:
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            text = "".join(part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str))
        except (KeyError, IndexError, TypeError):
            raise ProviderError("reply-shape", billed_unknown=True, status=status) from None
        usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
        # Thinking tokens are counted as output here (the dearer side), to stay on the safe side [A].
        out_tokens = _add(_whole(usage.get("candidatesTokenCount")), _whole(usage.get("thoughtsTokenCount")))
        return ProviderReply(
            text=text,
            in_tokens=_whole(usage.get("promptTokenCount")),
            out_tokens=out_tokens if _whole(usage.get("candidatesTokenCount")) is not None else None,
            model_reported=data.get("modelVersion") if isinstance(data.get("modelVersion"), str) else None,
            finish=candidate.get("finishReason") if isinstance(candidate.get("finishReason"), str) else None,
            http_status=status,
        )


def default_adapters(client: httpx.Client | None = None, *, trust_env: bool = True) -> dict[str, Adapter]:
    """One adapter per request shape, sharing one HTTP client. trust_env=False (v10, ROA-keys-only
    runs): the client ignores ambient proxy / certificate environment settings."""
    shared = client or httpx.Client(follow_redirects=False, trust_env=trust_env)
    return {
        "openai_compatible": OpenAICompatibleAdapter(shared),
        "anthropic": AnthropicAdapter(shared),
        "gemini": GeminiAdapter(shared),
    }
