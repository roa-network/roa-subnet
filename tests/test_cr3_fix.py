"""CR3-FIX tests (2026-11-15): the fixes for the CR3 reviews, one group per fix item, and the two
owner rulings pinned as they are (an owner ruling and Q2: not defects, behaviour unchanged).

Binding owner decisions: an owner ruling (the first ballot counts, one rule for weekly votes and
Council elections), an owner ruling (an identical ballot re-sent later is a duplicate), an owner ruling (PC-17 one voting
key per Operator; identical same-block copies count once), an owner ruling (only marked ballots count),
an owner ruling (an old-format ballot is refused on its own, never a hard stop), an owner ruling (the Oath window and
the recorded Oath block), an owner ruling option A (the earlier extrinsic index wins inside a block), an owner ruling.

NOT RUN by the writer (no host commands there): the test server runs the full suite.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import hashlib

import pytest

import test_ballot_marker as BM
import test_chain_reader as CR
import test_oath_after_ballot as OA
from roa.common.chain import (
    BlockBody,
    BlockReadError,
    MissingBlockError,
    PruningNodeError,
    SubstrateBlockSource,
    _carried_outcome,
    events_by_extrinsic,
    extrinsic_outcomes,
    normalise_address,
    read_all_commitments,
    require_archive_node,
    scan_commitments,
    sha256_field,
    timelocked_field,
)
from roa.governance import council as CE
from roa.governance import sealed_vote as SV
from roa.governance import tally as T
from roa.registry import oath as O
from roa.registry import store as S

NET = 7
SCOPE = "council-election-cr3"
KEYS = {"cluster-a": BM.HK1, "cluster-b": BM.HK2, "cluster-c": BM.HK3}
CLUSTERS = sorted(KEYS)
VOTER_OF = {hotkey: cluster for cluster, hotkey in KEYS.items()}
OTHER = "5HKother-test-hotkey-0009"
#: CR10 (an owner ruling STRICT AUDITS, test contract, L110): every audit is given the official registered set of the round.
#: BM.make_chain() registers every hotkey of BM.ROLL and every count here uses BM.ROLL, so BM.ROLL is that set
#: (for the Council path: the hotkeys, which council_audit_from_chain maps to cluster ids with voter_of).
REGISTERED = BM.ROLL


def cand(cid: str, cluster: str) -> CE.Candidate:
    return CE.Candidate(candidate_id=cid, cluster=cluster, seat=CE.SEAT_OVERSIGHT, work_cycles=(True,) * 6,
                        declaration_day="2027-02-20", bond_posted_usd=100, bond_wallet_sha256="ab" * 32,
                        human_check_passed=True)


def line(*ids: str) -> str:
    return CE.council_ballot_line(ids)


def council_vote(chain, hotkey: str, cluster: str, text: str, *, old: bool = False) -> SV.Reveal:
    """One Council ballot from 'hotkey' for 'cluster' in the current block (the same hotkey and line
    always give the same commit hash)."""
    salt = hashlib.sha256((hotkey + text).encode("utf-8")).digest()
    commit = SV.commitment(SCOPE, cluster, salt, text)
    chain.include_commitment(hotkey, {"fields": [sha256_field(commit)]} if old else SV.ballot_info(commit))
    return SV.Reveal(cluster, salt, text)


def elect(chain, reveals, keys=None, **kwargs) -> CE.ChainElection:
    return CE.count_election_from_chain(
        chain, SCOPE, NET, reveals,
        candidates=[cand("c1", "x1"), cand("c2", "x2")],
        contribution={cluster: 100 for cluster in CLUSTERS},
        voting_keys=KEYS if keys is None else keys,
        full_roll_clusters=3,
        active_roll=CLUSTERS,
        first_block=1001,
        last_block=1100,
        **kwargs,
    )


# ------------------------------------------------------------------ (1) the Council election from the chain


def test_a_council_election_is_counted_through_the_chain_reader():
    chain = BM.make_chain()
    chain.advance(2)  # 1002
    first_a = council_vote(chain, BM.HK1, "cluster-a", line("c1"))
    vote_b = council_vote(chain, BM.HK2, "cluster-b", line("c1", "c2"))
    old_c = council_vote(chain, BM.HK3, "cluster-c", line("c2"), old=True)
    chain.advance(1)  # 1003
    later_a = council_vote(chain, BM.HK1, "cluster-a", line("c2"))  # a later ballot: a duplicate (an owner ruling)
    BM.close(chain)
    reveals = {"cluster-a": [first_a, later_a], "cluster-b": vote_b, "cluster-c": old_c}
    election = elect(chain, reveals)
    result = election.result
    assert result.ballot_format == SV.BALLOT_FORMAT
    assert result.votes_counted == 2 and dict(result.void_counts) == {SV.VOID_OLD_FORMAT: 1}
    assert result.duplicates_ignored == 1
    assert result.elected == ((CE.SEAT_OVERSIGHT, "c1"),)  # the FIRST ballot of cluster-a counted
    public = election.public_dict()
    assert public["duplicates_ignored"] == 1 and public["void_ballots"] == {SV.VOID_OLD_FORMAT: 1}
    assert SV.is_aggregate_only(public, [BM.HK1, BM.HK2, BM.HK3, *CLUSTERS])
    stored = election.reading.counted.private_dict()
    # CR9 (test contract, L110; CR8-01): with reveals the auditor gives the official deadline (here the one applied)
    official = stored.get("reveal_deadline_block")
    deadline = {"no_reveal_deadline": True} if official is None else {"reveal_deadline_block": official}
    T.council_audit_from_chain(
        chain, NET, election.reading.counted.opened, stored, roll=CLUSTERS,
        first_block=1001, last_block=1100, voter_of=VOTER_OF.get, scope=SCOPE, reveals=reveals, **deadline,
        registered_at_round=REGISTERED,
    )


def test_a_council_line_that_is_not_readable_is_void_and_never_counts_for_quorum():
    chain = BM.make_chain()
    chain.advance(2)
    bad = council_vote(chain, BM.HK1, "cluster-a", "c1")  # no prefix: not the Council ballot format
    good = council_vote(chain, BM.HK2, "cluster-b", line("c1"))
    BM.close(chain)
    result = elect(chain, {"cluster-a": bad, "cluster-b": good}).result
    assert dict(result.void_counts) == {SV.VOID_BAD_LINE: 1}
    assert result.votes_counted == 1 and not result.quorum_met and result.elected == ()


def test_only_the_clusters_one_voting_key_casts_its_ballot():
    """PC-17 (an owner ruling item 1): a write from another hotkey is not a Council ballot, so it can never take
    the cluster's first-ballot place."""
    chain = BM.make_chain()
    chain.advance(2)  # 1002
    council_vote(chain, BM.HK4, "cluster-a", line("c2"))  # not cluster-a's voting key
    chain.advance(1)  # 1003
    vote_a = council_vote(chain, BM.HK1, "cluster-a", line("c1"))
    vote_b = council_vote(chain, BM.HK2, "cluster-b", line("c1"))
    BM.close(chain)
    result = elect(chain, {"cluster-a": vote_a, "cluster-b": vote_b}).result
    assert result.duplicates_ignored == 0 and result.votes_counted == 2
    assert result.elected == ((CE.SEAT_OVERSIGHT, "c1"),)
    with pytest.raises(CE.CouncilError, match="two clusters"):
        elect(chain, {}, keys={"cluster-a": BM.HK1, "cluster-b": BM.HK1})


