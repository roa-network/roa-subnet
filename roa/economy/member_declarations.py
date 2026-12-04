"""ROA-MEMBER/1 member declaration schema and reader (Constitution 3.4; Laws 1.3).

A registered UID enters the operator's members.json by publishing a signed
ROA-MEMBER/1 declaration carrying:
  - uid:          registered UID (0..65535)
  - hotkey:       valid SS58 address (must match envelope signer and chain metagraph)
  - model_family: fixed enum (qwen, llama, mistral, gemma, deepseek, phi, glm, kimi,
                  gpt-oss, other)
  - other_text:   REQUIRED non-empty single-line text when model_family == "other";
                  must be omitted or null otherwise
  - linked_uids:  list of other UIDs operated by the same operator (no self-link,
                  no duplicates)

The reader fails closed on unknown fields, unknown model families, "other" without
other_text, non-"other" with other_text, self-links, duplicate UIDs (inside
linked_uids or across declarations), duplicate hotkeys, and bad signatures.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from roa.common.keys import account_id, is_valid_ss58, same_account
from roa.economy import signed as S
from roa.economy.members import MAX_UID, Member, MemberError, Members

MEMBER_RECORD_SCHEMA = "roa.member/1"

#: Fixed model_family enum.
MODEL_FAMILIES: tuple[str, ...] = (
    "qwen",
    "llama",
    "mistral",
    "gemma",
    "deepseek",
    "phi",
    "glm",
    "kimi",
    "gpt-oss",
    "other",
)
OTHER_FAMILY = "other"

MAX_OTHER_TEXT_LEN = 128
MAX_OPERATOR_GROUP_LEN = 64
MAX_LINKED_UIDS = 2500
AUTO_GROUP_PREFIX = "linked-uid-"

_REQUIRED_FIELDS = frozenset({"schema", "uid", "hotkey", "model_family", "linked_uids"})
_OPTIONAL_FIELDS = frozenset({"other_text", "coldkey", "operator_group", "netuid"})
_ALL_FIELDS = _REQUIRED_FIELDS | _OPTIONAL_FIELDS

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "config" / "schemas" / "roa-member-v1.schema.json"


class MemberDeclarationError(MemberError):
    """A ROA-MEMBER/1 declaration or declaration set breaks the schema or rules."""


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_single_line(value: Any, name: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise MemberDeclarationError(f"{name} must be a string")
    if any(ch in ("\n", "\r") or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise MemberDeclarationError(f"{name} must be single-line text without control characters")
    if not value or not value.strip():
        raise MemberDeclarationError(f"{name} must be non-empty")
    if value != value.strip():
        raise MemberDeclarationError(f"{name} must not have leading or trailing whitespace")
    if len(value) > max_len:
        raise MemberDeclarationError(f"{name} must be at most {max_len} characters")
    return value


def _check_ss58(value: Any, name: str) -> str:
    if not isinstance(value, str) or value != value.strip() or not is_valid_ss58(value):
        raise MemberDeclarationError(f"{name} is not a valid SS58 address")
    return value


@dataclass(frozen=True)
class MemberDeclaration:
    uid: int
    hotkey: str
    model_family: str
    linked_uids: tuple[int, ...] = ()
    other_text: str | None = None
    coldkey: str | None = None
    operator_group: str | None = None
    netuid: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": MEMBER_RECORD_SCHEMA,
            "uid": self.uid,
            "hotkey": self.hotkey,
            "model_family": self.model_family,
            "linked_uids": list(self.linked_uids),
        }
        if self.other_text is not None:
            out["other_text"] = self.other_text
        if self.coldkey is not None:
            out["coldkey"] = self.coldkey
        if self.operator_group is not None:
            out["operator_group"] = self.operator_group
        if self.netuid is not None:
            out["netuid"] = self.netuid
        return out


def load_member_schema(path: str | Path | None = None) -> dict[str, Any]:
    """Load the shipped JSON Schema for ROA-MEMBER/1 and verify its enum matches code."""
    target = SCHEMA_PATH if path is None else Path(path)
    try:
        schema = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError) as exc:
        raise MemberDeclarationError(f"cannot read ROA-MEMBER/1 schema at {target}: {exc}") from None
    enum_vals = schema.get("properties", {}).get("model_family", {}).get("enum")
    if list(MODEL_FAMILIES) != enum_vals:
        raise MemberDeclarationError("ROA-MEMBER/1 JSON schema model_family enum does not match code")
    return schema


def parse_member_declaration(raw: Any) -> MemberDeclaration:
    """Validate one ROA-MEMBER/1 declaration payload. Raises MemberDeclarationError on any failure."""
    if not isinstance(raw, Mapping):
        raise MemberDeclarationError("ROA-MEMBER/1 record must be a JSON object")
    unknown = set(raw) - _ALL_FIELDS
    if unknown:
        raise MemberDeclarationError("unknown fields in ROA-MEMBER/1 record: " + ", ".join(sorted(unknown)))
    missing = _REQUIRED_FIELDS - set(raw)
    if missing:
        raise MemberDeclarationError("missing required fields in ROA-MEMBER/1 record: " + ", ".join(sorted(missing)))
    if raw["schema"] != MEMBER_RECORD_SCHEMA:
        raise MemberDeclarationError(f"schema must be {MEMBER_RECORD_SCHEMA}")
    uid = raw["uid"]
    if not _is_strict_int(uid) or not 0 <= uid <= MAX_UID:
        raise MemberDeclarationError(f"uid must be an integer between 0 and {MAX_UID}")
    hotkey = _check_ss58(raw["hotkey"], "hotkey")
    family = raw["model_family"]
    if not isinstance(family, str) or family not in MODEL_FAMILIES:
        raise MemberDeclarationError(
            "unknown model_family; must be one of: " + ", ".join(MODEL_FAMILIES)
        )
    raw_other = raw.get("other_text")
    if family == OTHER_FAMILY:
        if raw_other is None:
            raise MemberDeclarationError("other_text is required when model_family is 'other'")
        other_text: str | None = _check_single_line(raw_other, "other_text", MAX_OTHER_TEXT_LEN)
    else:
        if raw_other is not None:
            raise MemberDeclarationError("other_text must be null or omitted unless model_family is 'other'")
        other_text = None
    linked_raw = raw["linked_uids"]
    if not isinstance(linked_raw, (list, tuple)):
        raise MemberDeclarationError("linked_uids must be a list of UIDs")
    if len(linked_raw) > MAX_LINKED_UIDS:
        raise MemberDeclarationError(f"linked_uids has more than {MAX_LINKED_UIDS} entries")
    seen_linked: set[int] = set()
    linked_clean: list[int] = []
    for item in linked_raw:
        if not _is_strict_int(item) or not 0 <= item <= MAX_UID:
            raise MemberDeclarationError(f"every linked_uids entry must be an integer between 0 and {MAX_UID}")
        if item == uid:
            raise MemberDeclarationError(f"linked_uids cannot include own uid {uid} (self-link)")
        if item in seen_linked:
            raise MemberDeclarationError(f"duplicate uid {item} in linked_uids")
        seen_linked.add(item)
        linked_clean.append(item)
    coldkey_raw = raw.get("coldkey")
    coldkey = None if coldkey_raw is None else _check_ss58(coldkey_raw, "coldkey")
    group_raw = raw.get("operator_group")
    if group_raw is None:
        operator_group = None
    elif isinstance(group_raw, str) and group_raw == "":
        # Empty string "" is accepted as no label (same as null/omitted).
        operator_group = ""
    else:
        operator_group = _check_single_line(group_raw, "operator_group", MAX_OPERATOR_GROUP_LEN)
        if operator_group.startswith(AUTO_GROUP_PREFIX):
            raise MemberDeclarationError(
                f"operator_group must not start with reserved prefix {AUTO_GROUP_PREFIX!r}"
            )
    netuid_raw = raw.get("netuid")
    if netuid_raw is None:
        netuid = None
    elif not _is_strict_int(netuid_raw) or not 1 <= netuid_raw <= MAX_UID:
        raise MemberDeclarationError(f"netuid must be an integer between 1 and {MAX_UID}, or null")
    else:
        netuid = netuid_raw
    return MemberDeclaration(
        uid=uid,
        hotkey=hotkey,
        model_family=family,
        linked_uids=tuple(linked_clean),
        other_text=other_text,
        coldkey=coldkey,
        operator_group=operator_group,
        netuid=netuid,
    )


def seal_member_declaration(declaration: MemberDeclaration, signer: Any) -> S.Signed:
    """Sign a MemberDeclaration under domain ROA-MEMBER/1 with the member's hotkey."""
    if not same_account(str(signer.ss58_address), declaration.hotkey):
        raise MemberDeclarationError("the signing key must match the declaration's hotkey")
    return S.seal(declaration.to_dict(), S.DOMAIN_MEMBER, signer)


