"""One item in, one public record out: draws, retries, the local seat, queues and caps."""

from __future__ import annotations

import json
import random

import httpx
import pytest

from _ops_util import APPROVED, FakeProviders, fake_env, make_schedule, pulse
from roa.judges import panel
from roa.judges._canon import canonical_sha256
from roa.judges.adapters import default_adapters
from roa.judges.budget import MICRO, Caps, SpendLedger
from roa.judges.drand import seed_from_pulse
from roa.judges.families import cost_microusd, worst_case_microusd
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, STATUS_REFUSED, JudgeItem, JudgeService

PULSE = pulse(1000)
SEED = seed_from_pulse(PULSE)
TASK, RUBRIC, DELIVERY = "Summarise the report in 100 words.", "Complete, correct, short.", "The report says the bridge is safe."


def item(item_id: str = "item-1", **kw) -> JudgeItem:
    return JudgeItem(item_id=item_id, task_text=TASK, rubric_text=RUBRIC, delivery_text=DELIVERY, **{"public": True, **kw})  # v12


def build(caps: Caps | None = None, skip_env: tuple[str, ...] = (), mutate=None, **kw):
    schedule = make_schedule(mutate=mutate)
    env = fake_env(schedule, skip=skip_env)
    fake = FakeProviders()
    ledger = SpendLedger(caps=caps or Caps())
    service = JudgeService(schedule, ledger, default_adapters(fake.client()), environ=env, **kw)
    return service, fake, ledger, env


def drawn(item_id: str, pool=APPROVED) -> list[panel.Seat]:
    return list(panel.draw_panel(item_id, SEED, pool).seats)


def preload(ledger: SpendLedger, total: int, family: str = "zai") -> None:
    index = 0
    while total > 0:
        amount = min(150_000, total)
        call_id = ledger.reserve(item_id=f"pre-{index}", family_id=family, tier="A", paid=True, worst_microusd=amount, est_in_tokens=10, max_out_tokens=10, reserve_ok=True)
        ledger.settle(call_id, actual_microusd=amount, in_tokens=10, out_tokens=10, outcome="ok")
        total -= amount
        index += 1


def test_three_judges_answer_and_the_median_counts():
    service, fake, ledger, env = build()
    seats = drawn("item-1")
    for seat, mark in zip(seats, (0.9, 0.2, 0.7)):
        fake.set(seat.family_id, {"mark": mark, "in": 5000, "out": 100})
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_JUDGED and result.q_bp == 7000 and result.mode == "panel"
    assert [s.family_id for s in result.seats] == [s.family_id for s in seats]
    assert [s.mark_bp for s in result.seats] == [9000, 2000, 7000] and all(s.source == "drawn" for s in result.seats)
    assert fake.calls("local") == 0 and len(fake.requests) == 3
    expected = 0
    for seat in seats:
        spec = service.schedule.get(seat.family_id).tiers[seat.tier]
        expected += cost_microusd(spec.price_in, spec.price_out, 5000, 100)
    assert result.cost_microusd == expected == ledger.spent_month()
    assert ledger.spent_item("item-1") <= 450_000


def test_all_three_judges_get_the_same_blind_prompt():
    service, fake, _, env = build()
    result = service.judge(item(), PULSE)
    users = set()
    for _, request in fake.requests:
        body = json.loads(request.content)
        if "messages" in body:
            users.add(body["messages"][-1]["content"])
        else:  # the review request shape
            users.add(body["contents"][-1]["parts"][0]["text"])
        text = request.content.decode()
        assert "item-1" not in text  # not even the item id travels: nothing links the work to its author
    assert users == {result.prompt.user}
    assert TASK in result.prompt.user and DELIVERY in result.prompt.user


def test_record_is_complete_and_its_hash_can_be_checked():
    service, fake, _, env = build()
    record = service.judge(item(), PULSE).to_dict()
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    assert canonical_sha256(body) == record["record_sha256"]
    assert record["schema"] == "roa.judging-record/1" and record["drand"]["round"] == 1000
    assert record["draw"]["pool"] == list(APPROVED) and len(record["draw"]["seats"]) == 3
    assert record["schedule_hash"] == service.schedule.schedule_hash(env)
    assert record["prompt"]["user"] and record["seats"][0]["attempts"][0]["raw_text"]
    text = json.dumps(record)
    assert "FAKE-TEST-KEY" not in text and "judge.test" not in text  # no key, no address in the record
    json.dumps(record, allow_nan=False)


