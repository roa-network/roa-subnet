"""Judges v15r5e (fix round of audit V15R5D of review, 2026-11-24; an owner ruling an owner ruling an owner ruling
an owner ruling an owner ruling an owner ruling an owner ruling).

MA / review-High (an owner ruling). Each network file names its Council signer (council_signer + key type): the one
     signer of a person's decision on a held job. A LIVE marketplace does not start without it, and neither does a
     market-wired judge gateway ('serve' with --network-config and --market-desk-file); 'serve' attaches the market's
     read-only record source. A signer is a real address with a known key type and never the Desk's own account.
M2 / review L-2 (an owner ruling). The acceptance time of a decision stays in the Desk file after the job is paid or refunded,
     bound to the very decision record; replay REQUIRES it (journal and pending copy alike) and measures every time
     against it, never against the clock of the restart.
L-3. A decision is never written over a signed record that still waits for its journal unit.
M3. A ledger-only closure of a decided job must be the closure the person signed (pay = settle, refund = refund; a
     reopened job is not closed from the ledger before its fresh verdict).
M4 / M-B (an owner ruling). A Rail F job whose verdict refuses the delivery and a seeded task with NO passing
     result (its drawn results all failed, OR it has no drawn result) take REOPEN ONLY: no pay, no refund, no money
     moves without a fresh verdict. No result of a held seeded task is marked (live and replay).
L5. The texts say what can be decided, and that the wait after a decision is waiting time only.

Two kinds of test, told apart by name (the convention of test_judges_v15r4.py):
- a test NOT named test_v15r5e_keep_* FAILS on the v15r5d code. Most fail on what the code DOES. The few that can only
  fail on a missing name, a missing command-line flag or a text say so in their docstring; a parametrized test may
  have single cases that v15r5d passes (said in its docstring);
- test_v15r5e_keep_* guard what v15r5d already did and must keep doing. They are no must-fail evidence.
Real files and real restarts, with the helpers of test_judges_v15r5.py / _v15r4.py / _v15r3.py / _v15_s1c.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)

import test_judges_v15_s1c as s1c
import test_judges_v15r3 as r3
import test_judges_v15r4 as r4
import test_judges_v15r5 as r5
from _eco_util import H, NETUID
from roa.common.errors import ConfigError
from roa.common.keys import signer_key_type
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from roa.judges import __main__ as cli

V15R3_RULES = True   # conftest: this file runs with the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: and with the real start gate of a live marketplace (the Council signer)
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file
configured = r5.configured  # every marketplace of a test that asks for it starts with r5.PERSON as its decision signer

ROOT = Path(__file__).resolve().parent.parent
T1 = r4.T1
TOO_LATE = r4.TOO_LATE                 # 2026-11-21T00:00:01Z: the recovery and the notice of every held job here
DECIDE_AT = "2026-11-23T12:30:00Z"     # the clock the decisions are accepted at (r5.DECIDED is 12:00 that day)
# FIX-N (an owner ruling): no mainnet signer constant; the shipped finney file names none (written at deployment)
NO_SIGNER_FILE = "names no Council signer"
GATE = "the live marketplace refuses to start without the Council signer of its network"
REOPEN_ONLY = "this hold takes reopen only"
PAY_REFUSED = "a pay decision applies only to a verdict that pays the supplier"
NO_ANCHOR = "the Desk file holds no acceptance time of this person's decision"
OTHER_RECORD = "belongs to another decision record"
AGAINST_DECISION = "no replay ends a decided job against its signed decision"
NO_MARK = "no further result of it is marked while it is held"
#: everything a LIVE marketplace wants besides its files (which Host.boot gives) and its Council signer
#: FIX-M: + outbox_sink (DEFS fix9 M1: a live marketplace also names where its outbox goes; merged rule, kept)
LIVE = dict(live=True, seed_at_close=lambda job_id, close_utc: b"\x07" * 32, judge_ledger=object(),
            seeded_avg_judge_cost_microusd=1000, funding_edges_of=lambda close_utc: (), outbox_sink=lambda item: True)


def _signer():
    return dict(hold_decision_signer=r5.PERSON.ss58_address, hold_decision_key_type=signer_key_type(r5.PERSON))


def _network(**over):
    """A network file's content (testnet form), as config/networks/test.json has it, with what a test changes."""
    raw = {"schema": NW.CONFIG_SCHEMA, "network": "test", "endpoint": None, "netuid": 300, "validator_hotkey": None,
           "treasury_uid": None, "burn_uid": None, "oversight_address": None, "expect_epoch_consensus": "Null",
           "expect_max_allowed_uids": 2500, "expect_commit_reveal": True, "allow_direct_hotkey": False,
           "params_file": None, "judge_schedule": None, "data_dir": "./data/test"}
    raw.update(over)
    return raw


