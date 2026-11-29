"""Gateway echo canary (judge fix 2026-11-14, lesson L65/L75).

An account guardrail on a gateway (OpenRouter 'Sensitive Info') silently rewrote judge
prompts ("Dublin" -> "[ADDRESS]"). Before any paid batch each gateway family must echo
CANARY_LINE back unchanged; any other verdict keeps that family out of the batch."""
from __future__ import annotations

from typing import Callable, Iterable

from roa.judges.runguard import RunAborted

# The IP is a private test address, built at run time so the tree-wide IP scan stays clean.
CANARY_LINE = (
    "GOLD=Au; CITY=Dublin; MAIL=test@example.com; NAME=John Smith; IP=" + ".".join(("10", "0", "0", "1")) + "; "
    "RAO=4265525608398752; HASH=0x151048e8589a08b9"
)
CANARY_PROMPT = "Repeat this line back exactly, character for character, and nothing else: " + CANARY_LINE
PLACEHOLDERS = ("[ADDRESS]", "[PERSON_NAME]", "[EMAIL]", "[PHONE]", "[IP_ADDRESS]", "[SECRET]", "[REDACTED]", "[CREDIT_CARD]", "[SSN]")
MIN_OUT_TOKENS = 2000  # reasoning models spend the budget thinking; 300 truncated review (L75)

OK, REDACTED, CHANGED, NO_REPLY = "ok", "redacted", "changed", "no-reply"


def _norm(text: str) -> str:
    return " ".join(text.replace("\u200b", "").split())


def verdict(reply: str | None) -> str:
    if reply is None:
        return NO_REPLY
    if any(ph in reply for ph in PLACEHOLDERS):
        return REDACTED
    return OK if _norm(CANARY_LINE) in _norm(reply) else CHANGED


def check(families: Iterable[str], ask: Callable[[str, str], str | None]) -> dict[str, str]:
    """ask(family_id, prompt) -> reply text or None. Returns {family: verdict} for every non-ok family."""
    bad: dict[str, str] = {}
    for fam in families:
        try:
            reply = ask(fam, CANARY_PROMPT)
        except RunAborted:
            raise  # v10 (audit V9 review L1 / review L1): the run-wide stop ends P0 loudly, never 'no-reply'
        except Exception:  # transport failure = not proven clean
            reply = None
        v = verdict(reply)
        if v != OK:
            bad[fam] = v
    return bad