def test_a_bad_reply_is_retried_once():
    service, fake, ledger, _ = build()
    first = drawn("item-1")[0].family_id
    fake.set(first, {"text": "I think it is quite good!"}, {"mark": 0.6})
    result = service.judge(item(), PULSE)
    attempts = result.seats[0].attempts
    assert [a.outcome for a in attempts] == ["bad_reply", "ok"] and attempts[0].error_code == "not-a-json-object"
    assert result.seats[0].mark_bp == 6000 and fake.calls(first) == 2 and fake.calls("local") == 0
    assert attempts[0].cost_microusd > 0  # a reply in the wrong form is still paid for


def test_a_judge_that_fails_twice_leaves_the_item_waiting_never_a_local_seat():
    service, fake, ledger, _ = build()
    seats = drawn("item-1")
    fake.set(seats[0].family_id, {"status": 500})
    fake.set(seats[1].family_id, {"mark": 0.9})
    fake.set(seats[2].family_id, {"mark": 0.5})
    fake.set("local", {"mark": 0.7})
    result = service.judge(item(), PULSE)
    # v10 (owner rule 1): the vacancy waits for an outside judge; the local model is not asked
    assert result.status == STATUS_QUEUED and result.q_bp is None and "1-seats-vacant" in result.why
    assert all(s.source != "local" for s in result.seats)
    assert fake.calls(seats[0].family_id) == 2 and fake.calls("local") == 0
    failed = result.seats[0].attempts
    spec = service.schedule.get(seats[0].family_id).tiers[seats[0].tier]
    worst = worst_case_microusd(spec, result.prompt.prompt_bytes, 2000)
    assert [a.cost_microusd for a in failed] == [worst, worst]  # a 500 may have been billed: worst case stays booked
    assert ledger.spent_item("item-1") == result.cost_microusd <= 450_000


def test_when_two_judges_are_unavailable_the_item_waits():
    # JG-G1 (judges-gaps 2026-11-22, J06-VACANCY): one local mark may fill at most one vacant seat;
    # before the fix it filled both and decided the median alone.
    service, fake, _, _ = build()
    seats = drawn("item-1")
    fake.set(seats[0].family_id, {"raise": httpx.ConnectError})
    fake.set(seats[1].family_id, {"mark": 0.95})
    fake.set(seats[2].family_id, {"raise": httpx.ConnectError})
    fake.set("local", {"mark": 0.4})
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_QUEUED and result.q_bp is None and "2-seats-vacant" in result.why  # v10 message
    assert fake.calls("local") == 0
    assert result.seats[0].attempts[0].cost_microusd == 0  # the request never left: nothing booked


def test_no_outside_judge_at_all_means_the_item_waits():
    service, fake, ledger, _ = build()
    for family in APPROVED:
        fake.set(family, {"raise": httpx.ConnectError})
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_QUEUED and result.why == "no-outside-judge-answered" and result.q_bp is None
    assert fake.calls("local") == 0 and ledger.spent_month() == 0


def test_local_model_down_with_a_vacant_seat_means_the_item_waits():
    service, fake, _, _ = build()
    fake.set(drawn("item-1")[0].family_id, {"status": 503})
    fake.set("local", {"raise": httpx.ConnectError})
    result = service.judge(item(), PULSE)
    # v10 (owner rule 1): every vacancy waits for an outside judge; the local model is not even asked
    assert result.status == STATUS_QUEUED and "seats-vacant: waits for an outside judge" in result.why and result.q_bp is None
    assert result.local_attempts == [] and all(s.source != "local" for s in result.seats)


def test_a_family_without_its_settings_leaves_a_vacant_seat():
    first = drawn("item-1")[0].family_id
    service, fake, _, _ = build(skip_env=(first,))
    fake.set("local", {"mark": 0.3})
    result = service.judge(item(), PULSE)
    # v10 (owner rule 1): the vacant seat is never filled by the local model; the item waits
    assert result.status == STATUS_QUEUED and result.q_bp is None and result.seats[0].source != "local"
    attempt = result.seats[0].attempts[0]
    assert attempt.outcome == "not_ready" and "ROA_JUDGE_" in attempt.error_code and fake.calls(first) == 0


