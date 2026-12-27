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
from roa.registry import store as store_mod
from roa.registry.revocation import (
    GROUND_LINEAGE_BAR,
    GROUND_P3_SUSPENSION,
    GazetteStanding,
    LineageBarNotice,
    P3Suspension,
    Revocation,
    detect_removed,
    expel,
    leave,
    legal_bar,
    public_exclusion_register,
)
from roa.registry.store import (
    EXCLUSION_LEVEL_P4,
    GROUND_FORM,
    GROUND_LEGAL_BAR,
    GROUND_PROOF_OF_AGENT,
    OUTCOME_ACCEPTED,
    OUTCOME_NOT_ADMISSIBLE,
    OUTCOME_REFUSED,
    P3_SUSPENSION_DAYS,
    PERMANENT_BAR,
    STATUS_ACTIVE,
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
        "founder_run", "has_vote", "suspended", "form_hashes", "oath_signature",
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
    assert "In the published record of 2026-12-01 your score was 0.012500000," in revocation.notice_text
    assert "and your weight row entry was 1 unit(s)." in revocation.notice_text
    assert "recorded position" not in revocation.notice_text
    notice = revocation.public_notice(citizen.operator_pseudonym)
    assert set(notice) == {"citizen_number", "operator_pseudonym", "ground", "block", "time"}
    assert registry.by_hotkey(survivor.ss58_address).is_active
    assert registry.key_type_of(key.ss58_address) is None
    # nothing is recorded twice
    assert detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0) == []
    assert registry.barred_agents == {} and registry.barred_lineages == {}
    assert not hasattr(registry, "barred_operators")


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
    assert citizen.ended_ground == "left (Constitution 3.10)"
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


def test_p4_exclusion_is_permanent_and_does_not_bar_operator():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, operator_id="op-x")
    coldkey = registry.by_hotkey(key.ss58_address).coldkey
    assert coldkey
    revocation = expel(
        registry,
        key.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/1",
    )
    assert registry.by_hotkey(key.ss58_address).status == STATUS_EXPELLED
    assert (
        "Under P4 the sanction factor stays 0 for the whole lineage of keys, permanently; "
        "until a jury can be drawn a P4 is applied as a P3 renewed monthly (Constitution 13.3, 13.7, Laws 9.3, B1)."
        in revocation.notice_text
    )
    assert "180" not in revocation.notice_text
    assert registry.barred_agents[key.ss58_address] == PERMANENT_BAR
    assert registry.barred_lineages[coldkey] == PERMANENT_BAR
    assert not hasattr(store_mod, "EXPULSION_BAR_DAYS")
    assert not hasattr(store_mod, "OPERATOR_BAR_DAYS")
    assert not hasattr(registry, "barred_operators")

    # P4 exclusion is permanent: refused at 100, 179, 180, 181, 365 and 3650 days
    swear(chain, key)
    for days in (100, 179, 180, 181, 365, 3650):
        decision = registry.apply(
            application_for(chain, key, 5, operator_id="op-y"),
            chain=chain,
            now=T0 + timedelta(days=days),
        )
        assert decision.outcome == OUTCOME_REFUSED and decision.ground == GROUND_FORM
        assert "permanently excluded" in (decision.detail or "")
    assert registry.citizens[1].status == STATUS_EXPELLED

    # No 90-day operator bar in v3.1: the same operator presenting a fresh key in a separate
    # key lineage is accepted immediately (Constitution 13.10, Laws B5)
    other_key = throwaway_keypair()
    chain.register(6, other_key.ss58_address)
    swear(chain, other_key)
    accepted = registry.apply(
        application_for(chain, other_key, 6, operator_id="op-x"),
        chain=chain,
        now=T0 + timedelta(days=1),
    )
    assert accepted.accepted and accepted.citizen_number == 2


