"""Judges v15 S1c (audit V14 C1): the market's OWN journal file and its start from files.

One _keep() call is one unit: one line of a hash-linked file, written in one write and made durable (fsync of the
file and of its folder), after the escrow ledger file and the Desk file. A marketplace with a journal file replays
that file at its start, before any other call and also when it is empty; it appends the closing records it had to
take from the Desk file's markers, removes a cut last unit, and reports all of it in replay_notes(). A journal
from before v15 is refused with a clear text. A write that fails STOPS the marketplace until a new start.

Every restart here is a REAL restart: the first process writes its three files step by step (the test saves
nothing), then every object is built again - keys from their seeds, the ledger from its file, the marketplace
from the Desk file and its journal file. A crash is a BaseException raised in the middle of a step."""

from __future__ import annotations

import hashlib
import json
import os

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)
from bittensor import sp_core

from _eco_util import H, NETUID, TAO, Clock, World
from roa.common.canonical import canonical_json, hash_canonical
from roa.common.keys import SR25519, key_type_code
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import policing
from roa.economy import signed as S
from roa.economy.members import Member, Members
from roa.economy.oracle import MICRO, StaticOracle
from roa.economy.params import launch_params

NAMES = ("ann", "bob", "cy", "dee")
T0 = "2026-11-13T00:00:00Z"
CLOSE = "2026-11-16T12:00:00Z"  # bid close of an open job posted at T0 with the default deadline (2026-11-20)
FIELDS = ("record", "sha256", "status", "bids", "supplier", "award_units", "award_sha256", "delivery_sha256", "delivered_utc",
          "accept_bp", "quality_bp", "method", "proof_sha256", "draw", "co", "lane", "posted_value_usd_micro",
          "award_factor_bp", "bid_close_utc", "short_window", "rail", "appealed", "verdict_utc", "received_utc", "auto_awarded")
ORPHAN = "the escrow ledger holds a lock for a job the journal does not hold"
#: v15 decision 15 (test only): why a marketplace whose process the test has ended takes nothing more (Host.gone)
GONE = "TEST: the process that ran this marketplace is gone"


#: v15 decision 15 (test only): every Host a test made. When the test is over, whatever still runs on them is
#: ended (end_every_process), so no test leaves a lock descriptor open behind it.
HOSTS: list = []


@pytest.fixture(autouse=True)
def end_every_process():
    yield
    while HOSTS:
        HOSTS.pop().gone()


class PowerCut(BaseException):
    """The process dies here. Not an Exception: no handler of the market may catch it."""


def _die(*_args, **_kwargs):
    raise PowerCut()


def _key(name):
    """The same throwaway TEST key every time: a restart rebuilds its keys from nothing but the name."""
    seed = hashlib.sha256(b"judges v15 s1c test key " + name.encode()).digest()
    return sp_core.Keypair.create_from_seed(seed, crypto_type=key_type_code(SR25519))


FEE_ADDRESS = _key("treasury fee").ss58_address


class Host:
    """What a validator host keeps on disk: the escrow ledger file, the Desk file and the journal file. The
    MARKET writes all three itself; the test only reads them, or puts back an earlier copy to play a crash."""

    def __init__(self, tmp_path):
        self.folder = tmp_path
        self.ledger, self.desk, self.journal = tmp_path / "escrow.json", tmp_path / "desk.json", tmp_path / "journal.jsonl"
        HOSTS.append(self)

    def files(self, *content):
        """The bytes of (ledger, Desk file, journal); None = no such file. With content: put these back first."""
        paths = (self.ledger, self.desk, self.journal)
        for path, data in zip(paths, content):
            if data is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_bytes(data)
        return tuple(path.read_bytes() if path.exists() else None for path in paths)

    def units(self):
        """The journal file's lines, parsed (each must end in a line end)."""
        data = self.journal.read_bytes()
        assert data == b"" or data.endswith(b"\n")
        return [json.loads(line) for line in data.split(b"\n")[:-1]]

    def records(self):
        return [record for unit in self.units() for record in unit["records"]]

    #: v15 decision 15: the marketplace of the process this host runs (it holds the lock beside the journal file)
    running = None

    def gone(self):
        """v15 decision 15: the process that ran on these files is gone (killed, crashed, or simply left behind
        by the test). The operating system gives a dead process's lock back; the test plays that part. The dead
        process's objects stay in the test's hands to be READ; a dead process writes nothing more, so the test
        marks it stopped (no test can write through a marketplace that no longer holds the lock)."""
        market, self.running = self.running, None
        if market is not None:
            market._release_writer_lock()
            if market._write_stop is None:
                market._write_stop = GONE

    def boot(self, now=T0, price=400, **over):
        """A NEW process: every object is built again; the state comes only from the three files.
        (v15 decision 15: one process per set of files, so whatever this host ran before is gone first.)"""
        self.gone()
        clock = Clock(now)
        oracle = StaticOracle({"TAO": price * MICRO}, time=now)
        if "ledger" in over:
            ledger = over.pop("ledger")  # a test hands in another book than the one in the file
        else:
            ledger = E.EscrowLedger.load(self.ledger, oracle, clock) if self.ledger.exists() else E.EscrowLedger(oracle, clock)
        keys = {name: _key(name) for name in NAMES}
        keys["requester"] = _key("requester")  # FIX-B (27 Nov): DEFS J2 seeded tasks name a requester (not a member), as make_world does
        members = Members(Member(uid=uid, hotkey=keys[name].ss58_address, coldkey=_key("cold " + name).ss58_address,
                                 admitted_day="2026-11-01") for uid, name in enumerate(NAMES, start=1))
        desk = _key("desk")
        settings = dict(netuid=NETUID, params=launch_params(), members=members, ledger=ledger, oracle=oracle, desk=desk,
                        clock=clock, seed_of=lambda job_id: b"\x07" * 32, desk_counter_path=str(self.desk),
                        journal_path=str(self.journal), ledger_path=str(self.ledger),
                        treasury_fee_address=FEE_ADDRESS, treasury_holder="interim-signer")
        settings.update(over)
        market = M.Marketplace(**settings)
        self.running = market
        w = World(clock=clock, oracle=oracle, ledger=ledger, members=members, market=market, desk=desk, keys=keys)
        w.keys["desk"] = desk
        return w

    def restart(self, w, now, price=400):
        """The old process is simply gone. A new one starts from the files, holds exactly what the old one held,
        and - nothing being wrong - has changed no file.
        (v15 decision 15: when the old process still runs it ends in good order here: close() gives its lock
        back, writes nothing, and the closed marketplace takes no further call. When an earlier start on its
        files already ended it, there is nothing left to close: it only must not take a call any more.)"""
        before = self.files()
        if w.market is self.running:
            w.market.close()
            assert self.files() == before and w.market._writer_lock is None
            with pytest.raises(M.MarketStopped, match="STOPPED \\(it was closed"):
                w.market.close_bidding()
        else:
            with pytest.raises(M.MarketStopped, match="STOPPED"):
                w.market.close_bidding()
        new = self.boot(now, price)
        assert _state(new.market) == _state(w.market)
        assert new.market.journal() == w.market.journal() == self.records() and new.market.replay_notes() == []
        assert new.market.settled_jobs() == w.market.settled_jobs()
        assert new.ledger.head_hash() == w.ledger.head_hash()
        assert new.market.journal_file() == w.market.journal_file() and self.files() == before
        return new

    def refused(self, match, error=M.MarketStopped, **over):
        """A start that must fail: no marketplace is built and no file is changed."""
        before = self.files()
        with pytest.raises(error, match=match) as caught:
            self.boot(**over)
        assert self.files() == before
        return str(caught.value)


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


def _accepted(tmp_path):
    """Job j (one bidder: a direct award, a = 0.5) delivered and accepted by its buyer, at the bid close."""
    host, w = _first(tmp_path)
    _post(w, "j")
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "j", "bob"))
    _deliver(w, "j")
    w.market.accept(w.acceptance("ann", "j"))
    return host, w


def _chain(record_sets, genesis=M.JOURNAL_GENESIS_HASH):
    """The journal file's form, written out again by the test: one canonical line per unit, each naming the
    hash of the line before it."""
    out, prev = [], genesis
    for seq, records in enumerate(record_sets, start=1):
        body = {"schema": M.JOURNAL_UNIT_SCHEMA, "seq": seq, "prev": prev, "records": records}
        prev = hash_canonical(body)
        out.append(canonical_json({**body, "hash": prev}) + b"\n")
    return b"".join(out)


