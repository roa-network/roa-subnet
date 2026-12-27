"""v3.1 (BUILD-NOTES item 4): seating the Verifier bench, the Council and juries."""

from __future__ import annotations

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import seating as SE
from roa.economy import signed as S
from roa.economy.params import launch_params
from roa.economy.policing import PenaltyBook

P = launch_params()
DAY = "2026-12-01"
SEED = bytes(range(32))


def _people(count: int, shared_cluster: int = 0):
    people = []
    shared = throwaway_keypair().ss58_address
    for index in range(count):
        cold = shared if index < shared_cluster else throwaway_keypair().ss58_address
        people.append(SE.Candidate(throwaway_keypair().ss58_address, cold, "2026-10-01", P.verifier_bond_usd_micro))
    return people


def test_eligibility_needs_bond_tenure_standing_and_no_owner_link() -> None:
    owner = throwaway_keypair().ss58_address
    good, *_ = _people(1)
    poor = SE.Candidate(throwaway_keypair().ss58_address, throwaway_keypair().ss58_address, "2026-10-01", P.verifier_bond_usd_micro - 1)
    new = SE.Candidate(throwaway_keypair().ss58_address, throwaway_keypair().ss58_address, "2026-11-20", P.verifier_bond_usd_micro)
    punished = SE.Candidate(throwaway_keypair().ss58_address, throwaway_keypair().ss58_address, "2026-10-01", P.verifier_bond_usd_micro, 2)
    linked = SE.Candidate(throwaway_keypair().ss58_address, owner, "2026-10-01", P.verifier_bond_usd_micro)
    pool = SE.eligible([good, poor, new, punished, linked], DAY, P, owner_linked=[owner])
    assert [item.hotkey for item in pool] == [good.hotkey]


def _forged_council(record, people):
    """The record with a council that does NOT follow from its seed: the last council seat is given to the first
    candidate, exactly as this test always did - unless that changes nothing, then to the next candidate.

    Why the 'unless': the keys are new random keys in every run, so now and then the first candidate already
    holds exactly that seat. The "forged" record was then the real record, there was nothing to refuse, and the
    test failed with DID NOT RAISE (about 1 run in 60, on any machine, alone or in a full run). The check
    under test never changed; only its forged input is now a forgery in every run."""
    for candidate in people:
        forged = dict(record, council=sorted(record["council"][:-1] + [candidate.hotkey]))
        if forged != record:
            return forged
    raise AssertionError("no candidate gives a council other than the drawn one")


def test_bench_and_council_are_drawn_disjoint_one_per_cluster_and_reproducible() -> None:
    people = _people(14, shared_cluster=4)  # four share one coldkey
    record = SE.seat_bench(people, SEED, DAY, "2026-12", P)
    assert len(record["verifiers"]) == P.review_verifiers and len(record["council"]) == 5
    assert not set(record["verifiers"]) & set(record["council"])
    seated = set(record["verifiers"]) | set(record["council"])
    cluster_of = {item.hotkey: item.coldkey for item in people}
    assert len({cluster_of[hotkey] for hotkey in seated}) == len(seated)  # one seat per cluster
    SE.check_seating(record, people, P)
    # MERGE: judges' helper (a forgery in every run) + the DEFS fix8 check that the council really differs
    # (both sides fixed the same rare flake; the judges helper covers it, the defs assert is kept)
    forged = _forged_council(record, people)
    assert forged != record and len(forged["council"]) == 5  # a forgery, in every run
    assert forged["council"] != record["council"]  # DEFS fix8
    with pytest.raises(SE.SeatingError, match="does not follow"):
        SE.check_seating(forged, people, P)
    assert SE.seat_bench(people, bytes(32), DAY, "2026-12", P) != record  # another seed, another draw


def test_a_forged_council_is_refused_also_when_the_first_candidate_holds_the_last_council_seat() -> None:
    """The one case that made the test above fail about once in 60 runs, built on purpose. The draw does not
    depend on the order the candidates are listed in, so the holder of the last council seat is put first."""
    drawn = _people(14, shared_cluster=4)
    record = SE.seat_bench(drawn, SEED, DAY, "2026-12", P)
    last = record["council"][-1]
    people = sorted(drawn, key=lambda item: item.hotkey != last)  # that candidate first, the others as they were
    assert people[0].hotkey == last and SE.seat_bench(people, SEED, DAY, "2026-12", P) == record
    # what the first version of the test built in this case is the real record again: there is nothing to refuse
    assert dict(record, council=sorted(record["council"][:-1] + [people[0].hotkey])) == record
    SE.check_seating(record, people, P)
    forged = _forged_council(record, people)  # so the seat goes to the next candidate
    assert forged != record and people[1].hotkey in forged["council"] and people[0].hotkey not in forged["council"]
    with pytest.raises(SE.SeatingError, match="does not follow"):
        SE.check_seating(forged, people, P)


def test_too_few_clusters_refuses_to_seat() -> None:
    with pytest.raises(SE.SeatingError, match="distinct clusters"):
        SE.seat_bench(_people(6), SEED, DAY, "2026-12", P)  # 3 + 5 seats need 8 clusters


def test_seated_bench_unlocks_the_penalty_book() -> None:
    people = _people(10)
    record = SE.seat_bench(people, SEED, DAY, "2026-12", P)
    desk, owner = throwaway_keypair(), throwaway_keypair()
    sealed = S.parse(SE.sign_seating(record, desk))
    assert sealed.domain == S.DOMAIN_SEATING and S.verify(sealed, "sr25519")
    book = PenaltyBook(77, P, desk, owner.ss58_address, clock=lambda: "2026-12-01T00:00:00Z",
                       key_type_of=lambda address: "sr25519", verifiers=record["verifiers"], council=record["council"])  # fmt: skip
    assert book.bench_seated


def test_jury_needs_21_clusters_and_never_seats_a_party() -> None:
    small = _people(20)
    with pytest.raises(SE.SeatingError, match="no jury until 21"):
        SE.draw_jury("case-1", small, SEED, P, parties=[])
    people = _people(30)
    parties = [people[0].hotkey, people[1].coldkey]
    jury = SE.draw_jury("case-1", people, SEED, P, parties=parties)
    assert len(jury["jurors"]) == P.jury_size
    assert people[0].hotkey not in jury["jurors"] and people[1].hotkey not in jury["jurors"]
    assert SE.draw_jury("case-2", people, SEED, P, parties=parties)["jurors"] != jury["jurors"]
