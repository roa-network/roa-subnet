"""/v1/site/*: the six display views the website reads, built from the published records."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roa.api import routes, site, views
from roa.api.public import create_app
from roa.api.publish import Publisher
from roa.api.store import PublishStore
from roa.common import schemas
from roa.common.canonical import hash_canonical
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.testing import throwaway_keypair
from roa.treasury.ledger import Ledger, record_swap, record_transfer
from roa.treasury.prices import value_alpha
from roa.treasury.public import daily_statement, ledger_month, ledger_months
from test_treasury_public_books import BLOCK, CLOSE, CLOSE_BLOCK, COMMON, WALLET, alpha_price, make_books, tao, usdc, week_budget

FINAL_DAYS = ["2026-11-30", "2026-12-01", "2026-12-02"]
DRAFT_DAY = "2026-12-03"
SITE_PATHS = ["/v1/site/citizens", "/v1/site/scores", "/v1/site/weights", "/v1/site/ballots", "/v1/site/ledger", "/v1/site/treasury"]


def gazette_for(day: str, keys: list, uids: dict) -> dict:
    """A day's Gazette in the shape of DayResult.to_gazette(), for the given citizens in rank order."""
    outside = len(keys) - 12
    ranking = []
    for index, key in enumerate(keys):
        seat = index + 1 if index < 12 else None
        ranking.append({
            "rank": index + 1, "hotkey": key, "uid": uids[key], "q": f"0.{900 - index * 10:03d}000000", "v": "0.800000000", "eligible": True,
            "founder_run": uids[key] <= 2, "seat": seat, "skipped_by_limit": False,
            "share": "0.083333333" if seat else None, "share_exact": "1/12" if seat else None,
            "units": 65_535 - index * 1000 if seat else (outside - (index - 12) if outside - (index - 12) <= 16 else 17),
        })
    by_uid = sorted(ranking, key=lambda row: row["uid"])
    vector = {"netuid": 7, "day": day, "version_key": 1, "uids": [row["uid"] for row in by_uid], "units": [row["units"] for row in by_uid]}
    return {
        "netuid": 7, "day": day, "owner_uid": 0, "seats": 12, "empty_seats": 0, "owner_share": "0.000000000", "owner_share_exact": "0",
        "owner_units": 0, "ranking": ranking, "removal_order": [row["hotkey"] for row in reversed(ranking[12:])][:16],
        "founder_run_unit_share": "0.150000000", "vector": vector, "vector_sha256": hash_canonical(vector),
    }


def site_books() -> Ledger:
    """The test books plus one week's market purchase: 1 TAO for 78.5 alpha, moved to the locked reserve."""
    ledger = make_books()
    record_transfer(ledger, time="2026-12-02T14:00:00Z", from_account="assets:treasury:tao", to_account="assets:buyback:tao", asset="TAO",
                    units="1", price=tao("2026-12-02T14:00:00Z"), category="buyback-funding", note="TAO for the week's market purchase", **COMMON)
    record_swap(ledger, time="2026-12-02T14:20:00Z", pay_account="assets:buyback:tao", pay_asset="TAO", pay_units="1",
                receive_account="assets:buyback:alpha", receive_asset="ALPHA", receive_units="78.5", price=tao("2026-12-02T14:20:00Z"),
                fee_cents=21, category="buyback-market", note="market purchase", block=BLOCK + 400, extrinsic_hash="0x" + "f1" * 32,
                wallet_address=WALLET, **COMMON)
    record_transfer(ledger, time="2026-12-02T14:40:00Z", from_account="assets:buyback:alpha", to_account="assets:treasury:alpha-locked",
                    asset="ALPHA", units="78.5", price=alpha_price("2026-12-02T14:40:00Z"), category="buyback-locked",
                    note="bought alpha moved to the locked reserve", **COMMON)
    return ledger


def site_statement(ledger: Ledger) -> dict:
    snapshot = tao(CLOSE, CLOSE_BLOCK)
    alpha = {
        "assets:treasury:alpha-liquid": value_alpha(units="500", spot_price_tao="0.0125", tao=snapshot, exit_tao="5.9"),
        "assets:treasury:alpha-locked": value_alpha(units="578.5", spot_price_tao="0.0125", tao=snapshot, locked=True),
    }
    return daily_statement(ledger, time=CLOSE, block=CLOSE_BLOCK, prices={"TAO": snapshot, "USDC": usdc(CLOSE)}, alpha=alpha,
                           week=week_budget(), income_period=("2026-11-24T00:00:00Z", "2026-11-30T23:59:59Z"))


