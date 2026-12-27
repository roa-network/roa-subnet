"""Code round 2026-11-30, item 1c: the ROA-MEMBER/1 membership record, the declarations and members.json.

Throwaway keys in memory only. No chain, no network: the chain's facts are given as plain maps.
"""

from __future__ import annotations

import json

import pytest

from roa.common.testing import throwaway_keypair
from roa.economy import membership as MS
from roa.economy import signed as S
from roa.economy.members import Member, Members

NETUID = 615
UID = 12
DAY = "2026-11-30"


class World:
    def __init__(self) -> None:
        self.hot = throwaway_keypair()
        self.cold = throwaway_keypair()
        self.chain_hotkeys = {UID: self.hot.ss58_address, 3: throwaway_keypair().ss58_address}
        self.chain_coldkeys = {UID: self.cold.ss58_address}

    def record(self, **over):
        fields = dict(netuid=NETUID, uid=UID, hotkey=self.hot.ss58_address, coldkey=self.cold.ss58_address,
                      model_family="an open-weights model, 8B, run on my own machine", signed_day=DAY)
        fields.update(over)
        return MS.make_record(**fields)

    def sealed(self, record=None, signer=None, domain=MS.DOMAIN):
        return S.seal(record if record is not None else self.record(), domain, signer or self.hot).to_dict()

    def open(self, envelope, **over):
        args = dict(netuid=NETUID, chain_hotkeys=self.chain_hotkeys, chain_coldkeys=self.chain_coldkeys)
        args.update(over)
        return MS.open_member_record(envelope, **args)


def _raw(world, **over):
    """A record built by hand (no make_record check), for the refusal cases."""
    record = {
        "schema": MS.MEMBER_RECORD_SCHEMA, "netuid": NETUID, "uid": UID, "hotkey": world.hot.ss58_address,
        "coldkey": world.cold.ss58_address, "key_type": "sr25519", "operator_group": "",
        "declarations": {"model_family": "some model", "model_family_common": None, "linked_uids": [], "relationships": []},
        "signed_day": DAY,
    }
    over = dict(over)  # the parametrized dict is shared between calls: never change it
    declarations = over.pop("declarations", None)
    if declarations is not None:
        record["declarations"] = dict(record["declarations"], **declarations)
    record.update(over)
    return record


def test_the_domain_is_the_one_signed_py_names_and_the_common_list_is_the_judge_families():
    assert MS.DOMAIN == "ROA-MEMBER/1" == S.DOMAIN_MEMBER
    families = MS.common_model_families()
    assert families and "claude" in families and list(families) == sorted(set(families))


def test_a_good_record_becomes_a_members_json_row_and_round_trips():
    world = World()
    envelope = world.sealed(world.record(operator_group="op-a", linked_uids=[3], model_family_common="claude",
                                         relationships=["buys compute from one vendor"]))
    record = world.open(envelope)
    assert record["declarations"]["linked_uids"] == [3] and record["declarations"]["model_family_common"] == "claude"
    member = MS.member_from_record(envelope, netuid=NETUID, chain_hotkeys=world.chain_hotkeys,
                                   chain_coldkeys=world.chain_coldkeys, admitted_day="2026-12-01")
    assert member == Member(uid=UID, hotkey=world.hot.ss58_address, coldkey=world.cold.ss58_address,
                            key_type="sr25519", operator_group="op-a", admitted_day="2026-12-01")
    rows = MS.members_json([member])
    assert rows == [member.to_dict()]
    assert set(rows[0]) == {"uid", "hotkey", "coldkey", "key_type", "operator_group", "admitted_day"}
    again = Members.from_list(json.loads(json.dumps(rows)))
    assert again.to_list() == rows


def test_admitted_day_is_the_validators_fact_never_the_records():
    world = World()
    envelope = world.sealed()
    member = MS.member_from_record(envelope, netuid=NETUID, chain_hotkeys=world.chain_hotkeys,
                                   chain_coldkeys=world.chain_coldkeys, admitted_day="2027-01-02")
    assert member.admitted_day == "2027-01-02"
    with pytest.raises(MS.MemberRecordError, match="admitted_day"):
        MS.member_from_record(envelope, netuid=NETUID, chain_hotkeys=world.chain_hotkeys,
                              chain_coldkeys=world.chain_coldkeys, admitted_day="soon")


def test_a_members_json_row_never_carries_an_unchecked_coldkey():
    """Fix pass 1 (review M3): the converter needs the chain's coldkeys; absent, missing UID or another coldkey: refused."""
    world = World()
    envelope = world.sealed()
    args = dict(netuid=NETUID, chain_hotkeys=world.chain_hotkeys, admitted_day="2026-12-01")
    with pytest.raises(TypeError):
        MS.member_from_record(envelope, **args)  # the coldkeys are a required argument
    with pytest.raises(MS.MemberRecordError, match="coldkeys are needed"):
        MS.member_from_record(envelope, chain_coldkeys=None, **args)
    with pytest.raises(MS.MemberRecordError, match="does not show this coldkey"):
        MS.member_from_record(envelope, chain_coldkeys={}, **args)
    with pytest.raises(MS.MemberRecordError, match="does not show this coldkey"):
        MS.member_from_record(envelope, chain_coldkeys={UID: throwaway_keypair().ss58_address}, **args)
    member = MS.member_from_record(envelope, chain_coldkeys=world.chain_coldkeys, **args)
    assert member.coldkey == world.cold.ss58_address


