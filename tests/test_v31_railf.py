"""Rail F build: the daily run reads Rail F fees from the chain, and every published fee row is
verified in full on the daily run AND on every rebuild (pipeline.run_epoch -> fee_reader.verify_fee_row).

Covers: CLI wiring on test and finney, forged rows refused end to end (rebuild, CLI verify, direct
run_epoch), price re-derived from dated readings, cross-day reuse, the evidence network on rebuild,
a delivered Rail F job always gets the full review window and silence accepts it (a refusal after the window owes the fee; an undelivered job owes none), a 0-value owed fee, the owed amount check, and
value fanned out through several middle wallets.

FIX-5 (the self-attested price): each fee is priced at its own payment block from fixed public TAO/USD sources
(roa.economy.tao_usd) on the daily run and on every rebuild; the tests answer those sources from
memory (FakeMarkets, PriceReader), never the network.

Run from the repo root:  python -m pytest -q tests/test_v31_railf.py
"""
from __future__ import annotations

import copy
import datetime
import io
import json
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from urllib.parse import parse_qs, urlsplit

import pytest

from _eco_util import H, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import contribution as C
from roa.economy import fee_reader as F
from roa.economy import market as M
from roa.economy import pipeline as PL
from roa.economy import selfdeal as D
from roa.economy import signed as S
from roa.economy import tao_usd as TU
from roa.economy.market import SettledJob
from roa.economy.params import BP, MICRO, RAIL_FEE, launch_params
from test_v31_burn_all import _inputs, _world_with_work

P = launch_params()
USD = MICRO
DAY = "2026-11-16"
POSTED, PAID, SETTLED = "2026-11-13T08:00:00Z", "2026-11-13T10:00:00Z", "2026-11-13T12:00:00Z"
TREASURY = throwaway_keypair().ss58_address
GROSS = 400 * USD
FEE = GROSS * P.job_tax_bp // BP  # USD 40
FEE_RAO = FEE * 10**9 // (400 * USD)  # 0.1 TAO at USD 400
PRICE = 400 * USD  # the TAO/USD the stand-in public sources give (USD micro per TAO)


def _dated(when=PAID, usd=PRICE, spot=None):
    """FIX-5: the published TAO/USD of one fee row paid at block time when: the 7 UTC days before the
    payment day (oldest first) and the spot at the block time itself."""
    paid = datetime.date.fromisoformat(when[:10])
    readings = [{"day": (paid - datetime.timedelta(days=k)).isoformat(), "usd_micro": usd} for k in range(7, 0, -1)]
    return {"asset": "tao", "readings": readings, "spot": {"utc": when, "usd_micro": usd if spot is None else spot}}


PRICES = _dated()  # the honest row's published TAO/USD (paid at PAID)


class PriceReader:
    """FIX-5: a stand-in for the verifier's own public TAO/USD reader (no network): usd at every time,
    or another spot / another daily price; down = too few public sources answer."""

    def __init__(self, usd=PRICE, *, spot=None, days=None, down=False):
        self.usd, self.spot, self.days, self.down = usd, spot, days, down
        self.asked = []

    def dated(self, payment_utc):
        self.asked.append(payment_utc)
        if self.down:
            raise TU.PriceSourcesUnavailable(f"TAO/USD at {payment_utc}: 1 of 3 public sources gave an agreeing price, 2 needed")
        return _dated(payment_utc, self.usd if self.days is None else self.days,
                      spot=self.usd if self.spot is None else self.spot)


_HOSTS = {"api.exchange.coinbase.com": "coinbase", "api.kraken.com": "kraken", "api.coingecko.com": "coingecko"}


class FakeMarkets:
    """FIX-5: the three fixed public sources answered from memory, each in its vendor's own answer
    shape (no network): usd = USD per TAO as text, or {source name: text}; down = names that fail."""

    def __init__(self, usd="400", down=()):
        self.usd, self.down, self.urls = usd, set(down), []

    def __call__(self, url):
        self.urls.append(url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        name = _HOSTS[parts.hostname]
        if name in self.down:
            raise TU.PriceSourceError(f"{name} is down")
        price = Decimal(self.usd[name] if isinstance(self.usd, dict) else self.usd)
        if name == "coinbase":  # [[bucket start, low, high, open, close, volume]], newest first
            start, end = TU.to_seconds(q["start"]), TU.to_seconds(q["end"])
            return [[s, price, price, price, price, Decimal("1.5")] for s in range(end - 60, start - 1, -60)]
        if name == "kraken":  # {"error": [], "result": {pair: [[price, volume, time, ...]], "last": cursor}}
            since = int(q["since"])
            trades = [[str(price), "0.5", Decimal(since + 30 * k) + Decimal("0.25"), "b", "l", "", k] for k in range(1, 240)]
            return {"error": [], "result": {"TAOUSD": trades, "last": str((since + 7200) * 10**9)}}
        start, end = int(q["from"]), int(q["to"])  # {"prices": [[ms, price]], ...}: hourly points
        return {"prices": [[(start + 600 + 3600 * k) * 1000, price] for k in range((end - start) // 3600 + 1)],
                "market_caps": [], "total_volumes": []}


def tx(i: int) -> str:
    return "0x" + f"{i:064x}"


class Source:
    """A chain stand-in: (block, tx hash) -> FeeTransfer."""

    def __init__(self, *transfers):
        self.by = {(t.block, t.tx_hash): t for t in transfers}
        self.reads = 0
        self.asked = []

    def transfer(self, block, tx_hash):
        self.reads += 1
        self.asked.append((int(block), F.norm_tx(tx_hash)))
        return self.by.get((int(block), F.norm_tx(tx_hash)))


def _job(world, job_id="rf-1", poster="ann"):
    return SettledJob(
        job_id=job_id, poster=world.addr(poster), credit_to=world.addr(poster), supplier=world.addr("dee"),
        demand_class=M.CLASS_OPEN, origin=M.ORIGIN_INTERNAL, kind="code.review/1", check=M.CHECK_JUDGES,
        asset="TAO", gross_units=GROSS, gross_usd_micro=GROSS, tax_usd_micro=FEE, quality_bp=9000,
        settled_utc=SETTLED, settlement_sha256="ab" * 32, rail=RAIL_FEE, posted_utc=POSTED,
    )


def _claim(world, job_id, block, h, name="ann"):
    record = {"schema": F.FEE_CLAIM_SCHEMA, "job_id": job_id, "block": block, "tx_hash": h}
    return S.seal(record, S.DOMAIN_FEE_CLAIM, world.keys[name]).to_dict()


def _honest(tmp_path, network="test", *, amount=FEE_RAO, sender=None, to=TREASURY, when=PAID, h=None):
    """One Rail F job, its real transfer on the stand-in chain, its row read by read_fee under the
    network's strict rules, and the day's inputs (verified by run_epoch)."""
    world = _world_with_work()
    job = _job(world)
    h = h or tx(5)
    t = F.FeeTransfer(F.norm_tx(h), 100, when, sender or job.poster, to, amount, True)
    source = Source(t)
    registry = F.FeeTxRegistry(tmp_path / f"reg-{network}.json")
    prices = _dated(when)  # FIX-5: the TAO/USD of its own payment block
    row = F.read_fee(job, t, tx_hash=h, treasury_fee_address=TREASURY, treasury_holder="interim-signer", params=P,
                     tao_prices_7d=[r["usd_micro"] for r in prices["readings"]], members=world.members,
                     registry=registry, network=network, claim=_claim(world, job.job_id, 100, h),
                     tao_spot_usd_micro=prices["spot"]["usd_micro"])
    base = _inputs(world, validation_start_sha256="cd" * 32, day=DAY)
    inputs = replace(base, jobs=list(base.jobs) + [job], fee_reads={job.job_id: row}, network=network,
                     fee_treasury_address=TREASURY, fee_prices={job.job_id: prices}, fee_source=source,
                     fee_price_reader=PriceReader())
    return world, job, row, source, inputs


def _pins(source, network="test", reader=None):
    return {"network": network, "treasury_fee_address": TREASURY, "fee_source": source,
            "fee_price_reader": reader or PriceReader()}  # FIX-5: the reader's own public TAO/USD


# ---------------------------------------------------------------- the switch and the honest path
def test_the_switch_is_on_and_off_still_refuses_every_file_with_fee_reads(tmp_path, monkeypatch):
    assert PL.RAIL_F_EVIDENCE_VERIFIED is True
    _, _, _, source, inputs = _honest(tmp_path)
    evidence = PL.run_epoch(inputs).evidence
    monkeypatch.setattr(PL, "RAIL_F_EVIDENCE_VERIFIED", False)
    with pytest.raises(PL.FeeRowRefused, match="fee reads"):
        PL.rebuild(evidence, **_pins(source))


@pytest.mark.parametrize("network", ["test", "finney", "local"])
def test_an_honest_fee_credits_the_job_and_the_file_rebuilds_with_the_chain_reread(tmp_path, network):
    world, job, row, source, inputs = _honest(tmp_path, network)
    assert row["ok"] is True, row["problems"]
    result = PL.run_epoch(inputs)
    assert result.scores[world.addr("dee")].work_open > 0
    ev = result.evidence
    assert ev["inputs"]["network"] == network and ev["inputs"]["fee_treasury_address"] == TREASURY
    assert ev["inputs"]["fee_prices"] == {job.job_id: PRICES}  # FIX-5: per row, at its payment block
    before = source.reads
    again = PL.rebuild(copy.deepcopy(ev), **_pins(source, network))
    assert again.evidence_sha256 == result.evidence_sha256
    assert source.reads > before  # the rebuild re-read the transfer on chain


def test_a_rebuild_without_the_readers_own_address_or_chain_is_refused(tmp_path):
    _, _, _, source, inputs = _honest(tmp_path)
    ev = PL.run_epoch(inputs).evidence
    with pytest.raises(PL.FeeRowRefused, match="treasury_fee_address of the reader"):
        PL.rebuild(copy.deepcopy(ev))
    with pytest.raises(PL.FeeRowRefused, match="not the one in the reader's network file"):
        PL.rebuild(copy.deepcopy(ev), network="test", treasury_fee_address=throwaway_keypair().ss58_address,
                   fee_source=source)
    with pytest.raises(PL.FeeRowRefused, match="no chain source"):
        PL.rebuild(copy.deepcopy(ev), network="test", treasury_fee_address=TREASURY)
    with pytest.raises(PL.FeeRowRefused, match="no public TAO/USD price reader"):  # FIX-5
        PL.rebuild(copy.deepcopy(ev), network="test", treasury_fee_address=TREASURY, fee_source=source)
    with pytest.raises(PL.FeeRowRefused, match="for network 'test', not 'finney'"):
        PL.rebuild(copy.deepcopy(ev), **_pins(source, "finney"))


# ---------------------------------------------------------------- review H-2: forged rows refused end to end
def _forged_file(tmp_path, mutate):
    """The honest file with its fee row changed by mutate(row) or, for a whole-file forgery, by
    mutate(row, prices, chain): its published TAO/USD and the transfer on the stand-in chain too.
    Outputs recomputed with the verifier bypassed, so the file is self-consistent apart from the
    forgery itself."""
    world, job, row, source, inputs = _honest(tmp_path)
    forged = dict(row)
    prices = copy.deepcopy(dict(inputs.fee_prices[job.job_id]))
    if getattr(mutate, "whole_file", False):
        mutate(forged, prices, source)
    else:
        mutate(forged)
    import roa.economy.pipeline as _pl

    real = _pl._check_fee_reads
    _pl._check_fee_reads = lambda inputs, jobs: None  # build the forged file as a liar would
    try:
        result = PL.run_epoch(replace(inputs, fee_reads={job.job_id: forged}, fee_prices={job.job_id: prices}))
    finally:
        _pl._check_fee_reads = real
    return world, result.evidence, source


def _price_forgery(num, den):
    """FIX-5 (the self-attested price): a self-consistent file whose published TAO/USD is the public price x num/den.
    The buyer really pays, on chain, exactly the fee at the forged price (dust when inflated); the
    row and its dated prices are what read_fee gives at that price, so every check but the public
    price check holds on it."""

    def forge(row, prices, chain):
        usd = PRICE * num // den
        dated = _dated(row["block_utc"], usd)
        amount = -(-FEE * 10**9 // usd)  # what covers the fee at the forged price
        key = (row["block"], row["tx_hash"])
        chain.by[key] = replace(chain.by[key], amount_rao=amount)  # a real payment of that size
        again = C.read_fee_transfer(job_id=row["job_id"], declared_value_usd_micro=GROSS, memo_job_id=row["job_id"],
                                    received_rao=amount, params=P, tao_prices_7d=[r["usd_micro"] for r in dated["readings"]],
                                    tao_spot_usd_micro=usd)
        assert again["ok"], again["problems"]
        row.update(again, amount_rao=amount)
        prices.clear()
        prices.update(dated)

    forge.whole_file = True
    return forge


FORGERIES = {
    "no-transfer-on-chain": lambda r: r.update(tx_hash=tx(99)),
    "typed-tiny-price": lambda r: r.update(price_usd_micro=1, amount_rao=FEE * 10**9, received_usd_micro=str(FEE)),
    "typed-small-fee-due": lambda r: r.update(fee_due_usd_micro="1", amount_rao=1, received_usd_micro="0"),
    "receiver-not-treasury": lambda r: r.update(to=throwaway_keypair().ss58_address),
    "sender-not-buyer": lambda r: r.update(**{"from": throwaway_keypair().ss58_address}),
    "outside-window": lambda r: r.update(block_utc="2026-11-01T00:00:00Z"),
    "credit-above-fee": lambda r: r.update(i_usd_micro=str(FEE * 2)),
    "hand-made-minimal": lambda r: [r.pop(k) for k in list(r) if k not in ("schema", "job_id", "declared_value_usd_micro",
                                                                          "ok", "problems", "i_usd_micro")],
    # FIX-5 (the self-attested price): a real dust payment priced at a fake high TAO/USD, and a fake low TAO/USD
    "inflated-price-dust-payment": _price_forgery(100_000, 1),
    "deflated-price": _price_forgery(1, 4),
}


@pytest.mark.parametrize("kind", sorted(FORGERIES))
def test_a_forged_fee_row_is_refused_on_rebuild(tmp_path, kind):
    world, evidence, source = _forged_file(tmp_path, FORGERIES[kind])
    with pytest.raises(PL.FeeRowRefused, match="does not verify"):
        PL.rebuild(copy.deepcopy(evidence), **_pins(source))


def test_a_forged_row_is_refused_by_run_epoch_itself(tmp_path):
    # review G14-02: a direct library call cannot credit an unverified row either
    _, job, row, source, inputs = _honest(tmp_path)
    forged = dict(row, amount_rao=1, price_usd_micro=FEE * 10**9)
    with pytest.raises(PL.FeeRowRefused, match="does not verify"):
        PL.run_epoch(replace(inputs, fee_reads={job.job_id: forged}))
    with pytest.raises(PL.FeeRowRefused, match="network name"):
        PL.run_epoch(replace(inputs, network=None))


def test_cli_verify_refuses_a_forged_file_and_passes_the_honest_one(tmp_path, monkeypatch):
    from roa.economy.__main__ import EXIT_OK, EXIT_REFUSED, main

    from test_eco_demo_cli import run

    _, evidence, source = _forged_file(tmp_path, FORGERIES["typed-tiny-price"])
    (tmp_path / "net").mkdir()
    net, _, _ = _cli_net(tmp_path / "net", "test", monkeypatch)
    net.chain.fee_source = lambda: source
    path = tmp_path / f"evidence-{DAY}.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    # Rail F FIX-2 (RF-07a): WITH the reader's own network file the refusal is the row check itself
    code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)], chain_factory=net.factory)
    assert code == EXIT_REFUSED and "does not verify" in err and "OK" not in out
    out, err = io.StringIO(), io.StringIO()
    assert main(["verify", "--evidence", str(path)], stdout=out, stderr=err) == EXIT_REFUSED
    assert "REFUSED" in err.getvalue() and "OK" not in out.getvalue()
    _, _, _, honest_source, inputs = _honest(tmp_path)
    net.chain.fee_source = lambda: honest_source
    path.write_text(json.dumps(PL.run_epoch(inputs).evidence), encoding="utf-8")
    code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)], chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "OK:" in out and "network test" in out  # RF-05: the OK line names the network


