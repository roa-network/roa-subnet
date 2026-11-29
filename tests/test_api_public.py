"""The public API: everyone may read, nobody may write, private fields never leave."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roa.api import routes, views
from roa.api.public import SECURITY_HEADERS, app_from_env, create_app
from roa.api.publish import PublishError, Publisher
from roa.api.store import MAX_FILE_BYTES, BadPublication, NotPublished, PublishStore
from roa.common.canonical import hash_canonical
from roa.common.testing import throwaway_keypair
from roa.treasury.public import ledger_months
from test_treasury_public_books import make_books

DAY = "2026-11-12"


def make_gazette(day: str = DAY, outside: int = 20) -> dict:
    """A day's Gazette in the shape of DayResult.to_gazette(): 12 seats and a rank ladder."""
    keys = [throwaway_keypair().ss58_address for _ in range(12 + outside)]
    ranking = []
    for index in range(12):
        ranking.append(
            {"rank": index + 1, "hotkey": keys[index], "uid": index + 1, "q": "0.900000000", "v": "0.800000000", "eligible": True,
             "founder_run": index < 2, "seat": index + 1, "skipped_by_limit": False, "share": "0.083333333", "share_exact": "1/12",
             "units": 65_535 - index * 1000}
        )
    for index in range(outside):
        ranking.append(
            {"rank": 13 + index, "hotkey": keys[12 + index], "uid": 13 + index, "q": "0.100000000", "v": "0.050000000", "eligible": True,
             "founder_run": False, "seat": None, "skipped_by_limit": False, "share": None, "share_exact": None,
             "units": outside - index if outside - index <= 16 else 17}
        )
    vector = {"netuid": 7, "day": day, "version_key": 1, "uids": [row["uid"] for row in ranking], "units": [row["units"] for row in ranking]}
    return {
        "netuid": 7, "day": day, "owner_uid": 0, "seats": 12, "empty_seats": 0, "owner_share": "0.000000000", "owner_share_exact": "0",
        "owner_units": 0, "ranking": ranking, "removal_order": [row["hotkey"] for row in reversed(ranking[12:])][:16],
        "founder_run_unit_share": "0.150000000", "vector": vector, "vector_sha256": hash_canonical(vector),
    }


def make_vote(status: str) -> dict:
    """One vote in the shape of the core seat's Tally.to_dict(), plus vote_id and status."""
    voters = [throwaway_keypair().ss58_address for _ in range(3)]
    ballots = [
        {"hotkey": hotkey, "commit_block": 9_500_000 + index, "reveal_round": 28_000_000, "sealed_sha256": "ee" * 32, "head": f"{index + 1:064x}",
         "line": "ROA1|P17:Y|P18:N", "valid": True, "void_reason": None, "advisory": False, "choices": {"17": "Y", "18": "N"},
         "operator_id": "PRIVATE-OPERATOR"}
        for index, hotkey in enumerate(voters)
    ]
    results = [
        {"number": 17, "kind": "law", "yes": 3, "no": 0, "abstain": 0, "valid_ballots": 3, "roll_size": 3, "advisory_yes": 0, "advisory_no": 0,
         "advisory_abstain": 0, "threshold_met": True, "turnout_met": True, "outcome": "passed"},
        {"number": 18, "kind": "law", "yes": 0, "no": 3, "abstain": 0, "valid_ballots": 3, "roll_size": 3, "advisory_yes": 0, "advisory_no": 0,
         "advisory_abstain": 0, "threshold_met": False, "turnout_met": True, "outcome": "failed"},
    ]
    return {
        "vote_id": "2026-W46", "status": status, "record_sha256": "bb" * 32, "week_of": "2026-11-09", "netuid": 7, "reveal_round": 28_000_000,
        "ballots": ballots, "ballots_root": "aa" * 32, "results": results, "ballots_sent": 3, "ballots_not_opened": 0, "rerun": False,
        "tally_sha256": "cc" * 32, "anchor_block": 9_600_000,
        # Fix pass 3 (CG3-1): a counted vote is served only in its aggregate-only form.
        **({"aggregate_only": True} if status == "counted" else {}),
        # Fix pass 4 (CG4-1): the aggregate form always carries void_counts; without it a counted vote is refused.
        **({"void_counts": {}} if status == "counted" else {}),
    }