def test_a_malformed_key_type_is_a_refusal_not_a_crash():
    """Fix pass 1 (review M4): a key_type that is a list or an object, in the record or in the envelope."""
    world = World()
    for bad in (["sr25519"], {"sr25519": 1}):
        assert any("key_type" in text for text in MS.record_problems(_raw(world, key_type=bad)))
        envelope = world.sealed()
        envelope["key_type"] = bad
        with pytest.raises(MS.MemberRecordError, match="envelope is refused"):
            world.open(envelope)


def test_a_tampered_signature_with_a_valid_payload_hash_is_refused():
    world = World()
    envelope = world.sealed()
    signature = envelope["signature"]
    envelope["signature"] = signature[:-1] + ("0" if signature[-1] != "0" else "1")
    assert S.parse(envelope).payload_sha256 == envelope["payload_sha256"]  # the hash still matches the payload
    with pytest.raises(MS.MemberRecordError, match="not signed by its own hotkey"):
        world.open(envelope)


def test_only_the_records_own_hotkey_may_sign_it():
    world = World()
    with pytest.raises(MS.MemberRecordError, match="not signed by its own hotkey"):
        world.open(world.sealed(signer=world.cold))
    with pytest.raises(MS.MemberRecordError, match="not signed by its own hotkey"):
        world.open(world.sealed(signer=throwaway_keypair()))


def test_a_record_signed_for_another_purpose_is_refused():
    world = World()
    with pytest.raises(MS.MemberRecordError, match="not for ROA-MEMBER/1"):
        world.open(world.sealed(domain=S.DOMAIN_BID))


def test_a_changed_payload_is_refused():
    world = World()
    envelope = world.sealed()
    envelope["payload"] = envelope["payload"].replace('"uid":12', '"uid":13')
    with pytest.raises(MS.MemberRecordError, match="envelope is refused"):
        world.open(envelope)


def test_the_chain_must_show_the_hotkey_on_that_uid_and_the_record_must_be_for_this_netuid():
    world = World()
    envelope = world.sealed()
    with pytest.raises(MS.MemberRecordError, match="not 7"):
        world.open(envelope, netuid=7)
    with pytest.raises(MS.MemberRecordError, match="does not show this hotkey on UID 12"):
        world.open(envelope, chain_hotkeys={UID: throwaway_keypair().ss58_address})
    with pytest.raises(MS.MemberRecordError, match="does not show this hotkey on UID 12"):
        world.open(envelope, chain_hotkeys={})
    with pytest.raises(MS.MemberRecordError, match="does not show this coldkey"):
        world.open(envelope, chain_coldkeys={UID: throwaway_keypair().ss58_address})
    # inspection without coldkey facts: the coldkey is NOT checked (incomplete); member_from_record refuses that
    assert world.open(envelope, chain_coldkeys=None)["uid"] == UID


def test_the_envelope_key_type_must_be_the_records():
    world = World()
    record = _raw(world, key_type="ed25519")
    assert MS.record_problems(record) == []
    with pytest.raises(MS.MemberRecordError, match="key type"):
        world.open(world.sealed(record))


@pytest.mark.parametrize("over, words", [
    ({"declarations": {"model_family": ""}}, "model_family"),
    ({"declarations": {"model_family": "two\nlines"}}, "model_family"),
    ({"declarations": {"model_family": " padded"}}, "model_family"),
    ({"declarations": {"model_family": "x" * 65}}, "model_family"),
    ({"declarations": {"model_family_common": "not-a-family"}}, "model_family_common"),
    ({"declarations": {"linked_uids": [5, 3]}}, "ascending"),
    ({"declarations": {"linked_uids": [3, 3]}}, "ascending"),
    ({"declarations": {"linked_uids": [UID]}}, "own UID"),
    ({"declarations": {"linked_uids": [True]}}, "linked_uids is a list"),
    ({"declarations": {"linked_uids": [70000]}}, "linked_uids is a list"),
    ({"declarations": {"relationships": ["a\nb"]}}, "relationships"),
    ({"declarations": {"relationships": "one vendor"}}, "relationships"),
    ({"schema": "roa.member-record/2"}, "schema"),
    ({"netuid": 0}, "netuid"),
    ({"uid": -1}, "uid"),
    ({"key_type": "ecdsa"}, "key_type"),
    ({"operator_group": "a\nb"}, "operator_group"),
    ({"signed_day": "30/11/2026"}, "signed_day"),
    ({"coldkey": "not an address"}, "coldkey"),
])
def test_every_broken_field_is_named(over, words):
    world = World()
    problems = MS.record_problems(_raw(world, **over))
    assert any(words in text for text in problems), problems
    with pytest.raises(MS.MemberRecordError):
        world.open(world.sealed(_raw(world, **over)))


def test_hotkey_and_coldkey_must_be_two_keys():
    world = World()
    problems = MS.record_problems(_raw(world, coldkey=world.hot.ss58_address))
    assert any("two different keys" in text for text in problems)


def test_unknown_or_missing_names_are_refused():
    world = World()
    extra = _raw(world)
    extra["note"] = "x"
    assert MS.record_problems(extra) and "holds exactly" in MS.record_problems(extra)[0]
    missing = _raw(world)
    del missing["signed_day"]
    assert "holds exactly" in MS.record_problems(missing)[0]
    declarations = _raw(world)
    declarations["declarations"] = {"model_family": "m"}
    assert any("declarations hold exactly" in text for text in MS.record_problems(declarations))


def test_make_record_refuses_a_broken_record():
    world = World()
    with pytest.raises(MS.MemberRecordError, match="model_family"):
        world.record(model_family="")
    with pytest.raises(MS.MemberRecordError, match="own UID"):
        world.record(linked_uids=[UID])
