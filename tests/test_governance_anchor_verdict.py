"""Tests for roa.governance.anchor and roa.governance.verdict."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from core_helpers import NETUID, REVEAL_ROUND, FakeSealer, cast, citizens_world, digest, monday_record
from roa.common import DryRunOnly, Settings
from roa.common.chain import ACTION_SET_COMMITMENT, sha256_field
from roa.common.fakechain import FakeChainError
from roa.common.testing import live_test_settings, throwaway_keypair
from roa.common.testing import test_permit as permit_for
from roa.governance.anchor import (
    KIND_MONDAY_RECORD,
    KIND_TALLY,
    AnchorError,
    AnchorLog,
    AnchorPayload,
    AnchorWriter,
    anchor_commitment,
    chain_head,
    genesis_head,
    monday_anchor,
    tally_anchor,
    verdict_anchor,
    verify_anchors,
)
from roa.governance.proposals import KIND_CONSTITUTION, KIND_LAW, ProposalRef
from roa.governance.tally import (
    OUTCOME_KEEPER_DECIDES,
    OUTCOME_PASSED,
    count,
    observe_ballots,
    snapshot_ballots,
)
from roa.governance.verdict import (
    DECISION_ADOPT,
    DECISION_CONSENT,
    DECISION_REJECT,
    DECISION_VETO,
    STATUS_ADOPTED,
    STATUS_AWAITING_CONSENT,
    STATUS_AWAITING_KEEPER,
    STATUS_FAILED,
    STATUS_IN_FORCE,
    STATUS_LAPSED,
    STATUS_NO_VERDICT,
    STATUS_REJECTED,
    STATUS_RERUN,
    STATUS_VETO_WINDOW,
    STATUS_VETOED,
    VETO_GROUNDS,
    KeeperVerdict,
    VerdictError,
    attach_signature,
    draft_verdict,
    sign_verdict,
    standing,
    verify_verdict,
)
from roa.registry.oath import KIND_ANCHOR, SlotLink, next_head

TALLY_TIME = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)


def _week(choices, citizens=10, founding_period=False, proposals=None):
    chain, registry, keys = citizens_world(citizens, founding_period)
    proposals = proposals or (ProposalRef(17, digest("proposal 17"), KIND_LAW),)
    record = monday_record(chain, registry, proposals=proposals)
    sealer = FakeSealer(chain)
    chain.advance(10)
    number = proposals[0].number
    for index, choice in enumerate(choices):
        if choice != "-":
            cast(chain, keys[index], f"ROA1|P{number}:{choice}", record, sealer)
    chain.advance(7_300)  # past the window: its last block is finalised
    snapshots = snapshot_ballots(chain, record)  # the Clerk's snapshot, after the close
    chain.reveal(REVEAL_ROUND)
    tally = count(record, observe_ballots(chain, record, snapshots))
    return chain, registry, keys, record, tally


def _anchoring(chain):
    """A registered hotkey that anchors (the Republic's validator hotkey, say)."""
    key = throwaway_keypair()
    chain.register(0, key.ss58_address)
    log = AnchorLog(netuid=NETUID, anchor_address=key.ss58_address)
    writer = AnchorWriter(live_test_settings(NETUID), chain, log, key_loader=lambda path: key)
    return key, log, writer


# ------------------------------------------------------------------ anchors ----


def test_anchor_payloads_of_the_record_and_the_tally():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    monday = monday_anchor(record)
    assert monday.kind == KIND_MONDAY_RECORD and monday.leaves == 10
    assert monday.document_sha256 == record.sha256 and monday.merkle_root == record.roll_root()
    after = tally_anchor(tally)
    assert after.kind == KIND_TALLY and after.leaves == len(tally.ballots) == 10
    assert after.document_sha256 == tally.sha256 and after.merkle_root == tally.ballots_root()
    assert monday.digest() == monday_anchor(record).digest() != after.digest()
    with pytest.raises(AnchorError):
        AnchorPayload("minutes", NETUID, "2026-11-30", digest("a"), digest("b"), 1)
    with pytest.raises(AnchorError):
        AnchorPayload(KIND_TALLY, NETUID, "2026-11-30", "abc", digest("b"), 1)


def test_the_anchor_is_a_plan_until_the_guard_allows_a_write():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, _ = _anchoring(chain)
    dry = AnchorWriter(Settings(netuid=NETUID), chain, log)
    before = len(chain.commitment_calls)
    report = dry.plan(monday_anchor(record))
    assert report["ok"] and report["mode"] == "dry-run"
    assert report["previous_head"] == genesis_head(NETUID, key.ss58_address)
    assert report["info"] == {"fields": [{"Sha256": "0x" + report["new_head"]}]}
    assert report["chain_plan"]["function"] == "set_commitment"
    with pytest.raises(DryRunOnly):
        dry.write(monday_anchor(record))
    assert len(chain.commitment_calls) == before and log.entries == []


def test_anchors_form_a_hash_chain_in_one_slot():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    first = writer.write(monday_anchor(record))
    assert first["sent"] and first["is_mainnet"] is False
    assert chain_head(chain, NETUID, key.ss58_address) == first["new_head"]
    chain.advance(50)
    second = writer.write(tally_anchor(tally))
    assert second["previous_head"] == first["new_head"]
    # one slot, one field: the head. The earlier anchor is reached through the log.
    slot = chain.commitment(NETUID, key.ss58_address)
    assert slot.sha256 == (second["new_head"],) and slot.timelocked == ()
    genesis = genesis_head(NETUID, key.ss58_address)
    walked = next_head(genesis, SlotLink(KIND_ANCHOR, monday_anchor(record).digest()))
    walked = next_head(walked, SlotLink(KIND_ANCHOR, tally_anchor(tally).digest()))
    assert walked == second["new_head"] == log.head()
    assert log.verify() and verify_anchors(chain, log)
    assert log.contains(tally_anchor(tally)) and len(log.entries) == 2


def test_a_changed_or_shortened_log_no_longer_fits_the_chain(tmp_path):
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    writer.write(monday_anchor(record))
    writer.write(tally_anchor(tally))
    path = tmp_path / "anchors.json"
    log.save(str(path))
    loaded = AnchorLog.load(str(path))
    assert loaded.to_dict() == log.to_dict() and verify_anchors(chain, loaded)
    # a changed tally: the payload no longer leads to the stored head
    forged = AnchorLog.from_dict(log.to_dict())
    forged.entries = [dict(entry) for entry in forged.entries]
    forged.entries[1] = dict(forged.entries[1],
                             payload=dict(forged.entries[1]["payload"], document_sha256=digest("x")))
    assert not forged.verify() and not verify_anchors(chain, forged)
    # a dropped anchor: the log walks, but it does not end at the head on the chain
    short = AnchorLog(NETUID, key.ss58_address, entries=log.entries[:1])
    assert short.verify() and not verify_anchors(chain, short)
    with pytest.raises(AnchorError, match="not the head of the anchor log"):
        AnchorWriter(live_test_settings(NETUID), chain, short,
                     key_loader=lambda p: key).write(tally_anchor(tally))
    with pytest.raises(AnchorError, match="was changed"):
        AnchorWriter(live_test_settings(NETUID), chain, forged,
                     key_loader=lambda p: key).plan(tally_anchor(tally))


def test_a_pending_anchor_is_saved_before_the_send_and_a_crash_is_recovered(tmp_path):
    """K-2: a crash between the send and the log write is finished from the record."""
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key = throwaway_keypair()
    chain.register(0, key.ss58_address)
    saved: list = []

    def save(log):
        log.save(str(tmp_path / "anchors.json"))
        saved.append(log.to_dict())

    log = AnchorLog(netuid=NETUID, anchor_address=key.ss58_address)
    writer = AnchorWriter(live_test_settings(NETUID), chain, log, key_loader=lambda p: key, save=save)
    first = writer.write(monday_anchor(record))
    assert saved[0]["pending"]["new_head"] == first["new_head"] and saved[0]["entries"] == []
    assert "pending" not in saved[-1] and len(saved[-1]["entries"]) == 1
    chain.advance(50)
    saved.clear()
    second = writer.write(tally_anchor(tally))
    # the disk as it was at the moment of the send: the send landed, the log write did not
    crashed = AnchorLog.from_dict(saved[0])
    assert crashed.pending["new_head"] == second["new_head"] and len(crashed.entries) == 1
    again = AnchorWriter(live_test_settings(NETUID), chain, crashed, key_loader=lambda p: key)
    with pytest.raises(AnchorError, match="pending anchor"):
        again.plan(tally_anchor(tally))
    assert again.recover_pending()["recovered"] is True
    assert crashed.pending is None and len(crashed.entries) == 2 and verify_anchors(chain, crashed)
    with pytest.raises(AnchorError, match="no pending anchor"):
        again.recover_pending()


def test_a_pending_anchor_that_never_landed_is_dropped():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    writer.write(monday_anchor(record))
    planned = writer.plan(tally_anchor(tally))  # the next head, computed but never sent
    log.pending = {"payload": tally_anchor(tally).to_dict(), "previous_head": log.head(), "new_head": planned["new_head"]}
    with pytest.raises(AnchorError, match="does not show the pending anchor"):
        writer.recover_pending()
    log.pending = dict(log.pending, new_head=digest("not the head of this payload"))
    with pytest.raises(AnchorError, match="does not fit its payload"):
        writer.recover_pending()
    assert writer.plan(tally_anchor(tally))["ok"] and log.pending is None  # the chain is unchanged: dropped


def test_a_purged_slot_stops_anchoring_and_says_why():
    """The chain purges a hotkey's slot when its UID is removed: the walk cannot go on."""
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    writer.write(monday_anchor(record))
    chain.remove(0)
    chain.register(0, key.ss58_address)  # even registered again, the slot is empty
    with pytest.raises(AnchorError, match="slot was purged"):
        writer.plan(tally_anchor(tally))


def test_only_the_anchoring_hotkey_can_write_and_it_must_be_registered():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    other = throwaway_keypair()
    wrong = AnchorWriter(live_test_settings(NETUID), chain, log, key_loader=lambda p: other)
    with pytest.raises(AnchorError, match="not the key of the anchoring hotkey"):
        wrong.write(monday_anchor(record))
    # an account that is not registered on the subnet (the Clerk's plain account, or the
    # operator's Weights-proxy key) cannot anchor with a commitment: the chain refuses it
    clerk = throwaway_keypair()
    clerk_log = AnchorLog(netuid=NETUID, anchor_address=clerk.ss58_address)
    clerk_writer = AnchorWriter(live_test_settings(NETUID), chain, clerk_log,
                                key_loader=lambda p: clerk)
    plan = clerk_writer.plan(monday_anchor(record))
    assert not plan["ok"] and "AccountNotAllowedCommit" in plan["chain_plan"]["violations"][0]
    with pytest.raises(AnchorError, match="AccountNotAllowedCommit"):
        clerk_writer.write(monday_anchor(record))
    with pytest.raises(FakeChainError):
        chain.send_commitment(netuid=NETUID, info={"fields": [sha256_field(digest("x"))]},
                              signer=clerk, permit=permit_for(chain, ACTION_SET_COMMITMENT))
    assert clerk_log.entries == []


def test_anchor_refuses_a_slot_it_does_not_understand_or_another_subnet():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    key, log, writer = _anchoring(chain)
    chain.send_commitment(netuid=NETUID,
                          info={"fields": [sha256_field(digest("a")), sha256_field(digest("b"))]},
                          signer=key, permit=permit_for(chain, ACTION_SET_COMMITMENT))
    with pytest.raises(AnchorError, match="exactly one head hash"):
        writer.plan(monday_anchor(record))
    assert not verify_anchors(chain, log)
    with pytest.raises(AnchorError):
        AnchorWriter(live_test_settings(NETUID), chain, AnchorLog(NETUID + 1, key.ss58_address))
    with pytest.raises(AnchorError):
        genesis_head(NETUID, "nonsense")
    info, head, link = anchor_commitment(genesis_head(NETUID, key.ss58_address), monday_anchor(record))
    assert info == {"fields": [{"Sha256": "0x" + head}]} and link.kind == KIND_ANCHOR


# ------------------------------------------------------------------ verdicts ----


def _draft(keeper, tally, decision, **changes):
    fields = dict(netuid=NETUID, proposal_number=17, tally_sha256=tally.sha256, decision=decision,
                  reasons="Reasons are published with the decision.",
                  now=TALLY_TIME + timedelta(hours=5), keeper=keeper.ss58_address)
    fields.update(changes)
    return draft_verdict(**fields)


def test_the_keeper_signs_the_verdict_with_his_own_key():
    chain, registry, keys, record, tally = _week("YYYYYYYNNN")
    keeper = throwaway_keypair()
    draft = _draft(keeper, tally, DECISION_ADOPT)
    assert draft.signature is None
    with pytest.raises(VerdictError, match="not signed"):
        verify_verdict(draft, keeper_address=keeper.ss58_address)
    signed = sign_verdict(draft, keeper)
    verify_verdict(signed, keeper_address=keeper.ss58_address)
    assert signed.to_dict()["signature"].startswith("0x") and signed.key_type == "sr25519"
    # the same thing in two steps: the signature is made elsewhere and attached
    assert attach_signature(draft, signed.signature, "sr25519") == signed
    payload = verdict_anchor(signed.to_dict(), NETUID, record.week_of)
    assert payload.leaves == 1 and payload.document_sha256 == signed.sha256


def test_verdicts_that_are_refused():
    chain, registry, keys, record, tally = _week("YYYYYYYNNN")
    keeper, impostor = throwaway_keypair(), throwaway_keypair()
    draft = _draft(keeper, tally, DECISION_ADOPT)
    with pytest.raises(VerdictError, match="not the Keeper named"):
        sign_verdict(draft, impostor)
    signed = sign_verdict(draft, keeper)
    with pytest.raises(VerdictError, match="published Keeper address"):
        verify_verdict(signed, keeper_address=impostor.ss58_address)
    tampered = replace(signed, reasons="Other reasons.")
    with pytest.raises(VerdictError, match="not the Keeper's signature"):
        verify_verdict(tampered, keeper_address=keeper.ss58_address)
    flipped = replace(signed, decision=DECISION_REJECT)
    with pytest.raises(VerdictError):
        verify_verdict(flipped, keeper_address=keeper.ss58_address)
    with pytest.raises(VerdictError, match="written reasons"):
        _draft(keeper, tally, DECISION_ADOPT, reasons="   ")
    with pytest.raises(VerdictError, match="five grounds"):
        _draft(keeper, tally, DECISION_VETO)
    with pytest.raises(VerdictError, match="five grounds"):
        _draft(keeper, tally, DECISION_VETO, ground="f")
    with pytest.raises(VerdictError, match="only a veto"):
        _draft(keeper, tally, DECISION_ADOPT, ground="a")
    with pytest.raises(VerdictError):
        _draft(keeper, tally, "postpone")
    with pytest.raises(VerdictError):
        _draft(keeper, tally, DECISION_ADOPT, tally_sha256="abc")
    with pytest.raises(VerdictError):
        attach_signature(draft, "0x1234", "sr25519")
    assert list(VETO_GROUNDS) == ["a", "b", "c", "d", "e"]


def _standing(tally, keeper, now, verdict=None, number=17):
    return standing(tally.result(number), tally_sha256=tally.sha256, tally_time=TALLY_TIME, now=now,
                    keeper_address=keeper.ss58_address, verdict=verdict)


def test_a_passed_proposal_waits_48_hours_for_a_veto():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    keeper = throwaway_keypair()
    assert tally.result(17).outcome == OUTCOME_PASSED
    waiting = _standing(tally, keeper, TALLY_TIME + timedelta(hours=47))
    assert waiting.status == STATUS_VETO_WINDOW and not waiting.carried
    carried = _standing(tally, keeper, TALLY_TIME + timedelta(hours=49))
    assert carried.status == STATUS_IN_FORCE and carried.carried


def test_a_veto_needs_a_ground_and_must_come_within_48_hours():
    chain, registry, keys, record, tally = _week("YYYYYYYYNN")
    keeper = throwaway_keypair()
    veto = sign_verdict(_draft(keeper, tally, DECISION_VETO, ground="d"), keeper)
    vetoed = _standing(tally, keeper, TALLY_TIME + timedelta(days=3), veto)
    assert vetoed.status == STATUS_VETOED and not vetoed.carried
    assert "Treasury's solvency" in vetoed.note
    late = sign_verdict(_draft(keeper, tally, DECISION_VETO, ground="d",
                               now=TALLY_TIME + timedelta(hours=49)), keeper)
    with pytest.raises(VerdictError, match="after the 48 hours"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=3), late)
    # the Keeper cannot "reject" a passed proposal: only a veto on one of the five grounds
    reject = sign_verdict(_draft(keeper, tally, DECISION_REJECT), keeper)
    with pytest.raises(VerdictError, match="only be met with a veto"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), reject)


