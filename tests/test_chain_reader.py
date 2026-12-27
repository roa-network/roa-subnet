"""Block reader tests (R5-05/R7-04, 2026-11-15): every commitment from finalised blocks.

Cases the first brief named: every ballot seen; an identical re-send in a later block is a
separate entry; a same-block pair is returned twice; a failed extrinsic is ignored; a gap
is an error. Plus: finality, cap and resume, filters, carried calls, decoder shapes, the
backend wiring, and the tally callers switched to the reader.

Fix pass 2 (an owner ruling): the reader tests use plain one-hash commitments (the reader does
not judge the ballot format); every test that goes through tally.read_commits uses MARKED
ballots (sealed_vote.ballot_info), because only those are ballots now. New: unsigned target
call, missing or unreadable netuid, unknown Commitments call, unproven runtime version,
parent-hash continuity (inside a page, across pages, at the finalised head), carried calls of
any account matched by block with their inner outcome, one body fetch per block, a gap
between pages, empty hotkeys, short hashes and unknown field shapes, events lost to pruning,
and the fixed end of the timelock rewritten check.

Run on the test server (suite 2031 passed x3 on the test server, 2026-11-15). CR3-FIX (11): the backend
tests never open a network connection.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from roa.common.chain import (
    CALL_COMMIT_WEIGHTS,
    CALL_SET_COMMITMENT,
    MAX_BLOCKS_PER_CALL,
    PROVEN_SPEC_VERSIONS,
    BittensorBackend,
    BlockBody,
    BlockNotFinalisedError,
    BlockReadError,
    MissingBlockError,
    SubstrateBlockSource,
    read_all_commitments,
    scan_commitments,
    sha256_field,
    ss58_encode,
    timelocked_field,
)
from roa.common.config import Settings
from roa.common.errors import ChainUnavailable
from roa.common.fakechain import FakeChain, FakeChainError, _FakeBlockSource, _Slot
from roa.governance import sealed_vote as SV
from roa.governance import tally as T

NET = 7
HK = "5HKalpha-test-hotkey-0001"
HK2 = "5HKbravo-test-hotkey-0002"
UNREGISTERED = "5HKcharlie-test-hotkey-0003"
MEMBER = "5HKmember-test-hotkey-0004"
ALICE_SS58 = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
ALICE_PUB = "d43593c715fdd31c61141abd04a99fd6822c8558854ccde39a5684e7a56da27d"


def h(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def ballot(label: str) -> dict:
    """A plain one-hash commitment (the old ballot shape; also the shape of an Oath write)."""
    return {"fields": [sha256_field(h(label))]}


def marked(label: str) -> dict:
    """A ballot in the marked format (an owner ruling): the ballot marker, then the commit hash."""
    return SV.ballot_info(h(label))


def sealed(label: str, reveal_round: int = 50) -> dict:
    return {"fields": [timelocked_field(b"enc-" + label.encode("utf-8"), reveal_round), sha256_field(h(label))]}


def make_chain() -> FakeChain:
    chain = FakeChain(netuid=NET, block=1000)
    chain.register(0, HK)
    chain.register(1, HK2)
    return chain


def trial(chain: FakeChain, make=ballot) -> None:
    """The private-chain trial (2026-11-15): A; B; B again later; C + D in one block; E twice in one block."""
    chain.advance(1)
    chain.include_commitment(HK, make("A"))  # 1001
    chain.advance(1)
    chain.include_commitment(HK, make("B"))  # 1002
    chain.advance(1)
    chain.include_commitment(HK, make("B"))  # 1003: identical re-send
    chain.advance(1)
    chain.include_commitment(HK, make("C"))  # 1004 index 1
    chain.include_commitment(HK, make("D"))  # 1004 index 2
    chain.advance(1)
    chain.include_commitment(HK, make("E"))  # 1005 index 1
    chain.include_commitment(HK, make("E"))  # 1005 index 2: identical, same block


def rows(page) -> list:
    return [(entry.block, entry.extrinsic_index, entry.sha256) for entry in page.entries]


TRIAL_ROWS = [
    (1001, 1, (h("A"),)),
    (1002, 1, (h("B"),)),
    (1003, 1, (h("B"),)),
    (1004, 1, (h("C"),)),
    (1004, 2, (h("D"),)),
    (1005, 1, (h("E"),)),
    (1005, 2, (h("E"),)),
]


# ------------------------------------------------------------------ the five named cases


def test_every_ballot_seen_with_block_and_index():
    chain = make_chain()
    trial(chain)
    page = chain.commitments_in_range(NET, HK, 1001, 1005)
    assert rows(page) == TRIAL_ROWS
    assert page.complete and page.next_block is None
    assert all(entry.hotkey == HK and entry.netuid == NET and entry.call == CALL_SET_COMMITMENT for entry in page.entries)
    assert len({entry.extrinsic_hash for entry in page.entries}) == 7
    # the slot (kept for "latest" displays only) holds one commitment of the seven: R5-05
    slot = chain.commitment(NET, HK)
    assert (slot.block, slot.sha256) == (1005, (h("E"),))


def test_identical_resend_in_a_later_block_is_a_separate_entry():
    chain = make_chain()
    trial(chain)
    page = chain.commitments_in_range(NET, HK, 1002, 1003)
    assert rows(page) == [(1002, 1, (h("B"),)), (1003, 1, (h("B"),))]
    ballots = make_chain()
    trial(ballots, marked)
    reading = T.read_commits(ballots, NET, 1001, 1005)
    kept = SV.counted_commits(reading.commits, 1001, 1005)
    assert SV.Commit(HK, h("B"), 1003) in kept.duplicates


def test_same_block_pair_both_returned_in_extrinsic_order():
    chain = make_chain()
    chain.advance(1)
    high, low = sorted([h("P1"), h("P2")], reverse=True)
    chain.include_commitment(HK, SV.ballot_info(high))  # index 1
    chain.include_commitment(HK, SV.ballot_info(low))  # index 2
    chain.include_commitment(HK, marked("SAME"))  # index 3
    chain.include_commitment(HK, marked("SAME"))  # index 4
    page = chain.commitments_in_range(NET, HK, 1001, 1001)
    marker = SV.BALLOT_MARKER
    assert rows(page) == [
        (1001, 1, (marker, high)),
        (1001, 2, (marker, low)),
        (1001, 3, (marker, h("SAME"))),
        (1001, 4, (marker, h("SAME"))),
    ]
    # an owner ruling option A (CR2 fix; was: the lower commit hash): the ballot at the earlier extrinsic index
    # counts; the identical pair is two entries but one Commit (an owner ruling, fx15), kept at the earlier index
    reading = T.read_commits(chain, NET, 1001, 1001)
    assert len(reading.commits) == 4
    assert len(set(reading.commits)) == 3
    assert [commit.extrinsic_index for commit in reading.commits] == [1, 2, 3, 4]
    kept = SV.counted_commits(reading.commits, 1001, 1001)
    assert kept.inside[HK] == SV.Commit(HK, high, 1001) and kept.inside[HK].extrinsic_index == 1
    assert sorted((d.commit_sha256, d.extrinsic_index) for d in kept.duplicates) == sorted(
        [(low, 2), (h("SAME"), 3)])
    reversed_kept = SV.counted_commits(tuple(reversed(reading.commits)), 1001, 1001)
    assert reversed_kept.inside == kept.inside and reversed_kept.duplicates == kept.duplicates
    assert [d.extrinsic_index for d in reversed_kept.duplicates] == [d.extrinsic_index for d in kept.duplicates]


def test_same_block_the_earlier_extrinsic_index_counts_whatever_the_hashes():
    """an owner ruling option A (CR2-01): C at extrinsic index 2 and D at index 3 of one block - C counts, whether
    its hash is the higher or the lower one, in every input order; the weekly path (read_commits ->
    counted_commits) and the Council path (_council_commits keeps the index) alike."""
    for c_is_high in (True, False):
        chain = make_chain()
        chain.advance(1)
        high, low = sorted([h("Q1"), h("Q2")], reverse=True)
        c_hash, d_hash = (high, low) if c_is_high else (low, high)
        chain.include_commitment(HK2, marked("OTHER"))  # index 1: another voter's ballot
        chain.include_commitment(HK, SV.ballot_info(c_hash))  # index 2: C
        chain.include_commitment(HK, SV.ballot_info(d_hash))  # index 3: D
        reading = T.read_commits(chain, NET, 1001, 1001)
        mine = [commit for commit in reading.commits if commit.voter == HK]
        assert [(commit.commit_sha256, commit.extrinsic_index) for commit in mine] == [(c_hash, 2), (d_hash, 3)]
        for commits in (reading.commits, tuple(reversed(reading.commits))):
            kept = SV.counted_commits(commits, 1001, 1001)
            assert kept.inside[HK].commit_sha256 == c_hash and kept.inside[HK].extrinsic_index == 2
            assert [(d.commit_sha256, d.extrinsic_index) for d in kept.duplicates] == [(d_hash, 3)]
        council = T._council_commits(reading.commits, lambda hotkey: "cluster-" + hotkey)
        assert [commit.extrinsic_index for commit in council] == [1, 2, 3]
        kept = SV.counted_commits(list(reversed(council)), 1001, 1001)
        assert kept.inside["cluster-" + HK].commit_sha256 == c_hash


def test_oath_writes_are_listed_apart_and_never_old_format():
    """CR2-02: a one-hash write holding a named Oath hash is an Oath write (CommitReading.oath_writes),
    never an old-format ballot; without the Oath hashes named it stays in old_format (and no reveal
    ever opens it)."""
    chain = make_chain()
    chain.advance(1)
    chain.include_commitment(HK, ballot("OATH-HASH"))  # index 1: the Oath
    chain.include_commitment(HK, ballot("OLD"))  # index 2: the old one-hash ballot shape
    named = T.read_commits(chain, NET, 1001, 1001, oath_hashes=[h("OATH-HASH")])
    assert named.oath_writes == (SV.Commit(HK, h("OATH-HASH"), 1001),) and named.oath_writes[0].extrinsic_index == 1
    assert named.old_format == (SV.Commit(HK, h("OLD"), 1001),) and named.old_format[0].extrinsic_index == 2
    assert T.read_commits(chain, NET, 1001, 1001, oath_hashes=h("OATH-HASH")).oath_writes == named.oath_writes
    plain = T.read_commits(chain, NET, 1001, 1001)
    assert plain.oath_writes == () and len(plain.old_format) == 2
    with pytest.raises(ValueError):
        T.read_commits(chain, NET, 1001, 1001, oath_hashes=["not-a-hash"])


def test_failed_extrinsic_is_ignored():
    chain = make_chain()
    chain.advance(1)
    chain.include_commitment(HK, ballot("X"), ok=False)  # index 1, failed in dispatch
    chain.include_commitment(HK, ballot("Y"))  # index 2
    with pytest.raises(FakeChainError):
        chain.include_commitment(UNREGISTERED, ballot("Z"))  # refused: kept as a failed extrinsic
    assert chain.extrinsics_log[1001][-1]["ok"] is False
    page = chain.commitments_in_range(NET, None, 1001, 1001)
    assert rows(page) == [(1001, 2, (h("Y"),))]


def test_gap_is_an_error_never_skipped():
    chain = make_chain()
    trial(chain)
    chain.prune_block(1003)
    with pytest.raises(MissingBlockError) as caught:
        chain.commitments_in_range(NET, HK, 1001, 1005)
    assert caught.value.block == 1003 and "1003" in str(caught.value)
    with pytest.raises(MissingBlockError):
        read_all_commitments(chain, NET, HK, 1001, 1005, max_blocks=1)
    with pytest.raises(MissingBlockError):
        T.read_commits(chain, NET, 1001, 1005)  # no count from a partial read
    # CR3-FIX (4): a range that ends below the finalised head is tied to it through block end+1. For
    # 1001..1002 that block is the gap (1003), so that read stops too - on the gap, never skipping it.
    with pytest.raises(MissingBlockError) as caught:
        chain.commitments_in_range(NET, HK, 1001, 1002)
    assert caught.value.block == 1003 and "1003" in str(caught.value)
    # Ranges that neither contain the gap nor need it as their end+1 block still read in full.
    assert rows(chain.commitments_in_range(NET, HK, 1001, 1001)) == TRIAL_ROWS[:1]
    assert rows(chain.commitments_in_range(NET, HK, 1004, 1005)) == TRIAL_ROWS[3:]  # ends at the head


# ------------------------------------------------------------------ the count fed by the reader


def test_first_ballot_counts_from_the_reader_and_not_from_the_slot():
    chain = make_chain()
    trial(chain, marked)
    reading = T.read_commits(chain, NET, 1001, 1005)
    kept = SV.counted_commits(reading.commits, 1001, 1005)
    assert kept.inside[HK] == SV.Commit(HK, h("A"), 1001)
    # six distinct (hash, block) pairs: five duplicates, as on the private chain
    assert len(kept.duplicates) == 5
    assert SV.roll_duplicates(kept, [HK]) == kept.duplicates
    slot = chain.commitment(NET, HK)
    from_slot = SV.counted_commits([SV.Commit(HK, slot.sha256[1], slot.block)], 1001, 1005)
    assert from_slot.inside[HK] != kept.inside[HK]  # the failure the reader fixes


def test_other_writes_are_listed_not_counted():
    chain = make_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("OATH"))  # 1: a sealed field
    chain.include_commitment(HK, ballot("OATH-HASH"))  # 2: one hash, the shape of an Oath write
    chain.include_commitment(HK, marked("A"))  # 3: the ballot
    reading = T.read_commits(chain, NET, 1001, 1001)
    assert [commit.commit_sha256 for commit in reading.commits] == [h("A")]
    assert [entry.extrinsic_index for entry in reading.not_ballots] == [1, 2]
    assert reading.old_format == (SV.Commit(HK, h("OATH-HASH"), 1001),)
    assert reading.ballot_format == SV.BALLOT_FORMAT


# ------------------------------------------------------------------ finality, cap, order, filters


def test_range_past_the_finalised_head_is_refused():
    chain = make_chain()
    trial(chain)
    chain.finality_lag = 2  # head 1005, finalised 1003
    with pytest.raises(BlockNotFinalisedError):
        chain.commitments_in_range(NET, HK, 1001, 1005)
    page = chain.commitments_in_range(NET, HK, 1001)
    assert page.range_last == 1003 and page.finalised_head == 1003
    assert rows(page) == TRIAL_ROWS[:3]
    with pytest.raises(BlockNotFinalisedError):
        chain.commitments_in_range(NET, HK, 1004)


def test_cap_per_call_and_resume():
    chain = make_chain()
    trial(chain)
    pages = []
    start = 1001
    after = None
    while start is not None:
        page = chain.commitments_in_range(NET, HK, start, 1005, max_blocks=2, after_hash=after)
        pages.append(page)
        start, after = page.next_block, page.last_hash
    assert [(page.first_block, page.last_scanned, page.next_block) for page in pages] == [
        (1001, 1002, 1003),
        (1003, 1004, 1005),
        (1005, 1005, None),
    ]
    assert [row for page in pages for row in rows(page)] == TRIAL_ROWS
    joined = read_all_commitments(chain, NET, HK, 1001, 1005, max_blocks=2)
    assert rows(joined) == TRIAL_ROWS and joined.last_hash == pages[-1].last_hash
    for bad in (0, MAX_BLOCKS_PER_CALL + 1, True):
        with pytest.raises(ValueError):
            chain.commitments_in_range(NET, HK, 1001, 1005, max_blocks=bad)


def test_order_is_deterministic():
    chain = make_chain()
    trial(chain)
    first = chain.commitments_in_range(NET, None, 1001, 1005)
    second = chain.commitments_in_range(NET, None, 1001, 1005)
    assert first == second
    assert [entry.position for entry in first.entries] == sorted(entry.position for entry in first.entries)


def test_filters_hotkey_netuid_and_calls():
    chain = make_chain()
    chain.advance(1)
    chain.include_commitment(HK, ballot("A"))  # 1
    chain.include_commitment(HK2, ballot("B"))  # 2
    chain.include_extrinsic(HK, "Commitments", "set_commitment", {"netuid": NET + 1, "info": ballot("OTHER")})  # 3
    chain.include_extrinsic(HK, "SubtensorModule", "set_mechanism_weights", {"netuid": NET, "uids": [0], "values": [1]})  # 4
    chain.include_commit_weights(HK, h("W"))  # 5
    chain.include_commit_weights(HK, h("WF"), ok=False)  # 6
    assert [entry.extrinsic_index for entry in chain.commitments_in_range(NET, HK, 1001, 1001).entries] == [1]
    assert [entry.hotkey for entry in chain.commitments_in_range(NET, None, 1001, 1001).entries] == [HK, HK2]
    assert len(chain.commitments_in_range(NET, [HK, HK2], 1001, 1001).entries) == 2
    both = chain.commitments_in_range(NET, HK, 1001, 1001, calls=(CALL_SET_COMMITMENT, CALL_COMMIT_WEIGHTS))
    assert [(entry.extrinsic_index, entry.call) for entry in both.entries] == [(1, CALL_SET_COMMITMENT), (5, CALL_COMMIT_WEIGHTS)]
    weights = both.entries[1]
    assert weights.commit_hash == h("W") and weights.view is None and weights.sha256 == ()
    with pytest.raises(ValueError):
        chain.commitments_in_range(NET, HK, 1001, 1001, calls=("set_weights",))


def test_wrapped_calls_are_listed_never_returned():
    chain = make_chain()
    chain.advance(1)
    chain.include_wrapped_commitment(HK, ballot("BATCH"))  # Utility.batch signed by HK
    chain.include_wrapped_commitment(HK2, ballot("PROXY"), real=HK)  # Proxy.proxy for HK
    page = chain.commitments_in_range(NET, HK, 1001, 1001)
    assert page.entries == ()
    assert [
        (item.extrinsic_index, item.wrapper, item.signer, item.real, item.outer_success, item.inner_success, item.written)
        for item in page.wrapped
    ] == [
        (1, "Utility.batch", HK, None, True, True, (HK,)),
        (2, "Proxy.proxy", HK2, HK, True, True, (HK,)),
    ]
    reading = T.read_commits(chain, NET, 1001, 1001)
    assert reading.commits == () and len(reading.wrapped) == 2


# ------------------------------------------------------------------ decoder shapes (stub node)


class StubSource:
    def __init__(self, blocks, events=None, head=None, hashes=None, specs=None, parents=None):
        self.blocks = blocks
        self._events = events or {}
        self.head = head if head is not None else max(blocks)
        self.hashes = hashes or {}
        self.specs = specs or {}
        self.parents = parents or {}

    def finalised_head(self):
        if isinstance(self.head, Exception):
            raise self.head
        return self.head

    def finalised_head_hash(self):
        return "0x%064x" % self.head

    def block_hash(self, number):
        return "0x%064x" % number if number in self.blocks else None

    def read_block(self, block_hash):
        number = int(block_hash, 16)
        return BlockBody(
            number=number,
            parent_hash=self.parents.get(number, "0x%064x" % (number - 1)),
            extrinsics=self.blocks[number],
            extrinsic_hashes=self.hashes.get(number),
        )

    def events(self, block_hash):
        number = int(block_hash, 16)
        if number in self._events:
            return self._events[number]
        return [{"extrinsic_idx": index, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}}
                for index in range(len(self.blocks[number]))]

    def spec_version(self, block_hash):
        return self.specs.get(int(block_hash, 16), 490)


INHERENT = {"address": None, "call": {"call_module": "Timestamp", "call_function": "set", "call_args": [{"name": "now", "value": 1}]}}


def commit_ext(address, info, netuid=NET, dict_args=False):
    args = {"netuid": netuid, "info": info}
    call_args = args if dict_args else [{"name": name, "value": value} for name, value in args.items()]
    return {"address": address, "call": {"call_module": "Commitments", "call_function": "set_commitment", "call_args": call_args}}


def batch_ext(address, *calls):
    return {"address": address, "call": {"call_module": "Utility", "call_function": "batch",
                                         "call_args": [{"name": "calls", "value": list(calls)}]}}


def test_ss58_encoder_matches_the_known_dev_address():
    assert ss58_encode(bytes.fromhex(ALICE_PUB)) == ALICE_SS58


def test_decoder_shapes_nested_fields_hex_signer_and_phase_events():
    digest = bytes.fromhex(h("A"))
    blocks = {
        5: [
            INHERENT,
            commit_ext("0x" + ALICE_PUB, {"fields": [[{"Sha256": list(digest)}]]}),
            commit_ext({"Id": ALICE_SS58}, {"fields": [{"Sha256": h("B")}]}, dict_args=True),
        ]
    }
    events = {5: [{"phase": {"ApplyExtrinsic": index}, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}}
                  for index in range(3)]}
    page = scan_commitments(StubSource(blocks, events), NET, ALICE_SS58, 5, 5)
    assert [(entry.extrinsic_index, entry.hotkey, entry.sha256) for entry in page.entries] == [
        (1, ALICE_SS58, (h("A"),)),
        (2, ALICE_SS58, (h("B"),)),
    ]


def test_target_without_outcome_event_is_an_error():
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))]}
    events = {5: [{"extrinsic_idx": 0, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}}]}
    with pytest.raises(BlockReadError, match="no success or failure event"):
        scan_commitments(StubSource(blocks, events), NET, HK, 5, 5)


def test_conflicting_outcome_events_are_an_error():
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))]}
    events = {5: [{"extrinsic_idx": 1, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}},
                  {"extrinsic_idx": 1, "event": {"module_id": "System", "event_id": "ExtrinsicFailed"}}]}
    with pytest.raises(BlockReadError, match="both a success and a failure"):
        scan_commitments(StubSource(blocks, events), NET, HK, 5, 5)


def test_undecodable_extrinsic_is_an_error():
    blocks = {5: [INHERENT, None]}
    with pytest.raises(BlockReadError, match="could not be decoded"):
        scan_commitments(StubSource(blocks), NET, HK, 5, 5)


def test_hash_and_decoded_counts_must_match():
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))]}
    with pytest.raises(BlockReadError, match="extrinsic hashes"):
        scan_commitments(StubSource(blocks, hashes={5: ["0x00"]}), NET, HK, 5, 5)


def test_unreadable_finalised_head_is_an_error():
    with pytest.raises(BlockReadError):
        scan_commitments(StubSource({5: [INHERENT]}, head=RuntimeError("node down")), NET, HK, 5, 5)


def test_missing_block_inside_the_range_is_an_error():
    blocks = {5: [INHERENT], 7: [INHERENT]}
    with pytest.raises(MissingBlockError) as caught:
        scan_commitments(StubSource(blocks), NET, HK, 5, 7)
    assert caught.value.block == 6


def test_events_lost_to_pruning_are_a_missing_block():
    class NoEvents(StubSource):
        def events(self, block_hash):
            raise RuntimeError("State discarded for this block")

    with pytest.raises(MissingBlockError):
        scan_commitments(NoEvents({5: [INHERENT, commit_ext(HK, ballot("A"))]}), NET, HK, 5, 5)


# ------------------------------------------------------------------ fix pass 2: never skip silently


def test_unsigned_target_call_is_an_error_even_with_a_key_filter():
    blocks = {5: [INHERENT, commit_ext(None, ballot("A"))]}
    with pytest.raises(BlockReadError, match="unsigned"):
        scan_commitments(StubSource(blocks), NET, HK, 5, 5)
    with pytest.raises(BlockReadError, match="unsigned"):
        scan_commitments(StubSource(blocks), NET, None, 5, 5)


def test_missing_or_unreadable_netuid_is_an_error():
    no_netuid = {"address": HK, "call": {"call_module": "Commitments", "call_function": "set_commitment",
                                        "call_args": [{"name": "info", "value": ballot("A")}]}}
    with pytest.raises(BlockReadError, match="no netuid"):
        scan_commitments(StubSource({5: [INHERENT, no_netuid]}), NET, HK, 5, 5)
    with pytest.raises(BlockReadError, match="unreadable netuid"):
        scan_commitments(StubSource({5: [INHERENT, commit_ext(HK, ballot("A"), netuid="seven")]}), NET, HK, 5, 5)
    carried = batch_ext(HK2, commit_ext(HK, ballot("A"), netuid=None)["call"])
    with pytest.raises(BlockReadError, match="unreadable netuid"):
        scan_commitments(StubSource({5: [INHERENT, carried]}), NET, None, 5, 5)


def test_unknown_commitments_call_is_an_error():
    renamed = {"address": HK, "call": {"call_module": "Commitments", "call_function": "set_commitment_v2",
                                      "call_args": [{"name": "netuid", "value": NET}, {"name": "info", "value": ballot("A")}]}}
    with pytest.raises(BlockReadError, match="unknown call Commitments.set_commitment_v2"):
        scan_commitments(StubSource({5: [INHERENT, renamed]}), NET, HK, 5, 5)
    with pytest.raises(BlockReadError, match="unknown call Commitments.set_commitment_v2"):
        scan_commitments(StubSource({5: [INHERENT, batch_ext(HK2, renamed["call"])]}), NET, HK, 5, 5)


def test_unproven_runtime_version_is_an_error():
    chain = make_chain()
    trial(chain)
    assert PROVEN_SPEC_VERSIONS == frozenset({490, 497})
    chain.upgrade_runtime(1004, 491)
    with pytest.raises(BlockReadError, match="spec version 491"):
        chain.commitments_in_range(NET, HK, 1001, 1005)
    assert rows(chain.commitments_in_range(NET, HK, 1001, 1003)) == TRIAL_ROWS[:3]
    chain.proven_spec_versions = frozenset({490, 491})  # once the private-chain proof has run at 491
    page = chain.commitments_in_range(NET, HK, 1001, 1005)
    assert rows(page) == TRIAL_ROWS and page.spec_versions == (490, 491)
    with pytest.raises(BlockReadError, match="spec version 492"):
        scan_commitments(StubSource({5: [INHERENT]}, specs={5: 492}), NET, HK, 5, 5)


def test_range_across_the_490_to_497_upgrade_reads_both_versions():
    chain = make_chain()
    trial(chain)
    chain.upgrade_runtime(1004, 497)
    page = chain.commitments_in_range(NET, HK, 1001, 1005)
    assert rows(page) == TRIAL_ROWS and page.spec_versions == (490, 497)
    chain.proven_spec_versions = frozenset({490})
    with pytest.raises(BlockReadError, match="spec version 497"):
        chain.commitments_in_range(NET, HK, 1001, 1005)
    chain.proven_spec_versions = frozenset({497})
    with pytest.raises(BlockReadError, match="spec version 490"):
        chain.commitments_in_range(NET, HK, 1001, 1005)

def test_parent_hash_continuity_inside_a_page_across_pages_and_at_the_head():
    chain = make_chain()
    trial(chain)
    chain.fork_block(1003)
    with pytest.raises(BlockReadError, match="parent hash") as caught:
        chain.commitments_in_range(NET, HK, 1001, 1005)
    assert caught.value.block == 1004
    with pytest.raises(BlockReadError, match="parent hash"):
        read_all_commitments(chain, NET, HK, 1001, 1005, max_blocks=3)  # 1001-1003, then 1004-1005
    head = make_chain()
    trial(head)
    head.fork_block(1005)
    with pytest.raises(BlockReadError, match="finalised head"):
        head.commitments_in_range(NET, HK, 1001)
    stub = StubSource({5: [INHERENT], 6: [INHERENT]}, parents={6: "0x" + "ee" * 32})
    with pytest.raises(BlockReadError, match="parent hash"):
        scan_commitments(stub, NET, HK, 5, 6)


def test_carried_writes_of_any_account_are_listed_with_their_outcome():
    chain = make_chain()
    chain.advance(1)
    chain.include_wrapped_commitment(MEMBER, ballot("MS"), wrapper="multisig", written=HK)  # 1
    chain.include_wrapped_commitment(MEMBER, ballot("DV"), wrapper="derivative", written=HK2)  # 2
    chain.include_wrapped_commitment(HK, ballot("SC"), wrapper="scheduler")  # 3: only schedules
    chain.include_wrapped_commitment(MEMBER, ballot("PB"), wrapper="proxy-in-batch", real=HK)  # 4
    chain.include_wrapped_commitment(MEMBER, ballot("BF"), inner_ok=False)  # 5: the batch item fails
    chain.include_wrapped_commitment(MEMBER, ballot("PF"), real=HK, inner_ok=False)  # 6: the proxied call fails
    chain.include_wrapped_commitment(MEMBER, ballot("OF"), real=HK, ok=False)  # 7: the carrier fails
    page = chain.commitments_in_range(NET, HK, 1001, 1001)  # a key filter never hides a carried call
    assert page.entries == ()
    assert [
        (item.extrinsic_index, item.wrapper, item.signer, item.real, item.outer_success, item.inner_success, item.written)
        for item in page.wrapped
    ] == [
        (1, "Multisig.as_multi", MEMBER, None, True, True, (HK,)),
        (2, "Utility.as_derivative", MEMBER, None, True, True, (HK2,)),
        (3, "Scheduler.schedule", HK, None, True, None, ()),
        (4, "Utility.batch", MEMBER, HK, True, True, (HK,)),
        (5, "Utility.batch", MEMBER, None, True, False, ()),
        (6, "Proxy.proxy", MEMBER, HK, True, False, ()),
        (7, "Proxy.proxy", MEMBER, HK, False, False, ()),
    ]
    assert [item.wrote for item in page.wrapped] == [True, True, False, True, False, False, False]
    assert [item.may_have_written for item in page.wrapped] == [True, True, True, True, False, False, False]


class CountingSource:
    def __init__(self, inner):
        self.inner = inner
        self.bodies = []
        self.events_read = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def read_block(self, block_hash):
        self.bodies.append(block_hash)
        return self.inner.read_block(block_hash)

    def events(self, block_hash):
        self.events_read.append(block_hash)
        return self.inner.events(block_hash)


def test_each_block_body_is_fetched_once():
    chain = make_chain()
    trial(chain)
    source = CountingSource(_FakeBlockSource(chain))
    page = scan_commitments(source, NET, HK, 1001, 1005)
    assert rows(page) == TRIAL_ROWS
    assert len(source.bodies) == len(set(source.bodies)) == 5
    assert len(source.events_read) == len(set(source.events_read)) == 5


class GappyReader:
    """A reader whose first page claims to resume one block too late."""

    def __init__(self, chain):
        self.chain = chain
        self.calls = 0

    def commitments_in_range(self, netuid, hotkeys, first, last=None, **kwargs):
        page = self.chain.commitments_in_range(netuid, hotkeys, first, last, **kwargs)
        self.calls += 1
        return replace(page, next_block=page.next_block + 1) if self.calls == 1 else page


def test_read_all_refuses_pages_with_a_gap():
    chain = make_chain()
    trial(chain)
    with pytest.raises(BlockReadError, match="without a gap"):
        read_all_commitments(GappyReader(chain), NET, HK, 1001, 1005, max_blocks=2)


def test_an_empty_hotkey_collection_is_refused():
    chain = make_chain()
    trial(chain)
    with pytest.raises(ValueError):
        chain.commitments_in_range(NET, [], 1001, 1005)


def test_a_short_hash_or_an_unknown_field_shape_is_an_error():
    short = commit_ext(HK, {"fields": [{"Sha256": "0x1234"}]})
    with pytest.raises(BlockReadError, match="32 bytes"):
        scan_commitments(StubSource({5: [INHERENT, short]}), NET, HK, 5, 5)
    odd = commit_ext(HK, {"fields": [{"Sha256": h("A")}, 7]})
    with pytest.raises(BlockReadError, match="unknown shape"):
        scan_commitments(StubSource({5: [INHERENT, odd]}), NET, HK, 5, 5)


# ------------------------------------------------------------------ backend wiring


def test_backend_uses_the_block_source():
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))]}
    backend = BittensorBackend(Settings(network="local", endpoint="ws://127.0.0.1:19944", netuid=NET),
                               client=object(), block_source=StubSource(blocks))
    page = backend.commitments_in_range(NET, HK, 5, 5)
    assert rows(page) == [(5, 1, (h("A"),))]
    assert backend.finalised_head() == 5
    strict = BittensorBackend(Settings(network="local", endpoint="ws://127.0.0.1:19944", netuid=NET),
                              client=object(), block_source=StubSource(blocks, specs={5: 491}))
    with pytest.raises(BlockReadError, match="spec version 491"):
        strict.commitments_in_range(NET, HK, 5, 5)


def _no_network(monkeypatch):
    """CR3-FIX (11): any socket connection in this test is a failure (no test may reach a node)."""
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError("this test must never open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_backend_without_substrate_interface_says_so(monkeypatch):
    """CR3-FIX (11): with no substrate interface on the client and none installed, the backend says so
    (ChainUnavailable) - host-independent: the interface module is made unimportable and every socket
    connection fails the test, so no node is ever reached."""
    import sys

    _no_network(monkeypatch)
    monkeypatch.setitem(sys.modules, "async_substrate_interface", None)
    monkeypatch.setitem(sys.modules, "async_substrate_interface.sync_substrate", None)
    backend = BittensorBackend(Settings(network="local", endpoint="ws://127.0.0.1:19944", netuid=NET), client=object())
    with pytest.raises(ChainUnavailable, match="not installed"):
        backend.commitments_in_range(NET, HK, 5, 5)


def test_a_backend_whose_node_cannot_be_reached_is_chain_unavailable(monkeypatch):
    """CR3-FIX (11): a failed connection when the backend opens its own interface is ChainUnavailable,
    never a raw error; no real connection is attempted (the interface is a stand-in that refuses)."""
    import sys
    import types

    _no_network(monkeypatch)
    tried = []

    class RefusingInterface:
        def __init__(self, url):
            tried.append(url)
            raise ConnectionRefusedError(111, "Connection refused")

    package = types.ModuleType("async_substrate_interface")
    module = types.ModuleType("async_substrate_interface.sync_substrate")
    module.SubstrateInterface = RefusingInterface
    package.sync_substrate = module
    monkeypatch.setitem(sys.modules, "async_substrate_interface", package)
    monkeypatch.setitem(sys.modules, "async_substrate_interface.sync_substrate", module)
    backend = BittensorBackend(Settings(network="local", endpoint="ws://127.0.0.1:19944", netuid=NET), client=object())
    with pytest.raises(ChainUnavailable, match="could not connect"):
        backend.commitments_in_range(NET, HK, 5, 5)
    with pytest.raises(ChainUnavailable):
        backend.finalised_head()
    assert tried == ["ws://127.0.0.1:19944", "ws://127.0.0.1:19944"]


class StubSubstrate:
    """The substrate-interface calls SubstrateBlockSource makes, answered from memory. Fix pass 2:
    chain_getBlock is never called (each body comes once, from get_block)."""

    def __init__(self, blocks, finalised):
        self.blocks = blocks
        self.finalised = finalised
        self.body_reads = []

    def rpc_request(self, method, params):
        if method == "chain_getFinalizedHead":
            return {"result": "0x%064x" % self.finalised}
        if method == "chain_getHeader":
            return {"result": {"number": hex(int(params[0], 16))}}
        if method == "chain_getBlockHash":
            return {"result": "0x%064x" % params[0] if params[0] in self.blocks else None}
        if method == "state_getRuntimeVersion":
            return {"result": {"specVersion": 490}}
        raise AssertionError(method)

    def get_block(self, block_hash):
        self.body_reads.append(block_hash)
        number = int(block_hash, 16)
        return {
            "header": {"number": number, "parentHash": "0x%064x" % (number - 1)},
            "extrinsics": [dict(item, extrinsic_hash="0x" + hashlib.sha256(repr((number, index)).encode()).hexdigest())
                           for index, item in enumerate(self.blocks[number])],
        }

    def get_events(self, block_hash):
        number = int(block_hash, 16)
        return [{"extrinsic_idx": index, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess"}}
                for index in range(len(self.blocks[number]))]


def test_substrate_block_source_shapes():
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))], 6: [INHERENT]}
    substrate = StubSubstrate(blocks, finalised=6)
    source = SubstrateBlockSource(substrate)
    page = scan_commitments(source, NET, HK, 5)
    assert page.range_last == 6
    assert rows(page) == [(5, 1, (h("A"),))]
    assert page.entries[0].extrinsic_hash.startswith("0x") and len(page.entries[0].extrinsic_hash) == 66
    assert len(substrate.body_reads) == len(set(substrate.body_reads)) == 2  # one body fetch per block
    with pytest.raises(BlockNotFinalisedError):
        scan_commitments(source, NET, HK, 5, 7)


# ------------------------------------------------------------------ the timelock path switched to the reader


def window(first=1001, last=1005):
    return SimpleNamespace(netuid=NET, window_first_block=first, window_last_block=last)


def single_key_chain() -> FakeChain:
    chain = FakeChain(netuid=NET, block=1000)
    chain.register(0, HK)
    return chain


def test_snapshot_takes_the_first_sealed_ballot_and_observe_sees_the_same_block_rewrite():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S1"))  # 1001 index 1: the ballot that counts
    chain.include_commitment(HK, sealed("S2"))  # 1001 index 2: the slot now holds this one
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, window())
    assert [(s.hotkey, s.commit_block, s.extrinsic_index, s.encrypted) for s in snapshots] == [(HK, 1001, 1, b"enc-S1")]
    assert chain.commitment(NET, HK).block == 1001  # the slot's block alone cannot show the rewrite
    observations = T.observe_ballots(chain, window(), snapshots)
    assert observations[0].cause == T.CAUSE_REWRITTEN and observations[0].plaintext is None


def test_observe_opens_a_single_ballot():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, window())
    chain.note_plaintext(b"enc-S", b"LINE")
    assert chain.reveal(50) == 1
    observations = T.observe_ballots(chain, window(), snapshots)
    assert (observations[0].plaintext, observations[0].opened_by, observations[0].cause) == (b"LINE", "chain", None)


def test_observe_marks_a_write_after_the_window_as_rewritten():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S1"))
    chain.advance(6)
    chain.include_commitment(HK, sealed("S2"))  # 1007, after the window
    snapshots = T.snapshot_ballots(chain, window())
    assert snapshots[0].commit_block == 1001
    assert T.observe_ballots(chain, window(), snapshots)[0].cause == T.CAUSE_REWRITTEN


def test_ballot_outside_the_window_is_still_listed_from_the_slot():
    chain = single_key_chain()
    chain.include_commitment(HK, sealed("EARLY"))  # 1000, before the window
    chain.advance(6)
    snapshots = T.snapshot_ballots(chain, window())
    assert [(s.commit_block, s.extrinsic_index) for s in snapshots] == [(1000, None)]


def test_snapshot_accepts_one_address_as_a_string():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))
    chain.advance(5)
    assert [snapshot.hotkey for snapshot in T.snapshot_ballots(chain, window(), HK)] == [HK]


def test_slot_written_in_the_window_but_not_seen_stops_the_count():
    chain = single_key_chain()
    chain.advance(2)
    chain.slots[HK] = _Slot(block=1002, fields=list(sealed("GHOST")["fields"]))  # no extrinsic behind it
    chain.advance(4)
    with pytest.raises(BlockReadError, match="inside the window"):
        T.snapshot_ballots(chain, window())


def test_wrapped_sealed_call_in_the_window_is_not_a_ballot():
    chain = single_key_chain()
    chain.advance(2)
    chain.include_wrapped_commitment(HK, sealed("WRAPPED"))
    chain.advance(4)
    assert T.snapshot_ballots(chain, window()) == []


def test_a_multisig_or_derived_write_in_the_window_never_halts_the_snapshot():
    for wrapper in ("multisig", "derivative"):
        chain = single_key_chain()
        chain.advance(2)
        chain.include_wrapped_commitment(MEMBER, sealed("CARRIED"), wrapper=wrapper, written=HK)
        chain.advance(4)
        assert T.snapshot_ballots(chain, window()) == []  # matched by block: no halt, no ballot


def test_a_carried_write_that_failed_does_not_explain_a_slot():
    chain = single_key_chain()
    chain.advance(2)
    chain.include_wrapped_commitment(MEMBER, sealed("FAILED"), real=HK, inner_ok=False)  # nothing written
    chain.slots[HK] = _Slot(block=1002, fields=list(sealed("GHOST")["fields"]))  # no write behind it
    chain.advance(4)
    with pytest.raises(BlockReadError, match="inside the window"):
        T.snapshot_ballots(chain, window())


def test_a_failed_proxy_call_after_the_ballot_never_voids_it():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))  # 1001 index 1
    chain.include_wrapped_commitment(HK2, sealed("JUNK"), real=HK, inner_ok=False)  # 1001 index 2: refused inside
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, window())
    chain.note_plaintext(b"enc-S", b"LINE")
    assert chain.reveal(50) == 1
    observation = T.observe_ballots(chain, window(), snapshots)[0]
    assert (observation.plaintext, observation.cause) == (b"LINE", None)


def test_a_successful_carried_write_after_the_ballot_is_a_rewrite():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))  # 1001 index 1
    chain.include_wrapped_commitment(MEMBER, sealed("S2"), wrapper="multisig", written=HK)  # index 2: writes HK's slot
    chain.advance(5)
    snapshots = T.snapshot_ballots(chain, window())
    assert [(s.commit_block, s.extrinsic_index) for s in snapshots] == [(1001, 1)]
    assert T.observe_ballots(chain, window(), snapshots)[0].cause == T.CAUSE_REWRITTEN


def test_snapshot_refuses_a_window_that_is_not_finalised():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))
    chain.advance(4)  # head 1005
    chain.finality_lag = 1
    with pytest.raises(BlockNotFinalisedError):
        T.snapshot_ballots(chain, window())


# ------------------------------------------------------------------ fix pass 2: the fixed end (review CR-05)


def test_the_rewritten_check_reads_to_a_fixed_end():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))  # 1001
    chain.advance(5)  # 1006
    snapshots = T.snapshot_ballots(chain, window())
    chain.note_plaintext(b"enc-S", b"LINE")
    assert chain.reveal(50) == 1
    first = T.observe_ballots(chain, window(), snapshots)
    assert first[0].observed_until == 1006 and first[0].plaintext == b"LINE"
    chain.advance(94)
    chain.include_commitment(HK, sealed("NEXT-WEEK"))  # 1100: an ordinary later write
    chain.advance(1)
    again = T.observe_ballots(chain, window(), snapshots, until_block=first[0].observed_until)
    assert again == first  # the same fixed end: the same range and the same answer
    moving = T.observe_ballots(chain, window(), snapshots)  # a new end: the later write is inside it
    assert moving[0].cause == T.CAUSE_REWRITTEN and moving[0].observed_until == 1101


def test_until_block_past_the_finalised_head_or_before_the_window_end_is_refused():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))
    chain.advance(5)  # 1006
    snapshots = T.snapshot_ballots(chain, window())
    with pytest.raises(BlockNotFinalisedError):
        T.observe_ballots(chain, window(), snapshots, until_block=1007)
    with pytest.raises(ValueError):
        T.observe_ballots(chain, window(), snapshots, until_block=1004)


def test_a_write_after_the_fixed_end_with_no_reveal_stops_the_check():
    chain = single_key_chain()
    chain.advance(1)
    chain.include_commitment(HK, sealed("S"))
    chain.advance(5)  # 1006
    snapshots = T.snapshot_ballots(chain, window())
    chain.advance(10)
    chain.include_commitment(HK, sealed("LATER"))  # 1016; round R has not opened anything
    with pytest.raises(BlockReadError, match="after the fixed end block 1006"):
        T.observe_ballots(chain, window(), snapshots, until_block=1006)


# ------------------------------------------------------------------ CR2 fix: LOW items (CR2-05, CR2-07)


class _NoNumberSubstrate(StubSubstrate):
    """A node whose header carries no block number (CR2-05)."""

    def get_block(self, block_hash):
        block = super().get_block(block_hash)
        block["header"] = {"parentHash": block["header"]["parentHash"]}
        return block


def test_a_header_without_a_block_number_is_refused():
    """CR2-05: a header without a readable number is refused, never passed on (the hash-to-block check
    needs it), from the substrate source and from any other block source."""
    blocks = {5: [INHERENT, commit_ext(HK, ballot("A"))]}
    with pytest.raises(BlockReadError):
        scan_commitments(SubstrateBlockSource(_NoNumberSubstrate(blocks, finalised=5)), NET, HK, 5, 5)

    class NoNumber(StubSource):
        def read_block(self, block_hash):
            body = super().read_block(block_hash)
            return BlockBody(number=None, parent_hash=body.parent_hash, extrinsics=body.extrinsics,
                             extrinsic_hashes=body.extrinsic_hashes)

    with pytest.raises(BlockReadError, match="no block number"):
        scan_commitments(NoNumber({5: [INHERENT]}), NET, HK, 5, 5)


def test_close_closes_the_readers_own_interface_and_keeps_an_injected_source(monkeypatch):
    """CR2-07: close() closes the substrate interface block_source() opened itself (no leak), once; a
    block source the caller gave is the caller's and is kept."""
    import sys
    import types

    opened = []

    class FakeInterface:
        def __init__(self, url):
            self.url = url
            self.closed = 0
            opened.append(self)

        def close(self):
            self.closed += 1

    package = types.ModuleType("async_substrate_interface")
    module = types.ModuleType("async_substrate_interface.sync_substrate")
    module.SubstrateInterface = FakeInterface
    package.sync_substrate = module
    monkeypatch.setitem(sys.modules, "async_substrate_interface", package)
    monkeypatch.setitem(sys.modules, "async_substrate_interface.sync_substrate", module)
    settings = Settings(network="local", endpoint="ws://127.0.0.1:19944", netuid=NET)
    client_closed = []
    backend = BittensorBackend(settings, client=SimpleNamespace(close=lambda: client_closed.append(1)))
    assert isinstance(backend.block_source(), SubstrateBlockSource)
    assert [item.url for item in opened] == ["ws://127.0.0.1:19944"]
    backend.close()
    backend.close()  # a second close closes nothing twice
    assert opened[0].closed == 1 and client_closed == [1]
    injected = StubSource({5: [INHERENT]})
    kept_closed = []
    kept = BittensorBackend(settings, client=SimpleNamespace(close=lambda: kept_closed.append(1)), block_source=injected)
    kept.close()
    assert kept_closed == [1] and kept.block_source() is injected
