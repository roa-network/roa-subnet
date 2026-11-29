"""v3.1: 100% of the miner row is burned until the validation mechanism starts.

owner decision 2026-11-13 item 14. The emission vector cannot do it (miner slot >= 0.33); the weight
row can, and an EMPTY row must never be set (Null pays an empty row equally to every
registered UID, which would pay free proof-of-work registrants).
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest

from _eco_util import H, TAO, make_world
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from roa.economy import nullweights as N
from roa.economy import pipeline as PL
from roa.economy import validation_start as VS
from roa.economy.params import launch_params

ROOT = Path(__file__).resolve().parents[1]
BURN_UID, TREASURY_UID = 50, 9


def _world_with_work():
    world = make_world(names=("ann", "bob", "cy", "dee"))
    world.fund("ann", 100)
    world.trade("ann", "bob", "job-1", 2)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 2))
    world.market.bid(world.bid("cy", "seed-1"))
    world.award_to("desk", "seed-1", "cy")
    world.market.deliver(world.delivery("cy", "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.settle("seed-1")
    return world


def _inputs(world, **over) -> PL.EpochInputs:
    registered = {member.uid: member.hotkey for member in world.members}
    registered[TREASURY_UID] = throwaway_keypair().ss58_address
    registered[BURN_UID] = throwaway_keypair().ss58_address
    base = dict(
        netuid=77,
        day="2026-11-13",
        version_key=0,
        params=launch_params(),
        members=world.members,
        registered=registered,
        jobs=world.market.settled_jobs(),
        treasury_uid=TREASURY_UID,
        burn_uid=BURN_UID,
        miner_row_usd_micro=500 * 10**6,
    )
    base.update(over)
    return PL.EpochInputs(**base)


def test_burn_all_row_is_one_entry_the_burn_uid() -> None:
    world = _world_with_work()
    result = PL.run_epoch(_inputs(world, burn_all=True))
    vector = result.row.vector
    assert vector is not None and list(vector.uids) == [BURN_UID] and list(vector.units) == [N.U16_MAX]
    assert result.shares.members == {} and result.shares.burned == Fraction(1)
    assert result.shares.treasury == 0 and result.shares.stranded == 0
    assert result.evidence["outputs"]["mode"] == VS.MODE_BURN_ALL
    assert result.evidence["inputs"]["burn_all"] is True
    assert VS.BURN_ALL_NOTE in result.evidence["outputs"]["notes"]
    # the scores are still computed and published, for information only
    assert {item["hotkey"] for item in result.evidence["outputs"]["scores"]} >= {world.addr("bob"), world.addr("cy")}
    assert VS.check_burn_row(vector, BURN_UID) == []
    rebuilt = PL.rebuild(result.evidence)
    assert rebuilt.evidence_sha256 == result.evidence_sha256


def test_earned_mode_is_unchanged_and_names_its_start_record() -> None:
    world = _world_with_work()
    burn = PL.run_epoch(_inputs(world, burn_all=True))
    # v3.1: the jobs settled on 2026-11-13 are credited when their 72-hour hold ends (CN-MI13)
    earned = PL.run_epoch(_inputs(world, validation_start_sha256="cd" * 32, day="2026-11-16"))
    assert earned.evidence["outputs"]["mode"] == VS.MODE_EARNED
    assert earned.evidence["inputs"]["validation_start_sha256"] == "cd" * 32
    assert world.addr("bob") in earned.shares.members and TREASURY_UID in earned.row.vector.uids
    assert burn.evidence_sha256 != earned.evidence_sha256
    assert PL.rebuild(earned.evidence).evidence_sha256 == earned.evidence_sha256


def test_burn_all_without_a_burn_uid_is_refused_never_an_empty_row() -> None:
    world = _world_with_work()
    with pytest.raises(N.NullRefused, match="empty row"):
        PL.run_epoch(_inputs(world, burn_all=True, burn_uid=None))


def test_burn_all_and_a_start_record_cannot_both_be_in_force() -> None:
    world = _world_with_work()
    with pytest.raises(PL.EvidenceError, match="cannot both"):
        PL.run_epoch(_inputs(world, burn_all=True, validation_start_sha256="cd" * 32))
    with pytest.raises(PL.EvidenceError, match="hash"):
        PL.run_epoch(_inputs(world, validation_start_sha256="not-a-hash"))


def test_forged_burn_all_evidence_does_not_rebuild() -> None:
    world = _world_with_work()
    result = PL.run_epoch(_inputs(world, burn_all=True))
    forged = json.loads(json.dumps(result.evidence))
    forged["inputs"]["burn_all"] = False  # claim earned mode for the same row
    with pytest.raises(PL.EvidenceError):
        PL.rebuild(forged)


def test_burn_all_with_no_members_and_no_jobs_still_sets_the_burn_row() -> None:
    world = make_world(names=("ann",))
    result = PL.run_epoch(_inputs(world, burn_all=True, jobs=[]))
    assert list(result.row.vector.uids) == [BURN_UID]


def test_mode_for_day_defaults_to_burn_all() -> None:
    assert VS.mode_for_day(None, "2026-11-13") == (True, None)
    entry = {"day": "2026-12-01", "record_sha256": "ef" * 32}
    assert VS.mode_for_day(entry, "2026-11-30") == (True, None)
    assert VS.mode_for_day(entry, "2026-12-01") == (False, "ef" * 32)
    assert VS.mode_for_day(entry, "2027-01-01") == (False, "ef" * 32)
    with pytest.raises(VS.ValidationStartError):
        VS.mode_for_day(entry, "2026-13-01")


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"day": "2026-12-01"}, "exactly"),
        ({"day": "2026-12-01", "record_sha256": "XY" * 32}, "hex"),
        ({"day": "1 Dec 2026", "record_sha256": "ef" * 32}, "YYYY-MM-DD"),
        ({"day": "2026-12-01", "record_sha256": "ef" * 32, "who": "x"}, "exactly"),
        ("2026-12-01", "object"),
    ],
)
def test_config_entry_is_checked(entry, message) -> None:
    with pytest.raises(VS.ValidationStartError, match=message):
        VS.parse_config_entry(entry)


def test_shipped_network_configurations_start_in_burn_all_mode() -> None:
    for name in ("local", "test", "finney"):
        config = NW.load_config(ROOT / "config" / "networks" / f"{name}.json")
        assert config.validation_start is None
        assert config.mode_for_day("2026-11-13") == (True, None)
        raw = json.loads((ROOT / "config" / "networks" / f"{name}.json").read_text())
        assert raw["validation_start"] is None  # written out explicitly, not by omission


def test_a_configuration_without_the_name_is_burn_all_and_a_bad_entry_is_refused() -> None:
    raw = json.loads((ROOT / "config" / "networks" / "test.json").read_text())
    raw.pop("validation_start")
    assert NW.parse_config(raw).mode_for_day("2030-01-01") == (True, None)
    raw["validation_start"] = {"day": "2026-12-01", "record_sha256": "zz"}
    with pytest.raises(ConfigError, match="record_sha256"):
        NW.parse_config(raw)


def _start(signer=None, operator=None, **over):
    record = VS.build_start_record(
        netuid=77,
        network="test",
        start_day="2026-12-01",
        params_sha256=launch_params().sha256,
        burn_uid=BURN_UID,
        gates={name: "ab" * 32 for name in VS.REQUIRED_GATES},
        made_utc="2026-11-30T12:00:00Z",
        **over,
    )
    signer = signer or throwaway_keypair()
    operator = operator or throwaway_keypair()
    return record, signer, operator


def test_start_record_needs_two_different_keys() -> None:
    record, signer, operator = _start()
    both = VS.start_bundle(record, [VS.sign_start(record, signer), VS.sign_start(record, operator)])
    assert VS.verify_start(both, signer.ss58_address, operator.ss58_address) == record
    only_one = VS.start_bundle(record, [VS.sign_start(record, signer)])
    with pytest.raises(VS.ValidationStartError, match="Operator"):
        VS.verify_start(only_one, signer.ss58_address, operator.ss58_address)
    with pytest.raises(VS.ValidationStartError, match="different keys"):
        VS.verify_start(both, signer.ss58_address, signer.ss58_address)
    stranger = throwaway_keypair()
    with pytest.raises(VS.ValidationStartError, match="missing"):
        VS.verify_start(both, signer.ss58_address, stranger.ss58_address)


def test_start_record_over_another_text_is_refused() -> None:
    record, signer, operator = _start()
    other = dict(record, start_day="2026-11-14")
    published = VS.start_bundle(record, [VS.sign_start(record, signer), VS.sign_start(other, operator)])
    with pytest.raises(VS.ValidationStartError, match="another record"):
        VS.verify_start(published, signer.ss58_address, operator.ss58_address)


def test_start_record_needs_every_gate() -> None:
    with pytest.raises(VS.ValidationStartError, match="lacks gate evidence"):
        VS.build_start_record(
            netuid=77, network="test", start_day="2026-12-01", params_sha256=H, burn_uid=BURN_UID,
            gates={"tests-green": H}, made_utc="2026-11-30T12:00:00Z",
        )  # fmt: skip
    with pytest.raises(VS.ValidationStartError, match="unknown gate"):
        VS.build_start_record(
            netuid=77, network="test", start_day="2026-12-01", params_sha256=H, burn_uid=BURN_UID,
            gates={**{name: H for name in VS.REQUIRED_GATES}, "vibes": H}, made_utc="2026-11-30T12:00:00Z",
        )  # fmt: skip


def test_configuration_must_name_the_verified_record() -> None:
    record, signer, operator = _start()
    good = {"day": "2026-12-01", "record_sha256": VS.start_record_sha256(record)}
    VS.check_config_matches(record, good, netuid=77, burn_uid=BURN_UID)
    with pytest.raises(VS.ValidationStartError, match="another start record"):
        VS.check_config_matches(record, {"day": "2026-12-01", "record_sha256": "ef" * 32}, netuid=77, burn_uid=BURN_UID)
    with pytest.raises(VS.ValidationStartError, match="burn UID"):
        VS.check_config_matches(record, good, netuid=77, burn_uid=51)


def test_check_burn_row_refuses_everything_but_the_burn_uid() -> None:
    from roa.validator.ranking import WeightVector

    assert "empty row" in VS.check_burn_row(None, BURN_UID)[0]
    assert "burn UID" in VS.check_burn_row(None, None)[0]
    two = WeightVector(netuid=77, day="2026-11-13", version_key=0, uids=(3, BURN_UID), units=(10, 65535))
    assert "only the burn UID" in VS.check_burn_row(two, BURN_UID)[0]
    one = WeightVector(netuid=77, day="2026-11-13", version_key=0, uids=(BURN_UID,), units=(65535,))
    assert VS.check_burn_row(one, BURN_UID) == []


# ---------------------------------------------------------------------------
# the validator command
# ---------------------------------------------------------------------------


def test_cli_validator_without_a_start_record_burns_the_whole_row(tmp_path, monkeypatch) -> None:
    from test_eco_demo_cli import EXIT_OK, Net, run

    net = Net(tmp_path, network="local", started=False)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "PRE-VALIDATION BURN-ALL" in out
    # FIX ROUND 5 (F3, option A): the dry run writes to data_dir/dry-run; the evidence folder is written by the live run
    assert not (tmp_path / "data" / "evidence").exists()
    evidence = json.loads((tmp_path / "data" / "dry-run" / "evidence-2026-11-16.json").read_text())
    assert evidence["outputs"]["mode"] == VS.MODE_BURN_ALL and evidence["outputs"]["shares"] == []
    assert evidence["outputs"]["row"]["vector"]["uids"] == [50]
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    code, out, err = run(net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key")), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert len(net.chain.weight_calls) == 1 and net.chain.weight_calls[0]["chain_uids"] == [50]
    live_evidence = json.loads((tmp_path / "data" / "evidence" / "evidence-2026-11-16.json").read_text())
    assert live_evidence["outputs"]["mode"] == VS.MODE_BURN_ALL and live_evidence["outputs"]["row"]["vector"]["uids"] == [50]


def test_cli_validator_burn_all_without_a_burn_uid_is_refused(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_REFUSED, Net, run

    net = Net(tmp_path, started=False)
    net.raw["burn_uid"] = None
    net.config.write_text(json.dumps(net.raw))
    code, out, _ = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "needs burn_uid" in out
    assert not (tmp_path / "data" / "evidence" / "evidence-2026-11-16.json").exists()


def test_cli_validator_refuses_a_start_record_it_cannot_see(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_REFUSED, Net, run

    net = Net(tmp_path)  # a start record is in force
    (net.inputs / "validation-start-bundle.json").unlink()
    code, out, _ = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_REFUSED and "validation-start-bundle.json" in out


def test_cli_validator_earned_mode_after_the_start_day(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_OK, Net, run

    net = Net(tmp_path)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "mode: earned" in out
    evidence = json.loads((tmp_path / "data" / "dry-run" / "evidence-2026-11-16.json").read_text())  # FIX ROUND 5 (F3): a dry run
    assert evidence["outputs"]["mode"] == VS.MODE_EARNED
    assert evidence["inputs"]["validation_start_sha256"] == net.start_bundle["record_sha256"]
