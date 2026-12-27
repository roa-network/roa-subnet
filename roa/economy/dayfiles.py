"""Evidence files of one network day: the sent record, the one-evidence-per-day rule and the day lock
(FIX ROUND 4, R5; FIX ROUND 3 #9351 d for the sent record). Used by the validator command
(__main__.cmd_validator). Standard library and pipeline only, so the rules run on any economy copy.

- A day's evidence file is kept when the inputs give the same evidence and refused otherwise. It is
  never replaced, on any path (earned, burn-all, first run or replay).
- A day with a sent record (sent-<day>.json, written before the row is sent) goes through the frozen rules.
- One run at a time per day: folder/day-<day>.lock, created exclusively and removed by the run itself.
- One evidence folder per network: data_dir/evidence. A second --out root is refused.
- FIX ROUND 5 (F3, option A): a dry run never writes into that folder. Its evidence goes to
  data_dir/dry-run (a scratch copy that the next dry run may replace; never the day's record), and its
  lock is taken there. Only a live run writes the day's evidence, after its checks and its send plan
  pass, so a refused run leaves nothing in the evidence folder.
- FIX ROUND 6 (G1): a live run also passes every check of the send itself (the row is due, the write
  guard, the key, the chain's plan of the row) before it writes. A run that is refused or not due
  writes nothing there, so the day stays open for a corrected run. A day that was written stays
  locked as before (R5).
"""

from __future__ import annotations

import argparse
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

from roa.common.errors import RoaError
from roa.economy import pipeline as PL


def _read_json(path: Path, what: str) -> Any:
    target = Path(path)
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RoaError(f"{what}: no file at {target}") from None
    except ValueError:
        raise RoaError(f"{what}: {target} is not JSON") from None


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


SENT_SCHEMA = "roa.evidence-sent/1"


def _sent_file(folder: Path, day: str) -> Path:
    return folder / f"sent-{day}.json"


class DayLockHeld(Exception):
    """Another run holds the lock of this day (FIX ROUND 4, R5)."""


