"""CR6 fix tests (2026-11-16): one group per CR6 item (CHANGE-LOG-CR6.md), from the CR5 audits
(two CR5 audits).

Binding owner decisions (unchanged by CR6): commit-reveal stays ON; the first marked ballot counts (an owner ruling);
in one block the earlier extrinsic index wins (an owner ruling option A); an identical copy counts once (an owner ruling);
old-format ballots are refused on their own (an owner ruling); the Oath rules (an owner ruling); the Council
ballot line (an owner ruling); public output is aggregate-only.

NOT RUN by the writer (no host commands there): the test server runs the full suite.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

import test_ballot_marker as BM
import test_chain_reader as CR
import test_cr3_fix as C3
import test_cr5_fix as C5
import test_oath_after_ballot as OA
from roa.common import chain as CH
from roa.common.chain import (
    ACTION_SET_COMMITMENT,
    BlockReadError,
    SubstrateBlockSource,
    check_anchor,
    read_all_commitments,
    read_finalised_head,
    scan_commitments,
)
from roa.common.config import Settings
from roa.common.fakechain import _FakeBlockSource
from roa.governance import ballots as B
from roa.governance import council as CE
from roa.governance import sealed_vote as SV
from roa.governance import tally as T
from roa.registry import oath as O

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)
#: Far enough past a window that the bounded anchor walk refuses it without an explicit anchor.
FAR = CH.MAX_ANCHOR_WALK + 500


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def anchor_at(chain, number: int) -> tuple:
    """A finalised (number, hash) of the fake chain, as a Clerk would have recorded it."""
    return number, _FakeBlockSource(chain).block_hash(number)


# ------------------------------------------------------------------ (1) the anchor through every public entry


def test_check_anchor_takes_a_pair_and_refuses_every_other_shape():
    good = "0x" + "AB" * 32
    assert check_anchor(None) is None
    assert check_anchor((5, good)) == (5, "0x" + "ab" * 32)
    assert check_anchor([5, "ab" * 32]) == (5, "0x" + "ab" * 32)
    for bad in ("12", b"12", 5, (5,), (5, good, 1), (True, good), (-1, good), ("5", good), (5, None), (5, ""),
                (5, "zz"), (5, "0x12"), (5, 12)):
        with pytest.raises(ValueError, match="anchor"):
            check_anchor(bad)


@pytest.mark.parametrize("bad", ["not-an-anchor", (1100, "zz"), (True, "0x" + "00" * 32)])
def test_a_malformed_anchor_is_refused_at_every_public_entry_before_any_read(bad):
    untouched = object()  # any read of it would raise AttributeError, never ValueError
    record = BM.make_record()
    entries = [
        lambda: read_all_commitments(untouched, NET, "hk", 1, 2, anchor=bad),
        lambda: T.read_commits(untouched, NET, 1001, 1100, anchor=bad),
        lambda: T.read_window_commits(untouched, record, anchor=bad),
        lambda: T.snapshot_ballots(untouched, record, anchor=bad),
        lambda: T.observe_ballots(untouched, record, [], anchor=bad),
        lambda: T.count_commit_reveal_from_chain(untouched, record, {}, BM.ROLL, anchor=bad),
        lambda: T.audit_commit_reveal_from_chain(untouched, record, None, anchor=bad),
        lambda: T.council_count_from_chain(untouched, "s", NET, {}, roll=["a"], anchor=bad, **WINDOW),
        lambda: T.council_audit_from_chain(untouched, NET, [], {}, roll=["a"], scope="s", anchor=bad, **WINDOW),
        lambda: CE.count_election_from_chain(untouched, "s", NET, {}, candidates=[], contribution={}, voting_keys={},
                                             full_roll_clusters=1, active_roll=["a"], anchor=bad, **WINDOW),
        lambda: O.find_oath_commitment(untouched, netuid=NET, hotkey="hk", oath_sha256=h("o"), first_block=1,
                                       last_block=2, anchor=bad),
        lambda: O.verify_oath(None, netuid=NET, constitution_in_force=OA.CONST_A, chain=untouched, anchor=bad),
    ]
    for entry in entries:
        with pytest.raises(ValueError, match="anchor"):
            entry()


def _old_week():
    """A week counted at once, then the chain moves FAR past the window (an audit or dispute days later)."""
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: BM.vote(chain, record, BM.HK1, "Y"), BM.HK2: BM.vote(chain, record, BM.HK2, "N")}
    BM.close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    chain.advance(FAR)
    assert chain.finalised_head() - record.window_last_block > CH.MAX_ANCHOR_WALK
    return record, chain, reveals, tally, reading


def test_a_weekly_count_and_audit_far_below_the_head_need_and_take_an_anchor():
    record, chain, reveals, tally, reading = _old_week()
    for late_read in (
        lambda **kw: T.read_commits(chain, NET, record.window_first_block, record.window_last_block, **kw),
        lambda **kw: T.read_window_commits(chain, record, **kw),
        lambda **kw: T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL, **kw),
        lambda **kw: T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, registered_at_round=BM.ROLL,
                                                      no_reveal_deadline=True, **kw),
        lambda **kw: T.snapshot_ballots(chain, record, **kw),
    ):
        with pytest.raises(BlockReadError, match="explicit finalised anchor"):
            late_read()
        late_read(anchor=anchor_at(chain, record.window_last_block + 50))
    anchor = anchor_at(chain, record.window_last_block + 50)
    assert T.read_window_commits(chain, record, anchor=anchor).commits == reading.commits
    again, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL, anchor=anchor)
    assert again.to_dict() == tally.to_dict()
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, anchor=anchor, registered_at_round=BM.ROLL,
                                     no_reveal_deadline=True)


def test_an_explicit_anchor_is_checked_against_the_node():
    record, chain, reveals, tally, _reading = _old_week()
    top = record.window_last_block + 50
    with pytest.raises(BlockReadError, match="not the node's hash"):
        T.audit_commit_reveal_from_chain(chain, record, tally, anchor=(top, "0x" + "ee" * 32))
    with pytest.raises(BlockReadError, match="not the node's hash"):
        T.audit_commit_reveal_from_chain(chain, record, tally, anchor=(top + 1, anchor_at(chain, top)[1]))
    with pytest.raises(BlockReadError, match="above the node's finalised head"):
        head = chain.finalised_head()
        T.audit_commit_reveal_from_chain(chain, record, tally, anchor=(head + 1, "0x%064x" % (head + 1)))
    chain.fork_block(top)  # the node now serves another block at that height
    with pytest.raises(BlockReadError, match="not the node's hash"):
        T.audit_commit_reveal_from_chain(chain, record, tally, anchor=(top, "0x%064x" % top))


def test_an_explicit_anchor_is_checked_before_the_range_is_read():
    class Counting(C5.ForkSource):
        reads = 0

        def read_block(self, block_hash):
            self.reads += 1
            return super().read_block(block_hash)

    source = Counting(10)
    with pytest.raises(BlockReadError, match="not the node's hash"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(7, "0x" + "ee" * 32))
    assert source.reads == 0
    with pytest.raises(BlockReadError, match="above the node's finalised head"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(11, "0x%064x" % 11))
    assert source.reads == 0
    assert scan_commitments(source, NET, CR.HK, 1, 5, anchor=(7, "0x%064x" % 7)).last_scanned == 5


def test_a_council_count_audit_and_election_far_below_the_head_take_an_anchor():
    chain, reveals = C5._council_chain()
    counted = C5._council_count(chain, reveals)
    election = C3.elect(chain, reveals)
    chain.advance(FAR)
    anchor = anchor_at(chain, 1150)
    kwargs = dict(roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get, **WINDOW)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, **kwargs)
    again = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, anchor=anchor, **kwargs).counted
    assert again.opened == counted.opened and again.private_dict() == counted.private_dict()
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        C5._council_audit(chain, counted.opened, counted.private_dict(), reveals=reveals)
    C5._council_audit(chain, counted.opened, counted.private_dict(), reveals=reveals, anchor=anchor)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        C3.elect(chain, reveals)
    assert C3.elect(chain, reveals, anchor=anchor).public_dict() == election.public_dict()


def test_an_oath_checked_far_below_the_head_takes_an_anchor(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)
    chain = OA.new_chain()
    index = OA.send_oath(chain)  # block 1000
    chain.advance(40)
    OA.send_ballot(chain)  # the slot shows a marked ballot: the blocks path
    chain.advance(O.OATH_WINDOW_AFTER + FAR)
    form = OA.f02(OA.CONST_A, 1000)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        OA.check(chain, form)
    anchor = anchor_at(chain, 1000 + O.OATH_WINDOW_AFTER + 100)
    result = OA.check(chain, form, anchor=anchor)
    assert result.proven_by == O.PROVEN_BLOCKS and result.oath_block == 1000 and result.oath_extrinsic_index == index
    found = O.find_oath_commitment(chain, netuid=NET, hotkey=OA.HK, oath_sha256=O.oath_hash(OA.CONST_A),
                                   first_block=900, last_block=1000 + O.OATH_WINDOW_AFTER, anchor=anchor)
    assert found is not None and found.block == 1000


# ------------------------------------------------------------------ (2) the Council caster checks key and candidates


def _caster(chain):
    return B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing=["c1", "c2"])


def test_the_council_caster_refuses_a_signer_that_is_not_the_clusters_voting_key():
    chain = BM.make_chain()
    caster = _caster(chain)
    salt = C5.salt_of("x")
    assert caster.prepare(hotkey_ss58=BM.HK1, scope=C3.SCOPE, cluster_id="cluster-a", salt=salt, approved=["c1"])["ok"]
    for hotkey, cluster in ((BM.HK2, "cluster-a"), (BM.HK1, "cluster-b"), (BM.HK1, "cluster-z"), (C3.OTHER, "cluster-a")):
        with pytest.raises(B.BallotError, match="not the voting key"):
            caster.prepare(hotkey_ss58=hotkey, scope=C3.SCOPE, cluster_id=cluster, salt=salt, approved=["c1"])


def test_the_council_caster_refuses_a_candidate_who_is_not_standing():
    caster = _caster(BM.make_chain())
    with pytest.raises(B.BallotError, match="c9 not standing"):
        caster.prepare(hotkey_ss58=BM.HK1, scope=C3.SCOPE, cluster_id="cluster-a", salt=C5.salt_of("x"),
                       approved=["c1", "c9"])
    # an abstention names nobody: always allowed
    assert caster.prepare(hotkey_ss58=BM.HK1, scope=C3.SCOPE, cluster_id="cluster-a", salt=C5.salt_of("x"),
                          approved=[])["line"] == CE.COUNCIL_LINE_PREFIX


def test_the_council_caster_needs_the_elections_lists():
    chain = BM.make_chain()
    with pytest.raises(TypeError):
        B.CouncilBallotCaster(Settings(netuid=NET), chain)  # no voting keys, no standing list: never built
    with pytest.raises(B.BallotError, match="two clusters"):
        B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys={"a": BM.HK1, "b": BM.HK1}, standing=["c1"])
    with pytest.raises(B.BallotError, match="not one string"):
        B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing="c1")


def test_cast_with_another_clusters_key_sends_nothing(monkeypatch):
    chain = BM.make_chain()
    chain.advance(2)
    sent: list = []
    chain.send_commitment = lambda **kwargs: sent.append(kwargs) or {"success": True}

    class Guard:
        def __init__(self, settings):
            pass

        def check_write(self, *, action, chain_genesis_hash):
            assert action == ACTION_SET_COMMITMENT
            return SimpleNamespace(is_mainnet=False)

    monkeypatch.setattr(B, "WriteGuard", Guard)
    monkeypatch.setattr(B, "load_operator_key", lambda permit, action, loader: SimpleNamespace(ss58_address=BM.HK2))
    with pytest.raises(B.BallotError, match="not the voting key"):
        _caster(chain).cast(scope=C3.SCOPE, cluster_id="cluster-a", salt=C5.salt_of("x"), approved=["c1"])
    with pytest.raises(B.BallotError, match="not standing"):
        _caster(chain).cast(scope=C3.SCOPE, cluster_id="cluster-b", salt=C5.salt_of("x"), approved=["c7"])
    assert sent == []


# ------------------------------------------------------------------ (3) the void reason in the reveal audit


def test_the_weekly_audit_refuses_a_swapped_void_reason():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    late = replace(BM.vote(chain, record, BM.HK1, "Y"), received_block=1600)
    wrong = replace(BM.vote(chain, record, BM.HK2, "N"), salt=bytes(32), received_block=1200)
    BM.close(chain)
    reveals = {BM.HK1: late, BM.HK2: wrong}
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL, 1500)
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {
        BM.HK1: SV.VOID_REVEAL_LATE, BM.HK2: SV.VOID_REVEAL_MISMATCH}
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    for hotkey in (BM.HK1, BM.HK2):
        swapped = replace(tally, ballots=tuple(
            replace(b, void_reason=SV.VOID_NOT_REVEALED) if b.hotkey == hotkey else b for b in tally.ballots))
        with pytest.raises(SV.SealedVoteError, match="void reason"):
            T.audit_commit_reveal_from_chain(chain, record, swapped, reveals=reveals, reveal_deadline_block=1500,
                                             registered_at_round=BM.ROLL)


def test_the_council_audit_refuses_a_swapped_void_reason_and_uses_the_recorded_deadline():
    chain = BM.make_chain()
    chain.advance(2)
    late = replace(C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")), received_block=1600)
    on_time = replace(C3.council_vote(chain, BM.HK2, "cluster-b", C3.line("c1")), received_block=1200)
    BM.close(chain)
    reveals = {"cluster-a": late, "cluster-b": on_time}
    counted = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                         reveal_deadline_block=1500, **WINDOW).counted
    assert {b.voter: b.void_reason for b in counted.opened} == {"cluster-a": SV.VOID_REVEAL_LATE, "cluster-b": None}
    stored = counted.private_dict()
    assert stored["reveal_deadline_block"] == 1500
    C5._council_audit(chain, counted.opened, stored, reveals=reveals)  # the recorded deadline is applied
    swapped = [replace(b, void_reason=SV.VOID_NOT_REVEALED) if b.voter == "cluster-a" else b for b in counted.opened]
    swapped_record = {"ballots_root": SV.ballots_root(swapped), "void_counts": SV.void_counts(swapped),
                      "reveal_deadline_block": 1500}
    with pytest.raises(SV.SealedVoteError, match="void reason"):
        C5._council_audit(chain, swapped, swapped_record, reveals=reveals)
    # (4) the deadline: another one is refused; a record that states none needs it from the auditor
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        C5._council_audit(chain, counted.opened, stored, reveals=reveals, reveal_deadline_block=1700)
    bare = {key: value for key, value in stored.items() if key != "reveal_deadline_block"}
    with pytest.raises(SV.SealedVoteError, match="needs the reveal deadline"):
        C5._council_audit(chain, counted.opened, bare, reveals=reveals)
    C5._council_audit(chain, counted.opened, bare, reveals=reveals, reveal_deadline_block=1500)
    C5._council_audit(chain, counted.opened, bare)  # without reveals no deadline is needed


# ------------------------------------------------------------------ (4) the reveal deadline is recorded and required


def test_the_weekly_tally_records_its_deadline_privately_and_the_audit_needs_one():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: replace(BM.vote(chain, record, BM.HK1, "Y"), received_block=1200)}
    BM.close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL, 1500)
    assert tally.audit_dict()["reveal_deadline_block"] == 1500
    assert tally.to_dict()["reveal_deadline_block"] == 1500  # CR7 (review CR6-02): inside the record hash
    untimed, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    assert untimed.audit_dict()["reveal_deadline_block"] is None  # recorded: the count applied none
    T.audit_commit_reveal_from_chain(chain, record, untimed, reveals=reveals, registered_at_round=BM.ROLL, no_reveal_deadline=True)
    bare = replace(tally, reveal_deadline_block=None, reveal_deadline_recorded=False)  # a record that states none
    with pytest.raises(SV.SealedVoteError, match="needs the reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, bare, reveals=reveals, registered_at_round=BM.ROLL)
    T.audit_commit_reveal_from_chain(chain, record, bare, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    T.audit_commit_reveal_from_chain(chain, record, bare, registered_at_round=BM.ROLL)  # no reveals: no deadline


def test_audit_opened_with_reveals_needs_a_deadline_or_an_explicit_none():
    salt = C5.salt_of("v1")
    commit = SV.Commit("v1", SV.commitment("s", "v1", salt, "a"), 150)
    reveal = SV.Reveal("v1", salt, "a", received_block=160)
    opened = SV.open_ballots("s", [commit], {"v1": reveal}, roll=["v1"], first_block=100, last_block=200,
                             reveal_deadline_block=300)
    window = dict(first_block=100, last_block=200, roll=["v1"], scope="s", reveals={"v1": reveal})
    with pytest.raises(SV.SealedVoteError, match="needs the reveal deadline"):
        SV.audit_opened([commit], opened, **window)
    with pytest.raises(SV.SealedVoteError, match="not both"):
        SV.audit_opened([commit], opened, reveal_deadline_block=300, no_reveal_deadline=True, **window)
    # CR10b (an owner ruling): the passing audits are given the official set (v1 registered); the refusals above come first.
    SV.audit_opened([commit], opened, reveal_deadline_block=300, registered_at_round=["v1"], **window)
    SV.audit_opened([commit], opened, no_reveal_deadline=True, registered_at_round=["v1"], **window)
    assert SV.resolve_reveal_deadline(None, True, None) is None
    assert SV.resolve_reveal_deadline(None, True, 5) == 5 and SV.resolve_reveal_deadline(5, False, None) == 5
    with pytest.raises(SV.SealedVoteError, match="whole number"):
        SV.resolve_reveal_deadline(True, False, None)


# ------------------------------------------------------------------ (5) the finalised head as one reading


def test_the_head_is_read_as_one_pair_when_the_source_gives_one():
    class PairOnly(C5.ForkSource):
        def finalised_head(self):
            raise AssertionError("the number and the hash are read as one pair")

        def finalised_head_hash(self):
            raise AssertionError("the number and the hash are read as one pair")

        def finalised_head_pair(self):
            return self.head, "0x%064x" % self.head

    source = PairOnly(10)
    assert read_finalised_head(source) == (10, "0x%064x" % 10)
    assert scan_commitments(source, NET, CR.HK, 1, 5).last_scanned == 5  # the anchor walk re-reads the pair
    assert scan_commitments(source, NET, CR.HK, 1, 10).last_scanned == 10


def test_substrate_reads_the_hash_first_and_the_number_from_that_header():
    head_hash = "0x" + "11" * 32
    calls: list = []

    class Substrate:
        def rpc_request(self, method, params):
            calls.append((method, list(params)))
            if method == "chain_getFinalizedHead":
                return {"result": head_hash}
            if method == "chain_getHeader":
                return {"result": {"number": "0x10", "parentHash": "0x" + "22" * 32}}
            raise AssertionError(method)

    source = SubstrateBlockSource(Substrate())
    assert source.finalised_head_pair() == (16, head_hash)
    assert calls == [("chain_getFinalizedHead", []), ("chain_getHeader", [head_hash])]
    assert read_finalised_head(source) == (16, head_hash) and source.finalised_head_hash() == head_hash
    assert source.finalised_head() == 16


def test_the_fake_chain_gives_a_finalised_anchor_to_record():
    chain = BM.make_chain()
    chain.advance(5)
    assert chain.finalised_anchor() == (1005, "0x%064x" % 1005)


# ------------------------------------------------------------------ (6) one void per Council voter (an owner ruling)


def _elect(chain, reveals, **change):
    kwargs = dict(candidates=[C3.cand("c1", "x1"), C3.cand("c2", "x2")],
                  contribution={cluster: 100 for cluster in C3.CLUSTERS}, voting_keys=C3.KEYS,
                  full_roll_clusters=3, active_roll=C3.CLUSTERS, **WINDOW)
    kwargs.update(change)
    return CE.count_election_from_chain(chain, C3.SCOPE, NET, reveals, **kwargs).result


def _three_ballots(third_line):
    chain = BM.make_chain()
    chain.advance(2)
    reveals = {
        "cluster-a": C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")),
        "cluster-b": C3.council_vote(chain, BM.HK2, "cluster-b", C3.line("c1")),
        "cluster-c": C3.council_vote(chain, BM.HK3, "cluster-c", third_line),
    }
    BM.close(chain)
    return chain, reveals


@pytest.mark.parametrize("case", ["no-contribution", "not-standing", "off-the-active-roll"])
def test_every_exclusion_path_voids_that_ballot_only(case):
    """an owner ruling: the excluded ballot is refused on its own (one void) and the count goes on; never a voter
    dropped without a void, never a hard stop."""
    chain, reveals = _three_ballots(C3.line("c9") if case == "not-standing" else C3.line("c2"))
    change: dict = {}
    if case == "no-contribution":
        change["contribution"] = {"cluster-a": 100, "cluster-b": 100, "cluster-c": 0}
        reason = CE.VOID_NO_CONTRIBUTION
    elif case == "not-standing":
        reason = CE.VOID_NOT_STANDING
    else:
        change["active_roll"] = ["cluster-a", "cluster-b"]
        reason = SV.VOID_NOT_ON_ROLL
    result = _elect(chain, reveals, **change)
    assert dict(result.void_counts) == {reason: 1}
    assert result.votes_counted == 2
    assert result.votes_counted + sum(n for _reason, n in result.void_counts) == 3


def test_a_voter_dropped_without_a_void_stops_the_count(monkeypatch):
    chain, reveals = _three_ballots(C3.line("c2"))
    real = CE.count_approvals

    def drops_one(*args, **kwargs):
        result = real(*args, **kwargs)
        return replace(result, votes_counted=result.votes_counted - 1)

    monkeypatch.setattr(CE, "count_approvals", drops_one)
    with pytest.raises(CE.CouncilAccountingError, match="dropped without a void"):
        _elect(chain, reveals)
    assert issubclass(CE.CouncilAccountingError, CE.CouncilError)