# ---------------------------------------------------------------- review M-1: dated prices
def test_prices_must_be_dated_at_the_payment_block(tmp_path):
    # FIX-5: the readings are the 7 UTC days before the payment day; the spot is at the block time itself
    _, job, row, source, inputs = _honest(tmp_path)
    undated = {"asset": "tao", "readings": [400 * USD] * 7, "spot": PRICES["spot"]}
    old = dict(PRICES, readings=[{"day": f"2026-10-{d:02d}", "usd_micro": 400 * USD} for d in range(1, 8)])
    of_the_scoring_day = _dated("2026-11-16T00:00:00Z")  # the day's prices, not the payment block's
    to_payment_day = dict(PRICES, readings=_dated("2026-11-14T10:00:00Z")["readings"])  # ends ON the payment day
    stale_spot = dict(PRICES, spot={"utc": "2026-11-13T09:00:00Z", "usd_micro": 400 * USD})
    no_spot = {"asset": "tao", "readings": PRICES["readings"]}
    lower = dict(PRICES, spot={"utc": PAID, "usd_micro": 100 * USD})  # row priced at 400: wrong
    for prices in (undated, old, of_the_scoring_day, to_payment_day, stale_spot, no_spot, lower, None):
        with pytest.raises(PL.FeeRowRefused, match="does not verify"):
            PL.run_epoch(replace(inputs, fee_prices={job.job_id: prices}))
    with pytest.raises(PL.FeeRowRefused, match="does not verify"):
        PL.run_epoch(replace(inputs, fee_prices=PRICES))  # the old day-level form is not a per-row map
    assert F.tao_prices_for_payment(PRICES, PAID) == ([400 * USD] * 7, 400 * USD, [])
    assert F.tao_prices_for_payment(no_spot, PAID)[2]  # a spot is needed on every network


# ---------------------------------------------------------------- reuse across days (case-normalised)
def test_one_transfer_credited_on_two_days_is_refused(tmp_path):
    _, job, row, source, inputs = _honest(tmp_path)
    other = replace(job, job_id="rf-0")
    with pytest.raises(PL.FeeRowRefused, match="earlier day"):
        PL.run_epoch(replace(inputs, fee_prior_txs={row["tx_hash"].upper().replace("0X", "0x"): other.job_id}))
    day1 = {"day": "2026-11-15", "inputs": {"fee_reads": {"rf-0": {"ok": True, "tx_hash": row["tx_hash"].upper()}}}}
    day2 = {"day": DAY, "inputs": {"fee_reads": {"rf-1": dict(row)}}}
    with pytest.raises(PL.FeeRowRefused, match="across days"):
        PL._check_fee_tx_reuse([day1, day2])
    assert PL.prior_fee_txs([day1]) == {row["tx_hash"]: "rf-0"}


# ---------------------------------------------------------------- review M-3: the evidence network on rebuild
def test_the_rebuild_runs_the_evidence_network_and_a_pinned_network_checks_old_files():
    world = _world_with_work()
    # an unmeasured funding edge: allowed without a network, refused by the finney rules
    base = _inputs(world, validation_start_sha256="cd" * 32, day=DAY,
                   funding_edges=[(world.addr("ann"), world.addr("cy"))])
    plain = PL.run_epoch(base).evidence  # no network: written as before (no "network" key)
    assert "network" not in plain["inputs"]
    PL.rebuild(copy.deepcopy(plain))
    with pytest.raises(PL.EvidenceError, match="finney rules"):
        PL.rebuild(copy.deepcopy(plain), network="finney")
    tested = PL.run_epoch(replace(base, network="test")).evidence
    assert tested["inputs"]["network"] == "test"
    assert PL.inputs_from_evidence(tested).network == "test"
    with pytest.raises(PL.EvidenceError):  # the published network's own rules run on rebuild
        forged = copy.deepcopy(tested)
        forged["inputs"]["network"] = "finney"
        PL.rebuild(forged)


# ---------------------------------------------------------------- CLI daily run on test and finney
def _cli_net(tmp_path, network, monkeypatch, markets=None):
    """A CLI network with one Rail F job paid on the stand-in chain. FIX-5: the fixed public TAO/USD
    sources are answered from memory (markets; default USD 400 everywhere): no test reads the network."""
    from test_eco_demo_cli import Net

    monkeypatch.setattr(TU, "FETCH", markets if markets is not None else FakeMarkets())
    net = Net(tmp_path, network=network, started=(network == "test"))
    net.raw["treasury_fee_address"] = TREASURY
    net.raw["treasury_holder"] = "interim-signer"
    net.config.write_text(json.dumps(net.raw))
    world = net.world
    job = _job(world)
    jobs = json.loads((net.inputs / "settled-jobs.json").read_text()) + [job.to_dict()]
    (net.inputs / "settled-jobs.json").write_text(json.dumps(jobs))
    t = F.FeeTransfer(tx(5), 100, PAID, job.poster, TREASURY, FEE_RAO, True)
    source = Source(t)
    net.chain.fee_source = lambda: source
    (net.inputs / "fee-claims.json").write_text(json.dumps([_claim(world, job.job_id, 100, tx(5))]))
    return net, job, source


