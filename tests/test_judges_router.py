"""The judge router: single judge with a local check, panel for the rest, one cap per family."""

from __future__ import annotations

import pytest

from _ops_util import APPROVED, FakeProviders, fake_env, make_schedule, pulse
from roa.judges import panel, router
from roa.judges.adapters import default_adapters
from roa.judges.budget import MICRO, Caps, SpendLedger
from roa.judges.drand import seed_from_pulse
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, JudgeItem, JudgeService

PULSE = pulse(1000)
SEED = seed_from_pulse(PULSE)
USD = MICRO


def item(item_id: str = "item-1", **kw) -> JudgeItem:
    return JudgeItem(item_id=item_id, task_text="Summarise the report.", rubric_text="Complete and short.", delivery_text="The bridge is safe.", **{"public": True, **kw})  # v12: public required


def build(caps: router.FamilyCaps | None = None, skip_env: tuple[str, ...] = (), ledger_caps: Caps | None = None):
    schedule = make_schedule()
    env = fake_env(schedule, skip=skip_env)
    fake = FakeProviders()
    ledger = SpendLedger(caps=ledger_caps or Caps())
    service = JudgeService(schedule, ledger, default_adapters(fake.client()), environ=env)
    routed = router.JudgeRouter(service, caps or router.load_caps(), single_max_usd_micro=20 * USD)
    return routed, fake, ledger


def single_seat(item_id: str, pool=APPROVED) -> panel.Seat:
    return panel.draw_panel(item_id, SEED, list(pool), seats=1).seats[0]


def spend(ledger: SpendLedger, family: str, total: int) -> None:
    index = 0
    while total > 0:
        amount = min(150_000, total)
        call_id = ledger.reserve(item_id=f"pre-{family}-{index}", family_id=family, tier="A", paid=True, worst_microusd=amount, est_in_tokens=10, max_out_tokens=10, reserve_ok=True)
        ledger.settle(call_id, actual_microusd=amount, in_tokens=10, out_tokens=10, outcome="ok")
        total -= amount
        index += 1


# ---------------------------------------------------------------------------
# caps
# ---------------------------------------------------------------------------


def test_shipped_caps_cover_every_outside_family_and_add_up_to_the_ceiling() -> None:
    caps = router.load_caps()
    assert set(caps.month_microusd) == set(APPROVED)
    assert caps.total() + caps.reserve_microusd == 300 * USD  # CANONICAL-V3 row 10: month 1 = USD 300
    assert caps.reserve_microusd == 10 * USD
    assert {f: caps.cap(f) // USD for f in caps.month_microusd} == {
        "claude": 80, "openai": 45, "gemini": 45, "zai": 40, "deepseek": 15, "minimax": 10, "kimi": 25, "qwen": 30}
    assert all(caps.cap(f) <= 90 * USD for f in caps.month_microusd)
    assert caps.cap("local") == 0 and caps.cap("nobody") == 0
    assert caps.missing_for(make_schedule()) == []
    assert router.parse_caps(caps.to_dict()).month_microusd == caps.month_microusd


@pytest.mark.parametrize(
    "raw, message",
    [
        ([], "must be an object"),
        ({"schema": "x", "month_usd": {}}, "schema"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {}, "api_key": "x"}, "unknown names"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": []}, "must map a family"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"grok": 5}}, "unknown outside family"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"local": 5}}, "unknown outside family"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"claude": -1}}, "whole US dollars"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"claude": 90, "openai": 90, "gemini": 90, "zai": 40}}, "hard ceiling"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"claude": 91}}, "above USD 90"),
        ({"schema": router.CAPS_SCHEMA, "month_usd": {"claude": 80}, "reserve_usd": 221}, "hard ceiling"),
    ],
)
def test_caps_file_is_strict(raw, message: str) -> None:
    with pytest.raises(router.CapsError, match=message):
        router.parse_caps(raw)


def test_caps_file_errors(tmp_path) -> None:
    with pytest.raises(router.CapsError, match="no caps file"):
        router.load_caps(tmp_path / "none.json")
    (tmp_path / "bad.json").write_text("{")
    with pytest.raises(router.CapsError, match="is not JSON"):
        router.load_caps(tmp_path / "bad.json")
    partial = router.parse_caps({"schema": router.CAPS_SCHEMA, "month_usd": {"claude": 10}})
    assert "openai" in partial.missing_for(make_schedule())


# ---------------------------------------------------------------------------
# which route
# ---------------------------------------------------------------------------


def test_route_rules() -> None:
    def route(value: int, purpose: str) -> tuple[str, int | None]:
        decision = router.decide_route(value_usd_micro=value, purpose=purpose, single_max_usd_micro=20 * USD)
        return decision.route, decision.tier_s_share_bp

    assert route(5 * USD, "delivery") == ("single", None)
    assert route(20 * USD, "delivery") == ("single", None)
    assert route(20 * USD + 1, "delivery") == ("panel", None)
    assert route(1, "dispute") == ("panel", 10000)
    assert route(1, "seed") == ("panel", None)
    assert route(10**12, "audit") == ("single", None)
    with pytest.raises(ValueError, match="purpose"):
        route(1, "gossip")
    with pytest.raises(ValueError, match="whole number"):
        route(-1, "delivery")


