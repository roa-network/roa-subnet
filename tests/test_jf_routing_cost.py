"""Judge-fix 2026-11-14: key-file aliases, OpenRouter provider pin, cached-token pricing."""
import os
from decimal import Decimal

from roa.judges import keyfiles as K
from roa.judges.adapters import OPENROUTER_PROVIDER
from roa.judges.families import TierSpec, cost_microusd, cost_with_cache_microusd


def test_provider_alias_fills_the_schedule_name_only_when_missing():
    assert K.KEY_ALIASES["ROA_JUDGE_CLAUDE_API_KEY"] == "ANTHROPIC_API_KEY"
    assert set(K.KEY_ALIASES) == {"ROA_JUDGE_CLAUDE_API_KEY", "ROA_JUDGE_ZAI_API_KEY", "ROA_JUDGE_DEEPSEEK_API_KEY", "ROA_JUDGE_MINIMAX_API_KEY"}


def test_openrouter_families_are_pinned_to_their_vendor():
    assert OPENROUTER_PROVIDER == {"openai": "OpenAI", "gemini": "Google AI Studio", "kimi": "Moonshot AI", "qwen": "Alibaba"}


def test_cached_input_is_billed_at_the_cache_price():
    spec = TierSpec(tier="S", model_env="X", price_in=Decimal("2"), price_out=Decimal("10"), price_cache_in=Decimal("0.2"))
    full = cost_microusd(Decimal("2"), Decimal("10"), 1000, 100)
    assert cost_with_cache_microusd(spec, 1000, 100, None) == full
    assert cost_with_cache_microusd(spec, 1000, 100, 0) == full
    assert cost_with_cache_microusd(spec, 1000, 100, 800) == 200 * 2 + 160 + 1000  # 1560 micro-USD
    assert cost_with_cache_microusd(spec, 1000, 100, 5000) == 200 + 1000  # cached never above input


def test_no_cache_price_means_full_price():
    spec = TierSpec(tier="S", model_env="X", price_in=Decimal("2"), price_out=Decimal("10"))
    assert cost_with_cache_microusd(spec, 1000, 100, 800) == cost_microusd(Decimal("2"), Decimal("10"), 1000, 100)
