"""A whole month of the ROA-Economy in memory: no network, no key file, no coin.

    python -m roa.economy demo

runs every part of the mechanism once on an in-memory chain that follows the Null
consensus rules, with throwaway keys, and prints what happened:

    members join, fund escrow and post a bond
    the Treasury seeds jobs; members post their own; an outside payer posts one
    a related pair tries to trade and is refused
    two "independent" members trade only with each other (self-dealing in practice)
    a delivery fails the judges; another supplier never delivers
    the epoch is computed, its evidence is rebuilt from the file alone, the row is
    sent by the operator's proxy, and the chain's payout is read back
    penalties are decided, one is appealed (Recompute stage; never decided by the owner key)
    the Treasury's statement is made in US dollars
    the month's record is signed by the interim record signer (labelled interim) and by the operator, and verified

Nothing here is a forecast. Prices, budgets and marks are made-up round numbers.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from fractions import Fraction
from typing import Any

from roa.common.testing import live_test_settings, throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import nullweights as N
from roa.economy import pipeline as PL
from roa.economy import policing as P
from roa.economy import record as R
from roa.economy import signed as S
from roa.economy import tax as T
from roa.economy.members import Member, Members
from roa.economy.oracle import MICRO, StaticOracle, usd_text
from roa.economy.params import EconomyParams, launch_params
from roa.economy.split import SplitVector, plan_split
from roa.validator.weights import SendRules

NETUID = 7
TAO = 10**9
DAY = "2026-11-20"
EPOCH_DAY = "2026-11-21"  # v3.1: the jobs settled on 2026-11-18 are credited when their 72-hour hold ends (CN-MI13)
MONTH = "2026-11"
#: v15r3: when the demo's seeded jobs are judged: 72 hours and one second before the demo starts its day
#: (2026-11-18T09:00:00Z), so their appeal window has closed when they are settled
JUDGED_UTC = "2026-11-15T08:59:59Z"


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class _Clock:
    def __init__(self, now: str) -> None:
        self.now = now

    def __call__(self) -> str:
        return self.now


class _Stage:
    """Everything the demo needs, wired together."""

    def __init__(self, params: EconomyParams, names: tuple[str, ...]) -> None:
        self.params = params
        self.clock = _Clock("2026-11-18T09:00:00Z")
        self.oracle = StaticOracle({"TAO": 400 * MICRO, f"ALPHA:{NETUID}": 2 * MICRO}, time=self.clock.now)
        self.ledger = E.EscrowLedger(self.oracle, self.clock)
        self.keys = {name: throwaway_keypair() for name in names}
        self.cold = {name: throwaway_keypair().ss58_address for name in names}
        self.cold["bea"] = self.cold["abe"]  # abe and bea are one operator with two hotkeys
        self.validator = throwaway_keypair()
        self.operator = throwaway_keypair()
        self.treasury = throwaway_keypair()
        self.owner = throwaway_keypair()  # interim record signer; never decides an appeal or countersigns a penalty
        self.desk = throwaway_keypair()  # the validator's record key
        self.outside = throwaway_keypair()  # an outside payer, not a member
        self.requester = throwaway_keypair()  # DEFS J2: the seeded tasks' requester (not the Desk key, not a member)
        self.registry = throwaway_keypair()  # DEFS J4: the category signer (signs which categories are open)
        self.members = Members(
            Member(uid=index, hotkey=self.keys[name].ss58_address, coldkey=self.cold[name], admitted_day="2026-11-01")
            for index, name in enumerate(names, start=2)
        )
        self.market = M.Marketplace(
            netuid=NETUID,
            params=params,
            members=self.members,
            ledger=self.ledger,
            oracle=self.oracle,
            desk=self.desk,
            clock=self.clock,
            vetted_buyers={"buyer-001": self.keys["cal"].ss58_address},
            seed_of=lambda job_id: hashlib.sha256(b"demo-round" + job_id.encode()).digest(),
            category_decision=self._category_decision(),
            category_signer=self.registry.ss58_address,
        )
        self.penalties = P.PenaltyBook(
            netuid=NETUID,
            params=params,
            desk=self.desk,
            owner_address=self.owner.ss58_address,
            clock=self.clock,
            key_type_of=self.members.key_type_of,
        )
        self.burn_uid = 10  # a Reserve UID whose stake is burned weekly (CANONICAL-V3 row 11, Option A)
        self.burn_key = throwaway_keypair()
        self.chain = N.FakeNullChain(netuid=NETUID, commit_reveal=False)
        self.chain.register(0, self.validator.ss58_address)
        self.chain.register(1, self.treasury.ss58_address)
        self.chain.register(self.burn_uid, self.burn_key.ss58_address)
        for member in self.members:
            self.chain.register(member.uid, member.hotkey)
        self.chain.stake = {0: 1_000_000}
        self.chain.grant_weights_proxy(self.validator.ss58_address, self.operator.ss58_address)
        self._refs = 0

    def addr(self, name: str) -> str:
        return self.keys[name].ss58_address

    def _category_decision(self) -> dict[str, Any]:
        """DEFS J4: the demo's signed category decision (all six open; demo proof hashes)."""
        record = DEF.category_decision_record(
            NETUID, self.registry.ss58_address, DEF.CATEGORIES, (),
            {c: DEF.checklist_for(c, _h("checklist " + c)) for c in DEF.CATEGORIES}, "2026-11-01T00:00:00Z")
        return S.seal(record, S.DOMAIN_CATEGORIES, self.registry).to_dict()

    def ref(self) -> dict[str, Any]:
        self._refs += 1
        return {"block": 1000 + self._refs, "extrinsic_hash": "0x" + f"{self._refs:064x}"}

    # -- signed records ----------------------------------------------------------

    def post(self, key: Any, job_id: str, budget_tao: int, **over: Any) -> None:
        record = {
            "schema": M.JOB_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": key.ss58_address,
            "referrer": None,
            "demand_class": M.CLASS_OPEN,
            "origin": M.ORIGIN_INTERNAL,
            "buyer_ref": None,
            "kind": "text.summary/1",
            "title": f"Demo job {job_id}",
            "spec_sha256": _h("spec " + job_id),
            "rubric_sha256": _h("rubric " + job_id),
            "asset": "TAO",
            "budget_units": budget_tao * TAO,
            "check": M.CHECK_BUYER,
            # G9 (an owner ruling): bidding stays open >= 24 h and must leave the delivery time before the
            # deadline for a draw, so the demo's jobs run to 11-21 (the late job keeps 11-19, below)
            "deadline_utc": "2026-11-21T12:00:00Z",
            "posted_utc": self.clock.now,
        }
        record.update(over)
        self.market.post_job(S.seal(record, S.DOMAIN_JOB, key).to_dict())

    def bid(self, name: str, job_id: str, ask_units: int | None = None) -> None:
        job = self.market.job_record(job_id)
        record = {
            "schema": M.BID_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "job_sha256": self.market.references(job_id)["job_sha256"],
            "supplier": self.addr(name),
            "ask_units": job["budget_units"] if ask_units is None else ask_units,
            "bid_utc": self.clock.now,
        }
        self.market.bid(S.seal(record, S.DOMAIN_BID, self.keys[name]).to_dict())

    def award(self, key: Any, job_id: str, supplier: str) -> str:
        """DEMOFIX (WIRE2): an open job is awarded only after its bidding closes. The demo
        waits: the clock moves to the job's bid close, the award goes to the DRAWN bidder
        when 3 or more clusters bid (a = 1), else to the named supplier (direct, a = 0.5),
        then the clock is put back so the later steps keep their times and deadlines.
        Seeded and vetted jobs have no bid close and are awarded at once. Returns the
        name of the awarded supplier."""
        close = self.market.bid_close(job_id)
        if self.market.job_record(job_id)["demand_class"] == M.CLASS_SEED:
            # DEFS J6 (a): a seeded / Entrant task takes applications for at least 24 h
            close = M.add_hours(self.market.job_record(job_id)["posted_utc"], 24)
        before = self.clock.now
        if close is not None and before < close:
            self.clock.now = close
        try:
            if close is not None and self.market.job_record(job_id)["demand_class"] == M.CLASS_OPEN:
                draw = self.market.open_draw(job_id)
                if not draw["direct"]:
                    supplier = next(name for name in self.keys if self.addr(name) == draw["drawn"])
            self._award_now(key, job_id, supplier)
        finally:
            self.clock.now = before
        return supplier

    def _award_now(self, key: Any, job_id: str, supplier: str) -> None:
        bid = self.market.references(job_id)["bids"][self.addr(supplier)]
        record = {
            "schema": M.AWARD_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": key.ss58_address,
            "bid_sha256": bid["bid_sha256"],
            "supplier": self.addr(supplier),
            "award_units": bid["ask_units"],
            "award_utc": self.clock.now,
        }
        self.market.award(S.seal(record, S.DOMAIN_AWARD, key).to_dict())

    def deliver(self, name: str, job_id: str) -> None:
        record = {
            "schema": M.DELIVERY_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "supplier": self.addr(name),
            "award_sha256": self.market.references(job_id)["award_sha256"],
            "delivery_sha256": _h("delivery " + job_id),
            "summary": "delivered",
            "delivered_utc": self.clock.now,
        }
        self.market.deliver(S.seal(record, S.DOMAIN_DELIVERY, self.keys[name]).to_dict())

    def accept(self, key: Any, job_id: str) -> None:
        record = {
            "schema": M.ACCEPT_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": key.ss58_address,
            "delivery_sha256": self.market.references(job_id)["delivery_sha256"],
            "accept_bp": 10000,
            "accept_utc": self.clock.now,
        }
        self.market.accept(S.seal(record, S.DOMAIN_ACCEPT, key).to_dict())

    def trade(self, buyer: str, supplier: str, job_id: str, budget_tao: int, **over: Any) -> None:
        key = self.keys[buyer]
        self.post(key, job_id, budget_tao, **over)
        self.bid(supplier, job_id)
        supplier = self.award(key, job_id, supplier)
        self.deliver(supplier, job_id)
        self.accept(key, job_id)
        # FIX-H (NC-F6 demo): no judges' verdict here. These jobs are buyer-checked: the buyer's acceptance IS the
        # mark (an owner ruling), so they settle at once. A judges' verdict would open the 72 h appeal
        # window and the demo would then settle inside it (refused, v15r3).
        self.market.settle(job_id)


