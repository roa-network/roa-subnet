"""Caller switch (chain-reader fix pass 3; an owner ruling).

- The voter side builds and sends commit-reveal ballots in the MARKED format only
  (ballots.commit_reveal_ballot, ballots.require_marked_ballot_info, ballots.CommitRevealCaster);
  what it sends is counted by the block reader (tally.count_commit_reveal_from_chain).
- The Council path refuses an old-format ballot by the same rule as the weekly count: that ballot
  only, recorded void with VOID_OLD_FORMAT, audited against the auditor's own reading.
- One rule: the weekly count and the Council path give the same records and duplicates for the same
  chain.
- CR2-02 (CR2 fix): an old-format record keeps the line of the reveal that opened it (private, never
  counted); both audits refuse it unless that reveal opens exactly that commitment, so a void record
  forged from an Oath write is refused (and the reader lists Oath writes apart when named).

Tamper tests start from the original result and change one thing. Run on the test server with the whole
suite (2031 passed x3 on the test server, 2026-11-15).
CR10 (an owner ruling STRICT AUDITS, test contract, L110): every audit is now given the official registered set of the
round. make_chain() registers every hotkey of ROLL and the counts here use ROLL, so ROLL is that set.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from roa.common.chain import ACTION_SET_COMMITMENT, sha256_field, timelocked_field
from roa.common.config import Settings
from roa.common.fakechain import FakeChain
from roa.governance import ballots as B
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
HK1 = "5HKalpha-test-hotkey-0001"
HK2 = "5HKbravo-test-hotkey-0002"
HK3 = "5HKcharlie-test-hotkey-0003"
HK4 = "5HKdelta-test-hotkey-0004"
ROLL = (HK1, HK2, HK3, HK4)
LINE_Y = "ROA1|P17:Y"


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def salt_of(label: str) -> bytes:
    return hashlib.sha256(("salt:" + label).encode("utf-8")).digest()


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


def close(chain: FakeChain) -> None:
    chain.advance(1101 - chain.block)  # past the window's last block, finalised


# ------------------------------------------------------------------ (1) the voter side


def test_the_voter_builds_only_the_marked_format():
    record = make_record()
    salt = salt_of("hk1")
    info, commit = B.commit_reveal_ballot(record.sha256, HK1, salt, LINE_Y, (17,))
    assert commit == SV.commitment(record.sha256, HK1, salt, LINE_Y)
    assert info == SV.ballot_info(commit) == {"fields": [sha256_field(SV.BALLOT_MARKER), sha256_field(commit)]}
    assert B.require_marked_ballot_info(info) == commit
    with pytest.raises(B.BallotError):
        B.commit_reveal_ballot(record.sha256, HK1, salt, "ROA1|P18:Y", (17,))  # not the week's proposals
    with pytest.raises(B.BallotError):
        B.commit_reveal_ballot(record.sha256, HK1, b"short", LINE_Y, (17,))  # a salt is 32 bytes


def test_every_other_shape_is_refused_before_a_send():
    info, commit = B.commit_reveal_ballot(h("scope"), HK1, salt_of("hk1"), LINE_Y, (17,))
    marker, ballot = info["fields"]
    others = [
        {"fields": [ballot]},  # the old unmarked format
        {"fields": [ballot, marker]},  # the marker second
        {"fields": [marker, ballot, sha256_field(h("x"))]},  # a third field
        {"fields": [marker, timelocked_field(b"enc", 50)]},  # a sealed field
        {"fields": [timelocked_field(b"enc", 50), ballot]},
        {"fields": (marker, ballot)},  # not the list the builder makes
        dict(info, extra=1),  # another key
        {"fields": [marker, marker]},  # the marker as the commit hash
        {"fields": [marker, {"Sha256": commit}]},  # no 0x
        [marker, ballot],
        None,
    ]
    for other in others:
        with pytest.raises(B.BallotError, match=SV.OLD_BALLOT_FORMAT):
            B.require_marked_ballot_info(other)
    assert B.require_marked_ballot_info(info) == commit  # the original still passes


def test_a_ballot_built_by_the_caster_is_counted_by_the_block_reader():
    record = make_record()
    chain = make_chain()
    chain.advance(3)  # 1003
    caster = B.CommitRevealCaster(Settings(netuid=NET), chain)
    salt = salt_of("hk1")
    prepared = caster.prepare(hotkey_ss58=HK1, scope=record.sha256, salt=salt, line=LINE_Y, proposal_numbers=(17,))
    assert prepared["ok"] and prepared["mode"] == "dry-run" and prepared["ballot_format"] == SV.BALLOT_FORMAT
    assert prepared["info"] == SV.ballot_info(prepared["commit_sha256"])
    assert salt.hex() not in repr(prepared)  # the salt never leaves the caller
    assert chain.commitment_calls == []  # a dry run sends nothing
    unregistered = caster.prepare(hotkey_ss58="5HKecho-not-registered", scope=record.sha256, salt=salt, line=LINE_Y,
                                  proposal_numbers=(17,))
    assert unregistered["ok"] is False
    chain.include_commitment(HK1, prepared["info"])
    close(chain)
    tally, reading = T.count_commit_reveal_from_chain(chain, record, {HK1: SV.Reveal(HK1, salt, LINE_Y)}, ROLL)
    assert [(b.hotkey, b.valid, b.line) for b in tally.ballots] == [(HK1, True, LINE_Y)]
    assert reading.commits == (SV.Commit(HK1, prepared["commit_sha256"], 1003),) and reading.old_format == ()
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)


def test_cast_sends_the_marked_format_and_nothing_else(monkeypatch):
    record = make_record()
    chain = make_chain()
    chain.advance(3)
    permit = SimpleNamespace(is_mainnet=False)
    signer = SimpleNamespace(ss58_address=HK2)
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
    caster = B.CommitRevealCaster(Settings(netuid=NET), chain)
    salt = salt_of("hk2")
    result = caster.cast(scope=record.sha256, salt=salt, line=LINE_Y, proposal_numbers=(17,))
    assert result["mode"] == "live" and result["sent"] is True and result["is_mainnet"] is False
    assert sent == [SV.ballot_info(result["commit_sha256"])]
    close(chain)
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, {HK2: SV.Reveal(HK2, salt, LINE_Y)}, ROLL)
    assert [(b.hotkey, b.valid) for b in tally.ballots] == [(HK2, True)]
    # a builder that returned the old format is stopped right before the send: nothing more is sent
    monkeypatch.setattr(B, "commit_reveal_ballot",
                        lambda scope, hotkey, salt, line, numbers: ({"fields": [sha256_field(h("old"))]}, h("old")))
    with pytest.raises(B.BallotError, match=SV.OLD_BALLOT_FORMAT):
        caster.cast(scope=record.sha256, salt=salt, line=LINE_Y, proposal_numbers=(17,))
    assert len(sent) == 1


# ------------------------------------------------------------------ (2)/(5) the Council path


def test_open_ballots_counted_follows_the_weekly_old_format_rule():
    scope = "scope"

    def ballot(voter: str, label: str, block: int, line: str):
        salt = salt_of(voter + label)
        return SV.Commit(voter, SV.commitment(scope, voter, salt, line), block), SV.Reveal(voter, salt, line)

    marked_1, reveal_1 = ballot("v1", "m", 150, "a")
    old_2, reveal_2 = ballot("v2", "o", 150, "b")  # old format, revealed, no marked ballot
    old_3, reveal_3_old = ballot("v3", "o", 140, "c")
    marked_3, reveal_3 = ballot("v3", "m", 160, "c2")  # old then marked: the marked one counts
    oath_4 = SV.Commit("v4", h("oath"), 120)  # an Oath write: opened by no reveal
    window = dict(roll=["v1", "v2", "v3", "v4"], first_block=100, last_block=200)
    reveals = {"v1": reveal_1, "v2": reveal_2, "v3": [reveal_3_old, reveal_3]}
    olds = [old_2, old_3, oath_4]
    plain = SV.open_ballots_counted(scope, [marked_1, marked_3], reveals, **window)
    assert plain.opened == tuple(SV.open_ballots(scope, [marked_1, marked_3], reveals, **window))  # unchanged
    counted = SV.open_ballots_counted(scope, [marked_1, marked_3], reveals, old_format=olds, **window)
    assert [(b.voter, b.void_reason) for b in counted.opened] == [("v1", None), ("v2", SV.VOID_OLD_FORMAT), ("v3", None)]
    assert [b for b in counted.opened if b.voter != "v2"] == list(plain.opened)  # the others are untouched
    refused = [b for b in counted.opened if b.voter == "v2"][0]
    assert refused.line == "b" and refused.salt == reveal_2.salt.hex() and refused.commit_sha256 == old_2.commit_sha256
    assert not refused.valid  # CR2-02: the reveal's line is kept in the private record, never counted
    # CR10b (an owner ruling): audit_opened requires the official set; every voter of the roll is registered here.
    SV.audit_opened([marked_1, marked_3], counted.opened, first_block=100, last_block=200, old_format=olds,
                    roll=window["roll"], scope=scope, registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError, match="scope"):  # CR2-02: without the scope the reveal cannot be checked
        SV.audit_opened([marked_1, marked_3], counted.opened, first_block=100, last_block=200, old_format=olds,
                        roll=window["roll"])
    forged = [replace(b, salt=reveal_1.salt.hex()) if b.voter == "v2" else b for b in counted.opened]
    with pytest.raises(SV.SealedVoteError, match="does not open"):
        SV.audit_opened([marked_1, marked_3], forged, first_block=100, last_block=200, old_format=olds,
                        roll=window["roll"], scope=scope, registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError):  # without the reader's old-format list the record does not pass
        SV.audit_opened([marked_1, marked_3], counted.opened, first_block=100, last_block=200)
    late = SV.open_ballots_counted(scope, [marked_1, marked_3], reveals, old_format=[replace(old_2, block=250)], **window)
    assert [b.voter for b in late.opened] == ["v1", "v3"]  # outside the window: never an old-format record
    assert T._old_format_opened(scope, 100, 200, {"v1", "v3"}, olds, reveals) == SV.old_format_opened(
        scope, 100, 200, {"v1", "v3"}, olds, reveals)  # one function for both paths


def test_the_council_path_refuses_an_old_format_ballot_by_the_weekly_rule():
    scope = "council-election-2026-11"
    clusters = {HK1: "cluster-a", HK2: "cluster-b", HK3: "cluster-c", HK4: "cluster-d"}
    roll = ["cluster-a", "cluster-b", "cluster-c"]  # cluster-d is not on the roll
    chain = make_chain()

    def council_vote(hotkey: str, line: str, old: bool = False) -> SV.Reveal:
        salt = salt_of(hotkey + line)
        commit = SV.commitment(scope, clusters[hotkey], salt, line)
        chain.include_commitment(hotkey, {"fields": [sha256_field(commit)]} if old else SV.ballot_info(commit))
        return SV.Reveal(clusters[hotkey], salt, line)

    chain.advance(3)  # 1003
    reveals = {
        "cluster-a": council_vote(HK1, "candidate-1"),
        "cluster-b": council_vote(HK2, "candidate-2"),
        "cluster-c": council_vote(HK3, "candidate-1", old=True),
        "cluster-d": council_vote(HK4, "candidate-2", old=True),
    }
    close(chain)
    window = dict(roll=roll, first_block=1001, last_block=1100, voter_of=clusters.get)
    result = T.council_count_from_chain(chain, scope, NET, reveals, **window)
    by = {b.voter: b for b in result.counted.opened}
    assert sorted(by) == ["cluster-a", "cluster-b", "cluster-c"]  # cluster-d: not a voter's ballot, ignored
    assert by["cluster-a"].valid and by["cluster-b"].valid  # one old-format ballot never stops the others
    old = by["cluster-c"]
    assert old.void_reason == SV.VOID_OLD_FORMAT and old.line == "candidate-1" and old.block == 1003
    assert old.salt == reveals["cluster-c"].salt.hex()
    assert [voter for voter, _commit in result.old_format] == ["cluster-c", "cluster-d"]
    original = result.counted
    stored = original.private_dict()
    assert stored["void_counts"] == {SV.VOID_OLD_FORMAT: 1} and original.public_counts() == {}
    T.council_audit_from_chain(chain, NET, original.opened, stored, scope=scope, registered_at_round=ROLL, **window)

    def rebuilt(opened) -> dict:  # a record made to match the tampered ballots: only the old-format check can fail
        return {"ballots_root": SV.ballots_root(opened), "void_counts": SV.void_counts(opened)}

    def tamper(voter: str, **changes) -> list:
        return [replace(b, **changes) if b.voter == voter else b for b in original.opened]

    commit_d = dict(result.old_format)["cluster-d"]
    cases = [
        tamper("cluster-a", void_reason=SV.VOID_OLD_FORMAT, line=None),  # a marked ballot relabelled old
        tamper("cluster-c", commit_sha256=h("forged")),  # not the voter's old-format commitment
        tamper("cluster-c", line=None),  # CR2-02: an old-format record without the reveal's line
        tamper("cluster-c", line="candidate-2"),  # CR2-02: a line the voter's reveal does not open
        tamper("cluster-c", salt=reveals["cluster-a"].salt.hex()),  # CR2-02: a salt that does not open it
        tamper("cluster-c", void_reason=SV.VOID_NOT_REVEALED),  # the old commitment under another reason
        list(original.opened) + [SV.OpenedBallot("cluster-d", commit_d.commit_sha256, commit_d.block, None,
                                                 SV.VOID_OLD_FORMAT)],  # not on the roll
    ]
    for opened in cases:
        with pytest.raises(SV.SealedVoteError):
            T.council_audit_from_chain(chain, NET, opened, rebuilt(opened), scope=scope, registered_at_round=ROLL,
                                       **window)
    dropped = [b for b in original.opened if b.voter != "cluster-c"]
    with pytest.raises(SV.SealedVoteError):  # the stored record still names the void ballot
        T.council_audit_from_chain(chain, NET, dropped, stored, scope=scope, registered_at_round=ROLL, **window)


# ------------------------------------------------------------------ one rule (an owner ruling)


def test_one_rule_for_the_weekly_count_and_the_council_path():
    record = make_record()
    chain = make_chain()

    def vote(hotkey: str, choice: str, old: bool = False) -> SV.Reveal:
        salt = salt_of(hotkey + choice)
        line = f"ROA1|P17:{choice}"
        commit = SV.commitment(record.sha256, hotkey, salt, line)
        chain.include_commitment(hotkey, {"fields": [sha256_field(commit)]} if old else SV.ballot_info(commit))
        return SV.Reveal(hotkey, salt, line)

    chain.advance(2)  # 1002
    chain.include_commitment(HK4, one_hash("oath"))  # an Oath write and no ballot
    chain.advance(1)  # 1003
    first_1 = vote(HK1, "Y")
    old_2 = vote(HK2, "N", old=True)
    first_3 = vote(HK3, "Y")
    chain.advance(1)  # 1004
    later_3 = vote(HK3, "N")
    close(chain)
    reveals = {HK1: first_1, HK2: old_2, HK3: [first_3, later_3]}
    tally, _reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    council = T.council_count_from_chain(chain, record.sha256, NET, reveals, roll=list(ROLL), first_block=1001,
                                         last_block=1100)
    weekly = [(b.hotkey, b.void_reason, b.commit_block) for b in tally.ballots]
    assert weekly == [(HK1, None, 1003), (HK2, SV.VOID_OLD_FORMAT, 1003), (HK3, None, 1003)]
    assert [(b.voter, b.void_reason, b.block) for b in council.counted.opened] == weekly
    assert [(d.hotkey, d.commit_block, d.commit_sha256) for d in tally.duplicates] == [
        (c.voter, c.block, c.commit_sha256) for c in council.counted.duplicates]
    assert len(tally.duplicates) == 1
    public = tally.public_dict()
    assert public["void_counts"] == SV.void_counts(council.counted.opened) == {SV.VOID_OLD_FORMAT: 1}
    assert public["duplicates_ignored"] == council.counted.public_counts()["duplicates_ignored"] == 1
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)
    T.council_audit_from_chain(chain, NET, council.counted.opened, council.counted.private_dict(), roll=list(ROLL),
                               first_block=1001, last_block=1100, scope=record.sha256, registered_at_round=ROLL)
    assert [b.line for b in tally.ballots if b.hotkey == HK2] == [old_2.line]  # CR2-02, both paths
    assert [b.line for b in council.counted.opened if b.voter == HK2] == [old_2.line]


# ------------------------------------------------------------------ CR2-02: a void forged from an Oath write


def test_a_void_record_forged_from_an_oath_write_is_refused_by_both_audits():
    """CR2-02: an Oath write (one hash, opened by no reveal) can never be recorded as an old-format
    ballot: the weekly audit and the Council audit refuse it, with or without the Oath hashes named.
    The forged records are derived from the honest result (L102)."""
    record = make_record()
    chain = make_chain()
    chain.advance(2)  # 1002
    chain.include_commitment(HK4, one_hash("oath"))  # HK4 swears and does not vote
    chain.advance(1)  # 1003
    salt = salt_of(HK1 + "Y")
    chain.include_commitment(HK1, SV.ballot_info(SV.commitment(record.sha256, HK1, salt, LINE_Y)))
    close(chain)
    reveals = {HK1: SV.Reveal(HK1, salt, LINE_Y)}
    tally, reading = T.count_commit_reveal_from_chain(chain, record, reveals, ROLL)
    assert [b.hotkey for b in tally.ballots] == [HK1]  # the Oath write is never a ballot
    assert reading.old_format == (SV.Commit(HK4, h("oath"), 1002),)
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=ROLL)
    named = T.read_window_commits(chain, record, oath_hashes=[h("oath")])
    assert named.old_format == () and named.oath_writes == (SV.Commit(HK4, h("oath"), 1002),)
    fake_salt = salt_of("forged").hex()
    honest = tally.ballots[0]
    for line in (None, LINE_Y):
        void = replace(honest, hotkey=HK4, commit_block=1002, head=h("oath"), line=line, valid=False,
                       void_reason=SV.VOID_OLD_FORMAT, advisory=False, choices={}, salt=fake_salt)
        # CR10: a consistent forgery also puts HK4 (registered at the round) in the recorded set, so the refusal
        # tested is the old-format one, not the registered-set comparison.
        forged = replace(tally, ballots=tally.ballots + (void,),
                         registered_voters=tuple(sorted(tally.registered_voters + (HK4,))))
        with pytest.raises(SV.SealedVoteError, match="does not open"):
            T.audit_commit_reveal_from_chain(chain, record, forged, registered_at_round=ROLL)
        with pytest.raises(SV.SealedVoteError, match="not an old-format commitment"):
            T.audit_commit_reveal_from_chain(chain, record, forged, oath_hashes=[h("oath")], registered_at_round=ROLL)
    # the Council path
    window = dict(roll=list(ROLL), first_block=1001, last_block=1100)
    council = T.council_count_from_chain(chain, record.sha256, NET, reveals, **window)
    assert [b.voter for b in council.counted.opened] == [HK1]
    T.council_audit_from_chain(chain, NET, council.counted.opened, council.counted.private_dict(),
                               scope=record.sha256, registered_at_round=ROLL, **window)
    for line in (None, LINE_Y):
        opened = list(council.counted.opened) + [
            SV.OpenedBallot(HK4, h("oath"), 1002, line, SV.VOID_OLD_FORMAT, salt=fake_salt)]
        stored = {"ballots_root": SV.ballots_root(opened), "void_counts": SV.void_counts(opened)}
        with pytest.raises(SV.SealedVoteError, match="does not open"):
            T.council_audit_from_chain(chain, NET, opened, stored, scope=record.sha256, registered_at_round=ROLL,
                                       **window)
        with pytest.raises(SV.SealedVoteError, match="scope"):
            T.council_audit_from_chain(chain, NET, opened, stored, registered_at_round=ROLL, **window)
        with pytest.raises(SV.SealedVoteError, match="not an old-format commitment"):
            T.council_audit_from_chain(chain, NET, opened, stored, scope=record.sha256, oath_hashes=[h("oath")],
                                       registered_at_round=ROLL, **window)