def week_record(week_of: str, numbers: list) -> dict:
    kinds = {19: "constitutional"}
    return {
        "netuid": 7, "week_of": week_of, "proposals": [{"number": n, "sha256": f"{n:02d}" * 32, "kind": kinds.get(n, "law")} for n in numbers],
        "roll_root": "ab" * 32, "roll_size": 3, "roll_block": 9_400_000, "reveal_round": 28_000_000, "window_first_block": 9_450_000,
        "window_last_block": 9_457_199, "founder_run_count": 2, "founding_period": True,
    }


def result(number: int, kind: str, yes: int, no: int, abstain: int, outcome: str) -> dict:
    return {"number": number, "kind": kind, "yes": yes, "no": no, "abstain": abstain, "valid_ballots": yes + no + abstain, "roll_size": 3,
            "advisory_yes": 0, "advisory_no": 0, "advisory_abstain": 0, "threshold_met": outcome != "failed", "turnout_met": True, "outcome": outcome}


def ballot(hotkey: str, index: int, line, choices: dict, reason=None) -> dict:
    return {"hotkey": hotkey, "commit_block": 9_450_100 + index, "reveal_round": 28_000_000, "sealed_sha256": f"e{index}" * 32,
            "head": f"a{index}" * 32, "line": line, "valid": reason is None, "void_reason": reason, "advisory": False, "choices": choices}


class World:
    def __init__(self, root: Path, meta: dict | None = None):
        self.root = root
        self.keys = [throwaway_keypair().ss58_address for _ in range(17)]
        self.uids = {key: index + 1 for index, key in enumerate(self.keys)}
        k = self.keys
        self.orders = {
            "2026-11-30": k[:16],
            "2026-12-01": k[:11] + [k[12], k[11]] + k[13:16],          # seat 12 changes hands
            "2026-12-02": k[:11] + [k[12], k[11], k[13], k[14], k[16]],  # k[15] has left, k[16] has joined
        }
        publisher = self.publisher = Publisher(root)
        if meta is not False:
            publisher.meta(meta or {"netuid": 7, "network": "local", "updated_utc": "2026-12-03T03:00:00Z", "scorer_version": "1.0.0",
                                    "demo": True, "mode": "local", "banner": "DEMO. Not the Republic's records.", "genesis_hash": "0x" + "12" * 32,
                                    "internal_note": "PRIVATE-NOTE"})
        latest = self.orders["2026-12-02"]
        publisher.citizens("2026-12-02", [
            {"citizen_number": self.uids[key], "hotkey": key, "uid": self.uids[key], "oath_block": 9_300_000 + self.uids[key],
             "operator_pseudonym": f"op-{self.uids[key]:03d}", "founder_run": self.uids[key] <= 2, "has_vote": key != k[13],
             "suspended": key == k[14], "form_hashes": {"F-02": "44" * 32}, "operator_id": "PRIVATE-OPERATOR", "email": "PRIVATE-EMAIL"}
            for key in latest
        ])
        self.gazettes = {day: gazette_for(day, order, self.uids) for day, order in self.orders.items()}
        for day, gazette in self.gazettes.items():
            publisher.gazette(day, gazette, "final")
        publisher.gazette(DRAFT_DAY, gazette_for(DRAFT_DAY, list(reversed(latest)), self.uids), "draft")
        publisher.scores("2026-12-02", [
            {"hotkey": row["hotkey"], "v": row["v"], "c": "0.500000000", "d": "1.000000000", "s": "0.785000000", "factor": "1", "q": row["q"],
             "rest_day": row["hotkey"] == k[5], "value_usd_cents_by_payer": {"PRIVATE-PAYER": 5}}
            for row in self.gazettes["2026-12-02"]["ranking"]
        ])
        # A counted vote with its week's record, an open vote with sealed ballots, and a vote just published.
        self.record48 = week_record("2026-11-23", [17, 18, 19])
        ballots = [
            ballot(k[0], 1, "ROA1|P17:Y|P18:N|P19:Y", {"17": "Y", "18": "N", "19": "Y"}),
            ballot(k[1], 2, "ROA1|P17:Y|P18:N|P19:A", {"17": "Y", "18": "N", "19": "A"}),
            ballot(k[2], 3, None, {}, reason="the ballot could not be opened"),
        ]
        tally = {"record_sha256": hash_canonical(self.record48), "week_of": "2026-11-23", "netuid": 7, "reveal_round": 28_000_000, "ballots": ballots,
                 "ballots_root": "aa" * 32, "results": [result(17, "law", 2, 0, 0, "passed"), result(18, "law", 0, 2, 0, "failed"),
                                                        result(19, "constitutional", 1, 0, 1, "keeper_decides")],
                 "ballots_sent": 3, "ballots_not_opened": 1, "rerun": False}
        # Fix pass 3 (CG3-1): a counted vote is served only in Tally.public_dict() form
        # (aggregate_only: true); the tally hash is taken over the public fields + results.
        public = {name: tally[name] for name in ("record_sha256", "week_of", "netuid", "reveal_round", "ballots_root", "ballots_sent",
                                                 "ballots_not_opened", "rerun", "results")}
        public.update(audit_sha256="dd" * 32, ballots_valid=2, void_counts={"the ballot could not be opened": 1}, aggregate_only=True)
        self.tally_sha256 = hash_canonical(public)
        # the file still holds ballot rows (and a private operator id): counted, never served
        on_file = dict(public, ballots=[dict(row, operator_id="PRIVATE-OPERATOR") for row in ballots])
        publisher.vote("2026-W48", {"vote_id": "2026-W48", "status": "counted", **on_file, "tally_sha256": self.tally_sha256, "anchor_block": 9_460_000})
        publisher.vote_record("2026-W48", self.record48)
        self.record49 = week_record("2026-11-30", [20, 21])
        sealed = [ballot(k[0], 4, "ROA1|P20:Y|P21:N", {"20": "Y", "21": "N"}), ballot(k[1], 5, "ROA1|P20:N|P21:N", {"20": "N", "21": "N"})]
        publisher.vote("2026-W49", {"vote_id": "2026-W49", "status": "open", "record_sha256": hash_canonical(self.record49), "week_of": "2026-11-30",
                                    "netuid": 7, "reveal_round": 28_100_000, "ballots": sealed, "ballots_root": None,
                                    "results": [result(20, "law", 1, 1, 0, "failed")], "ballots_sent": 2, "ballots_not_opened": 0, "rerun": False})
        publisher.vote_record("2026-W49", self.record49)
        publisher.vote("2026-W50", {"vote_id": "2026-W50", "status": "open", "record_sha256": "bb" * 32, "week_of": "2026-12-07", "netuid": 7,
                                    "reveal_round": 28_200_000, "ballots": [], "ballots_sent": 0})
        self.ledger = site_books()
        for month, record in ledger_months(self.ledger).items():
            publisher.ledger(month, record)
        self.statement = site_statement(self.ledger)
        publisher.treasury(self.statement)
        self.store = PublishStore(root)
        self.client = TestClient(create_app(self.store))

    def get(self, name: str) -> dict:
        response = self.client.get(f"/v1/site/{name}")
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture()
def world(tmp_path):
    return World(tmp_path / "publish")


