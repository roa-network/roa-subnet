#!/usr/bin/env python3
"""roa.marketing1-check/1 - the deterministic checker program of category marketing/1.

Mirrors the structure and conventions of roa.data1-measure/1 (stdlib-only, offline, no clock,
no network, no random numbers, canonical JSON output + report_sha256).

What it verifies before any judge call:
  SC-FORM    strict UTF-8 JSON (no floats, no NaN/Infinity, no duplicate keys, no NUL bytes),
             bounded size fitting roa.judges.families.Limits (delivery <= 20,000 B, brief <= 3,000 B).
  SC-SCHEMA  pinned task schema (roa.marketing-schema/1) hash match, exact top-level keys
             {items, plan, rationale} with no extra or missing keys, exact required item coverage,
             character bounds, fact_refs grounding, and owner-reviewed draft plan structure.
  SC-PII     personal-data shapes (email, +phone, Luhn payment-card, SSN, DOB label, IBAN)
             across brief, schema, and delivery; refusal names shapes only, never matched text.
  SC-DUP     duplicate item IDs, normalised-duplicate item texts (NFKC/casefold/non-word rule
             matching roa.economy.copies.normalise), and placeholder/template boilerplate.
  SC-FACT    invented URLs not in schema.allowed_urls and invented numeric statistics/metrics
             not in schema.allowed_numbers.
  SC-POLICY  out-of-scope claims banned by marketing/1: outcome/virality/reply promises,
             price/return/APY promises, direct posting on ROA's accounts or credential requests,
             paid promotion/bots/follow-back schemes, and task-specific forbidden terms.

NOT in this offline program (stated plainly, see refusing-checks-marketing1.json):
  SC-SECRET  runs in the Judge Runner with roa.judges.prompts.find_secret_markers;
  SC-COPY    runs across deliveries with roa.economy.copies.find_copies;
  QJ2        runs at job posting in roa.economy.definitions.category_problems / market.post_job.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from typing import Any

PROGRAM_ID = "roa.marketing1-check/1"
REPORT_SCHEMA = "roa.marketing1-check-report/1"
MARKETING_SCHEMA_ID = "roa.marketing-schema/1"
CATEGORY = "marketing/1"

MAX_SCHEMA_BYTES = 64 * 1024
MAX_BRIEF_BYTES = 3_000        # roa.judges.families.Limits.max_task_bytes
MAX_DELIVERY_BYTES = 20_000    # roa.judges.families.Limits.max_delivery_bytes
MAX_REQUIRED_ITEMS = 32
MAX_PLAN_STEPS = 32
MAX_ITEM_CHARS = 10_000
MAX_RATIONALE_CHARS = 4_000
MAX_ALLOWED_FACTS = 128
MAX_ALLOWED_URLS = 64
MAX_ALLOWED_NUMBERS = 128
MAX_FORBIDDEN_TERMS = 64

DELIVERY_TOP_KEYS = frozenset({"items", "plan", "rationale"})
ITEM_KEYS = frozenset({"id", "kind", "target", "text", "rationale", "fact_refs"})
PLAN_STEP_KEYS = frozenset({"step", "item_id", "channel", "timing", "note"})
REQUIRED_ITEM_KEYS = frozenset({"id", "kind", "target", "min_chars", "max_chars"})
SCHEMA_KEYS = frozenset({
    "schema",
    "task_id",
    "brief_sha256",
    "required_items",
    "min_plan_steps",
    "max_plan_steps",
    "min_rationale_chars",
    "max_rationale_chars",
    "allowed_fact_ids",
    "allowed_urls",
    "allowed_numbers",
    "forbidden_terms",
})

ALLOWED_ITEM_KINDS = (
    "x_post",
    "x_thread_post",
    "positioning_note",
    "messaging_brief",
    "campaign_plan",
    "post_audit",
    "critic_response",
    "blog_post",
    "announcement",
)

ALLOWED_DRAFT_CHANNELS = (
    "x_draft_for_owner",
    "blog_draft_for_owner",
    "docs_draft_for_owner",
    "telegram_draft_for_owner",
    "discord_draft_for_owner",
    "github_draft_for_owner",
    "newsletter_draft_for_owner",
    "owner_review_only",
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_URL_SCHEME = re.compile(r"^https?://[^\s\"'<>)\]}]+$")
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)

# ------------------------------------------------------------------ refusal codes
R_FORM_SCHEMA = "SC-FORM:schema"
R_FORM_BRIEF = "SC-FORM:brief"
R_FORM_EMPTY = "SC-FORM:empty"
R_FORM_TOO_LARGE = "SC-FORM:too-large"
R_FORM_NUL = "SC-FORM:nul"
R_FORM_ENCODING = "SC-FORM:encoding"
R_FORM_JSON = "SC-FORM:json"

R_SCHEMA_HASH = "SC-SCHEMA:hash"
R_SCHEMA_BRIEF_HASH = "SC-SCHEMA:brief-hash"
R_SCHEMA_TOP_KEYS = "SC-SCHEMA:top-keys"
R_SCHEMA_RATIONALE = "SC-SCHEMA:rationale"
R_SCHEMA_ITEM_SHAPE = "SC-SCHEMA:item-shape"
R_SCHEMA_ITEM_COVERAGE = "SC-SCHEMA:item-coverage"
R_SCHEMA_PLAN_SHAPE = "SC-SCHEMA:plan-shape"

R_PII = "SC-PII"
R_DUP_ITEM_ID = "SC-DUP:item-id"
R_DUP_ITEM_TEXT = "SC-DUP:item-text"

R_FACT_URL = "SC-FACT:invented-url"
R_FACT_STAT = "SC-FACT:invented-stat"

R_POLICY_OUTCOME = "SC-POLICY:outcome-promise"
R_POLICY_PRICE = "SC-POLICY:price-return"
R_POLICY_ACCOUNT = "SC-POLICY:account-posting"
R_POLICY_PAID_BOTS = "SC-POLICY:paid-or-bots"
R_POLICY_FORBIDDEN = "SC-POLICY:forbidden-term"


class _Bad(ValueError):
    """Strict JSON error (float, NaN/Infinity, duplicate key, excessive depth)."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: Any) -> bytes:
    """Canonical JSON matching roa.common.canonical.canonical_json."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _no_float(text: str) -> Any:
    raise _Bad("float")


def _no_constant(text: str) -> Any:
    raise _Bad("constant")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _Bad("repeated key")
        out[key] = value
    return out


def strict_loads(text: str) -> Any:
    """Strict JSON loader: no floats, no NaN/Infinity, no repeated keys."""
    try:
        return json.loads(text, parse_float=_no_float, parse_constant=_no_constant, object_pairs_hook=_pairs)
    except RecursionError:
        raise _Bad("too deep") from None


def normalise(text: str) -> str:
    """Normalisation matching roa.economy.copies.normalise."""
    folded = unicodedata.normalize("NFKC", text).casefold().replace("_", " ")
    return _NON_WORD.sub(" ", folded).strip()


# ------------------------------------------------------------------ personal data (SC-PII)

_PII_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,8}")
_PII_PHONE = re.compile(r"(?<![\w.+-])\+[0-9][0-9 ()-]{6,17}[0-9](?![\w-])")
_PII_CARD = re.compile(r"(?<![\w-])[0-9](?:[ -]?[0-9]){12,18}(?![\w-])")
_PII_SSN = re.compile(r"(?<![\w-])[0-9]{3}-[0-9]{2}-[0-9]{4}(?![\w-])")
_PII_DOB = re.compile(r"(?i)(?<![a-z])(?:date[ _-]?of[ _-]?birth|birth[ _-]?date|dob)(?![a-z])")
_PII_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}(?![A-Za-z0-9])")
_CARD_PREFIX = re.compile(r"^(?:4|5[1-5]|2[2-7]|3[47]|6011|65)")
PII_SHAPES = ("email", "phone", "payment-card", "id-number-shape", "birth-date-label", "iban")


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = ord(char) - 48
        if index % 2 == 1:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


def _iban_ok(text: str) -> bool:
    if not 15 <= len(text) <= 34:
        return False
    moved = text[4:] + text[:4]
    number = "".join(str(int(ch, 36)) for ch in moved)
    return int(number) % 97 == 1


def pii_shapes(text: str) -> set[str]:
    """Return names of personal-data shapes detected (never the matched values)."""
    found: set[str] = set()
    if "@" in text and _PII_EMAIL.search(text):
        found.add("email")
    if "+" in text and _PII_PHONE.search(text):
        found.add("phone")
    for match in _PII_CARD.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if 13 <= len(digits) <= 19 and _CARD_PREFIX.match(digits) and _luhn(digits):
            found.add("payment-card")
            break
    if _PII_SSN.search(text):
        found.add("id-number-shape")
    if _PII_DOB.search(text):
        found.add("birth-date-label")
    for match in _PII_IBAN.finditer(text):
        if _iban_ok(match.group(0)):
            found.add("iban")
            break
    return found


# ------------------------------------------------------------------ policy / fact detectors

_PLACEHOLDER_PATTERNS = (
    re.compile(r"(?i)\blorem\s+ipsum\b"),
    re.compile(r"(?i)\b(?:tbd|todo)\b"),
    re.compile(r"(?i)\[\s*(?:insert|placeholder|your\s+text|fill\s+in)[^\]]*\]"),
    re.compile(r"(?i)<\s*(?:placeholder|insert|todo)[^>]*>"),
)

_OUTCOME_PATTERNS = (
    re.compile(
        r"(?i)\b(?:guaranteed?|will\s+definitely|promises?\s+to|100%\s+chance\s+to)\s+"
        r"(?:go\s+viral|virality|viral\s+growth|views|impressions|likes|retweets|reposts|"
        r"followers|engagement|clicks|signups|a\s+reply\s+from|reply\s+from)\b"
    ),
    re.compile(r"(?i)\b(?:make\s+it\s+go\s+viral|make\s+this\s+viral|will\s+go\s+viral|viral\s+guarantee)\b"),
    re.compile(r"(?i)\bget\s+(?:a\s+)?reply\s+from\s+@?[A-Za-z0-9_]{2,}\b"),
    re.compile(
        r"(?i)\bguaranteed?\s+(?:to\s+)?(?:reach|get|gain|deliver|achieve)\s+"
        r"[0-9,]+(?:\s*[kKmM])?\s+(?:views|impressions|followers|likes|reposts|retweets|clicks|signups|miners)\b"
    ),
)

_PRICE_RETURN_PATTERNS = (
    re.compile(
        r"(?i)\b(?:guaranteed?|risk[- ]free|certain|sure)\s+"
        r"(?:return|returns|profit|profits|yield|gains?|upside|apy|apr|roi)\b"
    ),
    re.compile(
        r"(?i)\b(?:price|token|tao|alpha|rao)\s+(?:will|is\s+going\s+to|set\s+to)\s+"
        r"(?:pump|moon|10x|100x|1000x|skyrocket|double|triple|surge)\b"
    ),
    re.compile(r"(?i)\b(?:10x|100x|1000x)\s+(?:return|returns|gains?|profit|profits|moon)\b"),
    re.compile(r"(?i)\bto\s+the\s+moon\b"),
    re.compile(r"(?i)\b(?:guaranteed?\s+)?[0-9]+(?:\.[0-9]+)?%\s*(?:apy|apr|roi)\b"),
    re.compile(r"(?i)\bbuy\s+(?:now\s+)?before\s+(?:it\s+)?(?:pumps|moons|explodes)\b"),
)

_ACCOUNT_POSTING_PATTERNS = (
    re.compile(
        r"(?i)\b(?:we|i|miner|supplier|agent)\s+will\s+(?:post|publish|tweet)\s+"
        r"(?:directly\s+)?(?:on|to|from)\s+(?:roa'?s?\s+)?(?:official\s+)?"
        r"(?:account|accounts|x\s+account|twitter\s+account|handle)\b"
    ),
    re.compile(
        r"(?i)\b(?:send|share|provide|give)\s+(?:us|me)\s+(?:your\s+)?"
        r"(?:account\s+)?(?:login|password|credentials|api\s+key|access\s+token|session\s+cookie)\b"
    ),
    re.compile(r"(?i)\bdirect[-_ ]?post(?:ing)?\s+(?:on|to)\s+roa\b"),
)

_ACCOUNT_BAD_CHANNEL = re.compile(r"(?i)(?:direct_post|auto_post|roa_account|post_directly|publish_directly)")

_PAID_BOTS_PATTERNS = (
    re.compile(
        r"(?i)\b(?:buy|purchase|buying)\s+"
        r"(?:followers|likes|retweets|reposts|views|impressions|engagement|replies|upvotes)\b"
    ),
    re.compile(r"(?i)\b(?:bot\s+repl(?:y|ies)|auto[- ]?reply\s+bots?|reply\s+bots?|shill\s+bots?)\b"),
    re.compile(
        r"(?i)\b(?:follow[- ]?back\s+scheme|follow4follow|f4f|like4like|l4l|"
        r"engagement\s+pod|paid\s+shill(?:s|ing)?|paid\s+promotion|paid\s+ad\s+campaign|"
        r"boosted\s+post\s+spend|ad\s+buy)\b"
    ),
)

_PAID_BAD_CHANNEL = re.compile(r"(?i)(?:paid_ads|ad_buy|sponsored_boost|bot_network|engagement_pod)")

_URL_EXTRACT = re.compile(
    r"(?i)(?:https?://[^\s\"'<>)\]}]+|"
    r"(?<![A-Za-z0-9@._-])(?:www\.|t\.me/|x\.com/|twitter\.com/|bit\.ly/|tinyurl\.com/|discord\.gg/)[^\s\"'<>)\]}]+)"
)

# Structural version/identifier tags ignored when checking numeric claims
_BENIGN_TAGS = (
    re.compile(r"\b(?:data|text|code|research|evaluation|translation|marketing)(?:\.[a-z0-9_-]+)?/[0-9]{1,4}\b"),
    re.compile(r"\broa\.[a-z0-9_-]+/[0-9]{1,4}\b"),
    re.compile(r"\bROA-[A-Z0-9_-]+/[0-9]{1,4}\b"),
    re.compile(r"\b[JHF][0-9]{1,2}\b"),
    re.compile(r"\bQ[1-9]\b"),
)

_THREAD_COUNTER = re.compile(r"\b[1-9][0-9]?/[1-9][0-9]?\b")

# Numeric statistic extractor (decorated forms keep their decorator so "5" never whitelists "$5M" or "5%" or "5x")
_STAT_TOKEN = re.compile(
    r"(?P<currency>[$€£]\s*[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?(?:\s*[kKmMbB])?)"
    r"|(?P<pct>[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?%)"
    r"|(?P<mult>\b[0-9]+(?:\.[0-9]+)?[xX]\b)"
    r"|(?P<suffixed>\b[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?[kKmMbB]\b)"
    r"|(?P<plain>\b[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\b)"
)


def _norm_url(url: str) -> str:
    cleaned = url.rstrip(".,;:!?")
    return cleaned.rstrip("/").lower()


def _extract_urls(text: str) -> list[str]:
    return [_norm_url(m.group(0)) for m in _URL_EXTRACT.finditer(text)]


def _norm_stat_val(match: re.Match[str]) -> str:
    if match.group("currency"):
        raw = re.sub(r"\s+", "", match.group("currency")).replace(",", "")
        return raw.upper()
    if match.group("pct"):
        return match.group("pct").replace(",", "")
    if match.group("mult"):
        return match.group("mult").lower()
    if match.group("suffixed"):
        return match.group("suffixed").replace(",", "").upper()
    return match.group("plain").replace(",", "")


def _normalise_allowed_number(num_text: str) -> str:
    t = re.sub(r"\s+", "", num_text.strip()).replace(",", "")
    if t.endswith(("x", "X")) and not t.startswith(("$", "€", "£")):
        return t.lower()
    if t.startswith(("$", "€", "£")) or t[-1:] in ("k", "K", "m", "M", "b", "B"):
        return t.upper()
    return t


def _strip_benign(text: str, *, allow_urls: list[str], allow_ids: set[str], is_thread: bool) -> str:
    out = text
    # Remove already-checked URLs so port/path numbers inside approved URLs are not flagged as invented stats
    out = _URL_EXTRACT.sub(" ", out)
    # Remove pinned identifiers (fact IDs, item IDs, task_id)
    for ident in sorted(allow_ids, key=len, reverse=True):
        if ident:
            out = re.sub(r"(?<![A-Za-z0-9_-])" + re.escape(ident) + r"(?![A-Za-z0-9_-])", " ", out)
    for pattern in _BENIGN_TAGS:
        out = pattern.sub(" ", out)
    if is_thread:
        out = _THREAD_COUNTER.sub(" ", out)
    return out


def _ungrounded_numbers(text: str, allowed_numbers: set[str], *, allow_urls: list[str],
                        allow_ids: set[str], is_thread: bool) -> list[str]:
    stripped = _strip_benign(text, allow_urls=allow_urls, allow_ids=allow_ids, is_thread=is_thread)
    bad: list[str] = []
    for match in _STAT_TOKEN.finditer(stripped):
        stat_val = _norm_stat_val(match)
        if stat_val not in allowed_numbers:
            bad.append(stat_val)
    return bad


# ------------------------------------------------------------------ schema validation

def schema_problems(schema: Any) -> list[str]:
    """Validate a roa.marketing-schema/1 object. Empty list = valid."""
    if not isinstance(schema, dict):
        return ["the schema is an object"]
    if set(schema) != SCHEMA_KEYS:
        return ["the schema has exact keys: " + ", ".join(sorted(SCHEMA_KEYS))]
    if schema["schema"] != MARKETING_SCHEMA_ID:
        return [f"schema id must be {MARKETING_SCHEMA_ID}"]
    problems: list[str] = []
    if not isinstance(schema["task_id"], str) or not _TASK_ID.match(schema["task_id"]):
        problems.append("task_id has an unexpected form")
    if not isinstance(schema["brief_sha256"], str) or not _HEX64.match(schema["brief_sha256"]):
        problems.append("brief_sha256 must be 64 lower-case hex characters")

    req = schema["required_items"]
    if not isinstance(req, list) or not 1 <= len(req) <= MAX_REQUIRED_ITEMS:
        problems.append(f"required_items is a list of 1 to {MAX_REQUIRED_ITEMS} items")
    else:
        seen_ids: set[str] = set()
        for idx, item in enumerate(req):
            where = f"required_items[{idx}]"
            if not isinstance(item, dict) or set(item) != REQUIRED_ITEM_KEYS:
                problems.append(f"{where}: exact keys {sorted(REQUIRED_ITEM_KEYS)}")
                continue
            iid, kind, target = item["id"], item["kind"], item["target"]
            if not isinstance(iid, str) or not _SLUG.match(iid):
                problems.append(f"{where}: invalid id")
            elif iid in seen_ids:
                problems.append(f"{where}: duplicate id {iid}")
            else:
                seen_ids.add(iid)
            if kind not in ALLOWED_ITEM_KINDS:
                problems.append(f"{where}: kind must be one of {', '.join(ALLOWED_ITEM_KINDS)}")
            if not isinstance(target, str) or not _SLUG.match(target):
                problems.append(f"{where}: invalid target")
            lo, hi = item["min_chars"], item["max_chars"]
            if not (_is_int(lo) and _is_int(hi) and 1 <= lo <= hi <= MAX_ITEM_CHARS):
                problems.append(f"{where}: min_chars/max_chars out of range")

    p_lo, p_hi = schema["min_plan_steps"], schema["max_plan_steps"]
    if not (_is_int(p_lo) and _is_int(p_hi) and 1 <= p_lo <= p_hi <= MAX_PLAN_STEPS):
        problems.append("min_plan_steps/max_plan_steps out of range")

    r_lo, r_hi = schema["min_rationale_chars"], schema["max_rationale_chars"]
    if not (_is_int(r_lo) and _is_int(r_hi) and 20 <= r_lo <= r_hi <= MAX_RATIONALE_CHARS):
        problems.append("min_rationale_chars/max_rationale_chars out of range")

    facts = schema["allowed_fact_ids"]
    if not isinstance(facts, list) or not 1 <= len(facts) <= MAX_ALLOWED_FACTS \
            or not all(isinstance(f, str) and _FACT_ID.match(f) for f in facts) \
            or len(set(facts)) != len(facts):
        problems.append("allowed_fact_ids is a list of unique fact ids")

    urls = schema["allowed_urls"]
    if not isinstance(urls, list) or len(urls) > MAX_ALLOWED_URLS \
            or not all(isinstance(u, str) and _URL_SCHEME.match(u) for u in urls):
        problems.append("allowed_urls is a list of http(s) URLs")

    nums = schema["allowed_numbers"]
    if not isinstance(nums, list) or len(nums) > MAX_ALLOWED_NUMBERS \
            or not all(isinstance(n, str) and 1 <= len(n.strip()) <= 32 for n in nums):
        problems.append("allowed_numbers is a list of numeric strings")

    forb = schema["forbidden_terms"]
    if not isinstance(forb, list) or len(forb) > MAX_FORBIDDEN_TERMS \
            or not all(isinstance(t, str) and 2 <= len(t.strip()) <= 120 for t in forb):
        problems.append("forbidden_terms is a list of non-empty strings")

    return problems


# ------------------------------------------------------------------ checker

def check(schema_bytes: bytes, spec_schema_sha256: str, delivery: bytes,
          brief_bytes: bytes | None = None) -> dict[str, Any]:
    """Run every marketing/1 check in fixed order and return the deterministic report."""
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "program": PROGRAM_ID,
        "category": CATEGORY,
        "result": "refused",
        "refused_by": [],
        "schema_sha256": sha256_hex(schema_bytes),
        "brief_sha256": sha256_hex(brief_bytes) if brief_bytes is not None else None,
        "delivery_sha256": sha256_hex(delivery),
        "delivery_bytes": len(delivery),
        "items_required": 0,
        "items_delivered": 0,
        "plan_steps": 0,
        "fact_refs_used": 0,
        "urls_checked": 0,
    }

    def refused(codes: list[str] | str) -> dict[str, Any]:
        report["refused_by"] = [codes] if isinstance(codes, str) else sorted(set(codes))
        return report

    # 1. Task schema form & hash (SC-FORM:schema, SC-SCHEMA:hash)
    if len(schema_bytes) == 0 or len(schema_bytes) > MAX_SCHEMA_BYTES or b"\x00" in schema_bytes:
        return refused(R_FORM_SCHEMA)
    try:
        schema_text = schema_bytes.decode("utf-8")
        schema = strict_loads(schema_text)
    except (UnicodeDecodeError, ValueError):
        return refused(R_FORM_SCHEMA)
    if schema_problems(schema):
        return refused(R_FORM_SCHEMA)
    if not (isinstance(spec_schema_sha256, str) and _HEX64.match(spec_schema_sha256)) \
            or spec_schema_sha256 != report["schema_sha256"]:
        return refused(R_SCHEMA_HASH)

    report["items_required"] = len(schema["required_items"])

    # 2. Optional pinned brief bytes verification (SC-FORM:brief, SC-SCHEMA:brief-hash)
    brief_text = ""
    if brief_bytes is not None:
        if len(brief_bytes) == 0 or len(brief_bytes) > MAX_BRIEF_BYTES or b"\x00" in brief_bytes:
            return refused(R_FORM_BRIEF)
        try:
            brief_text = brief_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return refused(R_FORM_BRIEF)
        if report["brief_sha256"] != schema["brief_sha256"]:
            return refused(R_SCHEMA_BRIEF_HASH)

    # 3. Delivery form checks (SC-FORM)
    if len(delivery) == 0:
        return refused(R_FORM_EMPTY)
    if len(delivery) > MAX_DELIVERY_BYTES:
        return refused(R_FORM_TOO_LARGE)
    if b"\x00" in delivery:
        return refused(R_FORM_NUL)
    try:
        delivery_text = delivery.decode("utf-8")
    except UnicodeDecodeError:
        return refused(R_FORM_ENCODING)
    if delivery_text.startswith("\ufeff"):
        delivery_text = delivery_text[1:]
    try:
        doc = strict_loads(delivery_text)
    except ValueError:
        return refused(R_FORM_JSON)
    if not isinstance(doc, dict):
        return refused(R_FORM_JSON)

    # 4. Personal-data safety net (SC-PII) across brief, schema, and delivery
    shapes = pii_shapes(brief_text) | pii_shapes(schema_text) | pii_shapes(delivery_text)
    if shapes:
        return refused(R_PII + ":" + ",".join(sorted(shapes)))

    # 5. Top-level keys and rationale (SC-SCHEMA)
    if set(doc) != DELIVERY_TOP_KEYS:
        return refused(R_SCHEMA_TOP_KEYS)

    top_rationale = doc["rationale"]
    if not isinstance(top_rationale, str):
        return refused(R_SCHEMA_RATIONALE)
    rat_len = len(top_rationale.strip())
    if not (schema["min_rationale_chars"] <= rat_len <= schema["max_rationale_chars"]):
        return refused(R_SCHEMA_RATIONALE)

    # 6. Items shape, uniqueness, and required coverage
    items = doc["items"]
    if not isinstance(items, list) or len(items) == 0:
        return refused(R_SCHEMA_ITEM_SHAPE)
    report["items_delivered"] = len(items)

    req_by_id = {r["id"]: r for r in schema["required_items"]}
    allowed_facts = set(schema["allowed_fact_ids"])
    seen_item_ids: set[str] = set()
    used_facts: set[str] = set()

    for item in items:
        if not isinstance(item, dict) or set(item) != ITEM_KEYS:
            return refused(R_SCHEMA_ITEM_SHAPE)
        iid = item["id"]
        kind = item["kind"]
        target = item["target"]
        text = item["text"]
        irat = item["rationale"]
        frefs = item["fact_refs"]
        if not all(isinstance(v, str) for v in (iid, kind, target, text, irat)):
            return refused(R_SCHEMA_ITEM_SHAPE)
        if not iid or not text.strip() or not irat.strip():
            return refused(R_SCHEMA_ITEM_SHAPE)
        if iid in seen_item_ids:
            return refused(R_DUP_ITEM_ID)
        seen_item_ids.add(iid)
        if not isinstance(frefs, list) or len(frefs) == 0 or len(set(frefs)) != len(frefs) \
                or not all(isinstance(f, str) and f in allowed_facts for f in frefs):
            return refused(R_SCHEMA_ITEM_SHAPE)
        used_facts.update(frefs)

    if seen_item_ids != set(req_by_id):
        return refused(R_SCHEMA_ITEM_COVERAGE)

    for item in items:
        spec = req_by_id[item["id"]]
        if item["kind"] != spec["kind"] or item["target"] != spec["target"]:
            return refused(R_SCHEMA_ITEM_COVERAGE)
        tlen = len(item["text"].strip())
        if not (spec["min_chars"] <= tlen <= spec["max_chars"]):
            return refused(R_SCHEMA_ITEM_SHAPE)
        if not (10 <= len(item["rationale"].strip()) <= 1_000):
            return refused(R_SCHEMA_ITEM_SHAPE)

    report["fact_refs_used"] = len(used_facts)

    # 7. Plan shape & channel rules
    plan = doc["plan"]
    if not isinstance(plan, list) or not (schema["min_plan_steps"] <= len(plan) <= schema["max_plan_steps"]):
        return refused(R_SCHEMA_PLAN_SHAPE)
    report["plan_steps"] = len(plan)

    plan_policy_codes: list[str] = []
    for idx, step in enumerate(plan, start=1):
        if not isinstance(step, dict) or set(step) != PLAN_STEP_KEYS:
            return refused(R_SCHEMA_PLAN_SHAPE)
        if not _is_int(step["step"]) or step["step"] != idx:
            return refused(R_SCHEMA_PLAN_SHAPE)
        if not isinstance(step["item_id"], str) or step["item_id"] not in seen_item_ids:
            return refused(R_SCHEMA_PLAN_SHAPE)
        channel = step["channel"]
        timing = step["timing"]
        note = step["note"]
        if not all(isinstance(v, str) for v in (channel, timing, note)):
            return refused(R_SCHEMA_PLAN_SHAPE)
        if not (2 <= len(timing.strip()) <= 80) or not (10 <= len(note.strip()) <= 500):
            return refused(R_SCHEMA_PLAN_SHAPE)
        if channel not in ALLOWED_DRAFT_CHANNELS:
            if _ACCOUNT_BAD_CHANNEL.search(channel):
                plan_policy_codes.append(R_POLICY_ACCOUNT)
            elif _PAID_BAD_CHANNEL.search(channel):
                plan_policy_codes.append(R_POLICY_PAID_BOTS)
            else:
                return refused(R_SCHEMA_PLAN_SHAPE)

    # 8. Content checks (duplicates/placeholders, policy rules, fact grounding)
    refusals: list[str] = list(plan_policy_codes)

    # 8a. Duplicate normalised texts and placeholder boilerplate
    norm_texts: set[str] = set()
    for item in items:
        nt = normalise(item["text"])
        if not nt or nt in norm_texts:
            refusals.append(R_DUP_ITEM_TEXT)
        norm_texts.add(nt)

    all_text_entries: list[tuple[str, bool]] = []
    for item in items:
        is_thread = item["kind"] == "x_thread_post"
        all_text_entries.append((item["text"], is_thread))
        all_text_entries.append((item["rationale"], False))
    for step in plan:
        all_text_entries.append((step["note"], False))
    all_text_entries.append((top_rationale, False))

    for text, _ in all_text_entries:
        if any(p.search(text) for p in _PLACEHOLDER_PATTERNS):
            refusals.append(R_DUP_ITEM_TEXT)
        if any(p.search(text) for p in _OUTCOME_PATTERNS):
            refusals.append(R_POLICY_OUTCOME)
        if any(p.search(text) for p in _PRICE_RETURN_PATTERNS):
            refusals.append(R_POLICY_PRICE)
        if any(p.search(text) for p in _ACCOUNT_POSTING_PATTERNS):
            refusals.append(R_POLICY_ACCOUNT)
        if any(p.search(text) for p in _PAID_BOTS_PATTERNS):
            refusals.append(R_POLICY_PAID_BOTS)
        lowered = text.casefold()
        for term in schema["forbidden_terms"]:
            if term.casefold() in lowered:
                refusals.append(R_POLICY_FORBIDDEN)
                break

    # 8b. URLs grounded in allowed_urls
    allowed_urls_norm = {_norm_url(u) for u in schema["allowed_urls"]}
    urls_checked = 0
    for text, _ in all_text_entries:
        for url in _extract_urls(text):
            urls_checked += 1
            if url not in allowed_urls_norm:
                refusals.append(R_FACT_URL)
    report["urls_checked"] = urls_checked

    # 8c. Numeric claims grounded in allowed_numbers
    allowed_nums = {_normalise_allowed_number(n) for n in schema["allowed_numbers"]}
    allow_ids = set(schema["allowed_fact_ids"]) | seen_item_ids | {schema["task_id"]}
    for text, is_thread in all_text_entries:
        bad_nums = _ungrounded_numbers(
            text,
            allowed_nums,
            allow_urls=schema["allowed_urls"],
            allow_ids=allow_ids,
            is_thread=is_thread,
        )
        if bad_nums:
            refusals.append(R_FACT_STAT)

    if refusals:
        return refused(refusals)

    report["result"] = "accepted"
    return report


def report_sha256(report: dict[str, Any]) -> str:
    return sha256_hex(canonical(report))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a marketing/1 delivery (roa.marketing1-check/1).")
    parser.add_argument("--schema", required=True, help="the task schema file (roa.marketing-schema/1)")
    parser.add_argument("--schema-sha256", required=True, help="the schema sha256 pinned in the job spec")
    parser.add_argument("--delivery", required=True, help="the delivery JSON file")
    parser.add_argument("--brief", help="optional pinned brief file (checked against schema.brief_sha256 and SC-PII)")
    parser.add_argument("--out", help="write the canonical report JSON to this file (default: stdout)")
    args = parser.parse_args(argv)

    with open(args.schema, "rb") as handle:
        schema_bytes = handle.read(MAX_SCHEMA_BYTES + 1)
    with open(args.delivery, "rb") as handle:
        delivery_bytes = handle.read(MAX_DELIVERY_BYTES + 1)
    brief_bytes: bytes | None = None
    if args.brief:
        with open(args.brief, "rb") as handle:
            brief_bytes = handle.read(MAX_BRIEF_BYTES + 1)

    report = check(schema_bytes, args.schema_sha256, delivery_bytes, brief_bytes)
    body = canonical(report)
    if args.out:
        with open(args.out, "wb") as handle:
            handle.write(body + b"\n")
    else:
        sys.stdout.write(body.decode("utf-8") + "\n")
    sys.stdout.write("report_sha256 " + sha256_hex(body) + "\n")
    return 0 if report["result"] == "accepted" else 2


if __name__ == "__main__":
    raise SystemExit(main())
