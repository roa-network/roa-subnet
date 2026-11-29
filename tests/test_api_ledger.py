"""/v1/ledger: the Treasury's real public entries, the checks a reader can repeat, and what never leaves."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roa.api import site, views
from roa.api.public import create_app
from roa.api.publish import PublishError, Publisher
from roa.api.store import PublishStore
from roa.common import schemas
from roa.common.canonical import canonical_json, hash_canonical
from roa.treasury import prices
from roa.treasury.ledger import GENESIS_HASH, Ledger, record_income, record_swap, record_transfer
from roa.treasury.public import daily_statement, ledger_month, ledger_months
from test_treasury_public_books import BLOCK, CLOSE, CLOSE_BLOCK, COMMON, close_alpha, close_prices, make_books, tao, week_budget

ALL_TRUE = {
    "entries_are_of_this_month": True,
    "numbers_run_without_gaps": True,
    "every_entry_hash_matches": True,
    "hash_chain_holds": True,
    "closing_hash_matches": True,
    "every_entry_balances": True,
    "usd_matches_postings": True,
    "accounts_are_listed": True,
    "opens_on_the_month_before": True,
}


def publish(root: Path, ledger: Ledger) -> TestClient:
    publisher = Publisher(root)
    for month, record in ledger_months(ledger).items():
        publisher.ledger(month, record)
    return TestClient(create_app(PublishStore(root)))


def rewrite(root: Path, month: str, change) -> None:
    """Change a published month behind the publisher's back, and drop the manifest that would catch it."""
    path = root / "ledger" / f"{month}.json"
    data = json.loads(path.read_text())
    change(data)
    path.write_bytes(canonical_json(data))
    (root / "MANIFEST.json").unlink(missing_ok=True)


def month_of(client: TestClient, month: str, **params) -> dict:
    response = client.get("/v1/ledger", params={"month": month, **params})
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ------------------------------------------- the lists follow the Treasury's code ----


def test_the_allow_lists_are_the_fields_the_treasury_writes():
    ledger = make_books()
    entry = ledger.entries[0]
    public = entry.public_dict()
    assert set(views.LEDGER_HASHED_FIELDS) == set(public) and len(public) == 19
    assert set(views.LEDGER_ENTRY_FIELDS) == set(public) | {"hash"}
    assert set(views.LEDGER_ENTRY_FIELDS) == set(schemas.LedgerEntryPublicModel.model_fields)  # the core seat's model
    assert set(entry.to_dict()) - set(views.LEDGER_ENTRY_FIELDS) == {"private_note", "signer_name"}  # the Entity's copy only
    assert set(views.LEDGER_POSTING_FIELDS) == set(public["postings"][0])
    assert set(views.PRICE_FIELDS) == set(public["price"]) and set(views.PRICE_READING_FIELDS) == set(public["price"]["readings"][0])
    assert views.LEDGER_GENESIS_HASH == GENESIS_HASH
    assert set(views.LEDGER_FIELDS) == set(ledger_month(ledger, "2026-11")) - {"entries"} | {"month", "currency", "head_hash"}
    statement = daily_statement(ledger, time=CLOSE, block=CLOSE_BLOCK, prices=close_prices(), alpha=close_alpha(), week=week_budget())
    assert set(views.TREASURY_FIELDS) == set(statement) | {"currency"}
    assert set(views.HOLDING_FIELDS) == set(statement["holdings"][0])
    assert set(views.VALUATION_FIELDS) == set(statement["holdings"][0]["valuation"])
    assert set(views.WEEK_FIELDS) == set(statement["week"]) == set(schemas.WeeklyBudgetModel.model_fields)
    assert set(views.STATEMENT_LEDGER_FIELDS) == set(statement["ledger"])
    assert site.ALPHA == prices.ASSET_ALPHA


def test_the_vote_lists_are_the_fields_the_governance_code_writes():
    assert set(views.RECORD_FIELDS) | set(views.RECORD_OPTIONAL_FIELDS) == set(schemas.MondayRecordModel.model_fields)
    assert set(views.TALLY_FIELDS) == set(schemas.TallyModel.model_fields)


# ------------------------------------------------------------- what is served ----