def files(body: dict) -> list:
    return [source["file"] for source in body["sources"]]


# ------------------------------------------------------------------ citizens ----


def test_citizens_carry_the_label_the_day_and_each_citizens_status(world):
    body = world.get("citizens")
    k = world.keys
    assert body["label"] == "DEMO" and body["as_of"] == "2026-12-03T03:00:00Z" and body["day"] == "2026-12-02"
    assert body["draft_days"] == [DRAFT_DAY] and body["netuid"] == 7 and body["banner"].startswith("DEMO")
    rows = {row["hotkey"]: row for row in body["citizens"]}
    assert list(rows) == world.orders["2026-12-02"] and len(rows) == 16
    assert rows[k[0]] == {"hotkey": k[0], "kind": "citizen", "status": "active", "uid": 1, "citizen_number": 1, "operator": "op-001",
                          "founder_run": True, "has_vote": True, "oath_block": 9_300_001}
    assert rows[k[5]]["status"] == "rest" and rows[k[14]]["status"] == "suspended" and rows[k[13]]["has_vote"] is False
    assert rows[k[3]]["founder_run"] is False
    # Only the files the answer was built from: the registry, the meta record, the newest final Gazette (for the day)
    # and that day's scores (for the rest days). Not the whole window.
    assert files(body) == ["citizens.json", "meta.json", "days/2026-12-02/gazette.json", "days/2026-12-02/scores.json"]
    assert all(len(source["sha256"]) == 64 for source in body["sources"])
    assert "PRIVATE" not in json.dumps(body) and "operator_id" not in json.dumps(body) and "internal_note" not in json.dumps(body)


