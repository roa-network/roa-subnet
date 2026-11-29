"""Safe, read-only access to the publish folder.

Layout (every file is JSON without floating-point numbers):

    meta.json                          facts about this publication (subnet, network, time)
    citizens.json                      the public part of the Citizen Registry
    days/<YYYY-MM-DD>/gazette.json     the day's ranking and weight vector
    days/<YYYY-MM-DD>/scores.json      the day's scores
    days/<YYYY-MM-DD>/evidence.json    the day's frozen evidence file (its hash is on the chain)
    anchors.json                       the public list of anchors written on the chain
    votes/<vote id>/vote.json          one vote: ballots and, once counted, the tally
    votes/<vote id>/record.json        the week's record written on Monday: proposals, roll, closing round
    ledger/<YYYY-MM>.json              the public copy of the US-dollar ledger for a month
    treasury.json                      the Treasury's daily statement: holdings, liquid treasury, the week's budget
    MANIFEST.json                      optional: SHA-256 of every file above

Rules of this module
- A name that comes from a request is matched against a strict pattern before it
  touches the file system, and the final path must still lie inside the folder.
- Files are opened for reading only, and a file above the size limit is refused.
- A file with a floating-point number is refused: published amounts are whole
  numbers or decimal text, so that hashes can be recomputed bit for bit.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 8 * 1024 * 1024
MANIFEST_NAME = "MANIFEST.json"
MANIFEST_SCHEMA = "roa.manifest/1"

DAY = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
VOTE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class NotPublished(LookupError):
    """There is no such record in the publish folder."""


class BadPublication(RuntimeError):
    """A published file cannot be served as it is (too large, not JSON, floats, bad hash)."""


@dataclass(frozen=True)
class Document:
    """One published file: its parsed content, its hash, and what the manifest says."""

    relative_path: str
    data: Any
    sha256: str
    #: True: the manifest lists this hash. False: it lists another. None: no manifest, or not listed.
    manifest_ok: bool | None


def refuse_bad_manifest(document: Document) -> Document:
    """Pass a file on only if the manifest does not contradict it."""
    if document.manifest_ok is False:
        raise BadPublication("the file does not match the manifest")
    return document


def _no_floats(text: str) -> Any:
    raise BadPublication("a published file holds a floating-point number")


def _no_constants(text: str) -> Any:
    raise BadPublication("a published file holds NaN or Infinity")


class PublishStore:
    def __init__(self, root: str | os.PathLike[str]):
        self._root = Path(root).resolve()

    @property
    def root(self) -> Path:
        return self._root

    # -- paths --------------------------------------------------------------

    def _inside(self, relative: str) -> Path:
        candidate = (self._root / relative).resolve()
        if candidate != self._root and self._root not in candidate.parents:
            raise NotPublished(relative)
        return candidate

    def _read_bytes(self, relative: str) -> bytes:
        path = self._inside(relative)
        try:
            if not path.is_file():
                raise NotPublished(relative)
            if path.stat().st_size > MAX_FILE_BYTES:
                raise BadPublication(f"{relative} is larger than {MAX_FILE_BYTES} bytes")
            with open(path, "rb") as handle:
                return handle.read(MAX_FILE_BYTES + 1)
        except OSError:
            raise NotPublished(relative) from None

    def _manifest(self) -> dict[str, str] | None:
        try:
            raw = self._read_bytes(MANIFEST_NAME)
        except NotPublished:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            raise BadPublication("the manifest is not JSON") from None
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA or not isinstance(files, dict):
            raise BadPublication("the manifest has an unexpected form")
        return {str(k): str(v) for k, v in files.items()}

    def read(self, relative: str) -> Document:
        """Read one published JSON file by its path inside the folder."""
        raw = self._read_bytes(relative)
        digest = hashlib.sha256(raw).hexdigest()
        try:
            data = json.loads(raw, parse_float=_no_floats, parse_constant=_no_constants)
        except BadPublication:
            raise
        except (ValueError, RecursionError):
            raise BadPublication(f"{relative} is not valid JSON") from None
        manifest = self._manifest()
        listed = None if manifest is None else manifest.get(relative)
        return Document(relative_path=relative, data=data, sha256=digest, manifest_ok=None if listed is None else listed == digest)

    # -- named records ------------------------------------------------------

    def meta(self) -> Document:
        return self.read("meta.json")

    def citizens(self) -> Document:
        return self.read("citizens.json")

    def gazette(self, day: str) -> Document:
        return self.read(f"days/{self._day(day)}/gazette.json")

    def scores(self, day: str) -> Document:
        return self.read(f"days/{self._day(day)}/scores.json")

    def evidence(self, day: str) -> Document:
        """The day's frozen evidence file. Its bytes are canonical JSON, so the hash of
        the parsed content written again as canonical JSON is the hash of the file."""
        return self.read(f"days/{self._day(day)}/evidence.json")

    def anchors(self) -> Document:
        return self.read("anchors.json")

    def vote(self, vote_id: str) -> Document:
        if not isinstance(vote_id, str) or not VOTE_ID.match(vote_id):
            raise NotPublished("vote")
        return self.read(f"votes/{vote_id}/vote.json")

    def vote_record(self, vote_id: str) -> Document:
        """The week's record of a vote (MondayRecord.to_dict()), whose hash the vote names."""
        if not isinstance(vote_id, str) or not VOTE_ID.match(vote_id):
            raise NotPublished("vote")
        return self.read(f"votes/{vote_id}/record.json")

    def ledger(self, month: str) -> Document:
        if not isinstance(month, str) or not MONTH.match(month):
            raise NotPublished("ledger month")
        return self.read(f"ledger/{month}.json")

    def treasury(self) -> Document:
        """The Treasury's daily statement (roa.treasury.public.daily_statement())."""
        return self.read("treasury.json")

    @staticmethod
    def _day(day: str) -> str:
        if not isinstance(day, str) or not DAY.match(day):
            raise NotPublished("day")
        return day

    # -- listings -----------------------------------------------------------

    def _names(self, folder: str, pattern: re.Pattern[str], want_dirs: bool) -> list[str]:
        base = self._inside(folder)
        if not base.is_dir():
            return []
        names = []
        for entry in base.iterdir():
            name = entry.name if want_dirs else entry.name.removesuffix(".json")
            if not pattern.match(name):
                continue
            if want_dirs and entry.is_dir() and not entry.is_symlink():
                names.append(name)
            elif not want_dirs and entry.is_file() and entry.name.endswith(".json") and not entry.is_symlink():
                names.append(name)
        return sorted(names)

    def days(self) -> list[str]:
        return self._names("days", DAY, want_dirs=True)

    def votes(self) -> list[str]:
        return self._names("votes", VOTE_ID, want_dirs=True)

    def ledger_months(self) -> list[str]:
        return self._names("ledger", MONTH, want_dirs=False)

    def latest_day(self) -> str:
        days = self.days()
        if not days:
            raise NotPublished("no day has been published")
        return days[-1]
