"""The Oath check after a ballot (oath fix).

The slot holds only a hotkey's LAST write. After a citizen votes, that write is a marked ballot
(two Sha256 fields: the ballot marker, then the commit hash). verify_oath must still find the Oath
commitment itself (slot when the Oath is the latest write, else the block reader), with the block
of the Oath commitment - never of a ballot - and must keep refusing when no Oath commitment exists.

Uses the block reader in roa/common/chain.py and roa/common/fakechain.py
(roa/governance/sealed_vote.py: the ballot marker) placed first, then oathfix.

The signature check of Form F-02 (forms.verify_block) is unchanged by this fix and is replaced by a
no-op here, so that only the on-chain part of the check is under test. The Registry's own form
checks (F-01 Part A, F-03, field_value) are replaced the same way in the Registry tests.

(items 1 and 3; run by the operator on the test suite): OathCheck.oath_block is
the block named in the signed Oath (Form F-02) on every path (the commitment's own block is
OathCheck.commitment_block), and the +-7,200 block window around it applies on every path, the slot
path included - the same Oath gives the same answer whether or not the citizen voted afterwards.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from roa.common.fakechain import FakeChain
from roa.governance import sealed_vote as SV
from roa.registry import oath as O
from roa.registry import store as S

NET = 7
HK = "hk-citizen-oath-1"
UID = 3
CONST_A = hashlib.sha256(b"constitution A").hexdigest()
CONST_B = hashlib.sha256(b"constitution B").hexdigest()
NOW = datetime(2026, 11, 20, 9, 0, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc)


def h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture(autouse=True)
def _no_signature_check(monkeypatch):
    monkeypatch.setattr(O, "verify_block", lambda *args, **kwargs: None)


def f02(constitution: str, signed_block: int, hotkey: str = HK, uid: int = UID, version: str | None = None):
    """Form F-02 for the Constitution, signed (in the test's terms) at signed_block."""
    text = O.build_f02(constitution) if version is None else O.build_f02(constitution, version=version)
    signature = SimpleNamespace(
        hotkey=hotkey, uid=uid, block=signed_block, key_type="sr25519", netuid=NET,
        time="2026-11-20T09:00:00Z", text_sha256=h(text), signature="00" * 64,
    )
    return SimpleNamespace(
        form_id=O.F02,
        signatures=[signature],
        text=text,
        sha256=h(f"f02:{constitution}:{signed_block}:{version}"),
    )


def new_chain() -> FakeChain:
    chain = FakeChain(netuid=NET, block=1000)
    chain.register(UID, HK)
    return chain


def send_oath(chain: FakeChain, constitution: str = CONST_A, version: str | None = None) -> int:
    info = O.oath_commitment_info(constitution) if version is None else O.oath_commitment_info(constitution, version=version)
    return chain.include_commitment(HK, info)


def send_ballot(chain: FakeChain, commit: str = "") -> int:
    return chain.include_commitment(HK, SV.ballot_info(commit or h(f"commit-{chain.block}")))


def check(chain, form, constitution: str = CONST_A, **kwargs):
    return O.verify_oath(form, netuid=NET, constitution_in_force=constitution, chain=chain, **kwargs)


# ----------------------------------------------------------------------------
# verify_oath
# ----------------------------------------------------------------------------


def test_the_oath_as_latest_write_is_proven_by_the_slot():
    chain = new_chain()
    send_oath(chain)
    chain.advance(5)
    result = check(chain, f02(CONST_A, 1000))
    assert result.proven_by == O.PROVEN_SLOT
    assert result.oath_block == 1000


def test_oath_then_ballot_the_oath_is_still_verified_with_its_own_block():
    chain = new_chain()
    index = send_oath(chain)
    chain.advance(40)
    send_ballot(chain)
    slot = chain.commitment(NET, HK)
    assert slot.block == 1040 and slot.sha256[0] == SV.BALLOT_MARKER  # the slot shows the ballot now
    result = check(chain, f02(CONST_A, 1000))
    assert result.proven_by == O.PROVEN_BLOCKS
    assert result.oath_block == 1000  # the Oath's block, never the ballot's
    assert result.oath_extrinsic_index == index
    assert result.oath_sha256 == O.oath_hash(CONST_A)


def test_oath_then_several_ballots_and_an_old_format_write_still_verified():
    chain = new_chain()
    send_oath(chain)
    for _ in range(3):
        chain.advance(30)
        send_ballot(chain)
    chain.advance(30)
    chain.include_commitment(HK, {"fields": [{"Sha256": "0x" + h("an old one-hash write")}]})
    result = check(chain, f02(CONST_A, 1000))
    assert (result.proven_by, result.oath_block) == (O.PROVEN_BLOCKS, 1000)


def test_a_ballot_only_is_refused():
    chain = new_chain()
    send_ballot(chain)
    chain.advance(10)
    with pytest.raises(O.FormError, match="no Oath commitment of this hotkey"):
        check(chain, f02(CONST_A, 1000))


def test_a_marked_ballot_carrying_the_oath_hash_never_counts_as_an_oath():
    chain = new_chain()
    send_ballot(chain, commit=O.oath_hash(CONST_A))  # marker + the Oath hash: still a ballot
    with pytest.raises(O.FormError, match="marked ballot"):
        check(chain, f02(CONST_A, 1000))


def test_no_commitment_at_all_is_refused():
    chain = new_chain()
    chain.advance(3)
    with pytest.raises(O.FormError, match="no commitment from this hotkey"):
        check(chain, f02(CONST_A, 1000))


def test_an_oath_for_another_constitution_is_refused_after_a_ballot():
    # v4 Oath text names no hash (same text for every constitution). To keep testing the
    # "another constitution" refusal after a ballot, the chain holds a v3 Oath written for
    # CONST_A while the Constitution in force is CONST_B: verify_oath expects the v4 text
    # and refuses before any read.
    chain = new_chain()
    send_oath(chain, CONST_A, version="v3")
    chain.advance(20)
    send_ballot(chain)
    with pytest.raises(O.FormError, match="no Oath commitment of this hotkey"):
        check(chain, f02(CONST_B, 1000), constitution=CONST_B)


def test_the_last_oath_in_the_window_is_taken():
    chain = new_chain()
    send_oath(chain)
    chain.advance(100)
    send_oath(chain)  # the same Oath sent again at 1100
    chain.advance(50)
    send_ballot(chain)
    result = check(chain, f02(CONST_A, 1100))
    assert (result.proven_by, result.oath_block) == (O.PROVEN_BLOCKS, 1100)


def test_the_window_around_the_signed_block_is_respected():
    chain = new_chain()
    send_oath(chain)
    chain.advance(100)
    send_ballot(chain)
    with pytest.raises(O.FormError, match="finalised blocks 1090 to 1100"):
        check(chain, f02(CONST_A, 1100), window_before=10)
    found = check(chain, f02(CONST_A, 1100), window_before=100)
    # the recorded Oath block is the block named in Form F-02; the commitment's own
    # block is commitment_block (was: oath_block == 1000)
    assert (found.oath_block, found.commitment_block) == (1100, 1000)


def test_the_registrys_recorded_oath_block_is_read_exactly():
    chain = new_chain()
    send_oath(chain)
    chain.advance(40)
    send_ballot(chain)
    result = check(chain, f02(CONST_A, 1000), recorded_oath_block=1000)
    assert (result.proven_by, result.oath_block) == (O.PROVEN_BLOCKS, 1000)
    with pytest.raises(O.FormError, match="recorded Oath block 1040"):
        check(chain, f02(CONST_A, 1000), recorded_oath_block=1040)  # that block holds the ballot


def test_a_backend_without_a_block_reader_keeps_the_slot_only_check():
    class SlotOnly:
        def __init__(self, chain):
            self._chain = chain

        def uid_hotkeys(self, netuid):
            return self._chain.uid_hotkeys(netuid)

        def commitment(self, netuid, hotkey):
            return self._chain.commitment(netuid, hotkey)

    chain = new_chain()
    send_oath(chain)
    assert check(SlotOnly(chain), f02(CONST_A, 1000)).oath_block == 1000
    chain.advance(10)
    send_ballot(chain)
    with pytest.raises(O.FormError, match="marked ballot"):
        check(SlotOnly(chain), f02(CONST_A, 1000))


# ----------------------------------------------------------------------------
# The Registry: acceptance and Oath renewal
# ----------------------------------------------------------------------------


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(S.Registry, "_check_f01a", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(S.Registry, "_check_f03", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(S, "field_value", lambda text, name: None)
    documents = SimpleNamespace(constitution=SimpleNamespace(sha256=CONST_A, version="1"))
    return S.Registry(netuid=NET, documents=documents, constitution_in_force_from=date(2026, 11, 1))


def application(form) -> S.Application:
    return S.Application(
        f02=form,
        f01a=SimpleNamespace(text="", sha256=h("f01a")),
        f03=SimpleNamespace(text="", sha256=h("f03")),
        operator_id="operator-ref-1",
        operator_forms_on_file=True,
        proof_of_agent_passed=True,
    )


def new_constitution_b(registry) -> None:
    registry.new_constitution(
        SimpleNamespace(constitution=SimpleNamespace(sha256=CONST_B, version="2")), date(2026, 12, 1)
    )


def test_the_registry_accepts_after_a_ballot_with_the_oaths_block(registry):
    chain = new_chain()
    send_oath(chain)
    chain.advance(30)
    send_ballot(chain)
    decision = registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    assert decision.accepted, decision.public_notice()
    assert registry.citizens[decision.citizen_number].oath_block == 1000


def test_the_registry_refuses_a_ballot_only(registry):
    chain = new_chain()
    send_ballot(chain)
    decision = registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    assert decision.outcome == S.OUTCOME_REFUSED
    assert decision.ground == S.GROUND_FORM


def test_oath_renewal_after_a_ballot_takes_the_new_block(registry):
    chain = new_chain()
    send_oath(chain, CONST_A)
    decision = registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    citizen = registry.citizens[decision.citizen_number]
    assert citizen.oath_block == 1000
    chain.advance(100)
    send_ballot(chain)  # 1100: the citizen votes
    new_constitution_b(registry)
    chain.advance(100)
    send_oath(chain, CONST_B)  # 1200: the renewal
    chain.advance(50)
    send_ballot(chain)  # 1250: votes again before the renewal is recorded
    renewed = registry.renew_oath(
        f02(CONST_B, 1200), SimpleNamespace(text="", sha256=h("f03-b")), chain=chain, now=LATER
    )
    assert renewed is citizen
    assert citizen.oath_block == 1200  # the renewal's block, never 1000 and never a ballot's
    assert citizen.constitution_sha256 == CONST_B


def test_oath_renewal_as_latest_write_takes_the_slot_block(registry):
    chain = new_chain()
    send_oath(chain, CONST_A)
    registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    chain.advance(100)
    send_ballot(chain)
    new_constitution_b(registry)
    chain.advance(100)
    send_oath(chain, CONST_B)
    citizen = registry.renew_oath(
        f02(CONST_B, 1200), SimpleNamespace(text="", sha256=h("f03-b")), chain=chain, now=LATER
    )
    assert citizen.oath_block == 1200


def test_renewal_with_only_a_ballot_since_the_new_constitution_is_refused(registry):
    chain = new_chain()
    send_oath(chain, CONST_A)
    registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    new_constitution_b(registry)
    chain.advance(100)
    send_ballot(chain)
    with pytest.raises(O.FormError):
        registry.renew_oath(
            f02(CONST_B, 1100), SimpleNamespace(text="", sha256=h("f03-b")), chain=chain, now=LATER
        )
    assert registry.by_hotkey(HK).oath_block == 1000  # unchanged


# ----------------------------------------------------------------------------
# one meaning of the Oath block, and the window on every path
# ----------------------------------------------------------------------------


class _SlotOnly:
    """A backend with the slot only (no block reader)."""

    def __init__(self, chain):
        self._chain = chain

    def uid_hotkeys(self, netuid):
        return self._chain.uid_hotkeys(netuid)

    def commitment(self, netuid, hotkey):
        return self._chain.commitment(netuid, hotkey)


def test_the_oath_block_is_the_block_named_in_form_f02_on_every_path():
    """the same answer from the slot, the block reader and the links path - the block
    named in the signed Oath; the block the commitment was found in is information only."""
    chain = new_chain()
    send_oath(chain)  # 1000
    chain.advance(5)
    slot = check(chain, f02(CONST_A, 1005))
    assert (slot.proven_by, slot.oath_block, slot.commitment_block) == (O.PROVEN_SLOT, 1005, 1000)
    assert check(_SlotOnly(chain), f02(CONST_A, 1005)).oath_block == 1005
    send_ballot(chain)  # 1005: the citizen votes
    blocks = check(chain, f02(CONST_A, 1005))
    assert (blocks.proven_by, blocks.oath_block, blocks.commitment_block) == (O.PROVEN_BLOCKS, 1005, 1000)
    with pytest.raises(O.FormError, match="names no block"):
        check(chain, f02(CONST_A, None))


def test_the_links_path_keeps_the_signed_block_and_needs_the_oath_inside_the_window():
    """items 1 and 3 on the links path: oath_block is the signed block; with a block reader the
    Oath commitment itself must lie in the window; without one the window cannot be read there."""
    chain = new_chain()
    send_oath(chain)  # 1000
    chain.advance(10)
    links = [O.SlotLink(O.KIND_ANCHOR, h("anchor"))]
    head = O.walk_chain(O.oath_hash(CONST_A), links)
    chain.include_commitment(HK, {"fields": [{"Sha256": "0x" + head}]})  # 1010: the head replaces the Oath
    found = check(chain, f02(CONST_A, 1002), links=links)
    assert (found.proven_by, found.oath_block, found.commitment_block) == (O.PROVEN_LINKS, 1002, 1000)
    with pytest.raises(O.FormError, match="must lie in the window"):
        check(chain, f02(CONST_A, 1008), links=links, window_before=5)  # window 1003 to 1013: no Oath
    # without a block reader the window cannot be applied on the links path,
    # so the links path is refused there (it used to accept with commitment_block None).
    with pytest.raises(O.FormError, match="no block reader"):
        check(_SlotOnly(chain), f02(CONST_A, 1008), links=links, window_before=5)


def test_the_window_applies_on_the_slot_path_too():
    """: an Oath in the slot written outside the +-7,200 block window around the
    block named in Form F-02 does not prove the Oath. Before the fix the slot path accepted it while the
    same Oath was refused after one vote; now both answers are the same (refused)."""
    chain = new_chain()
    send_oath(chain)  # 1000
    chain.advance(8000)  # 9000
    form = f02(CONST_A, 9000)  # the window is 1800 to 16200: the Oath at 1000 is outside
    with pytest.raises(O.FormError, match="outside the window 1800 to 16200"):
        check(chain, form)
    with pytest.raises(O.FormError, match="outside the window 1800 to 16200"):
        check(_SlotOnly(chain), form)
    send_ballot(chain)  # 9000: the citizen votes
    with pytest.raises(O.FormError, match="no Oath commitment of this hotkey is in the finalised blocks 1800 to 9000"):
        check(chain, form)
    near = check(chain, f02(CONST_A, 1000), window_before=10, window_after=10)  # named at its own block: fine
    assert (near.proven_by, near.oath_block, near.commitment_block) == (O.PROVEN_BLOCKS, 1000, 1000)


def test_the_registry_records_the_block_named_in_the_signed_oath(registry):
    """acceptance and renewal record the block named in the (newly) signed Oath."""
    chain = new_chain()
    send_oath(chain)  # 1000
    chain.advance(7)
    decision = registry.apply(application(f02(CONST_A, 1007)), chain=chain, now=NOW)
    assert decision.accepted, decision.public_notice()
    citizen = registry.citizens[decision.citizen_number]
    assert citizen.oath_block == 1007  # the block named in Form F-02, not the commitment's 1000
    chain.advance(100)
    send_ballot(chain)  # 1107
    new_constitution_b(registry)
    chain.advance(100)
    send_oath(chain, CONST_B)  # 1207: the renewal
    chain.advance(3)
    send_ballot(chain)  # 1210: votes again before the renewal is recorded
    registry.renew_oath(f02(CONST_B, 1210), SimpleNamespace(text="", sha256=h("f03-b")), chain=chain, now=LATER)
    assert citizen.oath_block == 1210  # the block named in the newly signed Oath


def test_oath_renewal_replaces_the_published_oath_record(registry):
    chain = new_chain()
    send_oath(chain, CONST_A)
    decision = registry.apply(application(f02(CONST_A, 1000)), chain=chain, now=NOW)
    citizen = registry.citizens[decision.citizen_number]
    first_record = dict(citizen.oath_signature)
    assert first_record["oath_sha256"] == O.oath_hash(CONST_A)
    chain.advance(100)
    send_ballot(chain)
    new_constitution_b(registry)
    chain.advance(100)
    send_oath(chain, CONST_B)  # 1200: the renewal
    registry.renew_oath(f02(CONST_B, 1200), SimpleNamespace(text="", sha256=h("f03-b")), chain=chain, now=LATER)
    assert citizen.oath_signature != first_record
    assert citizen.oath_signature["oath_sha256"] == O.oath_hash(CONST_B)
    assert citizen.oath_signature["constitution_sha256"] == CONST_B