def test_every_field_the_site_reads_is_served_or_named_as_not_published(world):
    """The field lists of web/app.js (buildModel). A field is in the answer, or 'not_published' says it is not."""
    body = world.get("citizens")
    for name in ("label", "as_of", "day", "block", "capacity", "citizens", "others", "former"):
        assert name in body or name in body["not_published"], name
    for name in ("uid", "hotkey", "kind", "name", "operator", "founder_run", "self_funded", "status", "oath_day", "registered_day", "has_vote", "protected"):
        assert name in body["citizens"][0] or f"citizens[].{name}" in body["not_published"], name
    body = world.get("scores")
    assert {"days", "latest", "history"} <= set(body) and body["not_published"] == []
    assert set(next(iter(body["latest"].values()))) == {"v", "c", "d", "s", "q", "rank"}
    body = world.get("weights")
    for name in ("scored_day", "vector_hash", "seats", "ladder", "burned_share", "founder_share", "chain_match", "history"):
        assert name in body or name in body["not_published"], name
    assert set(body["seats"][0]) == {"seat", "hotkey", "uid", "share", "units"} and set(body["ladder"][0]) == {"hotkey", "uid", "units"}
    body = world.get("ballots")
    counted = body["weeks"][0]
    for name in ("id", "monday", "ballot_day", "count_day", "phase", "roll", "drand_round", "sealed", "void", "tally_hash", "measures", "ballots"):
        assert name in counted or f"weeks[].{name}" in body["not_published"], name
    for name in ("id", "title", "kind", "summary", "proposal_hash", "poll", "tally", "outcome", "in_force", "keeper"):
        assert name in counted["measures"][0] or f"weeks[].measures[].{name}" in body["not_published"], name
    assert set(counted["roll"]) == {"size", "hash", "block"} and counted["ballots"] == []  # an owner ruling: aggregate only after the count
    body = world.get("ledger")
    purchase = body["entries"][6]
    for name in ("id", "day", "time", "dir", "category", "memo", "asset", "amount", "rate_usd", "usd", "ref", "wallet", "drand_round", "alpha_received"):
        assert name in purchase or f"entries[].{name}" in body["not_published"], name
    body = world.get("treasury")
    for name in ("as_of", "currency", "holdings", "liquid_usd", "split", "week", "vault_capacity_hint", "vault_series", "buybacks"):
        assert name in body or name in body["not_published"], name
    assert {"asset", "label", "amount", "usd", "locked"} <= set(body["holdings"][0])
    assert {"id", "monday", "budget_usd", "buyback_usd", "welfare_usd", "rule"} <= set(body["week"])
    assert set(body["vault_series"][0]) == {"day", "alpha_locked"} and "vault_series[].usd" in body["not_published"]


@pytest.mark.parametrize(
    "meta, expected",
    [
        ({"genesis_hash": MAINNET_GENESIS_HASH}, "LIVE"),
        ({"genesis_hash": MAINNET_GENESIS_HASH.upper().replace("0X", "0x")}, "LIVE"),
        ({"genesis_hash": MAINNET_GENESIS_HASH, "demo": False, "mode": "live"}, "LIVE"),
        ({"genesis_hash": MAINNET_GENESIS_HASH, "demo": True}, "DEMO"),          # demo data is never labelled LIVE
        ({"genesis_hash": MAINNET_GENESIS_HASH, "mode": "sim"}, "SIMULATION"),   # nor is a simulation
        ({"genesis_hash": "0x" + "12" * 32}, "REHEARSAL"),
        ({"genesis_hash": "12" * 32, "demo": True, "mode": "local"}, "DEMO"),
        ({"mode": "sim", "demo": True}, "SIMULATION"),
        ({}, None),
        ({"genesis_hash": "not a hash"}, None),
        ({"genesis_hash": None, "network": "finney"}, None),                     # a network name is a setting, not the chain's first block
    ],
)
def test_the_label_follows_the_chains_first_block(meta, expected):
    assert site.label(meta) == expected


def test_without_a_first_block_on_record_there_is_no_label(tmp_path):
    world = World(tmp_path / "publish", meta={"netuid": 7, "network": "finney", "updated_utc": "2026-12-03T03:00:00Z"})
    body = world.get("citizens")
    assert "label" not in body and body["not_published"][0] == "label"  # the website prints UNLABELLED
    bare = World(tmp_path / "bare", meta=False)
    body = bare.get("citizens")
    assert "label" not in body and body["as_of"] == "2026-12-02" and "meta.json" not in files(body)


# --------------------------------------------------------- scores and weights ----