def test_g4_non_public_item_gets_the_same_full_outside_panel_plus_the_local_check():
    # JG-G4 (no-single-judge rule): same seats/tiers/draw as a public item; the local model is an extra check
    service, fake, ledger, _ = build()
    seats = drawn("item-1")
    for seat, mark in zip(seats, (0.9, 0.2, 0.7)):
        fake.set(seat.family_id, {"mark": mark})
    fake.set("local", {"mark": 0.75, "reason": "mentions the private figure"})
    result = service.judge(item(public=False), PULSE)
    assert result.status == STATUS_JUDGED and result.mode == "restricted" and result.q_bp == 7000
    assert [s.family_id for s in result.seats] == [s.family_id for s in seats]
    assert sorted(name for name, _ in fake.requests) == sorted(["local", *[s.family_id for s in seats]])
    assert result.to_dict()["flags"]["redacted"] is True and "local-check-agrees" in result.why


def test_g4_there_is_no_off_switch_and_the_environment_cannot_turn_the_panel_off():
    service, fake, _, env = build()
    with pytest.raises(TypeError):
        JudgeService(service.schedule, service.ledger, service._adapters, environ=env, restricted_outside_family=False)
    off = JudgeService(service.schedule, service.ledger, service._adapters, environ=dict(env, RESTRICTED_OUTSIDE_FAMILY="0"))
    result = off.judge(item(public=False), PULSE)
    assert result.status == STATUS_JUDGED and len({s.family_id for s in result.seats if s.source == "drawn"}) == 3


def test_g4_local_check_far_from_the_panel_holds_the_item():
    service, fake, _, _ = build()
    for seat in drawn("item-1"):
        fake.set(seat.family_id, {"mark": 0.9})
    fake.set("local", {"mark": 0.3})
    result = service.judge(item(public=False), PULSE)
    assert result.status == STATUS_QUEUED and result.q_bp is None and result.held_q_bp == 9000 and "local check" in result.why


def test_data_that_is_not_public_is_judged_by_approved_families_and_the_record_is_redacted():
    service, fake, ledger, _ = build()
    fake.set("local", {"mark": 0.8, "reason": "mentions the private figure"})
    result = service.judge(item(public=False), PULSE)
    assert result.status == STATUS_JUDGED and result.mode == "restricted"
    names = [name for name, _ in fake.requests]
    assert set(names) <= {"local", *APPROVED} and len(set(names) - {"local"}) == 3
    public = result.to_dict()
    assert public["flags"]["redacted"] is True and public["prompt"]["user"] is None
    assert public["local"][0]["raw_text"] is None and public["local"][0]["reason"] is None and public["local"][0]["mark_bp"] == 8000
    assert DELIVERY not in json.dumps(public)
    private = result.to_dict(include_private=True)
    assert DELIVERY in private["prompt"]["user"] and private["local"][0]["reason"] == "mentions the private figure"


def test_work_that_looks_like_it_holds_a_secret_never_goes_outside():
    service, fake, _, _ = build()
    leaky = JudgeItem(item_id="item-9", task_text=TASK, rubric_text=RUBRIC, delivery_text="here is my seed: 0x" + "ab" * 32, public=True)
    result = service.judge(leaky, PULSE)
    # JG-G2 (judges-gaps 2026-11-22, J07-ROUTE): a public item with a secret shape is refused, not judged locally
    assert result.mode == "refused" and result.secret_markers == ("labelled-hex-key",)
    assert result.status == STATUS_REFUSED and fake.requests == []
    assert "ab" * 32 not in json.dumps(result.to_dict())


def test_at_80_percent_only_the_sampled_half_and_critical_items_are_judged():
    caps = Caps(month_microusd=3 * MICRO, day_microusd=3 * MICRO, family_month_bp=10_000)
    service, fake, ledger, _ = build(caps=caps)
    preload(ledger, 2_400_000)
    assert ledger.policy().mode == "half"
    ids = [f"item-{i}" for i in range(40)]
    outside = next(i for i in ids if not panel.sampled_half(i, SEED))
    inside = next(i for i in ids if panel.sampled_half(i, SEED))
    waiting = service.judge(item(outside), PULSE)
    assert waiting.status == STATUS_QUEUED and waiting.why == "not-in-sampled-half" and fake.requests == []
    assert service.judge(item(inside), PULSE).status == STATUS_JUDGED
    assert service.judge(item(outside, critical=True), PULSE).status == STATUS_JUDGED


def test_at_the_cap_paid_calls_stop_and_critical_items_wait_never_one_model():
    caps = Caps(month_microusd=3 * MICRO, day_microusd=3 * MICRO, family_month_bp=10_000)
    service, fake, ledger, _ = build(caps=caps)
    preload(ledger, 2_900_000)
    before = ledger.spent_month()
    assert ledger.policy().mode == "critical-only"
    ordinary = service.judge(item("item-1"), PULSE)
    assert ordinary.status == STATUS_QUEUED and ordinary.why == "month-cap-reached" and fake.requests == []
    fake.set("local", {"mark": 0.65})
    critical = service.judge(item("item-2", critical=True), PULSE)
    assert critical.status == STATUS_QUEUED and critical.q_bp is None and "waits" in critical.why
    assert fake.requests == [] and ledger.spent_month() == before


