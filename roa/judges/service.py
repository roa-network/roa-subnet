"""One work item in, one public judging record out.

The steps for a public item (plan v2 5.4, Papers P-6):

1. Build the blind prompt (task, rubric, delivery; nothing about the author).
2. Ask the spend ledger what may be judged now (all items, a random half, or only
   items that could change the top twelve).
3. Draw three judges from three different families with the day's random seed.
4. Call each drawn judge. A failed call or a reply in the wrong form is retried
   once. After that the seat is vacant.
5. If ANY seat is vacant (provider or budget guard), the item waits for an outside judge
   (v10/v11, owner rule 1: the local model never fills a seat and never sets the median;
   v4 exception: the Entrant lane panel is "the local judge and two tier-A judges", so the
   local judge holds one seat there).
6. The item's quality is the median of the three seat marks.

An item WAITS (status "queued") instead of getting a made-up mark when:
- money rules say so (not in the sampled half; cap reached and not critical);
- the schedule has fewer than three enabled families;
- no outside judge answered at all (see min_remote_marks_public);
- any seat is vacant.

No item is ever judged by one model. Anything that looks like it holds a secret, or
personal data, is refused before any call. Anything that is not public data gets the same
full outside panel as a public item (same seats, tiers, draw, scoring, holds, disputes,
appeals) plus the local model as an extra check (a spread above 25 points holds it); its
record is redacted. The local mark never fills a seat (any vacancy: wait) - except the v4 Entrant lane,
where the local judge holds one seat beside two tier-A judges.
At the cap no paid seat can be booked, so every item waits (critical ones too).

v3.1 JOBS (doc 09 section 7.3): an item that carries the job's value (value_usd_micro),
or is a dispute or an appeal, gets the panel of its size from panel.panel_plan: micro
1S+2A (3A from 80% of the cap), standard 2S+1A, large / dispute / appeal 5S from 5
families; a 3-seat panel whose marks spread more than 25 points is re-panelled with
5 tier-S judges and the re-panel's median counts (the first panel stays in the record).
At 100% of the cap (or past the general day share for a job that may not use the
reserve) every job waits; none is decided by the local model alone. Items with no value
(not jobs) keep the rules above.

v4 READINGS (documented 2026-12-27 for the gate-2 audit F1/F2; no behaviour change):
- F1 local seat tier: the local seat is recorded at its schedule family's own tier (the
  fixture's local family is labelled S; spec 09 s7.1 calls the local model tier A). The
  recorded tier is therefore the schedule's, not a forced A. Call is free (paid=False).
- F2a local judge unavailable: the Entrant item WAITS (no-local-judge-in-schedule /
  vacant seat) rather than judging without the local seat; spec 09 s7.1 says the router
  must also work without the local model. The wait is the safe reading; it is recorded
  here and in the audit VERDICT (gate 2).
- F2b spread above 25 on an Entrant/3-seat panel: v4 dropped the two-mark hold; the item
  is re-panelled with two added tier-S seats (median of five, one flag re-panels, two
  flags hold). A USD<=5 item can therefore trigger two extra paid tier-S calls; this is
  the v4 reading of the signed text ("the cheapest panel"), noted for the record.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
from types import MappingProxyType
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from roa.judges import panel
from roa.judges._canon import canonical_sha256
from roa.judges.adapters import Adapter, JudgeCall, ProviderError, default_adapters
from roa.judges.budget import LANE_ENTRANT, MODE_ALL, MODE_CRITICAL_ONLY, MODE_HALF, CapExceeded, PolicyState, SpendLedger, validate_against_caps
from roa.judges.drand import DrandPulse, seed_from_pulse
from roa.judges.gold import GoldBook
from roa.judges.runguard import RunAborted
from roa.judges.prescan import find_personal_data, scan_instructions
from roa.judges.families import Family, Schedule, cost_microusd, readiness, worst_case_microusd, cost_with_cache_microusd
from roa.judges.prompts import (
    PROMPT_VERSION,
    SYSTEM_SHA256,
    JudgePrompt,
    PromptError,
    ReplyError,
    build_prompt,
    find_secret_markers,
    parse_reply,
)

RECORD_SCHEMA = "roa.judging-record/1"
#: v13: the provenance mark only roa_keys_only_service() can set
_ROA_PROVENANCE = object()
#: FIX- H2: the capability only JudgeService.judge holds. ItemResult.finalize_judging refuses any other token, and
#: finalized_record() gives a record only when this service made it (a copy, or a result finalized elsewhere, has none).
_SERVICE_FINALIZATION = object()
#: v10 (owner rule 3): what a market job must carry before it is judged (Marketplace.judge_fields, gateway POST).
MARKET_JUDGE_FIELDS = ("item_id", "rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane")
#: v10 (owner rule 6): z.ai S runs glm-5.4 on the DIRECT route only; when the provider says the model is
#: not offered, the call falls back ONCE, explicitly and logged, to glm-5.3 on the same direct route.
MODEL_FALLBACKS = {("zai", "glm-5.4"): "glm-5.3"}
_LOG = logging.getLogger("roa.judges.service")

def _test_double_allowed() -> bool:
    """: may a client send through httpx.MockTransport
    (the library's test double, whose handler is the caller's own code)? In production: NO. No argument, flag
    or environment variable changes that; the tests replace this function (tests/conftest.py), the same seam as
    run615._trusted_adapters and run615._pulse_verifier."""
    return False


def http_client_problems(client: Any) -> list[str]:
    """v15: the client's TRANSPORT is checked, not two flags only. Returns the
    NAMES of the problems (empty = nothing found). The client must be exactly httpx.Client (a subclass can
    route a request its own way), ignore ambient settings and follow no redirect (the two v14 checks), have
    no mount (httpx routes a proxy and every per-host transport through its mounts), and send through one of
    the library's own two transports: httpx.HTTPTransport over a plain connection pool (no proxy, no socket
    file, no bound local address, no socket options, certificate and host name checks on), or
    httpx.MockTransport (the test double of the gateway tests). Anything this check cannot read is a problem
    too (fail closed). It reads the attributes of the PINNED library (httpx 0.28.1, httpcore 1.0.9 in
    pyproject.toml): after a library upgrade this function must be read again, or it refuses every client.

    : a MockTransport is a problem of its own
    ("transport-test-double") unless _test_double_allowed() says yes, which only the tests make it say. v15
    took it in production code too, so that the gateway's tests could build their verified service over one;
    its handler is the caller's code and this check never looked inside it.

    LIMITS (stated, not closed):
    - under the tests a MockTransport is still taken unread (its handler is the test's own code);
    - only the transport is checked. Client-wide event hooks, auth, headers, cookies, query and base address
      are NOT checked (a hook can read a request before it is sent).
    The builder stays a trusted-process API."""
    import ssl

    import httpcore
    import httpx

    if type(client) is not httpx.Client:
        return ["not-a-plain-httpx-client"]
    problems: list[str] = []
    try:
        if client.trust_env is not False:
            problems.append("trusts-ambient-env")
        if client.follow_redirects is not False:
            problems.append("follows-redirects")
        if client._mounts:
            problems.append("mounts")
        transport = client._transport
        if type(transport) is httpx.MockTransport:
            # the test double: its handler is the caller's code and is NOT checked, so production refuses it
            if _test_double_allowed() is not True:
                problems.append("transport-test-double")
        elif type(transport) is httpx.HTTPTransport:
            pool = transport._pool
            if type(pool) is not httpcore.ConnectionPool or pool._proxy is not None:
                problems.append("transport-proxy")
            elif pool._uds is not None or pool._local_address is not None or pool._socket_options is not None:
                problems.append("transport-socket")
            elif pool._ssl_context.verify_mode != ssl.CERT_REQUIRED or pool._ssl_context.check_hostname is not True:
                problems.append("transport-certificates-not-checked")
        else:
            problems.append("transport-type")
    except AttributeError:
        problems.append("client-shape-unknown")
    return problems


#: v12 (review INFO-1): ONLY z.ai's explicit "model does not
#: exist" answer triggers the fallback: error code 1211, or the wording "Model does not exist." (bare, or
#: naming the model). Nothing broader ('unknown model', 'invalid model', 'model not found', parameter
#: errors): an unmatched answer leaves the seat vacant (fail closed).
#: [A] Re-check z.ai's error-code page before the run (no network on the build host; FIX-JUDGES-).
_MODEL_NOT_OFFERED = re.compile(
    r"\"code\"\s*:\s*\"?1211\b|\bcode\W{0,3}1211\b"
    r"|\bmodel does not exist\b"
    r"|\bmodel (?:'[^']{1,80}'|\"[^\"]{1,80}\"|[\w.\-/]{0,40}\d[\w.\-/]{0,40}) does not exist\b"  # a model id has a digit
)


#: v13: the exact z.ai signal, read from the STRUCTURED error body only
ZAI_MODEL_NOT_OFFERED_CODE = "1211"
ZAI_MODEL_NOT_OFFERED_MESSAGE = "Model does not exist."


def provider_error_fields(exc: Any) -> tuple[str | None, str | None]:
    """v13: (code, message) of a provider's STRUCTURED error body ({"error": {"code", "message"}} or a
    top-level {"code", "message"}); (None, None) when the body is not such a JSON object. Free text is
    never read as a signal."""
    code = getattr(exc, "provider_code", None)
    message = getattr(exc, "provider_message", None)
    if code is not None or message is not None:
        return (None if code is None else str(code)), (None if message is None else str(message))
    import json as _json

    try:
        body = _json.loads(str(getattr(exc, "excerpt", "") or ""))
    except ValueError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    inner = body.get("error") if isinstance(body.get("error"), dict) else body
    raw_code, raw_message = inner.get("code"), inner.get("message")
    code = None if raw_code is None or isinstance(raw_code, (bool, dict, list)) else str(raw_code)
    message = raw_message if isinstance(raw_message, str) else None
    return code, message


def model_fallback(family: Any, model: str | None, exc: Any) -> str | None:
    """The fallback model when the provider refused THIS model as not offered on a direct route; None
    otherwise. v13: only z.ai's STRUCTURED signal counts: HTTP 400/404 (v14:
    billed or not; an undocumented 400/404 is booked at its worst case) and error code 1211, or error message exactly "Model does not exist." (or "Model <id> does not
    exist." naming the REQUESTED model); a code other than 1211 never falls back; free text never does."""
    target = MODEL_FALLBACKS.get((getattr(family, "family_id", None), model or ""))
    if target is None or getattr(family, "route", None) != "direct":
        return None
    # v14 (review INFO1): HTTP 400/404 is required; whether that answer is billed
    # no longer decides the fallback (an undocumented 400/404 is booked at its worst case by the caller)
    if getattr(exc, "status", None) not in (400, 404):
        return None
    code, message = provider_error_fields(exc)
    named = _named_model(message)
    if named is not None and named != (model or ""):
        return None  # the provider names ANOTHER model: not a signal for this one
    if code is not None:
        return target if code == ZAI_MODEL_NOT_OFFERED_CODE else None
    if message is None:
        return None
    # v14: EXACT text only (punctuation and quoting included, no stripping): "Model does not exist." or
    # "Model <requested id> does not exist."
    return target if message == ZAI_MODEL_NOT_OFFERED_MESSAGE or named == (model or "") else None


_NAMED_MODEL = re.compile(r"Model ([\w.\-/]{1,80}) does not exist\.")


def _named_model(message: str | None) -> str | None:
    """The model id a structured message names, EXACTLY "Model <id> does not exist." (v14: no quotes, one
    space each, the final period required, no surrounding whitespace), else None."""
    if message is None:
        return None
    found = _NAMED_MODEL.fullmatch(message)
    return found.group(1) if found else None
REPAIR_NOTE = (
    "\n\n[FORMAT] Your previous reply was rejected ({code}). Reply with ONLY one JSON object "
    'and nothing else: {{"mark": <number 0.00 to 1.00>, "reason": "<at most 60 words>", "steering": <true or false>}}'
)
STATUS_JUDGED = "judged"
STATUS_QUEUED = "queued"
STATUS_REFUSED = "refused"
MODE_PANEL = "panel"
MODE_LOCAL_ONLY = "local-only"  # kept for old records only; no route sets it
MODE_REFUSED = "refused"
MODE_RESTRICTED = "restricted"  # JG-G4: non-public item: full outside panel + local extra check


@dataclass(frozen=True)
class JudgeItem:
    item_id: str
    task_text: str
    rubric_text: str
    delivery_text: str
    #: False for anything that is not public data: judged by the same full outside panel as a public
    #: item plus the local model as an extra check; its record is redacted. v12 (
    #: ): REQUIRED everywhere, no default.
    public: bool
    #: True when the result could change who holds one of the twelve seats.
    critical: bool = False
    #: v3.1: the job's value in USD micro; when set (or for a dispute / appeal) the panel follows the job's size.
    value_usd_micro: int | None = None
    dispute: bool = False
    appeal: bool = False
    #: G2 S3 (wired by GM): "entrant" books every judge call of this item to the Entrant
    #: lane (USD 5 of the USD 25 day budget, budget.Caps.entrant_day_microusd); None = no lane.
    lane: str | None = None
    #: JG-G11 (J05-PULSE): the drand round fixed when the job was posted; another round is refused.
    drand_round: int | None = None
    #: v12: True when value/round/dispute/appeal/lane were bound to an authoritative market record
    #: (for_market_job, the gateway); a router may not change them afterwards.
    market_bound: bool = field(default=False, init=False)
    #: H2 (finding H2): the market's panel binding of the judging this item is (for a dispute or an
    #: appeal: Marketplace.panel_binding_of at the moment the item is built - subnet, job, delivery, round, phase,
    #: reopen record). Set by for_market_job only (not an init field); carried into the ItemResult and its record hash,
    #: and compared with the market's binding before any panel answer is signed.
    market_binding: Any = field(default=None, init=False)

    @classmethod
    def for_market_job(cls, market: Any, job_id: str, task_text: str, rubric_text: str, delivery_text: str, **extra: Any) -> "JudgeItem":
        """S3: the judging caller's one way to judge a market job. The lane ("entrant" for
        an Entrant task) and the value are the ones the market fixed when the job was posted
        (Marketplace.judge_fields), so an Entrant task is always booked to the USD 5 lane."""
        if "market_bound" in extra:
            raise ValueError("market_bound is set by the market path only: refused")
        fields = market.judge_fields(job_id)
        # v10 (owner rule 3): the market's judge_fields must carry every one of MARKET_JUDGE_FIELDS
        # (rubric hash and round are checked first, below, with their own messages); refused if missing.
        missing = [k for k in MARKET_JUDGE_FIELDS if k not in fields and k not in ("rubric_sha256", "drand_round")]
        if missing:
            raise ValueError("the market's judge_fields lack " + ", ".join(missing) + ": refused")
        for flag in ("dispute", "appeal"):
            if not isinstance(fields[flag], bool):
                raise ValueError(f"the market's {flag} must be true or false: refused")
            if flag in extra and bool(extra[flag]) != fields[flag]:
                raise ValueError(f"{flag} differs from the market's record: refused")
        # JG-G6 (J04-RUBRIC, spec 09 s7.4): the rubric judged is the one posted with the job.
        # M3: fail closed. A job with no posted rubric hash is refused (never judged on an unverified rubric).
        posted = fields.get("rubric_sha256")
        if not posted:
            raise ValueError("the job has no rubric_sha256 posted: refused (the rubric cannot be verified)")
        import hashlib

        if hashlib.sha256(rubric_text.encode("utf-8")).hexdigest() != str(posted).lower():
            raise ValueError("the rubric text does not match the rubric_sha256 posted with the job")
        # JG-G11 on the market path: the drand round posted with the job is the one checked by judge().
        # v9: fail closed. A job with no posted drand round is refused too;
        # the caller can never supply the round (only the market's posted value is used).
        posted_round = fields.get("drand_round")
        if posted_round is None or isinstance(posted_round, bool) or not isinstance(posted_round, int) or posted_round <= 0:
            raise ValueError("the job has no valid drand_round posted: refused (the draw cannot be verified)")
        if "drand_round" in extra and extra["drand_round"] != posted_round:
            raise ValueError("drand_round differs from the round posted with the job")
        extra = dict(extra, drand_round=int(posted_round))
        value = fields["value_usd_micro"]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("the market's job value must be a whole number above 0: refused")
        extra = dict(extra, dispute=fields["dispute"], appeal=fields["appeal"])
        # v12: 'public' is required on the market path too (no default)
        if not isinstance(extra.get("public"), bool):
            raise ValueError("public is required (true or false): refused")
        made = cls(item_id=fields["item_id"], task_text=task_text, rubric_text=rubric_text, delivery_text=delivery_text,
                   value_usd_micro=value, lane=fields["lane"], **extra)
        # H2 (finding H2): a dispute / appeal item carries the market's panel binding of THIS judging
        # (taken now, at judging input), so a result judged before a reopen or an appeal is never signed as the next one
        binding_of = getattr(market, "panel_binding_of", None)
        if (fields["dispute"] or fields["appeal"]) and callable(binding_of):
            # FIX- H2: the job facts and the binding are read as ONE snapshot: the binding is read, then the facts and the
            # binding are read again, and both readings must be equal (a change between them refuses the item); the binding
            # must also name this job, the posted drand round and the phase the facts give (dispute or appeal)
            binding = frozen_binding(binding_of(job_id))
            again_fields = market.judge_fields(job_id)
            again_binding = frozen_binding(binding_of(job_id))
            if again_fields != fields or _plain(again_binding) != _plain(binding):
                raise ValueError("the job changed while it was read for judging: refused, judge it again")
            named_ok = (isinstance(binding, Mapping) and binding.get("job_id") == job_id
                        and binding.get("drand_round") == int(posted_round)
                        and (binding.get("phase") == "appeal") == bool(fields["appeal"]))
            if not named_ok:
                raise ValueError("the market's panel binding does not name this job's round or phase: refused")
            # H2: one reading of the market's binding, kept as a READ-ONLY value (never edited in place)
            object.__setattr__(made, "market_binding", binding)
        return bind_market(made)


def frozen_binding(value: Any) -> Any:
    """H2: a market panel binding as a READ-ONLY mapping (a copy through JSON, so nothing outside shares it; its
    values are plain texts and numbers). None stays None; anything that is not a mapping is kept as it is (the signing
    check refuses it)."""
    if value is None or not isinstance(value, Mapping):
        return value
    return MappingProxyType(json.loads(json.dumps(dict(value))))


def _plain(value: Any) -> Any:
    """FIX- H2: a binding as a plain dict (None stays None), for an equality of two readings."""
    return None if value is None else dict(value)


def bind_market(item: "JudgeItem") -> "JudgeItem":
    """v13: market_bound is not a constructor field; only the
    market paths (for_market_job, the gateway after its record check) set it."""
    object.__setattr__(item, "market_bound", True)
    return item


#: S3: the lane of the item being judged in this thread / task (context-local, so two items with the
#: same id judged at the same time never see each other's lane).
_CURRENT_LANE: contextvars.ContextVar[str | None] = contextvars.ContextVar("roa_judge_lane", default=None)


@dataclass
class Attempt:
    family_id: str
    tier: str
    outcome: str  # ok | bad_reply | provider_error | cap | not_ready
    model: str | None = None
    call_id: str | None = None
    error_code: str | None = None
    http_status: int | None = None
    in_tokens: int | None = None
    out_tokens: int | None = None
    cost_microusd: int = 0
    raw_text: str | None = None
    mark_bp: int | None = None
    reason: str | None = None
    steering: bool = False

    def to_dict(self, redact: bool = False) -> dict[str, Any]:
        return {
            "family_id": self.family_id,
            "tier": self.tier,
            "outcome": self.outcome,
            "model": self.model,
            "call_id": self.call_id,
            "error_code": self.error_code,
            "http_status": self.http_status,
            "in_tokens": self.in_tokens,
            "out_tokens": self.out_tokens,
            "cost_microusd": self.cost_microusd,
            "raw_text": None if redact else self.raw_text,
            "mark_bp": self.mark_bp,
            "reason": None if redact else self.reason,
            "steering": self.steering,
        }


@dataclass
class SeatResult:
    index: int
    family_id: str
    tier: str
    attempts: list[Attempt] = field(default_factory=list)
    mark_bp: int | None = None
    source: str | None = None  # "drawn" or "local"

    def to_dict(self, redact: bool = False) -> dict[str, Any]:
        return {
            "index": self.index,
            "family_id": self.family_id,
            "tier": self.tier,
            "mark_bp": self.mark_bp,
            "source": self.source,
            "attempts": [a.to_dict(redact) for a in self.attempts],
        }


@dataclass
class ItemResult:
    item_id: str
    status: str
    why: str
    mode: str | None
    q_bp: int | None
    pulse: DrandPulse
    schedule_hash: str
    policy: PolicyState
    public: bool
    critical: bool
    secret_markers: tuple[str, ...] = ()
    draw: panel.PanelDraw | None = None
    prompt: JudgePrompt | None = None
    seats: list[SeatResult] = field(default_factory=list)
    local_attempts: list[Attempt] = field(default_factory=list)
    plan: panel.PanelPlan | None = None  # v3.1 job panels
    first_draw: panel.PanelDraw | None = None  # the 3-seat panel replaced by a 5 tier-S re-panel
    first_seats: list[SeatResult] = field(default_factory=list)
    held_q_bp: int | None = None  # the median kept aside when a steering flag holds the item
    lane: str | None = None  # the judge-ledger lane, carried on the result (thread-safe)
    reserve_ok: bool = False  # JG-G8: may spend the day reserve
    prescan_hits: tuple[str, ...] = ()  # JG-G5: instruction-like text found in the DELIVERY
    poster_hits: tuple[str, ...] = ()  # JG-G11/J14: instruction-like text in the TASK/RUBRIC (poster)
    personal_data: tuple[str, ...] = ()  # JG-G3: kinds of personal data shape found
    #: H2: the market's panel binding the item was judged under (JudgeItem.market_binding); None = none.
    #: H2: kept read-only, and fixed for good once the judging is finalized (finalize_judging)
    market_binding: Mapping[str, Any] | None = None
    #: H2: the finalized judging record (canonical JSON text of to_dict() when the judging completed), or None
    _final_text: str | None = field(default=None, init=False, repr=False, compare=False)
    #: FIX- H2: the capability that finalized this record (_SERVICE_FINALIZATION only; None = not finalized by the service)
    _final_by: Any = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "market_binding", frozen_binding(self.market_binding))

    def __setattr__(self, name: str, value: Any) -> None:
        # H2: the binding (and the finalized record) cannot be changed once the judging is finalized; any other
        # later change makes the record differ from the finalized one, which the signing check refuses
        if name in ("market_binding", "_final_text", "_final_by") and self.__dict__.get("_final_text") is not None:
            raise AttributeError(f"{name} of a finalized judging record cannot be changed")
        if name == "market_binding":
            value = frozen_binding(value)
        object.__setattr__(self, name, value)

    def finalize_judging(self, token: object = None) -> str:
        """H2 / FIX- H2: fix THIS judging record now that the judging is complete: its canonical text (to_dict())
        and its hash are kept, once; from then on the binding cannot be set again. Only the judging service may call it:
        it must pass its capability (_SERVICE_FINALIZATION, held by JudgeService.judge alone). Returns the record hash.
        This is an in-process capability, not a cryptographic boundary (runbook section 8)."""
        if token is not _SERVICE_FINALIZATION:
            raise PermissionError("only the judging service finalizes a judging record (JudgeService.judge): refused")
        if self.__dict__.get("_final_text") is not None:
            raise ValueError("this judging record is already finalized")
        record = self.to_dict()
        object.__setattr__(self, "_final_text", json.dumps(record, sort_keys=True, separators=(",", ":")))
        object.__setattr__(self, "_final_by", _SERVICE_FINALIZATION)
        return str(record["record_sha256"])

    def finalized_record(self) -> dict[str, Any] | None:
        """H2 / FIX- H2: a copy of the finalized judging record made BY THE JUDGING SERVICE, or None (not
        finalized, or finalized by no service capability)."""
        if self.__dict__.get("_final_by") is not _SERVICE_FINALIZATION:
            return None
        text = self.__dict__.get("_final_text")
        return None if text is None else json.loads(text)

    @property
    def cost_microusd(self) -> int:
        seat_cost = sum(a.cost_microusd for seat in self._all_seats() for a in seat.attempts)
        return seat_cost + sum(a.cost_microusd for a in self.local_attempts)

    def _all_seats(self) -> list:
        """Each seat once: after the add-two step the first three seats are in both lists."""
        seen, out = set(), []
        for seat in self.seats + self.first_seats:
            if id(seat) not in seen:
                seen.add(id(seat)); out.append(seat)
        return out

    @property
    def steering(self) -> bool:
        attempts = [a for seat in self._all_seats() for a in seat.attempts] + list(self.local_attempts)
        return any(a.steering for a in attempts)

    def to_dict(self, include_private: bool = False) -> dict[str, Any]:
        """The record for the evidence file.

        For an item that is not public the record keeps marks, costs and hashes but
        not the prompt text, the raw replies or the reasons, unless include_private
        is set (used only for the reply to the validator, which already holds the data).
        """
        redact = (not self.public) and not include_private
        prompt: dict[str, Any] | None = None
        if self.prompt is not None:
            prompt = self.prompt.to_dict()
            if redact:
                prompt["user"] = None
        record: dict[str, Any] = {
            "schema": RECORD_SCHEMA,
            "item_id": self.item_id,
            "status": self.status,
            "why": self.why,
            "mode": self.mode,
            "q_bp": self.q_bp,
            "drand": self.pulse.to_dict(),
            "schedule_hash": self.schedule_hash,
            "policy": self.policy.to_dict(),
            "prompt_version": PROMPT_VERSION,
            "system_sha256": SYSTEM_SHA256,
            "draw": None if self.draw is None else self.draw.to_dict(),
            "prompt": prompt,
            "seats": [seat.to_dict(redact) for seat in self.seats],
            "local": [a.to_dict(redact) for a in self.local_attempts],
            "plan": None if self.plan is None else self.plan.to_dict(),
            "first_panel": None
            if self.first_draw is None
            else {"draw": self.first_draw.to_dict(), "seats": [seat.to_dict(redact) for seat in self.first_seats]},
            "flags": {
                "public": self.public,
                "critical": self.critical,
                "steering": self.steering,
                "held_q_bp": self.held_q_bp,
                "secret_markers": list(self.secret_markers),
                "prescan": list(self.prescan_hits),
                "poster_steer": list(self.poster_hits),
                "personal_data": list(self.personal_data),
                "redacted": redact,
            },
            "cost_microusd": self.cost_microusd,
        }
        if self.market_binding is not None:
            # H2: the binding judged under is inside the record hash (absent = the record as before)
            record["market_binding"] = dict(self.market_binding)
        record["record_sha256"] = canonical_sha256(record)
        return record


