"""Signed HTTP requests in the network's own format, "btauth/1" (bittensor.http_auth).

Checked against the installed package (bittensor 11.3.2, http_auth.py):

- sign(wallet, *, method, path, body=b"", receiver_ss58=None, nonce_ns=None) returns
  the headers X-Bittensor-Version, -Hotkey, -Nonce, -Signature, -Receiver, and
  X-Bittensor-Crypto for a key that is not sr25519.
- verify(headers, body, *, method, path, self_hotkey_ss58, expected_crypto_type,
  max_age, allowed_skew, require_receiver, nonce_store, now_ns) returns a Caller or
  raises an AuthError (MalformedAuth, WrongReceiver, StaleRequest, BadSignature,
  ReplayedRequest).
- The key type of the sender must come from the receiver's own records. A request
  header never decides it.

This module adds one thing: the sender's key type is looked up in OUR registry
before the SDK is called, and a sender that is not in the registry is refused.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from bittensor import http_auth

from .errors import RoaError
from .keys import is_valid_ss58, key_type_code

AuthError = http_auth.AuthError
Caller = http_auth.Caller

HEADER_HOTKEY = http_auth.HEADER_HOTKEY


class UnknownSender(RoaError):
    """The sending hotkey is not in the records of this service."""


def sign_request(
    signer: Any,
    *,
    method: str,
    path: str,
    body: bytes = b"",
    receiver_ss58: str,
    nonce_ns: Optional[int] = None,
) -> dict[str, str]:
    """Headers for one request, signed for one receiver.

    The receiver is always named: a request signed for one service cannot be
    replayed to another.
    """
    if not is_valid_ss58(receiver_ss58):
        raise ValueError("receiver_ss58 is not a valid address")
    return dict(
        http_auth.sign(
            signer,
            method=method,
            path=path,
            body=body,
            receiver_ss58=receiver_ss58,
            nonce_ns=nonce_ns,
        )
    )


@dataclass
class RequestVerifier:
    """Checks incoming requests for one receiving hotkey.

    key_type_of(address) returns "sr25519" or "ed25519" for a sender this service
    knows (for example from the Citizen Registry), and None for anyone else.
    """

    self_hotkey_ss58: str
    key_type_of: Callable[[str], Optional[str]]
    max_age: float = http_auth.DEFAULT_MAX_AGE
    allowed_skew: float = http_auth.DEFAULT_ALLOWED_SKEW
    nonce_store: Any = None

    def __post_init__(self) -> None:
        if not is_valid_ss58(self.self_hotkey_ss58):
            raise ValueError("self_hotkey_ss58 is not a valid address")
        if self.nonce_store is None:
            # Kept at least as long as the freshness window, as the SDK requires.
            retention = max(60.0, self.max_age + self.allowed_skew)
            self.nonce_store = http_auth.InMemoryNonceStore(retention=retention)

    def verify(
        self,
        headers: Mapping[str, str],
        body: bytes,
        *,
        method: str,
        path: str,
        now_ns: Optional[int] = None,
    ) -> Caller:
        """Return the Caller, or raise UnknownSender or an AuthError."""
        lowered = {str(key).lower(): value for key, value in headers.items()}
        sender = lowered.get(HEADER_HOTKEY.lower())
        if not sender:
            raise http_auth.MalformedAuth(f"missing {HEADER_HOTKEY}")
        key_type = self.key_type_of(sender)
        if key_type is None:
            raise UnknownSender("the sending hotkey is not known to this service")
        return http_auth.verify(
            headers,
            body,
            method=method,
            path=path,
            self_hotkey_ss58=self.self_hotkey_ss58,
            expected_crypto_type=key_type_code(key_type),
            max_age=self.max_age,
            allowed_skew=self.allowed_skew,
            require_receiver=True,
            nonce_store=self.nonce_store,
            now_ns=now_ns,
        )