# ---------------------------------------------------------------------------
# the single route
# ---------------------------------------------------------------------------


def three_seats(item_id: str, pool=APPROVED) -> list[str]:
    return [s.family_id for s in panel.draw_panel(item_id, SEED, list(pool), seats=3).seats]


def test_single_route_is_the_full_outside_panel_plus_a_local_extra_check() -> None:
    routed, fake, ledger = build()
    for fam in APPROVED:
        fake.set(fam, {"mark": 0.8})
    fake.set("local", {"mark": 0.7})
    result = routed.judge(item(), PULSE, value_usd_micro=5 * USD)
    assert result.route == "single" and result.status == STATUS_JUDGED and result.q_bp == 8000
    assert result.why.endswith("local-check-agrees") and result.local_mark_bp == 7000
    outside = {name for name, _ in fake.requests} - {"local"}
    assert len(outside) == len(result.panel_result.seats) == 3  # never one outside family
    assert fake.calls("local") == 1
    assert result.cost_microusd == ledger.spent_month() > 0
    assert len(result.proof_sha256) == 64


def test_the_draw_cannot_be_chosen_and_is_the_same_for_everyone() -> None:
    routed, fake, _ = build()
    families = set()
    for index in range(30):
        result = routed.judge(item(f"item-{index}"), PULSE, value_usd_micro=USD)
        drawn = [s.family_id for s in result.panel_result.seats]
        assert drawn == three_seats(f"item-{index}")
        families.update(drawn)
    assert families == set(APPROVED)


def test_local_check_far_from_the_panel_holds_the_item() -> None:
    routed, fake, _ = build()
    for fam in APPROVED:
        fake.set(fam, {"mark": 0.9})
    fake.set("local", {"mark": 0.2})
    result = routed.judge(item(), PULSE, value_usd_micro=5 * USD)
    assert result.status == STATUS_QUEUED and result.q_bp is None and result.why.startswith("held-for-review")
    # the inner panel is held too: no judged status and no mark anywhere in the published record
    assert result.panel_result.status == STATUS_QUEUED and result.panel_result.q_bp is None
    assert result.panel_result.held_q_bp == 9000
    record = result.to_dict()
    assert record["panel"]["status"] == STATUS_QUEUED and record["panel"]["q_bp"] is None
    assert record["q_bp"] is None and STATUS_JUDGED not in {record["status"], record["panel"]["status"]}


def test_local_down_never_lets_one_outside_family_judge() -> None:
    # was: local silent -> the one outside mark stood ("single-no-local-check"). Now the full outside
    # panel decides and the missing local check is only noted.
    routed, fake, _ = build(skip_env=("local",))
    result = routed.judge(item(), PULSE, value_usd_micro=5 * USD)
    assert result.status == STATUS_JUDGED and "single-no-local-check" not in result.why
    assert result.why.endswith("local-check-unavailable") and result.local_mark_bp is None
    assert len({s.family_id for s in result.panel_result.seats if s.source == "drawn"}) >= 2
    # and with only one outside family answering, the item waits
    routed, fake, _ = build(skip_env=("local",))
    first = three_seats("item-1")
    for fam in first[1:]:
        fake.set(fam, {"status": 500})
    result = routed.judge(item(), PULSE, value_usd_micro=5 * USD)
    assert result.status == STATUS_QUEUED and result.q_bp is None


def test_nobody_answers_means_queued_never_an_invented_mark() -> None:
    routed, fake, _ = build(skip_env=("local",))
    for fam in APPROVED:
        fake.set(fam, {"status": 500})
    result = routed.judge(item(), PULSE, value_usd_micro=5 * USD)
    assert result.status == STATUS_QUEUED and result.q_bp is None


def test_single_route_runs_the_prescans_and_round_check_before_any_call() -> None:
    routed, fake, _ = build()
    pii = JudgeItem(item_id="item-pii", task_text="Summarise.", rubric_text="Short.", delivery_text="mail mary@example.org", public=True)
    result = routed.judge(pii, PULSE, value_usd_micro=USD)
    assert result.status == "refused" and fake.requests == []
    wrong_round = item("item-r", drand_round=999)
    result = routed.judge(wrong_round, PULSE, value_usd_micro=USD)
    assert result.status == "refused" and fake.requests == []


# ---------------------------------------------------------------------------
# the panel route and the data rule
# ---------------------------------------------------------------------------


def test_high_value_takes_the_large_five_tier_s_panel_and_disputes_use_the_panel_route() -> None:
    # v9 (audit V8 review M4): the router's job value sizes the service panel (one job value):
    # a USD 900 job (above USD 500) is a large job (5 tier S), no longer a 3-seat unvalued panel.
    routed, fake, _ = build()
    result = routed.judge(item(), PULSE, value_usd_micro=900 * USD)
    assert result.route == "panel" and result.status == STATUS_JUDGED and result.panel_result.mode == "panel"
    assert len(result.panel_result.seats) == 5 and {s.tier for s in result.panel_result.seats} == {"S"}
    assert fake.calls("local") == 0
    dispute = routed.judge(item("item-2"), PULSE, value_usd_micro=USD, purpose="dispute")
    assert dispute.route == "panel" and "dispute" in dispute.reason