def test_a_council_result_from_a_list_is_never_published():
    result = CE.count_approvals([cand("c1", "x1")], {"cluster-a": ["c1"]}, {"cluster-a": 100},
                                full_roll_clusters=1, active_roll=["cluster-a"])
    assert result.ballot_format == SV.LIST_BALLOT_FORMAT
    with pytest.raises(SV.OldBallotFormatError):
        result.public_dict()
    with pytest.raises(SV.OldBallotFormatError):
        replace(result, ballot_format=None).public_dict()


def test_the_council_ballot_line_has_one_readable_form():
    assert CE.council_ballot_line(["b", "a", "a"]) == "ROA-C1|a,b"
    assert CE.parse_council_line("ROA-C1|") == ()  # approves nobody: an abstention
    assert CE.parse_council_line("ROA-C1|a,b") == ("a", "b")
    for bad in ("a,b", "ROA-C1|b,a", "ROA-C1|a,a", "ROA-C1|a,", "ROA-C1|a b", None, "ROA1|P17:Y"):
        with pytest.raises(CE.CouncilError):
            CE.parse_council_line(bad)


def test_an_off_roll_voter_with_a_marked_ballot_is_never_listed_as_old_format():
    """review CR3-10: the voters with a ballot kept are those of counted_commits (the weekly rule)."""
    chain = BM.make_chain()
    chain.advance(2)
    old_d = council_vote(chain, BM.HK4, "cluster-d", line("c1"), old=True)
    chain.advance(1)
    new_d = council_vote(chain, BM.HK4, "cluster-d", line("c2"))
    BM.close(chain)
    voter_of = {**VOTER_OF, BM.HK4: "cluster-d"}.get
    reading = T.council_count_from_chain(chain, SCOPE, NET, {"cluster-d": [old_d, new_d]}, roll=CLUSTERS,
                                         first_block=1001, last_block=1100, voter_of=voter_of)
    assert [voter for voter, _commit in reading.old_format] == []


