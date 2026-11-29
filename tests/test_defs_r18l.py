"""DEFS r18l: an owner ruling (Q5) and the r18k audit notes (review M1, L1-L4; review L; review L).

Ruling an owner ruling, as recorded: "a LIVE (mainnet) start refuses a network file from outside the repo's own config/networks
folder; every start records the file real path + sha256 and the daily report shows them; the 615 runner passes the
repo's own test-615.json (not a copy); tests keep temp files for non-live starts only".

r18k read any path the caller named (review V18K M1: well formed, not where it came from), recorded nothing, and put the
loader's text (with the full path) in its refusal. r18l: the file is read from its REAL path (symlinks followed); a
live start takes it only from the repo's own config/networks folder; the real path and the sha256 of the bytes read
are recorded and shown in the daily report; a loader refusal names the error type and the file's own name only.

Every name imported at module level exists on r18k, so a must-fail run on r18k fails per test, not at import.

    1  MUST-FAIL on r18k: a live start on a byte-identical COPY of test-615.json is refused; the repo's own file starts
    2  MUST-FAIL on r18k: the folder rule is by real path: a symlink in the folder to a file outside is refused live;
       a symlink elsewhere to the repo's own file is taken, and the real path is what is recorded
    3  MUST-FAIL on r18k: every start records real path + sha256; the daily report shows them
    4  MUST-FAIL on r18k: a loader refusal is short: error type and file name, never the folder or the loader's text
    5  COVERAGE (pass on r18k too): name-vs-file mismatch, wrong subnet with the right signer, the mainnet file, and
       one LOCAL_NETWORKS test for local testing
    6  CONTROL (passes on r18k too): a NON-live start keeps taking a temp file and may be funded
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from _eco_util import NETUID, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import networks as NW
from test_defs_j1_j7 import _decision, _network_file, _network_path
from test_defs_r18h import TESTNET_COUNCIL, _live_kw
from test_defs_r18k import _bare, _named, _write

NETWORK_FILES = Path(__file__).resolve().parents[1] / "config" / "networks"
SHIPPED_615 = NETWORK_FILES / "test-615.json"


def _live615(tmp_path, **over):
    """The settings of a live start on testnet 615 with the repo's own file's subnet and Council signer, on a fresh
    world and Desk file of its own (no network file yet: each test names the one it means)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    world = make_world()
    kw = _live_kw(world, tmp_path, netuid=615, held_lock_signer=TESTNET_COUNCIL,
                  category_decision=_decision(world, DEF.CATEGORIES, netuid=615))
    kw.update(over)
    return world, kw


def _sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(Path(source).read_bytes())
    return str(target)


# ------------------------------------------------------------------ 1: live takes the repo's own file only

def test_r18l_1_a_live_start_refuses_a_copy_of_the_615_file_from_outside_the_repo_folder(tmp_path):
    """MUST-FAIL on r18k (an owner ruling: "a LIVE (mainnet) start refuses a network file from outside the repo's
    own config/networks folder"; "the 615 runner passes the repo's own test-615.json (not a copy)"; review V18K M1).
    The copy is byte for byte the repo's file. r18k: the live marketplace started on it. r18l: refused, nothing handed
    over; the repo's own file starts."""
    copy = _copy(SHIPPED_615, tmp_path / "copy" / "test-615.json")
    assert _sha256(copy) == _sha256(SHIPPED_615)
    world, kw = _live615(tmp_path / "a")
    old = world.ledger.gate.__self__
    with pytest.raises(M.MarketError, match="outside the repo's own config/networks folder"):
        M.Marketplace(**dict(kw, network_file=copy))  # r18k: started
    assert world.ledger.gate.__self__ is old
    _world, kw = _live615(tmp_path / "b")
    started = M.Marketplace(**dict(kw, network_file=str(SHIPPED_615)))
    assert started.funded_problems() == []


# ------------------------------------------------------------------ 2: by real path, symlinks followed

