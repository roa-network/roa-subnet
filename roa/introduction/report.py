"""Write and check the daily files, the state file and the public views.

Daily files form a chain: each names the sha256 of the previous day's file, and its
first entry continues from the previous file's head. There is a file for EVERY UTC day
from the first one on, empty days included, and each carries the Clerk's signed checkpoint
(ROA-INTRO-CHECKPOINT/1) over the whole file, so a day cannot be added, dropped or emptied
later without the Clerk key, and a gap in the days is refused.

write_day_file closes one day in ONE step: it checks the chain on disk first (nothing
changes on a refusal), seals the day, saves the private state file atomically
(write + fsync + rename, mode 600) and only then writes the day file atomically (never
replacing a published file). A crash after the state save leaves the day sealed with no
file; calling write_day_file again for that day writes it. A crash before the state save
leaves the old state on disk; the in-memory seal is rolled back.

check_day_file_chain is the reader's check from the public files alone. The reader passes
the Clerk address, the params sha256, the latest closed day and that day file's sha256 it
trusts as ARGUMENTS (the daily pin, from the Clerk's published channel); they are never taken
from the files being checked. The pinned sha256 commits to the whole chain back to the first
day (each file names the sha256 of the one before), so a day re-issued later with other
content (even re-signed with the Clerk key) is refused against any pin kept from before. It checks order, day
continuity, previous_sha256, head, counts, entry hashes, every entry's Clerk attestation,
a replay that re-verifies each signature under the Clerk-recorded key types, and each
file's checkpoint; the pinned through_day (required) refuses a series that stops early
(withheld or truncated tail). It returns a READ-ONLY view. It does not prove that the Clerk read the chain
correctly (see chain.py).

Mainnet: only write_mainnet_public (card sha256 + both hotkeys per binding, Clerk-signed
under ROA-INTRO-MAINNET/1 and pinned to netuid, genesis and params sha256) is public; the
day files and the full public register stay private there. Readers use check_mainnet_public.

Durability fails closed: a file or directory fsync that fails raises not-durable and the
step stops (nothing further is written). A file may already be visible under its final name
then (complete, but not proven on disk), so the export is written in a private folder and
only moved into the served folder after the step returned; write_mainnet_public does this
itself (stage_dir).
"""

from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex

from .chain import ChainRead, check_day
from .envelope import DOMAIN_INTRO_MAINNET, Verifier, open_envelope, pinned_key_type
from .errors import IntroError
from .params import IntroParams
from .register import (DAY_FILE_SCHEMA, GENESIS_PREV, KINDS, MAINNET_FILE_KEYS, MAINNET_PUBLIC_SCHEMA,
                       MAINNET_ROW_KEYS, IntroductionRegister, RegisterView, check_checkpoint,
                       mainnet_signed_body)

_DAY_FILE_RE = re.compile(r"intro-register-(\d{4}-\d{2}-\d{2})\.json")
_DAY_FILE_KEYS = frozenset({"schema", "netuid", "network_genesis", "day", "params", "params_sha256",
                            "rules_sha256", "share_rate_bp", "entries", "counts", "head", "previous_sha256",
                            "checkpoint", "sha256"})


def _next_day(day: str) -> str:
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()


