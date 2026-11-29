"""/v1/treasury: the Treasury's daily statement, the checks a reader can repeat, and what never leaves."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roa.api import views
from roa.api.public import create_app
from roa.api.publish import PublishError, Publisher
from roa.api.store import PublishStore
from roa.common import schemas
from roa.common.canonical import canonical_json
from roa.treasury.ledger import GENESIS_HASH, Ledger
from roa.treasury.public import daily_statement, ledger_months
from test_treasury_public_books import CLOSE, CLOSE_BLOCK, close_alpha, close_prices, make_books, week_budget

CHECKS = (
    "holdings_add_up_to_liquid",
    "holdings_add_up_to_locked",
    "usd_texts_match_cents",
    "single_payment_limit_follows_rule",
    "week_budget_recomputes",
    "income_adds_up",
    "ledger_head_is_published",
)


def make_statement(ledger: Ledger | None = None, **changes) -> dict:
    fields = dict(time=CLOSE, block=CLOSE_BLOCK, prices=close_prices(), alpha=close_alpha(), week=week_budget(),
                  income_period=("2026-11-24T00:00:00Z", "2026-11-30T23:59:59Z"))
    fields.update(changes)
    return daily_statement(ledger or make_books(), **fields)


def publish(root: Path, with_ledger: bool = True, statement: dict | None = None) -> TestClient:
    ledger = make_books()
    publisher = Publisher(root)
    if with_ledger:
        for month, record in ledger_months(ledger).items():
            publisher.ledger(month, record)
    publisher.treasury(statement or make_statement(ledger))
    return TestClient(create_app(PublishStore(root)))


def rewrite(root: Path, change) -> None:
    """Change the published statement behind the publisher's back, and drop the manifest that would catch it."""
    path = root / "treasury.json"
    data = json.loads(path.read_text())
    change(data)
    path.write_bytes(canonical_json(data))
    (root / "MANIFEST.json").unlink(missing_ok=True)