# ------------------------------------------------------------------ (2) list APIs are internal only


def test_a_weekly_count_from_a_list_is_stamped_internal_and_never_published():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: BM.vote(chain, record, BM.HK1, "Y")}
    BM.close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    listed = T.count_commit_reveal(record, list(reading.commits), reveals, BM.ROLL)
    assert (listed.ballot_format, tally.ballot_format) == (SV.LIST_BALLOT_FORMAT, SV.BALLOT_FORMAT)
    assert listed.to_dict() == tally.to_dict()  # the same record: only the stamp differs
    with pytest.raises(SV.OldBallotFormatError):
        listed.public_dict()
    T.audit_commit_reveal(record, list(reading.commits), listed, old_format=reading.old_format,
                          registered_at_round=REGISTERED)  # internal audit
    with pytest.raises(SV.OldBallotFormatError):
        T.audit_commit_reveal_from_chain(chain, record, listed, registered_at_round=REGISTERED)
    assert SV.is_aggregate_only(tally.public_dict())


# ------------------------------------------------------------------ (3) a pruning node is refused


def test_a_pruning_node_is_refused_before_any_count_or_audit():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    reveals = {BM.HK1: BM.vote(chain, record, BM.HK1, "Y")}
    BM.close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)  # an archive node
    chain.pruning_keep = 256  # the same node, pruning: block 1's state is gone
    calls = (
        lambda: T.read_commits(chain, NET, 1001, 1100),
        lambda: T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL),
        lambda: T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=REGISTERED),
        lambda: T.council_count_from_chain(chain, SCOPE, NET, {}, roll=CLUSTERS, first_block=1001, last_block=1100),
    )
    for call in calls:
        with pytest.raises(PruningNodeError, match="not an archive node"):
            call()
    assert issubclass(PruningNodeError, MissingBlockError)


def test_a_backend_that_cannot_show_an_archive_node_is_refused():
    chain = BM.make_chain()
    BM.close(chain)

    class NoProbe:
        def commitments_in_range(self, *args, **kwargs):
            return chain.commitments_in_range(*args, **kwargs)

    with pytest.raises(PruningNodeError, match="cannot show"):
        T.read_commits(NoProbe(), NET, 1001, 1100)


