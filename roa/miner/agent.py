"""The loop of the reference miner: take a task, do it, sign the record, send it.

Default mode: nothing is claimed and nothing is sent. step() works on the offers the
miner already holds, signs the work records and keeps them on file, so an operator
can read exactly what would go out. step(send=True) also claims tasks on the board
and sends the signed records; the validator's signed receipt is checked and kept.

Sending a work record is a signed HTTP request to the validator. It is not a chain
transaction and it moves no money.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping

from roa.common.errors import RoaError
from roa.miner import evidence as ev
from roa.miner.config import MinerConfig
from roa.miner.errors import BoardError

if TYPE_CHECKING:  # the HTTP client is needed for typing only; any board with the same
    from roa.miner.client import BoardClient  # three methods works (see roa.validator.intake)
from roa.miner.records import (
    DOMAIN_WORK,
    WORK_SCHEMA,
    Envelope,
    RecordError,
    build_delivery,
    check_work,
    parse_envelope,
    seal,
    verify_task,
)
from roa.miner.store import STATE_CLAIMED, STATE_DECLINED, STATE_DONE, STATE_FAILED, STATE_OFFERED, MinerStore
from roa.miner.worker import WorkError, Worker


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def decide_offer(task: Mapping[str, Any], config: MinerConfig, store: MinerStore, worker: Worker, now: datetime) -> tuple[bool, str]:
    """Would this miner take the task? Returns (yes or no, a short reason)."""
    if task["netuid"] != config.netuid:
        return False, "another subnet"
    if config.kinds and task["kind"] not in config.kinds:
        return False, "task kind not accepted"
    if not worker.can_do(task):
        return False, "the worker cannot do this kind"
    if task["posted_value_cents"] < config.min_value_cents:
        return False, "posted value below the miner's minimum"
    if task["deadline_utc"] <= _stamp(now):
        return False, "deadline has passed"
    held = store.count(STATE_OFFERED) + store.count(STATE_CLAIMED)
    if held >= config.max_open_tasks and store.get(task["task_id"]) is None:
        return False, "the miner holds its maximum of open tasks"
    return True, "accepted"


class MinerAgent:
    def __init__(
        self,
        config: MinerConfig,
        signer: Any,
        store: MinerStore,
        worker: Worker,
        board: "BoardClient | None" = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
        nonce: Callable[[], str] = lambda: secrets.token_hex(16),
    ):
        self.config = config
        self.signer = signer
        self.store = store
        self.worker = worker
        self.board = board
        self._clock = clock
        self._nonce = nonce

    @property
    def hotkey(self) -> str:
        return str(self.signer.ss58_address)

    # -- intake -------------------------------------------------------------

    def consider(self, envelope: Envelope) -> tuple[bool, str]:
        """Check a signed task offer and keep it if this miner takes it."""
        key_type = self.config.trusted.get(envelope.signer)
        if key_type is None:
            return False, "the issuer is not a hotkey this miner trusts"
        task = verify_task(envelope, key_type=key_type, netuid=self.config.netuid)
        accepted, reason = decide_offer(task, self.config, self.store, self.worker, self._clock())
        if not accepted:
            return False, reason
        fresh = self.store.add_offer(task["task_id"], envelope.payload_sha256, json.dumps(envelope.to_dict(), sort_keys=True))
        if not fresh:
            known = self.store.get(task["task_id"])
            if known is not None and known.task_sha256 != envelope.payload_sha256:
                return False, "a different task with this id is already on file"
            return True, "already on file"
        return True, "accepted"

    def pull(self) -> dict[str, int]:
        """Read the board's open tasks and keep the ones this miner takes."""
        if self.board is None:
            return {"seen": 0, "kept": 0}
        seen = kept = 0
        for envelope, _task in self.board.open_tasks():
            seen += 1
            try:
                accepted, reason = self.consider(envelope)
            except RecordError:
                continue
            kept += accepted and reason == "accepted"
        return {"seen": seen, "kept": kept}

    # -- work ---------------------------------------------------------------

    def build_record(self, task: Mapping[str, Any], task_sha256: str, delivery_text: str, media_type: str) -> dict[str, Any]:
        """The work record for one task: the delivery, the dollar evidence, the declarations."""
        items = [ev.task_posted_value(task["task_id"], task["posted_value_cents"], task_sha256)]
        for raw in self.store.claimed_receipts(task["task_id"]):
            item = json.loads(raw)
            ev.check_evidence(item)
            items.append(item)
        record = {
            "schema": WORK_SCHEMA,
            "netuid": self.config.netuid,
            "task_id": task["task_id"],
            "task_sha256": task_sha256,
            "citizen_hotkey": self.hotkey,
            "submission_nonce": self._nonce(),
            "created_utc": _stamp(self._clock()),
            "share_bp": 10_000,
            "delivery": build_delivery(delivery_text, media_type=media_type),
            "usd_evidence": items,
            "declarations": {"self_funded": False, "related_payer_refs": [], "data_public": bool(task["data_public"])},
        }
        return check_work(record)

    def work_one(self, task_id: str) -> Envelope:
        """Do one task and keep the signed record. Raises when the task cannot be done."""
        row = self.store.get(task_id)
        if row is None:
            raise KeyError(task_id)
        if row.work_envelope is not None:
            return parse_envelope(row.work_envelope)
        task_envelope = parse_envelope(row.task_envelope)
        task = task_envelope.record()
        result = self.worker.run(task)
        record = self.build_record(task, row.task_sha256, result.text, result.media_type)
        envelope = seal(record, DOMAIN_WORK, self.signer)
        self.store.save_work(task_id, envelope.payload_sha256, json.dumps(envelope.to_dict(), sort_keys=True))
        return envelope

    def send_one(self, task_id: str) -> dict[str, Any]:
        """Send the signed record of one task and keep the validator's receipt."""
        if self.board is None:
            raise BoardError("no board is configured")
        row = self.store.get(task_id)
        if row is None or row.work_envelope is None:
            raise KeyError(task_id)
        work = parse_envelope(row.work_envelope)
        receipt_envelope, receipt = self.board.submit(work)
        note = receipt["reason"] if receipt["status"] == "refused" else ""
        self.store.save_receipt(task_id, json.dumps(receipt_envelope.to_dict(), sort_keys=True), note=note)
        return receipt

    def step(self, send: bool = False) -> dict[str, Any]:
        """One round. With send=False (the default) nothing is claimed and nothing is sent."""
        summary: dict[str, Any] = {"send": send, "pulled": {"seen": 0, "kept": 0}, "worked": [], "sent": [], "failed": []}
        if self.board is not None:
            try:
                summary["pulled"] = self.pull()
            except BoardError as exc:
                summary["failed"].append({"task_id": None, "step": "pull", "error": str(exc)})
        for row in self.store.by_state(STATE_OFFERED):
            task = parse_envelope(row.task_envelope).record()
            if task["deadline_utc"] <= _stamp(self._clock()):
                self.store.set_state(row.task_id, STATE_DECLINED, "deadline has passed")
                continue
            if send:
                try:
                    claimed, reason = self.board.claim(row.task_id) if self.board else (False, "no board is configured")
                except BoardError as exc:
                    summary["failed"].append({"task_id": row.task_id, "step": "claim", "error": str(exc)})
                    continue
                if not claimed:
                    self.store.set_state(row.task_id, STATE_DECLINED, f"claim refused: {reason}")
                    continue
                self.store.set_state(row.task_id, STATE_CLAIMED)
            try:
                self.work_one(row.task_id)
                summary["worked"].append(row.task_id)
            except (WorkError, RoaError) as exc:
                self.store.set_state(row.task_id, STATE_FAILED, str(exc))
                summary["failed"].append({"task_id": row.task_id, "step": "work", "error": str(exc)})
        if send:
            for row in self.store.by_state(STATE_DONE):
                try:
                    receipt = self.send_one(row.task_id)
                    summary["sent"].append({"task_id": row.task_id, "status": receipt["status"]})
                except BoardError as exc:
                    summary["failed"].append({"task_id": row.task_id, "step": "send", "error": str(exc)})
        return summary