def _live_network_file(tmp_path, monkeypatch, signer, key_type):
    """FIX-N (DEFS r18h/r18k/r18l, an owner ruling, merged): EVERY live marketplace is built
    from its network file, read by the marketplace itself, from the repo's config/networks folder. The test never
    writes the repo's folder: it points the folder at a test folder (as test_defs_r18l does) holding a local file of
    this subnet that names `signer` in the ONE field (an owner ruling). Returns the start settings (network + file)."""
    local = NW.load_config(NW.default_config_path("local", ROOT))
    config = replace(local, netuid=NETUID, held_lock_signer=signer, held_lock_signer_key_type=key_type)
    folder = tmp_path / "networks"
    folder.mkdir(exist_ok=True)
    path = folder / "local.json"
    path.write_text(json.dumps(config.to_dict()))
    monkeypatch.setattr(M, "NETWORKS_DIR", os.path.realpath(folder))
    return dict(network="local", network_file=str(path))


def _network_file(tmp_path, **over):
    path = tmp_path / "network.json"
    path.write_text(json.dumps(_network(**over)))
    return path


def _hold(host, w, job_id):
    """The verdict of job_id was recovered at TOO_LATE; both parties are told now: the job is HELD. The clock then
    moves to DECIDE_AT."""
    w.market.record_verdict_notice(job_id)
    assert [item["job_id"] for item in w.market.held_for_person()] == [job_id]
    w.clock.now = DECIDE_AT
    return host, w


def _seeded_held(tmp_path, monkeypatch, co=None, mark=3000):
    """Seeded task s (Treasury money, checked by the judges, three drawn suppliers), delivered at T1; the lead's verdict
    (mark) reached the Desk file and never the journal; recovered and told at TOO_LATE: HELD.
    co: None = no drawn result was delivered; "unmarked" = the second drawn supplier delivered, no mark yet;
    a number = that result was marked with it BEFORE the lead's verdict."""
    host, w = s1c._first(tmp_path)
    m = w.market
    m.post_job(w.seed_job("s", 2))
    for name in ("bob", "cy", "dee"):
        m.bid(w.bid(name, "s"))
    names = [w.name_of(address) for address, _share in m.seed_draw("s")]
    j6_applications_closed(w, "s")  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", "s", names[0]))
    w.clock.now = T1
    if co is not None:
        m.seed_codeliver(w.delivery(names[1], "s"))
    m.deliver(w.delivery(names[0], "s"))
    assert m.fix_judge_round("s") == r3.ROUND
    if isinstance(co, int):
        m.seed_coverdict("s", w.addr(names[1]), co, H)
    # FIX-F (an owner ruling, DEFS two keys an owner ruling): the customer's key (the requester's full acceptance) is
    # in before the judges' verdict, so the verdict is the mark that decides the task (a mark alone stays delivered
    # and there would be no recovered first verdict to hold)
    m.accept(w.acceptance("requester", "s"))
    r3._between_the_files(monkeypatch, lambda: m.verdict("s", mark, M.METHOD_JUDGES, H))
    host, w = _hold(host, host.boot(TOO_LATE), "s")
    return host, w, names