def _fsync_dir(path: Path) -> None:
    """fsync a directory entry; fail closed (not-durable) if it cannot be proven."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        raise IntroError("not-durable", f"cannot open directory {path.name!r} for fsync: {exc}") from None
    try:
        os.fsync(fd)
    except OSError as exc:
        raise IntroError("not-durable", f"directory fsync failed for {path.name!r}: {exc}") from None
    finally:
        os.close(fd)


def _fsync_file(handle: Any) -> None:
    handle.flush()
    try:
        os.fsync(handle.fileno())
    except OSError as exc:
        raise IntroError("not-durable", f"file fsync failed: {exc}") from None


def _write_new(path: Path, data: bytes) -> None:
    """Write data to path atomically; never replace an existing file."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            _fsync_file(handle)
        os.link(tmp, path)  # fails if path exists: no silent replace
        _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _replace_atomic(path: Path, data: bytes, mode: int) -> None:
    """Write data to a temp file in the same directory, fsync, then rename over path."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            _fsync_file(handle)
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def save_state(register: IntroductionRegister, state_path: str | os.PathLike[str]) -> Path:
    """The PRIVATE operator state file, replaced atomically (mode 600)."""
    path = Path(state_path)
    _replace_atomic(path, canonical_json(register.to_dict()), 0o600)
    return path


def load_state(state_path: str | os.PathLike[str], params: IntroParams, verifier: Verifier | None = None,
               clerk_signer: Any = None) -> IntroductionRegister:
    """Load the state file under the operator's configured params (never the file's own)."""
    return IntroductionRegister.from_dict(json.loads(Path(state_path).read_bytes()), verifier, clerk_signer,
                                          params=params)


def _day_files(out_dir: Path) -> dict[str, Path]:
    found = {}
    for path in out_dir.iterdir():
        match = _DAY_FILE_RE.fullmatch(path.name)
        if match:
            found[match.group(1)] = path
    return found


def _same_day_file(existing: Mapping[str, Any], fresh: Mapping[str, Any], register: IntroductionRegister) -> bool:
    """An existing file is the same day file when all but its (possibly randomized) checkpoint
    signature match and its checkpoint is the pinned Clerk's over exactly it."""
    if not check_day_file(existing):
        return False
    strip = lambda b: {k: v for k, v in b.items() if k not in ("checkpoint", "sha256")}  # noqa: E731
    if strip(existing) != strip(fresh):
        return False
    try:
        check_checkpoint(register.params, register.verifier, existing)
    except IntroError:
        return False
    return True


def write_day_file(register: IntroductionRegister, day: str, out_dir: str | os.PathLike[str], *,
                   chain: ChainRead, state_path: str | os.PathLike[str]) -> Path:
    """Close `day` in one step: check, seal, save state (atomic), write the day file (atomic).

    chain: the Clerk's current ChainRead; its day must be later than `day` (day-open
    otherwise). Day files are written for every day in order: the latest earlier file must be
    the day before (bad-day-chain otherwise). Re-running after a crash finishes the step."""
    check_day(day)
    out = Path(out_dir)
    files = _day_files(out)
    path = out / f"intro-register-{day}.json"
    if any(d > day for d in files):
        raise IntroError("bad-day-chain", "a later day file exists; day files are written in order")
    earlier = sorted(d for d in files if d < day)
    head_before = GENESIS_PREV
    for e in register.entries():
        if e.day < day:
            head_before = e.hash
    if earlier:
        if _next_day(earlier[-1]) != day:
            raise IntroError("bad-day-chain", f"the day file for {_next_day(earlier[-1])} is missing (every day has one)")
        previous = json.loads(files[earlier[-1]].read_bytes())
        if not check_day_file(previous):
            raise IntroError("bad-day-chain", f"{files[earlier[-1]].name} fails its own check")
        # direct link check: the file named for the previous day IS that day, of this register
        if (previous["day"] != earlier[-1] or previous["params_sha256"] != register.params.sha256
                or previous["netuid"] != register.params.netuid
                or previous["network_genesis"] != register.params.network_genesis):
            raise IntroError("bad-day-chain", f"{files[earlier[-1]].name} is not this register's file for {earlier[-1]}")
        if previous["head"] != head_before:
            raise IntroError("bad-day-chain", "entries after the last day file are not in any file (missing day)")
        try:  # the predecessor must carry the pinned Clerk's checkpoint over exactly it
            check_checkpoint(register.params, register.verifier, previous)
        except IntroError as exc:
            raise IntroError("bad-day-chain", f"{files[earlier[-1]].name}: {exc}") from None
        previous_sha256 = previous["sha256"]
    else:
        if head_before != GENESIS_PREV:
            raise IntroError("bad-day-chain", "earlier days have entries but no day file")
        previous_sha256 = GENESIS_PREV
    seal_before = (register._sealed_through, register._sealed_head)
    try:
        register.seal_day(day, chain=chain)
        body = register.day_file(day, previous_sha256)
        if path.exists() and not _same_day_file(json.loads(path.read_bytes()), body, register):
            raise FileExistsError(f"{path} exists with other content; a published day file is never rewritten")
        save_state(register, state_path)
    except BaseException:
        register._sealed_through, register._sealed_head = seal_before
        raise
    if path.exists():
        _fsync_dir(out)  # an earlier link may not have been made durable
        return path
    _write_new(path, canonical_json(body))
    return path


