"""FIX-I (release merge 27 Nov) - an owner ruling/N2: the Council signer of a network is ONE field of the network
file (the owner network-file Council signer, held_lock_signer) plus its key type (held_lock_signer_key_type, FIX-H).
The judges' names (council_signer, council_signer_key_type, council_signer_placeholder) are LEGACY: read while files
migrate, folded into the one field, never written; a file that gives both names must give the SAME account.

Rules kept (never weakened): a public address only; a known key type; a funded start needs both; never the Desk's own
account nor the validator hotkey ('same account', compared by public key); required on every network except local
testing (an owner ruling). Throwaway keys only, no names. Written against FIX-H and NOT run here: the test server's run
decides.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import networks as NW

FIELD, KEY_FIELD, NOTE_FIELD = "held_lock_signer", "held_lock_signer_key_type", "held_lock_signer_placeholder"
LEGACY, LEGACY_KEY, LEGACY_NOTE = "council_signer", "council_signer_key_type", "council_signer_placeholder"


def _raw(**over):
    """The repo's testnet 615 file as data, with every Council-signer field taken out, then `over` put in."""
    raw = json.loads((Path(__file__).resolve().parents[1] / "config" / "networks" / "test-615.json").read_text())
    for name in (FIELD, KEY_FIELD, NOTE_FIELD, LEGACY, LEGACY_KEY, LEGACY_NOTE):
        raw.pop(name, None)
    raw.update(over)
    return raw


def _one(address, key_type="sr25519", **over):
    return _raw(**{FIELD: address, KEY_FIELD: key_type}, **over)


def test_fixI_11646_the_one_field_and_its_key_type_are_what_every_reader_takes():
    """The held-lock gate (defs) and the person-decision settings (judges) read the SAME field: one signer, one store."""
    signer = throwaway_keypair().ss58_address
    config = NW.parse_config(_one(signer))
    assert config.held_lock_signer == signer and config.held_lock_signer_key_type == "sr25519"
    assert config.council_signer == signer and config.council_signer_key_type == "sr25519"  # read through, no copy
    assert config.held_lock_signer_problems() == []
    assert config.hold_decision_settings(throwaway_keypair().ss58_address) == {
        "hold_decision_signer": signer, "hold_decision_key_type": "sr25519"}


def test_fixI_11646_the_file_is_written_back_under_the_one_field_only():
    signer = throwaway_keypair().ss58_address
    for raw in (_one(signer), _raw(**{LEGACY: signer, LEGACY_KEY: "sr25519"})):  # a legacy file is written back folded
        out = NW.parse_config(raw).to_dict()
        assert out[FIELD] == signer and out[KEY_FIELD] == "sr25519"
        assert not {LEGACY, LEGACY_KEY, LEGACY_NOTE} & set(out)
        assert NW.parse_config(out).held_lock_signer == signer  # and loads again the same


def test_fixI_11646_two_names_must_be_the_same_account_and_key_type():
    """'Same account' between the one field and a legacy name still in a file (while files migrate)."""
    one, other = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    with pytest.raises(ConfigError, match="same account"):
        NW.parse_config(_one(one, **{LEGACY: other, LEGACY_KEY: "sr25519"}))
    with pytest.raises(ConfigError, match="same"):
        NW.parse_config(_one(one, key_type="sr25519", **{LEGACY: one, LEGACY_KEY: "ed25519"}))
    config = NW.parse_config(_one(one, **{LEGACY: one, LEGACY_KEY: "sr25519"}))  # the same account: one signer
    assert config.held_lock_signer == one


def test_fixI_11646_the_key_type_is_known_and_never_without_its_address():
    signer = throwaway_keypair().ss58_address
    with pytest.raises(ConfigError):
        NW.parse_config(_raw(**{KEY_FIELD: "sr25519"}))  # a key type without its address
    with pytest.raises(ConfigError):
        NW.parse_config(_one(signer, key_type="ecdsa"))  # an unknown key type
    with pytest.raises(ConfigError):
        NW.parse_config(_one("not-an-address"))
    config = NW.parse_config(_raw(**{FIELD: signer}))  # an address without its key type loads (defs r18f files) ...
    with pytest.raises(ConfigError):
        config.hold_decision_settings(throwaway_keypair().ss58_address)  # ... but no funded start takes it


def test_fixI_11646_the_one_field_is_never_the_desk_or_the_validator_hotkey():
    """'Same account' (compared by public key): the Desk never decides a hold. The validator-hotkey refusal the legacy
    name had (v15r5e) holds for the ONE field too: the fold must not drop it."""
    signer = throwaway_keypair().ss58_address
    with pytest.raises(ConfigError):
        NW.parse_config(_one(signer, validator_hotkey=signer))
    config = NW.parse_config(_one(signer))
    with pytest.raises(ConfigError, match="Desk"):
        config.hold_decision_settings(signer)


def test_fixI_11646_a_named_network_without_the_signer_starts_nothing():
    """Not weakened by the fold: a testnet file with no Council signer gives no person-decision settings."""
    config = NW.parse_config(_raw())
    assert config.held_lock_signer is None and config.council_signer is None
    assert config.held_lock_signer_problems() != []
    with pytest.raises(ConfigError):
        config.hold_decision_settings(throwaway_keypair().ss58_address)


def test_fixI_11646_a_marketplace_refuses_two_accounts_or_the_desk_as_its_council_signer():
    """The marketplace side of 'same account' (kept by an owner ruling while callers migrate): the held-lock signer and the
    person-decision signer handed in are ONE account, and never the Desk's own."""
    import test_defs_j1_j7 as J
    from _eco_util import APPEAL_JUDGES, appeal_answer_of, make_world
    from roa.common.keys import signer_key_type
    from roa.economy import definitions as DEF
    from roa.economy import market as M

    world = make_world()
    one, other = throwaway_keypair(), throwaway_keypair()

    def start(**signers):
        return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members,
                             ledger=world.ledger, oracle=world.oracle, desk=world.desk, clock=world.clock,
                             seed_of=lambda job_id: b"\x07" * 32, category_decision=J._decision(world, DEF.CATEGORIES),
                             category_signer=world.addr("registry"), appeal_judges=APPEAL_JUDGES,
                             appeal_answer_of=appeal_answer_of, **signers)

    # FIX-N: FIX-J H-5 text (held_lock_signer is THE input, hold_decision_signer only its alias; still refused)
    with pytest.raises(M.MarketError, match="ONE Council signer of the network\\) and must name the same account"):
        start(held_lock_signer=one.ss58_address, hold_decision_signer=other.ss58_address,
              hold_decision_key_type=signer_key_type(other))
    with pytest.raises(M.MarketError, match="Desk"):
        start(hold_decision_signer=world.desk.ss58_address, hold_decision_key_type=signer_key_type(world.desk))
    start(held_lock_signer=one.ss58_address, hold_decision_signer=one.ss58_address,
          hold_decision_key_type=signer_key_type(one))  # one account under both names: starts
