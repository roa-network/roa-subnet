"""Tests for GitHub issue #4: forms.py Oath line 6 == frozen Annex B (b), Oath v3, v2 retake needed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from core_helpers import DOCS, digest, new_world, oath_form
from roa.common.chain import ACTION_SET_COMMITMENT, CommitmentView, sha256_field
from roa.common.fakechain import FakeChain
from roa.common.testing import test_permit as permit_for
from roa.common.testing import throwaway_keypair
from roa.registry import forms, oath

ROOT = Path(__file__).resolve().parent.parent
CONSTITUTION_DOC = ROOT / "docs" / "05-CONSTITUTION-V3.md"
CONSTITUTION_HASH = DOCS.constitution.sha256
NETUID_615 = 615

OLD_V2_LINE_6 = (
    "I accept that my place is kept by my work, and that the lowest-ranked citizen may lose it."
)


def _extract_annex_b_lines() -> list[str]:
    text = CONSTITUTION_DOC.read_text(encoding="utf-8")
    m = re.search(r"## Annex B\. The Oath\s+[^\n]*\n\n((?:> [^\n]*\n)+)", text)
    assert m is not None, "Annex B blockquote not found in docs/05-CONSTITUTION-V3.md"
    return [line[2:] for line in m.group(1).strip().splitlines()]


def test_forms_oath_line_6_matches_frozen_annex_b_exact_bytes() -> None:
    annex_lines = _extract_annex_b_lines()
    assert len(annex_lines) == 6
    code_lines = forms.oath_lines(CONSTITUTION_HASH)
    assert len(code_lines) == 6
    # Byte-for-byte comparison on line 6 (and lines 1..3, 5; line 4 substitutes [SHA-256])
    assert code_lines[5].encode("utf-8") == annex_lines[5].encode("utf-8")
    for idx in (0, 1, 2, 4):
        assert code_lines[idx].encode("utf-8") == annex_lines[idx].encode("utf-8")
    assert code_lines[3] == annex_lines[3].replace("[SHA-256]", CONSTITUTION_HASH)


def test_oath_version_bumped_to_v3_and_parses_v2_vs_v3() -> None:
    # v4 (signed Constitution v4 Annex B): the current Oath; line 4 names no hash.
    assert forms.OATH_VERSION == "v4"
    v4_lines = forms.oath_lines(CONSTITUTION_HASH)
    v3_lines = forms.oath_lines(CONSTITUTION_HASH, version="v3")
    v2_lines = forms.oath_lines(CONSTITUTION_HASH, version="v2")
    assert v2_lines[5] == OLD_V2_LINE_6
    assert v4_lines[5] == v3_lines[5] != v2_lines[5]
    assert v4_lines[3] == forms.OATH_LINE_4_V4
    assert oath.oath_hash(CONSTITUTION_HASH, version="v4") == oath.oath_hash(CONSTITUTION_HASH)
    assert oath.oath_hash(CONSTITUTION_HASH, version="v4") != oath.oath_hash(CONSTITUTION_HASH, version="v3")
    assert oath.oath_hash(CONSTITUTION_HASH, version="v4") != oath.oath_hash(CONSTITUTION_HASH, version="v2")
    assert forms.oath_version_of(forms.build_f02(CONSTITUTION_HASH)) == "v4"
    assert forms.oath_version_of(forms.build_f02(CONSTITUTION_HASH, version="v3")) == "v3"
    assert forms.oath_version_of(forms.build_f02(CONSTITUTION_HASH, version="v2")) == "v2"
    assert forms.oath_version_of(oath.oath_text(CONSTITUTION_HASH)) == "v4"
    assert forms.oath_version_of(oath.oath_text(CONSTITUTION_HASH, version="v3")) == "v3"
    assert forms.oath_version_of(oath.oath_text(CONSTITUTION_HASH, version="v2")) == "v2"
    with pytest.raises(forms.FormError):
        forms.oath_lines(CONSTITUTION_HASH, version="v9")
    with pytest.raises(forms.FormError):
        forms.oath_version_of("not an oath")


def test_v2_commitment_on_615_is_marked_retake_needed_and_not_scored() -> None:
    chain = FakeChain(netuid=NETUID_615)
    key = throwaway_keypair()
    chain.register(42, key.ss58_address)

    # Commit the old v2 Oath hash on 615 (local fixture chain, no network)
    v2_hash = oath.oath_hash(CONSTITUTION_HASH, version="v2")
    v4_hash = oath.oath_hash(CONSTITUTION_HASH, version="v4")
    chain.send_commitment(
        netuid=NETUID_615,
        info={"fields": [sha256_field(v2_hash)]},
        signer=key,
        permit=permit_for(chain, ACTION_SET_COMMITMENT),
    )

    status = oath.read_oath_status(
        chain,
        netuid=NETUID_615,
        hotkey=key.ss58_address,
        constitution_in_force=CONSTITUTION_HASH,
    )
    assert status.status == "retake needed"
    assert status.oath_version == "v2"
    assert status.scored is False
    assert status.commitment_hash == v2_hash

    # Retaking is one set_commitment with the v4 Oath hash -> now current and scored
    chain.send_commitment(
        netuid=NETUID_615,
        info={"fields": [sha256_field(v4_hash)]},
        signer=key,
        permit=permit_for(chain, ACTION_SET_COMMITMENT),
    )
    status_after = oath.read_oath_status(
        chain,
        netuid=NETUID_615,
        hotkey=key.ss58_address,
        constitution_in_force=CONSTITUTION_HASH,
    )
    assert status_after.status == "current"
    assert status_after.oath_version == "v4"
    assert status_after.scored is True
    assert status_after.commitment_hash == v4_hash


def test_v3_commitment_on_615_is_marked_retake_needed_after_v4() -> None:
    """A v3 commitment is now superseded (like v2 was after v3): retake needed, then v4 is current."""
    chain = FakeChain(netuid=NETUID_615)
    key = throwaway_keypair()
    chain.register(43, key.ss58_address)
    v3_hash = oath.oath_hash(CONSTITUTION_HASH, version="v3")
    chain.send_commitment(
        netuid=NETUID_615,
        info={"fields": [sha256_field(v3_hash)]},
        signer=key,
        permit=permit_for(chain, ACTION_SET_COMMITMENT),
    )
    status = oath.read_oath_status(
        chain, netuid=NETUID_615, hotkey=key.ss58_address, constitution_in_force=CONSTITUTION_HASH
    )
    assert status.status == "retake needed"
    assert status.oath_version == "v3"
    assert status.scored is False
    assert status.commitment_hash == v3_hash


def test_v3_commitment_under_the_prior_constitution_reads_retake_needed() -> None:
    """The six admitted members swore the v3 Oath under the v3 Constitution (sha 60d9f770...), so
    their on-chain hash is c2947cd6..., not the v3 hash under the v4 Constitution. The classifier
    checks OATH_PRIOR_CONSTITUTIONS too, so it reads 'retake needed', not 'invalid'."""
    prior = oath.OATH_PRIOR_CONSTITUTIONS[0]
    assert prior == "60d9f77072340d9944d7eb422d07f6c305c5894af83814dd300d192309638d26"
    v3_old = oath.oath_hash(prior, version="v3")
    assert v3_old == "c2947cd6074d564f6f89631794858b0818f5dea8848b689023d0b7cb29f6c48f"
    view = CommitmentView(block=8734475, sha256=(v3_old,), timelocked=(), failed_rounds=(), other_fields=0)
    status = oath.classify_oath_commitment(view, CONSTITUTION_HASH, netuid=NETUID_615)
    assert status.status == "retake needed" and status.oath_version == "v3" and status.scored is False
    assert status.commitment_hash == v3_old


def test_must_fail_v2_not_accepted_as_current_by_verify_oath() -> None:
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(7, key.ss58_address)

    # 1. v2 commitment on chain + v3 Form F-02 -> refused as v2 / retake needed
    v2_hash = oath.oath_hash(CONSTITUTION_HASH, version="v2")
    chain.send_commitment(
        netuid=7,
        info={"fields": [sha256_field(v2_hash)]},
        signer=key,
        permit=permit_for(chain, ACTION_SET_COMMITMENT),
    )
    f02_v3 = oath_form(chain, key, 7)
    with pytest.raises(forms.FormError, match="retake needed"):
        oath.verify_oath(
            f02_v3,
            netuid=7,
            constitution_in_force=CONSTITUTION_HASH,
            chain=chain,
        )

    # 2. v2 Form F-02 text -> refused as superseded v2
    v2_text = forms.build_f02(CONSTITUTION_HASH, version="v2")
    v2_sig = forms.sign_text(
        v2_text,
        key,
        form=forms.F02,
        netuid=7,
        uid=7,
        block=chain.current_block(),
        time="2026-12-04T09:00:00Z",
    )
    f02_v2 = forms.SignedForm(text=v2_text, signatures=(v2_sig,))
    with pytest.raises(forms.FormError, match="retake needed"):
        oath.verify_oath(
            f02_v2,
            netuid=7,
            constitution_in_force=CONSTITUTION_HASH,
            chain=chain,
        )


def test_classify_oath_commitment_handles_missing_and_invalid_views() -> None:
    missing = oath.classify_oath_commitment(None, CONSTITUTION_HASH, netuid=NETUID_615, hotkey="hk")
    assert missing.status == "missing" and missing.scored is False and missing.oath_version is None
    bad_view = CommitmentView(
        block=100,
        sha256=(digest("unrelated"),),
        timelocked=(),
        failed_rounds=(),
        other_fields=0,
    )
    invalid = oath.classify_oath_commitment(bad_view, CONSTITUTION_HASH, netuid=NETUID_615, hotkey="hk")
    assert invalid.status == "invalid" and invalid.scored is False and invalid.oath_version is None


def test_docs_note_v3_oath_and_retake_one_set_commitment() -> None:
    status_doc = (ROOT / "docs" / "TESTNET-615-STATUS.md").read_text(encoding="utf-8")
    mining_doc = (ROOT / "docs" / "MINING.md").read_text(encoding="utf-8")
    assert "v3" in status_doc
    assert "retake" in status_doc.lower()
    assert "set_commitment" in status_doc
    assert "Annex B" in status_doc
    assert "set_commitment" in mining_doc
    assert "retake" in mining_doc.lower()
    # v4 Oath code round: the status page now says the current Oath is v4 (the signed v4 Annex B
    # text, no hash in the text); a v2 or v3 commitment is marked "retake needed".
    assert "The current Oath is **v4**" in status_doc
    assert "A v2 or v3 commitment is marked" in status_doc
    assert "retake needed" in status_doc
    # No forward-looking "planned" claim on Oath enforcement
    assert "enforcement is planned" not in status_doc.lower()
    assert "not wired yet" in status_doc.lower()


def test_oath_status_scored_docstring_notes_advisory_label() -> None:
    doc = (oath.OathStatus.__doc__ or "").lower()
    assert "advisory label" in doc
    assert "roa/economy" in doc
    assert "does not read it" in doc
