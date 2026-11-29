"""Tax and Treasury accounting, the penalty ladder, operator oversight, the split vector."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import H, NETUID, TAO, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import policing as P
from roa.economy import signed as S
from roa.economy import split as SP
from roa.economy import tax as T
from roa.economy.oracle import MICRO
from roa.economy.params import launch_params

# ---------------------------------------------------------------------------
# tax and Treasury
# ---------------------------------------------------------------------------


def test_treasury_deposits_name_their_source() -> None:
    world = make_world()
    with pytest.raises(E.EscrowError, match="names its source"):
        world.ledger.deposit(E.TREASURY_MAIN, "TAO", TAO, world.ref())
    with pytest.raises(E.EscrowError, match="names its source"):
        world.ledger.deposit(E.TREASURY_MAIN, "TAO", TAO, world.ref(), source="loot")
    with pytest.raises(E.EscrowError, match="only deposits to the Treasury"):
        world.ledger.deposit(E.party(world.addr("ann")), "TAO", TAO, world.ref(), source=E.SOURCE_GIFT)
    entry = world.ledger.deposit(E.TREASURY_MAIN, "TAO", TAO, world.ref(), source=E.SOURCE_GIFT)
    assert entry.ref["source"] == "gift"


def test_job_tax_display() -> None:
    params = launch_params()
    assert T.job_tax_usd_micro(100 * MICRO, params) == 10 * MICRO  # CANONICAL-V3: 10% levy
    assert T.job_tax_usd_micro(5, params) == 1  # half a micro-dollar rounds up
    assert T.job_tax_usd_micro(4, params) == 0
    low = replace(params, job_tax_bp=500)  # the lower bound of the 5-15% band
    assert T.job_tax_usd_micro(100 * MICRO, low) == 5 * MICRO


# The accounting tests below run at the 5% lower bound of the levy band so that their
# worked numbers stay small; the launch value (10%) is checked in test_job_tax_display.
LOW_LEVY = replace(launch_params(), job_tax_bp=500)


def _busy_world():
    world = make_world(params=LOW_LEVY)
    world.fund("ann", 100)
    world.ledger.deposit(E.TREASURY_MISSION, "ALPHA:77", 1000 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    world.ledger.deposit(E.TREASURY_MAIN, "ALPHA:77", 200 * TAO, world.ref(), source=E.SOURCE_EMISSION_TAX)
    world.ledger.deposit(E.TREASURY_MAIN, "TAO", 5 * TAO, world.ref(), source=E.SOURCE_OPERATOR_REPAYMENT)
    world.ledger.transfer(E.TREASURY_MAIN, E.TREASURY_SEED, "TAO", 4 * TAO, authority="budget-2026-11")
    world.trade("ann", "bob", "job-1", budget_tao=10)  # tax 0.5 TAO = USD 200
    world.market.post_job(world.seed_job("seed-1", 2))
    world.market.bid(world.bid("cy", "seed-1"))
    world.award_to("desk", "seed-1", "cy")
    world.market.deliver(world.delivery("cy", "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.settle("seed-1")
    return world


def test_treasury_income_and_spending_by_source() -> None:
    world = _busy_world()
    book = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock)
    income = book.income("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert income["usd_micro"] == {
        "emission-tax": 400 * MICRO,
        "job-tax": 200 * MICRO,
        "operator-repayment": 2000 * MICRO,
        "owner-emission": 2000 * MICRO,
    }
    assert income["units"]["job-tax"] == {"TAO": TAO // 2}
    assert income["total_usd_micro"] == 4600 * MICRO and income["unpriced_entries"] == 0
    spending = book.spending("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert spending["usd_micro"] == {"seeded-jobs": 800 * MICRO}
    assert book.income("2026-12-01T00:00:00Z", "2027-01-01T00:00:00Z")["total_usd_micro"] == 0


def test_treasury_spend_entry_and_statement() -> None:
    world = _busy_world()
    with pytest.raises(E.EscrowError, match="only the Treasury spends"):
        world.ledger.spend(E.party(world.addr("ann")), "TAO", 1, world.ref(), "x", "y")
    with pytest.raises(E.EscrowError, match="names its category"):
        world.ledger.spend(E.TREASURY_MAIN, "TAO", 1, world.ref(), " ", "y")
    with pytest.raises(E.EscrowError, match="names its authority"):
        world.ledger.spend(E.TREASURY_MAIN, "TAO", 1, world.ref(), "infrastructure", "")
    world.ledger.spend(E.TREASURY_MAIN, "TAO", TAO // 2, world.ref(), "infrastructure", "decision-7")
    book = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock)
    statement = book.statement("2026-11", "2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert statement["spending"]["usd_micro"] == {"infrastructure": 200 * MICRO, "seeded-jobs": 800 * MICRO}
    assert statement["net_usd_micro"] == 3600 * MICRO
    assert statement["display_currency"] == "USD" and statement["ledger_head"] == world.ledger.head_hash()
    body = {key: value for key, value in statement.items() if key != "sha256"}
    from roa.common.canonical import hash_canonical

    assert hash_canonical(body) == statement["sha256"]
    text = T.statement_text(statement)
    assert "job-tax" in text and "200.00" in text and "Holdings" in text


def test_everything_but_tao_and_own_alpha_is_queued_for_conversion() -> None:
    world = make_world(params=LOW_LEVY)
    world.oracle.set("ALPHA:9", 3 * MICRO)
    world.ledger.deposit(E.party(world.addr("ann")), "ALPHA:9", 1000 * TAO, world.ref())
    world.market.post_job(world.job("ann", "job-a", asset="ALPHA:9", budget_units=1000 * TAO))
    world.market.bid(world.bid("bob", "job-a"))
    world.award_to("ann", "job-a", "bob")  # WIRE2: open job awarded at bid close
    world.market.deliver(world.delivery("bob", "job-a"))
    world.market.accept(world.acceptance("ann", "job-a"))
    assert world.market.status("job-a") == M.STATUS_ACCEPTED  # FIX-L (an owner ruling): a BUYER-checked job: the buyer's acceptance IS the mark; settled at once
    world.market.settle("job-a")
    world.ledger.deposit(E.TREASURY_MISSION, "ALPHA:77", 10 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    book = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock)
    assert book.keeps("TAO") and book.keeps("ALPHA:77") and not book.keeps("ALPHA:9")
    queue = book.conversion_queue()
    assert queue == [
        {
            "instruction": "convert-to-TAO",
            "account": "treasury:tax",
            "asset": "ALPHA:9",
            "units": 50 * TAO,
            "amount": "50.000000000",
            "signed": False,
        }
    ]
    world.ledger.record_conversion(E.TREASURY_TAX, "ALPHA:9", 50 * TAO, "TAO", 360_000_000, world.ref())
    assert book.conversion_queue() == []
    swaps = book.conversions("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert swaps == {
        "count": 1,
        "value_before_usd_micro": 150 * MICRO,
        "value_after_usd_micro": 144 * MICRO,
        "slippage_usd_micro": 6 * MICRO,
    }


# ---------------------------------------------------------------------------
# the penalty ladder P0-P4 (CANONICAL-V3 rows 7-9)
# ---------------------------------------------------------------------------


def _book(world, owner=None, bench=False, clusters=0):
    owner = owner or throwaway_keypair()
    seats = {"verifiers": [], "council": [], "judges": []}
    keys = {}
    if bench:
        for role, count in (("verifiers", 7), ("council", 5), ("judges", 5)):
            for index in range(count):
                key = throwaway_keypair()
                keys[f"{role}{index}"] = key
                seats[role].append(key.ss58_address)
    book = P.PenaltyBook(
        netuid=NETUID,
        params=world.params,
        desk=world.desk,
        owner_address=owner.ss58_address,
        clock=world.clock,
        key_type_of=world.members.key_type_of,
        verifiers=seats["verifiers"],
        council=seats["council"],
        tier_s_judges=seats["judges"],
        clusters=clusters,
    )
    book.keys = keys
    return book, owner


def _appeal(world, name, decision_id, stage=P.STAGE_RECOMPUTE):
    record = {
        "schema": P.APPEAL_SCHEMA,
        "netuid": NETUID,
        "decision_id": decision_id,
        "member": world.addr(name),
        "stage": stage,
        "grounds_sha256": H,
        "appeal_utc": world.clock.now,
    }
    return S.seal(record, S.DOMAIN_APPEAL, world.keys[name]).to_dict()


def _review(world, key, decision_id, outcome):
    record = {
        "schema": P.REVIEW_SCHEMA,
        "netuid": NETUID,
        "decision_id": decision_id,
        "outcome": outcome,
        "reasons_sha256": H,
        "review_utc": world.clock.now,
    }
    return S.seal(record, S.DOMAIN_PENALTY, key).to_dict()


def _endorse(key, decision_id, role):
    record = {"schema": P.ENDORSE_SCHEMA, "netuid": NETUID, "decision_id": decision_id, "role": role, "endorse_utc": "2026-11-13T00:00:00Z"}
    return S.seal(record, S.DOMAIN_PENALTY, key).to_dict()


def _endorse_fully(book, decision):
    if decision.step < P.P2:
        return decision  # P0/P1 take effect at once
    for index in range(P.VERIFIERS_NEEDED[decision.step]):
        book.endorse(_endorse(book.keys[f"verifiers{index}"], decision.decision_id, "verifier"))
    last = None
    for index in range(P.COUNCIL_NEEDED.get(decision.step, 0)):
        last = book.endorse(_endorse(book.keys[f"council{index}"], decision.decision_id, "council"))
    return book.get(decision.decision_id) if last is None else last


def test_before_the_bench_is_seated_only_p0_and_p1_exist() -> None:
    world = make_world()
    book, _ = _book(world)
    bob = world.addr("bob")
    first = book.decide(bob, P.OFFENCE_NON_DELIVERY, H, "2026-11-13", job_ids=["j2", "j1", "j1"])
    assert (first.name, first.weight_factor_bp, first.end_day, first.status) == ("P0", 10000, None, P.STATUS_IN_FORCE)
    assert first.job_ids == ("j1", "j2") and first.decision_id == "P-000001"
    second = book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-14", job_ids=["j3"])
    assert second.name == "P1" and book.voided_jobs() == ["j3"]  # P1 voids the job's credit
    for day in ("2026-11-15", "2026-11-16"):
        assert book.decide(bob, P.OFFENCE_JUNK, H, day).name == "P1"  # capped: no bench, no Council
    assert book.decide(world.addr("cy"), P.OFFENCE_FORGED_EVIDENCE, H, "2026-11-13").name == "P1"
    assert book.standing("2026-11-20") == {}  # P0/P1 do not cut weight
    record = S.open_signed(book.records()[0], S.DOMAIN_PENALTY, signer=world.desk.ss58_address)
    assert record["decision_id"] == "P-000001" and record["evidence_sha256"] == H and "bond_slash_bp" not in record


def test_with_a_bench_the_ladder_climbs_to_p4_and_p3_p4_need_verifiers_and_council() -> None:
    world = make_world()
    book, owner = _book(world, bench=True)
    bob = world.addr("bob")
    steps = [book.decide(bob, P.OFFENCE_JUNK, H, f"2026-11-{13 + n}") for n in range(2)]
    assert [d.name for d in steps] == ["P0", "P1"]
    p2 = book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-15")
    assert p2.name == "P2" and p2.status == P.STATUS_PROPOSED and book.standing("2026-11-15") == {}
    p2 = _endorse_fully(book, p2)
    assert p2.status == P.STATUS_IN_FORCE and (p2.weight_factor_bp, p2.end_day) == (5000, "2026-11-29")
    assert book.standing("2026-11-15") == {bob: 5000}
    p3 = book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-16")
    assert p3.name == "P3"
    book.endorse(_endorse(book.keys["verifiers0"], p3.decision_id, "verifier"))
    book.endorse(_endorse(book.keys["verifiers1"], p3.decision_id, "verifier"))
    book.endorse(_endorse(book.keys["verifiers2"], p3.decision_id, "verifier"))
    assert book.get(p3.decision_id).status == P.STATUS_PROPOSED  # 3 Verifiers are not enough: Council 3-of-5 too
    p3 = _endorse_fully(book, p3)
    assert p3.status == P.STATUS_IN_FORCE and (p3.weight_factor_bp, p3.end_day) == (0, "2026-12-16")
    p4 = _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-17"))
    assert (p4.name, p4.weight_factor_bp, p4.end_day) == ("P4", 0, None)
    assert book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-18").name == "P4"  # the ladder ends at exclusion
    with pytest.raises(P.PolicingError, match="owner key never countersigns"):
        book.endorse(_endorse(owner, p4.decision_id, "council"))
    stranger = throwaway_keypair()
    with pytest.raises(P.PolicingError, match="does not hold that seat"):
        book.endorse(_endorse(stranger, book.decisions()[-1].decision_id, "verifier"))


def test_entry_steps_and_the_lookback() -> None:
    world = make_world()
    book, _ = _book(world, bench=True)
    assert book.decide(world.addr("ann"), P.OFFENCE_SELF_DEALING, H, "2026-11-13").name == "P1"
    assert book.decide(world.addr("bob"), P.OFFENCE_FORGED_EVIDENCE, H, "2026-11-13").name == "P2"
    cy = world.addr("cy")
    assert book.decide(cy, P.OFFENCE_LIVENESS, H, "2026-01-01").name == "P0"
    assert book.decide(cy, P.OFFENCE_LIVENESS, H, "2026-11-13").name == "P0"  # more than 90 days later
    with pytest.raises(P.PolicingError, match="unknown offence"):
        book.decide(cy, "rudeness", H, "2026-11-13")
    with pytest.raises(P.PolicingError, match="hash of its evidence"):
        book.decide(cy, P.OFFENCE_LIVENESS, "nope", "2026-11-13")
    with pytest.raises(P.PolicingError, match="YYYY-MM-DD"):
        book.decide(cy, P.OFFENCE_LIVENESS, H, "13/11/2026")


def test_bonds_are_frozen_never_seized() -> None:
    world = make_world()
    book, _ = _book(world, bench=True)
    bob = world.addr("bob")
    world.fund("bob", 1)
    world.ledger.post_bond(bob, "TAO", TAO // 10)
    before = world.ledger.balance(E.bond(bob), "TAO")
    decision = _endorse_fully(book, book.decide(bob, P.OFFENCE_FORGED_EVIDENCE, H, "2026-11-13"))
    assert decision.name == "P2" and book.frozen_bonds("2026-11-14") == [bob]
    assert book.frozen_bonds("2026-11-27") == []  # the sanction ended: the bond is free again
    assert not hasattr(book, "execute_slash") and not hasattr(book, "due_slashes")
    assert world.ledger.balance(E.bond(bob), "TAO") == before
    assert world.ledger.balance(E.TREASURY_PENALTIES, "TAO") == 0
    assert all(d.to_dict()["bond_seized"] is False for d in book.decisions())
    assert book.summary("2026-11-01", "2026-12-01")["bonds_seized"] == 0


def test_stage_one_recompute_is_answered_by_the_record_key_never_by_the_owner() -> None:
    world = make_world()
    book, owner = _book(world)
    bob = world.addr("bob")
    first = book.decide(bob, P.OFFENCE_SELF_DEALING, H, "2026-11-13")
    with pytest.raises(P.PolicingError, match="only the penalised member"):
        book.appeal(_appeal(world, "ann", first.decision_id))
    book.appeal(_appeal(world, "bob", first.decision_id))
    assert book.get(first.decision_id).status == P.STATUS_UNDER_APPEAL
    assert book.frozen_bonds("2026-11-13") == [bob]  # frozen while the appeal runs
    with pytest.raises(P.PolicingError, match="not open to appeal"):
        book.appeal(_appeal(world, "bob", first.decision_id))
    with pytest.raises(P.PolicingError, match="never decided by the owner key"):
        book.review(_review(world, owner, first.decision_id, P.OUTCOME_OVERTURN))
    with pytest.raises(P.PolicingError, match="uphold or overturn"):
        book.review(_review(world, world.desk, first.decision_id, "maybe"))
    updated = book.review(_review(world, world.desk, first.decision_id, P.OUTCOME_OVERTURN))
    assert updated.status == P.STATUS_OVERTURNED and book.voided_jobs() == []
    # An overturned decision does not count as a prior offence.
    assert book.decide(bob, P.OFFENCE_NON_DELIVERY, H, "2026-11-14").name == "P0"
    with pytest.raises(P.PolicingError, match="not under appeal"):
        book.review(_review(world, world.desk, first.decision_id, P.OUTCOME_UPHOLD))


def test_stage_two_review_needs_three_seated_verifiers_and_stage_three_a_jury_of_seven() -> None:
    world = make_world()
    book, owner = _book(world, bench=True, clusters=21)
    bob = world.addr("bob")
    for day in ("2026-11-10", "2026-11-11", "2026-11-12"):
        _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, day))
    p3 = _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-13"))
    assert p3.name == "P3"
    with pytest.raises(P.PolicingError, match="P3/P4 only|follows an upheld Review"):
        book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_FINAL))
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))
    v = [book.keys[f"verifiers{i}"] for i in range(7)]
    with pytest.raises(P.PolicingError, match="needs 3 distinct signed votes"):
        book.review([_review(world, v[0], p3.decision_id, P.OUTCOME_UPHOLD)])
    with pytest.raises(P.PolicingError, match="never decided by the owner key"):
        book.review([_review(world, owner, p3.decision_id, P.OUTCOME_UPHOLD)])
    upheld = book.review([_review(world, key, p3.decision_id, P.OUTCOME_UPHOLD) for key in v[:3]])
    assert upheld.status == P.STATUS_UPHELD
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_FINAL))
    with pytest.raises(P.PolicingError, match="needs 7 distinct signed votes"):
        book.review([_review(world, key, p3.decision_id, P.OUTCOME_OVERTURN) for key in v[:6]])
    votes = [_review(world, key, p3.decision_id, P.OUTCOME_OVERTURN if i < 4 else P.OUTCOME_UPHOLD) for i, key in enumerate(v)]
    assert book.review(votes).status == P.STATUS_OVERTURNED  # 4 of 7 overturn


def test_no_jury_until_21_clusters_and_the_owner_never_sits() -> None:
    world = make_world()
    book, _ = _book(world, bench=True, clusters=20)
    bob = world.addr("bob")
    for day in ("2026-11-10", "2026-11-11", "2026-11-12"):
        _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, day))
    p3 = _endorse_fully(book, book.decide(bob, P.OFFENCE_JUNK, H, "2026-11-13"))
    assert p3.name == "P3"
    book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_REVIEW))
    book.review([_review(world, book.keys[f"verifiers{i}"], p3.decision_id, P.OUTCOME_UPHOLD) for i in range(3)])
    with pytest.raises(P.PolicingError, match="no jury until 21"):
        book.appeal(_appeal(world, "bob", p3.decision_id, P.STAGE_FINAL))
    owner = throwaway_keypair()
    with pytest.raises(P.PolicingError, match="may not sit"):
        P.PenaltyBook(NETUID, world.params, world.desk, owner.ss58_address, world.clock, world.members.key_type_of, verifiers=[owner.ss58_address])


def test_recompute_window_is_30_days() -> None:
    world = make_world()
    book, _ = _book(world)
    first = book.decide(world.addr("bob"), P.OFFENCE_SELF_DEALING, H, "2026-11-13")
    assert first.appeal_until_utc == "2026-12-13T00:00:00Z"
    world.clock.now = "2026-12-13T00:00:01Z"
    with pytest.raises(P.PolicingError, match="window has closed"):
        book.appeal(_appeal(world, "bob", first.decision_id))


def test_incidents_from_the_marketplace_become_one_decision_per_member_and_offence() -> None:
    world = make_world()
    book, _ = _book(world)
    bob, cy = world.addr("bob"), world.addr("cy")
    incidents = [
        M.Incident(M.INCIDENT_NON_DELIVERY, bob, "j1", "2026-11-13T01:00:00Z", H),
        M.Incident(M.INCIDENT_NON_DELIVERY, bob, "j2", "2026-11-13T02:00:00Z", H),
        M.Incident(M.INCIDENT_JUNK, cy, "j3", "2026-11-13T03:00:00Z", H),
        M.Incident(M.INCIDENT_JUNK, cy, "j4", "2026-11-12T03:00:00Z", H),  # another day
    ]
    decisions = book.decide_incidents(incidents, "2026-11-13")
    assert sorted((d.member, d.offence, d.job_ids) for d in decisions) == sorted(
        [(bob, "non-delivery", ("j1", "j2")), (cy, "junk-delivery", ("j3",))]
    )
    summary = book.summary("2026-11-01", "2026-12-01")
    assert summary == {"decisions": 2, "by_step": {"P0": 2}, "by_offence": {"junk-delivery": 1, "non-delivery": 1}, "overturned": 0, "bonds_seized": 0}
    assert len(book.decisions_root()) == 64 and book.decisions_root() != "0" * 64
    empty, _ = _book(world)
    assert empty.decisions_root() == "0" * 64


def test_the_validator_cannot_be_the_owner_key() -> None:
    world = make_world()
    with pytest.raises(P.PolicingError, match="cannot be the owner key"):
        _book(world, owner=world.desk)


# ---------------------------------------------------------------------------
# the owner's oversight of the operator
# ---------------------------------------------------------------------------


def _epoch(day, published="aa", recomputed="aa", chain="aa", before=True):
    full = lambda x: None if x is None else x * 32  # noqa: E731
    return P.EpochReport(day, full(published), full(recomputed), full(chain), before)


def test_a_clean_month_needs_no_action() -> None:
    review = P.check_operator(
        [_epoch("2026-11-01"), _epoch("2026-11-02")],
        P.Repayment("2026-10", 300 * MICRO, 300 * MICRO, "2026-11-05"),
        ["Weights"],
        launch_params(),
        today="2026-11-13",
    )
    assert review.action == P.ACTION_NONE and review.findings == () and review.instruction is None


def test_weights_that_differ_from_the_published_vector_lead_to_proxy_removal_instruction() -> None:
    review = P.check_operator(
        [_epoch("2026-11-01", chain="bb"), _epoch("2026-11-02", recomputed="cc")],
        None,
        ["Weights"],
        launch_params(),
        today="2026-11-13",
        validator_hotkey="VALIDATOR",
        operator_address="OPERATOR",
    )
    assert review.action == P.ACTION_REMOVE_PROXY
    assert [item["code"] for item in review.findings] == [P.FINDING_WEIGHTS_DIFFER, P.FINDING_NOT_REPRODUCIBLE]
    assert review.instruction["signed"] is False and review.instruction["delegate"] == "OPERATOR"
    assert review.to_dict()["instruction"]["call"] == "Proxy.remove_proxy"


def test_missed_epochs_late_evidence_late_repayment_and_wide_proxy() -> None:
    params = launch_params()
    two_missed = [_epoch("2026-11-01", chain=None), _epoch("2026-11-02", chain=None), _epoch("2026-11-03", before=False)]
    review = P.check_operator(two_missed, None, ["Weights"], params, today="2026-11-13")
    assert review.action == P.ACTION_NOTICE
    assert [item["code"] for item in review.findings] == [P.FINDING_EVIDENCE_LATE, P.FINDING_MISSED_EPOCHS]
    six_missed = [_epoch(f"2026-11-{n:02d}", chain=None) for n in range(1, 7)]
    assert P.check_operator(six_missed, None, ["Weights"], params, today="2026-11-13").action == P.ACTION_REMOVE_PROXY

    owed = P.Repayment("2026-10", 300 * MICRO, 100 * MICRO)
    assert P.check_operator([], owed, ["Weights"], params, today="2026-11-10").action == P.ACTION_NONE  # due day itself
    late = P.check_operator([], owed, ["Weights"], params, today="2026-11-20")
    assert late.action == P.ACTION_NOTICE and "10 day(s) late" in late.findings[0]["detail"]
    very_late = P.check_operator([], owed, ["Weights"], params, today="2026-12-20")
    assert very_late.action == P.ACTION_REMOVE_PROXY
    december = P.Repayment("2026-12", 300 * MICRO, 0)
    assert "2027-01-10" in P.check_operator([], december, ["Weights"], params, today="2027-01-11").findings[0]["detail"]

    wide = P.check_operator([], None, ["Weights", "Any"], params, today="2026-11-13")
    assert wide.action == P.ACTION_REMOVE_PROXY and "Any" in wide.findings[0]["detail"]


# ---------------------------------------------------------------------------
# the split vector
# ---------------------------------------------------------------------------


def test_split_vector_form_and_chain_limits() -> None:
    target = SP.SplitVector.of((0, 0, 1500, 3500, 5000))
    assert target.chain_limit_breaks() == []
    assert target.text() == "[burn 0.00%, recycle 0.00%, owner 15.00%, validator 35.00%, miner 50.00%]"
    assert target.decimals() == ["0.0000", "0.0000", "0.1500", "0.3500", "0.5000"]
    assert target.to_dict() == {"burn_bp": 0, "recycle_bp": 0, "owner_bp": 1500, "validator_bp": 3500, "miner_bp": 5000}
    assert SP.SplitVector.of(SP.CHAIN_DEFAULT_BP).chain_limit_breaks() == []
    assert SP.SplitVector.of((2000, 2000, 3400, 0, 2600)).chain_limit_breaks() == [
        "owner above 33%", "miner below 33%", "burn + recycle above 33%",
    ]  # fmt: skip
    assert SP.SplitVector.of((0, 0, 0, 5100, 4900)).chain_limit_breaks() == ["validator above 50%"]
    with pytest.raises(SP.SplitError, match="add up to 10000"):
        SP.SplitVector(0, 0, 1500, 3500, 4000)
    with pytest.raises(SP.SplitError, match="whole number"):
        SP.SplitVector(0, 0, 1500, 3500.0, 5000)  # type: ignore[arg-type]
    with pytest.raises(SP.SplitError, match="five parts"):
        SP.SplitVector.of((1, 2, 3))  # type: ignore[arg-type]


def test_root_baseline_formula() -> None:
    assert SP.V0 == Fraction(53739, 131070)  # half of what the default owner part (11796/65535) leaves
    assert SP.root_baseline(1000, 0) == SP.V0
    assert SP.root_baseline(1000, 1000) == SP.V0 / 2
    assert SP.root_baseline(989_624, 170_000) < Fraction(35, 100)
    assert SP.root_baseline(989_624, 160_000) > Fraction(35, 100)
    with pytest.raises(SP.SplitError):
        SP.root_baseline(0, 0)
    with pytest.raises(SP.SplitError):
        SP.root_baseline(-1, 5)


END_STATE = replace(launch_params(), split_target_bp=(0, 0, 1500, 3500, 5000))  # CANONICAL-V3 row 2 end state


def test_target_is_refused_on_day_one_and_the_closest_valid_vector_is_proposed() -> None:
    params = END_STATE
    plan = SP.plan_split(params, root_term=989_624, alpha_issued=20_000)
    assert plan.target_allowed is False
    assert plan.baseline == SP.V0 * Fraction(989_624, 1_009_624)
    assert plan.floor_validator_bp == 4069  # baseline 40.188% plus the 0.50 point margin, strictly above
    assert plan.proposed.as_tuple() == (0, 0, 1500, 4069, 4431)
    assert plan.proposed.chain_limit_breaks() == []
    assert plan.proposed.miner_bp > plan.proposed.validator_bp  # miners stay the largest part
    assert plan.alpha_needed > 150_000
    out = plan.to_dict()
    assert out["signed"] is False and out["baseline_percent"] == "40.188"
    # Root is paid the baseline off the top: the subnet's own validator side keeps the rest.
    assert out["root_paid_percent"] == "40.188"
    assert out["proposed_validator_net_percent"] == "0.502"
    assert out["target_validator_net_percent"] == "0.000"  # 35% is below the baseline today: nothing would be left
    assert out["call"] == "AdminUtils.sudo_set_subnet_emission_weights" and out["rate_limit_blocks"] == 50400
    assert "off the top" in out["notes"][-1]
    assert out["command"] == "btcli subnets emission set --netuid <NETUID> --owner 0.1500 --validator 0.4069 --miner 0.4431"
    assert "not above the root baseline" in out["notes"][0]


def test_target_is_allowed_once_enough_alpha_is_issued() -> None:
    params = END_STATE
    need = SP.alpha_needed_for(3500, params.split_margin_bp, 989_624)
    before = SP.plan_split(params, 989_624, need - 2)
    after = SP.plan_split(params, 989_624, need + 1)
    assert before.target_allowed is False and before.alpha_needed == 2
    assert after.target_allowed is True and after.proposed == after.target and after.alpha_needed == 0
    # Even when the target clears the gate, the validator side's net part is only the margin.
    assert after.to_dict()["target_validator_net_percent"] == "0.500"
    assert SP.validator_net(3500, Fraction(20, 100)) == Fraction(15, 100)
    assert SP.validator_net(3500, Fraction(40, 100)) == 0
    assert after.to_dict()["command"].endswith("--owner 0.1500 --validator 0.3500 --miner 0.5000")
    burning = SP.SplitVector.of((500, 300, 1500, 4200, 3500))
    assert SP.command_text(burning, netuid="12") == (
        "btcli subnets emission set --netuid 12 --burn 0.0500 --recycle 0.0300 --owner 0.1500 --validator 0.4200 --miner 0.3500"
    )
    assert SP.alpha_needed_for(4200, 50, 989_624) == 0  # a part above 41% plus margin is always clear


def test_split_plan_keeps_miners_at_the_chain_minimum() -> None:
    params = replace(launch_params(), split_target_bp=(0, 0, 3300, 3400, 3300))
    plan = SP.plan_split(params, root_term=1000, alpha_issued=0)  # baseline 41%
    assert plan.proposed.validator_bp == 4151
    assert plan.proposed.miner_bp == 3300 and plan.proposed.owner_bp == 2549
    assert "owner part was lowered" in plan.notes[0]