def test_p4_exclusion_bars_whole_key_lineage_permanently(tmp_path):
    chain, registry = new_world()
    shared_coldkey = throwaway_keypair().ss58_address
    k1 = throwaway_keypair()
    k2 = throwaway_keypair()
    k3 = throwaway_keypair()
    k4 = throwaway_keypair()

    chain.register(5, k1.ss58_address, coldkey_ss58=shared_coldkey)
    swear(chain, k1)
    assert registry.apply(application_for(chain, k1, 5, operator_id="op-a", founding=True), chain=chain, now=T0).accepted

    chain.register(6, k2.ss58_address, coldkey_ss58=shared_coldkey)
    swear(chain, k2)
    assert registry.apply(application_for(chain, k2, 6, operator_id="op-a", founding=True), chain=chain, now=T0).accepted
    assert registry.has_vote(registry.by_hotkey(k2.ss58_address), TODAY)

    revocation = expel(
        registry,
        k1.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/2",
        lineage_keys=(k4.ss58_address,),
    )
    assert isinstance(revocation, Revocation)
    assert "Form: F-09 Revocation notice" in revocation.notice_text
    assert registry.barred_agents[k1.ss58_address] == PERMANENT_BAR
    assert registry.barred_agents[k2.ss58_address] == PERMANENT_BAR
    assert registry.barred_lineages[shared_coldkey] == PERMANENT_BAR
    assert registry.barred_lineages[k4.ss58_address] == PERMANENT_BAR
    # Active sibling hotkey in the same lineage loses voting eligibility immediately
    # and receives a lineage-bar vote-withdrawal notice (never showing any coldkey)
    assert not registry.has_vote(registry.by_hotkey(k2.ss58_address), TODAY)
    assert len(revocation.lineage_notices) == 1
    lineage_notice = revocation.lineage_notices[0]
    assert isinstance(lineage_notice, LineageBarNotice)
    assert lineage_notice.citizen_number == 2
    assert lineage_notice.hotkey == k2.ss58_address
    assert lineage_notice.excluded_hotkey == k1.ss58_address
    assert "vote is withdrawn" in lineage_notice.notice_text.lower()
    assert "lineage bar" in lineage_notice.notice_text.lower()
    assert "F-09" not in lineage_notice.notice_text
    assert "citizenship ended" not in lineage_notice.notice_text.lower()
    assert shared_coldkey not in lineage_notice.notice_text
    assert shared_coldkey not in json.dumps(lineage_notice.public_notice("Operator One"))
    assert len(registry.lineage_notices) == 1
    assert registry.lineage_notices[0]["ground"] == GROUND_LINEAGE_BAR
    assert shared_coldkey not in json.dumps(registry.lineage_notices)

    # A brand-new hotkey registered under the excluded coldkey is refused permanently
    chain.register(7, k3.ss58_address, coldkey_ss58=shared_coldkey)
    swear(chain, k3)
    for days in (1, 200):
        refused = registry.apply(
            application_for(chain, k3, 7, operator_id="op-other"),
            chain=chain,
            now=T0 + timedelta(days=days),
        )
        assert refused.outcome == OUTCOME_REFUSED and refused.ground == GROUND_FORM
        assert "lineage" in (refused.detail or "")

    # An explicitly linked lineage hotkey is refused even under a brand-new coldkey
    chain.register(8, k4.ss58_address)
    swear(chain, k4)
    refused_k4 = registry.apply(
        application_for(chain, k4, 8, operator_id="op-other"),
        chain=chain,
        now=T0 + timedelta(days=200),
    )
    assert refused_k4.outcome == OUTCOME_REFUSED and refused_k4.ground == GROUND_FORM

    # Persistence preserves permanent exclusion and lineage bars
    path = tmp_path / "registry-p4.json"
    registry.save(str(path))
    reloaded = Registry.load(str(path))
    assert reloaded.to_dict() == registry.to_dict()
    still_refused = reloaded.apply(
        application_for(chain, k3, 7, operator_id="op-other"),
        chain=chain,
        now=T0 + timedelta(days=400),
    )
    assert still_refused.outcome == OUTCOME_REFUSED and still_refused.ground == GROUND_FORM


