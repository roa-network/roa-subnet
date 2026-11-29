"""Tests for roa.governance.proposals and roa.governance.ballots."""

import pytest
from bittensor import timelock

from core_helpers import (
    DOCS,
    NETUID,
    REVEAL_ROUND,
    T0_TEXT,
    FakeSealer,
    cast,
    caster_for,
    citizens_world,
    digest,
    monday_record,
    oath_form,
)
from roa.common import DryRunOnly, Settings
from roa.common.chain import commitment_space
from roa.common.testing import throwaway_keypair
from roa.governance import ballots, proposals
from roa.governance.ballots import (
    BallotCaster,
    BallotError,
    SealedBallot,
    ballot_commitment,
    ballot_line,
    current_head,
    parse_ballot_line,
    read_opened_payload,
    seal_ballot,
    strip_scale_prefix,
)
from roa.governance.proposals import (
    KIND_AMENDMENT,
    KIND_LAW,
    KIND_SCORING,
    MondayRecord,
    ProposalError,
    ProposalRef,
    Sponsor,
    build_f04,
    verify_proposal,
    verify_roll_proof,
)
from roa.registry.forms import F04, SignedForm, sign_text
from roa.registry.oath import KIND_BALLOT, SlotLink, next_head, oath_hash, verify_oath

NUMBERS = (17, 18)
OATH_HEAD = oath_hash(DOCS.constitution.sha256)


# ---------------------------------------------------------------- proposals ----


def _proposal_text(keys, **changes):
    fields = dict(
        week_of="2026-11-30",
        title="A law on public works",
        kind=KIND_LAW,
        proposer=Sponsor(1, keys[0].ss58_address),
        co_sponsor_1=Sponsor(2, keys[1].ss58_address),
        co_sponsor_2=Sponsor(3, keys[2].ss58_address),
        full_text_sha256=digest("full text"),
        reasons="Public works need a rule.",
        cost="USD 0.00; no money is needed",
        enters_into_force="2026-12-07",
    )
    fields.update(changes)
    return build_f04(**fields)


def _signed_proposal(chain, keys, signers=None, **changes):
    text = _proposal_text(keys, **changes)
    signers = signers or keys[:3]
    blocks = tuple(
        sign_text(text, key, form=F04, netuid=NETUID, uid=index + 1, block=chain.block, time=T0_TEXT)
        for index, key in enumerate(signers)
    )
    return SignedForm(text=text, signatures=blocks)


def test_a_proposal_with_three_good_signatures_is_accepted():
    chain, registry, keys = citizens_world(4)
    form = _signed_proposal(chain, keys)
    result = verify_proposal(form, netuid=NETUID, uid_hotkeys=chain.uid_hotkeys(NETUID),
                             citizen_hotkeys=[c.hotkey for c in registry.active()])
    assert result["sha256"] == form.sha256 and result["kind"] == KIND_LAW
    assert result["title"] == "A law on public works"
    assert result["sponsors"] == [key.ss58_address for key in keys[:3]]


def test_proposals_that_are_refused():
    chain, registry, keys = citizens_world(4)
    citizens = [c.hotkey for c in registry.active()]
    view = chain.uid_hotkeys(NETUID)
    good = _signed_proposal(chain, keys)
    two = SignedForm(text=good.text, signatures=good.signatures[:2])
    with pytest.raises(ProposalError, match="three signature blocks"):
        verify_proposal(two, netuid=NETUID, uid_hotkeys=view, citizen_hotkeys=citizens)
    # the second block is signed by a citizen the form does not name
    text = _proposal_text(keys)
    blocks = [sign_text(text, key, form=F04, netuid=NETUID, uid=uid, block=chain.block, time=T0_TEXT)
              for key, uid in ((keys[0], 1), (keys[3], 4), (keys[2], 3))]
    with pytest.raises(ProposalError, match="not signed by the citizen"):
        verify_proposal(SignedForm(text=text, signatures=tuple(blocks)), netuid=NETUID,
                        uid_hotkeys=view, citizen_hotkeys=citizens)
    # a co-sponsor that is not a citizen
    with pytest.raises(ProposalError, match="not a citizen"):
        verify_proposal(good, netuid=NETUID, uid_hotkeys=view, citizen_hotkeys=citizens[:2])
    # a changed text no longer fits the signatures
    changed = SignedForm(text=good.text.replace("public works", "private works"),
                         signatures=good.signatures)
    with pytest.raises(ProposalError):
        verify_proposal(changed, netuid=NETUID, uid_hotkeys=view, citizen_hotkeys=citizens)