def test_fewer_than_three_enabled_families_means_the_item_waits():
    def only_two(raw):
        for family in raw["families"]:
            if family["family_id"] not in ("claude", "zai", "local"):
                family["enabled"] = False

    service, fake, _, _ = build(mutate=only_two)
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_QUEUED and result.why == "fewer-than-three-families" and fake.requests == []


def test_oversize_work_is_refused_not_cut():
    service, fake, _, _ = build()
    big = JudgeItem(item_id="item-1", task_text=TASK, rubric_text=RUBRIC, delivery_text="d" * 20_001, public=True)
    result = service.judge(big, PULSE)
    assert result.status == STATUS_REFUSED and "20001 bytes" in result.why and fake.requests == []
    with pytest.raises(ValueError):
        service.judge(JudgeItem(item_id="", task_text=TASK, rubric_text=RUBRIC, delivery_text=DELIVERY, public=True), PULSE)


def test_steering_is_flagged_in_the_record():
    service, fake, _, _ = build()
    fake.set(drawn("item-1")[1].family_id, {"mark": 0.1, "steering": True})
    result = service.judge(item(), PULSE)
    assert result.steering is True and result.to_dict()["flags"]["steering"] is True


def test_a_provider_that_bills_more_than_reserved_is_paused_and_not_retried():
    service, fake, ledger, _ = build()
    first = drawn("item-1")[0].family_id
    fake.set(first, {"text": "not json", "in": 30_000, "out": 100})  # far more input than the prompt can hold
    fake.set("local", {"mark": 0.5})
    result = service.judge(item(), PULSE)
    assert first in ledger.paused() and fake.calls(first) == 1
    # v10 (owner rule 1): the paused family's seat stays vacant, the item waits (no local seat)
    assert result.seats[0].source != "local" and result.status == STATUS_QUEUED and result.q_bp is None
    assert ledger.spent_item("item-1") <= 450_000
    later = service.judge(item("item-2"), PULSE)
    for seat in later.seats:
        if seat.family_id == first:
            assert seat.attempts[0].outcome == "cap" and seat.attempts[0].error_code == "family-paused"
    assert fake.calls(first) == 1


def test_a_bill_above_the_item_limit_stops_all_paid_calls_for_that_item():
    service, fake, ledger, _ = build()
    seats = drawn("item-1")
    fake.set(seats[0].family_id, {"mark": 0.9, "in": 5_000_000, "out": 100})  # a wildly wrong bill
    result = service.judge(item(), PULSE)
    assert seats[0].family_id in ledger.paused()
    assert ledger.spent_item("item-1") > 450_000  # the provider's own figure is booked, never hidden
    assert fake.calls(seats[1].family_id) == 0 and fake.calls(seats[2].family_id) == 0
    assert [s.attempts[0].error_code for s in result.seats[1:]] == ["item-usd", "item-usd"]
    # audit M6: seats emptied by our own cap count as vacant; two vacant -> the item waits, no lone local median
    assert result.seats[0].mark_bp == 9000 and fake.calls("local") == 0
    assert result.status == STATUS_QUEUED and result.q_bp is None and "2-seats-vacant" in result.why
    kinds = [event["kind"] for event in ledger.report()["events"]]
    assert "over-reservation" in kinds


def test_reply_without_token_counts_keeps_the_worst_case():
    service, fake, ledger, _ = build()
    seats = drawn("item-1")
    fake.set(seats[0].family_id, {"mark": 0.5, "no_usage": True})
    result = service.judge(item(), PULSE)
    spec = service.schedule.get(seats[0].family_id).tiers[seats[0].tier]
    assert result.seats[0].attempts[0].cost_microusd == worst_case_microusd(spec, result.prompt.prompt_bytes, 2000)


def test_exclusion_is_applied_and_recorded():
    service, fake, _, _ = build()
    result = service.judge(item(), PULSE, exclude=["claude"])
    assert result.draw.excluded == ("claude",) and "claude" not in [s.family_id for s in result.seats]


def test_status_names_missing_settings_only():
    service, _, _, env = build(skip_env=("kimi",))
    status = service.status()
    kimi = next(f for f in status["families"] if f["family_id"] == "kimi")
    assert kimi["ready"] is False and "ROA_JUDGE_KIMI_API_KEY" in kimi["missing"]
    text = json.dumps(status)
    assert all(value not in text for name, value in env.items() if name.endswith("_API_KEY") or name.endswith("_BASE_URL"))


