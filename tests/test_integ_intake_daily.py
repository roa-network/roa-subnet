"""The validator's intake and the rebuild of a day from its evidence file.

Every key here is a throwaway key made in memory; nothing
touches a network or a chain.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.governance.anchor import ANCHOR_KINDS, KIND_DAY_EVIDENCE, AnchorLog, anchor_commitment
from roa.miner.agent import MinerAgent
from roa.miner.config import MinerConfig
from roa.miner.errors import BoardError
from roa.miner.records import DOMAIN_LIVENESS, DOMAIN_WORK, RecordError, build_liveness, seal
from roa.miner.store import MinerStore
from roa.miner.worker import REF_DIGEST_KIND, DigestWorker
from roa.validator import daily
from roa.validator.intake import DirectBoard, Intake, IntakeError, NotACitizen, work_value
from roa.validator.scoring import ScoringParams

NETUID = 2
NOW = datetime(2026, 11, 12, 12, 0, 0, tzinfo=timezone.utc)
DEADLINE = "2026-11-12T23:59:59Z"
CHALLENGE = "ab" * 16


class World:
    """A board key, some citizens, and one intake."""

    def __init__(self, citizens: int = 4) -> None:
        self.board_key = throwaway_keypair()
        self.keys = [throwaway_keypair() for _ in range(citizens)]
        self.types = {key.ss58_address: signer_key_type(key) for key in self.keys}
        self.moment = NOW
        self.intake = Intake(netuid=NETUID, signer=self.board_key, key_type_of=self.types.get, clock=self.clock)

    def clock(self) -> datetime:
        return self.moment

    def agent(self, index: int, max_open: int = 5) -> MinerAgent:
        key = self.keys[index]
        config = MinerConfig(
            netuid=NETUID,
            validator_url="http://127.0.0.1:1",
            validator_hotkey=self.intake.hotkey,
            validator_key_type=self.intake.key_type,
            max_open_tasks=max_open,
        )
        board = DirectBoard(self.intake, key.ss58_address)
        return MinerAgent(config, key, MinerStore(":memory:"), DigestWorker(), board, clock=self.clock)

    def post(self, task_id: str, cents: int = 500, text: str = "count the words of this line"):
        return self.intake.post_task(
            task_id=task_id,
            kind=REF_DIGEST_KIND,
            title="Digest of a text",
            task_text=text,
            rubric_text="The delivery is the digest report of the task text.",
            posted_value_cents=cents,
            deadline_utc=DEADLINE,
        )

    def rows(self, **changes):
        rows = []
        for index, key in enumerate(self.keys):
            row = daily.citizen_row(
                hotkey=key.ss58_address,
                uid=index + 1,
                citizen_number=index + 1,
                key_type=self.types[key.ss58_address],
                oath_block=1000 + index,
            )
            row.update(changes.get(key.ss58_address, {}))
            rows.append(row)
        return rows

    def liveness(self, skip=()):
        answers = []
        for index, key in enumerate(self.keys):
            if index in skip:
                continue
            answer = build_liveness(CHALLENGE, hotkey=key.ss58_address, netuid=NETUID, time_utc="2026-11-12T12:00:00Z")
            answers.append(seal(answer, DOMAIN_LIVENESS, key).to_dict())
        return {"challenge": CHALLENGE, "answers": answers}

    def evidence(self, **overrides):
        records = self.intake.day_records()
        fields = dict(
            netuid=NETUID,
            day="2026-11-12",
            day_number=1,
            founding_period=True,
            owner_uid=0,
            version_key=0,
            params=ScoringParams(),
            board_hotkey=self.intake.hotkey,
            board_key_type=self.intake.key_type,
            citizens=self.rows(),
            tasks=records["tasks"],
            work=records["work"],
            liveness=self.liveness(),
        )
        fields.update(overrides)
        return daily.build_evidence(**fields)


def test_a_citizen_takes_a_task_does_it_and_gets_a_signed_receipt():
    world = World()
    world.post("T-1", cents=500)
    world.post("T-2", cents=250)
    agent = world.agent(0)
    summary = agent.step(send=True)
    assert summary["failed"] == []
    citizen = world.keys[0].ss58_address
    assert sorted(task for task, who in world.intake.work if who == citizen) == ["T-1", "T-2"]
    assert world.intake.value_by_citizen() == {citizen: 750}
    assert all(entry.checked is True for entry in world.intake.work.values())
    assert world.intake.refused == []


def test_without_send_the_miner_claims_nothing():
    world = World()
    world.post("T-1")
    world.agent(0).step(send=False)
    assert world.intake.tasks["T-1"].claimed_by is None
    assert world.intake.work == {}


def test_a_task_goes_to_one_citizen_only():
    world = World()
    for number in range(3):
        world.post(f"T-{number}")
    first, second = world.agent(0, max_open=2), world.agent(1, max_open=5)
    first.step(send=True)
    second.step(send=True)
    holders = [entry.claimed_by for entry in world.intake.tasks.values()]
    assert holders.count(world.keys[0].ss58_address) == 2
    assert holders.count(world.keys[1].ss58_address) == 1
    assert world.intake.claim(world.keys[1].ss58_address, "T-0") == (False, "taken by another citizen")
    assert world.intake.claim(world.keys[0].ss58_address, "T-0") == (True, "")
    assert world.intake.claim(world.keys[0].ss58_address, "T-none") == (False, "no such task")


def test_only_a_citizen_may_use_the_board():
    world = World()
    world.post("T-1")
    stranger = throwaway_keypair()
    with pytest.raises(NotACitizen):
        world.intake.open_tasks(stranger.ss58_address)
    with pytest.raises(NotACitizen):
        world.intake.claim(stranger.ss58_address, "T-1")
    with pytest.raises(BoardError):
        DirectBoard(world.intake, stranger.ss58_address).open_tasks()


def _record_for(world: World, index: int, task_id: str, text: str | None = None):
    agent = world.agent(index)
    entry = world.intake.tasks[task_id]
    delivery = DigestWorker().run(entry.task).text if text is None else text
    record = agent.build_record(entry.task, entry.envelope.payload_sha256, delivery, "application/json")
    return seal(record, DOMAIN_WORK, world.keys[index])


def test_work_on_a_task_claimed_by_another_citizen_is_refused():
    world = World()
    world.post("T-1")
    owner, other = world.keys[0].ss58_address, world.keys[1].ss58_address
    assert world.intake.claim(owner, "T-1") == (True, "")
    receipt = world.intake.submit(other, _record_for(world, 1, "T-1").to_dict()).record()
    assert receipt["status"] == "refused" and "not claimed by this citizen" in receipt["reason"]
    assert world.intake.work == {} and len(world.intake.refused) == 1


def test_a_record_must_be_sent_by_the_hotkey_that_signed_it():
    world = World()
    world.post("T-1")
    world.intake.claim(world.keys[0].ss58_address, "T-1")
    with pytest.raises(IntakeError):
        world.intake.submit(world.keys[1].ss58_address, _record_for(world, 0, "T-1").to_dict())


def test_a_delivery_that_fails_the_program_check_is_received_and_counts_zero():
    world = World()
    world.post("T-1", cents=900)
    citizen = world.keys[0].ss58_address
    world.intake.claim(citizen, "T-1")
    receipt = world.intake.submit(citizen, _record_for(world, 0, "T-1", text='{"wrong": true}').to_dict()).record()
    assert receipt["status"] == "received" and "failed the program check" in receipt["reason"]
    entry = world.intake.work[("T-1", citizen)]
    assert entry.checked is False and entry.verified_cents == 0


def test_the_same_record_again_gets_the_same_receipt_and_a_second_one_is_refused():
    world = World()
    world.post("T-1")
    citizen = world.keys[0].ss58_address
    world.intake.claim(citizen, "T-1")
    work = _record_for(world, 0, "T-1")
    first = world.intake.submit(citizen, work.to_dict())
    again = world.intake.submit(citizen, work.to_dict())
    assert first.to_dict() == again.to_dict()
    other = _record_for(world, 0, "T-1")  # a new nonce: a different record
    assert other.payload_sha256 != work.payload_sha256
    assert world.intake.submit(citizen, other.to_dict()).record()["status"] == "refused"
    assert len(world.intake.work) == 1


def test_work_after_the_deadline_is_refused():
    world = World()
    world.post("T-1")
    citizen = world.keys[0].ss58_address
    world.intake.claim(citizen, "T-1")
    work = _record_for(world, 0, "T-1")
    world.moment = NOW + timedelta(days=1)
    assert world.intake.submit(citizen, work.to_dict()).record()["reason"] == "the deadline has passed"
    assert world.intake.open_tasks(citizen) == []
    assert world.intake.claim(citizen, "T-1") == (False, "the deadline has passed")


def test_a_tier_a_task_needs_a_program_check_and_ids_are_unique():
    world = World()
    with pytest.raises(IntakeError):
        world.intake.post_task(
            task_id="T-x", kind="other.kind/1", title="x", task_text="x", rubric_text="x",
            posted_value_cents=1, deadline_utc=DEADLINE,
        )
    world.post("T-1")
    with pytest.raises(IntakeError):
        world.post("T-1")
    with pytest.raises(IntakeError):
        world.post("T-2", cents=-1)


def test_a_forged_record_is_not_taken():
    world = World()
    world.post("T-1")
    citizen = world.keys[0].ss58_address
    world.intake.claim(citizen, "T-1")
    data = _record_for(world, 0, "T-1").to_dict()
    data["payload"] = data["payload"].replace('"share_bp":10000', '"share_bp":9999')
    with pytest.raises(RecordError):
        world.intake.submit(citizen, data)


def test_work_value_is_posted_value_times_share():
    world = World()
    world.post("T-1", cents=999)
    entry = world.intake.tasks["T-1"]
    record = _record_for(world, 0, "T-1").record()
    assert work_value(entry.task, record) == (True, 999, "")
    half = dict(record, share_bp=5000)
    assert work_value(entry.task, half)[1] == 499
    tier_b = dict(entry.task, tier="B")
    assert work_value(tier_b, record)[:2] == (None, 0)
    assert work_value(entry.task, record, checkers={})[:2] == (None, 0)


# -- the evidence file -----------------------------------------------------------


def _day(world: World):
    for number in range(6):
        world.post(f"T-{number}", cents=100 * (number + 1))
    world.agent(0, max_open=3).step(send=True)
    world.agent(1, max_open=2).step(send=True)
    world.agent(2, max_open=1).step(send=True)
    return world.evidence()


def test_a_day_is_rebuilt_from_its_evidence_file_alone():
    world = World()
    evidence = _day(world)
    rebuilt = daily.rebuild(json.loads(daily.evidence_bytes(evidence)))
    assert rebuilt.notes == ()
    assert {k: v for k, v in rebuilt.day_value_cents.items() if v} == world.intake.value_by_citizen()
    assert all(rebuilt.duty_met.values()) and rebuilt.duty_due is True
    first = max(rebuilt.day_value_cents, key=rebuilt.day_value_cents.get)
    assert rebuilt.result.ranking[0].hotkey == first
    assert max(rebuilt.result.vector.units) == 65535
    assert daily.rebuild(evidence).result.vector.sha256 == rebuilt.result.vector.sha256
    rows = rebuilt.score_rows()
    assert [row["hotkey"] for row in rows] == [row.hotkey for row in rebuilt.result.ranking]
    assert set(rows[0]) == {"hotkey", "v", "c", "d", "s", "factor", "q", "rest_day"}


def test_the_evidence_hash_is_the_hash_of_the_published_bytes_and_changes_with_any_byte():
    world = World()
    evidence = _day(world)
    digest = daily.evidence_sha256(evidence)
    assert daily.evidence_sha256(json.loads(daily.evidence_bytes(evidence))) == digest
    changed = copy.deepcopy(evidence)
    changed["citizens"][0]["commons_points"] = 1
    assert daily.evidence_sha256(changed) != digest


def test_a_changed_record_in_the_evidence_counts_zero_and_is_named():
    world = World()
    evidence = _day(world)
    honest = daily.rebuild(evidence)
    tampered = copy.deepcopy(evidence)
    tampered["work"][0]["envelope"]["payload"] = tampered["work"][0]["envelope"]["payload"].replace(
        '"share_bp":10000', '"share_bp":9999'
    )
    rebuilt = daily.rebuild(tampered)
    assert len(rebuilt.notes) == 1 and "work record 1 is not counted" in rebuilt.notes[0]
    assert sum(rebuilt.day_value_cents.values()) < sum(honest.day_value_cents.values())


def test_a_record_cannot_be_counted_twice_and_a_stranger_cannot_be_slipped_in():
    world = World()
    evidence = _day(world)
    doubled = copy.deepcopy(evidence)
    doubled["work"].append(copy.deepcopy(doubled["work"][0]))
    rebuilt = daily.rebuild(doubled)
    assert sum(rebuilt.day_value_cents.values()) == sum(daily.rebuild(evidence).day_value_cents.values())
    assert any("already counted" in note for note in rebuilt.notes)

    stranger = throwaway_keypair()
    answer = build_liveness(CHALLENGE, hotkey=stranger.ss58_address, netuid=NETUID, time_utc="2026-11-12T12:00:00Z")
    extra = copy.deepcopy(evidence)
    extra["liveness"]["answers"].append(seal(answer, DOMAIN_LIVENESS, stranger).to_dict())
    assert any("not a citizen" in note for note in daily.rebuild(extra).notes)


def test_a_citizen_that_misses_the_liveness_duty_gets_no_seat():
    world = World()
    for number in range(4):
        world.post(f"T-{number}", cents=1000)
    world.agent(0, max_open=4).step(send=True)
    evidence = world.evidence(liveness=world.liveness(skip=(0,)))
    rebuilt = daily.rebuild(evidence)
    missing = world.keys[0].ss58_address
    assert rebuilt.duty_met[missing] is False
    assert missing not in rebuilt.result.seat_holders
    row = next(item for item in rebuilt.result.ranking if item.hotkey == missing)
    assert row.eligible is False
    assert rebuilt.scores[missing].d == 0


def test_what_a_citizen_carries_in_is_added_to_the_day():
    world = World()
    world.post("T-1", cents=100)
    world.agent(0).step(send=True)
    carried = {world.keys[1].ss58_address: {"carried_value_cents": 5000, "carried_duties_due": 3, "carried_duties_met": 1, "previous_q": "0.250000000"}}
    rebuilt = daily.rebuild(world.evidence(citizens=world.rows(**carried)))
    values = {item.hotkey: item for item in rebuilt.inputs}
    second = values[world.keys[1].ss58_address]
    assert second.value_usd_cents == 5000 and (second.duties_due, second.duties_met) == (4, 2)
    assert second.previous_q == Fraction(1, 4)
    assert rebuilt.result.ranking[0].hotkey == world.keys[1].ss58_address


def test_the_evidence_form_is_strict():
    world = World()
    evidence = _day(world)
    for change in (
        {"schema": "roa.evidence/2"},
        {"extra": 1},
        {"owner_uid": 1},  # a citizen's UID
        {"params_sha256": "0" * 64},
        {"day": "today"},
        {"previous_evidence_sha256": "abc"},
    ):
        broken = copy.deepcopy(evidence)
        broken.update(change)
        with pytest.raises(daily.EvidenceError):
            daily.rebuild(broken)
    with_float = copy.deepcopy(evidence)
    with_float["citizens"][0]["commons_points"] = 1.5
    with pytest.raises(daily.EvidenceError):
        daily.rebuild(with_float)
    twice = copy.deepcopy(evidence)
    twice["citizens"].append(copy.deepcopy(twice["citizens"][0]))
    with pytest.raises(daily.EvidenceError):
        daily.rebuild(twice)


def test_a_rest_day_is_refused_while_a_penalty_or_a_suspension_runs():
    """FC-4: resting must not switch a sanction off."""
    world = World()
    first = world.keys[0].ss58_address
    for change in ({"rest_day": True, "penalty": "penalty"}, {"rest_day": True, "penalty": "suspended"}, {"rest_day": True, "suspended": True}):
        with pytest.raises(daily.EvidenceError, match="no rest day"):
            world.evidence(citizens=world.rows(**{first: change}))
    rested = daily.rebuild(world.evidence(citizens=world.rows(**{first: {"rest_day": True}})))
    assert first not in {row.hotkey for row in rested.result.seat_holders}  # a plain rest day: no seat


GROUP_A, GROUP_B = "a" * 64, "b" * 64


def test_after_the_founding_period_every_row_carries_its_operator_group():
    """FC-8: without the groups the Keeper's own validator could not rebuild the vector."""
    world = World(citizens=6)
    with pytest.raises(daily.EvidenceError, match="operator group"):
        world.evidence(founding_period=False, day_number=200)


