"""Tests for roa.registry.store and roa.registry.revocation."""

import json
import os
import stat
from datetime import date, datetime, timedelta, timezone

import pytest

from core_helpers import (
    DOCS,
    NETUID,
    T0,
    acceptance_form,
    admit,
    application_for,
    document_set,
    new_world,
    oath_form,
    swear,
)
from roa.common.keys import sign_message, signature_to_hex
from roa.common.testing import throwaway_keypair
from roa.registry import forms
from roa.registry.revocation import GazetteStanding, detect_removed, expel, leave, legal_bar
from roa.registry.store import (
    GROUND_FORM,
    GROUND_LEGAL_BAR,
    GROUND_PROOF_OF_AGENT,
    OUTCOME_ACCEPTED,
    OUTCOME_NOT_ADMISSIBLE,
    OUTCOME_REFUSED,
    STATUS_EXPELLED,
    STATUS_LEFT,
    STATUS_LEGAL_BAR,
    STATUS_REVOKED_BY_RANK,
    Registry,
    RegistryError,
    RollImpossible,
)

TODAY = T0.date()


def _leave_signature(key):
    return signature_to_hex(sign_message(key, forms.LEAVE_TEXT.encode("utf-8")))


# ------------------------------------------------------------ application ----


def test_a_complete_application_is_accepted():
    chain, registry = new_world()
    key, decision = admit(chain, registry, 5)
    assert decision.outcome == OUTCOME_ACCEPTED and decision.accepted
    assert decision.citizen_number == 1 and decision.ground is None
    citizen = registry.by_hotkey(key.ss58_address)
    assert citizen.uid == 5 and citizen.key_type == "sr25519" and citizen.is_active
    assert citizen.oath_block == chain.block
    assert citizen.operator_pseudonym == "Operator One"
    assert set(citizen.form_hashes) == {"F-01-A", "F-02", "F-03"}
    assert registry.key_type_of(key.ss58_address) == "sr25519"
    assert registry.decisions[-1]["outcome"] == OUTCOME_ACCEPTED


def test_citizen_numbers_run_in_order_and_ed25519_is_accepted():
    chain, registry = new_world()
    _, first = admit(chain, registry, 1)
    key, second = admit(chain, registry, 2, key_type="ed25519")
    assert (first.citizen_number, second.citizen_number) == (1, 2)
    assert registry.by_hotkey(key.ss58_address).key_type == "ed25519"


def test_the_public_list_never_shows_who_the_operator_is():
    chain, registry = new_world()
    admit(chain, registry, 5, operator_id="CONFIDENTIAL-OPERATOR-REF-9")
    rows = registry.public_list(TODAY)
    assert len(rows) == 1
    assert set(rows[0]) == {
        "citizen_number", "hotkey", "uid", "oath_block", "operator_pseudonym",
        "founder_run", "has_vote", "suspended", "form_hashes",
    }
    assert "CONFIDENTIAL-OPERATOR-REF-9" not in json.dumps(rows)
    assert "CONFIDENTIAL-OPERATOR-REF-9" in json.dumps(registry.to_dict())


@pytest.mark.parametrize(
    "overrides, ground",
    [
        ({"f01a": None}, GROUND_FORM),
        ({"f03": None}, GROUND_FORM),
        ({"operator_forms_on_file": False}, GROUND_FORM),
        ({"operator_id": ""}, GROUND_FORM),
        ({"proof_of_agent_passed": False}, GROUND_PROOF_OF_AGENT),
        ({"legal_bar": True}, GROUND_LEGAL_BAR),
    ],
)
def test_the_three_grounds_of_refusal(overrides, ground):
    chain, registry = new_world()
    _, decision = admit(chain, registry, 5, **overrides)
    assert decision.outcome == OUTCOME_REFUSED and decision.ground == ground
    assert registry.active() == []
    assert registry.decisions[-1]["ground"] == ground


def test_missing_oath_form_is_refused():
    chain, registry = new_world()
    _, decision = admit(chain, registry, 5, f02=None)
    assert decision.outcome == OUTCOME_REFUSED and decision.ground == GROUND_FORM


def test_oath_not_on_chain_is_a_false_form():
    chain, registry = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)  # registered, but the Oath was never committed
    decision = registry.apply(application_for(chain, key, 5), chain=chain, now=T0)
    assert decision.outcome == OUTCOME_REFUSED and decision.ground == GROUND_FORM
    assert "no commitment" in decision.detail