@pytest.fixture()
def world(tmp_path):
    root = tmp_path / "publish"
    publisher = Publisher(root)
    publisher.meta({"netuid": 7, "network": "local", "updated_utc": "2026-11-12T03:00:00Z", "scorer_version": "1.0.0", "parameters_sha256": "11" * 32,
                    "constitution_sha256": "22" * 32, "judge_schedule_sha256": "33" * 32, "source": "dry run", "internal_note": "PRIVATE-NOTE"})
    gazette = make_gazette()
    citizens = [
        {"citizen_number": row["rank"], "hotkey": row["hotkey"], "uid": row["uid"], "oath_block": 9_400_000 + row["rank"], "operator_pseudonym": f"op-{row['rank']:03d}",
         "founder_run": row["founder_run"], "has_vote": True, "suspended": False, "form_hashes": {"F-02": "44" * 32},
         "operator_id": "PRIVATE-OPERATOR", "email": "PRIVATE-EMAIL"}
        for row in gazette["ranking"]
    ]
    publisher.citizens(DAY, citizens)
    publisher.gazette(DAY, gazette, "final")
    publisher.gazette("2026-11-11", make_gazette("2026-11-11", outside=3), "final")
    scores = [{"hotkey": row["hotkey"], "v": row["v"], "c": "0.500000000", "d": "1.000000000", "s": "0.785000000", "factor": "1", "q": row["q"], "rest_day": False,
               "value_usd_cents_by_payer": {"PRIVATE-PAYER": 5}} for row in gazette["ranking"]]
    publisher.scores(DAY, scores)
    publisher.vote("2026-W46", make_vote("counted"))
    publisher.vote("2026-W47", dict(make_vote("open"), vote_id="2026-W47"))
    # The Treasury's own books (tests/test_treasury_public_books.py): two entries in
    # November 2026 and three in December, published month by month.
    for month, record in ledger_months(make_books()).items():
        publisher.ledger(month, record)
    client = TestClient(create_app(PublishStore(root)))
    return client, publisher, root, gazette


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


# -- reading ----------------------------------------------------------------


def test_health_and_meta(world):
    client, *_ = world
    assert client.get("/health").json() == {"status": "ok"}
    body = client.get("/v1/meta").json()
    assert body["kind"] == "meta" and body["data"]["netuid"] == 7 and body["data"]["days_published"] == 2
    assert body["source"]["file"] == "meta.json" and body["source"]["manifest_ok"] is True and re.fullmatch(r"[0-9a-f]{64}", body["source"]["sha256"])
    assert "internal_note" not in body["data"] and "PRIVATE" not in json.dumps(body)


def test_citizens_are_served_from_an_allow_list(world):
    client, _, root, gazette = world
    response = client.get("/v1/citizens")
    data = response.json()["data"]
    assert data["count"] == 32 and data["as_of"] == DAY
    assert set(data["citizens"][0]) == set(views.CITIZEN_FIELDS)
    assert data["fields_withheld"] == 64  # operator_id and email of 32 rows: counted, never shown
    assert "PRIVATE" not in response.text and "operator_id" not in response.text
    assert "PRIVATE-OPERATOR" in (root / "citizens.json").read_text()  # it really was in the file
    hotkey = gazette["ranking"][4]["hotkey"]
    one = client.get(f"/v1/citizens/{hotkey}").json()
    assert one["kind"] == "citizen" and one["data"]["citizen_number"] == 5 and "PRIVATE" not in json.dumps(one)
    assert client.get(f"/v1/citizens/{throwaway_keypair().ss58_address}").status_code == 404
    assert client.get("/v1/citizens/not-an-address").status_code == 404


