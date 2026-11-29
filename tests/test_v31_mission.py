"""v3.1: the owner's emission is never sold for personal gain or income, and serves the mission only.

owner decision 2026-11-13 (A3, owner correction 2026-11-13): owner alpha may be sold/converted only for
the subnet's vision, mission and mechanism: a published purpose code (doc 24 Annex A), inside the
shared monthly sales cap with the Welfare Fund first (an owner ruling), after the sales gate (an owner ruling item 5),
in the public ledger + monthly record, never paid to the owner, a contributor or anyone linked to
them (an owner ruling item 4). The only conversion path is MissionBudget.convert(); escrow and the
double-entry book refuse.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from _eco_util import MICRO, TAO, StaticOracle, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import mission as MB
from roa.economy import signed as S
from roa.economy import tax as T

ROOT = Path(__file__).resolve().parents[1]
NETUID = 77
OWN = f"ALPHA:{NETUID}"


def _ref(n: int) -> dict:
    return {"block": 1000 + n, "extrinsic_hash": "0x" + f"{n:064x}"}


# ---------------------------------------------------------------- escrow ledger


def test_owner_emission_lands_in_the_mission_account_only() -> None:
    world = make_world()
    with pytest.raises(E.EscrowError, match="mission account"):
        world.ledger.deposit(E.TREASURY_MAIN, OWN, 10 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    with pytest.raises(E.EscrowError, match="mission account"):
        world.ledger.deposit(E.TREASURY_MISSION, "TAO", TAO, world.ref(), source=E.SOURCE_OTHER)
    world.ledger.deposit(E.TREASURY_MISSION, OWN, 10 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    assert world.ledger.balance(E.TREASURY_MISSION, OWN) == 10 * TAO


def test_owner_emission_is_never_converted_moved_or_spent_off_mission() -> None:
    world = make_world()
    world.ledger.deposit(E.TREASURY_MISSION, OWN, 10 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    world.ledger.deposit(E.TREASURY_MAIN, "TAO", TAO, world.ref(), source=E.SOURCE_OTHER)
    with pytest.raises(E.EscrowError, match="never sold or converted from the escrow"):
        world.ledger.record_conversion(E.TREASURY_MISSION, OWN, TAO, "TAO", TAO // 100, world.ref())
    with pytest.raises(E.EscrowError, match="seed budget"):
        world.ledger.transfer(E.TREASURY_MISSION, E.TREASURY_MAIN, OWN, TAO, authority="x")
    with pytest.raises(E.EscrowError, match="owner emission only"):
        world.ledger.transfer(E.TREASURY_MAIN, E.TREASURY_MISSION, "TAO", 1, authority="x")
    with pytest.raises(E.EscrowError, match="mission purpose"):
        world.ledger.spend(E.TREASURY_MISSION, OWN, TAO, world.ref(), "infrastructure", "decision-1")
    # the allowed ways out: the seed budget, and listed mission purposes
    world.ledger.transfer(E.TREASURY_MISSION, E.TREASURY_SEED, OWN, 2 * TAO, authority="seed budget 2026-12")
    world.ledger.spend(E.TREASURY_MISSION, OWN, TAO, world.ref(), "mission:verifiers", "verifier-stipends-2026-12")
    assert "mission:grants" not in E.MISSION_PURPOSES  # not on the published list (doc 24 Annex A)
    assert world.ledger.balance(E.TREASURY_MISSION, OWN) == 7 * TAO
    world.ledger.verify()


def test_the_conversion_queue_never_lists_the_mission_account() -> None:
    world = make_world()
    world.oracle.set("ALPHA:9", 3 * MICRO)
    world.ledger.deposit(E.TREASURY_MISSION, OWN, 10 * TAO, world.ref(), source=E.SOURCE_OWNER_EMISSION)
    world.ledger.deposit(E.TREASURY_MAIN, "ALPHA:9", TAO, world.ref(), source=E.SOURCE_OTHER)
    queue = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock).conversion_queue()
    assert [item["account"] for item in queue] == [E.TREASURY_MAIN]


def test_no_code_path_converts_or_swaps_from_the_mission_account() -> None:
    """Static check: no module passes the mission account to a conversion or a swap."""
    offenders = []
    for path in sorted((ROOT / "roa").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name in ("record_conversion", "record_swap"):
                    text = ast.unparse(node)
                    if "MISSION" in text or "mission" in text:
                        offenders.append(f"{path.name}: {text[:80]}")
    assert offenders == []


# ---------------------------------------------------------------- mission budget

SHA_A, SHA_B, SHA_C = "a" * 64, "b" * 64, "c" * 64  # SHA_C: the mission-key testnet evidence (an owner ruling, T18a)
V = MB.RECIPIENT_VENDOR


POOL_ALPHA = 1_000 * TAO  # a pool holding 1,000 alpha: its 5% cap is about 25.98 alpha (v3.1 fix pass O3)


def _ready(book: MB.MissionBudget, month: str = "2026-12", claim: int | None = 0) -> None:
    """The month's pool reading (cap entry) and, unless None, its Welfare claim."""
    book.set_month_cap(month, 900, POOL_ALPHA, 50 * TAO, f"{month}-01")
    if claim is not None:
        book.welfare_claim(claim, f"welfare-tally-{month}", f"{month}-01")


