"""Welfare month check with Rail F rows: the month rebuild gets the reader's Rail F settings."""
from __future__ import annotations

import pytest

from roa.economy import pipeline as PL
from roa.economy import welfare as WF
from roa.economy import welfare_vote as WV
from roa.economy.params import launch_params

SETTINGS = {"network": "test", "treasury_fee_address": "5Treasury", "fee_source": object(),
            "fee_price_reader": object()}


def _day(day, fee_rows=None):
    return {"day": day, "inputs": {"fee_reads": fee_rows or {}}}


def _fake_rebuild(calls):
    def rebuild(item, **kw):
        calls.append((item["day"], kw))
        if item["inputs"]["fee_reads"] and (kw.get("fee_source") is None or kw.get("fee_price_reader") is None
                                            or kw.get("network") is None):
            raise PL.FeeRowRefused("fee row without the reader's settings")
        return None
    return rebuild


def test_rail_f_month_verifies_with_the_network_settings(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    month = [_day("2026-12-02", {"job-b": {"ok": True, "tx_hash": "0xbb"}}),
             _day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}})]
    WV.verify_month(launch_params(), month, rebuild_kwargs=SETTINGS)
    by_day = dict(calls)
    for key, value in SETTINGS.items():
        assert by_day["2026-12-01"][key] is value and by_day["2026-12-02"][key] is value
    assert by_day["2026-12-01"]["prior_fee_txs"] == {}
    assert len(by_day["2026-12-02"]["prior_fee_txs"]) == 1  # knows the earlier day's transfer


def test_rail_f_month_is_refused_without_settings(monkeypatch) -> None:
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild([]))
    month = [_day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}})]
    with pytest.raises(WF.WelfareError, match="REFUSED"):
        WV.verify_month(launch_params(), month)


def test_one_transfer_on_two_days_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild([]))
    month = [_day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}}),
             _day("2026-12-02", {"job-b": {"ok": True, "tx_hash": "0xaa"}})]
    with pytest.raises(WF.WelfareError, match="hold together"):
        WV.verify_month(launch_params(), month, rebuild_kwargs=SETTINGS)


def test_month_without_rail_f_rows_is_unchanged(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    WV.verify_month(launch_params(), [_day("2026-12-01"), _day("2026-12-02")])
    assert [d for d, _ in calls] == ["2026-12-01", "2026-12-02"]
    for _, kw in calls:
        assert set(kw) == {"clerk_ss58", "legacy_before_day", "vetted_rule_approved", "prior_fee_txs"}
        assert kw["prior_fee_txs"] == {}


def test_settings_come_from_the_validator_builder() -> None:
    assert WV.rail_f_settings(None) == {}  # no network file: no settings, a Rail F month is refused


# ---------------------------------------------------------------- FIX 1
def test_a_generator_month_still_rebuilds_every_day_once(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    days = [_day("2026-12-02", {"job-b": {"ok": True, "tx_hash": "0xbb"}}),
            _day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}})]
    WV.verify_month(launch_params(), (d for d in days), rebuild_kwargs=SETTINGS)
    assert [d for d, _ in calls] == ["2026-12-01", "2026-12-02"]  # one rebuild per day, never zero
    assert len(calls[1][1]["prior_fee_txs"]) == 1


def test_a_generator_month_without_settings_is_still_refused(monkeypatch) -> None:
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild([]))
    days = [_day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}})]
    with pytest.raises(WF.WelfareError, match="REFUSED"):
        WV.verify_month(launch_params(), (d for d in days))


@pytest.mark.parametrize("key", ["prior_fee_txs", "clerk_ss58", "legacy_before_day", "vetted_rule_approved"])
def test_rebuild_kwargs_may_not_set_the_keywords_verify_month_sets(monkeypatch, key) -> None:
    calls = []
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    with pytest.raises(WF.WelfareError, match="REFUSED"):
        WV.verify_month(launch_params(), [_day("2026-12-01")], rebuild_kwargs={**SETTINGS, key: {}})
    assert calls == []


def test_rail_f_settings_from_a_network_config(tmp_path) -> None:
    from types import SimpleNamespace

    made = []
    config = SimpleNamespace(network="test", treasury_fee_address="5Treasury", data_dir=str(tmp_path),
                             fee_price_sources=None, fee_price_min_sources=None,
                             settings=lambda live: made.append(live) or "settings")
    pins = WV.rail_f_settings(config)
    assert set(pins) == {"network", "treasury_fee_address", "fee_price_reader"}
    assert pins["network"] == "test" and pins["treasury_fee_address"] == "5Treasury"
    assert pins["fee_price_reader"] is not None
    with_chain = WV.rail_f_settings(config, chain_factory=lambda settings: object())
    assert set(with_chain) == {"network", "treasury_fee_address", "fee_price_reader", "fee_source"}
    assert made == [False]  # the chain is made from the file's own settings, not live


def test_linked_cap_forwards_rebuild_kwargs(monkeypatch) -> None:
    from fractions import Fraction

    seen = []
    monkeypatch.setattr(WF, "month_linked_max", lambda *a, **k: Fraction(1, 10))
    monkeypatch.setattr(WV, "verify_month", lambda *a, **k: seen.append(k["rebuild_kwargs"]))
    WV.linked_cap(launch_params(), [_day("2026-12-01")], funded_month_start="2026-12-01", rebuild_kwargs=SETTINGS)
    assert seen == [SETTINGS]


class _Seen(Exception):
    pass