def test_scores_default_to_the_latest_day_and_carry_a_legend(world):
    client, *_ = world
    body = client.get("/v1/scores").json()
    assert body["source"]["file"] == f"days/{DAY}/scores.json" and body["data"]["count"] == 32 and body["data"]["day"] == DAY
    assert set(body["data"]["scores"][0]) == set(views.SCORE_FIELDS) and "PRIVATE" not in json.dumps(body)
    assert "0.70" in body["data"]["legend"]["v"] and "US-dollar" in body["data"]["legend"]["v"]
    assert client.get("/v1/scores", params={"day": "2026-11-11"}).status_code == 404  # no scores file that day
    assert client.get("/v1/days").json()["data"] == {"count": 2, "latest": DAY, "days": ["2026-11-11", DAY]}


def test_weights_show_the_vector_and_every_check_passes(world):
    client, _, _, gazette = world
    body = client.get("/v1/weights").json()
    data = body["data"]
    assert data["vector"] == gazette["vector"] and data["vector_sha256"] == gazette["vector_sha256"] and data["status"] == "final"
    assert data["checks"] == {name: True for name in data["checks"]} and len(data["checks"]) == 8
    outside = [row for row in data["ranking"] if row["seat"] is None]
    assert [row["units"] for row in outside] == [17, 17, 17, 17] + list(range(16, 0, -1))
    assert outside[-1]["units"] == 1 and data["removal_order"][0] == outside[-1]["hotkey"]  # the lowest-ranked citizen goes first
    assert max(data["vector"]["units"]) == 65_535 and data["fields_withheld"] == 0
    small = client.get("/v1/weights", params={"day": "2026-11-11"}).json()["data"]
    assert [row["units"] for row in small["ranking"] if row["seat"] is None] == [3, 2, 1] and all(small["checks"].values())


@pytest.mark.parametrize(
    "tamper, failed",
    [
        (lambda g: g["vector"]["units"].__setitem__(0, 65_000), {"vector_hash_matches", "largest_entry_is_65535", "ranking_matches_vector"}),
        (lambda g: g["ranking"][-1].__setitem__("units", 5), {"ranking_matches_vector", "ladder_matches_rule", "lowest_ranked_has_smallest_entry"}),
        (lambda g: g.__setitem__("vector_sha256", "00" * 32), {"vector_hash_matches"}),
        (lambda g: g["vector"]["uids"].reverse(), {"vector_hash_matches", "uids_ascending_and_unique", "ranking_matches_vector"}),
        # A thirteenth "seat" with a ladder entry: too many seats, and a seat that is not above the ladder.
        (lambda g: g["ranking"][12].__setitem__("seat", 13), {"at_most_12_seats", "lowest_ranked_has_smallest_entry"}),
    ],
)
def test_a_vector_that_breaks_a_rule_is_shown_with_the_failed_check(tamper, failed):
    gazette = make_gazette()
    assert all(views.check_weights(gazette).values())
    broken = copy.deepcopy(gazette)
    tamper(broken)
    checks = views.check_weights(broken)
    assert {name for name, ok in checks.items() if ok is False} == failed


def test_checks_say_unknown_rather_than_guess():
    assert set(views.check_weights({}).values()) == {None}
    checks = views.check_weights({"vector": {"uids": [1, 2], "units": [1.5, 2]}})
    assert checks["units_between_1_and_65535"] is False and checks["vector_hash_matches"] is None


def test_ballots_are_sealed_until_the_count_and_only_the_aggregate_after(world):
    # an owner ruling (was ..._and_public_after): no ballot row is served after the count.
    client, _, root, _ = world
    sealed = client.get("/v1/ballots", params={"vote_id": "2026-W47"})
    data = sealed.json()["data"]
    assert data["ballots_are_public"] is False and data["results"] is None and data["count"] == 3
    assert set(data["ballots"][0]) == set(views.BALLOT_SEALED_FIELDS)
    for hidden in ("ROA1|", "P17", '"line"', '"choices"', '"outcome"', '"yes"'):
        assert hidden not in sealed.text, hidden
    on_disk = (root / "votes/2026-W47/vote.json").read_text()
    assert "P17" in on_disk and '"outcome"' in on_disk  # the choices and results were in the file, and stayed there
    counted = client.get("/v1/ballots", params={"vote_id": "2026-W46"})
    data = counted.json()["data"]
    assert data["ballots_are_public"] is False and data["counted"] is True and data["ballots"] == [] and data["count"] == 0
    assert [(r["number"], r["yes"], r["no"], r["outcome"]) for r in data["results"]] == [(17, 3, 0, "passed"), (18, 0, 3, "failed")]
    assert data["ballots_root"] == "aa" * 32 and data["reveal_round"] == 28_000_000 and data["fields_withheld"] == 6  # 3 operator ids + 3 ballot rows
    for hidden in ("ROA1|", '"line"', '"choices"', '"hotkey"'):
        assert hidden not in counted.text, hidden
    assert "PRIVATE" not in sealed.text and "PRIVATE" not in counted.text
    assert client.get("/v1/votes").json()["data"] == {"count": 2, "votes": ["2026-W46", "2026-W47"]}
    assert client.get("/v1/ballots").status_code == 422 and client.get("/v1/ballots", params={"vote_id": "2026-W99"}).status_code == 404


