"""The validator's intake: the task board and the receipt of work.

The miner's side of three exchanges was written first, and
marked their formats as a proposal (CODE-STATUS.md, "Proposed interfaces", 2 and 3):

    the board lists the open tasks        GET  /v1/tasks/open
    a citizen claims one                  POST /v1/tasks/{task_id}/claim
    a citizen hands in a work record      POST /v1/work

This module is the validator's side of the same exchanges, built on the same record
code (roa.miner.records), so the two sides cannot drift apart. It holds no HTTP code:
the caller says who is asking. Over HTTP that identity comes from the signed request
(roa.validator.intake_http); in one process it is given directly (DirectBoard below,
used by the one-command demo and by tests).

What the intake decides, and what it does not:

- It accepts a work record when the form is right, the citizen signed it, the task is
  known and was claimed by that citizen, and the deadline has not passed. It answers
  with a signed receipt (status "received" or "refused", with the reason).
- For a tier A task it runs the program check for the task's kind. The value that
  counts is the posted value of the task times the citizen's share, when the check
  passes; otherwise zero. A task counts for one citizen only: the one who claimed it.
- It does not grade tier B or C (that needs the Judge Panel or a jury), and it does
  not check Treasury receipts or attestations. Such claims are kept in the record and
  count USD 0 here. [open item, see CODE-STATUS.md]

The intake signs task offers and receipts with one key, the board key. In the demo
that is the Validator Operator's key. [A: the Papers do not name the key; the miner's
settings call it the validator hotkey.]
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

from roa.common.errors import RoaError
from roa.common.keys import signer_key_type
from roa.miner import evidence as ev
from roa.miner.errors import BoardError
from roa.miner.records import (
    DOMAIN_RECEIPT,
    DOMAIN_TASK,
    RECEIPT_SCHEMA,
    TASK_SCHEMA,
    Envelope,
    RecordError,
    check_task,
    parse_envelope,
    seal,
    verify_receipt,
    verify_task,
    verify_work,
)
from roa.miner.worker import REF_DIGEST_KIND, check_digest_delivery

Checker = Callable[[Mapping[str, Any], str], bool]
"""(task, delivery text) -> True when the delivery passes the program check."""


def _check_digest(task: Mapping[str, Any], delivery_text: str) -> bool:
    return check_digest_delivery(task["task_text"], delivery_text)


DEFAULT_CHECKERS: dict[str, Checker] = {REF_DIGEST_KIND: _check_digest}
"""Program checks by task kind. Tier A tasks may only be posted for these kinds."""

REASON_LIMIT = 500


class IntakeError(RoaError):
    """The request cannot be taken, for a reason given in plain words."""


class NotACitizen(IntakeError):
    """The caller's hotkey is not on the citizens' register."""


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise IntakeError("the clock must give a time with a time zone")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def work_value(
    task: Mapping[str, Any],
    record: Mapping[str, Any],
    checkers: Optional[Mapping[str, Checker]] = None,
) -> tuple[Optional[bool], int, str]:
    """What one work record on one task is worth here, in whole US cents.

    Returns (checked, cents, note). 'checked' is None when no program check applies
    (tier B or C, or a kind without a check), otherwise the result of the check.
    Both the intake and the rebuild of a day from its evidence file call this one
    function, so that anyone who repeats the day gets the same cents.
    """
    table = DEFAULT_CHECKERS if checkers is None else checkers
    if task["tier"] != "A":
        return None, 0, "tier B and tier C work is not graded by this intake"
    checker = table.get(task["kind"])
    if checker is None:
        return None, 0, "there is no program check for this kind of task"
    text = record["delivery"]["text"]
    if not isinstance(text, str) or not checker(task, text):
        return False, 0, "the delivery failed the program check"
    claims = [
        item
        for item in record["usd_evidence"]
        if item["kind"] == ev.KIND_TASK_VALUE
        and item["task_id"] == task["task_id"]
        and item["posted_value_cents"] == task["posted_value_cents"]
        and item["task_sha256"] == record["task_sha256"]
    ]
    if not claims:
        return True, 0, "the record does not claim the posted value of this task"
    cents = task["posted_value_cents"] * record["share_bp"] // 10_000
    others = len(record["usd_evidence"]) - len(claims)
    note = "" if others == 0 else "other claims in the record are kept and count USD 0 here"
    return True, cents, note


@dataclass
class TaskEntry:
    """One task on the board."""

    envelope: Envelope
    task: dict[str, Any]
    claimed_by: Optional[str] = None
    claimed_utc: Optional[str] = None


@dataclass(frozen=True)
class WorkEntry:
    """One work record that was taken, with its receipt and what it counts for."""

    envelope: Envelope
    record: dict[str, Any]
    receipt: Envelope
    checked: Optional[bool]
    verified_cents: int
    note: str


class Intake:
    """The board and the intake of one validator, held in memory.

    'key_type_of' answers the key type of a citizen's hotkey, or None when the hotkey
    is not a citizen (roa.registry.store.Registry.key_type_of does exactly this).
    """

    def __init__(
        self,
        *,
        netuid: int,
        signer: Any,
        key_type_of: Callable[[str], Optional[str]],
        clock: Callable[[], datetime] = _utc_now,
        checkers: Optional[Mapping[str, Checker]] = None,
    ) -> None:
        if isinstance(netuid, bool) or not isinstance(netuid, int) or netuid < 0:
            raise IntakeError("the subnet number must be a whole number")
        self.netuid = netuid
        self._signer = signer
        self._key_type_of = key_type_of
        self._clock = clock
        self.checkers: dict[str, Checker] = dict(DEFAULT_CHECKERS if checkers is None else checkers)
        self.tasks: dict[str, TaskEntry] = {}
        self.work: dict[tuple[str, str], WorkEntry] = {}
        self.refused: list[dict[str, Any]] = []

    # -- who signs ---------------------------------------------------------------

    @property
    def hotkey(self) -> str:
        """The board key's public address. Miners trust receipts signed by it."""
        return self._signer.ss58_address

    @property
    def key_type(self) -> str:
        return signer_key_type(self._signer)

    def _now(self) -> str:
        return _stamp(self._clock())

    def _citizen(self, caller: str) -> str:
        key_type = self._key_type_of(caller) if isinstance(caller, str) else None
        if key_type is None:
            raise NotACitizen("only a citizen may use the board")
        return key_type

    # -- the board ---------------------------------------------------------------

    def post_task(
        self,
        *,
        task_id: str,
        kind: str,
        title: str,
        task_text: str,
        rubric_text: str,
        posted_value_cents: int,
        deadline_utc: str,
        tier: str = "A",
        data_public: bool = True,
    ) -> Envelope:
        """Sign a task offer and put it on the board."""
        record = {
            "schema": TASK_SCHEMA,
            "netuid": self.netuid,
            "task_id": task_id,
            "kind": kind,
            "title": title,
            "task_text": task_text,
            "rubric_text": rubric_text,
            "posted_value_cents": posted_value_cents,
            "tier": tier,
            "deadline_utc": deadline_utc,
            "issuer_hotkey": self.hotkey,
            "data_public": data_public,
        }
        try:
            check_task(record)
        except RecordError as exc:
            raise IntakeError(f"the task is not in the published form: {exc}") from None
        if tier == "A" and kind not in self.checkers:
            raise IntakeError("a tier A task needs a program check for its kind")
        if task_id in self.tasks:
            raise IntakeError("a task with this id is already on the board")
        envelope = seal(record, DOMAIN_TASK, self._signer)
        self.tasks[task_id] = TaskEntry(envelope=envelope, task=record)
        return envelope

    def open_tasks(self, caller: str) -> list[dict[str, Any]]:
        """Signed offers that nobody has claimed and whose deadline has not passed."""
        self._citizen(caller)
        now = self._now()
        return [
            entry.envelope.to_dict()
            for entry in self.tasks.values()
            if entry.claimed_by is None and entry.task["deadline_utc"] > now
        ]

    def claim(self, caller: str, task_id: str) -> tuple[bool, str]:
        """One citizen per task. Asking again for one's own task is not an error."""
        self._citizen(caller)
        entry = self.tasks.get(task_id) if isinstance(task_id, str) else None
        if entry is None:
            return False, "no such task"
        now = self._now()
        if entry.task["deadline_utc"] <= now:
            return False, "the deadline has passed"
        if entry.claimed_by == caller:
            return True, ""
        if entry.claimed_by is not None:
            return False, "taken by another citizen"
        entry.claimed_by = caller
        entry.claimed_utc = now
        return True, ""

    # -- the intake of work ------------------------------------------------------

    def _receipt(self, envelope: Envelope, status: str, reason: str) -> Envelope:
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "work_sha256": envelope.payload_sha256,
            "received_utc": self._now(),
            "status": status,
            "reason": reason[:REASON_LIMIT],
        }
        return seal(receipt, DOMAIN_RECEIPT, self._signer)

    def _refuse(self, envelope: Envelope, record: Mapping[str, Any], reason: str) -> Envelope:
        receipt = self._receipt(envelope, "refused", reason)
        self.refused.append(
            {
                "work_sha256": envelope.payload_sha256,
                "task_id": record["task_id"],
                "citizen_hotkey": record["citizen_hotkey"],
                "reason": reason,
            }
        )
        return receipt

    def submit(self, caller: str, data: Any) -> Envelope:
        """Take one signed work record; answer with a signed receipt.

        Raises RecordError when the record is not in the published form or its
        signature is bad, and IntakeError when the caller may not hand it in. A
        record that is in good form but cannot be counted gets a "refused" receipt.
        """
        key_type = self._citizen(caller)
        envelope = data if isinstance(data, Envelope) else parse_envelope(data)
        if envelope.signer != caller:
            raise IntakeError("the work record is signed by another hotkey than the one that sent it")
        record = verify_work(envelope, key_type=key_type, netuid=self.netuid)
        key = (record["task_id"], caller)
        known = self.work.get(key)
        if known is not None:
            if known.envelope.payload_sha256 == envelope.payload_sha256:
                return known.receipt  # the same record again: the same receipt
            return self._refuse(envelope, record, "a different record for this task was already taken")
        entry = self.tasks.get(record["task_id"])
        now = self._now()
        if entry is None:
            return self._refuse(envelope, record, "no such task")
        if record["task_sha256"] != entry.envelope.payload_sha256:
            return self._refuse(envelope, record, "the record names another task text than the one posted")
        if entry.claimed_by != caller:
            return self._refuse(envelope, record, "the task is not claimed by this citizen")
        if now > entry.task["deadline_utc"] or record["created_utc"] > entry.task["deadline_utc"]:
            return self._refuse(envelope, record, "the deadline has passed")
        checked, cents, note = work_value(entry.task, record, self.checkers)
        receipt = self._receipt(envelope, "received", note)
        self.work[key] = WorkEntry(
            envelope=envelope,
            record=record,
            receipt=receipt,
            checked=checked,
            verified_cents=cents,
            note=note,
        )
        return receipt

    # -- what goes into the day's evidence file -----------------------------------

    def day_records(self) -> dict[str, Any]:
        """Signed offers and signed work with receipts, in the order they arrived."""
        return {
            "tasks": [entry.envelope.to_dict() for entry in self.tasks.values()],
            "work": [
                {"envelope": entry.envelope.to_dict(), "receipt": entry.receipt.to_dict()}
                for entry in self.work.values()
            ],
        }

    def value_by_citizen(self) -> dict[str, int]:
        """Verified US cents per citizen for the records taken so far."""
        totals: dict[str, int] = {}
        for (_task_id, citizen), entry in self.work.items():
            totals[citizen] = totals.get(citizen, 0) + entry.verified_cents
        return totals


