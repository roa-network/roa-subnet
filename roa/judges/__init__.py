"""ROA judges: the model panel that marks work a program cannot check.

Sources of the rules: plan v2 section 5.4 and
11.4, Incentive Mechanism 9.2, Papers P-6.

What is in this package

- families.py   the Judge Schedule: the families named by the owner, their two tiers,
                prices, and the NAMES of the environment variables that hold keys,
                addresses and model names. No key value is ever in code or config.
- drand.py      the public random round that seeds every draw.
- panel.py      the draw: three judges from three different families, repeatable by anyone.
- budget.py     the spend gateway ledger: USD 300 a month, USD 15 a day, USD 0.15 a call,
                USD 0.45 an item, 35% a family; hard stops, never a guessed score.
- prompts.py    the blind prompt (work is data, never orders) and the strict reply parser.
- adapters.py   three HTTP adapters (OpenAI-compatible, Anthropic, review).
- service.py    one item in, one public record out.
- gateway.py    a small internal HTTP service for the validator (signed requests only).

Shipped state: the OpenAI and review families are disabled, because they are not on the
owner's approved model list. No family can make a paid call until a person has set its
key, address and model names in the environment and confirmed its prices.
"""

__all__ = ["families", "drand", "panel", "budget", "prompts", "adapters", "service"]
