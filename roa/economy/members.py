"""The member list the validator works from.

A member is a registered UID whose hotkey has signed the membership record. The list
is built from the chain (UID, hotkey, coldkey) and from the members' own declarations
(operator group). It is published with every epoch's evidence.

"Related" is decided here from facts the list holds: the same hotkey, the same coldkey,
or the same declared operator group. Facts found later (who funded whom, trading in a
ring) are handled in roa.economy.selfdeal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from roa.common.errors import RoaError
from roa.common.keys import ALLOWED_KEY_TYPES, account_id, is_valid_ss58, same_account

RELATED_SAME_HOTKEY = "same-hotkey"
RELATED_SAME_COLDKEY = "same-coldkey"
RELATED_SAME_OPERATOR = "same-operator-group"

MAX_UID = 65535


class MemberError(RoaError):
    """The member list breaks its own rules."""


@dataclass(frozen=True)
class Member:
    uid: int
    hotkey: str
    coldkey: str
    key_type: str = "sr25519"
    operator_group: str = ""  # members run by one operator declare the same label
    admitted_day: str = "1970-01-01"

    def __post_init__(self) -> None:
        if isinstance(self.uid, bool) or not isinstance(self.uid, int) or not 0 <= self.uid <= MAX_UID:
            raise MemberError("uid must be a whole number from 0 to 65535")
        if not is_valid_ss58(self.hotkey) or not is_valid_ss58(self.coldkey):
            raise MemberError("hotkey and coldkey must be valid addresses")
        if self.key_type not in ALLOWED_KEY_TYPES:
            raise MemberError("unknown key type")
        if not isinstance(self.operator_group, str) or len(self.operator_group) > 64:
            raise MemberError("operator_group is text of at most 64 characters")

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "hotkey": self.hotkey,
            "coldkey": self.coldkey,
            "key_type": self.key_type,
            "operator_group": self.operator_group,
            "admitted_day": self.admitted_day,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Member":
        wanted = {"uid", "hotkey", "coldkey", "key_type", "operator_group", "admitted_day"}
        if not isinstance(raw, Mapping) or set(raw) != wanted:
            raise MemberError("a member holds exactly: " + ", ".join(sorted(wanted)))
        return cls(**{name: raw[name] for name in wanted})


class Members:
    def __init__(self, members: Iterable[Member] = ()) -> None:
        self._by_hotkey: dict[str, Member] = {}
        self._by_uid: dict[int, Member] = {}
        # DEFS fix5 (review H2 / review H1): the same members by raw 32-byte public key (hotkey,
        # and coldkey -> members), so any SS58 encoding of a member key is found
        self._by_pub: dict[bytes, Member] = {}
        self._by_cold_pub: dict[bytes, list[Member]] = {}
        for member in members:
            self.add(member)

    def add(self, member: Member) -> None:
        hot, cold = account_id(member.hotkey), account_id(member.coldkey)
        if member.hotkey in self._by_hotkey or hot in self._by_pub:
            raise MemberError("a hotkey is listed twice")
        if member.uid in self._by_uid:
            raise MemberError(f"uid {member.uid} is listed twice")
        self._by_hotkey[member.hotkey] = member
        self._by_uid[member.uid] = member
        assert hot is not None and cold is not None  # Member checks both decode
        self._by_pub[hot] = member
        self._by_cold_pub.setdefault(cold, []).append(member)

    def __len__(self) -> int:
        return len(self._by_hotkey)

    def __iter__(self):
        return iter(sorted(self._by_hotkey.values(), key=lambda member: member.uid))

    def __contains__(self, hotkey: object) -> bool:
        return hotkey in self._by_hotkey

    def get(self, hotkey: str) -> Member | None:
        return self._by_hotkey.get(hotkey)

    def by_uid(self, uid: int) -> Member | None:
        return self._by_uid.get(uid)

    def by_hotkey_key(self, address: Any) -> Member | None:
        """DEFS fix5: the member whose hotkey is this account (any SS58 encoding), or None."""
        key = account_id(address)
        return None if key is None else self._by_pub.get(key)

    def member_of_key(self, address: Any) -> Member | None:
        """DEFS fix5 (review H2 / review H1): the member whose hotkey OR coldkey is this account,
        compared as raw 32-byte public keys (any SS58 prefix). None for any other address."""
        key = account_id(address)
        if key is None:
            return None
        found = self._by_pub.get(key)
        if found is not None:
            return found
        colds = self._by_cold_pub.get(key)
        return colds[0] if colds else None

    def is_member_key(self, address: Any) -> bool:
        return self.member_of_key(address) is not None

    def _hot(self, address: str) -> Member | None:
        return self._by_hotkey.get(address) or self.by_hotkey_key(address)

    def key_type_of(self, address: str) -> str | None:
        member = self._by_hotkey.get(address)
        return None if member is None else member.key_type

    def related(self, a: str, b: str) -> str | None:
        """Why two addresses are the same party by the list's own facts, or None.

        DEFS fix5 (review H2 / review H1): addresses are compared as raw 32-byte public keys, so
        another SS58 encoding of the same key is the same party."""
        if same_account(a, b):
            return RELATED_SAME_HOTKEY
        first, second = self._hot(a), self._hot(b)
        if first is None or second is None:
            # An outside payer: its address may be a member's coldkey.
            known = first or second
            other = b if first is not None else a
            if known is not None and same_account(known.coldkey, other):
                return RELATED_SAME_COLDKEY
            return None
        if same_account(first.coldkey, second.coldkey):
            return RELATED_SAME_COLDKEY
        if first.operator_group and first.operator_group == second.operator_group:
            return RELATED_SAME_OPERATOR
        return None

    def to_list(self) -> list[dict[str, Any]]:
        return [member.to_dict() for member in self]

    @classmethod
    def from_list(cls, raw: Iterable[Mapping[str, Any]]) -> "Members":
        return cls(Member.from_dict(item) for item in raw)
