"""The membership record (ROA-MEMBER/1) and the member list the validator reads (members.json).

Code round 2026-11-30 (an owner ruling on the testnet miners' questions): the record had a
signing domain (roa.economy.signed.DOMAIN_MEMBER) and no schema. This module is that schema.

A membership record is the member's own statement, signed by its HOTKEY. Signing it does NOT
admit a UID: admission is the validator's decision. This module only checks a signed record
against the chain's facts and turns a checked record into the row members.json holds
(member_from_record). Fix pass 1 (review M2): no intake, no storage and no admission workflow
is built here; today the validator's members.json is prepared by hand and the validator command
reads that file. Nothing here reads a chain or a key: the caller gives the chain's facts
(hotkey and coldkey of every UID).

The record: canonical JSON (roa.common.canonical), signed in the roa.signed/1 envelope
under the domain ROA-MEMBER/1 (python -m roa.economy sign --domain ROA-MEMBER/1 ...):

    {
      "schema": "roa.member-record/1",
      "netuid": 615,
      "uid": 12,
      "hotkey": "<the member's hotkey address; it signs the record>",
      "coldkey": "<the coldkey that owns that hotkey on the chain>",
      "key_type": "sr25519",
      "operator_group": "<one label for every UID run by the same operator; empty when none>",
      "declarations": {
        "model_family": "<free text, one line, 1 to 64 characters>",
        "model_family_common": null,
        "linked_uids": [],
        "relationships": []
      },
      "signed_day": "2026-11-30"
    }

The declarations follow the Constitution, article 3.4: the model family the agent runs on,
every link to another UID, and every relationship with a payer, a Demand Creator, a Supplier
or a vendor it deals with. A false declaration is an offence there.

- model_family: free text (one line, 1 to 64 characters), in the member's own words.
- model_family_common: optional. null, or one name of the common list (common_model_families():
  the family names of the judge schedule, roa/judges/config/families.json). It lets the
  family be compared by machine; the free text stays the declaration.
- linked_uids: every other UID this member is linked to (the same operator, the same owner,
  a shared key or machine), in ascending order, each once, never its own UID.
- relationships: one line of text per relationship (at most 200 characters each).

The member list (members.json) is a JSON list with one object per member, holding exactly:
uid, hotkey, coldkey, key_type, operator_group, admitted_day (roa.economy.members.Member).
admitted_day is the validator's own fact, the day it admitted the member; it is never taken
from the record. The declarations are not columns of members.json. Where the validator keeps the
signed records is not decided (not built).

Fix pass 1 (review M3): member_from_record needs the chain's coldkey of the UID and refuses a
record whose coldkey is not that one: the coldkey of a members.json row is used by the
self-dealing rules (Members.related), so it is never the member's unverified claim.
open_member_record may still be called without coldkeys, for inspection only: its result then
carries a coldkey nobody checked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from roa.common.keys import ALLOWED_KEY_TYPES, is_valid_ss58, same_account
from roa.economy import signed as S
from roa.economy.members import MAX_UID, Member, MemberError, Members

MEMBER_RECORD_SCHEMA = "roa.member-record/1"
DOMAIN = S.DOMAIN_MEMBER

RECORD_FIELDS = frozenset(
    {"schema", "netuid", "uid", "hotkey", "coldkey", "key_type", "operator_group", "declarations", "signed_day"}
)
DECLARATION_FIELDS = frozenset({"model_family", "model_family_common", "linked_uids", "relationships"})

MODEL_FAMILY_MAX = 64
OPERATOR_GROUP_MAX = 64
RELATIONSHIP_MAX = 200
MAX_LINKED_UIDS = 256
MAX_RELATIONSHIPS = 64

_FAMILIES_FILE = Path(__file__).resolve().parent.parent / "judges" / "config" / "families.json"


class MemberRecordError(MemberError):
    """A membership record breaks its schema, its signature or the chain's facts."""


def common_model_families() -> tuple[str, ...]:
    """The optional common list of model families: the family names of the judge schedule
    shipped in this tree. Empty when the file cannot be read (then no common name is accepted:
    the free-text declaration still is)."""
    try:
        raw = json.loads(_FAMILIES_FILE.read_text(encoding="utf-8"))
        names = [str(item["family_id"]) for item in raw["families"]]
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    return tuple(sorted(set(name for name in names if name)))


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _one_line(value: Any, most: int) -> bool:
    return (
        isinstance(value, str)
        and value == value.strip()
        and 1 <= len(value) <= most
        and all(ch.isprintable() for ch in value)
    )