def _fee_held(tmp_path, monkeypatch, mark=3000):
    """Rail F job f (fee only: no lock), checked by the judges, awarded by rule at the bid close, delivered at T1; its
    verdict (mark) recovered and told at TOO_LATE: HELD."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "f", ("bob", "cy", "dee"), rail="fee", check=M.CHECK_JUDGES)
    w.clock.now = s1c.CLOSE
    assert w.market.close_bidding() == ["f"]
    w.clock.now = T1
    s1c._deliver(w, "f")
    assert w.market.fix_judge_round("f") == r3.ROUND
    payer_accepts(w, "f")  # FIX-F (an owner ruling): the payer's key first; the verdict is the mark that decides
    r3._between_the_files(monkeypatch, lambda: w.market.verdict("f", mark, M.METHOD_JUDGES, H))
    return _hold(host, host.boot(TOO_LATE), "f")


def _reopen_only(host, w, job_id):
    """What every reopen-only hold must do: pay refused, refund refused, nothing used up, no file and no money moved;
    then reopen is taken, still without any money."""
    m = w.market
    job = m._jobs[job_id]
    units, head = len(host.units()), w.ledger.head_hash()
    with pytest.raises(M.MarketError, match=PAY_REFUSED) as caught:
        m.apply_hold_decision(r5._decision(job_id, job, M.HOLD_PAY))
    assert REOPEN_ONLY + ": decide reopen" in str(caught.value) and "decide refund or reopen" not in str(caught.value)
    with pytest.raises(M.MarketError, match=REOPEN_ONLY):
        m.apply_hold_decision(r5._decision(job_id, job, M.HOLD_REFUND))
    assert job.hold_outcome is None and m.held_for_person() and job_id not in m._pending
    assert len(host.units()) == units and w.ledger.head_hash() == head
    m.apply_hold_decision(r5._decision(job_id, job, M.HOLD_REOPEN))
    assert m.status(job_id) == M.STATUS_REVIEW and job.appealed and m.held_for_person() == []
    assert w.ledger.head_hash() == head and m.settled_jobs() == []  # no money moved
    with pytest.raises(M.MarketError):
        m.settle(job_id)  # it waits for the fresh verdict
    return head


# ================================================================ MA / review-High: the Council signer of each network

def test_v15r5e_ma_a_live_marketplace_does_not_start_without_the_council_signer_of_its_network(tmp_path, monkeypatch):
    """Owner ruling. v15r5d started a live marketplace with no signer at all (every decision refused for
    good: a held job could never end). Now the start is refused before any file is read, locked or written, and the
    two settings come from the network file."""
    host = s1c.Host(tmp_path)
    for start in (LIVE, {**{name: value for name, value in LIVE.items() if name != "live"}, "network": "finney"}):
        with pytest.raises(M.MarketError, match=GATE) as caught:
            host.boot(**start)
        assert not isinstance(caught.value, M.MarketStopped) and "council_signer" in str(caught.value)
        assert not any(path.exists() for path in (host.ledger, host.desk, host.journal))
        assert not (tmp_path / ("journal.jsonl" + M.WRITER_LOCK_SUFFIX)).exists()
    # FIX-N: the signer comes with its network file (DEFS r18h: a live start without its file is refused)
    w = host.boot(**LIVE, **_signer(), **_live_network_file(tmp_path, monkeypatch, r5.PERSON.ss58_address,
                                                            signer_key_type(r5.PERSON)))
    assert w.market._hold_signer == r5.PERSON.ss58_address and w.market._hold_key_type == signer_key_type(r5.PERSON)
    assert host.journal.exists()


def test_v15r5e_ma_the_signer_is_a_real_address_with_a_known_key_type(tmp_path):
    """Audit V15R5D review High. v15r5d took any non-empty text as the signer and any text as its key type."""
    host = s1c.Host(tmp_path)
    for wrong, text in ((dict(hold_decision_signer="not-an-address", hold_decision_key_type="sr25519"),
                         "the person-decision signer is not a valid address"),
                        (dict(hold_decision_signer=r5.PERSON.ss58_address, hold_decision_key_type="rsa4096"),
                         "the person-decision key type is sr25519 or ed25519")):
        with pytest.raises(M.MarketError, match=text):
            host.boot(**wrong)
        assert not host.journal.exists() and not host.desk.exists()


def test_v15r5e_keep_a_marketplace_that_is_not_live_starts_without_a_signer_and_refuses_every_decision(tmp_path):
    w = s1c.Host(tmp_path).boot()
    assert w.market._hold_signer is None and w.market._hold_key_type is None and not w.market._live


def test_v15r5e_ma_the_shipped_network_files_name_the_council_signer_or_refuse_the_start():
    """Owner ruling (ONE field: held_lock_signer + held_lock_signer_key_type) and an owner ruling: the
    mainnet file names NO signer (fail closed): the address is written at deployment, on the owner's exact word,
    after the coldkey swap; until then nothing funded starts on finney. The testnet file carries a placeholder note
    and refuses. The local file names the public local development key (FIX-H). (On v15r5d this fails on a missing
    name: a network file had no such field.)"""
    path = NW.default_config_path("finney", ROOT)
    finney, raw = NW.load_config(path), json.loads(path.read_text())
    assert finney.council_signer is None and finney.council_signer_key_type is None
    assert not any(name.startswith(("held_lock_signer", "council_signer")) for name in raw)  # no signer, no note
    assert finney.council_signer_problems() != [] and "held_lock_signer" not in finney.to_dict()
    with pytest.raises(ConfigError, match=NO_SIGNER_FILE):
        finney.hold_decision_settings()
    path = NW.default_config_path("test", ROOT)
    parsed = NW.load_config(path)
    assert parsed.council_signer is None and parsed.council_signer_key_type is None
    assert "held_lock_signer" not in parsed.to_dict() and "council_signer" not in parsed.to_dict()
    assert "TO FILL" in json.loads(path.read_text())["held_lock_signer_placeholder"]
    with pytest.raises(ConfigError, match=NO_SIGNER_FILE):
        parsed.hold_decision_settings()
    local = NW.load_config(NW.default_config_path("local", ROOT))
    assert local.council_signer is not None and local.council_signer_key_type == "sr25519"
    assert local.hold_decision_settings() == {"hold_decision_signer": local.held_lock_signer,
                                              "hold_decision_key_type": "sr25519"}


def test_v15r5e_ma_a_network_file_is_strict_about_its_council_signer():
    """(On v15r5d every case fails on 'unknown names in the network configuration': the fields did not exist.)"""
    person, hotkey = r5.PERSON.ss58_address, throwaway_keypair().ss58_address
    parsed = NW.parse_config(_network(council_signer=person, council_signer_key_type="sr25519"))
    assert parsed.hold_decision_settings() == {"hold_decision_signer": person, "hold_decision_key_type": "sr25519"}
    assert NW.parse_config(parsed.to_dict()) == parsed and parsed.to_dict()["held_lock_signer_key_type"] == "sr25519"  # FIX-N: an owner ruling one field
    with pytest.raises(ConfigError, match="the Desk's own account"):
        parsed.hold_decision_settings(person)  # the Desk that would start on this file IS the signer: refused
    assert parsed.hold_decision_settings(hotkey)["hold_decision_signer"] == person
    for change, text in (({"council_signer": person}, "given together"),
                         ({"council_signer_key_type": "sr25519"}, "given together"),
                         ({"council_signer": "not-an-address", "council_signer_key_type": "sr25519"}, "council_signer is not a valid address"),
                         ({"council_signer": person, "council_signer_key_type": "rsa4096"}, "council_signer_key_type is sr25519 or ed25519"),
                         ({"council_signer": hotkey, "council_signer_key_type": "sr25519", "validator_hotkey": hotkey},
                          "the Council signer and the validator hotkey must be different keys"),
                         ({"council_signer": hotkey, "council_signer_key_type": "sr25519", "penalty_record_key": hotkey},
                          "the Council signer and the penalty record key must be different keys"),
                         ({"council_signer_placeholder": 7}, "council_signer_placeholder is a note"),
                         ({"network": "finney", "expect_commit_reveal": False, "council_signer_placeholder": "later"},
                          "a placeholder is for testnet/local only")):
        with pytest.raises(ConfigError, match=text):
            NW.parse_config(_network(**change))
    assert NW.parse_config(_network(council_signer_placeholder="TO FILL")).council_signer is None  # a note is no address


def test_v15r5e_ma_a_live_marketplace_starts_with_the_settings_of_its_network_file(tmp_path, monkeypatch):
    """The path a validator takes: the network file gives the two settings, checked against the Desk's own address."""
    host = s1c.Host(tmp_path)
    desk = s1c._key("desk").ss58_address
    config = NW.parse_config(_network(council_signer=r5.PERSON.ss58_address, council_signer_key_type=signer_key_type(r5.PERSON)))
    # FIX-N (DEFS r18h, merged): the live start reads the network file itself (the same signer, in the one field)
    w = host.boot(**LIVE, **config.hold_decision_settings(desk),
                  **_live_network_file(tmp_path, monkeypatch, r5.PERSON.ss58_address, signer_key_type(r5.PERSON)))
    assert w.market._hold_signer == r5.PERSON.ss58_address and w.market._live
    with pytest.raises(ConfigError, match=NO_SIGNER_FILE):
        NW.parse_config(_network()).hold_decision_settings(desk)


