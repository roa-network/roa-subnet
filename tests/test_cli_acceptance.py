"""Acceptance tests A1 to A20 of docs/14-QUICKSTART-ONE-COMMAND.md, section 9.

Each test carries its number from the specification in its name. They run the
simulation ("--mode sim"). The private chain in Docker cannot be started in this
build, because no chain image digest is pinned yet; A19 needs that chain and is
skipped, with the reason. Where a test needs a hostile node, a simulated chain is
made to answer like one.
"""

from __future__ import annotations

import dataclasses
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from roa.cli import accounts, chains, checks, demo, gazette
from roa.cli import main as cli
from roa.cli.datadir import DataDir
from roa.cli.errors import EXIT_DECLINED, EXIT_DIFFERENT, EXIT_ERROR, EXIT_MISSING, EXIT_OK, EXIT_SAFETY, SafetyStop
from roa.common.config import MAINNET_GENESIS_HASH

NOW = datetime(2026, 11, 12, 18, 0, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]
DAYS = ["2026-11-12", "2026-11-13"]
SIM_BANNER = demo.BANNERS["sim"]


class Tty(io.StringIO):
    """A terminal whose user types the given lines."""

    def isatty(self) -> bool:
        return True


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def fetch(port: int, path: str, method: str = "GET") -> tuple[int, dict[str, str], str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path)
        response = connection.getresponse()
        return response.status, {name.lower(): value for name, value in response.getheaders()}, response.read().decode("utf-8")
    finally:
        connection.close()


def machine(home: Path, *, docker: bool = False) -> checks.Machine:
    """This machine, with the given home folder, and with or without Docker."""
    answer = (True, "Docker answers") if docker else (False, "Docker is not installed")
    return dataclasses.replace(
        checks.Machine(),
        system="Linux",
        python=(3, 12),
        home=home,
        docker=lambda: answer,
        disk_free=lambda _path: 100 * 2**30,
        memory_free=lambda: 8 * 2**30,
    )


def make_place(root: Path) -> SimpleNamespace:
    """A home folder with a wallet directory in it, and a work folder for the demo."""
    home = root / "home"
    wallet = home / ".bittensor" / "wallets" / "default"
    wallet.mkdir(parents=True)
    (wallet / "coldkey").write_text("decoy: no test may open this file\n", encoding="utf-8")
    work = root / "work"
    work.mkdir()
    return SimpleNamespace(home=home, work=work, data=work / "roa-demo", wallet=home / ".bittensor", environ={"HOME": str(home)})


@pytest.fixture
def place(tmp_path):
    return make_place(tmp_path)


def roa(place, *argv, stdin=None, environ=None, docker=False):
    """Run the roa command in this process. Returns (exit code, output, errors)."""
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [str(item) for item in argv],
        stdin=stdin if stdin is not None else io.StringIO(""),
        stdout=out,
        stderr=err,
        environ=place.environ if environ is None else environ,
        machine=machine(place.home, docker=docker),
        clock=lambda: NOW,
    )
    return code, out.getvalue(), err.getvalue()


def up_args(place, *more, port=None, mode="sim"):
    return ["up", "--mode", mode, "--no-browser", "--data-dir", place.data, "--port", port or free_port(), *more]


@pytest.fixture(scope="module")
def ran(tmp_path_factory):
    """One full run of the engine in the simulation: 16 citizens, 2 demo days, no server.

    Tests read what it left. A test that changes files works on its own copy.
    """
    root = tmp_path_factory.mktemp("ran")
    datadir = DataDir(root / "roa-demo")
    datadir.create()
    lines: list[str] = []
    run = demo.Demo(mode="sim", citizens=16, days=2, port=8787, datadir=datadir, say=lines.append, clock=lambda: NOW)
    run.run()
    return SimpleNamespace(run=run, datadir=datadir, lines=lines, driver=run.driver, accounts=run.accounts, root=root)


def published(datadir: DataDir, day: str, name: str = "gazette.json") -> dict:
    return json.loads((datadir.publish / "days" / day / name).read_text(encoding="utf-8"))


class PublicNetworkNode(chains.SimDriver):
    """A node that answers with the block-0 hash of the public network."""

    def genesis_hash(self):
        return MAINNET_GENESIS_HASH


class SilentNode(chains.SimDriver):
    """A node whose block 0 cannot be read: it gives nothing."""

    def genesis_hash(self):
        return None


class BrokenNode(chains.SimDriver):
    """A node whose block 0 cannot be read: the question fails."""

    def genesis_hash(self):
        raise ConnectionError("the node does not answer")


def hostile(monkeypatch, node_class):
    node = node_class()
    monkeypatch.setattr(demo, "make_driver", lambda mode, real_blocks=False: node)
    return node


def assert_nothing_was_signed(node, keys_before: int) -> None:
    assert accounts.made_count() == keys_before, "a key was made"
    assert node.signed_calls == 0
    assert node.chain.commitment_calls == [] and node.chain.weight_calls == []


# -- A1 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", checks.NETWORK_VARIABLES)
def test_a01_a_variable_that_points_at_a_public_network_stops_at_step_0(place, name):
    value = "finney" if name.endswith("NETWORK") else "wss://entrypoint-finney.opentensor.ai:443"
    keys = accounts.made_count()
    code, out, err = roa(place, *up_args(place, "--yes"), environ={**place.environ, name: value})
    assert code == EXIT_SAFETY
    assert name in err and "S2" in err
    assert "Step 1" not in out and "Continue?" not in out
    assert not place.data.exists() and accounts.made_count() == keys


def test_a01_a_variable_that_names_this_machine_does_not_stop_step_0(place):
    code, out, err = roa(place, *up_args(place), environ={**place.environ, "BT_CHAIN_ENDPOINT": "ws://127.0.0.1:9944"})
    assert code == EXIT_DECLINED and "Step 0 passed" in out  # it went on to the question; nobody answered


# -- A2 -----------------------------------------------------------------------------------


def test_a02_a_node_with_the_public_networks_block_0_hash_stops_before_any_signed_call(place, monkeypatch):
    node = hostile(monkeypatch, PublicNetworkNode)
    keys = accounts.made_count()
    code, out, err = roa(place, *up_args(place, "--yes"))
    assert code == EXIT_SAFETY and "S2" in err and "public" in err
    assert "Step 2" in out and "Step 3" not in out
    assert_nothing_was_signed(node, keys)
    assert not (place.data / "run.json").exists() and not (place.data / "addresses.json").exists()


