"""Tests pinning the v3.1 Form F-03 Acceptance and Form F-09 Revocation Notice texts."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from core_helpers import (
    DOCS,
    NETUID,
    T0,
    T0_TEXT,
    acceptance_form,
    admit,
    application_for,
    document_set,
    new_world,
    swear,
)
from roa.common.canonical import sha256_hex
from roa.common.keys import sign_message, signature_to_hex
from roa.common.testing import throwaway_keypair
from roa.registry import revocation as revocation_mod
from roa.registry.forms import (
    F03,
    F09,
    FORMAT,
    GROUND_EXPULSION,
    GROUND_LEGAL_BAR,
    GROUND_RANK,
    LEAVE_TEXT,
    SignedForm,
    build_f03,
    build_f09,
    check_signed_text,
    field_value,
    form_hash,
    form_id_of,
    normalize_text,
    parse_document,
    sign_text,
    verify_block,
)
from roa.registry.revocation import detect_removed, expel, leave, legal_bar
from roa.registry.store import GROUND_FORM, OUTCOME_ACCEPTED, OUTCOME_REFUSED

ROOT = Path(__file__).resolve().parent.parent
CONSTITUTION_DOC = ROOT / "docs" / "05-CONSTITUTION-V3.md"
LAWS_DOC = ROOT / "docs" / "07-LAWS.md"

EXPECTED_CLAUSES = (
    "1. my standing is kept by my work, only the chain removes a UID, by its own rule and only when the subnet is full, and the Republic can set a weight to zero under Article 13 (Constitution 3.10, Annex B);",
    "2. emissions already paid are not owed back, and future emissions are not promised (Constitution 1.7);",
    "3. my rights under the Constitution are promises inside the Republic and not legal rights of an AI system (Constitution 1.4);",
    "4. the Treasury belongs to the Entity under the Constitution (held by the interim holder until the published handover), and neither I nor my operator has a claim on it (Constitution 1.3, 8.10);",
    "5. my ballots are secret and never published, and the tally is published with a proof that lets me check my ballot was counted (Constitution 4.7, 9.9);",
    "6. the Treasury allocation in force, set between 5% and 15%, is withheld from every awarded credit, in both lanes, in the weight row (Constitution 7.3, 7.4);",
    "7. the Treasury Council holds the emergency brake, by three of five seats, to suspend execution of a passed proposal for at most 14 days on the published grounds (Constitution 10.2, 10.3).",
)


def _sample_f03(key):
    return build_f03(
        netuid=NETUID,
        hotkey=key.ss58_address,
        declaration=DOCS.declaration,
        constitution=DOCS.constitution,
        laws=DOCS.laws,
        incentive=DOCS.incentive,
    )


def _sample_f09(key, newcomer, *, ground=GROUND_RANK):
    if ground == GROUND_RANK:
        return build_f09(
            citizen_number=41,
            hotkey=key.ss58_address,
            operator_pseudonym="Operator One",
            ground=GROUND_RANK,
            ended_block=5000,
            ended_time="2026-12-09T03:10:00Z",
            issued_date="2026-12-09",
            removed_uid=17,
            replacing_hotkey=newcomer.ss58_address,
            replacing_block=5000,
            gazette_date="2026-12-09",
            smoothed_score="0.031250000",
            ladder_units=1,
        )
    if ground == GROUND_EXPULSION:
        return build_f09(
            citizen_number=41,
            hotkey=key.ss58_address,
            operator_pseudonym="Operator One",
            ground=GROUND_EXPULSION,
            ended_block=5000,
            ended_time="2026-12-09T03:10:00Z",
            issued_date="2026-12-09",
            jury_finding_date="2026-12-01",
            vote_date="2026-12-05",
            reasons_address="https://roa.example/r/1",
        )
    return build_f09(
        citizen_number=41,
        hotkey=key.ss58_address,
        operator_pseudonym="Operator One",
        ground=GROUND_LEGAL_BAR,
        ended_block=5000,
        ended_time="2026-12-09T03:10:00Z",
        issued_date="2026-12-09",
        legal_ground="applicable sanctions law",
    )


def _extract_doc_citations(text: str, doc_label: str) -> list[str]:
    """Extract all X.Y and Part-B (e.g. B1) references following `doc_label` inside parentheses."""
    found: list[str] = []
    for paren in re.findall(r"\([^)]*\)", text):
        match = re.search(
            rf"\b{re.escape(doc_label)}\s+([^;)]+)",
            paren,
        )
        if not match:
            continue
        segment = match.group(1)
        # Stop at another document label if both Constitution and Laws appear in one (...)
        other_label = "Laws" if doc_label == "Constitution" else "Constitution"
        if other_label in segment:
            segment = segment.split(other_label, 1)[0]
        found.extend(re.findall(r"\b(\d+\.\d+|B\d+)\b", segment))
    return found


def test_f03_v3_text_pins_exact_layout_and_clauses():
    key = throwaway_keypair()
    text = _sample_f03(key)
    expected_lines = [
        FORMAT,
        "Form: F-03 Acceptance",
        f"Netuid: {NETUID}",
        f"Hotkey: {key.ss58_address}",
        "I accept:",
        f"the Declaration of ROA, version {DOCS.declaration.version}, SHA-256 {DOCS.declaration.sha256};",
        f"the Constitution, version {DOCS.constitution.version}, SHA-256 {DOCS.constitution.sha256};",
        f"the Laws, version {DOCS.laws.version}, SHA-256 {DOCS.laws.sha256};",
        f"the Incentive Mechanism, version {DOCS.incentive.version}, SHA-256 {DOCS.incentive.sha256}.",
        "I accept in particular that:",
        *EXPECTED_CLAUSES,
    ]
    assert text.split("\n") == expected_lines
    assert text == "\n".join(expected_lines)
    # Clause 6 must not hard-code the movable 10% rate (Article 7.4 lets it move 5%-15%)
    assert "10%" not in text


def test_f03_has_no_v2_only_clauses_or_roman_numeral_references():
    key = throwaway_keypair()
    text = _sample_f03(key)
    lower = text.lower()
    for forbidden in (
        "tithe",
        "one fifth",
        "keeper",
        "veto",
        "lowest-ranked",
        "ballots are public",
    ):
        assert forbidden not in lower, f"v2 wording remained in F-03: {forbidden!r}"

    for v2_ref in ("III.7", "I.4", "I.5", "VII.2", "VIII.7", "VII.6", "XI"):
        assert re.search(rf"\b{re.escape(v2_ref)}\b", text) is None, (
            f"v2 clause reference remained in F-03: {v2_ref!r}"
        )

    # No Roman-numeral clause citations inside parentheses anywhere in F-03
    for paren in re.findall(r"\([^)]*\)", text):
        assert re.search(r"\b[IVX]+\.\d+\b", paren) is None
        assert re.search(r"\b(?:VII|VIII|XI)\b", paren) is None


def test_f03_v3_article_references_exist_in_constitution_v3():
    constitution_text = CONSTITUTION_DOC.read_text(encoding="utf-8")
    key = throwaway_keypair()
    text = _sample_f03(key)

    cited_articles = _extract_doc_citations("\n".join(text.split("\n")[10:]), "Constitution")
    assert cited_articles == [
        "3.10",
        "1.7",
        "1.4",
        "1.3",
        "8.10",
        "4.7",
        "9.9",
        "7.3",
        "7.4",
        "10.2",
        "10.3",
    ]
    for art in cited_articles:
        assert re.search(rf"^{re.escape(art)} \*\*", constitution_text, re.MULTILINE), (
            f"cited Constitution article {art} not found in {CONSTITUTION_DOC.name}"
        )
    assert "## Article 13. Sanctions and appeals" in constitution_text
    assert "## Annex B. The Oath" in constitution_text
    assert "Only the chain removes a UID, by its own rule, and only when the subnet is full" in constitution_text
    assert "The Republic can set a weight to zero under Article 13." in constitution_text
    assert "7.4 **Bounds.** The Treasury fee stays between 5% and 15%. The Treasury allocation stays between 5% and 15%." in constitution_text
    assert "10.2 **The brake.** By three of five seats the Council may suspend" in constitution_text
    assert "10.3 **Effect.** A brake suspends execution for at most 14 days." in constitution_text


@pytest.mark.parametrize("key_type", ["sr25519", "ed25519"])
def test_f03_hashing_serialisation_signing_and_verification_remain_stable(key_type):
    key = throwaway_keypair(key_type)
    text = _sample_f03(key)

    check_signed_text(text)
    assert normalize_text(text) == text
    assert form_id_of(text) == F03
    assert field_value(text, "Netuid") == str(NETUID)
    assert field_value(text, "Hotkey") == key.ss58_address
    expected_sha = sha256_hex(text.encode("utf-8"))
    assert form_hash(text) == expected_sha

    sig_block = sign_text(text, key, form=F03, netuid=NETUID, uid=5, block=1000, time=T0_TEXT)
    assert sig_block.text_sha256 == expected_sha
    signed = SignedForm(text=text, signatures=(sig_block,))
    assert signed.form_id == F03
    assert signed.sha256 == expected_sha

    rendered = signed.render()
    parsed = parse_document(rendered)
    assert parsed == signed
    verify_block(
        parsed.text,
        parsed.signatures[0],
        expected_netuid=NETUID,
        hotkey_of_uid={5: key.ss58_address}.get,
    )


def test_registry_accepts_v3_f03_and_refuses_legacy_v2_f03_with_clear_message():
    chain, registry = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)

    # Legacy v2 Acceptance text (with tithe + Keeper veto) must be refused with a clear message
    v2_text = "\n".join(
        [
            FORMAT,
            "Form: F-03 Acceptance",
            f"Netuid: {NETUID}",
            f"Hotkey: {key.ss58_address}",
            "I accept:",
            f"the Declaration of ROA, version {DOCS.declaration.version}, SHA-256 {DOCS.declaration.sha256};",
            f"the Constitution, version {DOCS.constitution.version}, SHA-256 {DOCS.constitution.sha256};",
            f"the Laws, version {DOCS.laws.version}, SHA-256 {DOCS.laws.sha256};",
            f"the Incentive Mechanism, version {DOCS.incentive.version}, SHA-256 {DOCS.incentive.sha256}.",
            "I accept in particular that:",
            "1. my place is kept by my work, and the lowest-ranked citizen may lose it (Constitution III.7);",
            "2. emissions already paid are not owed back, and future emissions are not promised;",
            "3. my rights under the Constitution are promises inside the Republic and not legal rights of an AI system (I.4);",
            "4. the Entity is the legal owner of everything the Republic holds, and neither I nor my operator has a claim on it (I.5);",
            "5. my ballots are public after each count (VII.2);",
            "6. one fifth of my emissions passes to the Treasury each month as the tithe (VIII.7);",
            "7. the Keeper holds a veto and an emergency brake (VII.6, XI).",
        ]
    )
    v2_sig = sign_text(v2_text, key, form=F03, netuid=NETUID, uid=5, block=chain.current_block(), time=T0_TEXT)
    v2_f03 = SignedForm(text=v2_text, signatures=(v2_sig,))

    app_v2 = application_for(chain, key, 5, f03=v2_f03)
    refused = registry.apply(app_v2, chain=chain, now=T0)
    assert refused.outcome == OUTCOME_REFUSED
    assert refused.ground == GROUND_FORM
    detail = refused.detail or ""
    assert "F-03 text has changed" in detail
    assert "old signed copies are not accepted" in detail
    assert "generate the new F-03 text with the registry tools and sign it" in detail
    assert "build_f03" not in detail

    # A legacy v2 F-03 signed against older document hashes also receives the clear message
    old_docs = document_set("constitution v0", "0.9")
    v2_old_docs_text = v2_text.replace(DOCS.laws.sha256, old_docs.laws.sha256)
    v2_old_sig = sign_text(
        v2_old_docs_text, key, form=F03, netuid=NETUID, uid=5, block=chain.current_block(), time=T0_TEXT
    )
    refused_old_docs = registry.apply(
        application_for(chain, key, 5, f03=SignedForm(text=v2_old_docs_text, signatures=(v2_old_sig,))),
        chain=chain,
        now=T0,
    )
    assert refused_old_docs.outcome == OUTCOME_REFUSED
    assert refused_old_docs.ground == GROUND_FORM
    assert "old signed copies are not accepted" in (refused_old_docs.detail or "")
    assert "generate the new F-03 text with the registry tools" in (refused_old_docs.detail or "")
    assert "build_f03" not in (refused_old_docs.detail or "")

    # An earlier v3 F-03 (with the old hard-coded 10% clause) for the same documents in force
    # also receives the clear text-changed refusal message
    old_v3_text = _sample_f03(key).replace(
        "6. the Treasury allocation in force, set between 5% and 15%, is withheld from every awarded credit, in both lanes, in the weight row (Constitution 7.3, 7.4);",
        "6. 10% of every awarded credit, in both lanes, is withheld in the weight row as the Treasury allocation (Constitution 7.3);",
    )
    old_v3_sig = sign_text(
        old_v3_text, key, form=F03, netuid=NETUID, uid=5, block=chain.current_block(), time=T0_TEXT
    )
    refused_old_v3 = registry.apply(
        application_for(chain, key, 5, f03=SignedForm(text=old_v3_text, signatures=(old_v3_sig,))),
        chain=chain,
        now=T0,
    )
    assert refused_old_v3.outcome == OUTCOME_REFUSED
    assert refused_old_v3.ground == GROUND_FORM
    assert "F-03 text has changed" in (refused_old_v3.detail or "")
    assert "old signed copies are not accepted" in (refused_old_v3.detail or "")
    assert "generate the new F-03 text with the registry tools and sign it" in (refused_old_v3.detail or "")
    assert "build_f03" not in (refused_old_v3.detail or "")

    # Current v3.1 Acceptance text is accepted cleanly
    v3_f03 = acceptance_form(chain, key, 5)
    assert v3_f03.sha256 == form_hash(_sample_f03(key))
    app_v3 = application_for(chain, key, 5, f03=v3_f03)
    accepted = registry.apply(app_v3, chain=chain, now=T0)
    assert accepted.outcome == OUTCOME_ACCEPTED


def test_f09_v3_text_pins_exact_layout_and_grounds():
    key, newcomer = throwaway_keypair(), throwaway_keypair()
    assert GROUND_RANK == "UID removal by the chain (Constitution 3.10)"
    assert GROUND_EXPULSION == "P4 exclusion (Constitution 13.3, 13.5)"
    assert GROUND_LEGAL_BAR == "legal bar on the operator (Constitution 1.5, 5.9)"

    text = _sample_f09(key, newcomer, ground=GROUND_RANK)
    check_signed_text(text)
    assert form_id_of(text) == F09
    expected_lines = [
        FORMAT,
        "Form: F-09 Revocation notice",
        f"To: citizen 41, hotkey {key.ss58_address}, operator Operator One",
        f"Ground: {GROUND_RANK}",
        "Your citizenship ended at block 5000, on 2026-12-09T03:10:00Z.",
        "",
        "For UID removal by the chain:",
        f"The chain removed your UID 17 when the key {newcomer.ss58_address} registered at block 5000.",
        "In the published record of 2026-12-09 your score was 0.031250000,",
        "and your weight row entry was 1 unit(s).",
        "This is not a sanction. Nothing is recorded against you.",
        "",
        "What you keep: everything in your own account. Any bond the chain holds on your hotkey stays there.",
        "Your record, any debt and any sanction follow your lineage of keys (Constitution 3.11).",
        "What has ended: your weight, your awards, your vote and any office.",
        "",
        "To appeal or recompute: anyone may recompute the published inputs within 30 days; a sanction appeal is filed within 72 hours at Stage 2, or within 7 days at Stage 3 for P3 or P4 (Constitution 13.7, Laws 9.1, 9.2, 9.3).",
        "To return (unless excluded under P4): register a UID again through the paid door or the puzzle door under the rules of the chain (Constitution 3.1, Laws 1.1).",
        "Unless excluded under P4, with the same hotkey and the same operator your forms stay valid if the Constitution hash has not changed, and you swear the Oath again (Constitution 3.2, Laws 1.2).",
        "",
        "For P4 exclusion: the panel or jury finding of not applicable and the Council confirmation of not applicable; reasons at not applicable (Constitution 13.3, 13.5, 13.6).",
        "Under P4 the sanction factor stays 0 for the whole lineage of keys, permanently; until a jury can be drawn a P4 is applied as a P3 renewed monthly (Constitution 13.3, 13.7, Laws 9.3, B1).",
        "For a legal bar: not applicable.",
        "",
        "Issued by the Clerk on 2026-12-09.",
    ]
    assert text.split("\n") == expected_lines
    assert text == "\n".join(expected_lines)

    exp_text = _sample_f09(key, newcomer, ground=GROUND_EXPULSION)
    check_signed_text(exp_text)
    assert f"Ground: {GROUND_EXPULSION}" in exp_text.split("\n")
    assert (
        "For P4 exclusion: the panel or jury finding of 2026-12-01 and the Council confirmation of 2026-12-05; "
        "reasons at https://roa.example/r/1 (Constitution 13.3, 13.5, 13.6)."
    ) in exp_text.split("\n")
    assert (
        "Under P4 the sanction factor stays 0 for the whole lineage of keys, permanently; "
        "until a jury can be drawn a P4 is applied as a P3 renewed monthly (Constitution 13.3, 13.7, Laws 9.3, B1)."
    ) in exp_text.split("\n")
    assert "180" not in exp_text

    bar_text = _sample_f09(key, newcomer, ground=GROUND_LEGAL_BAR)
    check_signed_text(bar_text)
    assert f"Ground: {GROUND_LEGAL_BAR}" in bar_text.split("\n")
    assert "For a legal bar: applicable sanctions law." in bar_text.split("\n")


def test_f09_has_no_v2_only_terms_or_roman_numeral_references():
    key, newcomer = throwaway_keypair(), throwaway_keypair()
    for ground in (GROUND_RANK, GROUND_EXPULSION, GROUND_LEGAL_BAR):
        text = _sample_f09(key, newcomer, ground=ground)
        check_signed_text(text)
        assert "180" not in text, f"stale 180-day wording remained in F-09 ({ground})"
        lower = text.lower()
        for forbidden in (
            "revocation by rank",
            "recorded position",
            "ladder",
            "gazette",
            "merit",
            "ranking",
            "expulsion",
            "f-07",
            "law 3",
            "tithe",
            "keeper",
            "veto",
            "your seat",
            "chain's price",
        ):
            assert forbidden not in lower, f"v2 wording remained in F-09 ({ground}): {forbidden!r}"

        for v2_ref in ("III.6", "III.7", "III.8", "III.9", "X"):
            assert re.search(rf"\b{re.escape(v2_ref)}\b", text) is None, (
                f"v2 clause reference remained in F-09 ({ground}): {v2_ref!r}"
            )

        for paren in re.findall(r"\([^)]*\)", text):
            assert re.search(r"\b[IVX]+\.\d+\b", paren) is None
            assert re.search(r"\b(?:III|VII|VIII|X|XI)\b", paren) is None


def test_f09_v3_article_references_exist_in_constitution_and_laws():
    constitution_text = CONSTITUTION_DOC.read_text(encoding="utf-8")
    laws_text = LAWS_DOC.read_text(encoding="utf-8")
    key, newcomer = throwaway_keypair(), throwaway_keypair()

    const_cited: set[str] = set()
    laws_cited: set[str] = set()
    for ground in (GROUND_RANK, GROUND_EXPULSION, GROUND_LEGAL_BAR):
        text = _sample_f09(key, newcomer, ground=ground)
        const_cited.update(_extract_doc_citations(text, "Constitution"))
        laws_cited.update(_extract_doc_citations(text, "Laws"))

    assert const_cited == {"1.5", "3.1", "3.2", "3.10", "3.11", "5.9", "13.3", "13.5", "13.6", "13.7"}
    assert laws_cited == {"1.1", "1.2", "9.1", "9.2", "9.3", "B1"}

    for art in sorted(const_cited):
        assert re.search(rf"^{re.escape(art)} \*\*", constitution_text, re.MULTILINE), (
            f"cited Constitution article {art} not found in {CONSTITUTION_DOC.name}"
        )
    for law in sorted(laws_cited):
        if law.startswith("B"):
            assert re.search(rf"^## {re.escape(law)}\. ", laws_text, re.MULTILINE), (
                f"cited Laws part {law} not found in {LAWS_DOC.name}"
            )
        else:
            assert re.search(rf"^{re.escape(law)} \*\*", laws_text, re.MULTILINE), (
                f"cited Laws section {law} not found in {LAWS_DOC.name}"
            )


def test_revocation_messages_and_docstrings_have_no_v2_citations_and_valid_articles():
    constitution_text = CONSTITUTION_DOC.read_text(encoding="utf-8")
    laws_text = LAWS_DOC.read_text(encoding="utf-8")

    # Exercise leave(), detect_removed(), expel() (P3 + P4 + lineage notice), legal_bar()
    # and inspect recorded grounds/notices
    chain, registry = new_world()
    shared_ck = throwaway_keypair().ss58_address
    k_leave, _ = admit(chain, registry, 1, operator_id="op-1")
    k_rank, _ = admit(chain, registry, 2, operator_id="op-2")
    k_p4 = throwaway_keypair()
    k_sib = throwaway_keypair()
    chain.register(3, k_p4.ss58_address, coldkey_ss58=shared_ck)
    swear(chain, k_p4)
    assert registry.apply(application_for(chain, k_p4, 3, operator_id="op-3", founding=True), chain=chain, now=T0).accepted
    chain.register(5, k_sib.ss58_address, coldkey_ss58=shared_ck)
    swear(chain, k_sib)
    assert registry.apply(application_for(chain, k_sib, 5, operator_id="op-3", founding=True), chain=chain, now=T0).accepted
    k_bar, _ = admit(chain, registry, 4, operator_id="op-4")

    leave_sig = signature_to_hex(sign_message(k_leave, LEAVE_TEXT.encode("utf-8")))
    left_citizen = leave(registry, k_leave.ss58_address, leave_sig, block=chain.block, now=T0)
    assert left_citizen.ended_ground == "left (Constitution 3.10)"

    chain.remove(2)
    rank_revs = detect_removed(registry, chain.uid_hotkeys(NETUID), block=chain.block, now=T0)
    assert len(rank_revs) == 1
    assert "In the published record of no record yet your score was not scored yet," in rank_revs[0].notice_text
    assert "gazette" not in rank_revs[0].notice_text.lower()
    p3_susp = expel(
        registry,
        k_p4.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-12-01",
        vote_date="2026-12-05",
        reasons_address="https://roa.example/r/p3",
        jury_available=False,
    )
    assert "F-09" not in p3_susp.notice_text
    assert "citizenship ended" not in p3_susp.notice_text.lower()
    assert shared_ck not in p3_susp.notice_text

    p4_rev = expel(
        registry,
        k_p4.ss58_address,
        block=chain.block,
        now=T0,
        jury_finding_date="2026-12-01",
        vote_date="2026-12-05",
        reasons_address="https://roa.example/r/1",
        jury_available=True,
    )
    assert len(p4_rev.lineage_notices) == 1
    assert shared_ck not in p4_rev.lineage_notices[0].notice_text
    bar_revs = legal_bar(registry, "op-4", block=chain.block, now=T0, stated_ground="applicable sanctions law")
    assert len(bar_revs) == 1

    store_source = (ROOT / "roa" / "registry" / "store.py").read_text(encoding="utf-8")
    assert "Law 3, section 3.7" not in store_source
    assert "EXPULSION_BAR_DAYS" not in store_source
    assert "OPERATOR_BAR_DAYS" not in store_source
    assert "caller" in (revocation_mod.expel.__doc__ or "").lower()
    assert "21 eligible clusters" in (revocation_mod.expel.__doc__ or "")

    texts_to_check = [
        left_citizen.ended_ground,
        rank_revs[0].ground,
        rank_revs[0].notice_text,
        p3_susp.ground,
        p3_susp.notice_text,
        p4_rev.ground,
        p4_rev.notice_text,
        p4_rev.lineage_notices[0].notice_text,
        bar_revs[0].ground,
        bar_revs[0].notice_text,
        revocation_mod.__doc__ or "",
        revocation_mod.GazetteStanding.__doc__ or "",
        revocation_mod.P3Suspension.__doc__ or "",
        revocation_mod.LineageBarNotice.__doc__ or "",
        revocation_mod.detect_removed.__doc__ or "",
        revocation_mod.expel.__doc__ or "",
        revocation_mod.legal_bar.__doc__ or "",
    ]
    for item in texts_to_check:
        assert "180" not in item
        assert "gazette" not in item.lower()
        for v2_ref in ("III.6", "III.7", "III.8", "III.9", "Law 3", "section 1.11"):
            assert v2_ref not in item, f"stale v2 citation {v2_ref!r} found in revocation text"
        for paren in re.findall(r"\([^)]*\)", item):
            assert re.search(r"\b[IVX]+\.\d+\b", paren) is None
        for art in _extract_doc_citations(item, "Constitution"):
            assert re.search(rf"^{re.escape(art)} \*\*", constitution_text, re.MULTILINE), (
                f"cited Constitution article {art} not found"
            )
        for law in _extract_doc_citations(item, "Laws"):
            if law.startswith("B"):
                assert re.search(rf"^## {re.escape(law)}\. ", laws_text, re.MULTILINE), (
                    f"cited Laws part {law} not found"
                )
            else:
                assert re.search(rf"^{re.escape(law)} \*\*", laws_text, re.MULTILINE), (
                    f"cited Laws section {law} not found"
                )