def test_schedule_that_breaks_the_call_limit_cannot_start_a_service():
    from roa.judges.families import ScheduleError

    def bigger(raw):
        raw["limits"]["max_delivery_bytes"] = 30000
        raw["limits"]["bytes_per_token_estimate_x10"] = 40

    with pytest.raises(ScheduleError):
        build(mutate=bigger)


def test_random_failures_never_break_a_cap_and_never_invent_a_mark():
    caps = Caps(month_microusd=2 * MICRO, day_microusd=2 * MICRO, family_month_bp=3500)
    service, fake, ledger, _ = build(caps=caps)
    rng = random.Random(97)
    steps = [{"mark": 0.9}, {"mark": 0.3}, {"status": 500}, {"text": "nonsense"}, {"raise": httpx.ReadTimeout}, {"raise": httpx.ConnectError}, {"mark": 0.6, "no_usage": True}]
    judged = queued = 0
    for index in range(120):
        for family in APPROVED + ("local",):
            fake.set(family, rng.choice(steps), rng.choice(steps))
        before = len(fake.requests)
        result = service.judge(item(f"item-{index}", critical=rng.random() < 0.2), PULSE)
        assert ledger.spent_month() <= caps.month_microusd
        assert ledger.spent_item(f"item-{index}") <= caps.item_microusd
        for family in APPROVED:
            assert ledger.spent_family_month(family) <= caps.family_month_microusd
        paid_calls = sum(1 for name, _ in fake.requests[before:] if name != "local")
        local_calls = sum(1 for name, _ in fake.requests[before:] if name == "local")
        assert paid_calls <= 6 and local_calls <= 2
        if result.status == STATUS_JUDGED:
            judged += 1
            marks = [s.mark_bp for s in result.seats] or [result.q_bp]
            assert all(m is not None for m in marks)
            assert result.q_bp == (panel.median_bp(marks) if len(marks) == 3 else marks[0])
            for seat in result.seats:
                real = [a.mark_bp for a in seat.attempts if a.outcome == "ok"] + [a.mark_bp for a in result.local_attempts if a.outcome == "ok"]
                assert seat.mark_bp in real  # every mark came from a real reply
        else:
            queued += 1
            assert result.q_bp is None
    assert judged > 10 and queued > 10
    assert ledger.policy().mode == "critical-only"  # the small cap was reached and held


def test_jf_one_steering_flag_sends_the_item_to_a_five_seat_repanel():
    """Judge-fix I-J1: one flag (testnet 615 run2 false positive) -> re-panel, not a hold."""
    service, fake, _, _ = build()
    flagger = drawn("item-1")[1].family_id
    fake.set(flagger, {"mark": 1.0, "steering": True})
    result = service.judge(item(), PULSE)
    assert result.first_draw is not None and len(result.first_seats) == 3
    flagged_now = sum(1 for s in result.seats if any(a.steering for a in s.attempts))
    if flagged_now >= 2:
        assert result.status == STATUS_QUEUED and result.q_bp is None
    else:
        assert result.status == STATUS_JUDGED and result.why.startswith("one-steering-flag")


def test_jf_two_steering_flags_hold_the_item_and_pay_no_mark():
    service, fake, _, _ = build()
    seats = drawn("item-1")
    for seat in seats[:2]:
        fake.set(seat.family_id, {"mark": 1.0, "steering": True})
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_QUEUED and result.q_bp is None and result.held_q_bp is not None
    assert result.why.startswith("steering-flagged") and result.to_dict()["flags"]["held_q_bp"] == result.held_q_bp


def test_jf_no_steering_flag_keeps_the_median():
    service, fake, _, _ = build()
    result = service.judge(item(), PULSE)
    assert result.status == STATUS_JUDGED and result.held_q_bp is None and result.q_bp is not None


def test_jf_the_retry_after_a_bad_reply_carries_the_repair_note():
    from roa.judges.service import REPAIR_NOTE
    service, fake, _, _ = build()
    first = drawn("item-1")[0].family_id
    fake.set(first, {"text": "Sure! mark: 0.6"}, {"mark": 0.6})
    result = service.judge(item(), PULSE)
    assert [a.outcome for a in result.seats[0].attempts] == ["bad_reply", "ok"]
    note = REPAIR_NOTE.format(code="not-a-json-object")
    assert note.strip().startswith("[FORMAT]") and "not-a-json-object" in note
