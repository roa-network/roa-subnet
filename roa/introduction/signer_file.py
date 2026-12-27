"""Clerk key loader from a 0600 file (clerk.py config plug-in `signer_loader`, default).

load_signer(path) -> ClerkKey with .address, .key_type and .sign(bytes) -> "0x" + 128 hex, the
interface register.py uses (seal(..., signer=clerk.address, key_type=clerk.key_type, sign=clerk.sign)).

File: JSON, either {"key_type": "sr25519"|"ed25519", "secret_seed": "0x<64 hex>"} or an
unencrypted SDK keyfile ({"secretSeed": "0x...", ...}, treated as sr25519). An encrypted keyfile
is refused (decrypting needs a password; not done here). If the file names "ss58Address", the
derived address must equal it.

Refused: a missing path, a symlink, not a regular file, another owner, any group/other bit.
No key material is ever logged, printed, put in an error text or in repr(); errors carry a code
and a fixed text only. The keypair is built by bittensor.sp_core (lazy, as roa/common/testing.py).
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable

from .errors import IntroError

_SEED_RE = re.compile(r"0x[0-9a-fA-F]{64}")
KEY_TYPES = ("sr25519", "ed25519")


def _default_keypair(seed: bytes, key_type: str) -> Any:
    from bittensor import sp_core  # lazy: the network's own key code

    from roa.common.keys import key_type_code

    return sp_core.Keypair.create_from_seed(seed, crypto_type=key_type_code(key_type))


def _refuse(detail: str) -> IntroError:
    return IntroError("clerk-signer-missing", detail)


class ClerkKey:
    __slots__ = ("_kp", "address", "key_type")

    def __init__(self, keypair: Any, key_type: str) -> None:
        self._kp = keypair
        self.address = str(keypair.ss58_address)
        self.key_type = key_type

    def sign(self, message: bytes) -> str:
        try:  # CLERK FIX1: SDK errors never escape with their own text
            sig = bytes(self._kp.sign(bytes(message)))
        except Exception:
            raise _refuse("signing failed") from None
        if len(sig) != 64:
            raise _refuse("signature is not 64 bytes")
        return "0x" + sig.hex()

    def __repr__(self) -> str:
        return f"ClerkKey(address={self.address!r}, key_type={self.key_type!r})"

    __str__ = __repr__

    def __reduce__(self):  # never pickled / copied out
        raise TypeError("ClerkKey cannot be serialized")


def check_file(path: Path) -> None:
    """CLERK FIX2: no stat-then-open; O_NOFOLLOW open + fstat on that descriptor."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise _refuse("key file missing or a symlink") from None
    try:
        check_stat(os.fstat(fd))
    finally:
        os.close(fd)


def check_stat(st: os.stat_result) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise _refuse("key file must be a regular file (no symlink)")
    if st.st_uid != os.geteuid():
        raise _refuse("key file must be owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o600:  # CLERK FIX2: exactly 0600 (0400/0000 refused too)
        raise _refuse("key file mode must be exactly 600")


def load_signer(path: str | os.PathLike[str], *,
                keypair_factory: Callable[[bytes, str], Any] = _default_keypair) -> ClerkKey:
    p = Path(path)
    try:  # CLERK FIX2: the only check is on the opened descriptor (no separate path stat)
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise _refuse("key file cannot be opened (symlink or missing)") from None
    try:
        check_stat(os.fstat(fd))
        with os.fdopen(fd, "rb") as h:
            fd = -1
            raw = json.loads(h.read())
    except (OSError, ValueError):
        raise _refuse("key file is not readable JSON (encrypted keyfiles are refused)") from None
    finally:
        if fd >= 0:
            os.close(fd)
    if not isinstance(raw, dict):
        raise _refuse("key file must hold a JSON object")
    seed_hex = raw.get("secret_seed", raw.get("secretSeed"))
    expect = raw.get("ss58Address")
    key_type = raw.get("key_type", "sr25519")
    if key_type not in KEY_TYPES:
        raise _refuse("key_type must be sr25519 or ed25519")
    if not isinstance(seed_hex, str) or not _SEED_RE.fullmatch(seed_hex):
        raise _refuse("key file has no 32-byte seed")
    try:
        kp = keypair_factory(bytes.fromhex(seed_hex[2:]), key_type)
    except Exception:
        raise _refuse("key could not be built from the file") from None
    finally:
        seed_hex = None
        raw = None
    key = ClerkKey(kp, key_type)
    if expect is not None and expect != key.address:
        raise _refuse("derived address != ss58Address in the key file")
    return key
