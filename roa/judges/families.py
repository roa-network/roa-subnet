"""The Judge Schedule: who may judge, at what list price, and where each key is NAMED.

Rules this module enforces (plan v2 5.4 and 11.4, Papers P-6, the owner's model rules):

- The families are the ones the owner named. An unknown family is refused.
- OpenAI and review judge only with the owner's decision recorded in the schedule
  (approval_ref). The shipped schedule records the decision of 2026-11-13 that all
  nine families may judge; a schedule that enables one of the two without a recorded
  decision is refused.
- No key value, service address or model name is in code or in the schedule file.
  The file holds the NAMES of environment variables. A value pasted where a name
  belongs is refused, and the error message never repeats the value.
- A family makes no paid call until a person has confirmed its prices
  (prices_confirmed_utc), because the spend cap is only honest if prices are right.

Prices are US dollars per million tokens, which is the same number as
micro-dollars per token. All money in this package is whole micro-dollars (1e-6 USD).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

from roa.judges._canon import canonical_sha256

SCHEMA = "roa.judge-schedule/1"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "families.json"
SCHEDULE_PATH_ENV = "ROA_JUDGE_SCHEDULE"

#: The families the owner named (plan v2 5.4). Adding or removing one is his decision.
KNOWN_FAMILIES = ("claude", "openai", "gemini", "zai", "deepseek", "minimax", "kimi", "qwen", "local")
#: Families that may be enabled only with the owner's recorded decision (approval_ref).
OWNER_APPROVAL_REQUIRED = frozenset({"openai", "gemini"})
ADAPTERS = ("openai_compatible", "anthropic", "gemini")
AUTH_SCHEMES = ("bearer", "x-api-key", "x-goog-api-key", "none")
TIERS = ("S", "A")
SYSTEM_ROLES = ("system", "developer")
#: How a family is reached (owner decision of 2026-11-13, routing update): "openrouter"
#: families share ONE key and ONE service address (OpenRouter, OpenAI-compatible chat
#: completions); "direct" families use their own provider key.
ROUTE_DIRECT = "direct"
ROUTE_OPENROUTER = "openrouter"
ROUTES = (ROUTE_DIRECT, ROUTE_OPENROUTER)
#: The names every OpenRouter family must use (the key file holds OPENROUTER_API_KEY).
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"
OPENROUTER_BASE_URL_ENV = "ROA_JUDGE_OPENROUTER_BASE_URL"
_KEY_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.env$")
MAX_TOKENS_PARAMS = ("max_tokens", "max_completion_tokens")

#: Allowance for the tokens a provider adds around a message (roles, separators).
TOKEN_MARGIN = 64

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
#: A JSON key with one of these names would hold a secret or an address. Refused.
_FORBIDDEN_KEYS = frozenset(
    {"api_key", "apikey", "key", "token", "secret", "password", "bearer", "authorization", "base_url", "url", "model"}
)


class ScheduleError(ValueError):
    """The Judge Schedule file breaks a rule. The message never contains a secret."""


@dataclass(frozen=True)
class Limits:
    """Size limits for one judge call. Defaults follow plan v2 11.4.2."""

    max_task_bytes: int = 3000
    max_rubric_bytes: int = 2000
    max_delivery_bytes: int = 20000
    prompt_overhead_bytes: int = 2000
    max_in_tokens: int = 12000
    max_out_tokens: int = 2000
    #: Estimate used for the token limit only (3.0 bytes per token = 30).
    bytes_per_token_estimate_x10: int = 30

    @property
    def max_prompt_bytes(self) -> int:
        return self.max_task_bytes + self.max_rubric_bytes + self.max_delivery_bytes + self.prompt_overhead_bytes

    def estimate_tokens(self, n_bytes: int) -> int:
        """Estimated input tokens for a prompt of n_bytes (rounded up)."""
        return -(-(n_bytes * 10) // self.bytes_per_token_estimate_x10)


@dataclass(frozen=True)
class TierSpec:
    tier: str
    model_env: str
    price_in: Decimal | None
    price_out: Decimal | None
    price_cache_in: Decimal | None = None  # judge-fix 2026-11-14: price of cached input tokens

    @property
    def priced(self) -> bool:
        return self.price_in is not None and self.price_out is not None

    @property
    def free(self) -> bool:
        return self.priced and self.price_in == 0 and self.price_out == 0


@dataclass(frozen=True)
class ModelPrice:
    """v11: the signed price row of one fallback model (USD per million tokens).
    v15 (audit V14 review L2 / review L2): the row keeps its own cached-input price when it has one."""

    price_in: Decimal
    price_out: Decimal
    prices_confirmed_utc: str | None
    price_cache_in: Decimal | None = None


@dataclass(frozen=True)
class Family:
    family_id: str
    display_name: str
    adapter: str
    enabled: bool
    owner_approval_required: bool
    approval_ref: str | None
    is_local: bool
    api_key_env: str
    base_url_env: str
    auth_scheme: str
    api_version: str | None
    system_role: str
    max_tokens_param: str
    temperature: str | None
    prices_confirmed_utc: str | None
    tiers: Mapping[str, TierSpec]
    route: str = ROUTE_DIRECT
    key_file: str | None = None  # a file NAME in the directory named by $ROA_JUDGE_KEYS_DIR
    #: v11 (audit V10 review M4 / review M4): a model the service may fall back to has its OWN signed price
    #: row: model id -> ModelPrice. A fallback is booked and settled at these rates, never the tier's.
    model_prices: Mapping[str, "ModelPrice"] = field(default_factory=dict)

    def price_for_model(self, spec: "TierSpec", model: str) -> "TierSpec | None":
        """The tier spec re-priced for a fallback model, or None when the model has no signed row."""
        row = self.model_prices.get(model)
        if row is None or not (row.prices_confirmed_utc or "").strip():
            return None
        # v15: the fallback row's own cache price goes with it (v14 dropped it: a cached fallback call was
        # booked at the plain price). A row without one bills every input token at the plain price, as before.
        return TierSpec(tier=spec.tier, model_env=spec.model_env, price_in=row.price_in, price_out=row.price_out,
                        price_cache_in=row.price_cache_in)

    def tier_for(self, wanted: str, *, strict: bool = False) -> TierSpec:
        """The wanted tier, or the family's only tier when it has just one.
        v14 (audit V13 review M3 / review M3 / review L2 / review L4): strict=True (every PAID panel seat) never
        substitutes another tier: a family without the wanted tier raises KeyError (the seat cannot be held)."""
        if wanted in self.tiers:
            return self.tiers[wanted]
        if strict:
            raise KeyError(f"{self.family_id} has no tier {wanted}")
        return self.tiers[sorted(self.tiers)[0]]

    def public_dict(self, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        """What the public Judge Schedule says about this family. No key, no address."""
        tiers: dict[str, Any] = {}
        for name in sorted(self.tiers):
            spec = self.tiers[name]
            model = (environ or {}).get(spec.model_env) or None
            tiers[name] = {
                "model": model,
                "price_in_usd_per_mtok": None if spec.price_in is None else str(spec.price_in),
                "price_out_usd_per_mtok": None if spec.price_out is None else str(spec.price_out),
                **({} if spec.price_cache_in is None else {"price_cache_in_usd_per_mtok": str(spec.price_cache_in)}),
            }
        return {
            "family_id": self.family_id,
            "display_name": self.display_name,
            "adapter": self.adapter,
            "enabled": self.enabled,
            "is_local": self.is_local,
            "approval_ref": self.approval_ref,
            "prices_confirmed_utc": self.prices_confirmed_utc,
            "route": self.route,
            "tiers": tiers,
            **({} if not self.model_prices else {"model_prices": {
                m: {"price_in_usd_per_mtok": str(p.price_in), "price_out_usd_per_mtok": str(p.price_out),
                    "prices_confirmed_utc": p.prices_confirmed_utc} for m, p in sorted(self.model_prices.items())}}),
        }


@dataclass(frozen=True)
class Readiness:
    """Can this family make a call now? "missing" lists NAMES only, never values."""

    family_id: str
    ready: bool
    missing: tuple[str, ...]


@dataclass(frozen=True)
class Schedule:
    families: tuple[Family, ...]
    tier_s_share_bp: int
    seats_per_item: int
    limits: Limits
    source: str

    def get(self, family_id: str) -> Family:
        for family in self.families:
            if family.family_id == family_id:
                return family
        raise KeyError(family_id)

    def draw_pool(self) -> tuple[Family, ...]:
        """Enabled outside families, in a fixed order. The draw runs over this list.

        The pool is a matter of public record (the schedule), never of which keys
        happen to be set on the machine, so anyone can repeat the draw.
        """
        pool = [f for f in self.families if f.enabled and not f.is_local]
        return tuple(sorted(pool, key=lambda f: f.family_id))

    def local(self) -> Family | None:
        for family in self.families:
            if family.is_local and family.enabled:
                return family
        return None

    def public_dict(self, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "tier_s_share_bp": self.tier_s_share_bp,
            "seats_per_item": self.seats_per_item,
            "limits": {
                "max_task_bytes": self.limits.max_task_bytes,
                "max_rubric_bytes": self.limits.max_rubric_bytes,
                "max_delivery_bytes": self.limits.max_delivery_bytes,
                "prompt_overhead_bytes": self.limits.prompt_overhead_bytes,
                "max_in_tokens": self.limits.max_in_tokens,
                "max_out_tokens": self.limits.max_out_tokens,
                "bytes_per_token_estimate_x10": self.limits.bytes_per_token_estimate_x10,
            },
            "families": [f.public_dict(environ) for f in sorted(self.families, key=lambda f: f.family_id)],
        }

    def schedule_hash(self, environ: Mapping[str, str] | None = None) -> str:
        """sha256 of the public schedule. Goes into each day's evidence file."""
        return canonical_sha256(self.public_dict(environ))


