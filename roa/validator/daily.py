"""A day of the Republic, rebuilt from its evidence file.

The rule this module serves (Incentive Mechanism, 08, and
docs/14, step 6): the day's evidence is frozen and its hash is written on the chain
BEFORE the ranking is computed, and anyone can take the published evidence file and
compute the same scores, the same ranking and the same weight vector.

The evidence file (schema roa.evidence/1) is canonical JSON. It holds:

- the day, the subnet, the owner UID, the scoring parameters and their hash;
- the board key that signed the day's task offers and receipts;
- one row per citizen with the public facts the ranking needs (UID, citizen number,
  Oath block, founder-run, suspended, forms on file), what the citizen carries in
  from the earlier days of each window, and its smoothed score of the day before;
- the signed task offers, the signed work records and the signed receipts;
- the day's liveness challenge and the signed answers (the duty of the day).

'rebuild' checks every signature again, runs the program check of every tier A
delivery again, and computes value, duties, scores, ranking and vector with the same
functions the validator uses (roa.validator.scoring, roa.validator.ranking). A record
that does not pass counts zero and is named in the notes; it never raises the value.

The operator group of a citizen. During the founding period there is no limit of
seats per operator, so a row needs no group. After the founding period the limit of
4 seats per operator applies, and every row carries "operator_group": an opaque value
of 64 hex digits (the Keeper derives it, for example as the SHA-256 of a salt and the
operator's Registry id) that names no one but lets anyone apply the limit in a
rebuild. Without it the Keeper's own validator could not rebuild the published
vector once the limit binds. [A]

A rest day is refused while a penalty or a suspension runs (section 3.5): resting
must not switch a sanction off.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Mapping, Optional, Sequence

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex, sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import ALLOWED_KEY_TYPES, is_valid_ss58
from roa.common.merkle import merkle_root
from roa.governance.anchor import KIND_DAY_EVIDENCE, AnchorPayload
from roa.miner.records import RecordError, parse_envelope, verify_liveness, verify_receipt, verify_task, verify_work
from roa.validator.intake import Checker, work_value
from roa.validator.ranking import CitizenStanding, DayResult, build_day, seat_limits
from roa.validator.scoring import (
    PENALTY_NONE,
    PENALTY_SCORE,
    PENALTY_SUSPENDED,
    CitizenDay,
    DayScore,
    ScoringParams,
    score_day,
)

PENALTIES = (PENALTY_NONE, PENALTY_SCORE, PENALTY_SUSPENDED)

EVIDENCE_SCHEMA = "roa.evidence/1"

VALUE_WINDOW_DAYS = 30
COMMONS_WINDOW_DAYS = 7
DUTY_WINDOW_DAYS = 14

CITIZEN_ROW_FIELDS = (
    "hotkey",
    "uid",
    "citizen_number",
    "key_type",
    "oath_block",
    "oath_position",
    "founder_run",
    "suspended",
    "forms_on_file",
    "set_weights_recently",
    "rest_day",
    "penalty",
    "commons_points",
    "carried_value_cents",
    "carried_duties_due",
    "carried_duties_met",
    "previous_q",
)

#: Fields a row may carry in addition; required after the founding period.
OPTIONAL_ROW_FIELDS = ("operator_group",)

TOP_FIELDS = (
    "schema",
    "netuid",
    "day",
    "day_number",
    "founding_period",
    "owner_uid",
    "version_key",
    "params",
    "params_sha256",
    "board",
    "citizens",
    "tasks",
    "work",
    "liveness",
    "previous_evidence_sha256",
)


class EvidenceError(RoaError):
    """The evidence file is not in the published form."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def _whole(value: Any, name: str, low: int = 0) -> int:
    _need(isinstance(value, int) and not isinstance(value, bool) and value >= low, f"{name} must be a whole number, at least {low}")
    return value


def params_from_dict(data: Mapping[str, Any]) -> ScoringParams:
    """The scoring parameters as written by ScoringParams.to_dict()."""
    try:
        return ScoringParams(**{name: Fraction(str(value)) for name, value in dict(data).items()})
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise EvidenceError(f"the scoring parameters cannot be read: {exc}") from None