def _gate(book: MB.MissionBudget, day: str = "2026-12-01") -> MB.Entry:
    """The sales gate (an owner ruling item 5) with the mission-key testnet evidence (an owner ruling): no alpha to a person before it (an owner ruling)."""
    return book.open_sales_gate(MB.purposes_sha256(), SHA_A, SHA_B, "owner-ok-1", day, mission_key_test_sha256=SHA_C)


def _book(*linked: str, contributors=(), cap: int = 50 * TAO, gate: bool = True) -> MB.MissionBudget:
    book = MB.MissionBudget(NETUID, owner_linked=linked, contributors=contributors, shared_monthly_cap_units=cap)
    book.receive(100 * TAO, _ref(1), "2026-12-01")
    book.commit_owner_linked("2026-12-01")  # v3.1 fix pass (O1): the list is committed before any payment
    if gate:
        _gate(book)  # final pass (an owner ruling): no alpha is paid to a person before the sales gate
    _ready(book)
    return book


def test_mission_budget_pays_only_listed_purposes_and_never_the_owner() -> None:
    owner, interim, verifier, giver = (throwaway_keypair().ss58_address for _ in range(4))
    book = _book(owner, interim, contributors=[giver])
    book.spend(5 * TAO, "mission:verifiers", verifier, "verifier-stipend-1", _ref(2), "2026-12-02", recipient_class=MB.RECIPIENT_VERIFIER)
    book.to_seed(20 * TAO, "seed-budget-2026-12", "2026-12-02")
    book.burn(10 * TAO, _ref(3), "2026-12-03")
    assert book.balance == 65 * TAO
    with pytest.raises(MB.MissionError, match="no personal gain"):
        book.spend(TAO, "mission:verifiers", owner, "x-1", _ref(4), "2026-12-04", recipient_class=V)
    with pytest.raises(MB.MissionError, match="no personal gain"):
        book.spend(TAO, "mission:seeding", interim, "x-2", _ref(5), "2026-12-04", recipient_class=V)
    with pytest.raises(MB.MissionError, match="no personal gain"):  # a contributor is owner-linked (an owner ruling item 4)
        book.spend(TAO, "mission:infrastructure", giver, "x-2b", _ref(5), "2026-12-04", recipient_class=V)
    with pytest.raises(MB.MissionError, match="listed mission purpose"):
        book.spend(TAO, "infrastructure", verifier, "x-3", _ref(6), "2026-12-04", recipient_class=V)
    with pytest.raises(MB.MissionError, match="listed mission purpose"):  # v3 purpose, not in Annex A
        book.spend(TAO, "mission:grants", verifier, "x-3b", _ref(6), "2026-12-04", recipient_class=V)
    with pytest.raises(MB.MissionError, match="class of the recipient"):
        book.spend(TAO, "mission:verifiers", verifier, "x-3c", _ref(6), "2026-12-04", recipient_class="friend")
    with pytest.raises(MB.MissionError, match="does not hold"):
        book.spend(66 * TAO, "mission:treasury", verifier, "x-4", _ref(7), "2026-12-04", recipient_class=MB.RECIPIENT_TREASURY)
    with pytest.raises(MB.MissionError, match="counts like a sale"):  # v3.1 fix pass (O2): in kind to a person = owner side of the cap
        book.spend(21 * TAO, "mission:verifiers", verifier, "x-4b", _ref(7), "2026-12-04", recipient_class=MB.RECIPIENT_VERIFIER)
    with pytest.raises(MB.MissionError, match="already entered"):
        book.burn(TAO, _ref(3), "2026-12-04")
    with pytest.raises(MB.MissionError, match="decision"):
        book.to_seed(TAO, " ", "2026-12-04")
    with pytest.raises(MB.MissionError, match="never repaid"):
        book.repay_contribution(giver, TAO)
    book.verify()