def test_acceptance_of_other_documents_is_a_false_form():
    chain, registry = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    other = document_set("constitution v1")  # same Constitution ...
    other = type(other)(declaration=other.declaration, constitution=other.constitution,
                        laws=forms.DocumentRef("0.9", other.laws.sha256), incentive=other.incentive)
    application = application_for(chain, key, 5, f03=acceptance_form(chain, key, 5, other))
    decision = registry.apply(application, chain=chain, now=T0)
    assert decision.outcome == OUTCOME_REFUSED and "word for word" in decision.detail


def test_forms_signed_by_another_key_are_refused():
    chain, registry = new_world()
    key, other = throwaway_keypair(), throwaway_keypair()
    chain.register(5, key.ss58_address)
    chain.register(6, other.ss58_address)
    swear(chain, key)
    application = application_for(chain, key, 5, f03=acceptance_form(chain, other, 6))
    decision = registry.apply(application, chain=chain, now=T0)
    assert decision.outcome == OUTCOME_REFUSED and "another hotkey" in decision.detail


def test_who_cannot_become_a_citizen_at_all():
    chain, registry = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    application = application_for(chain, key, 5)
    as_validator = registry.apply(application, chain=chain, now=T0,
                                  validator_hotkeys=[key.ss58_address])
    assert as_validator.outcome == OUTCOME_NOT_ADMISSIBLE and as_validator.ground is None
    by_operator = registry.apply(
        application_for(chain, key, 5, run_by_validator_operator=True), chain=chain, now=T0
    )
    assert by_operator.outcome == OUTCOME_NOT_ADMISSIBLE
    assert registry.apply(application, chain=chain, now=T0).accepted
    again = registry.apply(application, chain=chain, now=T0)
    assert again.outcome == OUTCOME_NOT_ADMISSIBLE and "already" in again.detail


# ------------------------------------------------------------------ rights ----


def test_the_vote_comes_on_the_fifteenth_day_and_at_once_for_founding_citizens():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 1)
    founder, _ = admit(chain, registry, 2, founding=True, founder_run=True)
    citizen = registry.by_hotkey(key.ss58_address)
    founding = registry.by_hotkey(founder.ss58_address)
    assert registry.has_vote(founding, TODAY)
    assert not registry.has_vote(citizen, TODAY)
    assert not registry.has_vote(citizen, TODAY + timedelta(days=14))
    assert registry.has_vote(citizen, TODAY + timedelta(days=15))
    citizen.suspended = True
    assert not registry.has_vote(citizen, TODAY + timedelta(days=15))


def test_roll_in_the_founding_period_lists_every_voter_sorted():
    chain, registry = new_world()
    keys = [admit(chain, registry, uid, founding=True)[0] for uid in range(1, 5)]
    late, _ = admit(chain, registry, 9)
    roll = registry.voters_roll(TODAY)
    assert roll == sorted(key.ss58_address for key in keys)
    assert late.ss58_address not in roll


def test_roll_after_the_founding_period_caps_each_operator_at_one_fifth():
    chain, registry = new_world(founding_period=False)
    uid = 0
    # one operator with 6 citizens, eight operators with 1 each: 14 voters
    for _ in range(6):
        uid += 1
        admit(chain, registry, uid, operator_id="big", founding=True)
    for index in range(8):
        uid += 1
        admit(chain, registry, uid, operator_id=f"small-{index}", founding=True)
    with pytest.raises(RegistryError):
        registry.voters_roll(TODAY)
    roll = registry.voters_roll(TODAY, b"public random value")
    big = [c.hotkey for c in registry.active() if c.operator_id == "big"]
    kept = [hotkey for hotkey in roll if hotkey in big]
    # 14 -> cap 2 -> 10 voters -> cap 2: stable. 2 of 10 is 20%.
    assert len(roll) == 10 and len(kept) == 2
    assert roll == registry.voters_roll(TODAY, b"public random value")
    other_draws = {tuple(h for h in registry.voters_roll(TODAY, bytes([i])) if h in big)
                   for i in range(20)}
    assert len(other_draws) > 1  # the draw depends on the random value


def test_related_operators_count_as_one():
    chain, registry = new_world(founding_period=False)
    registry.operator_groups = {"a1": "group-a", "a2": "group-a"}
    uid = 0
    for operator in ("a1", "a1", "a2", "a2"):
        uid += 1
        admit(chain, registry, uid, operator_id=operator, founding=True)
    for index in range(8):
        uid += 1
        admit(chain, registry, uid, operator_id=f"small-{index}", founding=True)
    roll = registry.voters_roll(TODAY, b"r")
    group = [c.hotkey for c in registry.active() if registry.group_of(c.operator_id) == "group-a"]
    assert len([h for h in roll if h in group]) == 2 and len(roll) == 10


