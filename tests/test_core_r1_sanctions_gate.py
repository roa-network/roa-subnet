"""Core build round 1, module R1-B: the sanctions gate, version 2 (roa.common.sanctions).

Must-fail first: every refusal below fails on the pinned base tree (the module does not exist there; the must-fail
copy carries a non-passing stub) and passes on the round 1 code. Positive controls pin what must stay allowed.
All data are TEST DATA: made-up list names, made-up addresses, sha256 of test strings. No network.
"""

from __future__ import annotations

import hashlib

import pytest

from roa.common import sanctions as S


def _h(text: str) -> str:
    return "0x" + hashlib.sha256(text.encode()).hexdigest()


RULE_DOC = {
    "version": 1,
    "lists": ["test-list-a", "test-list-b"],
    "read_when": "before each check",
    "match": "exact",
    "on_match": "refuse",
    "published_record": _h("published rule record (test)"),
}


def _rule():
    return S.PublishedRule.load(RULE_DOC, S.rule_sha256(RULE_DOC))


class _Node:
    """A stand-in reader of our own node's list data."""

    def __init__(self, listed=(), own_node=True, network="mainnet", fail=False, answer=None):
        self.listed_set = set(listed)
        self.own_node = own_node
        self.network = network
        self.fail = fail
        self.answer = answer
        self.asked = []

    def is_listed(self, address, list_id):
        self.asked.append((address, list_id))
        if self.fail:
            raise RuntimeError("node down")
        if self.answer is not None:
            return self.answer
        return address in self.listed_set


REAL = S.Rail("rail-real", real_value=True)
PRACTICE = S.Rail("rail-practice", real_value=False)


# -- the published rule --------------------------------------------------------------------------


def test_a_rule_whose_hash_is_not_the_published_one_is_refused():
    with pytest.raises(S.SanctionsRefused):
        S.PublishedRule.load(RULE_DOC, _h("another"))


@pytest.mark.parametrize("change", [{"lists": []}, {"match": "fuzzy"}, {"on_match": "allow"}, {"published_record": ""}])
def test_a_rule_without_its_parts_is_refused(change):
    doc = dict(RULE_DOC, **change)
    with pytest.raises(S.SanctionsRefused):
        S.PublishedRule.load(doc, S.rule_sha256(doc))


def test_no_rule_means_every_check_refuses():
    gate = S.SanctionsGate(None, _Node())
    decision = gate.check_address("addr-1")
    assert decision.allow is False and "rule" in decision.reason


def test_manual_list_edits_are_refused():
    gate = S.SanctionsGate(_rule(), _Node())
    with pytest.raises(S.SanctionsRefused):
        gate.manual_add("addr-1")
    with pytest.raises(S.SanctionsRefused):
        gate.manual_remove("addr-1")


# -- address checks on our own node, both networks -----------------------------------------------


@pytest.mark.parametrize("network", ["mainnet", "testnet"])
def test_a_clean_address_passes_on_both_networks(network):
    node = _Node(network=network)
    decision = S.SanctionsGate(_rule(), node).check_address("addr-1")
    assert decision.allow is True and node.asked


@pytest.mark.parametrize("network", ["mainnet", "testnet"])
def test_a_listed_address_is_refused_on_both_networks(network):
    decision = S.SanctionsGate(_rule(), _Node(listed={"addr-1"}, network=network)).check_address("addr-1")
    assert decision.allow is False


def test_testnet_without_own_node_data_is_refused():
    decision = S.SanctionsGate(_rule(), _Node(own_node=False, network="testnet")).check_address("addr-1")
    assert decision.allow is False and "own node" in decision.reason


def test_a_testnet_skip_is_never_honoured():
    gate = S.SanctionsGate(_rule(), _Node(network="testnet"))
    with pytest.raises(S.SanctionsRefused):
        gate.skip_network("testnet")


@pytest.mark.parametrize("node", [_Node(fail=True), _Node(answer="maybe"), None])
def test_an_unreadable_answer_is_refused(node):
    decision = S.SanctionsGate(_rule(), node).check_address("addr-1")
    assert decision.allow is False


def test_hotkeys_of_a_row_are_checked_together():
    gate = S.SanctionsGate(_rule(), _Node(listed={"hk-3"}))
    assert gate.check_hotkeys(["hk-1", "hk-2"]).allow is True
    refused = gate.check_hotkeys(["hk-1", "hk-3"])
    assert refused.allow is False and "hk-3" in refused.reason
    assert gate.check_hotkeys([]).allow is True