def test_the_archive_probe_reads_the_state_of_block_1():
    blocks = {1: [CR.INHERENT], 5: [CR.INHERENT]}
    require_archive_node(CR.StubSource(blocks))  # an archive node: no error

    class Pruned(CR.StubSource):
        def spec_version(self, block_hash):
            if int(block_hash, 16) < 5:
                raise RuntimeError("State already discarded")
            return super().spec_version(block_hash)

    with pytest.raises(PruningNodeError, match="State already discarded"):
        require_archive_node(Pruned(blocks))
    with pytest.raises(PruningNodeError, match="no hash"):
        require_archive_node(CR.StubSource({5: [CR.INHERENT]}))

    class PrunedSubstrate(CR.StubSubstrate):
        def rpc_request(self, method, params):
            if method == "state_getRuntimeVersion":
                raise RuntimeError("State already discarded")
            return super().rpc_request(method, params)

    with pytest.raises(PruningNodeError):
        require_archive_node(SubstrateBlockSource(PrunedSubstrate(blocks, finalised=5)))


# ------------------------------------------------------------------ (4) the range is tied to the finalised chain


def test_a_range_end_below_the_head_must_be_on_the_finalised_chain():
    chain = CR.single_key_chain()
    chain.advance(5)  # head 1005
    assert chain.commitments_in_range(NET, CR.HK, 1001, 1003).entries == ()
    chain.fork_block(1003)  # the end, served from another fork, below the head
    with pytest.raises(BlockReadError, match="not the parent") as caught:
        chain.commitments_in_range(NET, CR.HK, 1001, 1003)
    assert caught.value.block == 1003


def test_a_missing_head_hash_or_next_block_or_a_falling_head_stops_the_read():
    class NoHeadHash(CR.StubSource):
        def finalised_head_hash(self):
            return None

    with pytest.raises(BlockReadError, match="no hash for the finalised head"):
        scan_commitments(NoHeadHash({5: [CR.INHERENT]}), NET, CR.HK, 5, 5)
    with pytest.raises(MissingBlockError, match="after the range end"):
        scan_commitments(CR.StubSource({4: [CR.INHERENT], 6: [CR.INHERENT]}), NET, CR.HK, 4, 4)

    class FallingHead(CR.StubSource):
        reads = 0

        def finalised_head(self):
            self.reads += 1
            return 6 if self.reads == 1 else 4

    blocks = {4: [CR.INHERENT], 5: [CR.INHERENT], 6: [CR.INHERENT]}
    with pytest.raises(BlockReadError, match="now below"):
        scan_commitments(FallingHead(blocks), NET, CR.HK, 4, 4)


def test_a_page_without_a_last_hash_is_refused_by_read_all():
    chain = CR.single_key_chain()
    chain.advance(5)

    class NoLastHash:
        calls = 0

        def commitments_in_range(self, netuid, hotkeys, first, last=None, **kwargs):
            page = chain.commitments_in_range(netuid, hotkeys, first, last, **kwargs)
            self.calls += 1
            return replace(page, last_hash=None) if self.calls == 1 else page

    with pytest.raises(BlockReadError, match="gave no hash"):
        read_all_commitments(NoLastHash(), NET, CR.HK, 1001, 1005, max_blocks=2)


# ------------------------------------------------------------------ (5) audits: omission and the first copy