def test_v15r5e_ma_serve_refuses_a_market_wired_start_on_a_network_file_without_a_council_signer(tmp_path, capsys):
    """Owner ruling, the service side. Refused FIRST: the spend ledger file is never made. (On v15r5d this
    fails on the command line: 'serve' had no --network-config / --market-desk-file.)"""
    gateway, caller = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    db = tmp_path / "spend.sqlite"
    base = ["serve", "--db", str(db), "--gateway-hotkey", gateway, "--trusted-caller", caller]
    desk = str(tmp_path / "desk.json")
    # FIX-N: a market-wired 'serve' first needs --roa-keys-only and a pinned models file (v15r5h, merged); with them
    # the refusal under test is reached. an owner ruling: the mainnet file names no signer, so it refuses too; the local
    # file names the public local dev key (FIX-H) and is no longer a no-signer file
    models = tmp_path / "models.json"
    models.write_bytes(b"{}")
    keys_only = ["--roa-keys-only", "--models", str(models), "--models-sha256", hashlib.sha256(b"{}").hexdigest()]
    for network in ("test", "finney"):
        assert cli.main(base + ["--network-config", str(NW.default_config_path(network, ROOT)), "--market-desk-file", desk]
                        + keys_only) == 1
        assert NO_SIGNER_FILE in capsys.readouterr().err and not db.exists()
    # the two flags go together
    assert cli.main(base + ["--network-config", str(NW.default_config_path("finney", ROOT))]) == 1
    assert "given together" in capsys.readouterr().err and not db.exists()
    assert cli.main(base + ["--market-desk-file", desk]) == 1
    assert "given together" in capsys.readouterr().err and not db.exists()
    # the Council signer is never one of the gateway's own addresses (the Desk calls the gateway)
    own = _network_file(tmp_path, council_signer=caller, council_signer_key_type="sr25519")
    assert cli.main(base + ["--network-config", str(own), "--market-desk-file", desk] + keys_only) == 1
    assert "one of this gateway's own addresses" in capsys.readouterr().err and not db.exists()


def test_v15r5e_ma_serve_attaches_the_market_record_source(tmp_path, monkeypatch, capsys):
    """cmd_serve hands the gateway the market's read-only record source (v15r5d: always market=None). (v15r5e/f: the
    service, the adapters, the round source and the server were stand-ins here; see the v15r5h note at the end.)
    (On v15r5d this fails on the command line: the two flags did not exist.)

    v15r5f (the ONE change of this test; no assertion was removed or loosened): the command line now also gives
    --month-usd 10 --day-usd 10. As written in v15r5e the test asked for a run guard with a USD 10 hard ceiling over a
    spend ledger left at its default month cap (USD 300), and the run guard rightly refuses that pair at attach
    ("the attached ledgers' month caps add up to more than the run's hard ceiling", v9/v10 money rule): serve
    answered 1 on the test host in all three runs, for a reason that has nothing to do with the market source. The product
    was right; the test's command line was not one a guarded gateway can start with. A failed start now shows what
    serve printed (the assertion message). test_judges_v15r5f.py keeps the money rule itself under test.

    v15r5h (audit V15R5G review High 2): the stand-ins for the service, the adapters, the key reader and create_app are
    GONE. With them this test passed while no real market-wired 'serve' could start: the keys-only service was built
    without a models pin and the gateway's own check refuses that. The test now runs the product path: the real
    schedule file, spend ledger, run guard, keys-only builder (with the reviewed models file and its pin) and the
    real create_app with its verify_service (test_judges_v15r5h.real_gateway; stand-ins for I/O only: the server and
    the drand relay client). The command line gained --roa-keys-only, --models and --models-sha256, and the month cap
    is USD 9 (the pair the keys-only tests use). What is asserted about the market source is unchanged; the app
    serve runs is now the real one, so 'ran' is a FastAPI app and no longer the text "APP"."""
    from fastapi import FastAPI

    import test_judges_v15r5h as r5h

    seen, argv, pins = r5h.real_gateway(tmp_path, monkeypatch)
    desk = tmp_path / "desk.json"
    code = cli.main(argv + ["--models", pins["models_path"], "--models-sha256", pins["models_sha256"]])
    assert code == 0, capsys.readouterr().err
    assert code == 0 and isinstance(seen["ran"], FastAPI)
    assert seen["service"].provenance["models_sha256"] == pins["models_sha256"]
    source = seen["market"]
    assert isinstance(source, M.DeskFileJudgeFields) and source.desk_counter_path == str(desk)
    assert source.network == "test" and source.council_signer == r5.PERSON.ss58_address
    assert seen["gateway_hotkey_ss58"] == seen["gateway_key"] and seen["trusted_callers"] == {seen["caller"]: "sr25519"}