def test_the_core_seats_real_tally_is_served_as_its_aggregate_after_the_count(tmp_path):
    # an owner ruling (was ..._served_whole_after_the_count): the Clerk publishes Tally.public_dict().
    try:
        from roa.governance import sealed_vote as SV
        from roa.governance.tally import BallotRecord, ProposalResult, Tally
    except ImportError:
        pytest.skip("the core seat's governance package is not present")
    voter = throwaway_keypair().ss58_address
    try:
        ballot = BallotRecord(hotkey=voter, commit_block=100, reveal_round=28_000_000, sealed_sha256="ee" * 32, head="ab" * 32,
                              line="ROA1|P17:Y", valid=True, void_reason=None, advisory=False, choices={17: "Y"})
        result = ProposalResult(number=17, kind="law", yes=1, no=0, abstain=0, valid_ballots=1, roll_size=1, advisory_yes=0, advisory_no=0,
                                advisory_abstain=0, threshold_met=True, turnout_met=True, outcome="passed")
        tally = Tally(record_sha256="bb" * 32, week_of="2026-11-09", netuid=7, reveal_round=28_000_000, ballots=(ballot,), results=(result,),
                      ballots_sent=1, ballots_not_opened=0, rerun=False, ballot_format=SV.BALLOT_FORMAT)
        # CR3-FIX (2) (an owner ruling): this hand-built tally stands for one counted from the chain in the marked
        # format; publishing needs that stamp (only the chain path gives it in production).
        record = tally.public_dict()
        tally_sha256 = hash_canonical(record)
        private = tally.to_dict()
    except TypeError as exc:
        pytest.skip(f"the core seat's tally interface differs from the one read on 2026-11-12: {exc}")
    import dataclasses

    with pytest.raises(SV.OldBallotFormatError):  # an owner ruling: without the marked stamp it is never published
        dataclasses.replace(tally, ballot_format=None).public_dict()
    publisher = Publisher(tmp_path)
    publisher.vote("2026-W46", {"vote_id": "2026-W46", "status": "counted", "tally_sha256": tally_sha256, **record})
    publisher.vote("2026-W47", {"vote_id": "2026-W47", "status": "open", **private})
    client = TestClient(create_app(PublishStore(tmp_path)))
    counted = client.get("/v1/ballots", params={"vote_id": "2026-W46"}).json()["data"]
    assert counted["fields_withheld"] == 0  # every field the core seat publishes is on the allow-list
    assert counted["ballots"] == [] and counted["results"] == record["results"] and counted["ballots_void"] == 0
    assert counted["void_counts"] == {} and counted["audit_sha256"] == tally.sha256 and voter not in str(counted)
    assert counted["tally_sha256"] == tally_sha256 and counted["ballots_root"] == record["ballots_root"]
    # The tally as served hashes to the published tally hash: a reader can repeat the count's seal.
    assert counted["checks"] == {"record_hash_matches": None, "tally_hash_matches": True} and counted["record"] is None
    sealed = client.get("/v1/ballots", params={"vote_id": "2026-W47"})
    assert sealed.json()["data"]["ballots"] == [{"hotkey": voter, "commit_block": 100, "reveal_round": 28_000_000, "sealed_sha256": "ee" * 32, "head": "ab" * 32}]
    assert "ROA1|" not in sealed.text and sealed.json()["data"]["results"] is None


