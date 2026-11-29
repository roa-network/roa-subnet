"""FIX ROUND 5 (owner GO an owner ruling, item F5): the new refusals, through the command line.

    validator   a dry run writes nothing into the evidence folder (F3, option A); a live run whose send
                plan fails writes nothing there; a live day keeps the one-evidence-per-day rule and its
                lock; a second --out root is refused
    verify      the owner-ruled switch is read from the network file (--config), never from the evidence file (F4)
    miner       the same, for a miner checking a file it was handed (F4)
    burn-week   the same, for the weekly job (F4)

These tests need throwaway keys and the real SDK (the in-memory chain of tests/test_eco_demo_cli.py);
where those are absent (the reduced code copy) the whole module is skipped. The same rules are tested
without the command line in tests/test_v31_floorfix5.py.
"""

from __future__ import annotations

import json

import pytest

try:
    from test_eco_demo_cli import EXIT_ERROR, EXIT_OK, EXIT_REFUSED, Net, run
    from roa.economy import nullweights as N
except ImportError as exc:  # no SDK / no key code in this copy
    pytest.skip(f"needs the real SDK and key code ({exc})", allow_module_level=True)

from _month_util import earned_day
from roa.economy import pipeline as PL

DAY = "2026-11-16"  # the day Net.validator_args runs


def _folders(tmp_path):
    return tmp_path / "data" / "evidence", tmp_path / "data" / "dry-run"


def _live(net, tmp_path, monkeypatch) -> list[str]:
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    return net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key"))


# ---------------------------------------------------------------- F3: validator, dry and live


def test_cli_a_dry_run_never_writes_into_the_evidence_folder(tmp_path) -> None:
    net = Net(tmp_path, network="local")
    folder, scratch = _folders(tmp_path)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and "dry-run evidence:" in out and "dry run: the row would be sent now" in out, (out, err)
    assert not folder.exists() and (scratch / f"evidence-{DAY}.json").exists()
    assert "evidence written:" not in out and net.chain.weight_calls == []
    first = (scratch / f"evidence-{DAY}.json").read_bytes()
    # other inputs for the same day, dry again: not refused (a wrong dry run does not block its day)
    (net.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 600 * 10**6}))
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and "REFUSED" not in out, (out, err)
    assert not folder.exists() and (scratch / f"evidence-{DAY}.json").read_bytes() != first


def test_cli_a_live_run_whose_send_plan_fails_writes_nothing_into_the_evidence_folder(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder, _ = _folders(tmp_path)
    live = _live(net, tmp_path, monkeypatch)
    real_plan = N.NullWeightSender.plan
    monkeypatch.setattr(N.NullWeightSender, "plan",
                        lambda self, vector: {**real_plan(self, vector), "ok": False, "failures": ["the chain does not take this row (test)"]})
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "the chain does not take this row (test)" in out, (out, err)
    assert net.chain.weight_calls == []
    assert not (folder / f"evidence-{DAY}.json").exists() and not (folder / f"sent-{DAY}.json").exists()
    assert not (folder / f"day-{DAY}.lock").exists()  # the lock of the refused run is released
    # the plan passes again: the same day is written and sent (the refused run did not block it)
    monkeypatch.setattr(N.NullWeightSender, "plan", real_plan)
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and "evidence written:" in out and len(net.chain.weight_calls) == 1, (out, err)
    assert (folder / f"evidence-{DAY}.json").exists() and (folder / f"sent-{DAY}.json").exists()


def test_cli_a_live_day_is_never_replaced_and_a_dry_run_cannot_replace_it_either(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder, scratch = _folders(tmp_path)
    live = _live(net, tmp_path, monkeypatch)
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and len(net.chain.weight_calls) == 1, (out, err)
    stored = (folder / f"evidence-{DAY}.json").read_bytes()
    (net.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 600 * 10**6}))
    for args in (net.validator_args(), live):
        code, out, err = run(args, chain_factory=net.factory)
        assert code == EXIT_REFUSED and "A published day is never replaced" in out, (out, err)
        assert (folder / f"evidence-{DAY}.json").read_bytes() == stored and len(net.chain.weight_calls) == 1
    assert not (scratch / f"evidence-{DAY}.json").exists()  # the refused dry run wrote nothing at all