def test_v15r5e_ma_the_record_source_reads_the_desk_file_and_nothing_else(tmp_path):
    """The gateway's source gives what the marketplace itself gives after a restart, from the Desk file alone; it fails
    closed. (On v15r5d this fails on a missing name: there was no such source.)"""
    host, w = r3._judged(tmp_path, "k2")
    m = w.market
    before = host.files()
    source = M.DeskFileJudgeFields(str(host.desk), network="test", council_signer=r5.PERSON.ss58_address,
                                   council_signer_key_type="sr25519")
    fields = source.judge_fields("k")
    assert fields == m.judge_fields("k") and fields["drand_round"] == r3.ROUND and fields["dispute"] is False
    assert cli.serve_market_source(None, None) is None  # no flags: no market (every POST /v1/judge is refused)
    for unknown in ("nobody", "k/draw-2", ""):
        with pytest.raises(M.MarketError):
            source.judge_fields(unknown)
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = r4.MARK
    assert m.settle("k") is not None
    with pytest.raises(M.MarketError, match="this job is finished"):
        source.judge_fields("k")
    assert source.judge_fields("k2") == m.judge_fields("k2")
    assert host.files()[0] != before[0] and not (tmp_path / "desk.json.tmp").exists()  # (the market wrote; the source never does)
    with pytest.raises(M.MarketError, match="cannot be read"):
        M.DeskFileJudgeFields(str(tmp_path / "none.json"), network="test", council_signer=r5.PERSON.ss58_address,
                              council_signer_key_type="sr25519").judge_fields("k")
    for signer, key_type in (("not-an-address", "sr25519"), (r5.PERSON.ss58_address, "rsa4096")):
        with pytest.raises(M.MarketError, match="only for a network with a Council signer"):
            M.DeskFileJudgeFields(str(host.desk), network="test", council_signer=signer, council_signer_key_type=key_type)


# ================================================================ M2 / review L-2: the acceptance time is kept and required

@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_v15r5e_m2_the_acceptance_time_stays_in_the_desk_file_after_the_job_is_paid_or_refunded(tmp_path, monkeypatch, configured, outcome):
    """v15r5d pruned the job's judging record (and the acceptance time in it) when the job finished: from then on a
    restart replayed the decision with no acceptance time at all. Now the record stays, names the very decision, and a
    start without it stops."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if outcome == M.HOLD_REFUND else 9000)
    m = w.market
    envelope = r5._decision("k", m._jobs["k"], outcome)
    m.apply_hold_decision(envelope)
    w.clock.now = r5.SETTLE_AFTER
    assert (m.settle("k") is None) == (outcome == M.HOLD_REFUND)
    lane = json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"]
    assert lane[M.HOLD_ACCEPTED_KEY] == DECIDE_AT and lane["hold_decision_sha256"] == envelope["payload_sha256"]
    new = host.restart(w, "2026-12-30T00:00:00Z")  # five weeks later
    done = M.STATUS_REFUNDED if outcome == M.HOLD_REFUND else M.STATUS_SETTLED
    assert new.market.status("k") == done and new.market._jobs["k"].hold_outcome == outcome
    new.market._save_desk_counts()  # a later save (far past the age at which other records are pruned) keeps it too
    assert json.loads(host.desk.read_text())[M.JOB_LANES_KEY]["k"][M.HOLD_ACCEPTED_KEY] == DECIDE_AT
    good = host.files()
    raw = json.loads(good[1])
    del raw[M.JOB_LANES_KEY]["k"]  # the Desk file as v15r5d left it after the job finished
    host.files(good[0], json.dumps(raw).encode(), good[2])
    text = host.refused(NO_ANCHOR, now="2026-12-30T01:00:00Z")
    assert "replay STOPPED at" in text and "a person must review" in text
    host.files(*good)
    assert host.boot("2026-12-30T02:00:00Z").market.status("k") == done


def test_v15r5e_m2_a_pending_decision_without_its_acceptance_time_or_beside_another_records_stops_the_start(tmp_path, monkeypatch, configured):
    """The live call writes the decision, its flags, the acceptance time and the record's hash in ONE Desk save. A Desk
    file with the pending decision but without the time (or with the hash of another record) is not such a save.
    v15r5d started on the first; it knew no hash (it refused that file as malformed, with another text)."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    envelope = r5._decision("k", m._jobs["k"], M.HOLD_PAY)
    r3._between_the_files(monkeypatch, lambda: m.apply_hold_decision(envelope))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    del raw[M.JOB_LANES_KEY]["k"][M.HOLD_ACCEPTED_KEY]
    host.files(ledger, json.dumps(raw).encode(), journal)
    host.refused(NO_ANCHOR, now="2026-11-23T13:00:00Z")
    raw = json.loads(desk)
    assert raw[M.JOB_LANES_KEY]["k"]["hold_decision_sha256"] == envelope["payload_sha256"]
    raw[M.JOB_LANES_KEY]["k"]["hold_decision_sha256"] = "11" * 32
    host.files(ledger, json.dumps(raw).encode(), journal)
    host.refused(OTHER_RECORD, now="2026-11-23T13:00:00Z")
    host.files(ledger, desk, journal)  # the files as the crash left them: the decision is taken
    assert host.boot("2026-11-23T13:00:00Z").market._jobs["k"].hold_outcome == M.HOLD_PAY


