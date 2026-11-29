"""The write guard.

Every function in ROA that signs or sends takes a WritePermit. A permit can only
be made here, by WriteGuard.check_write(), and only when all of this is true:

1. the run is in live mode (--live). The default is dry-run;
2. the operator gave a key path for this run (--key-path);
3. the genesis hash of the connected chain is known;
4. if that chain is mainnet: the network was named on the command line as
   "finney" AND --i-understand-mainnet was given;
5. if the network is named "finney", the connected chain really is mainnet.

Mainnet is recognised by its genesis hash, not by a label, so a node address that
points at mainnet under another name is still treated as mainnet.

The guard never asks a person to confirm. A refused write raises GuardError and
nothing is signed.
"""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .config import MAINNET_GENESIS_HASH, NETWORK_FINNEY, Mode, Settings
from .errors import (
    DryRunOnly,
    GuardError,
    KeyFileRefused,
    KeyPathMissing,
    MainnetNotAcknowledged,
    UnknownChain,
)

_PERMIT_TOKEN = object()
_NOT_GIVEN = object()

#: A permit is made just before the send it covers and is good for this long.
PERMIT_MAX_AGE_SECONDS = 60.0

_HASH_32 = re.compile(r"0[xX][0-9a-fA-F]{64}")


def genesis_bytes(genesis_hash: Any) -> Optional[bytes]:
    """The 32 bytes of a block-0 hash written as 0x and 64 hex digits; None for
    anything else (no prefix, another length, bytes, None)."""
    if not isinstance(genesis_hash, str) or not _HASH_32.fullmatch(genesis_hash):
        return None
    return bytes.fromhex(genesis_hash[2:])


_MAINNET_GENESIS_BYTES = genesis_bytes(MAINNET_GENESIS_HASH)
if _MAINNET_GENESIS_BYTES is None:  # fail closed: without it no chain could be told from mainnet
    raise ImportError("the SDK's mainnet genesis hash is not a 32-byte 0x hash")


def is_mainnet_genesis(genesis_hash: Optional[str]) -> bool:
    """True only for mainnet's block-0 hash, compared as 32 bytes."""
    return genesis_bytes(genesis_hash) == _MAINNET_GENESIS_BYTES


@dataclass(frozen=True)
class WritePermit:
    """Proof that the guard allowed one kind of write for this run."""

    action: str
    network: str
    is_mainnet: bool
    genesis_hash: str
    key_path: str
    granted_at: float
    granted_monotonic: float = 0.0
    _token: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _PERMIT_TOKEN:
            raise GuardError("a WritePermit can only be made by WriteGuard.check_write()")


def require_permit(
    permit: Any,
    action: str,
    *,
    chain_genesis_hash: Any = _NOT_GIVEN,
    now: Optional[float] = None,
) -> WritePermit:
    """Check a permit inside a sending function. Raises GuardError if it is not valid.

    A permit covers one kind of write, for at most PERMIT_MAX_AGE_SECONDS. A sending
    function names the chain it is about to write to (chain_genesis_hash, read again
    at that moment): the permit then holds only for the chain the guard checked.
    """
    if not isinstance(permit, WritePermit) or permit._token is not _PERMIT_TOKEN:
        raise DryRunOnly(f"{action}: no write permit. The default mode is dry-run; nothing was sent")
    if permit.action != action:
        raise GuardError(f"permit was given for {permit.action!r}, not for {action!r}")
    age = (time.monotonic() if now is None else now) - permit.granted_monotonic
    if not 0 <= age <= PERMIT_MAX_AGE_SECONDS:
        raise GuardError(
            f"{action}: the write permit is {age:.0f} s old; a permit is good for "
            f"{PERMIT_MAX_AGE_SECONDS:.0f} s. Nothing was sent"
        )
    if chain_genesis_hash is not _NOT_GIVEN:
        written_to = genesis_bytes(chain_genesis_hash)
        if written_to is None or written_to != genesis_bytes(permit.genesis_hash):
            raise GuardError(
                f"{action}: the permit was given for another chain than the one written to. Nothing was sent"
            )
    return permit


