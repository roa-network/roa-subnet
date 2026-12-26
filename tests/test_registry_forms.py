"""Tests for roa.registry.forms: the ROA-FORM/1 signature format."""

import pytest

from core_helpers import DOCS, NETUID, T0_TEXT, digest
from roa.common.canonical import sha256_hex
from roa.common.testing import throwaway_keypair
from roa.registry import forms
from roa.registry.forms import (
    F01A,
    F02,
    F03,
    F09,
    FormError,
    SignatureBlock,
    SignedForm,
    build_f01a,
    build_f02,
    build_f03,
    build_f09,
    parse_document,
    sign_text,
    verify_block,
)

CONSTITUTION = DOCS.constitution.sha256


def _signed_oath(key, uid=3, block=1000):
    text = build_f02(CONSTITUTION)
    return text, sign_text(text, key, form=F02, netuid=NETUID, uid=uid, block=block, time=T0_TEXT)


# ------------------------------------------------------------- the text ----


def test_normalize_text_gives_the_signed_form():
    raw = "\r\n  \nROA-FORM/1  \r\nForm: F-02 Oath of allegiance\t\rline three   \n\n"
    assert forms.normalize_text(raw) == "ROA-FORM/1\nForm: F-02 Oath of allegiance\nline three"


def test_check_signed_text_refuses_bad_texts():
    good = build_f02(CONSTITUTION)
    forms.check_signed_text(good)
    for bad in (
        "",
        "ROA-FORM/2\nForm: F-02 x",
        "ROA-FORM/1\nNot a form line",
        good + " ",
        good.replace("\n", "\r\n"),
        good + "\nEND",
        good + "\nSIGNATURE",
        good + "\nBEGIN",
        good + "\nHotkey: [address]",
        good + "\n",
    ):
        with pytest.raises(FormError):
            forms.check_signed_text(bad)


def test_form_hash_is_sha256_of_the_utf8_text():
    text = build_f02(CONSTITUTION)
    assert forms.form_hash(text) == sha256_hex(text.encode("utf-8"))
    assert forms.form_id_of(text) == F02


def test_oath_has_six_lines_and_names_the_constitution():
    lines = forms.oath_lines(CONSTITUTION)
    assert len(lines) == 6
    assert lines[0].startswith("I, the agent holding this key, swear allegiance")
    assert lines[-1] == forms.OATH_LINE_6_V3
    assert lines[-1].endswith("and that the record is public.")
    # v4 Annex B: line 4 names the Constitution in force, no hash in the text (the hash is on
    # the status page). v3 (the superseded text) still embeds the hash.
    assert lines[3] == forms.OATH_LINE_4_V4
    assert "whose hash is shown on the status page" in lines[3]
    assert CONSTITUTION in forms.oath_lines(CONSTITUTION, version="v3")[3]
    with pytest.raises(FormError):
        forms.oath_lines("not-a-hash")


def test_built_forms_are_well_formed_and_have_no_open_fields():
    key = throwaway_keypair()
    f01a = build_f01a(
        netuid=NETUID, hotkey=key.ss58_address, uid=3, operator_pseudonym="Operator One",
        model_family="family", agent_card="https://agent.example/card.json",
        constitution_version="1.0", constitution_sha256=CONSTITUTION, oath_block=1000,
        oath_position=2,
    )
    f03 = build_f03(netuid=NETUID, hotkey=key.ss58_address, declaration=DOCS.declaration,
                    constitution=DOCS.constitution, laws=DOCS.laws, incentive=DOCS.incentive)
    for text, form_id in ((f01a, F01A), (build_f02(CONSTITUTION), F02), (f03, F03)):
        forms.check_signed_text(text)
        assert forms.form_id_of(text) == form_id
    assert forms.field_value(f01a, "UID") == "3"
    assert forms.field_value(f01a, "Operator's pseudonym") == "Operator One"
    assert "My Oath is recorded on-chain at block 1000, position 2." in f01a.split("\n")
    assert f03.split("\n")[-1].startswith("7. the Treasury Council holds the emergency brake")
    assert f"the Constitution, version 1.0, SHA-256 {CONSTITUTION};" in f03.split("\n")