def open_member_declaration(
    envelope: Any,
    *,
    key_type_of: Callable[[str], str | None] | None = None,
) -> MemberDeclaration:
    """Verify a signed ROA-MEMBER/1 envelope and validate its declaration payload."""
    try:
        signed = S.parse(envelope)
    except S.SignedError as exc:
        raise MemberDeclarationError(f"invalid ROA-MEMBER/1 envelope: {exc}") from None
    if signed.domain != S.DOMAIN_MEMBER:
        raise MemberDeclarationError(f"expected domain {S.DOMAIN_MEMBER}, got {signed.domain}")
    record_preview = signed.record()
    if not isinstance(record_preview, Mapping):
        raise MemberDeclarationError("ROA-MEMBER/1 payload must be a JSON object")
    declared_hotkey = record_preview.get("hotkey")
    if not isinstance(declared_hotkey, str) or not same_account(signed.signer, declared_hotkey):
        raise MemberDeclarationError("ROA-MEMBER/1 envelope signer does not match the declaration's hotkey")
    try:
        record = S.open_signed(
            signed.to_dict(),
            S.DOMAIN_MEMBER,
            key_type_of=key_type_of,
            signer=signed.signer,
        )
    except S.SignedError as exc:
        raise MemberDeclarationError(f"ROA-MEMBER/1 signature check failed: {exc}") from None
    return parse_member_declaration(record)