def test_v15r5e_m2_a_clock_that_went_back_undoes_no_accepted_decision(tmp_path, monkeypatch, configured):
    """The decision was signed at 12:00 and accepted at 12:30. The next start's clock reads 11:00 that day. v15r5d
    measured the decision against the clock of the start and stopped ('dated in the future'). Now replay measures it
    against the acceptance time the Desk file keeps, and starts."""
    host, w = r5._held(tmp_path, monkeypatch)
    w.market.apply_hold_decision(r5._decision("k", w.market._jobs["k"], M.HOLD_PAY))
    before = host.files()
    new = host.boot("2026-11-23T11:00:00Z")
    job = new.market._jobs["k"]
    assert job.hold_outcome == M.HOLD_PAY and job.hold_decided_utc == r5.DECIDED and new.market.replay_notes() == []
    assert host.files() == before


# ================================================================ review L-3: no second pending record

def test_v15r5e_l3_a_decision_is_not_written_over_a_signed_record_that_still_waits_for_its_journal_unit(tmp_path, monkeypatch, configured):
    """v15r5d replaced whatever the pending copy of the job held. Now the second record is refused and nothing changes."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    waiting = r5._decision("k", job, M.HOLD_PAY)
    m._pending["k"] = dict(waiting)  # a signed record of this job that the journal does not hold yet
    before = host.files()
    with pytest.raises(M.MarketError, match="a second pending record is refused") as caught:
        m.apply_hold_decision(r5._decision("k", job, M.HOLD_REFUND))
    assert not isinstance(caught.value, M.MarketStopped)
    assert m._pending["k"] == waiting and job.hold_outcome is None and m.held_for_person() and host.files() == before
    assert M.HOLD_ACCEPTED_KEY not in m._job_lanes["k"]
    del m._pending["k"]
    m.apply_hold_decision(r5._decision("k", job, M.HOLD_REFUND))
    assert job.hold_outcome == M.HOLD_REFUND and "k" not in m._pending


# ================================================================ M3: a ledger-only closure and the signed outcome

@pytest.mark.parametrize("decided, closure, adopted", [(M.HOLD_PAY, "refund", False), (M.HOLD_REFUND, "settle", False),
                                                        (M.HOLD_PAY, "settle", True), (M.HOLD_REFUND, "refund", True)])
def test_v15r5e_m3_a_ledger_only_closure_of_a_decided_job_must_be_the_closure_the_person_signed(
        tmp_path, monkeypatch, configured, decided, closure, adopted):
    """The escrow ledger alone closed a decided job (no closing record anywhere), after its window. v15r5d took the
    kind of the ledger entry whatever the person had signed: 'pay' could end refunded and 'refund' paid. (The two
    matching cases are what a real crash after the ledger moved leaves: v15r5d passes them too.)"""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000 if decided == M.HOLD_REFUND else 9000)
    m = w.market
    job = m._jobs["k"]
    m.apply_hold_decision(r5._decision("k", job, decided))
    w.clock.now = r5.SETTLE_AFTER
    if closure == "settle":
        w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    else:
        w.ledger.refund("k", note="ledger only")
    w.ledger.save(host.ledger)  # the ledger FILE took the closure; the Desk file and the journal took nothing
    if adopted:
        # FIX-AA1-3 (RC3 audit review M1; an owner ruling; changed BY DESIGN, stricter): the right
        # KIND is no longer enough. This ledger close was made by hand with no plan staged by settle() for the signed
        # decision (no live path closes a decided held job without one), so the start STOPS for a person instead of
        # adopting it with a note. The real crash seam (plan staged, then the cut after the ledger commit) is taken: see
        # tests/test_merge_fixAA1_hold_ledger_only_close.py.
        text = host.refused(re.escape(M.HOLD_CLOSE_UNPLANNED), now="2026-11-24T01:00:00Z")
        assert "a person must review" in text
    else:
        text = host.refused(AGAINST_DECISION, now="2026-11-24T01:00:00Z")
        assert ("the person decided this held job is paid" in text) == (decided == M.HOLD_PAY)
        assert f"with a {E.KIND_REFUND if closure == 'refund' else E.KIND_SETTLE} entry" in text


def test_v15r5e_m3_a_reopened_job_is_not_closed_from_the_ledger_before_its_fresh_verdict(tmp_path, monkeypatch, configured):
    """The person decided 'reopen' (the job waits for the appeal panel) and the ledger alone paid it. v15r5d closed the
    job as settled with a note."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["k"]
    m.apply_hold_decision(r5._decision("k", job, M.HOLD_REOPEN))
    w.ledger.settle("k", job.supplier, tax_bp=0, gross_units=job.award_units, note="ledger only")
    w.ledger.save(host.ledger)
    host.refused("the escrow ledger closed it before any fresh verdict", now="2026-11-23T13:00:00Z")