def test_scores_cover_the_final_days_and_say_null_for_a_day_out_of_the_registry(world):
    body = world.get("scores")
    k = world.keys
    assert body["days"] == FINAL_DAYS and body["draft_days"] == [DRAFT_DAY]
    assert set(body["history"]) == set(k)  # every citizen who was ranked on a final day in the window
    assert body["history"][k[0]] == {"q": [0.9, 0.9, 0.9], "rank": [1, 1, 1]}
    assert body["history"][k[11]] == {"q": [0.79, 0.78, 0.78], "rank": [12, 13, 13]}  # lost seat 12 on the second day
    assert body["history"][k[15]] == {"q": [0.75, 0.75, None], "rank": [16, 16, None]}  # left before the third day
    assert body["history"][k[16]] == {"q": [None, None, 0.75], "rank": [None, None, 16]}  # joined on the third day
    assert set(body["latest"]) == set(world.orders["2026-12-02"])
    assert body["latest"][k[12]] == {"v": 0.8, "c": 0.5, "d": 1.0, "s": 0.785, "q": 0.79, "rank": 12}
    assert files(body) == [f"days/{day}/gazette.json" for day in FINAL_DAYS] + ["days/2026-12-02/scores.json"]
    assert "PRIVATE" not in json.dumps(body)


def test_weights_show_the_seats_the_ladder_and_who_held_a_seat_each_day(world):
    body = world.get("weights")
    k = world.keys
    gazette = world.gazettes["2026-12-02"]
    assert body["scored_day"] == "2026-12-02" and body["status"] == "final" and body["vector_hash"] == "sha256:" + gazette["vector_sha256"]
    assert [seat["seat"] for seat in body["seats"]] == list(range(1, 13)) and [seat["hotkey"] for seat in body["seats"]] == world.orders["2026-12-02"][:12]
    assert body["seats"][0] == {"seat": 1, "hotkey": k[0], "uid": 1, "share": 0.083333333, "units": 65_535}
    assert body["ladder"] == [{"hotkey": k[11], "uid": 12, "units": 4}, {"hotkey": k[13], "uid": 14, "units": 3},
                              {"hotkey": k[14], "uid": 15, "units": 2}, {"hotkey": k[16], "uid": 17, "units": 1}]
    assert body["burned_share"] == 0 and body["founder_share"] == 0.15
    assert body["checks"] == {name: True for name in body["checks"]} and len(body["checks"]) == 8
    assert [entry["day"] for entry in body["history"]] == FINAL_DAYS
    assert body["history"][0]["seats"][11] == k[11] and body["history"][1]["seats"][11] == k[12] and len(body["history"][2]["seats"]) == 12
    assert body["not_published"] == ["chain_match"] and body["draft_days"] == [DRAFT_DAY]


def test_a_draft_is_never_shown_as_the_days_ranking(tmp_path):
    root = tmp_path / "publish"
    keys = [throwaway_keypair().ss58_address for _ in range(14)]
    uids = {key: index + 1 for index, key in enumerate(keys)}
    Publisher(root).gazette("2026-12-03", gazette_for("2026-12-03", keys, uids), "draft")
    client = TestClient(create_app(PublishStore(root)))
    assert client.get("/v1/site/weights").json() == {"seats": [], "ladder": [], "history": [], "draft_days": ["2026-12-03"], "sources": [],
                                                     "not_published": ["chain_match"]}
    scores = client.get("/v1/site/scores").json()
    assert scores["days"] == [] and scores["latest"] == {} and scores["history"] == {} and scores["draft_days"] == ["2026-12-03"]
    assert client.get("/v1/weights").json()["data"]["status"] == "draft"  # the record route shows it, marked as a draft


# ------------------------------------------------------------------- ballots ----


