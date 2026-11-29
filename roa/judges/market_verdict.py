"""FIX-AA2 item 1 (an owner ruling; RC3 audits review H2, review M2, review M2; #10211, #11737 Q-2): the REAL judging
path from a judges' panel to a dispute verdict of the marketplace.

Before this module nothing in roa/ produced the five senior judges' signed answers that Marketplace.verdict() asks for
(panel_answers, FIX-Z3-1): every production dispute / appeal / reopened / late part verdict was refused (fail closed).

The path (one call, give_panel_verdict):

1. The market names THE judging it will check: Marketplace.panel_binding_of(job_id) (the subnet, the job, the delivery
   judged, the job's derived drand round, the phase - dispute or appeal - and, for a part dispute the person reopened,
   the reopen record). The very function verdict() checks with.
2. The judges' panel result (roa.judges.service.JudgeService.judge on JudgeItem.for_market_job) must be that judging's:
   status judged, the 5 tier-S panel (panel_plan of a dispute / appeal), five DRAWN seats (never the local model), five
   distinct families, the item is the job, the pulse round is the job's round, the dispute / appeal flags are the
   market's, and the result's mark is the median of the five seat marks. Anything else: PanelVerdictRefused, nothing
   is signed, published or sent.
3. Each seat's family has ONE configured tier-S judge identity (PanelJudge: its address, key type and - on the judging
   host only - its signer). The judge's own answer {schema, netuid, judge, family_id, job_id, delivery_sha256,
   drand_round, phase, quality_bp = the seat's mark, panel_sha256 = the binding, reopen_sha256, judging_record_sha256 =
   the panel result's record hash} is signed under its own domain (S.DOMAIN_PANEL_ANSWER).
4. The five signed answers are PUBLISHED to the durable answer store (PanelAnswerStore: an append-only file, one
   envelope per line, flushed and synced; one answer per (judge, job, binding), the same answer again is a no-op, a
   different one is refused).
5. Marketplace.verdict(job_id, median, METHOD_JUDGES, judging record hash, panel_answers = the five rows) - the market
   reads every answer back through PanelAnswerStore.answer_of (configured as its appeal_answer_of), which returns an
   answer ONLY after its envelope's domain, signer = the row's judge, the key type on file for that judge and the
   signature hold. The market then checks the rows (five distinct authorised tier-S non-local judges, the binding, the
   median: market.panel_evidence_problem / verify_panel_proofs) and signs them into the verdict record.

Configuration (RUNBOOK section 8): the marketplace's appeal_judges = the addresses of the PanelJudge identities (the
authorised tier-S list for disputes AND appeals) and panel_answer_of = the store's answer_of (FIX-AB1 item 4: its own
setting; appeal_answer_of stays the reader of the Q2 seeded-refusal appeal answers). Limit (stated, not hidden): the
judging host holds the judges' signing keys; a signature binds each seat's mark to the judging record and proves the
store was not edited after the host signed - it does not prove that five different people judged.
No network, no key file and no secret is read here: the caller hands in the signers.

FIX-AB1 item 4 (RC4 audits review M4 (a)(b)(c), review M1 + L, review M; the five-judge step can never get stuck):
(a) resume_panel_verdict: once a judging's five answers are published, a verdict the market refused for a passing
    reason (a pending copy, a failed Desk save, a restart) is given again FROM THE STORED ANSWERS (same judging record,
    five distinct authorised judges and families, mark = their median). A fresh panel result for the same judging is
    never signed over them (one answer per judging: no second draw of the marks) - give_panel_verdict says so before it
    signs anything.
(b) a judge identity that is retired or rotated no longer breaks the store: publish() checks the signatures of the NEW
    answers only (the held keys come from each stored line's form), and PanelJudges(retired=...) keeps old identities
    as read-only rows (their stored answers still verify; they sign nothing new; the marketplace's authorised list
    decides whether a verdict may name them).
(c) one damaged store line (a torn append, a garbage line) is a CLEAR refusal for the job it belongs to (the job its
    text names, else the job of the answer line just before it), with the repair in RUNBOOK section 8b; every other
    job's answers are read as usual. An unfinished last line is never sealed or glued onto: while the file ends with
    one, every publication (of any job, also a re-publish of answers already held) is refused until it is repaired by
    hand (RUNBOOK section 8b); every write is complete or raises; one writer at a time (a file lock).
(d) + (e): the marketplace's settings are checked BEFORE anything is signed or published
    (Marketplace.panel_settings_problem: it takes calls, its panel reader IS this store, every signing judge is
    authorised, the store is none of its own files), and a seeded Q2 appeal's appeal_answers / appeal_sha256 are refused
    here (that verdict is given by its appeal judges' own answers, never through this store).
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from roa.economy import definitions as DEF
from roa.economy import signed as S
from roa.judges import panel
from roa.judges._canon import canonical_sha256
from roa.judges.service import STATUS_JUDGED, ItemResult

PANEL_ANSWER_SCHEMA = "roa.panel-answer/1"
PANEL_ANSWER_RECORD_FIELDS = frozenset({"schema", "netuid", "judge", "family_id", "job_id", "delivery_sha256",
                                        "drand_round", "phase", "quality_bp", "panel_sha256", "reopen_sha256",
                                        "judging_record_sha256"})
TIER_S = "S"
SEATS = 5
#: FIX-AB1 item 4 (c): the job a damaged line names, read from its raw text (an escaped payload or a plain record)
_JOB_IN_TEXT = re.compile(r'job_id\\*"\s*:\s*\\*"([^"\\]+)')
#: FIX-AB1 item 4 (e): what give_panel_verdict / resume_panel_verdict hand on to verdict() (nothing of a Q2 appeal)
VERDICT_EXTRA_ALLOWED = frozenset({"wrong_category", "category_answers"})
STORE_DAMAGED = "the panel answer store is damaged"


#: FIX-AF4: the fields of a market panel binding (Marketplace.panel_binding_of) and the JSON types each may hold. An
#: integer field never holds a Boolean or a float (True == 1 and 1.0 == 1 in Python, yet their canonical bytes differ)
_BINDING_TYPES: dict[str, tuple[type, ...]] = {
    "panel_sha256": (str,), "netuid": (int,), "job_id": (str,), "delivery_sha256": (str,), "drand_round": (int,),
    "phase": (str,), "reopen_sha256": (str, type(None)),
}


def _binding_digest(binding: Any) -> str | None:
    """FIX-AF4: the canonical_sha256 of a panel binding that has exactly the binding fields, each of its schema type
    (str / int, never a Boolean or a float for an int field; reopen_sha256 may be null), else None. Two bindings are the
    same binding only when their digests are equal (Python == calls True and 1, or 1.0 and 1, equal; the signed bytes
    do not)."""
    try:
        if not isinstance(binding, Mapping):
            return None
        plain = dict(binding)
        if set(plain) != set(_BINDING_TYPES):
            return None
        for key, kinds in _BINDING_TYPES.items():
            value = plain[key]
            if isinstance(value, bool) or type(value) not in kinds:
                return None
        return canonical_sha256(plain)
    except (TypeError, ValueError, RecursionError, RuntimeError):
        return None


class PanelVerdictRefused(ValueError):
    """The panel result cannot become this job's dispute verdict (nothing was signed, published or sent)."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise PanelVerdictRefused(message)