@pytest.mark.parametrize("method,match", [("sell", "personal gain"), ("swap", "personal gain"), ("lend", "never lent"), ("pledge", "never lent")])
def test_there_is_no_sale_for_personal_gain_and_no_lending(method, match) -> None:
    book = _book()
    before = len(book.entries)  # receive, the list commit, the sales gate, the month's cap entry and Welfare claim
    with pytest.raises(MB.MissionError, match=match):
        getattr(book, method)(10 * TAO, "TAO")
    assert book.balance == 100 * TAO and len(book.entries) == before == 5


def _capped(*linked: str, cap: int = 10 * TAO, claim: int | None = 0, gate: bool = True) -> MB.MissionBudget:
    book = MB.MissionBudget(NETUID, owner_linked=linked, shared_monthly_cap_units=cap)
    book.receive(100 * TAO, _ref(1), "2026-12-01")
    book.commit_owner_linked("2026-12-01")
    if gate:
        _gate(book)
    _ready(book, claim=claim)
    return book


def test_mission_conversion_allowed_with_purpose_inside_the_owner_remainder() -> None:
    payee = throwaway_keypair().ss58_address
    book = _capped()
    entry = book.convert(4 * TAO, "mission:infrastructure", payee, "TAO", TAO // 25, "ops-vote-1", _ref(2), "2026-12-02", recipient_class=V)
    book.convert(6 * TAO, "mission:judges", payee, "TAO", 6 * TAO // 100, "ops-vote-2", _ref(3), "2026-12-20", recipient_class=V)  # at cap
    assert entry.kind == MB.KIND_CONVERT and entry.proceeds == {"asset": "TAO", "units": TAO // 25}
    assert entry.envelope == MB.ENVELOPE_OPERATIONS and entry.recipient_class == V and entry.block == 1002
    assert book.balance == 90 * TAO
    month = book.month_summary("2026-12")
    assert month["sold_units"] == 10 * TAO and month["shared_monthly_cap_units"] == 10 * TAO
    assert month["converted_units_by_purpose"] == {"mission:infrastructure": 4 * TAO, "mission:judges": 6 * TAO}
    assert month["paid_to_owner_linked_units"] == 0 and month["units_by_envelope"] == {"operations": 10 * TAO}
    with pytest.raises(MB.MissionError, match="Welfare first"):  # a new month needs its own Welfare claim first
        book.convert(TAO, "mission:pr", payee, "TAO", TAO // 100, "ops-vote-3", _ref(4), "2027-01-02", recipient_class=V)
    book.set_month_cap("2027-01", 2000, POOL_ALPHA, 50 * TAO, "2027-01-01")  # each month reads the pool again
    book.welfare_claim(0, "welfare-tally-2027-01", "2027-01-01")
    book.convert(TAO, "mission:pr", payee, "TAO", TAO // 100, "ops-vote-3", _ref(4), "2027-01-02", recipient_class=V)  # new month, new cap
    again = MB.MissionBudget.from_dict(json.loads(json.dumps(book.to_dict())))
    assert again.head_hash() == book.head_hash() and again.shared_monthly_cap_units == 10 * TAO
    again.verify()


def test_mission_conversion_refused_without_purpose_over_cap_or_to_owner() -> None:
    owner, interim, payee = (throwaway_keypair().ss58_address for _ in range(3))
    book = _capped(owner, interim)
    with pytest.raises(MB.MissionError, match="purpose code"):
        book.convert(TAO, "personal", payee, "TAO", 1, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    with pytest.raises(MB.MissionError, match="purpose code"):
        book.convert(TAO, None, payee, "TAO", 1, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    book.convert(9 * TAO, "mission:verifiers", payee, "TAO", 9, "x-2", _ref(3), "2026-12-02", recipient_class=MB.RECIPIENT_VERIFIER)
    with pytest.raises(MB.MissionError, match="remainder of the shared cap"):
        book.convert(2 * TAO, "mission:treasury", payee, "TAO", 2, "x-3", _ref(4), "2026-12-30", recipient_class=MB.RECIPIENT_TREASURY)
    with pytest.raises(MB.MissionError, match="no personal gain"):
        book.convert(TAO // 2, "mission:seeding", owner, "TAO", 1, "x-4", _ref(5), "2026-12-03", recipient_class=V)
    with pytest.raises(MB.MissionError, match="no personal gain"):
        book.convert(TAO // 2, "mission:seeding", interim, "TAO", 1, "x-5", _ref(6), "2026-12-03", recipient_class=V)
    assert len(book.entries) == 6 and book.balance == 91 * TAO  # + list commit and cap entry (v3.1 fix pass)
    with pytest.raises(MB.MissionError, match="remainder of the shared cap"):
        _capped(cap=0).convert(TAO, "mission:pr", payee, "TAO", 1, "x-6", _ref(7), "2026-12-02", recipient_class=V)  # default cap 0
    raw = book.to_dict()
    raw["shared_monthly_cap_units"] = TAO  # shrink the cap on paper after the fact
    with pytest.raises(MB.MissionError, match="cap"):
        MB.MissionBudget.from_dict(raw)


def test_mission_budget_round_trip_tamper_and_month() -> None:
    grantee = throwaway_keypair().ss58_address
    book = _book()
    book.spend(5 * TAO, "mission:verifiers", grantee, "seating-2026-12", _ref(2), "2026-12-02", recipient_class=MB.RECIPIENT_VERIFIER)
    book.to_seed(20 * TAO, "seed-budget-2026-12", "2027-01-02")
    raw = json.loads(json.dumps(book.to_dict()))
    again = MB.MissionBudget.from_dict(raw)
    assert again.head_hash() == book.head_hash() and again.balance == book.balance
    spend_at = next(i for i, e in enumerate(raw["entries"]) if e["kind"] == MB.KIND_SPEND)
    raw["entries"][spend_at]["units"] = 1  # quietly pay less on paper
    with pytest.raises(MB.MissionError):
        MB.MissionBudget.from_dict(raw)
    month = book.month_summary("2026-12")
    assert month["received_units"] == 100 * TAO and month["spent_units_by_purpose"] == {"mission:verifiers": 5 * TAO}
    assert month["to_seed_units"] == 0 and month["sold_units"] == 0
    assert month["movements"] == [{"kind": "spend", "purpose": "mission:verifiers", "envelope": "operations", "units": 5 * TAO,
                                   "block": 1002, "recipient_class": "verifier", "day": "2026-12-02"}]  # fmt: skip
    assert book.month_summary("2027-01")["to_seed_units"] == 20 * TAO
    assert book.month_summary("2027-01")["units_by_recipient_class"] == {"seed-budget": 20 * TAO}
    signer = throwaway_keypair()
    sealed = S.parse(book.sealed_head(signer))
    assert sealed.domain == S.DOMAIN_MISSION and S.verify(sealed, "sr25519")
    assert sealed.record()["head"] == book.head_hash()


def test_mission_budget_holds_its_own_alpha_only() -> None:
    book = _book()
    assert book.asset == OWN
    raw = book.to_dict()
    raw["asset"] = "TAO"
    with pytest.raises(MB.MissionError, match="another asset"):
        MB.MissionBudget.from_dict(raw)


# ---------------------------------------------------------------- v3.1 alignment: C1 Welfare first, C2/C3, an owner ruling


def test_c1_welfare_has_the_first_claim_on_the_shared_cap() -> None:
    payee = throwaway_keypair().ss58_address
    book = _capped(cap=10 * TAO, claim=None)
    with pytest.raises(MB.MissionError, match="Welfare first"):
        book.convert(TAO, "mission:judges", payee, "TAO", 1, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    book.welfare_claim(7 * TAO, "welfare-tally-2026-12", "2026-12-20")
    assert book.owner_side_headroom("2026-12") == 3 * TAO  # the owner side uses only what Welfare leaves
    with pytest.raises(MB.MissionError, match="remainder of the shared cap"):
        book.convert(4 * TAO, "mission:judges", payee, "TAO", 1, "x-2", _ref(3), "2026-12-21", recipient_class=V)
    book.convert(3 * TAO, "mission:judges", payee, "TAO", 1, "x-3", _ref(4), "2026-12-21", recipient_class=V)
    assert book.owner_side_headroom("2026-12") == 0
    # in a month in which both want all of the cap, Welfare takes it all and the owner side sells nothing
    book.set_month_cap("2027-01", 2000, POOL_ALPHA, 50 * TAO, "2027-01-01")
    book.welfare_claim(10 * TAO, "welfare-tally-2027-01", "2027-01-20")
    with pytest.raises(MB.MissionError, match="remainder of the shared cap"):
        book.convert(1, "mission:judges", payee, "TAO", 1, "x-4", _ref(5), "2027-01-21", recipient_class=V)
    with pytest.raises(MB.MissionError, match="larger than the month's shared cap"):
        book.welfare_claim(11 * TAO, "welfare-tally-2027-02", "2027-02-20")
    month = book.month_summary("2026-12")
    assert (month["welfare_claim_units"], month["owner_side_headroom_units"], month["sold_units"]) == (7 * TAO, 0, 3 * TAO)
    book.verify()
    again = MB.MissionBudget.from_dict(json.loads(json.dumps(book.to_dict())))
    assert again.head_hash() == book.head_hash()


def test_5968_first_owner_side_sale_waits_for_the_sales_gate() -> None:
    payee = throwaway_keypair().ss58_address
    book = _capped(gate=False)
    with pytest.raises(MB.MissionError, match="sales gate"):
        book.convert(TAO, "mission:judges", payee, "TAO", 1, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    with pytest.raises(MB.MissionError, match="not the published list"):
        book.open_sales_gate("c" * 64, SHA_A, SHA_B, "owner-ok-1", "2026-12-02", mission_key_test_sha256=SHA_C)
    with pytest.raises(MB.MissionError, match="risk memo"):
        book.open_sales_gate(MB.purposes_sha256(), SHA_A, "not-a-hash", "owner-ok-1", "2026-12-02", mission_key_test_sha256=SHA_C)
    with pytest.raises(MB.MissionError, match="decision"):
        book.open_sales_gate(MB.purposes_sha256(), SHA_A, SHA_B, " ", "2026-12-02", mission_key_test_sha256=SHA_C)
    # final pass (an owner ruling): a transfer in kind to a person now waits for the gate too; a transfer to the Treasury does not
    with pytest.raises(MB.MissionError, match="sales gate"):
        book.spend(TAO, "mission:verifiers", payee, "stipend-1", _ref(9), "2026-12-02", recipient_class=MB.RECIPIENT_VERIFIER)
    book.spend(TAO, "mission:treasury", payee, "weekly-1", _ref(9), "2026-12-02", recipient_class=MB.RECIPIENT_TREASURY)
    gate = book.open_sales_gate(MB.purposes_sha256(), SHA_A, SHA_B, "owner-written-ok-1", "2026-12-02", mission_key_test_sha256=SHA_C)
    assert gate.gate == {"purpose_list_sha256": MB.purposes_sha256(), "cap_rule_sha256": SHA_A, "risk_memo_sha256": SHA_B,
                         "owner_ok": "owner-written-ok-1", "mission_key_test_sha256": SHA_C}  # fmt: skip
    assert book.sales_gate_open() and book.balance == 99 * TAO  # the gate moves no units
    book.convert(TAO, "mission:judges", payee, "TAO", 1, "x-2", _ref(3), "2026-12-03", recipient_class=V)
    assert book.month_summary("2026-12")["sales_gate_open"] is True
    raw = book.to_dict()
    gate_entry = next(e for e in raw["entries"] if e["kind"] == MB.KIND_SALES_GATE)
    raw["entries"].remove(gate_entry)  # strike the gate from the file after the fact
    with pytest.raises(MB.MissionError):
        MB.MissionBudget.from_dict(raw)


def test_c2_one_published_purpose_list_with_envelopes() -> None:
    assert MB.PURPOSES == {
        "mission:infrastructure": "operations",
        "mission:judges": "operations",
        "mission:verifiers": "operations",
        "mission:seeding": "seeding",
        "mission:pr": "pr",
        "mission:treasury": "treasury",
        "mission:buyback": "treasury",
        "mission:welfare": "treasury",
    }
    assert MB.CONVERSION_PURPOSES == MB.SPEND_PURPOSES == tuple(MB.PURPOSES)
    assert set(MB.PURPOSES.values()) == set(MB.ENVELOPES)
    assert set(E.MISSION_PURPOSES) == set(MB.PURPOSES) | {MB.PURPOSE_BURN}
    assert len(MB.purposes_sha256()) == 64


def test_c3_owner_linked_includes_contributors_and_the_line_reads_zero() -> None:
    giver, friend_of_giver, vendor = (throwaway_keypair().ss58_address for _ in range(3))
    book = _book(friend_of_giver, contributors=[giver])
    assert {giver, friend_of_giver} <= book.owner_linked
    assert "contributors" in MB.OWNER_LINKED_DEFINITION and "anyone linked to a contributor" in MB.OWNER_LINKED_DEFINITION
    book.spend(TAO, "mission:infrastructure", vendor, "servers-2026-12", _ref(2), "2026-12-02", recipient_class=V)
    month = book.month_summary("2026-12")
    assert month["paid_to_owner_linked_units"] == 0
    raw = book.to_dict()
    assert raw["contributors"] == [giver] and raw["owner_linked"] == [friend_of_giver]
    assert MB.MissionBudget.from_dict(json.loads(json.dumps(raw))).owner_linked == book.owner_linked


# ---------------------------------------------------------------- v3.1 fix pass: O1 list + cap in the chain, O2 in kind, O3 pool cap


def test_o3_the_cap_is_read_from_the_pool_and_each_month_keeps_its_own() -> None:
    from roa.economy import salescap as SC

    pool = 21_000 * TAO
    assert SC.cap_units_from_pool(pool) == 545_545_393_788  # about 2.598% of the alpha reserve moves the price 5%
    assert SC.cap_units_from_pool(0) == 0
    book = MB.MissionBudget(NETUID, shared_monthly_cap_units=10_000 * TAO)
    book.receive(100 * TAO, _ref(1), "2026-12-01")
    book.commit_owner_linked("2026-12-01")
    entry = book.set_month_cap("2026-12", 900, pool, 86 * TAO, "2026-12-01")
    assert entry.gate["cap_units"] == book.month_cap("2026-12") == SC.cap_units_from_pool(pool)
    with pytest.raises(MB.MissionError, match="already has its cap entry"):
        book.set_month_cap("2026-12", 901, pool, 86 * TAO, "2026-12-02")
    book.welfare_claim(0, "welfare-tally-2026-12", "2026-12-01")
    book.set_month_cap("2027-01", 1900, pool // 2, 43 * TAO, "2027-01-01")  # a thinner pool next month
    assert book.month_cap("2027-01") < book.month_cap("2026-12")
    with pytest.raises(MB.MissionError, match="own month"):
        book.set_month_cap("2027-02", 2900, pool, 86 * TAO, "2027-01-30")
    assert MB.MissionBudget(NETUID, shared_monthly_cap_units=TAO).month_cap("2026-12") == 0  # no reading = no sales
    small = MB.MissionBudget(NETUID, shared_monthly_cap_units=TAO)
    small.set_month_cap("2026-12", 900, pool, 86 * TAO, "2026-12-01")
    assert small.month_cap("2026-12") == TAO  # the configured ceiling still binds
    raw = json.loads(json.dumps(book.to_dict()))
    MB.MissionBudget.from_dict(raw)  # each month checks against its own entry
    cap_at = next(i for i, e in enumerate(raw["entries"]) if e["kind"] == MB.KIND_CAP)
    raw["entries"][cap_at]["gate"]["cap_units"] += 1
    with pytest.raises(MB.MissionError):
        MB.MissionBudget.from_dict(raw)


def test_o2_transfers_in_kind_to_persons_count_on_the_owner_side_of_the_cap() -> None:
    verifier, supplier, payee, treasury = (throwaway_keypair().ss58_address for _ in range(4))
    book = _capped(cap=10 * TAO, claim=TAO)  # Welfare claims 1 of 10; the owner side has 9
    book.spend(5 * TAO, "mission:verifiers", verifier, "stipend-12", _ref(2), "2026-12-02", recipient_class=MB.RECIPIENT_VERIFIER)
    book.spend(3 * TAO, "mission:seeding", supplier, "anchor-12", _ref(3), "2026-12-03", recipient_class=MB.RECIPIENT_SUPPLIER)
    assert book.owner_side_headroom("2026-12") == TAO
    with pytest.raises(MB.MissionError, match="remainder of the shared cap"):
        book.convert(2 * TAO, "mission:judges", payee, "TAO", 1, "x-1", _ref(4), "2026-12-04", recipient_class=V)
    book.spend(40 * TAO, "mission:treasury", treasury, "weekly-12", _ref(5), "2026-12-05", recipient_class=MB.RECIPIENT_TREASURY)
    book.to_seed(10 * TAO, "seed-12", "2026-12-05")  # not a sale and not to a person: outside the cap
    month = book.month_summary("2026-12")
    assert month["in_kind_to_persons_units"] == 8 * TAO and month["released_to_market_units"] == 8 * TAO
    assert month["month_cap_units"] == 10 * TAO and month["owner_side_headroom_units"] == TAO
    raw = json.loads(json.dumps(book.to_dict()))
    MB.MissionBudget.from_dict(raw)
    raw["shared_monthly_cap_units"] = 5 * TAO  # shrink the ceiling on paper: the in-kind transfers now break it
    with pytest.raises(MB.MissionError, match="exceed the shared cap"):
        MB.MissionBudget.from_dict(raw)


def test_o1_the_owner_linked_list_is_committed_and_a_paper_edit_fails() -> None:
    owner, giver, late, vendor = (throwaway_keypair().ss58_address for _ in range(4))
    book = MB.MissionBudget(NETUID, owner_linked=[owner], contributors=[giver], shared_monthly_cap_units=50 * TAO)
    book.receive(100 * TAO, _ref(1), "2026-12-01")
    with pytest.raises(MB.MissionError, match="commit the owner-linked list"):
        book.spend(TAO, "mission:treasury", vendor, "x-0", _ref(2), "2026-12-02", recipient_class=MB.RECIPIENT_TREASURY)
    first = book.commit_owner_linked("2026-12-01")
    assert first.gate["count"] == 2 and first.gate["removed"] == [] and first.gate["list_sha256"] == MB.owner_linked_sha256([owner, giver])
    with pytest.raises(MB.MissionError, match="has not changed"):
        book.commit_owner_linked("2026-12-01")
    _ready(book)
    book.add_owner_linked([late])
    with pytest.raises(MB.MissionError, match="commit the owner-linked list"):
        book.spend(TAO, "mission:infrastructure", vendor, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    book.commit_owner_linked("2026-12-02")
    _gate(book, "2026-12-02")  # final pass (an owner ruling): no alpha to a person before the sales gate
    book.spend(TAO, "mission:infrastructure", vendor, "x-1", _ref(2), "2026-12-02", recipient_class=V)
    book.remove_owner_linked([late])  # a removal is allowed, and it shows
    book.commit_owner_linked("2026-12-03")
    month = book.month_summary("2026-12")
    assert month["owner_linked_removals_this_month"] == 1 and len(month["owner_linked_list_changes"]) == 3
    assert month["owner_linked_list_sha256"] == MB.owner_linked_sha256([owner, giver])
    sealed = S.parse(book.sealed_head(throwaway_keypair()))
    assert sealed.record()["owner_linked_list_sha256"] == MB.owner_linked_sha256([owner, giver])
    assert sealed.record()["last_cap"]["month"] == "2026-12"
    raw = json.loads(json.dumps(book.to_dict()))
    assert MB.MissionBudget.from_dict(raw).owner_linked == book.owner_linked
    raw["owner_linked"] = []  # quietly drop a listed person from the published file
    with pytest.raises(MB.MissionError, match="differs from the last committed list"):
        MB.MissionBudget.from_dict(raw)


def test_o3_the_shared_cap_check_covers_both_sides_welfare_first() -> None:
    from roa.economy import salescap as SC

    assert SC.month_problems(cap_units=100, welfare_claim_units=40, welfare_converted_units=40, owner_side_units=60) == []
    assert SC.month_problems(cap_units=100, welfare_claim_units=40, welfare_converted_units=41, owner_side_units=0)
    assert SC.month_problems(cap_units=100, welfare_claim_units=40, welfare_converted_units=0, owner_side_units=61)
    assert SC.month_problems(cap_units=100, welfare_claim_units=101, welfare_converted_units=0, owner_side_units=0)
    assert SC.month_problems(cap_units=100, welfare_claim_units=None, welfare_converted_units=0, owner_side_units=1)


# ---------------------------------------------------------------- final pass: owner decisions an owner ruling a and f (2026-11-13)


def test_6039_f_no_alpha_is_paid_to_a_person_before_the_sales_gate() -> None:
    verifier, supplier, vendor, treasury = (throwaway_keypair().ss58_address for _ in range(4))
    book = _book(gate=False)
    for who, purpose, klass in ((verifier, "mission:verifiers", MB.RECIPIENT_VERIFIER), (supplier, "mission:seeding", MB.RECIPIENT_SUPPLIER),
                                (vendor, "mission:infrastructure", MB.RECIPIENT_VENDOR)):  # fmt: skip
        with pytest.raises(MB.MissionError, match="sales gate"):
            book.spend(TAO, purpose, who, "x-person", _ref(2), "2026-12-02", recipient_class=klass)
    with pytest.raises(MB.MissionError, match="sales gate"):  # the seed budget pays persons in alpha
        book.to_seed(TAO, "seed-budget-2026-12", "2026-12-02")
    book.spend(5 * TAO, "mission:treasury", treasury, "weekly-12", _ref(3), "2026-12-02", recipient_class=MB.RECIPIENT_TREASURY)
    assert book.balance == 95 * TAO and book.month_summary("2026-12")["in_kind_to_persons_units"] == 0
    _gate(book, "2026-12-03")
    book.spend(TAO, "mission:verifiers", verifier, "stipend-12", _ref(4), "2026-12-03", recipient_class=MB.RECIPIENT_VERIFIER)
    book.to_seed(TAO, "seed-budget-2026-12", "2026-12-03")
    book.verify()
    # past the checks of spend() and to_seed(): verify() still refuses a payment to a person, or a move to the
    # seed budget, that comes before the sales gate
    forged = _book(gate=False)
    forged._post(MB.KIND_SPEND, TAO, "2026-12-02", purpose="mission:verifiers", recipient=verifier, decision="x-forged",
                 chain=_ref(7), recipient_class=MB.RECIPIENT_VERIFIER)  # fmt: skip
    with pytest.raises(MB.MissionError, match="before the sales gate"):
        forged.verify()
    seeded = _book(gate=False)
    seeded._post(MB.KIND_TO_SEED, TAO, "2026-12-02", purpose="mission:seeding", decision="x-forged", recipient_class=MB.RECIPIENT_SEED_BUDGET)
    with pytest.raises(MB.MissionError, match="before the sales gate"):
        seeded.verify()


def test_6039_a_the_sales_gate_names_the_mission_key_testnet_evidence() -> None:
    book = _book(gate=False)
    with pytest.raises(TypeError):  # keyword-only and required: no gate without the T18a evidence
        book.open_sales_gate(MB.purposes_sha256(), SHA_A, SHA_B, "owner-ok-1", "2026-12-02")
    with pytest.raises(MB.MissionError, match="mission-key testnet evidence"):
        book.open_sales_gate(MB.purposes_sha256(), SHA_A, SHA_B, "owner-ok-1", "2026-12-02", mission_key_test_sha256="not-a-hash")
    entry = _gate(book, "2026-12-02")
    assert entry.gate["mission_key_test_sha256"] == SHA_C and book.sales_gate_open()
    raw = json.loads(json.dumps(book.to_dict()))
    assert raw["schema"] == "roa.mission-budget/4"
    assert MB.MissionBudget.from_dict(raw).sales_gate()["mission_key_test_sha256"] == SHA_C
    assert "mission key" in MB.__doc__ and "#6039" in MB.__doc__


# ---------------------------------------------------------------- the Treasury's book (v2)


def test_double_entry_book_records_owner_emission_into_the_mission_account_only() -> None:
    from test_treasury import BLOCK, T as TIME, _tao
    from roa.treasury.ledger import Ledger, LedgerError, record_income, record_payment, record_swap, record_transfer

    ledger = Ledger()
    common = dict(price=_tao(), authority="A3", signer_role="Owner", wallet_role="owner coldkey")
    with pytest.raises(LedgerError, match="mission"):
        record_income(ledger, time=TIME, asset_account="assets:treasury:alpha-liquid", income_account="income:owner-emission",
                      asset="ALPHA", units="10", block=BLOCK, **common)  # fmt: skip
    record_income(ledger, time=TIME, asset_account="assets:mission:alpha", income_account="income:owner-emission",
                  asset="ALPHA", units="10", block=BLOCK, **common)  # fmt: skip
    with pytest.raises(LedgerError, match="never sold"):
        record_swap(ledger, time="2026-12-02T10:31:00Z", pay_account="assets:mission:alpha", pay_asset="ALPHA",
                    pay_units="1", receive_account="assets:treasury:tao", receive_asset="TAO", receive_units="0.01", **common)  # fmt: skip
    with pytest.raises(LedgerError, match="never sold"):
        record_transfer(ledger, time="2026-12-02T10:40:00Z", from_account="assets:mission:alpha",
                        to_account="assets:treasury:alpha-liquid", asset="ALPHA", units="1", **common)  # fmt: skip
    record_income(ledger, time="2026-12-02T11:00:00Z", asset_account="assets:treasury:tao", income_account="income:revenue",
                  asset="TAO", units="1", block=BLOCK, **common)  # fmt: skip
    with pytest.raises(LedgerError, match="owner emission only"):
        record_transfer(ledger, time="2026-12-02T11:10:00Z", from_account="assets:treasury:tao",
                        to_account="assets:mission:alpha", asset="TAO", units="1", **common)  # fmt: skip
    assert ledger.verify()