def test_the_weekly_audit_with_reveals_sees_an_omitted_old_format_record():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    old = BM.vote(chain, record, BM.HK1, "Y", old=True)
    good = BM.vote(chain, record, BM.HK2, "N")
    BM.close(chain)
    reveals = {BM.HK1: old, BM.HK2: good}
    honest, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    assert [b.void_reason for b in honest.ballots if b.hotkey == BM.HK1] == [SV.VOID_OLD_FORMAT]
    T.audit_commit_reveal_from_chain(chain, record, honest, reveals=reveals, registered_at_round=BM.ROLL, no_reveal_deadline=True)
    omitted, _reading = T.count_commit_reveal_from_chain(chain, record, {BM.HK2: good}, BM.ROLL)
    assert all(b.hotkey != BM.HK1 for b in omitted.ballots)
    T.audit_commit_reveal_from_chain(chain, record, omitted, registered_at_round=REGISTERED)  # no reveals: unseen
    for held in (reveals, {BM.HK1: old}):  # the Clerk's reveal file, or the voter's own reveal
        with pytest.raises(SV.SealedVoteError, match="omission"):
            T.audit_commit_reveal_from_chain(chain, record, omitted, reveals=held, registered_at_round=BM.ROLL,
                                             no_reveal_deadline=True)  # CR8: the auditor's own inputs


def test_a_weekly_old_format_record_names_the_first_copy_and_a_reason_the_count_gives():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    old = BM.vote(chain, record, BM.HK1, "Y", old=True)  # 1003
    chain.advance(1)
    BM.vote(chain, record, BM.HK1, "Y", old=True)  # 1004: the same old ballot again (same hash)
    BM.close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, {BM.HK1: old}, BM.ROLL)
    [kept] = [b for b in tally.ballots if b.hotkey == BM.HK1]
    assert (kept.void_reason, kept.commit_block) == (SV.VOID_OLD_FORMAT, 1003)
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=REGISTERED)

    def tampered(**change):
        return replace(tally, ballots=tuple(replace(b, **change) if b.hotkey == BM.HK1 else b for b in tally.ballots))

    with pytest.raises(SV.SealedVoteError, match="later copy"):
        T.audit_commit_reveal_from_chain(chain, record, tampered(commit_block=1004), registered_at_round=REGISTERED)
    with pytest.raises(SV.SealedVoteError, match="never gives"):
        T.audit_commit_reveal_from_chain(chain, record, tampered(void_reason=SV.VOID_NOT_REVEALED),
                                             registered_at_round=REGISTERED)


def test_the_council_audit_pins_the_first_copy_and_sees_an_omission():
    chain = BM.make_chain()
    chain.advance(2)
    old_c = council_vote(chain, BM.HK3, "cluster-c", line("c1"), old=True)  # 1002
    chain.advance(1)
    council_vote(chain, BM.HK3, "cluster-c", line("c1"), old=True)  # 1003: the same hash again
    vote_a = council_vote(chain, BM.HK1, "cluster-a", line("c1"))
    BM.close(chain)
    reveals = {"cluster-a": vote_a, "cluster-c": old_c}
    counted = T.council_count_from_chain(chain, SCOPE, NET, reveals, roll=CLUSTERS, first_block=1001,
                                         last_block=1100, voter_of=VOTER_OF.get).counted
    [old_record] = [b for b in counted.opened if b.voter == "cluster-c"]
    assert (old_record.void_reason, old_record.block) == (SV.VOID_OLD_FORMAT, 1002)

    def audit(opened, **kwargs):
        # CR6 (test contract, L110): a stored record states the count's reveal deadline (null = none), as
        # OpenedCount.private_dict() does; an audit with reveals refuses a record that states none.
        stored = {"ballots_root": SV.ballots_root(opened), "void_counts": SV.void_counts(opened),
                  "reveal_deadline_block": None}
        if kwargs.get("reveals") is not None:
            kwargs.setdefault("no_reveal_deadline", True)  # CR9 (CR8-01): the election set no deadline
        kwargs.setdefault("registered_at_round", REGISTERED)  # CR10 (an owner ruling): the official registered set
        T.council_audit_from_chain(chain, NET, opened, stored, roll=CLUSTERS, first_block=1001, last_block=1100,
                                   voter_of=VOTER_OF.get, scope=SCOPE, **kwargs)

    audit(list(counted.opened), reveals=reveals)
    moved = [replace(b, block=1003) if b.voter == "cluster-c" else b for b in counted.opened]
    with pytest.raises(SV.SealedVoteError, match="later copy"):
        audit(moved)
    omitted = [b for b in counted.opened if b.voter != "cluster-c"]
    audit(omitted)  # without the reveals the omission cannot be seen
    with pytest.raises(SV.SealedVoteError, match="omission"):
        audit(omitted, reveals=reveals)