def _catch_linked_cap(monkeypatch, seen):
    def linked_cap(*a, **k):
        seen.append(k["rebuild_kwargs"])
        raise _Seen()
    monkeypatch.setattr(WV, "linked_cap", linked_cap)


def test_build_proposal_forwards_rebuild_kwargs(monkeypatch) -> None:
    seen = []
    _catch_linked_cap(monkeypatch, seen)
    with pytest.raises(_Seen):
        WV.build_proposal("p", [], 0, "2026-12-31T00:00:00Z", "2027-01-07T00:00:00Z", "opener",
                          month_evidence=[], funded_month_start="2026-12-01", rebuild_kwargs=SETTINGS)
    assert seen == [SETTINGS]


def test_count_forwards_rebuild_kwargs(monkeypatch) -> None:
    seen = []
    _catch_linked_cap(monkeypatch, seen)
    with pytest.raises(_Seen):
        WV.count({"funded_month_start": "2026-12-01"}, [], {}, {}, False, graduations={}, month_evidence=[],
                 rebuild_kwargs=SETTINGS)
    assert seen == [SETTINGS]


# ---------------------------------------------------------------- FIX 1: REAL rebuild (no stub)
# These use the real pipeline.rebuild + fee_reader on an honest Rail F day (tests/test_v31_railf.py helpers).
# They need the real SDK (roa.common.keys -> bittensor.sp_core): they run in the full venv, NOT on the import shim.
def test_real_rail_f_day_verifies_with_settings_and_is_refused_without(tmp_path) -> None:
    from test_v31_railf import _honest, _pins

    _, _, _, source, inputs = _honest(tmp_path)
    evidence = PL.run_epoch(inputs).evidence
    WV.verify_month(launch_params(), [evidence], rebuild_kwargs=_pins(source))
    with pytest.raises(WF.WelfareError, match="REFUSED"):
        WV.verify_month(launch_params(), [evidence])


def test_real_rail_f_day_refused_with_another_treasury(tmp_path) -> None:
    from roa.common.testing import throwaway_keypair
    from test_v31_railf import _honest, _pins

    _, _, _, source, inputs = _honest(tmp_path)
    evidence = PL.run_epoch(inputs).evidence
    pins = {**_pins(source), "treasury_fee_address": throwaway_keypair().ss58_address}
    with pytest.raises(WF.WelfareError, match="REFUSED"):
        WV.verify_month(launch_params(), [evidence], rebuild_kwargs=pins)


# ---------------------------------------------------------------- FIX 2
def _month():
    return [_day("2026-12-02", {"job-b": {"ok": True, "tx_hash": "0xbb"}}),
            _day("2026-12-01", {"job-a": {"ok": True, "tx_hash": "0xaa"}})]


def _stub_month(monkeypatch, calls):
    from fractions import Fraction

    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    # reads its input like the real one does (iterates it), so a generator would be used up here
    monkeypatch.setattr(WF, "month_linked_max", lambda evidence, **k: [*evidence] and Fraction(1, 10))


def test_a_generator_through_linked_cap_rebuilds_every_day(monkeypatch) -> None:
    calls = []
    _stub_month(monkeypatch, calls)
    as_list = WV.linked_cap(launch_params(), _month(), funded_month_start="2026-12-01", rebuild_kwargs=SETTINGS)
    list_days = [d for d, _ in calls]
    calls.clear()
    as_gen = WV.linked_cap(launch_params(), (d for d in _month()), funded_month_start="2026-12-01",
                           rebuild_kwargs=SETTINGS)
    assert [d for d, _ in calls] == list_days == ["2026-12-01", "2026-12-02"]
    assert as_gen == as_list


def _proposal(month):
    return WV.build_proposal("p", [], 0, "2026-12-31T00:00:00Z", "2027-01-07T00:00:00Z", "opener",
                             month_evidence=month, funded_month_start="2026-12-01", rebuild_kwargs=SETTINGS)


def test_a_generator_through_build_proposal_matches_the_list(monkeypatch) -> None:
    calls = []
    _stub_month(monkeypatch, calls)
    from_list = _proposal(_month())
    calls.clear()
    from_gen = _proposal(d for d in _month())
    assert [d for d, _ in calls] == ["2026-12-01", "2026-12-02"]
    assert from_gen == from_list
    assert from_gen["funded_month_evidence_sha256"] == WV.month_evidence_sha256(_month())


def test_a_generator_through_count_matches_the_list(monkeypatch) -> None:
    calls = []
    _stub_month(monkeypatch, calls)
    proposal = _proposal(_month())

    def run(month):
        return WV.count(proposal, [], {}, {}, False, graduations={}, month_evidence=month, rebuild_kwargs=SETTINGS)

    calls.clear()
    from_list = run(_month())
    calls.clear()
    from_gen = run(d for d in _month())
    assert [d for d, _ in calls] == ["2026-12-01", "2026-12-02"]
    assert from_gen == from_list


@pytest.mark.parametrize("bad", [[("network", "test")], "network", 7])
def test_a_rebuild_kwargs_that_is_not_a_mapping_is_refused(monkeypatch, bad) -> None:
    calls = []
    monkeypatch.setattr(PL, "rebuild", _fake_rebuild(calls))
    with pytest.raises(WF.WelfareError, match="REFUSED: rebuild_kwargs is not a mapping"):
        WV.verify_month(launch_params(), [_day("2026-12-01")], rebuild_kwargs=bad)
    assert calls == []
