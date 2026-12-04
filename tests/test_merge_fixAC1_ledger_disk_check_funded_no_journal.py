"""H4 (finding H4, carried in the; 'ONE book of record with ONE writer =
the escrow ledger file... mismatch at start = structural stop').

earlier release checked the ledger FILE before a new ledger entry only on a marketplace with a journal file (_ledger_disk_check
returned at once without one). The supported funded Desk + durable-ledger set-up (no journal) therefore wrote a changed
ledger file over with the next movement, and started on a file in another layout. Now the same check runs in every funded
mode (the bound ledger file when the marketplace names no ledger path), at start (a structural problem: the funded start
and every movement are refused) and right before every entry (MarketStopped inside the ledger gate: nothing written).

Set-up: tests/test_defs_r18f.py test_no_recovery_runs_on_a_named_network_before_the_activation_is_checked (a testnet marketplace read from its network file, Desk file + durable
ledger, no journal; a never-delivered lock due for its refund). The two refusal tests FAIL on earlier release (the refund is written
over the changed file / the start is clean); the last test is a keep guard. Throwaway keys only.
"""

from __future__ import annotations

import json

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from test_defs_j1_j7 import _cold_restart_council, _disk_world, _refunds
from test_defs_r18f import _bytes, _filled_testnet_file

OWN_BOOK = "the escrow ledger file is not the ledger's own book"


def _funded_no_journal(tmp_path, before_restart=None):
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    if before_restart is not None:
        before_restart(ledger)
    world = _cold_restart_council(world, desk, ledger, council, network="test",
                                  config=_filled_testnet_file(council.ss58_address))
    assert world.market._journal_path is None  # no journal file: the mode earlier release did not check
    return world, desk, ledger, deadline


def _other_entry(path):
    with open(path, "rb") as handle:
        data = json.loads(handle.read())
    assert len(data["entries"]) >= 2
    data["entries"][0]["note"] = "another note: the same head, the same length"
    out = json.dumps(data, indent=1, sort_keys=True).encode("utf-8")
    with open(path, "wb") as handle:
        handle.write(out)
    return out


def _other_layout(path):
    with open(path, "rb") as handle:
        original = handle.read()
    other = json.dumps(json.loads(original)).encode("utf-8")
    assert other != original
    with open(path, "wb") as handle:
        handle.write(other)
    return other


def test_a_ledger_file_changed_after_a_funded_start_without_journal_is_never_written_over(tmp_path):
    """earlier release: the due refund was entered and the ledger rewrote its whole file from memory (the changed entry 1 lost)."""
    world, _desk, ledger, deadline = _funded_no_journal(tmp_path)
    world.market.migrate_legacy_desk()
    assert world.market.activation_problems() == []
    tampered = _other_entry(ledger)  # same head, same length, same layout - another entry 1
    world.clock.now = M.add_hours(deadline, 25)
    entries = len(world.ledger.entries)
    try:
        swept = world.market.tick()
        assert swept["recovered"] == []
    except M.MarketStopped:
        pass  # stopped inside the ledger gate: nothing written
    assert _bytes(ledger) == tampered  # never written over
    assert len(world.ledger.entries) == entries and _refunds(world) == 0
    assert world.ledger.job_locked("job-o") is not None
    with pytest.raises(M.MarketError):
        world.market.require_funded_start()


def test_a_funded_start_without_journal_on_a_ledger_file_in_another_layout_is_refused(tmp_path):
    """earlier release: the bound file in another JSON layout passed (no file check without a journal)."""
    holder = {}
    world, _desk, ledger, deadline = _funded_no_journal(tmp_path,
                                                        before_restart=lambda path: holder.update(b=_other_layout(path)))
    try:
        world.market.migrate_legacy_desk()  # may itself refuse on the structural problem: either way nothing moves
    except M.MarketError:
        pass
    assert any(OWN_BOOK in text for text in world.market.activation_problems())
    with pytest.raises(M.MarketError, match="not activated|own book"):
        world.market.require_funded_start()
    world.clock.now = M.add_hours(deadline, 25)
    try:
        world.market.tick()
    except M.MarketStopped:
        pass
    assert _refunds(world) == 0 and world.ledger.job_locked("job-o") is not None
    assert _bytes(ledger) == holder["b"]


def test_a_sound_funded_start_without_journal_refunds_the_due_lock(tmp_path):
    world, _desk, ledger, deadline = _funded_no_journal(tmp_path)
    world.market.migrate_legacy_desk()
    assert world.market.activation_problems() == []
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 1
    assert world.market.activation_problems() == []  # the ledger's own write is its own book
