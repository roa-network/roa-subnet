"""The Judge Schedule: families, approvals, names instead of values, prices."""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest

from _ops_util import APPROVED, ROOT, fake_env, make_schedule, raw_schedule
from roa.judges.budget import Caps, validate_against_caps
from roa.judges.families import (
    KNOWN_FAMILIES,
    ScheduleError,
    cost_microusd,
    load_schedule,
    parse_schedule,
    readiness,
    worst_case_microusd,
)


def test_shipped_schedule_loads_and_openai_gemini_carry_the_owner_decision():
    schedule = load_schedule()
    by_id = {f.family_id: f for f in schedule.families}
    assert set(by_id) == set(KNOWN_FAMILIES)
    # v3: all nine families judge. The two that need the owner's decision carry it in the file.
    for family_id in ("openai", "gemini"):
        assert by_id[family_id].enabled is True and by_id[family_id].owner_approval_required is True
        assert by_id[family_id].approval_ref and "owner decision of 2026-11-13" in by_id[family_id].approval_ref
    assert tuple(f.family_id for f in schedule.draw_pool()) == APPROVED
    assert schedule.local() is not None and schedule.local().family_id == "local"
    assert schedule.seats_per_item == 3 and schedule.tier_s_share_bp == 5000


def test_shipped_schedule_cannot_make_a_paid_call_until_prices_are_confirmed():
    schedule = load_schedule()
    env = fake_env(schedule)
    for family in schedule.draw_pool():
        state = readiness(family, env)
        assert state.ready is False
        assert state.missing == (f"prices_confirmed_utc:{family.family_id}",)


@pytest.mark.parametrize("family_id", ["openai", "gemini"])
def test_enabling_an_unapproved_family_needs_the_owner_decision(family_id):
    def enable(raw):
        for family in raw["families"]:
            if family["family_id"] == family_id:
                family["enabled"] = True
                family["approval_ref"] = None  # the recorded decision is taken out of the file

    with pytest.raises(ScheduleError, match="only with the owner's decision"):
        make_schedule(mutate=enable)

    def enable_with_ref(raw):
        enable(raw)
        for family in raw["families"]:
            if family["family_id"] == family_id:
                family["approval_ref"] = "owner decision ref-0000 (test)"

    schedule = make_schedule(mutate=enable_with_ref)
    assert family_id in [f.family_id for f in schedule.draw_pool()]


def test_owner_approval_flag_cannot_be_switched_off_in_the_file():
    def tamper(raw):
        for family in raw["families"]:
            if family["family_id"] == "openai":
                family["owner_approval_required"] = False
                family["enabled"] = True

    with pytest.raises(ScheduleError, match="fixed by the code"):
        make_schedule(mutate=tamper)


def test_a_key_value_in_the_file_is_refused_and_not_echoed():
    pasted = "FAKE-PASTED-VALUE-abcdefghijklmnop"

    def add_key(raw):
        raw["families"][0]["api_key"] = pasted

    with pytest.raises(ScheduleError) as info:
        make_schedule(mutate=add_key)
    assert pasted not in str(info.value)

    def paste_into_name(raw):
        raw["families"][0]["api_key_env"] = pasted

    with pytest.raises(ScheduleError) as info:
        make_schedule(mutate=paste_into_name)
    assert pasted not in str(info.value)
    assert "NAME of an environment variable" in str(info.value)


@pytest.mark.parametrize("field", ["base_url", "url", "model", "token", "secret", "password", "authorization"])
def test_addresses_models_and_secrets_cannot_be_written_into_the_file(field):
    def add(raw):
        raw["families"][1][field] = "anything"

    with pytest.raises(ScheduleError):
        make_schedule(mutate=add)


def test_unknown_family_and_duplicates_are_refused():
    def rename(raw):
        raw["families"][0]["family_id"] = "grok"

    with pytest.raises(ScheduleError, match="unknown family"):
        make_schedule(mutate=rename)

    def duplicate(raw):
        raw["families"].append(dict(raw["families"][0]))

    with pytest.raises(ScheduleError, match="twice"):
        make_schedule(mutate=duplicate)


def test_local_model_must_be_free_and_only_local_is_local():
    def price_local(raw):
        raw["families"][-1]["tiers"]["S"]["price_in"] = "1"

    with pytest.raises(ScheduleError, match="no charge"):
        make_schedule(mutate=price_local)

    def fake_local(raw):
        raw["families"][0]["is_local"] = True

    with pytest.raises(ScheduleError, match="is_local"):
        make_schedule(mutate=fake_local)


