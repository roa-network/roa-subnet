"""A small world for the ROA-Economy tests: members, a ledger, a marketplace."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S
from roa.economy.members import Member, Members
from roa.economy.oracle import MICRO, StaticOracle
from roa.economy.params import EconomyParams, launch_params

TAO = 10**9
NETUID = 77
H = "ab" * 32  # any sha256


class Clock:
    def __init__(self, start: str = "2026-11-13T00:00:00Z") -> None:
        self.now = start

    def __call__(self) -> str:
        return self.now


@dataclass
class World:
    clock: Clock
    oracle: StaticOracle
    ledger: E.EscrowLedger
    members: Members
    market: M.Marketplace
    desk: Any
    keys: dict[str, Any] = field(default_factory=dict)  # name -> keypair
    params: EconomyParams = field(default_factory=launch_params)
    _refs: int = 0

    def addr(self, name: str) -> str:
        return self.keys[name].ss58_address

    def ref(self) -> dict:
        self._refs += 1
        return {"block": 100 + self._refs, "extrinsic_hash": "0x" + f"{self._refs:064x}"}

    def fund(self, name: str, tao: int = 100) -> None:
        self.ledger.deposit(E.party(self.addr(name)), "TAO", tao * TAO, self.ref())

    # ---- signed records -------------------------------------------------

    def job(self, name: str, job_id: str, budget_tao: int = 1, /, **over: Any) -> dict:
        record = {
            "schema": M.JOB_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": self.addr(name),
            "referrer": None,
            "demand_class": M.CLASS_OPEN,
            "origin": M.ORIGIN_INTERNAL,
            "buyer_ref": None,
            "kind": "code.review/1",
            "title": "Review a small patch",
            "spec_sha256": H,
            "rubric_sha256": H,
            "asset": "TAO",
            "budget_units": budget_tao * TAO,
            "check": M.CHECK_BUYER,
            "deadline_utc": "2026-11-20T00:00:00Z",
            "posted_utc": self.clock.now,
        }
        record.update(over)
        return S.seal(record, S.DOMAIN_JOB, self.keys[name]).to_dict()

    def bid(self, name: str, job_id: str, ask_units: int | None = None, /, **over: Any) -> dict:
        job = self.market._jobs[job_id]
        record = {
            "schema": M.BID_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "job_sha256": job.sha256,
            "supplier": self.addr(name),
            "ask_units": job.record["budget_units"] if ask_units is None else ask_units,
            "bid_utc": self.clock.now,
        }
        record.update(over)
        return S.seal(record, S.DOMAIN_BID, self.keys[name]).to_dict()

    def award(self, poster: str, job_id: str, supplier: str, /, **over: Any) -> dict:
        job = self.market._jobs[job_id]
        bid_record, bid_sha = job.bids[self.addr(supplier)]
        record = {
            "schema": M.AWARD_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": self.addr(poster),
            "bid_sha256": bid_sha,
            "supplier": self.addr(supplier),
            "award_units": bid_record["ask_units"],
            "award_utc": self.clock.now,
        }
        record.update(over)
        return S.seal(record, S.DOMAIN_AWARD, self.keys[poster]).to_dict()

    def delivery(self, supplier: str, job_id: str, /, **over: Any) -> dict:
        job = self.market._jobs[job_id]
        record = {
            "schema": M.DELIVERY_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "supplier": self.addr(supplier),
            "award_sha256": job.award_sha256,
            "delivery_sha256": "cd" * 32,
            "summary": "done",
            "delivered_utc": self.clock.now,
        }
        record.update(over)
        return S.seal(record, S.DOMAIN_DELIVERY, self.keys[supplier]).to_dict()

    def acceptance(self, poster: str, job_id: str, accept_bp: int = 10000, /, **over: Any) -> dict:
        job = self.market._jobs[job_id]
        record = {
            "schema": M.ACCEPT_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "poster": self.addr(poster),
            "delivery_sha256": job.delivery_sha256,
            "accept_bp": accept_bp,
            "accept_utc": self.clock.now,
        }
        record.update(over)
        return S.seal(record, S.DOMAIN_ACCEPT, self.keys[poster]).to_dict()

    def dispute_record(self, name: str, job_id: str) -> dict:
        record = {
            "schema": M.DISPUTE_SCHEMA,
            "netuid": NETUID,
            "job_id": job_id,
            "by": self.addr(name),
            "reason_sha256": H,
            "dispute_utc": self.clock.now,
        }
        return S.seal(record, S.DOMAIN_DISPUTE, self.keys[name]).to_dict()

    # ---- open-job bid close (WIRE2, an owner ruling) -----------------------------
    # Production (market.py) closes bidding on an open job half way from posting to the
    # deadline and refuses award()/open_draw() before that. These helpers move ONLY the
    # test clock; they never loosen a market rule (L110).

    def name_of(self, address: str) -> str:
        return next(name for name, key in self.keys.items() if key.ss58_address == address)

    def bid_close(self, job_id: str) -> str | None:
        job = self.market._jobs[job_id]
        if job.record["demand_class"] == M.CLASS_SEED:
            # DEFS J6 (a): a seeded / Entrant task takes applications for at least 24 h
            return M.add_hours(job.registered_utc or job.record["posted_utc"], 24)
        return job.bid_close_utc

    @contextmanager
    def at_bid_close(self, job_id: str):
        """Run the block with the test clock at the job's bid close (if it is later than now),
        then put the clock back so later steps keep the times the old tests assert on."""
        close, before = self.bid_close(job_id), self.clock.now
        if close is not None and before < close:
            self.clock.now = close
        try:
            yield
        finally:
            self.clock.now = before

    def award_to(self, poster: str, job_id: str, supplier: str, /, **over: Any) -> str:
        """Award a job the way production allows: an open job at bid close, to the DRAWN
        bidder when 3 or more clusters bid, else to the named supplier (direct, a = 0.5).
        Seeded/vetted jobs are awarded at once as before. Returns the awarded name."""
        job = self.market._jobs[job_id]
        with self.at_bid_close(job_id):
            name = supplier
            if job.record["demand_class"] == M.CLASS_OPEN and not job.short_window:
                # G9 (an owner ruling): a short-window open job has no draw; it is awarded direct (a = 0.5)
                draw = self.market.open_draw(job_id)
                if not draw["direct"]:
                    name = self.name_of(draw["drawn"])
            self.market.award(self.award(poster, job_id, name, **over))
        return name

    # ---- whole flows ------------------------------------------------------

    def trade(self, buyer: str, supplier: str, job_id: str, budget_tao: int = 1, **job_over: Any) -> M.SettledJob:
        """Post, bid, award, deliver, accept in full and settle one buyer-checked job."""
        self.market.post_job(self.job(buyer, job_id, budget_tao, **job_over))
        self.market.bid(self.bid(supplier, job_id))
        supplier = self.award_to(buyer, job_id, supplier)  # WIRE2: open jobs at bid close
        self.market.deliver(self.delivery(supplier, job_id))
        self.market.accept(self.acceptance(buyer, job_id))
        # FIX-F (an owner ruling): on a BUYER-checked job the buyer's full acceptance IS the mark (no judges
        # mark, no appeal window, settled at once): the job is accepted already and verdict() refuses it. A job the
        # judges check still needs their mark (DEFS two keys: the mark is the judges' own)
        if self.market.status(job_id) != M.STATUS_ACCEPTED:
            self.market.verdict(job_id, 10000, M.METHOD_JUDGES, H)
        settled = self.market.settle(job_id)
        assert settled is not None
        return settled

    def seed_job(self, job_id: str, budget_tao: int = 1, **over: Any) -> dict:
        self.keys["desk"] = self.desk
        base = dict(demand_class=M.CLASS_SEED, check=M.CHECK_JUDGES, requester=self.addr("requester"))  # DEFS J2
        base.update(over)
        return self.job("desk", job_id, budget_tao, **base)


#: DEFS fix4 (review H1): the authorised tier-S, non-local appeal judges of the test network
APPEAL_JUDGES = tuple(f"judge-{i}" for i in range(7))
#: DEFS fix5 (review H1): the judges' own published appeal answers (TEST stand-in for the producer,
#: which verifies each judge's signature before returning an answer), keyed by (judge, job, appeal)
APPEAL_ANSWERS: dict = {}


def appeal_answer_of(judge, job_id, appeal_sha256):
    return APPEAL_ANSWERS.get((judge, job_id, appeal_sha256))


def make_world(
    names: tuple[str, ...] = ("ann", "bob", "cy", "dee"),
    params: EconomyParams | None = None,
    coldkeys: dict[str, str] | None = None,
    groups: dict[str, str] | None = None,
    outsiders: tuple[str, ...] = (),
    vetted: dict[str, str] | None = None,
) -> World:
    """names become members with UIDs 1, 2, 3...; coldkeys maps a name to another name
    whose coldkey it shares; outsiders get a key but no membership."""
    clock = Clock()
    params = params or launch_params()
    oracle = StaticOracle({"TAO": 400 * MICRO, "ALPHA:77": 2 * MICRO}, time=clock.now)
    ledger = E.EscrowLedger(oracle, clock)
    keys = {name: throwaway_keypair() for name in names + outsiders}
    cold = {name: throwaway_keypair().ss58_address for name in names}
    for name, same_as in (coldkeys or {}).items():
        cold[name] = cold[same_as]
    members = Members(
        Member(
            uid=index,
            hotkey=keys[name].ss58_address,
            coldkey=cold[name],
            operator_group=(groups or {}).get(name, ""),
            admitted_day="2026-11-01",
        )
        for index, name in enumerate(names, start=1)
    )
    desk = throwaway_keypair()
    # DEFS J2: the seeded tasks' requester (apart from the Desk key, not a member);
    # DEFS J4: the category signer, whose signed decision opens all six categories here
    keys.setdefault("requester", throwaway_keypair())
    registry = throwaway_keypair()
    keys["registry"] = registry
    decision = DEF.category_decision_record(
        NETUID, registry.ss58_address, DEF.CATEGORIES, (),
        {c: DEF.checklist_for(c, H) for c in DEF.CATEGORIES}, "2026-11-01T00:00:00Z")
    vetted_addresses = {ref: keys[name].ss58_address for ref, name in (vetted or {}).items()}
    market = M.Marketplace(
        netuid=NETUID,
        params=params,
        members=members,
        ledger=ledger,
        oracle=oracle,
        desk=desk,
        clock=clock,
        vetted_buyers=vetted_addresses,
        seed_of=lambda job_id: b"\x07" * 32,
        category_decision=S.seal(decision, S.DOMAIN_CATEGORIES, registry).to_dict(),
        category_signer=registry.ss58_address,
        appeal_judges=APPEAL_JUDGES,  # DEFS fix4
        appeal_answer_of=appeal_answer_of,  # DEFS fix5
    )
    world = World(clock=clock, oracle=oracle, ledger=ledger, members=members, market=market, desk=desk, keys=keys, params=params)
    world.keys["desk"] = desk
    return world