def test_ledger_is_in_us_cents_paged_and_without_personal_data(world):
    client, *_ = world
    body = client.get("/v1/ledger").json()
    data = body["data"]
    assert body["source"]["file"] == "ledger/2026-12.json" and data["currency"] == "USD" and data["month"] == "2026-12"
    assert data["total_entries"] == 3 and len(data["entries"]) == 3 and data["months"] == ["2026-11", "2026-12"]
    assert set(data["entries"][0]) == set(views.LEDGER_ENTRY_FIELDS) and isinstance(data["entries"][0]["usd_cents"], int)
    assert data["fields_withheld"] == 0 and "PRIVATE" not in json.dumps(body) and "signer_name" not in json.dumps(body)
    assert data["checks"] == {name: True for name in data["checks"]} and len(data["checks"]) == 9
    page = client.get("/v1/ledger", params={"month": "2026-12", "offset": 1, "limit": 5}).json()["data"]
    assert [entry["number"] for entry in page["entries"]] == [4, 5] and page["offset"] == 1 and page["total_entries"] == 3
    assert client.get("/v1/ledger", params={"month": "2026-11"}).json()["data"]["total_entries"] == 2
    assert client.get("/v1/ledger", params={"month": "2026-09"}).status_code == 404
    assert client.get("/v1/ledger", params={"limit": 501}).status_code == 422 and client.get("/v1/ledger", params={"offset": -1}).status_code == 422


# -- read-only --------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/v1/citizens", "/v1/weights", "/v1/ledger", "/v1/ballots?vote_id=2026-W46", "/health", "/anything/else"])
def test_nothing_can_be_written_through_the_api(world, method, path):
    client, _, root, _ = world
    before = snapshot(root)
    response = client.request(method, path, json={"units": [65535]})
    assert response.status_code == 405 and response.headers["allow"] == "GET, HEAD, OPTIONS"
    assert response.json() == {"detail": "this service is read-only"}
    assert snapshot(root) == before


def test_headers_mark_the_content_as_plain_public_data(world):
    client, *_ = world
    for response in (client.get("/v1/citizens"), client.get("/v1/scores", params={"day": "1999-01-01"}), client.post("/v1/citizens"), client.options("/v1/weights")):
        for name, value in SECURITY_HEADERS.items():
            assert response.headers[name] == value
    assert client.options("/v1/weights").status_code == 204


def test_api_description_lists_read_routes_only(world):
    client, *_ = world
    spec = client.get("/openapi.json").json()
    # /v1/anchors and /v1/evidence were added at integration (R97): the day's frozen
    # evidence file and the list of anchors on the chain. So were /v1/treasury (the
    # Treasury's daily statement) and the six display views the website reads.
    assert sorted(spec["paths"]) == sorted([
        "/health",
        "/v1/anchors",
        "/v1/ballots",
        "/v1/citizens",
        "/v1/citizens/{hotkey}",
        "/v1/days",
        "/v1/evidence",
        "/v1/ledger",
        "/v1/meta",
        "/v1/scores",
        "/v1/treasury",
        "/v1/votes",
        "/v1/weights",
        "/v1/site/ballots",
        "/v1/site/citizens",
        "/v1/site/ledger",
        "/v1/site/scores",
        "/v1/site/treasury",
        "/v1/site/weights",
    ])
    # The framework's routes and the routes of the server without a framework are one list.
    assert sorted(spec["paths"]) == list(routes.ROUTE_PATHS)
    assert all(set(operations) == {"get"} for operations in spec["paths"].values())
    assert client.get("/docs").status_code == 404 and client.get("/redoc").status_code == 404


def test_api_package_has_no_code_that_signs_or_sends():
    root = Path(views.__file__).resolve().parent
    banned = re.compile(r"\.sign\(|Keypair|Wallet\(|\.execute\(|submit_call\(|set_weights|Subtensor\(|sign_request|Keyfile")
    for name in ("store.py", "views.py", "routes.py", "site.py", "public.py", "__main__.py"):
        assert not banned.search((root / name).read_text(encoding="utf-8")), name