def _schema_of(envelope):
    return S.parse(envelope).record()["schema"]


def _fd_name(fd):
    return os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))


# ---------------------------------------------------------------- (1) one _keep call = one unit = one line

def test_v15_s1c_one_keep_call_is_one_unit_one_line_of_a_hash_linked_file(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    assert host.journal.read_bytes() == b"" and m.journal_file() == {
        "path": str(host.journal), "units": 0, "head": M.JOURNAL_GENESIS_HASH, "bytes": 0}  # made at the start, empty
    _post(w, "j")
    w.clock.now = CLOSE
    m.award(w.award("ann", "j", "bob"))
    _deliver(w, "j")
    units = host.units()
    assert [[_schema_of(item) for item in unit["records"]] for unit in units] == [
        [M.JOB_SCHEMA, M.JOB_RECEIPT_SCHEMA],            # the job and the Desk's receipt: one call, one unit
        [M.BID_SCHEMA], [M.AWARD_SCHEMA],
        [M.DELIVERY_SCHEMA, M.DELIVERY_RECEIPT_SCHEMA]]  # the delivery and its receipt
    raw = host.journal.read_bytes()
    assert raw == _chain([unit["records"] for unit in units])  # exactly the published form, byte for byte
    prev = M.JOURNAL_GENESIS_HASH
    for seq, (unit, line) in enumerate(zip(units, raw.split(b"\n")), start=1):
        assert set(unit) == M.JOURNAL_UNIT_FIELDS and unit["schema"] == M.JOURNAL_UNIT_SCHEMA
        assert unit["seq"] == seq and unit["prev"] == prev and line.startswith(M.JOURNAL_UNIT_START)
        assert unit["hash"] == hash_canonical({name: unit[name] for name in ("schema", "seq", "prev", "records")})
        prev = unit["hash"]
    assert host.records() == m.journal()  # memory holds what the file holds, in the same order
    assert m.journal_file() == {"path": str(host.journal), "units": 4, "head": prev, "bytes": len(raw)}
    # the escrow ledger file is the market's too: it holds the lock (and the deposits made before it)
    on_disk = E.EscrowLedger.load(host.ledger, w.oracle, w.clock)
    assert on_disk.head_hash() == w.ledger.head_hash() and on_disk.job_locked("j") == ("TAO", TAO)
    # a marketplace without a journal file keeps none (older callers and tests)
    plain = M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members, ledger=E.EscrowLedger(w.oracle, w.clock),
                          oracle=w.oracle, desk=w.desk, clock=w.clock)
    assert plain.journal_file() is None


def test_v15_s1c_a_seeded_split_is_one_unit_and_restarts_from_the_file(tmp_path):
    host, w = _first(tmp_path)
    m = w.market
    m.post_job(w.seed_job("s", 2))
    for name in ("bob", "cy", "dee"):
        m.bid(w.bid(name, "s"))
    names = [w.name_of(address) for address, _share in m.seed_draw("s")]
    j6_applications_closed(w, "s")  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", "s", names[0]))
    for name in names[1:]:
        m.seed_codeliver(w.delivery(name, "s"))
    m.deliver(w.delivery(names[0], "s"))
    m.verdict("s", 8000, M.METHOD_JUDGES, H)
    m.seed_coverdict("s", w.addr(names[1]), 9500, H)
    m.seed_coverdict("s", w.addr(names[2]), 7000, H)
    m.accept(w.acceptance("requester", "s"))  # FIX-N: DEFS two keys / an owner ruling: the requester's key
    before = len(host.units())
    assert m.settle("s") is not None
    units = host.units()
    assert len(units) == before + 1  # ONE unit for the whole split
    split = [S.parse(item).record() for item in units[-1]["records"]]
    assert [record["schema"] for record in split] == [M.SETTLEMENT_SCHEMA] * 3
    assert len({record["escrow_entry_hash"] for record in split}) == 1
    assert sorted(record["job_id"] for record in split) == ["s", "s/draw-2", "s/draw-3"]
    new = host.restart(w, "2026-11-14T00:00:00Z")
    assert len(new.market.settled_jobs()) == 3 and new.market.status("s") == M.STATUS_SETTLED


# ---------------------------------------------------------------- (1) one write, fsync file + folder, order of the files

def test_v15_s1c_a_unit_is_one_write_made_durable_after_the_ledger_file_and_the_desk_file(tmp_path, monkeypatch):
    host, w = _accepted(tmp_path)
    m = w.market
    events = []
    real_replace, real_write, real_fsync = os.replace, os.write, os.fsync
    ours = {"escrow.json.tmp", "escrow.json", "desk.json.tmp", "desk.json", "journal.jsonl", host.folder.name}

    def seen(kind, name, *more):
        if name in ours:  # the market's three files and their folder; whatever else the process does is not ours
            events.append((kind, name, *more))

    def replace(source, target):
        seen("rename", os.path.basename(target))
        return real_replace(source, target)

    def write(fd, data):
        seen("write", _fd_name(fd), bytes(data))
        return real_write(fd, data)

    def fsync(fd):
        seen("fsync", _fd_name(fd))
        return real_fsync(fd)

    def run(step):
        events.clear()
        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", replace)
            patch.setattr(os, "write", write)
            patch.setattr(os, "fsync", fsync)
            step()
        return [event[:2] for event in events], [event[2] for event in events if event[0] == "write"]

    folder = host.folder.name
    ledger_file = [("fsync", "escrow.json.tmp"), ("rename", "escrow.json"), ("fsync", folder)]
    desk_file = [("fsync", "desk.json.tmp"), ("rename", "desk.json"), ("fsync", folder)]
    journal_file = [("write", "journal.jsonl"), ("fsync", "journal.jsonl"), ("fsync", folder)]

    # a payment: the escrow ledger file, THEN the Desk file (the finished-job marker), THEN the journal file
    size = host.journal.stat().st_size
    names, writes = run(lambda: m.settle("j"))
    # FIX-R: merged DEFS fix9 L3 saves the staged plan in the Desk file BEFORE the ledger moves, and the outbox save
    # (DEFS fix9 M1) follows the marker (FIX-N M-2): extra WHOLE Desk-file saves. The v15 S1c order is kept and
    # checked: the ledger file, THEN a Desk file save (the marker) after it, and the journal unit LAST, after both
    def at(block, start=0):
        for i in range(start, len(names) - len(block) + 1):
            if names[i:i + len(block)] == block:
                return i
        raise AssertionError(f"{block} not in {names[start:]}")
    after_ledger = at(ledger_file) + len(ledger_file)
    at(desk_file, after_ledger)  # the finished-job marker reaches the Desk file after the ledger file
    assert names[-len(journal_file):] == journal_file and names.count(("write", "journal.jsonl")) == 1
    assert ledger_file[0] not in names[after_ledger:]  # the ledger file is not written again after the Desk file
    assert all(block_name in (ledger_file + desk_file) for block_name in names[:-len(journal_file)])  # nothing else
    assert len(writes) == 1 and writes[0] == host.journal.read_bytes()[size:]  # ONE write = the whole unit, nothing else
    assert writes[0].endswith(b"\n") and writes[0].count(b"\n") == 1
    assert [_schema_of(item) for item in json.loads(writes[0])["records"]] == [M.SETTLEMENT_SCHEMA]

    # a post: the lock goes to the ledger file before the job and its receipt go to the journal file (one write)
    w.clock.now = "2026-11-17T00:00:00Z"
    names, writes = run(lambda: m.post_job(w.job("ann", "k", 1, deadline_utc="2026-11-25T00:00:00Z")))
    # FIX-T: merged DEFS r14 (H1) saves the lock's recovery record in the Desk file BEFORE the lock (every open lock has
    # a record; the one Desk write older than the v15 S1c order, as the market's own _keep text says). Kept: the lock
    # reaches the ledger file before the job reaches the journal file, ONE journal write, nothing else
    assert names == desk_file + ledger_file + journal_file and len(writes) == 1
    assert [_schema_of(item) for item in json.loads(writes[0])["records"]] == [M.JOB_SCHEMA, M.JOB_RECEIPT_SCHEMA]

    # a bid moves no money: the ledger file is not written again; one unit, one write
    names, writes = run(lambda: m.bid(w.bid("bob", "k")))
    assert names == journal_file and len(writes) == 1

    # a refund that ends a job: ledger file, Desk file, journal file
    names, writes = run(lambda: m.cancel(S.seal({"schema": M.CANCEL_SCHEMA, "netuid": NETUID, "job_id": "k",
                                                 "job_sha256": m._jobs["k"].sha256, "poster": w.addr("ann"),
                                                 "cancel_utc": w.clock.now}, S.DOMAIN_CANCEL, w.keys["ann"]).to_dict()))
    assert names == ledger_file + desk_file + journal_file and len(writes) == 1
    host.restart(w, "2026-11-17T00:00:00Z")