def test_p4_exclusion_fails_closed_when_lineage_data_missing():
    # 1. expel() refuses fail-closed when citizen has no recorded coldkey and none is provided
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, operator_id="op-a")
    citizen = registry.by_hotkey(key.ss58_address)
    citizen.coldkey = ""
    with pytest.raises(RegistryError, match="coldkey lineage"):
        expel(
            registry,
            key.ss58_address,
            block=chain.block,
            now=T0,
            jury_finding_date="2026-11-28",
            vote_date="2026-11-30",
            reasons_address="https://roa.example/reasons/3",
        )
    with pytest.raises(RegistryError, match="coldkey lineage"):
        expel(
            registry,
            key.ss58_address,
            block=chain.block,
            now=T0,
            jury_finding_date="2026-11-28",
            vote_date="2026-11-30",
            reasons_address="https://roa.example/reasons/3",
            coldkey="   ",
        )
    assert citizen.is_active and registry.barred_agents == {} and registry.barred_lineages == {}

    # 2. apply() refuses fail-closed when P4 exclusions exist and chain exposes no uid_coldkeys
    #    or omits the applicant UID's coldkey
    expel(
        registry,
        key.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/3",
        coldkey="coldkey-from-chain",
    )

    class _NoColdkeyChain:
        def __init__(self, inner):
            self._inner = inner

        def uid_hotkeys(self, netuid):
            return self._inner.uid_hotkeys(netuid)

        def commitment(self, netuid, hotkey):
            return self._inner.commitment(netuid, hotkey)

    class _MissingUidColdkeyChain(_NoColdkeyChain):
        def uid_coldkeys(self, netuid):
            return {}

    fresh = throwaway_keypair()
    chain.register(6, fresh.ss58_address)
    swear(chain, fresh)
    for broken_chain in (_NoColdkeyChain(chain), _MissingUidColdkeyChain(chain)):
        refused = registry.apply(
            application_for(chain, fresh, 6, operator_id="op-b"),
            chain=broken_chain,
            now=T0,
        )
        assert refused.outcome == OUTCOME_REFUSED and refused.ground == GROUND_FORM
        assert "cannot verify key lineage" in (refused.detail or "")

    # 3. apply() refuses fail-closed when a legacy registry holds a P4 exclusion without lineage data
    legacy_data = registry.to_dict()
    legacy_data["barred_lineages"] = {}
    legacy_data["citizens"][0]["coldkey"] = ""
    legacy = Registry.from_dict(legacy_data)
    refused_legacy = legacy.apply(
        application_for(chain, fresh, 6, operator_id="op-b"),
        chain=chain,
        now=T0,
    )
    assert refused_legacy.outcome == OUTCOME_REFUSED and refused_legacy.ground == GROUND_FORM
    assert "cannot verify key lineage" in (refused_legacy.detail or "")


def test_operator_is_not_barred_after_leave():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, operator_id="op-leave")
    leave(registry, key.ss58_address, _leave_signature(key), block=chain.block, now=T0)
    assert registry.by_hotkey(key.ss58_address).status == STATUS_LEFT
    assert registry.barred_agents == {} and registry.barred_lineages == {}

    # Same operator can admit another agent immediately without any operator bar
    other = throwaway_keypair()
    chain.register(6, other.ss58_address)
    swear(chain, other)
    decision = registry.apply(
        application_for(chain, other, 6, operator_id="op-leave"),
        chain=chain,
        now=T0,
    )
    assert decision.accepted