# -- hostile or broken input ------------------------------------------------


@pytest.mark.parametrize(
    "path, params",
    [
        ("/v1/scores", {"day": "../../etc"}),
        ("/v1/scores", {"day": "2026-13-01"}),
        ("/v1/scores", {"day": "2026-11-1"}),
        ("/v1/weights", {"day": "2026-11-12/../2026-11-11"}),
        ("/v1/ballots", {"vote_id": "../citizens"}),
        ("/v1/ballots", {"vote_id": ".."}),
        ("/v1/ballots", {"vote_id": "a/b"}),
        ("/v1/ledger", {"month": "../meta"}),
        ("/v1/ledger", {"month": "2026-00"}),
    ],
)
def test_names_from_a_request_cannot_leave_the_folder(world, path, params):
    client, *_ = world
    assert client.get(path, params=params).status_code in (404, 422)


def test_a_link_out_of_the_folder_is_not_followed(world, tmp_path):
    client, _, root, _ = world
    secret = tmp_path / "outside" / "2026-11-10"
    secret.mkdir(parents=True)
    (secret / "gazette.json").write_text('{"day": "2026-11-10", "private": "PRIVATE-FILE"}')
    os.symlink(secret, root / "days" / "2026-11-10")
    assert "2026-11-10" not in client.get("/v1/days").json()["data"]["days"]
    response = client.get("/v1/weights", params={"day": "2026-11-10"})
    assert response.status_code == 404 and "PRIVATE" not in response.text


def test_a_file_changed_behind_the_manifest_is_not_served(world):
    client, _, root, _ = world
    path = root / "days" / DAY / "gazette.json"
    data = json.loads(path.read_text())
    data["vector"]["units"][0] = 1
    path.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
    response = client.get("/v1/weights")
    assert response.status_code == 503 and "vector" not in response.text
    assert client.get("/v1/scores").status_code == 200  # other records are unaffected


@pytest.mark.parametrize("content", [b'{"day": "2026-11-12", "scores": [{"q": 0.5}]}', b"{not json", b'{"scores": NaN}'])
def test_a_broken_file_is_refused_not_guessed(tmp_path, content):
    root = tmp_path / "publish"
    (root / "days" / DAY).mkdir(parents=True)
    (root / "days" / DAY / "scores.json").write_bytes(content)
    client = TestClient(create_app(PublishStore(root)))
    assert client.get("/v1/scores").status_code == 503


def test_an_oversize_file_is_refused(tmp_path):
    root = tmp_path / "publish"
    root.mkdir()
    (root / "citizens.json").write_bytes(b'{"citizens": [], "pad": "' + b"x" * MAX_FILE_BYTES + b'"}')
    with pytest.raises(BadPublication, match="larger than"):
        PublishStore(root).citizens()


def test_an_empty_folder_answers_not_published(tmp_path):
    client = TestClient(create_app(PublishStore(tmp_path)))
    for path in ("/v1/meta", "/v1/citizens", "/v1/scores", "/v1/weights", "/v1/ledger", "/v1/treasury"):
        assert client.get(path).status_code == 404, path
    assert client.get("/v1/days").json()["data"] == {"count": 0, "latest": None, "days": []}
    with pytest.raises(NotPublished):
        PublishStore(tmp_path).latest_day()


def test_files_without_a_manifest_are_served_and_say_so(tmp_path):
    root = tmp_path / "publish"
    root.mkdir()
    (root / "citizens.json").write_text('{"as_of": "2026-11-12", "citizens": []}')
    body = TestClient(create_app(PublishStore(root))).get("/v1/citizens").json()
    assert body["source"]["manifest_ok"] is None and body["data"]["count"] == 0


def test_app_from_env_needs_the_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("ROA_PUBLISH_DIR", raising=False)
    with pytest.raises(RuntimeError, match="ROA_PUBLISH_DIR"):
        app_from_env()
    monkeypatch.setenv("ROA_PUBLISH_DIR", str(tmp_path))
    assert TestClient(app_from_env()).get("/health").status_code == 200