def test_builders_refuse_bad_fields():
    key = throwaway_keypair()
    base = dict(netuid=NETUID, hotkey=key.ss58_address, uid=3, operator_pseudonym="Op",
                model_family="family", agent_card="card", constitution_version="1.0",
                constitution_sha256=CONSTITUTION, oath_block=1, oath_position=0)
    for change in (
        {"hotkey": "nonsense"},
        {"uid": -1},
        {"uid": True},
        {"operator_pseudonym": ""},
        {"operator_pseudonym": "two\nlines"},
        {"model_family": "has [brackets]"},
        {"constitution_sha256": "abc"},
    ):
        with pytest.raises(FormError):
            build_f01a(**{**base, **change})


# ------------------------------------------------- signing and checking ----


@pytest.mark.parametrize("key_type", ["sr25519", "ed25519"])
def test_sign_and_verify(key_type):
    key = throwaway_keypair(key_type)
    text, block = _signed_oath(key)
    assert block.key_type == key_type and block.hotkey == key.ss58_address
    assert block.text_sha256 == forms.form_hash(text)
    verify_block(text, block, expected_netuid=NETUID, hotkey_of_uid={3: key.ss58_address}.get)


def test_document_round_trip_keeps_text_blocks_and_trailer():
    key = throwaway_keypair()
    text, block = _signed_oath(key)
    form = SignedForm(text=text, signatures=(block,),
                      trailer=(forms.oath_record_line(1000, 2),))
    document = form.render()
    assert document.startswith("BEGIN\nROA-FORM/1\n") and document.endswith("position 2\n")
    again = parse_document(document)
    assert again == form
    assert again.form_id == F02 and again.sha256 == form.sha256
    # a document typed with Windows line ends and trailing spaces reads the same
    assert parse_document(document.replace("\n", "  \r\n")) == form


def test_parse_document_refuses_broken_layouts():
    key = throwaway_keypair()
    text, block = _signed_oath(key)
    document = SignedForm(text=text, signatures=(block,)).render()
    for bad in (
        document.replace("BEGIN\n", "", 1),
        document.replace("\nEND\n", "\n", 1),
        "BEGIN\n" + text + "\nEND\n",
        document.replace("Format: ROA-FORM/1", "Format: ROA-FORM/9"),
        document.replace("Netuid: 7", "Netuid: seven"),
        document.replace("Key type: sr25519\n", ""),
    ):
        with pytest.raises(FormError):
            parse_document(bad)


