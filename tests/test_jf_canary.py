from roa.judges import canary as C


def test_verdicts():
    assert C.verdict(C.CANARY_LINE) == C.OK
    assert C.verdict("Sure:\n" + C.CANARY_LINE + "\n") == C.OK
    assert C.verdict(C.CANARY_LINE.replace("Dublin", "[ADDRESS]")) == C.REDACTED
    assert C.verdict(C.CANARY_LINE.replace("John Smith", "[PERSON_NAME]")) == C.REDACTED
    assert C.verdict(C.CANARY_LINE[:30]) == C.CHANGED  # truncated reply (L75)
    assert C.verdict(None) == C.NO_REPLY


def test_check_fails_closed_per_family():
    replies = {"openai": C.CANARY_LINE, "kimi": C.CANARY_LINE.replace(".".join(("10", "0", "0", "1")), "[IP_ADDRESS]"), "gemini": None}

    def ask(fam, prompt):
        assert prompt == C.CANARY_PROMPT
        if fam == "boom":
            raise RuntimeError("transport")
        return replies[fam]

    assert C.check(["openai", "kimi", "gemini", "boom"], ask) == {"kimi": "redacted", "gemini": "no-reply", "boom": "no-reply"}


def test_budget_is_large_enough_for_reasoning_models():
    assert C.MIN_OUT_TOKENS >= 2000
