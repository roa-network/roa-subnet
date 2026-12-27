"""Launch-order gates: the start call and the opening of the proof-of-work door.

v3.1 fix pass (audits C4, C6, X1, X2, K4). Two owner calls change what the chain pays and
who can enter; each may be printed for the owner only after its gate passes. The gates
are pure functions of chain readings and of the gate file; nothing here signs or sends.

  start-call gate (PLAN-V31 12.5 S5; testnet T12)
    1. the permit holder is read first and it is the Seat (the owner hotkey's UID read
       from the chain, never a typed number);
    2. the Seat's row is stored on the chain and reads back as the burn row: exactly one
       entry, the burn UID, with a weight above zero;
    3. the burn UID is the owner UID read from the chain, or the fallback Burn UID whose
       ownership check passed (G1.22);
    4. RecycleOrBurn reads "Burn";
    5. the testnet chain tests G1.19 and G1.22 have PASS lines with evidence hashes;
    6. N21 (#6817; 03 gate G-S2, 23 s3 LQ-2): the gate file holds the sha256 of the written
       finding on the tax treatment of RECEIVING the owner share ("tax-finding") and the
       sha256 of the holder's signed acceptance of the remaining risk with the yearly amount
       stated ("acceptance", with yearly_amount_alpha > 0 AND its USD value on the day:
       yearly_amount_usd_micro > 0 and usd_value_on YYYY-MM-DD; owner answer #6826 item 5).
       Only the hashes and the amount
       are in the gate file; the documents themselves stay private.
  pow-open gate (PLAN-V31 12.6 V4, or S if the owner chooses; testnet T8)
    1. the Seat's stored row reads back and still gives the burn UID a weight above zero;
    2. it equals the expected row (the burn row before V-START; the last published row
       after it);
    3. G1.19 and G1.22 PASS lines, as above;
    4. when a PoW floor is published, the chain's MinDifficulty is at or above it.

[A] The chain reads behind the CLI (roa.economy launch-gate) use storage names of the
installed SDK 11.3.2 ("Weights", "SubnetOwnerHotkey", "RecycleOrBurn"); they are read on
the local chain and on testnet (Stage T) before any mainnet use. [A] Whether the chain
keeps a row stored before the start call is part of test G1.19 (audit C4); if it does not,
this gate stays shut and the plan's fallback (start call right after an epoch boundary,
row at once) needs a reviewed change, not an override.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Mapping, Sequence

from roa.common.canonical import hash_canonical

GATE_SCHEMA = "roa.launch-gate/1"
STAGE_START = "start-call"
STAGE_POW_OPEN = "pow-open"
STAGES = (STAGE_START, STAGE_POW_OPEN)
HARD_TESTS = ("G1.19", "G1.22")
START_RECORD_TAX_FINDING = "tax-finding"
START_RECORD_ACCEPTANCE = "acceptance"
# G2 S9 (Law 13.7a, PLAN 6.4 S9, owner GO an owner ruling): the stop switch of the puzzle door. Two more
# owner calls, kept apart from STAGES (the launch-gate CLI choices stay the two open gates).
STAGE_POW_FLOOR = "pow-floor-raise"
STAGE_POW_OFF = "pow-off"
STOP_STAGES = (STAGE_POW_FLOOR, STAGE_POW_OFF)
POW_ALARM_DIFFICULTY_X = 1000  # difficulty above 1,000 x the floor ...
POW_ALARM_HOURS = 24  # ... for 24 hours
POW_ALARM_FREE_SLOTS = 300  # or fewer than 300 UID slots free
#: [proposed] "Entrant claims spike": today's Entrant claims above 3 x the 7-day average
#: (owner answer an owner ruling item 7; the Law gives no number; published with the alarm).
POW_ALARM_CLAIM_SPIKE_X = 3
#: G9 (review G-11, X08b): the fewest Entrant claims in a day that can be a spike.
#: APPROVED by the owner (an owner ruling): minimum 5 claims/day.
POW_ALARM_CLAIM_MIN_COUNT = 5
POW_REASON_HOURS = 24  # the reason is published within 24 hours
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

OWNER_COMMANDS = {
    STAGE_START: "btcli tx start-call --netuid {netuid} --dry-run -w <OWNER>  (then signed without --dry-run) [A flags]",
    STAGE_POW_OPEN: (
        "btcli hparams set --netuid {netuid} --name network_pow_registration_allowed --value true "
        "-w <OWNER>  (mainnet: --ledger) [A flags]"
    ),
    STAGE_POW_FLOOR: (
        "btcli hparams set --netuid {netuid} --name min_difficulty --value {new_floor} "
        "-w <OWNER>  (mainnet: --ledger) [A flags]"
    ),
    STAGE_POW_OFF: (
        "btcli hparams set --netuid {netuid} --name network_pow_registration_allowed --value false "
        "-w <OWNER>  (mainnet: --ledger) [A flags]"
    ),
}


def gate_test_problems(gates: Mapping[str, Any]) -> list[str]:
    """The hard chain tests (audit X1): each needs {"result": "PASS", "evidence_sha256": hex}."""
    problems = []
    for test in HARD_TESTS:
        line = gates.get(test) if isinstance(gates, Mapping) else None
        ok = (
            isinstance(line, Mapping)
            and line.get("result") == "PASS"
            and isinstance(line.get("evidence_sha256"), str)
            and bool(_SHA256.match(line["evidence_sha256"]))
        )
        if not ok:
            problems.append(f"chain test {test} has no PASS line with an evidence sha256 in the gate file")
    return problems


def _real_day(value: Any) -> _dt.date | None:
    if not (isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", value)):
        return None
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        return None


def start_record_problems(gates: Mapping[str, Any], today: str | None = None) -> list[str]:
    """N21: the start call needs the tax-finding hash and the signed-acceptance hash (with the
    yearly amount stated) in the gate record. [] = both on file.

    yearly_amount_alpha is in WHOLE alpha (not 10**9 units). usd_value_on must be a real
    calendar day (GFIX X14), and not after today. today is REQUIRED: without it
    the start record is refused, so the future-day check can never be skipped."""
    problems = []
    source = gates if isinstance(gates, Mapping) else {}
    finding = source.get(START_RECORD_TAX_FINDING)
    if not (isinstance(finding, Mapping) and isinstance(finding.get("sha256"), str) and _SHA256.match(finding["sha256"])):
        problems.append("N21: no sha256 of the written tax finding on receiving the owner share is in the gate file")
    accept = source.get(START_RECORD_ACCEPTANCE)
    if not (isinstance(accept, Mapping) and isinstance(accept.get("sha256"), str) and _SHA256.match(accept["sha256"])):
        problems.append("N21: no sha256 of the holder's signed acceptance is in the gate file")
    else:
        amount = accept.get("yearly_amount_alpha")
        if not (isinstance(amount, int) and not isinstance(amount, bool) and amount > 0):
            problems.append("N21: the signed acceptance does not state the yearly amount (yearly_amount_alpha)")
        # an owner ruling item 5: the yearly amount is recorded in alpha AND as its USD value on the day
        usd = accept.get("yearly_amount_usd_micro")
        if not (isinstance(usd, int) and not isinstance(usd, bool) and usd > 0):
            problems.append("N21: the signed acceptance does not state the yearly amount's USD value (yearly_amount_usd_micro)")
        on = _real_day(accept.get("usd_value_on"))
        if on is None:
            problems.append("N21: the signed acceptance does not name the day of the USD value (usd_value_on, a real YYYY-MM-DD day)")
        elif today is None:
            problems.append("N21: today's date (YYYY-MM-DD) is required to check the day of the USD value")
        else:
            now = _real_day(today)
            if now is None:
                problems.append("N21: today is written YYYY-MM-DD")
            elif on > now:
                problems.append("N21: the day of the USD value (usd_value_on) is in the future")
    if not problems and finding["sha256"] == accept["sha256"]:
        problems.append("N21: the tax finding and the acceptance are two documents with two different hashes")
    return problems


def _row(raw: Mapping[Any, Any] | None) -> dict[int, int] | None:
    if raw is None:
        return None
    return {int(uid): int(units) for uid, units in raw.items()}


def burn_row_problems(stored_row: Mapping[Any, Any] | None, burn_uid: int | None) -> list[str]:
    """The stored row reads back as the burn row: one entry, the burn UID, weight > 0."""
    if burn_uid is None:
        return ["no burn UID is configured"]
    row = _row(stored_row)
    if not row:
        return ["no row of the Seat is stored on the chain: an empty row would pay every registered UID the same"]
    if set(row) != {int(burn_uid)}:
        return [f"the stored row names UIDs {sorted(row)[:8]}; the burn row names only UID {burn_uid}"]
    if row[int(burn_uid)] <= 0:
        return ["the burn UID's stored weight is zero"]
    return []


def start_call_gate(
    *,
    netuid: int,
    burn_uid: int | None,
    owner_uid: int | None,
    permit_uids: tuple[int, ...] | list[int],
    stored_row: Mapping[Any, Any] | None,
    recycle_or_burn: str | None,
    gates: Mapping[str, Any],
    fallback_burn_uid_checked: bool = False,
    today: str | None = None,
) -> dict[str, Any]:
    problems: list[str] = []
    permits = [int(uid) for uid in permit_uids]
    if owner_uid is None:
        problems.append("the owner hotkey's UID was not read from the chain")
    elif permits != [int(owner_uid)]:
        problems.append(f"the permit holder is {permits or 'nobody'}, not the Seat (owner UID {owner_uid}): read again after an epoch")
    if burn_uid is not None and owner_uid is not None and int(burn_uid) != int(owner_uid) and not fallback_burn_uid_checked:
        problems.append(f"the burn UID {burn_uid} is not the owner UID {owner_uid} and no fallback Burn UID check (G1.22) is on file")
    problems += burn_row_problems(stored_row, burn_uid)
    if recycle_or_burn != "Burn":
        problems.append(f"RecycleOrBurn reads {recycle_or_burn!r}, not 'Burn'")
    problems += gate_test_problems(gates)
    problems += start_record_problems(gates, today)
    return _report(STAGE_START, netuid, problems)


def pow_open_gate(
    *,
    netuid: int,
    burn_uid: int | None,
    stored_row: Mapping[Any, Any] | None,
    expected_row: Mapping[Any, Any] | None,
    gates: Mapping[str, Any],
    min_difficulty: int | None = None,
    pow_floor: int | None = None,
) -> dict[str, Any]:
    problems: list[str] = []
    row = _row(stored_row)
    expected = _row(expected_row)
    if burn_uid is None:
        problems.append("no burn UID is configured")
    elif not row:
        problems.append("no row of the Seat is stored on the chain: the PoW door stays shut until the burn row reads back")
    elif row.get(int(burn_uid), 0) <= 0:
        problems.append(f"the stored row gives the burn UID {burn_uid} no weight")
    if not expected:
        problems.append("no expected row was given (the burn row before V-START, the last published row after it)")
    elif row and row != expected:
        problems.append("the stored row is not the expected row: read back again before opening the door")
    if pow_floor is not None:
        if min_difficulty is None or int(min_difficulty) < int(pow_floor):
            problems.append(f"the chain's MinDifficulty ({min_difficulty}) is below the published floor ({pow_floor}): set the floor first (V3)")
    problems += gate_test_problems(gates)
    return _report(STAGE_POW_OPEN, netuid, problems)


def _report(stage: str, netuid: int, problems: list[str]) -> dict[str, Any]:
    ok = not problems
    return {
        "schema": GATE_SCHEMA,
        "stage": stage,
        "netuid": int(netuid),
        "ok": ok,
        "problems": problems,
        "owner_command": OWNER_COMMANDS[stage].format(netuid=int(netuid)) if ok else None,
        "signed": False,
    }


def pow_alarm(
    *,
    difficulty_hourly: list[int] | tuple[int, ...],
    pow_floor: int,
    free_slots: int,
    entrant_claims_today: int,
    entrant_claims_prev7: list[int] | tuple[int, ...],
) -> list[str]:
    """G2 S9 (Law 13.7a): the alarm reasons (empty = no alarm). difficulty_hourly is the chain's
    difficulty read once an hour, newest last. Three puzzle entries a tempo is the chain's normal
    rate and is not by itself a reason, so the entry rate is not an input."""
    reasons: list[str] = []
    window = list(difficulty_hourly)[-POW_ALARM_HOURS:]
    if int(pow_floor) > 0 and len(window) >= POW_ALARM_HOURS and all(int(d) > POW_ALARM_DIFFICULTY_X * int(pow_floor) for d in window):
        reasons.append(f"the puzzle difficulty stayed above {POW_ALARM_DIFFICULTY_X} x the floor for {POW_ALARM_HOURS} hours")
    if int(free_slots) < POW_ALARM_FREE_SLOTS:
        reasons.append(f"fewer than {POW_ALARM_FREE_SLOTS} UID slots are free ({int(free_slots)})")
    prev = [int(n) for n in entrant_claims_prev7]
    # GFIX X08: the "7-day average" is taken over exactly 7 prior days; fewer are refused
    # (an empty list = no claim history read: the spike test is not run).
    if prev and len(prev) != 7:
        raise ValueError(f"the claims spike needs the full 7 prior days, not {len(prev)}")
    # G9 (review G-11, X08b): a spike also needs at least POW_ALARM_CLAIM_MIN_COUNT claims today, so one
    # claim after a zero-claim week is not an alarm (minimum 5: owner APPROVED an owner ruling)
    if prev and int(entrant_claims_today) * len(prev) > POW_ALARM_CLAIM_SPIKE_X * sum(prev) \
            and int(entrant_claims_today) >= POW_ALARM_CLAIM_MIN_COUNT:
        reasons.append(f"Entrant claims spiked: {int(entrant_claims_today)} today, above {POW_ALARM_CLAIM_SPIKE_X} x the 7-day average [proposed]")
    return reasons


def pow_stop_gate(
    *,
    netuid: int,
    alarm: Sequence[str] | None = None,
    signer_is_owner_key: bool,
    handed_over: bool,
    reason_text: str,
    alarm_utc: str,
    current_floor: int,
    new_floor: int | None = None,
    floor_raised_and_failed: bool = False,
    burn_door_open: bool,
    alarm_inputs: Mapping[str, Any] | None = None,
    floor_raise_record: Mapping[str, Any] | None = None,
    chain_min_difficulty: int | None = None,
    now_utc: str | None = None,
    floor_raise_published_sha256: str | None = None,
) -> dict[str, Any]:
    """G2 S9 (Law 13.7a): which owner call may be printed. First raise the difficulty floor; only if
    that failed (floor_raised_and_failed, the alarm still holding) switch the puzzle door off, and
    only while the paid door is open. Nobody already registered is removed: no command here
    deregisters anyone. The reason is published within 24 hours of the alarm (publish_reason_by).
    Until the handover only the holder of the owner key may do either (CN-CH22).

    GFIX X09: the alarm is COMPUTED here from alarm_inputs (the pow_alarm readings); a typed
    alarm list must equal it. The switch-off step is decided by STATE, not by a flag: it needs
    floor_raise_record (this function's earlier ok pow-floor-raise output), the chain's
    MinDifficulty read now at or above that record's new_floor, the record older than
    POW_ALARM_HOURS at now_utc, and the alarm still holding. floor_raised_and_failed=True
    without that state is refused.

    GFIX2 (review GF-04, review GF-06): step one needs now_utc and records netuid + alarm_utc; the
    off step takes the floor-raise record only when its netuid and alarm_utc are THIS gate's
    (an older incident's record is refused) and its hash equals floor_raise_published_sha256,
    the sha256 read from the PUBLISHED gate log (not a dict the caller made up)."""
    problems: list[str] = []
    if alarm_inputs is not None:
        try:
            computed = pow_alarm(**dict(alarm_inputs))
        except (TypeError, ValueError) as exc:
            computed = []
            problems.append(f"the alarm readings are malformed: {exc}")
        if alarm is not None and list(alarm) != computed:
            problems.append("the typed alarm is not the alarm computed from the readings")
        alarm = computed
    alarm = list(alarm or [])
    if not alarm:
        problems.append("no alarm holds (Law 13.7a): the puzzle door stays as it is")
    if handed_over:
        problems.append("after the handover the owner key no longer acts alone (CN-CH22); the Council's process applies (not built here)")
    elif not signer_is_owner_key:
        problems.append("until the handover only the holder of the owner key can raise the floor or switch the door off (CN-CH22)")
    if not isinstance(reason_text, str) or not reason_text.strip():
        problems.append("the reason must be written now; it is published within 24 hours")
    stage = STAGE_POW_OFF if (floor_raised_and_failed or floor_raise_record is not None) else STAGE_POW_FLOOR
    if stage == STAGE_POW_FLOOR:
        if new_floor is None or int(new_floor) <= int(current_floor):
            problems.append(f"the first step raises the difficulty floor above {int(current_floor)}")
        if not isinstance(now_utc, str) or not now_utc:
            problems.append("the first step records its time: give now_utc (the 24-hour wait counts from it)")
        elif _strict_utc(now_utc) is None:  # G9 (review G-08): a bad time is never stored in an ok record
            problems.append("now_utc is written YYYY-MM-DDTHH:MM:SSZ")
    else:
        problems += _floor_raise_problems(floor_raise_record, chain_min_difficulty, now_utc, alarm_inputs is not None)
        if isinstance(floor_raise_record, Mapping):
            if floor_raise_record.get("netuid") != int(netuid):
                problems.append("the floor-raise record is for another subnet")
            if floor_raise_record.get("alarm_utc") != alarm_utc:
                problems.append("the floor-raise record belongs to another alarm: raise the floor first for this alarm (Law 13.7a)")
            if floor_raise_published_sha256 is None or hash_canonical(dict(floor_raise_record)) != floor_raise_published_sha256:
                problems.append("the floor-raise record is not the published one (give its sha256 from the published gate log)")
        if not burn_door_open:
            problems.append("the puzzle door is switched off only while the paid (burn) door is open")
    at = _strict_utc(alarm_utc)  # G9 (review G-08): one time form
    if at is None:
        problems.append("alarm_utc is written YYYY-MM-DDTHH:MM:SSZ")
        by = None
    else:
        by = (at + _dt.timedelta(hours=POW_REASON_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok = not problems
    command = None
    if ok:
        command = OWNER_COMMANDS[stage].format(netuid=int(netuid), new_floor=None if new_floor is None else int(new_floor))
    return {
        "schema": GATE_SCHEMA,
        "stage": stage,
        "netuid": int(netuid),
        "ok": ok,
        "problems": problems,
        "alarm": list(alarm),
        "owner_command": command,
        "removes_nobody": True,
        "reason": reason_text if ok else None,
        "publish_reason_by": by,
        "signed": False,
        **({"new_floor": int(new_floor), "made_utc": now_utc, "alarm_utc": alarm_utc} if stage == STAGE_POW_FLOOR and new_floor is not None else {}),
    }


def _strict_utc(value: Any) -> _dt.datetime | None:
    """G9 (review G-08): a UTC time in the one form YYYY-MM-DDTHH:MM:SSZ, else None (never raises)."""
    if not isinstance(value, str):
        return None
    try:
        return _dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _floor_raise_problems(record: Mapping[str, Any] | None, chain_min_difficulty: int | None, now_utc: str | None,
                          alarm_computed: bool) -> list[str]:
    """GFIX X09: the proof that step one (raise the floor) was done and did not stop the alarm."""
    if not alarm_computed:
        return ["the switch-off step needs the alarm computed from the readings (alarm_inputs), not a typed list"]
    if not isinstance(record, Mapping):
        return ["the switch-off step needs the earlier pow-floor-raise gate record: raise the floor first (Law 13.7a)"]
    problems = []
    if not (record.get("schema") == GATE_SCHEMA and record.get("stage") == STAGE_POW_FLOOR and record.get("ok") is True):
        problems.append("the floor-raise record is not an ok pow-floor-raise gate record")
    floor = record.get("new_floor")
    if isinstance(floor, bool) or not isinstance(floor, int):
        problems.append("the floor-raise record names no new floor")
    elif chain_min_difficulty is None or int(chain_min_difficulty) < floor:
        problems.append(f"the chain's MinDifficulty ({chain_min_difficulty}) is below the raised floor ({floor}): the floor was not raised")
    # G9 (review G-08): both times in the ONE form YYYY-MM-DDTHH:MM:SSZ; mixed forms (one without Z)
    # are a problem listed, never a TypeError
    made, now = _strict_utc(record.get("made_utc")), _strict_utc(now_utc)
    if made is None or now is None:
        problems.append("the floor-raise record and now_utc carry their UTC times (YYYY-MM-DDTHH:MM:SSZ)")
    else:
        if now - made < _dt.timedelta(hours=POW_ALARM_HOURS):
            problems.append(f"the raised floor has held less than {POW_ALARM_HOURS} hours: wait before switching the door off")
    return problems


class BittensorLaunchReader:
    """The chain reads of the gates. [A] storage names as in the module text; not yet run
    against a live subnet."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend  # roa.economy.nullweights.BittensorNullBackend

    def _value(self, name: str, params: list) -> Any:
        raw = self._backend._query(name, params)
        return getattr(raw, "value", raw)

    def owner_uid(self, netuid: int) -> int | None:
        hotkey = self._value("SubnetOwnerHotkey", [int(netuid)])
        for uid, registered in self._backend.uid_hotkeys(int(netuid)).items():
            if registered == hotkey:
                return int(uid)
        return None

    def stored_row(self, netuid: int, uid: int) -> dict[int, int] | None:
        pairs = self._value("Weights", [int(netuid), int(uid)]) or []
        return {int(target): int(weight) for target, weight in pairs} or None

    def recycle_or_burn(self, netuid: int) -> str | None:
        raw = self._value("RecycleOrBurn", [int(netuid)])
        if isinstance(raw, Mapping):
            raw = next(iter(raw), None)
        return None if raw is None else str(raw)