def test_a02_the_write_guard_refuses_too_should_the_first_check_ever_be_skipped(place):
    from roa.common.chain import ACTION_SET_COMMITMENT, ACTION_SET_WEIGHTS

    datadir = DataDir(place.data)
    datadir.create()
    node = PublicNetworkNode()
    run = demo.Demo(mode="sim", citizens=13, days=1, port=8787, datadir=datadir, say=lambda _line: None, clock=lambda: NOW, driver=node)
    node.start()
    run.make_accounts()
    run.netuid = chains.DEMO_NETUID
    for action in (ACTION_SET_COMMITMENT, ACTION_SET_WEIGHTS):
        with pytest.raises(SafetyStop):
            run._permit(action, "operator")
    assert node.chain.commitment_calls == [] and node.chain.weight_calls == []


# -- A3 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("node_class", [SilentNode, BrokenNode])
def test_a03_an_unreadable_block_0_stops_the_program(place, monkeypatch, node_class):
    node = hostile(monkeypatch, node_class)
    keys = accounts.made_count()
    code, out, err = roa(place, *up_args(place, "--yes"))
    assert code == EXIT_SAFETY and "S2" in err
    assert "Step 3" not in out
    assert_nothing_was_signed(node, keys)


# -- A5 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["n\n", "\n", "no\n", "maybe\n", ""])
def test_a05_an_answer_that_is_not_yes_starts_nothing(place, typed):
    keys = accounts.made_count()
    code, out, err = roa(place, *up_args(place), stdin=Tty(typed))
    assert code == EXIT_DECLINED
    assert "Continue? [y/N]" in out and "Step 2" not in out
    assert accounts.made_count() == keys and not place.data.exists()


def test_a05_without_a_terminal_and_without_yes_the_command_is_declined(place):
    keys = accounts.made_count()
    code, out, err = roa(place, *up_args(place), stdin=io.StringIO("y\n"))  # a pipe, not a terminal
    assert code == EXIT_DECLINED and "no terminal" in err
    assert accounts.made_count() == keys and not place.data.exists()


# -- A4 and A17: one full run in its own process, every file and socket event recorded ----

WATCH_SCRIPT = '''
import json, os, sys

record_path, argv = sys.argv[1], sys.argv[2:]
files, sockets, busy = [], [], [False]


def hook(event, args):
    if busy[0]:
        return
    busy[0] = True
    try:
        if event.startswith("socket."):
            sockets.append([event, repr([item for item in args if not hasattr(item, "fileno")])])
        elif event == "open" or event.startswith(("os.", "shutil.", "glob.", "pathlib.", "sqlite3.")):
            for value in args[:2]:
                if isinstance(value, (str, bytes, os.PathLike)):
                    files.append([event, os.path.abspath(os.fsdecode(value))])
    except Exception as exc:
        files.append(["hook-error", repr(exc)])
    finally:
        busy[0] = False


sys.addaudithook(hook)
from roa.cli.main import main

code = main(argv)
with open(record_path, "w", encoding="utf-8") as handle:
    json.dump({"code": code, "files": files, "sockets": sockets}, handle)
'''


def inside(path: str, folder: Path) -> bool:
    real, base = os.path.realpath(path), os.path.realpath(folder)
    return real == base or real.startswith(base + os.sep)


@pytest.fixture(scope="module")
def watched(tmp_path_factory):
    """A full run in the foreground, in its own process, stopped by "roa down" from here.

    The process records every audited file event and every socket event of the whole
    program, imports included. Two wallet directories exist and must stay untouched:
    the default one under the home folder and one named by BT_WALLET_PATH.
    """
    root = tmp_path_factory.mktemp("watched")
    place = make_place(root)
    other_wallets = root / "other-wallets"
    (other_wallets / "default").mkdir(parents=True)
    (other_wallets / "default" / "coldkey").write_text("decoy\n", encoding="utf-8")
    place.environ["BT_WALLET_PATH"] = str(other_wallets)
    script, record, port = root / "watch.py", root / "record.json", free_port()
    script.write_text(WATCH_SCRIPT, encoding="utf-8")
    environ = {**place.environ, "PYTHONPATH": str(ROOT), "PATH": os.environ.get("PATH", "")}
    argv = [sys.executable, str(script), str(record), "up", "--mode", "sim", "--yes", "--no-browser", "--data-dir", str(place.data), "--port", str(port)]
    process = subprocess.Popen(argv, cwd=str(place.work), env=environ, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        live, deadline = None, time.monotonic() + 120
        while live is None and time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.2)
            if (place.data / "run.json").exists():
                live = demo.running(DataDir(place.data))
        if live is None:
            process.kill()
            pytest.fail(f"the demo did not come up: {process.communicate()}")
        page = fetch(port, "/")
        down = roa(place, "down", "--data-dir", place.data)
        stdout, stderr = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    return SimpleNamespace(place=place, wallets=[place.wallet, other_wallets], port=port, page=page, down=down, stdout=stdout, stderr=stderr, record=json.loads(record.read_text(encoding="utf-8")))


def test_a04_nothing_under_a_wallet_directory_is_opened_during_a_full_run(watched):
    assert watched.record["code"] == EXIT_OK, watched.stderr
    files = watched.record["files"]
    assert not [entry for entry in files if entry[0] == "hook-error"]
    touched = [entry for entry in files if any(inside(entry[1], wallet) for wallet in watched.wallets)]
    assert touched == []
    # the watch did see the program work: its own data directory is full of events
    assert sum(1 for _event, path in files if inside(path, watched.place.data)) > 50
    for wallet in watched.wallets:
        assert sorted(item.name for item in wallet.rglob("*") if item.is_file()) == ["coldkey"]