def cost_microusd(price_in: Decimal, price_out: Decimal, in_tokens: int, out_tokens: int) -> int:
    """Cost of one call in whole micro-dollars, rounded UP (spend is never under-counted)."""
    if in_tokens < 0 or out_tokens < 0:
        raise ValueError("token counts cannot be negative")
    total = price_in * in_tokens + price_out * out_tokens
    return int(total.to_integral_value(rounding=ROUND_CEILING))


def cost_with_cache_microusd(spec: TierSpec, in_tokens: int, out_tokens: int, cached_in_tokens: int | None) -> int:
    """Judge-fix 2026-11-14: cached input billed at the cache price when the provider reports it.
    Without a cache price or a cached count, every input token is billed at the full price."""
    assert spec.price_in is not None and spec.price_out is not None
    cached = cached_in_tokens or 0
    if spec.price_cache_in is None or cached <= 0:
        return cost_microusd(spec.price_in, spec.price_out, in_tokens, out_tokens)
    cached = min(cached, in_tokens)
    total = spec.price_in * (in_tokens - cached) + spec.price_cache_in * cached + spec.price_out * out_tokens
    return int(total.to_integral_value(rounding=ROUND_CEILING))


def max_input_price(spec: TierSpec) -> Decimal:
    """v15 (audit V14 review M4 / review M3 / review M3 / review L2): the dearest price ONE input token of this
    tier can be billed at: the plain price, or the cached price when that is higher. A schedule file with a
    cached price above the plain one is refused at load; this covers a TierSpec built in code as well."""
    assert spec.price_in is not None
    return spec.price_in if spec.price_cache_in is None else max(spec.price_in, spec.price_cache_in)