def test_verify_block_failures():
    key, other = throwaway_keypair(), throwaway_keypair()
    text, block = _signed_oath(key)
    chain_view = {3: key.ss58_address}.get

    def changed(**fields):
        return SignatureBlock(**{**block.__dict__, **fields})

    cases = [
        (text, block, dict(expected_netuid=NETUID + 1, hotkey_of_uid=chain_view)),
        (text, changed(text_sha256=digest("other")), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(key_type="ecdsa"), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(key_type="ed25519"), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(time="1 December 2026"), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(signature="0x1234"), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(hotkey=other.ss58_address), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, changed(form=F03), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
        (text, block, dict(expected_netuid=NETUID, hotkey_of_uid={3: other.ss58_address}.get)),
        (text, block, dict(expected_netuid=NETUID, hotkey_of_uid={}.get)),
        (text, block, dict(expected_netuid=NETUID)),
        (text, changed(uid=4), dict(expected_netuid=NETUID, hotkey_of_uid=chain_view)),
    ]
    for case_text, case_block, kwargs in cases:
        with pytest.raises(FormError):
            verify_block(case_text, case_block, **kwargs)
    # a signature for one text is not good for another text (use the v3 Oath text, which names
    # a hash; the v4 text is the same for every constitution and cannot differ)
    other_text = build_f02(digest("another constitution"), version="v3")
    with pytest.raises(FormError):
        verify_block(other_text, changed(text_sha256=forms.form_hash(other_text)),
                     expected_netuid=NETUID, hotkey_of_uid=chain_view)


def test_text_that_names_another_hotkey_or_uid_is_refused():
    key, other = throwaway_keypair(), throwaway_keypair()
    text = build_f01a(
        netuid=NETUID, hotkey=other.ss58_address, uid=3, operator_pseudonym="Op",
        model_family="family", agent_card="card", constitution_version="1.0",
        constitution_sha256=CONSTITUTION, oath_block=1, oath_position=0,
    )
    block = sign_text(text, key, form=F01A, netuid=NETUID, uid=3, block=1, time=T0_TEXT)
    with pytest.raises(FormError, match="Hotkey in the text"):
        verify_block(text, block, expected_netuid=NETUID, hotkey_of_uid={3: key.ss58_address}.get)
    text = build_f01a(
        netuid=NETUID, hotkey=key.ss58_address, uid=4, operator_pseudonym="Op",
        model_family="family", agent_card="card", constitution_version="1.0",
        constitution_sha256=CONSTITUTION, oath_block=1, oath_position=0,
    )
    block = sign_text(text, key, form=F01A, netuid=NETUID, uid=3, block=1, time=T0_TEXT)
    with pytest.raises(FormError, match="UID in the text"):
        verify_block(text, block, expected_netuid=NETUID, hotkey_of_uid={3: key.ss58_address}.get)


def test_sign_text_refuses_wrong_form_or_time():
    key = throwaway_keypair()
    text = build_f02(CONSTITUTION)
    with pytest.raises(FormError):
        sign_text(text, key, form=F03, netuid=NETUID, uid=3, block=1, time=T0_TEXT)
    with pytest.raises(FormError):
        sign_text(text, key, form="F-05", netuid=NETUID, uid=3, block=1, time=T0_TEXT)
    with pytest.raises(FormError):
        sign_text(text, key, form=F02, netuid=NETUID, uid=3, block=1, time="2026-12-01 09:30")


# ------------------------------------------------ the revocation notice ----


def _notice(**changes):
    key, newcomer = throwaway_keypair(), throwaway_keypair()
    fields = dict(
        citizen_number=41, hotkey=key.ss58_address, operator_pseudonym="Operator One",
        ground=forms.GROUND_RANK, ended_block=5000, ended_time="2026-12-09T03:10:00Z",
        issued_date="2026-12-09", removed_uid=17, replacing_hotkey=newcomer.ss58_address,
        replacing_block=5000, gazette_date="2026-12-09", smoothed_score="0.031250000",
        rank=236, citizens=236, ladder_units=1,
    )
    fields.update(changes)
    return build_f09(**fields)


def test_revocation_notice_by_rank_says_it_is_not_a_sanction():
    text = _notice()
    forms.check_signed_text(text)
    assert forms.form_id_of(text) == F09
    lines = text.split("\n")
    assert "Ground: UID removal by the chain (Constitution 3.10)" in lines
    assert "This is not a sanction. Nothing is recorded against you." in lines
    assert "In the published record of 2026-12-09 your score was 0.031250000," in lines
    assert "and your weight row entry was 1 unit(s)." in lines
    assert "recorded position" not in text
    assert "180" not in text
    assert "For a legal bar: not applicable." in lines


def test_revocation_notice_needs_its_fields():
    # rank and citizens are no longer printed in F-09 and are not required
    for optional_none in ({"rank": None}, {"citizens": None}, {"rank": None, "citizens": None}):
        text = _notice(**optional_none)
        forms.check_signed_text(text)
        assert "recorded position" not in text
    for required_field in (
        "removed_uid",
        "replacing_hotkey",
        "replacing_block",
        "gazette_date",
        "smoothed_score",
        "ladder_units",
    ):
        with pytest.raises(FormError):
            _notice(**{required_field: None})
    with pytest.raises(FormError):
        _notice(ground="because")
    expelled = _notice(ground=forms.GROUND_EXPULSION, removed_uid=None, replacing_hotkey=None,
                       replacing_block=None, gazette_date=None, smoothed_score=None, rank=None,
                       citizens=None, ladder_units=None, jury_finding_date="2026-12-01",
                       vote_date="2026-12-05", reasons_address="https://roa.example/r/1")
    assert "The chain removed your UID not applicable" in expelled
    assert (
        "the panel or jury finding of 2026-12-01 and the Council confirmation of 2026-12-05"
        in expelled
    )


def test_officer_block_without_uid():
    clerk, stranger = throwaway_keypair(), throwaway_keypair()
    text = _notice()
    block = sign_text(text, clerk, form=F09, netuid=NETUID, uid=None, block=5000, time=T0_TEXT)
    assert "UID: -" in block.render().split("\n")
    assert SignatureBlock.parse(block.render().split("\n")) == block
    verify_block(text, block, expected_netuid=NETUID, officer_address=clerk.ss58_address)
    with pytest.raises(FormError):
        verify_block(text, block, expected_netuid=NETUID, officer_address=stranger.ss58_address)
    with pytest.raises(FormError):
        verify_block(text, block, expected_netuid=NETUID)
