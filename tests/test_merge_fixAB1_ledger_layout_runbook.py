"""FIX-AB part 1, item 2 (an owner ruling item 2; RC4 audits review M2, review M 'runbook'): the ledger-layout repair is a
numbered procedure in the RELEASE runbook, and the procedure it gives really repairs a ledger file in another layout.

RC4 (an earlier candidate tree) had the advice only in the MarketStopped text of market.py; RUNBOOK-JUDGES-V15R5T.md had no
line on a layout stop (review: grep for layout / aside / durable=False found nothing).

- test_fixAB1_2_runbook_has_the_numbered_layout_repair: FAILS on fixAA (no such section).
- test_fixAB1_2_keep_guard_the_runbook_procedure_repairs_a_layout_stop: a keep guard (passes on both trees): the start
  refuses the other layout (nothing changed), the file is moved aside, the start with the ledger read from it by
  EscrowLedger.load(durable=False) writes the ledger file in the ledger's own form, the book is the same, the job settles
  and a plain restart is clean; the old one-step repair (load(durable=True) of the old file) is still refused.
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from roa.economy import escrow as E
from roa.economy import market as M
from test_judges_v15_s1c import CLOSE, Host, _accepted, end_every_process  # noqa: F401 (the autouse fixture of that module)

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "RUNBOOK-JUDGES-V15R5T.md"


def _section(text: str, title_start: str) -> str:
    start = text.index(title_start)
    rest = text[start + 3:]
    end = rest.find("\n## ")
    return text[start:] if end < 0 else text[start:start + 3 + end]


def test_fixAB1_2_runbook_has_the_numbered_layout_repair():
    text = RUNBOOK.read_text(encoding="utf-8")
    section = _section(text, "## 4b. Start refused: ledger file in another layout")
    assert "#12015" in section and "LEDGER_FILE_OTHER_FORM" in section
    steps = [int(n) for n in re.findall(r"^(\d+)\. ", section, flags=re.MULTILINE)]
    assert steps == list(range(1, len(steps) + 1)) and len(steps) >= 8, steps
    for needle in ("STOP", "LEDGER_BOOK_MISMATCH", "owner's GO", "Back up", "sha256", "ASIDE", "never delete",
                   "EscrowLedger.load(<moved-aside file>, durable=False)", "ledger's own form",
                   "same head", "second plain start", "Never bind the old file with `durable=True`"):
        assert needle in section, needle
    assert "durable=True" in section and "refused" in section
    # the step order the procedure depends on: back up, check the book, move aside, start, verify
    order = [section.index(n) for n in ("Back up", "durable=False)` and confirm", "Move the ledger file ASIDE",
                                        "Start the marketplace", "Verify before any job runs")]
    assert order == sorted(order)


def test_fixAB1_2_keep_guard_the_runbook_procedure_repairs_a_layout_stop(tmp_path):
    host, w = _accepted(tmp_path)
    host.gone()
    ledger_file, desk, journal = host.files()
    book = json.loads(ledger_file)
    other = json.dumps(book).encode("utf-8")  # the same book, one line: another layout
    assert other != ledger_file
    host.files(other, desk, journal)
    # the stop (steps 1-2): the layout message, nothing changed
    text = host.refused("never rewritten from memory", M.MarketStopped)
    assert "move that file aside" in text and "durable=False" in text
    # the old one-step repair is refused too (step 9)
    bound = E.EscrowLedger.load(host.ledger, w.oracle, w.clock, durable=True)
    host.refused("never rewritten from memory", M.MarketStopped, ledger=bound)
    # step 5: the copy's book, read with durable=False, is the file's book
    checked = E.EscrowLedger.load(host.ledger, w.oracle, w.clock)
    assert json.loads(json.dumps(checked.to_dict())) == json.loads(other)
    # step 6: move the file aside (kept)
    aside = host.folder / "escrow.json.layout-20261128T120000Z"
    host.ledger.rename(aside)
    assert not host.ledger.exists() and aside.read_bytes() == other
    # step 7: start with the ledger read from the moved-aside file, durable=False
    loaded = E.EscrowLedger.load(aside, w.oracle, w.clock)
    new = host.boot(CLOSE, ledger=loaded)
    # step 8: the new file is the same book in the ledger's own form; the old file is kept as it was
    written = host.ledger.read_bytes()
    assert json.loads(written) == book
    assert written == json.dumps(new.ledger.to_dict(), indent=1, sort_keys=True).encode("utf-8")
    assert aside.read_bytes() == other
    assert new.market.settle("j") is not None
    head = new.ledger.head_hash()
    again = host.restart(new, CLOSE)
    assert again.market.status("j") == M.STATUS_SETTLED and again.ledger.head_hash() == head