# ------------------------------------------------------------------ (6) (7) the Oath


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)
    monkeypatch.setattr(S.Registry, "_check_f01a", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(S.Registry, "_check_f03", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(S, "field_value", lambda text, name: None)
    documents = SimpleNamespace(constitution=SimpleNamespace(sha256=OA.CONST_A, version="1"))
    return S.Registry(netuid=NET, documents=documents, constitution_in_force_from=date(2026, 11, 1))


def test_the_links_path_without_a_block_reader_is_refused(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)
    chain = OA.new_chain()
    OA.send_oath(chain)  # 1000
    chain.advance(10)
    links = [O.SlotLink(O.KIND_ANCHOR, OA.h("anchor"))]
    head = O.walk_chain(O.oath_hash(OA.CONST_A), links)
    chain.include_commitment(OA.HK, {"fields": [{"Sha256": "0x" + head}]})  # 1010: the head replaces the Oath
    with pytest.raises(O.FormError, match="no block reader"):
        OA.check(OA._SlotOnly(chain), OA.f02(OA.CONST_A, 1002), links=links)
    assert OA.check(chain, OA.f02(OA.CONST_A, 1002), links=links).proven_by == O.PROVEN_LINKS


def test_an_older_oath_with_the_same_hash_never_proves_a_renewal(registry):
    chain = OA.new_chain()
    OA.send_oath(chain)  # 1000
    decision = registry.apply(OA.application(OA.f02(OA.CONST_A, 1000)), chain=chain, now=OA.NOW)
    assert decision.accepted, decision.public_notice()
    chain.advance(100)  # 1100: the Constitution is unchanged and no new Oath is sent
    f03 = SimpleNamespace(text="", sha256=OA.h("f03-again"))
    with pytest.raises(O.FormError, match="earlier Oath"):
        registry.renew_oath(OA.f02(OA.CONST_A, 1100), f03, chain=chain, now=OA.LATER)
    with pytest.raises(O.FormError, match="newly signed"):
        registry.renew_oath(OA.f02(OA.CONST_A, 1000), f03, chain=chain, now=OA.LATER)
    assert registry.by_hotkey(OA.HK).oath_block == 1000  # unchanged
    chain.advance(7200)  # 8300: past 1000 + 7,200, the latest block the earlier Oath can be at
    OA.send_oath(chain)  # a NEW Oath with the same hash
    renewed = registry.renew_oath(OA.f02(OA.CONST_A, 8300), f03, chain=chain, now=OA.LATER)
    assert renewed.oath_block == 8300


def test_6682_q1_the_oath_block_is_the_signed_block_for_a_first_oath_and_a_renewal(registry):
    """an owner ruling (owner ruling, behaviour unchanged): the recorded Oath block is the block named in the
    signed Oath, for a FIRST Oath as for a renewal - also when the commitment comes after that block."""
    chain = OA.new_chain()
    chain.advance(5)
    OA.send_oath(chain)  # 1005: after the block named in Form F-02
    decision = registry.apply(OA.application(OA.f02(OA.CONST_A, 1000)), chain=chain, now=OA.NOW)
    assert decision.accepted, decision.public_notice()
    citizen = registry.citizens[decision.citizen_number]
    assert citizen.oath_block == 1000
    found = OA.check(chain, OA.f02(OA.CONST_A, 1000))
    assert (found.oath_block, found.commitment_block) == (1000, 1005)
    OA.new_constitution_b(registry)
    chain.advance(100)  # 1105
    OA.send_oath(chain, OA.CONST_B)
    registry.renew_oath(OA.f02(OA.CONST_B, 1103), SimpleNamespace(text="", sha256=OA.h("f03-b")), chain=chain,
                        now=OA.LATER)
    assert citizen.oath_block == 1103  # the newly signed block, not the commitment's 1105


# ------------------------------------------------------------------ an owner ruling (owner ruling, behaviour unchanged)


def test_6682_q2_a_later_marked_ballot_counts_after_a_refused_old_format_one():
    record = BM.make_record()
    chain = BM.make_chain()
    chain.advance(3)
    old = BM.vote(chain, record, BM.HK1, "Y", old=True)  # 1003: old format, never counted
    chain.advance(1)
    new = BM.vote(chain, record, BM.HK1, "N")  # 1004: marked - the voter's first MARKED ballot
    BM.close(chain)
    reveals = {BM.HK1: [old, new]}
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, BM.ROLL)
    assert [(b.hotkey, b.valid, b.line) for b in tally.ballots] == [(BM.HK1, True, "ROA1|P17:N")]
    assert len(reading.old_format) == 1 and tally.duplicates == ()
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, registered_at_round=BM.ROLL, no_reveal_deadline=True)