@dataclass(frozen=True)
class PanelJudge:
    """One authorised tier-S judge identity: the address that signs its answers, its key type (the checker's own record,
    never the envelope's) and the family whose seat it answers for. signer = the key object (sign(), ss58_address,
    crypto_type) on the judging host; None on a reader that only checks answers."""

    judge_id: str
    family_id: str
    key_type: str
    signer: Any = None


class PanelJudges:
    """The configured tier-S judges: one identity per family, one family per identity.
    FIX-AB1 item 4 (b): retired = earlier identities (rotated or removed) kept as READ-ONLY rows: their stored answers
    still verify (key type on file), they never sign a new answer and are never in authorised()."""

    def __init__(self, judges: Iterable[PanelJudge], retired: Iterable[PanelJudge] = ()):
        rows = list(judges)
        by_family: dict[str, PanelJudge] = {}
        by_id: dict[str, PanelJudge] = {}
        for judge in rows:
            _need(isinstance(judge, PanelJudge), "a panel judge is a PanelJudge")
            _need(isinstance(judge.judge_id, str) and bool(judge.judge_id), "a panel judge has an address")
            _need(isinstance(judge.family_id, str) and bool(judge.family_id), "a panel judge names its family")
            _need(judge.key_type in S.ALLOWED_KEY_TYPES, "a panel judge's key type is a known key type")
            _need(judge.family_id not in by_family, f"two panel judges for family {judge.family_id}")
            _need(judge.judge_id not in by_id, "one address answers for one family only")
            if judge.signer is not None:
                _need(str(getattr(judge.signer, "ss58_address", "")) == judge.judge_id,
                      f"the signer of family {judge.family_id} is not the judge's address")
            by_family[judge.family_id] = judge
            by_id[judge.judge_id] = judge
        self._by_family, self._by_id = by_family, by_id
        old: dict[str, PanelJudge] = {}
        for judge in retired:
            _need(isinstance(judge, PanelJudge) and isinstance(judge.judge_id, str) and bool(judge.judge_id),
                  "a retired panel judge is a PanelJudge with an address")
            _need(judge.key_type in S.ALLOWED_KEY_TYPES, "a retired panel judge's key type is a known key type")
            _need(judge.judge_id not in by_id and judge.judge_id not in old,
                  "a retired identity is not also a current one (and is listed once)")
            old[judge.judge_id] = judge
        self._retired = old

    def authorised(self) -> tuple[str, ...]:
        """The addresses to configure as the marketplace's appeal_judges (disputes AND appeals)."""
        return tuple(sorted(self._by_id))

    def for_family(self, family_id: str) -> PanelJudge:
        judge = self._by_family.get(family_id)
        _need(judge is not None, f"no tier-S judge identity is configured for family {family_id}")
        assert judge is not None
        return judge

    def key_type_of(self, judge_id: str) -> str | None:
        """The key type on file of a current OR retired identity (reading stored answers); None = unknown."""
        judge = self._by_id.get(judge_id) or self._retired.get(judge_id)
        return None if judge is None else judge.key_type

    def is_current(self, judge_id: str) -> bool:
        """FIX-AB1 item 4 (b): a current identity (the only ones that sign new answers)."""
        return judge_id in self._by_id


@dataclass(frozen=True)
class _StoreLine:
    """FIX-AB1 item 4 (c): one line of the answer store as read: a signed panel answer in form (envelope + its payload
    record; the signature is checked when the line is used) or a DAMAGED line (record None)."""

    number: int
    envelope: dict[str, Any] | None
    record: dict[str, Any] | None
    torn: bool
    named_job: str | None


def _answer_form(value: Any) -> dict[str, Any] | None:
    """The payload record of a line that has the form of a signed panel answer (signature NOT checked here); else None."""
    if not isinstance(value, dict) or value.get("schema") != S.ENVELOPE_SCHEMA:
        return None
    if not isinstance(value.get("payload"), str) or not isinstance(value.get("payload_sha256"), str):
        return None
    try:
        record = json.loads(value["payload"])
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("schema") != PANEL_ANSWER_SCHEMA:
        return None
    if not all(isinstance(record.get(name), str) and record.get(name) for name in ("judge", "job_id", "panel_sha256")):
        return None
    return record