def test_the_operator_limit_is_applied_in_a_rebuild_after_the_founding_period():
    world = World(citizens=6)
    groups = {key.ss58_address: {"operator_group": GROUP_A if index < 5 else GROUP_B} for index, key in enumerate(world.keys)}
    evidence = world.evidence(founding_period=False, day_number=200, citizens=world.rows(**groups))
    rebuilt = daily.rebuild(json.loads(daily.evidence_bytes(evidence)))
    assert rebuilt.notes == ()
    in_group_a = [row for row in rebuilt.result.seat_holders if groups[row.hotkey]["operator_group"] == GROUP_A]
    assert len(in_group_a) == 4  # the limit of 4 seats per operator
    distinct = {key.ss58_address: {"operator_group": format(index + 1, "064x")} for index, key in enumerate(world.keys)}
    alone = daily.rebuild(world.evidence(founding_period=False, day_number=200, citizens=world.rows(**distinct)))
    assert len(alone.result.seat_holders) == 6
    assert daily.rebuild(evidence).result.vector.sha256 == rebuilt.result.vector.sha256  # bit for bit
    broken = copy.deepcopy(evidence)
    broken["citizens"][0]["operator_group"] = "the operator's name"
    with pytest.raises(daily.EvidenceError, match="operator_group"):
        daily.rebuild(broken)
    during = world.evidence(citizens=world.rows(**groups))  # founding period: groups may be given, no limit
    assert len(daily.rebuild(during).result.seat_holders) == 6