def test_proposal_text_rules():
    keys = [throwaway_keypair() for _ in range(3)]
    with pytest.raises(ProposalError, match="kind"):
        _proposal_text(keys, kind="decree")
    with pytest.raises(ProposalError, match="marked comparison"):
        _proposal_text(keys, kind=KIND_AMENDMENT)
    assert "marked comparison: " + digest("diff") in _proposal_text(
        keys, kind=KIND_AMENDMENT, comparison_sha256=digest("diff"))
    with pytest.raises(ProposalError, match="scoring law"):
        _proposal_text(keys, kind=KIND_SCORING)
    with pytest.raises(ProposalError, match="200 words"):
        _proposal_text(keys, reasons=" ".join(["word"] * 201))
    with pytest.raises(ProposalError, match="three different"):
        _proposal_text(keys, co_sponsor_2=Sponsor(1, keys[0].ss58_address))
    with pytest.raises(ProposalError):
        _proposal_text(keys, full_text_sha256="abc")
    text = _proposal_text(keys)
    assert text.split("\n")[1] == "Form: F-04 Proposal" and len(text.split("\n")) == 14
    assert "For a change of the scoring law: not applicable" in text


def test_monday_record_and_roll_proofs():
    chain, registry, keys = citizens_world(7)
    record = monday_record(chain, registry)
    assert record.roll == tuple(sorted(key.ss58_address for key in keys))
    assert record.proposal_numbers == NUMBERS
    document = record.to_dict()
    assert document["roll_size"] == 7 and document["roll_root"] == record.roll_root()
    assert document["reveal_round"] == REVEAL_ROUND
    for hotkey in record.roll:
        proof = record.roll_proof(hotkey)
        assert verify_roll_proof(proof)
        forged = dict(proof, hotkey=throwaway_keypair().ss58_address)
        assert not verify_roll_proof(forged)
    assert not verify_roll_proof({"hotkey": "x"})
    other = monday_record(chain, registry, reveal_round=REVEAL_ROUND + 1)
    assert other.sha256 != record.sha256 and other.roll_root() == record.roll_root()


def test_monday_record_refuses_bad_input():
    chain, registry, _ = citizens_world(3)
    good = monday_record(chain, registry)
    with pytest.raises(ProposalError):
        monday_record(chain, registry, roll=tuple(reversed(good.roll)))
    with pytest.raises(ProposalError):
        monday_record(chain, registry, founder_run=(throwaway_keypair().ss58_address,))
    with pytest.raises(ProposalError):
        monday_record(chain, registry, window_first_block=10, window_last_block=5)
    with pytest.raises(ProposalError):
        monday_record(chain, registry, reveal_round=0)
    with pytest.raises(ProposalError):
        monday_record(chain, registry, proposals=(ProposalRef(17, digest("a"), KIND_LAW),
                                                  ProposalRef(17, digest("b"), KIND_LAW)))
    with pytest.raises(ProposalError):
        ProposalRef(0, digest("a"), KIND_LAW)
    with pytest.raises(ProposalError):
        ProposalRef(1, "abc", KIND_LAW)


# ------------------------------------------------------------ the ballot line ----


def test_the_example_of_form_f05():
    line = ballot_line([(17, "Y"), (18, "N"), (19, "A")])
    assert line == "ROA1|P17:Y|P18:N|P19:A"
    assert parse_ballot_line(line, (17, 18, 19)) == {17: "Y", 18: "N", 19: "A"}


@pytest.mark.parametrize(
    "line",
    [
        "ROA1|P18:N|P17:Y",  # not in the order of Monday's record
        "ROA1|P17:Y",  # a proposal is missing
        "ROA1|P17:Y|P18:N|P19:A",  # one too many
        "ROA1|P17:X|P18:N",  # not a choice
        "ROA1|P017:Y|P18:N",  # leading zero
        "ROA2|P17:Y|P18:N",  # another prefix
        "ROA1|17:Y|P18:N",
        "ROA1|P17Y|P18:N",
        "ROA1|P17:Y|P18:N|",
        "roa1|P17:Y|P18:N",
        " ROA1|P17:Y|P18:N",
        "",
    ],
)
def test_ballot_lines_that_are_not_readable(line):
    with pytest.raises(BallotError):
        parse_ballot_line(line, NUMBERS)


