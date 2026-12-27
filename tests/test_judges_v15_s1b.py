"""Judges v15 S1b (audit V14 B2-B5 and the steps S1a had to refuse): every step of the live market has a journal
record (Desk receipts at post and delivery, award by rule, acceptance by silence, refunds), a seeded task's
co-results and split settlements replay, finished jobs are marked in the Desk file, settled_jobs() is rebuilt
with amount checks, mark_appeal rolls back, and the fee-owed paths obey the STOP.

The restart tests are REAL restarts: the first process writes its three files (Desk file, escrow ledger, journal),
then every object is built again - keys from their seeds, the ledger from its file, the marketplace from the
Desk file and the journal. Nothing in memory is handed over."""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)
from bittensor import sp_core

from _eco_util import H, NETUID, TAO, Clock, World
from roa.common.keys import SR25519, key_type_code
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S
from roa.economy.members import Member, Members
from roa.economy.oracle import MICRO, StaticOracle
from roa.economy.params import BP, launch_params

NAMES = ("ann", "bob", "cy", "dee")
T0 = "2026-11-13T00:00:00Z"
CLOSE = "2026-11-16T12:00:00Z"  # bid close of an open job posted at T0 with the default deadline (2026-11-20)
REFUNDED_AT = "2026-11-19T12:00:00Z"  # FIX-O: CLOSE + 72 h (the judges' appeal window of a refusing verdict closed)
FIELDS = ("record", "sha256", "status", "bids", "supplier", "award_units", "award_sha256", "delivery_sha256", "delivered_utc",
          "accept_bp", "quality_bp", "method", "proof_sha256", "draw", "co", "lane", "posted_value_usd_micro",
          "award_factor_bp", "bid_close_utc", "short_window", "rail", "appealed", "verdict_utc", "received_utc", "auto_awarded")


def _key(name):
    """The same throwaway TEST key every time: a restart rebuilds its keys from nothing but the name."""
    seed = hashlib.sha256(b"judges v15 s1b test key " + name.encode()).digest()
    return sp_core.Keypair.create_from_seed(seed, crypto_type=key_type_code(SR25519))


FEE_ADDRESS = _key("treasury fee").ss58_address


class Host:
    """What a validator host keeps on disk: the Desk file, the escrow ledger file and the journal file. (The
    market's own journal file is step S1c; here the test writes the journal lines when the process stops.)"""

    def __init__(self, tmp_path):
        self.desk, self.ledger, self.journal = tmp_path / "desk.json", tmp_path / "escrow.json", tmp_path / "journal.jsonl"

    def halt(self, w, drop=0):
        """The process stops. drop = how many of the last journal records never reached the journal file."""
        w.ledger.save(self.ledger)
        kept = w.market.journal()
        kept = kept[:len(kept) - drop] if drop else kept
        self.journal.write_text("".join(json.dumps(item, sort_keys=True) + "\n" for item in kept), encoding="utf-8")

    def lines(self):
        return [json.loads(line) for line in self.journal.read_text(encoding="utf-8").splitlines()]

    def boot(self, now=T0, price=400, replay=True):
        """A NEW process: every object is built again; the state comes only from the three files."""
        clock = Clock(now)
        oracle = StaticOracle({"TAO": price * MICRO}, time=now)
        ledger = E.EscrowLedger.load(self.ledger, oracle, clock) if self.ledger.exists() else E.EscrowLedger(oracle, clock)
        keys = {name: _key(name) for name in NAMES}
        keys["requester"] = _key("requester")  # FIX-B (27 Nov): DEFS J2 seeded tasks name a requester (not a member), as make_world does
        members = Members(Member(uid=uid, hotkey=keys[name].ss58_address, coldkey=_key("cold " + name).ss58_address,
                                 admitted_day="2026-11-01") for uid, name in enumerate(NAMES, start=1))
        desk = _key("desk")
        market = M.Marketplace(netuid=NETUID, params=launch_params(), members=members, ledger=ledger, oracle=oracle,
                               desk=desk, clock=clock, seed_of=lambda job_id: b"\x07" * 32,
                               desk_counter_path=str(self.desk), treasury_fee_address=FEE_ADDRESS,
                               treasury_holder="interim-signer")
        w = World(clock=clock, oracle=oracle, ledger=ledger, members=members, market=market, desk=desk, keys=keys)
        w.keys["desk"] = desk
        if replay and self.journal.exists():
            market.replay_journal(self.lines())
        return w

    def restart(self, w, now, price=400):
        """Stop w, start again from the files, and check the new process holds exactly what the old one held."""
        self.halt(w)
        new = self.boot(now, price)
        assert _state(new.market) == _state(w.market)
        assert new.market.journal() == w.market.journal() and new.market.replay_notes() == []
        assert new.market.settled_jobs() == w.market.settled_jobs()
        assert new.ledger.head_hash() == w.ledger.head_hash()
        return new


def _state(market):
    return {job_id: {name: getattr(job, name) for name in FIELDS} for job_id, job in market._jobs.items()}


def _first(tmp_path):
    host = Host(tmp_path)
    w = host.boot()
    w.fund("ann", 100)
    w.ledger.deposit(E.TREASURY_SEED, "TAO", 20 * TAO, w.ref(), source=E.SOURCE_OTHER)
    return host, w


def _schemas(market, job_id=None):
    out = []
    for item in market.journal():
        record = S.parse(item).record()
        if job_id is None or record["job_id"] == job_id or record["job_id"].startswith(job_id + "/draw-"):
            out.append(record["schema"])
    return out


def _post(w, job_id, bidders=("bob",), **over):
    w.market.post_job(w.job("ann", job_id, 1, **over))
    for name in bidders:
        w.market.bid(w.bid(name, job_id))


def _deliver(w, job_id, **over):
    supplier = w.name_of(w.market._jobs[job_id].supplier)
    w.market.deliver(w.delivery(supplier, job_id, **over))
    return supplier


def _stop(host, match, lines=None):
    """Boot from the files (or from these journal lines): the replay must STOP and change nothing.
    FIX-W: a Desk file whose outbox holds an output of a ledger close that the ledger FILE does not have is refused when
    the files are LOADED, before any replay (a plain MarketError, the same refusal production takes). Nothing may change."""
    before_desk = host.desk.read_bytes() if host.desk.exists() else None
    try:
        w = host.boot(replay=False)
    except M.MarketError as exc:
        assert "the outbox holds an output of a ledger close that the ledger does not have" in str(exc)
        assert (host.desk.read_bytes() if host.desk.exists() else None) == before_desk
        return
    before = host.desk.read_bytes() if host.desk.exists() else None
    # FIX-R (FIX-H NC-F2, as FIX-M in s1a _stopped): a boot on a ledger whose outbox holds an unconfirmed settlement shows
    # that owed re-send from its construction; the rule stays: the failed replay changes NOTHING
    owed = (w.market.journal(), w.market.settled_jobs())
    assert w.market._journal == []
    with pytest.raises(M.MarketStopped, match=match):
        w.market.replay_journal(host.lines() if lines is None else lines)
    assert w.market._jobs == {} and w.market._journal == [] and (w.market.journal(), w.market.settled_jobs()) == owed
    assert (host.desk.read_bytes() if host.desk.exists() else None) == before
    return w


def _same_record_sealed_again(new_entry, old_entry, signer):
    """new_entry is the SAME record as old_entry, sealed again by the same key: every field of the envelope is
    equal except the signature's bytes, and both signatures hold for that signer.

    Why not `new_entry == old_entry`, as the test below first said: an sr25519 key signs with fresh randomness,
    so two signatures of one message by one key are both valid and are NOT the same bytes. Byte-equal envelopes
    hold only for a stand-in key whose signature is a pure function of key and message (the build host's test
    stand-in was one; the real key library is not). What a restart must keep is the record and its hash: a
    delivery names the award's hash, never its signature."""
    assert set(new_entry) == set(old_entry) and "signature" in old_entry
    for name in old_entry:
        if name != "signature":
            assert new_entry[name] == old_entry[name], name  # domain, payload, payload_sha256, signer, key_type
    domain = old_entry["domain"]
    assert S.open_signed(new_entry, domain, signer=signer) == S.open_signed(old_entry, domain, signer=signer)


def _resign(entry, key, **changes):
    signed = S.parse(entry)
    record = signed.record()
    record.update(changes)
    return S.seal(record, signed.domain, key).to_dict()


def _at(lines, schema, job_id):
    return next(i for i, item in enumerate(lines)
                if S.parse(item).record()["schema"] == schema and S.parse(item).record()["job_id"] == job_id)


# ---------------------------------------------------------------- (1) the two-level schema table