class JudgeService:
    """Judges items under the schedule and the spend ledger. Holds no key."""

    def __init__(
        self,
        schedule: Schedule,
        ledger: SpendLedger,
        adapters: Mapping[str, Adapter] | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        min_remote_marks_public: int = 1,
        timeout_seconds: float = 60.0,
        gold: GoldBook | None = None,
        roa_keys_only: bool = False,
    ):
        validate_against_caps(schedule, ledger.caps)
        if not (0 <= min_remote_marks_public <= panel.SEATS):
            raise ValueError("min_remote_marks_public is 0 to 3")
        self.schedule = schedule
        self.ledger = ledger
        self._adapters = dict(adapters) if adapters is not None else default_adapters()
        self._environ = os.environ if environ is None else environ
        self._min_remote = min_remote_marks_public
        self._timeout = timeout_seconds
        self.gold = gold if gold is not None else GoldBook()
        #: v13 (review INFO3): ROA-keys-only is PROVENANCE, never a caller
        #: flag: only JudgeService.roa_keys_only_service() sets it (key folder bound to the run guard).
        if roa_keys_only:
            raise ValueError("roa_keys_only is set only by JudgeService.roa_keys_only_service (provenance), not a flag")
        self._provenance: tuple[Any, ...] | None = None

    @property
    def roa_keys_only(self) -> bool:
        return self._provenance is not None and self._provenance[0] is _ROA_PROVENANCE

    @property
    def provenance(self) -> dict[str, Any] | None:
        if not self.roa_keys_only:
            return None
        assert self._provenance is not None
        return {"key_dir": self._provenance[1], "run_id": self._provenance[2], "guard_uid": self._provenance[3],
                "models_sha256": self._provenance[4], "adapters": self._provenance[5]}

    @classmethod
    def roa_keys_only_service(cls, schedule: Schedule, ledger: SpendLedger, *, key_dir: str, base_environ: Mapping[str, str],
                              models_values: Mapping[str, str] | None = None, adapters: Mapping[str, Adapter] | None = None,
                              models_bytes: bytes | None = None, models_sha256: str | None = None,
                              http_client: Any = None, **kw: Any) -> "JudgeService":
        """v13: the ONE builder of a ROA-keys-only service. Keys come only from the ROA key folder
        key_dir (ambient credentials/addresses/models dropped; key files supply keys only), the ledger
        must be under a persisted run guard, and the key folder is BOUND to that run (a resume or a second
        service with another folder is refused). HTTP clients ignore ambient proxies (trust_env=False).

        v14: provenance also records HOW models and adapters came:
        models_bytes + models_sha256 = PINNED (verified here, bound to the run guard as 'models_sha256');
        adapters built HERE (optionally over an http_client that ignores ambient settings and follows no
        redirect) = 'trusted'; adapters passed in by the caller = 'caller' (allowed for the 615 runner,
        which builds its own; REFUSED by the market-wired gateway, gateway.verify_service).

        v15: an http_client is taken only when http_client_problems() finds
        nothing: exactly httpx.Client, no mount (so no proxy), sending through the library's own transport
        (its limits are in that function's text). The key files are opened once and checked while open
        (keyfiles._open_checked): owner, mode exactly 0600 or 0400, inside the key folder."""
        import hashlib as _hashlib
        from roa.judges.keyfiles import KEYS_DIR_ENV, environ_with_key_files, roa_keys_only_preflight
        from roa.judges.runguard import RunGuard

        guard = getattr(ledger, "guard", None)
        if not isinstance(guard, RunGuard) or not guard.state_path:
            raise ValueError("a ROA-keys-only service needs a ledger under a persisted run guard")
        if not isinstance(key_dir, str) or not key_dir.strip() or not os.path.isdir(key_dir):
            raise ValueError("key_dir is the ROA key folder (an existing directory)")
        real = os.path.realpath(key_dir)
        env = {k: v for k, v in base_environ.items() if k != KEYS_DIR_ENV}
        env[KEYS_DIR_ENV] = real
        problems = roa_keys_only_preflight(schedule, env)
        if problems:
            raise ValueError("ROA-keys-only preflight failed (names only): " + ", ".join(problems))
        guard.bind_pin("key_dir", real)
        pinned = None
        if models_bytes is not None or models_sha256 is not None:
            from roa.judges.keyfiles import parse_models

            if models_values is not None:
                raise ValueError("give the models as pinned bytes OR as values, not both")
            if not isinstance(models_bytes, bytes) or not isinstance(models_sha256, str) \
                    or _hashlib.sha256(models_bytes).hexdigest() != models_sha256.strip().lower():
                raise ValueError("the models bytes do not match their reviewed sha256 pin")
            pinned = models_sha256.strip().lower()
            guard.bind_pin("models_sha256", pinned)
            models_values = parse_models(models_bytes)
        environ = environ_with_key_files(schedule, env, roa_keys_only=True, models_values=models_values)
        if adapters is not None and http_client is not None:
            raise ValueError("give adapters OR an http_client, not both")
        if adapters is None:
            if http_client is not None and (getattr(http_client, "trust_env", True) is not False
                                            or getattr(http_client, "follow_redirects", True) is not False):
                raise ValueError("the http_client must ignore ambient settings (trust_env=False) and follow no redirect")
            if http_client is not None:
                # v15: the client itself and its transport, not two flags only
                client_problems = http_client_problems(http_client)
                if client_problems:
                    raise ValueError("the http_client must be a plain httpx.Client over the library's own transport "
                                     "(names only): " + ", ".join(client_problems))
            adapters = default_adapters(http_client, trust_env=False)
            origin = "trusted"
        else:
            origin = "caller"
        service = cls(schedule, ledger, adapters, environ=environ, **kw)
        service._provenance = (_ROA_PROVENANCE, real, guard.run_key, guard.guard_uid, pinned, origin)
        return service

    # -- public -------------------------------------------------------------

    def judge(self, item: JudgeItem, pulse: DrandPulse, *, exclude: Iterable[str] = ()) -> ItemResult:
        if item.lane not in (None, LANE_ENTRANT):
            raise ValueError("lane is None or 'entrant'")
        token = _CURRENT_LANE.set(item.lane)
        try:
            result = self._two_families_or_wait(self._judge(item, pulse, exclude=exclude))
            # (v10 L3): a non-public item keeps mode 'restricted' on EVERY path,
            # also when it waits (queued) or is held after the panel.
            # v14 (review notes): ONE documented exception: a
            # secret-marker refusal keeps mode 'refused' (status 'refused', 0 outside calls, record redacted).
            # This is the tested JG-G2 rule (test_judges_no_single_family::
            # test_refused_secret_items_are_labelled_refused...): public and non-public alike.
            if not result.public and result.mode in (None, MODE_PANEL):
                result.mode = MODE_RESTRICTED
            if result.market_binding is not None:
                # H2: the judging is complete: its record (with the binding it was judged under) is fixed now;
                # the panel answers are signed only on this finalized record (market_verdict.check_panel_result)
                result.finalize_judging(_SERVICE_FINALIZATION)
            return result
        finally:
            _CURRENT_LANE.reset(token)

    def _judge(self, item: JudgeItem, pulse: DrandPulse, *, exclude: Iterable[str] = ()) -> ItemResult:
        if not isinstance(item.item_id, str) or not (1 <= len(item.item_id.encode("utf-8")) <= panel.MAX_ITEM_ID_BYTES):
            raise ValueError("the item id must be a text of 1 to 200 bytes")
        seed = seed_from_pulse(pulse)
        # JG-G8: big jobs, disputes, appeals and critical items may spend the day reserve.
        reserve_ok = bool(item.critical or item.dispute or item.appeal) or (
            item.value_usd_micro is not None and item.value_usd_micro >= panel.MICRO_BELOW_USD_MICRO
        )
        policy = self.ledger.policy(reserve_ok=reserve_ok)
        markers = find_secret_markers(item.task_text, item.rubric_text, item.delivery_text)
        public = bool(item.public) and not markers
        # JG-G10: benched families are left out by the service itself, not only by the caller.
        exclude = tuple(exclude) + self.gold.benched()
        result = ItemResult(
            item_id=item.item_id,
            status=STATUS_QUEUED,
            why="",
            mode=None,
            q_bp=None,
            pulse=pulse,
            schedule_hash=self.schedule.schedule_hash(self._environ),
            policy=policy,
            public=public,
            critical=bool(item.critical),
            secret_markers=markers,
            lane=item.lane,
            reserve_ok=reserve_ok,
            prescan_hits=scan_instructions(item.delivery_text),
            poster_hits=scan_instructions(item.task_text + "\n" + item.rubric_text),
            personal_data=find_personal_data(item.task_text, item.rubric_text, item.delivery_text),
            market_binding=None if getattr(item, "market_binding", None) is None else dict(item.market_binding),
        )
        # JG-G11 (J05-PULSE): one drand round per item (the posted one when known).
        if item.drand_round is not None and int(pulse.round) != int(item.drand_round):
            result.status, result.why = STATUS_REFUSED, "drand-round-is-not-the-posted-round"
            return result
        if not self.ledger.bind_round(item.item_id, int(pulse.round)):
            result.status, result.why = STATUS_REFUSED, "item-already-bound-to-another-drand-round"
            return result
        # JG-G3 (J26-PII, doc 26 s4 rule 1): personal data is refused before any call.
        if result.personal_data:
            result.status, result.why = STATUS_REFUSED, "personal-data: " + ",".join(result.personal_data)
            return result
        try:
            prompt = build_prompt(
                item.task_text, item.rubric_text, item.delivery_text, seed=seed, item_id=item.item_id, limits=self.schedule.limits
            )
        except (PromptError, panel.PanelError) as exc:
            result.status, result.why = STATUS_REFUSED, str(exc)
            return result
        result.prompt = prompt

        if markers and item.public:
            # JG-G2 (J07-ROUTE): a secret shape in a public item never goes outside AND never buys a
            # one-judge route: the item is refused (doc 26 s4 rule 1), the poster/supplier re-submits clean.
            result.mode = MODE_REFUSED
            result.status, result.why = STATUS_REFUSED, "secret-markers-in-public-item: refused, not judged"
            return result
        if not public and markers:
            # declared non-public AND holds a secret shape: refused like a public one. The secret never
            # leaves the machine and the item is never judged by one model; the poster re-submits clean.
            result.mode = MODE_REFUSED
            result.status, result.why = STATUS_REFUSED, (
                "secret-markers-in-non-public-item: refused, not judged; remove the secret-like text ("
                + ",".join(markers) + ") and re-submit"
            )
            return result
        # JG-G4 (J16-RESTRICTED, no-single-judge rule): a non-public item (no secret shape, no personal
        # data: both refused above) takes EXACTLY the same route as a public one: same seat count, tiers,
        # draw, scoring, holds, disputes, appeals and budget modes, on the network's own keys. The local
        # model is asked as an extra check only (_local_check: a spread above 25 points holds the item).
        # The record of a non-public item is redacted (ItemResult.to_dict).
        if item.value_usd_micro is not None or item.dispute or item.appeal or item.lane == LANE_ENTRANT:
            # v13: an Entrant-lane item always takes the sized route (two tier-A)
            return self._sized(result, prompt, seed, tuple(exclude), item, policy)
        if policy.mode == MODE_CRITICAL_ONLY:
            if item.critical:
                # no lone local mark: at the cap no paid seat can be booked, so the item waits
                result.why = f"{policy.reason}: critical item waits for paid seats (never judged by one model)"
                return result
            result.why = policy.reason
            return result
        if policy.mode == MODE_HALF and not item.critical and not panel.sampled_half(item.item_id, seed):
            result.why = "not-in-sampled-half"
            return result
        if policy.mode not in (MODE_ALL, MODE_HALF):
            result.status, result.why = STATUS_REFUSED, "unknown-policy"
            return result
        return self._steering_gate(self._panel(result, prompt, seed, tuple(exclude)), prompt, seed, tuple(exclude))

    def _local_check(self, result: ItemResult, prompt: JudgePrompt) -> ItemResult:
        """JG-G4: for a non-public item the local model is an EXTRA check beside the full outside panel,
        never a judge on its own. Its mark never sets q; a spread above 25 points from the panel's q
        holds the item for review. v12: since v10 the local model never holds a seat on the standard
        panels (a seat marked 'local' exists only in old records, whose mark is reused; v4: the Entrant
        lane panel is "the local judge and two tier-A judges" - the local judge holds one seat there).
        Local model unavailable: the panel's result stands, noted in why."""
        if result.public or result.status != STATUS_JUDGED or result.q_bp is None:
            return result
        result.mode = MODE_RESTRICTED
        filled = [s.mark_bp for s in result.seats if s.source == "local" and s.mark_bp is not None]
        local_mark = filled[0] if filled else self._ask_local(result.item_id, prompt, result.local_attempts, lane=result.lane)
        if local_mark is None:
            result.why = f"{result.why}; local-check-unavailable"
            return result
        if abs(int(local_mark) - int(result.q_bp)) > panel.SPREAD_REPANEL_BP:
            return self._hold(result, "local check: more than 25 points from the panel")
        result.why = f"{result.why}; local-check-agrees"
        return result

    def status(self) -> dict[str, Any]:
        """Readiness of every family (names of what is missing, never values) and the spend report."""
        families = []
        for family in sorted(self.schedule.families, key=lambda f: f.family_id):
            state = readiness(family, self._environ)
            families.append({"family_id": family.family_id, "enabled": family.enabled, "ready": state.ready, "missing": list(state.missing)})
        return {
            "schedule_hash": self.schedule.schedule_hash(self._environ),
            "draw_pool": [f.family_id for f in self.schedule.draw_pool()],
            "families": families,
            "gold_alert": self.gold.pool_alert([f.family_id for f in self.schedule.draw_pool()]),
            "spend": self.ledger.report(),
        }

    # -- steps --------------------------------------------------------------

    def _sized(
        self, result: ItemResult, prompt: JudgePrompt, seed: bytes, exclude: tuple[str, ...], item: JudgeItem, policy: PolicyState
    ) -> ItemResult:
        """v3.1: a job's panel follows its size (doc 09 section 7.3)."""
        cap_used = {MODE_ALL: 0, MODE_HALF: panel.CAP_CHEAP_MICRO_BP, MODE_CRITICAL_ONLY: panel.CAP_STOP_BP}.get(policy.mode)
        if cap_used is None:
            result.status, result.why = STATUS_REFUSED, "unknown-policy"
            return result
        try:
            plan = panel.panel_plan(item.value_usd_micro or 0, dispute=bool(item.dispute), appeal=bool(item.appeal), cap_used_bp=cap_used,
                                    lane=item.lane)
        except panel.PanelError as exc:
            result.status, result.why = STATUS_REFUSED, str(exc)
            return result
        result.plan = plan
        if not plan.judged:
            result.why = policy.reason or plan.why
            return result
        if policy.mode == MODE_CRITICAL_ONLY and (item.dispute or item.appeal):
            # JG-G7 (J12-CAP, CN-JG8): a dispute/appeal is never decided by one model; it waits for budget.
            result.why = f"{policy.reason}: dispute/appeal waits for a 5 tier-S panel"
            return result
        if policy.mode == MODE_CRITICAL_ONLY:
            # at the cap no paid call can be booked: the job waits, never a lone local mark
            result.why = f"{policy.reason}: job waits for paid seats (never judged by one model)"
            return result
        self._panel(result, prompt, seed, exclude, tiers=plan.tiers, local_seat=plan.local_seat)
        marks = [s.mark_bp for s in result.seats]
        if result.status == STATUS_JUDGED and panel.needs_repanel(marks):  # type: ignore[arg-type]
            self._add_two(result, prompt, seed, exclude, f"{result.item_id}/repanel")
            if result.status == STATUS_JUDGED:
                result.why = "spread-above-25: two tier-S added; median-of-five"
        return self._steering_gate(result, prompt, seed, exclude)

    def _steering_gate(
        self,
        result: ItemResult,
        prompt: JudgePrompt | None = None,
        seed: bytes | None = None,
        exclude: tuple[str, ...] = (),
    ) -> ItemResult:
        """Judge-fix 2026-11-14 (I-J1). A steering flag never lets a mark through unchecked,
        and one jumpy judge cannot block honest work on its own:
        - local-model-only item: any flag holds it;
        - two or more flagged seats: held for review (judge-steering offence path);
        - exactly one flagged seat on a first panel: a fresh five tier-S re-panel decides,
          held again if two or more of the five flag it.
        A held item keeps its median aside in held_q_bp and pays nothing."""
        if result.status != STATUS_JUDGED:
            return result
        # JG-G5 (J01-SCAN): a deterministic hit in the delivery holds the item whatever the judges said.
        if result.prescan_hits:
            return self._hold(result, "pre-scan: instruction-like text in the delivery (" + ",".join(result.prescan_hits) + ")")
        if prompt is not None:
            # JG-G4: non-public item -> the local model's extra check (holds on a spread above 25 points)
            result = self._local_check(result, prompt)
            if result.status != STATUS_JUDGED:
                return result
        flagged = sum(1 for s in result.seats if any(a.steering for a in s.attempts))
        local_flag = any(a.steering for a in result.local_attempts)
        if result.poster_hits and (flagged or local_flag):
            # J14-POSTER-STEER: the task/rubric (poster) holds instruction-like text AND judges flagged
            # steering. The poster is recorded (flags.poster_steer + why, poster offence path) but the
            # item is still HELD: a poster who is also the supplier must not cancel a steering hold.
            return self._hold(result, "steering flags with instruction-like text in the task/rubric; poster recorded ("
                              + ",".join(result.poster_hits) + ")")
        if local_flag:
            flagged += 1
        if flagged == 0:
            return result
        if flagged >= 2:
            return self._hold(result, f"{flagged} seats flagged steering")
        if len(result.seats) == 2:
            # v13: a two-seat Entrant panel is never grown; one flag holds it for review
            return self._hold(result, "one flag on a two-seat Entrant panel")
        if prompt is None or seed is None or result.first_draw is not None or len(result.seats) >= 5:
            # a five-seat panel (large job, dispute, appeal, or after a re-panel) is never grown again
            if len(result.seats) >= 5:
                result.why = f"{result.why}; one of five flagged steering (kept)"
                return result
            return self._hold(result, "one flag and no re-panel possible")
        self._add_two(result, prompt, seed, exclude, f"{result.item_id}/steering-repanel")
        if result.status != STATUS_JUDGED:
            result.why = f"steering-flagged: re-panel could not finish ({result.why})"
            return self._keep_restricted(result)
        # v9: the local model's steering flag still counts after the re-panel
        again = sum(1 for s in result.seats if any(a.steering for a in s.attempts)) + int(local_flag)
        if again >= 2:
            # v10: a held non-public re-panel keeps mode restricted
            return self._keep_restricted(self._hold(result, f"re-panel: {again} of five flagged steering"))
        result.why = f"one-steering-flag: two tier-S added, {again} of five flagged; median-of-five"
        # v9 (review INFO-1): a non-public item's local mark is compared again with the
        # FINAL (five-seat) median; no new local call is made.
        return self._local_recheck(result)

    @staticmethod
    def _keep_restricted(result: ItemResult) -> ItemResult:
        if not result.public:
            result.mode = MODE_RESTRICTED
        return result

    @staticmethod
    def _last_local_mark(result: ItemResult) -> int | None:
        marks = [a.mark_bp for a in result.local_attempts if a.outcome == "ok" and a.mark_bp is not None]
        return int(marks[-1]) if marks else None

    def _local_recheck(self, result: ItemResult) -> ItemResult:
        if result.public or result.status != STATUS_JUDGED or result.q_bp is None:
            return result
        result.mode = MODE_RESTRICTED
        local_mark = self._last_local_mark(result)
        if local_mark is None:
            result.why = f"{result.why}; local-check-unavailable"
            return result
        if abs(local_mark - int(result.q_bp)) > panel.SPREAD_REPANEL_BP:
            return self._hold(result, "local check: more than 25 points from the panel after the re-panel")
        result.why = f"{result.why}; local-check-agrees"
        return result

    @staticmethod
    def _families(result: ItemResult) -> set[str]:
        """Distinct families behind the marks that set q (the local model counted as 'local')."""
        fams: set[str] = set()
        for s in result.seats:
            if s.mark_bp is not None:
                fams.add("local" if s.source == "local" else s.family_id)
        return fams

    def _two_families_or_wait(self, result: ItemResult) -> ItemResult:
        """Last guard: no item is ever judged by one model family. A judged result with fewer than
        two distinct families goes back to waiting (its mark kept aside in held_q_bp)."""
        if result.status == STATUS_JUDGED and len(self._families(result)) < 2:
            result.held_q_bp = result.q_bp
            result.q_bp, result.status = None, STATUS_QUEUED
            result.why = f"one-family-only: item waits, never judged by one model ({result.why})"
        return result

    @staticmethod
    def _hold(result: ItemResult, detail: str) -> ItemResult:
        result.held_q_bp = result.q_bp
        result.q_bp, result.status = None, STATUS_QUEUED
        result.why = f"steering-flagged: held for review ({detail}; {result.why})"
        return result

    def _panel(
        self,
        result: ItemResult,
        prompt: JudgePrompt,
        seed: bytes,
        exclude: tuple[str, ...],
        *,
        tiers: tuple[str, ...] | None = None,
        draw_id: str | None = None,
        local_seat: bool = False,
    ) -> ItemResult:
        result.mode = MODE_PANEL
        pool = [f.family_id for f in self.schedule.draw_pool()]
        seats = self.schedule.seats_per_item if tiers is None else len(tiers)
        try:
            draw = panel.draw_panel(
                draw_id or result.item_id, seed, pool, tier_s_share_bp=self.schedule.tier_s_share_bp, exclude=exclude, seats=seats, tiers=tiers
            )
        except panel.PanelError:
            result.why = "fewer-than-three-families" if seats == 3 else f"fewer-than-{seats}-families"
            return result
        result.draw = draw
        for seat in draw.seats:
            family = self.schedule.get(seat.family_id)
            seat_result = SeatResult(index=seat.index, family_id=seat.family_id,
                                     tier=seat.tier if seat.tier in family.tiers else family.tier_for(seat.tier).tier)
            mark = self._ask(result.item_id, prompt, family, seat.tier, seat_result.attempts, paid=True, lane=result.lane,
                             reserve_ok=result.reserve_ok)
            if mark is not None:
                seat_result.mark_bp, seat_result.source = mark, "drawn"
            result.seats.append(seat_result)
        if local_seat:
            # v4 (spec 09 S4): "the cheapest panel (the local judge and two tier-A judges)".
            # The local judge holds one seat beside the two drawn outside tier-A seats.
            local = self.schedule.local()
            if local is None:
                result.why = "no-local-judge-in-schedule"
                return result
            # The local family's seat: its own tier (the schedule's local family is labelled S;
            # spec 09 s7.1 calls the local model tier A - the seat uses the family's own tier).
            seat_tier = "A" if "A" in local.tiers else sorted(local.tiers)[0]
            seat_result = SeatResult(index=len(result.seats), family_id=local.family_id, tier=seat_tier)
            mark = self._ask(result.item_id, prompt, local, seat_result.tier, seat_result.attempts, paid=False, lane=result.lane)
            if mark is not None:
                seat_result.mark_bp, seat_result.source = mark, "local"
            result.seats.append(seat_result)
        vacant = [s for s in result.seats if s.mark_bp is None]
        answered = len(result.seats) - len(vacant)
        if vacant:
            if answered < max(1, self._min_remote):
                result.why = "no-outside-judge-answered"
                return result
            # v10 (owner rule, H1 all seats): every vacant OUTSIDE seat waits for a real
            # outside judge. (v4: the local judge holds the Entrant-panel seat only, never fills an
            # outside vacancy.)
            kind = "public" if result.public else "non-public"
            result.why = (f"{kind}: {len(vacant)}-seats-vacant: waits for an outside judge "
                          "(a vacant seat is never filled by the local judge)")
            return result
        result.q_bp = panel.median_bp([s.mark_bp for s in result.seats])  # type: ignore[misc]
        result.status, result.why = STATUS_JUDGED, {2: "median-of-two", 3: "median-of-three"}.get(len(result.seats), "median-of-five")
        return result

    def _add_two(self, result: ItemResult, prompt: JudgePrompt, seed: bytes, exclude: tuple[str, ...], draw_id: str) -> ItemResult:
        """keep the first three marks and add two tier-S judges
        from two further families (same public seed); the median of all five stands."""
        first = tuple(s.family_id for s in result.seats)
        result.first_draw, result.first_seats = result.draw, list(result.seats)
        result.q_bp, result.status = None, STATUS_QUEUED
        return self._panel(result, prompt, seed, tuple(exclude) + first, tiers=("S", "S"), draw_id=draw_id)

    def _ask_local(self, item_id: str, prompt: JudgePrompt, attempts: list[Attempt], *, lane: str | None = None) -> int | None:
        local = self.schedule.local()
        if local is None:
            attempts.append(Attempt(family_id="local", tier="S", outcome="not_ready", error_code="no-local-family-in-schedule"))
            return None
        return self._ask(item_id, prompt, local, "S", attempts, paid=False, lane=lane)

    def _ask(self, item_id: str, prompt: JudgePrompt, family: Family, tier: str, attempts: list[Attempt], *, paid: bool,
             lane: str | None = None, reserve_ok: bool = False) -> int | None:
        """Call one judge: the call and at most one retry. Returns the mark or None."""
        try:
            # v14: a paid seat gets EXACTLY its drawn tier (no substitution); a family without it leaves the seat
            # vacant (the item waits), never served by another tier
            spec = family.tier_for(tier, strict=paid and not family.is_local)
        except KeyError:
            attempts.append(Attempt(family_id=family.family_id, tier=tier, outcome="not_ready", error_code=f"no-tier:{tier}"))
            return None
        limits = self.schedule.limits
        environ: Mapping[str, str] = self._environ
        model = (environ.get(spec.model_env) or "").strip() or None
        adapter = self._adapters.get(family.adapter)
        repair_note = ""
        tries = 0
        fell_back = False
        while tries < 2:
            tries += 1
            state = readiness(family, environ, spec.tier)
            if not state.ready or adapter is None:
                missing = ",".join(state.missing) if not state.ready else f"no-adapter:{family.adapter}"
                attempts.append(Attempt(family_id=family.family_id, tier=spec.tier, outcome="not_ready", model=model, error_code=missing))
                return None
            # v10: the worst case covers the request actually sent (repair note included)
            sent_bytes = prompt.prompt_bytes + len(repair_note.encode("utf-8"))
            worst = worst_case_microusd(spec, sent_bytes, limits.max_out_tokens) if paid else 0
            try:
                call_id = self.ledger.reserve(
                    item_id=item_id,
                    family_id=family.family_id,
                    tier=spec.tier,
                    paid=paid,
                    worst_microusd=worst,
                    est_in_tokens=limits.estimate_tokens(sent_bytes),
                    max_out_tokens=limits.max_out_tokens,
                    # the lane is passed explicitly (a thread pool does not inherit
                    # a ContextVar); the context value is only a fallback for old direct callers
                    lane=lane if lane is not None else _CURRENT_LANE.get(),
                    reserve_ok=reserve_ok,
                )
            except CapExceeded as exc:
                attempts.append(Attempt(family_id=family.family_id, tier=spec.tier, outcome="cap", model=model, error_code=exc.kind))
                return None
            recheck = getattr(self.ledger, "recheck", None) if paid else None
            call = JudgeCall(system=prompt.system, user=prompt.user + repair_note, max_out_tokens=limits.max_out_tokens,
                             timeout_seconds=self._timeout,
                             gate=None if recheck is None else (lambda cid=call_id: recheck(cid)))
            gate = getattr(self.ledger, "start", None) if paid else None
            if gate is not None:
                # v13: the dispatch gate. No admitted request starts after the
                # run guard's latch (the reservation is released, costs nothing).
                # v14: the latch is a run STOP: RunAborted propagates (never a vacant seat).
                gate(call_id)
            try:
                reply = adapter.call(family, spec, call, environ)
            except RunAborted:
                # v14: refused by the latch re-check right before the send (JudgeCall.gate): nothing left
                self.ledger.release(call_id, "refused at send: the run guard latched")
                raise
            except ProviderError as exc:
                fallback = model_fallback(family, model, exc)
                # v11: the fallback model needs its OWN signed price row and
                # is reserved and settled at its own rates; without one the seat stays vacant (waits)
                fb_spec = family.price_for_model(spec, fallback) if fallback is not None else None
                first_cost = 0
                if fallback is not None and not fell_back:
                    # v14: the refused first call is free ONLY when the provider documents 400/404 as not
                    # billed (adapters.DOCUMENTED_FREE_4XX); otherwise it is booked at its worst case
                    if exc.billed_unknown:
                        first_cost = self.ledger.settle(call_id, actual_microusd=None, in_tokens=None, out_tokens=None,
                                                        outcome="provider_error").booked_microusd
                    else:
                        self.ledger.release(call_id, exc.code)
                if fallback is not None and fb_spec is None and not fell_back:
                    attempts.append(Attempt(family_id=family.family_id, tier=spec.tier, outcome="provider_error", model=model,
                                            call_id=call_id, error_code=f"model-fallback-unpriced:{fallback}",
                                            http_status=exc.status, cost_microusd=first_cost))
                    self.ledger.log_event("model-fallback-refused", f"{family.family_id}/{spec.tier}: {fallback} has no signed price row")
                    return None
                if fallback is not None and not fell_back:
                    # v10 (owner rule 6): glm-5.4 not offered on the direct z.ai route -> glm-5.3 on the SAME
                    # direct route, explicit and logged (attempt record, ledger event, log line); never silent.
                    note = f"model-fallback:{model}->{fallback}"
                    attempts.append(Attempt(family_id=family.family_id, tier=spec.tier, outcome="provider_error", model=model,
                                            call_id=call_id, error_code=note, http_status=exc.status, cost_microusd=first_cost))
                    self.ledger.log_event("model-fallback", f"{family.family_id}/{spec.tier}: {note} (http {exc.status})")
                    _LOG.warning("judge model fallback %s/%s: %s", family.family_id, spec.tier, note)
                    environ = {**environ, spec.model_env: fallback}
                    model, fell_back, spec = fallback, True, fb_spec
                    tries -= 1
                    continue
                if exc.billed_unknown:
                    booked = self.ledger.settle(call_id, actual_microusd=None, in_tokens=None, out_tokens=None, outcome="provider_error").booked_microusd
                else:
                    self.ledger.release(call_id, exc.code)
                    booked = 0
                attempts.append(
                    Attempt(
                        family_id=family.family_id,
                        tier=spec.tier,
                        outcome="provider_error",
                        model=model,
                        call_id=call_id,
                        error_code=exc.code,
                        http_status=exc.status,
                        cost_microusd=booked,
                    )
                )
                continue
            actual: int | None = None
            if paid and reply.in_tokens is not None and reply.out_tokens is not None:
                assert spec.price_in is not None and spec.price_out is not None
                actual = cost_with_cache_microusd(spec, reply.in_tokens, reply.out_tokens, reply.cached_in_tokens)
            parsed = None
            error_code = None
            try:
                parsed = parse_reply(reply.text)
            except ReplyError as exc:
                error_code = exc.code
                repair_note = REPAIR_NOTE.format(code=exc.code)
            settled = self.ledger.settle(
                call_id,
                actual_microusd=actual if paid else 0,
                in_tokens=reply.in_tokens,
                out_tokens=reply.out_tokens,
                outcome="ok" if parsed is not None else "bad_reply",
            )
            attempts.append(
                Attempt(
                    family_id=family.family_id,
                    tier=spec.tier,
                    outcome="ok" if parsed is not None else "bad_reply",
                    model=reply.model_reported or model,
                    call_id=call_id,
                    error_code=error_code,
                    http_status=reply.http_status,
                    in_tokens=reply.in_tokens,
                    out_tokens=reply.out_tokens,
                    cost_microusd=settled.booked_microusd,
                    raw_text=reply.text,
                    mark_bp=None if parsed is None else parsed.mark_bp,
                    reason=None if parsed is None else parsed.reason,
                    steering=False if parsed is None else parsed.steering,
                )
            )
            if parsed is not None:
                return parsed.mark_bp
            if settled.family_paused:
                return None
        return None