def write_public_register(register: IntroductionRegister, out_dir: str | os.PathLike[str]) -> Path:
    """The current public register (testnet view; replaced atomically; the day files are the record)."""
    path = Path(out_dir) / "intro-register-public.json"
    _replace_atomic(path, canonical_json(register.public_register()), 0o644)
    return path


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def write_mainnet_public(register: IntroductionRegister, out_dir: str | os.PathLike[str], *,
                         stage_dir: str | os.PathLike[str]) -> Path:
    """The ONLY mainnet public file: per binding the card sha256 + both hotkeys, Clerk-signed.

    Stage-then-move: the file is written and fsynced in stage_dir (a private folder, never
    the served folder nor inside it, same file system), checked, then renamed into out_dir and
    the served folder fsynced. A failure before the rename leaves the served file untouched."""
    out, stage = Path(out_dir).resolve(), Path(stage_dir).resolve()
    if not stage.is_dir() or not out.is_dir() or _inside(stage, out) or _inside(out, stage):
        raise IntroError("stage-not-private", "stage_dir must be an existing folder outside the served folder")
    body = register.mainnet_public()
    data = canonical_json(body)
    name = "intro-mainnet-public.json"
    staged = stage / f".{name}.{os.getpid()}.staged"
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            _fsync_file(handle)
        if staged.read_bytes() != data:
            raise IntroError("not-durable", "the staged file does not read back")
        try:
            os.replace(staged, out / name)
        except OSError as exc:
            raise IntroError("stage-not-private", f"cannot move the staged file in: {exc}") from None
        _fsync_dir(out)
        _fsync_dir(stage)
    finally:
        staged.unlink(missing_ok=True)
    return out / name


def check_day_file(body: Any) -> bool:
    """One file on its own: exact keys, schema, zero rate, counts, and its sha256."""
    if not isinstance(body, Mapping) or set(body) != _DAY_FILE_KEYS:
        return False
    if body["schema"] != DAY_FILE_SCHEMA or type(body["share_rate_bp"]) is not int or body["share_rate_bp"] != 0:
        return False
    if not all(is_sha256_hex(body[k]) for k in ("head", "previous_sha256", "sha256", "params_sha256", "rules_sha256")):
        return False
    if not isinstance(body["checkpoint"], Mapping):
        return False
    if not isinstance(body["entries"], list) or not all(isinstance(e, Mapping) for e in body["entries"]):
        return False
    counts = {kind: sum(1 for e in body["entries"] if e.get("kind") == kind) for kind in KINDS}
    if body["counts"] != counts or any(e.get("day") != body["day"] for e in body["entries"]):
        return False
    rest = {k: v for k, v in body.items() if k != "sha256"}
    try:
        return body["sha256"] == hash_canonical(rest)
    except TypeError:
        return False


def reader_pin(params: IntroParams, through_day: str, through_day_sha256: str) -> dict[str, str]:
    """The daily reader pin the Clerk publishes in its own channel: Clerk address, params
    sha256, the latest closed day and the sha256 of that day's file (which commits to every
    earlier day through previous_sha256). All four required."""
    check_day(through_day)
    if not is_sha256_hex(through_day_sha256):
        raise IntroError("params-mismatch", "through_day_sha256 must be 64 lower-case hex")
    return {"expected_clerk": params.clerk, "expected_params_sha256": params.sha256, "through_day": through_day,
            "through_day_sha256": through_day_sha256}


