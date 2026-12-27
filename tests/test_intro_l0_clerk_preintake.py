"""CLERK PRE-INTAKE (GO an owner ruling): the CLI prints the real chain-read / history cause (fix4b detail)
on stderr, still exit 5; user:pass@host words never echoed. Fakes only; no network."""

from __future__ import annotations

import json

from roa.introduction import clerk as C
from roa.introduction.errors import IntroError

from test_intro_l0_clerk import e, lodge_one  # noqa: F401  (fixture e)


def _refused(err):
    lines = [json.loads(x) for x in err.splitlines() if x.startswith("{")]
    return [x for x in lines if x.get("event") == "refused"]


def test_cli_prints_chain_read_cause_exit5(e, monkeypatch, capsys):
    lodge_one(e)
    import test_intro_l0_clerk as T

    def down(self):
        raise IntroError("history-missing", "history scan failed at block 77 (head 140): KeyError: pruned "
                         "[old blocks need an archive endpoint] wss://u:pw@node.example")
    monkeypatch.setattr(T.WorldSource, "finalized_read", down)
    capsys.readouterr()
    assert e.run("check") == C.EXIT_REFUSED
    r = _refused(capsys.readouterr().err)
    assert r and r[-1]["code"] == "history-missing"
    d = r[-1]["detail"]
    assert "block 77" in d and "archive endpoint" in d and "pw@" not in d and "@" not in d


def test_cli_prints_transport_cause_exit5(e, monkeypatch, capsys):
    lodge_one(e)
    import test_intro_l0_clerk as T

    def down(self):
        raise ConnectionResetError(104, "reset by peer")
    monkeypatch.setattr(T.WorldSource, "finalized_read", down)
    capsys.readouterr()
    assert e.run("check") == C.EXIT_REFUSED
    r = _refused(capsys.readouterr().err)
    assert r[-1]["code"] == "chain-read-missing"
    assert "ConnectionResetError" in r[-1]["detail"] and "reset by peer" in r[-1]["detail"]


def test_safe_detail_bounded():
    d = C._safe_detail(RuntimeError("x " * 400 + "a:b@c"))
    assert len(d) <= 303 and "@" not in d