def test_a_reader_can_repeat_every_check_on_the_served_month(tmp_path):
    ledger = make_books()
    client = publish(tmp_path, ledger)
    november, december = month_of(client, "2026-11"), month_of(client, "2026-12")
    assert november["checks"] == ALL_TRUE and december["checks"] == ALL_TRUE
    assert (november["first_number"], november["last_number"], december["first_number"], december["last_number"]) == (1, 2, 3, 5)
    assert november["opening_hash"] == GENESIS_HASH and december["opening_hash"] == november["closing_hash"]
    assert december["closing_hash"] == ledger.head_hash() and november["fields_withheld"] == 0 == december["fields_withheld"]
    previous = GENESIS_HASH
    for entry in november["entries"] + december["entries"]:
        schemas.LedgerEntryPublicModel.model_validate(entry)
        assert entry["previous_hash"] == previous
        assert hash_canonical({name: entry[name] for name in views.LEDGER_HASHED_FIELDS}) == entry["hash"]
        assert sum(posting["cents"] for posting in entry["postings"]) == 0
        previous = entry["hash"]
    first = november["entries"][0]
    assert first["usd_cents"] == 258_863 and first["usd"] == "2588.63" and first["amount"] == "12.5" and first["asset"] == "TAO"
    assert first["price"]["rule"] == "chain oracle" and first["price"]["price_usd"] == "207.090000" and len(first["price"]["readings"]) == 3
    assert first["category"] == "revenue" and first["signer_role"] == "Treasury, two of three" and first["wallet_role"] == "Treasury"
    assert november["accounts"]["income:revenue"] == "income" and "unit" in november


def test_no_private_note_and_no_name_is_served(tmp_path):
    client = publish(tmp_path, make_books())
    for month in ("2026-11", "2026-12"):
        text = client.get("/v1/ledger", params={"month": month}).text
        assert "PRIVATE" not in text and "private_note" not in text and "signer_name" not in text


def test_the_entitys_own_copy_is_refused_at_the_door(tmp_path):
    ledger = make_books()
    publisher = Publisher(tmp_path)
    own_copy = dict(ledger_month(ledger, "2026-11"), entries=ledger.to_dict()["entries"][:2])  # with private notes and names
    with pytest.raises(PublishError, match="not a public ledger entry"):
        publisher.ledger("2026-11", own_copy)
    assert not (tmp_path / "ledger").exists()  # nothing was written


def test_private_fields_that_reach_the_folder_anyway_are_dropped_and_counted(tmp_path):
    client = publish(tmp_path, make_books())

    def leak(data):
        for entry in data["entries"]:
            entry["private_note"] = "PRIVATE-NOTE invoice 4471"
            entry["signer_name"] = "PRIVATE-NAME"
            entry["postings"][0]["counterparty"] = "PRIVATE-PARTY"
            entry["price"]["readings"][0]["api_key"] = "PRIVATE-KEY"
        data["bank_reference"] = "PRIVATE-BANK"

    rewrite(tmp_path, "2026-11", leak)
    response = client.get("/v1/ledger", params={"month": "2026-11"})
    data = response.json()["data"]
    assert "PRIVATE" not in response.text and "counterparty" not in response.text and "api_key" not in response.text
    assert data["fields_withheld"] == 2 * 4 + 1  # counted, never shown
    assert data["checks"] == ALL_TRUE  # the hash covers the public fields only, so it still matches
    assert "PRIVATE-BANK" in (tmp_path / "ledger/2026-11.json").read_text()  # it really was in the file


@pytest.mark.parametrize(
    "change, failed",
    [
        (lambda data: data["entries"][0].__setitem__("note", "changed afterwards"), {"every_entry_hash_matches"}),
        (lambda data: data["entries"][1].__setitem__("previous_hash", "ab" * 32), {"every_entry_hash_matches", "hash_chain_holds"}),
        (lambda data: data["entries"][0]["postings"][0].__setitem__("cents", 1), {"every_entry_hash_matches", "every_entry_balances", "usd_matches_postings"}),
        (lambda data: data["entries"][0].__setitem__("usd", "9999.99"), {"every_entry_hash_matches", "usd_matches_postings"}),
        (lambda data: data["entries"].pop(1), {"numbers_run_without_gaps", "hash_chain_holds"}),  # entry 4 taken out
        (lambda data: data["entries"].pop(), {"closing_hash_matches"}),  # the newest entry taken out
        (lambda data: data["entries"].pop(0), {"hash_chain_holds", "opens_on_the_month_before"}),  # the first entry taken out
        (lambda data: data.__setitem__("closing_hash", "cd" * 32), {"closing_hash_matches"}),
        (lambda data: data.__setitem__("opening_hash", "cd" * 32), {"hash_chain_holds", "opens_on_the_month_before"}),
        (lambda data: data["accounts"].pop("income:tithe"), {"accounts_are_listed"}),
        (lambda data: data["entries"][2].__setitem__("time", "2027-01-01T00:00:00Z"), {"entries_are_of_this_month", "every_entry_hash_matches"}),
    ],
)
def test_a_month_that_was_changed_is_served_with_the_failed_check(tmp_path, change, failed):
    client = publish(tmp_path, make_books())
    rewrite(tmp_path, "2026-12", change)
    checks = month_of(client, "2026-12")["checks"]
    assert {name for name, passed in checks.items() if passed is False} == failed