def read_member_declarations(
    items: Any,
    *,
    signed_only: bool = False,
    key_type_of: Callable[[str], str | None] | None = None,
) -> tuple[MemberDeclaration, ...]:
    """Parse a sequence of ROA-MEMBER/1 declarations (raw dicts or roa.signed/1 envelopes).

    Rejects duplicate UIDs and duplicate hotkeys across the set.
    """
    if not isinstance(items, (list, tuple)):
        raise MemberDeclarationError("member declarations must be a list")
    seen_uids: set[int] = set()
    seen_keys: set[bytes] = set()
    parsed: list[MemberDeclaration] = []
    for item in items:
        is_envelope = isinstance(item, Mapping) and item.get("schema") == S.ENVELOPE_SCHEMA
        if is_envelope or isinstance(item, S.Signed):
            decl = open_member_declaration(item, key_type_of=key_type_of)
        else:
            if signed_only:
                raise MemberDeclarationError("unsigned member declaration refused when signed_only=True")
            decl = parse_member_declaration(item)
        if decl.uid in seen_uids:
            raise MemberDeclarationError(f"duplicate uid {decl.uid} in member declarations")
        key = account_id(decl.hotkey)
        if key is None:
            raise MemberDeclarationError(f"hotkey for uid {decl.uid} is not a valid SS58 address")
        if key in seen_keys:
            raise MemberDeclarationError("duplicate hotkey in member declarations")
        seen_uids.add(decl.uid)
        seen_keys.add(key)
        parsed.append(decl)
    return tuple(sorted(parsed, key=lambda d: d.uid))