def test_ballot_line_builder_refuses_bad_input():
    for bad in ([], [(17, "Y"), (17, "N")], [(0, "Y")], [(17, "yes")], [(True, "Y")]):
        with pytest.raises(BallotError):
            ballot_line(bad)
    with pytest.raises(BallotError, match="512"):
        ballot_line([(number, "Y") for number in range(1000, 1100)])
    with pytest.raises(BallotError):
        parse_ballot_line(None, NUMBERS)


def test_scale_prefix_is_removed_only_when_it_fits():
    line = b"ROA1|P17:Y|P18:N"
    assert strip_scale_prefix(bytes([len(line) << 2]) + line) == line
    long_line = b"x" * 100
    two_byte = ((100 << 2) | 1).to_bytes(2, "little") + long_line
    assert strip_scale_prefix(two_byte) == long_line
    four_byte = ((100 << 2) | 2).to_bytes(4, "little") + long_line
    assert strip_scale_prefix(four_byte) == long_line
    assert strip_scale_prefix(bytes([(len(line) + 1) << 2]) + line) is None
    assert strip_scale_prefix(b"") is None
    assert strip_scale_prefix(b"\x03abc") is None


def test_an_opened_payload_is_read_with_or_without_a_length_prefix():
    line = "ROA1|P17:Y|P18:N"
    raw = line.encode()
    assert read_opened_payload(raw) == line
    assert read_opened_payload(bytes([len(raw) << 2]) + raw) == line
    assert read_opened_payload(b"something else") is None
    assert read_opened_payload(b"") is None
    assert read_opened_payload(b"ROA1|" + b"\xff\xfe") is None
    # a plain line is never cut by mistake: "R" would read as a 4-byte length prefix
    assert strip_scale_prefix(raw) is None


# ------------------------------------------------------------------ sealing ----


def test_sealing_with_the_real_timelock_fits_the_chain():
    """bittensor.timelock.encrypt is local. Nothing is decrypted here (that needs drand)."""
    line = "ROA1|P17:Y|P18:N"
    round_number = timelock.current_round() + 100_000
    sealed = seal_ballot(line, round_number, NUMBERS)
    assert sealed.reveal_round == round_number
    assert line.encode() not in sealed.encrypted
    assert len(sealed.encrypted) <= 1024
    info, head, link = ballot_commitment(sealed, OATH_HEAD)
    assert link == SlotLink(KIND_BALLOT, sealed.payload_sha256)
    assert head == next_head(OATH_HEAD, link)
    assert list(info["fields"][0]) == ["TimelockEncrypted"]
    assert info["fields"][0]["TimelockEncrypted"]["reveal_round"] == round_number
    assert info["fields"][1] == {"Sha256": "0x" + head}
    assert commitment_space(info) == len(sealed.encrypted) + 32
    # sealing the same line twice gives different bytes: nobody can match ballots by their bytes
    assert seal_ballot(line, round_number, NUMBERS).encrypted != sealed.encrypted
    # the longest ballot line allowed still fits the chain's limit for a sealed field
    long_numbers = tuple(range(100_000, 100_050))  # 4 + 50 x 10 = 504 bytes
    long_line = ballot_line([(number, "A") for number in long_numbers])
    assert 500 < len(long_line) <= 512
    assert len(seal_ballot(long_line, round_number, long_numbers).encrypted) <= 1024


def test_sealing_refuses_a_bad_line_a_past_round_or_a_cheating_sealer():
    with pytest.raises(BallotError):
        seal_ballot("ROA1|P17:Y", 10**9, NUMBERS)
    with pytest.raises(Exception):
        seal_ballot("ROA1|P17:Y|P18:N", 1, NUMBERS)  # round 1 is long past
    with pytest.raises(BallotError, match="another round"):
        seal_ballot("ROA1|P17:Y|P18:N", 500, NUMBERS, sealer=lambda line, r: (b"x" * 50, r + 1))
    with pytest.raises(BallotError):
        SealedBallot(encrypted=b"x" * 1025, reveal_round=5)
    with pytest.raises(BallotError):
        SealedBallot(encrypted=b"", reveal_round=5)
    with pytest.raises(BallotError):
        ballot_commitment(SealedBallot(b"x", 5), "not-a-hash")


# ------------------------------------------------------------------ casting ----