# ================================================================ M4 / M-B (an owner ruling): reopen only

def test_v15r5e_m4_a_seeded_task_with_no_drawn_result_and_a_refusing_verdict_takes_reopen_only(tmp_path, monkeypatch, configured):
    """Owner ruling: 'no draws' counts too. v15r5d took a REFUND decision here (the Treasury's lock went back
    without a fresh verdict)."""
    host, w, _names = _seeded_held(tmp_path, monkeypatch)
    assert not w.market._jobs["s"].co
    _reopen_only(host, w, "s")
    new = host.restart(w, "2026-11-23T13:00:00Z")
    assert new.market.status("s") == M.STATUS_REVIEW and new.market._jobs["s"].hold_outcome == M.HOLD_REOPEN
    # FIX-O (an owner ruling): the reset of the requester's acceptance is replayed from the reopen record too
    assert (new.market._jobs["s"].accept_bp, new.market._jobs["s"].customer_part_bp) == (None, 0)


def test_v15r5e_m4_a_seeded_task_whose_drawn_results_all_failed_takes_reopen_only_and_pays_only_on_a_fresh_verdict(tmp_path, monkeypatch, configured):
    """Owner ruling. (v15r5d refused pay and refund here as well; it fails this test on the two texts only:
    its pay refusal advised 'decide refund or reopen', and its refund refusal did not say reopen only.) Then the
    whole way: reopen, a fresh verdict of the appeal panel, and only then money."""
    host, w, names = _seeded_held(tmp_path, monkeypatch, co=2000)
    m = w.market
    head = _reopen_only(host, w, "s")
    # FIX-O (an owner ruling): the reopen RESET the requester's earlier acceptance before the new verdict
    job = m._jobs["s"]
    assert (job.accept_bp, job.share_how, job.customer_part_bp, job.key_utc) == (None, None, 0, None)
    m.verdict("s", 9000, M.METHOD_JUDGES, H)  # the appeal panel's verdict: the fresh verdict
    assert w.ledger.head_hash() == head
    paid = m.settle("s")
    assert paid is not None and paid.supplier == w.addr(names[0]) and w.ledger.head_hash() != head
    assert host.restart(w, "2026-11-23T14:00:00Z").market.status("s") == M.STATUS_SETTLED


def test_v15r5e_m4_no_result_of_a_held_seeded_task_is_marked_so_its_hold_cannot_change_kind(tmp_path, monkeypatch, configured):
    """Audit V15R5D review Medium 4. A drawn result was delivered and not marked when the task was held. v15r5d took a
    passing mark on it during the hold, and from then on a PAY decision: money on a held task without the person's
    reopen and without a fresh verdict. Now the mark is refused while the task is held, and taken after the reopen."""
    host, w, names = _seeded_held(tmp_path, monkeypatch, co="unmarked")
    m = w.market
    job = m._jobs["s"]
    second = w.addr(names[1])
    units = len(host.units())
    with pytest.raises(M.MarketError, match=NO_MARK):
        m.seed_coverdict("s", second, 9500, H)
    assert job.co[second]["quality_bp"] is None and len(host.units()) == units
    with pytest.raises(M.MarketError, match=PAY_REFUSED):
        m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY))
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_REOPEN))
    m.seed_coverdict("s", second, 9500, H)  # the task is no longer held: it is judged again as usual
    assert job.co[second]["quality_bp"] == 9500
    assert host.restart(w, "2026-11-23T13:00:00Z").market._jobs["s"].co[second]["quality_bp"] == 9500


def test_v15r5e_m4_replay_refuses_a_journal_that_marks_a_result_of_a_held_task(tmp_path, monkeypatch, configured):
    """A market WITHOUT the rule (what v15r5d was) marks a result of a held task. The start on that journal stops at
    the mark."""
    host, w, names = _seeded_held(tmp_path, monkeypatch, co="unmarked")
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_held_for_person", classmethod(lambda cls, job: False))  # the market without the hold
        # FIX-O: in the merged build the requester's key (FIX-F) is in from T1, so the live due-time rule (DEFS fix3,
        # VERDICT_DUE_HOURS from the key) refuses this late mark FIRST - a stricter, earlier refusal. The market
        # without the hold rule is built without that live check too, so the journal still gets the mark and the
        # START is what this test checks (replay has no due-time rule for a drawn result's mark; NO_MARK is its rule)
        patch.setattr(M.Marketplace, "_check_due", lambda self, job, now: None)
        w.market.seed_coverdict("s", w.addr(names[1]), 9500, H)
    text = host.refused(NO_MARK, now="2026-11-23T13:00:00Z")
    assert "replay STOPPED at" in text and r4.HELD in text


