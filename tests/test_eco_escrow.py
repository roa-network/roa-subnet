"""The escrow ledger: multi-asset holdings, dollar display, tax withheld at settlement."""

from __future__ import annotations

import json

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy.oracle import MICRO, StaticOracle

NOW = ["2026-11-13T00:00:00Z"]
TAO = 10**9


def clock() -> str:
    return NOW[0]


def ref(n: int, block: int = 100) -> dict:
    return {"block": block, "extrinsic_hash": "0x" + f"{n:064x}"}


@pytest.fixture()
def oracle() -> StaticOracle:
    NOW[0] = "2026-11-13T00:00:00Z"
    return StaticOracle({"TAO": 400 * MICRO, "ALPHA:9": 8 * MICRO}, time=NOW[0])


@pytest.fixture()
def ledger(oracle: StaticOracle) -> E.EscrowLedger:
    return E.EscrowLedger(oracle, clock)


@pytest.fixture()
def people() -> tuple[str, str, str]:
    return tuple(throwaway_keypair().ss58_address for _ in range(3))  # type: ignore[return-value]


def test_deposit_lock_settle_with_tax(ledger: E.EscrowLedger, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "TAO", 10 * TAO, ref(1))
    ledger.lock("job-1", E.party(buyer), "TAO", 2 * TAO)
    assert ledger.balance(E.party(buyer), "TAO") == 8 * TAO
    assert ledger.job_locked("job-1") == ("TAO", 2 * TAO)

    result = ledger.settle("job-1", supplier, tax_bp=500)
    assert result.gross_units == 2 * TAO
    assert result.tax_units == TAO // 10  # 5% of 2 TAO
    assert result.supplier_units == 2 * TAO - TAO // 10
    assert result.refund_units == 0
    assert result.gross_usd_micro == 800 * MICRO
    assert result.tax_usd_micro == 40 * MICRO
    assert result.supplier_usd_micro == 760 * MICRO
    assert ledger.balance(E.party(supplier), "TAO") == result.supplier_units
    assert ledger.balance(E.TREASURY_TAX, "TAO") == result.tax_units
    assert ledger.job_locked("job-1") is None
    ledger.verify()
    assert result.to_dict()["quote"]["usd_micro_per_unit"] == 400 * MICRO


def test_partial_acceptance_refunds_the_rest(ledger: E.EscrowLedger, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "ALPHA:9", 1000 * TAO, ref(1))
    ledger.lock("job-2", E.party(buyer), "ALPHA:9", 100 * TAO)
    result = ledger.settle("job-2", supplier, tax_bp=500, accept_bp=6000)
    assert result.gross_units == 60 * TAO
    assert result.tax_units == 3 * TAO
    assert result.supplier_units == 57 * TAO
    assert result.refund_units == 40 * TAO
    assert ledger.balance(E.party(buyer), "ALPHA:9") == 940 * TAO
    assert result.gross_usd_micro == 480 * MICRO
    ledger.verify()


def test_a_job_is_settled_or_refunded_once(ledger: E.EscrowLedger, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "TAO", 5 * TAO, ref(1))
    ledger.lock("job-3", E.party(buyer), "TAO", TAO)
    with pytest.raises(E.EscrowError, match="already has a lock"):
        ledger.lock("job-3", E.party(buyer), "TAO", TAO)
    ledger.refund("job-3")
    assert ledger.balance(E.party(buyer), "TAO") == 5 * TAO
    with pytest.raises(E.EscrowError, match="already closed"):
        ledger.settle("job-3", supplier, tax_bp=500)
    with pytest.raises(E.EscrowError, match="already closed"):
        ledger.refund("job-3")
    with pytest.raises(E.EscrowError, match="no lock"):
        ledger.settle("job-unknown", supplier, tax_bp=500)
    with pytest.raises(E.EscrowError, match="no lock"):
        ledger.refund("job-unknown")


