"""Tests for roa.validator.weights: the checks of section 8.3, the dry-run guard,
the Weights proxy, commit-reveal, one vector per day, the tempo and the outage rule.

All on the in-memory fake chain, with throwaway keys that exist only in memory.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from roa.common import ConfigError, DryRunOnly, GuardError, KeyPathMissing, Mode, Settings
from roa.common.fakechain import FakeChain, FakeChainError
from roa.common.testing import TEST_KEY_PATH, throwaway_keypair
from roa.validator.ranking import CitizenStanding, DayResult, WeightVector, build_day
from roa.validator.scoring import DayScore
from roa.validator.weights import (
    COMMIT_FUNCTION,
    PLAIN_FUNCTION,
    SenderState,
    SendRules,
    VectorRefused,
    WeightSender,
    chain_changes,
    check_chain,
    check_vector,
    send_timing,
)

F = Fraction
NETUID = 7
OWNER_UID = 0
DAY = "2026-12-02"
NOW = datetime(2026, 12, 2, 3, 5, 0, tzinfo=timezone.utc)


class World:
    """A fake chain with a validator (the owner's UID), an operator key holding the
    Weights proxy, and citizens on UIDs 1..n."""

    def __init__(self, citizens=20, live=True, proxy=True):
        self.chain = FakeChain(netuid=NETUID, block=1_000)
        self.validator = throwaway_keypair()
        self.operator = throwaway_keypair()
        self.chain.register(OWNER_UID, self.validator.ss58_address)
        if proxy:
            self.chain.grant_weights_proxy(self.validator.ss58_address, self.operator.ss58_address)
        self.keys = [throwaway_keypair() for _ in range(citizens)]
        standings, scores = [], {}
        for index, key in enumerate(self.keys):
            uid = index + 1
            self.chain.register(uid, key.ss58_address)
            standings.append(CitizenStanding(hotkey=key.ss58_address, uid=uid,
                                             citizen_number=uid, oath_block=100 + index))
            q = F(95 - 3 * index, 100) if index < 30 else F(1, 100)
            scores[key.ss58_address] = DayScore(key.ss58_address, F(0), F(0), F(1), F(0), F(1), q, False)
        self.standings, self.scores = standings, scores
        self.result = build_day(netuid=NETUID, day=DAY, standings=standings, scores=scores,
                                owner_uid=OWNER_UID)
        self.registry = {s.uid: s.hotkey for s in standings}
        self.settings = Settings(
            network="local", netuid=NETUID, validator_hotkey_ss58=self.validator.ss58_address,
            mode=Mode.LIVE if live else Mode.DRY_RUN, key_path=TEST_KEY_PATH if live else None,
        )
        self.loaded = []
        self.sender = WeightSender(self.settings, self.chain, key_loader=self._load)

    def _load(self, path):
        self.loaded.append(path)
        return self.operator

    def send(self, result=None, now=NOW, **kwargs):
        result = result or self.result
        args = dict(published_sha256=result.vector.sha256, registry_hotkeys=self.registry, now=now)
        args.update(kwargs)
        return self.sender.send(result, **args)

    def plan(self, result=None, **kwargs):
        result = result or self.result
        args = dict(published_sha256=result.vector.sha256, registry_hotkeys=self.registry,
                    operator_address=self.operator.ss58_address)
        args.update(kwargs)
        return self.sender.plan(result, **args)


def _failures(world, result=None, **kwargs):
    result = result or world.result
    args = dict(published_sha256=result.vector.sha256, registry_hotkeys=world.registry,
                chain_uid_hotkeys=world.chain.uid_hotkeys(NETUID))
    args.update(kwargs)
    return check_vector(result, **args)


def _with_vector(result: DayResult, mapping: dict) -> DayResult:
    uids = tuple(sorted(mapping))
    vector = WeightVector(result.netuid, result.vector.day, result.vector.version_key, uids,
                          tuple(mapping[uid] for uid in uids))
    return replace(result, vector=vector)


# ------------------------------------------------------ the checks of 8.3 ----


def test_a_correct_vector_passes_every_check():
    world = World()
    assert _failures(world) == []


def test_check_2_shares_must_be_those_of_the_formula():
    world = World()
    rows = list(world.result.ranking)
    rows[0] = replace(rows[0], share=rows[0].share + F(1, 1000))
    tampered = replace(world.result, ranking=tuple(rows))
    assert any(text.startswith("check 2") for text in _failures(world, tampered))
    # a seat entry that is not round(65,535 x share / largest)
    mapping = world.result.vector.as_mapping()
    mapping[5] += 1
    bumped = _with_vector(world.result, mapping)
    assert any("check 2: a seat entry" in text for text in _failures(world, bumped))


def test_check_3_only_citizens_whose_hotkey_the_chain_shows():
    world = World()
    # a UID that is not in the ranking
    mapping = world.result.vector.as_mapping()
    mapping[99] = 16
    extra = _with_vector(world.result, mapping)
    assert any("UID 99 has an entry and is not in the ranking" in t for t in _failures(world, extra))
    # the Registry does not know the citizen at UID 3
    registry = dict(world.registry)
    del registry[3]
    assert any("UID 3 is not this citizen in the Registry" in t
               for t in _failures(world, registry_hotkeys=registry))
    # the chain gave UID 4 to another key
    world.chain.register(4, throwaway_keypair().ss58_address)
    assert any("the chain shows another hotkey for UID 4" in t for t in _failures(world))
    # a citizen left out of the vector
    mapping = world.result.vector.as_mapping()
    del mapping[20]
    missing = _with_vector(world.result, mapping)
    assert any("has no entry" in t for t in _failures(world, missing))


def test_check_3_owner_uid_is_the_only_exception_and_is_not_a_citizen():
    world = World(citizens=3)  # three seats: the cap leaves a rest for the owner's UID
    assert world.result.owner_units > 0 and OWNER_UID in world.result.vector.uids
    assert _failures(world) == []
    registry = dict(world.registry)
    registry[OWNER_UID] = world.validator.ss58_address
    assert any("owner's UID is listed as a citizen" in t
               for t in _failures(world, registry_hotkeys=registry))


def test_check_4_ladder_entries_must_be_those_of_the_ranking():
    world = World()
    mapping = world.result.vector.as_mapping()
    last_uid = world.result.ranking[-1].uid
    assert mapping[last_uid] == 1
    mapping[last_uid] = 16  # shielding the lowest-ranked citizen from removal
    shielded = _with_vector(world.result, mapping)
    assert any(text.startswith("check 4") for text in _failures(world, shielded))
    mapping[last_uid] = 1
    second_last = world.result.ranking[-2].uid
    mapping[second_last], mapping[last_uid] = 1, 2  # swapping the two lowest
    swapped = _with_vector(world.result, mapping)
    assert len([t for t in _failures(world, swapped) if t.startswith("check 4")]) == 2


def test_check_5_hash_must_be_the_published_one():
    world = World()
    failures = _failures(world, published_sha256="00" * 32)
    assert failures == ["check 5: the vector's hash is not the hash published in the Gazette"]


def test_normalize_check_catches_a_vector_the_sdk_would_change():
    world = World()
    mapping = {uid: (40_000 if units == 65_535 else units)
               for uid, units in world.result.vector.as_mapping().items()}
    shrunk = _with_vector(world.result, mapping)
    assert any(text.startswith("normalize") for text in _failures(world, shrunk))


def test_chain_checks():
    world = World()
    settings = world.chain.weights_settings(NETUID)
    vector = world.result.vector
    assert check_chain(settings, vector) == []
    clipped = replace(settings, max_weight_limit=6_553)
    assert "the SDK would clip the vector" in check_chain(clipped, vector)[0]
    assert "min_allowed_weights" in check_chain(replace(settings, min_allowed_weights=500), vector)[0]
    off = replace(settings, commit_reveal=False)
    assert "commit-reveal is off" in check_chain(off, vector)[0]
    assert check_chain(off, vector, SendRules(expect_commit_reveal=False)) == []


# ------------------------------------------------------- dry run and guard ----


def test_plan_is_a_dry_run_that_signs_nothing():
    world = World(live=False)
    report = world.plan()
    assert report["ok"] and report["mode"] == "dry-run" and report["failures"] == []
    assert report["guard"]["write_allowed"] is False and report["guard"]["error"] == "DryRunOnly"
    assert report["commit_reveal"] is True and report["expected_call"] == COMMIT_FUNCTION
    assert report["proxy_for"] == world.validator.ss58_address and report["proxy_type"] == "Weights"
    assert report["chain_plan"]["signer_address"] == world.operator.ss58_address
    assert report["chain_plan"]["origin"] == world.validator.ss58_address
    # the chain would receive exactly our units
    assert tuple(report["chain_plan"]["chain_values"]) == world.result.vector.units
    assert tuple(report["chain_plan"]["chain_uids"]) == world.result.vector.uids
    assert world.chain.weight_calls == [] and world.loaded == []


def test_default_mode_cannot_send():
    world = World(live=False)
    with pytest.raises(DryRunOnly):
        world.send()
    assert world.chain.weight_calls == [] and world.loaded == []
    assert world.sender.state.days == {}


def test_live_without_a_key_path_cannot_send():
    world = World()
    world.sender.settings = replace(world.settings, key_path=None)
    with pytest.raises(KeyPathMissing):
        world.send()
    assert world.chain.weight_calls == [] and world.loaded == []


def test_plan_reports_failures_instead_of_raising():
    world = World(live=False)
    report = world.plan(published_sha256="00" * 32)
    assert not report["ok"] and "chain_plan" not in report
    assert report["failures"][0].startswith("check 5")
    as_validator = world.plan(operator_address=world.validator.ss58_address)
    assert not as_validator["ok"]
    assert "must be a proxy" in as_validator["failures"][-1]


def test_plan_shows_a_missing_proxy():
    world = World(live=False, proxy=False)
    report = world.plan()
    assert not report["ok"]
    assert any("NotProxy" in text for text in report["failures"])


def test_sender_needs_a_netuid_and_a_validator_hotkey():
    chain = FakeChain(netuid=NETUID)
    with pytest.raises(ConfigError):
        WeightSender(Settings(netuid=NETUID), chain)
    with pytest.raises(ConfigError):
        WeightSender(Settings(validator_hotkey_ss58=throwaway_keypair().ss58_address), chain)
    with pytest.raises(ConfigError):
        WeightSender(Settings(netuid=NETUID, validator_hotkey_ss58="nonsense"), chain)


# ------------------------------------------------------------------ sending ----


def test_live_send_goes_through_the_proxy_as_a_commit():
    world = World()
    report = world.send()
    assert report["sent"] is True and report["mode"] == "live" and report["is_mainnet"] is False
    assert report["signer_address"] == world.operator.ss58_address
    assert world.loaded == [TEST_KEY_PATH]
    assert len(world.chain.weight_calls) == 1
    call = world.chain.weight_calls[0]
    assert call["origin"] == world.validator.ss58_address
    assert call["signer_address"] == world.operator.ss58_address
    assert call["proxy_type"] == "Weights"
    assert call["call"]["function"] == COMMIT_FUNCTION
    assert tuple(call["chain_values"]) == world.result.vector.units
    assert call["effective_block"] == call["block"] + world.chain.tempo
    assert "after the reveal" in report["takes_effect"]
    state = world.sender.state.days[DAY]
    assert state["sha256"] == world.result.vector.sha256 and state["sends"] == 1


def test_a_refused_vector_is_not_sent_and_nothing_is_loaded():
    world = World()
    with pytest.raises(VectorRefused) as refused:
        world.send(published_sha256="11" * 32)
    assert refused.value.failures[0].startswith("check 5")
    assert world.chain.weight_calls == [] and world.loaded == []
    assert world.sender.state.days == {}


def test_commit_reveal_setting_must_match_the_scoring_law():
    world = World()
    world.chain.commit_reveal = False
    with pytest.raises(VectorRefused) as refused:
        world.send()
    assert "commit-reveal is off" in refused.value.failures[0]
    # a local test chain without commit-reveal, stated in the rules: the plain call is used
    world.sender.rules = SendRules(expect_commit_reveal=False)
    report = world.send()
    assert report["sent"] and report["expected_call"] == PLAIN_FUNCTION
    assert world.chain.weight_calls[0]["call"]["function"] == PLAIN_FUNCTION
    assert report["takes_effect"] == "at the next epoch"


def test_a_subnet_that_would_clip_the_vector_is_refused():
    world = World()
    world.chain.max_weight_limit = 10_000
    with pytest.raises(VectorRefused) as refused:
        world.send()
    assert "the SDK would clip the vector" in refused.value.failures[0]


def test_the_operator_key_must_not_be_the_validator_hotkey():
    world = World()
    world.operator = world.validator
    with pytest.raises(VectorRefused) as refused:
        world.send()
    assert "must be a proxy" in refused.value.failures[0]
    assert world.chain.weight_calls == []


def test_without_the_proxy_the_chain_refuses():
    world = World(proxy=False)
    with pytest.raises(VectorRefused) as refused:
        world.send()
    assert "NotProxy" in refused.value.failures[0]
    assert world.chain.weight_calls == [] and world.sender.state.days == {}


def test_only_one_new_vector_per_day():
    world = World()
    assert world.send()["sent"]
    scores = dict(world.scores)
    first = world.standings[0].hotkey
    scores[first] = replace(scores[first], q=F(1, 100))
    other = build_day(netuid=NETUID, day=DAY, standings=world.standings, scores=scores,
                      owner_uid=OWNER_UID)
    assert other.vector.sha256 != world.result.vector.sha256
    world.chain.advance(400)
    with pytest.raises(VectorRefused) as refused:
        world.send(other)
    assert refused.value.failures == ["check 6: another new vector was already accepted for this day"]
    assert not world.plan(other)["ok"]
    assert len(world.chain.weight_calls) == 1
    # the next day's vector is a new day
    tomorrow = build_day(netuid=NETUID, day="2026-12-03", standings=world.standings,
                         scores=scores, owner_uid=OWNER_UID)
    assert world.send(tomorrow, now=NOW + timedelta(days=1))["sent"]


def test_the_same_vector_is_sent_again_every_tempo_for_24_hours():
    world = World()
    assert world.send()["sent"]
    world.chain.advance(50)
    early = world.send()
    assert early["sent"] is False and "rate limit" in early["reason"]
    world.chain.advance(100)
    waiting = world.send()
    assert waiting["sent"] is False and "one tempo after the last" in waiting["reason"]
    world.chain.advance(215)  # 365 blocks after the first send; 85 blocks into the tempo
    again = world.send()
    assert again["sent"] is True and world.sender.state.days[DAY]["sends"] == 2
    world.chain.advance(400)
    late = world.send(now=NOW + timedelta(hours=24, minutes=1))
    assert late["sent"] is False and "24 hours are over" in late["reason"]
    assert len(world.chain.weight_calls) == 2


def test_no_send_in_the_last_blocks_of_a_tempo():
    world = World()
    world.chain.block = 360 * 5 - 8  # eight blocks before the epoch
    report = world.send()
    assert report["sent"] is False and "quiet window" in report["reason"]
    assert world.chain.weight_calls == [] and world.loaded == []
    world.chain.advance(20)
    assert world.send()["sent"] is True


def test_send_timing_rules():
    world = World()
    settings = world.chain.weights_settings(NETUID)
    assert send_timing(current_block=1000, last_block=None, chain_settings=settings).due
    assert not send_timing(current_block=1000, last_block=950, chain_settings=settings).due
    assert not send_timing(current_block=1000, last_block=800, chain_settings=settings).due
    assert send_timing(current_block=1000, last_block=640, chain_settings=settings).due
    unknown = replace(settings, blocks_until_next_epoch=None)
    assert not send_timing(current_block=1000, last_block=None, chain_settings=unknown).due


def test_state_survives_a_restart(tmp_path):
    world = World()
    world.send()
    path = tmp_path / "sender-state.json"
    world.sender.state.save(str(path))
    loaded = SenderState.load(str(path))
    assert loaded.to_dict() == world.sender.state.to_dict()
    assert loaded.other_vector_today(world.result.vector) is False
    assert loaded.last_block(world.result.vector) == world.chain.block
    assert SenderState.load(str(tmp_path / "missing.json")).days == {}
    restarted = WeightSender(world.settings, world.chain, state=loaded, key_loader=world._load)
    report = restarted.send(world.result, published_sha256=world.result.vector.sha256,
                            registry_hotkeys=world.registry, now=NOW)
    assert report["sent"] is False  # sent a moment ago: not due again


# ------------------------------------------------------------- the outage ----


def test_outage_sends_the_last_valid_vector_for_at_most_48_more_hours():
    world = World()
    assert world.send()["sent"]
    world.chain.advance(400)
    during = world.sender.send_outage_vector(now=NOW + timedelta(hours=30))
    assert during["sent"] is True and during["outage"] is True
    assert during["vector_sha256"] == world.result.vector.sha256
    world.chain.advance(400)
    assert world.sender.send_outage_vector(now=NOW + timedelta(hours=72))["sent"] is True
    world.chain.advance(400)
    with pytest.raises(VectorRefused) as refused:
        world.sender.send_outage_vector(now=NOW + timedelta(hours=72, minutes=1))
    assert "the Keeper acts" in refused.value.failures[0]
    assert len(world.chain.weight_calls) == 3


def test_outage_with_no_earlier_vector_is_refused_and_a_removed_uid_is_left_out():
    world = World()
    with pytest.raises(VectorRefused):
        world.sender.send_outage_vector(now=NOW)
    world.send()
    world.chain.advance(400)
    world.chain.remove(7)
    report = world.sender.send_outage_vector(now=NOW + timedelta(hours=30))
    assert report["sent"] is True and report["outage"] is True
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [7]
    assert "no longer on the chain" in report["removed_since_snapshot"][0]["reason"]
    assert 7 not in world.chain.weight_calls[-1]["chain_uids"]


def test_outage_leaves_out_a_newcomer_on_a_stored_uid():
    """FC-1: the outage path must not pay a newcomer that took a citizen's UID."""
    world = World()
    world.send()
    world.chain.advance(400)
    newcomer = throwaway_keypair()
    world.chain.register(20, newcomer.ss58_address)
    report = world.sender.send_outage_vector(now=NOW + timedelta(hours=30))
    assert report["sent"] is True
    assert report["removed_since_snapshot"][0]["chain_hotkey"] == newcomer.ss58_address
    assert 20 not in world.chain.weight_calls[-1]["chain_uids"]


def test_outage_refuses_a_stored_vector_without_hotkeys():
    world = World()
    world.send()
    world.chain.advance(400)
    del world.sender.state.last_valid["hotkeys"]  # a state file from an older build
    with pytest.raises(VectorRefused) as refused:
        world.sender.send_outage_vector(now=NOW + timedelta(hours=30))
    assert "no citizen hotkeys" in refused.value.failures[0]


# ------------------------------- citizens the chain replaced since the snapshot (FC-1) ----


def _sent_entries(world):
    call = world.chain.weight_calls[-1]
    return dict(zip(call["chain_uids"], call["chain_values"]))


def test_a_citizen_replaced_after_the_first_send_is_left_out_and_the_rest_is_sent():
    world = World()
    assert world.send()["sent"]
    world.chain.advance(400)
    newcomer = throwaway_keypair()
    world.chain.register(20, newcomer.ss58_address)  # a newcomer takes the lowest citizen's UID
    report = world.send(now=NOW + timedelta(hours=2))
    assert report["sent"] is True and len(world.chain.weight_calls) == 2
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [20]
    assert report["removed_since_snapshot"][0]["chain_hotkey"] == newcomer.ss58_address
    expected = dict(zip(world.result.vector.uids, world.result.vector.units))
    del expected[20]
    assert _sent_entries(world) == expected  # every other entry unchanged
    assert report["sent_entries"] == len(world.result.vector.uids) - 1
    assert world.sender.state.days[DAY]["sha256"] == world.result.vector.sha256  # still the published vector


def test_a_citizen_replaced_before_the_first_send_is_left_out():
    world = World()
    world.chain.register(19, throwaway_keypair().ss58_address)
    report = world.send()
    assert report["sent"] is True
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [19]
    assert 19 not in _sent_entries(world)
    assert world.sender.state.last_valid["hotkeys"]["19"] == world.registry[19]


def test_a_hotkey_swap_by_the_citizens_own_coldkey_keeps_the_entry():
    world = World()
    assert world.send()["sent"]
    world.chain.advance(400)
    world.chain.swap_hotkey(5, throwaway_keypair().ss58_address)
    report = world.send(now=NOW + timedelta(hours=2))
    assert report["sent"] is True and report["removed_since_snapshot"] == []
    assert [entry["uid"] for entry in report["kept_hotkey_swaps"]] == [5]
    assert _sent_entries(world) == dict(zip(world.result.vector.uids, world.result.vector.units))


def test_a_newcomer_with_another_coldkey_is_not_taken_for_a_swap():
    world = World()
    assert world.send()["sent"]
    world.chain.advance(400)
    world.chain.register(5, throwaway_keypair().ss58_address, coldkey_ss58="someone-else")
    report = world.send(now=NOW + timedelta(hours=2))
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [5]
    assert report["kept_hotkey_swaps"] == []


def test_a_swap_never_seen_with_its_coldkey_is_left_out():
    """When in doubt no weight goes to a key that may not be a citizen."""
    world = World()
    world.chain.swap_hotkey(5, throwaway_keypair().ss58_address)  # before the first send
    report = world.send()
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [5]


def test_without_coldkeys_from_the_backend_every_replaced_uid_is_left_out():
    known = {"5": {"hotkey": "hk-5", "coldkey": "ck-5"}}
    changes = chain_changes({5: "hk-5", 6: "hk-6"}, {5: "hk-5b", 6: "hk-6"}, {}, known)
    assert [(change.uid, change.kept) for change in changes] == [(5, False)]
    kept = chain_changes({5: "hk-5"}, {5: "hk-5b"}, {5: "ck-5"}, known)
    assert [(change.uid, change.kept) for change in kept] == [(5, True)]


def test_the_published_hash_is_checked_before_anything_is_left_out():
    world = World()
    world.chain.register(20, throwaway_keypair().ss58_address)
    with pytest.raises(VectorRefused) as refused:
        world.send(published_sha256="0" * 64)
    assert refused.value.failures[0].startswith("check 5")
    assert world.chain.weight_calls == []


def test_leaving_out_the_largest_entry_is_refused_not_rescaled():
    world = World()
    vector = world.result.vector
    top_uid = max(zip(vector.units, vector.uids))[1]
    assert top_uid != OWNER_UID
    world.chain.register(top_uid, throwaway_keypair().ss58_address)
    with pytest.raises(VectorRefused) as refused:
        world.send()
    assert "removes the largest entry" in refused.value.failures[0]
    assert world.chain.weight_calls == []


def test_the_dry_run_shows_what_would_be_left_out():
    world = World(live=False)
    world.chain.register(20, throwaway_keypair().ss58_address)
    report = world.plan()
    assert report["ok"] is True and report["mode"] == "dry-run"
    assert [entry["uid"] for entry in report["removed_since_snapshot"]] == [20]
    assert 20 not in report["chain_plan"]["chain_uids"]
    assert world.chain.weight_calls == []


def test_outage_still_needs_the_guard():
    world = World()
    world.send()
    world.chain.advance(400)
    world.sender.settings = replace(world.settings, mode=Mode.DRY_RUN, key_path=None)
    with pytest.raises(GuardError):
        world.sender.send_outage_vector(now=NOW + timedelta(hours=30))
    assert len(world.chain.weight_calls) == 1


def test_a_chain_error_at_send_time_is_not_recorded_as_a_send():
    world = World()

    def broken(**kwargs):
        raise FakeChainError("Custom", "the node went away")

    world.chain.send_weights = broken
    with pytest.raises(FakeChainError):
        world.send()
    assert world.sender.state.days[DAY]["sends"] == 0
    assert world.sender.state.days[DAY]["last_block"] is None