def test_prepare_is_a_dry_run():
    chain, registry, keys = citizens_world(3)
    record = monday_record(chain, registry)
    caster = BallotCaster(Settings(netuid=NETUID), chain, sealer=FakeSealer(chain))
    before = len(chain.commitment_calls)
    report = caster.prepare(hotkey_ss58=keys[0].ss58_address, line="ROA1|P17:Y|P18:N",
                            reveal_round=record.reveal_round, proposal_numbers=NUMBERS)
    assert report["ok"] and report["mode"] == "dry-run"
    assert report["previous_head"] == OATH_HEAD
    assert report["sealed_bytes"] == 244 + 16
    assert len(chain.commitment_calls) == before
    with pytest.raises(DryRunOnly):
        caster.cast(line="ROA1|P17:Y|P18:N", reveal_round=record.reveal_round,
                    proposal_numbers=NUMBERS)
    assert len(chain.commitment_calls) == before


def test_a_hotkey_without_an_oath_cannot_prepare_a_ballot():
    chain, registry, keys = citizens_world(2)
    stranger = throwaway_keypair()
    chain.register(50, stranger.ss58_address)
    caster = BallotCaster(Settings(netuid=NETUID), chain, sealer=FakeSealer(chain))
    with pytest.raises(BallotError, match="not sworn the Oath"):
        caster.prepare(hotkey_ss58=stranger.ss58_address, line="ROA1|P17:Y|P18:N",
                       reveal_round=REVEAL_ROUND, proposal_numbers=NUMBERS)


def test_cast_writes_the_sealed_line_and_the_new_head():
    chain, registry, keys = citizens_world(3)
    record = monday_record(chain, registry)
    key = keys[0]
    chain.advance(10)
    report = cast(chain, key, "ROA1|P17:Y|P18:N", record, FakeSealer(chain))
    assert report["sent"] and report["mode"] == "live" and report["is_mainnet"] is False
    slot = chain.commitment(NETUID, key.ss58_address)
    assert len(slot.timelocked) == 1 and slot.timelocked[0].reveal_round == REVEAL_ROUND
    link = SlotLink(**report["link"])
    assert slot.sha256 == (next_head(OATH_HEAD, link),) == (report["new_head"],)
    assert current_head(chain, NETUID, key.ss58_address) == report["new_head"]


def test_voting_again_replaces_the_slot_and_extends_the_chain():
    chain, registry, keys = citizens_world(3)
    record = monday_record(chain, registry)
    key = keys[0]
    sealer = FakeSealer(chain)
    chain.advance(10)
    first = cast(chain, key, "ROA1|P17:Y|P18:N", record, sealer)
    chain.advance(10)
    second = cast(chain, key, "ROA1|P17:N|P18:N", record, sealer)
    assert second["previous_head"] == first["new_head"]
    slot = chain.commitment(NETUID, key.ss58_address)
    assert len(slot.timelocked) == 1  # one slot: the first sealed ballot is gone
    assert slot.sha256 == (second["new_head"],)
    links = [SlotLink(**first["link"]), SlotLink(**second["link"])]
    # the Oath is still provable from the slot through the two links
    form = oath_form(chain, key, 1)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=DOCS.constitution.sha256,
                        chain=chain, links=links)
    assert check.proven_by == "chain" and check.links == 2
    # after the round the chain opens the ballot and the head stays in the slot
    chain.advance(100)
    assert chain.reveal(REVEAL_ROUND) == 1
    after = chain.commitment(NETUID, key.ss58_address)
    assert after.timelocked == () and after.sha256 == (second["new_head"],)
    assert chain.revealed(NETUID, key.ss58_address)[-1].data == b"ROA1|P17:N|P18:N"
    assert verify_oath(form, netuid=NETUID, constitution_in_force=DOCS.constitution.sha256,
                       chain=chain, links=links).proven_by == "chain"


def test_cast_refuses_an_unreadable_line_before_anything_is_sent():
    chain, registry, keys = citizens_world(2)
    record = monday_record(chain, registry)
    before = len(chain.commitment_calls)
    with pytest.raises(BallotError):
        cast(chain, keys[0], "ROA1|P18:N|P17:Y", record, FakeSealer(chain))
    assert len(chain.commitment_calls) == before


def test_a_removed_citizen_cannot_cast():
    chain, registry, keys = citizens_world(2)
    record = monday_record(chain, registry)
    chain.remove(1)
    with pytest.raises(BallotError):
        cast(chain, keys[0], "ROA1|P17:Y|P18:N", record, FakeSealer(chain))
