"""DEFS r18i: an owner ruling (only STRUCTURAL problems block post_job and require_activation; one held job never
stops new work) and the r18h test run-1 finding: a named 615 marketplace with no network file was refused by
require_activation() while activation_problems() said nothing was wrong.

    1  MUST-FAIL on r18h: the missing network file is listed by activation_problems() AND refuses require_activation()
    2  COVERAGE (an owner ruling): one held job does not block require_activation() nor a new post_job
    3  CONTROL (an owner ruling): a structural problem blocks require_activation() and a new post_job
"""

from __future__ import annotations

import pytest

from _eco_util import make_world
from roa.economy import escrow as E
from roa.economy import market as M
from test_defs_j1_j7 import _cold_restart_council, _desk, _named_market, _write_desk
from test_defs_r18h import _testnet, _two_jobs_one_held


def test_r18i_1_a_named_marketplace_without_its_network_file_lists_it_and_is_refused(tmp_path):
    """MUST-FAIL on r18h (r18h test run 1, fix15 and fix16_2): r18h listed funded_problems() in activation_problems() only
    when live, so a named 615 marketplace with no network file had an EMPTY list and was still refused by
    require_activation(). r18i: the list names the missing file and the refusal gives the same reason."""
    test = make_world()
    named = _named_market(test, str(tmp_path / "desk-615.json"), network_config=None)
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger-615.json"))
    assert any("no funded start" in text for text in named.activation_problems())
    assert any("no funded start" in text for text in named._structural_problems())
    with pytest.raises(M.MarketError, match="no funded start"):
        named.require_activation()


def test_r18i_2_one_held_job_blocks_neither_the_start_nor_a_new_job(tmp_path):
    """COVERAGE (an owner ruling). job-o is held for a person (its decision was signed for another network);
    job-p is ordinary. The marketplace restarts on testnet with its network file: no structural problem, the start
    passes, and a NEW job is posted and locked. job-o stays held and listed."""
    world, desk, ledger, council, _due = _two_jobs_one_held(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert world.market._structural_problems() == []
    assert list(world.market.held_job_problems()) == ["job-o"]
    world.market.require_activation()
    world.fund("bob", 10)
    world.market.post_job(world.job("bob", "job-q", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    assert world.ledger.job_locked("job-q") is not None
    assert world.ledger.job_locked("job-o") is not None and list(world.market.held_job_problems()) == ["job-o"]


def test_r18i_3_a_structural_problem_blocks_the_start_and_a_new_job(tmp_path):
    """CONTROL (an owner ruling). The same two jobs; the Desk file lost its migration mark (structural). The start
    is refused and a new job is refused; nothing is locked for it."""
    world, desk, ledger, council, _due = _two_jobs_one_held(tmp_path)
    data = _desk(desk)
    data.pop(M.DESK_SCHEMA_KEY, None)
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert any("not migrated" in text for text in world.market._structural_problems())
    with pytest.raises(M.MarketError, match="not migrated"):
        world.market.require_activation()
    # defs r18j (an owner ruling, Q1): the deposit is refused as well (bob keeps his earlier funds for the job)
    with pytest.raises(E.EscrowError, match="#11204"):
        world.fund("bob", 10)
    with pytest.raises(M.MarketError):
        world.market.post_job(world.job("bob", "job-q", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    assert world.ledger.job_locked("job-q") is None