def mainnet_reader_pin(params: IntroParams) -> dict[str, Any]:
    """The mainnet reader pin published beside the mainnet file."""
    return {"expected_clerk": params.clerk, "expected_clerk_key_type": params.clerk_key_type,
            "expected_netuid": params.netuid, "expected_network_genesis": params.network_genesis,
            "expected_params_sha256": params.sha256}


def check_mainnet_public(body: Any, verifier: Verifier, *, expected_clerk: str, expected_clerk_key_type: str,
                         expected_netuid: int, expected_network_genesis: str,
                         expected_params_sha256: str) -> list[dict[str, str]]:
    """The mainnet reader's check: exact keys, self hash, the pinned network + params, exact
    rows (sorted, unique, the three row keys only) and the pinned Clerk's signature
    (ROA-INTRO-MAINNET/1) over exactly them. Returns a copy of the rows."""
    bad = "bad-mainnet-public"
    if not isinstance(expected_clerk, str) or not expected_clerk or not isinstance(expected_clerk_key_type, str):
        raise IntroError(bad, "pass the Clerk address and key type you trust")
    if not is_sha256_hex(expected_params_sha256):
        raise IntroError(bad, "pass the params sha256 you trust (64 lower-case hex)")
    if not isinstance(body, Mapping) or set(body) != MAINNET_FILE_KEYS or body.get("schema") != MAINNET_PUBLIC_SCHEMA:
        raise IntroError(bad, "exact keys and schema")
    try:
        same = body["sha256"] == hash_canonical({k: v for k, v in body.items() if k != "sha256"})
    except TypeError:
        raise IntroError(bad, "not canonical JSON") from None
    if not same:
        raise IntroError(bad, "sha256 does not match")
    if (type(body["netuid"]) is not int or body["netuid"] != expected_netuid
            or body["network_genesis"] != expected_network_genesis or body["params_sha256"] != expected_params_sha256):
        raise IntroError(bad, "the file names another network or other params than the pinned ones")
    rows = body["bindings"]
    if not isinstance(rows, list) or not all(isinstance(r, Mapping) and set(r) == set(MAINNET_ROW_KEYS)
                                             and all(isinstance(r[k], str) for k in MAINNET_ROW_KEYS) for r in rows):
        raise IntroError(bad, "rows hold exactly: " + ", ".join(MAINNET_ROW_KEYS))
    if not all(verifier.address_ok(r[k]) for r in rows for k in ("introducer_hotkey", "newcomer_hotkey")):
        raise IntroError(bad, "every hotkey must be a valid address")
    shas = [r["card_sha256"] for r in rows]
    if shas != sorted(set(shas)) or not all(is_sha256_hex(s) for s in shas):
        raise IntroError(bad, "rows must be unique and sorted by card_sha256")
    try:
        _, record = open_envelope(body["clerk_signature"], DOMAIN_INTRO_MAINNET, signer=expected_clerk,
                                  key_type_of=pinned_key_type(expected_clerk_key_type), verifier=verifier)
    except IntroError as exc:
        raise IntroError(bad, f"clerk signature: {exc.code}") from None
    if record != mainnet_signed_body(expected_netuid, expected_network_genesis, expected_params_sha256, rows):
        raise IntroError(bad, "the Clerk signature does not cover exactly these rows and this network")
    return [dict(r) for r in rows]


