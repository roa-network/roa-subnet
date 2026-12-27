"""DEFS r18k: an owner ruling ("funded start loads the network file itself through the trusted loader") and
the r18j audit notes (review M2, L1, L2; review L4; review L3, L4; review M; review L).

r18j took a network file OBJECT the caller had already loaded (network_config, possibly replaced field by field) as
the funded trust boundary, and exempted every non-live marketplace NAMED "local" from the funded check by its label.
r18k: the marketplace reads the file ITSELF from its path (network_file) with roa.economy.networks.load_config; only
that start may hold funds and only that start is taken live. An object stays an unfunded test path. Named local
testing is recognised from the local file the marketplace read (an owner ruling).

Every name imported at module level exists on r18j, so a must-fail run on r18j fails per test, not at import. Tests
that use the new network_file keyword fail on r18j with TypeError (no such keyword): said in each docstring.

    1  MUST-FAIL on r18j: a caller-loaded object is never funded, never live; a marketplace named "local" without the
       local file lists the funded problem
    2  MUST-FAIL on r18j (TypeError): the trusted-loader start; the shipped 615 and mainnet files stay fail-closed
    3  CONTROL: the repair calls and the reads work under a structural problem, the ledger book unchanged
    4  COVERAGE: withdrawal, transfer, conversion, spend, bond and deposit are refused with the exact reason;
       MUST-FAIL on r18j: the fail-closed reason names both rulings
    5  MUST-FAIL on r18j: the collision list is read once per ledger entry
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _eco_util import NETUID, TAO, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from test_defs_j1_j7 import (
    _cold_restart_council,
    _decision,
    _desk,
    _disk_world,
    _held_decision,
    _lock_record,
    _migrated_held_lock,
    _network_file,
    _write_desk,
)
from test_defs_r18h import TESTNET_COUNCIL, _bytes, _live_kw, _testnet
from test_defs_r18j import _named_world

NETWORK_FILES = Path(__file__).resolve().parents[1] / "config" / "networks"
PROBLEM = "a structural problem put in place by the test"
REASON = ("the marketplace lists 1 structural problem(s) (daily report: structural_problems); no money moves until "
          "they are repaired (owner rulings #11028, #11204)")


def _write(directory, config, name="network.json", **extra):
    """The network file `config` (plus raw names in extra) written into directory; returns its path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(dict(config.to_dict(), **extra)), encoding="utf-8")
    return str(path)


