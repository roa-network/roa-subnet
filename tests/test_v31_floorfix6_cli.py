"""FIX ROUND 6 (owner GO an owner ruling): G1 and G2, through the command line.

    validator   a live run that the send itself refuses (the public plan passes, the chain's own plan of
                the row does not), or whose row is not due, writes nothing into the evidence folder; the
                corrected run of the same day is then accepted; the day that was written stays locked (G1)
    verify      with --config, a file of another netuid is refused, one file or a whole folder (G2)
    miner       the same, for a miner checking a file it was handed (G2)

These tests need throwaway keys and the real SDK (the in-memory chain of tests/test_eco_demo_cli.py);
where those are absent (the reduced code copy) the whole module is skipped. The same rules are tested
without the command line in tests/test_v31_floorfix6.py.
"""

from __future__ import annotations

import json

import pytest

try:
    from test_eco_demo_cli import EXIT_ERROR, EXIT_OK, EXIT_REFUSED, Net, run
except ImportError as exc:  # no SDK / no key code in this copy
    pytest.skip(f"needs the real SDK and key code ({exc})", allow_module_level=True)

from _month_util import earned_day
from roa.economy import pipeline as PL

DAY = "2026-11-16"  # the day Net.validator_args runs
REFUSED_NETWORK = "is checked only with its own network's file"


def _folder(tmp_path):
    return tmp_path / "data" / "evidence"


def _live(net, tmp_path, monkeypatch) -> list[str]:
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    return net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key"))


def _nothing_canonical(folder) -> bool:
    return not folder.exists() or sorted(path.name for path in folder.iterdir()) == []


def _other_inputs(net) -> None:
    (net.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 600 * 10**6}))


# ---------------------------------------------------------------- G1: validator, live


def test_cli_a_live_run_the_send_itself_refuses_writes_nothing_and_the_corrected_run_is_accepted(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder = _folder(tmp_path)
    live = _live(net, tmp_path, monkeypatch)
    # the operator's Weights proxy is gone: the public plan still passes (the dry run says so), the chain's own plan does not
    net.chain.revoke_weights_proxy(net.validator.ss58_address, net.operator.ss58_address)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and "dry run: the row would be sent now" in out, (out, err)
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "REFUSED" in err and "NotProxy" in err, (out, err)
    assert "evidence written:" not in out and net.chain.weight_calls == []
    assert _nothing_canonical(folder)  # no evidence, no sent record, no carried file, and the lock is released
    # the refused run did not lock the day: CORRECTED inputs are accepted, written and sent
    _other_inputs(net)
    net.chain.grant_weights_proxy(net.validator.ss58_address, net.operator.ss58_address)
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and "evidence written:" in out and len(net.chain.weight_calls) == 1, (out, err)
    assert (folder / f"evidence-{DAY}.json").exists() and (folder / f"sent-{DAY}.json").exists()
    stored = (folder / f"evidence-{DAY}.json").read_bytes()
    # the day that was written and sent stays locked (R5): the first inputs are refused, live or dry
    (net.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 500 * 10**6}))
    for args in (live, net.validator_args()):
        code, out, err = run(args, chain_factory=net.factory)
        assert code == EXIT_REFUSED and "A published day is never replaced" in out, (out, err)
        assert (folder / f"evidence-{DAY}.json").read_bytes() == stored and len(net.chain.weight_calls) == 1


def test_cli_a_live_run_that_is_not_due_writes_nothing_and_the_corrected_run_is_accepted(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder = _folder(tmp_path)
    live = _live(net, tmp_path, monkeypatch)
    net.chain.block = net.chain.tempo * 5 - 3  # 3 blocks before the epoch: inside the quiet window
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_ERROR and "not sent:" in out and "quiet window" in out and "nothing is written to" in out, (out, err)
    assert "evidence written:" not in out and net.chain.weight_calls == [] and _nothing_canonical(folder)
    _other_inputs(net)  # corrected inputs, and the row is due
    net.chain.block = net.chain.tempo * 5 + 100
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and "evidence written:" in out and len(net.chain.weight_calls) == 1, (out, err)
    stored = (folder / f"evidence-{DAY}.json").read_bytes()
    assert (folder / f"sent-{DAY}.json").exists()
    (net.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 500 * 10**6}))
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "A published day is never replaced" in out, (out, err)
    assert (folder / f"evidence-{DAY}.json").read_bytes() == stored and len(net.chain.weight_calls) == 1


