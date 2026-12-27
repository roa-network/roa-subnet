"""an owner ruling: when a voter sends two ballots, the FIRST one counts.

Rule under test (roa.governance.sealed_vote.counted_commits, used by tally.count_commit_reveal,
tally.audit_commit_reveal and sealed_vote.open_ballots):

- the first commitment inside the window counts for each voter;
- every later commitment inside the window is ignored and recorded as a duplicate
  (Tally.duplicates, private; public_dict carries only their number);
- same block: the ballot at the EARLIER extrinsic index counts (an owner ruling option A, CR2 fix); with no
  index on either (a list built by hand) the lower commit hash (order-free and deterministic);
- outside the window nothing changed: with no commitment inside it, the last one outside
  it is kept and is void; commitments outside the window are never duplicates;
- the same commitment read twice is one commitment;
- an identical ballot re-sent in a later block is a duplicate (an owner ruling); sent twice in the same
  block it is one commitment, not a duplicate (fx15).

Fix pass 5 (round-5 audits R5-06, R5-07, R5-08; tests fx1-fx6): the served vote file checks
duplicates_ignored whenever it is present (roa.api.views.ballots_view), the tally's hash is
checked end to end with and without the field, and the Council path records, publishes and
audits its duplicates by the same roll rule as the weekly path (sealed_vote.roll_duplicates,
open_ballots_counted, audit_duplicates). Not shown here (R5-05): that the chain reader returns
every commitment inside the window - LOCAL-CHAIN PROOF REQUIRED.

Fix pass 6 (round-6 audits; tests fx7-fx11): an open vote never shows duplicates_ignored (held back
and counted in fields_withheld); a file in the older private form that carries duplicates_ignored
fails its tally check (its hash cannot cover the number); "duplicates" is a private name; the
Council audit checks that every opened ballot is the commitment that counted (audit_opened, now
part of audit_duplicates) and runs from the stored private record (duplicates_from_records,
audit_council_record).

Fix pass 7 (owner decision an owner ruling; tests fx12-fx14): an identical ballot re-sent in a later block
(the same commit hash) is a duplicate on both paths, counted in duplicates_ignored and never a
second vote; the rule is deterministic in every input order (a copy read twice is one commitment);
the last block of the window still makes a copy a duplicate, the block after it does not.

Fix pass 8 (round-7 audits R7-03/R7-06; test fx15): an identical ballot sent twice in the SAME
block is one commitment (the extrinsic index is not part of a Commit's equality, an owner ruling), so it counts once, is not a
duplicate and adds nothing to duplicates_ignored, on both paths; a copy in a later block is still
a duplicate.

Tamper tests derive the changed value from the original (L102).
Run record: fix pass 7 (fx1-fx14, 30 tests here) passed with the whole suite, 1936 passed in three
runs (the operator, 2026-11-15, with the escrow fix-7 bundle: forge 90/90, runtime 11,363 bytes,
Slither 24 informational and 0 high or medium, parity 66). Fix pass 8 (text and tests only; fx15
added, 31 tests here) and the CR2 fix below ran with the whole suite: 2031 passed in three runs (the
operator, the test server, 2026-11-15). CR3-FIX (2): the published tallies here go through _published() (the
marked format stamp that only the chain path gives in production).

CR2 fix (an owner ruling option A, 2026-11-15; run by the operator on the test server): in one block the ballot at
the EARLIER extrinsic index counts, whatever the hashes (fb4 flipped; was the lower commit hash);
identical ballots in one block still count once (an owner ruling, fx15 unchanged); with no index on either the
lower commit hash is the fallback; a block where only some commitments carry an index is refused.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from roa.api import views as V
from roa.api.store import BadPublication
from roa.common.canonical import hash_canonical
from roa.common.testing import throwaway_keypair
from roa.governance import sealed_vote as SV
from roa.governance.tally import (
    DUPLICATE_LATER_BALLOT,
    VOID_OUTSIDE_WINDOW,
    DuplicateBallot,
    audit_commit_reveal,
    count_commit_reveal,
)


def _world():
    # imported here, as in the CG5 / CG6 tests, so pytest does not collect those tests twice
    from test_governance_tally import Week, _cr_commits, _registered

    return Week, _cr_commits, _registered


def _ballot(tally, hotkey):
    return [ballot for ballot in tally.ballots if ballot.hotkey == hotkey][0]


def _ballot_for(week, index, choice, block, salt_byte):
    """One more commitment (and its reveal) for citizen 'index' at 'block'."""
    voter = week.keys[index].ss58_address
    salt = bytes([salt_byte]) * 32
    line = f"ROA1|P17:{choice}"
    commit = SV.Commit(voter, SV.commitment(week.record.sha256, voter, salt, line), block)
    return commit, SV.Reveal(voter, salt, line)


def _double(week, choices="YYYYYYNN--"):
    """Citizen 0 votes yes, then commits a later no inside the window. Both reveals are sent."""
    _, _cr_commits, _ = _world()
    commits, reveals = _cr_commits(week, choices)
    voter = week.keys[0].ss58_address
    first = [commit for commit in commits if commit.voter == voter][0]
    later, later_reveal = _ballot_for(week, 0, "N", first.block + 5, 77)
    assert week.record.window_first_block <= later.block <= week.record.window_last_block
    reveals[voter] = [reveals[voter], later_reveal]
    return commits + [later], reveals, voter, first, later, later_reveal


# ---------------------------------------------------------------- the rule ----


def test_fb1_the_first_ballot_inside_the_window_counts_and_the_later_is_a_duplicate():
    Week, _, _registered = _world()
    week = Week()
    commits, reveals, voter, first, later, _ = _double(week)
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    ballot = _ballot(tally, voter)
    assert ballot.valid and ballot.line == "ROA1|P17:Y"
    assert (ballot.commit_block, ballot.head) == (first.block, first.commit_sha256)
    result = tally.result(17)
    assert (result.yes, result.no) == (6, 2)  # the later "no" is not counted
    assert len(tally.ballots) == 8  # one ballot per voter: a duplicate is not a ballot
    assert tally.duplicates == (
        DuplicateBallot(voter, later.block, later.commit_sha256, first.block, first.commit_sha256),
    )
    assert tally.duplicates[0].reason == DUPLICATE_LATER_BALLOT == SV.DUPLICATE_LATER_BALLOT
    assert tally.to_dict()["duplicates"] == [duplicate.to_dict() for duplicate in tally.duplicates]
    public = _published(tally).public_dict()
    assert public["duplicates_ignored"] == 1 and SV.is_aggregate_only(public)
    assert voter not in str(public) and later.commit_sha256 not in str(public)
    # the order of the candidate reveals does not matter either
    reveals[voter] = list(reversed(reveals[voter]))
    assert count_commit_reveal(week.record, commits, reveals, _registered(week)) == tally


def test_fb2_a_later_ballot_cannot_change_the_vote_even_with_only_its_reveal():
    Week, _, _registered = _world()
    week = Week()
    commits, reveals, voter, first, later, later_reveal = _double(week)
    reveals[voter] = later_reveal  # only the later ballot is revealed
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    ballot = _ballot(tally, voter)
    assert not ballot.valid and ballot.void_reason == SV.VOID_REVEAL_MISMATCH
    assert ballot.head == first.commit_sha256
    result = tally.result(17)
    assert (result.yes, result.no) == (5, 2)  # neither the first yes nor the later no counts
    assert [duplicate.commit_sha256 for duplicate in tally.duplicates] == [later.commit_sha256]
    assert not tally.rerun and tally.ballots_not_opened == 0  # the sender's own doing


def test_fb3_the_count_does_not_depend_on_the_order_of_the_commitments():
    Week, _, _registered = _world()
    week = Week()
    commits, reveals, *_ = _double(week)
    forward = count_commit_reveal(week.record, commits, reveals, _registered(week))
    backward = count_commit_reveal(week.record, list(reversed(commits)), reveals, _registered(week))
    assert forward == backward and forward.sha256 == backward.sha256


def test_fb4_same_block_the_earlier_extrinsic_index_counts():
    """an owner ruling option A (CR2 fix; was: the lower commit hash counts): in one block the ballot at the
    EARLIER extrinsic index counts, whatever the hashes, in every input order, and the audit agrees.
    With no index on either (a list built by hand) the lower commit hash is the fallback."""
    Week, _, _registered = _world()
    week = Week()
    voter = week.keys[0].ss58_address
    block = week.record.window_first_block + 5
    first_block, last_block = week.record.window_first_block, week.record.window_last_block
    yes, yes_reveal = _ballot_for(week, 0, "Y", block, 11)
    no, no_reveal = _ballot_for(week, 0, "N", block, 22)
    line_of = {yes.commit_sha256: yes_reveal.line, no.commit_sha256: no_reveal.line}
    reveals = {voter: [yes_reveal, no_reveal]}
    for earlier, later in ((yes, no), (no, yes)):  # each hash once at the earlier index
        first, second = replace(earlier, extrinsic_index=2), replace(later, extrinsic_index=3)
        for order in ([first, second], [second, first]):
            tally = count_commit_reveal(week.record, order, reveals, _registered(week))
            ballot = _ballot(tally, voter)
            assert ballot.valid and ballot.head == earlier.commit_sha256
            assert ballot.line == line_of[earlier.commit_sha256]
            assert [duplicate.commit_sha256 for duplicate in tally.duplicates] == [later.commit_sha256]
            assert tally.duplicates[0].commit_block == tally.duplicates[0].counted_block == block
            audit_commit_reveal(week.record, order, tally, registered_at_round=_registered(week))
        kept = SV.counted_commits([second, first], first_block, last_block)
        assert kept.inside == {voter: earlier} and kept.inside[voter].extrinsic_index == 2
        assert kept.duplicates == (later,) and kept.outside == {}
    # the fallback: no index on either -> the lower commit hash, in every order
    low, high = sorted([yes, no], key=lambda commit: commit.commit_sha256)
    for order in ([yes, no], [no, yes]):
        tally = count_commit_reveal(week.record, order, reveals, _registered(week))
        assert _ballot(tally, voter).head == low.commit_sha256
    kept = SV.counted_commits([no, yes], first_block, last_block)
    assert kept.inside == {voter: low} and kept.duplicates == (high,) and kept.outside == {}


def test_fb5_outside_the_window_nothing_changed():
    Week, _, _registered = _world()
    week = Week()
    voter = week.keys[0].ss58_address
    first_block, last_block = week.record.window_first_block, week.record.window_last_block
    early, early_reveal = _ballot_for(week, 0, "N", first_block - 1, 31)
    inside, inside_reveal = _ballot_for(week, 0, "Y", first_block + 5, 32)
    late, late_reveal = _ballot_for(week, 0, "N", last_block + 1, 33)
    all_reveals = {voter: [early_reveal, inside_reveal, late_reveal]}
    tally = count_commit_reveal(week.record, [early, inside, late], all_reveals, _registered(week))
    ballot = _ballot(tally, voter)
    assert ballot.valid and ballot.head == inside.commit_sha256 and ballot.line == "ROA1|P17:Y"
    assert tally.duplicates == () and "duplicates" not in tally.to_dict()  # outside: never a duplicate
    # no commitment inside the window: the last one outside it is kept and is void, as before
    later_late, later_late_reveal = _ballot_for(week, 0, "Y", late.block + 1, 34)
    tally = count_commit_reveal(
        week.record, [late, later_late, early], {voter: [late_reveal, later_late_reveal, early_reveal]},
        _registered(week))
    ballot = _ballot(tally, voter)
    assert ballot.void_reason == VOID_OUTSIDE_WINDOW and ballot.head == later_late.commit_sha256
    assert tally.duplicates == () and "duplicates_ignored" not in _published(tally).public_dict()  # absent when 0: old hash kept


def test_fb6_the_same_commitment_read_twice_is_one_but_sent_again_later_is_a_duplicate():
    Week, _cr_commits, _registered = _world()
    week = Week()
    commits, reveals = _cr_commits(week, "YN--------")
    once = count_commit_reveal(week.record, commits, reveals, _registered(week))
    twice = count_commit_reveal(week.record, commits + commits[:1], reveals, _registered(week))
    assert twice == once and twice.sha256 == once.sha256 and twice.duplicates == ()
    again = replace(commits[0], block=commits[0].block + 1)  # the same hash, sent again a block later
    tally = count_commit_reveal(week.record, commits + [again], reveals, _registered(week))
    assert [(d.commit_block, d.commit_sha256) for d in tally.duplicates] == [(again.block, again.commit_sha256)]
    assert _ballot(tally, again.voter).commit_block == commits[0].block


def test_fb7_a_key_off_the_roll_is_not_listed_as_a_duplicate():
    Week, _cr_commits, _registered = _world()
    week = Week()
    commits, reveals = _cr_commits(week, "YN--------")
    outsider = throwaway_keypair().ss58_address
    block = week.record.window_first_block + 5
    extra = [SV.Commit(outsider, SV.commitment(week.record.sha256, outsider, bytes([n]) * 32, "ROA1|P17:Y"), block + n)
             for n in (41, 42)]
    tally = count_commit_reveal(week.record, commits + extra, reveals, _registered(week))
    assert tally.duplicates == () and outsider not in [ballot.hotkey for ballot in tally.ballots]
    audit_commit_reveal(week.record, commits + extra, tally, registered_at_round=_registered(week))


def test_fb8_a_tally_with_no_double_ballot_keeps_its_record():
    Week, _cr_commits, _registered = _world()
    week = Week()
    commits, reveals = _cr_commits(week, "YYNA------")
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    assert tally.duplicates == () and "duplicates" not in tally.to_dict()
    assert "duplicates_ignored" not in _published(tally).public_dict()  # absent when 0: the record and its hash are as before


# ---------------------------------------------------------------- the audit ----


def test_fb9_the_audit_checks_the_first_ballot_rule_and_the_duplicates():
    Week, _, _registered = _world()
    week = Week()
    chain, reveals, voter, first, later, later_reveal = _double(week, "YYNA------")
    tally = count_commit_reveal(week.record, chain, reveals, _registered(week))
    audit_commit_reveal(week.record, chain, tally, registered_at_round=_registered(week))  # the honest record passes
    with pytest.raises(SV.SealedVoteError, match="duplicates"):
        audit_commit_reveal(week.record, chain, replace(tally, duplicates=()),
                            registered_at_round=_registered(week))  # a duplicate hidden
    duplicate = tally.duplicates[0]
    moved = (replace(duplicate, commit_block=duplicate.commit_block + 1),)
    with pytest.raises(SV.SealedVoteError, match="duplicates"):
        audit_commit_reveal(week.record, chain, replace(tally, duplicates=moved), registered_at_round=_registered(week))
    with pytest.raises(SV.SealedVoteError, match="duplicates"):
        audit_commit_reveal(week.record, [c for c in chain if c != later], tally,
                            registered_at_round=_registered(week))  # chain without the later one
    # a record kept under the old rule (the later ballot counted) does not pass
    swapped = tuple(
        replace(ballot, head=duplicate.commit_sha256, commit_block=duplicate.commit_block,
                line=later_reveal.line, choices={17: "N"}, salt=bytes(later_reveal.salt).hex())
        if ballot.hotkey == voter else ballot
        for ballot in tally.ballots
    )
    with pytest.raises(SV.SealedVoteError, match="not the commitment that counts"):
        audit_commit_reveal(week.record, chain, replace(tally, ballots=swapped), registered_at_round=_registered(week))


# ------------------------------------------------------- the Council path ----


def test_fb10_opened_ballots_follow_the_same_rule():
    salt_a, salt_b = bytes([1]) * 32, bytes([2]) * 32
    first = SV.Commit("v1", SV.commitment("scope", "v1", salt_a, "a"), 150)
    later = SV.Commit("v1", SV.commitment("scope", "v1", salt_b, "b"), first.block + 10)
    window = dict(roll=["v1"], first_block=100, last_block=200)
    reveals = {"v1": [SV.Reveal("v1", salt_a, "a"), SV.Reveal("v1", salt_b, "b")]}
    for order in ([first, later], [later, first]):
        opened = SV.open_ballots("scope", order, reveals, **window)
        assert len(opened) == 1 and opened[0].valid and opened[0].line == "a" and opened[0].block == first.block
    assert SV.counted_commits([later, first], 100, 200).duplicates == (later,)
    only_later = SV.open_ballots("scope", [first, later], {"v1": SV.Reveal("v1", salt_b, "b")}, **window)
    assert only_later[0].void_reason == SV.VOID_REVEAL_MISMATCH and only_later[0].line is None
    # outside the window, unchanged: the last one outside is kept, and is void
    late = replace(later, block=201)
    last = replace(later, block=late.block + 49)
    opened = SV.open_ballots("scope", [last, late], reveals, **window)
    assert opened[0].void_reason == SV.VOID_LATE_COMMIT and opened[0].block == last.block
    assert SV.counted_commits([late, last], 100, 200).duplicates == ()


# ------------------------------------------- fix pass 5: the served vote file ----


def _served_file(double: bool = True) -> dict:
    """The vote file as the publisher writes it after the count: Tally.public_dict() whole, the
    status, and tally_sha256 over public_dict() (an owner ruling)."""
    Week, _cr_commits, _registered = _world()
    week = Week()
    if double:
        commits, reveals, *_ = _double(week)
    else:
        commits, reveals = _cr_commits(week, "YYYYYYNN--")
    public = _published(count_commit_reveal(week.record, commits, reveals, _registered(week))).public_dict()
    return {**public, "vote_id": "w1", "status": V.VOTE_COUNTED, "tally_sha256": hash_canonical(public)}


def test_fx1_api_with_duplicates_ignored_the_published_hash_matches():
    vote = _served_file()
    assert vote["duplicates_ignored"] == 1
    served = V.ballots_view(vote)
    assert served["duplicates_ignored"] == 1
    assert served["checks"]["tally_hash_matches"] is True  # the real publisher's file, end to end


def test_fx2_api_a_stripped_or_changed_duplicates_ignored_breaks_the_hash():
    vote = _served_file()
    stripped = {name: value for name, value in vote.items() if name != "duplicates_ignored"}
    assert V.ballots_view(stripped)["checks"]["tally_hash_matches"] is False
    changed = {**vote, "duplicates_ignored": vote["duplicates_ignored"] + 1}
    assert V.ballots_view(changed)["checks"]["tally_hash_matches"] is False


def test_fx3_api_without_a_duplicate_the_hash_is_the_old_one_and_an_injected_field_breaks_it():
    vote = _served_file(double=False)
    assert "duplicates_ignored" not in vote
    old_form = {name: vote[name] for name in V.PUBLIC_TALLY_FIELDS}
    old_form["results"] = vote["results"]
    assert vote["tally_sha256"] == hash_canonical(old_form)  # absent when 0: the hash is as before an owner ruling
    served = V.ballots_view(vote)
    assert served["checks"]["tally_hash_matches"] is True and "duplicates_ignored" not in served
    injected = {**vote, "duplicates_ignored": 1}
    assert V.ballots_view(injected)["checks"]["tally_hash_matches"] is False


@pytest.mark.parametrize("bad", [0, -1, "1", True, 1.5, ["a voter"], None])
def test_fx4_api_a_bad_duplicates_ignored_is_refused_in_every_form(bad):
    vote = _served_file()
    forms = (
        vote,  # the counted file with its tally hash
        {name: value for name, value in vote.items() if name != "tally_sha256"},  # no tally hash
        {name: value for name, value in vote.items() if name != "audit_sha256"},  # not the full public form
        {**vote, "status": "open"},  # before the count
    )
    for form in forms:
        with pytest.raises(BadPublication, match="duplicates_ignored"):
            V.ballots_view({**form, "duplicates_ignored": bad})


# ---------------------------------------- fix pass 5: the Council path (R5-08) ----


def test_fx5_the_council_path_records_publishes_and_audits_duplicates():
    # CR10b (an owner ruling): every SV.audit_duplicates call here is given the official set = the roll (no chain; off-roll
    # voters are void, never counted), as the Council list tests of CR10.
    salt_a, salt_b, salt_c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    first = SV.Commit("v1", SV.commitment("scope", "v1", salt_a, "a"), 150)
    later = SV.Commit("v1", SV.commitment("scope", "v1", salt_b, "b"), first.block + 10)
    stranger = SV.Commit("x9", SV.commitment("scope", "x9", salt_a, "a"), 160)
    stranger_later = SV.Commit("x9", SV.commitment("scope", "x9", salt_c, "c"), stranger.block + 10)
    window = dict(roll=["v1"], first_block=100, last_block=200)
    reveals = {"v1": [SV.Reveal("v1", salt_a, "a"), SV.Reveal("v1", salt_b, "b")]}
    commits = [later, stranger_later, first, stranger]
    result = SV.open_ballots_counted("scope", commits, reveals, **window)
    assert list(result.opened) == SV.open_ballots("scope", commits, reveals, **window)
    assert result.opened[0].valid and result.opened[0].line == "a" and result.opened[0].block == first.block
    assert result.opened[1].void_reason == SV.VOID_NOT_ON_ROLL
    # as in the weekly tally: only voters on the roll are listed
    assert SV.counted_commits(commits, 100, 200).duplicates == (later, stranger_later)
    assert result.duplicates == (later,)
    assert result.duplicate_records() == [{
        "voter": "v1", "commit_block": later.block, "commit_sha256": later.commit_sha256,
        "counted_block": first.block, "counted_sha256": first.commit_sha256, "reason": SV.DUPLICATE_LATER_BALLOT,
    }]
    assert result.private_dict()["duplicates"] == result.duplicate_records()
    public = _published(result).public_counts()
    assert public == {"duplicates_ignored": 1} and SV.is_aggregate_only(public)
    assert "v1" not in str(public) and later.commit_sha256 not in str(public)
    SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="scope", **window,
                        registered_at_round=window["roll"])  # the honest record passes
    moved = (replace(later, block=later.block + 1),)
    for bad in ((), (later, stranger_later), moved):  # hidden, an off-roll key added, moved
        with pytest.raises(SV.SealedVoteError, match="duplicates"):
            SV.audit_duplicates(commits, bad, opened=result.opened, scope="scope", **window,
                                registered_at_round=window["roll"])
    single = SV.open_ballots_counted("scope", [first], reveals, **window)
    assert single.duplicates == () and _published(single).public_counts() == {} and "duplicates" not in single.private_dict()


def test_fx6_the_weekly_and_council_paths_record_the_same_duplicates():
    Week, _, _registered = _world()
    week = Week()
    commits, reveals, voter, first, later, _ = _double(week)
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    window = dict(roll=week.record.roll, first_block=week.record.window_first_block,
                  last_block=week.record.window_last_block)
    council = SV.open_ballots_counted(week.record.sha256, commits, reveals, **window)
    assert [(d.hotkey, d.commit_block, d.commit_sha256) for d in tally.duplicates] == [
        (c.voter, c.block, c.commit_sha256) for c in council.duplicates
    ] == [(voter, later.block, later.commit_sha256)]
    assert _published(council).public_counts()["duplicates_ignored"] == _published(tally).public_dict()["duplicates_ignored"] == 1
    assert [dict(d.to_dict(), voter=d.hotkey) for d in tally.duplicates] == [
        dict(record, hotkey=record["voter"]) for record in council.duplicate_records()
    ]


# ------------------------------------------------ fix pass 6: round-6 audits ----


def test_fx7_api_an_open_vote_never_shows_duplicates_ignored():
    """R6 (review R6-B2, review R6-12, review): before the count the number of ignored later
    ballots is held back and counted in fields_withheld; once counted it is shown. A bad value is
    refused in every status (fx4)."""
    vote = _served_file()
    open_vote = {**vote, "status": "open"}
    without = {name: value for name, value in open_vote.items() if name != "duplicates_ignored"}
    served = V.ballots_view(open_vote)
    assert served["counted"] is False and "duplicates_ignored" not in served
    assert served["fields_withheld"] == V.ballots_view(without)["fields_withheld"] + 1
    assert V.ballots_view(vote)["duplicates_ignored"] == 1  # shown once the vote is counted


def _old_form_file() -> tuple:
    """A counted vote file in the older private form (TALLY_FIELDS, before the public form of
    an owner ruling) for a week with one double ballot, with its tally hash as the view computes it: over the
    TALLY_FIELDS with the served ballot rows and results. Returns the file and public_dict()."""
    Week, _, _registered = _world()
    week = Week()
    commits, reveals, *_ = _double(week)
    tally = count_commit_reveal(week.record, commits, reveals, _registered(week))
    private, public = tally.to_dict(), _published(tally).public_dict()
    hashed = {name: private[name] for name in V.TALLY_FIELDS}
    hashed["ballots"] = [{name: row[name] for name in V.BALLOT_SEALED_FIELDS + V.BALLOT_OPEN_FIELDS if name in row}
                         for row in private["ballots"]]
    hashed["results"] = [{name: row[name] for name in V.RESULT_FIELDS if name in row} for row in private["results"]]
    file = {name: private[name] for name in V.TALLY_FIELDS}
    file.update(vote_id="w1", status=V.VOTE_COUNTED, aggregate_only=True, void_counts=public["void_counts"],
                tally_sha256=hash_canonical(hashed))
    return file, public


def test_fx8_api_an_older_form_file_with_duplicates_ignored_fails_its_check():
    """R6 (review R6-B1): the older private form predates an owner ruling, so its hash never covers
    duplicates_ignored: a file in that form that carries the number is marked failed."""
    file, public = _old_form_file()
    assert not all(name in file for name in V.PUBLIC_TALLY_FIELDS)  # it is read in the older form
    assert V.ballots_view(file)["checks"]["tally_hash_matches"] is True  # the older form alone still checks
    added = {**file, "duplicates_ignored": public["duplicates_ignored"]}  # the real count's number (L102)
    served = V.ballots_view(added)
    assert served["checks"]["tally_hash_matches"] is False


def test_fx9_the_private_duplicates_list_never_reaches_a_public_document():
    """R6 (review R6-13): "duplicates" is a private name, also with its voter keys stripped; the
    number duplicates_ignored is not."""
    assert "duplicates" in SV.PRIVATE_NAMES and "duplicates_ignored" not in SV.PRIVATE_NAMES
    *_, result = _council_case()
    stripped = [{name: value for name, value in record.items() if name != "voter"}
                for record in result.private_dict()["duplicates"]]
    assert not SV.is_aggregate_only({"duplicates": stripped})
    assert not SV.is_aggregate_only({"note": "fine", "detail": {"duplicates": stripped}})
    assert SV.is_aggregate_only(_published(result).public_counts())


def _council_case():
    """The Council case of fx5: v1 (on the roll) and x9 (off it) each commit twice in the window."""
    salt_a, salt_b, salt_c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    first = SV.Commit("v1", SV.commitment("scope", "v1", salt_a, "a"), 150)
    later = SV.Commit("v1", SV.commitment("scope", "v1", salt_b, "b"), first.block + 10)
    stranger = SV.Commit("x9", SV.commitment("scope", "x9", salt_a, "a"), 160)
    stranger_later = SV.Commit("x9", SV.commitment("scope", "x9", salt_c, "c"), stranger.block + 10)
    window = dict(roll=["v1"], first_block=100, last_block=200)
    reveals = {"v1": [SV.Reveal("v1", salt_a, "a"), SV.Reveal("v1", salt_b, "b")]}
    commits = [later, stranger_later, first, stranger]
    return commits, reveals, window, first, later, SV.open_ballots_counted("scope", commits, reveals, **window)


def test_fx10_the_council_audit_checks_that_the_opened_ballot_is_the_one_that_counted():
    """R6 (review R6-10): a record that opened the later ballot fails even when its duplicates are
    right; with the two swapped in both places it fails too; a missing or twice-opened voter fails."""
    commits, _, window, first, later, result = _council_case()
    honest = list(result.opened)
    SV.audit_duplicates(commits, result.duplicates, opened=honest, scope="scope", **window,
                        registered_at_round=window["roll"])
    v1 = honest[0]
    assert (v1.voter, v1.commit_sha256, v1.block) == ("v1", first.commit_sha256, first.block)
    opened_later = [replace(v1, commit_sha256=later.commit_sha256, block=later.block, line="b")] + honest[1:]
    with pytest.raises(SV.SealedVoteError, match="counted"):
        SV.audit_duplicates(commits, result.duplicates, opened=opened_later, scope="scope", **window,
                            registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError, match="duplicates"):  # swapped in both places
        SV.audit_duplicates(commits, (first,), opened=opened_later, scope="scope", **window,
                            registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError, match="not opened"):
        SV.audit_duplicates(commits, result.duplicates, opened=honest[1:], scope="scope", **window,
                            registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError, match="twice"):
        SV.audit_duplicates(commits, result.duplicates, opened=honest + [v1], scope="scope", **window,
                            registered_at_round=window["roll"])


def test_fx11_the_council_audit_runs_from_the_stored_record():
    """R6 (review R6-B3): the stored private record round-trips, the audit runs from it, and a
    tampered record fails; every tampered value derives from the original (L102)."""
    commits, reveals, window, first, later, result = _council_case()
    record = result.private_dict()
    assert SV.duplicates_from_records(record["duplicates"]) == result.duplicates
    SV.audit_duplicates(commits, record["duplicates"], opened=result.opened, scope="scope", **window,
                        registered_at_round=window["roll"])  # the stored records
    SV.audit_council_record(commits, result.opened, record, scope="scope", **window, registered_at_round=window["roll"])
    entry = record["duplicates"][0]
    void = record["void_counts"]
    tampered = (
        {**record, "duplicates": [{**entry, "commit_block": entry["commit_block"] + 1}]},
        {**record, "duplicates": [{**entry, "counted_block": entry["counted_block"] + 1}]},
        {**record, "duplicates": [{**entry, "counted_sha256": entry["commit_sha256"]}]},
        {**record, "duplicates": [{**entry, "reason": entry["reason"] + "."}]},
        {**record, "duplicates": []},
        {name: value for name, value in record.items() if name != "duplicates"},
        {**record, "ballots_root": SV.ballots_root(result.opened[1:])},
        {**record, "void_counts": {**void, SV.VOID_NOT_ON_ROLL: void[SV.VOID_NOT_ON_ROLL] + 1}},
    )
    for bad in tampered:
        with pytest.raises(SV.SealedVoteError):
            SV.audit_council_record(commits, result.opened, bad, scope="scope", **window,
                                    registered_at_round=window["roll"])
    single = SV.open_ballots_counted("scope", [first], reveals, **window)
    SV.audit_council_record([first], single.opened, single.private_dict(), scope="scope", **window,
                            registered_at_round=window["roll"])  # no duplicate: passes


# ------------------------------- fix pass 7: an identical ballot re-sent later (an owner ruling) ----


def _key(commit):
    return (commit.voter, commit.block, commit.commit_sha256)


def test_fx12_an_identical_ballot_resent_later_is_a_duplicate_on_the_weekly_path():
    """an owner ruling: the same ballot (the same commit hash) sent again in a later block is a later commitment:
    a duplicate, counted in duplicates_ignored, never a second vote. Sent again twice, it is two
    duplicates; each copy read twice is still one. The audit passes on the honest record."""
    Week, _cr_commits, _registered = _world()
    week = Week()
    commits, reveals = _cr_commits(week, "YYNA------")
    base = count_commit_reveal(week.record, commits, reveals, _registered(week))
    voter = week.keys[0].ss58_address
    first = [commit for commit in commits if commit.voter == voter][0]
    again, later = replace(first, block=first.block + 1), replace(first, block=first.block + 5)
    assert week.record.window_first_block <= first.block < again.block < later.block <= week.record.window_last_block
    once = count_commit_reveal(week.record, commits + [again], reveals, _registered(week))
    assert [(d.hotkey, d.commit_block, d.commit_sha256) for d in once.duplicates] == [
        (voter, again.block, first.commit_sha256)]
    assert _ballot(once, voter).commit_block == first.block and _ballot(once, voter).valid
    assert (once.result(17).yes, once.result(17).no) == (base.result(17).yes, base.result(17).no)  # counted once
    assert _published(once).public_dict()["duplicates_ignored"] == 1 and "duplicates_ignored" not in _published(base).public_dict()
    audit_commit_reveal(week.record, commits + [again], once, registered_at_round=_registered(week))
    twice = count_commit_reveal(week.record, commits + [again, later, again, later], reveals, _registered(week))
    assert [d.commit_block for d in twice.duplicates] == [again.block, later.block]  # each copy read twice is one
    assert _published(twice).public_dict()["duplicates_ignored"] == 2
    assert (twice.result(17).yes, twice.result(17).no) == (base.result(17).yes, base.result(17).no)
    audit_commit_reveal(week.record, commits + [later, again], twice,
                        registered_at_round=_registered(week))  # another input order: the same record
    with pytest.raises(SV.SealedVoteError, match="duplicates"):
        audit_commit_reveal(week.record, commits + [again], replace(once, duplicates=()),
                            registered_at_round=_registered(week))  # the copy hidden


def test_fx13_an_identical_ballot_resent_later_is_a_duplicate_on_the_council_path():
    """an owner ruling: the same rule on the Council path: the re-sent copy is a duplicate, published only as its
    number, and the audit from the stored record passes. The last block of the window still makes a
    copy a duplicate; the first block after the window does not (outside: never a duplicate)."""
    salt = bytes([1]) * 32
    first = SV.Commit("v1", SV.commitment("scope", "v1", salt, "a"), 150)
    again = replace(first, block=first.block + 10)
    window = dict(roll=["v1"], first_block=100, last_block=200)
    reveals = {"v1": SV.Reveal("v1", salt, "a")}
    commits = [again, first, again]  # the re-sent copy read twice is one commitment
    result = SV.open_ballots_counted("scope", commits, reveals, **window)
    assert len(result.opened) == 1 and result.opened[0].valid and result.opened[0].block == first.block
    assert result.duplicates == (again,) and _published(result).public_counts() == {"duplicates_ignored": 1}
    record = result.duplicate_records()[0]
    assert record["commit_sha256"] == record["counted_sha256"] == first.commit_sha256
    assert (record["commit_block"], record["counted_block"]) == (again.block, first.block)
    SV.audit_duplicates(commits, result.duplicates, opened=result.opened, scope="scope", **window,
                        registered_at_round=window["roll"])
    SV.audit_council_record(commits, result.opened, result.private_dict(), scope="scope", **window,
                            registered_at_round=window["roll"])
    with pytest.raises(SV.SealedVoteError, match="duplicates"):
        SV.audit_duplicates(commits, (), opened=result.opened, scope="scope", **window,
                            registered_at_round=window["roll"])  # the re-sent copy hidden
    edge = replace(first, block=window["last_block"])
    after = replace(first, block=window["last_block"] + 1)
    assert SV.open_ballots_counted("scope", [first, edge], reveals, **window).duplicates == (edge,)
    assert SV.open_ballots_counted("scope", [after, first], reveals, **window).duplicates == ()


def test_fx14_the_duplicate_rule_is_deterministic_in_every_input_order():
    """an owner ruling: deterministic. Every order of the same commitments, with a re-read copy, gives the same
    counted ballots, the same duplicates and the same private record."""
    salt_a, salt_b = bytes([1]) * 32, bytes([2]) * 32
    first = SV.Commit("v1", SV.commitment("scope", "v1", salt_a, "a"), 150)
    again = replace(first, block=first.block + 10)  # the identical ballot re-sent
    other = SV.Commit("v1", SV.commitment("scope", "v1", salt_b, "b"), again.block)  # another ballot, same block
    stranger = SV.Commit("w2", SV.commitment("scope", "w2", salt_a, "a"), first.block + 3)
    window = dict(roll=["v1", "w2"], first_block=100, last_block=200)
    reveals = {"v1": [SV.Reveal("v1", salt_a, "a"), SV.Reveal("v1", salt_b, "b")], "w2": SV.Reveal("w2", salt_a, "a")}
    pool = [first, again, other, stranger, again]  # the copy read twice
    want = SV.open_ballots_counted("scope", pool, reveals, **window)
    assert sorted(want.duplicates, key=_key) == sorted([again, other], key=_key)
    assert _published(want).public_counts() == {"duplicates_ignored": 2}
    assert [(o.voter, o.block) for o in want.opened if o.valid] == [("v1", first.block), ("w2", stranger.block)]
    for order in itertools.permutations(pool):
        assert SV.counted_commits(list(order), 100, 200).duplicates == want.duplicates
        got = SV.open_ballots_counted("scope", list(order), reveals, **window)
        assert list(got.opened) == list(want.opened) and got.duplicates == want.duplicates
        assert got.private_dict() == want.private_dict()


# ------------------- fix pass 8: an identical ballot sent twice in the same block (round 7) ----


def test_fx15_an_identical_ballot_sent_twice_in_the_same_block_counts_once():
    """Round 7 (R7-03, R7-06): a Commit's extrinsic index is not part of its equality (an owner ruling), so the same ballot (the same
    voter and commit hash) sent twice in the SAME block cannot be told from one commitment read twice.
    It counts once and is NOT a duplicate: nothing in duplicates_ignored, and the audits pass. A copy in
    a later block is still a duplicate (an owner ruling). Both paths."""
    Week, _cr_commits, _registered = _world()
    week = Week()
    commits, reveals = _cr_commits(week, "YYNA------")
    base = count_commit_reveal(week.record, commits, reveals, _registered(week))
    voter = week.keys[0].ss58_address
    first = [commit for commit in commits if commit.voter == voter][0]
    same = replace(first)  # the second send, in the same block: an equal Commit, another object
    assert same == first and same is not first
    once = count_commit_reveal(week.record, commits + [same], reveals, _registered(week))
    assert once == base and once.duplicates == ()  # counted once, not a duplicate
    assert "duplicates_ignored" not in _published(once).public_dict()
    audit_commit_reveal(week.record, [same] + commits, once, registered_at_round=_registered(week))
    later = replace(first, block=first.block + 1)
    assert later.block <= week.record.window_last_block
    mixed = count_commit_reveal(week.record, commits + [same, later, same], reveals, _registered(week))
    assert [(d.hotkey, d.commit_block) for d in mixed.duplicates] == [(voter, later.block)]
    assert _published(mixed).public_dict()["duplicates_ignored"] == 1  # only the copy in the later block
    audit_commit_reveal(week.record, commits + [later, same], mixed, registered_at_round=_registered(week))
    # the Council path
    salt = bytes([1]) * 32
    vote = SV.Commit("v1", SV.commitment("scope", "v1", salt, "a"), 150)
    copy = replace(vote)  # sent twice in block 150
    window = dict(roll=["v1"], first_block=100, last_block=200)
    vote_reveals = {"v1": SV.Reveal("v1", salt, "a")}
    kept = SV.counted_commits([vote, copy], 100, 200)
    assert kept.inside == {"v1": vote} and kept.outside == {} and kept.duplicates == ()
    result = SV.open_ballots_counted("scope", [vote, copy], vote_reveals, **window)
    alone = SV.open_ballots_counted("scope", [vote], vote_reveals, **window)
    assert len(result.opened) == 1 and result.opened[0].valid and result.opened[0].block == vote.block
    assert result.duplicates == () and _published(result).public_counts() == {}
    assert "duplicates" not in result.private_dict() and result.private_dict() == alone.private_dict()
    SV.audit_duplicates([vote, copy], (), opened=result.opened, scope="scope", **window,
                        registered_at_round=window["roll"])
    SV.audit_council_record([vote, copy], result.opened, result.private_dict(), scope="scope", **window,
                            registered_at_round=window["roll"])
    later_copy = replace(vote, block=vote.block + 1)
    assert SV.open_ballots_counted("scope", [copy, later_copy, vote], vote_reveals, **window).duplicates == (later_copy,)


# ------------------- CR2 fix: an owner ruling option A, the earlier extrinsic index in one block ----


def test_cr2_the_earlier_index_counts_whatever_the_hashes():
    """an owner ruling option A: C at extrinsic index 2 and D at index 3 of one block - C counts whatever the hashes
    (swapping the indexes swaps the winner), in every input order, on the Council path too."""
    salt = bytes([5]) * 32
    c = SV.Commit("v1", SV.commitment("scope", "v1", salt, "c"), 150)
    d = SV.Commit("v1", SV.commitment("scope", "v1", salt, "d"), 150)
    reveals = {"v1": [SV.Reveal("v1", salt, "c"), SV.Reveal("v1", salt, "d")]}
    for c_index, d_index in ((2, 3), (3, 2)):
        pool = [replace(c, extrinsic_index=c_index), replace(d, extrinsic_index=d_index)]
        winner, line = (c, "c") if c_index < d_index else (d, "d")
        for order in (pool, pool[::-1]):
            kept = SV.counted_commits(order, 100, 200)
            assert kept.inside == {"v1": winner} and kept.inside["v1"].extrinsic_index == 2
            got = SV.open_ballots_counted("scope", order, reveals, roll=["v1"], first_block=100, last_block=200)
            assert [(o.voter, o.line, o.valid) for o in got.opened] == [("v1", line, True)]
            assert _published(got).public_counts() == {"duplicates_ignored": 1}


def test_cr2_identical_ballots_in_one_block_count_once_at_the_earlier_index():
    """an owner ruling stays (fx15): the same ballot sent twice in one block is one commitment, also when both
    sends carry their extrinsic index; the copy kept carries the earlier index, so a different ballot
    sent between the two is a duplicate (an owner ruling: the earlier index counts)."""
    salt_a, salt_b = bytes([1]) * 32, bytes([2]) * 32
    a1 = SV.Commit("v1", SV.commitment("scope", "v1", salt_a, "a"), 150, extrinsic_index=1)
    b2 = SV.Commit("v1", SV.commitment("scope", "v1", salt_b, "b"), 150, extrinsic_index=2)
    a3 = replace(a1, extrinsic_index=3)
    assert a3 == a1 and hash(a3) == hash(a1)  # the index is not part of a Commit's identity
    reveals = {"v1": [SV.Reveal("v1", salt_a, "a"), SV.Reveal("v1", salt_b, "b")]}
    for order in itertools.permutations([a1, b2, a3]):
        kept = SV.counted_commits(list(order), 100, 200)
        assert kept.inside == {"v1": a1} and kept.inside["v1"].extrinsic_index == 1
        assert kept.duplicates == (b2,)
        got = SV.open_ballots_counted("scope", list(order), reveals, roll=["v1"], first_block=100, last_block=200)
        assert [(o.voter, o.line, o.valid) for o in got.opened] == [("v1", "a", True)]
        assert _published(got).public_counts() == {"duplicates_ignored": 1}
    once = SV.counted_commits([a3, a1], 100, 200)
    assert once.inside["v1"].extrinsic_index == 1 and once.duplicates == ()


def test_cr2_no_index_falls_back_to_the_lower_hash_and_a_mixed_block_is_refused():
    """an owner ruling: with the index missing on BOTH commitments the lower commit hash counts (a list built by
    hand); a block where only one carries its index, or two claim one index, is refused."""
    salt = bytes([6]) * 32
    a = SV.Commit("v1", SV.commitment("scope", "v1", salt, "a"), 150)
    b = SV.Commit("v1", SV.commitment("scope", "v1", salt, "b"), 150)
    low = min(a, b, key=lambda commit: commit.commit_sha256)
    for order in ([a, b], [b, a]):
        assert SV.counted_commits(order, 100, 200).inside == {"v1": low}
    with pytest.raises(SV.SealedVoteError, match="#6659"):
        SV.counted_commits([replace(a, extrinsic_index=1), b], 100, 200)
    with pytest.raises(SV.SealedVoteError, match="one extrinsic index"):
        SV.counted_commits([replace(a, extrinsic_index=1), replace(b, extrinsic_index=1)], 100, 200)
    elsewhere = replace(b, block=151, extrinsic_index=1)  # another block: nothing to order
    assert SV.counted_commits([a, elsewhere], 100, 200).inside == {"v1": a}
    for bad in (-1, True, "1"):
        with pytest.raises(SV.SealedVoteError):
            SV.Commit("v1", a.commit_sha256, 150, extrinsic_index=bad)


def _published(result):
    """CR3-FIX (2) (an owner ruling): these results are counted from hand-built lists that stand for MARKED
    ballots read from the chain. Publishing needs the marked format stamp, which in production only
    the chain path gives (tally.count_commit_reveal_from_chain, council.count_election_from_chain);
    a list count is stamped sealed_vote.LIST_BALLOT_FORMAT and is never published, so the test
    stamps it here."""
    import dataclasses

    from roa.governance import sealed_vote as _SV

    return dataclasses.replace(result, ballot_format=_SV.BALLOT_FORMAT)