def test_6682_q2_the_same_rule_holds_in_a_council_election():
    chain = BM.make_chain()
    chain.advance(2)
    old_a = council_vote(chain, BM.HK1, "cluster-a", line("c2"), old=True)
    chain.advance(1)
    new_a = council_vote(chain, BM.HK1, "cluster-a", line("c1"))
    vote_b = council_vote(chain, BM.HK2, "cluster-b", line("c1"))
    BM.close(chain)
    result = elect(chain, {"cluster-a": [old_a, new_a], "cluster-b": vote_b}).result
    assert dict(result.void_counts) == {} and result.votes_counted == 2
    assert result.elected == ((CE.SEAT_OVERSIGHT, "c1"),)


# ------------------------------------------------------------------ (8) the moved-slot reveal


def test_a_moved_slot_reveal_must_provably_be_this_ballots():
    chain = CR.single_key_chain()
    chain.advance(1)
    two_sealed = {"fields": [timelocked_field(b"enc-A", 50), timelocked_field(b"enc-B", 60), sha256_field(CR.h("S"))]}
    chain.include_commitment(CR.HK, two_sealed)  # 1001: one write with TWO sealed fields
    chain.advance(5)  # 1006
    snapshots = T.snapshot_ballots(chain, CR.window())
    assert [snapshot.sealed_fields for snapshot in snapshots] == [2]
    chain.note_plaintext(b"enc-A", b"LINE-A")
    chain.note_plaintext(b"enc-B", b"LINE-B")
    assert chain.reveal(60) == 2
    chain.advance(10)
    chain.include_commitment(CR.HK, CR.sealed("LATER"))  # 1016: after the fixed end
    with pytest.raises(BlockReadError, match="cannot be proven"):
        T.observe_ballots(chain, CR.window(), snapshots, until_block=1006)


def test_a_reveal_at_the_ballots_own_block_is_never_taken_for_it():
    chain = CR.single_key_chain()
    chain.advance(1)
    chain.include_commitment(CR.HK, CR.sealed("S"))  # 1001
    chain.note_plaintext(b"enc-S", b"LINE")
    assert chain.reveal(50) == 1  # recorded at 1001: on a chain that reveal belongs to an earlier write
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, CR.window())
    chain.advance(10)
    chain.include_commitment(CR.HK, CR.sealed("LATER"))
    with pytest.raises(BlockReadError, match="can no longer be read"):
        T.observe_ballots(chain, CR.window(), snapshots, until_block=1006)


# ------------------------------------------------------------------ (9) a partly failed batch