def load_member_declarations(
    path: str | Path,
    *,
    signed_only: bool = False,
    key_type_of: Callable[[str], str | None] | None = None,
) -> tuple[MemberDeclaration, ...]:
    """Load and validate a JSON file containing a list of ROA-MEMBER/1 declarations."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MemberDeclarationError(f"no declarations file at {target}") from None
    except ValueError:
        raise MemberDeclarationError(f"{target} is not valid JSON") from None
    return read_member_declarations(raw, signed_only=signed_only, key_type_of=key_type_of)


@dataclass(frozen=True)
class OneSidedLink:
    """A linked_uids claim declared by one UID without a reciprocal claim from target_uid.

    One-sided claims are recorded visibly for operator inspection and audit, but
    never place either UID into a shared operator_group.
    """

    declarant_uid: int
    target_uid: int
    reason: str  # "target-undeclared" or "not-reciprocated"

    def to_dict(self) -> dict[str, Any]:
        return {
            "declarant_uid": self.declarant_uid,
            "target_uid": self.target_uid,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class IgnoredOperatorGroup:
    """An explicit operator_group label recorded in a declaration but ignored for relatedness.

    Reasons:
      - ``"no-mutual-link"``: the declaring UID has no mutual link with any other declared UID.
      - ``"shared-across-unlinked-groups"``: the same explicit label appeared in two or more
        unlinked components, so this mutual component fell back to ``linked-uid-<lowest_uid>``
        rather than honouring the shared label across unlinked members.
    """

    uid: int
    label: str
    reason: str  # "no-mutual-link" or "shared-across-unlinked-groups"

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "label": self.label,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class MemberBuildResult:
    """Result of building a Members table from verified ROA-MEMBER/1 declarations.

    - members: Members table where two UIDs share a non-empty operator_group ONLY when
      they belong to the same mutual connected component. Mutual links are transitive
      across connected components: a chain A <-> B <-> C places A, B, and C in one
      shared operator_group.
    - mutual_links: sorted canonical pairs (lo_uid, hi_uid) where both UIDs declared each other.
    - one_sided_links: sorted OneSidedLink claims that were not reciprocated (visible, never grouped).
    - ignored_operator_groups: sorted IgnoredOperatorGroup records for explicit operator_group
      labels that were recorded but ignored for relatedness.
    """

    members: Members
    mutual_links: tuple[tuple[int, int], ...]
    one_sided_links: tuple[OneSidedLink, ...]
    ignored_operator_groups: tuple[IgnoredOperatorGroup, ...] = ()


def find_one_sided_links(declarations: Iterable[MemberDeclaration]) -> tuple[OneSidedLink, ...]:
    """Return every one-sided linked_uids claim in declarations, sorted by (declarant_uid, target_uid)."""
    decl_list = list(declarations)
    linked_by_uid: dict[int, set[int]] = {}
    for d in decl_list:
        if d.uid in linked_by_uid:
            raise MemberDeclarationError(f"duplicate uid {d.uid} in member declarations")
        linked_by_uid[d.uid] = set(d.linked_uids)

    one_sided: list[OneSidedLink] = []
    for d in sorted(decl_list, key=lambda x: x.uid):
        for target_uid in sorted(d.linked_uids):
            target_links = linked_by_uid.get(target_uid)
            if target_links is None:
                one_sided.append(OneSidedLink(d.uid, target_uid, "target-undeclared"))
            elif d.uid not in target_links:
                one_sided.append(OneSidedLink(d.uid, target_uid, "not-reciprocated"))
    return tuple(one_sided)


def build_members_report(
    declarations: Iterable[MemberDeclaration],
    *,
    registered: Mapping[int, tuple[str, str]],
    admitted_day: str,
    key_type_of: Mapping[str, str] | None = None,
) -> MemberBuildResult:
    """Build a Members table plus mutual/one-sided link and ignored-label report.

    Grouping rule (mutual-only):
      - Two declared UIDs A and B form a link ONLY when A lists B in linked_uids AND
        B lists A in linked_uids.
      - Mutual links form connected components (transitive): a mutual chain A <-> B <-> C
        groups A, B, and C into one shared operator_group (``linked-uid-<lowest_uid>``
        unless one consistent explicit operator_group is honoured).
      - An explicit operator_group label is honoured ONLY when the component has at least
        one mutual link AND every member carrying that label belongs to that single mutual
        component.
      - An explicit label on a member with no mutual links is recorded in
        ``ignored_operator_groups`` (reason ``"no-mutual-link"``) and ignored for
        relatedness (``Member.operator_group`` is ``""``).
      - If the same explicit label appears in two or more unlinked components, it is
        ignored for relatedness (reason ``"shared-across-unlinked-groups"``): singletons
        keep ``""`` and each mutual component falls back to ``linked-uid-<lowest_uid>``.
      - A one-sided claim (A lists B without B listing A, or B has no declaration) is
        recorded visibly in ``one_sided_links`` and NEVER groups either UID.
    """
    decl_list = list(declarations)
    linked_by_uid: dict[int, set[int]] = {}
    for d in decl_list:
        if d.uid in linked_by_uid:
            raise MemberDeclarationError(f"duplicate uid {d.uid} in member declarations")
        linked_by_uid[d.uid] = set(d.linked_uids)
        chain_entry = registered.get(d.uid)
        if chain_entry is None:
            raise MemberDeclarationError(f"uid {d.uid} is not registered on chain")
        chain_hot, chain_cold = chain_entry
        if not same_account(chain_hot, d.hotkey):
            raise MemberDeclarationError(f"uid {d.uid} hotkey does not match chain metagraph")
        if d.coldkey is not None and not same_account(chain_cold, d.coldkey):
            raise MemberDeclarationError(f"uid {d.uid} coldkey does not match chain metagraph")

    one_sided_links = find_one_sided_links(decl_list)
    mutual_pairs: list[tuple[int, int]] = []
    for uid in sorted(linked_by_uid):
        for other_uid in sorted(linked_by_uid[uid]):
            if other_uid > uid and uid in linked_by_uid.get(other_uid, ()):
                mutual_pairs.append((uid, other_uid))

    # Union-find across MUTUAL links only (transitive over connected components)
    parent: dict[int, int] = {d.uid: d.uid for d in decl_list}

    def find(u: int) -> int:
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            lo, hi = (ra, rb) if ra < rb else (rb, ra)
            parent[hi] = lo

    for a, b in mutual_pairs:
        union(a, b)

    # Collect mutual connected components and non-empty explicit operator_group labels
    comp_members: dict[int, list[int]] = {}
    comp_labels: dict[int, set[str]] = {}
    label_roots: dict[str, set[int]] = {}
    for d in decl_list:
        root = find(d.uid)
        comp_members.setdefault(root, []).append(d.uid)
        if d.operator_group:
            comp_labels.setdefault(root, set()).add(d.operator_group)
            label_roots.setdefault(d.operator_group, set()).add(root)

    # Decide effective operator_group per component.
    # Explicit labels are honoured ONLY when the component has >= 2 mutually linked UIDs
    # AND every member carrying that label is inside this single mutual component.
    comp_group: dict[int, str] = {}
    for root, uids in sorted(comp_members.items()):
        if len(uids) <= 1:
            comp_group[root] = ""
            continue
        labels = comp_labels.get(root, set())
        if len(labels) > 1:
            # Fail closed on conflicting explicit labels within one mutual component.
            raise MemberDeclarationError(
                f"mutually linked UIDs under root {root} declare conflicting operator_group labels: "
                + ", ".join(sorted(labels))
            )
        if labels:
            label = next(iter(labels))
            if len(label_roots[label]) == 1:
                comp_group[root] = label
            else:
                comp_group[root] = f"{AUTO_GROUP_PREFIX}{root}"
        else:
            comp_group[root] = f"{AUTO_GROUP_PREFIX}{root}"

    ignored_groups: list[IgnoredOperatorGroup] = []
    members = Members()
    for d in sorted(decl_list, key=lambda x: x.uid):
        chain_hot, chain_cold = registered[d.uid]
        root = find(d.uid)
        group = comp_group[root]
        if d.operator_group:
            if len(comp_members[root]) <= 1:
                ignored_groups.append(
                    IgnoredOperatorGroup(uid=d.uid, label=d.operator_group, reason="no-mutual-link")
                )
            elif group != d.operator_group:
                ignored_groups.append(
                    IgnoredOperatorGroup(
                        uid=d.uid,
                        label=d.operator_group,
                        reason="shared-across-unlinked-groups",
                    )
                )
        ktype = (key_type_of or {}).get(d.hotkey, "sr25519")
        members.add(
            Member(
                uid=d.uid,
                hotkey=chain_hot,
                coldkey=chain_cold,
                key_type=ktype,
                operator_group=group,
                admitted_day=admitted_day,
            )
        )
    return MemberBuildResult(
        members=members,
        mutual_links=tuple(mutual_pairs),
        one_sided_links=one_sided_links,
        ignored_operator_groups=tuple(ignored_groups),
    )


def build_members_from_declarations(
    declarations: Iterable[MemberDeclaration],
    *,
    registered: Mapping[int, tuple[str, str]],
    admitted_day: str,
    key_type_of: Mapping[str, str] | None = None,
    one_sided_out: list[OneSidedLink] | None = None,
    ignored_groups_out: list[IgnoredOperatorGroup] | None = None,
) -> Members:
    """Build a Members table from verified declarations + on-chain metagraph (uid -> (hotkey, coldkey)).

    Groups two UIDs into one operator_group ONLY when both declare each other in
    linked_uids (transitive across mutual chains A <-> B <-> C). One-sided claims
    and unlinked/colliding explicit operator_group labels never relate unlinked UIDs;
    pass ``one_sided_out`` / ``ignored_groups_out`` or call ``build_members_report``
    to inspect them.
    """
    report = build_members_report(
        declarations,
        registered=registered,
        admitted_day=admitted_day,
        key_type_of=key_type_of,
    )
    if one_sided_out is not None:
        one_sided_out.extend(report.one_sided_links)
    if ignored_groups_out is not None:
        ignored_groups_out.extend(report.ignored_operator_groups)
    return report.members