def test_r18l_2_the_folder_rule_follows_symlinks_both_ways(tmp_path, monkeypatch):
    """MUST-FAIL on r18k (an owner ruling; brief: "resolve real paths; symlinks out of the folder refused for
    live"). r18k has no folder rule (monkeypatch of M.NETWORKS_DIR raises AttributeError there) and no record.
    a. The folder is pointed at a test folder (the repo's own folder is never written by a test). A symlink IN the
       folder to a file OUTSIDE it is refused live; the real file in the folder starts.
    b. With the repo's own folder: a symlink elsewhere that points to the repo's test-615.json is taken, and the
       record names the REAL path (the repo file), not the link."""
    folder = tmp_path / "networks"
    inside = _copy(SHIPPED_615, folder / "test-615.json")
    outside = _copy(SHIPPED_615, tmp_path / "elsewhere" / "test-615.json")
    link = folder / "linked.json"
    os.symlink(outside, link)
    repo_folder = M.NETWORKS_DIR
    monkeypatch.setattr(M, "NETWORKS_DIR", os.path.realpath(folder))
    _world, kw = _live615(tmp_path / "a")
    with pytest.raises(M.MarketError, match="outside the repo's own config/networks folder"):
        M.Marketplace(**dict(kw, network_file=str(link)))
    _world, kw = _live615(tmp_path / "b")
    started = M.Marketplace(**dict(kw, network_file=inside))
    assert started.network_file_record()["real_path"] == os.path.realpath(inside)
    # b
    monkeypatch.setattr(M, "NETWORKS_DIR", repo_folder)
    assert repo_folder == os.path.realpath(NETWORK_FILES)
    pointer = tmp_path / "pointer" / "net.json"
    pointer.parent.mkdir(parents=True)
    os.symlink(SHIPPED_615, pointer)
    _world, kw = _live615(tmp_path / "c")
    linked = M.Marketplace(**dict(kw, network_file=str(pointer)))
    record = linked.network_file_record()
    assert record["real_path"] == os.path.realpath(SHIPPED_615) and record["in_repo_folder"] is True


# ------------------------------------------------------------------ 3: the record and the daily report

def test_r18l_3_every_start_records_the_real_path_and_sha256_and_the_daily_report_shows_them(tmp_path):
    """MUST-FAIL on r18k (an owner ruling: "every start records the file real path + sha256 and the daily report
    shows them"). r18k: no network_file_record(), no "network_file" in the daily report.
    A non-live start from a temp file, the repo's own file live, and an object start (no file read: None)."""
    signer = throwaway_keypair().ss58_address
    test = make_world()
    path = _network_path(netuid=test.market._netuid, held_lock_signer=signer)
    named = _named(test, tmp_path / "n", signer, network_file=path)
    want = {"real_path": os.path.realpath(path), "sha256": _sha256(path), "in_repo_folder": False}
    assert named.network_file_record() == want
    assert named.daily_report()["network_file"] == want
    _world, kw = _live615(tmp_path / "live")
    live = M.Marketplace(**dict(kw, network_file=str(SHIPPED_615)))
    shown = live.daily_report()["network_file"]
    assert shown == {"real_path": os.path.realpath(SHIPPED_615), "sha256": _sha256(SHIPPED_615), "in_repo_folder": True}
    other = make_world()
    plain = _named(other, tmp_path / "o", signer,
                   network_config=_network_file(netuid=other.market._netuid, held_lock_signer=signer))
    assert plain.network_file_record() is None and plain.daily_report()["network_file"] is None


# ------------------------------------------------------------------ 4: a short loader refusal

