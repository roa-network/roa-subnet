"""CR9 fix tests (2026-11-16): the CR8 audits (two CR8 audits). One group per item of
CHANGE-LOG-CR9.md, plus every test either auditor listed as missing.

Binding owner decisions (unchanged by CR9): commit-reveal stays ON; the first marked ballot counts (an owner ruling);
in one block the earlier extrinsic index wins (an owner ruling option A); an identical copy counts once (an owner ruling);
old-format ballots are refused on their own (an owner ruling); the Oath rules (an owner ruling); the Council
ballot line (an owner ruling); public output is aggregate-only.

NOT RUN by the writer (no host commands there): the test server runs the full suite.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

import test_ballot_marker as BM
import test_cr3_fix as C3
import test_cr5_fix as C5
import test_cr7_fix as C7
import test_cr8_fix as C8
from roa.common import chain as CH
from roa.common.chain import BlockReadError, read_all_commitments
from roa.governance import ballots as B
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)


# ------------------------------------------------------------------ (1) Council audit: official deadline (CR8-01)


def _council_counted(deadline):
    chain = BM.make_chain()
    chain.advance(2)
    on_time = replace(C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")), received_block=1200)
    BM.close(chain)
    reveals = {"cluster-a": on_time}
    counted = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                         reveal_deadline_block=deadline, **WINDOW).counted
    return chain, reveals, counted


def _council_direct(chain, counted, stored, **kwargs):
    # direct call, never the C5 helper (which passes the stored deadline as the official one)
    # CR10 (an owner ruling, L110): the official registered set; BM.make_chain() registers every hotkey of BM.ROLL
    kwargs.setdefault("registered_at_round", BM.ROLL)
    return T.council_audit_from_chain(chain, NET, counted.opened, stored, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                      scope=C3.SCOPE, **WINDOW, **kwargs)


def test_council_audit_with_reveals_refuses_without_the_official_deadline():
    chain, reveals, counted = _council_counted(1700)
    stored = counted.private_dict()
    assert stored["reveal_deadline_block"] == 1700
    with pytest.raises(SV.SealedVoteError, match="OFFICIAL reveal deadline"):
        _council_direct(chain, counted, stored, reveals=reveals)  # the Clerk's 1700 alone is never used
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        _council_direct(chain, counted, stored, reveals=reveals, reveal_deadline_block=1500)
    _council_direct(chain, counted, stored, reveals=reveals, reveal_deadline_block=1700)
    bare = {key: value for key, value in stored.items() if key != "reveal_deadline_block"}
    with pytest.raises(SV.SealedVoteError, match="needs the reveal deadline"):
        _council_direct(chain, counted, bare, reveals=reveals)
    _council_direct(chain, counted, stored)  # without reveals: no deadline needed


def test_council_audit_with_reveals_and_an_election_with_no_deadline():
    chain, reveals, counted = _council_counted(None)
    stored = counted.private_dict()
    assert stored["reveal_deadline_block"] is None
    with pytest.raises(SV.SealedVoteError, match="OFFICIAL reveal deadline"):
        _council_direct(chain, counted, stored, reveals=reveals)
    _council_direct(chain, counted, stored, reveals=reveals, no_reveal_deadline=True)


# ------------------------------------------------------------------ (2) no_reveal_deadline is exactly a bool (CR8-07)


@pytest.mark.parametrize("flag", ["False", "True", 1, 0, None])
def test_no_reveal_deadline_must_be_exactly_true_or_false(flag):
    with pytest.raises(SV.SealedVoteError, match="exactly True or False"):
        SV.resolve_reveal_deadline(None, False, None, no_reveal_deadline=flag)
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="exactly True or False"):
        T.audit_commit_reveal_from_chain(chain, record, tally, no_reveal_deadline=flag)
    chain2, reveals2, counted = _council_counted(None)
    with pytest.raises(SV.SealedVoteError, match="exactly True or False"):
        _council_direct(chain2, counted, counted.private_dict(), reveals=reveals2, no_reveal_deadline=flag)


def test_weekly_no_reveal_deadline_and_a_deadline_together_are_refused():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="not both"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                         no_reveal_deadline=True, registered_at_round=BM.ROLL)


# ------------------------------------------------------------------ (3) the registered set (review CR8-02, review CR8-03)


def test_an_unregistered_voter_counted_is_caught_only_with_the_auditors_set():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500, registered=BM.ROLL)
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {BM.HK1: None}
    not_hk1 = [key for key in BM.ROLL if key != BM.HK1]  # HK1 was NOT registered at round R
    # CR10 (an owner ruling STRICT AUDITS; was the CR9 documented limit): without registered_at_round the audit refuses
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, tally)
    with pytest.raises(SV.SealedVoteError, match="not the set registered at round R"):
        T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=not_hk1)
    with pytest.raises(SV.SealedVoteError, match="not the set registered at round R"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                         registered_at_round=not_hk1)


def test_an_empty_or_used_up_registered_set_is_named():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    used = (key for key in BM.ROLL)
    list(used)
    for empty in ((), [], set(), used):
        with pytest.raises(SV.SealedVoteError, match="registered_at_round is empty"):
            T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                             registered_at_round=empty)
        with pytest.raises(SV.SealedVoteError, match="registered_at_round is empty"):
            T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=empty)


def test_FT7_an_old_format_record_relabelled_not_registered_is_refused():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    old = BM.vote(chain, record, BM.HK1, "Y", old=True)
    good = BM.vote(chain, record, BM.HK2, "N")
    BM.close(chain)
    reveals = {BM.HK1: old, BM.HK2: good}
    honest, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    assert [b.void_reason for b in honest.ballots if b.hotkey == BM.HK1] == [SV.VOID_OLD_FORMAT]
    T.audit_commit_reveal_from_chain(chain, record, honest, registered_at_round=BM.ROLL)
    relabel = replace(honest, ballots=tuple(replace(b, void_reason=T.VOID_NOT_REGISTERED) if b.hotkey == BM.HK1
                                            else b for b in honest.ballots))
    with pytest.raises(SV.SealedVoteError):
        T.audit_commit_reveal_from_chain(chain, record, relabel, registered_at_round=BM.ROLL)
    with pytest.raises(SV.SealedVoteError, match="give registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, relabel)


# ------------------------------------------------------------------ (4) observe_ballots (review CR8-04, review test list)


def test_an_anchor_one_above_the_head_is_refused_at_entry():
    record, chain, snapshots = C8._sealed_week()
    head = chain.finalised_head()
    with pytest.raises(T.BlockNotFinalisedError, match="not finalised yet"):
        T.observe_ballots(chain, record, snapshots, opener=lambda data, rnd: b"ROA1|P17:Y",
                          anchor=(head + 1, "0x%064x" % (head + 1)))


def test_observe_ballots_with_the_head_below_the_window_end_is_refused():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    assert chain.finalised_head() < record.window_last_block
    with pytest.raises(ValueError, match="window's last block"):
        T.observe_ballots(chain, record, [])


# ------------------------------------------------------------------ (5) paged read to the head (review CR8-02, review CR8-03)


class _MovingHead:
    """Pages of 4 blocks; the head is 10 on the first page and moves on afterwards."""

    def __init__(self, refuse_later=False):
        self.calls: list = []
        self.refuse_later = refuse_later

    def commitments_in_range(self, netuid, hotkeys, first, last=None, **kwargs):
        self.calls.append((first, last, kwargs.get("anchor")))
        head = 10 if len(self.calls) == 1 else 10 + CH.MAX_ANCHOR_WALK + 5
        end = head if last is None else last
        if self.refuse_later and len(self.calls) > 1:
            raise BlockReadError(
                f"block {end}: the range ends {head - end} blocks below the finalised block it is tied to: give an "
                "explicit finalised anchor (number, hash)", end)
        stop = min(first + 3, end)
        return CH.CommitmentPage(
            entries=(), wrapped=(), first_block=first, last_scanned=stop, range_last=end,
            next_block=None if stop == end else stop + 1, finalised_head=head, last_hash="0x%064x" % stop,
            spec_versions=(), anchor=None,
        )


def test_a_paged_read_to_the_head_keeps_its_fixed_end_when_the_head_moves():
    anchor = (7, "0x%064x" % 7)
    reader = _MovingHead()
    page = read_all_commitments(reader, NET, ["hk"], 1, None, max_blocks=4, anchor=anchor)
    assert page.last_scanned == 10 and page.range_last == 10
    assert reader.calls == [(1, None, anchor), (5, 10, None), (9, 10, None)]


def test_a_paged_read_to_the_head_refused_later_names_an_achievable_step():
    reader = _MovingHead(refuse_later=True)
    with pytest.raises(BlockReadError, match="run the read again with last_block=10"):
        read_all_commitments(reader, NET, ["hk"], 1, None, max_blocks=4)
    fixed = _MovingHead(refuse_later=True)
    with pytest.raises(BlockReadError) as info:
        read_all_commitments(fixed, NET, ["hk"], 1, 10, max_blocks=4)
    assert "run the read again" not in str(info.value)  # an explicit end: the reader's own refusal is kept


# ------------------------------------------------------------------ (6) plans and the caster (review CR8-05, review test 7)


def test_ok_false_wins_over_composed_true():
    assert B._plan_says_yes({"ok": False, "composed": True}) is False


@pytest.mark.parametrize("plan", [None, [], ["violations"], "ok", 1])
def test_a_plan_that_is_not_a_mapping_is_refused_with_a_reason(plan):
    assert B._plan_says_yes(plan) is False
    assert B._plan_violations(plan) == [f"the chain plan is not a mapping ({type(plan).__name__})"]


def test_plan_violations_reads_the_reasons_as_text():
    assert B._plan_violations({"violations": ["a", "b"]}) == ["a", "b"]
    assert B._plan_violations({}) == ["no reason given"]
    assert B._plan_violations({"violations": []}) == ["no reason given"]
    assert B._plan_violations({"violations": "one"}) == ["one"]


def test_the_caster_window_lower_edge():
    chain = BM.make_chain()  # block 1000
    with pytest.raises(B.BallotError, match="not inside the voting window"):
        C8._prepare(C8._caster(chain, window=(1002, 1100)))  # current = first - 2: lands in 1001
    chain.advance(1)
    assert C8._prepare(C8._caster(chain, window=(1002, 1100)))["ok"]  # current = first - 1: lands in 1002