def test_p4_before_jury_is_applied_as_p3_renewed_monthly():
    chain, registry = new_world()
    key, _ = admit(chain, registry, 5, operator_id="op-p3", founding=True)
    citizen = registry.by_hotkey(key.ss58_address)
    assert registry.has_vote(citizen, TODAY)

    # Fewer than 21 eligible clusters (jury_available=False): applied as a 30-day P3, nothing permanent,
    # and NO Form F-09 "citizenship ended" notice is issued
    p3_first = expel(
        registry,
        key.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/p3",
        jury_available=False,
    )
    expected_until_1 = (TODAY + timedelta(days=P3_SUSPENSION_DAYS)).isoformat()
    assert isinstance(p3_first, P3Suspension)
    assert not isinstance(p3_first, Revocation)
    assert p3_first.ground == GROUND_P3_SUSPENSION
    assert p3_first.until == expected_until_1
    assert "F-09" not in p3_first.notice_text
    assert "revocation notice" not in p3_first.notice_text.lower()
    assert "citizenship ended" not in p3_first.notice_text.lower()
    assert "what has ended" not in p3_first.notice_text.lower()
    assert "suspended" in p3_first.notice_text.lower()
    assert "no vote" in p3_first.notice_text.lower()
    assert "30 days" in p3_first.notice_text
    assert "renewable monthly" in p3_first.notice_text.lower()
    assert "nothing permanent" in p3_first.notice_text.lower()
    assert citizen.coldkey not in p3_first.notice_text
    p3_pub = p3_first.public_notice(citizen.operator_pseudonym)
    assert p3_pub["until"] == expected_until_1
    assert citizen.coldkey not in json.dumps(p3_pub)
    assert citizen.is_active and citizen.status == STATUS_ACTIVE
    assert registry.barred_agents == {} and registry.barred_lineages == {}
    assert public_exclusion_register(registry) == []
    assert registry.p3_suspensions[key.ss58_address] == expected_until_1
    assert registry.is_p3_suspended(key.ss58_address, TODAY)
    assert registry.is_p3_suspended(key.ss58_address, TODAY + timedelta(days=29))
    assert not registry.has_vote(citizen, TODAY + timedelta(days=29))
    assert registry.public_list(TODAY + timedelta(days=29))[0]["suspended"] is True

    # If not renewed after 30 days, the P3 suspension expires (nothing permanent was done)
    day_30 = TODAY + timedelta(days=30)
    assert not registry.is_p3_suspended(key.ss58_address, day_30)
    assert registry.has_vote(citizen, day_30)
    assert registry.public_list(day_30)[0]["suspended"] is False

    # Renewing monthly extends the P3 suspension for another 30 days and still issues NO Form F-09
    p3_renewed = expel(
        registry,
        key.ss58_address,
        block=chain.block + 100,
        now=T0 + timedelta(days=30),
        jury_finding_date="2026-11-28",
        vote_date="2026-12-30",
        reasons_address="https://roa.example/reasons/p3-renew",
        jury_available=False,
    )
    expected_until_2 = (TODAY + timedelta(days=60)).isoformat()
    assert isinstance(p3_renewed, P3Suspension)
    assert not isinstance(p3_renewed, Revocation)
    assert p3_renewed.until == expected_until_2
    assert "F-09" not in p3_renewed.notice_text
    assert "citizenship ended" not in p3_renewed.notice_text.lower()
    assert "suspended" in p3_renewed.notice_text.lower()
    assert "no vote" in p3_renewed.notice_text.lower()
    assert "30 days" in p3_renewed.notice_text
    assert "renewable monthly" in p3_renewed.notice_text.lower()
    assert "nothing permanent" in p3_renewed.notice_text.lower()
    assert citizen.is_active and citizen.status == STATUS_ACTIVE
    assert registry.p3_suspensions[key.ss58_address] == expected_until_2
    assert registry.is_p3_suspended(key.ss58_address, TODAY + timedelta(days=59))
    assert not registry.has_vote(citizen, TODAY + timedelta(days=59))
    assert registry.barred_agents == {} and registry.barred_lineages == {}
    assert public_exclusion_register(registry) == []

    # Once a jury can be drawn (jury_available=True), P4 becomes permanent and DOES issue Form F-09
    p4_final = expel(
        registry,
        key.ss58_address,
        block=chain.block + 200,
        now=T0 + timedelta(days=60),
        jury_finding_date="2026-11-28",
        vote_date="2027-01-29",
        reasons_address="https://roa.example/reasons/p4-final",
        jury_available=True,
    )
    assert isinstance(p4_final, Revocation)
    assert "Form: F-09 Revocation notice" in p4_final.notice_text
    assert f"Your citizenship ended at block {chain.block + 200}," in p4_final.notice_text
    assert citizen.status == STATUS_EXPELLED
    assert key.ss58_address not in registry.p3_suspensions
    assert registry.barred_agents[key.ss58_address] == PERMANENT_BAR
    assert registry.barred_lineages[citizen.coldkey] == PERMANENT_BAR
    assert public_exclusion_register(registry) == [
        {
            "hotkey": key.ss58_address,
            "date": (TODAY + timedelta(days=60)).isoformat(),
            "level": EXCLUSION_LEVEL_P4,
        }
    ]