def _named(world, tmp_path, signer, network="test", **over):
    """A non-live marketplace on a named network on the world's ledger, with its own Desk file."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         desk_counter_path=str(tmp_path / "desk.json"), network=network, held_lock_signer=signer,
                         **over)


def _bare(world, **over):
    """A marketplace with no Desk file and no category decision (only the network checks of the start matter)."""
    return M.Marketplace(params=world.params, members=world.members, ledger=world.ledger, oracle=world.oracle,
                         desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32, **over)


def _structural(monkeypatch):
    monkeypatch.setattr(M.Marketplace, "_structural_problems", lambda self: [PROBLEM])


# ------------------------------------------------------------------ 1: an object the caller loaded is never funded

def test_r18k_1_a_network_file_object_handed_in_by_the_caller_is_never_funded(tmp_path):
    """MUST-FAIL on r18j (an owner ruling; review V18I H2). A testnet marketplace, migrated, durable ledger, built
    from a network file OBJECT the caller loaded and replaced (network_config). r18j: funded_problems() == [] and
    require_funded_start() passed its funded part. r18k: listed as a funded and structural problem, refused."""
    test = make_world()
    signer = throwaway_keypair().ss58_address
    named = _named(test, tmp_path, signer,
                   network_config=_network_file(netuid=test.market._netuid, held_lock_signer=signer))
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger.json"))
    assert any("trusted loader" in text for text in named.funded_problems())  # r18j: []
    assert any("trusted loader" in text for text in named._structural_problems())
    with pytest.raises(M.MarketError, match="trusted loader"):
        named.require_funded_start()


def test_r18k_1_a_live_marketplace_does_not_start_on_a_network_file_object(tmp_path):
    """MUST-FAIL on r18j (an owner ruling). r18j: a live marketplace started on a config object
    the caller handed in. r18k: a live start takes only the file it reads itself; nothing is handed over."""
    world = make_world()
    kw = _live_kw(world, tmp_path)
    kw["network_config"] = _network_file(netuid=NETUID, held_lock_signer=kw["held_lock_signer"])
    old = world.ledger.gate.__self__
    with pytest.raises(M.MarketError, match="live start without its network file"):
        M.Marketplace(**kw)  # r18j: started
    assert world.ledger.gate.__self__ is old


def test_r18k_1_a_marketplace_named_local_without_the_local_file_is_not_local_testing(tmp_path):
    """MUST-FAIL on r18j (an owner ruling: "local testing recognised by giving the service only the local
    network file (no separate switch)"; review V18I H2). A non-live marketplace named "local", built with no network
    file at all. r18j: exempt by its label, no structural problem, deposits taken. r18k: the missing file is a
    structural problem and the ledger takes no entry."""
    test = make_world()
    named = _named(test, tmp_path, None, network="local")
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger.json"))
    assert any("not built from its network file" in text for text in named._structural_problems())  # r18j: []
    book = _bytes(str(tmp_path / "ledger.json"))
    with pytest.raises(E.EscrowError, match="#11204"):
        test.fund("ann", 1)
    assert _bytes(str(tmp_path / "ledger.json")) == book


# ------------------------------------------------------------------ 2: the trusted-loader start

def test_r18k_2_the_marketplace_reads_its_network_file_itself_and_that_start_is_funded(tmp_path):
    """MUST-FAIL on r18j: TypeError, r18j has no network_file keyword (no start reads its own file). r18k: built from
    the PATH, the marketplace reads the file through the trusted loader; migrated and durable, the funded start
    passes and a job is locked. A file the loader refuses (an unknown name, a missing file) and a file given beside
    an object refuse the start, nothing handed over. The local file read by the marketplace is local testing: listed
    as never funded, not a structural problem."""
    test = make_world()
    signer = throwaway_keypair().ss58_address
    config = _network_file(netuid=test.market._netuid, held_lock_signer=signer)
    path = _write(tmp_path / "net", config)
    old = test.ledger.gate.__self__
    for bad in (dict(network_file=_write(tmp_path / "bad", config, private_key="x")),
                dict(network_file=str(tmp_path / "net" / "absent.json")),
                dict(network_file=path, network_config=config)):
        with pytest.raises(M.MarketError):
            _named(test, tmp_path, signer, **bad)
        assert test.ledger.gate.__self__ is old
    named = _named(test, tmp_path, signer, network_file=path)
    assert named.funded_problems() == []
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger.json"))
    named.require_funded_start()
    test.fund("ann", 10)
    assert named.post_job(test.job("ann", "job-1", 1)) == "job-1" and test.ledger.job_locked("job-1") is not None
    local = _named(make_world(), tmp_path / "local", None, network="local",
                   network_file=_write(tmp_path / "loc", NW.load_config(NETWORK_FILES / "local.json"),
                                       held_lock_signer=None, held_lock_signer_key_type=None))  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
    assert any("local test file" in text for text in local.funded_problems())
    assert not any("local test file" in text for text in local._structural_problems())  # local testing (an owner ruling)


def test_r18k_2_the_shipped_615_and_mainnet_files_stay_fail_closed(tmp_path):
    """MUST-FAIL on r18j: TypeError, no network_file keyword. r18k: the shipped files read by the marketplace itself.
    test-615.json starts only for subnet 615 with the Council address it names (any other signer, or none, is
    refused); the plain testnet file and the mainnet file name no signer and no subnet: refused."""
    shipped = str(NETWORK_FILES / "test-615.json")
    for signer in (throwaway_keypair().ss58_address, None):
        with pytest.raises(M.MarketError):
            _bare(make_world(), netuid=615, network="test", held_lock_signer=signer, network_file=shipped)
    started = _bare(make_world(), netuid=615, network="test", held_lock_signer=TESTNET_COUNCIL, network_file=shipped)
    assert started.funded_problems() == []
    with pytest.raises(M.MarketError):
        _bare(make_world(), netuid=NETUID, network="test", held_lock_signer=throwaway_keypair().ss58_address,
              network_file=str(NETWORK_FILES / "test.json"))
    kw = _live_kw(make_world(), tmp_path, network="finney")
    with pytest.raises(M.MarketError):
        M.Marketplace(**dict(kw, network_file=str(NETWORK_FILES / "finney.json")))


# ------------------------------------------------------------------ 3: repairs and reads under a structural problem

def test_r18k_3_control_the_repair_calls_and_the_reads_work_while_frozen_and_the_book_is_unchanged(tmp_path, monkeypatch):
    """CONTROL (review V18J M2; passes on r18j too: these calls make no ledger entry there either; pinned so that a
    later change cannot freeze the repair that clears a freeze). Each repair runs while a structural problem is
    listed and the ledger takes no entry; the ledger file is byte for byte the same afterwards.
    a. migrate_legacy_desk on a Desk file that lost its migration mark (a real structural problem): cleared.
    b. reconcile_open_locks on a lock whose recovery record is gone (a real structural problem): cleared.
    c. reconcile_held_proof of an r17 refund, under an injected structural problem; plus the reads."""
    council = throwaway_keypair()
    # a
    world, desk, ledger = _disk_world(tmp_path / "a")
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    data = _desk(desk)
    data.pop(M.DESK_SCHEMA_KEY, None)
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert any("not migrated" in text for text in world.market._structural_problems())
    book = _bytes(ledger)
    with pytest.raises(E.EscrowError):
        world.fund("bob", 1)  # frozen
    assert "structural_problems" in world.market.daily_report()
    world.market.migrate_legacy_desk()
    assert world.market._structural_problems() == [] and _bytes(ledger) == book
    # b
    world, desk, ledger = _disk_world(tmp_path / "b")
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    world = _cold_restart_council(world, desk, ledger, council)
    if world.market._desk_schema is None:
        world.market.migrate_legacy_desk()
    data = _desk(desk)
    data[M.LOCK_DUE_KEY].pop("job-o")
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert any("no recovery record" in text for text in world.market._structural_problems())
    book = _bytes(ledger)
    assert world.market.reconcile_open_locks({"job-o": {"deadline_utc": deadline, "never_delivered": True}}) == ["job-o"]
    assert world.market._structural_problems() == [] and _bytes(ledger) == book
    # c
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path / "c")
    held = _lock_record(desk, "job-o")
    world.clock.now = M.add_hours(deadline, 25)
    world.ledger.refund("job-o", note=M.HELD_REFUND_NOTE_R17)  # what the r17 sweep entered (unnamed: not gated)
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    world.clock.now = M.add_hours(deadline, 30)
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o",
                            decided_utc=M.add_hours(deadline, 24))
    _structural(monkeypatch)
    book, entries = _bytes(ledger), len(world.ledger.entries)
    world.market.reconcile_held_proof("job-o", signed, held)
    assert world.market.held_refund_problems() == []
    assert "structural_problems" in world.market.daily_report()
    world.market.activation_problems()
    world.ledger.balance(E.party(world.addr("ann")), "TAO")
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book


# ------------------------------------------------------------------ 4: every entry kind, the exact reason, fail closed

_KINDS = {
    E.KIND_DEPOSIT: lambda w: w.ledger.deposit(E.party(w.addr("bob")), "TAO", TAO, w.ref()),
    E.KIND_WITHDRAW_REQUEST: lambda w: w.ledger.request_withdrawal(w.addr("ann"), "TAO", TAO),
    E.KIND_TRANSFER: lambda w: w.ledger.transfer(E.TREASURY_MAIN, E.TREASURY_SEED, "TAO", TAO, "a test decision"),
    E.KIND_CONVERT: lambda w: w.ledger.record_conversion(E.TREASURY_MAIN, "TAO", TAO, "ALPHA:77", 2 * TAO, w.ref()),
    E.KIND_SPEND: lambda w: w.ledger.spend(E.TREASURY_MAIN, "TAO", TAO, w.ref(), "hosting", "a test decision"),
    E.KIND_BOND_POST: lambda w: w.ledger.post_bond(w.addr("ann"), "TAO", TAO),
    E.KIND_BOND_RETURN: lambda w: w.ledger.return_bond(w.addr("dee"), "TAO", TAO),
}


def _funded_named_world(tmp_path):
    world, _desk_path, ledger = _named_world(tmp_path)
    world.fund("ann", 10)
    world.fund("dee", 10)
    world.ledger.post_bond(world.addr("dee"), "TAO", 2 * TAO)
    world.ledger.deposit(E.TREASURY_MAIN, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    return world, ledger


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_r18k_4_every_entry_kind_is_refused_with_the_exact_reason_and_the_book_is_unchanged(tmp_path, monkeypatch, kind):
    """COVERAGE (an owner ruling: "a structural problem freezes ALL money moves incl. deposits, withdrawals,
    transfers, conversions and spends"; review V18J L2, review V18J L, review V18J L4). Passes on r18j too: its gate
    already refused every kind, but only the deposit was tested. Each kind is refused by the ledger's own error with
    the whole reason (the count and both rulings, never the problem text); the ledger file is unchanged."""
    world, ledger = _funded_named_world(tmp_path)
    _structural(monkeypatch)
    book, entries = _bytes(ledger), len(world.ledger.entries)
    with pytest.raises(E.EscrowError) as refused:
        _KINDS[kind](world)
    assert f"no entry ({kind}) is taken: {REASON}" in str(refused.value)
    assert PROBLEM not in str(refused.value)
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book


def test_r18k_4_a_structural_check_that_cannot_be_read_refuses_and_names_both_rulings(tmp_path, monkeypatch):
    """MUST-FAIL on r18j (review V18J L: r18j's fail-closed reason said "no money of a job moves (owner
    ruling)" for every kind, a deposit too). r18k: "no money moves (an owner ruling)"; the
    exception's own text (it may name a file) is not repeated, only its type."""
    world, ledger = _funded_named_world(tmp_path)

    def unreadable(self):
        raise RuntimeError("a text that names a file")
    monkeypatch.setattr(M.Marketplace, "_structural_problems", unreadable)
    book = _bytes(ledger)
    with pytest.raises(E.EscrowError) as refused:
        world.fund("bob", 1)
    text = str(refused.value)
    assert "could not be read; no money moves (owner rulings #11028, #11204): RuntimeError" in text  # r18j: not so
    assert "names a file" not in text and _bytes(ledger) == book


# ------------------------------------------------------------------ 5: one collision read per entry

def test_r18k_5_the_collision_list_is_read_once_per_ledger_entry(tmp_path, monkeypatch):
    """MUST-FAIL on r18j (review V18J L4). r18j read the collision list twice per entry on a named marketplace (once
    in the gate, once again in _structural_head through the structural list). r18k: once; the deposit is taken."""
    world, _ledger = _funded_named_world(tmp_path)
    real, calls = M.Marketplace._store_collisions, []

    def counted(self):
        calls.append(1)
        return real(self)
    monkeypatch.setattr(M.Marketplace, "_store_collisions", counted)
    world.fund("bob", 1)
    assert len(calls) == 1  # r18j: 2
    assert world.market._structural_problems() == [] and len(calls) == 2  # outside the gate it is read as before