@contextmanager
def _day_lock(folder: Path, day: str):
    """FIX ROUND 4 (R5): one run at a time per day. The check, the write, the sent record and the send
    all happen under an exclusive lock file (folder/day-<day>.lock, created with O_EXCL and removed by
    this run on exit). A lock left behind by a crash blocks the day: the operator checks the day's
    evidence and sent record first, then removes that lock file (RUNBOOK-NOTES, FIX4-RESULT.md)."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"day-{day}.lock"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise DayLockHeld(f"another run holds the lock of {day} ({path}); nothing is written or sent") from None
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        yield
    finally:
        os.close(fd)
        os.unlink(path)  # the lock file this run created itself, never a user file


def _evidence_folder(config: Any, args: argparse.Namespace, out: TextIO) -> Path | None:
    """FIX ROUND 4 (R5): the ONE evidence folder of the network (data_dir/evidence). A --out root that
    names another folder is refused: a second root would hold a second copy of a day that the sent
    record never sees."""
    canonical = Path(config.data_dir) / "evidence"
    if args.out and os.path.realpath(Path(args.out) / "evidence") != os.path.realpath(canonical):
        out.write(f"REFUSED: --out {args.out} is not the network's data folder ({config.data_dir}); a day's evidence lives in one folder only\n")
        return None
    return canonical


def _dry_run_folder(config: Any) -> Path:
    """FIX ROUND 5 (F3, option A): where a dry run writes (data_dir/dry-run). Never the evidence folder;
    nothing in it is the record of a day, and nothing reads it back as one."""
    canonical = Path(config.data_dir) / "evidence"
    scratch = Path(config.data_dir) / "dry-run"
    if os.path.realpath(scratch) == os.path.realpath(canonical):
        raise RoaError(f"the dry-run folder {scratch} is the evidence folder itself: a dry run never writes there")
    return scratch


def _lock_folder(config: Any, folder: Path, live: bool) -> Path:
    """Where a run takes the lock of its day. A live run: the evidence folder, exactly as FIX ROUND 4 (R5).
    FIX ROUND 5 (F3): a dry run: the dry-run folder, so it leaves no file at all in the evidence folder."""
    return folder if live else _dry_run_folder(config)


def _existing_day(folder: Path, day: str, new: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """FIX ROUND 4 (R5): on EVERY path (earned or burn-all, first run or replay) an evidence file that
    already exists for the day is kept when the inputs give the same evidence, and refused otherwise.
    Never replaced. A day with a sent record goes through _frozen_evidence (the sent record's rules).
    Returns (the stored evidence or None when there is none, the reason to refuse or None)."""
    if _sent_file(folder, day).exists():
        return _frozen_evidence(folder, day, new)
    target = folder / f"evidence-{day}.json"
    if not target.exists():
        return None, None
    stored = _read_json(target, "evidence")
    if _without_block(stored) == _without_block(new):
        return stored, None
    return None, (f"the evidence of {day} already exists ({target}) and the inputs now give another evidence: "
                  f"a day's evidence is never replaced")


def _without_block(evidence: Any) -> Any:
    return {k: v for k, v in evidence.items() if k != "snapshot_block"} if isinstance(evidence, dict) else evidence


def _frozen_evidence(folder: Path, day: str, new: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """FIX ROUND 3 (#9351 d): the evidence of an EARNED day whose row was sent is never replaced.

    Before the row of an earned day is sent, sent-<day>.json records the hash of that day's
    evidence file. From then on a run for the same day must compute the same evidence (the
    block it was read at aside): the stored file is kept, byte for byte, and its row may be
    sent again. Anything else is refused. Returns (the stored evidence or None when the day is
    not frozen, the reason to refuse or None)."""
    marker_file = _sent_file(folder, day)
    if not marker_file.exists():
        return None, None
    marker = _read_json(marker_file, "sent record")
    target = folder / f"evidence-{day}.json"
    if not isinstance(marker, dict) or marker.get("schema") != SENT_SCHEMA or marker.get("day") != day:
        return None, f"{marker_file} is not a {SENT_SCHEMA} record of {day}"
    if not target.exists():
        return None, f"the row of {day} was sent, but its evidence file {target} is gone"
    stored = _read_json(target, "evidence")
    if PL.hash_canonical(stored) != marker.get("evidence_sha256"):
        return None, f"the evidence file of {day} is not the one its row was sent under ({marker_file})"
    if _without_block(stored) != _without_block(new):
        return None, (f"the row of {day} was already sent under the evidence {marker['evidence_sha256']}; the inputs now give another "
                      f"evidence. A published day is never replaced")
    return stored, None


#: What _finish_day returns (the validator command maps them to its exit codes).
DAY_OK, DAY_ERROR, DAY_REFUSED = "ok", "error", "refused"


def _finish_day(out: TextIO, *, day: str, live: bool, burn_all: bool, folder: Path, scratch: Path | None,
                evidence: dict[str, Any], carried: Mapping[str, Any] | None, notes: Sequence[str], vector: Any,
                burn_failures: Sequence[str], make_sender: Callable[[], Any], refuse_empty: bool = False) -> str:
    """The files and the send of one computed day (called only under _day_lock, by the validator command).

    FIX ROUND 4 (R5): a stored evidence file of the day is kept for the same evidence and refused for
    another, on every path; nothing replaces it.

    FIX ROUND 5 (F3, option A): the evidence folder (folder) holds only the record of LIVE days.
    - A dry run (live False; scratch = the dry-run folder) reads the evidence folder for the check above
      and writes its own evidence, and the carried activities, to scratch. It writes nothing to folder.
    - A live run writes the day's evidence only after the burn-row check and the send plan pass,
      immediately before the sent record and the send. A run that is refused, or whose plan fails,
      writes nothing to folder.
    - FIX ROUND 6 (G1): and only after the send's own checks pass (sender.prepare: due, mode, write guard,
      key and proxy, the chain's plan of the row). A live run that is refused there, or whose row is not
      due, writes nothing to folder: no evidence, no carried activities, no sent record.
    The steps and their order are otherwise those of FIX ROUND 4: evidence on disk before the sent
    record, the sent record (earned days) before the send."""
    if live is not (scratch is None):
        raise RoaError("a live run has no dry-run folder, and a dry run always has one")
    target = folder / f"evidence-{day}.json"
    evidence_sha256 = PL.hash_canonical(evidence)
    frozen, refusal = _existing_day(folder, day, evidence)
    if refusal is not None:
        out.write(f"REFUSED: {refusal}\n")  # nothing is written and nothing is sent
        return DAY_REFUSED
    if frozen is not None:
        evidence_sha256 = PL.hash_canonical(frozen)
        out.write(f"evidence kept: {target} (sha256 {evidence_sha256}; the day's evidence already exists, and today's run gives the same)\n")
    elif scratch is not None:
        scratch_target = scratch / f"evidence-{day}.json"
        _write_json(scratch_target, evidence)
        out.write(f"dry-run evidence: {scratch_target} (sha256 {evidence_sha256}; a scratch copy, not the day's record: "
                  f"a dry run writes nothing to {folder})\n")
    if carried is not None and scratch is not None:
        nxt_target = scratch / f"activities-next-{day}.json"
        _write_json(nxt_target, dict(carried))
        out.write(f"S5 bond fill carried (dry run): {nxt_target}\n")

    def write_the_day() -> None:
        """The record of a live day, written once its checks passed."""
        if frozen is None:
            _write_json(target, evidence)  # the evidence is on disk before any weight is sent
            out.write(f"evidence written: {target} (sha256 {evidence_sha256})\n")
        if carried is not None:
            nxt_live = folder / f"activities-next-{day}.json"
            _write_json(nxt_live, dict(carried))
            out.write(f"S5 bond fill carried: {nxt_live}\n")

    for note in notes:
        out.write(f"note: {note}\n")
    if burn_all and burn_failures:
        out.write("REFUSED:\n")
        for item in burn_failures:
            out.write(f"  - {item}\n")
        return DAY_REFUSED
    if vector is None and refuse_empty is not False:
        # fix round 1b: the validator command never accepts an empty row (it pays every registered UID the
        # same); the pipeline gives the burn row instead, so an empty row here is refused and nothing is written
        out.write("REFUSED:\n  - an empty row pays every registered UID the same: the no-miner row is the burn row\n")
        return DAY_REFUSED
    if vector is None:
        if live:
            write_the_day()  # a live day with an empty row is still that day's record
        out.write("the row is empty: nothing is sent, and the chain pays every registered UID the same\n")
        return DAY_OK
    out.write(f"row: {len(vector.uids)} entries, sha256 {vector.sha256}\n")
    sender = make_sender()
    plan = sender.plan(vector)
    if not plan["ok"]:
        out.write("REFUSED:\n")
        for item in plan["failures"]:
            out.write(f"  - {item}\n")
        return DAY_REFUSED
    if not live:
        out.write(f"dry run: the row would be sent now ({plan['timing']}). Add --live and --key-path to send it.\n")
        return DAY_OK
    # FIX ROUND 6 (G1): every check the send itself makes runs BEFORE anything is written: the row is
    # due, the mode is live, the write guard, the operator key and its proxy rule, the chain's own plan
    # of the raw row (sender.prepare). A refusal there raises (the command prints REFUSED) and a row that
    # is not due returns here: in both cases nothing was submitted and nothing is written to folder, so
    # the day is not locked and a corrected run of it is accepted.
    ready = sender.prepare(vector)
    if not ready.ready:
        not_sent = {"sent": False, "reason": ready.reason, "vector_sha256": vector.sha256}
        out.write(f"not sent: {json.dumps(not_sent, sort_keys=True)}\n")
        out.write(f"nothing is written to {folder}: the day's record is written only when its row is sent. Run the day again when it is due.\n")
        return DAY_ERROR
    write_the_day()  # only now: under the day's lock, with the checks, the plan and the send's own checks passed
    if not burn_all:
        # FIX ROUND 3 (an owner ruling): from here on the day's evidence is frozen (_frozen_evidence). Written
        # BEFORE the submission, so a submission that fails half-way still freezes the day. The record
        # states that the row was handed to the chain, not that the chain took it.
        _write_json(_sent_file(folder, day), {"schema": SENT_SCHEMA, "day": day, "evidence_sha256": evidence_sha256})
    sent = sender.submit(ready)
    out.write(("sent" if sent["sent"] else "not sent") + f": {json.dumps(sent, sort_keys=True)}\n")
    return DAY_OK if sent["sent"] else DAY_ERROR