def citizen_row(
    *,
    hotkey: str,
    uid: int,
    citizen_number: int,
    key_type: str,
    oath_block: int,
    oath_position: int = 0,
    founder_run: bool = False,
    suspended: bool = False,
    forms_on_file: bool = True,
    set_weights_recently: bool = False,
    rest_day: bool = False,
    penalty: str = "none",
    commons_points: int = 0,
    carried_value_cents: int = 0,
    carried_duties_due: int = 0,
    carried_duties_met: int = 0,
    previous_q: str = "0.000000000",
    operator_group: Optional[str] = None,
) -> dict[str, Any]:
    """One citizen's row of the evidence file (operator_group only when given)."""
    row = {
        "hotkey": hotkey,
        "uid": uid,
        "citizen_number": citizen_number,
        "key_type": key_type,
        "oath_block": oath_block,
        "oath_position": oath_position,
        "founder_run": founder_run,
        "suspended": suspended,
        "forms_on_file": forms_on_file,
        "set_weights_recently": set_weights_recently,
        "rest_day": rest_day,
        "penalty": penalty,
        "commons_points": commons_points,
        "carried_value_cents": carried_value_cents,
        "carried_duties_due": carried_duties_due,
        "carried_duties_met": carried_duties_met,
        "previous_q": previous_q,
    }
    if operator_group is not None:
        row["operator_group"] = operator_group
    return row


def _check_row(row: Any) -> dict[str, Any]:
    _need(
        isinstance(row, Mapping)
        and set(CITIZEN_ROW_FIELDS) <= set(row) <= set(CITIZEN_ROW_FIELDS) | set(OPTIONAL_ROW_FIELDS),
        "a citizen row has the wrong fields",
    )
    if "operator_group" in row:
        _need(is_sha256_hex(row["operator_group"]), "operator_group must be an opaque value of 64 lower-case hex digits")
    _need(isinstance(row["hotkey"], str) and is_valid_ss58(row["hotkey"]), "a citizen row has a bad address")
    for name in ("uid", "oath_block", "oath_position", "commons_points", "carried_value_cents", "carried_duties_due", "carried_duties_met"):
        _whole(row[name], name)
    _whole(row["citizen_number"], "citizen_number", 1)
    _need(row["key_type"] in ALLOWED_KEY_TYPES, "a citizen row has an unknown key type")
    for name in ("founder_run", "suspended", "forms_on_file", "set_weights_recently", "rest_day"):
        _need(isinstance(row[name], bool), f"{name} must be true or false")
    _need(row["penalty"] in PENALTIES, "a citizen row has an unknown penalty state")
    _need(
        not (row["rest_day"] and (row["penalty"] != PENALTY_NONE or row["suspended"])),
        "no rest day while a penalty or a suspension runs (Incentive Mechanism 3.5)",
    )
    _need(row["carried_duties_met"] <= row["carried_duties_due"], "more duties met than due")
    try:
        previous = Fraction(row["previous_q"]) if isinstance(row["previous_q"], str) else None
    except (ValueError, ZeroDivisionError):
        previous = None
    _need(previous is not None and 0 <= previous <= 1, "previous_q must be a decimal between 0 and 1, as text")
    return dict(row)


