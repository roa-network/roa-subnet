"""Judges v15r4, the gateway's drand round source (audit V15R2 review NEW-L2).

v15r3: 'serve' built HttpRoundSource(parse_relays(os.environ.get("ROA_DRAND_RELAYS"))) - also under
--roa-keys-only - and the gateway drew from whatever pulse the relays agreed on: require_authentic() was never
asked. (Safe only because 'serve' passes market=None, so every market job is answered 503 before a pulse is read.)
v15r4, closed BEFORE a live market is wired into the gateway:
- drand.AuthenticRoundSource: a pulse is handed on only after require_authentic() passed with the verifier this
  code builds itself (the pinned quicknet key + the BLS check);
- drand.serve_round_source: under roa_keys_only the pinned relays only; a start with ROA_DRAND_RELAYS set is refused;
- 'serve' builds its round source with it. roa/judges/gateway.py is not changed (an owner-rule file): it gets a
  source whose every pulse was vouched for, and answers the source's DrandError with 503 as before.

tests/conftest.py puts "no BLS library" in place for every test; the tests that need a verifier put a stand-in BLS
check there themselves (the Table of tests/test_judges_v15r2_drand.py: yes exactly for two real quicknet rounds).

Every test here reads a name v15r3 does not have (AuthenticRoundSource, serve_round_source): on v15r3 they fail on
those names, except the test of the 'serve' command's source text, which fails on what v15r3's text says."""

from __future__ import annotations

import inspect

import pytest

import tests.test_judges_v15r2_drand as r2d
from roa.judges import __main__ as cli
from roa.judges import drand as D
from roa.judges.drand import DrandError, DrandPulse

V15R3_RULES = True  # conftest: the real rules (no seam of the older files)

R1000, R20M = r2d.R1000, r2d.R20M  # two real quicknet rounds (number, signature hex)


def _with_verifier(monkeypatch):
    """A process whose BLS check knows the two real rounds (built once per process: the cache is cleared first)."""
    table = r2d.Table()
    monkeypatch.setattr(D, "_py_ecc_backend", lambda: table)
    D._default_verifier_once.cache_clear()
    assert isinstance(D.default_pulse_verifier(), D.QuicknetVerifier)
    return table


def _static(*pairs):
    return D.StaticRoundSource({number: signature for number, signature in pairs})


def test_v15r4_l2_without_a_verifier_no_pulse_is_handed_on():
    source = D.AuthenticRoundSource(_static(R1000))
    assert D.default_pulse_verifier() is None  # a host without the BLS library
    with pytest.raises(DrandError, match="no drand signature verifier is installed: the pulse cannot be vouched for"):
        source.pulse(1000)  # a REAL round: still refused, nobody checked it


def test_v15r4_l2_only_a_pulse_the_verifier_vouches_for_is_handed_on(monkeypatch):
    table = _with_verifier(monkeypatch)
    asked = len(table.calls)
    source = D.AuthenticRoundSource(_static(R1000, R20M))
    assert source.pulse(1000) == DrandPulse(round=1000, signature=bytes.fromhex(R1000[1]))
    assert source.pulse(20000000) == r2d._pulse(R20M) and len(table.calls) == asked + 2  # asked for every pulse
    # 48 well-shaped bytes that the network did not sign; a real signature under another round's number
    for made_up in (_static((1000, r2d.FIXTURE.signature)), _static((1000, R20M[1])), _static((1001, R1000[1]))):
        number = 1001 if 1001 in made_up._signatures else 1000
        with pytest.raises(DrandError, match="does not vouch for this pulse"):
            D.AuthenticRoundSource(made_up).pulse(number)
    # the inner source's own refusals pass through unchanged
    with pytest.raises(DrandError, match="round 7 is not in the static source"):
        source.pulse(7)