def test_ballots_show_a_counted_weeks_aggregate_and_an_open_week_sealed(world):
    # an owner ruling (was ..._counted_week_whole_...): no ballot row after the count.
    response = world.client.get("/v1/site/ballots")
    body = response.json()
    k = world.keys
    schemas.MondayRecordModel.model_validate(world.record48)  # the record is in the form of the core seat's model
    assert [week["id"] for week in body["weeks"]] == ["2026-W48", "2026-W49", "2026-W50"]  # oldest first
    counted, sealed, published = body["weeks"]
    assert counted["phase"] == "counted" and counted["monday"] == "2026-11-23" and counted["drand_round"] == 28_000_000
    assert counted["roll"] == {"size": 3, "hash": "ab" * 32, "block": 9_400_000} and counted["sealed"] == 3 and counted["void"] == 1
    assert counted["tally_hash"] == "sha256:" + world.tally_sha256 and counted["record_hash"] == "sha256:" + hash_canonical(world.record48)
    assert counted["checks"] == {"record_hash_matches": True, "tally_hash_matches": True}
    assert counted["measures"] == [
        {"id": "P17", "number": 17, "kind": "law", "proposal_hash": "sha256:" + "17" * 32, "tally": {"yes": 2, "no": 0, "abstain": 0}, "outcome": "passed"},
        {"id": "P18", "number": 18, "kind": "law", "proposal_hash": "sha256:" + "18" * 32, "tally": {"yes": 0, "no": 2, "abstain": 0}, "outcome": "failed"},
        {"id": "P19", "number": 19, "kind": "constitutional", "proposal_hash": "sha256:" + "19" * 32, "tally": {"yes": 1, "no": 0, "abstain": 1}, "outcome": "to-keeper"},
    ]
    assert counted["ballots"] == []
    for hidden in ("ROA1|P17", k[0], k[1], k[2]):
        assert hidden not in str(counted), hidden
    # The open week: two sealed ballots are on the chain, so the ballot day has come. No choice and no result is shown.
    assert sealed["phase"] == "ballot" and sealed["sealed"] == 2 and sealed["ballots"] == [] and "void" not in sealed and "tally_hash" not in sealed
    assert sealed["measures"] == [
        {"id": "P20", "number": 20, "outcome": "pending", "kind": "law", "proposal_hash": "sha256:" + "20" * 32},
        {"id": "P21", "number": 21, "outcome": "pending", "kind": "law", "proposal_hash": "sha256:" + "21" * 32},
    ]
    assert sealed["checks"] == {"record_hash_matches": True, "tally_hash_matches": None}
    for hidden in ("P20:Y", "P20:N", "P21:N", '"choices"', '"line"'):
        assert hidden not in response.text, hidden
    assert "P20:Y" in (world.root / "votes/2026-W49/vote.json").read_text()  # the choices were in the file, and stayed there
    # The week that is only published: no ballot yet, and its record is not published.
    assert published == {"id": "2026-W50", "phase": "published", "sealed": 0, "measures": [], "ballots": [], "monday": "2026-12-07",
                         "drand_round": 28_200_000, "record_hash": "sha256:" + "bb" * 32, "checks": {"record_hash_matches": None, "tally_hash_matches": None}}
    assert any("2026-W50" in item for item in body["not_published"]) and not any("2026-W48" in item for item in body["not_published"])
    assert "PRIVATE" not in response.text


def test_the_weeks_record_is_served_whole_checked_and_never_replaced(world):
    data = world.client.get("/v1/ballots", params={"vote_id": "2026-W48"}).json()
    assert data["data"]["record"] == world.record48 and data["data"]["checks"]["record_hash_matches"] is True
    assert data["also_from"][0]["file"] == "votes/2026-W48/record.json" and data["also_from"][0]["manifest_ok"] is True
    assert data["data"]["fields_withheld"] == 6  # the operator_id of three ballots + the three ballot rows: never shown (an owner ruling)
    assert "also_from" not in world.client.get("/v1/ballots", params={"vote_id": "2026-W50"}).json()
    from roa.api.publish import PublishError

    with pytest.raises(PublishError, match="cannot be replaced"):
        world.publisher.vote_record("2026-W48", dict(world.record48, roll_size=4))
    world.publisher.vote_record("2026-W48", world.record48)  # the same record again is harmless
    with pytest.raises(PublishError, match="fields of a week's record"):
        world.publisher.vote_record("2026-W51", dict(world.record48, voters=["x"]))
    with pytest.raises(PublishError, match="fields of a week's record"):
        world.publisher.vote_record("2026-W51", {"week_of": "2026-12-14"})
    # A record that is not the one the vote names: served, with the failed check.
    world.publisher.vote_record("2026-W50", world.record49)
    data = world.client.get("/v1/ballots", params={"vote_id": "2026-W50"}).json()["data"]
    assert data["checks"]["record_hash_matches"] is False
    # A record file with something else in it is not served at all, and that is counted.
    assert views.ballots_view({"status": "open"}, {"record": dict(world.record48, voters=["PRIVATE"])})["record"] is None
    assert views.ballots_view({"status": "open"}, {"record": dict(world.record48, voters=["PRIVATE"])})["fields_withheld"] == 1


# ------------------------------------------------------- ledger and treasury ----