def test_the_publisher_refuses_a_month_a_reader_would_fail(tmp_path):
    ledger = make_books()
    publisher = Publisher(tmp_path)
    good = ledger_month(ledger, "2026-12")
    changed = copy.deepcopy(good)
    changed["entries"][0]["note"] = "changed afterwards"
    with pytest.raises(PublishError, match="every_entry_hash_matches"):
        publisher.ledger("2026-12", changed)
    with pytest.raises(PublishError, match="entries_are_of_this_month"):
        publisher.ledger("2026-11", good)  # December's entries under November's name
    with pytest.raises(PublishError, match="another month"):
        publisher.ledger("2026-12", dict(good, month="2026-11"))
    with pytest.raises(PublishError, match="not public: bank_reference"):
        publisher.ledger("2026-12", dict(good, bank_reference="x"))
    with pytest.raises(PublishError, match="its entries and its accounts"):
        publisher.ledger("2026-12", {"entries": good["entries"]})
    with pytest.raises(PublishError, match="closing_hash_matches"):
        publisher.ledger("2026-12", dict(good, closing_hash="cd" * 32))
    with pytest.raises(PublishError, match="US dollars only"):
        publisher.ledger("2026-12", dict(good, currency="EUR"))
    with pytest.raises(PublishError, match="unexpected form"):
        publisher.ledger("2026-13", good)
    assert not (tmp_path / "ledger").exists()
    publisher.ledger("2026-12", good)  # and the month as the Treasury made it goes through
    assert json.loads((tmp_path / "ledger/2026-12.json").read_text())["schema"] == "roa.ledger/1"


def test_the_whole_public_copy_goes_through_only_when_it_is_one_month(tmp_path):
    two_months = make_books().public_copy()  # {"accounts", "entries", "head_hash"}: November and December together
    with pytest.raises(PublishError, match="ledger_month"):
        Publisher(tmp_path).ledger("2026-11", two_months)
    one_month = Ledger()
    record_income(one_month, time="2026-12-01T10:00:00Z", asset_account="assets:treasury:tao", income_account="income:revenue",
                  asset="TAO", units="1", price=tao("2026-12-01T10:00:00Z"), **COMMON)
    Publisher(tmp_path).ledger("2026-12", one_month.public_copy())
    data = month_of(TestClient(create_app(PublishStore(tmp_path))), "2026-12")
    assert data["head_hash"] == one_month.head_hash() == data["closing_hash"] and data["opening_hash"] == GENESIS_HASH
    assert data["checks"] == ALL_TRUE


def test_months_join_into_one_chain_or_the_check_says_so(tmp_path):
    ledger = make_books()
    only_december = tmp_path / "a"
    Publisher(only_december).ledger("2026-12", ledger_month(ledger, "2026-12"))
    alone = month_of(TestClient(create_app(PublishStore(only_december))), "2026-12")
    assert alone["checks"]["opens_on_the_month_before"] is None  # no earlier month is published: unknown, not guessed
    assert all(passed is True for name, passed in alone["checks"].items() if name != "opens_on_the_month_before")
    # November from other books: the two months are not one chain.
    other = Ledger()
    record_income(other, time="2026-11-05T10:00:00Z", asset_account="assets:treasury:tao", income_account="income:gifts",
                  asset="TAO", units="1", price=tao("2026-11-05T10:00:00Z"), **COMMON)
    mixed = tmp_path / "b"
    publisher = Publisher(mixed)
    publisher.ledger("2026-11", ledger_month(other, "2026-11"))
    publisher.ledger("2026-12", ledger_month(ledger, "2026-12"))
    client = TestClient(create_app(PublishStore(mixed)))
    assert month_of(client, "2026-12")["checks"]["opens_on_the_month_before"] is False
    assert month_of(client, "2026-11")["checks"]["opens_on_the_month_before"] is True  # entry 1 opens on 64 zeros