def test_legacy_v2_dated_bars_convert_on_load_without_blocking_applicants(tmp_path):
    chain, registry = new_world()
    legacy_key, _ = admit(chain, registry, 5, operator_id="op-legacy")
    legacy_coldkey = registry.by_hotkey(legacy_key.ss58_address).coldkey

    # Build a v2-style registry JSON file: dated bar in barred_agents, barred_operators present,
    # no barred_lineages, no legacy_barred_agents, no coldkey field on citizen.
    expiry_date = (TODAY + timedelta(days=180)).isoformat()
    v2_data = registry.to_dict()
    v2_data["citizens"][0]["status"] = STATUS_EXPELLED
    v2_data["citizens"][0]["ended_block"] = chain.block
    v2_data["citizens"][0]["ended_time"] = T0.strftime("%Y-%m-%dT%H:%M:%SZ")
    v2_data["citizens"][0]["ended_ground"] = "expulsion (Constitution III.8)"
    v2_data["citizens"][0].pop("coldkey", None)
    v2_data["barred_agents"] = {legacy_key.ss58_address: expiry_date}
    v2_data["barred_operators"] = {"op-legacy": (TODAY + timedelta(days=90)).isoformat()}
    for v3_key in (
        "barred_lineages",
        "legacy_barred_agents",
        "exclusion_dates",
        "p3_suspensions",
        "lineage_notices",
    ):
        v2_data.pop(v3_key, None)

    v2_path = tmp_path / "v2-registry.json"
    v2_path.write_text(json.dumps(v2_data, indent=2), encoding="utf-8")

    loaded = Registry.load(str(v2_path))
    assert loaded.barred_agents == {}
    assert loaded.barred_lineages == {}
    assert loaded.legacy_barred_agents == {legacy_key.ss58_address: expiry_date}
    assert not loaded.is_excluded(legacy_key.ss58_address, legacy_coldkey)
    assert public_exclusion_register(loaded) == []

    # Unrelated applicants are NOT blocked (even on a chain without uid_coldkeys)
    fresh_key = throwaway_keypair()
    chain.register(6, fresh_key.ss58_address)
    swear(chain, fresh_key)
    accepted_fresh = loaded.apply(
        application_for(chain, fresh_key, 6, operator_id="op-fresh"),
        chain=chain,
        now=T0 + timedelta(days=1),
    )
    assert accepted_fresh.accepted

    # Same coldkey with a different hotkey is NOT blocked (legacy v2 bar is never a P4 lineage bar)
    same_ck_key = throwaway_keypair()
    chain.register(7, same_ck_key.ss58_address, coldkey_ss58=legacy_coldkey)
    swear(chain, same_ck_key)
    accepted_same_ck = loaded.apply(
        application_for(chain, same_ck_key, 7, operator_id="op-legacy"),
        chain=chain,
        now=T0 + timedelta(days=1),
    )
    assert accepted_same_ck.accepted

    # The legacy hotkey itself stays barred until its original expiry date (day 179 refused)
    swear(chain, legacy_key)
    refused_before = loaded.apply(
        application_for(chain, legacy_key, 5, operator_id="op-legacy"),
        chain=chain,
        now=T0 + timedelta(days=179),
    )
    assert refused_before.outcome == OUTCOME_REFUSED and refused_before.ground == GROUND_FORM
    assert expiry_date in (refused_before.detail or "")
    assert "legacy" in (refused_before.detail or "").lower()

    # On its original expiry date (day 180) the legacy hotkey is free to re-apply
    accepted_after = loaded.apply(
        application_for(chain, legacy_key, 5, operator_id="op-legacy"),
        chain=chain,
        now=T0 + timedelta(days=180),
    )
    assert accepted_after.accepted

    # Save and reload preserves the converted legacy record cleanly (idempotent)
    converted_path = tmp_path / "converted-registry.json"
    loaded.save(str(converted_path))
    reloaded = Registry.load(str(converted_path))
    assert reloaded.to_dict() == loaded.to_dict()
    assert reloaded.barred_agents == {}
    assert reloaded.legacy_barred_agents == {legacy_key.ss58_address: expiry_date}

    # If the re-admitted legacy key later receives a v3.1 P4 exclusion, the older v2 citizen
    # record without a coldkey does not block unrelated applicants
    expel(
        reloaded,
        legacy_key.ss58_address,
        block=chain.block + 50,
        now=T0 + timedelta(days=181),
        jury_finding_date="2027-05-30",
        vote_date="2027-05-31",
        reasons_address="https://roa.example/reasons/p4-after-legacy",
        jury_available=True,
    )
    another_key = throwaway_keypair()
    chain.register(8, another_key.ss58_address)
    swear(chain, another_key)
    assert reloaded.apply(
        application_for(chain, another_key, 8, operator_id="op-another"),
        chain=chain,
        now=T0 + timedelta(days=182),
    ).accepted