def test_the_day_anchor_carries_the_file_hash_and_the_root_of_the_work_records():
    world = World()
    evidence = _day(world)
    payload = daily.day_evidence_anchor(evidence)
    assert KIND_DAY_EVIDENCE in ANCHOR_KINDS and payload.kind == KIND_DAY_EVIDENCE
    assert payload.week_of == "2026-11-12" and payload.netuid == NETUID
    assert payload.document_sha256 == daily.evidence_sha256(evidence)
    assert payload.leaves == len(evidence["work"]) == 6
    clerk = throwaway_keypair().ss58_address
    log = AnchorLog(netuid=NETUID, anchor_address=clerk)
    _info, head, _link = anchor_commitment(log.head(), payload)
    log.append(payload, head, 1234)
    assert log.verify() is True and log.contains(payload)


def test_windows_carry_twenty_nine_and_thirteen_earlier_days():
    hotkey = "citizen"
    history = [{"value": {hotkey: 10}, "duty_due": True, "duty_met": {hotkey: day % 2 == 0}} for day in range(40)]
    assert daily.carried_into(0, history, hotkey) == {"carried_value_cents": 0, "carried_duties_due": 0, "carried_duties_met": 0}
    assert daily.carried_into(1, history, hotkey) == {"carried_value_cents": 10, "carried_duties_due": 1, "carried_duties_met": 1}
    late = daily.carried_into(40, history, hotkey)
    assert late["carried_value_cents"] == 29 * 10
    assert late["carried_duties_due"] == 13
    assert late["carried_duties_met"] == sum(1 for day in range(27, 40) if day % 2 == 0)
    assert daily.carried_into(5, history, "newcomer") == {"carried_value_cents": 0, "carried_duties_due": 0, "carried_duties_met": 0}