def test_cli_one_live_run_at_a_time_per_day_and_a_dry_run_has_its_own_lock(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder, scratch = _folders(tmp_path)
    live = _live(net, tmp_path, monkeypatch)
    folder.mkdir(parents=True)
    lock = folder / f"day-{DAY}.lock"
    lock.write_text("held by another run")
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "holds the lock" in out and "nothing is written or sent" in out, (out, err)
    assert net.chain.weight_calls == [] and lock.exists() and not (folder / f"evidence-{DAY}.json").exists()
    code, out, err = run(net.validator_args(), chain_factory=net.factory)  # a dry run does not take the live lock
    assert code == EXIT_OK and (scratch / f"evidence-{DAY}.json").exists(), (out, err)
    dry_lock = scratch / f"day-{DAY}.lock"
    dry_lock.write_text("held by another dry run")
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "holds the lock" in out, (out, err)
    dry_lock.unlink()
    lock.unlink()
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and len(net.chain.weight_calls) == 1, (out, err)


def test_cli_a_second_evidence_root_is_refused(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    folder, scratch = _folders(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    for args in (net.validator_args("--out", str(elsewhere)), _live(net, tmp_path, monkeypatch) + ["--out", str(elsewhere)]):
        code, out, err = run(args, chain_factory=net.factory)
        assert code == EXIT_REFUSED and "one folder only" in out, (out, err)
    assert not elsewhere.exists() and not folder.exists() and not scratch.exists() and net.chain.weight_calls == []


# ---------------------------------------------------------------- F4: the owner-ruled switch in every re-check


def _stating_approval(tmp_path):
    """An evidence file that states the approval of the vetted-buyer rule itself (the line alone)."""
    stating = earned_day(DAY)
    stating["inputs"]["vetted_rule_approved"] = True
    assert PL.rebuild(stating, vetted_rule_approved=True).evidence == stating
    path = tmp_path / "stating.json"
    path.write_text(json.dumps(stating))
    return stating, path


def _approving_config(net, tmp_path):
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(dict(net.raw, vetted_record_rule_approved=True)))
    return path


def test_cli_verify_reads_the_switch_from_the_network_file_never_from_the_evidence(tmp_path) -> None:
    net = Net(tmp_path, network="local")
    _, stating = _stating_approval(tmp_path)
    code, out, err = run(["verify", "--evidence", str(stating)])
    assert code == EXIT_ERROR and out == "" and "never from an evidence file" in err
    code, out, err = run(["verify", "--evidence", str(stating), "--config", str(net.config)])  # this network has not approved
    assert code == EXIT_ERROR and "never from an evidence file" in err
    code, out, err = run(["verify", "--evidence", str(stating), "--config", str(_approving_config(net, tmp_path))])
    assert code == EXIT_OK and "OK: the outputs follow from the inputs" in out, err
    # a whole folder goes the same way
    chain = tmp_path / "chain"
    chain.mkdir()
    (chain / f"evidence-{DAY}.json").write_text(stating.read_text())
    code, out, err = run(["verify", "--evidence-dir", str(chain)])
    assert code == EXIT_ERROR and "never from an evidence file" in err


def test_cli_miner_reads_the_switch_from_the_network_file_never_from_the_evidence(tmp_path) -> None:
    net = Net(tmp_path, network="local")
    _, stating = _stating_approval(tmp_path)
    cy = net.world.addr("cy")
    code, out, err = run(["miner", "--config", str(net.config), "--hotkey", cy, "--evidence", str(stating)], chain_factory=net.factory)
    assert code == EXIT_ERROR and "never from an evidence file" in err and "evidence checked" not in out
    code, out, err = run(["miner", "--config", str(_approving_config(net, tmp_path)), "--hotkey", cy, "--evidence", str(stating)],
                         chain_factory=net.factory)
    assert code == EXIT_OK and "never from an evidence file" not in err, (out, err)


def test_cli_burn_week_reads_the_switch_from_the_network_file_never_from_the_evidence(tmp_path) -> None:
    net = Net(tmp_path, network="local")
    stating, _ = _stating_approval(tmp_path)
    folder, _ = _folders(tmp_path)
    folder.mkdir(parents=True)
    (folder / f"evidence-{DAY}.json").write_text(json.dumps(stating))
    readings = tmp_path / "readings.json"
    readings.write_text(json.dumps({"miner_emission_units": {DAY: 1000}, "chain_burned_units": 1000}))
    args = ["burn-week", "--config", str(net.config), "--week-of", DAY, "--readings", str(readings)]
    code, out, err = run(args)
    assert code == EXIT_ERROR and "does not rebuild" in err and "never from an evidence file" in err
    assert not (tmp_path / "data" / "weekly").exists()