def test_a17_no_connection_leaves_the_machine_during_a_full_run(watched):
    events = watched.record["sockets"]
    binds = [detail for event, detail in events if event == "socket.bind"]
    assert binds and all("'127.0.0.1'" in detail for detail in binds)
    reached = [(event, detail) for event, detail in events if event in ("socket.connect", "socket.sendto", "socket.sendmsg")]
    assert [item for item in reached if "'127.0.0.1'" not in item[1]] == []
    asked = [(event, detail) for event, detail in events if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo")]
    assert [item for item in asked if "127.0.0.1" not in item[1] and "localhost" not in item[1]] == []
    # the page was served while the program ran, with the banner, and "roa down" stopped it
    status, headers, body = watched.page
    assert status == 200 and SIM_BANNER in body
    assert watched.down[0] == EXIT_OK and not port_open(watched.port)
    assert "Stopped by 'roa down'" in watched.stdout


# -- A6 and A14 ---------------------------------------------------------------------------


def test_a06_a14_up_twice_gives_one_demo_and_down_leaves_nothing(place, monkeypatch):
    reached: list = []
    real_connect = socket.socket.connect

    def recording_connect(self, address):
        reached.append(address)
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", recording_connect)
    port = free_port()
    code, out, err = roa(place, *up_args(place, "--yes", "--detach", port=port))
    assert code == EXIT_OK, err
    first = json.loads((place.data / "run.json").read_text(encoding="utf-8"))
    try:
        assert gazette.probe(port, first["instance"])
        # A6: the second run reports the first and starts nothing
        keys = accounts.made_count()
        code, again, err = roa(place, *up_args(place, "--yes", "--detach", port=port))
        assert code == EXIT_OK and "already running" in again and "Step 2" not in again
        assert json.loads((place.data / "run.json").read_text(encoding="utf-8")) == first
        assert accounts.made_count() == keys
        code, shown, _ = roa(place, "status", "--data-dir", place.data)
        assert code == EXIT_OK and "SIMULATION" in shown and f"127.0.0.1:{port}" in shown and DAYS[-1] in shown
        # another folder cannot take the same port: one Gazette per port
        (place.work / "second").mkdir()
        second = make_place(place.work / "second")
        code, _, err = roa(second, *up_args(second, "--yes", "--detach", port=port))
        assert code == EXIT_MISSING and str(port) in err and not second.data.exists()
    finally:
        code, out, err = roa(place, "down", "--data-dir", place.data)
    # A14: nothing of the demo remains
    assert code == EXIT_OK, err
    assert not port_open(port)
    with pytest.raises(ProcessLookupError):
        os.kill(first["pid"], 0)
    assert not (place.data / "run.json").exists()
    code, _, err = roa(place, "down", "--data-dir", place.data)
    assert code == EXIT_MISSING and "nothing is running" in err
    code, shown, _ = roa(place, "status", "--data-dir", place.data)
    assert code == EXIT_MISSING and "running    no" in shown
    # A17, for the commands themselves: they spoke to this machine only
    assert reached and {address[0] for address in reached} == {"127.0.0.1"}


# -- A7 -----------------------------------------------------------------------------------


def copy_of(ran, root: Path) -> SimpleNamespace:
    place = make_place(root)
    shutil.copytree(ran.datadir.path, place.data)
    return place


def change_one_byte(path: Path, *, break_it: bool) -> None:
    data = bytearray(path.read_bytes())
    if break_it:
        data[0] = ord("x")  # the file is no longer JSON
    else:
        index = next(i for i in range(len(data) // 2, len(data)) if chr(data[i]).isdigit())
        data[index] = ord("0") + (data[index] - ord("0") + 1) % 10
    path.write_bytes(bytes(data))


def test_a07_verify_rebuilds_an_untouched_run_and_finds_it_the_same(ran, tmp_path):
    place = copy_of(ran, tmp_path)
    code, out, err = roa(place, "verify", "--data-dir", place.data)
    assert code == EXIT_OK, out + err
    assert out.count("SAME: what is published follows from the evidence") == len(DAYS)
    assert all(f"day {day}" in out for day in DAYS) and "DIFFERENT" not in out
    code, out, _ = roa(place, "verify", "--data-dir", place.data, "--day", DAYS[0])
    assert code == EXIT_OK and DAYS[0] in out and DAYS[1] not in out
    code, _, err = roa(place, "verify", "--data-dir", place.data, "--day", "1999-01-01")
    assert code == EXIT_MISSING and "1999-01-01" in err


@pytest.mark.parametrize("day", DAYS)
@pytest.mark.parametrize("break_it", [False, True])
def test_a07_one_changed_byte_in_an_evidence_file_gives_exit_4_and_names_the_day(ran, tmp_path, day, break_it):
    place = copy_of(ran, tmp_path)
    change_one_byte(place.data / "publish" / "days" / day / "evidence.json", break_it=break_it)
    code, out, err = roa(place, "verify", "--data-dir", place.data)
    other = next(item for item in DAYS if item != day)
    assert code == EXIT_DIFFERENT
    assert f"day {day}" in err and other not in err
    assert f"DIFFERENT: day {day}" in out and f"DIFFERENT: day {other}" not in out


def test_a07_a_changed_gazette_or_a_changed_chain_record_is_found_too(ran, tmp_path):
    place = copy_of(ran, tmp_path / "gazette")
    path = place.data / "publish" / "days" / DAYS[1] / "gazette.json"
    gazette_text = path.read_text(encoding="utf-8")
    assert '"units":[' in gazette_text.replace(" ", "")
    data = json.loads(gazette_text)
    data["vector"]["units"][0] += 1
    path.write_text(json.dumps(data), encoding="utf-8")
    code, out, err = roa(place, "verify", "--data-dir", place.data)
    assert code == EXIT_DIFFERENT and f"day {DAYS[1]}" in err

    place = copy_of(ran, tmp_path / "chain")
    path = place.data / "chain" / "sim-chain.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["weight_calls"][0]["chain_values"][0] += 1
    path.write_text(json.dumps(record), encoding="utf-8")
    code, out, err = roa(place, "verify", "--data-dir", place.data)
    assert code == EXIT_DIFFERENT and f"day {DAYS[0]}" in err and "simulated chain" in out


# -- A8, A9, A10 --------------------------------------------------------------------------


def test_a08_after_step_4_the_validator_has_exactly_one_proxy_and_it_is_weights_only(ran):
    validator, operator = ran.accounts.address("validator"), ran.accounts.address("operator")
    found = ran.driver.proxies_of(validator)
    assert found == [(operator, "Weights")]
    demo.check_proxies(found, operator)
    stranger = ran.accounts.address("clerk")
    for wrong in ([], [(operator, "Any")], [(operator, "Weights"), (stranger, "Weights")], [(stranger, "Weights")]):
        with pytest.raises(SafetyStop):
            demo.check_proxies(wrong, operator)
    assert any("exactly one proxy" in line for line in ran.lines)


def test_a09_the_proxy_cannot_make_a_call_that_is_not_about_weights(ran):
    validator, operator = ran.accounts.address("validator"), ran.accounts.address("operator")
    for module, function in (("Balances", "transfer_keep_alive"), ("SubtensorModule", "add_stake"), ("Proxy", "add_proxy"), ("SubtensorModule", "burned_register")):
        with pytest.raises(chains.ChainRefused) as refusal:
            ran.driver.call_through_proxy(delegate=operator, real=validator, module=module, function=function)
        assert refusal.value.name == "CallFiltered"
    for module, function in chains.WEIGHTS_CALLS:
        ran.driver.call_through_proxy(delegate=operator, real=validator, module=module, function=function)
    with pytest.raises(chains.ChainRefused) as refusal:
        ran.driver.call_through_proxy(delegate=ran.accounts.address("clerk"), real=validator, module="SubtensorModule", function="set_weights")
    assert refusal.value.name == "NotProxy"


def test_a10_a_citizen_is_never_registered_from_the_owner_account():
    made = accounts.DemoAccounts.make(13)
    driver = chains.SimDriver()
    driver.start()
    driver.register_subnet(owner_address=made.address("owner"), owner_hotkey=made.address("validator"))
    citizen = made.citizens[0].ss58_address
    before = (driver.signed_calls, dict(driver.chain.uids))
    with pytest.raises(SafetyStop) as refusal:
        demo.register_citizen(driver, payer_address=made.address("owner"), hotkey_address=citizen)
    assert "owner" in refusal.value.message and "Nothing was sent" in refusal.value.message
    assert (driver.signed_calls, dict(driver.chain.uids)) == before
    uid = demo.register_citizen(driver, payer_address=made.address("citizens"), hotkey_address=citizen)
    assert driver.chain.uids[uid] == citizen and driver.coldkey_of[citizen] == made.address("citizens")
    with pytest.raises(SafetyStop):
        demo.register_citizen(driver, payer_address=made.address("citizens"), hotkey_address=citizen)  # twice


def test_a10_in_a_full_run_no_citizen_belongs_to_the_owner_account(ran):
    owner = ran.accounts.address("owner")
    citizens = [key.ss58_address for key in ran.accounts.citizens]
    assert {ran.driver.coldkey_of[hotkey] for hotkey in citizens} == {ran.accounts.address("citizens")}
    assert owner not in {ran.driver.coldkey_of[hotkey] for hotkey in citizens}


# -- A11 ----------------------------------------------------------------------------------


def engine(root: Path, *, citizens: int, days: int) -> SimpleNamespace:
    """A run of the engine of its own, for a test that changes the chain or needs another size."""
    datadir = DataDir(root / "roa-demo")
    datadir.create()
    lines: list[str] = []
    run = demo.Demo(mode="sim", citizens=citizens, days=days, port=8787, datadir=datadir, say=lines.append, clock=lambda: NOW)
    run.run()
    return SimpleNamespace(run=run, datadir=datadir, lines=lines, driver=run.driver, accounts=run.accounts, root=root)


def ladder_of_7_2(count: int) -> list[int]:
    """Incentive Mechanism (08), 7.2: units of the citizens outside the seats, from the last rank upward."""
    return [step if step <= 16 else 17 for step in range(1, count + 1)]


def assert_the_vector_follows_the_mechanism(gazette_of_day: dict) -> None:
    ranking = gazette_of_day["ranking"]
    seats = [row for row in ranking if row["seat"] is not None]
    outside = [row for row in ranking if row["seat"] is None]
    # 8.3, check 1: at most twelve seats
    assert 1 <= len(seats) <= 12 and gazette_of_day["seats"] == len(seats)
    assert sorted(row["seat"] for row in seats) == list(range(1, len(seats) + 1))
    # 8.1: whole units; the largest share carries 65,535; every other share round(65,535 x share / largest)
    units = gazette_of_day["vector"]["units"]
    assert all(isinstance(unit, int) and 1 <= unit <= 65535 for unit in units) and max(units) == 65535
    largest = max([Fraction(row["share_exact"]) for row in seats] + [Fraction(gazette_of_day["owner_share_exact"])])
    for row in seats:
        share = Fraction(row["share_exact"])
        assert Fraction(1, 2 * len(seats)) <= share <= Fraction(225, 1000)  # 8.3, check 2
        assert abs(row["units"] - 65535 * share / largest) <= Fraction(1, 2)
    # 7.2: the ladder
    from_the_last_rank = sorted(outside, key=lambda row: -row["rank"])
    assert [row["units"] for row in from_the_last_rank] == ladder_of_7_2(len(outside))
    order = gazette_of_day["removal_order"]  # the published order of removal: the lowest sixteen, last rank first
    assert len(order) == min(len(outside), 16) and order == [row["hotkey"] for row in from_the_last_rank][: len(order)]
    # every entry belongs to a ranked citizen; the owner's UID only carries units for empty seats
    by_uid = dict(zip(gazette_of_day["vector"]["uids"], units))
    assert all(by_uid[row["uid"]] == row["units"] for row in ranking)
    extra = set(by_uid) - {row["uid"] for row in ranking}
    assert extra <= {gazette_of_day["owner_uid"]} and (gazette_of_day["empty_seats"] > 0 or not extra)


def test_a11_the_vector_is_the_one_the_incentive_mechanism_describes(ran):
    for day in DAYS:
        day_gazette = published(ran.datadir, day)
        assert_the_vector_follows_the_mechanism(day_gazette)
        assert day_gazette["seats"] == 12 and len(day_gazette["ranking"]) == 16


@pytest.mark.parametrize("citizens, ladder", [(13, [1]), (30, [*range(1, 17), 17, 17])])
def test_a11_the_ladder_holds_for_a_small_and_for_a_larger_republic(tmp_path, citizens, ladder):
    result = engine(tmp_path, citizens=citizens, days=1)
    day_gazette = published(result.datadir, DAYS[0])
    assert_the_vector_follows_the_mechanism(day_gazette)
    outside = sorted((row for row in day_gazette["ranking"] if row["seat"] is None), key=lambda row: -row["rank"])
    assert [row["units"] for row in outside] == ladder


# -- A12 ----------------------------------------------------------------------------------


def test_a12_the_weights_read_back_from_the_chain_equal_the_published_vector(ran):
    validator, operator = ran.accounts.address("validator"), ran.accounts.address("operator")
    state = json.loads((ran.datadir.path / "state.json").read_text(encoding="utf-8"))
    assert state["weights_read_back_equal"] == {day: True for day in DAYS}
    record = json.loads((ran.datadir.path / "chain" / "sim-chain.json").read_text(encoding="utf-8"))
    assert len(record["weight_calls"]) == len(DAYS)
    for day, call in zip(DAYS, record["weight_calls"]):
        day_gazette = published(ran.datadir, day)
        assert call["chain_uids"] == day_gazette["vector"]["uids"] and call["chain_values"] == day_gazette["vector"]["units"]
        assert call["origin"] == validator and call["signer_address"] == operator  # sent as the validator, signed by the operator
        assert call["block"] > day_gazette["anchor_block"]  # the evidence hash was on the chain first
        assert call["effective_block"] > call["block"]  # sealed when sent
    assert sum("read back from the chain: equal to the published vector" in line for line in ran.lines) == len(DAYS)


# -- A13 ----------------------------------------------------------------------------------

NOTHING_THAT_COULD_CLOSE_A_BANNER = ("<script", "javascript:", "onclick", "onload", "<button", "<input", "<form", "<iframe", "<style", "style=", "<details", "hidden")


def test_a13_every_page_of_the_local_gazette_carries_the_banner_and_nothing_can_close_it(ran):
    app = gazette.Gazette(ran.datadir.publish)
    paths = app.page_paths()
    assert {"/", "/days", "/citizens", "/verify", "/about", *[f"/days/{day}" for day in DAYS]} <= set(paths)
    for path in [*paths, "/no-such-page", "/days/1999-01-01", "/days/" + "9" * 5000]:
        status, content_type, body = app.respond(path, {})
        text = body.decode("utf-8")
        assert content_type == gazette.HTML and status == (200 if path in paths else 404), path
        assert '<div class="banner" role="alert">' + SIM_BANNER + "</div>" in text, path
        for forbidden in NOTHING_THAT_COULD_CLOSE_A_BANNER:
            assert forbidden not in text.lower(), (path, forbidden)
    style = app.respond(gazette.STYLE_PATH, {})[2].decode("utf-8")
    assert ".banner" in style and "position: sticky" in style and "display: none" not in style


def test_a13_over_the_wire_scripts_are_forbidden_and_the_service_only_reads(ran):
    from roa.api import routes

    server = gazette.GazetteServer(ran.datadir.publish, 0, instance="one-test-run")
    server.start()
    try:
        assert server.host == "127.0.0.1"
        for path in server.app.page_paths():
            status, headers, body = fetch(server.port, path)
            assert status == 200 and SIM_BANNER in body
            policy = headers["content-security-policy"]
            assert "default-src 'none'" in policy and "script-src" not in policy and "unsafe" not in policy
            assert headers["x-roa-banner"] == SIM_BANNER and headers["x-content-type-options"] == "nosniff"
            assert "set-cookie" not in headers
        status, headers, _ = fetch(server.port, "/health")
        assert status == 200 and headers["x-roa-demo"] == "one-test-run"
        # the JSON routes are the public interface's own: the same answers as roa.api.routes gives
        for path in [item for item in routes.ROUTE_PATHS if "{" not in item]:
            status, headers, body = fetch(server.port, path)
            wanted_status, wanted = routes.answer(server.app.store, path, {})
            assert status == wanted_status and json.loads(body) == wanted, path
            assert headers["x-roa-banner"] == SIM_BANNER
        status, _, body = fetch(server.port, "/v1/weights?day=" + DAYS[0])
        assert status == 200 and json.loads(body)["data"]["day"] == DAYS[0]
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            status, headers, body = fetch(server.port, "/v1/weights", method=method)
            assert status == 405 and headers["allow"] == gazette.READ_METHODS and "read-only" in body
        assert gazette.probe(server.port, "one-test-run") and not gazette.probe(server.port, "another-run")
    finally:
        server.stop()
    assert not port_open(server.port)


def test_a13_the_gazette_stops_by_itself_when_its_run_record_is_gone(ran, tmp_path):
    run_file = tmp_path / "run.json"
    run_file.write_text(json.dumps({"instance": "mine"}), encoding="utf-8")
    server = gazette.GazetteServer(ran.datadir.publish, 0, instance="mine", run_file=run_file)
    server.start()
    try:
        assert gazette.wait_until_up(server.port, "mine", seconds=5)
        gazette.stop(run_file, {"port": server.port, "instance": "mine", "pid": None})
        assert not run_file.exists() and not server.running()
    finally:
        server.stop()


# -- A15 ----------------------------------------------------------------------------------


def test_a15_down_purge_asks_first_and_then_the_data_directory_is_gone(ran, tmp_path):
    place = copy_of(ran, tmp_path)
    question = "Delete the data directory"
    code, out, err = roa(place, "down", "--purge", "--data-dir", place.data, stdin=Tty("n\n"))
    assert code == EXIT_DECLINED and question in out and place.data.is_dir()
    code, out, err = roa(place, "down", "--purge", "--data-dir", place.data)  # no terminal: it cannot ask
    assert code == EXIT_DECLINED and "nothing was deleted" in err and place.data.is_dir()
    code, out, err = roa(place, "down", "--purge", "--data-dir", place.data, stdin=Tty("y\n"))
    assert code == EXIT_OK and question in out and not place.data.exists()
    assert place.work.is_dir() and (place.wallet / "wallets" / "default" / "coldkey").is_file()
    code, out, err = roa(place, "down", "--purge", "--data-dir", place.data, stdin=Tty("y\n"))
    assert code == EXIT_MISSING and question not in out  # there is no demo there any more


def test_a15_down_purge_stops_a_running_demo_and_deletes_it(place):
    port = free_port()
    code, out, err = roa(place, *up_args(place, "--yes", "--detach", port=port))
    assert code == EXIT_OK, err
    pid = json.loads((place.data / "run.json").read_text(encoding="utf-8"))["pid"]
    code, out, err = roa(place, "down", "--purge", "--data-dir", place.data, stdin=Tty("yes\n"))
    assert code == EXIT_OK and "Stopped the local Gazette" in out and "Delete the data directory" in out
    assert not place.data.exists() and not port_open(port)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a15_only_a_directory_this_program_made_is_ever_deleted(place):
    place.data.mkdir()
    (place.data / "thesis.txt").write_text("not ours\n", encoding="utf-8")
    for argv in (["down", "--purge", "--data-dir", place.data], up_args(place, "--yes"), ["verify", "--data-dir", place.data], ["status", "--data-dir", place.data]):
        code, out, err = roa(place, *argv, stdin=Tty("y\n"))
        assert code == EXIT_SAFETY, argv
        assert (place.data / "thesis.txt").read_text(encoding="utf-8") == "not ours\n" and sorted(item.name for item in place.data.iterdir()) == ["thesis.txt"]
    for inside_wallet in (place.wallet / "roa-demo", place.wallet):
        code, out, err = roa(place, *["up", "--mode", "sim", "--yes", "--no-browser", "--data-dir", inside_wallet, "--port", free_port()])
        assert code == EXIT_SAFETY and "wallet" in err
    assert sorted(item.name for item in place.wallet.rglob("*") if item.is_file()) == ["coldkey"]


# -- A16 ----------------------------------------------------------------------------------


PUBLIC_PARTS_OF_A_KEY = ("ss58_address", "public_key", "crypto_type", "ss58_format")


def secrets_of(made) -> list[str]:
    """Every secret a demo key lets Python read, in the forms it could be written down.

    The key type decides what it shows. Whatever it shows that is not one of its
    public parts is searched for. When it shows nothing, the list is empty: then the
    only secret this program ever holds as text is the derivation path, and the test
    below searches for that in every case.
    """
    found: list[str] = []
    for key in [*made.roles.values(), *made.citizens]:
        for name in dir(key):
            if name.startswith("_") or name in PUBLIC_PARTS_OF_A_KEY:
                continue
            try:
                value = getattr(key, name)
            except Exception:
                continue
            if isinstance(value, (bytes, bytearray)) and len(value) >= 16:
                found.append(bytes(value).hex())
            elif isinstance(value, str) and len(value) >= 16:
                found.append(value.removeprefix("0x"))
    return found


def test_a16_no_key_seed_or_phrase_is_in_the_data_directory_or_on_the_screen(ran):
    # The derivation path is what the keys are made from; every path starts with the
    # development account's name, so that one string covers all of them.
    wanted = [*secrets_of(ran.accounts), accounts.DEV_ACCOUNT, accounts.PATH, "roa-demo//"]
    assert accounts.PATH.startswith(accounts.DEV_ACCOUNT) and len(accounts.DEV_ACCOUNT) >= 6
    files = [path for path in ran.datadir.path.rglob("*") if path.is_file()]
    assert len(files) >= 12 and (ran.datadir.path / "logs" / "demo.log") in files
    texts = {str(path): path.read_bytes().decode("utf-8", "replace").lower() for path in files}
    texts["the screen"] = "\n".join(ran.lines).lower()
    for where, text in texts.items():
        for secret in wanted:
            assert secret.lower() not in text, where
    # what is written about the accounts is their public addresses, and nothing else
    listed = json.loads((ran.datadir.path / "addresses.json").read_text(encoding="utf-8"))
    assert {role: entry["address"] for role, entry in listed["roles"].items()} == {role: key.ss58_address for role, key in ran.accounts.roles.items()}
    assert [entry["address"] for entry in listed["citizens"]] == [key.ss58_address for key in ran.accounts.citizens]
    assert all(set(entry) == {"address", "stands_for"} for entry in listed["roles"].values())
    # the folder is private; what the program keeps for itself is private too. The publish
    # folder is the public record and the logs are plain text: both sit inside the private folder.
    assert (ran.datadir.path.stat().st_mode & 0o077) == 0
    for name in ("addresses.json", "state.json", "ROA-DEMO"):
        assert ((ran.datadir.path / name).stat().st_mode & 0o077) == 0, name


# -- A18 ----------------------------------------------------------------------------------


def test_a18_without_docker_the_simulation_is_offered_labelled_and_completes(place):
    port = free_port()
    code, out, err = roa(place, *up_args(place, "--detach", port=port, mode="auto"), stdin=Tty("y\n"), docker=False)
    try:
        assert code == EXIT_OK, err
        assert "Docker is not installed" in out  # why the simulation is used
        assert "SIMULATION" in out and "NO BLOCKCHAIN" in out and "Continue? [y/N]" in out
        for step in range(0, 10):
            assert f"Step {step}." in out, step
        assert "Step 6 passed" in out and "roa verify" in out and "roa down" in out
        plan = (place.data / "plan.txt").read_text(encoding="utf-8")
        assert "SIMULATION" in plan and "yes" in plan.lower()
        state = json.loads((place.data / "state.json").read_text(encoding="utf-8"))
        assert state["mode"] == "sim" and state["banner"] == SIM_BANNER and state["days"] == DAYS
        status, headers, body = fetch(port, "/")
        assert status == 200 and SIM_BANNER in body
        code, checked, err = roa(place, "verify", "--data-dir", place.data)
        assert code == EXIT_OK, checked + err
    finally:
        roa(place, "down", "--data-dir", place.data)
    assert not port_open(port)


def test_a18_local_mode_stops_and_says_what_is_missing(place):
    code, out, err = roa(place, *up_args(place, "--yes", mode="local"), docker=False)
    assert code == EXIT_MISSING and "Docker is not installed" in err and not place.data.exists()
    # with Docker present the private chain is still not in this build, and the program says so
    code, out, err = roa(place, *up_args(place, "--yes", mode="local"), docker=True)
    assert code == EXIT_MISSING and checks.LOCAL_NOT_READY in err and not place.data.exists()
    code, out, err = roa(place, "doctor", "--mode", "auto", "--data-dir", place.data, "--port", free_port(), docker=True)
    assert code == EXIT_OK and "SIMULATION" in out and not place.data.exists()


def test_fc9_yes_is_refused_for_local_mode_once_local_mode_exists(place, monkeypatch):
    """Local mode starts a chain and makes keys on this machine: a person must answer."""
    from roa.cli import image

    monkeypatch.setattr(checks, "LOCAL_MODE_READY", True)
    monkeypatch.setattr(image, "pinned", lambda *args, **kwargs: True)
    code, out, err = roa(place, *up_args(place, "--yes", mode="local"), docker=True)
    assert code == EXIT_DECLINED and "simulation only" in err, (code, out[-400:], err)
    assert "no key was made" in err


# -- A19 ----------------------------------------------------------------------------------


@pytest.mark.skip(
    reason="A19 needs the private chain in Docker (local mode). No chain image digest is pinned yet "
    "(roa/cli/image.py IMAGE_DIGEST and scripts/localnet.lock are empty), so the program refuses to start "
    "that chain and this test cannot run. Open item: pin the digest, prove local mode, then write this test."
)
def test_a19_in_local_mode_the_owners_uid_is_never_removed_for_a_registration():
    """With every place taken, a registration must never remove the owner's UID."""


# -- A20 ----------------------------------------------------------------------------------


def validator_command(argv, *, chain=None, key=None):
    """Run "python -m roa.validator" in this process. Returns (exit code, report or None, errors, what it asked for)."""
    from roa.validator import __main__ as validator_cli

    asked: list[str] = []

    def chain_factory(_settings):
        asked.append("chain")
        if chain is None:
            raise AssertionError("no chain may be opened here")
        return chain

    def key_loader(path):
        asked.append(f"key:{path}")
        if key is None:
            raise AssertionError("no key may be loaded here")
        return key

    out, err = io.StringIO(), io.StringIO()
    code = validator_cli.main([str(item) for item in argv], environ={}, out=out, err=err, chain_factory=chain_factory, key_loader=key_loader, clock=lambda: NOW)
    return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue(), asked


def test_a20_the_validator_role_command_with_no_options_is_a_preview_and_sends_nothing(ran):
    calls = len(ran.driver.chain.weight_calls)
    code, report, err, asked = validator_command([])
    assert code == 0 and report["mode"] == "dry-run" and report["sent"] is False
    assert "nothing was signed or sent" in report["note"] and report["guard"]["write_allowed"] is False
    assert asked == []  # no chain was opened, no key was loaded
    code, report, err, asked = validator_command(["--publish-dir", ran.datadir.publish])
    assert code == 0 and report["sent"] is False and report["day"] == DAYS[-1] and asked == []
    assert report["vector"]["sha256"] == published(ran.datadir, DAYS[-1])["vector_sha256"]
    assert "nothing was signed or sent" in report["note"]
    assert len(ran.driver.chain.weight_calls) == calls


def test_a20_a_signed_call_needs_live_the_network_the_key_file_and_the_guard(tmp_path):
    own = engine(tmp_path, citizens=13, days=1)
    chain, backend = own.driver.chain, own.driver.backend
    validator, operator = own.accounts.address("validator"), own.accounts.address("operator")
    calls = len(chain.weight_calls)
    named = ["--publish-dir", own.datadir.publish, "--network", "local", "--netuid", chains.DEMO_NETUID, "--validator-hotkey", validator, "--data-dir", tmp_path / "operator"]
    # --live alone: nothing to send
    code, report, err, asked = validator_command(["--live"])
    assert code == 1 and "nothing was signed or sent" in err and asked == []
    # --live without a key file: the guard refuses, and no key is loaded
    code, report, err, asked = validator_command([*named, "--live"], chain=backend)
    assert code == 2 and "KeyPathMissing" in err and "nothing was signed or sent" in err
    assert not [item for item in asked if item.startswith("key")] and len(chain.weight_calls) == calls
    # a preview against the chain: read-only, no key
    code, report, err, asked = validator_command([*named, "--operator-address", operator], chain=backend)
    assert code == 0 and report["sent"] is False and report["plan"]["ok"] is True and asked == ["chain"]
    assert len(chain.weight_calls) == calls
    # a key that holds no proxy cannot send as the validator
    code, report, err, asked = validator_command([*named, "--live", "--key-path", "a-strangers-file"], chain=backend, key=own.accounts["clerk"])
    assert not (code == 0 and report and report["sent"]) and len(chain.weight_calls) == calls
    # everything named, on the simulated chain: it sends, through the proxy, with the key from the named file
    code, report, err, asked = validator_command([*named, "--live", "--key-path", "the-operators-file"], chain=backend, key=own.accounts["operator"])
    assert code == 0 and report["sent"] is True, (report, err)
    assert "key:the-operators-file" in asked and len(chain.weight_calls) == calls + 1
    last = chain.weight_calls[-1]
    assert last["origin"] == validator and last["signer_address"] == operator
    assert list(last["chain_uids"]) == published(own.datadir, DAYS[0])["vector"]["uids"]


def test_a20_on_a_chain_with_the_public_networks_block_0_hash_the_role_command_refuses(tmp_path):
    own = engine(tmp_path, citizens=13, days=1)
    chain = own.driver.chain
    calls = len(chain.weight_calls)
    # the same chain, but it answers with the block-0 hash of the public network
    backend = SimpleNamespace(**{name: getattr(own.driver.backend, name) for name in dir(own.driver.backend) if not name.startswith("_")})
    backend.genesis_hash = lambda: MAINNET_GENESIS_HASH
    named = ["--publish-dir", own.datadir.publish, "--network", "local", "--netuid", chains.DEMO_NETUID, "--validator-hotkey", own.accounts.address("validator"), "--data-dir", tmp_path / "operator"]
    code, report, err, asked = validator_command([*named, "--live", "--key-path", "the-operators-file"], chain=backend, key=own.accounts["operator"])
    assert code == 2 and "MainnetNotAcknowledged" in err and "nothing was signed or sent" in err
    assert not [item for item in asked if item.startswith("key")] and len(chain.weight_calls) == calls


def loop_command(argv, *, chain=None, key=None, clock=None, sleep=None):
    """Run "python -m roa.validator --loop" in this process: (exit code, one report per cycle, errors, asked)."""
    from roa.validator import __main__ as validator_cli

    asked: list[str] = []

    def chain_factory(_settings):
        asked.append("chain")
        if chain is None:
            raise AssertionError("no chain may be opened here")
        return chain

    def key_loader(path):
        asked.append(f"key:{path}")
        if key is None:
            raise AssertionError("no key may be loaded here")
        return key

    out, err = io.StringIO(), io.StringIO()
    code = validator_cli.main([str(item) for item in argv], environ={}, out=out, err=err, chain_factory=chain_factory,
                              key_loader=key_loader, clock=clock or (lambda: NOW), sleep=sleep or (lambda _seconds: None))
    reports = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    return code, reports, err.getvalue(), asked


def test_k6_the_loop_is_a_preview_by_default_and_runs_the_cycles_it_is_given(ran):
    calls = len(ran.driver.chain.weight_calls)
    slept: list = []
    code, reports, err, asked = loop_command(["--loop", "--cycles", 3, "--every-seconds", 7, "--publish-dir", ran.datadir.publish], sleep=slept.append)
    assert code == 0, err
    assert [report["cycle"] for report in reports] == [1, 2, 3]
    assert all(report["mode"] == "dry-run" and report["sent"] is False for report in reports)
    assert slept == [7, 7] and asked == [] and len(ran.driver.chain.weight_calls) == calls


def test_k6_the_live_loop_sends_when_due_then_uses_the_outage_rule(tmp_path):
    from datetime import timedelta

    own = engine(tmp_path, citizens=13, days=1)
    chain, backend = own.driver.chain, own.driver.backend
    named = ["--publish-dir", own.datadir.publish, "--network", "local", "--netuid", chains.DEMO_NETUID, "--validator-hotkey", own.accounts.address("validator"), "--data-dir", tmp_path / "operator"]
    calls = len(chain.weight_calls)
    now = {"t": NOW}

    def later(_seconds):  # more than a day passes between the two cycles, with blocks
        chain.advance(460)  # past the next epoch and outside its quiet window
        now["t"] = now["t"] + timedelta(hours=30)

    code, reports, err, asked = loop_command([*named, "--live", "--key-path", "the-operators-file", "--loop", "--cycles", 2], chain=backend, key=own.accounts["operator"], clock=lambda: now["t"], sleep=later)
    assert code == 0, err
    assert reports[0]["sent"] is True and "outage" not in reports[0]
    assert reports[1]["send"]["reason"] == "the vector's 24 hours are over"
    assert reports[1]["outage"]["outage"] is True and reports[1]["sent"] is True, reports[1]["outage"].get("reason")
    assert len(chain.weight_calls) == calls + 2


def test_k6_the_loop_needs_a_publish_folder_to_go_live_and_stops_on_a_guard_refusal(tmp_path):
    own = engine(tmp_path, citizens=13, days=1)
    named = ["--publish-dir", own.datadir.publish, "--network", "local", "--netuid", chains.DEMO_NETUID, "--validator-hotkey", own.accounts.address("validator"), "--data-dir", tmp_path / "operator"]
    calls = len(own.driver.chain.weight_calls)
    code, reports, err, asked = loop_command(["--loop", "--live"])
    assert code == 1 and "needs --publish-dir" in err and asked == []
    code, reports, err, asked = loop_command([*named, "--live", "--loop", "--cycles", 3], chain=own.driver.backend)
    assert code == 2 and "KeyPathMissing" in err and reports == []
    assert not [item for item in asked if item.startswith("key")] and len(own.driver.chain.weight_calls) == calls


def test_k3_the_commit_reveal_setting_the_law_expects_comes_from_the_flag(tmp_path):
    own = engine(tmp_path, citizens=13, days=1)
    operator = own.accounts.address("operator")
    named = ["--publish-dir", own.datadir.publish, "--network", "local", "--netuid", chains.DEMO_NETUID, "--validator-hotkey", own.accounts.address("validator"), "--data-dir", tmp_path / "operator", "--operator-address", operator]
    code, report, err, asked = validator_command(named, chain=own.driver.backend)
    assert code == 0 and report["plan"]["ok"] is True
    code, report, err, asked = validator_command([*named, "--commit-reveal", "off"], chain=own.driver.backend)
    assert code == 0 and report["plan"]["ok"] is False
    assert any(failure.startswith("chain: commit-reveal is on") for failure in report["plan"]["failures"])


def test_a20_the_miner_role_command_plans_and_sends_nothing(capsys):
    from roa.common.testing import throwaway_keypair
    from roa.miner import __main__ as miner_cli

    class Client:
        def __init__(self):
            self.executed = []

        def plan(self, intent, signer, **_kw):
            return SimpleNamespace(ok=True, to_dict=lambda: {"op": "serve_axon", "signer_address": signer.ss58_address})

        def execute(self, intent, signer, **kw):
            self.executed.append((intent, signer, kw))
            raise AssertionError("nothing may be sent")

        def block_info(self, number):
            return SimpleNamespace(hash="0x" + "22" * 32)

        def close(self):
            return None

    client = Client()
    address = throwaway_keypair().ss58_address
    args = miner_cli.build_parser().parse_args(["publish-endpoint", "--netuid", "7", "--ip", "203.0.113.10", "--port", "8091", "--hotkey", address])
    code = miner_cli.cmd_publish_endpoint(args, client_factory=lambda _settings: client)
    shown = json.loads(capsys.readouterr().out)
    assert code == 0 and shown["mode"] == "dry-run" and "nothing was signed or sent" in shown["note"] and client.executed == []


# -- the command itself: what the tables of section 6 promise ---------------------------------


def test_exit_codes_and_small_commands(place):
    code, out, err = roa(place, "version")
    assert code == EXIT_OK and "roa-subnet" in out and "bittensor" in out and "chain image" in out and "scoring parameters" in out
    code, out, err = roa(place)
    assert code == EXIT_OK
    code, out, err = roa(place, "demo")
    assert code == EXIT_OK and all(name in out for name in cli.SCENARIOS)
    code, out, err = roa(place, "demo", "vote")
    assert code == EXIT_MISSING and "not in this release" in err
    for bad in (["up", "--citizens", "12"], ["up", "--port", "80"], ["up", "--days", "0"], ["nonsense"], ["up", "--mode", "finney"]):
        code, out, err = roa(place, *bad)
        assert code == EXIT_ERROR and "cannot be read" in err, bad  # never 2: that code belongs to the safety rules
    code, out, err = roa(place, *up_args(place, "--yes", "--judges", "local"))
    assert code == EXIT_MISSING and "calls no AI model" in err and not place.data.exists()
    for name in ("status", "verify", "down"):
        code, out, err = roa(place, name, "--data-dir", place.data)
        assert code == EXIT_MISSING and "no demo" in err, name
    code, out, err = roa(place, "doctor", "--data-dir", place.data, "--port", free_port())
    assert code == EXIT_OK and "Step 0" in out and not place.data.exists()  # doctor changes nothing


def test_the_package_names_the_console_script_and_ships_its_files():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "roa-subnet"' in project
    assert '[project.scripts]\nroa = "roa.cli.main:main"' in project
    assert '"roa.documents" = ["*.md"]' in project and '"roa.cli" = ["static/*"]' in project
    assert (ROOT / "roa" / "cli" / "static" / "gazette.css").is_file()
    done = subprocess.run([sys.executable, "-m", "roa.cli", "version"], cwd=str(ROOT), capture_output=True, text=True, timeout=120, env={"PATH": os.environ.get("PATH", ""), "HOME": str(ROOT)})
    assert done.returncode == 0 and "roa-subnet" in done.stdout


def test_the_roa_command_never_uses_the_one_line_weight_helper_or_a_shell():
    for path in sorted((ROOT / "roa" / "cli").glob("*.py")) + [ROOT / "roa" / "validator" / "__main__.py"]:
        source = path.read_text(encoding="utf-8")
        for banned in ("set_weights(", "shell=True", "os.system(", "getpass", "input(", "create_from_mnemonic", "generate_mnemonic", "Wallet(", "0.0.0.0", "requests."):
            assert banned not in source, (path.name, banned)