def test_the_checks_cover_the_whole_month_whatever_the_page(tmp_path):
    client = publish(tmp_path, make_books())
    page = month_of(client, "2026-12", offset=2, limit=1)
    assert [entry["number"] for entry in page["entries"]] == [5] and page["total_entries"] == 3 and page["checks"] == ALL_TRUE
    beyond = month_of(client, "2026-12", offset=50)
    assert beyond["entries"] == [] and beyond["total_entries"] == 3 and beyond["checks"] == ALL_TRUE
    default = client.get("/v1/ledger").json()
    assert default["source"]["file"] == "ledger/2026-12.json" and default["data"]["limit"] == 100


def test_a_correction_and_a_purchase_with_a_fee_are_served_and_pass(tmp_path):
    ledger = make_books()
    record_transfer(ledger, time="2026-12-04T09:00:00Z", from_account="assets:treasury:tao", to_account="assets:buyback:tao",
                    asset="TAO", units="1", price=tao("2026-12-04T09:00:00Z"), category="buyback-funding", **COMMON)
    record_swap(ledger, time="2026-12-04T09:20:00Z", pay_account="assets:buyback:tao", pay_asset="TAO", pay_units="1",
                receive_account="assets:buyback:alpha", receive_asset="ALPHA", receive_units="78.5", price=tao("2026-12-04T09:20:00Z"),
                fee_cents=21, category="buyback-market", block=BLOCK + 900, extrinsic_hash="0x" + "ff" * 32, **COMMON)
    ledger.reverse(1, time="2026-12-05T08:00:00Z", reason="12.5 TAO was typed for 1.25", authority="Papers P-3, section 10", signer_role="Clerk")
    client = publish(tmp_path, ledger)
    data = month_of(client, "2026-12")
    assert data["checks"] == ALL_TRUE and data["total_entries"] == 6
    purchase, correction = data["entries"][-2], data["entries"][-1]
    assert purchase["category"] == "buyback-market" and purchase["usd_cents"] == 20_709 and purchase["asset"] == "TAO"
    assert sorted(posting["cents"] for posting in purchase["postings"]) == [-20_709, 21, 20_688]  # the fee is an expense inside the entry
    assert correction["corrects"] == 1 and correction["price"] is None and correction["usd_cents"] == 258_863
    accounts = data["accounts"]
    assert site.direction(purchase, accounts) == "move" and site.alpha_received(purchase, accounts) == 78.5
    assert site.direction(correction, accounts | {"income:revenue": "income"}) == "out"  # income taken back


def test_a_month_without_entries_needs_the_hash_it_rests_on(tmp_path):
    publisher = Publisher(tmp_path)
    with pytest.raises(PublishError, match="opens on and the hash it closes on"):
        publisher.ledger("2027-01", {"accounts": {}, "entries": []})
    with pytest.raises(PublishError, match="closing_hash_matches"):
        publisher.ledger("2027-01", {"accounts": {}, "entries": [], "opening_hash": "ab" * 32, "closing_hash": "cd" * 32})
    publisher.ledger("2027-01", {"accounts": {}, "entries": [], "opening_hash": "ab" * 32, "closing_hash": "ab" * 32})
    data = month_of(TestClient(create_app(PublishStore(tmp_path))), "2027-01")
    assert data["total_entries"] == 0 and data["first_number"] is None and data["entries"] == []
    assert data["checks"]["closing_hash_matches"] is True
    assert {name for name, passed in data["checks"].items() if passed is None} == set(ALL_TRUE) - {"closing_hash_matches"}


def test_the_checks_say_unknown_rather_than_guess():
    assert set(views.check_ledger({}, []).values()) == {None}
    garbage = views.ledger_view({"entries": [{"number": "one"}, 7, None], "accounts": "x"})
    assert garbage["total_entries"] == 3 and garbage["accounts"] == {}
    assert garbage["checks"]["numbers_run_without_gaps"] is False and garbage["checks"]["every_entry_hash_matches"] is False
    assert views.ledger_view(None)["entries"] == []