@pytest.mark.parametrize("network", ["test", "finney"])
def test_cli_daily_run_reads_the_fee_from_the_chain_and_verify_rereads_it(tmp_path, monkeypatch, network):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, network, monkeypatch)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: credited" in out
    path = tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json"
    evidence = json.loads(path.read_text())
    row = evidence["inputs"]["fee_reads"][job.job_id]
    assert row["ok"] is True and row["treasury_holder"] == "interim-signer"
    assert evidence["inputs"]["network"] == network
    registry = json.loads((tmp_path / "data" / "fee-tx-registry.json").read_text())
    assert registry == {tx(5): job.job_id}
    code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)], chain_factory=net.factory)
    assert code == EXIT_OK, err
    code, out, err = run(["verify", "--evidence", str(path)], chain_factory=net.factory)
    assert code == 2 and "REFUSED" in err


def test_cli_daily_run_publishes_a_bad_fee_as_not_credited_and_still_runs(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    short = F.FeeTransfer(tx(5), 100, PAID, job.poster, TREASURY, FEE_RAO // 2, True)
    source.by = {(100, tx(5)): short}
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: NOT credited" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json").read_text())
    row = evidence["inputs"]["fee_reads"][job.job_id]
    assert row["ok"] is False and row["i_usd_micro"] == "0"