def _is_day(value: Any) -> bool:
    from roa.economy.params import is_day

    return bool(is_day(value))


def declaration_problems(declarations: Any, own_uid: Any = None) -> list[str]:
    """Every way the declarations break their format; [] when they are well formed."""
    if not isinstance(declarations, Mapping):
        return ["declarations must be an object"]
    problems: list[str] = []
    names = set(declarations)
    if names != DECLARATION_FIELDS:
        problems.append("declarations hold exactly: " + ", ".join(sorted(DECLARATION_FIELDS)))
        return problems
    if not _one_line(declarations["model_family"], MODEL_FAMILY_MAX):
        problems.append(f"model_family is free text on one line, 1 to {MODEL_FAMILY_MAX} characters, "
                        "without leading or trailing spaces")
    common = declarations["model_family_common"]
    if common is not None and common not in common_model_families():
        problems.append("model_family_common is null or one name of the common list (common_model_families)")
    linked = declarations["linked_uids"]
    if not isinstance(linked, list) or not all(_is_whole(uid) and 0 <= uid <= MAX_UID for uid in linked):
        problems.append("linked_uids is a list of UIDs (whole numbers from 0 to 65535)")
    else:
        if linked != sorted(set(linked)):
            problems.append("linked_uids are in ascending order, each once")
        if len(linked) > MAX_LINKED_UIDS:
            problems.append(f"linked_uids holds at most {MAX_LINKED_UIDS} UIDs")
        if own_uid is not None and own_uid in linked:
            problems.append("linked_uids never names the member's own UID")
    relationships = declarations["relationships"]
    if not isinstance(relationships, list) or not all(_one_line(item, RELATIONSHIP_MAX) for item in relationships):
        problems.append(f"relationships is a list of one-line texts of 1 to {RELATIONSHIP_MAX} characters")
    elif len(relationships) > MAX_RELATIONSHIPS:
        problems.append(f"relationships holds at most {MAX_RELATIONSHIPS} lines")
    return problems


def record_problems(record: Any) -> list[str]:
    """Every way a membership record breaks the schema; [] when it is well formed.
    The signature and the chain's facts are checked by open_member_record."""
    if not isinstance(record, Mapping):
        return ["a membership record is an object"]
    if set(record) != RECORD_FIELDS:
        return ["a membership record holds exactly: " + ", ".join(sorted(RECORD_FIELDS))]
    problems: list[str] = []
    if record["schema"] != MEMBER_RECORD_SCHEMA:
        problems.append(f"schema must be {MEMBER_RECORD_SCHEMA}")
    if not _is_whole(record["netuid"]) or not 1 <= record["netuid"] <= MAX_UID:
        problems.append("netuid is a whole number from 1 to 65535")
    if not _is_whole(record["uid"]) or not 0 <= record["uid"] <= MAX_UID:
        problems.append("uid is a whole number from 0 to 65535")
    for name in ("hotkey", "coldkey"):
        if not is_valid_ss58(record[name]):
            problems.append(f"{name} is not a valid address")
    if is_valid_ss58(record["hotkey"]) and is_valid_ss58(record["coldkey"]) and same_account(record["hotkey"], record["coldkey"]):
        problems.append("the hotkey and the coldkey must be two different keys")
    # fix pass 1 (review M4): a key_type that is not text (a list, an object) is a refusal, never a TypeError
    if not isinstance(record["key_type"], str) or record["key_type"] not in ALLOWED_KEY_TYPES:
        problems.append("key_type is sr25519 or ed25519")
    group = record["operator_group"]
    if not isinstance(group, str) or len(group) > OPERATOR_GROUP_MAX or (group and not _one_line(group, OPERATOR_GROUP_MAX)):
        problems.append(f"operator_group is empty or one line of at most {OPERATOR_GROUP_MAX} characters")
    if not _is_day(record["signed_day"]):
        problems.append("signed_day is a day written YYYY-MM-DD")
    own = record["uid"] if _is_whole(record["uid"]) else None
    problems += declaration_problems(record["declarations"], own)
    return problems


