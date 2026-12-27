"""CR5 fix tests (2026-11-16): one group per CR5 item (CHANGE-LOG-CR5.md).

Binding owner decisions (unchanged by CR5): commit-reveal stays ON; the first marked ballot counts
(an owner ruling); in one block the earlier extrinsic index wins (an owner ruling option A); an identical copy counts once
(an owner ruling); old-format ballots are refused on their own (an owner ruling); the Oath rules (an owner ruling); the
Council ballot line (an owner ruling item 1: "Council ballot line format 'ROA-C1|<sorted candidate ids,
comma-separated>' (prefix alone = abstain)"); public output is aggregate-only.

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
from roa.common import chain as CH
from roa.common.chain import (
    ACTION_SET_COMMITMENT,
    BlockBody,
    BlockReadError,
    CommitmentView,
    PruningNodeError,
    TimelockedField,
    read_all_commitments,
    scan_commitments,
    sha256_field,
)
from roa.common.config import Settings
from roa.governance import ballots as B
from roa.governance import council as CE
from roa.governance import sealed_vote as SV
from roa.governance import tally as T
from roa.registry import oath as O

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def salt_of(label: str) -> bytes:
    return hashlib.sha256(("cr5-salt:" + label).encode("utf-8")).digest()


# ------------------------------------------------------------------ (1) a revealed ballot relabelled "not revealed"


def test_weekly_audit_with_reveals_refuses_a_revealed_ballot_recorded_as_not_revealed():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: BM.vote(chain, record, BM.HK1, "Y"), BM.HK2: BM.vote(chain, record, BM.HK2, "N")}
    BM.close(chain)
    honest, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    T.audit_commit_reveal_from_chain(chain, record, honest, reveals=reveals, registered_at_round=BM.ROLL, no_reveal_deadline=True)
    # The Clerk leaves HK1's reveal out: the record is self-consistent, HK1 void as not revealed.
    dropped, _reading = T.count_commit_reveal_from_chain(chain, record, {BM.HK2: reveals[BM.HK2]}, BM.ROLL)
    [hk1] = [b for b in dropped.ballots if b.hotkey == BM.HK1]
    assert hk1.line is None and hk1.void_reason == SV.VOID_NOT_REVEALED
    T.audit_commit_reveal_from_chain(chain, record, dropped, registered_at_round=BM.ROLL)  # no reveals: unseen
    for held in (reveals, {BM.HK1: reveals[BM.HK1]}):  # the Clerk's reveal file, or the voter's own reveal
        with pytest.raises(SV.SealedVoteError, match="recorded with that reveal"):
            T.audit_commit_reveal_from_chain(chain, record, dropped, reveals=held, registered_at_round=BM.ROLL, no_reveal_deadline=True)


def test_weekly_audit_with_reveals_follows_the_counts_deadline_rule():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    late = replace(BM.vote(chain, record, BM.HK1, "Y"), received_block=1600)
    BM.close(chain)
    reveals = {BM.HK1: late}
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL, 1500)
    assert [b.void_reason for b in tally.ballots] == [SV.VOID_REVEAL_LATE]
    # the same deadline as the count: the late reveal does not count, the record is right
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500, registered_at_round=BM.ROLL)
    # CR8 (review CR7-01, review CR7-01; test contract changed again): with reveals the auditor MUST give the
    # official deadline - the recorded one alone is only the Clerk's word, so the audit refuses to run (it is
    # never a false relabel refusal: the message names the missing input)
    assert tally.audit_dict()["reveal_deadline_block"] == 1500
    with pytest.raises(SV.SealedVoteError, match="OFFICIAL reveal deadline"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, registered_at_round=BM.ROLL)
    with pytest.raises(SV.SealedVoteError, match="not the one the count recorded"):
        T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1700, registered_at_round=BM.ROLL)


def _council_chain():
    chain = BM.make_chain()
    chain.advance(2)
    reveals = {
        "cluster-a": C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")),
        "cluster-b": C3.council_vote(chain, BM.HK2, "cluster-b", C3.line("c1", "c2")),
    }
    BM.close(chain)
    return chain, reveals


def _council_count(chain, reveals):
    return T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                      **WINDOW).counted


def _council_audit(chain, opened, stored=None, **kwargs):
    opened = list(opened)
    if stored is None:
        # CR6: the stored record states the count's deadline (null = none), as OpenedCount.private_dict() does
        stored = {"ballots_root": SV.ballots_root(opened), "void_counts": SV.void_counts(opened),
                  "reveal_deadline_block": None}
    kwargs.setdefault("scope", C3.SCOPE)
    # CR9 (test contract, L110; review CR8-01): with reveals the auditor gives the OFFICIAL deadline. In these
    # tests the official deadline is the one the count applied, so the helper passes the stored one (None = the
    # election set none). A record that states none, or a deadline the test gives, is left to the audit.
    wants_official = kwargs.get("reveals") is not None and "reveal_deadline_block" not in kwargs
    if wants_official and "no_reveal_deadline" not in kwargs and "reveal_deadline_block" in stored:
        if stored["reveal_deadline_block"] is None:
            kwargs["no_reveal_deadline"] = True
        else:
            kwargs["reveal_deadline_block"] = stored["reveal_deadline_block"]
    # CR10 (an owner ruling STRICT AUDITS, test contract, L110): every Council audit is given the official registered set.
    # BM.make_chain() registers every hotkey of BM.ROLL (the voting keys of C3.KEYS among them), so BM.ROLL is it.
    kwargs.setdefault("registered_at_round", BM.ROLL)
    return T.council_audit_from_chain(chain, NET, opened, stored, roll=C3.CLUSTERS, voter_of=C3.VOTER_OF.get,
                                      **WINDOW, **kwargs)


def test_council_audit_with_reveals_refuses_a_revealed_ballot_recorded_as_not_revealed():
    chain, reveals = _council_chain()
    honest = _council_count(chain, reveals)
    _council_audit(chain, honest.opened, honest.private_dict(), reveals=reveals)
    dropped = _council_count(chain, {"cluster-b": reveals["cluster-b"]})
    [a] = [b for b in dropped.opened if b.voter == "cluster-a"]
    assert a.line is None and a.void_reason == SV.VOID_NOT_REVEALED
    _council_audit(chain, dropped.opened, dropped.private_dict())  # without reveals: cannot be seen (documented)
    with pytest.raises(SV.SealedVoteError, match="recorded with that reveal"):
        _council_audit(chain, dropped.opened, dropped.private_dict(), reveals=reveals)
    # the same relabelling made by hand from the honest record (L102)
    relabelled = [replace(b, line=None, salt=None, void_reason=SV.VOID_NOT_REVEALED) if b.voter == "cluster-a" else b
                  for b in honest.opened]
    with pytest.raises(SV.SealedVoteError, match="recorded with that reveal"):
        _council_audit(chain, relabelled, reveals={"cluster-a": reveals["cluster-a"]})


def test_an_audit_with_reveals_needs_the_roll():
    salt = salt_of("v1")
    commit = SV.Commit("v1", SV.commitment("s", "v1", salt, "a"), 150)
    opened = SV.open_ballots("s", [commit], {"v1": SV.Reveal("v1", salt, "a")}, roll=["v1"], first_block=100,
                             last_block=200)
    SV.audit_opened([commit], opened, first_block=100, last_block=200, roll=["v1"], scope="s",
                    reveals={"v1": SV.Reveal("v1", salt, "a")}, no_reveal_deadline=True,  # CR6: the count had none
                    registered_at_round=["v1"])  # CR10b (an owner ruling): the official set (v1 registered)
    with pytest.raises(SV.SealedVoteError, match="needs the roll"):
        SV.audit_opened([commit], opened, first_block=100, last_block=200, scope="s", reveals={})


# ------------------------------------------------------------------ (2) the Council audit needs the scope


def test_the_council_audit_refuses_a_missing_scope_and_a_changed_line():
    chain, reveals = _council_chain()
    honest = _council_count(chain, reveals)
    for missing in (None, ""):
        with pytest.raises(SV.SealedVoteError, match="scope"):
            _council_audit(chain, honest.opened, honest.private_dict(), scope=missing)
        with pytest.raises(SV.SealedVoteError, match="scope"):
            SV.audit_council_record([], honest.opened, honest.private_dict(), roll=C3.CLUSTERS, scope=missing,
                                    **WINDOW)
        with pytest.raises(SV.SealedVoteError, match="scope"):
            SV.audit_opened([], honest.opened, scope=missing, **WINDOW)
    changed = [replace(b, line=C3.line("c2")) if b.voter == "cluster-a" else b for b in honest.opened]
    with pytest.raises(SV.SealedVoteError, match="do not open"):
        _council_audit(chain, changed)  # the record rebuilt to match: only the line-opens check can fail


# ------------------------------------------------------------------ (3) the end anchor by hash


class ForkSource(CR.StubSource):
    """Blocks 1..N; the blocks in 'fork' are served from another fork that is COHERENT (each fork block
    names the fork block below it as its parent), while the finalised head is the canonical one."""

    FORK = 1 << 200

    def __init__(self, last: int, fork=()):
        super().__init__({n: [CR.INHERENT] for n in range(1, last + 1)})
        self.fork = set(fork)

    def _plain_number(self, block_hash: str) -> int:
        return int(block_hash, 16) & (self.FORK - 1)

    def block_hash(self, number):
        if number not in self.blocks:
            return None
        return "0x%064x" % ((number | self.FORK) if number in self.fork else number)

    def read_block(self, block_hash):
        value = int(block_hash, 16)
        number = value & (self.FORK - 1)
        before = number - 1
        parent = (before | self.FORK) if (value & self.FORK and before in self.fork) else before
        return BlockBody(number=number, parent_hash="0x%064x" % parent, extrinsics=self.blocks[number],
                         extrinsic_hashes=None)

    def events(self, block_hash):
        return super().events("0x%064x" % self._plain_number(block_hash))

    def spec_version(self, block_hash):
        return 490


def test_a_coherent_fork_through_the_end_and_its_successor_is_refused():
    assert scan_commitments(ForkSource(10), NET, CR.HK, 1, 5).last_scanned == 5  # canonical: passes
    with pytest.raises(BlockReadError, match="not the ancestor") as caught:
        scan_commitments(ForkSource(10, fork={5, 6}), NET, CR.HK, 1, 5)
    assert caught.value.block == 5
    with pytest.raises(BlockReadError, match="not the ancestor"):  # the fork runs further up, below the head
        scan_commitments(ForkSource(10, fork={4, 5, 6, 7, 8}), NET, CR.HK, 1, 5)


def test_the_anchor_walk_is_bounded_unless_an_explicit_anchor_is_given(monkeypatch):
    monkeypatch.setattr(CH, "MAX_ANCHOR_WALK", 3)
    source = ForkSource(10)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        scan_commitments(source, NET, CR.HK, 1, 5)  # 10 - 5 = 5 > 3
    page = scan_commitments(source, NET, CR.HK, 1, 5, anchor=(7, "0x%064x" % 7))
    assert page.last_scanned == 5
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(9, "0x%064x" % 9))  # 9 - 5 > 3
    with pytest.raises(BlockReadError, match="not between"):
        scan_commitments(source, NET, CR.HK, 1, 5, anchor=(5, "0x%064x" % 5))  # not after the end
    with pytest.raises(BlockReadError, match="not the ancestor"):
        scan_commitments(ForkSource(10, fork={5, 6}), NET, CR.HK, 1, 5, anchor=(7, "0x%064x" % 7))


def test_the_anchor_reaches_the_fake_chain_and_read_all(monkeypatch):
    chain = CR.single_key_chain()
    chain.advance(10)  # head 1010
    assert chain.commitments_in_range(NET, CR.HK, 1001, 1003).entries == ()  # a walk of 7 blocks: passes
    monkeypatch.setattr(CH, "MAX_ANCHOR_WALK", 3)
    with pytest.raises(BlockReadError, match="explicit finalised anchor"):
        chain.commitments_in_range(NET, CR.HK, 1001, 1003)
    anchor = (1005, "0x%064x" % 1005)
    assert chain.commitments_in_range(NET, CR.HK, 1001, 1003, anchor=anchor).last_scanned == 1003
    page = read_all_commitments(chain, NET, CR.HK, 1001, 1003, max_blocks=2, anchor=anchor)
    assert page.last_scanned == 1003


def test_a_missing_head_hash_on_the_reread_stops_the_anchor():
    class LateNoHash(ForkSource):
        reads = 0

        def finalised_head_hash(self):
            self.reads += 1
            return "0x%064x" % self.head if self.reads == 1 else None

    with pytest.raises(BlockReadError, match="no hash for the finalised head"):
        scan_commitments(LateNoHash(10), NET, CR.HK, 1, 5)


# ------------------------------------------------------------------ (4) the exact canonical Oath commitment


def test_only_the_canonical_one_field_oath_commitment_holds_the_oath():
    oath = h("oath")

    def view(sha=(oath,), timelocked=(), failed=(), other=0):
        return CommitmentView(block=1, sha256=tuple(sha), timelocked=tuple(timelocked), failed_rounds=tuple(failed),
                              other_fields=other)

    assert O.holds_oath(view(), oath)
    assert not O.holds_oath(view(sha=(oath, h("another"))), oath)
    assert not O.holds_oath(view(sha=(h("another"), oath)), oath)
    assert not O.holds_oath(view(timelocked=(TimelockedField(b"enc", 50),)), oath)
    assert not O.holds_oath(view(failed=(50,)), oath)
    assert not O.holds_oath(view(other=1), oath)
    assert not O.holds_oath(view(sha=(SV.BALLOT_MARKER, oath)), oath)  # a marked ballot, never an Oath
    assert not O.holds_oath(None, oath)


def test_the_block_reader_never_takes_a_write_that_only_contains_the_oath_hash():
    oath = h("oath")
    chain = CR.single_key_chain()
    chain.advance(1)  # 1001
    chain.include_commitment(CR.HK, {"fields": [sha256_field(oath), sha256_field(h("another"))]})
    chain.advance(2)  # 1003
    assert O.find_oath_commitment(chain, netuid=NET, hotkey=CR.HK, oath_sha256=oath, first_block=1001,
                                  last_block=1003) is None
    chain.include_commitment(CR.HK, {"fields": [sha256_field(oath)]})  # 1003: the canonical Oath
    chain.advance(2)
    found = O.find_oath_commitment(chain, netuid=NET, hotkey=CR.HK, oath_sha256=oath, first_block=1001,
                                   last_block=1004)
    assert found is not None and found.block == 1003


# ------------------------------------------------------------------ (5) the timelock path refuses a pruning node


def test_the_timelock_path_refuses_a_pruning_node_first():
    chain = CR.single_key_chain()
    chain.advance(1)
    chain.include_commitment(CR.HK, CR.sealed("S"))
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, CR.window())  # an archive node
    chain.pruning_keep = 256  # block 1's state is gone
    with pytest.raises(PruningNodeError, match="not an archive node"):
        T.snapshot_ballots(chain, CR.window())
    with pytest.raises(PruningNodeError, match="not an archive node"):
        T.observe_ballots(chain, CR.window(), snapshots)


# ------------------------------------------------------------------ (6) one void per Council voter


def test_a_void_council_voter_is_counted_once():
    """review CR4-03: cluster-c sends an old-format ballot its reveal opens (and, in the second count, has
    no contribution). It is ONE void (old format), never also 'no contribution'; votes + voids = voters."""
    chain = BM.make_chain()
    chain.advance(2)
    reveals = {
        "cluster-a": C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")),
        "cluster-b": C3.council_vote(chain, BM.HK2, "cluster-b", C3.line("c1")),
        "cluster-c": C3.council_vote(chain, BM.HK3, "cluster-c", C3.line("c2"), old=True),
    }
    BM.close(chain)
    result = C3.elect(chain, reveals).result
    assert dict(result.void_counts) == {SV.VOID_OLD_FORMAT: 1}
    assert result.votes_counted + sum(n for _reason, n in result.void_counts) == 3
    zero = CE.count_election_from_chain(
        chain, C3.SCOPE, NET, reveals, candidates=[C3.cand("c1", "x1"), C3.cand("c2", "x2")],
        contribution={"cluster-a": 100, "cluster-b": 100, "cluster-c": 0}, voting_keys=C3.KEYS,
        full_roll_clusters=3, active_roll=C3.CLUSTERS, **WINDOW,
    ).result
    assert dict(zero.void_counts) == {SV.VOID_OLD_FORMAT: 1}
    assert zero.votes_counted + sum(n for _reason, n in zero.void_counts) == 3


# ------------------------------------------------------------------ (7) the Council ballot builder and sender


def test_council_ballot_line_refuses_a_bare_string():
    for bad in ("alice", b"alice"):
        with pytest.raises(CE.CouncilError, match="not one string"):
            CE.council_ballot_line(bad)
    assert CE.council_ballot_line(["c2", "c1", "c2"]) == "ROA-C1|c1,c2"
    assert CE.council_ballot_line([]) == CE.COUNCIL_LINE_PREFIX  # the prefix alone: an abstention
    with pytest.raises(B.BallotError):
        B.council_commit_reveal_ballot(C3.SCOPE, "cluster-a", salt_of("a"), "c1")


def test_the_council_builder_binds_the_cluster_id_and_the_marked_format():
    salt = salt_of("a")
    info, commit, line = B.council_commit_reveal_ballot(C3.SCOPE, "cluster-a", salt, ["c1"])
    assert line == "ROA-C1|c1"
    assert commit == SV.commitment(C3.SCOPE, "cluster-a", salt, line) != SV.commitment(C3.SCOPE, BM.HK1, salt, line)
    assert info == SV.ballot_info(commit) and B.require_marked_ballot_info(info) == commit
    with pytest.raises(B.BallotError):
        B.council_commit_reveal_ballot(C3.SCOPE, "", salt, ["c1"])


def test_a_council_election_sent_by_the_builder_is_counted_end_to_end_from_the_chain():
    """review CR4-01: ballots built and planned by the shipped caster, written into the chain's
    blocks, counted by count_election_from_chain and audited with reveals. cluster-b abstains
    ("ROA-C1|", an owner ruling item 1): it counts for quorum and approves nobody."""
    chain = BM.make_chain()
    chain.advance(2)  # 1002
    caster = B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing=["c1", "c2"])  # CR6
    choices = {"cluster-a": ["c1"], "cluster-b": [], "cluster-c": ["c2", "c1"]}
    reveals = {}
    for cluster, approved in choices.items():
        salt = salt_of(cluster)
        prepared = caster.prepare(hotkey_ss58=C3.KEYS[cluster], scope=C3.SCOPE, cluster_id=cluster, salt=salt,
                                  approved=approved)
        assert prepared["ok"] and prepared["mode"] == "dry-run" and salt.hex() not in repr(prepared)
        chain.include_commitment(C3.KEYS[cluster], prepared["info"])
        reveals[cluster] = SV.Reveal(cluster, salt, prepared["line"])
    assert reveals["cluster-b"].line == CE.COUNCIL_LINE_PREFIX and reveals["cluster-c"].line == "ROA-C1|c1,c2"
    BM.close(chain)
    election = C3.elect(chain, reveals)
    result = election.result
    assert result.ballot_format == SV.BALLOT_FORMAT
    assert result.votes_counted == 3 and dict(result.void_counts) == {} and result.quorum_met
    assert {c.candidate_id: c.clusters for c in result.counts} == {"c1": 2, "c2": 1}
    assert result.elected == ((CE.SEAT_OVERSIGHT, "c1"),)
    public = election.public_dict()
    assert SV.is_aggregate_only(public, [BM.HK1, BM.HK2, BM.HK3, *C3.CLUSTERS])
    assert election.reading.counted.public_counts() == {}  # read from the chain: the stamp is there
    _council_audit(chain, election.reading.counted.opened, election.reading.counted.private_dict(), reveals=reveals)


def test_the_council_caster_sends_the_marked_format_with_the_voting_key(monkeypatch):
    chain = BM.make_chain()
    chain.advance(2)
    permit = SimpleNamespace(is_mainnet=False)
    signer = SimpleNamespace(ss58_address=BM.HK1)  # cluster-a's one voting key
    sent: list = []

    def send_commitment(*, netuid, info, signer, permit):
        sent.append(info)
        chain.include_commitment(signer.ss58_address, info, netuid=netuid)
        return {"success": True, "block": chain.block, "error": None}

    class Guard:
        def __init__(self, settings):
            self.settings = settings

        def check_write(self, *, action, chain_genesis_hash):
            assert action == ACTION_SET_COMMITMENT and chain_genesis_hash == chain.genesis
            return permit

    chain.send_commitment = send_commitment
    monkeypatch.setattr(B, "WriteGuard", Guard)
    monkeypatch.setattr(B, "load_operator_key", lambda permit, action, loader: signer)
    salt = salt_of("cast-a")
    caster = B.CouncilBallotCaster(Settings(netuid=NET), chain, voting_keys=C3.KEYS, standing=["c1", "c2"])  # CR6
    result = caster.cast(scope=C3.SCOPE, cluster_id="cluster-a", salt=salt, approved=["c1"])
    assert result["mode"] == "live" and result["sent"] is True and sent == [SV.ballot_info(result["commit_sha256"])]
    BM.close(chain)
    election = C3.elect(chain, {"cluster-a": SV.Reveal("cluster-a", salt, result["line"])})
    assert election.result.votes_counted == 1 and dict(election.result.void_counts) == {}


# ------------------------------------------------------------------ (8) LOW: the Council public_counts stamp


def test_a_list_counted_council_result_cannot_publish_its_duplicate_count():
    salt = salt_of("v1")
    first = SV.Commit("v1", SV.commitment("s", "v1", salt, "a"), 150)
    later = replace(first, block=160)
    listed = SV.open_ballots_counted("s", [first, later], {"v1": SV.Reveal("v1", salt, "a")}, roll=["v1"],
                                     first_block=100, last_block=200)
    assert listed.ballot_format == SV.LIST_BALLOT_FORMAT
    with pytest.raises(SV.OldBallotFormatError):
        listed.public_counts()
    assert replace(listed, ballot_format=SV.BALLOT_FORMAT).public_counts() == {"duplicates_ignored": 1}