# ---------------------------------------------------------------- (2) real restarts from the market's own files

def test_v15_s1c_a_market_with_every_kind_of_job_survives_real_restarts_from_its_own_files(tmp_path):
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
    order = {}
    for job_id in ("seed-1", "seed-2"):
        for name in three:
            m.bid(w.bid(name, job_id))
        order[job_id] = [w.name_of(address) for address, _share in m.seed_draw(job_id)]
    w.clock.now = "2026-11-14T00:00:00Z"  # FIX-B2: J6, the awards wait 24 h of applications (posted at T0)
    for job_id in ("seed-1", "seed-2"):
        m.award(w.award("desk", job_id, order[job_id][0]))
    lead, second, third = order["seed-1"]
    m.seed_codeliver(w.delivery(second, "seed-1"))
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
    m.verdict("seed-2", 3000, M.METHOD_JUDGES, H)
    m.seed_coverdict("seed-2", w.addr(order["seed-2"][1]), 2000, H)
    m.accept(w.acceptance("requester", "seed-2"))  # FIX-N: the requester's key (as seed-1)
    assert m.settle("seed-2") is None and m.status("seed-2") == M.STATUS_REFUNDED
    w.clock.now = CLOSE
    assert len(m.close_bidding()) == 8
    drawn = w.name_of(m._jobs["drawn"].supplier)
    m.award(w.award("ann", "drawn", drawn))  # the poster's confirmation of the award by rule
    for job_id in ("direct", "refused", "disputed", "no-show"):
        m.award(w.award("ann", job_id, "bob"))
    w.clock.now = "2026-11-17T00:00:00Z"
    for job_id in ("direct", "drawn", "judged", "refused", "disputed", "fee", "fee-refused"):
        _deliver(w, job_id, delivered_utc="2026-11-16T23:51:00Z")  # FIX-O: inside the DEFS fix4 skew (600 s)
    m.accept(w.acceptance("ann", "direct"))
    assert m.settle("direct").award_factor_bp == 5000
    m.accept(w.acceptance("ann", "disputed", 5000))
    payer_accepts(w, "judged")  # FIX-R (an owner ruling, as FIX-B2 v14 _appealed): the payer's key, then the mark
    m.fix_judge_round("judged", 1000)
    m.verdict("judged", 3000, M.METHOD_JUDGES, H)
    m.mark_appeal("judged")
    m.verdict("refused", 2000, M.METHOD_PROGRAM, H)
    # FIX-T (an owner ruling, two keys an owner ruling; as FIX-O s1b every_refund): a program's mark alone moves no
    # money; the refund comes from the poster's refusal and the judges' refusal of that rest, after the 72-hour appeal
    # window of that first verdict (settled below, at 2026-11-20T00:00:00Z)
    payer_accepts(w, "refused", accept_bp=0)
    m.verdict("refused", 1000, M.METHOD_JUDGES, H)
    m.accept(w.acceptance("ann", "fee"))
    assert m.settle("fee").rail == "fee"
    # FIX-T (an owner ruling): on Rail F the payer's refusal ends the job at once (no escrow, no panel)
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
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("judged")
    m.verdict("judged", 9000, M.METHOD_JUDGES, H)
    assert m.settle("judged") is not None
    m.verdict("disputed", 9000, M.METHOD_JUDGES, H)
    assert m.settle("disputed").award_factor_bp == 5000
    w.clock.now = "2026-11-20T00:00:00Z"  # 72 h after the market's own time of the delivery
    assert m.auto_accept() == ["drawn"] and m._jobs["drawn"].method == M.METHOD_SILENCE
    assert m.settle("drawn") is not None
    assert m.settle("refused") is None  # FIX-T: the 72 hours of the judges' refusal (2026-11-17) have run
    w.clock.now = "2026-11-20T00:00:01Z"
    assert sorted(m.expire()) == ["lapsed", "no-show"]

    # ---- restart 3: every job is finished, and stays finished
    balances = {name: w.ledger.balance(E.party(w.addr(name)), "TAO") for name in NAMES}
    incidents_live = list(w.market.incidents())  # FIX-W: no sink ever confirmed the incident batches, so the outbox re-emits them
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
    assert m.replay_notes() == [] and m.incidents() == incidents_live  # FIX-W: the same incidents as the live process held
    # the file itself: every job record and every delivery record shares its unit with the Desk's receipt
    # FIX-Z6 (FIX-Z4-3, owner-approved fix round an owner ruling / row Z-12): an answer that opens a review (here the part
    # acceptance of 'disputed') now shares its unit with the Desk's signed intake receipt of THAT answer, right after it
    # (schema of the answer's domain, answer_sha256 = the answer's hash); any other answer stays alone in its unit. The
    # property is the same as for jobs and deliveries: a record and the Desk's receipt of it are one unit, nothing else
    # ever shares a unit
    intake_jobs = set()
    for unit in host.units():
        names = [_schema_of(item) for item in unit["records"]]
        if names[0] in (M.JOB_SCHEMA, M.DELIVERY_SCHEMA):
            assert names[1:] == [M.JOB_RECEIPT_SCHEMA if names[0] == M.JOB_SCHEMA else M.DELIVERY_RECEIPT_SCHEMA]
        elif names[0] in (M.ACCEPT_SCHEMA, M.DISPUTE_SCHEMA) and len(names) != 1:
            answer, receipt = S.parse(unit["records"][0]), S.parse(unit["records"][-1])
            assert names[1:] == [M.ANSWER_INTAKE_SCHEMAS[answer.domain]]
            assert receipt.domain == answer.domain and receipt.record()["answer_sha256"] == answer.payload_sha256
            assert receipt.record()["job_id"] == answer.record()["job_id"]
            intake_jobs.add(answer.record()["job_id"])
        elif names[0] == M.SETTLEMENT_SCHEMA:
            assert len(names) in (1, 3) and set(names) == {M.SETTLEMENT_SCHEMA}
        else:
            assert len(names) == 1
    assert "disputed" in intake_jobs  # FIX-Z6: the review-opening part acceptance carries its intake receipt
    assert _schemas(m).count(M.REFUND_SCHEMA) == 5 and _schemas(m).count(M.ACCEPT_SILENCE_SCHEMA) == 1


def test_v15_s1c_the_start_replays_first_also_an_empty_journal_and_takes_no_other_journal(tmp_path):
    host, w = _accepted(tmp_path)
    m = w.market
    lines = m.journal()
    # the marketplace replays its OWN file, at its start; it takes no journal through the old call
    for entries in ([], lines):
        with pytest.raises(M.MarketError, match="keeps its own journal file and replayed it at its start"):
            m.replay_journal(entries)
    fresh_host = Host(tmp_path / "other")
    fresh_host.folder.mkdir()
    fresh = fresh_host.boot()  # a first start: no file yet -> an empty journal is replayed, both files are made
    assert fresh.market.journal() == [] and fresh.market.replay_notes() == []
    assert fresh_host.journal.read_bytes() == b"" and E.EscrowLedger.load(fresh_host.ledger, fresh.oracle, fresh.clock).entries == ()
    with pytest.raises(M.MarketError, match="keeps its own journal file"):
        fresh.market.replay_journal([])  # an empty replay can never be used to lift a STOP

    # an EMPTY (or missing) journal is replayed too: beside a finished-job marker it is a STOP, at the start
    assert m.settle("j") is not None
    ledger, desk, journal = host.files()
    for empty in (b"", None):
        host.files(ledger, desk, empty)
        text = host.refused("replay STOPPED at the Desk file's marker of finished job j: the Desk file marks this job as "
                            "finished but the journal does not hold it")
        assert "nothing was changed (a person must review)" in text
    # (an empty journal beside nothing but an escrow lock is a note and an incident, no STOP: see the orphan test)
    host.files(ledger, desk, journal)  # the whole journal file again: a plain start
    again = host.boot(CLOSE)
    assert again.market.status("j") == M.STATUS_SETTLED and again.market.replay_notes() == []


# ---------------------------------------------------------------- (2) crashes between the three files