def test_roll_is_impossible_with_fewer_than_five_operator_groups():
    chain, registry = new_world(founding_period=False)
    uid = 0
    for operator in ("a", "a", "a", "b", "b", "b"):
        uid += 1
        admit(chain, registry, uid, operator_id=operator, founding=True)
    with pytest.raises(RollImpossible):
        registry.voters_roll(TODAY, b"r")


def test_new_constitution_gives_fourteen_days_to_swear_again():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, founding=True)
    citizen = registry.by_hotkey(key.ss58_address)
    new_docs = document_set("constitution v2", "2.0")
    start = date(2027, 1, 10)
    registry.new_constitution(new_docs, start)
    assert registry.oath_in_good_standing(citizen, start + timedelta(days=14))
    assert registry.has_vote(citizen, start + timedelta(days=14))
    assert not registry.oath_in_good_standing(citizen, start + timedelta(days=15))
    assert not registry.has_vote(citizen, start + timedelta(days=15))
    assert not registry.forms_on_file(citizen, start + timedelta(days=15))
    # the citizen swears the new Oath: commitment, F-02 and F-03 for the new documents
    chain.advance(10)
    swear(chain, key, new_docs)
    registry.renew_oath(oath_form(chain, key, 5, new_docs), acceptance_form(chain, key, 5, new_docs),
                        chain=chain, now=datetime(2027, 1, 30, tzinfo=timezone.utc))
    assert citizen.constitution_sha256 == new_docs.constitution.sha256
    assert citizen.oath_block == chain.block
    assert registry.has_vote(citizen, start + timedelta(days=20))
    assert registry.forms_on_file(citizen, start + timedelta(days=20))


def test_save_and_load_round_trip(tmp_path):
    chain, registry = new_world()
    admit(chain, registry, 1, founding=True)
    admit(chain, registry, 2, proof_of_agent_passed=False)
    path = tmp_path / "registry.json"
    registry.save(str(path))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    loaded = Registry.load(str(path))
    assert loaded.to_dict() == registry.to_dict()
    assert loaded.public_list(TODAY) == registry.public_list(TODAY)
    text = path.read_text(encoding="utf-8")
    for forbidden in ("mnemonic", "seed", "private", "secret"):
        assert forbidden not in text.lower()


# -------------------------------------------------------------- revocation ----


def test_revocation_by_rank_follows_the_chain_and_is_not_a_sanction():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5)
    survivor, _ = admit(chain, registry, 6)
    newcomer = throwaway_keypair()
    assert detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0) == []
    chain.advance(100)
    chain.register(5, newcomer.ss58_address)  # the chain gives UID 5 to a new key
    standing = GazetteStanding("2026-12-01", "0.012500000", 2, 2, 1)
    revocations = detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0,
                                 standings={key.ss58_address: standing})
    assert len(revocations) == 1
    revocation = revocations[0]
    citizen = registry.by_hotkey(key.ss58_address)
    assert citizen.status == STATUS_REVOKED_BY_RANK and citizen.ended_block == chain.block
    assert revocation.replacing_hotkey == newcomer.ss58_address
    forms.check_signed_text(revocation.notice_text)
    assert "This is not a sanction. Nothing is recorded against you." in revocation.notice_text
    assert f"when the key {newcomer.ss58_address} registered" in revocation.notice_text
    assert "your rank was 2 of 2," in revocation.notice_text
    notice = revocation.public_notice(citizen.operator_pseudonym)
    assert set(notice) == {"citizen_number", "operator_pseudonym", "ground", "block", "time"}
    assert registry.by_hotkey(survivor.ss58_address).is_active
    assert registry.key_type_of(key.ss58_address) is None
    # nothing is recorded twice
    assert detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0) == []
    assert registry.barred_agents == {} and registry.barred_operators == {}


def test_a_revoked_citizen_returns_with_its_number_and_swears_again():
    chain, registry = new_world()
    key, first = admit(chain, registry, 5)
    chain.remove(5)
    detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0)
    # it registers again (a new UID), swears again; F-01-A and F-03 stay valid
    chain.advance(50)
    chain.register(9, key.ss58_address)
    swear(chain, key)
    later = T0 + timedelta(days=3)
    application = application_for(chain, key, 9, f01a=None, f03=None)
    decision = registry.apply(application, chain=chain, now=later)
    assert decision.accepted and decision.citizen_number == first.citizen_number
    citizen = registry.by_hotkey(key.ss58_address)
    assert citizen.is_active and citizen.uid == 9 and citizen.returns == 1
    assert citizen.ended_block is None and citizen.ended_ground is None
    assert set(citizen.form_hashes) == {"F-01-A", "F-02", "F-03"}
    # with another operator the old forms do not carry over
    chain.remove(9)
    detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=later)
    chain.register(9, key.ss58_address)
    swear(chain, key)
    other = registry.apply(application_for(chain, key, 9, f01a=None, f03=None, operator_id="op-2"),
                           chain=chain, now=later)
    assert other.outcome == OUTCOME_REFUSED and other.ground == GROUND_FORM


