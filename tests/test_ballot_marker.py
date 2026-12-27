"""The ballot marker (an owner ruling) and the callers switched to the block reader (chain-reader fix pass 2).

A ballot on the chain is a set_commitment with exactly two Sha256 fields: the fixed ballot
marker (sealed_vote.BALLOT_MARKER, defined once), then the commit hash. The counter and every
audit count only those. Every other write - an Oath or Oath renewal before or after the ballot,
two hashes, the marker in the wrong place - is ignored and never voids a voter. A ballot in the
old unmarked format (one Sha256 field) is never counted: when the voter's own reveal opens it,
the voter's record is void with a reason that names the old format; a tally that was not counted
in the marked format is refused by the audit. Tamper tests start from the original result and
change one thing.

Run on the test server (suite 2031 passed x3 on the test server, 2026-11-15). Fix pass 3 (caller switch, an owner ruling):
the Council test now expects the old-format ballot recorded void (one assertion changed). CR3-FIX (2):
a tally with no format stamp is refused by the list audit too; only the chain path's stamp publishes.
CR10 (an owner ruling STRICT AUDITS, test contract, L110): every audit is now given the official registered set of the
round. make_chain() registers every hotkey of ROLL and the counts here use ROLL, so ROLL is that set.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from roa.common.chain import sha256_field, timelocked_field
from roa.common.fakechain import FakeChain
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
HK1 = "5HKalpha-test-hotkey-0001"
HK2 = "5HKbravo-test-hotkey-0002"
HK3 = "5HKcharlie-test-hotkey-0003"
HK4 = "5HKdelta-test-hotkey-0004"
ROLL = (HK1, HK2, HK3, HK4)


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def one_hash(label: str) -> dict:
    """One Sha256 field: the old ballot shape, and the shape of an Oath or Oath-renewal write."""
    return {"fields": [sha256_field(h(label))]}


def make_record(first: int = 1001, last: int = 1100) -> SimpleNamespace:
    proposal = SimpleNamespace(number=17, kind="law", constitutional=False)
    return SimpleNamespace(
        sha256=h("monday-record"),
        week_of="2026-11-16",
        netuid=NET,
        reveal_round=50,
        roll=ROLL,
        founder_run=(),
        founding_period=False,
        independent_operators=None,
        proposals=(proposal,),
        proposal_numbers=(17,),
        window_first_block=first,
        window_last_block=last,
    )


def make_chain() -> FakeChain:
    chain = FakeChain(netuid=NET, block=1000)
    for uid, hotkey in enumerate(ROLL):
        chain.register(uid, hotkey)
    return chain


def vote(chain: FakeChain, record, hotkey: str, choice: str, *, old: bool = False) -> SV.Reveal:
    """One commit-reveal ballot in the current block: marked (an owner ruling), or in the old format."""
    salt = hashlib.sha256((hotkey + choice).encode("utf-8")).digest()
    line = f"ROA1|P17:{choice}"
    commit = SV.commitment(record.sha256, hotkey, salt, line)
    chain.include_commitment(hotkey, {"fields": [sha256_field(commit)]} if old else SV.ballot_info(commit))
    return SV.Reveal(hotkey, salt, line)


def close(chain: FakeChain) -> None:
    chain.advance(1101 - chain.block)  # past the window's last block, finalised


# ------------------------------------------------------------------ the marker itself


def test_the_marker_is_defined_once_and_comes_first():
    assert SV.BALLOT_MARKER == hashlib.sha256(SV.BALLOT_MARKER_TEXT.encode("ascii")).hexdigest()
    commit = h("commit")
    assert SV.ballot_fields(commit) == [sha256_field(SV.BALLOT_MARKER), sha256_field(commit)]
    assert SV.ballot_info(commit) == {"fields": SV.ballot_fields(commit)}
    assert SV.ballot_commit_from_fields((SV.BALLOT_MARKER, commit)) == commit
    not_ballots = [
        ((commit,), {}),
        ((commit, SV.BALLOT_MARKER), {}),
        ((SV.BALLOT_MARKER, commit, h("x")), {}),
        ((SV.BALLOT_MARKER,), {}),
        ((SV.BALLOT_MARKER, SV.BALLOT_MARKER), {}),
        ((SV.BALLOT_MARKER, commit), {"timelocked": 1}),
        ((SV.BALLOT_MARKER, commit), {"other": 1}),
        ((SV.BALLOT_MARKER, commit), {"failed": 1}),
    ]
    for fields, counts in not_ballots:
        assert SV.ballot_commit_from_fields(fields, **counts) is None
    with pytest.raises(SV.SealedVoteError):
        SV.ballot_fields(SV.BALLOT_MARKER)
    with pytest.raises(SV.SealedVoteError):
        SV.ballot_fields("not-a-hash")
    assert SV.is_old_format_fields((commit,)) and not SV.is_old_format_fields((SV.BALLOT_MARKER, commit))
    assert SV.OLD_BALLOT_FORMAT in SV.VOID_OLD_FORMAT and SV.OLD_BALLOT_FORMAT in SV.OLD_BALLOT_FORMAT_TEXT


# ------------------------------------------------------------------ other writes are ignored


def test_an_oath_renewal_before_the_ballot_is_ignored_and_never_voids_the_voter():
    record = make_record()
    chain = make_chain()
    chain.advance(2)  # 1002
    chain.include_commitment(HK1, one_hash("oath-renewal"))  # BEFORE the ballot: the case that voided voters
    chain.advance(1)  # 1003
    reveals = {
        HK1: vote(chain, record, HK1, "Y"),
        HK2: vote(chain, record, HK2, "Y"),
        HK3: vote(chain, record, HK3, "N"),
    }
    chain.advance(1)  # 1004
    chain.include_commitment(HK2, one_hash("oath-renewal-2"))  # after the ballot as well
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    assert [(ballot.hotkey, ballot.valid) for ballot in tally.ballots] == [(HK1, True), (HK2, True), (HK3, True)]
    assert tally.duplicates == ()
    assert (tally.result(17).yes, tally.result(17).no) == (2, 1)
    assert len(reading.commits) == 3
    assert reading.old_format == (SV.Commit(HK1, h("oath-renewal"), 1002), SV.Commit(HK2, h("oath-renewal-2"), 1004))
    assert tally.ballot_format == SV.BALLOT_FORMAT and tally.audit_dict()["ballot_format"] == SV.BALLOT_FORMAT
    assert "ballot_format" not in tally.to_dict()  # the published record hash is unchanged
    assert SV.is_aggregate_only(tally.public_dict())
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)


def test_other_writes_are_never_ballots_and_never_void_anyone():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    chain.include_commitment(HK4, one_hash("oath"))
    chain.include_commitment(HK4, {"fields": [sha256_field(h("a")), sha256_field(h("b"))]})  # two hashes, no marker
    chain.include_commitment(HK4, {"fields": [sha256_field(h("b")), sha256_field(SV.BALLOT_MARKER)]})  # marker second
    chain.include_commitment(HK4, {"fields": [timelocked_field(b"enc", 50), sha256_field(h("head"))]})  # sealed
    reveals = {HK1: vote(chain, record, HK1, "Y")}
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    assert [ballot.hotkey for ballot in tally.ballots] == [HK1]  # HK4 sent no ballot: absent, not void
    assert [entry.hotkey for entry in reading.not_ballots] == [HK4] * 4
    assert reading.old_format == (SV.Commit(HK4, h("oath"), 1003),)
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)


# ------------------------------------------------------------------ the old format is refused


def test_an_old_format_ballot_is_refused_with_the_old_format_named():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    reveals = {HK1: vote(chain, record, HK1, "Y", old=True), HK2: vote(chain, record, HK2, "Y")}
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    by = {ballot.hotkey: ballot for ballot in tally.ballots}
    assert by[HK1].void_reason == SV.VOID_OLD_FORMAT and SV.OLD_BALLOT_FORMAT in by[HK1].void_reason
    # CR2-02: the old-format record keeps the line its reveal opened (private, never counted)
    assert by[HK1].line == "ROA1|P17:Y" and not by[HK1].valid and by[HK1].choices == {}
    assert by[HK1].commit_block == 1003
    assert by[HK2].valid
    assert tally.result(17).yes == 1 and not tally.rerun
    assert SV.is_aggregate_only(tally.public_dict())
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)
    # tampering, each derived from the original tally
    forged = replace(
        tally, ballots=tuple(replace(b, head=h("forged")) if b.hotkey == HK1 else b for b in tally.ballots)
    )
    with pytest.raises(SV.SealedVoteError):
        T.audit_commit_reveal_from_chain(chain, record, forged, registered_at_round=ROLL)
    relabelled = replace(
        tally,
        ballots=tuple(
            replace(b, void_reason=SV.VOID_OLD_FORMAT, line=None) if b.hotkey == HK2 else b for b in tally.ballots
        ),
    )
    with pytest.raises(SV.SealedVoteError):
        T.audit_commit_reveal_from_chain(chain, record, relabelled, registered_at_round=ROLL)
    dropped = replace(tally, ballots=tuple(b for b in tally.ballots if b.hotkey != HK1))
    with pytest.raises(SV.SealedVoteError):
        T.audit_commit_reveal_from_chain(chain, record, dropped, registered_at_round=ROLL)


def test_an_old_format_write_that_no_reveal_opens_voids_nobody():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    vote(chain, record, HK1, "Y", old=True)  # never revealed: it could as well be an Oath write
    close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, {}, ROLL)
    assert tally.ballots == ()


def test_an_old_format_ballot_then_a_marked_one_counts_the_marked_one():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    old = vote(chain, record, HK1, "Y", old=True)
    chain.advance(1)
    new = vote(chain, record, HK1, "N")
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, {HK1: [old, new]}, ROLL)
    assert [(b.hotkey, b.valid, b.line) for b in tally.ballots] == [(HK1, True, "ROA1|P17:N")]
    assert tally.duplicates == () and len(reading.old_format) == 1
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)


def test_a_tally_not_counted_in_the_marked_format_is_refused():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    reveals = {HK1: vote(chain, record, HK1, "Y")}
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    for found in (None, SV.OLD_BALLOT_FORMAT):
        with pytest.raises(SV.OldBallotFormatError, match="unmarked-v1"):
            T.audit_commit_reveal_from_chain(chain, record, replace(tally, ballot_format=found),
                                             registered_at_round=ROLL)
    with pytest.raises(SV.OldBallotFormatError):
        T.audit_commit_reveal(
            record, list(reading.commits), replace(tally, ballot_format=SV.OLD_BALLOT_FORMAT), old_format=reading.old_format
        )
    # CR3-FIX (2): a count from a list is stamped SV.LIST_BALLOT_FORMAT and the list API still audits it;
    # a tally with no stamp at all (built by hand) is refused, and neither is ever published.
    listed = replace(tally, ballot_format=SV.LIST_BALLOT_FORMAT)
    T.audit_commit_reveal(record, list(reading.commits), listed, old_format=reading.old_format,
                          registered_at_round=ROLL)
    with pytest.raises(SV.OldBallotFormatError):
        T.audit_commit_reveal(record, list(reading.commits), replace(tally, ballot_format=None), old_format=reading.old_format)
    for unpublished in (listed, replace(tally, ballot_format=None)):
        with pytest.raises(SV.OldBallotFormatError):
            unpublished.public_dict()
    assert SV.is_aggregate_only(tally.public_dict())  # the chain path's stamp is the one that publishes


def test_the_first_marked_ballot_counts_and_a_later_one_is_a_duplicate():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    first = vote(chain, record, HK1, "Y")
    chain.advance(1)
    later = vote(chain, record, HK1, "N")
    close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, {HK1: [first, later]}, ROLL)
    assert [(b.hotkey, b.line) for b in tally.ballots] == [(HK1, "ROA1|P17:Y")]
    assert [(d.hotkey, d.commit_block) for d in tally.duplicates] == [(HK1, 1004)]
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)


# ------------------------------------------------------------------ the Council path from the chain


def test_the_council_path_reads_marked_ballots_from_the_chain():
    scope = "council-election-2026-11"
    clusters = {HK1: "cluster-a", HK2: "cluster-b", HK3: "cluster-c"}
    roll = ["cluster-a", "cluster-b", "cluster-c"]
    chain = make_chain()

    def council_vote(hotkey: str, line: str, old: bool = False) -> SV.Reveal:
        salt = hashlib.sha256((hotkey + line).encode("utf-8")).digest()
        commit = SV.commitment(scope, clusters[hotkey], salt, line)
        chain.include_commitment(hotkey, {"fields": [sha256_field(commit)]} if old else SV.ballot_info(commit))
        return SV.Reveal(clusters[hotkey], salt, line)

    chain.advance(2)
    chain.include_commitment(HK1, one_hash("oath"))  # an Oath write before the ballot
    chain.advance(1)
    reveals = {
        "cluster-a": council_vote(HK1, "candidate-1"),
        "cluster-b": council_vote(HK2, "candidate-2"),
        "cluster-c": council_vote(HK3, "candidate-1", old=True),
    }
    close(chain)
    result = T.council_count_from_chain(
        chain, scope, NET, reveals, roll=roll, first_block=1001, last_block=1100, voter_of=clusters.get
    )
    # fix pass 3 (an owner ruling): the old-format ballot of cluster-c is recorded void, as the weekly tally records it
    assert sorted((b.voter, b.void_reason) for b in result.counted.opened) == [
        ("cluster-a", None), ("cluster-b", None), ("cluster-c", SV.VOID_OLD_FORMAT)]
    assert [voter for voter, _commit in result.old_format] == ["cluster-c"]
    stored = result.counted.private_dict()
    T.council_audit_from_chain(
        chain, NET, result.counted.opened, stored, roll=roll, first_block=1001, last_block=1100, voter_of=clusters.get,
        scope=scope, registered_at_round=ROLL,
    )
    tampered = [replace(b, line="candidate-9") if b.voter == "cluster-a" else b for b in result.counted.opened]
    with pytest.raises(SV.SealedVoteError):
        T.council_audit_from_chain(
            chain, NET, tampered, stored, roll=roll, first_block=1001, last_block=1100, voter_of=clusters.get,
            scope=scope, registered_at_round=ROLL,
        )


# ------------------------------------------------------------------ the fixed end in the record (review CR-05)


def test_a_timelock_tally_keeps_the_fixed_end_in_its_audit_record():
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    chain.include_commitment(HK1, {"fields": [timelocked_field(b"enc-1", 50), sha256_field(h("head-1"))]})
    chain.include_commitment(HK2, {"fields": [timelocked_field(b"enc-2", 50), sha256_field(h("head-2"))]})
    close(chain)
    chain.advance(2)  # 1103
    snapshots = T.snapshot_ballots(chain, record)
    observations = T.observe_ballots(chain, record, snapshots)
    assert {observation.observed_until for observation in observations} == {1103}
    tally = T.count(record, observations)
    assert tally.observed_until_block == 1103 and tally.audit_dict()["observed_until_block"] == 1103
    assert "observed_until_block" not in tally.to_dict()
    with pytest.raises(ValueError, match="different end blocks"):
        T.count(record, [observations[0], replace(observations[1], observed_until=1102)])