def test_readiness_names_what_is_missing_and_never_a_value():
    schedule = make_schedule()
    claude = schedule.get("claude")
    state = readiness(claude, {})
    assert state.ready is False
    assert set(state.missing) == {
        "ROA_JUDGE_CLAUDE_BASE_URL",
        "ROA_JUDGE_CLAUDE_API_KEY",
        "ROA_JUDGE_CLAUDE_S_MODEL",
        "ROA_JUDGE_CLAUDE_A_MODEL",
    }
    env = fake_env(schedule)
    assert readiness(claude, env).ready is True
    assert readiness(schedule.get("local"), env).ready is True
    assert readiness(schedule.get("openai"), env).ready is True  # v3: enabled by the owner's decision

    def switch_off(raw):
        for family in raw["families"]:
            if family["family_id"] == "openai":
                family["enabled"] = False

    without = make_schedule(mutate=switch_off)
    assert readiness(without.get("openai"), fake_env(without)).missing == ("disabled-in-schedule",)
    for value in env.values():
        assert value not in " ".join(readiness(claude, {}).missing)


def test_cost_is_rounded_up_in_micro_dollars():
    assert cost_microusd(Decimal("4"), Decimal("20"), 6000, 1500) == 54_000  # plan 11.4: USD 0.054
    assert cost_microusd(Decimal("4"), Decimal("20"), 12000, 2000) == 88_000  # plan 11.4: USD 0.088
    assert cost_microusd(Decimal("0.892"), Decimal("1.785"), 1, 1) == 3  # 2.677 rounds up
    assert cost_microusd(Decimal("0"), Decimal("0"), 5, 5) == 0
    with pytest.raises(ValueError):
        cost_microusd(Decimal("1"), Decimal("1"), -1, 0)


def test_worst_case_bounds_every_family_under_the_call_limit():
    schedule = make_schedule()
    validate_against_caps(schedule, Caps())
    limits = schedule.limits
    for family in schedule.draw_pool():
        for spec in family.tiers.values():
            assert worst_case_microusd(spec, limits.max_prompt_bytes, limits.max_out_tokens) <= 150_000


def test_a_schedule_that_could_break_the_call_limit_is_refused():
    def bigger(raw):
        raw["limits"]["max_delivery_bytes"] = 30000
        raw["limits"]["bytes_per_token_estimate_x10"] = 40

    schedule = make_schedule(mutate=bigger)
    with pytest.raises(ScheduleError, match="per-call limit"):
        validate_against_caps(schedule, Caps())

    def too_many_tokens(raw):
        raw["limits"]["max_delivery_bytes"] = 60000

    with pytest.raises(ScheduleError, match="max_in_tokens"):
        make_schedule(mutate=too_many_tokens)


def test_prices_are_exact_decimals_also_from_a_json_number(tmp_path):
    raw = raw_schedule()
    text = json.dumps(raw).replace('"price_in": "0.892"', '"price_in": 0.892')
    assert '"price_in": 0.892' in text
    path = tmp_path / "schedule.json"
    path.write_text(text, encoding="utf-8")
    schedule = load_schedule(path)
    assert schedule.get("deepseek").tiers["S"].price_in == Decimal("0.892")
    with pytest.raises(ScheduleError, match="decimal string"):
        parse_schedule({**raw, "families": [{**raw["families"][0], "tiers": {"S": {"model_env": "ROA_X_MODEL", "price_in": 0.5, "price_out": "1"}}}]})


def test_schedule_hash_is_stable_and_covers_model_names():
    schedule = make_schedule()
    env = fake_env(schedule)
    first = schedule.schedule_hash(env)
    assert first == make_schedule().schedule_hash(dict(env)) and re.fullmatch(r"[0-9a-f]{64}", first)
    changed = dict(env, ROA_JUDGE_CLAUDE_S_MODEL="another-model")
    assert schedule.schedule_hash(changed) != first
    public = json.dumps(schedule.public_dict(env))
    for name, value in env.items():
        if name.endswith("_API_KEY") or name.endswith("_BASE_URL"):
            assert value not in public and name not in public


def test_no_key_shaped_text_in_the_judges_package():
    shapes = re.compile(r"sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY-----\n")
    for path in sorted((ROOT / "roa" / "judges").rglob("*")):
        if path.is_file() and path.suffix in (".py", ".json"):
            assert not shapes.search(path.read_text(encoding="utf-8")), path