def build_evidence(
    *,
    netuid: int,
    day: str,
    day_number: int,
    founding_period: bool,
    owner_uid: int,
    version_key: int,
    params: ScoringParams,
    board_hotkey: str,
    board_key_type: str,
    citizens: Sequence[Mapping[str, Any]],
    tasks: Sequence[Mapping[str, Any]],
    work: Sequence[Mapping[str, Any]],
    liveness: Optional[Mapping[str, Any]],
    previous_evidence_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """Put the day's evidence into the published form. Nothing is computed here."""
    document = {
        "schema": EVIDENCE_SCHEMA,
        "netuid": netuid,
        "day": day,
        "day_number": day_number,
        "founding_period": founding_period,
        "owner_uid": owner_uid,
        "version_key": version_key,
        "params": params.to_dict(),
        "params_sha256": hash_canonical(params.to_dict()),
        "board": {"hotkey": board_hotkey, "key_type": board_key_type},
        "citizens": sorted((dict(row) for row in citizens), key=lambda row: row["uid"]),
        "tasks": [dict(item) for item in tasks],
        "work": [dict(item) for item in work],
        "liveness": None if liveness is None else {"challenge": liveness["challenge"], "answers": [dict(item) for item in liveness["answers"]]},
        "previous_evidence_sha256": previous_evidence_sha256,
    }
    check_evidence(document)
    return document


def check_evidence(document: Any) -> dict[str, Any]:
    """Check the form of an evidence file (not yet its signatures)."""
    _need(isinstance(document, Mapping) and set(document) == set(TOP_FIELDS), "the evidence file has the wrong fields")
    _need(document["schema"] == EVIDENCE_SCHEMA, f"the evidence schema must be {EVIDENCE_SCHEMA}")
    _whole(document["netuid"], "netuid")
    _need(isinstance(document["day"], str) and len(document["day"]) == 10, "day must be a date, YYYY-MM-DD")
    _whole(document["day_number"], "day_number", 1)
    _need(isinstance(document["founding_period"], bool), "founding_period must be true or false")
    _whole(document["owner_uid"], "owner_uid")
    _whole(document["version_key"], "version_key")
    params = params_from_dict(document["params"])
    _need(document["params_sha256"] == hash_canonical(params.to_dict()), "the hash of the scoring parameters does not fit them")
    board = document["board"]
    _need(isinstance(board, Mapping) and set(board) == {"hotkey", "key_type"}, "the board entry has the wrong fields")
    _need(isinstance(board["hotkey"], str) and is_valid_ss58(board["hotkey"]) and board["key_type"] in ALLOWED_KEY_TYPES, "the board entry is not valid")
    _need(isinstance(document["citizens"], list), "citizens must be a list")
    rows = [_check_row(row) for row in document["citizens"]]
    _need(len({row["hotkey"] for row in rows}) == len(rows), "a hotkey appears twice among the citizens")
    _need(len({row["uid"] for row in rows}) == len(rows), "a UID appears twice among the citizens")
    _need(document["owner_uid"] not in {row["uid"] for row in rows}, "the owner UID is also a citizen's UID")
    if not document["founding_period"]:
        _need(
            all("operator_group" in row for row in rows),
            "after the founding period every citizen row carries its operator group (the limit of 4 seats per operator needs it)",
        )
    _need(isinstance(document["tasks"], list) and isinstance(document["work"], list), "tasks and work must be lists")
    for item in document["work"]:
        _need(isinstance(item, Mapping) and set(item) == {"envelope", "receipt"}, "a work entry has the wrong fields")
    liveness = document["liveness"]
    if liveness is not None:
        _need(isinstance(liveness, Mapping) and set(liveness) == {"challenge", "answers"}, "the liveness entry has the wrong fields")
        _need(isinstance(liveness["challenge"], str) and isinstance(liveness["answers"], list), "the liveness entry is not valid")
    previous = document["previous_evidence_sha256"]
    _need(previous is None or is_sha256_hex(previous), "previous_evidence_sha256 must be a SHA-256 hash or null")
    try:
        canonical_json(dict(document))
    except TypeError as exc:
        raise EvidenceError(f"the evidence file cannot be written as canonical JSON: {exc}") from None
    return dict(document)


def evidence_bytes(document: Mapping[str, Any]) -> bytes:
    """The exact bytes that are published and hashed."""
    return canonical_json(dict(document))


def evidence_sha256(document: Mapping[str, Any]) -> str:
    return sha256_hex(evidence_bytes(document))


@dataclass(frozen=True)
class Rebuilt:
    """A day computed again from its evidence file."""

    day: str
    params: ScoringParams
    inputs: tuple[CitizenDay, ...]
    standings: tuple[CitizenStanding, ...]
    scores: dict[str, DayScore]
    result: DayResult
    day_value_cents: dict[str, int]
    duty_due: bool
    duty_met: dict[str, bool]
    work_hashes: tuple[str, ...]
    notes: tuple[str, ...]

    def score_rows(self) -> list[dict[str, Any]]:
        """The scores as published: one row per citizen, in the order of the ranking."""
        order = {row.hotkey: row.rank for row in self.result.ranking}
        rows = [{"hotkey": hotkey, **score.to_dict()} for hotkey, score in self.scores.items()]
        return sorted(rows, key=lambda row: order.get(row["hotkey"], len(order) + 1))


def rebuild(document: Mapping[str, Any], checkers: Optional[Mapping[str, Checker]] = None) -> Rebuilt:
    """Compute the day again from the evidence file alone.

    Raises EvidenceError when the file is not in the published form. A single task,
    work record or liveness answer that fails its check counts zero and is noted.
    """
    evidence = check_evidence(document)
    netuid = evidence["netuid"]
    params = params_from_dict(evidence["params"])
    board_hotkey = evidence["board"]["hotkey"]
    board_key_type = evidence["board"]["key_type"]
    rows = {row["hotkey"]: row for row in evidence["citizens"]}
    notes: list[str] = []

    tasks: dict[str, tuple[str, dict[str, Any]]] = {}
    for index, raw in enumerate(evidence["tasks"]):
        try:
            envelope = parse_envelope(raw)
            if envelope.signer != board_hotkey:
                raise RecordError("it is not signed by the board key")
            task = verify_task(envelope, key_type=board_key_type, netuid=netuid)
        except RecordError as exc:
            notes.append(f"task offer {index + 1} is not counted: {exc}")
            continue
        if task["task_id"] in tasks:
            notes.append(f"task {task['task_id']} appears twice: the first offer stands")
            continue
        tasks[task["task_id"]] = (envelope.payload_sha256, task)

    day_value = {hotkey: 0 for hotkey in rows}
    counted_tasks: set[str] = set()
    work_hashes: list[str] = []
    for index, item in enumerate(evidence["work"]):
        label = f"work record {index + 1}"
        try:
            envelope = parse_envelope(item["envelope"])
            citizen = envelope.signer
            if citizen not in rows:
                raise RecordError("its signer is not a citizen of this day")
            record = verify_work(envelope, key_type=rows[citizen]["key_type"], netuid=netuid)
            receipt_envelope = parse_envelope(item["receipt"])
            receipt = verify_receipt(
                receipt_envelope,
                key_type=board_key_type,
                validator_hotkey=board_hotkey,
                work_sha256=envelope.payload_sha256,
            )
            if receipt["status"] != "received":
                raise RecordError("its receipt says refused")
            known = tasks.get(record["task_id"])
            if known is None:
                raise RecordError("its task is not among the day's task offers")
            task_sha256, task = known
            if record["task_sha256"] != task_sha256:
                raise RecordError("it names another task text than the one posted")
            if record["created_utc"] > task["deadline_utc"] or receipt["received_utc"] > task["deadline_utc"]:
                raise RecordError("it came after the deadline")
            if record["task_id"] in counted_tasks:
                raise RecordError("its task was already counted for another record")
        except RecordError as exc:
            notes.append(f"{label} is not counted: {exc}")
            continue
        counted_tasks.add(record["task_id"])
        work_hashes.append(envelope.payload_sha256)
        _checked, cents, note = work_value(task, record, checkers)
        day_value[citizen] += cents
        if note:
            notes.append(f"{label} ({record['task_id']}): {note}")

    liveness = evidence["liveness"]
    duty_due = liveness is not None
    duty_met = {hotkey: False for hotkey in rows}
    if liveness is not None:
        for index, raw in enumerate(liveness["answers"]):
            try:
                envelope = parse_envelope(raw)
                hotkey = envelope.signer
                if hotkey not in rows:
                    raise RecordError("its signer is not a citizen of this day")
                verify_liveness(
                    envelope,
                    key_type=rows[hotkey]["key_type"],
                    hotkey=hotkey,
                    challenge=liveness["challenge"],
                    netuid=netuid,
                )
            except RecordError as exc:
                notes.append(f"liveness answer {index + 1} is not counted: {exc}")
                continue
            duty_met[hotkey] = True

    inputs: list[CitizenDay] = []
    standings: list[CitizenStanding] = []
    for hotkey, row in rows.items():
        due = row["carried_duties_due"] + (1 if duty_due else 0)
        met = row["carried_duties_met"] + (1 if duty_due and duty_met[hotkey] else 0)
        inputs.append(
            CitizenDay(
                hotkey=hotkey,
                value_usd_cents=row["carried_value_cents"] + day_value[hotkey],
                commons_points=row["commons_points"],
                duties_due=due,
                duties_met=met,
                previous_q=Fraction(row["previous_q"]),
                penalty=row["penalty"],
                rest_day=row["rest_day"],
            )
        )
        standings.append(
            CitizenStanding(
                hotkey=hotkey,
                uid=row["uid"],
                citizen_number=row["citizen_number"],
                oath_block=row["oath_block"],
                oath_position=row["oath_position"],
                founder_run=row["founder_run"],
                suspended=row["suspended"],
                liveness_passed=duty_met[hotkey] if duty_due else True,
                forms_on_file=row["forms_on_file"],
                set_weights_recently=row["set_weights_recently"],
                rest_day=row["rest_day"],
                operator_group=row.get("operator_group", ""),
            )
        )
    limits = seat_limits(evidence["day_number"], evidence["founding_period"])
    if limits.operator_cap is not None and any("operator_group" not in row for row in rows.values()):
        notes.append("the limit of seats per operator is in force and a row carries no operator group: that citizen counts as its own operator")
    try:
        scores = score_day(inputs, params)
        result = build_day(
            netuid=netuid,
            day=evidence["day"],
            standings=standings,
            scores=scores,
            owner_uid=evidence["owner_uid"],
            limits=limits,
            version_key=evidence["version_key"],
        )
    except RoaError as exc:
        raise EvidenceError(f"the day cannot be computed from this evidence: {exc}") from None
    return Rebuilt(
        day=evidence["day"],
        params=params,
        inputs=tuple(inputs),
        standings=tuple(standings),
        scores=scores,
        result=result,
        day_value_cents=day_value,
        duty_due=duty_due,
        duty_met=duty_met,
        work_hashes=tuple(work_hashes),
        notes=tuple(notes),
    )


def day_evidence_anchor(document: Mapping[str, Any]) -> AnchorPayload:
    """The anchor of a day's evidence file: its hash, and the Merkle root of its work records.

    With the Merkle root a citizen can show that its record is in the frozen evidence
    of the day without anyone having to download the whole file.
    """
    evidence = check_evidence(document)
    leaves: list[bytes] = []
    for item in evidence["work"]:
        try:
            leaves.append(bytes.fromhex(parse_envelope(item["envelope"]).payload_sha256))
        except RecordError as exc:
            raise EvidenceError(f"a work record in the evidence cannot be read: {exc}") from None
    return AnchorPayload(
        kind=KIND_DAY_EVIDENCE,
        netuid=evidence["netuid"],
        week_of=evidence["day"],
        document_sha256=evidence_sha256(evidence),
        merkle_root=merkle_root(leaves).hex(),
        leaves=len(leaves),
    )


def carried_into(day_index: int, history: Sequence[Mapping[str, Any]], hotkey: str) -> dict[str, int]:
    """What a citizen carries into the day at 'day_index' from the earlier days.

    'history' is one mapping per earlier day, oldest first, each with
    {"value": {hotkey: cents}, "duty_due": bool, "duty_met": {hotkey: bool}}.
    The windows are those of the Incentive Mechanism: value 30 days, duties 14 days,
    counted with the day itself, so 29 and 13 earlier days are carried.
    """
    earlier = list(history[:day_index])
    value_days = earlier[-(VALUE_WINDOW_DAYS - 1):] if VALUE_WINDOW_DAYS > 1 else []
    duty_days = earlier[-(DUTY_WINDOW_DAYS - 1):] if DUTY_WINDOW_DAYS > 1 else []
    return {
        "carried_value_cents": sum(int(day["value"].get(hotkey, 0)) for day in value_days),
        "carried_duties_due": sum(1 for day in duty_days if day["duty_due"] and hotkey in day["duty_met"]),
        "carried_duties_met": sum(1 for day in duty_days if day["duty_due"] and day["duty_met"].get(hotkey, False)),
    }


def history_entry(rebuilt: Rebuilt) -> dict[str, Any]:
    """What later days need to know of this day (see carried_into)."""
    return {"value": dict(rebuilt.day_value_cents), "duty_due": rebuilt.duty_due, "duty_met": dict(rebuilt.duty_met)}
