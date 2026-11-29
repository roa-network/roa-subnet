"""FIX-K (release merge 27 Nov) - tests for an owner ruling (H-3, H-5, H-6) and the operator items NC-I1 (no ruling:
an existing rule restored on the one Council-signer field) and NC-I2 (an owner ruling: a buyer's silence = the customer's
acceptance on EVERY job; on a judges-checked job it turns only the customer's key, the money waits for the judges'
mark - two keys, an owner ruling b / an owner ruling).

H-3 a FULL acceptance (accept_bp = the whole award) saves a signed copy with its first Desk save, as a part acceptance
    does (NC-F3): a crash between the Desk file and the journal file does not lose the customer's key.
H-5 ONE signer input name; the old name is accepted only as an alias naming the SAME account, else refused (network
    file and marketplace).
H-6 a held part-dispute decision that is past its 72 hours unused gets its OWN line in the daily check.
NC-I1 the one Council-signer field is never the validator hotkey, the penalty record key or the Desk (whichever name
    gave it).
NC-I2 (here: the restart side) silence on a judges-checked job turns the customer's key only; nothing is paid.

Rules kept, never weakened: N3 STOP; two keys; only a signed decision ends a held part dispute (an owner ruling); the 72-hour
age and replace-once rules (an owner ruling). Written against the FIX-J production change and NOT run here (no pytest on the
writing host): the test server decides. Every new text is matched loosely on purpose. Throwaway keys only; no names,
no secrets.
"""

from __future__ import annotations

import json

import pytest

import test_judges_v15_s1c as s1c
import test_merge_fixI_council_signer as CS
import test_merge_fixI_part_decisions as PD
from _eco_util import H
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.economy import networks as NW
from roa.economy import signed as S

#: FIX-M: the s1c Host posts code/1 jobs; DEFS J4 needs a signed category decision (conftest _roa_judges_open_categories)
ROA_JUDGES_OPEN_CATEGORIES = True

end_every_process = s1c.end_every_process  # no lock is left held after a test of this file


def _dies(monkeypatch, step):
    """The process dies after the Desk save and before the journal unit (the s1c PowerCut)."""
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", s1c._die)
        with pytest.raises(s1c.PowerCut):
            step()


# ================================================================ H-3: a full acceptance survives a crash

def test_fixK_h3_a_full_acceptance_saves_its_signed_copy_with_the_first_desk_save_and_survives_a_crash(tmp_path, monkeypatch):
    host, w = s1c._first(tmp_path)
    m = w.market
    s1c._post(w, "j")
    w.clock.now = s1c.CLOSE
    m.award(w.award("ann", "j", "bob"))
    s1c._deliver(w, "j")
    units = len(host.units())
    _dies(monkeypatch, lambda: m.accept(w.acceptance("ann", "j")))  # the WHOLE award (accept_bp = 10000)
    assert len(host.units()) == units  # the journal never took the acceptance
    saved = json.loads(host.desk.read_text())
    copy = S.parse(saved[M.PENDING_KEY]["j"]).record()  # H-3: the signed copy travelled with the first Desk save
    assert copy["job_id"] == "j" and copy["accept_bp"] == 10000
    w = host.boot(s1c.CLOSE)
    m = w.market
    assert m.status("j") == M.STATUS_ACCEPTED and m._jobs["j"].accept_bp == 10000  # the customer's key is not lost
    assert any("taken from the Desk file" in note for note in m.replay_notes())
    assert host.records() == m.journal()  # the start appended the record the journal lacked
    with pytest.raises(M.MarketError):
        m.accept(w.acceptance("ann", "j"))  # not recorded twice
    paid = m.settle("j")
    assert paid is not None
    final = host.restart(w, "2026-11-17T00:00:00Z")
    with pytest.raises(M.MarketError):
        final.market.settle("j")  # paid once


def test_fixK_h3_a_changed_full_acceptance_copy_in_the_desk_file_does_not_start(tmp_path, monkeypatch):
    """The copy is taken through the same checks as any journal record: a copy signed by another key is refused."""
    host, w = s1c._first(tmp_path)
    m = w.market
    s1c._post(w, "j")
    w.clock.now = s1c.CLOSE
    m.award(w.award("ann", "j", "bob"))
    s1c._deliver(w, "j")
    _dies(monkeypatch, lambda: m.accept(w.acceptance("ann", "j")))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    signed = S.parse(raw[M.PENDING_KEY]["j"])
    raw[M.PENDING_KEY]["j"] = S.seal(signed.record(), signed.domain, w.keys["bob"]).to_dict()  # not the payer's key
    host.files(ledger, json.dumps(raw, sort_keys=True).encode(), journal)
    host.refused(".")  # the start stops for a person; no file changed (Host.refused)


# ================================================================ H-5: one signer input name, an alias is the same account

def test_fixK_h5_a_legacy_alias_that_names_another_account_is_refused_in_the_network_file():
    one, other = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    for legacy in ({CS.LEGACY: other, CS.LEGACY_KEY: "sr25519"},):
        with pytest.raises(ConfigError):
            NW.parse_config(CS._one(one, **legacy))
    # the alias alone, or naming the SAME account, is the one signer
    assert NW.parse_config(CS._raw(**{CS.LEGACY: one, CS.LEGACY_KEY: "sr25519"})).held_lock_signer == one
    assert NW.parse_config(CS._one(one, **{CS.LEGACY: one, CS.LEGACY_KEY: "sr25519"})).held_lock_signer == one


