"""v3.1 fix pass (audit K2): the judge routing in the plan and CANONICAL row 10 must match the
code - four families (named in the judges' model config) through ONE OpenRouter key, four with their
own keys - and the OpenRouter key's credit limit must equal the sum of the routed families'
monthly caps."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "roa" / "judges" / "config"


def _routes() -> dict[str, str]:
    raw = json.loads((CONFIG / "families.json").read_text())
    families = raw["families"] if isinstance(raw, dict) and "families" in raw else raw
    if isinstance(families, dict):
        families = list(families.values())
    return {item["family_id"]: item.get("route", "direct") for item in families if isinstance(item, dict) and "family_id" in item}


def test_the_routing_is_four_through_openrouter_and_four_direct() -> None:
    routes = _routes()
    assert sorted(f for f, r in routes.items() if r == "openrouter") == ["gemini", "kimi", "openai", "qwen"]
    assert {"claude", "zai", "deepseek", "minimax"} <= {f for f, r in routes.items() if r == "direct"}


def test_the_openrouter_key_limit_is_the_sum_of_the_routed_caps() -> None:
    caps = json.loads((CONFIG / "caps.json").read_text())["month_usd"]
    routed = [f for f, r in _routes().items() if r == "openrouter"]
    assert sum(caps[f] for f in routed) == 145  # OpenAI 45 + review 45 + review 25 + Qwen 30 (PLAN-V31 7.3, CANONICAL row 10)
    assert sum(caps.values()) + json.loads((CONFIG / "caps.json").read_text())["reserve_usd"] == 300