def test_the_ledger_rows_follow_the_books(world):
    body = world.get("ledger")
    rows = body["entries"]
    assert body["currency"] == "USD" and [row["id"] for row in rows] == [f"L-{n:04d}" for n in range(1, 9)]
    assert [row["dir"] for row in rows] == ["in", "in", "in", "move", "out", "move", "move", "move"]
    assert [row["category"] for row in rows] == ["revenue", "gift", "tithe", "buyback-kept", "operations", "buyback-funding", "buyback-market", "buyback-locked"]
    assert rows[0] == {"id": "L-0001", "number": 1, "day": "2026-11-28", "time": "10:00", "dir": "in", "category": "revenue", "memo": "customer payment",
                       "asset": "TAO", "amount": 12.5, "rate_usd": 207.09, "usd": 2588.63, "ref": "0x" + "bb" * 32, "block": BLOCK, "wallet": WALLET}
    assert rows[3]["amount"] == 500 and rows[3]["asset"] == "ALPHA" and "alpha_received" not in rows[3]  # alpha kept: the amount is the alpha
    purchase = rows[6]
    assert purchase["asset"] == "TAO" and purchase["amount"] == 1 and purchase["usd"] == 207.09 and purchase["alpha_received"] == 78.5
    assert purchase["ref"] == "0x" + "f1" * 32 and rows[1]["ref"].startswith("sha256:")  # no transaction on record: the entry's own hash
    assert set(body["checks"]) == {"2026-11", "2026-12"} and all(all(checks.values()) for checks in body["checks"].values())
    assert files(body) == ["ledger/2026-11.json", "ledger/2026-12.json"] and body["not_published"] == ["entries[].drand_round"]
    assert "PRIVATE" not in json.dumps(body) and "signer" not in json.dumps(body)


def test_the_treasury_view_follows_the_statement_and_walks_the_reserve_back(world):
    body = world.get("treasury")
    statement = world.statement
    assert body["as_of"] == CLOSE and body["block"] == CLOSE_BLOCK and body["currency"] == "USD"
    assert body["holdings"] == [
        {"locked": False, "asset": "ALPHA", "label": "liquid, at exit value", "amount": 500, "usd": 1221.83, "account": "assets:treasury:alpha-liquid", "basis": "exit value"},
        {"locked": True, "asset": "ALPHA", "label": "locked, cannot be spent", "amount": 578.5, "usd": 1497.52, "account": "assets:treasury:alpha-locked", "basis": "mark value"},
        {"locked": False, "asset": "USDC", "label": "liquid", "amount": 1000, "usd": 1000.0, "account": "assets:treasury:stable", "basis": "price"},
        {"locked": False, "asset": "TAO", "label": "liquid", "amount": 9.5, "usd": 1967.36, "account": "assets:treasury:tao", "basis": "price"},
    ]
    assert body["liquid_usd"] == statement["liquid_treasury_cents"] / 100 == 4189.19 and body["locked_usd"] == 1497.52
    assert body["single_payment_limit_usd"] == 250.0
    assert body["week"] == {"rule": site.BUDGET_RULE, "id": "2026-11-30", "monday": "2026-11-30", "budget_usd": 80.0, "buyback_usd": 40.0,
                            "welfare_usd": 40.0, "carry_out_usd": 3508.63}
    assert body["split"] == {"buyback": 0.5, "welfare": 0.5}
    series = body["vault_series"]
    assert len(series) == 30 and series[0]["day"] == "2026-11-04" and series[-1] == {"day": "2026-12-03", "alpha_locked": 578.5}
    assert [point["alpha_locked"] for point in series[-3:]] == [0, 578.5, 578.5] and all(point["alpha_locked"] == 0 for point in series[:-2])
    assert body["checks"] == {name: True for name in body["checks"]} and len(body["checks"]) == 6
    assert files(body) == ["treasury.json", "ledger/2026-11.json", "ledger/2026-12.json"]
    assert body["not_published"] == ["vault_capacity_hint", "vault_series[].usd", "buybacks"]


def test_the_reserve_is_not_walked_back_over_a_gap(tmp_path):
    ledger = site_books()
    root = tmp_path / "publish"
    publisher = Publisher(root)
    publisher.ledger("2026-12", ledger_month(ledger, "2026-12"))  # November is not published
    publisher.treasury(site_statement(ledger))
    body = TestClient(create_app(PublishStore(root))).get("/v1/site/treasury").json()
    assert body["vault_series"] == [] and body["not_published"][0].startswith("vault_series")
    assert body["holdings"][1]["amount"] == 578.5  # the level itself is still shown: it is in the statement