def test_cli_daily_run_without_a_claim_credits_nothing(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    (net.inputs / "fee-claims.json").write_text("[]")
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert "has no fee claim" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json").read_text())
    assert "fee_reads" not in evidence["inputs"]


# ---------------------------------------------------------------- expiry, review window and fees owed
def _fee_world(tmp_path):
    w = make_world(("ann", "bob", "cy", "dee"))
    w.market._treasury_fee_address = TREASURY
    w.market._treasury_holder = "interim-signer"
    w.market._funding_edges_of = lambda as_of: []
    w.market._desk_counter_path = str(tmp_path / "desk.json")
    return w


def _post_bid(w, job_id, asks=None, **over):
    w.market.post_job(w.job("ann", job_id, 1, **over))
    for name in ("bob", "cy", "dee"):
        w.market.bid(w.bid(name, job_id) if asks is None else w.bid(name, job_id, asks))
    return w.bid_close(job_id)


def _cancel(w, name, job_id):
    record = {"schema": M.CANCEL_SCHEMA, "netuid": w.market._netuid, "job_id": job_id,
              "job_sha256": w.market._jobs[job_id].sha256, "poster": w.addr(name), "cancel_utc": w.clock.now}
    return S.seal(record, S.DOMAIN_CANCEL, w.keys[name]).to_dict()


def _awarded(w, job_id="J1", **over):
    close = _post_bid(w, job_id, **over)
    w.clock.now = close
    w.market.expire()  # the bid-close timer awards the drawn bidder
    assert w.market.status(job_id) == M.STATUS_AWARDED
    return w.name_of(w.market._jobs[job_id].supplier)


def test_an_awarded_rail_f_job_the_supplier_never_delivered_owes_no_fee(tmp_path):
    # owner ruling: expiry because the supplier failed to deliver -> no fee; the supplier gets the incident
    w = _fee_world(tmp_path)
    supplier = _awarded(w, rail="fee")
    w.clock.now = "2026-11-21T00:00:00Z"
    assert w.market.expire() == ["J1"]
    assert w.market.fees_owed() == []
    assert [(i.kind, i.member, i.job_id) for i in w.market.incidents()] == [
        (M.INCIDENT_NON_DELIVERY, w.addr(supplier), "J1")]


def _delivered(w, at="2026-11-19T12:00:00Z", **over):
    # the real path: post, bid, award by the draw, deliver 12 h before the deadline (2026-11-20)
    supplier = _awarded(w, rail="fee", **over)
    w.clock.now = at
    w.market.deliver(w.delivery(supplier, "J1"))
    assert w.market.status("J1") == M.STATUS_DELIVERED
    return supplier


def _no_judges_mark(w):
    """FIX-L (an owner ruling): this Rail F job is BUYER-checked: the buyer's whole acceptance (signed, or by
    silence) IS the mark and settles at once; the judges never mark it (they only decide a dispute). verdict() refuses
    it and changes nothing."""
    job = w.market._jobs["J1"]
    before = (job.status, job.quality_bp, len(w.market._journal))
    with pytest.raises(M.MarketError, match="waits for its buyer"):
        w.market.verdict("J1", 9000, M.METHOD_JUDGES, H)
    assert (job.status, job.quality_bp, len(w.market._journal)) == before


def test_a_delivered_rail_f_job_gets_the_full_review_window_and_silence_accepts_it(tmp_path):
    # owner rule (FIX-3): the deadline never cuts the poster's 72 h; silence = accepted, supplier paid
    w = _fee_world(tmp_path)
    supplier = _delivered(w)
    _no_judges_mark(w)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w.clock.now = "2026-11-21T00:00:00Z"  # past the deadline, inside the 72 h after the delivery
    assert w.market.expire() == [] and w.market.status("J1") == M.STATUS_DELIVERED
    assert w.market.auto_accept() == [] and w.market.fees_owed() == []
    w.clock.now = "2026-11-22T12:00:00Z"  # 72 h after the delivery
    assert w.market.expire() == []
    assert w.market.auto_accept() == ["J1"] and w.market.status("J1") == M.STATUS_ACCEPTED
    settled = w.market.settle("J1")
    assert settled is not None and settled.supplier == w.addr(supplier) and settled.rail == RAIL_FEE
    assert w.market.fees_owed() == [] and w.market.incidents() == []


def test_a_refusal_after_the_review_window_stays_accepted_with_no_debt(tmp_path):
    w = _fee_world(tmp_path)
    supplier = _delivered(w)
    _no_judges_mark(w)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w.clock.now = "2026-11-22T13:00:00Z"  # the window closed at 12:00; no tick has run yet
    kept = len(w.market._journal)
    w.market.accept(w.acceptance("ann", "J1", 0))
    assert w.market.status("J1") == M.STATUS_ACCEPTED
    assert w.market.fees_owed() == [] and w.market.incidents() == []
    # judges v15 S1b: the poster's late answer is still NOT kept; the one record kept is the Desk's own
    # acceptance by silence (an owner decision: no step without a journal record)
    assert len(w.market._journal) == kept + 1
    assert S.parse(w.market._journal[-1]).record()["schema"] == M.ACCEPT_SILENCE_SCHEMA
    assert S.parse(w.market._journal[-1]).signer == w.market.desk_address
    assert not (tmp_path / "desk.json").exists() or "J1" not in json.loads(
        (tmp_path / "desk.json").read_text()).get(M.FEES_OWED_KEY, {})
    settled = w.market.settle("J1")
    assert settled is not None and settled.supplier == w.addr(supplier)
    w.clock.now = M.add_hours(w.clock.now, M.FEE_OWED_GRACE_HOURS + 1)
    # J2 needs a deadline after the advanced clock; the point is that no debt blocks posting
    w.market.post_job(w.job("ann", "J2", 1, rail="fee", deadline_utc="2026-12-10T00:00:00Z"))


def test_a_refusal_after_the_auto_accept_tick_is_the_same(tmp_path):
    w = _fee_world(tmp_path)
    _delivered(w)
    _no_judges_mark(w)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w.clock.now = "2026-11-22T13:00:00Z"
    assert w.market.auto_accept() == ["J1"]
    w.market.accept(w.acceptance("ann", "J1", 0))
    w.market.dispute(w.dispute_record("ann", "J1"))
    assert w.market.status("J1") == M.STATUS_ACCEPTED and w.market.fees_owed() == []


def test_a_late_dispute_by_either_party_leaves_the_job_accepted_with_no_debt(tmp_path):
    w = _fee_world(tmp_path)
    _delivered(w)
    _no_judges_mark(w)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w.clock.now = "2026-11-22T13:00:00Z"
    w.market.dispute(w.dispute_record("ann", "J1"))
    assert w.market.status("J1") == M.STATUS_ACCEPTED and w.market.fees_owed() == []
    w2 = _fee_world(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    supplier = _delivered(w2)
    _no_judges_mark(w2)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w2.clock.now = "2026-11-22T13:00:00Z"
    w2.market.dispute(w2.dispute_record(supplier, "J1"))
    assert w2.market.status("J1") == M.STATUS_ACCEPTED and w2.market.fees_owed() == []


def test_an_answer_inside_the_window_past_the_deadline_goes_to_the_judges_with_no_fee(tmp_path):
    # DEFS fix2: Rail F has no escrow to dispute or split. Inside the window a refusal ends the
    # job refused (no settlement, no fee due, no panel); a part acceptance or a dispute is refused.
    w = _fee_world(tmp_path)
    _delivered(w)
    _no_judges_mark(w)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w.clock.now = "2026-11-21T00:00:00Z"  # past the deadline, inside the window
    with pytest.raises(M.MarketError, match="no part acceptance"):
        w.market.accept(w.acceptance("ann", "J1", 5000))
    w.market.accept(w.acceptance("ann", "J1", 0))
    assert w.market.status("J1") == M.STATUS_REFUNDED and w.market.fees_owed() == []
    assert w.market.expire() == [] and w.market.settled_jobs() == []
    w2 = _fee_world(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    supplier2 = _delivered(w2)
    _no_judges_mark(w2)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w2.clock.now = "2026-11-21T00:00:00Z"
    with pytest.raises(M.MarketError, match="no escrow to dispute"):
        w2.market.dispute(w2.dispute_record("ann", "J1"))
    with pytest.raises(M.MarketError, match="no escrow to dispute"):
        w2.market.dispute(w2.dispute_record(supplier2, "J1"))
    assert w2.market.status("J1") == M.STATUS_DELIVERED and w2.market.fees_owed() == []
    w3 = _fee_world(tmp_path / "c" if (tmp_path / "c").mkdir() is None else tmp_path)
    _delivered(w3)
    _no_judges_mark(w3)  # FIX-L (an owner ruling): buyer-checked: the buyer marks it
    w3.clock.now = "2026-11-21T00:00:00Z"
    w3.market.accept(w3.acceptance("ann", "J1"))
    assert w3.market.status("J1") == M.STATUS_ACCEPTED and w3.market.fees_owed() == []


def test_a_judged_rail_f_delivery_past_its_deadline_is_left_alone(tmp_path):
    w = _fee_world(tmp_path)
    supplier = _awarded(w, rail="fee", check=M.CHECK_JUDGES)
    w.clock.now = "2026-11-19T12:00:00Z"
    w.market.deliver(w.delivery(supplier, "J1"))
    # DEFS fix4 (review M1): 73 h after the delivery (past the deadline, before the verdict due time:
    # past delivery + 96 h the sweep closes the job deterministically, whatever the tick order)
    w.clock.now = M.add_hours(w.market._jobs["J1"].delivered_utc, 73)
    # DEFS J1 (a): silence turns the customer's key on every check; the job still waits for the mark
    assert w.market.expire() == [] and w.market.auto_accept() == ["J1"]
    assert w.market.status("J1") == M.STATUS_DELIVERED and w.market.fees_owed() == []


def test_a_delivered_job_whose_silence_acceptance_is_due_is_accepted_not_expired(tmp_path):
    w = _fee_world(tmp_path)
    supplier = _awarded(w, rail="fee")
    w.market.deliver(w.delivery(supplier, "J1"))
    # 72 h of silence have passed: the delivery is accepted (DEFS fix4: 73 h, inside the verdict due time)
    w.clock.now = M.add_hours(w.market._jobs["J1"].delivered_utc, 73)
    assert w.market.expire() == [] and w.market.fees_owed() == []
    assert w.market.auto_accept() == ["J1"]


def test_a_delivered_escrow_job_past_its_deadline_is_unchanged(tmp_path):
    w = _fee_world(tmp_path)
    w.fund("ann")
    supplier = _awarded(w)
    w.clock.now = "2026-11-19T12:00:00Z"
    w.market.deliver(w.delivery(supplier, "J1"))
    w.clock.now = "2026-11-21T00:00:00Z"
    assert w.market.expire() == [] and w.market.status("J1") == M.STATUS_DELIVERED
    assert w.market.fees_owed() == []


def test_an_awarded_escrow_job_that_expires_is_refunded_as_before(tmp_path):
    w = _fee_world(tmp_path)
    w.fund("ann")
    supplier = _awarded(w)
    w.clock.now = "2026-11-21T00:00:00Z"
    assert w.market.expire() == ["J1"] and w.market.status("J1") == M.STATUS_REFUNDED
    assert w.market.fees_owed() == [] and [i.member for i in w.market.incidents()] == [w.addr(supplier)]


def test_an_unawarded_rail_f_job_that_expires_owes_nothing(tmp_path):
    w = _fee_world(tmp_path)
    w.market.post_job(w.job("ann", "J1", 1, rail="fee"))
    w.clock.now = "2026-11-21T00:00:00Z"
    assert w.market.expire() == ["J1"] and w.market.fees_owed() == []


# ---------------------------------------------------------------- review G13R2-01: a fee worth 0
def test_a_zero_unit_fee_is_no_debt(tmp_path):
    w = _fee_world(tmp_path)
    close = _post_bid(w, "J1", asks=1, rail="fee")  # every bid asks 1 base unit: the fee rounds to 0
    w.clock.now = close
    out = w.market.cancel(_cancel(w, "ann", "J1"))
    assert out["fee_units"] == 0 and w.market.fees_owed() == []
    w.clock.now = M.add_hours(close, 25)
    w.market.post_job(w.job("ann", "J2", 1, rail="fee"))


def test_a_debt_worth_zero_at_the_price_is_cleared_and_never_blocks(tmp_path):
    w = _fee_world(tmp_path)
    w.market._fees_owed["J0"] = {"job_id": "J0", "poster": w.addr("ann"), "fee_units": 1, "fee_usd_micro": 0,
                                 "asset": "TAO", "posted_utc": w.clock.now, "treasury_fee_address": TREASURY,
                                 "treasury_holder": "interim-signer", "cancel_utc": w.clock.now}
    w.clock.now = M.add_hours(w.clock.now, 25)
    w.market.post_job(w.job("ann", "J2", 1, rail="fee"))
    assert w.market.fees_owed() == []
    with pytest.raises(M.MarketError, match="no fee is owed"):
        w.market.owed_fee_job("J0")


# ---------------------------------------------------------------- G13R2-02: the owed amount is the check
def test_an_owed_fee_row_with_a_typed_low_fee_due_is_refused(tmp_path):
    w = _fee_world(tmp_path)
    close = _post_bid(w, "J1", rail="fee")
    w.clock.now = close
    w.market.cancel(_cancel(w, "ann", "J1"))
    owed = w.market._fees_owed["J1"]
    fee = int(owed["fee_usd_micro"])
    key = tx(7)
    registry = F.FeeTxRegistry(tmp_path / "reg.json")
    assert registry.claim(key, "J1") is None
    good = {"ok": True, "job_id": "J1", "problems": [], "i_usd_micro": str(fee), "fee_due_usd_micro": str(fee),
            "price_usd_micro": 400 * USD, "price_source": "7-day-average", "tx_hash": key, "block": 100,
            "block_utc": owed["cancel_utc"], "from": w.addr("ann"), "to": TREASURY,
            "amount_rao": -(-fee * 10**9 // (400 * USD)), "treasury_fee_address": TREASURY,
            "treasury_holder": "interim-signer"}
    low = dict(good, fee_due_usd_micro=str(fee // 10), i_usd_micro=str(fee // 10), amount_rao=good["amount_rao"] // 10)
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", low, registry)
    assert [v["job_id"] for v in w.market.fees_owed()] == ["J1"]
    short = dict(good, amount_rao=good["amount_rao"] // 2)
    with pytest.raises(M.MarketError, match="good fee read"):
        w.market.settle_fee_owed("J1", short, registry)
    w.market.settle_fee_owed("J1", good, registry)
    assert w.market.fees_owed() == []


# ---------------------------------------------------------------- review G13-09: fan-out through several middles
def test_value_fanned_out_through_several_middle_wallets_links_sender_and_receiver():
    a, r, out = "A" * 8, "R" * 8, "X" * 8
    mids = ["M1" * 4, "M2" * 4, "M3" * 4]
    edges = []
    for i, m in enumerate(mids):
        edges.append([a, m, f"2026-11-01T0{i}:00:00Z", 10 * USD])
        edges.append([m, r, f"2026-11-01T0{i + 3}:00:00Z", 10 * USD])
    spent = edges + [[r, out, "2026-11-01T08:00:00Z", 1 * USD]]
    links = D.funding_links(spent, "2026-11-02")
    assert r in links[a] and a in links[r]
    strong = D.funding_links(spent, "2026-11-02", strong_only=True)
    assert r in strong[a]  # it merges clusters like a strong transfer
    assert r not in D.funding_links(edges, "2026-11-02").get(a, set())  # the receiver never spent: no link
    two = [e for e in spent if mids[2] not in e]  # USD 20 through two middles: under USD 25
    assert r not in D.funding_links(two, "2026-11-02").get(a, set())
    # a middle passes on no more than it got from the sender
    capped = [[a, mids[0], "2026-11-01T00:00:00Z", 5 * USD], [mids[0], r, "2026-11-01T03:00:00Z", 30 * USD],
              [a, mids[1], "2026-11-01T01:00:00Z", 5 * USD], [mids[1], r, "2026-11-01T04:00:00Z", 30 * USD],
              [r, out, "2026-11-01T08:00:00Z", 1 * USD]]
    assert (a, r) not in D._fanout_pairs([D.normalise_edge(e) for e in capped])
    assert (a, r) in D._fanout_pairs([D.normalise_edge(e) for e in spent])


# ---------------------------------------------------------------- registry write-first
def test_the_registry_binds_nothing_when_its_file_cannot_be_written(tmp_path):
    registry = F.FeeTxRegistry(tmp_path / "missing-dir" / "r.json")
    with pytest.raises(OSError):
        registry.claim(tx(1), "J1")
    assert registry.owner(tx(1)) is None


# ---------------------------------------------------------------- FIX-2 RF-09: a damaged debt is never erased
def test_a_damaged_debt_stays_and_the_desk_loader_refuses_it(tmp_path):
    w = _fee_world(tmp_path)
    w.market._fees_owed["J0"] = {"job_id": "J0", "poster": w.addr("ann"), "fee_units": None, "fee_usd_micro": 0,
                                 "asset": "TAO", "posted_utc": w.clock.now, "treasury_fee_address": TREASURY,
                                 "treasury_holder": "interim-signer", "cancel_utc": w.clock.now}
    assert w.market._clear_if_zero("J0") is False
    w.clock.now = M.add_hours(w.clock.now, 25)
    assert w.market.fees_owed_overdue(w.addr("ann")) == ["J0"]
    raw = {M.FEES_OWED_KEY: {"J0": dict(w.market._fees_owed["J0"])}}
    with pytest.raises(M.MarketError, match="fees owed"):
        w.market._parse_desk_counts(raw)


# ---------------------------------------------------------------- FIX-2 RF-02: claim choice and per-row errors
def test_a_junk_claim_listed_first_cannot_shadow_the_buyers_claim(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    world = net.world
    junk = _claim(world, job.job_id, 7, tx(66), name="bob")  # well formed, signed by someone else
    real = _claim(world, job.job_id, 100, tx(5))
    (net.inputs / "fee-claims.json").write_text(json.dumps([junk, real]))
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: credited" in out
    assert source.asked and (7, tx(66)) not in source.asked  # the junk claim never drove a chain read


class _Raising(Source):
    def transfer(self, block, tx_hash):
        raise RuntimeError("rpc error")


def test_a_chain_read_error_or_a_bad_block_costs_one_row_never_the_day(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    net.chain.fee_source = lambda: _Raising()
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: NOT credited" in out and "RuntimeError" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json").read_text())
    assert evidence["inputs"]["fee_reads"][job.job_id]["ok"] is False
    (tmp_path / "b").mkdir()
    net2, job2, _ = _cli_net(tmp_path / "b", "test", monkeypatch)
    (net2.inputs / "fee-claims.json").write_text(json.dumps([_claim(net2.world, job2.job_id, -1, tx(5))]))
    code, out, err = run(net2.validator_args(), chain_factory=net2.factory)
    assert code == EXIT_OK, err + out
    assert "opens as a valid claim for this job signed by its buyer: it counts for nobody" in out


def test_no_fee_source_on_the_cli_path_credits_nothing(tmp_path, monkeypatch):
    # RF-07d: chain.fee_source() returning None
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    net.chain.fee_source = lambda: None
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert "cannot read fee transfers" in out and f"Rail F fee {job.job_id}: NOT credited" in out


# ---------------------------------------------------------------- FIX-2 RF-03: old fee blocks from the archive
class _Headed(Source):
    def __init__(self, head, *transfers):
        super().__init__(*transfers)
        self.head = head

    def finalised_head(self):
        return self.head


def test_old_fee_blocks_are_read_from_the_archive_and_each_read_once():
    t_old = F.FeeTransfer(tx(1), 100, PAID, "a", TREASURY, 1, True)
    t_new = F.FeeTransfer(tx(2), 9_900, PAID, "a", TREASURY, 1, True)
    recent, archive = _Headed(10_000, t_new), Source(t_old)
    opened = []
    routed = F.RoutedFeeSource(recent, lambda: opened.append(1) or archive, after_blocks=256)
    assert routed.transfer(9_900, tx(2)) == t_new and opened == []  # recent: no archive opened
    assert routed.transfer(100, tx(1)) == t_old and opened == [1]
    assert routed.transfer(100, tx(1)) == t_old and archive.reads == 1  # memo: read once per run
    with pytest.raises(F.FeeReadError, match="archive"):
        F.RoutedFeeSource(recent, lambda: None).transfer(100, tx(1))
    assert F.RoutedFeeSource(Source(t_old), lambda: None).transfer(100, tx(1)) == t_old  # no head: recent


def test_the_archive_endpoint_is_a_network_file_key_with_a_mainnet_default():
    from roa.economy import networks as NW

    base = json.loads((pathlib_root() / "config" / "networks" / "finney.json").read_text())
    assert NW.parse_config(base).fee_archive_endpoint == "wss://archive.chain.opentensor.ai:443"
    assert NW.parse_config(base).fee_archive_after_blocks == 256
    assert NW.parse_config(dict(base, fee_archive_endpoint=None)).fee_archive_endpoint is None
    with pytest.raises(Exception, match="fee_archive_endpoint"):
        NW.parse_config(dict(base, fee_archive_endpoint="http://x"))
    with pytest.raises(Exception, match="fee_archive_after_blocks"):
        NW.parse_config(dict(base, fee_archive_after_blocks=0))
    test = json.loads((pathlib_root() / "config" / "networks" / "test.json").read_text())
    assert NW.parse_config(test).fee_archive_endpoint is None
    assert NW.parse_config(base).to_dict() == NW.parse_config(NW.parse_config(base).to_dict()).to_dict()


def pathlib_root():
    import pathlib

    return pathlib.Path(__file__).resolve().parents[1]


def test_cli_daily_run_reads_an_old_fee_block_from_the_archive(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    net.raw["fee_archive_endpoint"] = "wss://archive.example.invalid:443"
    net.config.write_text(json.dumps(net.raw))
    asked = []
    net.chain.fee_source = lambda: _Headed(10_000)  # the weight endpoint: pruned, holds nothing old
    net.chain.fee_archive_source = lambda endpoint: asked.append(endpoint) or source
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: credited" in out
    assert asked == ["wss://archive.example.invalid:443"]


# ---------------------------------------------------------------- FIX-2 RF-05: the file's own network never relaxes the checks
def test_a_file_that_calls_itself_local_is_refused_without_the_readers_file(tmp_path):
    _, _, _, source, inputs = _honest(tmp_path, "local")
    ev = PL.run_epoch(inputs).evidence
    with pytest.raises(PL.FeeRowRefused, match="use --config"):
        PL.rebuild(copy.deepcopy(ev))
    odd = copy.deepcopy(ev)
    odd["inputs"]["network"] = "devnet"
    with pytest.raises(PL.EvidenceError, match="unknown network"):
        PL.rebuild(odd, **_pins(source, "local"))


# ---------------------------------------------------------------- FIX-2 RF-06: the weekly step checks reuse across days
def test_the_weekly_step_refuses_one_transfer_credited_on_two_days():
    from roa.economy import weekly as W

    day1 = {"day": "2026-11-15", "inputs": {"fee_reads": {"rf-0": {"ok": True, "tx_hash": tx(5)}}}}
    day2 = {"day": "2026-11-16", "inputs": {"fee_reads": {"rf-1": {"ok": True, "tx_hash": tx(5).upper()}}}}
    with pytest.raises(W.WeeklyError, match="across days"):
        W._checked([day2, day1], "2026-11-15")


# ---------------------------------------------------------------- FIX-2 RF-08: fan-out details
def test_fanout_honours_an_explicit_spent_false_and_skips_empty_middles():
    a, r, out = "A" * 8, "R" * 8, "X" * 8
    mids = ["M1" * 4, "M2" * 4, "M3" * 4]
    edges = []
    for i, m in enumerate(mids):
        edges.append([a, m, f"2026-11-01T0{i}:00:00Z", 10 * USD])
        edges.append([m, r, f"2026-11-01T0{i + 3}:00:00Z", 10 * USD, False])
    edges.append([r, out, "2026-11-01T08:00:00Z", 1 * USD])
    assert (a, r) not in D._fanout_pairs([D.normalise_edge(e) for e in edges])
    flagged = [e[:4] + [True] if len(e) == 5 else e for e in edges]
    assert (a, r) in D._fanout_pairs([D.normalise_edge(e) for e in flagged])


# ---------------------------------------------------------------- FIX-2 RF-07d: an owed fee read, then paid (G13R2-06)
def test_an_owed_fee_read_by_read_fee_pays_the_debt(tmp_path):
    w = _fee_world(tmp_path)
    close = _post_bid(w, "J1", rail="fee")
    w.clock.now = close
    w.market.cancel(_cancel(w, "ann", "J1"))
    job = w.market.owed_fee_job("J1")
    fee = int(w.market._fees_owed["J1"]["fee_usd_micro"])
    amount = -(-fee * 10**9 // (400 * USD)) * 2  # paid with a margin
    when = M.add_hours(close, 1)
    t = F.FeeTransfer(tx(8), 120, when, w.addr("ann"), TREASURY, amount, True)
    registry = F.FeeTxRegistry(tmp_path / "owed-reg.json")
    claim = S.seal({"schema": F.FEE_CLAIM_SCHEMA, "job_id": "J1", "block": 120, "tx_hash": tx(8)},
                   S.DOMAIN_FEE_CLAIM, w.keys["ann"]).to_dict()
    row = F.read_fee(job, t, tx_hash=tx(8), treasury_fee_address=TREASURY, treasury_holder="interim-signer",
                     params=w.params, tao_prices_7d=[400 * USD] * 7, members=w.members, registry=registry,
                     network="test", claim=claim, tao_spot_usd_micro=400 * USD, owed_fee=True)
    assert row["ok"] is True, row["problems"]
    w.market.settle_fee_owed("J1", row, registry)
    assert w.market.fees_owed() == []


# ---------------------------------------------------------------- FIX-3 RF2-01: the fee reader opens its own connection
class _SdkClient:
    """Shaped like the SDK 11.3.2 client: NO substrate interface attribute at all."""

    closed = False

    def close(self):
        self.closed = True


def _ms(utc):
    import datetime as dt

    return int(dt.datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


class _Substrate:
    """A substrate-interface stand-in answering the sync calls SubstrateFeeSource makes."""

    def __init__(self, url, head=10_000, genesis="0xGEN", blocks=None):
        self.url, self.head, self.genesis, self.blocks, self.closed = url, head, genesis, blocks or {}, False

    def get_chain_finalised_head(self):
        return "0xhead"

    def get_block_number(self, block_hash):
        return self.head

    def get_block_hash(self, n):
        if int(n) == 0:
            return self.genesis
        return f"0xb{int(n)}" if int(n) in self.blocks else None

    def get_block(self, block_hash=None):
        return {"extrinsics": self.blocks[int(block_hash[3:])][0]}

    def get_events(self, block_hash):
        return self.blocks[int(block_hash[3:])][1]

    def query(self, module, name, block_hash=None):
        return _ms(PAID)

    def close(self):
        self.closed = True


def _fee_block(sender, h=None, amount=FEE_RAO):
    h = h or tx(5)
    ex = [{"extrinsic_hash": h, "call": {"call_module": "Balances", "call_function": "transfer_keep_alive"}}]
    ev = [{"extrinsic_idx": 0, "event": {"module_id": "Balances", "event_id": "Transfer",
                                         "attributes": {"from": sender, "to": TREASURY, "amount": amount}}},
          {"extrinsic_idx": 0, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess", "attributes": {}}}]
    return ex, ev


def _backend(network, substrates, **raw_over):
    from roa.economy import networks as NW
    from roa.economy.nullweights import BittensorNullBackend

    raw = json.loads((pathlib_root() / "config" / "networks" / f"{network}.json").read_text())
    raw.update(raw_over)
    backend = BittensorNullBackend(NW.parse_config(raw).settings(), client=_SdkClient())
    opened = []

    def factory(url):
        opened.append(url)
        if url not in substrates:
            raise ConnectionError("unreachable")
        return substrates[url]

    backend._fee_substrate_factory = factory
    return backend, opened


@pytest.mark.parametrize("network", ["test", "finney"])
def test_the_real_fee_source_opens_its_own_connection_without_a_client_substrate(network):
    from roa.economy.nullweights import BittensorNullBackend

    url = BittensorNullBackend.FEE_PUBLIC_ENDPOINTS[network]
    world = _world_with_work()
    job = _job(world)
    sub = _Substrate(url, head=200, blocks={100: _fee_block(job.poster)})
    backend, opened = _backend(network, {url: sub})
    assert not hasattr(backend.client(), "substrate") and not hasattr(backend.client(), "_substrate")
    source = backend.fee_source()
    assert source is not None and opened == [url]
    got = source.transfer(100, tx(5))
    assert got is not None and got.sender == job.poster and got.receiver == TREASURY and got.amount_rao == FEE_RAO
    assert got.block_utc == PAID and got.success is True
    assert backend.fee_source() is source and opened == [url]  # opened once
    backend.close()
    assert sub.closed is True


def test_the_archive_source_is_its_own_connection_and_must_be_the_same_chain():
    from roa.economy.nullweights import BittensorNullBackend

    url = BittensorNullBackend.FEE_PUBLIC_ENDPOINTS["test"]
    arch, other = "wss://archive.example.invalid:443", "wss://other.example.invalid:443"
    world = _world_with_work()
    job = _job(world)
    subs = {url: _Substrate(url), arch: _Substrate(arch, blocks={100: _fee_block(job.poster)}),
            other: _Substrate(other, genesis="0xOTHER", blocks={100: _fee_block(job.poster)})}
    backend, opened = _backend("test", subs)
    archive = backend.fee_archive_source(arch)
    assert archive is not None and archive.transfer(100, tx(5)).amount_rao == FEE_RAO
    assert backend.fee_archive_source(other) is None  # another chain: nothing read from it
    assert backend.fee_archive_source("wss://down.example.invalid:443") is None  # unreachable
    backend.close()
    assert all(s.closed for s in subs.values())


def test_no_known_endpoint_or_an_unreachable_one_credits_nothing():
    from types import SimpleNamespace

    from roa.economy.nullweights import BittensorNullBackend

    nameless = BittensorNullBackend(SimpleNamespace(network="devnet", endpoint=None), client=_SdkClient())
    nameless._fee_substrate_factory = lambda url: (_ for _ in ()).throw(AssertionError("no URL may be guessed"))
    assert nameless.fee_source() is None
    backend, opened = _backend("test", {})
    assert backend.fee_source() is None and backend.fee_archive_source("wss://a.example.invalid:443") is None


def test_cli_daily_run_reads_an_old_fee_through_the_real_backend_methods(tmp_path, monkeypatch):
    from roa.economy.nullweights import BittensorNullBackend
    from test_eco_demo_cli import EXIT_OK, run

    net, job, _ = _cli_net(tmp_path, "test", monkeypatch)
    arch = "wss://archive.example.invalid:443"
    net.raw["fee_archive_endpoint"] = arch
    net.config.write_text(json.dumps(net.raw))
    url = BittensorNullBackend.FEE_PUBLIC_ENDPOINTS["test"]
    subs = {url: _Substrate(url), arch: _Substrate(arch, blocks={100: _fee_block(job.poster)})}  # recent: pruned
    backend, opened = _backend("test", subs)
    net.chain.fee_source = backend.fee_source
    net.chain.fee_archive_source = backend.fee_archive_source
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: credited" in out
    assert opened == [url, arch]


# ---------------------------------------------------------------- FIX-3 RF2-02: no testnet archive named = fail closed
def test_an_old_fee_block_with_no_archive_named_on_test_is_not_credited(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    t_old = source.by[(100, tx(5))]
    recent = _Headed(10_000, t_old)  # even a node that still answers is not asked for an old block
    net.chain.fee_source = lambda: recent
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: NOT credited" in out and "FeeReadError" in out
    assert recent.reads == 0


def test_a_failed_archive_open_is_tried_once_per_run():
    t_old = F.FeeTransfer(tx(1), 100, PAID, "a", TREASURY, 1, True)
    tries = []
    routed = F.RoutedFeeSource(_Headed(10_000, t_old), lambda: tries.append(1), after_blocks=256)
    for h in (tx(1), tx(2)):
        with pytest.raises(F.FeeReadError, match="archive"):
            routed.transfer(100, h)
    assert tries == [1]


# ---------------------------------------------------------------- FIX-3 RF2-04 / RF2-05 / RF2-06
def test_a_damaged_fee_registry_is_a_clean_error_not_a_traceback(tmp_path, monkeypatch):
    from test_eco_demo_cli import run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "fee-tx-registry.json").write_text("{not json")
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == 1 and "ERROR:" in err and "fee-tx-registry.json" in err and "damaged" in err
    assert "REFUSED" in err and "backup" in err


def test_a_fee_backend_that_raises_credits_nothing_and_the_day_runs(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)

    def boom():
        raise RuntimeError("cannot open")

    net.chain.fee_source = boom
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert "cannot read fee transfers" in out and f"Rail F fee {job.job_id}: NOT credited" in out


def test_a_fee_row_with_wrong_types_is_refused_not_a_crash(tmp_path):
    world, ev, source = _forged_file(tmp_path, lambda r: r.update(**{"from": ["x"]}))
    with pytest.raises(PL.FeeRowRefused, match="does not verify"):
        PL.rebuild(copy.deepcopy(ev), **_pins(source))


def test_a_networkless_file_with_a_forged_row_stays_refused_on_the_pinned_rerun(tmp_path):
    # RF-10: the pre-run under the reader's pin keeps the fee refusal (REFUSED, not malformed)
    world, ev, source = _forged_file(tmp_path, FORGERIES["receiver-not-treasury"])
    ev = copy.deepcopy(ev)
    ev["inputs"].pop("network", None)
    with pytest.raises(PL.FeeRowRefused, match="does not verify"):  # FIX-7 (L5b): the row check itself
        PL.rebuild(ev, **_pins(source))


def test_single_file_verify_says_it_cannot_see_reuse_across_days(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    path = tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json"
    code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)], chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "cannot see a fee transfer reused on another day" in out


# ---------------------------------------------------------------- FIX-5 (the self-attested price): the price is read from fixed public sources
@pytest.mark.parametrize("kind", ["inflated-price-dust-payment", "deflated-price"])
def test_with_the_public_price_check_off_a_price_forgery_would_rebuild(tmp_path, monkeypatch, kind):
    # FIX-5: every other check holds on these files; only the public-source price check refuses them
    world, evidence, source = _forged_file(tmp_path, FORGERIES[kind])
    row = next(iter(evidence["inputs"]["fee_reads"].values()))
    assert row["ok"] is True
    assert row["amount_rao"] == (1_000 if kind.startswith("inflated") else 4 * FEE_RAO)  # dust: 0.000001 TAO "pays" USD 40
    monkeypatch.setattr(F, "public_price_problems", lambda *a, **k: [])
    PL.rebuild(copy.deepcopy(evidence), **_pins(source))


def test_the_published_spot_and_7_day_average_must_be_within_5_percent_of_the_public_sources(tmp_path):
    _, job, row, source, inputs = _honest(tmp_path)
    ev = PL.run_epoch(inputs).evidence
    # FIX-7 (M2): within 5% AND the 0.1 TAO paid covers the USD 40 fee at the sources' own price (2% tolerance)
    for usd in (393 * USD, 421 * USD):  # the published 400 is within 5% of these: the file rebuilds
        PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=PriceReader(usd)))
    for reader, said in ((PriceReader(380 * USD), "at the payment block"), (PriceReader(422 * USD), "at the payment block"),
                         (PriceReader(spot=430 * USD), "at the payment block"),
                         (PriceReader(days=430 * USD), "7-day TAO/USD average")):
        with pytest.raises(PL.FeeRowRefused, match=said):
            PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=reader))
    # FIX-7 (M2): "a" (published 4% high, fee paid at it) is now refused on the own-price coverage
    for sub, (num, den), said in (("a", (104, 100), "own price"), ("b", (106, 100), "more than 5%"),
                                  ("c", (96, 100), None), ("d", (94, 100), "more than 5%")):
        (tmp_path / sub).mkdir()
        _, forged, chain = _forged_file(tmp_path / sub, _price_forgery(num, den))
        if said is None:
            PL.rebuild(copy.deepcopy(forged), **_pins(chain))
        else:
            with pytest.raises(PL.FeeRowRefused, match=said):
                PL.rebuild(copy.deepcopy(forged), **_pins(chain))


def test_too_few_public_sources_never_falls_back_on_the_published_price(tmp_path):
    _, job, row, source, inputs = _honest(tmp_path)
    ev = PL.run_epoch(inputs).evidence
    with pytest.raises(PL.FeeRowRefused, match="enough public sources"):
        PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=PriceReader(down=True)))
    with pytest.raises(PL.FeeRowRefused, match="enough public sources"):
        PL.run_epoch(replace(inputs, fee_price_reader=PriceReader(down=True)))

    class Broken:
        def dated(self, payment_utc):
            raise RuntimeError("socket closed")

    with pytest.raises(PL.FeeRowRefused, match=r"enough public sources \(price service outage - retry later; this is not a price mismatch: RuntimeError\)"):
        PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=Broken()))


def test_on_local_the_price_check_runs_when_a_reader_is_given(tmp_path):
    _, job, row, source, inputs = _honest(tmp_path, "local")
    PL.run_epoch(replace(inputs, fee_price_reader=None))  # local is open: no reader, no check
    with pytest.raises(PL.FeeRowRefused, match="more than 5%"):
        PL.run_epoch(replace(inputs, fee_price_reader=PriceReader(500 * USD)))


def test_the_fixed_sources_are_read_in_their_own_answer_shapes_and_the_median_taken(monkeypatch):
    markets = FakeMarkets({"coinbase": "400", "kraken": "401", "coingecko": "9000"})
    monkeypatch.setattr(TU, "FETCH", markets)
    reader = TU.reader_for(None)  # no network file key: all three sources, 2 needed
    assert reader.names == ("coinbase", "coingecko", "kraken") and reader.min_sources == 2
    assert reader.price_at(PAID) == 400_500_000  # coingecko is more than 5% from the median: left out
    assert {urlsplit(u).hostname for u in markets.urls} == set(_HOSTS)
    assert all(u.startswith("https://") and "key" not in u.lower() for u in markets.urls)
    asked = len(markets.urls)
    assert reader.price_at(PAID) == 400_500_000 and len(markets.urls) == asked  # one read per time per run
    dated = reader.dated(PAID)
    assert [r["day"] for r in dated["readings"]] == [f"2026-11-{d:02d}" for d in range(6, 13)]
    assert dated["spot"] == {"utc": PAID, "usd_micro": 400_500_000}
    assert F.tao_prices_for_payment(dated, PAID)[2] == []  # the reader's own form is the published form
    monkeypatch.setattr(TU, "FETCH", FakeMarkets("400", down={"coinbase", "kraken"}))
    with pytest.raises(TU.PriceSourcesUnavailable, match="1 of 3 public sources"):
        TU.reader_for(None).price_at(PAID)
    monkeypatch.setattr(TU, "FETCH", FakeMarkets({"coinbase": "400", "kraken": "500", "coingecko": "400"},
                                                 down={"coingecko"}))
    with pytest.raises(TU.PriceSourcesUnavailable, match="0 of 3 public sources"):  # 25% apart: neither agrees
        TU.reader_for(None).price_at(PAID)


def test_no_source_uses_a_price_from_after_the_block_time(monkeypatch):
    t = TU.to_seconds(PAID)

    def answer(url):
        host = urlsplit(url).hostname
        if host == "api.exchange.coinbase.com":  # the bucket holding t ends after t: not used
            return [[t, 1, 1, 1, Decimal("999"), 1], [t - 60, 1, 1, 1, Decimal("400.5"), 1],
                    [t - 120, 1, 1, 1, Decimal("390"), 1]]
        if host == "api.kraken.com":
            return {"error": [], "result": {"TAOUSD": [["390", "1", Decimal(t - 100), "b", "l", "", 1],
                                                      ["400.25", "1", Decimal(t), "s", "l", "", 2],
                                                      ["999", "1", Decimal(t) + Decimal("0.5"), "b", "l", "", 3]],
                                            "last": "9"}}
        return {"prices": [[(t - 4000) * 1000, Decimal("390")], [(t - 30) * 1000, Decimal("400.75")],
                           [(t + 30) * 1000, Decimal("999")]]}

    monkeypatch.setattr(TU, "FETCH", answer)
    assert TU.CoinbaseCandles().price_at(t) == Fraction("400.5")
    assert TU.KrakenTrades().price_at(t) == Fraction("400.25")
    assert TU.CoinGeckoRange().price_at(t) == Fraction("400.75")

    def empty(url):
        if "coinbase" in url:
            return []
        if "kraken" in url:
            return {"error": [], "result": {"TAOUSD": [], "last": "1"}}
        return {"prices": [[(t - 7300) * 1000, 5]]}  # older than its 2-hour window

    monkeypatch.setattr(TU, "FETCH", empty)
    assert TU.CoinbaseCandles().price_at(t) is None and TU.KrakenTrades().price_at(t) is None
    assert TU.CoinGeckoRange().price_at(t) is None


def test_kraken_pages_are_followed_until_a_trade_after_the_block_time(monkeypatch):
    t = TU.to_seconds(PAID)
    pages = []

    def answer(url):
        pages.append(parse_qs(urlsplit(url).query)["since"][0])
        if len(pages) == 1:  # a full page, every trade before t
            trades = [["300", "1", Decimal(t - 3000 + k), "b", "l", "", k] for k in range(1000)]
            return {"error": [], "result": {"TAOUSD": trades, "last": "1794560600000000000"}}
        return {"error": [], "result": {"TAOUSD": [["401", "1", Decimal(t - 5), "b", "l", "", 1],
                                                  ["999", "1", Decimal(t + 5), "b", "l", "", 2]],
                                        "last": "1794564005000000000"}}

    monkeypatch.setattr(TU, "FETCH", answer)
    assert TU.KrakenTrades().price_at(t) == 401
    assert pages == [str(t - 3600), "1794560600000000000"]
    waits = []
    monkeypatch.setattr(TU, "SLEEP", waits.append)
    monkeypatch.setattr(TU, "FETCH", lambda url: {"error": ["EGeneral:Too many requests"], "result": {}})
    with pytest.raises(TU.PriceSourceError, match="still rate limited"):  # FIX-6: asked again first
        TU.KrakenTrades().price_at(t)
    assert waits == list(TU.HTTP_RETRY_WAIT_SECONDS)
    monkeypatch.setattr(TU, "FETCH", lambda url: {"error": ["EQuery:Unknown asset pair"], "result": {}})
    with pytest.raises(TU.PriceSourceError, match="Unknown asset pair"):  # any other error is final
        TU.KrakenTrades().price_at(t)


def test_the_http_reader_asks_a_busy_server_again_and_sends_no_key(monkeypatch):
    import urllib.error

    calls, waits = [], []

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.body

    def busy_then_ok(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "busy", {}, None)
        return Answer(b'{"prices": [[1, 400.5]]}')

    monkeypatch.setattr(TU.urllib.request, "urlopen", busy_then_ok)
    monkeypatch.setattr(TU, "SLEEP", waits.append)
    monkeypatch.setattr(TU, "CLOCK", lambda: 0.0)  # FIX-6: no real time passes, so the pacing gap shows
    monkeypatch.setattr(TU, "_LAST_GET", {})
    assert TU._http_get_json("https://api.coingecko.com/x") == {"prices": [[1, Decimal("400.5")]]}
    assert waits == [2, TU.HOST_MIN_GAP_SECONDS] and len(calls) == 2
    assert sorted(k.lower() for k in calls[0].headers) == ["accept", "user-agent"]  # no key, no cookie

    def not_found(request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url, 404, "no", {}, None)

    calls.clear()
    monkeypatch.setattr(TU.urllib.request, "urlopen", not_found)
    with pytest.raises(TU.PriceSourceError, match="api.kraken.com"):
        TU._http_get_json("https://api.kraken.com/y")
    assert len(calls) == 1  # a refusal is final: not asked again


def test_the_price_sources_are_a_network_file_key_with_fixed_names():
    from roa.economy import networks as NW

    base = json.loads((pathlib_root() / "config" / "networks" / "finney.json").read_text())
    cfg = NW.parse_config(base)
    assert cfg.fee_price_sources == ("coinbase", "coingecko", "kraken") and cfg.fee_price_min_sources == 2
    assert "fee_price_sources" not in cfg.to_dict() and "fee_price_min_sources" not in cfg.to_dict()
    two = NW.parse_config(dict(base, fee_price_sources=["kraken", "coinbase"]))
    assert two.to_dict()["fee_price_sources"] == ["kraken", "coinbase"]
    assert NW.parse_config(two.to_dict()).fee_price_sources == ("kraken", "coinbase")
    for bad in (["coinbase"], ["coinbase", "coinbase"], ["coinbase", "https://prices.example.invalid"], "coinbase,kraken", []):
        with pytest.raises(Exception, match="fee_price_sources"):
            NW.parse_config(dict(base, fee_price_sources=bad))
    for bad in (1, 4, True, "2"):
        with pytest.raises(Exception, match="fee_price_min_sources"):
            NW.parse_config(dict(base, fee_price_min_sources=bad))
    assert TU.reader_for(NW.parse_config(dict(base, fee_price_min_sources=3))).min_sources == 3
    for name in ("test", "local"):
        raw = json.loads((pathlib_root() / "config" / "networks" / f"{name}.json").read_text())
        assert NW.parse_config(raw).fee_price_sources == TU.DEFAULT_SOURCES  # the same sources on every network


@pytest.mark.parametrize("network", ["test", "finney"])
def test_cli_daily_run_prices_the_fee_at_its_payment_block_and_every_rebuild_reads_the_sources_again(tmp_path, monkeypatch, network):
    from roa.economy.__main__ import EXIT_OK, EXIT_REFUSED
    from test_eco_demo_cli import run

    markets = FakeMarkets("400")
    net, job, source = _cli_net(tmp_path, network, monkeypatch, markets)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: credited" in out
    path = tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json"
    evidence = json.loads(path.read_text())
    assert evidence["inputs"]["fee_prices"] == {job.job_id: _dated(PAID)}  # its own payment block, read by the run
    daily = len(markets.urls)
    assert daily and {urlsplit(u).hostname for u in markets.urls} == set(_HOSTS)
    verify = ["verify", "--evidence", str(path), "--config", str(net.config)]
    code, out, err = run(verify, chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert len(markets.urls) > daily  # the rebuild read the public sources itself
    cy = net.world.addr("cy")
    miner = ["miner", "--config", str(net.config), "--hotkey", cy, "--evidence", str(path)]
    after_verify = len(markets.urls)
    code, out, err = run(miner, chain_factory=net.factory)
    assert code == EXIT_OK and "REFUSED" not in err, err + out  # the miner's rebuild held (a share or none)
    cache = tmp_path / "data" / TU.CACHE_FILE
    assert cache.exists() and len(markets.urls) == after_verify  # FIX-6: the rebuild's own cache saved the GETs
    assert not (tmp_path / "data" / "evidence" / TU.CACHE_FILE).exists()
    cache.rename(tmp_path / "cache-aside-1.json")  # moved aside = read fresh
    markets.usd = "430"  # the sources now say 7.5% more: the published number is not believed
    for argv in (verify, miner):
        code, out, err = run(argv, chain_factory=net.factory)
        assert code == EXIT_REFUSED and "more than 5%" in err, err + out
    cache.rename(tmp_path / "cache-aside-2.json")
    markets.down = set(_HOSTS.values())
    code, out, err = run(verify, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "enough public sources" in err and "price service outage" in err
    assert "possible forgery" not in err


def test_cli_daily_run_with_too_few_price_sources_credits_nothing_and_the_day_runs(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    markets = FakeMarkets("400", down={"coinbase", "kraken"})
    net, job, source = _cli_net(tmp_path, "test", monkeypatch, markets)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: NOT credited" in out and "enough public sources" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json").read_text())
    row = evidence["inputs"]["fee_reads"][job.job_id]
    assert row["ok"] is False and row["i_usd_micro"] == "0"
    assert evidence["inputs"]["fee_prices"] == {}  # no price is published that was not read
    registry = tmp_path / "data" / "fee-tx-registry.json"
    assert not registry.exists() or tx(5) not in json.loads(registry.read_text())  # the hash is not bound


def test_cli_verify_refuses_the_dust_payment_at_a_fake_price(tmp_path, monkeypatch):
    from roa.economy.__main__ import EXIT_REFUSED
    from test_eco_demo_cli import run

    _, evidence, source = _forged_file(tmp_path, FORGERIES["inflated-price-dust-payment"])
    (tmp_path / "net").mkdir()
    net, _, _ = _cli_net(tmp_path / "net", "test", monkeypatch)
    net.chain.fee_source = lambda: source
    path = tmp_path / f"evidence-{DAY}.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)], chain_factory=net.factory)
    assert code == EXIT_REFUSED and "more than 5%" in err and "OK" not in out


def test_the_weekly_step_rebuilds_with_the_readers_own_price_sources(tmp_path):
    from roa.economy import weekly as W

    _, _, _, source, inputs = _honest(tmp_path)
    ev = PL.run_epoch(inputs).evidence
    assert W._checked([copy.deepcopy(ev)], "2026-11-15", rebuild_kwargs=_pins(source))[0]["day"] == DAY
    with pytest.raises(W.WeeklyError, match="enough public sources"):
        W._checked([copy.deepcopy(ev)], "2026-11-15", rebuild_kwargs=_pins(source, reader=PriceReader(down=True)))
    with pytest.raises(W.WeeklyError, match="more than 5%"):
        W._checked([copy.deepcopy(ev)], "2026-11-15", rebuild_kwargs=_pins(source, reader=PriceReader(500 * USD)))


def test_every_rebuild_path_pins_the_readers_own_price_sources(tmp_path, monkeypatch):
    from roa.economy import __main__ as MAIN
    from roa.economy import networks as NW

    net, job, source = _cli_net(tmp_path, "finney", monkeypatch)
    pins = MAIN._rebuild_pins(NW.load_config(net.config), net.factory)
    assert pins["fee_price_reader"].names == ("coinbase", "coingecko", "kraken")
    assert pins["fee_price_reader"].min_sources == 2
    own = NW.parse_config(dict(net.raw, fee_price_sources=["kraken", "coinbase"]))
    assert MAIN._rebuild_pins(own, net.factory)["fee_price_reader"].names == ("kraken", "coinbase")


# ---------------------------------------------------------------- FIX-6: price-source availability (no network)
def test_a_real_get_keeps_a_gap_per_host_and_honours_retry_after(monkeypatch):
    import urllib.error

    now, waits, asked = [100.0], [], []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"[]"

    def answer(request, timeout):
        asked.append((urlsplit(request.full_url).hostname, now[0]))
        assert timeout == TU.HTTP_TIMEOUT_SECONDS <= 10
        return Answer()

    def sleep(sec):
        waits.append(sec)
        now[0] += sec

    monkeypatch.setattr(TU.urllib.request, "urlopen", answer)
    monkeypatch.setattr(TU, "SLEEP", sleep)
    monkeypatch.setattr(TU, "CLOCK", lambda: now[0])
    monkeypatch.setattr(TU, "_LAST_GET", {})
    TU._http_get_json("https://api.kraken.com/a")
    TU._http_get_json("https://api.coingecko.com/a")  # another host: no wait
    now[0] += 0.25
    TU._http_get_json("https://api.kraken.com/b")  # same host 0.25 s later: waits the rest of the gap
    assert waits == [TU.HOST_MIN_GAP_SECONDS - 0.25]
    assert asked[2][1] - asked[0][1] >= TU.HOST_MIN_GAP_SECONDS

    waits.clear()
    tries = []

    def limited(request, timeout):
        tries.append(1)
        if len(tries) < 3:
            raise urllib.error.HTTPError(request.full_url, 429, "busy", {"Retry-After": "7"}, None)
        return Answer()

    monkeypatch.setattr(TU.urllib.request, "urlopen", limited)
    TU._http_get_json("https://api.exchange.coinbase.com/c")
    assert [w for w in waits if w >= 1][:2] == [7, 7]  # max(backoff, Retry-After)


def test_kraken_rate_limit_in_the_body_is_asked_again_then_read(monkeypatch):
    t = TU.to_seconds(PAID)
    markets, waits, said = FakeMarkets("400"), [], []

    def busy_twice(url):
        said.append(url)
        if len(said) <= 2:
            return {"error": ["EAPI:Rate limit exceeded"], "result": {}}
        return markets(url)

    monkeypatch.setattr(TU, "FETCH", busy_twice)
    monkeypatch.setattr(TU, "SLEEP", waits.append)
    assert TU.KrakenTrades().price_at(t) == 400
    assert waits == list(TU.HTTP_RETRY_WAIT_SECONDS[:2])


def test_a_failing_or_stalled_source_is_skipped_for_the_rest_of_the_run(monkeypatch):
    markets = FakeMarkets("400", down={"kraken"})
    monkeypatch.setattr(TU, "FETCH", markets)
    reader = TU.reader_for(None)
    dated = reader.dated(PAID)  # 8 times; kraken fails 3 in a row, then is not asked again
    assert dated["spot"]["usd_micro"] == PRICE
    kraken = [u for u in markets.urls if "kraken" in u]
    assert len(kraken) == TU.SOURCE_SKIP_AFTER_FAILURES

    now = [0.0]

    def slow(url):  # coingecko takes 50 s per answer: after its time budget it is skipped
        if "coingecko" in url:
            now[0] += 50
        return markets(url)

    markets.down, markets.urls = set(), []
    monkeypatch.setattr(TU, "FETCH", slow)
    monkeypatch.setattr(TU, "CLOCK", lambda: now[0])
    reader = TU.reader_for(None)
    reader.dated(PAID)
    gecko = [u for u in markets.urls if "coingecko" in u]
    assert len(gecko) == -(-TU.SOURCE_TIME_BUDGET_SECONDS // 50)


def test_the_rebuild_cache_keeps_only_its_own_older_answers(tmp_path, monkeypatch):
    t = TU.to_seconds(PAID)
    monkeypatch.setattr(TU, "NOW", lambda: t + 10 * 86_400)
    markets = FakeMarkets("400")
    monkeypatch.setattr(TU, "FETCH", markets)
    cfg = type("Cfg", (), {})()
    first = TU.reader_for(cfg, cache_dir=tmp_path)
    assert first.dated(PAID)["spot"]["usd_micro"] == PRICE
    saved = json.loads((tmp_path / TU.CACHE_FILE).read_text())["answers"]
    assert f"coinbase:{t}" in saved and saved[f"kraken:{t}"] == PRICE
    markets.down = set(_HOSTS.values())  # every source down: the cache alone answers older times
    assert TU.reader_for(cfg, cache_dir=tmp_path).dated(PAID) == first.dated(PAID)
    assert TU.reader_for(cfg).price_at  # no cache_dir (the daily run): the sources only
    with pytest.raises(TU.PriceSourcesUnavailable, match="price service outage"):
        TU.reader_for(cfg).price_at(PAID)
    monkeypatch.setattr(TU, "NOW", lambda: t + 86_400)  # a time under 3 days old is never kept
    markets.down = set()
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    TU.reader_for(cfg, cache_dir=fresh).price_at(PAID)
    assert not (fresh / TU.CACHE_FILE).exists()
    (fresh / TU.CACHE_FILE).write_text("{not json")  # a damaged cache is never an error
    assert TU.reader_for(cfg, cache_dir=fresh).price_at(PAID) == PRICE


def test_outage_and_mismatch_say_which_they_are(tmp_path):
    _, job, row, source, inputs = _honest(tmp_path)
    ev = PL.run_epoch(inputs).evidence
    with pytest.raises(PL.FeeRowRefused) as down:
        PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=PriceReader(down=True)))
    assert "price service outage - retry later" in str(down.value) and "possible forgery" not in str(down.value)
    with pytest.raises(PL.FeeRowRefused) as off:
        PL.rebuild(copy.deepcopy(ev), **_pins(source, reader=PriceReader(430 * USD)))
    assert "price mismatch: possible forgery" in str(off.value) and "outage" not in str(off.value).split("mismatch")[0]


def test_an_address_pinned_without_the_network_is_refused_on_a_local_file(tmp_path):
    _, _, _, source, inputs = _honest(tmp_path, "local")
    ev = PL.run_epoch(inputs).evidence
    with pytest.raises(PL.FeeRowRefused, match="needs the network"):
        PL.rebuild(copy.deepcopy(ev), treasury_fee_address=TREASURY, fee_source=source)


def test_a_fee_row_that_cannot_be_read_costs_that_row_never_the_day(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, source = _cli_net(tmp_path, "test", monkeypatch)

    def broken(*a, **k):
        raise ValueError("bad job record")

    monkeypatch.setattr(F, "read_fee", broken)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert f"Rail F fee {job.job_id}: NOT credited - the fee row could not be read (ValueError)" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json").read_text())
    row = evidence["inputs"]["fee_reads"][job.job_id]
    assert row["ok"] is False and row["i_usd_micro"] == "0"


# ---------------------------------------------------------------- FIX-7 (review RAILF6 audit)
def _same_day_reuse_file(tmp_path):
    """FIX-7 (H1): one real transfer, two ok rows for two jobs of the same buyer in ONE file (the
    second hash in another case), outputs built with the row check bypassed, as a liar would."""
    world, job, row, source, inputs = _honest(tmp_path)
    job2 = replace(job, job_id="rf-2")
    row2 = dict(row, job_id="rf-2", tx_hash=row["tx_hash"].upper().replace("0X", "0x"))
    forged = replace(inputs, jobs=list(inputs.jobs) + [job2], fee_reads={job.job_id: row, "rf-2": row2},
                     fee_prices={job.job_id: PRICES, "rf-2": PRICES})
    real = PL._check_fee_reads
    PL._check_fee_reads = lambda inputs, jobs: None
    try:
        ev = PL.run_epoch(forged).evidence
    finally:
        PL._check_fee_reads = real
    return ev, source


def test_fix7_one_transfer_credited_to_two_jobs_in_one_file_is_refused(tmp_path, monkeypatch):
    ev, source = _same_day_reuse_file(tmp_path)
    with pytest.raises(PL.FeeRowRefused, match="same day"):
        PL.rebuild(copy.deepcopy(ev), **_pins(source))
    monkeypatch.setattr(PL, "FEE_SAME_DAY_REUSE_CHECK", False)  # with the check off the forgery rebuilds
    PL.rebuild(copy.deepcopy(ev), **_pins(source))


def test_fix7_an_honest_networkless_file_with_ok_fee_rows_rebuilds_under_the_pins(tmp_path):
    from roa.common.canonical import hash_canonical

    _, job, row, source, inputs = _honest(tmp_path)
    ev = copy.deepcopy(PL.run_epoch(inputs).evidence)
    ev["inputs"].pop("network")  # a file written before the network was published
    again = PL.rebuild(copy.deepcopy(ev), **_pins(source))  # refused before FIX-7 (M1): the pre-run had no pins
    assert again.evidence_sha256 == hash_canonical(ev)
    with pytest.raises(PL.FeeRowRefused, match="not the one in the reader's network file"):
        PL.rebuild(copy.deepcopy(ev), network="test", treasury_fee_address=throwaway_keypair().ss58_address,
                   fee_source=source, fee_price_reader=PriceReader())


def test_fix7_a_price_published_inside_the_band_is_no_discount(tmp_path, monkeypatch):
    # M2: published 4.5% high and the buyer pays the fee at it: the 5% band holds, own-price coverage refuses
    _, forged, chain = _forged_file(tmp_path, _price_forgery(1045, 1000))
    with pytest.raises(PL.FeeRowRefused, match="own price"):
        PL.rebuild(copy.deepcopy(forged), **_pins(chain))
    monkeypatch.setattr(F, "OWN_PRICE_COVERAGE_CHECK", False)  # with the check off it rebuilds
    PL.rebuild(copy.deepcopy(forged), **_pins(chain))
