"""G13 fix seat: Rail F fee read hardening, fee owed after a cancel, the bid-close timer in
expire(), sliced funding and both-direction funding links (audit items G12-01 .. G12-10).

Run from the repo root:  python -m pytest -q tests/test_v31_g13.py
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from _eco_util import make_world
from roa.common.testing import throwaway_keypair
from roa.economy import fee_reader as F
from roa.economy import market as M
from roa.economy import selfdeal as D
from roa.economy import signed as S
from roa.economy.params import BP, MICRO, RAIL_FEE, launch_params

P = launch_params()
USD = MICRO
PRICES = [400 * USD] * 7
POSTED = "2026-11-01T08:00:00Z"
SETTLED = "2026-11-01T12:00:00Z"
TREASURY = throwaway_keypair().ss58_address


def tx(i: int) -> str:
    return "0x" + f"{i:064x}"


def _job(poster: str, job_id: str = "rf-1", usd: int = 400, *, settled=SETTLED, cancel=None):
    return SimpleNamespace(job_id=job_id, poster=poster, rail=RAIL_FEE, posted_utc=POSTED, settled_utc=settled,
                           cancel_utc=cancel, gross_usd_micro=usd * USD)


def _due_rao(job) -> int:
    return job.gross_usd_micro * P.job_tax_bp // BP * 10**9 // (400 * USD)


def _transfer(job, h=None, when="2026-11-01T10:00:00Z", sender=None):
    return F.FeeTransfer(h or tx(5), 100, when, sender or job.poster, TREASURY, _due_rao(job), True)


def _read(job, t, **kw):
    kw.setdefault("network", "local")
    if kw["network"] != "local":
        kw.setdefault("tao_spot_usd_micro", 400 * USD)
    return F.read_fee(job, t, tx_hash=t.tx_hash, treasury_fee_address=TREASURY, treasury_holder="interim-signer",
                      params=P, tao_prices_7d=PRICES, **kw)


def _claim(key, job_id, block, h):
    record = {"schema": F.FEE_CLAIM_SCHEMA, "job_id": job_id, "block": block, "tx_hash": h}
    return S.seal(record, S.DOMAIN_FEE_CLAIM, key).to_dict()


# ---------------------------------------------------------------- G12-01 (review): a failed row harms nobody
def test_failed_row_naming_a_rivals_tx_does_not_zero_the_honest_job():
    good = {"ok": True, "tx_hash": tx(5)}
    bad = {"ok": False, "tx_hash": tx(5)}
    assert F.reused_tx_jobs({"honest": good, "rival": bad}) == []
    assert F.reused_tx_jobs({"a": good, "b": dict(good)}) == ["a", "b"]  # two ok rows: both refused


# ---------------------------------------------------------------- G12-01 (review): reuse across days
def test_one_tx_credited_on_two_days_counts_once():
    days = {"2026-11-02": {"A": {"ok": True, "tx_hash": tx(7)}},
            "2026-11-03": {"B": {"ok": True, "tx_hash": tx(7)}, "C": {"ok": False, "tx_hash": tx(7)}}}
    assert F.reused_tx_across_days(days) == [("2026-11-03", "B")]


def test_strict_network_needs_a_persisted_registry_and_a_signed_claim(tmp_path):
    key = throwaway_keypair()
    job = _job(key.ss58_address)
    t = _transfer(job)
    no_reg = _read(job, t, network="test")
    assert not no_reg["ok"] and any("no fee registry - REFUSED" in p for p in no_reg["problems"])
    memory_only = _read(job, t, network="finney", registry=F.FeeTxRegistry(None), claim=_claim(key, job.job_id, 100, t.tx_hash))
    assert not memory_only["ok"]
    no_claim = _read(job, t, network="test", registry=F.FeeTxRegistry(tmp_path / "r.json"))
    assert not no_claim["ok"] and any("signed by the buyer" in p for p in no_claim["problems"])
    good = _read(job, t, network="test", registry=F.FeeTxRegistry(tmp_path / "r2.json"),
                 claim=_claim(key, job.job_id, 100, t.tx_hash))
    assert good["ok"], good["problems"]
    assert _read(job, t)["ok"]  # local / library use: unchanged
    no_spot = _read(job, t, network="test", registry=F.FeeTxRegistry(tmp_path / "r3.json"),
                    claim=_claim(key, job.job_id, 100, t.tx_hash), tao_spot_usd_micro=None)
    assert not no_spot["ok"] and any("no spot TAO price - REFUSED" in p for p in no_spot["problems"])


# ---------------------------------------------------------------- FIX-3: network name fails closed, spot on the read path
@pytest.mark.parametrize("name", [None, "mainnet", "testnet", "Finney", "LOCAL"])
def test_unknown_or_missing_network_name_is_read_as_strict(name):
    key = throwaway_keypair()
    job = _job(key.ss58_address)
    t = _transfer(job)
    row = F.read_fee(job, t, tx_hash=t.tx_hash, treasury_fee_address=TREASURY, treasury_holder="interim-signer",
                     params=P, tao_prices_7d=PRICES, network=name)
    assert not row["ok"]
    assert any("no fee registry - REFUSED" in p for p in row["problems"])
    assert any("signed by the buyer" in p for p in row["problems"])
    assert any("no spot TAO price" in p for p in row["problems"])


def test_read_fee_uses_the_lower_of_spot_and_7_day_average(tmp_path):
    key = throwaway_keypair()
    job = _job(key.ss58_address)
    t = _transfer(job)  # exactly the fee due at USD 400 (the 7-day average)
    claim = _claim(key, job.job_id, 100, t.tx_hash)
    low = _read(job, t, network="test", registry=F.FeeTxRegistry(tmp_path / "a.json"), claim=claim,
                tao_spot_usd_micro=200 * USD)
    assert not low["ok"] and low["price_source"] == "spot-below-7-day-average"
    high = _read(job, t, network="test", registry=F.FeeTxRegistry(tmp_path / "b.json"), claim=claim,
                 tao_spot_usd_micro=800 * USD)
    assert high["ok"], high["problems"]
    assert high["price_usd_micro"] == 400 * USD and high["price_source"] == "7-day-average-not-above-spot"


# ---------------------------------------------------------------- FIX-3 (review G13-04): a fee that is not a whole micro-USD
def test_row_with_a_non_whole_fee_is_rechecked_as_a_fraction():
    key = throwaway_keypair()
    job = _job(key.ss58_address, usd=400)
    job.gross_usd_micro = 400 * USD - 1  # fee = 39_999_999.9 micro-USD
    t = F.FeeTransfer(tx(5), 100, "2026-11-01T10:00:00Z", job.poster, TREASURY, 10**8, True)
    row = _read(job, t)
    assert row["ok"], row["problems"]
    assert row["i_usd_micro"] == "399999999/10"
    assert F.row_problems(row, TREASURY, fee_due_usd_micro=row["fee_due_usd_micro"], window=(POSTED, SETTLED),
                          buyers={job.poster}) == []


# ---------------------------------------------------------------- FIX-3 (review G13-05): hash case, amount, sender
def test_reuse_checks_see_one_hash_in_any_case():
    lower, upper = tx(0xABC), tx(0xABC).upper().replace("0X", "0x")
    bare = tx(0xABC)[2:]
    assert F.reused_tx_jobs({"a": {"ok": True, "tx_hash": lower}, "b": {"ok": True, "tx_hash": upper}}) == ["a", "b"]
    days = {"2026-11-02": {"A": {"ok": True, "tx_hash": lower}}, "2026-11-03": {"B": {"ok": True, "tx_hash": bare}}}
    assert F.reused_tx_across_days(days) == [("2026-11-03", "B")]


def test_rebuild_checks_amount_and_sender():
    key = throwaway_keypair()
    job = _job(key.ss58_address)
    t = _transfer(job)
    row = _read(job, t)

    class Source:
        def transfer(self, block, tx_hash):
            return F.FeeTransfer(t.tx_hash, t.block, t.block_utc, row["from"], t.receiver, row["amount_rao"], True)

    assert F.verify_row_on_chain(row, Source(), buyers={job.poster}) == []
    stranger = throwaway_keypair().ss58_address
    assert F.verify_row_on_chain(row, Source(), buyers={stranger}) == ["the row's sender is not the job's buyer"]
    tiny = dict(row, amount_rao=1)  # a real 1-rao transfer with a typed credit
    assert any("does not cover the fee" in p for p in F.verify_row_on_chain(tiny, Source(), buyers={job.poster}))
    assert any("does not cover the fee" in p for p in F.row_problems(tiny, TREASURY))
    assert any("sender is not the job's buyer" in p for p in F.row_problems(row, TREASURY, buyers={stranger}))


# ---------------------------------------------------------------- G12-02 (review): unsigned / third-party claim
def test_claim_signed_by_a_third_party_is_refused_and_binds_nothing(tmp_path):
    buyer, rival = throwaway_keypair(), throwaway_keypair()
    small = _job(buyer.ss58_address, "small", usd=40)
    t = _transfer(_job(buyer.ss58_address, "big", usd=400))
    reg = F.FeeTxRegistry(tmp_path / "r.json")
    row = _read(small, t, network="test", registry=reg, claim=_claim(rival, "small", 100, t.tx_hash))
    assert not row["ok"] and any("not signed by the job's buyer" in p for p in row["problems"])
    assert reg.owner(t.tx_hash) is None  # nothing was bound
    wrong_job = _read(small, t, network="test", registry=reg, claim=_claim(buyer, "big", 100, t.tx_hash))
    assert not wrong_job["ok"] and reg.owner(t.tx_hash) is None


# ---------------------------------------------------------------- G12-02 (review) / G12-03c (review): rebuild checks
def test_rebuild_rechecks_rows_and_rereads_the_chain():
    key = throwaway_keypair()
    job = _job(key.ss58_address)
    t = _transfer(job)
    row = _read(job, t)
    assert F.row_problems(row, TREASURY, fee_due_usd_micro=40 * USD, window=(POSTED, SETTLED)) == []
    forged = dict(row, to=throwaway_keypair().ss58_address)
    assert F.row_problems(forged, TREASURY)
    assert F.row_problems(dict(row, i_usd_micro=str(41 * USD)), TREASURY, fee_due_usd_micro=40 * USD)

    class Source:
        def __init__(self, got):
            self.got = got

        def transfer(self, block, tx_hash):
            return self.got

    buyers = {job.poster}
    assert F.verify_row_on_chain(row, Source(t), buyers=buyers) == []
    assert F.verify_row_on_chain(row, Source(None), buyers=buyers) == ["the claimed fee transfer is not on chain"]
    other = F.FeeTransfer(t.tx_hash, t.block, t.block_utc, t.sender, t.receiver, 1, True)
    assert any("amount_rao" in p for p in F.verify_row_on_chain(row, Source(other), buyers=buyers))


# ---------------------------------------------------------------- G12-05 (review): no settled time
def test_window_uses_cancel_time_and_never_raises_without_one():
    key = throwaway_keypair()
    cancelled = _job(key.ss58_address, settled=None, cancel="2026-11-01T11:00:00Z")
    assert _read(cancelled, _transfer(cancelled))["ok"]
    neither = _job(key.ss58_address, settled=None)
    row = _read(neither, _transfer(neither))
    assert not row["ok"] and any("fee window is not known" in p for p in row["problems"])


# ---------------------------------------------------------------- G12-06 (review) / G12-09 (review): reader hardening
def _events(n_transfers):
    ev = [{"extrinsic_idx": 0, "event": {"module_id": "Balances", "event_id": "Transfer",
                                         "attributes": {"from": "A", "to": "B", "amount": 5 + i}}} for i in range(n_transfers)]
    return ev + [{"extrinsic_idx": 0, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess", "attributes": {}}}]


def test_reader_fails_closed_on_odd_calls_and_two_transfers():
    h = tx(9)
    plain = [{"extrinsic_hash": h, "call": {"call_module": "Balances", "call_function": "transfer_keep_alive"}}]
    assert F.parse_block_transfer(1, "2026-11-01T10:00:00Z", plain, _events(1), h) is not None
    assert F.parse_block_transfer(1, "2026-11-01T10:00:00Z", plain, _events(2), h) is None
    no_call = [{"extrinsic_hash": h}]
    assert F.parse_block_transfer(1, "2026-11-01T10:00:00Z", no_call, _events(1), h) is None
    batch = [{"extrinsic_hash": h, "call": {"call_module": "Utility", "call_function": "batch"}}]
    assert F.parse_block_transfer(1, "2026-11-01T10:00:00Z", batch, _events(1), h) is None


def test_reader_reads_only_finalised_blocks():
    class Chain:
        def get_chain_finalised_head(self):
            return "0xhead"

        def get_block_number(self, block_hash):
            return 50

        def get_block_hash(self, n):  # pragma: no cover - must not be reached
            raise AssertionError("an unfinalised block was read")

    assert F.SubstrateFeeSource(Chain()).transfer(51, tx(1)) is None


# ---------------------------------------------------------------- market: Rail F world
def _fee_world(tmp_path=None):
    w = make_world(("ann", "bob", "cy", "dee"))
    w.market._treasury_fee_address = TREASURY
    w.market._treasury_holder = "interim-signer"
    w.market._funding_edges_of = lambda as_of: []
    if tmp_path is not None:
        w.market._desk_counter_path = str(tmp_path / "desk.json")
    return w


def _cancel(w, name, job_id):
    record = {"schema": M.CANCEL_SCHEMA, "netuid": w.market._netuid, "job_id": job_id,
              "job_sha256": w.market._jobs[job_id].sha256, "poster": w.addr(name), "cancel_utc": w.clock.now}
    return S.seal(record, S.DOMAIN_CANCEL, w.keys[name]).to_dict()


def _post_bid(w, job_id, bidders=("bob", "cy", "dee"), **over):
    w.market.post_job(w.job("ann", job_id, 1, **over))
    for name in bidders:
        w.market.bid(w.bid(name, job_id))
    return w.bid_close(job_id)


# ---------------------------------------------------------------- G12-03 (review) / G12-06 (review): fee owed
def test_rail_f_fee_owed_survives_a_restart_blocks_posting_and_is_paid_by_a_good_read(tmp_path):
    w = _fee_world(tmp_path)
    close = _post_bid(w, "J1", rail="fee")
    w.clock.now = close
    out = w.market.cancel(_cancel(w, "ann", "J1"))
    assert not out["before_close"] and out["fee_units"] > 0
    saved = json.loads((tmp_path / "desk.json").read_text())
    assert "J1" in saved[M.FEES_OWED_KEY]
    w.market._fees_owed = {}
    w.market._desk_posts = w.market._load_desk_counts()  # a restart reads the file again
    assert [v["job_id"] for v in w.market.fees_owed()] == ["J1"]
    w.market.post_job(w.job("ann", "J2", 1, rail="fee"))  # inside the grace time: allowed
    w.clock.now = M.add_hours(close, M.FEE_OWED_GRACE_HOURS + 1)
    with pytest.raises(M.MarketError, match="owes a Treasury fee"):
        w.market.post_job(w.job("ann", "J3", 1, rail="fee"))
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", {"ok": False, "job_id": "J1"})
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", {"ok": True, "job_id": "J1"})  # a bare hand-built mapping
    row, registry = _owed_fee_row(w, "J1", tmp_path)
    w.market.settle_fee_owed("J1", row, registry)
    assert w.market.fees_owed() == []
    assert M.FEES_OWED_KEY not in json.loads((tmp_path / "desk.json").read_text())
    w.market.post_job(w.job("ann", "J3", 1, rail="fee"))


def _owed_fee_row(w, job_id, tmp_path, *, to=None, credit=None, holder=None, tx_i=7, when=None, persisted=True):
    """A row shaped like fee_reader.read_fee output for the owed fee of job_id (its TAO amount
    covers the fee at USD 400), plus a registry that holds its tx hash for holder (default: the
    job itself)."""
    owed = w.market._fees_owed[job_id]
    fee = int(owed["fee_usd_micro"])
    to = TREASURY if to is None else to
    key = tx(tx_i)
    row = {"ok": True, "job_id": job_id, "problems": [], "i_usd_micro": str(fee if credit is None else credit),
           "fee_due_usd_micro": str(fee), "price_usd_micro": 400 * USD, "price_source": "7-day-average",
           "tx_hash": key, "block": 100, "block_utc": when or owed["cancel_utc"], "from": w.addr("ann"), "to": to,
           "amount_rao": -(-fee * 10**9 // (400 * USD)), "treasury_fee_address": to, "treasury_holder": "interim-signer"}
    registry = F.FeeTxRegistry(tmp_path / f"reg-{tx_i}.json" if persisted else None)
    assert registry.claim(key, holder or job_id) is None
    return row, registry


def _owed_world(tmp_path):
    w = _fee_world(tmp_path)
    close = _post_bid(w, "J1", rail="fee")
    w.clock.now = close
    w.market.cancel(_cancel(w, "ann", "J1"))
    assert int(w.market._fees_owed["J1"]["fee_usd_micro"]) > 0
    return w


def _refused_and_kept(w, row, registry):
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", row, registry)
    assert [v["job_id"] for v in w.market.fees_owed()] == ["J1"]


def test_owed_fee_forged_row_to_another_receiver_is_refused(tmp_path):
    w = _owed_world(tmp_path)
    row, registry = _owed_fee_row(w, "J1", tmp_path, to=throwaway_keypair().ss58_address)
    _refused_and_kept(w, row, registry)


def test_owed_fee_short_amount_is_refused(tmp_path):
    w = _owed_world(tmp_path)
    fee = int(w.market._fees_owed["J1"]["fee_usd_micro"])
    row, registry = _owed_fee_row(w, "J1", tmp_path, credit=fee - 1)
    _refused_and_kept(w, row, registry)


def test_owed_fee_tx_held_by_another_job_is_refused(tmp_path):
    w = _owed_world(tmp_path)
    row, registry = _owed_fee_row(w, "J1", tmp_path, holder="J9")
    _refused_and_kept(w, row, registry)


def test_owed_fee_without_a_registry_is_refused(tmp_path):
    w = _owed_world(tmp_path)
    row, _registry = _owed_fee_row(w, "J1", tmp_path)
    _refused_and_kept(w, row, None)
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", row)
    assert [v["job_id"] for v in w.market.fees_owed()] == ["J1"]


# ---------------------------------------------------------------- FIX-3: an owed fee may be paid at ANY time
def test_owed_fee_paid_long_after_the_block_lifts_the_block(tmp_path):
    w = _owed_world(tmp_path)
    cancel = w.market._fees_owed["J1"]["cancel_utc"]
    late = M.add_hours(cancel, 72)  # 3 days later: past cancel + 24 h, where the old read window ended
    w.clock.now = M.add_hours(late, 1)
    with pytest.raises(M.MarketError, match="owes a Treasury fee"):
        w.market.post_job(w.job("ann", "J5", 1, rail="fee"))
    row, registry = _owed_fee_row(w, "J1", tmp_path, when=late)
    w.market.settle_fee_owed("J1", row, registry)
    assert w.market.fees_owed() == []
    w.market.post_job(w.job("ann", "J5", 1, rail="fee"))  # paying lifted the block


def test_owed_fee_read_has_no_window_end(tmp_path):
    w = _owed_world(tmp_path)
    job = w.market.owed_fee_job("J1")
    assert job.gross_usd_micro * P.job_tax_bp >= int(w.market._fees_owed["J1"]["fee_usd_micro"]) * BP
    late = M.add_hours(job.cancel_utc, 24 * 40)  # read only: no market clock involved
    rao = -(-job.gross_usd_micro * P.job_tax_bp // BP * 10**9 // (400 * USD))
    t = F.FeeTransfer(tx(8), 100, late, job.poster, TREASURY, rao, True)
    assert not _read(job, t)["ok"]  # the normal job window has ended
    assert _read(job, t, owed_fee=True)["ok"]  # an owed fee: no end


def test_owed_fee_with_a_memory_only_registry_is_refused(tmp_path):
    w = _owed_world(tmp_path)
    row, registry = _owed_fee_row(w, "J1", tmp_path, persisted=False)
    _refused_and_kept(w, row, registry)


def test_owed_fee_saved_without_a_price_is_still_amount_checked(tmp_path):
    w = _owed_world(tmp_path)
    fee = int(w.market._fees_owed["J1"]["fee_usd_micro"])
    row, registry = _owed_fee_row(w, "J1", tmp_path)
    w.market._fees_owed["J1"]["fee_usd_micro"] = 0  # as saved when the oracle had no price at cancel
    short = dict(row, i_usd_micro="1", fee_due_usd_micro="1", amount_rao=1)
    _refused_and_kept(w, short, registry)  # priced now: USD 1 micro does not pay the fee
    assert int(w.market._fees_owed["J1"]["fee_usd_micro"]) == fee  # the value is saved when priced
    w.market.settle_fee_owed("J1", row, registry)
    assert w.market.fees_owed() == []


# ---------------------------------------------------------------- G12-08 (review): typed posting time
def test_rail_f_post_with_a_backdated_posted_time_is_refused():
    w = _fee_world()
    with pytest.raises(M.MarketError, match="posted_utc must be the time of the post"):
        w.market.post_job(w.job("ann", "F1", 1, rail="fee", posted_utc="2025-11-13T00:00:00Z"))
    w.market.post_job(w.job("ann", "F2", 1, rail="fee"))  # posted now: fine


# ---------------------------------------------------------------- G12-10 (review): timer inside expire()
def test_expire_runs_the_bid_close_timer():
    w = make_world(("ann", "bob", "cy", "dee"))
    for name in ("ann", "bob", "cy", "dee"):
        w.fund(name)
    w.market._funding_edges_of = lambda as_of: []
    close = _post_bid(w, "J1")
    w.clock.now = close
    assert w.market.expire() == []
    job = w.market._jobs["J1"]
    assert job.status == M.STATUS_AWARDED and job.supplier == job.open_draw["drawn"]


def test_first_tick_after_the_deadline_lapses_the_draw_without_an_incident():
    w = make_world(("ann", "bob", "cy", "dee"))
    for name in ("ann", "bob", "cy", "dee"):
        w.fund(name)
    w.market._funding_edges_of = lambda as_of: []
    _post_bid(w, "J1")
    w.clock.now = "2026-11-21T00:00:00Z"  # past the deadline, no tick ran at the close
    assert w.market.expire() == ["J1"]
    assert w.market.incidents() == [] and w.market.status("J1") == M.STATUS_REFUNDED


# ---------------------------------------------------------------- G12-04 (review): sliced funding, both directions
def test_value_sent_in_slices_through_a_middle_wallet_is_summed():
    p, mule, b, out = "P" * 8, "M" * 8, "B" * 8, "X" * 8
    edges = [[p, mule, "2026-11-01T00:00:00Z", 20 * USD], [p, mule, "2026-11-01T01:00:00Z", 20 * USD],
             [mule, b, "2026-11-01T02:00:00Z", 20 * USD], [mule, b, "2026-11-01T03:00:00Z", 20 * USD],
             [b, out, "2026-11-01T04:00:00Z", 1 * USD]]
    links = D.funding_links(edges, "2026-11-02")
    assert b in links[p] and p in links[b]
    single = D.funding_links([[p, mule, "2026-11-01T00:00:00Z", 20 * USD], [mule, out, "2026-11-01T05:00:00Z", 1 * USD]],
                             "2026-11-02")
    assert mule in single[p] and out not in single[p]  # one USD 20 edge stays weak: only the sender's own link


def test_a_hop_the_supplier_made_itself_is_seen_from_the_payer_side():
    s, mule, payer = "S" * 8, "M" * 8, "Q" * 8
    edges = [[s, mule, "2026-11-01T00:00:00Z", 1 * USD],  # weak: made by the supplier itself
             [mule, payer], [payer, mule]]  # a strong (unmeasured) link
    links = D.funding_links(edges, "2026-11-02")
    assert payer in links[s] and s not in links.get(payer, set())
    # count_jobs R2 now reads both directions (b in links[a] or a in links[b])
    import inspect
    assert "a in links.get(b, ())" in inspect.getsource(D.count_jobs)


# ---------------------------------------------------------------- FLOORFIX fix round 3 (an owner ruling): the owed fee keeps the 2% tolerance
@pytest.mark.parametrize("share_bp,paid", [(10_000, True), (9_900, True), (9_800, True), (9_700, False)])
def test_owed_fee_paid_inside_the_price_tolerance_lifts_the_debt(tmp_path, share_bp, paid):
    """Since an owner ruling a fee row's credit is min(fee due, value received). A payment of 98-100% of the
    owed fee is a good fee read (the 2% price tolerance) and pays the debt; its credit is just
    below the fee owed, which the old comparison (credit >= fee owed) refused. Below 98%: refused."""
    from fractions import Fraction

    w = _owed_world(tmp_path)
    fee = int(w.market._fees_owed["J1"]["fee_usd_micro"])
    assert fee > 1_000 * 400  # far above one rao at USD 400, so the rounding below cannot cross 1% of the fee
    row, registry = _owed_fee_row(w, "J1", tmp_path)
    row["amount_rao"] = -(-fee * share_bp * 10**9 // (BP * 400 * USD))
    received = Fraction(row["amount_rao"] * 400 * USD, 10**9)
    row["i_usd_micro"] = str(min(Fraction(fee), received))
    assert (received >= fee) == (share_bp == 10_000)
    if paid:
        w.market.settle_fee_owed("J1", row, registry)
        assert w.market.fees_owed() == []
    else:
        _refused_and_kept(w, row, registry)