def test_fixK_h5_the_marketplace_refuses_an_alias_naming_another_account_and_opens_nothing(tmp_path):
    from roa.common.keys import signer_key_type

    world = PD.make_world()
    one, other = throwaway_keypair(), throwaway_keypair()
    path = tmp_path / "desk.json"

    def start(**signers):
        return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members,
                             ledger=world.ledger, oracle=world.oracle, desk=world.desk, clock=world.clock,
                             seed_of=lambda job_id: b"\x07" * 32,
                             category_decision=PD.J._decision(world, PD.DEF.CATEGORIES),
                             category_signer=world.addr("registry"), appeal_judges=PD.APPEAL_JUDGES,
                             appeal_answer_of=PD.appeal_answer_of, desk_counter_path=str(path), **signers)

    for first, second in ((one, other), (other, one)):  # either order: refused
        with pytest.raises(M.MarketError):
            start(held_lock_signer=first.ss58_address, hold_decision_signer=second.ss58_address,
                  hold_decision_key_type=signer_key_type(second))
        assert not path.exists()  # refused before the Desk file was opened
    started = start(held_lock_signer=one.ss58_address, hold_decision_signer=one.ss58_address,
                    hold_decision_key_type=signer_key_type(one))  # the alias names the same account: one signer
    assert started._hold_signer == one.ss58_address


# ================================================================ H-6: a lapsed held part decision has its own alert line

def test_fixK_h6_a_held_part_decision_past_its_72_hours_gets_its_own_daily_alert_line(monkeypatch):
    world, _deadline = PD._held()
    m = world.market
    _signed, decided = PD._unused_pay(monkeypatch, world, M.PART_PAY)
    world.clock.now = M.add_hours(decided, 71)
    check = m.hold_daily_check()
    # FIX-M: the H-6 line is found by its OWN text (FIX-J wording "past its 72 h unused"; the word 'lapsed' is its key)
    lapsed_text = dict(M.Marketplace.HOLD_DAILY_ALERTS)["part_decisions_lapsed"]
    assert not [line for line in check["alerts"] if "job-1" in line and lapsed_text in line]  # still valid: no lapse line
    world.clock.now = M.add_hours(decided, 72)  # exactly 72 hours: lapsed unused
    m.tick()
    check = m.hold_daily_check()
    lapsed = [line for line in check["alerts"] if "job job-1:" in line and lapsed_text in line]
    assert [row["job_id"] for row in m.part_decisions_lapsed()] == ["job-1"]
    assert len(lapsed) == 1 and check["needs_person"] is True  # ONE line of its own
    unsettled_text = dict(M.Marketplace.HOLD_DAILY_ALERTS)["part_decisions_unsettled"]
    assert unsettled_text not in lapsed[0]  # not the 'not settled yet' line: its own text
    assert len(M.Marketplace.HOLD_DAILY_ALERTS) >= 6  # a line was ADDED; none taken away
    report = check["report"]
    assert all(key in report for key, _text in M.Marketplace.HOLD_DAILY_ALERTS)


# ================================================================ NC-I1: never the validator hotkey, penalty key or Desk

@pytest.mark.parametrize("name", ["validator_hotkey", "penalty_record_key"])
@pytest.mark.parametrize("field", ["one", "legacy"])
def test_fixK_nci1_the_council_signer_is_never_a_key_of_the_validator(name, field):
    signer = throwaway_keypair().ss58_address
    given = CS._one(signer) if field == "one" else CS._raw(**{CS.LEGACY: signer, CS.LEGACY_KEY: "sr25519"})
    given[name] = signer
    with pytest.raises(ConfigError, match="different keys"):
        NW.parse_config(given)
    given[name] = throwaway_keypair().ss58_address  # another key: loads
    assert NW.parse_config(given).held_lock_signer == signer


@pytest.mark.parametrize("field", ["one", "legacy"])
def test_fixK_nci1_the_desk_is_never_the_council_signer(field):
    signer = throwaway_keypair().ss58_address
    given = CS._one(signer) if field == "one" else CS._raw(**{CS.LEGACY: signer, CS.LEGACY_KEY: "sr25519"})
    config = NW.parse_config(given)
    with pytest.raises(ConfigError, match="Desk"):
        config.hold_decision_settings(signer)
    assert config.hold_decision_settings(throwaway_keypair().ss58_address)["hold_decision_signer"] == signer


# ================================================================ NC-I2: silence on a judges-checked job, across a restart

def test_fixK_nci2_silence_on_a_judges_checked_job_turns_only_the_customers_key_and_waits_for_the_mark(tmp_path):
    host, w = s1c._first(tmp_path)
    m = w.market
    s1c._post(w, "k", check=M.CHECK_JUDGES)
    w.clock.now = s1c.CLOSE
    m.award(w.award("ann", "k", "bob"))
    s1c._deliver(w, "k")
    w.clock.now = M.add_hours(s1c.CLOSE, 72)
    balances = w.ledger.balance(s1c.E.party(w.addr("bob")), "TAO")
    assert m.auto_accept() == ["k"]  # the customer's key turns by silence
    last = S.parse(m.journal()[-1]).record()
    assert last["schema"] == M.ACCEPT_SILENCE_SCHEMA and last["job_id"] == "k"
    with pytest.raises(M.MarketError):
        m.settle("k")  # no money before the judges' mark
    w = host.restart(w, M.add_hours(s1c.CLOSE, 73))
    m = w.market
    assert m.auto_accept() == []  # once
    with pytest.raises(M.MarketError):
        m.settle("k")
    assert w.ledger.job_locked("k") is not None
    assert w.ledger.balance(s1c.E.party(w.addr("bob")), "TAO") == balances  # nothing moved
    m.verdict("k", 9000, M.METHOD_JUDGES, H)  # the judges' mark: the second key (its appeal window then runs)
    assert m.status("k") != M.STATUS_SETTLED