def test_v15_s1c_a_crash_between_the_files_of_a_payment_never_loses_it_and_never_pays_twice(tmp_path, monkeypatch):
    host, _ = _accepted(tmp_path)
    before = host.files()  # the three files right before the payment
    units_before = len(host.units())
    whole = host.boot(CLOSE)  # the payment as it goes when nothing fails
    paid = whole.market.settle("j")
    bob = whole.ledger.balance(E.party(whole.addr("bob")), "TAO")
    assert paid is not None and bob == TAO - TAO // 10
    settlement = whole.market.journal()[-1]["payload_sha256"]
    from_desk = "job j: 1 closing record(s) taken from the Desk file (the journal did not hold them)"

    def crash(target, name, cut=_die):
        """Back to the files before the payment; a new process pays and dies where `cut` is put."""
        host.files(*before)
        old = host.boot(CLOSE)
        with monkeypatch.context() as patch:
            patch.setattr(target, name, cut)
            with pytest.raises(PowerCut):
                old.market.settle("j")
        return host.boot(CLOSE)

    def paid_once(new):
        with pytest.raises(M.MarketError, match="not ready to settle"):
            new.market.settle("j")
        with pytest.raises(M.MarketError, match="settled, refunded or paid"):
            new.market.mark_appeal("j")
        assert new.ledger.balance(E.party(new.addr("bob")), "TAO") == bob
        new.ledger.verify()

    # (a) dead before the escrow ledger file was written: nothing happened; the payment is made once, now
    a = crash(E.EscrowLedger, "_write")  # FIX-Y (an owner ruling): the ledger is the one writer of its file
    # FIX-R: merged DEFS fix9 L3 saves the staged plan in the Desk file BEFORE the ledger moves (by design: a crash
    # after the ledger is then finished from the plan). Kept: the ledger file and the journal file took nothing, the
    # Desk file holds no finished-job marker, the job is still accepted with no note
    after = host.files()
    assert (after[0], after[2]) == (before[0], before[2])
    assert "j" not in json.loads(after[1]).get(M.TERMINAL_KEY, {})
    assert a.market.status("j") == M.STATUS_ACCEPTED and a.market.replay_notes() == []
    assert a.market.settle("j") == paid
    paid_once(a)

    # (b) the ledger file took the payment; the Desk file and the journal file took nothing (an owner ruling: the
    #     job is closed with NO SettledJob - no credit is guessed - the supplier is paid, a person must review)
    # FIX-T: merged DEFS fix9 L3 saves the staged plan in the Desk file BEFORE the ledger moves, so the first Desk save
    # of settle() comes before the ledger file. The state of the ruling (ledger file moved, Desk file and journal file
    # as before) is made the way it can arise now: the process dies at the first Desk save AFTER the ledger file took
    # the payment, and the Desk file is the one from before the payment (the staged plan lost with it)
    real_save = M.Marketplace._save_desk_counts

    def after_the_ledger(self, *args, **kwargs):
        if host.ledger.read_bytes() != before[0]:
            raise PowerCut()
        return real_save(self, *args, **kwargs)

    host.files(*before)
    old = host.boot(CLOSE)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", after_the_ledger)
        with pytest.raises(PowerCut):
            old.market.settle("j")
    moved = host.files()[0]
    assert moved != before[0] and host.files()[2] == before[2]
    host.files(moved, before[1], before[2])
    b = host.boot(CLOSE)
    assert host.files()[1:] == before[1:] and host.files()[0] != before[0]
    assert b.market.status("j") == M.STATUS_SETTLED and b.market.settled_jobs() == []
    (note,) = b.market.replay_notes()
    assert "job j: closed as settled from the escrow ledger" in note and "a person must review" in note
    paid_once(b)
    assert len(host.units()) == units_before  # no record was made up for the journal file

    # (c) the ledger file and the Desk file (the marker with its copy of the settlement) were written; the journal
    #     file was not: the start takes the record from the marker AND appends it to the journal file
    c = crash(M.Marketplace, "_journal_append")
    assert c.market.status("j") == M.STATUS_SETTLED and c.market.settled_jobs() == [paid]
    assert c.market.replay_notes() == [from_desk, f"1 record(s) the journal file did not hold were appended "
                                                  f"to it (unit {units_before + 1})"]
    units = host.units()
    assert len(units) == units_before + 1 and [item["payload_sha256"] for item in units[-1]["records"]] == [settlement]
    assert host.records() == c.market.journal() and c.market.journal_file()["units"] == units_before + 1
    paid_once(c)
    c2 = host.restart(c, CLOSE)  # the next start finds everything in the journal file: no note, no file changed
    assert c2.market.settled_jobs() == [paid]
    assert "records" in json.loads(host.desk.read_text())[M.TERMINAL_KEY]["j"]  # the copy goes with the next save
    c2.market._save_desk_counts()
    assert "records" not in json.loads(host.desk.read_text())[M.TERMINAL_KEY]["j"]
    host.restart(c2, CLOSE)

    # (d) dead in the middle of the journal write: a cut unit at the end of the file. It is removed and the
    #     settlement comes from the marker, as in (c)
    real_write = os.write

    def half(fd, data):
        if _fd_name(fd) != host.journal.name:
            return real_write(fd, data)
        real_write(fd, bytes(data)[:len(data) // 2])
        raise PowerCut()

    d = crash(os, "write", half)
    assert d.market.status("j") == M.STATUS_SETTLED and d.market.settled_jobs() == [paid]
    notes = d.market.replay_notes()
    assert notes[0] == from_desk and "the journal file ended in a cut unit" in notes[1] and "it was removed" in notes[1]
    assert "appended to it" in notes[2] and len(notes) == 3
    assert len(host.units()) == units_before + 1 and host.records() == d.market.journal()
    paid_once(d)
    d.market._save_desk_counts()  # the journal file holds the settlement now: this process drops the marker's copy
    assert "records" not in json.loads(host.desk.read_text())[M.TERMINAL_KEY]["j"]
    host.restart(d, CLOSE)

    # (e) everything was written and the process died before it answered: a plain restart
    e = crash(M.Marketplace, "_terminal_kept")
    assert e.market.status("j") == M.STATUS_SETTLED and e.market.settled_jobs() == [paid] and e.market.replay_notes() == []
    paid_once(e)


def test_v15_s1c_a_crash_between_the_desk_file_and_the_journal_of_a_verdict_or_an_appeal_is_made_whole(tmp_path, monkeypatch):
    host, w = _first(tmp_path)
    m = w.market
    _post(w, "k", ("bob", "cy", "dee"), check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    assert m.close_bidding() == ["k"]
    w.clock.now = "2026-11-17T00:00:00Z"
    _deliver(w, "k")
    # FIX-T (an owner ruling; two keys an owner ruling b / an owner ruling): a judges' verdict with no payer key is a
    # mark only (the job waits: test_merge_fixT_rulings), and after a FULL acceptance the payer's key pays whatever the
    # mark. The refunding verdict this test recovers is a verdict on the payer's REFUSAL (as FIX-I NC-F4 refuse=)
    m.accept(w.acceptance("ann", "k", 0))
    m.fix_judge_round("k", 1000)

    def dies(step):
        with monkeypatch.context() as patch:
            patch.setattr(M.Marketplace, "_journal_append", _die)
            with pytest.raises(PowerCut):
                step()

    # the judges' verdict reaches the Desk file (its time, in the judging record) and never the journal file
    units = len(host.units())
    dies(lambda: m.verdict("k", 3000, M.METHOD_JUDGES, H))
    # v15r3 (audit V15R2 N1; CHANGED by design): the judging record no longer holds the verdict's time (a dead
    # write since v15r2); the signed verdict in the Desk file's pending copy does
    saved = json.loads(host.desk.read_text())
    assert "verdict_utc" not in saved[M.JOB_LANES_KEY]["k"]
    assert S.parse(saved[M.PENDING_KEY]["k"]).record()["verdict_utc"] == "2026-11-17T00:00:00Z"
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    # v15r2 (audit V15 review L5; this block CHANGED by design): the Desk save that wrote the verdict's time carried
    # the signed verdict itself, and the start takes it from there. Until v15r2 the Desk file held the time alone,
    # the job came back "delivered" (with that time copied onto it) and the verdict had to be recorded again.
    # Still true: no verdict is assumed without its record. The record is the Desk's own signed one, checked again.
    assert m.status("k") == M.STATUS_ACCEPTED and m._jobs["k"].accept_bp == 0 and m._jobs["k"].verdict_utc == "2026-11-17T00:00:00Z"
    # v15r3 (audit V15R2 F1; CHANGED by design): a FIRST judges' verdict recovered at a start also gets the Desk's
    # signed "recovered" record (same unit) and a note that both parties must be told. The Desk then records the
    # notice: with RECOVERED_VERDICT_APPEAL_BASE "notice" the 72 hours run from it (tests/test_judges_v15r3.py).
    assert m.replay_notes() == ["job k: its ROA-VERDICT/1 record was taken from the Desk file (the journal did not hold it)",
                                "job k: a first verdict of the judges was RECOVERED at this start: tell both parties "
                                "(verdict_notices_due), then record_verdict_notice; the job is not settled before its "
                                "72 hour appeal window has run",
                                f"2 record(s) the journal file did not hold were appended to it (unit {units + 1})"]
    m.record_verdict_notice("k")  # at 01:00: the window of this recovered verdict runs to 2026-11-20T01:00:00Z
    assert S.DOMAIN_VERDICT == "ROA-VERDICT/1" and host.records() == m.journal()
    with pytest.raises(M.MarketError, match="no delivery waiting for a verdict"):
        m.verdict("k", 3000, M.METHOD_JUDGES, H)  # it is not recorded twice

    # the appeal reaches the Desk file (appeal, appeal_open, its time) and never the journal file
    w.clock.now = "2026-11-17T02:00:00Z"
    dies(lambda: m.mark_appeal("k"))
    saved = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert saved["appeal_open"] is True and saved["appeal_utc"] == "2026-11-17T02:00:00Z"
    crashed, units = host.files(), len(host.units())
    w = host.boot("2026-11-17T05:00:00Z")
    m = w.market
    # the start writes the missing reopen record again, with the PERSISTED time (not the time of the restart)
    assert m.replay_notes() == ["job k: the appeal's reopen record was written again from the Desk file (the journal did "
                                "not hold it)", f"1 record(s) the journal file did not hold were appended to it (unit {units + 1})"]
    assert len(host.units()) == units + 1 and host.records() == m.journal()
    reopen = S.open_signed(host.units()[-1]["records"][0], S.DOMAIN_APPEAL, signer=m.desk_address)
    assert reopen == {"schema": M.APPEAL_REOPEN_SCHEMA, "netuid": NETUID, "job_id": "k", "validator": m.desk_address,
                      "appeal_utc": "2026-11-17T02:00:00Z"}
    assert m.status("k") == M.STATUS_REVIEW and m.judge_fields("k")["appeal"] is True
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("k")  # once, also across the crash
    with pytest.raises(M.MarketError):
        m.settle("k")  # never payable (or refundable) on the reopened verdict
    w = host.restart(w, "2026-11-17T06:00:00Z")  # the journal file tells the whole story now: nothing to report
    w.market.verdict("k", 9000, M.METHOD_JUDGES, H)  # the appeal panel's verdict
    # before this fix the NEXT start stopped for good: two verdicts back to back, no reopen record between them
    w = host.restart(w, "2026-11-17T07:00:00Z")
    assert w.market.settle("k") is not None
    final = host.restart(w, "2026-11-18T00:00:00Z")
    assert final.market.status("k") == M.STATUS_SETTLED and len(final.market.settled_jobs()) == 1
    with pytest.raises(M.MarketError):
        final.market.settle("k")  # paid once
    # a reopen record cannot be made up this way: a persisted appeal outside the window is refused like any other
    # (the three files as the crash left them, with another time beside the flag in the Desk file)
    raw = json.loads(crashed[1])
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = "2026-11-21T00:00:00Z"  # more than 72 hours after the verdict
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    host.refused("replay STOPPED at the reopen record of job k, written again from the Desk file \\(ROA-APPEAL/1\\): the "
                 "appeal window \\(72 hours after the judges' verdict\\) was closed")
    del raw[M.JOB_LANES_KEY]["k"]["appeal_utc"]  # the flag without its time
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    host.refused("the reopen record of job k, written again from the Desk file \\(ROA-APPEAL/1\\): appeal_utc must be UTC time")


def test_v15_s1c_a_crash_after_the_lock_is_a_note_and_a_loud_incident_not_a_stop(tmp_path, monkeypatch):
    host, w = _first(tmp_path)
    _post(w, "j")
    with monkeypatch.context() as patch:  # the lock reaches the ledger file; the journal file never takes the job
        patch.setattr(M.Marketplace, "_journal_append", _die)
        with pytest.raises(PowerCut):
            w.market.post_job(w.job("ann", "lost"))
        with pytest.raises(PowerCut):
            w.market.post_job(w.seed_job("lost-seed", 1))
    new = host.boot("2026-11-13T06:00:00Z")  # an owner ruling: a NOTE and a loud incident, never a STOP
    assert new.market.replay_notes() == [f"job {name}: {ORPHAN} (a person must review)" for name in ("lost", "lost-seed")]
    locks = {entry.ref["job_id"]: entry.hash for entry in new.ledger.entries if entry.kind == E.KIND_LOCK}
    assert new.market.incidents() == [
        M.Incident(M.INCIDENT_ORPHAN_LOCK, new.addr("ann"), "lost", "2026-11-13T06:00:00Z", locks["lost"]),
        M.Incident(M.INCIDENT_ORPHAN_LOCK, new.market.desk_address, "lost-seed", "2026-11-13T06:00:00Z", locks["lost-seed"])]
    assert M.INCIDENT_ORPHAN_LOCK not in policing.INCIDENT_OFFENCE  # reported to a person; no offence, no penalty
    assert sorted(new.market._jobs) == ["j"] and new.ledger.job_locked("lost") == ("TAO", TAO)  # the money stays locked
    # the marketplace works on; the lost id cannot be taken again behind the reviewer's back
    new.market.bid(new.bid("cy", "j"))
    # FIX-R: merged DEFS r14 refuses the id one check EARLIER (the ledger still holds it), same refusal, nothing written
    with pytest.raises(M.MarketError, match="this job id is already used: the Desk file or the escrow ledger still holds it"):
        new.market.post_job(new.job("ann", "lost"))
    again = host.boot("2026-11-13T07:00:00Z")  # every start says it again, until a person has dealt with the lock
    assert len(again.market.replay_notes()) == 2 and [item.kind for item in again.market.incidents()] == [M.INCIDENT_ORPHAN_LOCK] * 2
    assert again.market.journal() == new.market.journal()


# ---------------------------------------------------------------- (2) a cut last unit

def test_v15_s1c_a_cut_last_unit_is_removed_only_after_a_good_replay_and_only_if_it_is_the_start_of_a_unit(tmp_path):
    host, w = _accepted(tmp_path)
    ledger, desk, journal = host.files()
    lines = journal.split(b"\n")[:-1]
    whole = b"".join(line + b"\n" for line in lines[:-1])  # without the last unit (the buyer's acceptance)
    for keep in (1, len(M.JOURNAL_UNIT_START), 60, len(lines[-1]) - 1):
        cut = lines[-1][:keep]
        host.files(ledger, desk, whole + cut)
        new = host.boot(CLOSE)
        # FIX-T (FIX-J H-3, an owner ruling): the full acceptance keeps its signed copy in the Desk file (saved before
        # its unit), so the cut unit is removed (after a good replay) AND the acceptance is taken from the Desk copy and
        # written again as a whole unit; the step is not lost and is never taken twice
        assert new.market.replay_notes() == [
            "job j: its ROA-ACCEPT/1 record was taken from the Desk file (the journal did not hold it)",
            f"the journal file ended in a cut unit ({keep} bytes, sha256 {hashlib.sha256(cut).hexdigest()}): a write that "
            "never finished; it was removed",
            f"1 record(s) the journal file did not hold were appended to it (unit {len(lines)})"]
        assert host.journal.read_bytes().startswith(whole) and new.market.status("j") == M.STATUS_ACCEPTED
        assert new.market.journal_file()["units"] == len(lines)
        with pytest.raises(M.MarketError):
            new.market.accept(new.acceptance("ann", "j"))  # never taken twice
        assert len(host.units()) == len(lines) and host.records() == new.market.journal()
        host.restart(new, CLOSE)
    # the write was cut at its very last byte: the unit is WHOLE, only its line end is missing. It is kept (a whole
    # unit is never removed) and the line end is added
    host.files(ledger, desk, whole + lines[-1])
    new = host.boot(CLOSE)
    assert new.market.replay_notes() == [f"unit {len(lines)} of the journal file had no line end (a write cut at its last "
                                         "byte): the unit is whole and was kept; the line end was added"]
    assert host.journal.read_bytes() == journal and new.market.status("j") == M.STATUS_ACCEPTED
    assert new.market.journal_file()["units"] == len(lines) and new.market.journal_file()["bytes"] == len(journal)
    assert new.market.settle("j") is not None and host.records() == new.market.journal()
    host.restart(new, CLOSE)
    # a tail that is NOT the start of a unit is no cut write: the file was changed -> no start, nothing removed
    for tail in (b"garbage", b'{"prev":"', b"\x00\x00\x00"):
        host.files(ledger, desk, whole + tail)
        host.refused(f"the journal file ends in {len(tail)} bytes that are not the start of a journal unit")
    # nor is a FINISHED last line that is not the next unit (one form, right number, right chain)
    for tail, why in ((b" " + lines[-1], "the unit was changed after it was written"),
                      (lines[-2], f"its unit number is not {len(lines)}"),
                      (lines[-1].replace(b'"seq":%d' % len(lines), b'"seq":%d' % (len(lines) + 1)), f"its unit number is not {len(lines)}")):
        host.files(ledger, desk, whole + tail)
        host.refused(f"the last line of the journal file \\(it has no line end\\): {why}")
    # a cut unit is NOT removed when the replay fails: a failed start changes no file
    forged = _chain([[S.parse(json.loads(lines[0])["records"][0]).to_dict()]])  # a job record without its receipt
    host.files(ledger, desk, forged + lines[-1][:40])
    host.refused("ends before the Desk receipt of the last job record")


def test_v15_s1c_a_cut_at_a_line_end_is_caught_through_the_desk_file_and_the_ledger(tmp_path):
    host, w = _accepted(tmp_path)
    assert w.market.settle("j") is not None
    ledger, desk, journal = host.files()
    lines = journal.split(b"\n")[:-1]
    # the settlement's unit is gone, the marker still holds its copy: taken from the marker and appended again
    host.files(ledger, desk, b"".join(line + b"\n" for line in lines[:-1]))
    new = host.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_SETTLED and len(new.market.settled_jobs()) == 1
    assert len(new.market.replay_notes()) == 2 and host.records() == new.market.journal() == w.market.journal()
    # the marker's copy is gone too (a later save): the escrow ledger closes the job, loudly, never silently
    bare = json.loads(desk)
    del bare[M.TERMINAL_KEY]["j"]["records"]
    host.files(ledger, json.dumps(bare).encode(), b"".join(line + b"\n" for line in lines[:-1]))
    new = host.boot(CLOSE)
    # FIX-Y5 (FIX-Y3 finding 8, rel1 audit 4; v15 S1b, an owner ruling): this Desk
    # file (saved right after the payment) still keeps the settlement plan the ledger close names (with a journal file no
    # Desk save follows the closing unit: FIX-O _clear_deadline). A ledger-only close is now checked against that plan in
    # full (a mismatch STOPS) and the start says so in its OWN note, next to the unchanged ledger note: two notes, both
    # loud, none silent
    notes = new.market.replay_notes()
    (note,) = [text for text in notes if "closed as settled from the escrow ledger" in text]
    (plan_note,) = [text for text in notes if "its kept settlement plan matches the escrow ledger's close" in text]
    assert len(notes) == 2 and notes.index(plan_note) < notes.index(note)  # the plan is checked first, then adopted
    # FIX-V (merged DEFS fix9 M1 durable outbox; FIX-H NC-F2 start-up re-send): the Desk file's outbox still holds the
    # settlement it has not seen confirmed. That SAME signed envelope (never signed again) is sent once more after the
    # replay: the journal and the scoring rows are exactly those of the live payment, nothing new, nothing twice
    assert new.market.settled_jobs() == w.market.settled_jobs() and new.market.journal() == w.market.journal()
    assert any(item["job_id"] == "j" for item in bare.get(M.OUTBOX_KEY, []))
    # FIX-Y5: and the recovery sweep that finishes the close from the kept plan (finding 8) finds every closing record
    # already written: still nothing new, nothing twice, the ledger never moves again
    head = new.ledger.head_hash()
    new.market.tick()
    assert "j" not in new.market._publish_owed and new.ledger.head_hash() == head
    assert new.market.settled_jobs() == w.market.settled_jobs() and new.market.journal() == w.market.journal()
    assert host.records() == w.market.journal()
    # more is gone (only the post is left): the marker's settlement does not fit a job that is still open -> no start
    host.files(ledger, desk, lines[0] + b"\n")
    host.refused("closing record 1 of job j in the Desk file \\(ROA-SETTLE/1\\): this job is not ready to settle")
    # everything is gone: the finished job's marker has no job in the journal -> no start
    host.files(ledger, desk, b"")
    host.refused("marks this job as finished but the journal does not hold it")


# ---------------------------------------------------------------- must fail: a journal file that was changed

def _tampered(lines):
    """name -> (the changed file, what the start says). lines = the whole unit lines of a good file."""
    unit = json.loads(lines[1])

    def again(**changes):
        body = {name: unit[name] for name in ("schema", "seq", "prev", "records")}
        body.update(changes)
        extra = {name: body.pop(name) for name in list(body) if name not in ("schema", "seq", "prev", "records")}
        return canonical_json({**body, **extra, "hash": hash_canonical(body)})

    def join(parts):
        return b"".join(part + b"\n" for part in parts)

    flipped = lines[1].replace(b'"seq":2', b'"seq":2 ') if b'"seq":2' in lines[1] else None
    assert flipped is not None
    signature = json.loads(lines[1])["records"][0]["signature"]
    other = ("0" if signature[-1] != "0" else "1")
    return {
        "a unit removed from the middle": (join(lines[:1] + lines[2:]), "line 2 of the journal file: its unit number is not 2"),
        "two units swapped": (join([lines[0], lines[2], lines[1]] + lines[3:]), "line 2 of the journal file: its unit number is not 2"),
        "a unit doubled": (join(lines[:2] + [lines[1]] + lines[2:]), "line 3 of the journal file: its unit number is not 3"),
        "the first unit removed": (join(lines[1:]), "line 1 of the journal file: its unit number is not 1"),
        "a byte of a record changed": (join([lines[0], lines[1].replace(signature.encode(), (signature[:-1] + other).encode())] + lines[2:]),
                                       "line 2 of the journal file: the unit was changed after it was written"),
        "another prev (hash made right again)": (join([lines[0], again(prev="11" * 32)] + lines[2:]),
                                                 "line 2 of the journal file: it does not follow the unit before it"),
        "a unit rewritten (the next no longer follows)": (join([lines[0], again(records=unit["records"][::-1] + unit["records"])] + lines[2:]),
                                                          "line 3 of the journal file: it does not follow the unit before it"),
        "an extra field": (join([lines[0], again(note="x")] + lines[2:]), "line 2 of the journal file: it is not a journal unit"),
        "another schema": (join([lines[0], again(schema="roa.market-journal-unit/2")] + lines[2:]),
                           "line 2 of the journal file: it is not a journal unit"),
        "not the one form (a space)": (join([lines[0], flipped] + lines[2:]),
                                       "line 2 of the journal file: the unit was changed after it was written \\(hash or form\\)"),
        "no record in a unit": (join([lines[0], again(records=[])] + lines[2:]),
                                "line 2 of the journal file: a unit holds at least one signed record"),
        "a record that is no object": (join([lines[0], again(records=["x"])] + lines[2:]),
                                       "line 2 of the journal file: a unit holds at least one signed record"),
        "an empty line": (join(lines[:1] + [b""] + lines[1:]), "line 2 of the journal file: it is not a journal unit"),
        "a line that is not JSON": (join(lines[:1] + [b"{nope"] + lines[1:]), "line 2 of the journal file: it is not a journal unit"),
        "another genesis": (_chain([json.loads(line)["records"] for line in lines], genesis="22" * 32),
                            "line 1 of the journal file: it does not follow the unit before it"),
        "a number as text": (join([lines[0], again(seq="2")] + lines[2:]), "line 2 of the journal file: its unit number is not 2"),
    }


TAMPER_NAMES = ("a unit removed from the middle", "two units swapped", "a unit doubled", "the first unit removed",
                "a byte of a record changed", "another prev (hash made right again)",
                "a unit rewritten (the next no longer follows)", "an extra field", "another schema",
                "not the one form (a space)", "no record in a unit", "a record that is no object", "an empty line",
                "a line that is not JSON", "another genesis", "a number as text")


@pytest.mark.parametrize("name", TAMPER_NAMES)
def test_v15_s1c_a_journal_file_that_was_changed_does_not_start(tmp_path, name):
    host, w = _accepted(tmp_path)
    ledger, desk, journal = host.files()
    lines = journal.split(b"\n")[:-1]
    cases = _tampered(lines)
    assert set(cases) == set(TAMPER_NAMES)
    changed, match = cases[name]
    assert changed != journal
    host.files(ledger, desk, changed)
    text = host.refused(match)
    assert text.startswith("the marketplace does not start: ") and "nothing was changed (a person must review)" in text
    host.files(ledger, desk, journal)
    host.restart(w, CLOSE)  # the good file starts


def test_v15_s1c_a_well_formed_file_still_passes_every_replay_check(tmp_path):
    host, w = _accepted(tmp_path)
    ledger, desk, journal = host.files()
    sets = [unit["records"] for unit in host.units()]
    assert _chain(sets) == journal
    # the chain is right, the records are not: the replay's own checks decide (and name the unit)
    host.files(ledger, desk, _chain([sets[0][:1]] + sets[1:]))  # the job without the Desk's receipt
    text = host.refused("replay STOPPED at record 1 of unit 2 of the journal file \\(ROA-BID/1\\): the Desk receipt of the "
                        "job record of job j must be the next record")
    assert "nothing was changed (a person must review)" in text
    host.files(ledger, desk, _chain(sets + [sets[-1]]))  # the acceptance twice
    host.refused("record 1 of unit 6 of the journal file \\(ROA-ACCEPT/1\\): there is no delivery waiting for acceptance")
    forged = S.seal({**S.parse(sets[1][0]).record(), "ask_units": 5}, S.DOMAIN_BID, _key("cy")).to_dict()
    host.files(ledger, desk, _chain([sets[0], [forged]] + sets[2:]))  # bob's bid, signed by cy
    host.refused("record 1 of unit 2 of the journal file \\(ROA-BID/1\\): the record's supplier did not sign it")
    # a receipt in the NEXT unit still follows its record: the replay reads records, the units only group them
    regrouped = _chain([sets[0][:1], sets[0][1:]] + sets[1:])
    # v15 decision 15: every record is right, but this is not the file the Desk file has seen (its unit N is
    # another unit): a journal file that was written again does not start
    host.files(ledger, desk, regrouped)
    host.refused("the journal file is not the one the Desk file last saw \\(its unit [0-9]+ is another unit\\)")
    unseen = json.loads(desk)
    del unseen[M.JOURNAL_HEAD_KEY]  # a Desk file that has seen no journal yet: the replay alone decides
    host.files(ledger, json.dumps(unseen).encode(), regrouped)
    assert host.boot(CLOSE).market.status("j") == M.STATUS_ACCEPTED
    # the ledger file is older than the journal file (an old copy was put back): a STOP, nothing is guessed
    host.files(ledger, desk, journal)
    # v15 decision 15: the first process ended with the starts above (one process per set of files): the
    # payment is made by a process that holds the files now
    assert host.boot(CLOSE).market.settle("j") is not None
    paid = host.files()
    host.files(ledger, paid[1], paid[2])
    # FIX-R: merged DEFS fix9 M1 reads the Desk file's outbox first: the ledger that lacks the close is refused one
    # check EARLIER (no start, no file changed), by either text
    older = "|the outbox holds an output of a ledger close that the ledger does not have"
    host.refused("the journal closes this job but the escrow ledger still holds its lock" + older, M.MarketError)
    host.files(None, paid[1], paid[2])
    host.refused("this job has no lock in the escrow ledger \\(the ledger is older than the journal\\)" + older, M.MarketError)


# ---------------------------------------------------------------- (3) a journal from before v15

def test_v15_s1c_a_journal_from_before_v15_is_refused_with_a_clear_text(tmp_path):
    host, w = _accepted(tmp_path)
    ledger, desk, journal = host.files()
    records = w.market.journal()
    say = "a journal written before v15 has no Desk receipts and no unit lines and cannot be replayed; there is no " \
          "migration: start v15 with a new, empty journal file and a new Desk file"
    assert M.PRE_V15_JOURNAL == say
    # the three shapes a kept v14 journal can have on disk: one signed record per line, the same in canonical
    # form, or one JSON list (with or without a line end)
    old_files = (
        "".join(json.dumps(item, sort_keys=True) + "\n" for item in records).encode(),
        b"".join(canonical_json(item) + b"\n" for item in records),
        json.dumps(records).encode(),
        json.dumps(records, indent=1).encode() + b"\n",
        json.dumps(records[0]).encode(),
    )
    for old in old_files:
        host.files(ledger, desk, old)
        text = host.refused("the marketplace does not start: .*bare signed records, not journal units")
        assert say in text and "nothing was changed" in text
    host.files(ledger, desk, journal)
    host.restart(w, CLOSE)

    # the records of a v14 journal (no Desk receipt after a job or a delivery) are refused by the replay too,
    # in the journal file and through the old call, with the same text
    v14 = [item for item in records if _schema_of(item) not in M.Marketplace._REPLAY_DESK_SCHEMAS]
    assert len(v14) < len(records)
    host.files(ledger, desk, _chain([[item] for item in v14]))
    assert say in host.refused("the Desk receipt of the job record of job j must be the next record")
    host.files(ledger, desk, _chain([v14[:1]]))
    assert say in host.refused("the journal ends before the Desk receipt of the last job record \\(job j\\)")
    # FIX-R: DEFS r18 (review V17 M1) - a second marketplace with no Desk path may not take the ledger the host's market
    # holds; the plain (no files) marketplace gets its own copy of the book (same entries, not bound)
    plain = M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members,
                          ledger=E.EscrowLedger.load(host.ledger, w.oracle, w.clock), oracle=w.oracle,
                          desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32)
    with pytest.raises(M.MarketStopped, match="must be the next record") as caught:
        plain.replay_journal(v14)
    assert say in str(caught.value) and plain.journal() == []


# ---------------------------------------------------------------- a write that fails STOPS the marketplace

def _every_call(w):
    m, ann = w.market, w.addr("ann")
    return {
        "post_job": lambda: m.post_job(w.job("ann", "new")), "bid": lambda: m.bid({}), "award": lambda: m.award({}),
        "cancel": lambda: m.cancel({}), "deliver": lambda: m.deliver({}), "seed_codeliver": lambda: m.seed_codeliver({}),
        "accept": lambda: m.accept({}), "dispute": lambda: m.dispute({}),
        "verdict": lambda: m.verdict("j", 9000, M.METHOD_JUDGES, H), "seed_coverdict": lambda: m.seed_coverdict("j", ann, 1, H),
        "settle": lambda: m.settle("j"), "expire": m.expire, "auto_accept": m.auto_accept, "close_bidding": m.close_bidding,
        "open_draw": lambda: m.open_draw("j"), "mark_appeal": lambda: m.mark_appeal("j"),
        "fix_judge_round": lambda: m.fix_judge_round("j", 7), "record_audit": lambda: m.record_audit("j", 1, H),
        "fees_owed_overdue": lambda: m.fees_owed_overdue(ann), "owed_fee_job": lambda: m.owed_fee_job("j"),
        "settle_fee_owed": lambda: m.settle_fee_owed("j", {}),
    }


def _stopped(host, w, reason):
    """Every call that takes a record or changes a job is refused; reads work; no file moves."""
    files, journal, ledger_head = host.files(), w.market.journal(), w.ledger.head_hash()
    for name, call in _every_call(w).items():
        with pytest.raises(M.MarketStopped, match=f"STOPPED \\({reason}") as caught:
            call()
        assert "start it again" in str(caught.value), name
    with pytest.raises(M.MarketError):
        w.market.replay_journal([])  # no replay lifts this stop: only a new process, from the files
    assert host.files() == files and w.market.journal() == journal and w.ledger.head_hash() == ledger_head
    assert w.market.status("j") and w.market.replay_notes() == [] and w.market.journal_file()["path"] == str(host.journal)


def test_v15_s1c_a_journal_write_that_fails_stops_the_marketplace_until_a_new_start(tmp_path, monkeypatch):
    host, w = _accepted(tmp_path)
    m = w.market
    real_write = os.write
    kept, units = m.journal(), m.journal_file()["units"]

    def full_disk(fd, data):
        if _fd_name(fd) != host.journal.name:
            return real_write(fd, data)  # only the journal file's disk is full
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", full_disk)
        with pytest.raises(M.MarketStopped, match="the journal file could not be written: No space left on device"):
            m.settle("j")
    # the payment moved the ledger and the Desk file (in that order) and never reached the journal file
    assert m.journal() == kept and m.journal_file()["units"] == units and len(host.units()) == units
    _stopped(host, w, "the journal file could not be written")  # the disk is fine again: still stopped
    new = host.boot(CLOSE)  # a new process: the settlement comes from the Desk file's marker; paid once
    assert new.market.status("j") == M.STATUS_SETTLED and len(new.market.settled_jobs()) == 1
    assert len(new.market.replay_notes()) == 2 and len(host.units()) == units + 1
    assert new.ledger.balance(E.party(new.addr("bob")), "TAO") == TAO - TAO // 10
    with pytest.raises(M.MarketError, match="not ready to settle"):
        new.market.settle("j")

    # only a part of the unit was written: stopped; the next start removes the cut unit
    _post(new, "k", (), deadline_utc="2026-11-25T00:00:00Z")
    files, count = host.files(), len(new.market.journal())

    def part(fd, data):
        return real_write(fd, bytes(data)[:25] if _fd_name(fd) == host.journal.name else data)

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", part)
        with pytest.raises(M.MarketStopped, match="the journal file could not be written: only a part of the unit was written"):
            new.market.bid(new.bid("bob", "k"))
    data = host.journal.read_bytes()
    assert data[:len(files[2])] == files[2] and len(data) == len(files[2]) + 25 and b"\n" not in data[len(files[2]):]
    assert new.market._jobs["k"].bids and len(new.market.journal()) == count  # the bid is in memory, not in its journal
    with pytest.raises(M.MarketStopped, match="STOPPED"):
        new.market.bid(new.bid("cy", "k"))
    third = host.boot(CLOSE)
    assert third.market._jobs["k"].bids == {} and "cut unit (25 bytes" in third.market.replay_notes()[0]
    assert host.journal.read_bytes() == files[2]
    third.market.bid(third.bid("bob", "k"))  # the bid that was never acknowledged is given again

    # the folder could not be synced: the unit is in the file but was never acknowledged -> stopped; a unit that
    # did reach the disk counts after the restart
    with monkeypatch.context() as patch:
        patch.setattr(M, "_fsync_folder", lambda path: (_ for _ in ()).throw(OSError(5, "Input/output error")))
        with pytest.raises(M.MarketStopped, match="the journal file could not be written: Input/output error"):
            third.market.bid(third.bid("cy", "k"))
    assert len(third.market.journal()) + 1 == len(host.records())
    fourth = host.boot(CLOSE)
    assert sorted(fourth.market._jobs["k"].bids) == sorted([fourth.addr("bob"), fourth.addr("cy")]) and fourth.market.replay_notes() == []

    # another writer touched the file: this process no longer knows its end -> stopped before it writes
    with open(host.journal, "ab") as handle:
        handle.write(b"\n")
    size = host.journal.stat().st_size
    with pytest.raises(M.MarketStopped, match="the journal file could not be written: the file is not as this process left it"):
        fourth.market.bid(fourth.bid("dee", "k"))
    assert host.journal.stat().st_size == size
    host.refused("it is not a journal unit")  # and the changed file does not start either


def test_v15_s1c_a_ledger_write_that_fails_stops_before_the_desk_file_and_the_journal(tmp_path, monkeypatch):
    host, w = _accepted(tmp_path)
    m = w.market
    files = host.files()

    def no_disk(self, target):  # FIX-Y (an owner ruling): the escrow ledger writes its own file (EscrowLedger._write)
        raise OSError(30, "Read-only file system")

    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "_write", no_disk)
        with pytest.raises(M.MarketError, match="could not be settled: the ledger entry could not be written durably"):
            m.settle("j")
    # FIX-R: the Desk file may hold the DEFS fix9 L3 staged plan (saved before the ledger moves); kept: no marker in
    # the Desk file, no settlement in the journal file, the ledger file unchanged. A failed entry is taken back by the
    # ledger itself (a definite refusal: nothing moved), so the marketplace is not stopped by it
    now_files = host.files()
    assert (now_files[0], now_files[2]) == (files[0], files[2])
    assert "j" not in json.loads(now_files[1]).get(M.TERMINAL_KEY, {})
    assert m.status("j") == M.STATUS_ACCEPTED and w.ledger.job_locked("j") == ("TAO", TAO)
    new = host.boot(CLOSE)  # the disk never saw the payment: the job is accepted, its lock is whole
    assert new.market.status("j") == M.STATUS_ACCEPTED and new.ledger.job_locked("j") == ("TAO", TAO)
    assert new.market.replay_notes() == [] and new.market.settle("j") is not None
    assert new.ledger.balance(E.party(new.addr("bob")), "TAO") == TAO - TAO // 10
    # the same at a post: the lock never reached the disk, so the job never reaches the journal file
    files = host.files()
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "_write", no_disk)
        with pytest.raises(M.MarketError, match="the budget could not be locked: the ledger entry could not be written durably"):
            new.market.post_job(new.job("ann", "k", 1, deadline_utc="2026-11-25T00:00:00Z"))
    # FIX-T: merged DEFS r14 (H1) saved k's lock recovery record in the Desk file before the lock; the ledger file and
    # the journal file took nothing, and the next start holds no job k and no lock for it (checked below)
    after_post = host.files()
    assert (after_post[0], after_post[2]) == (files[0], files[2])
    assert "k" not in json.loads(after_post[1]).get(M.TERMINAL_KEY, {})
    last = host.boot(CLOSE)
    assert sorted(last.market._jobs) == ["j"] and last.market.replay_notes() == [] and last.market.incidents() == []