def test_v15_s1b_the_replay_table_has_two_levels_and_lists_the_desk_schemas():
    table, signer = M.Marketplace._REPLAY_SCHEMA, M.Marketplace._REPLAY_SIGNER
    assert set(table) == set(signer)  # the S1a rule still holds: one entry per kind in both tables
    names = [name for schemas in table.values() for name in schemas]
    # v15r3 (audit V15R2 F1; this number CHANGED by design, 15 -> 17): the Desk's two records about a recovered
    # first judges' verdict (roa.verdict-recovered/1, roa.verdict-notice/1), both of the verdict kind
    # judges r5: JH1 person-decision record (roa.hold-decision/1, dispute kind), an owner ruling; 17 -> 18 by design
    # FIX-N: 18 -> 20 by design (merged owner rulings): roa.part-dispute-decision/1 (an owner ruling, FIX-G) and
    # roa.part-dispute-late-verdict/1 (an owner ruling, FIX-H) are replayed records too
    assert {M.PART_DECISION_SCHEMA, M.PART_LATE_VERDICT_SCHEMA} <= set(names)
    # FIX-Z2-4 (RC2 audit review H5): 20 -> 21 by design: roa.review-timeout/1 (the Desk's record of a marked seeded review's
    # appeal timeout, verdict kind, journaled before its money moves) is a replayed record too
    assert M.REVIEW_TIMEOUT_SCHEMA in table[S.DOMAIN_VERDICT]
    # FIX-Z4-3 (RC2 audits review M3, review L3, review L): 21 -> 23 by design: the Desk's intake receipt of a review-opening
    # answer is journaled right after it - roa.answer-intake/1 (acceptance kind) and roa.dispute-intake/1 (dispute kind),
    # one schema per kind (the rule below still holds)
    assert M.ANSWER_INTAKE_SCHEMA in table[S.DOMAIN_ACCEPT] and M.DISPUTE_INTAKE_SCHEMA in table[S.DOMAIN_DISPUTE]
    assert len(names) == len(set(names)) == 23  # a schema name belongs to exactly one kind
    for schemas in table.values():
        assert schemas and all(isinstance(fields, frozenset) and {"schema", "netuid", "job_id"} <= fields
                               for fields in schemas.values())
    desk = M.Marketplace._REPLAY_DESK_SCHEMAS
    assert desk == {M.JOB_RECEIPT_SCHEMA, M.DELIVERY_RECEIPT_SCHEMA, M.AUTO_AWARD_SCHEMA, M.ACCEPT_SILENCE_SCHEMA,
                    M.REFUND_SCHEMA, M.ANSWER_INTAKE_SCHEMA, M.DISPUTE_INTAKE_SCHEMA}  # FIX-Z4-3: + the two intake receipts
    assert all("validator" in table[kind][name] for kind in table for name in table[kind] if name in desk)
    assert table[S.DOMAIN_JOB].keys() == {M.JOB_SCHEMA, M.JOB_RECEIPT_SCHEMA}
    assert table[S.DOMAIN_SETTLE].keys() == {M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA}


# ---------------------------------------------------------------- the whole market across three real restarts

