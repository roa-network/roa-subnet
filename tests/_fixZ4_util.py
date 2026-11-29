"""FIX-Z part 4 (row Z-12 = Z4-3): test-side helpers that write a host's journal file and Desk file again, to play an
older Desk snapshot or a journal that lacks / alters the Desk's intake receipt of an answer.

The journal file is written back as a whole, well-formed, hash-linked file (one canonical line per unit, each naming the
hash of the line before it: the form of test_judges_v15_s1c._chain); the Desk file's journal head is removed (a Desk file
without it has seen nothing: no head check), so ONLY the replay decides. Nothing here weakens a rule: it only writes
test files; the production checks are untouched. Throwaway keys only. Written on a host without pytest: NOT run here.
"""

from __future__ import annotations

import json

from roa.common.canonical import canonical_json, hash_canonical
from roa.economy import market as M
from roa.economy import signed as S

INTAKES = (getattr(M, "ANSWER_INTAKE_SCHEMA", "roa.answer-intake/1"), getattr(M, "DISPUTE_INTAKE_SCHEMA", "roa.dispute-intake/1"))


def is_intake(envelope) -> bool:
    return S.parse(envelope).record().get("schema") in INTAKES


def units(files):
    data = files.journal.read_bytes()
    assert data == b"" or data.endswith(b"\n")
    return [json.loads(line) for line in data.split(b"\n")[:-1]]


def write_units(files, record_sets):
    """The journal file again from these record sets (empty sets dropped), and the Desk file without its journal head."""
    out, prev = [], M.JOURNAL_GENESIS_HASH
    for seq, records in enumerate([rows for rows in record_sets if rows], start=1):
        body = {"schema": M.JOURNAL_UNIT_SCHEMA, "seq": seq, "prev": prev, "records": records}
        prev = hash_canonical(body)
        out.append(canonical_json({**body, "hash": prev}) + b"\n")
    files.journal.write_bytes(b"".join(out))
    raw = json.loads(files.desk.read_bytes())
    raw.pop(M.JOURNAL_HEAD_KEY, None)
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())


def map_journal(files, change):
    """change(records of one unit) -> the records that unit holds instead."""
    write_units(files, [change(list(unit["records"])) for unit in units(files)])


def drop_journal_intakes(files):
    """The journal without any Desk intake receipt (the answers stay)."""
    map_journal(files, lambda records: [item for item in records if not is_intake(item)])


def drop_desk_intakes(files):
    """The Desk file without its intake receipts (ANSWER_INTAKE_KEY): an older Desk snapshot."""
    raw = json.loads(files.desk.read_bytes())
    raw.pop(M.ANSWER_INTAKE_KEY, None)
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())


def resign_intake(envelope, desk, **changes):
    """The same intake receipt with changes, signed again by the Desk key (a VALID Desk signature)."""
    signed = S.parse(envelope)
    record = dict(signed.record())
    record.update(changes)
    return S.seal(record, signed.domain, desk).to_dict()