class WriteGuard:
    """Decides whether this run may write."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings

    def check_write(self, *, action: str, chain_genesis_hash: Optional[str]) -> WritePermit:
        """Return a permit for one kind of write, or raise GuardError."""
        settings = self._settings
        if settings.mode is not Mode.LIVE:
            raise DryRunOnly(
                f"{action}: dry-run mode (the default). A plan was made; nothing was signed or sent. "
                "A real write needs --live and --key-path"
            )
        if not settings.key_path:
            raise KeyPathMissing(
                f"{action}: live mode needs --key-path, given by the operator for this run"
            )
        if genesis_bytes(chain_genesis_hash) is None:
            raise UnknownChain(
                f"{action}: the genesis hash of the connected chain is not known "
                "(or is not a 32-byte hash written as 0x and 64 hex digits)"
            )
        on_mainnet = is_mainnet_genesis(chain_genesis_hash)
        if settings.network == NETWORK_FINNEY and not on_mainnet:
            raise UnknownChain(
                f"{action}: the network is named finney but the connected chain is not mainnet"
            )
        if on_mainnet:
            if settings.network != NETWORK_FINNEY or not settings.network_explicit:
                raise MainnetNotAcknowledged(
                    f"{action}: the connected chain is mainnet. A write needs --network finney "
                    "typed on the command line"
                )
            if not settings.i_understand_mainnet:
                raise MainnetNotAcknowledged(
                    f"{action}: a write to mainnet needs the flag --i-understand-mainnet"
                )
        return WritePermit(
            action=action,
            network=settings.network,
            is_mainnet=on_mainnet,
            genesis_hash=chain_genesis_hash.lower(),
            key_path=settings.key_path,
            granted_at=time.time(),
            granted_monotonic=time.monotonic(),
            _token=_PERMIT_TOKEN,
        )

    def describe(self, chain_genesis_hash: Optional[str] = None) -> dict:
        """What the guard would say now, for a report. Never raises."""
        try:
            permit = self.check_write(action="describe", chain_genesis_hash=chain_genesis_hash)
        except GuardError as exc:
            return {"write_allowed": False, "reason": str(exc), "error": type(exc).__name__}
        return {"write_allowed": True, "is_mainnet": permit.is_mainnet, "network": permit.network}


def check_key_file(path: str) -> None:
    """The key file itself must be safe to read from. Raises KeyFileRefused.

    Refused: a symbolic link, anything but a regular file, a file other users can
    reach (mode wider than 0600), a file owned by another user. A file in systemd's
    credential folder ($CREDENTIALS_DIRECTORY, from LoadCredential=) is owned and
    guarded by systemd, so only the first checks and "no access for others" apply.
    """
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise KeyFileRefused(f"no key file can be read at the given path ({type(exc).__name__})") from None
    if stat.S_ISLNK(info.st_mode):
        raise KeyFileRefused("the key file is a symbolic link; name the file itself")
    if not stat.S_ISREG(info.st_mode):
        raise KeyFileRefused("the key path is not a regular file")
    if info.st_mode & 0o007:
        raise KeyFileRefused("other users can reach the key file (mode wider than 0600)")
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    if credentials and os.path.dirname(os.path.abspath(path)) == os.path.abspath(credentials):
        return
    if info.st_uid != os.geteuid():
        raise KeyFileRefused("the key file is not owned by the user that runs this program")
    if info.st_mode & 0o077:
        raise KeyFileRefused("the group can reach the key file (mode wider than 0600)")


def load_key_file(path: str) -> Any:
    """ROA's one key-file reader (validator and miner): checks the file, refuses a
    password-protected file (a service has no one to ask), then reads it with the
    SDK's own reader (bittensor.keyfiles.Keyfile)."""
    check_key_file(path)
    from bittensor.keyfiles import Keyfile

    keyfile = Keyfile(path)
    if keyfile.is_encrypted():
        raise KeyFileRefused(
            "the key file is password-protected; a service cannot ask for a password. Use the hotkey file."
        )
    return keyfile.get_keypair()


def _default_key_loader(path: str) -> Any:
    return load_key_file(path)


def load_operator_key(
    permit: WritePermit, *, action: str, loader: Optional[Callable[[str], Any]] = None
) -> Any:
    """Load the signing key from the path the operator gave. Needs a valid permit.

    The key is returned to the caller and kept nowhere else. Its address may be
    logged; the key never is.
    """
    checked = require_permit(permit, action)
    return (loader or _default_key_loader)(checked.key_path)
