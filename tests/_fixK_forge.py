"""FIX-K (release merge 27 Nov, NC-I3): the test-side forgery of a 'two moments' closing.

The production settle() now writes the escrow ledger entry's own time into the closing record (and into the Desk
file's finished-job marker) even when a test removes the ledger gate, so a market 'without the rule' can no longer
WRITE the bad files the ledger-time start tests need. These tests therefore make the bad files themselves: after a
real settlement they re-sign the job's closing record(s) with ANOTHER time (with the Desk's own key, the only key a
closing record takes), put the re-signed copy into the Desk file's marker too, and write the journal file again as a
whole, well-formed, hash-linked file with the Desk file's journal head moved to it. The journal and the Desk file
then pass every form check; only the time of the movement is wrong - which is what the start must see and refuse.

Nothing here weakens a rule: it only writes test files; the production checks are untouched. Throwaway keys only.
"""

from __future__ import annotations

import json

import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import signed as S

CLOSING_TIME_FIELDS = ("settled_utc", "refunded_utc")


def _of_job(record, job_id):
    name = record.get("job_id")
    return isinstance(name, str) and (name == job_id or name.startswith(job_id + "/"))


def _swap(value, renamed):
    """value with every string that is an old payload hash replaced by its new one (deep)."""
    if isinstance(value, str):
        return renamed.get(value, value)
    if isinstance(value, list):
        return [_swap(item, renamed) for item in value]
    if isinstance(value, dict):
        return {key: _swap(item, renamed) for key, item in value.items()}
    return value


def _resign_all(envelopes, job_id, when, desk):
    """The envelopes with the job's closing records dated `when` and re-signed by the Desk; a record of the job
    that names a re-signed record's hash is re-signed naming the new hash. Returns (envelopes, renamed)."""
    renamed, out = {}, []
    for envelope in envelopes:
        signed = S.parse(envelope)
        record = signed.record()
        if _of_job(record, job_id) and any(field in record for field in CLOSING_TIME_FIELDS):
            for field in CLOSING_TIME_FIELDS:
                if field in record:
                    record[field] = when
            new = S.seal(record, signed.domain, desk).to_dict()
            renamed[envelope["payload_sha256"]] = new["payload_sha256"]
            out.append(new)
        else:
            out.append(envelope)
    # a second pass: a record of the job that names a re-signed record (a receipt) names the new one
    final = []
    for envelope in out:
        signed = S.parse(envelope)
        record = signed.record()
        if renamed and _of_job(record, job_id) and envelope["payload_sha256"] not in renamed.values():
            changed = _swap(record, renamed)
            if changed != record:
                final.append(S.seal(changed, signed.domain, desk).to_dict())
                continue
        final.append(envelope)
    return final, renamed


def closing_said_at(host, w, job_id, when, *, journal=True, marker=True):
    """Re-sign the closing record(s) of job_id so that they say `when` (the Desk's key), in the journal file
    (journal=True: its LAST unit that closes the job) and in the Desk file's finished-job marker (marker=True:
    its copy of the records and its utc). The journal file is written again whole and hash-linked; the Desk
    file's journal head follows it. The running process is gone first (it writes nothing more)."""
    host.gone()
    ledger, desk_bytes, journal_bytes = host.files()
    desk_raw = json.loads(desk_bytes)
    renamed = {}
    if journal and journal_bytes:
        sets = [unit["records"] for unit in host.units()]
        index = max(i for i, records in enumerate(sets)
                    if any(_of_job(S.parse(item).record(), job_id)
                           and any(f in S.parse(item).record() for f in CLOSING_TIME_FIELDS) for item in records))
        sets[index], renamed = _resign_all(sets[index], job_id, when, w.desk)
        assert renamed, "no closing record of this job in the journal file"
        journal_bytes = s1c._chain(sets)
        head = desk_raw.get(M.JOURNAL_HEAD_KEY)
        if isinstance(head, dict) and isinstance(head.get("units"), int) and head["units"] >= 1:
            line = journal_bytes.split(b"\n")[head["units"] - 1]
            desk_raw[M.JOURNAL_HEAD_KEY] = {"units": head["units"], "hash": json.loads(line)["hash"]}
    if marker:
        kept = desk_raw.get(M.TERMINAL_KEY, {}).get(job_id)
        assert kept is not None, "no finished-job marker of this job in the Desk file"
        kept = dict(kept, utc=when, day=when[:10])
        if "records" in kept:
            kept["records"], more = _resign_all(kept["records"], job_id, when, w.desk)
            renamed.update(more)
        desk_raw[M.TERMINAL_KEY] = dict(desk_raw[M.TERMINAL_KEY], **{job_id: kept})
    host.files(ledger, json.dumps(desk_raw, sort_keys=True).encode(), journal_bytes)
    return renamed