def check_day_file_chain(files: Iterable[Mapping[str, Any]], verifier: Verifier, *, expected_clerk: str,
                         expected_params_sha256: str, through_day: str, through_day_sha256: str,
                         earlier_pins: Mapping[str, str] | None = None) -> RegisterView:
    """The reader's check of a whole series of day files, first day first.

    expected_clerk / expected_params_sha256: the Clerk address and params sha256 the READER
    trusts (published beside the checkpoint); refused (params-mismatch) if the files name
    others. through_day (REQUIRED, from the same pin, see reader_pin): the series must reach
    exactly that day, so a truncated or withheld tail is refused. through_day_sha256
    (REQUIRED, same pin): the sha256 of that day's file; a series with any day re-issued
    with other content is refused. earlier_pins (optional): {day: sha256} from daily pins
    the reader kept; each named day must match. Refuses (bad-day-chain, bad-checkpoint or the replay's own code) unless:
    every file passes check_day_file; days follow one another with no gap; the first file
    starts the chain; each previous_sha256 is the sha256 of the file before; all files name
    the same network and rules; each file's first entry continues from the previous head;
    each head is the hash after that file's entries; the replay of all entries holds,
    signatures and Clerk attestations included; and each file carries the pinned Clerk's
    checkpoint over exactly it. Returns a READ-ONLY view of the rebuilt public state.
    """
    if not isinstance(expected_clerk, str) or not expected_clerk:
        raise IntroError("params-mismatch", "pass the Clerk address you trust")
    if not is_sha256_hex(expected_params_sha256):
        raise IntroError("params-mismatch", "pass the params sha256 you trust (64 lower-case hex)")
    if not isinstance(through_day, str):
        raise IntroError("params-mismatch", "pass the day the series must reach (through_day, from the pin)")
    check_day(through_day)
    if not is_sha256_hex(through_day_sha256):
        raise IntroError("params-mismatch", "pass the pinned sha256 of the through_day file (64 lower-case hex)")
    kept = dict(earlier_pins or {})
    for kday, ksha in kept.items():
        check_day(kday)
        if not is_sha256_hex(ksha):
            raise IntroError("params-mismatch", f"earlier pin for {kday} is not a sha256")
    files = list(files)
    if not files:
        raise IntroError("bad-day-chain", "no day files")
    first = files[0]
    if not check_day_file(first):
        raise IntroError("bad-day-chain", "day file 0 fails its own check")
    params = IntroParams.from_dict(first["params"])
    if params.clerk != expected_clerk or params.sha256 != expected_params_sha256:
        raise IntroError("params-mismatch", "the files name another Clerk or other params than the pinned ones")
    replay = IntroductionRegister(params, verifier)
    previous_sha, previous_day = GENESIS_PREV, ""
    for index, body in enumerate(files):
        if not check_day_file(body):
            raise IntroError("bad-day-chain", f"day file {index} fails its own check")
        check_day(body["day"])
        if body["day"] <= previous_day:
            raise IntroError("bad-day-chain", f"day file {index} is out of order")
        if previous_day and body["day"] != _next_day(previous_day):
            raise IntroError("bad-day-chain", f"day file {index}: the day before it has no file (every day has one)")
        if body["previous_sha256"] != previous_sha:
            raise IntroError("bad-day-chain", f"day file {index} does not name the previous file")
        if (body["params"] != first["params"] or body["netuid"] != params.netuid
                or body["network_genesis"] != params.network_genesis or body["params_sha256"] != params.sha256
                or body["rules_sha256"] != params.rules_sha256):
            raise IntroError("bad-day-chain", f"day file {index} names other rules or another network")
        if body["entries"] and body["entries"][0].get("prev") != replay.head_hash():
            raise IntroError("bad-day-chain", f"day file {index} does not continue from the previous head")
        for raw in body["entries"]:
            before = len(replay._entries)
            if not isinstance(raw, Mapping) or raw.get("seq") != before:
                raise IntroError("bad-day-chain", f"day file {index}: entries skip or repeat a sequence number")
            replay._replay_one(raw)
        if body["head"] != replay.head_hash():
            raise IntroError("bad-day-chain", f"day file {index} head does not match its entries")
        check_checkpoint(params, verifier, body)
        if body["day"] in kept and kept.pop(body["day"]) != body["sha256"]:
            raise IntroError("bad-day-chain", f"day file {index} ({body['day']}) differs from the pinned one (re-issued)")
        previous_sha, previous_day = body["sha256"], body["day"]
    if previous_day != through_day:
        raise IntroError("bad-day-chain", f"the series ends at {previous_day}, not {through_day} (withheld days)")
    if previous_sha != through_day_sha256:
        raise IntroError("bad-day-chain", f"the {through_day} file differs from the pinned one (a day was re-issued)")
    if kept:
        raise IntroError("bad-day-chain", "pinned days missing from the series: " + ", ".join(sorted(kept)))
    return RegisterView(replay)