def test_a_partly_failed_batch_never_marks_every_carried_call_written():
    wrote = ("Commitments", "Commitment", {"netuid": NET, "who": CR.HK})
    failed = ("Utility", "BatchInterrupted", {"index": 1, "error": {"Module": "Commitments"}})
    assert _carried_outcome([wrote, failed], True, NET, 5) == (True, (CR.HK,))  # one carried call: it wrote
    assert _carried_outcome([wrote, failed], True, NET, 5, 2) == (None, (CR.HK,))  # two: unknown for each
    assert _carried_outcome([wrote], True, NET, 5, 2) == (None, (CR.HK,))
    assert _carried_outcome([wrote, wrote], True, NET, 5, 2) == (True, (CR.HK,))
    assert _carried_outcome([failed], True, NET, 5, 2) == (False, ())
    assert _carried_outcome([wrote], False, NET, 5, 2) == (False, ())
    inner = CR.commit_ext(CR.HK, CR.ballot("A"))["call"]
    events = {5: [
        {"extrinsic_idx": 1, "event": {"module_id": "Commitments", "event_id": "Commitment",
                                       "attributes": {"netuid": NET, "who": CR.HK}}},
        {"extrinsic_idx": 1, "event": {"module_id": "Utility", "event_id": "BatchInterrupted",
                                       "attributes": {"index": 1, "error": {"Module": "Commitments"}}}},
        {"extrinsic_idx": 1, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}},
    ]}
    source = CR.StubSource({5: [CR.INHERENT, CR.batch_ext(CR.HK, inner, inner)]}, events=events)
    page = scan_commitments(source, NET, CR.HK, 5, 5)
    assert [(w.inner_success, w.written, w.wrote, w.may_have_written) for w in page.wrapped] == [
        (None, (CR.HK,), False, True)] * 2
    assert not T._wrapped_write_at(page.wrapped, 5, CR.HK)  # unknown never explains a slot write


def test_an_unknown_carried_outcome_after_the_ballot_counts_as_a_rewrite():
    chain = CR.single_key_chain()
    chain.advance(1)
    chain.include_commitment(CR.HK, CR.sealed("S"))  # 1001
    chain.include_wrapped_commitment(CR.HK, CR.sealed("SC"), wrapper="scheduler")  # 1001, later: outcome unknown
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, CR.window())
    assert T.observe_ballots(chain, CR.window(), snapshots)[0].cause == T.CAUSE_REWRITTEN


# ------------------------------------------------------------------ (10) decoders never raise raw errors


def test_malformed_decoded_values_are_block_read_errors():
    for bad in ("0x" + "zz" * 32, [300] * 32, ["x"] * 32):
        with pytest.raises(BlockReadError):
            normalise_address(bad)
    success = {"extrinsic_idx": "abc", "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}}
    with pytest.raises(BlockReadError, match="extrinsic index"):
        extrinsic_outcomes([success], 5)
    with pytest.raises(BlockReadError, match="extrinsic index"):
        events_by_extrinsic([success], 5)

    class OddNumber(CR.StubSource):
        def read_block(self, block_hash):
            body = super().read_block(block_hash)
            return BlockBody(number="five", parent_hash=body.parent_hash, extrinsics=body.extrinsics,
                             extrinsic_hashes=body.extrinsic_hashes)

    with pytest.raises(BlockReadError, match="no block number"):
        scan_commitments(OddNumber({5: [CR.INHERENT]}), NET, CR.HK, 5, 5)


# ------------------------------------------------------------------ (12) one unreadable field from another account


def test_an_unreadable_field_stops_a_read_of_every_signer_and_a_key_filter_never_parses_it():
    """Decision (12), the existing contract kept (fix pass 2: an unreadable field is an error, never a
    field that silently disappears): a read of every signer (read_commits) stops on it, whoever sent it;
    a read filtered to keys never parses another account's write."""
    odd = CR.commit_ext(OTHER, {"fields": [{"Sha256": CR.h("A")}, 7]})
    source = CR.StubSource({5: [CR.INHERENT, odd]})
    with pytest.raises(BlockReadError, match="unknown shape"):
        scan_commitments(source, NET, None, 5, 5)
    assert scan_commitments(source, NET, CR.HK, 5, 5).entries == ()