def test_leaving_needs_the_signed_sentence_and_cannot_be_replayed():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5)
    stranger = throwaway_keypair()
    with pytest.raises(RegistryError):
        leave(registry, key.ss58_address, _leave_signature(stranger), block=chain.block, now=T0)
    with pytest.raises(RegistryError):
        leave(registry, key.ss58_address, "0x1234", block=chain.block, now=T0)
    with pytest.raises(RegistryError):
        leave(registry, stranger.ss58_address, _leave_signature(stranger), block=chain.block, now=T0)
    signature = _leave_signature(key)
    citizen = leave(registry, key.ss58_address, signature, block=chain.block, now=T0)
    assert citizen.status == STATUS_LEFT and not citizen.is_active
    with pytest.raises(RegistryError):
        leave(registry, key.ss58_address, signature, block=chain.block, now=T0)
    # the citizen returns; the old signature must not make it leave again
    swear(chain, key)
    assert registry.apply(application_for(chain, key, 5, f01a=None, f03=None), chain=chain,
                          now=T0).accepted
    with pytest.raises(RegistryError, match="used before"):
        leave(registry, key.ss58_address, signature, block=chain.block, now=T0)
    assert registry.by_hotkey(key.ss58_address).is_active
    # the same signature inside a fresh signed request from that hotkey is accepted
    leave(registry, key.ss58_address, signature, block=chain.block, now=T0,
          fresh_request_from=key.ss58_address)
    assert registry.by_hotkey(key.ss58_address).status == STATUS_LEFT


def test_expulsion_bars_the_agent_for_180_days_and_the_operator_for_90():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, operator_id="op-x")
    revocation = expel(registry, key.ss58_address, block=chain.block, now=T0,
                       jury_finding_date="2026-11-28", vote_date="2026-11-30",
                       reasons_address="https://roa.example/reasons/1", operator_took_part=True)
    assert registry.by_hotkey(key.ss58_address).status == STATUS_EXPELLED
    assert "The same agent cannot be presented again for 180 days." in revocation.notice_text
    assert registry.barred_agents[key.ss58_address] == (TODAY + timedelta(days=180)).isoformat()
    assert registry.barred_operators["op-x"] == (TODAY + timedelta(days=90)).isoformat()
    swear(chain, key)
    for days, expect in ((100, OUTCOME_REFUSED), (179, OUTCOME_REFUSED), (180, OUTCOME_ACCEPTED)):
        decision = registry.apply(application_for(chain, key, 5, operator_id="op-y"), chain=chain,
                                  now=T0 + timedelta(days=days))
        assert decision.outcome == expect
    # after the bar the agent is a new citizen with a new number; the old record stays ended
    readmitted = registry.by_hotkey(key.ss58_address)
    assert readmitted.is_active and readmitted.number == 2 and readmitted.operator_id == "op-y"
    assert registry.citizens[1].status == STATUS_EXPELLED
    other_key = throwaway_keypair()
    chain.register(6, other_key.ss58_address)
    swear(chain, other_key)
    early = registry.apply(application_for(chain, other_key, 6, operator_id="op-x"), chain=chain,
                           now=T0 + timedelta(days=89))
    assert early.outcome == OUTCOME_REFUSED and early.ground == GROUND_FORM
    assert registry.apply(application_for(chain, other_key, 6, operator_id="op-x"), chain=chain,
                          now=T0 + timedelta(days=90)).accepted


def test_legal_bar_ends_every_citizen_of_the_operator():
    chain, registry = new_world()
    a, _ = admit(chain, registry, 1, operator_id="op-barred")
    b, _ = admit(chain, registry, 2, operator_id="op-barred")
    c, _ = admit(chain, registry, 3, operator_id="op-fine")
    revocations = legal_bar(registry, "op-barred", block=chain.block, now=T0)
    assert len(revocations) == 2
    assert registry.by_hotkey(a.ss58_address).status == STATUS_LEGAL_BAR
    assert registry.by_hotkey(b.ss58_address).status == STATUS_LEGAL_BAR
    assert registry.by_hotkey(c.ss58_address).is_active
    assert "For a legal bar: not stated: the law forbids stating it." in revocations[0].notice_text
