"""FIX-Z part 2, finding Z2-1 (RC2 audit review H2 + review M3; an owner ruling 'ONE book of record with ONE writer =
the escrow ledger file ... mismatch at start = structural stop', an owner ruling).

1. The start compares the escrow ledger FILE with the ledger handed in ENTRY BY ENTRY. FIX-Y (CANDIDATE-RELEASE-2,
   an earlier candidate tree roa/economy/market.py _start_from_files) compared the claimed head and the entry count only: a
   file with that head and count and another entry inside was REWRITTEN from memory (adopt_file said no, persist_to
   wrote) when the ledger was not bound yet, and STARTED ON when it was bound. Now both STOP and no file changes.
2. An existing ledger file is never rewritten from memory: a file holding this very book in another JSON layout (not the
   bytes the ledger writes) STOPS (FIX-Y rewrote it).
3. The three stores' paths are checked for collisions BEFORE anything is read, created or bound (FIX-Y bound the ledger
   with persist_to before the gate that checks the paths was installed, and never checked the journal path): a
   journal_path that is the ledger path, a ledger_path that is the Desk path, a journal_path that is the Desk path STOP
   and create nothing.

Set-up copied from the nearest existing tests (test_merge_fixY1_ledger_one_writer: the judges' s1c Host with all three
files, a REAL restart from the files). Every refusal case FAILS on fixY (it rewrote / started / wrote a file); the last test
is a keep guard (a byte-identical file is adopted, no file changes). Written on a host without pytest: NOT run here; the
operator's run decides.
"""

from __future__ import annotations

import json

from roa.economy import escrow as E
from roa.economy import market as M
from test_judges_v15_s1c import CLOSE, Host, _accepted, end_every_process  # noqa: F401 (the autouse fixture of that module)

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (DEFS J4)

MISMATCH = "is not the one in its ledger file"


def _other_entry(original: bytes) -> bytes:
    """The same book's head and length, but entry 1 says another thing (its own hash field left as it was)."""
    data = json.loads(original)
    assert len(data["entries"]) >= 2
    data["entries"][0]["note"] = "another note: the same head, the same length"
    return json.dumps(data, indent=1, sort_keys=True).encode("utf-8")


def test_fixZ2_1_a_ledger_file_with_the_same_head_and_length_but_another_entry_stops_and_is_never_rewritten(tmp_path):
    host, w = _accepted(tmp_path)
    ledger_file, desk, journal = host.files()
    real = E.EscrowLedger.from_dict(json.loads(ledger_file), w.oracle, w.clock)  # the real book, in memory, not bound
    host.files(_other_entry(ledger_file), desk, journal)
    text = host.refused(MISMATCH, M.MarketStopped, ledger=real)  # refused: no marketplace, every file as it was
    assert "entry 1 is another entry" in text
    assert real.durable_path is None  # nothing was bound either


def test_fixZ2_1_a_bound_ledger_does_not_start_on_a_file_with_the_same_head_and_length_but_another_entry(tmp_path):
    host, w = _accepted(tmp_path)
    host.gone()
    ledger_file, desk, journal = host.files()
    bound = E.EscrowLedger.load(host.ledger, w.oracle, w.clock, durable=True)  # bound to the file while it was right
    host.files(_other_entry(ledger_file), desk, journal)  # then the file changed under it
    text = host.refused(MISMATCH, M.MarketStopped, ledger=bound)
    assert "entry 1 is another entry" in text


def test_fixZ2_1_a_ledger_file_holding_this_book_in_another_layout_is_never_rewritten_from_memory(tmp_path):
    host, w = _accepted(tmp_path)
    ledger_file, desk, journal = host.files()
    real = E.EscrowLedger.from_dict(json.loads(ledger_file), w.oracle, w.clock)
    other_layout = json.dumps(json.loads(ledger_file)).encode("utf-8")  # the same content, one line, no indent
    assert other_layout != ledger_file and json.loads(other_layout) == json.loads(ledger_file)
    host.files(other_layout, desk, journal)
    text = host.refused("never rewritten from memory", M.MarketStopped, ledger=real)
    assert "EscrowLedger.load(durable=True)" in text


def test_fixZ2_1_a_journal_path_that_is_the_ledger_path_stops_before_any_file_is_made(tmp_path):
    host = Host(tmp_path)
    text = host.refused("file collision", M.MarketStopped, journal_path=str(host.ledger))
    assert "the journal file and the escrow ledger are one path" in text
    assert not host.ledger.exists() and not host.desk.exists()


def test_fixZ2_1_a_ledger_path_that_is_the_desk_path_stops_before_any_file_is_made(tmp_path):
    host = Host(tmp_path)
    host.refused("the escrow ledger and the Desk file are the same file", M.MarketStopped, ledger_path=str(host.desk))
    assert not host.desk.exists() and not host.ledger.exists()


def test_fixZ2_1_a_journal_path_that_is_the_desk_path_stops_before_any_file_is_made(tmp_path):
    host = Host(tmp_path)
    text = host.refused("file collision", M.MarketStopped, journal_path=str(host.desk))
    assert "the journal file and the Desk file are one path" in text
    assert not host.desk.exists() and not host.ledger.exists()


def test_fixZ2_1_keep_guard_a_byte_identical_ledger_file_is_adopted_and_no_file_changes(tmp_path):
    host, w = _accepted(tmp_path)
    before = host.files()
    again = host.boot(CLOSE)  # the ledger from its file (not bound yet): adopted as it is
    assert again.ledger.durable_path == str(host.ledger)
    assert host.files() == before
    assert again.market._store_collisions() == []
