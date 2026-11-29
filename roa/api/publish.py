"""The writing side of the publish folder (used by the validator, the Clerk, the Treasury, and tests).

The public API never imports this module's writer at run time: the API process should
not even have permission to write the folder. Publishing is done by the processes
that own the data, with this helper, so that every file

- is canonical JSON (keys sorted, no spaces, no floats), so its hash can be recomputed;
- appears whole or not at all (written to a temporary file, then renamed);
- is listed with its SHA-256 in MANIFEST.json.

A final Gazette is never replaced: publishing a second, different file for a day
that is already final is refused (the scoring law forbids a second vector that day).
The same holds for a day's evidence file: its hash goes on the chain before the
ranking is computed, so a second, different file for that day is refused.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from roa.api import views
from roa.api.store import DAY, MANIFEST_NAME, MANIFEST_SCHEMA, MONTH, VOTE_ID
from roa.common.canonical import canonical_json, is_sha256_hex, sha256_hex

GAZETTE_SCHEMA = "roa.gazette/1"
SCORES_SCHEMA = "roa.scores/1"
CITIZENS_SCHEMA = "roa.citizens/1"
VOTE_SCHEMA = "roa.vote/1"
VOTE_RECORD_SCHEMA = "roa.vote-record/1"
LEDGER_SCHEMA = "roa.ledger/1"
TREASURY_SCHEMA = "roa.treasury/1"
META_SCHEMA = "roa.publish-meta/1"
ANCHORS_SCHEMA = "roa.anchors/1"
EVIDENCE_SCHEMA = "roa.evidence/1"  # the same text as roa.validator.daily.EVIDENCE_SCHEMA


class PublishError(ValueError):
    """The record cannot be published as given."""


class Publisher:
    def __init__(self, root: str | os.PathLike[str]):
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _write(self, relative: str, record: Any) -> str:
        try:
            data = canonical_json(record)
        except TypeError as exc:
            raise PublishError(f"{relative}: {exc}") from None
        target = self._root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_name, 0o644)
            os.replace(temp_name, target)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        digest = sha256_hex(data)
        if relative != MANIFEST_NAME:
            self._update_manifest(relative, digest)
        return digest

    def _update_manifest(self, relative: str, digest: str) -> None:
        path = self._root / MANIFEST_NAME
        files: dict[str, str] = {}
        if path.is_file():
            files = dict(json.loads(path.read_bytes()).get("files", {}))
        files[relative] = digest
        self._write(MANIFEST_NAME, {"schema": MANIFEST_SCHEMA, "files": files})

    @staticmethod
    def _match(value: str, pattern: Any, what: str) -> str:
        if not isinstance(value, str) or not pattern.match(value):
            raise PublishError(f"{what} has an unexpected form")
        return value

    def meta(self, record: dict[str, Any]) -> str:
        return self._write("meta.json", {"schema": META_SCHEMA, **record})

    def citizens(self, as_of: str, rows: list[dict[str, Any]]) -> str:
        return self._write("citizens.json", {"schema": CITIZENS_SCHEMA, "as_of": self._match(as_of, DAY, "as_of"), "citizens": rows})

    def gazette(self, day: str, gazette: dict[str, Any], status: str) -> str:
        """Publish a day's Gazette (the output of DayResult.to_gazette()) as draft or final."""
        if status not in ("draft", "final"):
            raise PublishError("status must be draft or final")
        relative = f"days/{self._match(day, DAY, 'day')}/gazette.json"
        record = {"schema": GAZETTE_SCHEMA, **gazette, "status": status}
        if record.get("day") != day:
            raise PublishError("the gazette is for another day")
        existing = self._root / relative
        if existing.is_file():
            old = json.loads(existing.read_bytes())
            if old.get("status") == "final" and canonical_json(old) != canonical_json(record):
                raise PublishError("a final Gazette is already published for this day and cannot be replaced")
        return self._write(relative, record)

    def scores(self, day: str, rows: list[dict[str, Any]]) -> str:
        return self._write(f"days/{self._match(day, DAY, 'day')}/scores.json", {"schema": SCORES_SCHEMA, "day": day, "scores": rows})

    def evidence(self, day: str, document: dict[str, Any]) -> str:
        """Publish a day's frozen evidence file exactly as built (roa.validator.daily.build_evidence).

        Nothing is added to it: the SHA-256 returned here is the hash that goes on the
        chain. A day's evidence is never replaced by a different file.
        """
        relative = f"days/{self._match(day, DAY, 'day')}/evidence.json"
        if document.get("schema") != EVIDENCE_SCHEMA:
            raise PublishError("the record is not an evidence file")
        if document.get("day") != day:
            raise PublishError("the evidence file is for another day")
        existing = self._root / relative
        if existing.is_file():
            try:
                same = existing.read_bytes() == canonical_json(document)
            except TypeError as exc:
                raise PublishError(f"{relative}: {exc}") from None
            if not same:
                raise PublishError("an evidence file is already published for this day and cannot be replaced")
        return self._write(relative, document)

    def anchors(self, record: dict[str, Any]) -> str:
        """Publish the list of anchors (roa.governance.anchor.AnchorLog.to_dict())."""
        return self._write("anchors.json", {"schema": ANCHORS_SCHEMA, **record})

    def vote(self, vote_id: str, record: dict[str, Any]) -> str:
        if record.get("vote_id") != vote_id:
            raise PublishError("the record is for another vote")
        if record.get("status") not in ("open", "counted"):
            raise PublishError("vote status must be open or counted")
        return self._write(f"votes/{self._match(vote_id, VOTE_ID, 'vote_id')}/vote.json", {"schema": VOTE_SCHEMA, **record})

    def vote_record(self, vote_id: str, record: Mapping[str, Any]) -> str:
        """Publish the week's record of a vote exactly as written on Monday (MondayRecord.to_dict()).

        Its hash is in the vote and on the chain, so nothing is added inside it, and a
        second, different record for the same vote is refused.
        """
        relative = f"votes/{self._match(vote_id, VOTE_ID, 'vote_id')}/record.json"
        document = {"schema": VOTE_RECORD_SCHEMA, "vote_id": vote_id, "record": dict(record)}
        if views.record_view(document) is None:
            raise PublishError("the record does not have the fields of a week's record")
        existing = self._root / relative
        if existing.is_file():
            try:
                same = existing.read_bytes() == canonical_json(document)
            except TypeError as exc:
                raise PublishError(f"{relative}: {exc}") from None
            if not same:
                raise PublishError("a week's record is already published for this vote and cannot be replaced")
        return self._write(relative, document)

    def ledger(self, month: str, record: Mapping[str, Any]) -> str:
        """Publish one month of the public ledger (roa.treasury.public.ledger_month()).

        Refused, with nothing written: another currency; a field that is not public
        (the Entity's own copy of an entry holds a private note and the signer's name);
        entries of another month; a month that fails a check a reader will repeat
        (entry hashes, the hash chain, double entry, the listed accounts).
        """
        if record.get("currency", "USD") != "USD":
            raise PublishError("the ledger is in US dollars only")
        relative = f"ledger/{self._match(month, MONTH, 'month')}.json"
        if record.get("month", month) != month:
            raise PublishError("the record is for another month")
        extra = sorted(set(record) - set(views.LEDGER_FIELDS) - {"schema", "entries"})
        if extra:
            raise PublishError(f"the ledger record has a field that is not public: {extra[0]}")
        entries, accounts = record.get("entries"), record.get("accounts")
        if not isinstance(entries, list) or not isinstance(accounts, Mapping):
            raise PublishError("a month of the ledger needs its entries and its accounts (roa.treasury.public.ledger_month)")
        for position, entry in enumerate(entries, start=1):
            kept, dropped = views.ledger_entry_view(entry)
            if not isinstance(entry, Mapping) or dropped or set(kept) != set(views.LEDGER_ENTRY_FIELDS):
                raise PublishError(f"entry at position {position} is not a public ledger entry (a field is missing or is not public)")
        if entries:
            opening = record.get("opening_hash", entries[0].get("previous_hash"))
            closing = record.get("closing_hash", entries[-1].get("hash"))
        else:
            opening, closing = record.get("opening_hash"), record.get("closing_hash")
        if not is_sha256_hex(opening) or not is_sha256_hex(closing):
            raise PublishError("a month of the ledger needs the hash it opens on and the hash it closes on")
        document = {"schema": LEDGER_SCHEMA, "currency": "USD", "month": month, "accounts": dict(accounts), "entries": entries,
                    "opening_hash": opening, "closing_hash": closing}
        if "head_hash" in record:
            if not is_sha256_hex(record["head_hash"]):
                raise PublishError("head_hash is not a SHA-256 hash")
            document["head_hash"] = record["head_hash"]
        failed = [name for name, passed in views.check_ledger(document, entries).items() if passed is False]
        if failed:
            raise PublishError(f"the month fails the check '{failed[0]}': publish each month with roa.treasury.public.ledger_month()")
        return self._write(relative, document)

    def treasury(self, statement: Mapping[str, Any]) -> str:
        """Publish the Treasury's daily statement (roa.treasury.public.daily_statement()).

        Refused, with nothing written: another currency; a field that is not on the
        public list; a statement that fails a check a reader will repeat (the totals,
        the largest single payment, the week's budget worked out again).
        """
        if statement.get("currency", "USD") != "USD":
            raise PublishError("the statement is in US dollars only")
        document = {"schema": TREASURY_SCHEMA, "currency": "USD", **statement}
        view = views.treasury_view(document)
        if view["fields_withheld"]:
            raise PublishError("the statement has a field that is not public")
        missing = sorted(set(views.TREASURY_FIELDS) - set(document))
        if missing:
            raise PublishError(f"the statement has no '{missing[0]}' (roa.treasury.public.daily_statement)")
        failed = [name for name, passed in view["checks"].items() if passed is False]
        if failed:
            raise PublishError(f"the statement fails the check '{failed[0]}'")
        return self._write("treasury.json", document)
