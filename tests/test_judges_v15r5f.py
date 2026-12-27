"""Judges v15r5f (fix round after the test host runs of v15r5e, 2026-11-24; an owner ruling an owner ruling an owner ruling
an owner ruling an owner ruling an owner ruling an owner ruling an owner ruling an owner ruling).

REC4 (an owner ruling). The Council signer settings are REQUIRED on every network except local testing, and a start
     without them is refused OUTRIGHT. v15r5e refused only a LIVE marketplace and a market-wired 'serve'; a
     marketplace that named testnet without being live started and refused each decision, and a bare 'serve' (no
     network file) started and refused each request. Now: a marketplace on a named network other than "local" does
     not start without the signer, live or not; 'serve' does not start without --network-config; the one exception
     is local testing, read from the network file itself (network "local", given alone: no market is wired).
M10933 (an owner ruling; an owner ruling; boundary of an owner ruling O-G1a). The 72-hour limit of a person's signed decision is checked
     BOTH when the decision is recorded AND when it is used to move money: 71:59:59 is used, EXACTLY 72 hours is
     refused, and so is a decision dated in the future at the time of use. A decision that lapsed unused is
     replaced by a NEW signed decision (same hold); both records replay. Replay refuses a journal (or a ledger)
     that moved money on a decision the live rule would have refused.
REC2 (an owner ruling). config/networks/test.json keeps its placeholder note until the operator has made the testnet-only
     key: with the placeholder every start on testnet is refused (marketplace live or not, and the service).

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5f_keep_* FAILS on the v15r5e code, on what the code DOES (one says in its docstring
  that it fails on a text only; a parametrized test may have single cases that v15r5e passes: said in its docstring).
  No test of this file reads a NEW name of the product at import time: every new text and key is written out here,
  so on v15r5e the file is collected and each test fails for itself;
- test_v15r5f_keep_* guard what v15r5e already did and must keep doing. They are no must-fail evidence.
Real files and real restarts, with the helpers of test_judges_v15r5e.py / _v15r5.py / _v15_s1c.py."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

import test_judges_v15_s1c as s1c
import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.economy import networks as NW
from roa.judges import __main__ as cli

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file
configured = r5.configured  # every marketplace of a test that asks for it starts with r5.PERSON as its decision signer

ROOT = Path(__file__).resolve().parent.parent
#: the texts and the Desk-file key of v15r5f, written out (see the module docstring)
NEEDED = "a marketplace on a network other than local testing refuses to start without the Council signer of its network"
SERVE_REFUSED = "'serve' does not start without --network-config"
LOCAL_ONLY = "LOCAL TESTING ONLY"
ALONE = "only a local network file may come alone"
UNUSABLE = "the person's decision on this held job cannot be used to move money"
LAPSED_KEY = "hold_lapsed"
MONTH_CAP = "the attached ledgers' month caps add up to more than the run's hard ceiling"
#: r5.DECIDED is 2026-11-23T12:00:00Z (the decisions' signed time); r5._held leaves the clock at 12:30 that day
ACCEPTED_AT = "2026-11-23T12:30:00Z"
BEFORE_LAST = "2026-11-26T11:00:00Z"  # 71 hours after the decision was signed (a restart here: a fresh process)
USE_LAST = "2026-11-26T11:59:59Z"     # 71:59:59 after it: the last second it can be used
USE_MARK = "2026-11-26T12:00:00Z"     # EXACTLY 72 hours after it: refused
LONG_AFTER = "2026-11-30T00:00:00Z"


def _files(host):
    return [path for path in (host.ledger, host.desk, host.journal) if path.exists()]


def _stand_ins(monkeypatch):
    """The service, the adapters, the round source and the server are stand-ins (as in the v15r5e attach test): these
    tests are about WHETHER serve starts and what it hands to create_app. The schedule, the spend ledger and the run
    guard are the real ones."""
    from roa.judges import adapters, gateway, service

    seen: dict = {}
    monkeypatch.delenv("ROA_JUDGE_SCHEDULE", raising=False)
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **settings: seen.update(ran=app)))
    monkeypatch.setattr(gateway, "create_app", lambda judge_service, **settings: seen.update(settings) or "APP")
    monkeypatch.setattr(service, "JudgeService", lambda *args, **settings: object())
    monkeypatch.setattr(adapters, "default_adapters", lambda **settings: {})
    monkeypatch.setattr(cli, "serve_round_source", lambda environ, roa_keys_only=False: object())
    monkeypatch.setattr(cli, "environ_with_key_files", lambda *args, **settings: {})
    return seen


def _serve(folder, *more, month=True):
    """A 'serve' command line a guarded gateway can start with: the run guard's hard ceiling (USD 10) and a spend
    ledger whose month cap fits under it (month=False leaves the ledger at its default month cap)."""
    caps = ["--month-usd", "10", "--day-usd", "10"] if month else []
    return ["serve", "--db", str(folder / "spend.sqlite"), "--gateway-hotkey", throwaway_keypair().ss58_address,
            "--trusted-caller", throwaway_keypair().ss58_address, *caps,
            "--run-hard-usd", "10", "--run-abort-usd", "8", "--run-headroom-usd", "2",
            "--run-state", str(folder / "guard.db"), *more]


# ================================================================ REC4 (an owner ruling): the marketplace

def test_v15r5f_rec4_a_marketplace_on_a_named_network_does_not_start_without_the_council_signer(tmp_path):
    """v15r5e started a marketplace that named testnet and was not live with no signer at all, and then refused every
    decision. Now the start itself is refused, before any file is read, locked or written."""
    host = s1c.Host(tmp_path)
    for network in ("test", "some-other-network"):
        with pytest.raises(M.MarketError, match=NEEDED) as caught:
            host.boot(network=network)
        text = str(caught.value)
        assert not isinstance(caught.value, M.MarketStopped) and "council_signer" in text and "#10916" in text
        assert _files(host) == [] and not (tmp_path / ("journal.jsonl" + M.WRITER_LOCK_SUFFIX)).exists()
    w = host.boot(network="test", **r5e._signer())
    assert w.market._hold_signer == r5.PERSON.ss58_address and not w.market._live and host.journal.exists()


def test_v15r5f_keep_local_testing_starts_without_a_signer_and_a_live_marketplace_never_does(tmp_path):
    """The exception is local testing ONLY: network "local", or no network named (a library object, as every older
    test builds it). 'live' is the strict mode on every network: it keeps the v15r5e gate, also on the local one."""
    for name, network in (("a", None), ("b", "local")):
        (tmp_path / name).mkdir()
        w = s1c.Host(tmp_path / name).boot(network=network)
        assert w.market._hold_signer is None and w.market._hold_key_type is None and not w.market._live
    (tmp_path / "c").mkdir()
    host = s1c.Host(tmp_path / "c")
    with pytest.raises(M.MarketError, match=r5e.GATE):
        host.boot(**r5e.LIVE, network="local")
    assert _files(host) == []


# ================================================================ REC4 (an owner ruling): the service

def test_v15r5f_rec4_serve_does_not_start_without_a_network_file(tmp_path, monkeypatch, capsys):
    """v15r5e started a bare 'serve' (market=None) and refused each POST /v1/judge. Now the start is refused first:
    no spend ledger, no run guard file, no server."""
    seen = _stand_ins(monkeypatch)
    code = cli.main(_serve(tmp_path))
    err = capsys.readouterr().err
    assert code == 1, "a bare 'serve' started"
    assert "ran" not in seen and not (tmp_path / "spend.sqlite").exists() and not (tmp_path / "guard.db").exists()
    assert SERVE_REFUSED in err and "#10916" in err and "except local testing" in err


def test_v15r5f_rec4_serve_starts_for_local_testing_on_the_local_network_file_alone(tmp_path, monkeypatch, capsys):
    """Local testing is read from the network file (network "local"), never claimed by a flag: the shipped local file,
    given alone, starts a gateway with NO market (every POST /v1/judge refused) and says so. (v15r5e refused the
    network file without the Desk file on every network.)"""
    seen = _stand_ins(monkeypatch)
    code = cli.main(_serve(tmp_path, "--network-config", str(NW.default_config_path("local", ROOT))))
    err = capsys.readouterr().err
    assert code == 0, err
    assert seen["ran"] == "APP" and seen["market"] is None and LOCAL_ONLY in err


def test_v15r5f_rec4_serve_takes_no_other_network_file_alone(tmp_path, monkeypatch, capsys):
    """Testnet and mainnet: the two flags go together and the signer is required. (v15r5e refused these two starts as
    well: on v15r5e this test fails on the new text only.)"""
    seen = _stand_ins(monkeypatch)
    named = r5e._network_file(tmp_path, council_signer=r5.PERSON.ss58_address, council_signer_key_type="sr25519")
    for number, path in enumerate((named, NW.default_config_path("finney", ROOT))):
        folder = tmp_path / str(number)
        folder.mkdir()
        assert cli.main(_serve(folder, "--network-config", str(path))) == 1
        err = capsys.readouterr().err
        assert "given together" in err and ALONE in err
        assert "ran" not in seen and not (folder / "spend.sqlite").exists()


def test_v15r5f_keep_serve_refuses_a_run_guard_below_the_month_cap_of_its_ledger(tmp_path, monkeypatch, capsys):
    """The money rule that made test_v15r5e_ma_serve_attaches_the_market_record_source fail on the test host (v15r5e, three
    runs): a run guard with a USD 10 hard ceiling does not attach a spend ledger whose month cap is the default
    USD 300. serve answers 1 and starts no server. The product was right; that test's command line lacked
    --month-usd / --day-usd (fixed there). Kept here so the cause stays written down as a test.

    v15r5h (the ONE change of this test): a market-wired 'serve' now needs --roa-keys-only and a pinned models file
    BEFORE any store is opened (audit V15R5G review High 2), so the command line gives them (a models file and its real
    sha256). The refusal under test is unchanged: it still comes from the run guard, at attach."""
    import hashlib

    seen = _stand_ins(monkeypatch)
    network = r5e._network_file(tmp_path, council_signer=r5.PERSON.ss58_address, council_signer_key_type="sr25519")
    models = tmp_path / "models.json"
    models.write_bytes(b"{}")
    wired = ["--network-config", str(network), "--market-desk-file", str(tmp_path / "desk.json"), "--roa-keys-only",
             "--models", str(models), "--models-sha256", hashlib.sha256(b"{}").hexdigest()]
    assert cli.main(_serve(tmp_path, *wired, month=False)) == 1
    assert MONTH_CAP in capsys.readouterr().err and "ran" not in seen


# ================================================================ REC2 (an owner ruling): the testnet placeholder

def test_v15r5f_rec2_the_testnet_file_keeps_its_placeholder_and_every_start_on_testnet_is_refused(tmp_path, capsys):
    """the operator makes the testnet-only key later and then fills in its PUBLIC address. Until then the shipped testnet
    file names no signer, and nothing starts on testnet: not a live marketplace, not a marketplace that is not live
    (v15r5e started that one), not the service. The note itself is never read as an address."""
    path = NW.default_config_path("test", ROOT)
    raw, parsed = json.loads(path.read_text()), NW.load_config(path)
    assert parsed.network == "test" and parsed.council_signer is None and parsed.council_signer_key_type is None
    assert "council_signer" not in raw and "council_signer_key_type" not in raw
    # FIX-N (an owner ruling one field; FIX-J H-4 moved the note): the placeholder stands under held_lock_signer_placeholder
    assert "held_lock_signer" not in raw and "held_lock_signer_key_type" not in raw
    assert raw["held_lock_signer_placeholder"].startswith("TO FILL")
    with pytest.raises(ConfigError, match=r5e.NO_SIGNER_FILE):
        parsed.hold_decision_settings()
    host = s1c.Host(tmp_path)
    with pytest.raises(M.MarketError, match=NEEDED):
        host.boot(network=parsed.network)  # not live
    with pytest.raises(M.MarketError, match=r5e.GATE):
        host.boot(**r5e.LIVE, network=parsed.network)  # live
    with pytest.raises(M.MarketError, match="the person-decision signer is not a valid address"):
        host.boot(network=parsed.network, hold_decision_signer=raw["held_lock_signer_placeholder"],
                  hold_decision_key_type="sr25519")
    assert _files(host) == []
    db = tmp_path / "spend.sqlite"
    base = ["serve", "--db", str(db), "--gateway-hotkey", throwaway_keypair().ss58_address,
            "--trusted-caller", throwaway_keypair().ss58_address, "--network-config", str(path)]
    import hashlib

    models = tmp_path / "models.json"
    models.write_bytes(b"{}")
    # FIX-N: a market-wired 'serve' needs --roa-keys-only and a pinned models file first (v15r5h); then the signer gate
    assert cli.main(base + ["--market-desk-file", str(tmp_path / "desk.json"), "--roa-keys-only", "--models",
                            str(models), "--models-sha256", hashlib.sha256(b"{}").hexdigest()]) == 1
    assert r5e.NO_SIGNER_FILE in capsys.readouterr().err and not db.exists()
    assert cli.main(base) == 1
    assert "given together" in capsys.readouterr().err and not db.exists()


# ================================================================ M10933 (an owner ruling): the 72 hours, also at the time of use

@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
@pytest.mark.parametrize("when, used", [(USE_LAST, True),      # 71:59:59 after the decision was signed
                                        (USE_MARK, False),     # EXACTLY 72 hours: refused
                                        (LONG_AFTER, False)])  # long after
def test_v15r5f_m10933_a_decision_moves_money_only_while_it_is_less_than_72_hours_old(tmp_path, monkeypatch, configured,
                                                                                       outcome, when, used):
    """Owner ruling, boundary of an owner ruling O-G1a. The decision was accepted in time (30 minutes after it was
    signed); v15r5e then paid or refunded on it at ANY later time. (The two cases at 71:59:59 are what the rule
    allows: v15r5e passes them too.)"""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], outcome))
    w = host.restart(w, when)  # a fresh process at the time of use: the decision record replays as it was accepted
    m = w.market
    head, units = w.ledger.head_hash(), len(host.units())
    done = M.STATUS_REFUNDED if outcome == M.HOLD_REFUND else M.STATUS_SETTLED
    if used:
        assert (m.settle("k") is None) == (outcome == M.HOLD_REFUND)
        assert m.status("k") == done and w.ledger.head_hash() != head
        assert host.restart(w, when).market.status("k") == done  # replay takes a closure at 71:59:59
    else:
        with pytest.raises(M.MarketError, match=UNUSABLE) as caught:
            m.settle("k")
        text = str(caught.value)
        assert not isinstance(caught.value, M.MarketStopped) and "too old" in text and "#10933" in text
        assert "a new decision must be signed" in text and "from 2026-11-26T12:00:00Z" in text
        # nothing moved, nothing was written, and the job is listed for a new decision
        assert w.ledger.head_hash() == head and len(host.units()) == units
        assert m.status("k") == M.STATUS_ACCEPTED and m.settled_jobs() == []
        assert [(item["job_id"], item["outcome"], item["decided_utc"]) for item in m.hold_decisions_lapsed()] == [
            ("k", outcome, r5.DECIDED)]


def test_v15r5f_m10933_a_lapsed_decision_is_replaced_by_a_new_signed_decision_and_both_records_replay(tmp_path, monkeypatch, configured):
    """A decision that was not used in time moves nothing, and the job does not stay stuck: the person signs a NEW
    decision on the same hold. One-shot stays one-shot while the first decision can still be used, and the old record
    itself is never taken again. v15r5e paid on the 72-hour-old decision.

    v15r5h (an owner ruling; the ONE change of this test, nothing removed or loosened): the new decision is
    RECORDED as replacing the old one, so its signed record names the lapsed record (replaces_sha256). The test's
    second record now carries that field; as written in v15r5f it did not, and v15r5h refuses such a record."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    first = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    m.apply_hold_decision(first)
    w.clock.now = USE_LAST  # the first decision can still be used: no second one is taken
    with pytest.raises(M.MarketError, match=r5.ONCE):
        m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=USE_LAST))
    w.clock.now = USE_MARK  # EXACTLY 72 hours: it has lapsed
    with pytest.raises(M.MarketError, match=UNUSABLE):
        m.settle("k")
    with pytest.raises(M.MarketError, match="the decision is too old"):
        m.apply_hold_decision(first)  # the lapsed record itself is not a new decision
    assert m._jobs["k"].hold_outcome == M.HOLD_PAY and m._jobs["k"].hold_decided_utc == r5.DECIDED
    second = r5._decision("k", m._jobs["k"], M.HOLD_PAY, decided=USE_MARK, replaces_sha256=first["payload_sha256"])
    assert second["payload_sha256"] != first["payload_sha256"]
    m.apply_hold_decision(second)
    job = m._jobs["k"]
    assert job.hold_outcome == M.HOLD_PAY and job.hold_decided_utc == USE_MARK and m.hold_decisions_lapsed() == []
    lane = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert lane[M.HOLD_DECISION_KEY] == second["payload_sha256"] and lane[M.HOLD_ACCEPTED_KEY] == USE_MARK
    assert lane[LAPSED_KEY] == {first["payload_sha256"]: ACCEPTED_AT}  # the first record's own acceptance is kept
    with pytest.raises(M.MarketError, match=r5.ONCE):
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_REFUND, decided=USE_MARK))  # the new one is one-shot too
    w = host.restart(w, USE_MARK)  # both decision records replay, each against its own acceptance time
    m = w.market
    assert m._jobs["k"].hold_outcome == M.HOLD_PAY and m._jobs["k"].hold_decided_utc == USE_MARK
    settled = m.settle("k")  # the new decision is used at once
    assert settled is not None and m.status("k") == M.STATUS_SETTLED
    good = host.files()
    # the Desk file without the first record's acceptance: the journal's first decision has no anchor any more
    raw = json.loads(good[1])
    del raw[M.JOB_LANES_KEY]["k"][LAPSED_KEY]
    # v15r5p: since v15r5o a lapsed PAY decision also keeps its plan under its record's hash (hold_lapsed_pay_plan);
    # that plan belongs to the lapsed acceptance and goes with it (a plan left without its acceptance is a malformed
    # Desk file, refused as such: test_judges_v15r5p.py). Nothing else of this test changed.
    raw[M.JOB_LANES_KEY]["k"].pop("hold_lapsed_pay_plan", None)
    host.files(good[0], json.dumps(raw).encode(), good[2])
    host.refused("belongs to another decision record", now="2026-11-26T13:00:00Z")
    host.files(*good)
    assert host.boot("2026-11-26T13:00:00Z").market.status("k") == M.STATUS_SETTLED


