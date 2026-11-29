"""v3.1 routing update: four judge families through OpenRouter, keys from key files.

Owner decision of 2026-11-13 (routing update): review, Qwen, OpenAI and review go through
OpenRouter (one key, no direct keys); Claude, z.ai, review and MiniMax keep their own
keys. Keys are read from key files in this process only; model ids are configuration;
spend caps stay one per family.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from roa.judges import families as F
from roa.judges import keyfiles as K
from roa.judges.router import load_caps

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "roa" / "judges" / "config" / "families.json"
MODELS = ROOT / "roa" / "judges" / "config" / "models.json"
FAKE = "not-a-real-value-0123456789"  # test value only


def _raw() -> dict:
    return json.loads(SHIPPED.read_text(encoding="utf-8"))


def _family(raw: dict, family_id: str) -> dict:
    return next(item for item in raw["families"] if item["family_id"] == family_id)


def test_shipped_schedule_routes_four_families_through_openrouter() -> None:
    schedule = F.load_schedule(SHIPPED, environ={})
    routes = {f.family_id: f.route for f in schedule.families}
    assert {name for name, route in routes.items() if route == F.ROUTE_OPENROUTER} == {"openai", "gemini", "kimi", "qwen"}
    assert {name for name, route in routes.items() if route == F.ROUTE_DIRECT} == {"claude", "zai", "deepseek", "minimax", "local"}
    for family in schedule.families:
        if family.route == F.ROUTE_OPENROUTER:
            assert family.api_key_env == F.OPENROUTER_KEY_ENV and family.base_url_env == F.OPENROUTER_BASE_URL_ENV
            assert family.key_file == "openrouter-judges.env" and family.adapter == "openai_compatible"
    files = {f.family_id: f.key_file for f in schedule.families if f.route == F.ROUTE_DIRECT}
    assert files == {
        "claude": "anthropic-judge.env", "zai": "zai-judge.env", "deepseek": "deepseek-judge.env",
        "minimax": "minimax-judge.env", "local": None,
    }  # fmt: skip
    assert schedule.public_dict({})["families"][0]["route"] in F.ROUTES


def test_caps_stay_one_per_family_also_for_the_shared_key() -> None:
    caps = load_caps()
    for family in ("openai", "gemini", "kimi", "qwen", "claude", "zai", "deepseek", "minimax"):
        assert caps.cap(family) > 0, family


@pytest.mark.parametrize(
    "family_id, change, message",
    [
        ("claude", {"api_key_env": "OPENROUTER_API_KEY"}, "only OpenRouter families"),
        ("kimi", {"api_key_env": "ROA_JUDGE_KIMI_API_KEY"}, "names OPENROUTER_API_KEY"),
        ("gemini", {"adapter": "gemini", "auth_scheme": "x-goog-api-key"}, "openai_compatible"),
        ("local", {"route": "openrouter"}, "never routed"),
        ("qwen", {"route": "sideways"}, "route must be"),
        ("zai", {"key_file": "../keys/zai.env"}, "file NAME"),
        ("zai", {"key_file": "/etc/zai-judge.env"}, "file NAME"),
        ("deepseek", {"key_file": "zai-judge.env"}, "share a key file"),
    ],
)
def test_schedule_refuses_a_broken_route(family_id, change, message) -> None:
    raw = _raw()
    _family(raw, family_id).update(change)
    with pytest.raises(F.ScheduleError, match=message):
        F.parse_schedule(raw)


def test_a_value_pasted_as_key_file_is_refused_and_not_echoed() -> None:
    raw = _raw()
    _family(raw, "kimi")["key_file"] = FAKE
    with pytest.raises(F.ScheduleError) as caught:
        F.parse_schedule(raw)
    assert FAKE not in str(caught.value)


def _keys_dir(tmp_path: Path, mode: int = 0o600) -> Path:
    folder = tmp_path / "keys"
    folder.mkdir()
    files = {
        "openrouter-judges.env": "# OpenRouter\nexport OPENROUTER_API_KEY=\"" + FAKE + "\"\nUNRELATED_NAME=x\n",
        "anthropic-judge.env": "ROA_JUDGE_CLAUDE_API_KEY='" + FAKE + "'\n",
    }
    for name, text in files.items():
        path = folder / name
        path.write_text(text)
        os.chmod(path, mode)
    return folder


def test_key_files_fill_only_the_names_the_schedule_asks_for(tmp_path) -> None:
    schedule = F.load_schedule(SHIPPED, environ={})
    folder = _keys_dir(tmp_path)
    merged = K.environ_with_key_files(schedule, {K.KEYS_DIR_ENV: str(folder), "PATH": "/usr/bin"})
    assert merged[F.OPENROUTER_KEY_ENV] == FAKE and merged["ROA_JUDGE_CLAUDE_API_KEY"] == FAKE
    assert "UNRELATED_NAME" not in merged and merged["PATH"] == "/usr/bin"
    assert merged["ROA_JUDGE_KIMI_S_MODEL"] == "moonshotai/kimi-k3.1-pro"  # from the models config
    assert merged["ROA_JUDGE_OPENAI_S_MODEL"] == "openai/gpt-5.6-terra"  # chosen 2026-11-14 (judge fix)
    kept = K.environ_with_key_files(schedule, {K.KEYS_DIR_ENV: str(folder), F.OPENROUTER_KEY_ENV: "from-env"})
    assert kept[F.OPENROUTER_KEY_ENV] == "from-env"  # a name already set wins
    assert F.OPENROUTER_KEY_ENV not in K.environ_with_key_files(schedule, {})  # no folder: nothing guessed


def test_a_key_file_others_can_read_is_refused_without_showing_its_value(tmp_path) -> None:
    schedule = F.load_schedule(SHIPPED, environ={})
    folder = _keys_dir(tmp_path, mode=0o644)
    with pytest.raises(K.KeyFileError, match="chmod 600") as caught:
        K.environ_with_key_files(schedule, {K.KEYS_DIR_ENV: str(folder)})
    assert FAKE not in str(caught.value)
    bad = tmp_path / "bad.env"
    bad.write_text("this line is " + FAKE + "\n")
    os.chmod(bad, 0o600)
    with pytest.raises(K.KeyFileError, match="line 1") as caught:
        K.read_env_file(bad)
    assert FAKE not in str(caught.value)


def test_models_config_refuses_a_key_name(tmp_path) -> None:
    target = tmp_path / "models.json"
    target.write_text(json.dumps({"schema": K.MODELS_SCHEMA, "values": {"OPENROUTER_API_KEY": FAKE}}))
    with pytest.raises(K.KeyFileError, match="looks like a key") as caught:
        K.read_models(target)
    assert FAKE not in str(caught.value)


def test_openrouter_family_is_ready_only_with_a_vendor_model_id() -> None:
    raw = _raw()
    _family(raw, "qwen")["prices_confirmed_utc"] = "2026-11-13 test"
    schedule = F.parse_schedule(raw)
    qwen = schedule.get("qwen")
    environ = {
        F.OPENROUTER_KEY_ENV: FAKE, F.OPENROUTER_BASE_URL_ENV: "https://openrouter.ai/api/v1",
        "ROA_JUDGE_QWEN_S_MODEL": "qwen3.8-max-prime", "ROA_JUDGE_QWEN_A_MODEL": "qwen/qwen3.8-max-prime",
    }  # fmt: skip
    first = F.readiness(qwen, environ)
    assert not first.ready and "openrouter-model-id:ROA_JUDGE_QWEN_S_MODEL" in first.missing
    environ["ROA_JUDGE_QWEN_S_MODEL"] = "qwen/qwen3.8-max-prime"
    assert F.readiness(qwen, environ).ready
    assert all(FAKE not in item for item in first.missing)


def test_model_ids_are_configuration_not_code() -> None:
    values = json.loads(MODELS.read_text(encoding="utf-8"))["values"]
    assert values["ROA_JUDGE_KIMI_S_MODEL"] == "moonshotai/kimi-k3.1-pro"
    assert values["ROA_JUDGE_QWEN_S_MODEL"] == "qwen/qwen3.8-max-0902"  # judge fix 2026-11-14
    assert not any("KEY" in name for name in values)
    for path in (ROOT / "roa" / "judges").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "moonshotai/" not in text and "qwen/qwen" not in text, path.name
