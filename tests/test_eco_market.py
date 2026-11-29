"""The job marketplace: posting, bids, award, delivery, acceptance, settlement."""

from __future__ import annotations

import pytest

from _eco_util import H, NETUID, TAO, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S
from roa.economy.members import Member, MemberError, Members
from roa.economy.oracle import MICRO

# ---------------------------------------------------------------------------
# members
# ---------------------------------------------------------------------------


def test_members_list_and_related_parties() -> None:
    world = make_world(coldkeys={"bob": "ann"}, groups={"cy": "farm-1", "dee": "farm-1"})
    ann, bob, cy, dee = (world.addr(name) for name in ("ann", "bob", "cy", "dee"))
    members = world.members
    assert len(members) == 4 and ann in members
    assert [member.uid for member in members] == [1, 2, 3, 4]
    assert members.related(ann, ann) == "same-hotkey"
    assert members.related(ann, bob) == "same-coldkey"
    assert members.related(cy, dee) == "same-operator-group"
    assert members.related(ann, cy) is None
    outsider = throwaway_keypair().ss58_address
    assert members.related(ann, outsider) is None
    assert members.related(members.get(ann).coldkey, ann) == "same-coldkey"  # a payer that is a member's coldkey
    assert members.key_type_of(outsider) is None and members.key_type_of(ann) == "sr25519"
    assert Members.from_list(members.to_list()).to_list() == members.to_list()
    with pytest.raises(MemberError, match="listed twice"):
        members.add(members.get(ann))
    with pytest.raises(MemberError, match="uid 1 is listed twice"):
        members.add(Member(uid=1, hotkey=outsider, coldkey=outsider))
    with pytest.raises(MemberError):
        Member(uid=-1, hotkey=ann, coldkey=ann)
    with pytest.raises(MemberError):
        Member.from_dict({"uid": 1})


# ---------------------------------------------------------------------------
# the whole cycle
# ---------------------------------------------------------------------------


def test_a_job_from_posting_to_settlement_with_tax() -> None:
    world = make_world()
    world.fund("ann", 10)
    settled = world.trade("ann", "bob", "job-1", budget_tao=2)
    assert settled.gross_units == 2 * TAO
    assert settled.gross_usd_micro == 800 * MICRO
    assert settled.tax_usd_micro == 80 * MICRO  # CANONICAL-V3: 10% job levy
    assert settled.quality_bp == 10000
    assert settled.credit_to == world.addr("ann") and settled.supplier == world.addr("bob")
    assert settled.demand_class == "open" and settled.origin == "internal"
    assert settled.settled_day == "2026-11-13"
    assert world.ledger.balance(E.party(world.addr("bob")), "TAO") == 2 * TAO - TAO // 5
    assert world.ledger.balance(E.TREASURY_TAX, "TAO") == TAO // 5
    assert world.market.status("job-1") == M.STATUS_SETTLED
    domains = [item["domain"] for item in world.market.journal()]
    # FIX-L (an owner ruling): world.trade() is a BUYER-checked job: the buyer's whole acceptance IS the mark
    # (quality 10000, no judges' verdict, no appeal window), so no ROA-VERDICT/1 record (DEFS two keys: both turned)
    # + judges v15 S1b: the Desk's receipt follows the job record and the delivery record (market time, value)
    assert domains == ["ROA-JOB/1", "ROA-JOB/1", "ROA-BID/1", "ROA-AWARD/1", "ROA-DELIVERY/1", "ROA-DELIVERY/1",
                       "ROA-ACCEPT/1", "ROA-SETTLE/1"]
    schemas = [S.parse(item).record()["schema"] for item in world.market.journal()]
    assert schemas[1] == M.JOB_RECEIPT_SCHEMA and schemas[5] == M.DELIVERY_RECEIPT_SCHEMA
    receipt = S.open_signed(world.market.journal()[1], S.DOMAIN_JOB, signer=world.market.desk_address)
    assert receipt["posted_value_usd_micro"] == 800 * MICRO and receipt["received_utc"] == "2026-11-13T00:00:00Z"
    settlement = S.open_signed(world.market.journal()[-1], S.DOMAIN_SETTLE, signer=world.market.desk_address)
    assert settlement["tax_units"] == TAO // 5 and settlement["quote"]["usd_micro_per_unit"] == 400 * MICRO
    assert M.SettledJob.from_dict(settled.to_dict()) == settled
    world.ledger.verify()


