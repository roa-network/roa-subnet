"""Signature helpers over the network's own key code (bittensor.sp_core).

Checked against the installed package (bittensor 11.3.2):

- sp_core.verify(message, signature, ss58_address, crypto_type) returns True or False
  for a well-formed call, and raises ValueError for a signature of the wrong length
  or an address that cannot be decoded. verify_signature() below turns both into False.
- Keypair.sign(message) returns the raw 64-byte signature.
- Only sr25519 and ed25519 keys can sign messages today (Law 2, section 2.6). Other
  key types are refused here.

No function in this module creates, stores or prints a private key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bittensor import sp_core

from .errors import GuardError

SR25519 = "sr25519"
ED25519 = "ed25519"

#: Key types a citizen's hotkey may have (Forms, section 2.2).
ALLOWED_KEY_TYPES: dict[str, int] = {
    SR25519: sp_core.CRYPTO_SR25519,
    ED25519: sp_core.CRYPTO_ED25519,
}

SIGNATURE_BYTES = 64


def key_type_code(name: str) -> int:
    """The network's number for a key type name. Raises ValueError for any other type."""
    try:
        return ALLOWED_KEY_TYPES[name]
    except KeyError:
        raise ValueError(f"key type {name!r} is not allowed: use sr25519 or ed25519") from None


def key_type_name(code: int) -> str:
    """The name of a key type number. Raises ValueError for any other type."""
    for name, value in ALLOWED_KEY_TYPES.items():
        if value == code:
            return name
    raise ValueError(f"key type number {code!r} is not allowed: use sr25519 or ed25519")


def is_valid_ss58(address: Any) -> bool:
    """True when the text decodes as an account address."""
    if not isinstance(address, str) or not address:
        return False
    try:
        return len(bytes(sp_core.ss58_decode(address))) == 32
    except Exception:  # the decoder raises ValueError; anything else is also "not valid"
        return False


_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

#: DEFS r18h (review V18G L3): the SS58 address format (prefix) of the networks this code runs on: the local test
#: chains, testnet and mainnet all write the generic Substrate format 42 ("5..." addresses).
SS58_FORMAT_GENERIC = 42


def ss58_prefix(address: Any) -> int | None:
    """DEFS r18h (review V18G L3): the SS58 address format (prefix) an address is written in, or None when the text is
    not a well-formed SS58 account address (base58, a one- or two-byte prefix, a 32-byte key and a good 2-byte
    checksum). is_valid_ss58 accepts an address of ANY prefix; a signer named for a network must also be written in
    that network's format. Pure Python (hashlib blake2b); reads only."""
    import hashlib

    if not isinstance(address, str) or not address or len(address) > 64:
        return None
    number = 0
    for char in address:
        digit = _BASE58.find(char)
        if digit < 0:
            return None
        number = number * 58 + digit
    lead = len(address) - len(address.lstrip("1"))
    raw = b"\x00" * lead + (number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b"")
    if not raw:
        return None
    first = raw[0]
    if first < 64:
        prefix, size = first, 1
    elif first < 128 and len(raw) > 1:
        second = raw[1]
        prefix, size = ((first & 0x3F) << 2) | (second >> 6) | ((second & 0x3F) << 8), 2
    else:
        return None
    if len(raw) != size + 32 + 2:
        return None
    check = hashlib.blake2b(b"SS58PRE" + raw[:-2], digest_size=64).digest()[:2]
    return prefix if check == raw[-2:] else None


def public_key_of(address: str) -> bytes:
    """The 32-byte public key behind an address."""
    return bytes(sp_core.ss58_decode(address))


def account_id(address: Any) -> bytes | None:
    """DEFS fix5 (review H2 / review H1): the canonical raw 32-byte public key behind an SS58
    address of ANY prefix, or None when the text does not decode. Two encodings of one key are
    one account: identity checks compare these bytes, never the SS58 text."""
    if not isinstance(address, str) or not address:
        return None
    try:
        raw = bytes(sp_core.ss58_decode(address))
    except Exception:  # the decoder raises ValueError; anything else is also "not an address"
        return None
    return raw if len(raw) == 32 else None


def same_account(a: Any, b: Any) -> bool:
    """DEFS fix5: True when two addresses name the same account (same 32-byte public key, any
    SS58 prefix). Text that does not decode (a ledger label) matches only itself."""
    first, second = account_id(a), account_id(b)
    if first is None or second is None:
        return a is not None and a == b
    return first == second


def signature_to_hex(signature: bytes) -> str:
    return "0x" + bytes(signature).hex()


def signature_from_hex(text: str) -> bytes:
    """Parse '0x' + hex. Raises ValueError when the text is not a 64-byte signature."""
    if not isinstance(text, str) or not text.startswith("0x"):
        raise ValueError("a signature is written as 0x followed by hex")
    raw = bytes.fromhex(text[2:])
    if len(raw) != SIGNATURE_BYTES:
        raise ValueError("a signature has 64 bytes")
    return raw


def verify_signature(message: bytes, signature: bytes, ss58_address: str, key_type: str) -> bool:
    """True only when the signature is good for this message, address and key type.

    The key type comes from the caller's own records, never from the message.
    """
    try:
        code = key_type_code(key_type)
    except ValueError:
        return False
    if not isinstance(message, (bytes, bytearray)) or not isinstance(signature, (bytes, bytearray)):
        return False
    try:
        return bool(sp_core.verify(bytes(message), bytes(signature), ss58_address, code))
    except Exception:  # wrong length or bad address: not a valid signature
        return False


def sign_message(signer: Any, message: bytes) -> bytes:
    """Sign with any object that has sign(bytes) (a Keypair, or a device wrapper)."""
    signature = bytes(signer.sign(bytes(message)))
    if len(signature) != SIGNATURE_BYTES:
        raise ValueError("signer returned a signature that is not 64 bytes")
    return signature


def signer_key_type(signer: Any) -> str:
    """Key type name of a signer object (reads its crypto_type)."""
    return key_type_name(int(getattr(signer, "crypto_type")))


@dataclass(frozen=True)
class PublicSigner:
    """An address without a private key.

    A plan (dry run) needs to know who would sign and nothing more. This object has
    the shape the SDK expects of a signer, and it refuses to sign.
    """

    ss58_address: str
    crypto_type: int = sp_core.CRYPTO_SR25519

    def __post_init__(self) -> None:
        if not is_valid_ss58(self.ss58_address):
            raise ValueError("not a valid account address")

    @property
    def public_key(self) -> bytes:
        return public_key_of(self.ss58_address)

    def sign(self, payload: bytes) -> bytes:  # noqa: ARG002 - same shape as a real signer
        raise GuardError("this object holds an address only and cannot sign (dry run)")
