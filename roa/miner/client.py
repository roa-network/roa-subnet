"""HTTP client for the validator's task board. Every request is signed for the validator.

Signing follows the network's own recipe for httpx (docs guide "signed requests",
bittensor.http_auth, format btauth/1): the method, the raw path with its query, and
the SHA-256 of the body are signed, together with the receiver's address and a fresh
nonce. A request signed for one validator cannot be replayed to another.

Routes this client expects on the board (a proposal, marked [A]):

    GET  /v1/tasks/open             -> {"tasks": [<signed task envelope>, ...]}
    POST /v1/tasks/{task_id}/claim  -> {"claimed": true|false, "reason": "..."}
    POST /v1/work                   body: signed work envelope
                                    -> signed receipt envelope

Nothing the board sends is trusted until its signature is checked against the
validator hotkey this miner was configured with.
"""

from __future__ import annotations

import json
from typing import Any, Generator

import httpx

from roa.common.http_signing import sign_request
from roa.miner.config import MinerConfig
from roa.miner.errors import BoardError  # re-exported: the same class as before
from roa.miner.records import Envelope, RecordError, parse_envelope, verify_receipt, verify_task

MAX_REPLY_BYTES = 2 * 1024 * 1024
MAX_TASKS_PER_PULL = 200

__all__ = ["BoardClient", "BoardError", "HotkeyAuth", "MAX_REPLY_BYTES", "MAX_TASKS_PER_PULL"]


class HotkeyAuth(httpx.Auth):
    """Sign each outgoing request with the hotkey, bound to one receiver."""

    requires_request_body = True

    def __init__(self, signer: Any, receiver_ss58: str):
        self._signer = signer
        self._receiver = receiver_ss58

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        headers = sign_request(
            self._signer,
            method=request.method,
            path=request.url.raw_path.decode("ascii"),
            body=request.content,
            receiver_ss58=self._receiver,
        )
        request.headers.update(headers)
        yield request


class BoardClient:
    def __init__(self, config: MinerConfig, signer: Any, http: httpx.Client | None = None, timeout: float = 30.0):
        self._config = config
        self._auth = HotkeyAuth(signer, config.validator_hotkey)
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=False)

    def _send(self, method: str, path: str, body: bytes | None = None) -> Any:
        url = self._config.validator_url + path
        try:
            response = self._http.request(
                method, url, content=body, auth=self._auth, headers={"Content-Type": "application/json"} if body is not None else None
            )
        except httpx.HTTPError as exc:
            raise BoardError(f"the board could not be reached ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise BoardError(f"the board answered {response.status_code}")
        if len(response.content) > MAX_REPLY_BYTES:
            raise BoardError("the board's answer is too large")
        try:
            return response.json()
        except ValueError:
            raise BoardError("the board's answer is not JSON") from None

    def open_tasks(self) -> list[tuple[Envelope, dict[str, Any]]]:
        """Open tasks, each with its signed envelope. Offers with a bad signature are dropped."""
        data = self._send("GET", "/v1/tasks/open")
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
            raise BoardError("the board's task list has an unexpected form")
        result: list[tuple[Envelope, dict[str, Any]]] = []
        for raw in data["tasks"][:MAX_TASKS_PER_PULL]:
            try:
                envelope = parse_envelope(raw)
                if envelope.signer != self._config.validator_hotkey:
                    continue
                task = verify_task(envelope, key_type=self._config.validator_key_type, netuid=self._config.netuid)
            except RecordError:
                continue
            result.append((envelope, task))
        return result

    def claim(self, task_id: str) -> tuple[bool, str]:
        data = self._send("POST", f"/v1/tasks/{task_id}/claim", b"{}")
        if not isinstance(data, dict) or not isinstance(data.get("claimed"), bool):
            raise BoardError("the board's claim answer has an unexpected form")
        return data["claimed"], str(data.get("reason") or "")

    def submit(self, work: Envelope) -> tuple[Envelope, dict[str, Any]]:
        """Send a signed work record. Returns the validator's signed receipt, checked."""
        data = self._send("POST", "/v1/work", work.to_bytes())
        try:
            receipt_envelope = parse_envelope(data)
            receipt = verify_receipt(
                receipt_envelope,
                key_type=self._config.validator_key_type,
                validator_hotkey=self._config.validator_hotkey,
                work_sha256=work.payload_sha256,
            )
        except RecordError as exc:
            raise BoardError(f"the receipt is not valid: {exc}") from None
        return receipt_envelope, receipt