def test_award_below_budget_refunds_the_difference() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-2", 4))
    world.market.bid(world.bid("bob", "job-2", ask_units=3 * TAO))
    world.market.bid(world.bid("cy", "job-2", ask_units=4 * TAO))
    world.award_to("ann", "job-2", "bob")  # 2 clusters: direct award at bid close
    world.market.deliver(world.delivery("bob", "job-2"))
    world.market.accept(world.acceptance("ann", "job-2"))
    assert world.market.status("job-2") == M.STATUS_ACCEPTED  # FIX-L (an owner ruling): a BUYER-checked job: the buyer's acceptance IS the mark; settled at once
    settled = world.market.settle("job-2")
    assert settled.gross_units == 3 * TAO
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 7 * TAO


# ---------------------------------------------------------------------------
# posting rules
# ---------------------------------------------------------------------------


def test_posting_needs_money_in_escrow_and_a_price() -> None:
    world = make_world()
    with pytest.raises(M.MarketError, match="could not be locked"):
        world.market.post_job(world.job("ann", "job-1"))
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="without a price"):
        world.market.post_job(world.job("ann", "job-1", asset="GAMMA:x"))
    with pytest.raises(M.MarketError, match="below the smallest"):
        world.market.post_job(world.job("ann", "job-1", budget_units=1))
    world.fund("ann", 1000)
    with pytest.raises(M.MarketError, match="above the largest"):
        world.market.post_job(world.job("ann", "job-1", budget_units=500 * TAO))
    assert world.market.open_jobs() == []
    world.market.post_job(world.job("ann", "job-1"))
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "job-1"))
    assert len(world.market.open_jobs()) == 1


@pytest.mark.parametrize(
    "change, message",
    [
        ({"schema": "roa.job/2"}, "job schema"),
        ({"job_id": "bad id"}, "job_id has an unexpected form"),
        ({"demand_class": "gift"}, "demand_class"),
        ({"check": "nobody"}, "check must be"),
        ({"kind": "Review"}, "kind looks like"),
        ({"title": " "}, "title is 1 to"),
        ({"spec_sha256": "xyz"}, "spec_sha256"),
        ({"deadline_utc": "2026-11-12T00:00:00Z"}, "already passed"),
        ({"posted_utc": "2026-11-14T00:00:00Z"}, "in the future"),
        ({"posted_utc": "2026-13-40T00:00:00Z"}, "not a real time"),
        ({"netuid": 5}, "another subnet"),
        ({"origin": "external"}, "internal demand"),
        ({"buyer_ref": "acme"}, "open job has no buyer_ref"),
        ({"referrer": "x"}, "referrer must be null"),
        ({"budget_units": 0}, "more than zero"),
        ({"asset": "BTC"}, "unknown asset"),
    ],
)
def test_posting_refuses_bad_records(change: dict, message: str) -> None:
    world = make_world()
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match=message):
        world.market.post_job(world.job("ann", "job-1", **change))
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO


def test_unknown_or_missing_fields_and_wrong_signer_are_refused() -> None:
    world = make_world()
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="unknown fields: extra"):
        world.market.post_job(world.job("ann", "job-1", extra=1))
    forged = world.job("ann", "job-1", poster=world.addr("bob"))  # ann signs a record that names bob
    with pytest.raises(M.MarketError, match="poster did not sign it"):
        world.market.post_job(forged)
    bid_as_job = S.seal({"poster": world.addr("ann")}, S.DOMAIN_BID, world.keys["ann"]).to_dict()
    with pytest.raises(M.MarketError, match="not for ROA-JOB/1"):
        world.market.post_job(bid_as_job)
    with pytest.raises(M.MarketError, match="exactly"):
        world.market.post_job({"schema": "roa.signed/1"})