def test_under_75_per_cent_the_keeper_decides_within_7_days():
    chain, registry, keys, record, tally = _week("YYYYYYYNNN")
    keeper = throwaway_keypair()
    assert tally.result(17).outcome == OUTCOME_KEEPER_DECIDES
    waiting = _standing(tally, keeper, TALLY_TIME + timedelta(days=6))
    assert waiting.status == STATUS_AWAITING_KEEPER and not waiting.carried
    adopt = sign_verdict(_draft(keeper, tally, DECISION_ADOPT), keeper)
    adopted = _standing(tally, keeper, TALLY_TIME + timedelta(days=6), adopt)
    assert adopted.status == STATUS_ADOPTED and adopted.carried
    reject = sign_verdict(_draft(keeper, tally, DECISION_REJECT), keeper)
    rejected = _standing(tally, keeper, TALLY_TIME + timedelta(days=6), reject)
    assert rejected.status == STATUS_REJECTED and not rejected.carried
    silent = _standing(tally, keeper, TALLY_TIME + timedelta(days=7, minutes=1))
    assert silent.status == STATUS_NO_VERDICT and not silent.carried
    late = sign_verdict(_draft(keeper, tally, DECISION_ADOPT, now=TALLY_TIME + timedelta(days=8)),
                        keeper)
    with pytest.raises(VerdictError, match="after the 7 days"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=9), late)
    veto = sign_verdict(_draft(keeper, tally, DECISION_VETO, ground="a"), keeper)
    with pytest.raises(VerdictError, match="adopt or reject"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), veto)


