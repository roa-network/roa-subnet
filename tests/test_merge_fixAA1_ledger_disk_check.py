"""FIX-AA part 1, finding AA1-2 (RC3 audit review H2, review L5; an owner ruling 'ONE book of record with ONE writer =
the escrow ledger file ... mismatch at start = structural stop', an owner ruling 'layout change = stop').

RC3 (an earlier candidate tree) checked the ledger file's byte layout only in the UNBOUND adopt branch of the start (a ledger
already bound with EscrowLedger.load(durable=True) to a file in another JSON layout started on it), and checked the file
only AFTER a money move had written it (_ledger_sync, skipped while the head is unchanged): a file changed between two
steps (same head and length, another entry; or another layout) was simply written over by the next ledger entry.
Now: the same byte-for-byte rule for both starts, and the file is checked RIGHT BEFORE every new ledger entry (inside the
ledger's writer lock, the marketplace's ledger gate): any difference STOPS, nothing is written or moved, the bytes stay.

Set-up copied from tests/test_merge_fixZ2_ledger_book.py and tests/test_merge_fixY1_ledger_one_writer.py (the judges' s1c
Host with all three files, real starts). The three refusal tests FAIL on fixZ (it started / wrote over the file); the last
test is a keep guard (passes on both trees). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

from roa.economy import escrow as E
from roa.economy import market as M
from test_judges_v15_s1c import CLOSE, Host, _accepted, end_every_process  # noqa: F401 (the autouse fixture of that module)

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open

OWN_BOOK = "the escrow ledger file is not the ledger's own book"


def _other_entry(original: bytes) -> bytes:
    """The same book's head and length, in the ledger's own layout, but entry 1 says another thing."""
    data = json.loads(original)
    assert len(data["entries"]) >= 2
    data["entries"][0]["note"] = "another note: the same head, the same length"
    return json.dumps(data, indent=1, sort_keys=True).encode("utf-8")


def _other_layout(original: bytes) -> bytes:
    other = json.dumps(json.loads(original)).encode("utf-8")  # the same content, one line, no indent
    assert other != original and json.loads(other) == json.loads(original)
    return other


def test_fixAA1_2_a_bound_ledger_does_not_start_on_its_book_in_another_layout(tmp_path):
    """fixZ: a ledger bound by EscrowLedger.load(durable=True) to a file holding its book in another JSON layout passed the
    parsed compare and STARTED (only the unbound adopt branch compared bytes)."""
    host, w = _accepted(tmp_path)
    host.gone()
    ledger_file, desk, journal = host.files()
    host.files(_other_layout(ledger_file), desk, journal)
    bound = E.EscrowLedger.load(host.ledger, w.oracle, w.clock, durable=True)  # binds the file as it is
    assert bound.durable_path == str(host.ledger)
    text = host.refused("never rewritten from memory", M.MarketStopped, ledger=bound)
    assert "the ledger is bound to it as it is" in text


def test_fixAA1_2_a_ledger_file_changed_between_two_steps_stops_the_next_movement_and_is_never_written_over(tmp_path):
    """fixZ: the settlement's ledger entry rewrote the whole file from memory (the changed entry 1 was lost) and the
    post-write check then found file == memory: no stop. Now the entry is refused before it is written."""
    host, _w = _accepted(tmp_path)
    new = host.boot(CLOSE)
    tampered = _other_entry(host.ledger.read_bytes())
    host.ledger.write_bytes(tampered)  # same head, same length, same layout - another entry 1
    head, journal = new.ledger.head_hash(), host.journal.read_bytes()
    with pytest.raises(M.MarketStopped, match=OWN_BOOK):
        new.market.settle("j")
    assert host.ledger.read_bytes() == tampered  # the file was not written over
    assert new.ledger.head_hash() == head and new.ledger.job_locked("j") is not None  # nothing moved
    assert host.journal.read_bytes() == journal  # no closing unit
    with pytest.raises(M.MarketStopped):
        new.market.settle("j")  # the stopped marketplace takes nothing more


def test_fixAA1_2_a_ledger_file_put_into_another_layout_between_two_steps_stops_the_next_movement(tmp_path):
    host, _w = _accepted(tmp_path)
    new = host.boot(CLOSE)
    other = _other_layout(host.ledger.read_bytes())
    host.ledger.write_bytes(other)
    head = new.ledger.head_hash()
    with pytest.raises(M.MarketStopped, match=OWN_BOOK):
        new.market.settle("j")
    assert host.ledger.read_bytes() == other and new.ledger.head_hash() == head


def test_fixAA1_2_keep_guard_an_untouched_ledger_file_moves_and_restarts_cleanly(tmp_path):
    host, _w = _accepted(tmp_path)
    new = host.boot(CLOSE)
    assert new.market.settle("j") is not None
    head = new.ledger.head_hash()
    assert json.loads(host.ledger.read_bytes())["head"] == head
    again = host.restart(new, CLOSE)
    assert again.market.status("j") == M.STATUS_SETTLED and again.ledger.head_hash() == head