def test_external_demand_is_computed_not_claimed_and_may_name_a_referrer() -> None:
    world = make_world(outsiders=("zed",))
    world.fund("zed", 10)
    with pytest.raises(M.MarketError, match="external demand"):
        world.market.post_job(world.job("zed", "job-x", origin="internal"))
    with pytest.raises(M.MarketError, match="referrer must be a member"):
        world.market.post_job(world.job("zed", "job-x", origin="external", referrer=throwaway_keypair().ss58_address))
    world.market.post_job(world.job("zed", "job-x", origin="external", referrer=world.addr("ann")))
    with pytest.raises(M.MarketError, match="related parties"):
        world.market.bid(world.bid("ann", "job-x"))  # the referrer cannot also be the supplier
    world.market.bid(world.bid("bob", "job-x"))
    world.award_to("zed", "job-x", "bob")
    world.market.deliver(world.delivery("bob", "job-x"))
    world.market.accept(world.acceptance("zed", "job-x"))
    assert world.market.status("job-x") == M.STATUS_ACCEPTED  # FIX-L (an owner ruling): a BUYER-checked job: the buyer's acceptance IS the mark; settled at once
    settled = world.market.settle("job-x")
    assert settled.origin == "external" and settled.credit_to == world.addr("ann")

    world.market.post_job(world.job("zed", "job-y", origin="external"))
    world.market.bid(world.bid("bob", "job-y"))
    world.award_to("zed", "job-y", "bob")
    world.market.deliver(world.delivery("bob", "job-y"))
    world.market.accept(world.acceptance("zed", "job-y"))
    assert world.market.status("job-y") == M.STATUS_ACCEPTED  # FIX-L (an owner ruling): a BUYER-checked job: the buyer's acceptance IS the mark; settled at once
    assert world.market.settle("job-y").credit_to is None  # no referrer: nobody earns demand credit


def test_an_outside_payer_that_is_a_members_coldkey_cannot_name_that_member() -> None:
    world = make_world()
    cold = throwaway_keypair()
    world.keys["cold"] = cold
    # rebuild ann's membership so that her coldkey is the outside payer
    ann = world.members.get(world.addr("ann"))
    world.members._by_hotkey[ann.hotkey] = Member(uid=ann.uid, hotkey=ann.hotkey, coldkey=cold.ss58_address)
    world.fund("cold", 5)
    with pytest.raises(M.MarketError, match="related member as referrer"):
        world.market.post_job(world.job("cold", "job-c", origin="external", referrer=ann.hotkey))
    world.market.post_job(world.job("cold", "job-c", origin="external"))
    with pytest.raises(M.MarketError, match="related parties cannot trade"):
        world.market.bid(world.bid("ann", "job-c"))


def test_vetted_jobs_need_the_listed_address() -> None:
    world = make_world(vetted={"acme": "ann"})
    world.fund("ann", 10)
    world.fund("bob", 10)
    with pytest.raises(M.MarketError, match="names its buyer_ref"):
        world.market.post_job(world.job("ann", "job-v", demand_class="vetted"))
    with pytest.raises(M.MarketError, match="not the listed address"):
        world.market.post_job(world.job("bob", "job-v", demand_class="vetted", buyer_ref="acme"))
    world.market.post_job(world.job("ann", "job-v", demand_class="vetted", buyer_ref="acme"))
    assert world.market.job_record("job-v")["demand_class"] == "vetted"


# ---------------------------------------------------------------------------
# bids and awards
# ---------------------------------------------------------------------------