def worst_case_microusd(spec: TierSpec, prompt_bytes: int, max_out_tokens: int) -> int:
    """Upper bound on the cost of one call before it is made.

    Assumption [A]: a token covers at least one UTF-8 byte, so a prompt of n bytes is at
    most n tokens, plus TOKEN_MARGIN for the provider's framing. The bound is loose on
    purpose (about four times the usual cost): the cap must hold for hostile input too.
    A provider that reports more than this bound is paused by the spend ledger.

    v15: every input token is counted at max_input_price (plain or cached, whichever is higher), so the
    settlement (cost_with_cache_microusd) of a call inside its token bounds can never exceed this bound.
    """
    if not spec.priced:
        raise ScheduleError(f"tier {spec.tier} has no price")
    assert spec.price_in is not None and spec.price_out is not None
    return cost_microusd(max_input_price(spec), spec.price_out, prompt_bytes + TOKEN_MARGIN, max_out_tokens)


def readiness(family: Family, environ: Mapping[str, str], tier: str | None = None) -> Readiness:
    """Say whether a family can be called, and name what is missing (names only)."""
    missing: list[str] = []
    if not family.enabled:
        missing.append("disabled-in-schedule")
    if not environ.get(family.base_url_env):
        missing.append(family.base_url_env)
    if family.auth_scheme != "none" and not family.is_local and not environ.get(family.api_key_env):
        missing.append(family.api_key_env)
    specs = [family.tier_for(tier)] if tier else [family.tiers[name] for name in sorted(family.tiers)]
    for spec in specs:
        if not environ.get(spec.model_env):
            missing.append(spec.model_env)
        elif family.route == ROUTE_OPENROUTER and "/" not in str(environ.get(spec.model_env)):
            missing.append(f"openrouter-model-id:{spec.model_env}")  # vendor/model, e.g. qwen/...
        if not spec.priced:
            missing.append(f"price:{family.family_id}:{spec.tier}")
    if not family.is_local and not (family.prices_confirmed_utc or "").strip():
        missing.append(f"prices_confirmed_utc:{family.family_id}")
    return Readiness(family_id=family.family_id, ready=not missing, missing=tuple(missing))


