"""Test helpers for roa.introduction (no key files, no network).

TestKey: an Ed25519 key made from os.urandom inside the test (RFC 8032 section 5.1,
reference arithmetic, slow but exact). Addresses are "ed25519:<hex public key>"; the test
verifier accepts only that form. The real network check (sr25519 via bittensor) is
exercised separately in test_intro_l0_network.py where bittensor is installed.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Iterable

# ---- RFC 8032 Ed25519 (reference) ------------------------------------------------------
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * _inv(_D * y * y + 1)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * _inv(5) % _P
_B = (_xrecover(_BY), _BY, 1, _xrecover(_BY) * _BY % _P)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    d = z1 * 2 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s: int, p):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _encode(p) -> bytes:
    x, y, z, _ = p
    zi = _inv(z)
    x, y = x * zi % _P, y * zi % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decode(s: bytes):
    if len(s) != 32:
        raise ValueError("bad point")
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= _P:
        raise ValueError("bad point")
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _P - x
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _P != 0:
        raise ValueError("bad point")
    return (x, y, 1, x * y % _P)


def _h(data: bytes) -> int:
    return int.from_bytes(hashlib.sha512(data).digest(), "little")


def _equal(p, q) -> bool:
    x1, y1, z1, _ = p
    x2, y2, z2, _ = q
    return (x1 * z2 - x2 * z1) % _P == 0 and (y1 * z2 - y2 * z1) % _P == 0


class TestKey:
    """A throwaway Ed25519 key that lives only in memory for one test."""

    __test__ = False

    def __init__(self) -> None:
        seed = os.urandom(32)
        digest = hashlib.sha512(seed).digest()
        a = int.from_bytes(digest[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self._a, self._prefix = a, digest[32:]
        self.public = _encode(_mul(a, _B))
        self.address = "ed25519:" + self.public.hex()
        self.key_type = "ed25519"

    def sign(self, message: bytes) -> str:
        r = _h(self._prefix + message) % _L
        big_r = _encode(_mul(r, _B))
        k = _h(big_r + self.public + message) % _L
        s = (r + k * self._a) % _L
        return "0x" + (big_r + int.to_bytes(s, 32, "little")).hex()


def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(signature) != 64:
        return False
    try:
        a = _decode(public)
        r = _decode(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = _h(signature[:32] + public + message) % _L
    return _equal(_mul(s, _B), _add(r, _mul(k, a)))


class TestVerifier:
    """Verifier for TestKey addresses (same interface as envelope.NetworkVerifier)."""

    __test__ = False

    def address_ok(self, address: str) -> bool:
        return isinstance(address, str) and address.startswith("ed25519:") and len(address) == 8 + 64

    def check(self, message: bytes, signature_hex: str, signer: str, key_type: str) -> bool:
        if key_type != "ed25519" or not self.address_ok(signer):
            return False
        if not isinstance(signature_hex, str) or not signature_hex.startswith("0x"):
            return False
        try:
            sig = bytes.fromhex(signature_hex[2:])
            pub = bytes.fromhex(signer[8:])
        except ValueError:
            return False
        return ed25519_verify(pub, message, sig)


# ---- a member list with the interface of roa.economy.members.Members --------------------
@dataclass(frozen=True)
class FakeMember:
    uid: int
    hotkey: str
    coldkey: str
    key_type: str = "ed25519"
    operator_group: str = ""


class FakeMembers:
    """get / __contains__ / __iter__ / key_type_of / related, as members.py:68-118."""

    def __init__(self, members: Iterable[FakeMember] = ()) -> None:
        self._by = {m.hotkey: m for m in members}

    def add(self, member: FakeMember) -> None:
        self._by[member.hotkey] = member

    def remove(self, hotkey: str) -> None:
        del self._by[hotkey]

    def get(self, hotkey: str):
        return self._by.get(hotkey)

    def __contains__(self, hotkey: object) -> bool:
        return hotkey in self._by

    def __iter__(self):
        return iter(sorted(self._by.values(), key=lambda m: m.uid))

    def key_type_of(self, address: str):
        m = self._by.get(address)
        return None if m is None else m.key_type

    def related(self, a: str, b: str):
        if a == b:
            return "same-hotkey"
        first, second = self._by.get(a), self._by.get(b)
        if first is None or second is None:
            return None
        if first.coldkey == second.coldkey:
            return "same-coldkey"
        if first.operator_group and first.operator_group == second.operator_group:
            return "same-operator"
        return None


def coldkey_address() -> str:
    """A coldkey address (never signs in these tests)."""
    return "ed25519:" + os.urandom(32).hex()