def _write_all(fd: int, data: bytes) -> None:
    """FIX-AB1 item 4 (review M): every byte is written, or the call raises (os.write may write less than asked)."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("the panel answer store took no bytes")
        view = view[written:]


def _read_all(fd: int) -> bytes:
    """FIX-AD1: the whole file behind an open descriptor, read from its start (pread: the append offset is untouched)."""
    size = os.fstat(fd).st_size
    chunks, offset = [], 0
    while offset < size:
        chunk = os.pread(fd, size - offset, offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
    return b"".join(chunks)


def _fsync_folder(path: str) -> None:
    folder = os.open(os.path.dirname(os.path.abspath(path)) or ".", os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


class PanelAnswerStore:
    """The durable store of the judges' signed panel answers: an append-only file, one signed envelope (JSON) per line,
    each line flushed and synced (and the folder synced). Keyed by (judge, job, panel binding).
    answer_of() is the marketplace's panel_answer_of: it returns an answer ONLY when its envelope is the signed answer
    of that judge (domain, signer, the key type on file, signature, record form). A read failure of the file raises
    (the market turns it into a refused verdict: fail closed).
    FIX-AB1 item 4 (c): a DAMAGED line (not a signed panel answer in form, or an unfinished last line) refuses - with a
    clear text naming the line and RUNBOOK section 8b - every read and publish of the job it belongs to: the job its text
    names, else the job of the answer line just before it (the publish it was appended with or torn from). Other jobs
    are read as usual and published as usual, except that an unfinished last line halts ALL appends (every job) until
    it is repaired (RUNBOOK section 8b). A damaged line is never an answer. Nothing here edits or removes a line."""

    def __init__(self, path: str | os.PathLike[str], judges: PanelJudges):
        self._path = os.fspath(path)
        _need(bool(self._path) and self._path != ":memory:", "the answer store needs a file path")
        self._judges = judges
        self._lock = threading.Lock()

    @property
    def path(self) -> str:
        return self._path

    def _scan(self, fd: int | None = None) -> tuple[list[_StoreLine], bool]:
        """(the lines, whether the file ends with a line end). A file that cannot be read raises. FIX-AD1: fd = the
        descriptor publish() holds the writer lock on: the lines are read THROUGH it (the very file that is appended to),
        never through the path opened again. FIX-AD1: an unfinished last line is damage even when its text parses (the
        write that made it did not complete): it is no answer until a line end completes it."""
        if fd is not None:
            raw = _read_all(fd)
        else:
            # FIX-AE1 (K/review): the path is read without following a link (O_NOFOLLOW), as publish() and sync() open it
            try:
                reader = os.open(self._path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except FileNotFoundError:
                return [], True
            try:
                raw = _read_all(reader)
            finally:
                os.close(reader)
        text = raw.decode("utf-8", errors="replace")
        parts = text.split("\n")
        ends = text.endswith("\n") or text == ""
        out = []
        for number, line in enumerate(parts, 1):
            last = number == len(parts)
            if last and line == "":
                break
            if not line.strip():
                continue
            torn = last and not ends
            try:
                value = json.loads(line)
            except ValueError:
                value = None
            record = _answer_form(value)
            if record is not None and not isinstance(record.get("judging_record_sha256"), str):
                record = None  # FIX-AE1 (review-06 L): an answer without its judging record is not an answer: damage for its job
            if record is not None and not torn:
                out.append(_StoreLine(number, value, record, torn, record["job_id"]))
                continue
            if record is not None:
                out.append(_StoreLine(number, None, None, torn, record["job_id"]))  # FIX-AD1: torn = damaged
                continue
            named = _JOB_IN_TEXT.search(line)
            out.append(_StoreLine(number, None, None, torn, named.group(1) if named else None))
        return out, ends

    @staticmethod
    def _damage_for(lines: Sequence[_StoreLine], job_id: str) -> list[str]:
        """FIX-AB1 item 4 (c): the damaged lines that belong to job_id (see the class text)."""
        out = []
        before: str | None = None
        for line in lines:
            if line.record is not None:
                before = line.record["job_id"]
                continue
            owner = line.named_job if line.named_job is not None else before
            if owner == job_id:
                out.append(f"line {line.number}" + (" (an unfinished last line)" if line.torn else ""))
        return out

    def problems(self) -> list[str]:
        """FIX-AB1 item 4 (c): every damaged line, for the daily check (RUNBOOK section 6 / 8b). Reads only.
        FIX-AF2: a file that cannot be opened or read (a link at the path: O_NOFOLLOW, no permission, ...) is reported as a
        problem line instead of raising, and an unfinished last line that holds only white space (skipped as a line by
        _scan, yet it halts every publication) is reported too. FIX-AF3: a store file not yet created (FileNotFoundError:
        _scan reads it as no lines, finished) and a zero-byte file both report nothing: no answer has been published yet,
        and the first publish creates the file; every other open or read error stays a problem line. FIX-AF4: a missing
        file whose parent folder is missing too IS a problem line (publish cannot create the file there)."""
        if not os.path.lexists(self._path):
            folder = os.path.dirname(os.path.abspath(self._path)) or "."
            if not os.path.isdir(folder):
                return ["the answer store's folder does not exist: no answer can be published until it is created "
                        "(RUNBOOK section 8b)"]
        try:
            lines, ends = self._scan()
        except OSError as exc:
            return [f"the answer store file cannot be opened or read ({type(exc).__name__}: {exc.strerror or exc}): "
                    "no answer can be read or published until it is repaired (RUNBOOK section 8b)"]
        out = []
        if not ends and not any(line.torn for line in lines):
            out.append("the file ends with an unfinished last line of white space only: every publication is refused "
                       "until it is repaired (RUNBOOK section 8b)")
        out += [f"line {line.number}: not a signed panel answer"
               + (" (an unfinished last line)" if line.torn else "")
               + (f" (names job {line.named_job})" if line.named_job else "")
               for line in lines if line.record is None]
        # FIX-AE1 M2: a judging (job, binding) that holds answers of TWO judging records is reported (legacy stores)
        digests: dict[tuple[str, str], set[str]] = {}
        for line in lines:
            if line.record is not None:
                digests.setdefault((str(line.record["job_id"]), str(line.record["panel_sha256"])), set()).add(
                    str(line.record["judging_record_sha256"]))
        for (job_id, _binding), values in sorted(digests.items()):
            if len(values) > 1:
                out.append(f"job {job_id}: its answers name {len(values)} judging records (refused until repaired, "
                           "RUNBOOK section 8b)")
        for line in lines:
            # FIX-AD1: a line in the form of an answer whose signature does not hold (or whose judge is on no list) is
            # reported too; it was refused only when its job was read
            if line.record is None or line.envelope is None:
                continue
            try:
                self._open_answer(line.envelope, judge=str(line.record["judge"]))
            except Exception:  # noqa: BLE001 - any failure to verify is reported (reads only)
                out.append(f"line {line.number}: a panel answer whose signature does not hold (names job "
                           f"{line.record['job_id']})")
        return out

    def _refuse_damage(self, lines: Sequence[_StoreLine], job_id: str) -> None:
        damaged = self._damage_for(lines, job_id)
        _need(not damaged, f"{STORE_DAMAGED} at {', '.join(damaged)} (job {job_id}): nothing of this job's answers is "
                           "read or written until a person repairs it (RUNBOOK-JUDGES-V15R5T.md section 8b); the other "
                           "jobs' answers are not affected")

    def _open_answer(self, envelope: Mapping[str, Any], judge: str | None = None) -> dict[str, Any]:
        signer = envelope.get("signer") if isinstance(envelope, Mapping) else None
        record = S.open_signed(envelope, S.DOMAIN_PANEL_ANSWER, key_type_of=self._judges.key_type_of,
                               signer=judge if judge is not None else signer)
        if set(record) != PANEL_ANSWER_RECORD_FIELDS or record.get("schema") != PANEL_ANSWER_SCHEMA:
            raise ValueError("a stored panel answer has another form")
        if record["judge"] != S.parse(envelope).signer:
            raise ValueError("a stored panel answer is signed by another key than its judge's")
        return record

    @staticmethod
    def _key(record: Mapping[str, Any]) -> tuple[str, str, str]:
        return str(record["judge"]), str(record["job_id"]), str(record["panel_sha256"])

    def identity(self) -> tuple[int, int] | None:
        """FIX-AD1: the store file's identity (device, inode) at its path now, not following a link; None = no file."""
        try:
            seen = os.lstat(self._path)
        except FileNotFoundError:
            return None
        return seen.st_dev, seen.st_ino

    def sync(self, expected: tuple[int, int] | None = None) -> None:
        """FIX-AC1 R1 (RC5 audit: resume read a visible batch whose publication had failed its sync): the answer file and
        its folder are synced NOW; a failure raises PanelVerdictRefused (no verdict is asked on answers that may not
        survive a power cut). A missing file is refused too (nothing to resume). FIX-AD1: opened without following a link;
        expected = the file identity the caller read the answers from: another file at the path now is refused."""
        try:
            fd = os.open(self._path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise PanelVerdictRefused(f"the panel answer store cannot be opened to make it durable: {exc}") from None
        try:
            if expected is not None:
                opened = os.fstat(fd)
                _need((opened.st_dev, opened.st_ino) == tuple(expected),
                      "the panel answer store file was replaced after its answers were read: no verdict is asked")
            os.fsync(fd)
        except OSError as exc:
            raise PanelVerdictRefused(f"the panel answer store could not be made durable (file sync): {exc}") from None
        finally:
            os.close(fd)
        try:
            _fsync_folder(self._path)
        except OSError as exc:
            raise PanelVerdictRefused(f"the panel answer store could not be made durable (folder sync): {exc}") from None

    def publish(self, envelopes: Sequence[Mapping[str, Any]], protected: Iterable[str] = ()) -> None:
        """Append signed answers. Each NEW answer is opened and checked first (signature, key type on file) and must
        come from a CURRENT judge identity; the stored lines give the keys already held by their form (FIX-AB1 item 4
        (b): their signatures were checked when they were published; a retired identity no longer breaks this call).
        The same answer again is kept once; another answer under a key that has one is refused; a job with a damaged
        line is refused (nothing of this call is written). One writer at a time (a file lock); the write is complete or
        raises; the file and its folder are synced before this call returns, also when nothing was new."""
        if not envelopes:
            return
        guarded = list(protected)
        with self._lock:
            # FIX-AD1: read and append through ONE descriptor (no link followed): the lines checked are the file written
            try:
                fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except OSError as exc:
                raise PanelVerdictRefused(f"the panel answer store cannot be opened: {exc}: nothing was written") from None
            try:
                # FIX-AC1 R2: the file OPENED is none of the marketplace's own files (same device and inode), checked on
                # the open descriptor before anything is written
                opened = os.fstat(fd)
                for other in guarded:
                    try:
                        theirs = os.stat(other)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        # FIX-AD1: a protected file that cannot be checked refuses cleanly (fail closed)
                        raise PanelVerdictRefused(f"a marketplace file cannot be checked against the answer store "
                                                  f"({exc.strerror or exc}): nothing was written") from None
                    _need((opened.st_dev, opened.st_ino) != (theirs.st_dev, theirs.st_ino),
                          "the panel answer store file is one of the marketplace's own files: nothing was written")
                fcntl.flock(fd, fcntl.LOCK_EX)
                lines, ends = self._scan(fd)
                held = {self._key(line.record): line.envelope["payload_sha256"]
                        for line in lines if line.record is not None and line.envelope is not None}
                # FIX-AD1: ONE judging record per judging (job, binding), checked under the writer lock
                judged: dict[tuple[str, str], str] = {}
                judged_all: dict[tuple[str, str], set[str]] = {}
                for line in lines:
                    if line.record is not None:
                        key = (str(line.record["job_id"]), str(line.record["panel_sha256"]))
                        judged.setdefault(key, str(line.record["judging_record_sha256"]))
                        judged_all.setdefault(key, set()).add(str(line.record["judging_record_sha256"]))
                # FIX-AE1 M2: a binding that already holds two judging records (a legacy store) takes no further answer
                mixed = {key for key, values in judged_all.items() if len(values) > 1}
                new_lines = []
                for envelope in envelopes:
                    data = S.parse(envelope).to_dict()
                    record = self._open_answer(data)
                    _need(self._judges.is_current(record["judge"]),
                          f"judge {record['judge']} is a retired identity: it signs no new answer")
                    self._refuse_damage(lines, str(record["job_id"]))
                    judging = (str(record["job_id"]), str(record["panel_sha256"]))
                    _need(judging not in mixed,
                          f"this judging (job {record['job_id']}) already holds answers of two judging records (a damaged "
                          "store, RUNBOOK section 8b): nothing was written")
                    _need(judged.setdefault(judging, str(record["judging_record_sha256"]))
                          == str(record["judging_record_sha256"]),
                          f"this judging already has answers from another judging record (job {record['job_id']}): "
                          "one judging record per judging, nothing was written")
                    key = self._key(record)
                    if key in held:
                        _need(held[key] == data["payload_sha256"],
                              f"judge {key[0]} already has another answer for this judging (one answer per judging)")
                        continue
                    held[key] = data["payload_sha256"]
                    new_lines.append(json.dumps(data, sort_keys=True, separators=(",", ":")))
                # FIX-AE1 M1: while the file ends with an unfinished line, NO answer is appended (of any job): the torn line is
                # never sealed into an ordinary answer by another job's write. It stays a damaged line until a person repairs it.
                # FIX-AF: a re-publish of answers already held (nothing new) is refused too while the torn line exists
                _need(ends or not envelopes,
                      "the panel answer store ends with an unfinished line (it stays a damaged line until a person repairs it, "
                      "RUNBOOK section 8b): no answer is appended while it exists; nothing was written")
                if new_lines:
                    blob = ("\n".join(new_lines) + "\n").encode("utf-8")
                    _write_all(fd, blob)
                os.fsync(fd)
            finally:
                os.close(fd)  # gives the file lock back
            _fsync_folder(self._path)

    def answer_of(self, judge: str, job_id: str, binding: str) -> dict[str, Any] | None:
        """The marketplace's reader (panel_answer_of): the VERIFIED answer of this judge for this judging, or None.
        An unreadable store, a damaged line of this job, two answers under this key, or an answer under this key whose
        signature does not hold raises."""
        lines, _ends = self._scan()
        self._refuse_damage(lines, job_id)
        found = [line for line in lines if line.record is not None
                 and (line.record["judge"], line.record["job_id"], line.record["panel_sha256"]) == (judge, job_id, binding)]
        if len(found) > 1:
            raise ValueError(f"the answer store holds two answers of {judge} for one judging")
        if not found:
            return None
        assert found[0].envelope is not None
        return self._open_answer(found[0].envelope, judge=judge)

    def answers_for(self, job_id: str, binding: str) -> list[dict[str, Any]]:
        """FIX-AB1 item 4 (a): every VERIFIED stored answer of this judging (one per judge), in file order. A damaged
        line of this job, two answers of one judge, or a signature that does not hold raises."""
        lines, _ends = self._scan()
        self._refuse_damage(lines, job_id)
        out, seen = [], set()
        for line in lines:
            if line.record is None or (line.record["job_id"], line.record["panel_sha256"]) != (job_id, binding):
                continue
            judge = line.record["judge"]
            _need(judge not in seen, f"the answer store holds two answers of {judge} for one judging")
            seen.add(judge)
            assert line.envelope is not None
            out.append(self._open_answer(line.envelope, judge=judge))
        return out


def _panel_snapshot(market: Any, job_id: str, result: ItemResult) -> tuple[dict[str, Any], dict[str, Any]]:
    """FIX-AF1: step 2 on ONE verified snapshot. The finalized judging record is taken once (finalized_record()), its own
    record_sha256 is checked against its content, and the live result is compared with it once; every check below, and
    everything later signed, published or handed to verdict(), comes from that one snapshot dict. The live result's
    seats and mark are never read again. Returns (the market's binding, the snapshot)."""
    info = market.panel_binding_of(job_id)
    # FIX-AF4: the market's binding must be of its schema (exact fields, str / int types, no Boolean or float for an int)
    # before it is compared with anything; the comparisons below are of canonical digests, never Python == alone
    market_digest = _binding_digest(info)
    _need(market_digest is not None,
          "the market's panel binding is not of its schema (its exact fields as texts and whole numbers): nothing is "
          "signed")
    fields = market.judge_fields(job_id)
    _need(isinstance(result, ItemResult), "a panel result of the judges' service is needed")
    # FIX-AC1 H2 (RC4 audit finding H2, confirmed in RC5): the result must have been judged under THIS binding (the one
    # the market checks now): a result judged before a reopen or an appeal (same item and round) is never signed as the
    # new judging's answers. A result that carries no binding (not built by JudgeItem.for_market_job) is refused too
    judged_under = getattr(result, "market_binding", None)
    _need(isinstance(judged_under, Mapping),
          "the panel result carries no market binding (judge the item built by JudgeItem.for_market_job): nothing is "
          "signed")
    assert isinstance(judged_under, Mapping)
    # FIX-AD1 H2 / FIX-AF1: the finalized judging record (made by the judges' service when the judging completed), read
    # ONCE; a result that is not finalized, a snapshot whose content does not give its own hash, or a result that now
    # differs from its finalized record is refused before anything is signed
    final = result.finalized_record() if callable(getattr(result, "finalized_record", None)) else None
    _need(isinstance(final, dict) and isinstance(final.get("record_sha256"), str),
          "the panel result is not a finalized judging record (the judges' service finalizes it when the judging "
          "completes): nothing is signed")
    assert isinstance(final, dict)
    # FIX-AF3 (order restored from RC9, ownership kept from AF2): a finalized record must be plain JSON (string keys,
    # dicts, lists, strings, integers, booleans, null), as the judges' service builds it. (1) The ORIGINAL record is
    # validated and hashed first (canonical_sha256 refuses a non-string key or a non-JSON value); any error refuses.
    # (2) Only then is the owned deep copy (JSON round trip) taken. (3) The copy must equal the original (a tuple, which
    # the canonical check lets through as a list, is refused here) and give the same hash. Every later check, the
    # signing and the verdict use ONLY the copy (a dict the caller's accessor still shares cannot change it later)
    # FIX-AF4: a record the canonical check refuses (a non-string key, a non-JSON value, a cycle) or that changes while it
    # is read (RuntimeError: a dict the accessor shares changed size during the traversal) is refused as not plain JSON;
    # it is never retried. A plain-JSON record whose content does not give its own hash is the mismatched snapshot
    source = final
    try:
        own = canonical_sha256({key: value for key, value in source.items() if key != "record_sha256"})
        plain = True
    except (TypeError, ValueError, RecursionError, RuntimeError):
        own, plain = None, False
    _need(plain,
          "the finalized judging record is not plain JSON (a non-string key or a value that is not JSON, or it changed "
          "while it was read): nothing is signed")
    _need(isinstance(own, str) and own == source.get("record_sha256"),
          "the finalized judging record does not match its own hash (a mismatched snapshot): nothing is signed")
    try:
        final = json.loads(json.dumps(source))
        same = final == source
        copied = canonical_sha256({key: value for key, value in final.items() if key != "record_sha256"})
    except (TypeError, ValueError, RecursionError, RuntimeError):
        same, copied = False, None
    _need(isinstance(final, dict) and same and copied == own and final.get("record_sha256") == own,
          "the finalized judging record is not plain JSON (its owned copy differs from it): nothing is signed")
    assert isinstance(final, dict)
    live = result.to_dict()  # FIX-AF4: a live record without its digest refuses (never a KeyError)
    _need(isinstance(live, Mapping) and live.get("record_sha256") == final["record_sha256"],
          "the panel result changed after its judging completed (it is not its finalized judging record): nothing is "
          "signed; judge the job again")
    # FIX-AF2: the held mark is read from flags, which must be a dict that names held_q_bp (no empty default: a record
    # without it is refused, never read as "not held")
    flags = final.get("flags")
    _need(isinstance(flags, dict) and "held_q_bp" in flags,
          "the finalized judging record carries no held-mark flag (flags.held_q_bp): nothing is signed")
    assert isinstance(flags, dict)
    q_bp = final.get("q_bp")
    _need(final.get("status") == STATUS_JUDGED and isinstance(q_bp, int) and not isinstance(q_bp, bool)
          and flags["held_q_bp"] is None,
          f"the panel did not judge this item ({final.get('status')}: {final.get('why')})")
    _need(final.get("item_id") == fields.get("item_id") == job_id, "the panel judged another item")
    drand = final.get("drand") if isinstance(final.get("drand"), dict) else {}
    _need(isinstance(drand.get("round"), int) and not isinstance(drand.get("round"), bool)
          and int(drand["round"]) == int(info["drand_round"]) == int(fields.get("drand_round") or 0),
          "the panel was drawn from another drand round than the job's")
    _need(bool(fields.get("dispute")) or bool(fields.get("appeal")), "the job is not in a dispute or appeal")
    _need((info["phase"] == "appeal") == bool(fields.get("appeal")), "the panel phase is not the job's")
    plan = final.get("plan")
    _need(isinstance(plan, dict) and list(plan.get("tiers") or ()) == [TIER_S] * SEATS and plan.get("judged") is True,
          "a dispute or appeal verdict needs the 5 tier-S panel")
    seats = final.get("seats")
    _need(isinstance(seats, list) and len(seats) == SEATS, "a dispute or appeal panel has exactly five seats")
    assert isinstance(seats, list)
    _need(all(isinstance(seat, dict) and seat.get("source") == "drawn" and seat.get("tier") == TIER_S
              and isinstance(seat.get("mark_bp"), int) and not isinstance(seat.get("mark_bp"), bool)
              and isinstance(seat.get("family_id"), str) for seat in seats),
          "every seat is a drawn tier-S judge with a mark (the local model never holds a seat)")
    _need(len({seat["family_id"] for seat in seats}) == SEATS, "the five seats are five distinct families")
    marks = [int(seat["mark_bp"]) for seat in seats]
    _need(q_bp == panel.median_bp(marks), "the panel's mark is not the median of its five seat marks")
    # FIX-AF4: the snapshot's binding (the one signed) and the binding the result was judged under must have the SAME
    # canonical bytes as the market's binding (schema-typed digests), not merely compare equal in Python
    _need(_binding_digest(final.get("market_binding")) == market_digest and _binding_digest(judged_under) == market_digest
          and final.get("market_binding") == dict(info) and dict(judged_under) == dict(info),
          "the panel result was judged under another market binding (before a reopen or an appeal, or another "
          "delivery): it is never signed as this judging's answers; judge the job again")
    return info, final


def check_panel_result(market: Any, job_id: str, result: ItemResult) -> dict[str, Any]:
    """Step 2: the panel result is THIS judging's 5 tier-S result. Returns the market's binding (panel_binding_of).
    FIX-AF1: every check runs on the one verified snapshot of the finalized judging record (_panel_snapshot)."""
    info, _final = _panel_snapshot(market, job_id, result)
    return info


def _sign_snapshot(job_id: str, info: Mapping[str, Any], final: Mapping[str, Any], judges: PanelJudges
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """FIX-AF1: the five answers and panel rows, made ONLY from the verified snapshot (its seats and its hash)."""
    judging = str(final["record_sha256"])
    envelopes, rows = [], []
    for seat in final["seats"]:
        family = str(seat["family_id"])
        mark = int(seat["mark_bp"])
        judge = judges.for_family(family)
        _need(judge.signer is not None, f"the judging host holds no signer for family {family}")
        answer = {"schema": PANEL_ANSWER_SCHEMA, "netuid": info["netuid"], "judge": judge.judge_id,
                  "family_id": family, "job_id": job_id, "delivery_sha256": info["delivery_sha256"],
                  "drand_round": info["drand_round"], "phase": info["phase"], "quality_bp": mark,
                  "panel_sha256": info["panel_sha256"], "reopen_sha256": info["reopen_sha256"],
                  "judging_record_sha256": judging}
        envelopes.append(S.seal(answer, S.DOMAIN_PANEL_ANSWER, judge.signer).to_dict())
        rows.append({"judge": judge.judge_id, "tier": TIER_S, "local": False, "job_id": job_id,
                     "delivery_sha256": info["delivery_sha256"], "drand_round": info["drand_round"],
                     "phase": info["phase"], "quality_bp": mark,
                     "proof_sha256": DEF.appeal_answer_sha256(answer)})
    _need(len({row["judge"] for row in rows}) == SEATS, "five distinct judges answer")
    return envelopes, rows, judging


def sign_panel_answers(market: Any, job_id: str, result: ItemResult, judges: PanelJudges
                       ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Steps 2-3: (the five signed answer envelopes, the five panel rows for verdict(), the judging record hash).
    FIX-AF1: checked and signed from ONE verified snapshot of the finalized judging record."""
    _info, final = _panel_snapshot(market, job_id, result)
    # FIX-AF3: the binding signed is the verified snapshot's own (proven equal to the market's binding in _panel_snapshot)
    return _sign_snapshot(job_id, final["market_binding"], final, judges)


def _check_extra(verdict_extra: Mapping[str, Any]) -> None:
    """FIX-AB1 item 4 (d)(e): what may go on to verdict() with the panel rows - checked before anything is signed."""
    _need("panel_answers" not in verdict_extra, "the panel rows are made here, never handed in")
    _need(not ({"appeal_answers", "appeal_sha256"} & set(verdict_extra)),
          "a seeded Q2 appeal verdict is given by its five appeal judges' own answers (Marketplace.verdict("
          "appeal_sha256=..., appeal_answers=...), read through appeal_answer_of), never through the panel answer store")
    _need(set(verdict_extra) <= VERDICT_EXTRA_ALLOWED,
          "verdict() takes only " + ", ".join(sorted(VERDICT_EXTRA_ALLOWED)) + " beside the panel rows here")


def _check_settings(market: Any, judges: PanelJudges, store: PanelAnswerStore) -> None:
    """FIX-AB1 item 4 (e) (RC4 audits review M4, review M1 + L): the marketplace can take this panel's verdict at all -
    asked BEFORE any answer is signed or written (Marketplace.panel_settings_problem)."""
    problem = market.panel_settings_problem(store.answer_of, judges.authorised(), store.path)
    _need(problem is None, f"nothing was signed or published: {problem}")


def give_panel_verdict(market: Any, job_id: str, result: ItemResult, judges: PanelJudges, store: PanelAnswerStore,
                       **verdict_extra: Any) -> dict[str, Any]:
    """Steps 1-5: sign the five answers, publish them durably, then call Marketplace.verdict() with panel_answers.
    verdict_extra goes to verdict() unchanged: only wrong_category / category_answers (FIX-AB1 item 4: a seeded Q2
    appeal is refused here, before anything is signed). The marketplace's settings are checked first. A judging whose
    answers the store already holds from ANOTHER panel result is refused before signing (one answer per judging; the
    verdict is given from the stored answers by resume_panel_verdict). Returns the signed verdict record. A refusal of
    the market (MarketError) is raised as it is: the answers stay published (evidence of the judging), no verdict is
    kept, and resume_panel_verdict (or this call with the same result) gives it again."""
    _check_extra(verdict_extra)
    _check_settings(market, judges, store)
    from roa.economy import market as M  # local import: the judges do not need the market otherwise

    # FIX-AF1: ONE verified snapshot of the finalized judging record; the signed rows, the published answers and the
    # verdict's mark all come from it (the live result is not read again after this check)
    info, final = _panel_snapshot(market, job_id, result)
    judging = str(final["record_sha256"])
    earlier = {answer["judging_record_sha256"] for answer in store.answers_for(job_id, info["panel_sha256"])}
    _need(earlier <= {judging},
          "this judging already has answers from an earlier panel result (judging record "
          + ", ".join(sorted(earlier)) + "): resume_panel_verdict gives the verdict from them; a fresh panel result is "
          "never signed over them (one answer per judging)")
    # FIX-AF2 (restores the RC8 check after the store read): the market's binding is read again right before signing and
    # must still be the binding of the verified snapshot; a change while the store was read signs and appends nothing.
    # The panel result is not read again
    now = market.panel_binding_of(job_id)
    # FIX-AF4: equal canonical bytes (schema-typed digests) of all three, not only Python ==
    now_digest = _binding_digest(now)
    _need(now_digest is not None and now_digest == _binding_digest(info) == _binding_digest(final.get("market_binding"))
          and isinstance(now, Mapping) and dict(now) == dict(info) == final.get("market_binding"),
          "the market's panel binding changed while the earlier answers were read (a reopen, an appeal or another "
          "delivery): nothing is signed or published; judge the job again")
    # FIX-AF3: the binding signed is the verified snapshot's own (just proven equal to the market's binding twice)
    envelopes, rows, judging = _sign_snapshot(job_id, final["market_binding"], final, judges)
    store.publish(envelopes, protected=_protected_paths(market))  # FIX-AC1 R2: identity rechecked at open
    return market.verdict(job_id, int(final["q_bp"]), M.METHOD_JUDGES, judging,  # type: ignore[arg-type]
                          panel_answers=rows, **verdict_extra)


def resume_panel_verdict(market: Any, job_id: str, judges: PanelJudges, store: PanelAnswerStore,
                         **verdict_extra: Any) -> dict[str, Any]:
    """FIX-AB1 item 4 (a) (RC4 audit review M4 (a); owner job 'a refused verdict lets the job get its verdict again'):
    the verdict of THIS judging from the five answers already in the store - after give_panel_verdict published them
    and the market refused the verdict for a passing reason (a pending copy, a failed Desk save, a restart in between).
    Checked before the call: the marketplace's settings; exactly five stored answers of this binding, five distinct
    judges, each the CURRENT identity of its family (a retired one is refused: the authorised list decides), five
    distinct families, ONE judging record, every answer naming this job's subnet, delivery, round, phase and reopen
    record; the verdict mark = the median of the five marks. The market then checks the rows again in full (reading
    every answer back through its panel reader). Nothing new is signed or written here."""
    _check_extra(verdict_extra)
    _check_settings(market, judges, store)
    from roa.economy import market as M  # local import: the judges do not need the market otherwise

    info = market.panel_binding_of(job_id)
    fields = market.judge_fields(job_id)
    _need(bool(fields.get("dispute")) or bool(fields.get("appeal")), "the job is not in a dispute or appeal")
    _need((info["phase"] == "appeal") == bool(fields.get("appeal")), "the panel phase is not the job's")
    # FIX-AD1: the store file the answers are read from is the file made durable and the file still there afterwards
    seen = store.identity()
    answers = store.answers_for(job_id, info["panel_sha256"])
    # FIX-AE1 M3: the file the answers were read from is still the file at the path (checked again after the sync below)
    _need(store.identity() == seen, "the panel answer store file was replaced while its answers were read: no verdict "
                                    "is asked")
    _need(len(answers) == SEATS, f"the answer store holds {len(answers)} of the five answers of this judging: nothing "
                                 "to resume (give_panel_verdict with the panel result publishes them)")
    _need(len({answer["judge"] for answer in answers}) == SEATS, "five distinct judges answer")
    _need(len({answer["family_id"] for answer in answers}) == SEATS, "the five answers are five distinct families")
    judgings = {answer["judging_record_sha256"] for answer in answers}
    _need(len(judgings) == 1, "the five stored answers come from more than one judging record")
    rows = []
    for answer in answers:
        _need(judges.is_current(answer["judge"]) and judges.for_family(answer["family_id"]).judge_id == answer["judge"],
              f"judge {answer['judge']} is not the current tier-S identity of family {answer['family_id']}")
        for name in ("netuid", "job_id", "delivery_sha256", "drand_round", "phase", "panel_sha256", "reopen_sha256"):
            _need(answer[name] == info[name], f"a stored answer names another {name} than this judging")
        mark = answer["quality_bp"]
        _need(isinstance(mark, int) and not isinstance(mark, bool) and 0 <= mark <= 10_000,
              "a stored mark is a whole number of basis points from 0 to 10000")
        rows.append({"judge": answer["judge"], "tier": TIER_S, "local": False, "job_id": job_id,
                     "delivery_sha256": info["delivery_sha256"], "drand_round": info["drand_round"],
                     "phase": info["phase"], "quality_bp": mark, "proof_sha256": DEF.appeal_answer_sha256(answer)})
    median = panel.median_bp([row["quality_bp"] for row in rows])
    # FIX-AC1 R1 (RC5 audit 'resume calls the market directly after reading signatures, without ensuring the answer file
    # and directory are durable'): the five answers are made durable (file + folder sync) before the verdict is asked
    _need(seen is not None, "the panel answer store has no file: nothing to resume")
    store.sync(expected=seen)
    _need(store.identity() == seen,
          "the panel answer store file was replaced while the verdict was being resumed: no verdict is asked")
    return market.verdict(job_id, median, M.METHOD_JUDGES, judgings.pop(), panel_answers=rows, **verdict_extra)


def _protected_paths(market: Any) -> list[str]:
    """FIX-AC1 R2: the marketplace's own files the answer store must never be (Marketplace.panel_protected_paths)."""
    named = getattr(market, "panel_protected_paths", None)
    return list(named()) if callable(named) else []
