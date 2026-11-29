"""Canonical bytes for hashing and signing.

Every hash that ROA publishes is computed over bytes produced here, so that a second
machine obtains the same hash bit for bit (Incentive Mechanism 10.3).

Rules:

- canonical JSON: UTF-8, keys sorted, no spaces, no NaN;
- no floating-point numbers. Amounts are integers (US cents, rao, weight units) or
  decimal text. A float in the input is an error, not a rounding;
- tagged hashes put a domain label and the length of every part in front of the
  data, so that two different records can never produce the same input bytes.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

HASH_DOMAIN_PREFIX = b"ROA/"


def _check(obj: Any, path: str) -> None:
    if obj is None or isinstance(obj, (str, bool, int)):
        return
    if isinstance(obj, float):
        raise TypeError(f"float at {path}: use an integer or decimal text")
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                raise TypeError(f"non-text key at {path}: {key!r}")
            _check(value, f"{path}.{key}")
        return
    if isinstance(obj, (list, tuple)):
        for index, value in enumerate(obj):
            _check(value, f"{path}[{index}]")
        return
    raise TypeError(f"unsupported type at {path}: {type(obj).__name__}")


def canonical_json(obj: Any) -> bytes:
    """Return the canonical JSON bytes of a plain structure (dict, list, str, int, bool, None)."""
    _check(obj, "$")
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def sha256_hex(data: bytes) -> str:
    """SHA-256 in lower-case hex, without a 0x prefix (the form used in every ROA document)."""
    return hashlib.sha256(data).hexdigest()


def hash_canonical(obj: Any) -> str:
    """SHA-256 (lower-case hex) of the canonical JSON of a structure."""
    return sha256_hex(canonical_json(obj))


def tagged_hash(tag: str, *parts: bytes) -> bytes:
    """Domain-separated SHA-256.

    input = "ROA/" + tag + 0x00 + for each part: 4-byte big-endian length + part
    """
    if not tag or "\x00" in tag:
        raise ValueError("tag must be non-empty text without NUL")
    hasher = hashlib.sha256()
    hasher.update(HASH_DOMAIN_PREFIX + tag.encode("utf-8") + b"\x00")
    for part in parts:
        if not isinstance(part, (bytes, bytearray)):
            raise TypeError("tagged_hash parts must be bytes")
        hasher.update(len(part).to_bytes(4, "big"))
        hasher.update(bytes(part))
    return hasher.digest()


def is_sha256_hex(value: Any) -> bool:
    """True for 64 lower-case hex characters."""
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def hex_to_bytes32(value: str) -> bytes:
    """Parse a 32-byte hash given as 64 hex characters, with or without 0x."""
    text = value[2:] if value.startswith("0x") else value
    if len(text) != 64:
        raise ValueError("expected 32 bytes of hex")
    return bytes.fromhex(text)


def u64_be(value: int) -> bytes:
    if not 0 <= value < 2**64:
        raise ValueError("value outside u64")
    return value.to_bytes(8, "big")
