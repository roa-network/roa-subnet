"""N21-T: the start-call gate needs both N21 records (tax-finding hash + signed-acceptance hash)."""
import copy

import pytest

from roa.economy import launch as L

HARD = {"G1.19": {"result": "PASS", "evidence_sha256": "ab" * 32},
        "G1.22": {"result": "PASS", "evidence_sha256": "cd" * 32}}
TAX = {"sha256": "1" * 64}
ACC = {"sha256": "2" * 64, "yearly_amount_alpha": 394200,
       "yearly_amount_usd_micro": 1_000_000, "usd_value_on": "2026-11-20"}
DAY = "2026-11-22"


def gates(tax=TAX, acc=ACC):
    g = copy.deepcopy(HARD)
    if tax is not None:
        g[L.START_RECORD_TAX_FINDING] = copy.deepcopy(tax)
    if acc is not None:
        g[L.START_RECORD_ACCEPTANCE] = copy.deepcopy(acc)
    return g


def gate(g, today=DAY):
    return L.start_call_gate(netuid=615, burn_uid=0, owner_uid=0, permit_uids=[0], stored_row={0: 65535},
                             recycle_or_burn="Burn", gates=g, today=today)


def refused(g, today=DAY):
    out = gate(g, today)
    assert out["ok"] is False
    assert any(p.startswith("N21:") for p in out["problems"])
    return out


def test_passes_with_both_valid_records():
    out = gate(gates())
    assert out["ok"] is True and out["problems"] == []


def test_refuses_with_no_records():
    refused(gates(tax=None, acc=None))


def test_refuses_with_only_tax_finding():
    refused(gates(acc=None))


def test_refuses_with_only_acceptance():
    refused(gates(tax=None))


def test_refuses_equal_hashes():
    out = refused(gates(acc={**ACC, "sha256": TAX["sha256"]}))
    assert any("two different hashes" in p for p in out["problems"])


@pytest.mark.parametrize("bad", ["A" * 64, "1" * 63, "1" * 65, "g" * 64, "", None, 123])
@pytest.mark.parametrize("which", ["tax", "acc"])
def test_refuses_bad_hash_format(bad, which):
    if which == "tax":
        refused(gates(tax={"sha256": bad}))
    else:
        refused(gates(acc={**ACC, "sha256": bad}))


@pytest.mark.parametrize("amount", [0, -1, None, "394200", True, 394200.0])
def test_refuses_bad_yearly_amount_alpha(amount):
    out = refused(gates(acc={**ACC, "yearly_amount_alpha": amount}))
    assert any("yearly_amount_alpha" in p for p in out["problems"])


@pytest.mark.parametrize("usd", [0, -5, None, "1000000", True])
def test_refuses_bad_usd_micro(usd):
    out = refused(gates(acc={**ACC, "yearly_amount_usd_micro": usd}))
    assert any("yearly_amount_usd_micro" in p for p in out["problems"])


@pytest.mark.parametrize("on", [None, "", "2026-13-01", "2026-02-30", "20-11-2026", "2026/11/20", 20261120])
def test_refuses_missing_or_invalid_usd_value_on(on):
    acc = dict(ACC)
    if on is None:
        acc.pop("usd_value_on")
    else:
        acc["usd_value_on"] = on
    out = refused(gates(acc=acc))
    assert any("usd_value_on" in p for p in out["problems"])


def test_refuses_usd_value_on_after_start_call_day():
    out = refused(gates(acc={**ACC, "usd_value_on": "2026-11-23"}))
    assert any("future" in p for p in out["problems"])


def test_usd_value_on_same_day_passes():
    assert gate(gates(acc={**ACC, "usd_value_on": DAY}))["ok"] is True


def test_finding_without_today_is_refused():
    """Without today= the start record is refused, so the future-day check cannot be skipped."""
    # today is required: without it the gate refuses (a 2099 day used to pass)
    assert gate(gates(acc={**ACC, "usd_value_on": "2099-01-01"}), today=None)["ok"] is False
    assert gate(gates(), today=None)["ok"] is False