def test_a_statement_without_a_week_or_a_reserve_says_so(tmp_path):
    ledger = make_books()
    root = tmp_path / "publish"
    earlier = daily_statement(ledger, time="2026-11-30T23:59:59Z", block=CLOSE_BLOCK, prices={"TAO": tao(), "USDC": usdc()}, through=2)
    Publisher(root).treasury(earlier)
    body = TestClient(create_app(PublishStore(root))).get("/v1/site/treasury").json()
    assert "week" not in body and "split" not in body and body["vault_series"] == []
    assert body["not_published"][:2] == ["vault_series (no locked reserve, or the published ledger does not reach back far enough)",
                                         "week (the week's budget is not set yet)"]
    assert [holding["asset"] for holding in body["holdings"]] == ["USDC", "TAO"] and body["liquid_usd"] == 3588.63


# ------------------------------------------------------------ the whole set ----


def test_an_empty_folder_gives_empty_shapes_and_no_estimate(tmp_path):
    client = TestClient(create_app(PublishStore(tmp_path)))
    assert client.get("/v1/site/citizens").status_code == 404  # no registry: the website falls back to its DEMO data and says so
    assert client.get("/v1/site/scores").json() == {"days": [], "latest": {}, "history": {}, "draft_days": [], "sources": [], "not_published": []}
    assert client.get("/v1/site/weights").json()["seats"] == []
    assert client.get("/v1/site/ballots").json()["weeks"] == []
    assert client.get("/v1/site/ledger").json() == {"currency": "USD", "entries": [], "checks": {}, "sources": [], "not_published": ["entries[].drand_round"]}
    treasury = client.get("/v1/site/treasury").json()
    assert treasury["holdings"] == [] and treasury["vault_series"] == [] and "liquid_usd" not in treasury
    assert treasury["not_published"][0] == "the daily statement"


def test_the_site_paths_are_the_same_on_both_servers_and_read_only(world):
    assert list(routes.SITE_PATHS) == SITE_PATHS
    before = {str(path): path.read_bytes() for path in sorted(world.root.rglob("*")) if path.is_file()}
    for path in SITE_PATHS + ["/v1/treasury", "/v1/ledger", "/v1/meta"]:
        status, body = routes.answer(world.store, path, {})  # the server without a framework (roa.cli.gazette)
        assert status == 200 and body == world.client.get(path).json(), path
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert world.client.request(method, path, json={"x": 1}).status_code == 405
    assert {str(path): path.read_bytes() for path in sorted(world.root.rglob("*")) if path.is_file()} == before


def test_a_file_changed_behind_the_manifest_stops_the_view_that_uses_it(world):
    path = world.root / "days/2026-12-02/gazette.json"
    path.write_bytes(path.read_bytes().replace(b"65535", b"65534"))
    for name in ("citizens", "scores", "weights"):
        assert world.client.get(f"/v1/site/{name}").status_code == 503, name
    assert world.client.get("/v1/site/ledger").status_code == 200 and world.client.get("/v1/site/treasury").status_code == 200
    ledger = world.root / "ledger/2026-12.json"
    ledger.write_bytes(ledger.read_bytes().replace(b"buyback-market", b"buyback-marked"))
    assert world.client.get("/v1/site/ledger").status_code == 503 and world.client.get("/v1/site/treasury").status_code == 503


def floats_in(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(floats_in(item) for item in value.values())
    if isinstance(value, list):
        return any(floats_in(item) for item in value)
    return False


def test_record_routes_never_carry_a_float_and_only_the_display_views_do(world):
    record_paths = [
        ("/v1/meta", {}), ("/v1/citizens", {}), ("/v1/days", {}), ("/v1/scores", {"day": "2026-12-02"}), ("/v1/weights", {}),
        ("/v1/votes", {}), ("/v1/ballots", {"vote_id": "2026-W48"}), ("/v1/ledger", {}), ("/v1/ledger", {"month": "2026-11"}), ("/v1/treasury", {}),
    ]
    for path, params in record_paths:
        response = world.client.get(path, params=params)
        assert response.status_code == 200 and not floats_in(response.json()), path
    assert floats_in(world.get("treasury")) and floats_in(world.get("scores"))  # drawn figures: JSON numbers, not hashed


def test_numbers_are_made_only_from_whole_numbers_and_plain_decimal_text():
    assert site.number("0.083333333") == 0.083333333 and site.number("1000") == 1000 and site.number(7) == 7 and site.number("-2.5") == -2.5
    for bad in (None, True, "1e5", "NaN", "Infinity", "", "1.", ".5", "0x10", 1.5, "9" * 40, [1]):
        assert site.number(bad) is None, bad
    assert site.dollars(258_863) == 2588.63 and site.dollars(0) == 0 and site.dollars("5") is None and site.dollars(True) is None