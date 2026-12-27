"""Fix pass 6 test helper: a stand-in of SDK 11.3.2 _transport/contract.py UnsignedExtrinsic with EXACTLY the fields
the real one carries (T5b run 2 on the test server, 1 Dec 2026): call_data, address, public_key, crypto_type, era {current,
period}, nonce, tip, tip_asset_id, genesis_hash, era_block_hash, spec_version, transaction_version, metadata_hash,
payload, payload_json, included_in_extrinsic, included_in_signed_data. It has NO .call and NO codec.

make_unsigned builds one the way the SDK's prepare_extrinsic does (payload = call_data ++ included_in_extrinsic ++
included_in_signed_data, blake2b-256 when longer than 256 bytes). The era / nonce / tip bytes and the signed data are
written here independently of roa.common.chain (TEST DATA, spec 497 numbers): mortal era period 64 at block 1000 is the
two bytes 0x85 0x02 (5 | (1000 % 64) << 4, little endian).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, fields
from typing import Optional

GENESIS = "0x" + "11" * 32
ERA_HASH = "0x" + "22" * 32
SPEC_VERSION = 497
TRANSACTION_VERSION = 1
ERA_CURRENT = 1_000
#: The SCALE mortal era of period 64 at block 1000, written by hand: 5 | (40 << 4) = 645 = 0x0285 (LE 85 02).
ERA_64_AT_1000 = b"\x85\x02"
NONCE = 3


@dataclass
class FakeUnsignedExtrinsic:
    call_data: bytes
    address: str
    public_key: bytes
    crypto_type: int
    era: object
    nonce: int
    tip: int
    tip_asset_id: Optional[int]
    genesis_hash: str
    era_block_hash: str
    spec_version: int
    transaction_version: int
    metadata_hash: Optional[bytes]
    payload: bytes
    payload_json: dict
    included_in_extrinsic: bytes
    included_in_signed_data: bytes


#: The real field list (contract.py); the stand-in has exactly these.
REAL_FIELDS = (
    "call_data", "address", "public_key", "crypto_type", "era", "nonce", "tip", "tip_asset_id", "genesis_hash",
    "era_block_hash", "spec_version", "transaction_version", "metadata_hash", "payload", "payload_json",
    "included_in_extrinsic", "included_in_signed_data",
)
assert tuple(f.name for f in fields(FakeUnsignedExtrinsic)) == REAL_FIELDS


def blake(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def sdk_payload(whole: bytes) -> bytes:
    return blake(whole) if len(whole) > 256 else whole


def extension_bytes(era_bytes: bytes = ERA_64_AT_1000, nonce: int = NONCE) -> bytes:
    """included_in_extrinsic: era, compact nonce (< 64 here), compact tip 0, then one byte for the later extensions."""
    assert nonce < 64
    return era_bytes + bytes([nonce << 2]) + b"\x00" + b"\x00"


def signed_data(spec: int = SPEC_VERSION, version: int = TRANSACTION_VERSION, genesis: str = GENESIS,
                era_hash: str = ERA_HASH) -> bytes:
    """included_in_signed_data: spec u32, transaction version u32, genesis, era block hash, metadata-hash None."""
    return (spec.to_bytes(4, "little") + version.to_bytes(4, "little") + bytes.fromhex(genesis[2:])
            + bytes.fromhex(era_hash[2:]) + b"\x00")


def make_unsigned(call: bytes, *, address: str, public_key: bytes, period: int = 64, extra: bytes = None,
                  additional: bytes = None, **changes) -> FakeUnsignedExtrinsic:
    """A correct prepared extrinsic of call for address; changes overwrite fields AFTER the payload is made."""
    extra = extension_bytes() if extra is None else extra
    additional = signed_data() if additional is None else additional
    values = dict(
        call_data=bytes(call), address=address, public_key=bytes(public_key), crypto_type=1,
        era={"current": ERA_CURRENT, "period": period}, nonce=NONCE, tip=0, tip_asset_id=None, genesis_hash=GENESIS,
        era_block_hash=ERA_HASH, spec_version=SPEC_VERSION, transaction_version=TRANSACTION_VERSION,
        metadata_hash=None, payload=sdk_payload(bytes(call) + extra + additional),
        payload_json={"method": "0x" + bytes(call).hex()}, included_in_extrinsic=extra,
        included_in_signed_data=additional,
    )
    values.update(changes)
    return FakeUnsignedExtrinsic(**values)


def whole_payload(unsigned) -> bytes:
    return bytes(unsigned.call_data) + bytes(unsigned.included_in_extrinsic) + bytes(unsigned.included_in_signed_data)
