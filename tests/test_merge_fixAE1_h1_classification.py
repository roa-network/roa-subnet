"""FIX-AE1 H1: a restart recovery (job not in memory) moves no money from a plan that can set money unless this Desk's
signed classification names exactly that entry. Bypasses tested here: the unsigned 'phase' removed (a settle entry is refused
at load; an ordinary entry is held), 'kind' changed to 'review' with the signed mark stripped, and the mark stripped alone.

Every test except the keep guard FAILS on CANDIDATE-RELEASE-7 (the staged plan moved). Set-up: the staged ordinary settle of
tests/test_merge_fixAD1_recovery_stage_classified.py (_ordinary_staged). Throwaway keys only. Written on a host without pytest:
the test server decides.
"""

from __future__ import annotations

import pytest

import test_defs_j1_j7 as J
import test_merge_fixAD1_recovery_stage_classified as A
from roa.economy import market as M

V15R3_RULES = True  # as the AD module: the real 72 hour appeal hold
V15R5E_RULES = True  # the real start gate of the marketplace
ROA_JUDGES_OPEN_CATEGORIES = True  # the judges' host with category code/1 open

STAGE_KEY = M.STAGE_CLASS_KEY


def _no_money_moves(world, path, expected):
    """Restart, then tick twice: the lock stays open, the ledger and the balances do not move, the entry is kept."""
    world.market = J._restart_market(world, path)
    balances = J._balances(world)
    head = world.ledger.head_hash()
    for _ in range(2):
        assert "job-p" not in world.market.tick()["recovered"]
        assert world.ledger.head_hash() == head and J._balances(world) == balances
    assert world.ledger.job_locked("job-p") is not None and "job-p" in world.market._review_due
    assert expected in A._errors(world.market, "job-p")


def test_fixAE1_h1_a_settle_entry_with_its_phase_removed_is_refused_at_load(tmp_path, monkeypatch):
    """RC7 loaded it and recovered it as a plan without a phase (the phase gate was skipped): a settle needs its phase."""
    world, path, _entry = A._ordinary_staged(tmp_path, monkeypatch)
    A._edit(path, lambda entry: entry.pop("phase"))
    with pytest.raises(M.MarketError, match="malformed"):
        J._restart_market(world, path)
    assert world.ledger.job_locked("job-p") is not None  # nothing moved


def test_fixAE1_h1_phase_removed_kind_changed_to_review_and_mark_stripped_moves_nothing(tmp_path, monkeypatch):
    """The combined bypass: no phase, kind 'review', the signed mark removed. RC7 moved the lock."""
    world, path, _entry = A._ordinary_staged(tmp_path, monkeypatch)

    def bypass(entry):
        entry.pop("phase", None)
        entry["kind"] = "review"
        entry.pop(STAGE_KEY, None)

    A._edit(path, bypass)
    _no_money_moves(world, path, A.MISSING)


def test_fixAE1_h1_kind_changed_to_review_with_the_classification_kept_is_held(tmp_path, monkeypatch):
    """The signed statement names kind 'settle'; a changed kind names another entry: held."""
    world, path, _entry = A._ordinary_staged(tmp_path, monkeypatch)
    A._edit(path, lambda entry: entry.__setitem__("kind", "review"))
    _no_money_moves(world, path, "not the plan this Desk classified")


def test_fixAE1_h1_the_mark_stripped_alone_is_held(tmp_path, monkeypatch):
    world, path, _entry = A._ordinary_staged(tmp_path, monkeypatch)
    A._edit(path, lambda entry: entry.pop(STAGE_KEY, None))
    _no_money_moves(world, path, A.MISSING)


def test_fixAE1_h1_a_committed_phase_on_an_open_lock_is_refused_and_moves_nothing(tmp_path, monkeypatch):
    world, path, _entry = A._ordinary_staged(tmp_path, monkeypatch)
    A._edit(path, lambda entry: entry.__setitem__("phase", "committed"))
    _no_money_moves(world, path, "a committed settlement plan but the lock is still open")


def test_fixAE1_h1_keep_guard_the_unchanged_classified_plan_is_still_finished(tmp_path, monkeypatch):
    """The unmodified Desk file still finishes the staged ordinary plan after a restart (no rule was tightened for it)."""
    world, path, entry = A._ordinary_staged(tmp_path, monkeypatch)
    world.market = J._restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-p"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("job-p")
    assert world.ledger.job_locked("job-p") is None
    assert close.note == "settlement finished after a restart plan=" + entry["plan_sha256"]