def test_r18l_4_a_loader_refusal_names_the_error_type_and_the_file_name_only(tmp_path):
    """MUST-FAIL on r18k (review V18K L3). r18k: "(ConfigError: no network configuration at <full path>)" and the
    loader's own text (an unknown name it found). r18l: "(ConfigError; file <name>)", nothing more."""
    folder = tmp_path / "a-folder-the-error-must-not-name"
    folder.mkdir()
    (folder / "broken.json").write_text("{", encoding="utf-8")
    config = _network_file(netuid=NETUID, held_lock_signer=throwaway_keypair().ss58_address)
    unknown = _write(folder, config, name="network.json", private_key="x")
    for path, name in ((str(folder / "absent.json"), "absent.json"), (str(folder / "broken.json"), "broken.json"),
                       (unknown, "network.json")):
        with pytest.raises(M.MarketError) as refused:
            _bare(make_world(), netuid=NETUID, network="test", held_lock_signer=config.held_lock_signer,
                  network_file=path)
        text = str(refused.value)
        assert f"refused by the trusted loader (ConfigError; file {name})" in text  # r18k: the loader's text
        assert str(folder) not in text and "a-folder-the-error-must-not-name" not in text
        assert "private_key" not in text


# ------------------------------------------------------------------ 5: coverage

def test_r18l_5_coverage_the_name_and_the_file_must_agree(tmp_path):
    """COVERAGE (review V18K L4; passes on r18k too: the constructor's network check already refused it, no test
    pinned it). A marketplace named finney (live by its name) given the repo's test-615 file: refused as a file of
    another network."""
    _world, kw = _live615(tmp_path, network="finney")
    with pytest.raises(M.MarketError, match="is for another network than this marketplace's"):
        M.Marketplace(**dict(kw, network_file=str(SHIPPED_615)))


def test_r18l_5_coverage_the_615_file_starts_only_on_its_subnet_and_the_mainnet_file_names_nothing(tmp_path):
    """COVERAGE (review V18K L; passes on r18k too). test-615.json with its own Council address and another subnet:
    refused for the subnet. The repo's finney.json names no subnet and no signer, and a live finney start on it is
    refused for the subnet (the first check it fails)."""
    with pytest.raises(M.MarketError, match="another subnet"):
        _bare(make_world(), netuid=616, network="test", held_lock_signer=TESTNET_COUNCIL,
              network_file=str(SHIPPED_615))
    finney = NW.load_config(NETWORK_FILES / "finney.json")
    # FIX-N (an owner ruling): finney names no signer (written at deployment), still no subnet
    assert finney.netuid is None and finney.held_lock_signer is None
    kw = _live_kw(make_world(), tmp_path, network="finney")
    with pytest.raises(M.MarketError, match="another subnet"):
        M.Marketplace(**dict(kw, network_file=str(NETWORK_FILES / "finney.json")))


def test_r18l_5_coverage_local_testing_is_one_local_networks_test(tmp_path):
    """COVERAGE (review V18K L1; passes on r18k too: the two tests agreed on every input). The local file read by the
    marketplace itself is local testing (never funded, not structural); the same local file handed in as an object
    is not local testing (structural); a marketplace with no network name is local testing."""
    local = NW.load_config(NETWORK_FILES / "local.json")
    read = _named(make_world(), tmp_path / "r", None, network="local",
                  network_file=_write(tmp_path / "loc", local, held_lock_signer=None,
                                     held_lock_signer_key_type=None))  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
    assert read._local_testing() is True
    handed = _named(make_world(), tmp_path / "h", local.held_lock_signer, network="local", network_config=local)
    assert handed._local_testing() is False
    assert None in M.LOCAL_NETWORKS and "local" in M.LOCAL_NETWORKS


# ------------------------------------------------------------------ 6: control

def test_r18l_6_control_a_non_live_start_still_takes_a_temp_file_and_may_be_funded(tmp_path):
    """CONTROL (an owner ruling: "tests keep temp files for non-live starts only"; passes on r18k too). A named,
    not live, testnet marketplace read from a temp file: funded once migrated and durable, as in r18k."""
    test = make_world()
    signer = throwaway_keypair().ss58_address
    named = _named(test, tmp_path, signer,
                   network_file=_network_path(netuid=test.market._netuid, held_lock_signer=signer))
    assert named.funded_problems() == []
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger.json"))
    named.require_funded_start()