# -- declarations and the establishment test ------------------------------------------------------


def test_entry_without_a_declaration_is_refused():
    store = S.DeclarationStore()
    gate = S.SanctionsGate(_rule(), _Node())
    decision = S.entry_check(gate, store, user_ref=_h("user-1"), role="buyer", rail=REAL, address="addr-1")
    assert decision.allow is False and "declaration" in decision.reason


def test_ai_service_entry_without_a_declaration_is_refused():
    store = S.DeclarationStore()
    gate = S.SanctionsGate(_rule(), _Node())
    decision = S.entry_check(gate, store, user_ref=_h("user-1"), role="ai_service_user", rail=PRACTICE,
                             address="addr-1")
    assert decision.allow is False


def test_hand_over_is_not_prepared_before_the_declaration():
    store = S.DeclarationStore()
    gate = S.SanctionsGate(_rule(), _Node())
    called = []
    with pytest.raises(S.SanctionsRefused):
        S.prepare_after_checks(gate, store, user_ref=_h("user-1"), role="seller", rail=REAL, address="addr-1",
                               prepare=lambda: called.append(1))
    assert called == []


def test_hand_over_is_prepared_after_the_checks():
    store = S.DeclarationStore()
    store.record(_h("user-1"), "seller", _h("declaration text v1"))
    gate = S.SanctionsGate(_rule(), _Node())
    out = S.prepare_after_checks(gate, store, user_ref=_h("user-1"), role="seller", rail=REAL, address="addr-1",
                                 prepare=lambda: "prepared")
    assert out == "prepared"


@pytest.mark.parametrize("raw", ["alice@example.org", "Jane Doe", "+353 1 555 0100", "0x1234"])
def test_raw_personal_data_is_never_stored(raw):
    store = S.DeclarationStore()
    with pytest.raises(S.SanctionsRefused):
        store.record(raw, "buyer", _h("declaration text v1"))
    with pytest.raises(S.SanctionsRefused):
        store.record(_h("user-1"), "buyer", raw)


def test_an_unknown_role_is_refused():
    with pytest.raises(S.SanctionsRefused):
        S.DeclarationStore().record(_h("user-1"), "visitor", _h("declaration text v1"))


def test_one_declaration_covers_every_rail_and_is_not_re_asked():
    store = S.DeclarationStore()
    store.record(_h("user-1"), "buyer", _h("declaration text v1"))
    gate = S.SanctionsGate(_rule(), _Node())
    for rail in (REAL, PRACTICE, S.Rail("rail-other", real_value=False)):
        assert S.entry_check(gate, store, user_ref=_h("user-1"), role="buyer", rail=rail, address="addr-1").allow
    assert store.page == "Keys and declarations"
    assert len(store.records()) == 1
    with pytest.raises(S.SanctionsRefused):
        store.record(_h("user-1"), "buyer", _h("declaration text v1"))  # not asked twice


def test_entry_with_declaration_but_listed_address_is_refused():
    store = S.DeclarationStore()
    store.record(_h("user-1"), "payer", _h("declaration text v1"))
    gate = S.SanctionsGate(_rule(), _Node(listed={"addr-1"}))
    assert S.entry_check(gate, store, user_ref=_h("user-1"), role="payer", rail=REAL, address="addr-1").allow is False


# -- region block and bans ------------------------------------------------------------------------


def test_region_block_on_a_practice_rail_is_refused():
    with pytest.raises(S.SanctionsRefused):
        S.region_block(PRACTICE, "XX")


def test_region_block_on_a_real_value_rail_is_allowed():
    block = S.region_block(REAL, "XX")
    assert block.rail == "rail-real" and block.region == "XX"


@pytest.mark.parametrize("ref,human", [(None, True), ("", True), (_h("decision"), False)])
def test_a_ban_without_a_human_decision_is_refused(ref, human):
    with pytest.raises(S.SanctionsRefused):
        S.record_ban("addr-1", human_decision_ref=ref, decided_by_human=human)


def test_a_ban_with_a_recorded_human_decision_is_kept():
    ban = S.record_ban("addr-1", human_decision_ref=_h("decision"), decided_by_human=True)
    assert ban.address == "addr-1"
