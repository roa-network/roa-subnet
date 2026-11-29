"""The demo month and the command line of the ROA-Economy."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import make_world
from roa.common.testing import throwaway_keypair
from roa.economy import nullweights as N
from roa.economy import networks as NW
from roa.economy import pipeline as PL
from roa.economy import record as R
from roa.economy import signed as S
from roa.economy.__main__ import EXIT_ERROR, EXIT_OK, EXIT_REFUSED, main
from roa.economy.demo import demo_text, run_demo
from roa.economy.oracle import MICRO
from roa.economy.params import launch_params


def run(argv, chain_factory=None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdout=out, stderr=err, chain_factory=chain_factory)
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# the demo month
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def summary() -> dict:
    return run_demo()


def test_demo_runs_every_part_and_the_shares_add_up(summary) -> None:
    assert len(summary["events"]) >= 12
    members = [row for row in summary["shares"] if "note" not in row]
    total = sum(Fraction(row["share_percent"]) for row in members) + Fraction(summary["treasury_share_percent"])
    total += Fraction(summary["burned_share_percent"])  # v3.1: the rest of the row is burned (CN-MI10)
    assert abs(total - 100) < Fraction(1, 100)
    assert Fraction(summary["treasury_tax_percent"]) == 10  # v3.1: te = 10% of the paid credit (CN-TX2)


def test_demo_related_pair_is_refused_and_the_wash_pair_cannot_profit(summary) -> None:
    text = " ".join(summary["events"])
    assert "same-coldkey" in text and "this must not happen" not in text
    wash = summary["wash"]
    tax, earned = Fraction(wash["tax_paid_usd"]), Fraction(wash["earned_today_usd"])
    assert tax == 2000  # CANONICAL-V3 levy: 10% of USD 20,000
    # v3.1 lanes: a job is credited once, when its hold ends, at most kappa (0.70) x the levy, and the
    # member keeps (1 - te) of it (CN-TX2): the pair always loses at least 37% of what it paid.
    assert 0 < earned <= tax * Fraction(7, 10) * Fraction(9, 10) + Fraction(1, 100)
    assert earned < tax
    reduced = {item["job_id"]: item["reasons"] for item in summary["reduced_jobs"]}
    assert "R6-one-counterparty" in reduced["wash-1"]


def test_demo_penalties_and_operator_review(summary) -> None:
    offences = sorted(decision["offence"] for decision in summary["penalties"])
    assert offences == ["junk-delivery", "non-delivery"]  # both by the same member: the second climbs a step
    steps = sorted(decision["step"] for decision in summary["penalties"])
    assert steps == [0, 1]  # P0 Notice, then P1 (before bench + Council only P0/P1 exist)
    assert all(decision["bond_seized"] is False for decision in summary["penalties"])
    assert summary["appeal"]["status"] == "upheld"
    assert summary["operator_review"]["action"] == "none"


def test_demo_chain_pays_what_the_evidence_says(summary) -> None:
    for row in summary["shares"]:
        if "note" in row:
            continue
        assert abs(Fraction(row["share_percent"]) - Fraction(row["paid_by_chain_percent"])) < Fraction(1, 100)
    assert abs(Fraction(summary["treasury_share_percent"]) - Fraction(summary["treasury_paid_by_chain_percent"])) < Fraction(1, 100)
    PL.rebuild(json.loads(json.dumps(summary["evidence"])))


def test_demo_record_is_signed_by_owner_and_operator(summary) -> None:
    record = R.verify_bundle(summary["record_bundle"], summary["owner_address"], operator_address=summary["operator_address"])
    assert record["epochs"]["count"] == 1 and record["treasury"]["display_currency"] == "USD"
    assert record["treasury"]["income_by_source_usd_micro"]["job-tax"] > 0
    assert record["split_in_force"]["validator_bp"] == 4100  # launch vector V = 0.41
    assert record["signing"] == {"mode": "interim", "label": R.INTERIM_LABEL}


def test_demo_text_is_readable_and_names_no_real_party(summary) -> None:
    text = demo_text(summary)
    for needle in ("What happened", "Self-dealing check", "Treasury statement", "Emission split", "Evidence hash"):
        assert needle in text
    assert "can never earn more than the tax it paid" in text


def test_demo_is_the_same_mechanism_under_other_numbers() -> None:
    # FLOORFIX fix round 2 (an owner ruling): the demo runs under the same gate as every computed day. The
    # old numbers of this test (te 5%, kappa 0.9999: credit 0.9499 per USD of fee, alone above the
    # 0.85 line of Art 2.5) are now refused; kappa 0.89 at te 5% (credit 0.8455) is the lightest
    # set that still runs, with the Welfare cap in force scaled down (an owner ruling, option B).
    from roa.common.errors import ConfigError

    with pytest.raises(ConfigError, match="extended Invariant"):
        run_demo(replace(launch_params(), emission_tax_bp=500, credit_ceiling_escrow_bp=9999, credit_sp_escrow_bp=7499))
    lighter = run_demo(replace(launch_params(), emission_tax_bp=500, credit_ceiling_escrow_bp=8900, credit_sp_escrow_bp=6400))
    assert Fraction(lighter["evidence"]["outputs"]["invariant"]["total"]) == Fraction(85, 100)
    assert Fraction(lighter["treasury_tax_percent"]) == 5
    wash_pair = {row["member"]: Fraction(row["share_percent"]) for row in lighter["shares"] if row["member"] in ("gus", "hal")}
    assert wash_pair["hal"] > 0  # the same code runs under other numbers; the ceiling can never be switched off


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


def test_cli_demo_writes_files_that_verify(tmp_path) -> None:
    code, out, err = run(["demo", "--out", str(tmp_path)])
    assert code == EXIT_OK and err == "" and "Files written" in out
    code, out, _ = run(["verify", "--evidence", str(tmp_path / "evidence.json")])
    assert code == EXIT_OK and out.startswith("OK: the outputs follow from the inputs")
    addresses = json.loads((tmp_path / "addresses.json").read_text())
    code, out, _ = run(
        ["record-verify", "--bundle", str(tmp_path / "monthly-record-bundle.json"), "--owner", addresses["owner"], "--operator", addresses["operator"]]
    )
    assert code == EXIT_OK and "signed by the owner and by the operator" in out
    code, _, err = run(["record-verify", "--bundle", str(tmp_path / "monthly-record-bundle.json"), "--owner", throwaway_keypair().ss58_address])
    assert code == EXIT_ERROR and "record signer's signature is missing" in err


def test_cli_demo_json_and_verify_catches_a_forged_file(tmp_path) -> None:
    code, out, _ = run(["demo", "--json"])
    assert code == EXIT_OK and json.loads(out)["wash"]["tax_paid_usd"] == "2000.00"
    run(["demo", "--out", str(tmp_path)])
    evidence = json.loads((tmp_path / "evidence.json").read_text())
    evidence["outputs"]["row"]["vector"]["units"][2] += 1
    (tmp_path / "forged.json").write_text(json.dumps(evidence))
    code, _, err = run(["verify", "--evidence", str(tmp_path / "forged.json")])
    assert code == EXIT_ERROR and "differing parts: row" in err
    code, _, err = run(["verify", "--evidence", str(tmp_path / "missing.json")])
    assert code == EXIT_ERROR and "no file at" in err


def test_cli_params_and_split() -> None:
    code, out, _ = run(["params"])
    shown = json.loads(out)
    assert code == EXIT_OK and shown["sha256"] == launch_params().sha256
    assert shown["params"]["split_target_bp"] == [1100, 0, 1500, 4100, 3300]
    code, out, _ = run(["split", "--root-term", "989624", "--alpha-issued", "20000"])
    plan = json.loads(out)
    assert code == EXIT_OK and plan["target_allowed"] is True and plan["signed"] is False
    assert plan["proposed"]["validator_bp"] == 4100
    code, out, _ = run(["split", "--root-term", "989624", "--alpha-issued", "400000"])
    assert json.loads(out)["target_allowed"] is True


def test_cli_usage_errors() -> None:
    assert run([])[0] == 2
    assert run(["dance"])[0] == 2


def test_cli_sign_makes_a_record_any_checker_accepts(tmp_path, monkeypatch) -> None:
    key = throwaway_keypair()
    (tmp_path / "bid.json").write_text(json.dumps({"schema": "roa.bid/1", "job_id": "j", "ask_units": 5}))
    monkeypatch.setattr("roa.economy.__main__.load_key_file", lambda path: key)
    code, out, _ = run(["sign", "--domain", "ROA-BID/1", "--record", str(tmp_path / "bid.json"), "--key-path", str(tmp_path / "hotkey")])
    assert code == EXIT_OK
    record = S.open_signed(json.loads(out), S.DOMAIN_BID, signer=key.ss58_address)
    assert record["ask_units"] == 5
    (tmp_path / "list.json").write_text("[1, 2]")
    code, _, err = run(["sign", "--domain", "ROA-BID/1", "--record", str(tmp_path / "list.json"), "--key-path", "x"])
    assert code == EXIT_ERROR and "JSON object" in err


def test_cli_sign_refuses_a_key_file_that_others_can_read(tmp_path) -> None:
    (tmp_path / "bid.json").write_text("{}")
    loose = tmp_path / "hotkey"
    loose.write_text("{}")
    loose.chmod(0o644)
    code, out, err = run(["sign", "--domain", "ROA-BID/1", "--record", str(tmp_path / "bid.json"), "--key-path", str(loose)])
    assert code == EXIT_REFUSED and out == "" and "REFUSED" in err


# ---- validator and miner on the in-memory Null chain ------------------------


class Net:
    """A registered Null subnet on the fake chain plus the files a validator reads."""

    def __init__(self, tmp_path, network: str = "test", started: bool = True) -> None:
        # started=True: a signed validation start is in force (earned mode, v3 behaviour);
        # started=False: no start record, so the validator runs in burn-all mode (v3.1).
        self.world = make_world(names=("ann", "bob", "cy", "dee"))
        self.world.fund("ann", 100)
        from roa.economy import escrow as E
        from roa.economy import market as M
        from _eco_util import H, TAO

        self.world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, self.world.ref(), source=E.SOURCE_OTHER)
        self.world.market.post_job(self.world.seed_job("seed-1", 2))
        self.world.market.bid(self.world.bid("cy", "seed-1"))
        self.world.award_to("desk", "seed-1", "cy")
        self.world.market.deliver(self.world.delivery("cy", "seed-1"))
        self.world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
        self.world.market.accept(self.world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
        self.world.market.settle("seed-1")
        self.validator, self.operator, self.treasury = throwaway_keypair(), throwaway_keypair(), throwaway_keypair()
        # an owner ruling item 4: test expects commit-reveal on, finney expects it off (the
        # loader refuses the other value); the fake chain matches the file so the send
        # check passes; local keeps it off.
        self.chain = N.FakeNullChain(netuid=77, commit_reveal=network == "test")
        self.chain.register(0, self.validator.ss58_address)
        self.chain.register(9, self.treasury.ss58_address)
        self.chain.register(50, throwaway_keypair().ss58_address)  # the burn UID (CANONICAL-V3 row 11)
        for member in self.world.members:
            self.chain.register(member.uid, member.hotkey)
        self.chain.stake = {0: 1000}
        self.chain.grant_weights_proxy(self.validator.ss58_address, self.operator.ss58_address)
        self.inputs = tmp_path / "inputs"
        self.inputs.mkdir()
        (self.inputs / "members.json").write_text(json.dumps(self.world.members.to_list()))
        (self.inputs / "settled-jobs.json").write_text(json.dumps([job.to_dict() for job in self.world.market.settled_jobs()]))
        (self.inputs / "emission.json").write_text(json.dumps({"miner_row_usd_micro": 500 * MICRO}))
        raw = {
            "schema": NW.CONFIG_SCHEMA,
            "network": network,
            "endpoint": "ws://127.0.0.1:9944" if network == "local" else None,
            "netuid": 77,
            "validator_hotkey": self.validator.ss58_address,
            "treasury_uid": 9,
            "burn_uid": 50,
            "oversight_address": throwaway_keypair().ss58_address,
            "expect_epoch_consensus": "Null",
            "expect_max_allowed_uids": 2500,
            "expect_commit_reveal": network == "test",
            "allow_direct_hotkey": False,
            "params_file": None,
            "judge_schedule": None,
            "data_dir": str(tmp_path / "data"),
        }
        if started:
            from roa.economy import validation_start as VS

            record = VS.build_start_record(
                netuid=77,
                network=network,
                start_day="2026-11-01",
                params_sha256=launch_params().sha256,
                burn_uid=50,
                gates={name: "ab" * 32 for name in VS.REQUIRED_GATES},
                made_utc="2026-10-31T12:00:00Z",
            )
            published = VS.start_bundle(record, [VS.sign_start(record, throwaway_keypair()), VS.sign_start(record, self.operator)])
            (self.inputs / "validation-start-bundle.json").write_text(json.dumps(published))
            raw["validation_start"] = {"day": "2026-11-01", "record_sha256": published["record_sha256"]}
            self.start_bundle = published
        self.config = tmp_path / f"{network}.json"
        self.config.write_text(json.dumps(raw))
        self.raw = raw
        self.tmp = tmp_path

    def factory(self, settings):
        self.settings = settings
        return self.chain

    def validator_args(self, *more: str) -> list[str]:
        return ["validator", "--config", str(self.config), "--inputs", str(self.inputs), "--day", "2026-11-16", *more]


def test_cli_validator_dry_run_writes_evidence_and_sends_nothing(tmp_path) -> None:
    net = Net(tmp_path)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and err == ""
    assert "consensus Null" in out and "permit holder UID [0]" in out and "dry run: the row would be sent now" in out
    # FIX ROUND 5 (F3, option A): a dry run writes its evidence to data_dir/dry-run and nothing into the
    # network's evidence folder (not a file, not a lock, not the folder).
    assert not (tmp_path / "data" / "evidence").exists()
    evidence = json.loads((tmp_path / "data" / "dry-run" / "evidence-2026-11-16.json").read_text())
    assert PL.rebuild(evidence).row.vector is not None
    assert net.chain.weight_calls == [] and net.settings.mode.value == "dry-run"


def test_cli_validator_live_needs_a_key_and_sends_through_the_proxy(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="local")
    code, _, err = run(net.validator_args("--live"), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "REFUSED" in err and net.chain.weight_calls == []
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    code, out, err = run(net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key")), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "sent:" in out and len(net.chain.weight_calls) == 1
    call = net.chain.weight_calls[0]
    assert call["proxy_type"] == "Weights" and call["signer_address"] == net.operator.ss58_address
    assert 9 in call["chain_uids"]  # the Treasury UID receives the emission tax
    evidence = json.loads((tmp_path / "data" / "evidence" / "evidence-2026-11-16.json").read_text())
    assert evidence["outputs"]["row"]["vector"]["units"] == call["chain_values"]


def test_cli_validator_refuses_when_the_permit_is_lost_or_the_subnet_is_not_null(tmp_path) -> None:
    net = Net(tmp_path)
    net.chain.stake[2] = 10**9
    code, out, _ = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "holds the sole validator permit, not our UID 0" in out
    assert not (tmp_path / "data" / "evidence").exists()  # refused before anything was computed
    net.chain.stake = {0: 1000}
    net.chain.consensus = "Yuma"
    code, out, _ = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "not Null" in out


def test_cli_validator_says_what_an_unfilled_configuration_lacks(tmp_path) -> None:
    net = Net(tmp_path)
    net.raw.update(netuid=None, validator_hotkey=None)
    net.config.write_text(json.dumps(net.raw))
    code, out, _ = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_ERROR and "netuid" in out and "validator_hotkey" in out


def test_cli_validator_mainnet_write_is_stopped_by_the_guard(tmp_path, monkeypatch) -> None:
    net = Net(tmp_path, network="finney")
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    code, _, err = run(net.validator_args("--live", "--key-path", str(tmp_path / "k")), chain_factory=net.factory)
    assert code == EXIT_REFUSED and net.chain.weight_calls == []  # no --i-understand-mainnet
    code, _, err = run(
        net.validator_args("--live", "--key-path", str(tmp_path / "k"), "--i-understand-mainnet", "--network-typed"),
        chain_factory=net.factory,
    )
    assert code == EXIT_REFUSED and net.chain.weight_calls == []  # the chain behind it is not mainnet


def test_cli_miner_status(tmp_path) -> None:
    net = Net(tmp_path)
    cy = net.world.addr("cy")
    code, out, _ = run(["miner", "--config", str(net.config), "--hotkey", cy], chain_factory=net.factory)
    assert code == EXIT_OK and "registered as UID 3" in out
    run(net.validator_args(), chain_factory=net.factory)
    evidence = tmp_path / "data" / "dry-run" / "evidence-2026-11-16.json"  # FIX ROUND 5 (F3): where a dry run writes
    code, out, _ = run(["miner", "--config", str(net.config), "--hotkey", cy, "--evidence", str(evidence)], chain_factory=net.factory)
    assert code == EXIT_OK and "evidence checked" in out and "supply" in out
    stranger = throwaway_keypair().ss58_address
    code, out, _ = run(["miner", "--config", str(net.config), "--hotkey", stranger], chain_factory=net.factory)
    assert code == EXIT_ERROR and "NOT registered" in out and "never registers a key" in out
    net.raw.update(netuid=None)
    net.config.write_text(json.dumps(net.raw))
    code, out, _ = run(["miner", "--config", str(net.config), "--hotkey", cy], chain_factory=net.factory)
    assert code == EXIT_ERROR and "not registered on test yet" in out