def test_a_verdict_for_another_tally_or_from_another_key_is_never_used():
    chain, registry, keys, record, tally = _week("YYYYYYYNNN")
    keeper, impostor = throwaway_keypair(), throwaway_keypair()
    other_tally = sign_verdict(_draft(keeper, tally, DECISION_ADOPT, tally_sha256=digest("other")),
                               keeper)
    with pytest.raises(VerdictError, match="another proposal or another tally"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), other_tally)
    other_number = sign_verdict(_draft(keeper, tally, DECISION_ADOPT, proposal_number=18), keeper)
    with pytest.raises(VerdictError):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), other_number)
    forged = sign_verdict(_draft(impostor, tally, DECISION_ADOPT), impostor)
    with pytest.raises(VerdictError):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), forged)
    unsigned = _draft(keeper, tally, DECISION_ADOPT)
    with pytest.raises(VerdictError, match="not signed"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), unsigned)
    early = sign_verdict(_draft(keeper, tally, DECISION_ADOPT, now=TALLY_TIME - timedelta(hours=1)),
                         keeper)
    with pytest.raises(VerdictError, match="before the tally"):
        _standing(tally, keeper, TALLY_TIME + timedelta(days=1), early)


def test_lapsed_and_rerun_need_no_keeper():
    chain, registry, keys, record, tally = _week("YYY-------")
    keeper = throwaway_keypair()
    assert _standing(tally, keeper, TALLY_TIME + timedelta(days=30)).status == STATUS_LAPSED
    rerun = replace(tally, results=(replace(tally.result(17), outcome="rerun"),))
    assert _standing(rerun, keeper, TALLY_TIME).status == STATUS_RERUN
    with pytest.raises(VerdictError, match="unknown outcome"):
        standing(replace(tally.result(17), outcome="odd"), tally_sha256=tally.sha256,
                 tally_time=TALLY_TIME, now=TALLY_TIME, keeper_address=keeper.ss58_address)


def test_an_amendment_of_the_constitution_needs_the_keepers_consent():
    proposals = (ProposalRef(19, digest("amendment"), KIND_CONSTITUTION),)
    chain, registry, keys, record, tally = _week("YYYYYYYYY-", proposals=proposals)
    keeper = throwaway_keypair()
    waiting = _standing(tally, keeper, TALLY_TIME + timedelta(days=30), number=19)
    assert waiting.status == STATUS_AWAITING_CONSENT and not waiting.carried
    consent = sign_verdict(_draft(keeper, tally, DECISION_CONSENT, proposal_number=19), keeper)
    carried = _standing(tally, keeper, TALLY_TIME + timedelta(days=30), consent, number=19)
    assert carried.status == STATUS_IN_FORCE and carried.carried
    refuse = sign_verdict(_draft(keeper, tally, DECISION_REJECT, proposal_number=19), keeper)
    assert _standing(tally, keeper, TALLY_TIME + timedelta(days=30), refuse,
                     number=19).status == STATUS_REJECTED
    chain, registry, keys, record, failed = _week("YYYYYYYY--", proposals=proposals)
    assert _standing(failed, keeper, TALLY_TIME, number=19).status == STATUS_FAILED
