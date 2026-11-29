"""The epoch pipeline and its evidence, the monthly signed record, network configurations."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import H, NETUID, TAO, make_world
from roa.common.canonical import hash_canonical
from roa.common.config import Mode
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from roa.economy import pipeline as PL
from roa.economy import record as R
from roa.economy import tax as T
from roa.economy.oracle import MICRO
from roa.economy.params import launch_params
from roa.economy.split import SplitVector

DAY = "2026-11-13"
CREDIT_DAY = "2026-11-16"  # v3.1: jobs settled on DAY are credited when their 72-hour hold ends (CN-MI13)


def busy_world():
    """Four members; a seeded job, a vetted job, an open job and a related-party job."""
    world = make_world(names=("ann", "bob", "cy", "dee", "eve"), coldkeys={"eve": "dee"}, vetted={"acme": "ann"})
    for name in ("ann", "bob", "dee"):
        world.fund(name, 100)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 2))
    world.market.bid(world.bid("cy", "seed-1"))
    world.award_to("desk", "seed-1", "cy")
    world.market.deliver(world.delivery("cy", "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))  # DEFS J2: the requester accepts
    world.market.settle("seed-1")
    world.trade("ann", "bob", "vet-1", budget_tao=1, demand_class="vetted", buyer_ref="acme")
    world.trade("bob", "cy", "open-1", budget_tao=1)
    return world


def inputs_for(world, **over) -> PL.EpochInputs:
    registered = {member.uid: member.hotkey for member in world.members}
    treasury = throwaway_keypair().ss58_address
    registered[0] = treasury
    registered[99] = throwaway_keypair().ss58_address  # the burn UID (CANONICAL-V3 row 11)
    base = dict(
        netuid=NETUID,
        day=CREDIT_DAY,
        version_key=1,
        params=world.params,
        members=world.members,
        registered=registered,
        jobs=world.market.settled_jobs(),
        standing={},
        treasury_uid=0,
        burn_uid=99,
        miner_row_usd_micro=1000 * MICRO,
        snapshot_block=5000,
    )
    base.update(over)
    return PL.EpochInputs(**base)


# ---------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------


def test_an_epoch_from_settled_jobs_to_a_row() -> None:
    world = busy_world()
    result = PL.run_epoch(inputs_for(world))
    assert result.shares.total() == 1
    cy, bob, ann = (result.shares.members[world.addr(name)] for name in ("cy", "bob", "ann"))
    assert cy.supply > bob.supply > 0  # cy did the seeded job and the open job
    assert ann.demand > 0  # ann brought vetted demand
    assert result.row.vector is not None and 0 in result.row.vector.uids  # the Treasury UID is in the row
    assert result.evidence["schema"] == PL.EVIDENCE_SCHEMA
    assert result.evidence_sha256 == hash_canonical(result.evidence)
    assert result.evidence["outputs"]["row"]["vector_sha256"] == result.row.vector.sha256
    json.dumps(result.evidence)  # plain JSON: whole numbers and text only


def test_the_same_inputs_give_the_same_file_to_the_last_byte() -> None:
    world = busy_world()
    inputs = inputs_for(world)
    first = PL.run_epoch(inputs)
    shuffled = replace(inputs, jobs=list(reversed(inputs.jobs)))
    assert PL.run_epoch(shuffled).evidence_sha256 == first.evidence_sha256
    assert PL.run_epoch(inputs).evidence == first.evidence


def test_anyone_can_rebuild_an_epoch_from_its_evidence() -> None:
    world = busy_world()
    result = PL.run_epoch(inputs_for(world))
    published = json.loads(json.dumps(result.evidence))  # as read from a published file
    again = PL.rebuild(published)
    assert again.evidence_sha256 == result.evidence_sha256
    assert again.row.vector.sha256 == result.row.vector.sha256


def test_a_changed_row_or_changed_share_is_caught_by_the_rebuild() -> None:
    world = busy_world()
    published = json.loads(json.dumps(PL.run_epoch(inputs_for(world)).evidence))
    forged = copy.deepcopy(published)
    forged["outputs"]["row"]["vector"]["units"][1] += 1  # the operator favours one member
    with pytest.raises(PL.EvidenceError, match="differing parts: row"):
        PL.rebuild(forged)
    forged = copy.deepcopy(published)
    forged["inputs"]["jobs"][0]["gross_usd_micro"] *= 10  # or changes an input after the fact
    with pytest.raises(PL.EvidenceError, match="do not follow from the inputs"):
        PL.rebuild(forged)
    forged = copy.deepcopy(published)
    forged["params"]["treasury_fee_bp"] = 1200
    with pytest.raises(PL.EvidenceError, match="params_sha256 does not match"):
        PL.rebuild(forged)


def test_malformed_evidence_is_refused() -> None:
    world = busy_world()
    published = json.loads(json.dumps(PL.run_epoch(inputs_for(world)).evidence))
    with pytest.raises(PL.EvidenceError, match="not a roa.economy-evidence/1"):
        PL.rebuild({"schema": "other"})
    with pytest.raises(PL.EvidenceError, match="exactly"):
        PL.rebuild(dict(published, extra=1))
    broken = copy.deepcopy(published)
    del broken["inputs"]["jobs"][0]["supplier"]
    with pytest.raises(PL.EvidenceError, match="inputs are malformed"):
        PL.rebuild(broken)
    broken = copy.deepcopy(published)
    broken["inputs"]["standing"] = {world.addr("bob"): 20000}
    with pytest.raises(PL.EvidenceError, match="standing factor"):
        PL.rebuild(broken)
    broken = copy.deepcopy(published)
    broken["inputs"]["jobs"].reverse()
    with pytest.raises(PL.EvidenceError, match="canonical order"):
        PL.rebuild(broken)
    with pytest.raises(PL.EvidenceError, match="listed twice"):
        jobs = world.market.settled_jobs()
        PL.run_epoch(inputs_for(world, jobs=jobs + jobs[:1]))
    with pytest.raises(PL.EvidenceError, match="must be a hash"):
        PL.run_epoch(inputs_for(world, previous_evidence_sha256="x"))


def test_related_party_trade_is_reported_and_counts_for_nobody() -> None:
    world = busy_world()
    # dee and eve share a coldkey; the marketplace refuses their trade, so a job that
    # reaches scoring with such a pair can only come from a list that changed later.
    job = world.market.settled_jobs()[0]
    related = replace(job, job_id="rel-1", poster=world.addr("dee"), credit_to=world.addr("dee"), supplier=world.addr("eve"), demand_class="open")
    result = PL.run_epoch(inputs_for(world, jobs=world.market.settled_jobs() + [related]))
    reduced = {item["job_id"]: item["reasons"] for item in result.evidence["outputs"]["reduced_jobs"]}
    assert reduced["rel-1"] == ["R1-related:same-coldkey"]
    assert set(result.evidence["outputs"]["suspects"]) == {world.addr("dee"), world.addr("eve")}
    assert result.shares.members[world.addr("eve")].supply == 0


def test_a_penalised_member_keeps_less_and_an_excluded_member_leaves_the_row() -> None:
    world = busy_world()
    clean = PL.run_epoch(inputs_for(world))
    standing = {world.addr("cy"): 5000, world.addr("bob"): 0}
    result = PL.run_epoch(inputs_for(world, standing=standing))
    assert result.shares.members[world.addr("cy")].share < clean.shares.members[world.addr("cy")].share
    bob_uid = world.members.get(world.addr("bob")).uid
    assert bob_uid not in result.row.vector.uids  # zero weight: the chain will prune this seat first
    assert PL.rebuild(json.loads(json.dumps(result.evidence))).evidence_sha256 == result.evidence_sha256


def test_evidence_files_chain_day_to_day() -> None:
    world = busy_world()
    one = PL.run_epoch(inputs_for(world))
    two = PL.run_epoch(inputs_for(world, day="2026-11-17", previous_evidence_sha256=one.evidence_sha256))
    PL.check_chain_of_days([one.evidence, two.evidence])
    with pytest.raises(PL.EvidenceError, match="does not name the evidence"):
        loose = PL.run_epoch(inputs_for(world, day="2026-11-17", previous_evidence_sha256=H))
        PL.check_chain_of_days([one.evidence, loose.evidence])
    with pytest.raises(PL.EvidenceError, match="day order"):
        PL.check_chain_of_days([two.evidence, one.evidence])


def test_no_treasury_uid_means_no_tax_at_source_and_a_note() -> None:
    world = busy_world()
    result = PL.run_epoch(inputs_for(world, treasury_uid=None))
    assert result.shares.treasury == 0 and result.row.treasury_uid is None
    # v3.1 (CN-TX2, CN-MI10): without a Treasury UID the Treasury allocation of the day's credit is burned
    assert any("no Treasury UID" in note for note in result.evidence["outputs"]["notes"])
    assert result.shares.burned > 0 and result.shares.total() == Fraction(1)


# ---------------------------------------------------------------------------
# the monthly signed record
# ---------------------------------------------------------------------------


def month_record(world, epochs=None, previous=None, month="2026-11", through_day="2026-11-14", statement_month=None):
    book = T.TreasuryBook(world.ledger, own_netuid=NETUID, clock=world.clock)
    start, end = R.month_bounds(statement_month or month)
    statement = book.statement(statement_month or month, start + "T00:00:00Z", end + "T00:00:00Z")
    lines = epochs if epochs is not None else [
        R.EpochLine("2026-11-13", "aa" * 32, "bb" * 32, 1000),
        R.EpochLine("2026-11-14", "cc" * 32, None, None),
    ]
    return R.build_record(
        netuid=NETUID,
        network="test",
        month=month,
        made_utc="2026-12-01T06:00:00Z",
        params=world.params,
        split_in_force=SplitVector.of((0, 0, 1500, 4069, 4431)),
        epochs=lines,
        escrow_ledger_head=world.ledger.head_hash(),
        treasury_statement=statement,
        penalties={"decisions": 0, "by_step": {}, "by_offence": {}, "overturned": 0},
        penalty_decisions_root="0" * 64,
        judge_spend_microusd={"claude": 1_200_000, "local": 0},
        operator_review={"findings": [], "action": "none", "instruction": None},
        operator_repayment={"month": "2026-10", "due_usd_micro": 0, "paid_usd_micro": 0},
        previous_record_sha256=previous,
        through_day=through_day,
    )


def test_month_bounds() -> None:
    assert R.month_bounds("2026-11") == ("2026-11-01", "2026-12-01")
    assert R.month_bounds("2026-12") == ("2026-12-01", "2027-01-01")
    assert R.month_bounds("2028-02") == ("2028-02-01", "2028-03-01")
    assert R.previous_month("2027-01") == "2026-12"
    for bad in ("2026-13", "26-11", "2026-1", 202611):
        with pytest.raises(R.RecordError):
            R.month_bounds(bad)  # type: ignore[arg-type]


def test_record_pins_the_month_by_hash() -> None:
    world = busy_world()
    record = month_record(world)
    assert record["schema"] == R.RECORD_SCHEMA and record["params_sha256"] == world.params.sha256
    assert record["epochs"]["count"] == 2
    assert record["epochs"]["days_without_evidence"] == [f"2026-11-{n:02d}" for n in range(1, 13)]
    assert record["epochs"]["days_without_weights"] == ["2026-11-14"]
    assert record["treasury"]["display_currency"] == "USD"
    assert record["treasury"]["income_by_source_usd_micro"]["job-tax"] == 80 * MICRO  # two jobs of 1 TAO at the 10% levy
    assert record["judges"]["total_microusd"] == 1_200_000
    assert record["escrow_ledger_head"] == world.ledger.head_hash()
    assert R.record_sha256(record) == hash_canonical(record)


def test_record_refuses_what_does_not_belong_to_the_month() -> None:
    world = busy_world()
    with pytest.raises(R.RecordError, match="is not in 2026-11"):
        month_record(world, epochs=[R.EpochLine("2026-12-01", "aa" * 32, None, None)])
    with pytest.raises(R.RecordError, match="same day"):
        month_record(world, epochs=[R.EpochLine("2026-11-13", "aa" * 32, None, None)] * 2)
    with pytest.raises(R.RecordError, match="evidence hash"):
        month_record(world, epochs=[R.EpochLine("2026-11-13", "zz", None, None)])
    with pytest.raises(R.RecordError, match="another period"):
        month_record(world, statement_month="2026-10")
    with pytest.raises(R.RecordError, match="previous record"):
        month_record(world, previous="nope")


def test_owner_signature_and_operator_co_signature_verify_offline() -> None:
    world = busy_world()
    owner, operator, stranger = throwaway_keypair(), throwaway_keypair(), throwaway_keypair()
    record = month_record(world)
    published = R.bundle(record, [R.sign_record(record, owner), R.sign_record(record, operator)])
    published = json.loads(json.dumps(published))
    assert R.verify_bundle(published, owner.ss58_address) == record
    assert R.verify_bundle(published, owner.ss58_address, operator_address=operator.ss58_address) == record
    with pytest.raises(R.RecordError, match="record signer's signature is missing"):
        R.verify_bundle(published, stranger.ss58_address)
    with pytest.raises(R.RecordError, match="operator's signature is missing"):
        R.verify_bundle(published, owner.ss58_address, operator_address=stranger.ss58_address)
    with pytest.raises(R.RecordError, match="different keys"):
        R.verify_bundle(published, owner.ss58_address, operator_address=owner.ss58_address)
    with pytest.raises(R.RecordError, match="owner's signature does not hold"):
        R.verify_bundle(published, owner.ss58_address, owner_key_type="ed25519")


def test_a_changed_record_or_a_signature_over_another_record_is_refused() -> None:
    world = busy_world()
    owner = throwaway_keypair()
    record = month_record(world)
    other = dict(record, made_utc="2026-12-02T00:00:00Z")
    mixed = R.bundle(record, [R.sign_record(other, owner)])
    with pytest.raises(R.RecordError, match="over another record"):
        R.verify_bundle(mixed, owner.ss58_address)
    with pytest.raises(R.RecordError, match="carries no signature"):
        R.verify_bundle(R.bundle(record, []), owner.ss58_address)
    with pytest.raises(R.RecordError, match="not a roa.monthly-record-bundle/1"):
        R.verify_bundle({"schema": "x"}, owner.ss58_address)
    with pytest.raises(R.RecordError, match="malformed"):
        R.verify_bundle({"schema": R.BUNDLE_SCHEMA, "record_sha256": "0" * 64, "signatures": [{"x": 1}]}, owner.ss58_address)
    with pytest.raises(R.RecordError, match="not a roa.monthly-record/1"):
        R.sign_record({"schema": "x"}, owner)
    # A record whose roots do not match its own lines is refused even when it is signed.
    crooked = copy.deepcopy(record)
    crooked["epochs"]["lines"][0]["evidence_sha256"] = "dd" * 32
    with pytest.raises(R.RecordError, match="evidence root does not match"):
        R.verify_bundle(R.bundle(crooked, [R.sign_record(crooked, owner)]), owner.ss58_address)


def test_months_chain_and_the_anchor_is_an_unsigned_instruction() -> None:
    world = busy_world()
    november = month_record(world)
    december = month_record(world, month="2026-12", epochs=[], previous=R.record_sha256(november), through_day="2026-12-01")
    R.check_month_chain([november, december])
    loose = month_record(world, month="2026-12", epochs=[], previous=H, through_day="2026-12-01")
    with pytest.raises(R.RecordError, match="does not name the record of 2026-11"):
        R.check_month_chain([november, loose])
    with pytest.raises(R.RecordError, match="does not follow"):
        R.check_month_chain([december, november])
    instruction = R.anchor_instruction(november)
    assert instruction["signed"] is False
    assert instruction["text"] == "ROA-MONTHLY-RECORD/1 " + R.record_sha256(november)


# ---------------------------------------------------------------------------
# network configurations
# ---------------------------------------------------------------------------


def config(**over) -> dict:
    base = {
        "schema": NW.CONFIG_SCHEMA,
        "network": "test",
        "endpoint": None,
        "netuid": 300,
        "validator_hotkey": throwaway_keypair().ss58_address,
        "treasury_uid": 1,
        "burn_uid": 2,
        "oversight_address": throwaway_keypair().ss58_address,
        "expect_epoch_consensus": "Null",
        "expect_max_allowed_uids": 2500,
        "expect_commit_reveal": True,  # an owner ruling: test and finney refuse false at load
        "allow_direct_hotkey": False,
        "params_file": None,
        "judge_schedule": None,
        "data_dir": "./data/test",
    }
    base.update(over)
    return base


def test_network_config_round_trip_and_settings() -> None:
    raw = config()
    parsed = NW.parse_config(raw)
    # v3.1: validation_start is optional in a file; absent = null = burn-all, and the
    # configuration always writes it out explicitly.
    assert parsed.to_dict() == {**raw, "validation_start": None} and parsed.profile.mainnet is False
    assert NW.parse_config(parsed.to_dict()) == parsed
    assert parsed.missing_for_validator() == []
    settings = parsed.settings()
    assert settings.mode is Mode.DRY_RUN and settings.network == "test" and settings.netuid == 300
    assert settings.validator_hotkey_ss58 == raw["validator_hotkey"] and settings.key_path is None
    live = parsed.settings(live=True, key_path="/run/keys/operator.json")
    assert live.mode is Mode.LIVE and live.key_path == "/run/keys/operator.json"


def test_unfilled_config_says_what_is_missing() -> None:
    parsed = NW.parse_config(config(netuid=None, validator_hotkey=None, oversight_address=None))
    assert len(parsed.missing_for_validator()) == 3


@pytest.mark.parametrize(
    "change, message",
    [
        ({"hotkey_seed": "abc"}, "unknown names"),
        ({"schema": "x"}, "schema"),
        ({"network": "moon"}, "network must be one of"),
        ({"network": "finney", "endpoint": "wss://example.invalid:443"}, "must be null for finney"),
        ({"network": "local"}, "needs its endpoint"),
        ({"endpoint": "http://x"}, "ws:// or wss://"),
        ({"netuid": 0}, "between 1 and 65535"),
        ({"netuid": True}, "wrong type"),
        ({"validator_hotkey": "not-an-address"}, "not a valid address"),
        ({"expect_epoch_consensus": "Yuma"}, "Null consensus only"),
        ({"expect_max_allowed_uids": 4096}, "between 1 and 2500"),
        ({"network": "finney", "expect_commit_reveal": False, "allow_direct_hotkey": True}, "Weights proxy only"),  # an owner ruling: mainnet off
        ({"data_dir": " "}, "data_dir is empty"),
        ({"treasury_uid": 70000}, "treasury_uid"),
    ],
)
def test_network_config_is_strict(change: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        NW.parse_config(config(**change))


def test_validator_and_oversight_must_be_different_keys_and_missing_names_are_named() -> None:
    same = throwaway_keypair().ss58_address
    with pytest.raises(ConfigError, match="different keys"):
        NW.parse_config(config(validator_hotkey=same, oversight_address=same))
    raw = config()
    del raw["data_dir"]
    with pytest.raises(ConfigError, match="lacks: data_dir"):
        NW.parse_config(raw)
    with pytest.raises(ConfigError, match="must be an object"):
        NW.parse_config([])


def test_shipped_network_files_load_and_hold_no_secret(tmp_path) -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for network in ("local", "test", "finney"):
        path = NW.default_config_path(network, root)
        parsed = NW.load_config(path)
        assert parsed.network == network
        text = path.read_text().lower()
        for word in ("seed", "mnemonic", "password", "secret", "token", "private"):
            assert word not in text, f"{path.name} mentions {word}"
    assert NW.load_config(NW.default_config_path("finney", root)).allow_direct_hotkey is False
    assert NW.load_config(NW.default_config_path("local", root)).endpoint == NW.LOCAL_ENDPOINT
    with pytest.raises(ConfigError, match="no network configuration"):
        NW.load_config(tmp_path / "none.json")
    (tmp_path / "bad.json").write_text("{not json")
    with pytest.raises(ConfigError, match="is not JSON"):
        NW.load_config(tmp_path / "bad.json")
    with pytest.raises(ConfigError, match="network must be one of"):
        NW.default_config_path("moon")