# ---------------------------------------------------------------- G2: verify and miner, the file's own network


def _other_network_config(net, tmp_path, netuid: int):
    path = tmp_path / f"netuid-{netuid}.json"
    path.write_text(json.dumps(dict(net.raw, netuid=netuid)))
    return path


def _file(tmp_path, name: str, evidence: dict):
    path = tmp_path / name
    path.write_text(json.dumps(evidence))
    return path


def test_cli_verify_refuses_a_file_of_another_netuid_than_the_network_file(tmp_path) -> None:
    net = Net(tmp_path, network="local")  # netuid 77
    ours, theirs = earned_day(DAY), earned_day(DAY, netuid=78)
    assert PL.rebuild(theirs).evidence == theirs  # a real file of another network: the rebuild alone accepts it
    ours_file, theirs_file = _file(tmp_path, "ours.json", ours), _file(tmp_path, "theirs.json", theirs)
    code, out, err = run(["verify", "--evidence", str(ours_file), "--config", str(net.config)])
    assert code == EXIT_OK and "OK: the outputs follow from the inputs" in out, err
    code, out, err = run(["verify", "--evidence", str(theirs_file), "--config", str(net.config)])
    assert code == EXIT_ERROR and out == "" and REFUSED_NETWORK in err and "netuid 78" in err and "netuid 77" in err
    code, out, err = run(["verify", "--evidence", str(ours_file), "--config", str(_other_network_config(net, tmp_path, 78))])
    assert code == EXIT_ERROR and out == "" and REFUSED_NETWORK in err
    code, out, err = run(["verify", "--evidence", str(theirs_file), "--config", str(_other_network_config(net, tmp_path, 78))])
    assert code == EXIT_OK, err  # with its own network's file it is checked as before
    code, out, err = run(["verify", "--evidence", str(theirs_file)])
    assert code == EXIT_OK, err  # without a network file nothing of a network is lent (the switch is off)
    # a whole folder: every file must be of the network
    chain = tmp_path / "chain"
    chain.mkdir()
    (chain / f"evidence-{DAY}.json").write_text(theirs_file.read_text())
    code, out, err = run(["verify", "--evidence-dir", str(chain), "--config", str(net.config)])
    assert code == EXIT_ERROR and out == "" and REFUSED_NETWORK in err
    (chain / f"evidence-{DAY}.json").write_text(ours_file.read_text())
    code, out, err = run(["verify", "--evidence-dir", str(chain), "--config", str(net.config)])
    assert code == EXIT_OK and "every file rebuilds" in out, err


def test_cli_miner_refuses_a_file_of_another_netuid_than_the_network_file(tmp_path) -> None:
    net = Net(tmp_path, network="local")
    cy = net.world.addr("cy")
    theirs = _file(tmp_path, "theirs.json", earned_day(DAY, netuid=78))
    code, out, err = run(["miner", "--config", str(net.config), "--hotkey", cy, "--evidence", str(theirs)], chain_factory=net.factory)
    assert code == EXIT_ERROR and REFUSED_NETWORK in err and "evidence checked" not in out and "has no share" not in out, (out, err)
    ours = _file(tmp_path, "ours.json", earned_day(DAY))
    code, out, err = run(["miner", "--config", str(net.config), "--hotkey", cy, "--evidence", str(ours)], chain_factory=net.factory)
    assert code == EXIT_OK and REFUSED_NETWORK not in err, (out, err)