def test_v15r5f_m10933_a_decision_dated_in_the_future_at_the_time_of_use_moves_nothing(tmp_path, monkeypatch, configured):
    """The decision was signed at 12:00 and accepted at 12:30; then the clock reads 11:00 (it went back). v15r5e paid
    on a decision that, by the clock of the payment, had not been signed yet."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.clock.now = "2026-11-25T12:30:00Z"  # after the 72 hours of the notice: only the decision is in the way
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY, decided="2026-11-25T12:00:00Z"))
    w = host.restart(w, "2026-11-25T12:30:00Z")  # a fresh process (a held job that is decided: nothing to report)
    m = w.market
    head, units = w.ledger.head_hash(), len(host.units())
    w.clock.now = "2026-11-25T11:00:00Z"
    with pytest.raises(M.MarketError, match=UNUSABLE) as caught:
        m.settle("k")
    assert "dated in the future at the time of use" in str(caught.value)
    assert w.ledger.head_hash() == head and len(host.units()) == units and m.status("k") == M.STATUS_ACCEPTED
    assert m.hold_decisions_lapsed() == []  # not lapsed: it is used once the clock is right again
    w.clock.now = "2026-11-25T12:45:00Z"
    assert m.settle("k") is not None and m.status("k") == M.STATUS_SETTLED


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5f_m10933_replay_refuses_a_journal_that_moves_money_on_a_decision_72_hours_old(tmp_path, monkeypatch, configured, outcome):
    """A market WITHOUT the rule (what v15r5e was) pays or refunds on a decision at exactly 72 hours. No live path of
    v15r5f writes such a closing record; the start on that journal stops at it."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], outcome))
    w = host.restart(w, BEFORE_LAST)
    w.clock.now = USE_MARK
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_decision_use_problem", staticmethod(lambda job, when: None), raising=False)
        assert (w.market.settle("k") is None) == (outcome == M.HOLD_REFUND)  # the market without the rule
    text = host.refused(UNUSABLE, now="2026-11-26T13:00:00Z")
    assert "replay STOPPED at" in text and "too old" in text and "a person must review" in text
    assert f"the journal {'refunds' if outcome == M.HOLD_REFUND else 'settles'} this job at {USE_MARK}" in text


def test_v15r5f_m10933_replay_adopts_no_ledger_only_closure_on_a_decision_72_hours_old(tmp_path, monkeypatch, configured):
    """The escrow ledger alone closed the decided job (no closing record anywhere) at exactly 72 hours after the
    decision was signed, with the closure the person signed. v15r5e closed the job from the ledger with a note."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY))
    w = host.restart(w, USE_MARK)
    job = w.market._jobs["k"]
    w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    w.ledger.save(host.ledger)  # the ledger FILE took the closure; the Desk file and the journal took nothing
    text = host.refused("the escrow ledger closed this job at", now="2026-11-26T13:00:00Z")
    assert UNUSABLE in text and "too old" in text