def test_nobody_spends_what_they_do_not_hold(ledger: E.EscrowLedger, people) -> None:
    buyer, _, _ = people
    ledger.deposit(E.party(buyer), "TAO", TAO, ref(1))
    with pytest.raises(E.EscrowError, match="does not hold enough TAO"):
        ledger.lock("job-4", E.party(buyer), "TAO", 2 * TAO)
    with pytest.raises(E.EscrowError, match="does not hold enough ALPHA:9"):
        ledger.lock("job-4", E.party(buyer), "ALPHA:9", 1)
    with pytest.raises(E.EscrowError, match="more than zero"):
        ledger.lock("job-4", E.party(buyer), "TAO", 0)
    with pytest.raises(E.EscrowError, match="funded from a party"):
        ledger.lock("job-4", E.TREASURY_TAX, "TAO", 1)
    assert len(ledger.entries) == 1  # nothing was written by the refused calls


def test_no_price_no_settlement_but_holdings_are_kept(ledger: E.EscrowLedger, oracle: StaticOracle, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "GAMMA:x", 5 * TAO, ref(1))  # an asset with no price can still be held
    assert ledger.entries[-1].usd_micro is None
    ledger.lock("job-5", E.party(buyer), "GAMMA:x", TAO)
    with pytest.raises(E.EscrowError, match="no price, no settle"):
        ledger.settle("job-5", supplier, tax_bp=500)
    assert ledger.job_locked("job-5") == ("GAMMA:x", TAO)
    view = ledger.statement()
    assert view["unpriced_assets"] == ["GAMMA:x"]
    assert {line["usd"] for line in view["lines"]} == {"unpriced"}
    oracle.set("GAMMA:x", 2 * MICRO)
    result = ledger.settle("job-5", supplier, tax_bp=500)
    assert result.gross_usd_micro == 2 * MICRO


def test_deposits_need_a_chain_reference_used_once(ledger: E.EscrowLedger, people) -> None:
    buyer, _, _ = people
    with pytest.raises(E.EscrowError, match="chain reference"):
        ledger.deposit(E.party(buyer), "TAO", TAO, None)  # type: ignore[arg-type]
    with pytest.raises(E.EscrowError, match="exactly block and extrinsic_hash"):
        ledger.deposit(E.party(buyer), "TAO", TAO, {"block": 1})
    with pytest.raises(E.EscrowError, match="0x and 64"):
        ledger.deposit(E.party(buyer), "TAO", TAO, {"block": 1, "extrinsic_hash": "abc"})
    ledger.deposit(E.party(buyer), "TAO", TAO, ref(7))
    with pytest.raises(E.EscrowError, match="already in the ledger"):
        ledger.deposit(E.party(buyer), "TAO", TAO, ref(7))
    with pytest.raises(E.EscrowError, match="deposits go to"):
        ledger.deposit("job:x", "TAO", TAO, ref(8))
    with pytest.raises(E.EscrowError, match="deposits go to"):
        ledger.deposit(E.WORLD, "TAO", TAO, ref(8))
    ledger.deposit(E.TREASURY_SEED, "TAO", TAO, ref(8), source=E.SOURCE_OTHER)
    assert ledger.balance(E.TREASURY_SEED, "TAO") == TAO


def test_withdrawal_is_a_request_then_an_unsigned_instruction_then_a_seen_payment(ledger: E.EscrowLedger, people) -> None:
    buyer, _, _ = people
    ledger.deposit(E.party(buyer), "TAO", 3 * TAO, ref(1))
    ledger.request_withdrawal(buyer, "TAO", 2 * TAO)
    assert ledger.balance(E.party(buyer), "TAO") == TAO
    instructions = ledger.payout_instructions()
    assert instructions == [
        {"instruction": "transfer", "to": buyer, "asset": "TAO", "units": 2 * TAO, "amount": "2.000000000", "signed": False}
    ]
    ledger.cancel_withdrawal(buyer, "TAO", TAO)
    ledger.confirm_withdrawal(buyer, "TAO", TAO, ref(2))
    assert ledger.payout_instructions() == []
    assert ledger.balance(E.party(buyer), "TAO") == 2 * TAO
    assert ledger.balance(E.WORLD, "TAO") == -2 * TAO
    with pytest.raises(E.EscrowError, match="does not hold enough"):
        ledger.confirm_withdrawal(buyer, "TAO", TAO, ref(3))
    with pytest.raises(E.EscrowError, match="does not hold enough"):
        ledger.request_withdrawal(buyer, "TAO", 5 * TAO)
    ledger.verify()