def test_v15r4_l2_a_source_that_answers_with_another_round_or_with_no_pulse_is_refused(monkeypatch):
    _with_verifier(monkeypatch)

    class Other:
        def __init__(self, answer):
            self.answer = answer

        def pulse(self, round_number):
            return self.answer

    with pytest.raises(DrandError, match="not this round's pulse"):
        D.AuthenticRoundSource(Other(r2d._pulse(R1000))).pulse(20000000)  # a real pulse, of another round
    for answer in (None, {"round": 1000, "signature": R1000[1]}, bytes.fromhex(R1000[1])):
        with pytest.raises(DrandError, match="not this round's pulse"):
            D.AuthenticRoundSource(Other(answer)).pulse(1000)
    with pytest.raises(DrandError, match="a round source has a pulse\\(\\) call"):
        D.AuthenticRoundSource(object())


def test_v15r4_l2_nothing_switches_the_check_off():
    assert list(inspect.signature(D.AuthenticRoundSource.__init__).parameters) == ["self", "source"]
    source = inspect.getsource(D.AuthenticRoundSource)
    assert "require_authentic(pulse, default_pulse_verifier())" in source
    assert "environ" not in source and "getenv" not in source and "import os" not in inspect.getsource(D)


def test_v15r4_l2_a_keys_only_gateway_uses_the_pinned_relays_and_refuses_an_ambient_list():
    made = D.serve_round_source({}, roa_keys_only=True)
    assert isinstance(made, D.AuthenticRoundSource) and isinstance(made._source, D.HttpRoundSource)
    assert made._source._relays == D.DOCUMENTED_RELAYS
    for value in ("https://relay-a.test,https://relay-b.test", "https://api.drand.sh,https://api2.drand.sh", "", "  "):
        with pytest.raises(DrandError, match="ROA-keys-only: ROA_DRAND_RELAYS is set in the environment") as caught:
            D.serve_round_source({D.RELAYS_ENV: value, "PATH": "/usr/bin"}, roa_keys_only=True)
        assert "relay-a" not in str(caught.value)  # the name of the variable, never its value
    # another variable is nobody's business here
    assert D.serve_round_source({"PATH": "/usr/bin"}, roa_keys_only=True)._source._relays == D.DOCUMENTED_RELAYS


def test_v15r4_l2_without_keys_only_the_variable_is_read_as_before_and_every_pulse_is_still_checked():
    made = D.serve_round_source({D.RELAYS_ENV: "https://relay-a.test, https://relay-b.test"}, roa_keys_only=False)
    assert isinstance(made, D.AuthenticRoundSource)
    assert made._source._relays == ("https://relay-a.test", "https://relay-b.test")
    assert D.serve_round_source({}, roa_keys_only=False)._source._relays == D.DOCUMENTED_RELAYS
    with pytest.raises(DrandError, match="drand relays must be https addresses"):
        D.serve_round_source({D.RELAYS_ENV: "http://relay-a.test,https://relay-b.test"}, roa_keys_only=False)
    with pytest.raises(TypeError):
        D.serve_round_source({}, True)  # roa_keys_only is given by name: no silent default, no positional mix-up


def test_v15r4_l2_the_serve_command_builds_its_round_source_this_way_and_no_other():
    source = inspect.getsource(cli.cmd_serve)
    assert "rounds = serve_round_source(os.environ, roa_keys_only=bool(args.roa_keys_only))" in source
    assert source.count("rounds =") == 1 and "rounds=rounds" in source
    assert "HttpRoundSource" not in source and "parse_relays" not in source and "RELAYS_ENV" not in source
    # the refusal comes before the services are built and before the server stack is imported
    assert source.index("serve_round_source(") < source.index("JudgeService.roa_keys_only_service(") < source.index("import uvicorn")
    assert not hasattr(cli, "HttpRoundSource") and not hasattr(cli, "RELAYS_ENV")
    assert issubclass(DrandError, RuntimeError)  # main() prints a RuntimeError and returns 1
