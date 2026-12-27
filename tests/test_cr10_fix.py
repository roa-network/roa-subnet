"""CR10 fix tests (2026-11-16): owner decision an owner ruling STRICT AUDITS - "every vote-count audit (weekly + Council)
must be given the official registered-voter set of the round (registered_at_round) or it refuses".

Binding owner decisions (unchanged by CR10): commit-reveal stays ON; the first marked ballot counts (an owner ruling);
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
import test_cr7_fix as C7
import test_cr9_fix as C9
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
WINDOW = dict(first_block=1001, last_block=1100)


# ------------------------------------------------------------------ (1) every audit refuses without the set


def test_the_weekly_audit_without_reveals_refuses_without_the_official_set():
    record, chain, _reveals, tally, reading = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.audit_commit_reveal_from_chain(chain, record, tally)
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.audit_commit_reveal(record, list(reading.commits), tally, old_format=reading.old_format)
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=BM.ROLL)
    T.audit_commit_reveal(record, list(reading.commits), tally, old_format=reading.old_format,
                          registered_at_round=BM.ROLL)


def test_the_council_audit_refuses_without_the_official_set_before_any_read():
    untouched = object()  # any read of it would raise AttributeError, never SealedVoteError
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.council_audit_from_chain(untouched, NET, [], {}, roll=["a"], scope="s", **WINDOW)
    chain, _reveals, counted = C9._council_counted(1500)
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        T.council_audit_from_chain(chain, NET, counted.opened, counted.private_dict(), roll=C3.CLUSTERS,
                                   voter_of=C3.VOTER_OF.get, scope=C3.SCOPE, **WINDOW)
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        SV.audit_council_record([], counted.opened, counted.private_dict(), roll=C3.CLUSTERS, scope=C3.SCOPE,
                                **WINDOW)
    C9._council_direct(chain, counted, counted.private_dict())  # the official set (BM.ROLL): passes


# ------------------------------------------------------------------ (2) an empty set and the explicit flag


def test_a_round_with_no_registered_voter_is_audited_only_with_the_explicit_flag():
    record, chain, reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500, registered=())
    assert {b.hotkey: b.void_reason for b in tally.ballots} == {BM.HK1: T.VOID_NOT_REGISTERED}
    assert tally.registered_voters == ()
    with pytest.raises(SV.SealedVoteError, match="registered_at_round is empty"):
        T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=())
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=(), no_registered_voters=True)
    T.audit_commit_reveal_from_chain(chain, record, tally, reveals=reveals, reveal_deadline_block=1500,
                                     registered_at_round=[], no_registered_voters=True)


def test_the_flag_with_voters_or_a_counted_vote_is_refused():
    record, chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="only for a round with no registered voter"):
        T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=BM.ROLL, no_registered_voters=True)
    with pytest.raises(SV.SealedVoteError):  # HK1's vote is counted: the flag never lets it pass
        T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=(), no_registered_voters=True)
    chain2, _reveals2, counted = C9._council_counted(1500)
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        C9._council_direct(chain2, counted, counted.private_dict(), registered_at_round=(), no_registered_voters=True)


@pytest.mark.parametrize("flag", ["True", 1, 0, None])
def test_no_registered_voters_must_be_exactly_true_or_false(flag):
    record, chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    with pytest.raises(SV.SealedVoteError, match="no_registered_voters is exactly True or False"):
        T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=BM.ROLL, no_registered_voters=flag)
    chain2, _reveals2, counted = C9._council_counted(1500)
    with pytest.raises(SV.SealedVoteError, match="no_registered_voters is exactly True or False"):
        C9._council_direct(chain2, counted, counted.private_dict(), no_registered_voters=flag)


# ------------------------------------------------------------------ (3) every counted voter is in the set


def test_a_counted_voter_outside_the_set_is_refused_even_with_no_recorded_set():
    record, chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    no_set = replace(tally, registered_voters=None)  # a tally counted before CR7: only the auditor's set checks it
    not_hk1 = [key for key in BM.ROLL if key != BM.HK1]
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        T.audit_commit_reveal_from_chain(chain, record, no_set, registered_at_round=not_hk1)
    T.audit_commit_reveal_from_chain(chain, record, no_set, registered_at_round=BM.ROLL)


def test_one_address_given_as_a_string_is_one_voter():
    record, chain, _reveals, tally, _r = C7._week((BM.HK1, "Y", 1200), deadline=1500)
    T.audit_commit_reveal_from_chain(chain, record, tally, registered_at_round=BM.HK1)


def test_a_council_vote_of_a_cluster_off_the_set_is_refused():
    chain, _reveals, counted = C9._council_counted(1500)
    without_hk1 = [key for key in BM.ROLL if key != BM.HK1]  # cluster-a's voting key not registered
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        C9._council_direct(chain, counted, counted.private_dict(), registered_at_round=without_hk1)


def test_a_council_ballot_signed_by_an_unregistered_key_is_refused_even_when_its_cluster_has_another():
    both = {BM.HK1: "cluster-a", BM.HK4: "cluster-a", BM.HK2: "cluster-b", BM.HK3: "cluster-c"}
    chain = BM.make_chain()
    chain.advance(2)
    vote = replace(C3.council_vote(chain, BM.HK1, "cluster-a", C3.line("c1")), received_block=1200)
    BM.close(chain)
    reveals = {"cluster-a": vote}
    counted = T.council_count_from_chain(chain, C3.SCOPE, NET, reveals, roll=C3.CLUSTERS, voter_of=both.get,
                                         reveal_deadline_block=1500, **WINDOW).counted
    assert [b.voter for b in counted.opened if b.void_reason is None] == ["cluster-a"]
    audit = dict(roll=C3.CLUSTERS, voter_of=both.get, scope=C3.SCOPE, reveals=reveals, reveal_deadline_block=1500)
    T.council_audit_from_chain(chain, NET, counted.opened, counted.private_dict(), registered_at_round=BM.ROLL,
                               **audit, **WINDOW)
    signer_off = [BM.HK2, BM.HK3, BM.HK4]  # cluster-a is in the mapped set through HK4, but HK1 signed
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        T.council_audit_from_chain(chain, NET, counted.opened, counted.private_dict(), registered_at_round=signer_off,
                                   **audit, **WINDOW)


def test_the_helper_refuses_bytes_and_empty_entries():
    with pytest.raises(SV.SealedVoteError, match="not bytes"):
        SV.official_registered_set(b"5HK")
    with pytest.raises(SV.SealedVoteError, match="non-empty text"):
        SV.official_registered_set(["5HK", ""])
    assert SV.official_registered_set("5HK") == frozenset({"5HK"})


# ------------------------------------------------------------------ CR10b (an owner ruling): the partial audit helpers too


def _partial_case():
    """One registered voter v1 whose marked ballot is revealed and counted (list API, no chain)."""
    salt = bytes([7]) * 32
    commit = SV.Commit("v1", SV.commitment("s", "v1", salt, "a"), 150)
    window = dict(roll=["v1"], first_block=100, last_block=200)
    result = SV.open_ballots_counted("s", [commit], {"v1": SV.Reveal("v1", salt, "a")}, **window)
    assert [b.voter for b in result.opened if b.void_reason is None] == ["v1"]
    return [commit], window, result


def test_audit_opened_refuses_without_the_official_set():
    commits, window, result = _partial_case()
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        SV.audit_opened(commits, result.opened, scope="s", **window)
    with pytest.raises(SV.SealedVoteError, match="registered_at_round is empty"):
        SV.audit_opened(commits, result.opened, scope="s", registered_at_round=(), **window)
    SV.audit_opened(commits, result.opened, scope="s", registered_at_round=["v1"], **window)


def test_audit_duplicates_refuses_without_the_official_set():
    commits, window, result = _partial_case()
    with pytest.raises(SV.SealedVoteError, match="own registered_at_round"):
        SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="s", **window)
    with pytest.raises(SV.SealedVoteError, match="registered_at_round is empty"):
        SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="s", registered_at_round=[],
                            **window)
    SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="s", registered_at_round=["v1"],
                        **window)


def test_the_partial_helpers_refuse_a_counted_voter_outside_the_set():
    commits, window, result = _partial_case()
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        SV.audit_opened(commits, result.opened, scope="s", registered_at_round=["v2"], **window)
    with pytest.raises(SV.SealedVoteError, match="never counted"):
        SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="s", registered_at_round=["v2"],
                            **window)


def test_the_partial_helpers_take_the_flag_only_as_in_6760():
    commits, window, result = _partial_case()
    for flag in ("True", 1, None):
        with pytest.raises(SV.SealedVoteError, match="no_registered_voters is exactly True or False"):
            SV.audit_opened(commits, result.opened, scope="s", registered_at_round=["v1"], no_registered_voters=flag,
                            **window)
    with pytest.raises(SV.SealedVoteError, match="only for a round with no registered voter"):
        SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="s", registered_at_round=["v1"],
                            no_registered_voters=True, **window)
    with pytest.raises(SV.SealedVoteError, match="never counted"):  # the flag never lets a counted vote pass
        SV.audit_opened(commits, result.opened, scope="s", registered_at_round=(), no_registered_voters=True,
                        **window)
    nobody = [replace(b, line=None, salt=None, void_reason=SV.VOID_NOT_REVEALED) for b in result.opened]
    SV.audit_opened(commits, nobody, scope="s", registered_at_round=(), no_registered_voters=True, **window)