def test_bond_post_and_return_and_a_bond_is_never_seized(ledger: E.EscrowLedger, oracle: StaticOracle, people) -> None:
    """CANONICAL-V3 row 7: bonds are frozen during a sanction or appeal, NEVER seized."""
    member, _, _ = people
    ledger.deposit(E.party(member), "TAO", TAO, ref(1))
    ledger.deposit(E.party(member), "ALPHA:9", 100 * TAO, ref(2))
    ledger.post_bond(member, "TAO", TAO // 10)
    ledger.post_bond(member, "ALPHA:9", 5 * TAO)
    assert ledger.bond_value_usd_micro(member) == 40 * MICRO + 40 * MICRO
    before = len(ledger.entries)
    for args in ((member, 5000, "ab" * 32), (member, 10000, "ab" * 32), ()):
        with pytest.raises(E.EscrowError, match="never seized"):
            ledger.slash_bond(*args)
    assert len(ledger.entries) == before
    assert ledger.balance(E.TREASURY_PENALTIES, "TAO") == 0 and ledger.balance(E.TREASURY_PENALTIES, "ALPHA:9") == 0
    ledger.return_bond(member, "TAO", TAO // 10)
    assert ledger.balance(E.bond(member), "TAO") == 0
    oracle.drop("ALPHA:9")
    assert ledger.bond_value_usd_micro(member) is None
    ledger.verify()


def test_seed_jobs_are_funded_by_the_treasury_and_can_be_untaxed(ledger: E.EscrowLedger, people) -> None:
    _, supplier, _ = people
    # v3.1: owner emission is alpha and goes to the mission account; this TAO is "other" income
    ledger.deposit(E.TREASURY_MAIN, "TAO", 10 * TAO, ref(1), source=E.SOURCE_OTHER)
    ledger.transfer(E.TREASURY_MAIN, E.TREASURY_SEED, "TAO", 4 * TAO, authority="budget-2026-11")
    ledger.lock("seed-1", E.TREASURY_SEED, "TAO", TAO)
    result = ledger.settle("seed-1", supplier, tax_bp=0)
    assert result.tax_units == 0 and result.supplier_units == TAO
    assert ledger.balance(E.TREASURY_SEED, "TAO") == 3 * TAO
    with pytest.raises(E.EscrowError, match="between Treasury accounts"):
        ledger.transfer(E.TREASURY_MAIN, E.party(supplier), "TAO", 1, authority="x")
    with pytest.raises(E.EscrowError, match="names its authority"):
        ledger.transfer(E.TREASURY_MAIN, E.TREASURY_SEED, "TAO", 1, authority=" ")
    with pytest.raises(E.EscrowError, match="same account"):
        ledger.transfer(E.TREASURY_MAIN, E.TREASURY_MAIN, "TAO", 1, authority="x")


def test_conversion_of_tax_to_tao_is_recorded_with_both_values(ledger: E.EscrowLedger, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "ALPHA:9", 1000 * TAO, ref(1))
    ledger.lock("job-6", E.party(buyer), "ALPHA:9", 1000 * TAO)
    ledger.settle("job-6", supplier, tax_bp=500)
    assert ledger.balance(E.TREASURY_TAX, "ALPHA:9") == 50 * TAO
    entry = ledger.record_conversion(E.TREASURY_TAX, "ALPHA:9", 50 * TAO, "TAO", 990_000_000, ref(2))
    assert ledger.balance(E.TREASURY_TAX, "ALPHA:9") == 0
    assert ledger.balance(E.TREASURY_TAX, "TAO") == 990_000_000
    assert entry.ref["value_before_usd_micro"] == 400 * MICRO
    assert entry.ref["value_after_usd_micro"] == 396 * MICRO
    with pytest.raises(E.EscrowError, match="only Treasury holdings"):
        ledger.record_conversion(E.party(buyer), "ALPHA:9", 1, "TAO", 1, ref(3))
    with pytest.raises(E.EscrowError, match="changes the asset"):
        ledger.record_conversion(E.TREASURY_TAX, "TAO", 1, "TAO", 1, ref(3))
    ledger.verify()


def test_statement_shows_dollars_only_as_display(ledger: E.EscrowLedger, oracle: StaticOracle, people) -> None:
    buyer, _, _ = people
    ledger.deposit(E.party(buyer), "TAO", TAO, ref(1))
    ledger.deposit(E.TREASURY_MISSION, "ALPHA:9", 10 * TAO, ref(2), source=E.SOURCE_OWNER_EMISSION)
    view = ledger.statement()
    assert view["total_usd"] == "480.00"
    assert [line["usd"] for line in view["lines"]] == ["400.00", "80.00"]
    assert set(view["quotes"]) == {"TAO", "ALPHA:9"}
    oracle.set("TAO", 500 * MICRO)  # the same holdings, a new price: only the display changes
    assert ledger.statement()["total_usd"] == "580.00"
    assert ledger.balance(E.party(buyer), "TAO") == TAO
    treasury_only = ledger.statement(prefix="treasury:")
    assert treasury_only["total_usd"] == "80.00" and len(treasury_only["lines"]) == 1


def test_hash_chain_detects_a_changed_entry_and_file_round_trip(ledger: E.EscrowLedger, oracle, people, tmp_path) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "TAO", 10 * TAO, ref(1))
    ledger.lock("job-7", E.party(buyer), "TAO", TAO)
    NOW[0] = "2026-11-13T01:00:00Z"
    ledger.settle("job-7", supplier, tax_bp=500)
    path = tmp_path / "book" / "escrow.json"
    ledger.save(path)
    again = E.EscrowLedger.load(path, oracle, clock)
    assert again.head_hash() == ledger.head_hash()
    assert again.balance(E.TREASURY_TAX, "TAO") == TAO // 20
    with pytest.raises(E.EscrowError, match="already closed"):
        again.refund("job-7")
    with pytest.raises(E.EscrowError, match="already in the ledger"):
        again.deposit(E.party(buyer), "TAO", TAO, ref(1))

    raw = json.loads(path.read_text())
    raw["entries"][0]["moves"][1]["units"] += 1
    raw["entries"][0]["moves"][0]["units"] -= 1
    with pytest.raises(E.EscrowError, match="changed after it was written"):
        E.EscrowLedger.from_dict(raw, oracle, clock)
    raw = json.loads(path.read_text())
    raw["head"] = "0" * 64
    with pytest.raises(E.EscrowError, match="head hash"):
        E.EscrowLedger.from_dict(raw, oracle, clock)
    with pytest.raises(E.EscrowError, match="not a roa.escrow-ledger/1"):
        E.EscrowLedger.from_dict({"schema": "x"}, oracle, clock)


def test_entries_stay_in_time_order(ledger: E.EscrowLedger, people) -> None:
    buyer, _, _ = people
    NOW[0] = "2026-11-13T05:00:00Z"
    ledger.deposit(E.party(buyer), "TAO", TAO, ref(1))
    NOW[0] = "2026-11-13T04:00:00Z"
    with pytest.raises(E.EscrowError, match="time order"):
        ledger.deposit(E.party(buyer), "TAO", TAO, ref(2))


def test_account_names_are_strict(ledger: E.EscrowLedger, people) -> None:
    with pytest.raises(E.EscrowError):
        ledger.balance("party:not-an-address", "TAO")
    with pytest.raises(E.EscrowError):
        ledger.balance("other:thing", "TAO")
    with pytest.raises(E.EscrowError):
        E.job_account("has:colon")
    with pytest.raises(E.EscrowError):
        E.job_account("")
    assert E.tax_units(1, 5000) == 1  # half a unit rounds up
    assert E.tax_units(1, 4999) == 0
    with pytest.raises(E.EscrowError):
        E.tax_units(1, 10001)


def test_tiny_job_tax_rounding_never_loses_a_unit(ledger: E.EscrowLedger, people) -> None:
    buyer, supplier, _ = people
    ledger.deposit(E.party(buyer), "TAO", 100, ref(1))
    ledger.lock("job-8", E.party(buyer), "TAO", 3)
    result = ledger.settle("job-8", supplier, tax_bp=500, accept_bp=5000)
    assert result.gross_units + result.refund_units == 3
    assert result.supplier_units + result.tax_units == result.gross_units
    ledger.verify()
    total = sum(units for (account, asset), units in ledger._balances.items() if account != E.WORLD)
    assert total == 100