def test_v15_s1c_a_failed_replay_stops_the_desks_own_calls_too(tmp_path):
    host, w = _accepted(tmp_path)
    lines = w.market.journal()
    # FIX-R: DEFS r18 (review V17 M1) - a second marketplace with no Desk path may not take the ledger the host's market
    # holds; the plain (no files) marketplace gets its own copy of the book (same entries, not bound)
    plain = M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members,
                          ledger=E.EscrowLedger.load(host.ledger, w.oracle, w.clock), oracle=w.oracle,
                          desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32)
    with pytest.raises(M.MarketStopped):
        plain.replay_journal(lines[:1])
    for call in (lambda: plain.verdict("j", 9000, M.METHOD_JUDGES, H), lambda: plain.settle("j"), plain.expire,
                 plain.auto_accept, plain.close_bidding, lambda: plain.mark_appeal("j"),
                 lambda: plain.fix_judge_round("j", 7), lambda: plain.record_audit("j", 1, H)):
        with pytest.raises(M.MarketStopped, match="STOPPED \\(journal replay failed"):
            call()


# ---------------------------------------------------------------- the three stores go together

def test_v15_s1c_the_three_files_go_together_and_the_ledger_file_is_the_ledger_handed_in(tmp_path):
    host, w = _accepted(tmp_path)
    files = host.files()
    for over in ({"journal_path": None}, {"ledger_path": None}):
        host.refused("give journal_path and ledger_path together", M.MarketError, **over)
    host.refused("a marketplace with a journal file needs desk_counter_path too", M.MarketError, desk_counter_path=None)
    # a live marketplace does not start without its files
    text = host.refused("the live marketplace refuses to start without: ", M.MarketError, live=True,
                        journal_path=None, ledger_path=None)
    assert "journal_path, ledger_path" in text
    # a fresh book over a real ledger file: refused, the file is never overwritten
    fresh = E.EscrowLedger(w.oracle, w.clock)
    host.refused("the escrow ledger handed to the marketplace is not the one in its ledger file", M.MarketError, ledger=fresh)
    ahead = E.EscrowLedger.load(host.ledger, w.oracle, w.clock)
    ahead.deposit(E.party(w.addr("cy")), "TAO", TAO, w.ref())  # moved after it was loaded and not written
    host.refused("is not the one in its ledger file", M.MarketError, ledger=ahead)
    host.files(b"{not json", files[1], files[2])
    host.refused("the escrow ledger file cannot be read; refusing to start", M.MarketError, ledger=fresh)
    host.files(*files)
    # the journal is the Desk's: a marketplace with ANOTHER Desk key does not start on it (known limit: a Desk key
    # change needs a new journal; every job holds Desk records)
    host.refused("record 2 of unit 1 of the journal file \\(ROA-JOB/1\\): only the Desk signs a roa.job-receipt/1 record",
                 desk=_key("another desk"))
    host.restart(w, CLOSE)
    # a path may be given as a path object
    other = Host(tmp_path / "paths")
    other.folder.mkdir()
    made = other.boot(journal_path=other.journal, ledger_path=other.ledger, desk_counter_path=other.desk)
    assert made.market.journal_file()["path"] == str(other.journal) and other.journal.exists() and other.ledger.exists()