def floats_in(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(floats_in(item) for item in value.values())
    if isinstance(value, list):
        return any(floats_in(item) for item in value)
    return False


def test_the_statement_is_served_whole_and_every_check_passes(tmp_path):
    client = publish(tmp_path)
    body = client.get("/v1/treasury").json()
    data = body["data"]
    assert body["kind"] == "treasury" and body["source"]["file"] == "treasury.json" and body["source"]["manifest_ok"] is True
    assert data["currency"] == "USD" and data["time"] == CLOSE and data["day"] == "2026-12-03" and data["block"] == CLOSE_BLOCK
    assert data["checks"] == {name: True for name in CHECKS} and data["fields_withheld"] == 0
    assert data["liquid_treasury_cents"] == 439_628 and data["liquid_treasury_usd"] == "4396.28"
    assert data["locked_alpha_cents"] == 129_431 and data["single_payment_limit_cents"] == 25_000
    assert [(row["asset"], row["units"], row["value_cents"], row["locked"]) for row in data["holdings"]] == [
        ("ALPHA", "500", 122_183, False), ("ALPHA", "500", 129_431, True), ("USDC", "1000", 100_000, False), ("TAO", "10.5", 217_445, False),
    ]
    assert data["holdings"][1]["label"] == "locked, cannot be spent" and data["holdings"][1]["basis"] == "mark value"
    assert data["holdings"][0]["valuation"]["exit_value_cents"] == 122_183 and set(data["holdings"][0]) == set(views.HOLDING_FIELDS)
    schemas.WeeklyBudgetModel.model_validate(data["week"])
    assert data["week"]["welfare_cents"] == 4_000 and data["week"]["buyback_cents"] == 4_000
    assert data["income"]["total_cents"] == 358_863 and data["ledger"]["entries"] == 5
    assert data["prices"]["TAO"]["price_usd"] == "207.090000" and len(data["prices"]["TAO"]["readings"]) == 3
    assert not floats_in(body)  # whole cents and decimal text only
    assert "PRIVATE" not in json.dumps(body)


def test_the_statement_names_a_ledger_entry_that_a_reader_can_find(tmp_path):
    ledger = make_books()
    client = publish(tmp_path / "a")
    head = client.get("/v1/treasury").json()["data"]["ledger"]
    december = client.get("/v1/ledger", params={"month": "2026-12"}).json()["data"]
    assert head == {"entries": 5, "head_hash": december["entries"][-1]["hash"]} and december["entries"][-1]["number"] == 5
    # No ledger published (yet): unknown, not guessed.
    alone = publish(tmp_path / "b", with_ledger=False).get("/v1/treasury").json()["data"]
    assert alone["checks"]["ledger_head_is_published"] is None
    assert all(alone["checks"][name] is True for name in CHECKS[:-1])
    # A statement made at entry 2 points into November.
    earlier = make_statement(ledger, time="2026-11-30T23:59:59Z", through=2, alpha=None, week=None, income_period=None)
    data = publish(tmp_path / "c", statement=earlier).get("/v1/treasury").json()["data"]
    assert data["ledger"]["entries"] == 2 and data["checks"]["ledger_head_is_published"] is True
    assert data["week"] is None and data["income"] is None and data["checks"]["week_budget_recomputes"] is None
    # A statement whose newest hash is not the published ledger's: the check fails.
    other = make_statement(ledger)
    other["ledger"]["head_hash"] = "ab" * 32
    assert publish(tmp_path / "d", statement=other).get("/v1/treasury").json()["data"]["checks"]["ledger_head_is_published"] is False
    # Before any entry: the ledger's first hash.
    empty = daily_statement(Ledger(), time=CLOSE, block=CLOSE_BLOCK, prices={})
    assert empty["ledger"] == {"entries": 0, "head_hash": GENESIS_HASH}
    data = publish(tmp_path / "e", with_ledger=False, statement=empty).get("/v1/treasury").json()["data"]
    assert data["checks"]["ledger_head_is_published"] is True and data["holdings"] == [] and data["liquid_treasury_cents"] == 0


def test_private_fields_that_reach_the_folder_are_dropped_and_counted(tmp_path):
    client = publish(tmp_path)

    def leak(data):
        data["bank_account"] = "PRIVATE-IBAN"
        data["holdings"][0]["custodian"] = "PRIVATE-CUSTODIAN"
        data["holdings"][0]["valuation"]["quote_id"] = "PRIVATE-QUOTE"
        data["week"]["approved_by"] = "PRIVATE-NAME"
        data["prices"]["TAO"]["readings"][0]["api_key"] = "PRIVATE-KEY"
        data["ledger"]["private_note"] = "PRIVATE-NOTE"
        data["income"]["payer"] = "PRIVATE-PAYER"

    rewrite(tmp_path, leak)
    response = client.get("/v1/treasury")
    data = response.json()["data"]
    assert "PRIVATE" not in response.text and data["fields_withheld"] == 7
    assert all(data["checks"][name] is True for name in CHECKS)
    assert "PRIVATE-IBAN" in (tmp_path / "treasury.json").read_text()  # it really was in the file


@pytest.mark.parametrize(
    "change, failed",
    [
        # USD 500,000 liquid would allow a single payment of USD 2,500, not the floor of USD 250.
        (lambda data: data.__setitem__("liquid_treasury_cents", 50_000_000), {"holdings_add_up_to_liquid", "usd_texts_match_cents", "single_payment_limit_follows_rule"}),
        # USD 5,000 liquid: the totals are wrong, but the floor of USD 250 still holds.
        (lambda data: data.__setitem__("liquid_treasury_cents", 500_000), {"holdings_add_up_to_liquid", "usd_texts_match_cents"}),
        (lambda data: data["holdings"][1].__setitem__("value_cents", 1), {"holdings_add_up_to_locked", "usd_texts_match_cents"}),
        (lambda data: data["holdings"][3].__setitem__("value_usd", "9999.99"), {"usd_texts_match_cents"}),
        (lambda data: data.__setitem__("single_payment_limit_cents", 1_000_000), {"single_payment_limit_follows_rule"}),
        (lambda data: data["week"].__setitem__("buyback_cents", 4_001), {"week_budget_recomputes"}),
        (lambda data: data["week"].__setitem__("alpha_set_aside_cents", 900_000), {"week_budget_recomputes"}),  # above the 2% limit
        (lambda data: data["income"].__setitem__("total_cents", 1), {"income_adds_up"}),
        (lambda data: data["ledger"].__setitem__("entries", 4), {"ledger_head_is_published"}),
        (lambda data: data["holdings"][0].__setitem__("locked", "no"), {"holdings_add_up_to_liquid", "holdings_add_up_to_locked", "usd_texts_match_cents"}),
    ],
)
def test_a_statement_that_was_changed_is_served_with_the_failed_check(tmp_path, change, failed):
    client = publish(tmp_path)
    rewrite(tmp_path, change)
    checks = client.get("/v1/treasury").json()["data"]["checks"]
    assert {name for name, passed in checks.items() if passed is False} == failed


def test_the_publisher_refuses_what_is_not_a_public_statement(tmp_path):
    publisher = Publisher(tmp_path)
    good = make_statement()
    with pytest.raises(PublishError, match="not public"):
        publisher.treasury(dict(good, bank_account="x"))
    # Nothing about a buyback that has not happened: an unsigned instruction is not a public record.
    with pytest.raises(PublishError, match="not public"):
        publisher.treasury(dict(good, instruction={"drawn_minute": 137, "buyback_wallet": "5..."}))
    nested = copy.deepcopy(good)
    nested["holdings"][0]["custodian"] = "x"
    with pytest.raises(PublishError, match="not public"):
        publisher.treasury(nested)
    missing = dict(good)
    del missing["ledger"]
    with pytest.raises(PublishError, match="no 'ledger'"):
        publisher.treasury(missing)
    wrong = dict(good, liquid_treasury_cents=1)
    with pytest.raises(PublishError, match="holdings_add_up_to_liquid"):
        publisher.treasury(wrong)
    week = copy.deepcopy(good)
    week["week"]["welfare_cents"] += 1
    with pytest.raises(PublishError, match="week_budget_recomputes"):
        publisher.treasury(week)
    with pytest.raises(PublishError, match="US dollars only"):
        publisher.treasury(dict(good, currency="EUR"))
    with pytest.raises(PublishError, match="float"):
        publisher.treasury(dict(good, block=7.5))
    assert not (tmp_path / "treasury.json").exists()  # nothing was written
    publisher.treasury(good)
    assert json.loads((tmp_path / "treasury.json").read_text())["schema"] == "roa.treasury/1"


def test_the_route_is_read_only_and_says_when_nothing_is_published(tmp_path):
    empty = TestClient(create_app(PublishStore(tmp_path / "empty")))
    assert empty.get("/v1/treasury").status_code == 404 and empty.get("/v1/treasury").json() == {"detail": "not published"}
    client = publish(tmp_path / "full")
    before = (tmp_path / "full" / "treasury.json").read_bytes()
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = client.request(method, "/v1/treasury", json={"liquid_treasury_cents": 0})
        assert response.status_code == 405 and response.json() == {"detail": "this service is read-only"}
    assert (tmp_path / "full" / "treasury.json").read_bytes() == before
    # A statement changed behind the manifest is not served at all.
    (tmp_path / "full" / "treasury.json").write_bytes(before.replace(b"439628", b"999999"))
    assert client.get("/v1/treasury").status_code == 503


def test_the_checks_say_unknown_rather_than_guess():
    assert set(views.check_treasury({}).values()) == {None}
    view = views.treasury_view(None)
    assert view["holdings"] == [] and view["week"] is None and view["prices"] == {} and view["fields_withheld"] == 0
    garbage = views.treasury_view({"holdings": [7, {"value_cents": "x"}], "week": "soon", "prices": {"TAO": 5}, "ledger": []})
    assert garbage["checks"]["holdings_add_up_to_liquid"] is False and garbage["week"] is None and garbage["prices"] == {}