# -- the publishing side ----------------------------------------------------


def test_a_final_gazette_cannot_be_replaced(tmp_path):
    publisher = Publisher(tmp_path)
    draft = make_gazette()
    publisher.gazette(DAY, draft, "draft")
    final = make_gazette()
    first = publisher.gazette(DAY, final, "final")  # a draft may be replaced by the final
    assert publisher.gazette(DAY, final, "final") == first  # the same record again is harmless
    with pytest.raises(PublishError, match="cannot be replaced"):
        publisher.gazette(DAY, make_gazette(), "final")
    with pytest.raises(PublishError, match="cannot be replaced"):
        publisher.gazette(DAY, final, "draft")
    with pytest.raises(PublishError, match="another day"):
        publisher.gazette("2026-11-13", final, "final")
    with pytest.raises(PublishError, match="draft or final"):
        publisher.gazette(DAY, final, "provisional")


def test_published_files_are_canonical_listed_in_the_manifest_and_whole(tmp_path):
    publisher = Publisher(tmp_path)
    digest = publisher.citizens(DAY, [{"hotkey": "x", "uid": 1}])
    raw = (tmp_path / "citizens.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest and raw == b'{"as_of":"2026-11-12","citizens":[{"hotkey":"x","uid":1}],"schema":"roa.citizens/1"}'
    manifest = json.loads((tmp_path / "MANIFEST.json").read_text())
    assert manifest == {"schema": "roa.manifest/1", "files": {"citizens.json": digest}}
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".tmp-")] == []
    with pytest.raises(PublishError, match="float"):
        publisher.scores(DAY, [{"hotkey": "x", "q": 0.5}])
    with pytest.raises(PublishError, match="US dollars only"):
        publisher.ledger("2026-11", {"currency": "EUR", "entries": []})
    with pytest.raises(PublishError, match="unexpected form"):
        publisher.vote("../x", {"vote_id": "../x", "status": "open"})
    with pytest.raises(PublishError, match="open or counted"):
        publisher.vote("V1", {"vote_id": "V1", "status": "secret"})
    assert [p.name for p in tmp_path.rglob(".tmp-*")] == []


# -- together with the core seat's validator code ---------------------------


def test_the_core_seats_real_gazette_passes_every_public_check(tmp_path):
    try:
        from roa.validator.ranking import CitizenStanding, build_day
        from roa.validator.scoring import CitizenDay, score_day
    except ImportError:
        pytest.skip("the core seat's validator package is not present")
    try:
        keys = [throwaway_keypair().ss58_address for _ in range(30)]
        standings = [CitizenStanding(hotkey=key, uid=index + 1, citizen_number=index + 1, oath_block=1000 + index) for index, key in enumerate(keys)]
        inputs = [CitizenDay(hotkey=key, value_usd_cents=100 * (index + 1), commons_points=index, duties_due=1, duties_met=1) for index, key in enumerate(keys)]
        result = build_day(netuid=7, day=DAY, standings=standings, scores=score_day(inputs), owner_uid=0, version_key=1)
        gazette = result.to_gazette()
        score_rows = [score.to_dict() for score in score_day(inputs).values()]
    except TypeError as exc:
        pytest.skip(f"the core seat's validator interface differs from the one read on 2026-11-12: {exc}")
    publisher = Publisher(tmp_path)
    publisher.gazette(DAY, gazette, "final")
    publisher.scores(DAY, score_rows)
    client = TestClient(create_app(PublishStore(tmp_path)))
    data = client.get("/v1/weights").json()["data"]
    assert data["checks"] == {name: True for name in data["checks"]}, data["checks"]
    assert data["fields_withheld"] == 0 and len(data["ranking"]) == 30
    outside = [row for row in data["ranking"] if row["seat"] is None]
    assert len(outside) == 18 and outside[-1]["units"] == 1 and outside[0]["units"] == 17
    scores = client.get("/v1/scores").json()["data"]
    assert scores["count"] == 30 and scores["fields_withheld"] == 0 and set(scores["scores"][0]) == set(views.SCORE_FIELDS)