def test_a_dispute_gets_the_five_tier_s_dispute_panel() -> None:
    routed, fake, _ = build()
    dispute = routed.judge(item("item-d"), PULSE, value_usd_micro=USD, purpose="dispute")
    assert dispute.route == "panel" and dispute.status == STATUS_JUDGED
    seats = dispute.panel_result.seats
    assert len(seats) == 5 and {s.tier for s in seats} == {"S"}
    assert len({s.family_id for s in seats}) == 5 and fake.calls("local") == 0


def test_data_that_is_not_public_gets_the_full_panel_and_a_redacted_record() -> None:
    routed, fake, _ = build()
    result = routed.judge(item(public=False), PULSE, value_usd_micro=USD)
    # no item is judged by one model: the full outside panel + the local model as an extra check
    assert result.status == STATUS_JUDGED and result.panel_result.mode == "restricted"
    names = {name for name, _ in fake.requests}
    assert "local" in names and len(names - {"local"}) == len(result.panel_result.seats) == 3 and names <= {"local", *APPROVED}
    assert result.panel_result.to_dict()["flags"]["redacted"] is True


def test_not_public_item_asks_the_local_model_once_and_the_route_record_holds_no_raw_text() -> None:
    routed, fake, _ = build()
    for fam in APPROVED:
        fake.set(fam, {"mark": 0.8, "reason": "OUTSIDE-PRIVATE-REASON"})
    fake.set("local", {"mark": 0.7, "reason": "LOCAL-PRIVATE-REASON"})
    secret_text = "PRIVATE-DELIVERY-TEXT-41"
    private = JudgeItem(item_id="item-np", task_text="Summarise.", rubric_text="Short.", delivery_text=secret_text, public=False)
    result = routed.judge(private, PULSE, value_usd_micro=USD)
    assert result.route == "single" and result.status == STATUS_JUDGED
    assert fake.calls("local") == 1  # the service's local check is reused, never a second ask
    assert result.local_mark_bp == 7000 and result.attempts == []
    record = result.to_dict()
    blob = repr(record)
    for text in (secret_text, "LOCAL-PRIVATE-REASON", "OUTSIDE-PRIVATE-REASON"):
        assert text not in blob
    assert all(a["raw_text"] is None and a["reason"] is None for a in record["attempts"])
    # a route record of a non-public item redacts the router's own attempts as well
    from roa.judges.service import Attempt
    result.attempts.append(Attempt(family_id="local", tier="S", outcome="ok", raw_text="RAW-41", reason="WHY-41", mark_bp=7000))
    assert "RAW-41" not in repr(result.to_dict()) and "WHY-41" not in repr(result.to_dict())


# ---------------------------------------------------------------------------
# one cap per family
# ---------------------------------------------------------------------------


def test_a_family_at_its_cap_is_left_out_of_the_draw() -> None:
    caps = router.parse_caps({"schema": router.CAPS_SCHEMA, "month_usd": {family: 5 for family in APPROVED}})
    routed, fake, ledger = build(caps=caps)
    seat = single_seat("item-1")
    spend(ledger, seat.family_id, 5 * USD - 100_000)  # one more call would pass the cap
    assert routed.over_cap() == (seat.family_id,)
    result = routed.judge(item(), PULSE, value_usd_micro=USD)
    assert result.left_out_over_cap == (seat.family_id,)
    assert seat.family_id not in {s.family_id for s in result.panel_result.seats}
    assert fake.calls(seat.family_id) == 0
    report = routed.spend_report()
    assert report["over_cap"] == [seat.family_id]
    assert report["families"][seat.family_id]["cap_microusd"] == 5 * USD


def test_with_every_family_at_its_cap_no_outside_call_is_made_and_the_item_waits() -> None:
    caps = router.parse_caps({"schema": router.CAPS_SCHEMA, "month_usd": {}})  # no family has a cap
    routed, fake, _ = build(caps=caps)
    assert set(routed.over_cap()) == set(APPROVED)
    result = routed.judge(item(), PULSE, value_usd_micro=USD)
    # every family at its cap: no outside call; the local model alone may never set a mark, so the item waits
    assert result.drawn_family is None and {name for name, _ in fake.requests} <= {"local"}
    assert result.status == STATUS_QUEUED  # no mark is invented
    panel_route = routed.judge(item("item-2"), PULSE, value_usd_micro=500 * USD)
    assert panel_route.status == STATUS_QUEUED


def test_router_refuses_a_bad_agreement_band() -> None:
    routed, _, _ = build()
    with pytest.raises(ValueError, match="agree_bp"):
        router.JudgeRouter(routed._service, router.load_caps(), single_max_usd_micro=USD, agree_bp=20000)