def test_bid_rules() -> None:
    world = make_world(coldkeys={"bob": "ann"}, groups={"cy": "g", "dee": "g"}, outsiders=("zed",))
    world.fund("ann", 10)
    world.fund("cy", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    with pytest.raises(M.MarketError, match="same-hotkey"):
        world.market.bid(world.bid("ann", "job-1"))
    with pytest.raises(M.MarketError, match="same-coldkey"):
        world.market.bid(world.bid("bob", "job-1"))
    with pytest.raises(M.MarketError, match="only a member may supply"):
        world.market.bid(world.bid("zed", "job-1"))
    with pytest.raises(M.MarketError, match="ask_units must be between"):
        world.market.bid(world.bid("cy", "job-1", ask_units=3 * TAO))
    with pytest.raises(M.MarketError, match="another version of the job"):
        world.market.bid(world.bid("cy", "job-1", job_sha256=H))
    world.market.bid(world.bid("cy", "job-1"))
    with pytest.raises(M.MarketError, match="already bid"):
        world.market.bid(world.bid("cy", "job-1"))
    world.market.post_job(world.job("cy", "job-2"))
    with pytest.raises(M.MarketError, match="same-operator-group"):
        world.market.bid(world.bid("dee", "job-2"))
    with pytest.raises(M.MarketError, match="unknown job"):
        world.market.status("nope")
    world.clock.now = "2026-11-21T00:00:00Z"
    with pytest.raises(M.MarketError, match="deadline has passed"):
        world.market.bid(world.bid("dee", "job-1"))


def test_award_rules() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    world.market.bid(world.bid("bob", "job-1", ask_units=TAO))
    world.market.bid(world.bid("cy", "job-1"))
    with pytest.raises(M.MarketError, match="only the job's poster"):
        world.market.award(world.award("cy", "job-1", "bob"))
    with pytest.raises(M.MarketError, match="must equal the bid's ask"):
        world.market.award(world.award("ann", "job-1", "bob", award_units=2 * TAO))
    with pytest.raises(M.MarketError, match="names another bid"):
        world.market.award(world.award("ann", "job-1", "bob", bid_sha256=H))
    with pytest.raises(M.MarketError, match="no bid from this supplier"):
        record = world.award("ann", "job-1", "bob", supplier=world.addr("dee"))
        world.market.award(record)
    world.award_to("ann", "job-1", "cy")  # fewer than 3 clusters: the buyer may choose the dearer bid (direct, a = 0.5)
    with pytest.raises(M.MarketError, match="not open"):
        world.market.award(world.award("ann", "job-1", "bob"))
    with pytest.raises(M.MarketError, match="not open for bids"):
        world.market.bid(world.bid("dee", "job-1"))


# ---------------------------------------------------------------------------
# delivery, acceptance, dispute, verdict
# ---------------------------------------------------------------------------


def _awarded(world, check: str = M.CHECK_BUYER, job_id: str = "job-1"):
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", job_id, 2, check=check))
    world.market.bid(world.bid("bob", job_id))
    world.award_to("ann", job_id, "bob")


def test_delivery_rules() -> None:
    world = make_world()
    _awarded(world)
    with pytest.raises(M.MarketError, match="supplier did not sign"):
        world.market.deliver(world.delivery("cy", "job-1", supplier=world.addr("bob")))
    with pytest.raises(M.MarketError, match="only the awarded supplier"):
        world.market.deliver(world.delivery("cy", "job-1"))
    with pytest.raises(M.MarketError, match="names another award"):
        world.market.deliver(world.delivery("bob", "job-1", award_sha256=H))
    with pytest.raises(M.MarketError, match="summary is at most"):
        world.market.deliver(world.delivery("bob", "job-1", summary="x" * 500))
    world.market.deliver(world.delivery("bob", "job-1"))
    with pytest.raises(M.MarketError, match="not waiting for a delivery"):
        world.market.deliver(world.delivery("bob", "job-1"))
    with pytest.raises(M.MarketError, match="not ready to settle"):
        world.market.settle("job-1")


def test_part_acceptance_goes_to_the_judges_and_a_pass_pays_in_full() -> None:
    world = make_world()
    _awarded(world)
    world.market.deliver(world.delivery("bob", "job-1"))
    with pytest.raises(M.MarketError, match="only the job's customer"):
        world.market.accept(world.acceptance("bob", "job-1"))
    with pytest.raises(M.MarketError, match="names another delivery"):
        world.market.accept(world.acceptance("ann", "job-1", delivery_sha256=H))
    world.market.accept(world.acceptance("ann", "job-1", accept_bp=3000))
    assert world.market.status("job-1") == M.STATUS_REVIEW
    with pytest.raises(M.MarketError, match="decided by the judges"):
        world.market.verdict("job-1", 9000, M.METHOD_PROGRAM, H)
    signed = world.market.verdict("job-1", 8000, M.METHOD_JUDGES, H)
    verdict = S.open_signed(signed, S.DOMAIN_VERDICT, signer=world.market.desk_address)
    assert verdict["accept_bp"] == 10000 and verdict["quality_bp"] == 8000
    settled = world.market.settle("job-1")
    assert settled.quality_bp == 8000 and settled.gross_units == 2 * TAO
    # DEFS J1 (a): the panel paid the whole award (money), but only the 30% the customer
    # accepted itself earns credit
    assert settled.credit_bp == 3000 and M.SettledJob.from_dict(settled.to_dict()) == settled


def test_a_supplier_dispute_and_a_failed_verdict_refund_the_buyer_and_report_junk() -> None:
    world = make_world()
    _awarded(world)
    world.market.deliver(world.delivery("bob", "job-1"))
    with pytest.raises(M.MarketError, match="only the two parties"):
        world.market.dispute(world.dispute_record("cy", "job-1"))
    world.market.dispute(world.dispute_record("bob", "job-1"))
    world.market.verdict("job-1", 4999, M.METHOD_JUDGES, H)  # one point under the gate (panel median 50)
    assert world.market.settle("job-1") is None
    assert world.market.status("job-1") == M.STATUS_REFUNDED
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO
    (incident,) = world.market.incidents()
    assert incident.kind == M.INCIDENT_JUNK and incident.member == world.addr("bob")
    assert incident.to_dict()["evidence_sha256"] == H
    assert world.market.settled_jobs() == []


def test_program_and_judges_checked_jobs_need_both_keys() -> None:
    """DEFS two keys (an owner ruling): a program-checked job takes the program's mark AND the customer's
    acceptance; neither alone settles it. (Replaces the old 'verdict, not an acceptance' test.)"""
    world = make_world()
    _awarded(world, check=M.CHECK_PROGRAM)
    world.market.deliver(world.delivery("bob", "job-1"))
    with pytest.raises(M.MarketError, match="checked by program"):
        world.market.verdict("job-1", 10000, M.METHOD_JUDGES, H)
    with pytest.raises(M.MarketError, match="comes from a program or from the judges"):
        world.market.verdict("job-1", 10000, "buyer", H)
    world.market.verdict("job-1", 10000, M.METHOD_PROGRAM, H)
    with pytest.raises(M.MarketError, match="already has its mark"):
        world.market.verdict("job-1", 10000, M.METHOD_PROGRAM, H)
    with pytest.raises(M.MarketError, match="not ready to settle"):
        world.market.settle("job-1")  # the mark alone never moves the customer's money
    world.market.accept(world.acceptance("ann", "job-1"))
    assert world.market.settle("job-1").quality_bp == 10000

    other = make_world()
    _awarded(other, check=M.CHECK_JUDGES)  # FIX-L: the two-key flow is the judges-checked job's (an owner ruling)
    other.market.deliver(other.delivery("bob", "job-1"))
    other.market.accept(other.acceptance("ann", "job-1"))
    with pytest.raises(M.MarketError, match="not ready to settle"):
        other.market.settle("job-1")  # the acceptance alone never sets the mark
    other.market.verdict("job-1", 10000, M.METHOD_JUDGES, H)
    assert other.market.settle("job-1").quality_bp == 10000

def test_silence_is_acceptance_after_the_window() -> None:
    world = make_world()
    _awarded(world)
    world.market.deliver(world.delivery("bob", "job-1"))
    world.clock.now = "2026-11-15T23:59:59Z"
    assert world.market.auto_accept() == []
    world.clock.now = "2026-11-16T00:00:00Z"  # 72 hours after delivery
    assert world.market.auto_accept() == ["job-1"]
    # FIX-L (an owner ruling, FIX-E E-2): on this BUYER-checked job silence is the buyer's acceptance = the mark
    assert world.market.status("job-1") == M.STATUS_ACCEPTED
    with pytest.raises(M.MarketError, match="no delivery waiting for a verdict"):
        world.market.verdict("job-1", 10000, M.METHOD_JUDGES, H)
    settled = world.market.settle("job-1")
    assert settled.quality_bp == 10000


def test_expiry_refunds_and_reports_non_delivery() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-open", 1))
    world.market.post_job(world.job("ann", "job-late", 1))
    world.market.bid(world.bid("bob", "job-late"))
    world.award_to("ann", "job-late", "bob")
    assert world.market.expire() == []
    world.clock.now = "2026-11-20T00:00:01Z"
    with pytest.raises(M.MarketError, match="deadline has passed"):
        world.market.deliver(world.delivery("bob", "job-late"))
    assert world.market.expire() == ["job-open", "job-late"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO
    (incident,) = world.market.incidents()
    assert incident.kind == M.INCIDENT_NON_DELIVERY and incident.member == world.addr("bob")
    assert world.market.expire() == []


# ---------------------------------------------------------------------------
# seeded jobs
# ---------------------------------------------------------------------------


def test_seeded_jobs_are_posted_by_the_desk_paid_by_the_treasury_and_awarded_by_rule() -> None:
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="only the Treasury's job desk"):
        world.market.post_job(world.job("ann", "seed-1", demand_class="seed", check="judges"))
    with pytest.raises(M.MarketError, match="checked by a program or by the judges"):
        world.market.post_job(world.seed_job("seed-1", check="buyer"))
    with pytest.raises(M.MarketError, match="job desk posts seeded jobs only"):
        world.market.post_job(world.job("desk", "seed-1"))
    world.market.post_job(world.seed_job("seed-1", 2))
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == 8 * TAO
    for name in ("ann", "bob", "cy"):
        world.market.bid(world.bid(name, "seed-1", ask_units=TAO))
    draw = world.market.seed_draw("seed-1")
    assert sorted(s for s, _ in draw) == sorted(world.addr(n) for n in ("ann", "bob", "cy"))
    assert [share for _, share in draw] == [6000, 3000, 1000]  # CANONICAL-V3: 0.6 / 0.3 / 0.1
    choice = world.market.seed_award_choice("seed-1")
    assert choice == draw[0][0]  # the Desk never chooses; the public draw does
    winner = next(n for n in ("ann", "bob", "cy") if world.addr(n) == choice)
    before = world.ledger.balance(E.party(world.addr(winner)), "TAO")  # ann holds funds of her own
    for loser in (n for n in ("ann", "bob", "cy") if n != winner):
        with pytest.raises(M.MarketError, match="fixed rule names"):
            world.award_to("desk", "seed-1", loser)
    world.award_to("desk", "seed-1", winner)
    world.market.deliver(world.delivery(winner, "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    settled = world.market.settle("seed-1")
    assert settled.tax_usd_micro == 0  # the Treasury does not tax its own money
    assert settled.credit_to is None  # and nobody earns demand credit from it
    assert settled.supplier == world.addr(winner) and settled.quality_bp == 9000
    assert world.ledger.balance(E.party(world.addr(winner)), "TAO") - before == TAO
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == 9 * TAO  # the unspent TAO came back


def test_seed_award_draw_is_fixed_by_the_public_value() -> None:
    bids = {"a": 5, "b": 5, "c": 9}
    first = M.pick_seed_award(bids, b"\x01" * 32, "job")
    assert first in ("a", "b") and M.pick_seed_award(bids, b"\x01" * 32, "job") == first
    picks = {M.pick_seed_award(bids, bytes([n]) * 32, "job") for n in range(40)}
    assert picks == {"a", "b"}
    with pytest.raises(M.MarketError, match="no bid"):
        M.pick_seed_award({}, b"\x01" * 32, "job")
    with pytest.raises(M.MarketError, match="32 bytes"):
        M.pick_seed_award(bids, b"short", "job")


def test_one_member_cannot_hold_more_seeded_jobs_than_the_cap() -> None:
    from dataclasses import replace

    from roa.economy.params import launch_params

    world = make_world(params=replace(launch_params(), seed_open_awards_cap=1))
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    for job_id in ("seed-1", "seed-2"):
        world.market.post_job(world.seed_job(job_id))
        world.market.bid(world.bid("ann", job_id, ask_units=TAO // 2))
    world.market.bid(world.bid("bob", "seed-2"))
    world.award_to("desk", "seed-1", "ann")  # ann is the only bidder: the draw names ann
    assert world.market.seed_award_choice("seed-2") == world.addr("bob")  # ann is busy, although cheaper
    with pytest.raises(M.MarketError, match="not a seeded job"):
        world.fund("cy", 5)
        world.market.post_job(world.job("cy", "job-n"))
        world.market.seed_award_choice("job-n")


# ---------------------------------------------------------------------------
# audits
# ---------------------------------------------------------------------------


def test_audit_of_a_buyer_accepted_job_changes_what_it_counts_for_not_what_was_paid() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.trade("ann", "bob", "job-1")
    paid = world.ledger.balance(E.party(world.addr("bob")), "TAO")
    world.market.record_audit("job-1", 2000, H)
    (job,) = world.market.settled_jobs()
    assert job.quality_bp == 2000
    assert world.ledger.balance(E.party(world.addr("bob")), "TAO") == paid
    kinds = [(incident.kind, incident.member) for incident in world.market.incidents()]
    assert kinds == [(M.INCIDENT_AUDIT_FAIL, world.addr("bob")), (M.INCIDENT_AUDIT_FAIL, world.addr("ann"))]
    with pytest.raises(M.MarketError, match="already been audited"):
        world.market.record_audit("job-1", 9000, H)

    world.trade("ann", "cy", "job-2")
    world.market.record_audit("job-2", 9000, H)  # a good audit keeps the buyer's own mark
    assert {job.job_id: job.quality_bp for job in world.market.settled_jobs()}["job-2"] == 9000
    assert len(world.market.incidents()) == 2


def test_audit_draw() -> None:
    seed = b"\x05" * 32
    drawn = sum(M.needs_audit(f"job-{n}", seed, 1000) for n in range(2000))
    assert 140 < drawn < 260  # about one in ten
    assert M.needs_audit("job-1", seed, 0) is False
    assert M.needs_audit("job-1", seed, 10000) is True
    assert M.add_hours("2026-12-31T23:00:00Z", 2) == "2027-01-01T01:00:00Z"
    assert NETUID == 77


def test_references_give_each_party_the_hash_its_next_record_names() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    first = world.market.references("job-1")
    assert first["status"] == M.STATUS_OPEN and first["bids"] == {} and first["award_sha256"] is None
    assert first["job_sha256"] == world.market.journal()[0]["payload_sha256"]  # the same hash is in the public journal
    world.market.bid(world.bid("bob", "job-1", ask_units=TAO))
    world.award_to("ann", "job-1", "bob")
    world.market.deliver(world.delivery("bob", "job-1"))
    refs = world.market.references("job-1")
    assert refs["bids"][world.addr("bob")]["ask_units"] == TAO
    # judges v15 S1b: journal()[1] is the Desk's receipt of the job, so the bid and the award follow it
    assert refs["bids"][world.addr("bob")]["bid_sha256"] == world.market.journal()[2]["payload_sha256"]
    assert refs["award_sha256"] == world.market.journal()[3]["payload_sha256"]
    assert refs["delivery_sha256"] == "cd" * 32 and refs["status"] == M.STATUS_DELIVERED


# ---------------------------------------------------------------------------
# WIRE2 (an owner ruling): open jobs close bidding half way; award after close, by draw
# ---------------------------------------------------------------------------


def test_open_award_waits_for_bid_close_and_late_bids_are_refused() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    assert world.bid_close("job-1") == "2026-11-16T12:00:00Z"  # half way 11-13 -> 11-20
    world.market.bid(world.bid("bob", "job-1"))
    with pytest.raises(M.MarketError, match="only after bidding closes"):
        world.market.award(world.award("ann", "job-1", "bob"))
    with pytest.raises(M.MarketError, match="not closed yet"):
        world.market.open_draw("job-1")
    world.clock.now = "2026-11-16T12:00:00Z"
    with pytest.raises(M.MarketError, match="bidding on this job has closed"):
        world.market.bid(world.bid("cy", "job-1"))
    draw = world.market.open_draw("job-1")
    assert draw["direct"] is True and draw["factor_bp"] == 5000 and draw["drawn"] is None
    world.market.award(world.award("ann", "job-1", "bob"))
    assert world.market.status("job-1") == M.STATUS_AWARDED


def test_open_award_with_three_clusters_goes_to_the_drawn_bidder() -> None:
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    for name in ("bob", "cy", "dee"):
        world.market.bid(world.bid(name, "job-1"))
    world.clock.now = world.bid_close("job-1")
    draw = world.market.open_draw("job-1")
    assert draw["direct"] is False and draw["factor_bp"] == 10000 and draw["clusters"] >= 3
    drawn = world.name_of(draw["drawn"])
    for other in (n for n in ("bob", "cy", "dee") if n != drawn):
        with pytest.raises(M.MarketError, match="goes to the drawn bidder"):
            world.market.award(world.award("ann", "job-1", other))
    world.market.award(world.award("ann", "job-1", drawn))
    assert world.market.open_draw("job-1")["awarded"] == world.addr(drawn)