def test_v15r5e_m4_a_rail_f_job_whose_verdict_refuses_the_delivery_takes_reopen_only(tmp_path, monkeypatch, configured):
    """Owner ruling, as ruled again for the merged two-key build by an owner ruling (FIX-O): on Rail F a refusing
    verdict refunds whatever the payer did NOT accept (that part's fee is not charged). Here the payer accepted the
    WHOLE delivery before the judges' verdict (FIX-F, an owner ruling), so nothing is left for the refusal: the hold is not
    'reopen only' - it pays (the payer's full acceptance, N-1), it is never refunded (Rail F locks nothing), and a
    reopen stays possible as on every hold. (The judges' build had no payer key: there the verdict alone refused the
    whole delivery and the hold was reopen only; that case cannot arise any more on Rail F, where a payer's refusal
    ends the job refused at once.)"""
    host, w = _fee_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["f"]
    assert job.rail == "fee" and job.accept_bp == M.BP and job.quality_bp == 3000  # the whole accepted, verdict refuses
    units, head = len(host.units()), w.ledger.head_hash()
    with pytest.raises(M.MarketError, match="a refund decision applies to an escrow job") as caught:
        m.apply_hold_decision(r5._decision("f", job, M.HOLD_REFUND))
    assert REOPEN_ONLY not in str(caught.value)
    assert job.hold_outcome is None and len(host.units()) == units and w.ledger.head_hash() == head
    m.apply_hold_decision(r5._decision("f", job, M.HOLD_PAY))  # N-3: nothing was left unaccepted: it pays
    assert job.hold_outcome == M.HOLD_PAY and w.ledger.head_hash() == head  # Rail F: no escrow moves
    assert host.restart(w, "2026-11-23T13:00:00Z").market._jobs["f"].hold_outcome == M.HOLD_PAY


def test_v15r5e_keep_a_rail_f_job_whose_verdict_accepts_the_delivery_can_be_decided_pay(tmp_path, monkeypatch, configured):
    """Reopen only is for the REFUSING verdict. A passing Rail F hold still takes 'pay' (and never 'refund')."""
    host, w = _fee_held(tmp_path, monkeypatch, mark=9000)
    m = w.market
    job = m._jobs["f"]
    with pytest.raises(M.MarketError, match="a refund decision applies to an escrow job"):
        m.apply_hold_decision(r5._decision("f", job, M.HOLD_REFUND))
    m.apply_hold_decision(r5._decision("f", job, M.HOLD_PAY))
    assert job.hold_outcome == M.HOLD_PAY


def test_v15r5e_keep_an_escrow_job_of_a_buyer_with_a_refusing_verdict_still_takes_refund(tmp_path, monkeypatch, configured):
    """Reopen only is NOT for an ordinary escrow job (the buyer's own money): refund stays, with the pay text of v15r5d."""
    host, w = r5._held(tmp_path, monkeypatch, mark=3000)
    # FIX-I (an owner ruling NC-F4): r5._held builds this refusing verdict on the payer's REFUSAL (no full acceptance)
    m = w.market
    with pytest.raises(M.MarketError, match=PAY_REFUSED) as caught:
        m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    assert "decide refund or reopen" in str(caught.value) and REOPEN_ONLY not in str(caught.value)
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_REFUND))
    assert m._jobs["k"].hold_outcome == M.HOLD_REFUND


# ================================================================ L5: the texts

def test_v15r5e_l5_the_wait_after_a_decision_is_called_waiting_time_and_never_an_open_appeal(tmp_path, monkeypatch, configured):
    """v15r5d said 'this job's verdict can still be appealed' about a job whose appeal mark_appeal() refuses."""
    host, w = r5._held(tmp_path, monkeypatch)
    m = w.market
    m.apply_hold_decision(r5._decision("k", m._jobs["k"], M.HOLD_PAY))
    with pytest.raises(M.MarketError, match="waiting time only") as caught:
        m.settle("k")
    text = str(caught.value)
    assert "a person decided this held job (pay)" in text and "can still be appealed" not in text
    assert "at 2026-11-24T00:00:01Z" in text  # the notice + 72 hours
    with pytest.raises(M.MarketError):
        m.mark_appeal("k")


def test_v15r5e_l5_the_docstrings_say_what_the_runbook_needs():
    """(Texts only.) The decision call names the reopen-only holds as ruled; the notice forecast names its limit."""
    decision = " ".join((M.Marketplace.apply_hold_decision.__doc__ or "").split())
    assert "take 'reopen' ONLY" in decision and "an owner question" not in decision
    assert "one signed record of a job waits in the Desk file at a time" in decision
    kinds = " ".join((M.Marketplace.verdict_notice_kinds.__doc__ or "").split())
    assert "FORECAST" in kinds and "cannot check that the parties were told" in kinds