def test_v15_s1b_a_market_with_every_kind_of_job_survives_three_real_restarts(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    three = ("bob", "cy", "dee")
    _post(w, "direct")                               # one bidder: the poster's direct award (a = 0.5), buyer accepts
    _post(w, "drawn", three)                         # award by rule at bid close, accepted by silence
    _post(w, "judged", three, check=M.CHECK_JUDGES)  # refused by the judges, appealed, accepted by the appeal panel
    _post(w, "refused", check=M.CHECK_PROGRAM)       # refused by a program: refund
    _post(w, "disputed")                             # a part acceptance goes to the judges
    _post(w, "fee", three, rail="fee")               # Rail F, accepted by the buyer
    _post(w, "fee-refused", three, rail="fee", check=M.CHECK_JUDGES)  # Rail F, refused by the judges
    _post(w, "lapsed", ())                           # no bid: expires
    _post(w, "no-show")                              # awarded, never delivered: expires
    _post(w, "cancelled")
    m.cancel(S.seal({"schema": M.CANCEL_SCHEMA, "netuid": NETUID, "job_id": "cancelled",
                     "job_sha256": m._jobs["cancelled"].sha256, "poster": w.addr("ann"), "cancel_utc": T0},
                    S.DOMAIN_CANCEL, w.keys["ann"]).to_dict())
    m.post_job(w.seed_job("seed-1", 2))                           # three results paid by rank
    m.post_job(w.seed_job("seed-2", 1, budget_units=TAO // 100))  # an Entrant task (USD 4): no result passes
    assert m._jobs["seed-2"].lane == M.ENTRANT_LANE and m._jobs["seed-1"].lane is None
    order = {}
    for job_id in ("seed-1", "seed-2"):
        for name in three:
            m.bid(w.bid(name, job_id))
        order[job_id] = [w.name_of(address) for address, _share in m.seed_draw(job_id)]
    w.clock.now = "2026-11-14T00:00:00Z"  # FIX-B2: J6, the awards wait 24 h of applications (posted at T0)
    for job_id in ("seed-1", "seed-2"):
        m.award(w.award("desk", job_id, order[job_id][0]))
    lead, second, third = order["seed-1"]
    m.seed_codeliver(w.delivery(second, "seed-1"))  # a drawn supplier may deliver BEFORE the lead
    assert m.status("seed-1") == M.STATUS_AWARDED
    m.deliver(w.delivery(lead, "seed-1"))
    m.seed_codeliver(w.delivery(third, "seed-1"))
    m.deliver(w.delivery(order["seed-2"][0], "seed-2"))
    m.seed_codeliver(w.delivery(order["seed-2"][1], "seed-2"))

    # ---- restart 1 (TAO now costs USD 500: a posted value is never priced again)
    w = host.restart(w, "2026-11-15T00:00:00Z", price=500)
    m = w.market
    assert m._jobs["direct"].posted_value_usd_micro == 400 * MICRO and m._jobs["seed-2"].lane == M.ENTRANT_LANE
    m.verdict("seed-1", 8000, M.METHOD_JUDGES, H)
    m.seed_coverdict("seed-1", w.addr(second), 9500, H)
    m.seed_coverdict("seed-1", w.addr(third), 6000, H)
    # FIX-N (DEFS two keys an owner ruling; an owner ruling): a seeded task is paid only when its requester's
    # key is in too (the judges' marks alone never credit it, as DEFS J2); every result is delivered BEFORE the
    # acceptance (it freezes the result set)
    m.accept(w.acceptance("requester", "seed-1"))
    paid = m.settle("seed-1")
    assert paid is not None and paid.job_id == "seed-1" and len(m.settled_jobs()) == 3
    assert _schemas(m, "seed-1")[-3:] == [M.SETTLEMENT_SCHEMA] * 3
    m.verdict("seed-2", 3000, M.METHOD_JUDGES, H)
    m.seed_coverdict("seed-2", w.addr(order["seed-2"][1]), 2000, H)
    m.accept(w.acceptance("requester", "seed-2"))  # FIX-N: the requester's key (as seed-1)
    assert m.settle("seed-2") is None and m.status("seed-2") == M.STATUS_REFUNDED
    w.clock.now = CLOSE
    assert len(m.close_bidding()) == 8  # every open job with a bid is frozen; 3 bidding clusters = awarded by rule
    assert sorted(job_id for job_id, job in m._jobs.items() if job.auto_awarded) == ["drawn", "fee", "fee-refused", "judged"]
    assert len(m.close_bidding()) == 4 and m.expire() == []  # later ticks: the direct awards still wait for the poster
    assert m.open_draw("drawn")["awarded"] == m._jobs["drawn"].supplier
    for job_id in ("drawn", "fee", "fee-refused", "judged"):
        assert _schemas(m, job_id).count(M.AUTO_AWARD_SCHEMA) == 1  # written once, whatever is called again
    drawn = w.name_of(m._jobs["drawn"].supplier)
    m.award(w.award("ann", "drawn", drawn))  # the poster's confirmation of the award by rule
    for job_id in ("direct", "refused", "disputed", "no-show"):
        m.award(w.award("ann", job_id, "bob"))
    assert m._jobs["direct"].award_factor_bp == 5000 and m._jobs["drawn"].award_factor_bp == BP
    w.clock.now = "2026-11-17T00:00:00Z"
    for job_id in ("direct", "drawn", "judged", "refused", "disputed", "fee", "fee-refused"):
        # FIX-O: the supplier types an earlier time, within the DEFS fix4 skew (ANSWER_SKEW_SECONDS = 600; a time further
        # off is refused at once - a stricter merged rule); the market's own clock still counts
        _deliver(w, job_id, delivered_utc="2026-11-16T23:51:00Z")  # the supplier types an earlier time
    assert m._jobs["drawn"].delivered_utc == "2026-11-17T00:00:00Z"  # the market's own clock counts
    m.accept(w.acceptance("ann", "direct"))
    assert m.settle("direct").award_factor_bp == 5000
    m.accept(w.acceptance("ann", "disputed", 5000))
    payer_accepts(w, "judged")  # FIX-R (an owner ruling, as FIX-B2 v14 _appealed): the payer's key, then the mark
    m.fix_judge_round("judged", 1000)
    m.verdict("judged", 3000, M.METHOD_JUDGES, H)
    m.mark_appeal("judged")
    m.verdict("refused", 2000, M.METHOD_PROGRAM, H)
    # FIX-T (an owner ruling, two keys an owner ruling; as FIX-O every_refund): a program's mark alone moves no money;
    # the refund comes from the poster's refusal and the judges' refusal of that rest, paid out after the 72-hour
    # appeal window of that first verdict (settled below, at 2026-11-20T00:00:00Z)
    payer_accepts(w, "refused", accept_bp=0)
    m.verdict("refused", 1000, M.METHOD_JUDGES, H)
    m.accept(w.acceptance("ann", "fee"))
    assert m.settle("fee").rail == "fee"
    # FIX-T (an owner ruling): on Rail F the payer's refusal ends the job at once (no escrow, no panel); a
    # judges' mark alone is no refusal under two keys
    payer_accepts(w, "fee-refused", accept_bp=0)
    assert m.status("fee-refused") == M.STATUS_REFUNDED
    # FIX-V (an owner ruling): ... WITH the Desk refund record (rail fee, no escrow entry) and its finished-job
    # marker in the Desk file
    assert _schemas(m, "fee-refused")[-2:] == [M.ACCEPT_SCHEMA, M.REFUND_SCHEMA]
    assert json.loads(host.desk.read_text())[M.TERMINAL_KEY]["fee-refused"]["status"] == M.STATUS_REFUNDED

    # ---- restart 2: an open appeal, a dispute in review and a delivery waiting for its buyer are carried over
    # FIX-V (an owner ruling, MERGE FIX-G): the disputed part acceptance entered review at 2026-11-17T00:00:00Z; at
    # review + REVIEW_DUE_HOURS (24 h) it is HELD for a person and a judges' verdict is evidence only. The restart and the
    # verdict below therefore come before that deadline (the rule is unchanged; the test's clock was at the deadline)
    w = host.restart(w, "2026-11-17T23:00:00Z")
    m = w.market
    assert m.status("judged") == M.STATUS_REVIEW and m.judge_fields("judged")["appeal"] is True
    assert m.judge_fields("judged")["drand_round"] == 1000 and m.status("disputed") == M.STATUS_REVIEW
    assert m._jobs["disputed"].disputed is True
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("judged")
    m.verdict("judged", 9000, M.METHOD_JUDGES, H)
    assert m.settle("judged") is not None
    m.verdict("disputed", 9000, M.METHOD_JUDGES, H)
    assert m.settle("disputed").award_factor_bp == 5000
    w.clock.now = "2026-11-19T13:00:00Z"  # 72 h after the time the supplier TYPED: not yet
    assert m.auto_accept() == []
    w.clock.now = "2026-11-20T00:00:00Z"  # 72 h after the market's own time of the delivery
    assert m.auto_accept() == ["drawn"] and m._jobs["drawn"].method == M.METHOD_SILENCE
    assert m.settle("drawn") is not None
    assert m.settle("refused") is None  # FIX-T: the 72 hours of the judges' refusal (2026-11-17) have run
    w.clock.now = "2026-11-20T00:00:01Z"
    assert sorted(m.expire()) == ["lapsed", "no-show"]

    # ---- restart 3: every job is finished, and stays finished
    balances = {name: w.ledger.balance(E.party(w.addr(name)), "TAO") for name in NAMES}
    w = host.restart(w, "2026-11-21T00:00:00Z")
    m = w.market
    done = {job_id: m.status(job_id) for job_id in m._jobs}
    assert done == {"direct": "settled", "drawn": "settled", "judged": "settled", "disputed": "settled", "fee": "settled",
                    "seed-1": "settled", "refused": "refunded", "fee-refused": "refunded", "lapsed": "refunded",
                    "no-show": "refunded", "cancelled": "refunded", "seed-2": "refunded"}
    assert sorted(job.job_id for job in m.settled_jobs()) == ["direct", "disputed", "drawn", "fee", "judged", "seed-1",
                                                              "seed-1/draw-2", "seed-1/draw-3"]
    for job_id in done:
        with pytest.raises(M.MarketError):
            m.settle(job_id)  # never paid twice, never refunded twice
        with pytest.raises(M.MarketError):
            m.mark_appeal(job_id)
    assert m.expire() == [] and m.auto_accept() == [] and m.close_bidding() == []
    assert {name: w.ledger.balance(E.party(w.addr(name)), "TAO") for name in NAMES} == balances
    w.ledger.verify()
    marks = json.loads(host.desk.read_text())[M.TERMINAL_KEY]
    assert set(marks) == set(done) and all(marks[job_id]["status"] == done[job_id] for job_id in done)
    assert _schemas(m).count(M.REFUND_SCHEMA) == 5 and _schemas(m).count(M.ACCEPT_SILENCE_SCHEMA) == 1


# ---------------------------------------------------------------- (2) Desk receipts: market time + posted value

def test_v15_s1b_the_job_receipt_fixes_the_market_time_and_the_value_across_a_restart(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    w.clock.now = "2026-11-13T06:00:00Z"
    m.post_job(w.job("ann", "j", 1, posted_utc=T0))  # the poster types a time 6 hours before the market's clock
    m.bid(w.bid("bob", "j"))
    m.post_job(w.seed_job("s", 1))
    assert _schemas(m, "j") == [M.JOB_SCHEMA, M.JOB_RECEIPT_SCHEMA, M.BID_SCHEMA]
    lines = m.journal()
    receipt = S.open_signed(lines[1], S.DOMAIN_JOB, signer=m.desk_address)  # signed by the Desk, nobody else
    assert receipt == {"schema": M.JOB_RECEIPT_SCHEMA, "netuid": NETUID, "job_id": "j", "validator": m.desk_address,
                       "job_sha256": lines[0]["payload_sha256"], "posted_value_usd_micro": 400 * MICRO, "lane": None,
                       "received_utc": "2026-11-13T06:00:00Z"}
    close = m.bid_close("j")
    assert close == "2026-11-16T15:00:00Z" != M.open_bid_close_utc(T0, "2026-11-20T00:00:00Z")
    new = host.restart(w, "2026-11-14T00:00:00Z", price=900)  # another price after the restart
    assert new.market.bid_close("j") == close  # from the market's time of the post, never from the typed time
    assert new.market._jobs["j"].posted_value_usd_micro == 400 * MICRO  # never priced again (B5)
    assert new.market.judge_fields("s")["value_usd_micro"] == 400 * MICRO
    new.clock.now = "2026-11-16T12:00:00Z"  # the bid close the typed time would give: still open
    new.market.bid(new.bid("cy", "j"))

    lines = host.lines()
    job_r, seed_r = _at(lines, M.JOB_RECEIPT_SCHEMA, "j"), _at(lines, M.JOB_RECEIPT_SCHEMA, "s")
    bob = w.keys["bob"]
    _stop(host, "Desk receipt of the job record of job j must be the next record", lines[:job_r] + lines[job_r + 1:])
    _stop(host, "ends before the Desk receipt of the last job record", lines[:job_r])
    _stop(host, "only the Desk signs", lines[:job_r] + [_resign(lines[job_r], bob, validator=w.addr("bob"))])
    _stop(host, "did not sign it", lines[:job_r] + [_resign(lines[job_r], bob)])  # names the Desk, signed by bob
    _stop(host, "another version of the job", lines[:job_r] + [_resign(lines[job_r], w.desk, job_sha256="ee" * 32)])
    _stop(host, "not between posted_utc and the deadline",
          lines[:job_r] + [_resign(lines[job_r], w.desk, received_utc="2026-11-12T23:59:59Z")])
    _stop(host, "follows no record", lines + [lines[job_r]])
    _stop(host, "unknown fields", lines[:job_r] + [_resign(lines[job_r], w.desk, note="x")])
    # the Desk file's own record of the seeded job must agree with the receipt (value, lane)
    _stop(host, "does not match its Desk receipt",
          lines[:seed_r] + [_resign(lines[seed_r], w.desk, posted_value_usd_micro=1)])


def test_v15_s1b_the_delivery_receipt_fixes_the_market_time_of_the_delivery(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "j")
    w.clock.now = CLOSE
    m.award(w.award("ann", "j", "bob"))
    w.clock.now = "2026-11-17T00:00:00Z"
    # FIX-O: 9 minutes earlier, inside the DEFS fix4 skew of 600 s (further off is refused: stricter merged rule)
    _deliver(w, "j", delivered_utc="2026-11-16T23:51:00Z")
    assert _schemas(m, "j")[-2:] == [M.DELIVERY_SCHEMA, M.DELIVERY_RECEIPT_SCHEMA]
    lines = m.journal()
    receipt = S.open_signed(lines[-1], S.DOMAIN_DELIVERY, signer=m.desk_address)
    assert receipt["received_utc"] == "2026-11-17T00:00:00Z" and receipt["supplier"] == w.addr("bob")
    assert receipt["delivery_record_sha256"] == lines[-2]["payload_sha256"] and receipt["delivery_sha256"] == "cd" * 32
    new = host.restart(w, "2026-11-18T00:00:00Z")
    assert new.market._jobs["j"].delivered_utc == "2026-11-17T00:00:00Z"
    new.clock.now = "2026-11-19T23:51:00Z"  # 72 h after the typed time
    assert new.market.auto_accept() == []
    new.clock.now = "2026-11-20T00:00:00Z"  # 72 h after the market's time
    assert new.market.auto_accept() == ["j"]

    accept = w.acceptance("ann", "j")
    _stop(host, "Desk receipt of the delivery record of job j must be the next record", lines[:-1] + [accept])
    _stop(host, "ends before the Desk receipt of the last delivery record", lines[:-1])
    _stop(host, "only the Desk signs", lines[:-1] + [_resign(lines[-1], w.keys["bob"], validator=w.addr("bob"))])
    _stop(host, "names another delivery", lines[:-1] + [_resign(lines[-1], w.desk, delivery_sha256="ee" * 32)])
    _stop(host, "names another delivery", lines[:-1] + [_resign(lines[-1], w.desk, supplier=w.addr("cy"))])
    _stop(host, "not between the post and the deadline",
          lines[:-1] + [_resign(lines[-1], w.desk, received_utc="2026-11-20T00:00:01Z")])
    # a second receipt of the same delivery follows no record
    _stop(host, "follows no record", lines + [lines[-1]])


# ---------------------------------------------------------------- (3) journaled Desk steps

def test_v15_s1b_the_award_by_rule_is_one_desk_record_with_a_restart_stable_hash(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "j", ("bob", "cy", "dee"))
    w.clock.now = CLOSE
    assert m.close_bidding() == ["j"] and m.status("j") == M.STATUS_AWARDED
    lines = m.journal()
    award = S.open_signed(lines[-1], S.DOMAIN_AWARD, signer=m.desk_address)
    assert award["schema"] == M.AUTO_AWARD_SCHEMA and award["supplier"] == m._jobs["j"].supplier
    assert award["factor_bp"] == BP and award["bid_close_utc"] == CLOSE
    first_hash = lines[-1]["payload_sha256"]
    assert m.references("j")["award_sha256"] == first_hash  # the hash a delivery names is the record's hash
    for _ in range(3):
        m.close_bidding(), m.expire(), m.open_draw("j")
    assert m.journal() == lines  # written once
    drawn = w.name_of(award["supplier"])
    delivery = w.delivery(drawn, "j")  # signed before the crash; it names the award's hash

    # a crash after the Desk file took the award and before the journal file took the record
    host.halt(w, drop=1)
    assert json.loads(host.desk.read_text())[M.OPEN_DRAWS_KEY]["j"]["awarded"] == award["supplier"]
    new = host.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_OPEN and new.market.journal() == lines[:-1]
    assert new.market.close_bidding() == ["j"] and new.market.status("j") == M.STATUS_AWARDED
    again = new.market.journal()
    assert again[:-1] == lines[:-1] and len(again) == len(lines)  # what the journal file held: byte for byte
    # the SAME record again (no clock time in it): the same payload, the same hash, signed by the Desk again
    _same_record_sealed_again(again[-1], lines[-1], new.market.desk_address)
    assert again[-1]["payload_sha256"] == first_hash == new.market.references("j")["award_sha256"]
    assert new.market.close_bidding() == [] and new.market.journal() == again  # and written once here too
    new.market.deliver(delivery)
    assert new.market.status("j") == M.STATUS_DELIVERED

    other = next(name for name in ("bob", "cy", "dee") if name != drawn)
    other_bid = m._jobs["j"].bids[w.addr(other)][1]
    _stop(host, "only the Desk signs", lines[:-1] + [_resign(lines[-1], w.keys[other], validator=w.addr(other))])
    _stop(host, "saved draw of this job does not match",
          lines[:-1] + [_resign(lines[-1], w.desk, supplier=w.addr(other), bid_sha256=other_bid)])
    _stop(host, "names another bid", lines[:-1] + [_resign(lines[-1], w.desk, bid_sha256=other_bid)])
    _stop(host, "names another bid close", lines[:-1] + [_resign(lines[-1], w.desk, bid_close_utc=T0)])
    _stop(host, "counts in full", lines[:-1] + [_resign(lines[-1], w.desk, factor_bp=5000)])
    _stop(host, "this job is not open", lines + [lines[-1]])
    # the poster cannot take the place of the rule: its own award of a drawn job is refused without the Desk's record
    _stop(host, "awarded by the Desk's rule first", lines[:-1] + [w.award("ann", "j", drawn)])


def test_v15_s1b_acceptance_by_silence_is_a_desk_record_and_is_paid_once_after_a_restart(tmp_path):
    """FIX-K (an owner ruling NC-I2, with an owner ruling b / an owner ruling): a buyer's silence is the customer's acceptance on
    EVERY job. On the buyer-checked job j it is the whole acceptance and j is paid once (as before). On the
    judges-checked job k it turns ONLY the customer's key: the Desk records the silence for k too, but no money
    moves until the judges' mark (the second key). CHANGED by design: until FIX-K auto_accept() skipped k and the
    replay refused a silence record of a judges-checked job ('not checked by its buyer')."""
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "j")
    _post(w, "k", check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    for job_id in ("j", "k"):
        m.award(w.award("ann", job_id, "bob"))
        _deliver(w, job_id)
    w.clock.now = M.add_hours(CLOSE, 72)
    assert sorted(m.auto_accept()) == ["j", "k"]  # NC-I2: silence = the customer's acceptance on every job
    lines = m.journal()
    at_j = _at(lines, M.ACCEPT_SILENCE_SCHEMA, "j")
    at_k = _at(lines, M.ACCEPT_SILENCE_SCHEMA, "k")
    silence = S.open_signed(lines[at_j], S.DOMAIN_ACCEPT, signer=m.desk_address)
    assert silence == {"schema": M.ACCEPT_SILENCE_SCHEMA, "netuid": NETUID, "job_id": "j", "validator": m.desk_address,
                       "delivery_sha256": "cd" * 32, "accept_bp": BP, "accept_utc": w.clock.now}
    silence_k = S.open_signed(lines[at_k], S.DOMAIN_ACCEPT, signer=m.desk_address)
    assert silence_k["job_id"] == "k" and silence_k["accept_bp"] == BP and silence_k["validator"] == m.desk_address
    # k: the customer's key is turned, the money waits for the judges' mark (two keys, an owner ruling)
    with pytest.raises(M.MarketError):
        m.settle("k")
    assert w.ledger.job_locked("k") is not None and m.settled_jobs() == []
    new = host.restart(w, M.add_hours(CLOSE, 73))
    assert new.market.status("j") == M.STATUS_ACCEPTED and new.market._jobs["j"].method == M.METHOD_SILENCE
    assert new.market.auto_accept() == [] and new.market.journal() == lines
    with pytest.raises(M.MarketError):
        new.market.settle("k")  # still no mark after the restart: nothing moves
    paid = new.market.settle("j")  # S1a had to refuse this settlement after a restart
    assert paid is not None and paid.supplier == new.addr("bob")
    again = host.restart(new, M.add_hours(CLOSE, 74))
    with pytest.raises(M.MarketError, match="not ready to settle"):
        again.market.settle("j")
    assert again.ledger.balance(E.party(again.addr("bob")), "TAO") == TAO - TAO // 10  # paid once (10% Treasury fee)
    assert again.ledger.job_locked("k") is not None  # k: still locked, waiting for the judges' mark

    def swapped(at, entry):
        return lines[:at] + [entry] + lines[at + 1:]

    bob = w.keys["bob"]
    _stop(host, "only the Desk signs", swapped(at_j, _resign(lines[at_j], bob, validator=w.addr("bob"))))
    _stop(host, "cannot come before the delivery", swapped(at_j, _resign(lines[at_j], w.desk, accept_utc=T0)))
    _stop(host, "silence accepts the whole award", swapped(at_j, _resign(lines[at_j], w.desk, accept_bp=5000)))
    _stop(host, "names another delivery", swapped(at_j, _resign(lines[at_j], w.desk, delivery_sha256="ee" * 32)))
    _stop(host, "no delivery waiting for acceptance", lines + [lines[at_j]])
    # FIX-K (NC-I2): k's silence is held to the same rules (once, whole award, Desk only); the old last line
    # ('not checked by its buyer') is replaced: a judges-checked job's silence is now a valid customer key
    _stop(host, "no delivery waiting for acceptance", lines + [lines[at_k]])
    _stop(host, "silence accepts the whole award", swapped(at_k, _resign(lines[at_k], w.desk, accept_bp=5000)))
    _stop(host, "only the Desk signs", swapped(at_k, _resign(lines[at_k], bob, validator=w.addr("bob"))))


def test_v15_s1b_a_late_rail_f_refusal_keeps_only_the_desk_silence_record_and_replays(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "f", ("bob", "cy", "dee"), rail="fee")
    w.clock.now = CLOSE
    m.close_bidding()
    _deliver(w, "f")
    w.clock.now = M.add_hours(CLOSE, 73)  # the 72 h review window is over; no tick has run
    kept = len(m.journal())
    m.accept(w.acceptance("ann", "f", 0))  # a refusal after the window does not reopen the job
    assert m.status("f") == M.STATUS_ACCEPTED and m._jobs["f"].method == M.METHOD_SILENCE
    assert _schemas(m)[kept:] == [M.ACCEPT_SILENCE_SCHEMA]  # the Desk's record; the late answer itself is not kept
    m.dispute(w.dispute_record("ann", "f"))
    assert len(m.journal()) == kept + 1 and m.fees_owed() == []
    new = host.restart(w, M.add_hours(CLOSE, 74))
    assert new.market.settle("f").rail == "fee"
    done = host.restart(new, M.add_hours(CLOSE, 75))
    assert done.market.status("f") == M.STATUS_SETTLED and done.market.settled_jobs()[0].posted_utc == T0


def test_v15_s1b_every_refund_that_ends_a_job_is_a_desk_record(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "r", check=M.CHECK_PROGRAM)  # refused by a program
    _post(w, "p", check=M.CHECK_PROGRAM)  # passed by a program
    _post(w, "x", ())                     # no bid: expires
    w.clock.now = CLOSE
    for job_id in ("r", "p"):
        m.award(w.award("ann", job_id, "bob"))
        _deliver(w, job_id)
    m.verdict("p", 9000, M.METHOD_PROGRAM, H)
    payer_accepts(w, "p")  # FIX-O (an owner ruling, two keys an owner ruling): the poster's full acceptance is the money key
    m.verdict("r", 1000, M.METHOD_PROGRAM, H)
    # FIX-O (an owner ruling): a program's refusal never refunds what the poster accepted. The refund of a
    # refused delivery comes from the poster's refusal (nothing accepted) and the judges' refusal of that rest
    payer_accepts(w, "r", accept_bp=0)
    m.verdict("r", 1000, M.METHOD_JUDGES, H)
    w.clock.now = REFUNDED_AT  # a first verdict of the judges is settled when its 72 h appeal window has closed
    before = w.ledger.balance(E.party(w.addr("ann")), "TAO")
    assert m.settle("r") is None and w.ledger.balance(E.party(w.addr("ann")), "TAO") == before + TAO
    lines = m.journal()
    refund = S.open_signed(lines[-1], S.DOMAIN_SETTLE, signer=m.desk_address)
    entry = w.ledger.entries[-1]
    assert entry.kind == E.KIND_REFUND and refund == {
        "schema": M.REFUND_SCHEMA, "netuid": NETUID, "job_id": "r", "job_sha256": m._jobs["r"].sha256,
        "validator": m.desk_address, "reason": M.REFUND_REFUSED, "rail": M.RAIL_ESCROW,
        "escrow_entry_hash": entry.hash, "refunded_utc": REFUNDED_AT}
    new = host.restart(w, REFUNDED_AT)
    assert new.market.status("r") == M.STATUS_REFUNDED
    with pytest.raises(M.MarketError, match="not ready to settle"):
        new.market.settle("r")  # never refunded twice

    def desk_refund(job_id, **over):
        record = {**refund, "job_id": job_id, "job_sha256": m._jobs[job_id].sha256, **over}
        return S.seal(record, S.DOMAIN_SETTLE, w.desk).to_dict()

    _stop(host, "only the Desk signs", lines[:-1] + [_resign(lines[-1], w.keys["bob"], validator=w.addr("bob"))])
    _stop(host, "another version of the job", lines[:-1] + [desk_refund("r", job_sha256="ee" * 32)])
    _stop(host, "not on the job's rail", lines[:-1] + [desk_refund("r", rail="fee")])
    _stop(host, "a refund ends a refused delivery", lines[:-1] + [desk_refund("r", reason="other")])
    _stop(host, "only a job without a delivery expires", lines[:-1] + [desk_refund("r", reason=M.REFUND_EXPIRED)])
    _stop(host, "only a seeded task with drawn results", lines[:-1] + [desk_refund("r", reason=M.REFUND_NONE_PASSED)])
    # another refund record than the one the Desk file holds a copy of: the two files do not tell one story
    _stop(host, "closing record 1 of job r in the Desk file", lines[:-1] + [desk_refund("r", escrow_entry_hash="ee" * 32)])
    _stop(host, "only a refused delivery is refunded this way", lines + [lines[-1]])  # never twice
    _stop(host, "only a refused delivery is refunded this way", lines + [desk_refund("p")])  # never an ACCEPTED job
    _stop(host, "expires only after its deadline", lines + [desk_refund("x", reason=M.REFUND_EXPIRED)])

    new.clock.now = "2026-11-20T00:00:01Z"
    assert new.market.expire() == ["x"]
    expired = S.open_signed(new.market.journal()[-1], S.DOMAIN_SETTLE, signer=new.market.desk_address)
    assert expired["reason"] == M.REFUND_EXPIRED and expired["escrow_entry_hash"] == new.ledger.entries[-1].hash
    host.halt(new)
    done = host.boot("2026-11-21T00:00:00Z")
    assert done.market.status("x") == M.STATUS_REFUNDED and done.market.expire() == []
    assert done.market.settle("p") is not None  # the passed job is still paid, once


# ---------------------------------------------------------------- (4) seeded tasks: co-results, split settlements

def _seeded(w, job_id, lead_q, co_q=(), unmarked=0):
    """A seeded task up to its marks: three bids, the award to the lead, co-results of the next drawn suppliers
    (delivered BEFORE the lead's), the lead's result with mark lead_q, the co-results' marks co_q; `unmarked`
    further co-results get no mark. Returns the drawn names in draw order."""
    m = w.market
    m.post_job(w.seed_job(job_id, 2))
    for name in ("bob", "cy", "dee"):
        m.bid(w.bid(name, job_id))
    names = [w.name_of(address) for address, _share in m.seed_draw(job_id)]
    j6_applications_closed(w, job_id)  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", job_id, names[0]))
    for name in names[1:1 + len(co_q) + unmarked]:
        m.seed_codeliver(w.delivery(name, job_id))
    m.deliver(w.delivery(names[0], job_id))
    m.verdict(job_id, lead_q, M.METHOD_JUDGES, H)
    for name, quality in zip(names[1:], co_q):
        m.seed_coverdict(job_id, w.addr(name), quality, H)
    # FIX-N (DEFS two keys an owner ruling; an owner ruling): a seeded task is paid only when its requester's
    # key is in too (the judges' marks alone never credit it, as DEFS J2); every result is delivered BEFORE the
    # acceptance (it freezes the result set)
    m.accept(w.acceptance("requester", job_id))
    return names


def test_v15_s1b_a_seeded_split_replays_only_as_the_exact_set_the_rank_rule_gives(tmp_path):
    host, w = _first(tmp_path)
    m, desk = w.market, w.desk
    m.post_job(w.job("ann", "o"))
    lead, second, third = _seeded(w, "seed-1", 8000, (9500, 6000))
    a = len(m.journal())
    b, c = a + 1, a + 2
    assert m.settle("seed-1") is not None
    lines = m.journal()
    sets = [S.parse(item).record() for item in lines[a:]]
    assert [r["job_id"] for r in sets] == ["seed-1/draw-2", "seed-1", "seed-1/draw-3"]  # rank order: 9500, 8000, 6000
    assert {r["escrow_entry_hash"] for r in sets} == {w.ledger.entries[-1].hash}  # ONE escrow entry for the set
    assert [r["refund_units"] for r in sets] == [2 * TAO - sum(r["gross_units"] for r in sets), 0, 0]
    assert all(S.parse(item).signer == m.desk_address for item in lines[a:])
    new = host.restart(w, w.clock.now)  # FIX-B2: J6 moved the clock past T0; a restart never goes back in time
    assert [job.job_id for job in new.market.settled_jobs()] == ["seed-1/draw-2", "seed-1", "seed-1/draw-3"]

    # a crash after the Desk file took the set and before the journal file had more than its first record
    host.halt(w, drop=2)
    crashed = host.boot(w.clock.now)  # FIX-B2: J6 moved the clock past T0
    assert crashed.market.journal() == lines and crashed.market.settled_jobs() == m.settled_jobs()
    assert crashed.market.replay_notes() == [
        "job seed-1: 2 closing record(s) taken from the Desk file (the journal did not hold them)"]
    new.market._save_desk_counts()  # the Desk file after its next save: no copy of the closing records any more

    g, d = sets[0]["gross_units"], TAO // 100
    richer = {"gross_units": g + d, "supplier_units": g + d,
              "gross_usd_micro": M._round_half_up(Fraction((g + d) * 400 * MICRO, TAO))}
    none_passed = S.seal({"schema": M.REFUND_SCHEMA, "netuid": NETUID, "job_id": "seed-1", "job_sha256": m._jobs["seed-1"].sha256,
                          "validator": m.desk_address, "reason": M.REFUND_NONE_PASSED, "rail": M.RAIL_ESCROW,
                          "escrow_entry_hash": "ee" * 32, "refunded_utc": T0}, S.DOMAIN_SETTLE, desk).to_dict()
    for match, journal in [
        ("only a part of this seeded task's settlements", lines[:c]),
        ("not the next one the rank rule gives", lines[:a] + [lines[b], lines[a], lines[c]]),
        ("not the next one the rank rule gives", lines[:a] + [_resign(lines[a], desk, **richer)] + lines[b:]),
        ("do not add up to gross_units", lines[:a] + [_resign(lines[a], desk, gross_units=g + 1)]),
        ("not gross_units at the settlement's own quote", lines[:a] + [_resign(lines[a], desk, gross_usd_micro=1)]),
        ("paid in full, without tax", lines[:a] + [_resign(lines[a], desk, tax_units=1, supplier_units=g - 1)]),
        ("share one escrow entry and one time", lines[:b] + [_resign(lines[b], desk, escrow_entry_hash="ee" * 32)]),
        ("share one escrow entry and one time", lines[:b] + [_resign(lines[b], desk, settled_utc="2026-11-13T00:00:01Z")]),
        ("carries the refund", lines[:b] + [_resign(lines[b], desk, refund_units=1)]),
        ("stand together", lines[:b] + [w.bid("bob", "o")] + lines[b:]),
        ("no further result to pay", lines + [lines[c]]),
        ("only the Desk signs", lines[:a] + [_resign(lines[a], w.keys[second], validator=w.addr(second))]),
        ("does not match the replayed job", lines[:a] + [_resign(lines[a], desk, supplier=w.addr(third))]),
        ("is settled, not refunded", lines[:a] + [none_passed]),
    ]:
        _stop(host, match, journal)

    # co-results: only a drawn supplier, once, marked by the judges, once
    award = _at(lines, M.AWARD_SCHEMA, "seed-1")
    co = _at(lines, M.DELIVERY_SCHEMA, "seed-1")  # the first co-delivery (it stands before the lead's delivery)
    mark = _at(lines, M.VERDICT_SCHEMA, "seed-1/draw-2")
    assert S.parse(lines[co]).signer == w.addr(second) and co < _at(lines, M.VERDICT_SCHEMA, "seed-1")
    early = S.seal({"schema": M.VERDICT_SCHEMA, "netuid": NETUID, "job_id": "seed-1/draw-3", "validator": m.desk_address,
                    "quality_bp": 6000, "accept_bp": BP, "method": M.METHOD_JUDGES, "proof_sha256": H,
                    "verdict_utc": T0}, S.DOMAIN_VERDICT, desk).to_dict()
    for match, journal in [
        ("only the awarded supplier may deliver", lines[:award + 1] + [w.delivery("ann", "seed-1")]),
        ("this supplier has delivered already", lines[:co + 2] + lines[co:co + 2]),
        ("has not delivered a result", lines[:award + 1] + [early]),
        ("unknown job", lines[:award + 1] + [_resign(early, desk, job_id="o/draw-2")]),  # not a seeded task
        ("unknown job", lines[:award + 1] + [_resign(early, desk, job_id="seed-9/draw-2")]),
        ("already marked", lines[:mark + 1] + [lines[mark]]),
        ("marked by the judges", lines[:mark] + [_resign(lines[mark], desk, method=M.METHOD_PROGRAM)]),
        ("only the Desk signs", lines[:mark] + [_resign(lines[mark], w.keys[second], validator=w.addr(second))]),
    ]:
        _stop(host, match, journal)


def test_v15_s1b_the_other_shapes_of_a_seeded_task_replay_too(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _seeded(w, "none", 3000, (2000,))  # no result passes the gate: the lock goes back
    before = w.ledger.balance(E.TREASURY_SEED, "TAO")
    assert m.settle("none") is None and w.ledger.balance(E.TREASURY_SEED, "TAO") == before + 2 * TAO
    refund = S.open_signed(m.journal()[-1], S.DOMAIN_SETTLE, signer=m.desk_address)
    assert refund["reason"] == M.REFUND_NONE_PASSED and refund["escrow_entry_hash"] == w.ledger.entries[-1].hash
    _seeded(w, "lead-only", 8000, unmarked=1)  # a co-result without a mark: only the lead is paid
    assert m.settle("lead-only").job_id == "lead-only"
    names = _seeded(w, "co-only", 3000, (9000,))  # the lead is refused, a drawn supplier passes
    paid = m.settle("co-only")
    assert paid.job_id == "co-only/draw-2" and paid.supplier == w.addr(names[1])
    assert _schemas(m, "co-only")[-1] == M.SETTLEMENT_SCHEMA and m.status("co-only") == M.STATUS_SETTLED
    new = host.restart(w, w.clock.now)  # FIX-B2: J6 moved the clock past T0; a restart never goes back in time
    assert [new.market.status(job_id) for job_id in ("none", "lead-only", "co-only")] == ["refunded", "settled", "settled"]
    assert [job.job_id for job in new.market.settled_jobs()] == ["lead-only", "co-only/draw-2"]
    for job_id in ("none", "lead-only", "co-only"):
        with pytest.raises(M.MarketError, match="not ready to settle"):
            new.market.settle(job_id)
    _seeded(new, "later", 9000)  # a later seeded award is drawn from the same finished jobs after the restart
    assert new.market.settle("later").job_id == "later"
    done = host.restart(new, new.clock.now)  # FIX-B2: as above
    assert done.market.status("later") == M.STATUS_SETTLED and done.ledger.balance(E.TREASURY_SEED, "TAO") == before + 2 * TAO - (
        sum(job.gross_units for job in done.market.settled_jobs()))


def test_v15_s1b_a_new_job_id_may_not_look_like_a_drawn_result_and_replay_takes_the_exact_id_first(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    for bad in ("x/draw-1", "seed-1/draw-2", "a/b/draw-0003"):
        # FIX-N: the merged text (DEFS reserved ids: incidents, or <job id>/draw-N); the same refusal
        with pytest.raises(M.MarketError, match=r"this job id is reserved \(incidents, or the form <job id>/draw-N"):
            m.post_job(w.job("ann", bad))
    for fine in ("x/draw-1x", "draw-1", "x/draws-2"):
        assert m.post_job(w.job("ann", fine)) == fine
    host.halt(w)
    lines = host.lines()
    # an OLD journal may hold such an id (a Rail F job here: it locks nothing): the exact job is found first
    old = w.job("ann", "old/draw-1", 1, rail="fee")
    receipt = S.seal({"schema": M.JOB_RECEIPT_SCHEMA, "netuid": NETUID, "job_id": "old/draw-1", "validator": m.desk_address,
                      "job_sha256": S.parse(old).payload_sha256, "posted_value_usd_micro": 400 * MICRO, "lane": None,
                      "received_utc": T0}, S.DOMAIN_JOB, w.desk).to_dict()
    verdict = S.seal({"schema": M.VERDICT_SCHEMA, "netuid": NETUID, "job_id": "old/draw-1", "validator": m.desk_address,
                      "quality_bp": 9000, "accept_bp": BP, "method": M.METHOD_JUDGES, "proof_sha256": H,
                      "verdict_utc": T0}, S.DOMAIN_VERDICT, w.desk).to_dict()
    new = host.boot(replay=False)
    assert new.market.replay_journal(lines + [old, receipt]) == len(lines) + 2
    assert new.market.status("old/draw-1") == M.STATUS_OPEN
    _stop(host, "no delivery waiting for a verdict", lines + [old, receipt, verdict])  # the job itself, not a result of "old"


# ---------------------------------------------------------------- (5) the finished-job marker, _settled, amounts

def _accepted(tmp_path, ask=None):
    """Job j (one bidder: a direct award, a = 0.5) delivered and accepted by its buyer, at the bid close."""
    host, w = _first(tmp_path)
    w.market.post_job(w.job("ann", "j"))
    w.market.bid(w.bid("bob", "j", ask))
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "j", "bob"))
    _deliver(w, "j")
    w.market.accept(w.acceptance("ann", "j"))
    return host, w


def test_v15_s1b_a_finished_job_is_marked_under_its_own_desk_file_key(tmp_path):
    host, w = _accepted(tmp_path)
    m = w.market
    raw = json.loads(host.desk.read_text())
    assert M.TERMINAL_KEY not in raw and "j" in raw[M.OPEN_DRAWS_KEY]  # nothing finished: the file keeps its older form
    paid = m.settle("j")
    raw = json.loads(host.desk.read_text())
    marker = raw[M.TERMINAL_KEY]["j"]
    assert marker == {"status": "settled", "day": "2026-11-16", "utc": CLOSE, "posted_value_usd_micro": 400 * MICRO,
                      "award_factor_bp": 5000, "records": [m.journal()[-1]]}
    assert "j" not in raw[M.OPEN_DRAWS_KEY]  # the draw entry is pruned; the marker keeps its factor
    w.ledger.save(host.ledger)  # FIX-W: the ledger file is written before the Desk file (the order every live step keeps)
    fresh = host.boot(CLOSE, replay=False)  # the file loads: the marker key is never read as a day
    assert fresh.market._terminal == {"j": marker} and M.TERMINAL_KEY not in fresh.market._desk_posts
    with pytest.raises(M.MarketError, match="already used \\(a finished job\\)"):
        fresh.market.post_job(fresh.job("ann", "j"))  # also before any replay
    new = host.restart(w, CLOSE)
    assert new.market.settled_jobs() == [paid] and paid.award_factor_bp == 5000  # B2 + B3: rebuilt, a = 0.5 kept
    new.market._save_desk_counts()
    raw = json.loads(host.desk.read_text())
    kept = raw[M.TERMINAL_KEY]["j"]
    assert "records" not in kept  # the journal holds the settlement: the marker's copy is dropped

    for bad in ({"status": "open"}, {"award_factor_bp": 7000}, {"day": "2026-11-17"}, {"extra": 1}, {"records": []},
                {"posted_value_usd_micro": -1}, {"utc": "yesterday"}):
        host.desk.write_text(json.dumps({**raw, M.TERMINAL_KEY: {"j": {**kept, **bad}}}))
        with pytest.raises(M.MarketError, match="finished jobs"):
            host.boot(replay=False)
    # without the marker the award factor of the finished job is not known: STOP, never a silent 10,000
    host.desk.write_text(json.dumps({key: value for key, value in raw.items() if key != M.TERMINAL_KEY}))
    _stop(host, "its credit factor is not known")


def test_v15_s1b_a_crash_around_a_payment_never_loses_it_and_never_pays_twice(tmp_path):
    host, w = _accepted(tmp_path)
    m = w.market

    def files(*content):
        if content:
            for path, data in zip((host.ledger, host.desk, host.journal), content):
                path.write_bytes(data)
        return host.ledger.read_bytes(), host.desk.read_bytes(), host.journal.read_bytes()

    host.halt(w)
    ledger0, desk0, journal0 = files()  # the three files right before the payment
    paid = m.settle("j")
    lines, bob = m.journal(), w.ledger.balance(E.party(w.addr("bob")), "TAO")
    host.halt(w)
    ledger1, desk1, journal1 = files()  # ... and right after it

    # (a) the Desk file took the marker; the journal file never took the settlement
    files(ledger1, desk1, journal0)
    a = host.boot(CLOSE)
    assert a.market.status("j") == M.STATUS_SETTLED and a.market.settled_jobs() == [paid] and a.market.journal() == lines
    assert a.market.replay_notes() == ["job j: 1 closing record(s) taken from the Desk file (the journal did not hold them)"]
    with pytest.raises(M.MarketError, match="not ready to settle"):
        a.market.settle("j")
    assert a.ledger.balance(E.party(a.addr("bob")), "TAO") == bob

    # (b) the ledger moved; neither the Desk file nor the journal file took anything
    files(ledger1, desk0, journal0)
    b = host.boot(CLOSE)
    assert b.market.status("j") == M.STATUS_SETTLED and b.market.settled_jobs() == []  # closed; no credit is guessed
    (note,) = b.market.replay_notes()
    assert "job j: closed as settled from the escrow ledger" in note and "a person must review" in note
    with pytest.raises(M.MarketError, match="not ready to settle"):
        b.market.settle("j")  # never paid twice
    assert b.ledger.balance(E.party(b.addr("bob")), "TAO") == bob
    b.market._save_desk_counts()  # the next save prunes the draw entry; the marker made at the replay keeps the factor
    raw = json.loads(host.desk.read_text())
    assert raw[M.TERMINAL_KEY]["j"] == {"status": "settled", "day": "2026-11-16", "utc": CLOSE,
                                        "posted_value_usd_micro": 400 * MICRO, "award_factor_bp": 5000}
    assert "j" not in raw[M.OPEN_DRAWS_KEY]
    again = host.boot(CLOSE)  # a second restart tells the same story (no STOP for a factor that is not known)
    assert again.market.status("j") == M.STATUS_SETTLED and again.market.replay_notes() == [note]
    assert again.market._jobs["j"].award_factor_bp == 5000

    # (c) the ledger file is from before the payment the journal holds
    files(ledger0, desk1, journal1)
    _stop(host, "the journal closes this job but the escrow ledger still holds its lock")
    # (d) the ledger file holds no lock for a job the journal holds
    host.ledger.unlink()
    _stop(host, "this job has no lock in the escrow ledger")
    # (e) the Desk file marks the job, the journal leaves it open and the marker holds no copy of the record:
    #     the escrow ledger decides - closed there = closed (reported), still locked there = two stories
    bare = json.loads(desk1)
    del bare[M.TERMINAL_KEY]["j"]["records"]
    files(ledger1, json.dumps(bare).encode(), journal0)
    e = host.boot(CLOSE)
    assert e.market.status("j") == M.STATUS_SETTLED and e.market.replay_notes() == [note]
    files(ledger0, json.dumps(bare).encode(), journal0)
    _stop(host, "Desk file marks this job as settled but the journal leaves it accepted")
    # (f) the Desk file marks a job the journal does not hold at all (an empty journal never lifts a stop)
    files(ledger1, desk1, b"")
    _stop(host, "marks this job as finished but the journal does not hold it")
    # (g) no marker, no journal: money still locked for a job nobody knows is reported for a person
    # FIX-Y5 (an owner ruling, 'always reported as note/incident'): desk0 still holds the signed copy of the
    # buyer's full acceptance (FIX-J H-3 an owner ruling: kept until a start whose journal holds it). The journal does not hold
    # the job, so that acceptance is HELD - not taken, not dropped, the id stays used - and EVERY start says so, whatever
    # the ledger holds (before FIX-Y only when the ledger had no entry of the job). The orphan lock report is unchanged.
    held = ("job j: the Desk file holds a pending acceptance of a job the journal does not hold; it was NOT taken and "
            "is kept (a person must review)")
    files(ledger0, desk0, b"")
    g = host.boot(CLOSE)
    assert g.market.replay_notes() == [
        "job j: the escrow ledger holds a lock for a job the journal does not hold (a person must review)", held]
    kinds = [(item.kind, item.job_id) for item in g.market.incidents()]
    assert (M.INCIDENT_ORPHAN_LOCK, "j") in kinds and (M.INCIDENT_PENDING_HELD, "j") in kinds
    assert [(row["job_id"], row["lock_open"]) for row in g.market.pending_acceptances_held()] == [("j", True)]
    files(ledger1, desk0, b"")  # ... a lock that is closed in the ledger is history (no orphan lock note)
    closed = host.boot(CLOSE)
    assert closed.market.replay_notes() == [held]  # X-1: the held acceptance is still reported
    assert [(row["job_id"], row["lock_open"]) for row in closed.market.pending_acceptances_held()] == [("j", False)]
    # (h) a marker holds closing records of its own job only
    other = json.loads(desk1)
    other[M.TERMINAL_KEY]["j"]["records"] = [_resign(lines[-1], w.desk, job_id="k")]
    files(ledger1, json.dumps(other).encode(), journal0)
    _stop(host, "marker of a finished job holds a record of another job")


def test_v15_s1b_a_settlement_replays_only_with_the_amounts_the_job_and_the_ledger_give(tmp_path):
    host, w = _accepted(tmp_path, TAO // 2)  # the award is half the budget: the other half goes back
    m, desk = w.market, w.desk
    w.clock.now = CLOSE
    m.post_job(w.job("ann", "f", 1, rail="fee", deadline_utc="2026-11-30T00:00:00Z", check=M.CHECK_PROGRAM))
    m.bid(w.bid("bob", "f"))
    w.clock.now = "2026-11-25T12:00:00Z"
    m.award(w.award("ann", "f", "bob"))
    _deliver(w, "f")
    m.verdict("f", 9000, M.METHOD_PROGRAM, H)
    payer_accepts(w, "f")  # FIX-O (an owner ruling, two keys an owner ruling): the poster's full acceptance is paid (Rail F fee)
    assert m.settle("f").rail == "fee"
    paid = m.settle("j")
    assert (paid.gross_units, paid.gross_usd_micro, paid.tax_usd_micro) == (TAO // 2, 200 * MICRO, 20 * MICRO)
    lines = m.journal()
    fee, last = _at(lines, M.SETTLEMENT_SCHEMA, "f"), lines[-1]
    new = host.restart(w, w.clock.now)
    assert [job.job_id for job in new.market.settled_jobs()] == ["f", "j"]
    new.market._save_desk_counts()  # the markers hold no copy of the records any more

    def forged(**changes):
        return lines[:-1] + [_resign(last, desk, **changes)]

    whole = {"gross_units": TAO, "supplier_units": TAO - TAO // 10, "tax_units": TAO // 10, "refund_units": 0,
             "gross_usd_micro": 400 * MICRO, "tax_usd_micro": 40 * MICRO}
    for match, journal in [
        ("does not pay the accepted share of the award", forged(**whole)),  # FIX-R: merged DEFS text (as FIX-O r5i)
        ("refund is not the rest of the lock", forged(refund_units=0)),
        ("not the job's demand creator", forged(credit_to=w.addr("bob"))),
        ("do not add up to gross_units", forged(supplier_units=TAO // 2)),
        ("not gross_units at the settlement's own quote", forged(gross_usd_micro=200 * MICRO + 1)),
        ("not tax_units at the settlement's own quote", forged(tax_usd_micro=1)),
        ("not a price of its asset", forged(quote="none")),
        ("does not match the replayed job: asset", forged(asset="ALPHA:77")),
        ("does not match the replayed job: quality_bp", forged(quality_bp=1)),
        # the form is right, the job's rules are met, but the escrow ledger entry says otherwise
        ("amounts are not those of its escrow ledger entry", forged(tax_units=0, supplier_units=TAO // 2, tax_usd_micro=0)),
        ("names another escrow ledger entry", forged(escrow_entry_hash="ee" * 32)),
        ("a Rail F settlement moves no escrow", lines[:fee] + [_resign(lines[fee], desk, escrow_entry_hash="ee" * 32)]),
        ("names another posting time", lines[:fee] + [_resign(lines[fee], desk, posted_utc=T0)]),
        ("tax_usd_micro is above gross_usd_micro", lines[:fee] + [_resign(lines[fee], desk, tax_usd_micro=401 * MICRO)]),
        ("not on the job's rail", lines[:-1] + [_resign(last, desk, rail="fee", treasury_fee_address=None,
                                                        treasury_holder=None, posted_utc=T0)]),
    ]:
        _stop(host, match, journal)


# ---------------------------------------------------------------- (6) mark_appeal: snapshot + restore on a failed save

def _no_disk(*_args, **_kwargs):
    raise OSError(28, "No space left on device")


def test_v15_s1b_a_failed_save_takes_no_verdict_and_no_dispute_either(tmp_path, monkeypatch):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "k", check=M.CHECK_JUDGES)
    _post(w, "d")
    w.clock.now = CLOSE
    for job_id in ("k", "d"):
        m.award(w.award("ann", job_id, "bob"))
        _deliver(w, job_id)
    m.fix_judge_round("k", 1000)  # k has a persisted judging record: its verdict is saved with it
    records, journal, on_disk = json.loads(json.dumps(m._job_lanes)), m.journal(), host.desk.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(M.os, "replace", _no_disk)
        for call in (lambda: m.verdict("k", 9000, M.METHOD_JUDGES, H),
                     lambda: m.dispute(w.dispute_record("bob", "d")),
                     lambda: m.accept(w.acceptance("ann", "d", 5000))):
            with pytest.raises(M.MarketError, match="cannot be written"):
                call()
    assert [m.status(job_id) for job_id in ("k", "d")] == [M.STATUS_DELIVERED] * 2
    assert m._jobs["k"].verdict_utc is None and m._jobs["k"].quality_bp is None and m._jobs["d"].disputed is False
    assert m._job_lanes == records and m.journal() == journal and host.desk.read_bytes() == on_disk
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("k")  # nothing is paid on a verdict the journal does not hold
    payer_accepts(w, "k")  # FIX-R (an owner ruling, two keys an owner ruling): the payer's key; the judges' verdict below is the mark
    m.verdict("k", 9000, M.METHOD_JUDGES, H)  # the same calls work once the disk does
    m.dispute(w.dispute_record("bob", "d"))
    new = host.restart(w, CLOSE)
    assert [new.market.status(job_id) for job_id in ("k", "d")] == [M.STATUS_ACCEPTED, M.STATUS_REVIEW]
    assert new.market.settle("k") is not None


def test_v15_s1b_a_failed_save_leaves_the_appeal_unused_and_nothing_half_set(tmp_path, monkeypatch):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "j", check=M.CHECK_JUDGES)  # no persisted judging record before the appeal
    _post(w, "k", check=M.CHECK_JUDGES)  # a persisted judging record from fix_judge_round
    w.clock.now = CLOSE
    for job_id in ("j", "k"):
        m.award(w.award("ann", job_id, "bob"))
        _deliver(w, job_id)
    m.fix_judge_round("k", 1000)
    for job_id in ("j", "k"):
        payer_accepts(w, job_id)  # FIX-R (an owner ruling, as FIX-B2 v14 _appealed): the payer's key, then the mark, then the appeal
        m.verdict(job_id, 3000, M.METHOD_JUDGES, H)
    assert "j" not in m._job_lanes and m._job_lanes["k"]["appeal"] is False
    records, journal, on_disk = json.loads(json.dumps(m._job_lanes)), m.journal(), host.desk.read_bytes()

    for job_id in ("j", "k"):
        with monkeypatch.context() as patch:
            patch.setattr(M.os, "replace", _no_disk)
            with pytest.raises(M.MarketError, match="cannot be written"):
                m.mark_appeal(job_id)
        job = m._jobs[job_id]
        assert (job.status, job.appealed) == (M.STATUS_ACCEPTED, False)  # not left in review, the appeal not consumed
        assert m._job_lanes == records and m.journal() == journal and host.desk.read_bytes() == on_disk
    assert m.judge_fields("k")["appeal"] is False

    new = host.restart(w, CLOSE)  # nothing of the failed appeals is on disk either
    for job_id in ("j", "k"):
        assert new.market.status(job_id) == M.STATUS_ACCEPTED
        assert new.market.mark_appeal(job_id)["appeal"] is True  # the one appeal is still there, and works
        assert new.market.status(job_id) == M.STATUS_REVIEW
        with pytest.raises(M.MarketError, match="already appealed"):
            new.market.mark_appeal(job_id)
    assert _schemas(new.market).count(M.APPEAL_REOPEN_SCHEMA) == 2
    lines = new.market.journal()
    reopen = _at(lines, M.APPEAL_REOPEN_SCHEMA, "j")
    for late in (M.add_hours(CLOSE, M.APPEAL_WINDOW_HOURS + 1), T0):  # after the window; before the verdict
        _stop(host, "appeal window", lines[:reopen] + [_resign(lines[reopen], w.desk, appeal_utc=late)])
    again = host.restart(new, CLOSE)
    assert [again.market.status(job_id) for job_id in ("j", "k")] == [M.STATUS_REVIEW] * 2
    again.market.verdict("j", 9000, M.METHOD_JUDGES, H)
    assert again.market.settle("j") is not None


# ---------------------------------------------------------------- (7) the fee-owed paths obey the STOP

def test_v15_s1b_a_stopped_market_writes_nothing_through_the_fee_owed_paths(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "f", ("bob", "cy", "dee"), rail="fee")
    w.clock.now = CLOSE
    m.close_bidding()
    m.cancel(S.seal({"schema": M.CANCEL_SCHEMA, "netuid": NETUID, "job_id": "f", "job_sha256": m._jobs["f"].sha256,
                     "poster": w.addr("ann"), "cancel_utc": CLOSE}, S.DOMAIN_CANCEL, w.keys["ann"]).to_dict())
    assert [item["job_id"] for item in m.fees_owed()] == ["f"]  # cancelled after bid close: the Treasury fee is owed
    host.halt(w)
    lines = host.lines()
    forged = lines[:-1] + [_resign(lines[-1], w.keys["bob"], poster=w.addr("bob"))]
    s = _stop(host, "only the job's poster may cancel", forged)  # the replay fails: the market is STOPPED
    on_disk = host.desk.read_bytes()
    for call in (lambda: s.market.fees_owed_overdue(s.addr("ann")),
                 lambda: s.market.owed_fee_job("f"),
                 lambda: s.market.settle_fee_owed("f", {"ok": True, "job_id": "f"}),
                 lambda: s.market.post_job(s.job("ann", "g"))):
        with pytest.raises(M.MarketStopped, match="STOPPED"):
            call()
    assert host.desk.read_bytes() == on_disk and [item["job_id"] for item in s.market.fees_owed()] == ["f"]
    assert s.market.replay_journal(lines) == len(lines)  # a good replay lifts the stop
    assert s.market.status("f") == M.STATUS_REFUNDED
    assert s.market.fees_owed_overdue(s.addr("ann")) == []  # owed, but for less than the grace time
    assert s.market.owed_fee_job("f").job_id == "f"
    s.clock.now = M.add_hours(CLOSE, M.FEE_OWED_GRACE_HOURS + 1)
    with pytest.raises(M.MarketError, match="owes a Treasury fee"):
        s.market.post_job(s.job("ann", "g", 1, deadline_utc="2026-12-10T00:00:00Z"))