def make_record(
    *,
    netuid: int,
    uid: int,
    hotkey: str,
    coldkey: str,
    model_family: str,
    signed_day: str,
    key_type: str = "sr25519",
    operator_group: str = "",
    model_family_common: str | None = None,
    linked_uids: Iterable[int] = (),
    relationships: Iterable[str] = (),
) -> dict[str, Any]:
    """A well-formed membership record (MemberRecordError when it is not). Sign it with
    roa.economy.signed.seal(record, DOMAIN, hotkey_signer) or the sign command."""
    record = {
        "schema": MEMBER_RECORD_SCHEMA,
        "netuid": netuid,
        "uid": uid,
        "hotkey": hotkey,
        "coldkey": coldkey,
        "key_type": key_type,
        "operator_group": operator_group,
        "declarations": {
            "model_family": model_family,
            "model_family_common": model_family_common,
            "linked_uids": list(linked_uids),
            "relationships": list(relationships),
        },
        "signed_day": signed_day,
    }
    problems = record_problems(record)
    if problems:
        raise MemberRecordError("; ".join(problems))
    return record


def open_member_record(
    envelope: Any,
    *,
    netuid: int,
    chain_hotkeys: Mapping[int, str],
    chain_coldkeys: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """The record inside a signed membership envelope, after every check:

    - the envelope's form, and the domain ROA-MEMBER/1 (no record signed for another purpose passes);
    - the record's schema (record_problems);
    - the signer is the record's own hotkey, and the signature holds under the key type the record names;
    - the record is for this netuid;
    - the chain shows that hotkey on that UID (and, when chain_coldkeys is given, that coldkey for it).

    Without chain_coldkeys the record's coldkey is NOT checked: inspection only (an incomplete check);
    member_from_record never accepts that.
    Raises MemberRecordError with every reason; never returns a record that failed one."""
    try:
        signed = S.parse(envelope)
    except S.SignedError as exc:
        raise MemberRecordError(f"the membership envelope is refused: {exc}") from None
    except (TypeError, ValueError, AttributeError) as exc:
        # fix pass 1 (review M4): a malformed envelope (e.g. a key type that is a list) is a refusal here
        raise MemberRecordError(f"the membership envelope is refused: it is malformed ({type(exc).__name__})") from None
    if signed.domain != DOMAIN:
        raise MemberRecordError(f"this record is signed for {signed.domain}, not for {DOMAIN}")
    record = signed.record()
    problems = record_problems(record)
    if problems:
        raise MemberRecordError("; ".join(problems))
    if signed.key_type != record["key_type"]:
        raise MemberRecordError("the envelope's key type is not the key type the record names")
    try:
        S.open_signed(envelope, DOMAIN, signer=record["hotkey"])
    except S.SignedError as exc:
        raise MemberRecordError(f"the membership record is not signed by its own hotkey: {exc}") from None
    failures: list[str] = []
    if record["netuid"] != netuid:
        failures.append(f"the record is for netuid {record['netuid']}, not {netuid}")
    on_chain = chain_hotkeys.get(record["uid"])
    if on_chain is None or not same_account(on_chain, record["hotkey"]):
        failures.append(f"the chain does not show this hotkey on UID {record['uid']}")
    if chain_coldkeys is not None:
        cold = chain_coldkeys.get(record["uid"])
        if cold is None or not same_account(cold, record["coldkey"]):
            failures.append(f"the chain does not show this coldkey for UID {record['uid']}")
    if failures:
        raise MemberRecordError("; ".join(failures))
    return dict(record)


def member_from_record(
    envelope: Any,
    *,
    netuid: int,
    chain_hotkeys: Mapping[int, str],
    chain_coldkeys: Mapping[int, str],
    admitted_day: str,
) -> Member:
    """The members.json row of a checked membership record. admitted_day is the validator's own
    fact (the day it admits the member), never a field of the record.

    Fix pass 1 (review M3): chain_coldkeys is required (the chain's coldkey of each UID, e.g. the same
    read that gave chain_hotkeys). A record whose UID has no coldkey there, or another one, is refused:
    the row's coldkey is the chain's, never the member's unverified claim. Making the row does not admit
    the member: the caller (the validator) decides that."""
    if not _is_day(admitted_day):
        raise MemberRecordError("admitted_day is a day written YYYY-MM-DD")
    if not isinstance(chain_coldkeys, Mapping):
        raise MemberRecordError("the chain's coldkeys are needed: a members.json row never carries an unchecked coldkey")
    record = open_member_record(envelope, netuid=netuid, chain_hotkeys=chain_hotkeys, chain_coldkeys=chain_coldkeys)
    return Member(
        uid=record["uid"],
        hotkey=record["hotkey"],
        coldkey=record["coldkey"],
        key_type=record["key_type"],
        operator_group=record["operator_group"],
        admitted_day=admitted_day,
    )


def members_json(members: Iterable[Member]) -> list[dict[str, Any]]:
    """The content of members.json: one object per member, by UID (Members.to_list)."""
    return Members(members).to_list()
