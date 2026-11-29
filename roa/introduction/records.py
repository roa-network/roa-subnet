"""The two consents of an Introduction: the introducer's card and the newcomer's acceptance."""

from __future__ import annotations

import datetime
import re
from typing import Any, Mapping

from roa.common.canonical import is_sha256_hex

from .errors import IntroError
from .params import IntroParams
from .texts import DISCLOSURE_TEXT, NO_LINK_TEXT

CARD_SCHEMA = "roa.intro-card/1"
ACCEPT_SCHEMA = "roa.intro-accept/1"
CANCEL_SCHEMA = "roa.intro-cancel/1"

__all__ = ["DISCLOSURE_TEXT", "NO_LINK_TEXT", "build_card", "build_acceptance", "build_cancel",
           "check_card", "check_acceptance", "check_cancel"]

CARD_KEYS = frozenset({
    "schema", "netuid", "network_genesis", "introducer", "introducer_coldkey", "newcomer_hotkey",
    "card_id", "created_utc", "rules_sha256", "disclosure", "introducer_no_link",
})
ACCEPT_KEYS = frozenset({
    "schema", "netuid", "network_genesis", "newcomer_hotkey", "newcomer_coldkey", "introducer",
    "card_sha256", "no_link", "accepted_utc",
})
CANCEL_KEYS = frozenset({"schema", "netuid", "network_genesis", "introducer", "card_sha256"})


def _text(name: str, value: Any, max_len: int = 128) -> None:
    if not isinstance(value, str) or not value or len(value) > max_len:
        raise IntroError("bad-schema", f"{name} must be non-empty text of at most {max_len} characters")


def _utc(name: str, value: Any) -> None:
    # ISO-8601 UTC with seconds, e.g. 2026-11-21T14:00:00Z (informational; ordering uses blocks)
    _text(name, value, 20)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise IntroError("bad-schema", f"{name} must look like 2026-11-21T14:00:00Z")
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise IntroError("bad-schema", f"{name} is not a real UTC time") from None


def _hex32(name: str, value: Any) -> None:
    if not isinstance(value, str) or len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise IntroError("bad-schema", f"{name} must be 32 lower-case hex characters")
    # 16 random bytes show about 15 distinct hex digits; fewer than 8 means a made-up id
    # (all zeros, a counter, a pattern). For a real random id the chance is below 1 in 10^7.
    if len(set(value)) < 8:
        raise IntroError("weak-card-id", f"{name} is not random")


def build_card(params: IntroParams, *, introducer: str, introducer_coldkey: str, newcomer_hotkey: str,
               card_id: str, created_utc: str) -> dict[str, Any]:
    record = {
        "schema": CARD_SCHEMA,
        "netuid": params.netuid,
        "network_genesis": params.network_genesis,
        "introducer": introducer,
        "introducer_coldkey": introducer_coldkey,
        "newcomer_hotkey": newcomer_hotkey,
        "card_id": card_id,
        "created_utc": created_utc,
        "rules_sha256": params.rules_sha256,
        "disclosure": DISCLOSURE_TEXT,
        "introducer_no_link": NO_LINK_TEXT,
    }
    check_card(record, params)
    return record


def build_acceptance(params: IntroParams, *, newcomer_hotkey: str, newcomer_coldkey: str, introducer: str,
                     card_sha256: str, accepted_utc: str) -> dict[str, Any]:
    record = {
        "schema": ACCEPT_SCHEMA,
        "netuid": params.netuid,
        "network_genesis": params.network_genesis,
        "newcomer_hotkey": newcomer_hotkey,
        "newcomer_coldkey": newcomer_coldkey,
        "introducer": introducer,
        "card_sha256": card_sha256,
        "no_link": NO_LINK_TEXT,
        "accepted_utc": accepted_utc,
    }
    check_acceptance(record, params)
    return record


def build_cancel(params: IntroParams, *, introducer: str, card_sha256: str) -> dict[str, Any]:
    record = {
        "schema": CANCEL_SCHEMA,
        "netuid": params.netuid,
        "network_genesis": params.network_genesis,
        "introducer": introducer,
        "card_sha256": card_sha256,
    }
    check_cancel(record, params)
    return record


def _network(record: Mapping[str, Any], params: IntroParams) -> None:
    if record["netuid"] != params.netuid or isinstance(record["netuid"], bool):
        raise IntroError("wrong-network", f"netuid {record['netuid']!r} is not {params.netuid}")
    if record["network_genesis"] != params.network_genesis:
        raise IntroError("wrong-network", "network_genesis differs from the network in force")


def check_card(record: Mapping[str, Any], params: IntroParams) -> None:
    if not isinstance(record, Mapping) or set(record) != CARD_KEYS:
        raise IntroError("bad-schema", "a card holds exactly: " + ", ".join(sorted(CARD_KEYS)))
    if record["schema"] != CARD_SCHEMA:
        raise IntroError("bad-schema", f"schema must be {CARD_SCHEMA}")
    _network(record, params)
    for name in ("introducer", "introducer_coldkey", "newcomer_hotkey"):
        _text(name, record[name], 128)
    _hex32("card_id", record["card_id"])
    _utc("created_utc", record["created_utc"])
    if record["rules_sha256"] != params.rules_sha256:
        raise IntroError("rules-hash-stale", "the card names other rules than those in force")
    if record["disclosure"] != DISCLOSURE_TEXT:
        raise IntroError("disclosure-altered")
    if record["introducer_no_link"] != NO_LINK_TEXT:
        raise IntroError("no-link-text-altered")


def check_acceptance(record: Mapping[str, Any], params: IntroParams) -> None:
    if not isinstance(record, Mapping) or set(record) != ACCEPT_KEYS:
        raise IntroError("bad-schema", "an acceptance holds exactly: " + ", ".join(sorted(ACCEPT_KEYS)))
    if record["schema"] != ACCEPT_SCHEMA:
        raise IntroError("bad-schema", f"schema must be {ACCEPT_SCHEMA}")
    _network(record, params)
    for name in ("newcomer_hotkey", "newcomer_coldkey", "introducer"):
        _text(name, record[name], 128)
    if not is_sha256_hex(record["card_sha256"]):
        raise IntroError("bad-schema", "card_sha256 must be 64 lower-case hex characters")
    _utc("accepted_utc", record["accepted_utc"])
    if record["no_link"] != NO_LINK_TEXT:
        raise IntroError("no-link-text-altered")


def check_cancel(record: Mapping[str, Any], params: IntroParams) -> None:
    if not isinstance(record, Mapping) or set(record) != CANCEL_KEYS:
        raise IntroError("bad-schema", "a cancel holds exactly: " + ", ".join(sorted(CANCEL_KEYS)))
    if record["schema"] != CANCEL_SCHEMA:
        raise IntroError("bad-schema", f"schema must be {CANCEL_SCHEMA}")
    _network(record, params)
    _text("introducer", record["introducer"], 128)
    if not is_sha256_hex(record["card_sha256"]):
        raise IntroError("bad-schema", "card_sha256 must be 64 lower-case hex characters")