def _over_the_wire(value: Any) -> Any:
    """What the other side would get after the value went through JSON."""
    return json.loads(json.dumps(value))


class DirectBoard:
    """The board, for a citizen that runs in the same process as the intake.

    It has the three methods that roa.miner.agent.MinerAgent calls on its board
    (open_tasks, claim, submit) and makes the same checks on what comes back as the
    HTTP client does (roa.miner.client.BoardClient). Records cross as JSON, as they
    would over the network.
    """

    def __init__(self, intake: Intake, citizen_hotkey: str) -> None:
        self._intake = intake
        self._citizen = citizen_hotkey

    def open_tasks(self) -> list[tuple[Envelope, dict[str, Any]]]:
        try:
            offers = _over_the_wire(self._intake.open_tasks(self._citizen))
        except IntakeError as exc:
            raise BoardError(str(exc)) from None
        result: list[tuple[Envelope, dict[str, Any]]] = []
        for raw in offers:
            try:
                envelope = parse_envelope(raw)
                if envelope.signer != self._intake.hotkey:
                    continue
                task = verify_task(envelope, key_type=self._intake.key_type, netuid=self._intake.netuid)
            except RecordError:
                continue
            result.append((envelope, task))
        return result

    def claim(self, task_id: str) -> tuple[bool, str]:
        try:
            return self._intake.claim(self._citizen, task_id)
        except IntakeError as exc:
            raise BoardError(str(exc)) from None

    def submit(self, work: Envelope) -> tuple[Envelope, dict[str, Any]]:
        try:
            answer = self._intake.submit(self._citizen, _over_the_wire(work.to_dict()))
        except (IntakeError, RecordError) as exc:
            raise BoardError(f"the validator did not take the work record: {exc}") from None
        try:
            envelope = parse_envelope(_over_the_wire(answer.to_dict()))
            receipt = verify_receipt(
                envelope,
                key_type=self._intake.key_type,
                validator_hotkey=self._intake.hotkey,
                work_sha256=work.payload_sha256,
            )
        except RecordError as exc:
            raise BoardError(f"the receipt could not be checked: {exc}") from None
        return envelope, receipt