def test_public_exclusion_register_lists_hotkeys_date_and_level_without_coldkeys(tmp_path):
    chain, registry = new_world()
    assert public_exclusion_register(registry) == []
    assert registry.public_exclusion_register() == []

    shared_coldkey = throwaway_keypair().ss58_address
    k1 = throwaway_keypair()
    k2 = throwaway_keypair()
    k_p3 = throwaway_keypair()
    k_linked = throwaway_keypair()

    chain.register(5, k1.ss58_address, coldkey_ss58=shared_coldkey)
    swear(chain, k1)
    assert registry.apply(application_for(chain, k1, 5, operator_id="CONFIDENTIAL-OP-1", founding=True), chain=chain, now=T0).accepted

    chain.register(6, k2.ss58_address, coldkey_ss58=shared_coldkey)
    swear(chain, k2)
    assert registry.apply(application_for(chain, k2, 6, operator_id="CONFIDENTIAL-OP-1", founding=True), chain=chain, now=T0).accepted

    chain.register(7, k_p3.ss58_address)
    swear(chain, k_p3)
    assert registry.apply(application_for(chain, k_p3, 7, operator_id="CONFIDENTIAL-OP-2", founding=True), chain=chain, now=T0).accepted

    # Monthly P3 suspension does NOT appear in the P4 public exclusion register
    expel(
        registry,
        k_p3.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/p3-only",
        jury_available=False,
    )
    assert public_exclusion_register(registry) == []

    # Permanent P4 exclusion populates the public exclusion register with hotkeys, date, level only
    expel(
        registry,
        k1.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-11-28",
        vote_date="2026-11-30",
        reasons_address="https://roa.example/reasons/p4-reg",
        lineage_keys=(k_linked.ss58_address,),
        jury_available=True,
    )
    rows = public_exclusion_register(registry)
    assert rows == registry.public_exclusion_register()
    assert rows == [
        {"hotkey": hk, "date": TODAY.isoformat(), "level": EXCLUSION_LEVEL_P4}
        for hk in sorted([k1.ss58_address, k2.ss58_address])
    ]
    for row in rows:
        assert set(row) == {"hotkey", "date", "level"}
    serialised = json.dumps(rows)
    assert shared_coldkey not in serialised
    assert "CONFIDENTIAL-OP-1" not in serialised
    assert "CONFIDENTIAL-OP-2" not in serialised
    assert k_p3.ss58_address not in serialised

    # Survives save/load and also falls back cleanly if exclusion_dates is absent (v3d JSON)
    path = tmp_path / "reg-exclusions.json"
    registry.save(str(path))
    reloaded = Registry.load(str(path))
    assert public_exclusion_register(reloaded) == rows

    v3d_style = registry.to_dict()
    v3d_style.pop("exclusion_dates", None)
    reloaded_v3d = Registry.from_dict(v3d_style)
    by_hk = {row["hotkey"]: row for row in public_exclusion_register(reloaded_v3d)}
    assert by_hk[k1.ss58_address] == {
        "hotkey": k1.ss58_address,
        "date": TODAY.isoformat(),
        "level": EXCLUSION_LEVEL_P4,
    }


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


# ----------------------------------------------------------------------------
# The published Oath record (Constitution 3.2: the F-02 signature in the public record)
# ----------------------------------------------------------------------------


def test_admission_records_the_oath_signature():
    from roa.registry.oath import oath_hash

    chain, registry = new_world()
    admit(chain, registry, 5)
    citizen = registry.public_list(TODAY)[0]
    record = citizen["oath_signature"]
    assert record["format"] == "ROA-FORM/1" and record["form"] == "F-02"
    assert record["uid"] == 5 and record["hotkey"] == citizen["hotkey"]
    assert record["oath_sha256"] == oath_hash(DOCS.constitution.sha256)
    assert record["signature"] and record["text_sha256"]


def test_public_list_carries_the_oath_signature_and_no_operator_id():
    chain, registry = new_world()
    admit(chain, registry, 5, operator_id="CONFIDENTIAL-OPERATOR-REF-9")
    rows = registry.public_list(TODAY)
    assert rows[0]["oath_signature"]["uid"] == 5
    assert "CONFIDENTIAL-OPERATOR-REF-9" not in json.dumps(rows)


def test_old_registry_rows_load_with_empty_oath_signature():
    from roa.registry.store import Citizen

    row = {
        "number": 1, "hotkey": "5C9xAphjtFrsVFpeihUWn5Zb7ukQoxSPuqRLcaYNZQW6AXLA", "uid": 5,
        "key_type": "sr25519", "oath_block": 10, "oath_position": 0,
        "oath_time": "2026-12-01T00:00:00Z", "constitution_sha256": "22" * 32,
        "operator_pseudonym": "op", "operator_id": "x",
    }
    citizen = Citizen(**row)
    assert citizen.oath_signature == {}