def run_demo(params: EconomyParams | None = None) -> dict[str, Any]:
    """Run the month and return everything worth showing (plain data, JSON-ready)."""
    params = params or launch_params()
    # FIX ROUND 2 (an owner ruling): the demo runs the real mechanism, so it runs under the real gate.
    # Parameters that break the 0.85 budget are refused before anything is staged
    # (pipeline.run_epoch would refuse them again at step 8).
    from roa.economy.invariant import require_combined_invariant

    require_combined_invariant(params)
    names = ("abe", "bea", "cal", "dov", "eli", "fay", "gus", "hal")
    stage = _Stage(params, names)
    events: list[str] = []

    # v15r3 (judges audit V15R2 F1): a first verdict of the judges is settled only after its 72 hour appeal
    # window. The demo does not skip the wait: it starts at JUDGED_UTC (72 hours and one second before its
    # day), funds the escrow and posts, delivers and judges its three seeded jobs there, then moves the clock
    # to the day and settles them at the same time as before. (The escrow ledger takes entries in time order
    # only, so the funding moves with the seeded jobs.)
    day_utc = stage.clock.now
    stage.clock.now = JUDGED_UTC
    # 1. Members fund escrow and post a bond; the Treasury receives the owner's alpha and funds seeded jobs.
    bond_units = stage.oracle.quote("TAO").units_for_usd_micro(params.supplier_bond_usd_micro)
    for name in names:
        stage.ledger.deposit(E.party(stage.addr(name)), "TAO", 5 * TAO, stage.ref())
        stage.ledger.post_bond(stage.addr(name), "TAO", bond_units)
    stage.ledger.deposit(E.party(stage.outside.ss58_address), "TAO", 5 * TAO, stage.ref())
    # v3.1: the owner's alpha goes to the mission account and is never sold for personal gain (owner decision 2026-11-13, A3)
    stage.ledger.deposit(E.TREASURY_MISSION, f"ALPHA:{NETUID}", 5_000 * TAO, stage.ref(), source=E.SOURCE_OWNER_EMISSION)
    stage.ledger.deposit(E.TREASURY_MAIN, "TAO", 20 * TAO, stage.ref(), source=E.SOURCE_OTHER)
    stage.ledger.transfer(E.TREASURY_MAIN, E.TREASURY_SEED, "TAO", 10 * TAO, authority="seed budget 2026-11")
    events.append(f"8 members funded escrow and posted a Supplier bond of USD {usd_text(params.supplier_bond_usd_micro)} each (frozen in a sanction, never seized)")

    # 2. Seeded jobs: the lowest ask wins by rule; judges mark the delivery.
    # MERGE: judges v15r3 two-pass loop (settle after the appeal window) + DEFS J2 requester and acceptance
    seeded = (("seed-1", ("dov", "eli"), 9000), ("seed-2", ("eli", "fay"), 8500), ("seed-3", ("gus",), 4000))
    winners = {}
    for job_id, bidders, mark in seeded:
        stage.post(stage.desk, job_id, 1, demand_class=M.CLASS_SEED, check=M.CHECK_JUDGES,
                   requester=stage.requester.ss58_address)
        for index, name in enumerate(bidders):
            stage.bid(name, job_id, ask_units=TAO - index * TAO // 10)
        winner = next(name for name in bidders if stage.addr(name) == stage.market.seed_award_choice(job_id))
        stage.award(stage.desk, job_id, winner)
        stage.deliver(winner, job_id)
        stage.market.verdict(job_id, mark, M.METHOD_JUDGES, _h("judges " + job_id))
        stage.accept(stage.requester, job_id)  # DEFS J2: the requester accepts
        winners[job_id] = winner
    stage.clock.now = day_utc  # v15r3: the appeal window of the three verdicts has closed
    for job_id, _bidders, mark in seeded:
        winner = winners[job_id]
        settled = stage.market.settle(job_id)
        events.append(
            f"{job_id}: awarded to {winner} by rule; judges marked {mark // 100}%; "
            + ("paid" if settled is not None else "REFUSED and refunded to the Treasury")
        )

    # 3. A vetted buyer's job, ordinary open jobs, and an outside payer who names a referrer.
    stage.trade("cal", "dov", "vet-1", 2, demand_class=M.CLASS_VETTED, buyer_ref="buyer-001")
    stage.trade("cal", "eli", "open-1", 1)
    stage.trade("dov", "fay", "open-2", 1)
    stage.post(stage.outside, "ext-1", 1, origin=M.ORIGIN_EXTERNAL, referrer=stage.addr("fay"))
    stage.bid("hal", "ext-1")
    ext_supplier = stage.award(stage.outside, "ext-1", "hal")
    stage.deliver(ext_supplier, "ext-1")
    stage.accept(stage.outside, "ext-1")
    # FIX-H (NC-F6 demo): buyer-checked: the payer's acceptance is the mark (an owner ruling); no judges' verdict, so no
    # settlement inside a 72 h appeal window
    stage.market.settle("ext-1")
    events.append("vet-1, open-1, open-2 and ext-1 (an outside payer, referred by fay) settled with 5% job tax withheld")

    # 4. A related pair (one coldkey, two hotkeys) tries to trade: refused at the bid.
    stage.post(stage.keys["abe"], "self-1", 1, deadline_utc="2026-11-19T12:00:00Z")  # G9: refunded at expiry as before
    try:
        stage.bid("bea", "self-1")
        events.append("self-1: the related bid was ACCEPTED (this must not happen)")
    except M.MarketError as exc:
        events.append(f"self-1: abe posted, bea (same coldkey) bid -> refused: {exc}")

    # 5. Two members with separate keys trade a large amount only with each other.
    stage.ledger.deposit(E.party(stage.addr("gus")), "TAO", 50 * TAO, stage.ref())
    stage.trade("gus", "hal", "wash-1", 50)
    events.append("wash-1: gus pays hal USD 20,000 for a 'job'; both keys look independent, so the trade settles and is taxed")

    # 6. A supplier who never delivers.
    # G9 (an owner ruling): deadline 11-19 leaves no 24 h bid window + delivery time: no draw, direct award (a = 0.5)
    stage.post(stage.keys["cal"], "late-1", 1, deadline_utc="2026-11-19T12:00:00Z")
    stage.bid("gus", "late-1")
    stage.award(stage.keys["cal"], "late-1", "gus")
    stage.clock.now = "2026-11-20T06:00:00Z"
    expired = stage.market.expire()
    events.append(f"deadline passed: {', '.join(sorted(expired))} refunded; non-delivery reported for late-1")

    # 7. Policing: incidents become decisions on the ladder.
    incidents = stage.market.incidents()
    decisions = []
    for day in sorted({incident.utc[:10] for incident in incidents}):
        decisions += stage.penalties.decide_incidents(incidents, day)
    for decision in decisions:
        who = next(name for name in names if stage.addr(name) == decision.member)
        events.append(
            f"penalty {decision.decision_id}: {who}, {decision.offence}, step {decision.step}, "
            f"weight x{decision.weight_factor_bp // 100}% until {decision.end_day}"
        )

    # 8. The epoch: what counts, scores, shares, the row; evidence first, then the weights.
    miner_row_usd_micro = 600 * MICRO  # the dollar value of one day's miner emission (made up)
    registered = dict(stage.chain.uids)
    inputs = PL.EpochInputs(
        netuid=NETUID,
        day=EPOCH_DAY,
        version_key=1,
        params=params,
        members=stage.members,
        registered=registered,
        jobs=stage.market.settled_jobs(),
        standing=stage.penalties.standing(EPOCH_DAY),
        treasury_uid=1,
        burn_uid=stage.burn_uid,
        miner_row_usd_micro=miner_row_usd_micro,
        snapshot_block=stage.chain.current_block(),
        # FIX ROUND 2: all 8 members posted a full Supplier bond in step 1 (AF2). Without a bond
        # list the rule floorfix/2 pays no alive floor at all.
        bonded=tuple(sorted(stage.addr(name) for name in names)),
    )
    result = PL.run_epoch(inputs)
    rebuilt = PL.rebuild(result.evidence)
    assert rebuilt.evidence_sha256 == result.evidence_sha256
    events.append(f"epoch {EPOCH_DAY}: evidence {result.evidence_sha256[:16]}... published and rebuilt from the file alone: same row")

    settings = replace(live_test_settings(netuid=NETUID), validator_hotkey_ss58=stage.validator.ss58_address)
    sender = N.NullWeightSender(
        settings, stage.chain, rules=SendRules(expect_commit_reveal=False), key_loader=lambda path: stage.operator
    )
    assert result.row.vector is not None
    sent = sender.send(result.row.vector)
    payout = stage.chain.payout()
    events.append(
        f"weights: {len(result.row.vector.uids)} entries sent by the operator's Weights proxy; "
        f"the chain's sole permit holder is UID {stage.chain.permit_uid()}"
    )

    shares = []
    for name in names:
        item = result.shares.members.get(stage.addr(name))
        if item is None:
            shares.append({"member": name, "uid": stage.members.get(stage.addr(name)).uid, "share_percent": "0.000", "note": "excluded"})
            continue
        shares.append(
            {
                "member": name,
                "uid": item.uid,
                "share_percent": _percent(item.share),
                "floor_percent": _percent(item.floor),
                "work_percent": _percent(item.supply),
                "demand_percent": _percent(item.demand),
                "cut_by_tax_ceiling_percent": _percent(item.cut_open_ceiling),
                "cut_by_penalty_percent": _percent(item.cut_penalty),
                "paid_by_chain_percent": _percent(payout.get(item.uid, Fraction(0))),
                "usd_today": usd_text(int(item.share * miner_row_usd_micro)),
            }
        )
    wash_tax = sum(job.tax_usd_micro for job in stage.market.settled_jobs() if job.job_id == "wash-1")
    wash_earned = sum(
        int((result.shares.members[stage.addr(name)].supply + result.shares.members[stage.addr(name)].demand) * miner_row_usd_micro)
        for name in ("gus", "hal")
        if stage.addr(name) in result.shares.members
    )

    # 9. An appeal (stage 1, Recompute), answered by the validator's recompute - never by the owner key.
    appealed = None
    if decisions:
        target = decisions[0]
        who = next(name for name in names if stage.addr(name) == target.member)
        appeal = {
            "schema": P.APPEAL_SCHEMA,
            "netuid": NETUID,
            "decision_id": target.decision_id,
            "member": target.member,
            "stage": P.STAGE_RECOMPUTE,
            "grounds_sha256": _h("grounds"),
            "appeal_utc": stage.clock.now,
        }
        stage.penalties.appeal(S.seal(appeal, S.DOMAIN_APPEAL, stage.keys[who]).to_dict())
        review = {
            "schema": P.REVIEW_SCHEMA,
            "netuid": NETUID,
            "decision_id": target.decision_id,
            "outcome": P.OUTCOME_UPHOLD,
            "reasons_sha256": _h("reasons"),
            "review_utc": stage.clock.now,
        }
        appealed = stage.penalties.review(S.seal(review, S.DOMAIN_PENALTY, stage.desk).to_dict())
        events.append(f"appeal (Recompute) against {target.decision_id} by {who}: the published evidence was rerun and the decision upheld")

    # 10. The owner's check of the operator, the Treasury's statement, the month's record.
    last = stage.chain.weight_calls[-1]  # what the chain really holds, read back
    on_chain = N.WeightVector(
        netuid=NETUID,
        day=EPOCH_DAY,
        version_key=last["version_key"],
        uids=tuple(last["chain_uids"]),
        units=tuple(last["chain_values"]),
    )
    review_of_operator = P.check_operator(
        [P.EpochReport(EPOCH_DAY, result.row.vector.sha256, rebuilt.row.vector.sha256, on_chain.sha256)],
        P.Repayment("2026-10", 300 * MICRO, 300 * MICRO, "2026-11-05"),
        ["Weights"],
        params,
        today=EPOCH_DAY,
        validator_hotkey=stage.validator.ss58_address,
        operator_address=stage.operator.ss58_address,
    )
    stage.ledger.verify()
    book = T.TreasuryBook(stage.ledger, own_netuid=NETUID, clock=stage.clock)
    start, end = R.month_bounds(MONTH)
    statement = book.statement(MONTH, start + "T00:00:00Z", end + "T00:00:00Z")
    split = plan_split(params, root_term=989_624, alpha_issued=20_000)
    record = R.build_record(
        netuid=NETUID,
        network="local",
        month=MONTH,
        made_utc=stage.clock.now,
        params=params,
        split_in_force=SplitVector.of(split.proposed.as_tuple()),
        epochs=[R.EpochLine(EPOCH_DAY, result.evidence_sha256, result.row.vector.sha256, sent["chain"]["block"])],
        escrow_ledger_head=stage.ledger.head_hash(),
        treasury_statement=statement,
        penalties=stage.penalties.summary(start, end),
        penalty_decisions_root=stage.penalties.decisions_root(),
        judge_spend_microusd={"local": 0},
        operator_review=review_of_operator.to_dict(),
        operator_repayment={"month": "2026-10", "due_usd_micro": 300 * MICRO, "paid_usd_micro": 300 * MICRO, "paid_day": "2026-11-05"},
        previous_record_sha256=None,
        through_day=EPOCH_DAY,
    )
    published = R.bundle(record, [R.sign_record(record, stage.owner), R.sign_record(record, stage.operator)])
    verified = R.verify_bundle(published, stage.owner.ss58_address, operator_address=stage.operator.ss58_address)
    events.append(f"monthly record {R.record_sha256(verified)[:16]}... signed by the interim record signer (labelled: {R.INTERIM_LABEL}) and by the operator; both signatures verified")

    return {
        "events": events,
        "shares": shares,
        "treasury_share_percent": _percent(result.shares.treasury),
        "burned_share_percent": _percent(result.shares.burned),  # v3.1 (CN-MI10): what nobody earned is burned
        # v3.1 (CN-TX2): the Treasury allocation te is a share of the PAID credit, not of the whole row
        "treasury_tax_percent": _percent(_te_of_paid(result.shares)),
        "treasury_unplaced_percent": _percent(result.shares.treasury_unplaced),
        "treasury_paid_by_chain_percent": _percent(payout.get(1, Fraction(0))),
        "reduced_jobs": result.evidence["outputs"]["reduced_jobs"],
        "wash": {"tax_paid_usd": usd_text(wash_tax), "earned_today_usd": usd_text(wash_earned), "window_days": params.window_days},
        "penalties": [decision.to_dict() for decision in stage.penalties.decisions()],
        "appeal": None if appealed is None else appealed.to_dict(),
        "operator_review": review_of_operator.to_dict(),
        "split_plan": split.to_dict(),
        "treasury_statement_text": T.statement_text(statement),
        "treasury_statement": statement,
        "evidence": result.evidence,
        "evidence_sha256": result.evidence_sha256,
        "ledger": stage.ledger.to_dict(),
        "record": record,
        "record_bundle": published,
        "owner_address": stage.owner.ss58_address,
        "operator_address": stage.operator.ss58_address,
        "params_sha256": params.sha256,
        "miner_row_usd_today": usd_text(miner_row_usd_micro),
        "market_report": stage.market.daily_report(),  # DEFS fix4 (review L4 / review L1)
        # v15r5l (an owner ruling): the daily check prints the held-job report and its alert lines
        "held_jobs": stage.market.hold_daily_check(),
    }


def _te_of_paid(shares: Any) -> Fraction:
    paid = sum((m.supply + m.demand for m in shares.members.values()), Fraction(0)) + shares.treasury_tax
    return shares.treasury_tax / paid if paid else Fraction(0)


def _percent(share: Fraction) -> str:
    """A share as a percentage with three decimals, rounded half up."""
    scaled = share * 100_000
    whole = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    return f"{whole // 1000}.{whole % 1000:03d}"


def demo_text(summary: dict[str, Any]) -> str:
    lines = ["ROA-Economy demo: one month in memory (no network, no key file, no coin)", ""]
    held = summary.get("held_jobs") or {}
    lines.append("Held jobs (daily check): " + ("; ".join(held.get("alerts") or ()) or "none needs a person"))
    lines.append("")
    lines.append("What happened")
    for index, event in enumerate(summary["events"], start=1):
        lines.append(f"  {index:>2}. {event}")
    lines.append("")
    lines.append(f"The miner row of one day (made-up value USD {summary['miner_row_usd_today']})")
    lines.append(f"  {'member':<8}{'UID':>4}{'share %':>10}{'floor %':>10}{'work %':>10}{'demand %':>10}{'tax-ceiling cut %':>19}{'penalty cut %':>15}{'chain pays %':>14}")
    for row in summary["shares"]:
        if "note" in row:
            lines.append(f"  {row['member']:<8}{row['uid']:>4}{row['share_percent']:>10}  ({row['note']}: zero weight, first to be pruned)")
            continue
        lines.append(
            f"  {row['member']:<8}{row['uid']:>4}{row['share_percent']:>10}{row['floor_percent']:>10}{row['work_percent']:>10}"
            f"{row['demand_percent']:>10}{row['cut_by_tax_ceiling_percent']:>19}{row['cut_by_penalty_percent']:>15}{row['paid_by_chain_percent']:>14}"
        )
    lines.append(
        f"  Treasury UID: {summary['treasury_share_percent']}% (Treasury allocation te {summary['treasury_tax_percent']}% of the paid credit; + "
        f"unearned {summary['treasury_unplaced_percent']}%); the chain pays it {summary['treasury_paid_by_chain_percent']}%"
    )
    lines.append("")
    wash = summary["wash"]
    lines.append("Self-dealing check")
    lines.append(
        f"  gus and hal traded USD 20,000 with each other and paid USD {wash['tax_paid_usd']} in job tax."
    )
    lines.append(
        f"  Today that trade earns the pair USD {wash['earned_today_usd']} of emission; over the whole {wash['window_days']}-day window it "
        f"can never earn more than the tax it paid."
    )
    lines.append("")
    lines.append("Jobs a rule reduced")
    for item in summary["reduced_jobs"]:
        lines.append(f"  {item['job_id']}: {', '.join(item['reasons'])}")
    lines.append("")
    plan = summary["split_plan"]
    lines.append("Emission split (owner's call; computed here, never signed here)")
    lines.append(f"  root baseline today {plan['baseline_percent']}%; target allowed: {plan['target_allowed']}")
    lines.append(f"  proposed {plan['proposed']}")
    lines.append(f"  the subnet's own validator side would be paid {plan['proposed_validator_net_percent']}% (root takes {plan['root_paid_percent']}% off the top)")
    lines.append("")
    lines.append(summary["treasury_statement_text"])
    lines.append("")
    lines.append(f"Evidence hash  {summary['evidence_sha256']}")
    lines.append(f"Record hash    {summary['record_bundle']['record_sha256']}")
    lines.append(f"Parameters     {summary['params_sha256']}")
    return "\n".join(lines)
