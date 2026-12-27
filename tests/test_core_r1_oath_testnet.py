"""Core build round 1, module R1-C (form): the Oath on the test network, as the owner chose it: the five current
lines without the rank line, labelled testnet draft. The historical oath_lines() is unchanged. TEST DATA only."""

from __future__ import annotations

import pytest

from roa.registry import forms as F

H = "ab" * 32
RANK_LINE = "I accept that my place is kept by my work, and that the lowest-ranked citizen may lose it."


def test_testnet_oath_is_the_label_and_the_five_current_lines():
    lines = F.testnet_oath_lines(H)
    assert lines[0] == F.TESTNET_OATH_LABEL and "testnet draft" in lines[0].lower()
    assert lines[1:] == F.oath_lines(H)[:5]
    assert RANK_LINE not in lines and len(lines) == 6


def test_testnet_oath_check_accepts_the_chosen_form():
    assert F.testnet_oath_problems(F.testnet_oath_lines(H), H) == []


def test_testnet_oath_with_the_rank_line_is_refused():
    problems = F.testnet_oath_problems(F.testnet_oath_lines(H) + [RANK_LINE], H)
    assert any("rank" in text for text in problems)
    assert F.testnet_oath_problems(F.oath_lines(H), H)


def test_testnet_oath_without_the_label_is_refused():
    problems = F.testnet_oath_problems(F.testnet_oath_lines(H)[1:], H)
    assert any("testnet draft" in text for text in problems)


def test_testnet_oath_with_another_hash_is_refused():
    assert F.testnet_oath_problems(F.testnet_oath_lines(H), "cd" * 32)


def test_testnet_oath_refuses_a_bad_hash():
    with pytest.raises(F.FormError):
        F.testnet_oath_lines("not-a-hash")


def test_the_historical_oath_is_unchanged():
    assert len(F.oath_lines(H)) == F.OATH_LINE_COUNT == 6
    assert F.oath_lines(H)[5] == RANK_LINE