# ---------------------------------------------------------------------------
# Loading and checking
# ---------------------------------------------------------------------------


def _scan_forbidden(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in _FORBIDDEN_KEYS:
                raise ScheduleError(
                    f"{path}.{key}: this field would hold a secret, an address or a model name. "
                    "Use the *_env fields with the NAME of an environment variable (value not shown)."
                )
            _scan_forbidden(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_forbidden(item, f"{path}[{index}]")


def _env_name(raw: Any, where: str) -> str:
    if not isinstance(raw, str) or not _ENV_NAME.match(raw):
        # Never echo the value: someone may have pasted a key here by mistake.
        raise ScheduleError(f"{where} must be the NAME of an environment variable, such as ROA_JUDGE_X_API_KEY (value not shown)")
    return raw


def _price(raw: Any, where: str) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or isinstance(raw, float):
        raise ScheduleError(f"{where}: write the price as a decimal string")
    try:
        price = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ScheduleError(f"{where}: not a number") from exc
    if not price.is_finite() or price < 0 or price > Decimal("1000"):
        raise ScheduleError(f"{where}: price out of range (0 to 1000 USD per million tokens)")
    return price


def _cache_price(raw: Any, plain: Decimal | None, where: str) -> Decimal | None:
    """v15 (audit V14 review M4 / review M3 / review M3 / review L2): the price of cached input tokens. It is
    never above the plain input price: a reviewed schedule that says otherwise is refused at load, because a
    call would then be reserved at one price and honestly billed at a higher one."""
    if raw is None:
        return None
    price = _price(raw, where)
    assert price is not None
    if plain is None:
        raise ScheduleError(f"{where}: a cached input price needs price_in")
    if price > plain:
        raise ScheduleError(f"{where}: the cached input price may not be above price_in")
    return price


def _int(raw: Any, where: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not (low <= raw <= high):
        raise ScheduleError(f"{where}: need a whole number from {low} to {high}")
    return raw


def _parse_family(raw: Any, index: int) -> Family:
    where = f"families[{index}]"
    if not isinstance(raw, dict):
        raise ScheduleError(f"{where}: must be an object")
    family_id = raw.get("family_id")
    if family_id not in KNOWN_FAMILIES:
        raise ScheduleError(f"{where}: unknown family (the owner named: {', '.join(KNOWN_FAMILIES)})")
    where = f"family {family_id}"
    adapter = raw.get("adapter")
    if adapter not in ADAPTERS:
        raise ScheduleError(f"{where}: adapter must be one of {', '.join(ADAPTERS)}")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ScheduleError(f"{where}: enabled must be true or false")
    is_local = raw.get("is_local", False)
    if not isinstance(is_local, bool) or is_local != (family_id == "local"):
        raise ScheduleError(f"{where}: is_local must be true for the family 'local' and only for it")
    approval_ref = raw.get("approval_ref")
    if approval_ref is not None and (not isinstance(approval_ref, str) or not approval_ref.strip()):
        raise ScheduleError(f"{where}: approval_ref must be null or a non-empty text")
    needs_owner = family_id in OWNER_APPROVAL_REQUIRED
    if raw.get("owner_approval_required", needs_owner) is not needs_owner:
        raise ScheduleError(f"{where}: owner_approval_required is fixed by the code and cannot be changed here")
    if needs_owner and enabled and not approval_ref:
        raise ScheduleError(
            f"{where}: this family judges only with the owner's decision. "
            "It can be enabled only with that decision recorded in approval_ref."
        )
    auth_scheme = raw.get("auth_scheme", "bearer")
    if auth_scheme not in AUTH_SCHEMES:
        raise ScheduleError(f"{where}: auth_scheme must be one of {', '.join(AUTH_SCHEMES)}")
    system_role = raw.get("system_role", "system")
    if system_role not in SYSTEM_ROLES:
        raise ScheduleError(f"{where}: system_role must be one of {', '.join(SYSTEM_ROLES)}")
    max_tokens_param = raw.get("max_tokens_param", "max_tokens")
    if max_tokens_param not in MAX_TOKENS_PARAMS:
        raise ScheduleError(f"{where}: max_tokens_param must be one of {', '.join(MAX_TOKENS_PARAMS)}")
    api_version = raw.get("api_version")
    if api_version is not None and (not isinstance(api_version, str) or not re.match(r"^[0-9A-Za-z._-]{1,40}$", api_version)):
        raise ScheduleError(f"{where}: api_version has an unexpected form")
    temperature = raw.get("temperature")
    if temperature is not None:
        temperature = str(_price(temperature, f"{where}.temperature"))
    route = raw.get("route", ROUTE_DIRECT)
    if route not in ROUTES:
        raise ScheduleError(f"{where}: route must be one of {', '.join(ROUTES)}")
    key_file = raw.get("key_file")
    if key_file is not None and (not isinstance(key_file, str) or not _KEY_FILE.match(key_file)):
        raise ScheduleError(f"{where}: key_file is a file NAME ending in .env, with no folder (value not shown)")
    if route == ROUTE_OPENROUTER:
        if is_local:
            raise ScheduleError(f"{where}: the local model is never routed through OpenRouter")
        if adapter != "openai_compatible" or auth_scheme != "bearer":
            raise ScheduleError(f"{where}: an OpenRouter family uses the openai_compatible adapter with bearer auth")
        if raw.get("api_key_env") != OPENROUTER_KEY_ENV or raw.get("base_url_env") != OPENROUTER_BASE_URL_ENV:
            raise ScheduleError(f"{where}: an OpenRouter family names {OPENROUTER_KEY_ENV} and {OPENROUTER_BASE_URL_ENV}")
    elif raw.get("api_key_env") == OPENROUTER_KEY_ENV or raw.get("base_url_env") == OPENROUTER_BASE_URL_ENV:
        raise ScheduleError(f"{where}: only OpenRouter families use the OpenRouter key and address")
    confirmed = raw.get("prices_confirmed_utc")
    if confirmed is not None and not isinstance(confirmed, str):
        raise ScheduleError(f"{where}: prices_confirmed_utc must be null or a text (date and source)")
    tiers_raw = raw.get("tiers")
    if not isinstance(tiers_raw, dict) or not tiers_raw:
        raise ScheduleError(f"{where}: needs at least one tier")
    tiers: dict[str, TierSpec] = {}
    for tier_name, tier_raw in tiers_raw.items():
        if tier_name not in TIERS or not isinstance(tier_raw, dict):
            raise ScheduleError(f"{where}: tier names are S and A")
        tier_price_in = _price(tier_raw.get("price_in"), f"{where}.tiers.{tier_name}.price_in")
        tiers[tier_name] = TierSpec(
            tier=tier_name,
            model_env=_env_name(tier_raw.get("model_env"), f"{where}.tiers.{tier_name}.model_env"),
            price_in=tier_price_in,
            price_out=_price(tier_raw.get("price_out"), f"{where}.tiers.{tier_name}.price_out"),
            # v15: checked against the plain price at load (never above it)
            price_cache_in=_cache_price(tier_raw.get("price_cache_in"), tier_price_in,
                                        f"{where}.tiers.{tier_name}.price_cache_in"),
        )
    if is_local and any(not spec.free for spec in tiers.values()):
        raise ScheduleError(f"{where}: the local model has no charge per call; its prices must be 0")
    return Family(
        family_id=family_id,
        display_name=str(raw.get("display_name") or family_id),
        adapter=adapter,
        enabled=enabled,
        owner_approval_required=needs_owner,
        approval_ref=approval_ref,
        is_local=is_local,
        api_key_env=_env_name(raw.get("api_key_env"), f"{where}.api_key_env"),
        base_url_env=_env_name(raw.get("base_url_env"), f"{where}.base_url_env"),
        auth_scheme=auth_scheme,
        api_version=api_version,
        system_role=system_role,
        max_tokens_param=max_tokens_param,
        temperature=temperature,
        prices_confirmed_utc=confirmed,
        tiers=tiers,
        route=route,
        key_file=key_file,
        model_prices=_model_prices(raw.get("model_prices"), where),
    )


def _model_prices(raw: Any, where: str) -> dict[str, ModelPrice]:
    """v11: {model id: {price_in, price_out, prices_confirmed_utc}}; prices required, date null = unsigned.
    v15: an optional price_cache_in per row, never above the row's price_in."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ScheduleError(f"{where}: model_prices must map a model id to its price row")
    out: dict[str, ModelPrice] = {}
    for model, row in raw.items():
        if not isinstance(model, str) or not model.strip() or not isinstance(row, dict):
            raise ScheduleError(f"{where}: model_prices must map a model id to its price row")
        if set(row) - {"price_in", "price_out", "prices_confirmed_utc", "price_cache_in"}:
            raise ScheduleError(f"{where}.model_prices.{model}: unknown field")
        p_in = _price(row.get("price_in"), f"{where}.model_prices.{model}.price_in")
        p_out = _price(row.get("price_out"), f"{where}.model_prices.{model}.price_out")
        if p_in is None or p_out is None:
            raise ScheduleError(f"{where}.model_prices.{model}: price_in and price_out are required")
        confirmed = row.get("prices_confirmed_utc")
        if confirmed is not None and not isinstance(confirmed, str):
            raise ScheduleError(f"{where}.model_prices.{model}: prices_confirmed_utc must be null or a text")
        cache = _cache_price(row.get("price_cache_in"), p_in, f"{where}.model_prices.{model}.price_cache_in")
        out[model] = ModelPrice(price_in=p_in, price_out=p_out, prices_confirmed_utc=confirmed, price_cache_in=cache)
    return out


def parse_schedule(raw: Any, source: str = "<memory>") -> Schedule:
    """Check a schedule that is already loaded as JSON and return it."""
    if not isinstance(raw, dict):
        raise ScheduleError("the schedule must be a JSON object")
    if raw.get("schema") != SCHEMA:
        raise ScheduleError(f"schema must be {SCHEMA}")
    _scan_forbidden(raw)
    families_raw = raw.get("families")
    if not isinstance(families_raw, list) or not families_raw:
        raise ScheduleError("families must be a non-empty list")
    families = tuple(_parse_family(item, index) for index, item in enumerate(families_raw))
    ids = [f.family_id for f in families]
    if len(set(ids)) != len(ids):
        raise ScheduleError("a family appears twice")
    # Direct families each have their own key and address; the OpenRouter families share
    # one key and one address by design (and nobody else may use them).
    env_names = [name for f in families if f.route == ROUTE_DIRECT for name in (f.api_key_env, f.base_url_env)]
    if len(set(env_names)) != len(env_names):
        raise ScheduleError("two families share an environment variable name")
    key_files = {}
    for f in families:
        if f.key_file is None:
            continue
        group = ROUTE_OPENROUTER if f.route == ROUTE_OPENROUTER else f.family_id
        if key_files.setdefault(f.key_file, group) != group:
            raise ScheduleError("two direct families share a key file, or an OpenRouter key file is used by a direct family")
    limits_raw = raw.get("limits") or {}
    if not isinstance(limits_raw, dict):
        raise ScheduleError("limits must be an object")
    defaults = Limits()
    limits = Limits(
        max_task_bytes=_int(limits_raw.get("max_task_bytes", defaults.max_task_bytes), "limits.max_task_bytes", 1, 1_000_000),
        max_rubric_bytes=_int(limits_raw.get("max_rubric_bytes", defaults.max_rubric_bytes), "limits.max_rubric_bytes", 1, 1_000_000),
        max_delivery_bytes=_int(limits_raw.get("max_delivery_bytes", defaults.max_delivery_bytes), "limits.max_delivery_bytes", 1, 1_000_000),
        prompt_overhead_bytes=_int(limits_raw.get("prompt_overhead_bytes", defaults.prompt_overhead_bytes), "limits.prompt_overhead_bytes", 1200, 100_000),
        max_in_tokens=_int(limits_raw.get("max_in_tokens", defaults.max_in_tokens), "limits.max_in_tokens", 1, 12_000),
        max_out_tokens=_int(limits_raw.get("max_out_tokens", defaults.max_out_tokens), "limits.max_out_tokens", 16, 2_000),
        bytes_per_token_estimate_x10=_int(
            limits_raw.get("bytes_per_token_estimate_x10", defaults.bytes_per_token_estimate_x10),
            "limits.bytes_per_token_estimate_x10",
            10,
            80,
        ),
    )
    if limits.estimate_tokens(limits.max_prompt_bytes) > limits.max_in_tokens:
        raise ScheduleError(
            "limits: the largest allowed prompt is estimated above max_in_tokens; lower the byte limits"
        )
    return Schedule(
        families=families,
        tier_s_share_bp=_int(raw.get("tier_s_share_bp", 5000), "tier_s_share_bp", 0, 10_000),
        seats_per_item=_int(raw.get("seats_per_item", 3), "seats_per_item", 3, 3),
        limits=limits,
        source=source,
    )


def load_schedule(path: str | os.PathLike[str] | None = None, environ: Mapping[str, str] | None = None) -> Schedule:
    """Load the schedule from a path, from $ROA_JUDGE_SCHEDULE, or the shipped template."""
    env = os.environ if environ is None else environ
    chosen = Path(path) if path else Path(env.get(SCHEDULE_PATH_ENV) or DEFAULT_CONFIG_PATH)
    try:
        text = chosen.read_text(encoding="utf-8")
    except OSError as exc:
        raise ScheduleError(f"cannot read the Judge Schedule at {chosen}") from exc
    try:
        raw = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise ScheduleError(f"the Judge Schedule at {chosen} is not valid JSON (line {exc.lineno})") from exc
    return parse_schedule(raw, source=str(chosen))
