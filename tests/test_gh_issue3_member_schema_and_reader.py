"""Tests for GitHub issue #3: ROA-MEMBER/1 JSON schema, members.json/declarations doc, and reader."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from bittensor.keyfiles import Keyfile

from roa.common.testing import throwaway_keypair
from roa.economy import signed as S

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "config" / "schemas" / "roa-member-v1.schema.json"
MEMBERS_DOC = ROOT / "docs" / "MEMBERS.md"

EXPECTED_FAMILIES = [
    "qwen",
    "llama",
    "mistral",
    "gemma",
    "deepseek",
    "phi",
    "glm",
    "kimi",
    "gpt-oss",
    "other",
]


def _import_md():
    from roa.economy import member_declarations as MD

    return MD


def _valid_record(uid: int = 7, hotkey: str | None = None, **over) -> dict:
    hk = hotkey or throwaway_keypair().ss58_address
    rec = {
        "schema": "roa.member/1",
        "uid": uid,
        "hotkey": hk,
        "model_family": "qwen",
        "linked_uids": [8, 9],
    }
    rec.update(over)
    return rec


def test_schema_file_exists_and_pins_fixed_model_family_enum() -> None:
    assert SCHEMA_FILE.is_file(), f"missing schema file {SCHEMA_FILE}"
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    assert schema["$schema"].startswith("https://json-schema.org/draft/2020-12/schema")
    assert schema["additionalProperties"] is False
    props = schema["properties"]
    assert set(("schema", "uid", "hotkey", "model_family", "linked_uids")).issubset(schema["required"])
    assert props["schema"]["const"] == "roa.member/1"
    assert props["model_family"]["enum"] == EXPECTED_FAMILIES
    assert "other_text" in props
    assert props["linked_uids"]["type"] == "array"
    assert props["linked_uids"]["uniqueItems"] is True
    # conditional rule requiring other_text when model_family == "other"
    assert schema["if"]["properties"]["model_family"]["const"] == "other"
    assert "other_text" in schema["then"]["required"]


def test_members_doc_and_references_exist() -> None:
    assert MEMBERS_DOC.is_file(), f"missing doc {MEMBERS_DOC}"
    text = MEMBERS_DOC.read_text(encoding="utf-8")
    assert "ROA-MEMBER/1" in text
    assert "members.json" in text
    assert "roa-member-v1.schema.json" in text
    assert "other_text" in text
    assert "linked_uids" in text
    for fam in EXPECTED_FAMILIES:
        assert fam in text, f"missing family {fam} in docs/MEMBERS.md"
    status_doc = (ROOT / "docs" / "TESTNET-615-STATUS.md").read_text(encoding="utf-8")
    assert "docs/MEMBERS.md" in status_doc
    assert "Model family is free text" not in status_doc


def test_reader_accepts_every_fixed_model_family_and_other_with_text() -> None:
    MD = _import_md()
    assert list(MD.MODEL_FAMILIES) == EXPECTED_FAMILIES
    assert MD.load_member_schema()["properties"]["model_family"]["enum"] == EXPECTED_FAMILIES
    for idx, fam in enumerate(EXPECTED_FAMILIES):
        extra = {"other_text": "custom-model-v1"} if fam == "other" else {}
        rec = _valid_record(uid=idx + 1, model_family=fam, linked_uids=[], **extra)
        parsed = MD.parse_member_declaration(rec)
        assert parsed.uid == idx + 1
        assert parsed.model_family == fam
        assert parsed.other_text == ("custom-model-v1" if fam == "other" else None)
        assert MD.parse_member_declaration(parsed.to_dict()) == parsed


def test_reader_opens_signed_roa_member_1_envelope_and_rejects_wrong_signer() -> None:
    MD = _import_md()
    key = throwaway_keypair()
    other = throwaway_keypair()
    decl = MD.parse_member_declaration(_valid_record(uid=12, hotkey=key.ss58_address, model_family="deepseek", linked_uids=[15]))
    envelope = MD.seal_member_declaration(decl, key)
    assert envelope.domain == S.DOMAIN_MEMBER
    opened = MD.open_member_declaration(envelope.to_dict())
    assert opened == decl
    # signed by a different key than hotkey must be refused
    forged = S.seal(decl.to_dict(), S.DOMAIN_MEMBER, other).to_dict()
    with pytest.raises(MD.MemberDeclarationError, match="signer"):
        MD.open_member_declaration(forged)


@pytest.mark.parametrize("bad_family", ["claude", "openai", "Qwen", "LLAMA", "", "   ", 123, None])
def test_reader_rejects_unknown_model_family(bad_family) -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="model_family"):
        MD.parse_member_declaration(_valid_record(model_family=bad_family))


@pytest.mark.parametrize("bad_other", [None, "", "   ", "\t\n", "line1\nline2", 42, "x" * 129])
def test_reader_rejects_other_without_valid_other_text(bad_other) -> None:
    MD = _import_md()
    rec = _valid_record(model_family="other", other_text=bad_other)
    with pytest.raises(MD.MemberDeclarationError, match="other_text"):
        MD.parse_member_declaration(rec)


def test_reader_rejects_other_missing_other_text_and_non_other_with_other_text() -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="other_text"):
        MD.parse_member_declaration(_valid_record(model_family="other"))
    with pytest.raises(MD.MemberDeclarationError, match="other_text"):
        MD.parse_member_declaration(_valid_record(model_family="qwen", other_text="should not be set"))


def test_reader_rejects_self_link() -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="self-link"):
        MD.parse_member_declaration(_valid_record(uid=7, linked_uids=[5, 7, 9]))


def test_reader_rejects_duplicate_uid_in_linked_uids_and_across_records(tmp_path: Path) -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="duplicate"):
        MD.parse_member_declaration(_valid_record(uid=7, linked_uids=[8, 9, 8]))
    # duplicate UID across two declarations in a list / file
    rec_a = _valid_record(uid=7, hotkey=throwaway_keypair().ss58_address, linked_uids=[])
    rec_b = _valid_record(uid=7, hotkey=throwaway_keypair().ss58_address, linked_uids=[])
    with pytest.raises(MD.MemberDeclarationError, match="duplicate uid"):
        MD.read_member_declarations([rec_a, rec_b])
    file_path = tmp_path / "declarations.json"
    file_path.write_text(json.dumps([rec_a, rec_b]), encoding="utf-8")
    with pytest.raises(MD.MemberDeclarationError, match="duplicate uid"):
        MD.load_member_declarations(file_path)


def test_reader_rejects_duplicate_hotkey_unknown_fields_and_bad_types() -> None:
    MD = _import_md()
    same_hk = throwaway_keypair().ss58_address
    with pytest.raises(MD.MemberDeclarationError, match="duplicate hotkey"):
        MD.read_member_declarations([
            _valid_record(uid=1, hotkey=same_hk, linked_uids=[]),
            _valid_record(uid=2, hotkey=same_hk, linked_uids=[]),
        ])
    with pytest.raises(MD.MemberDeclarationError, match="unknown"):
        MD.parse_member_declaration({**_valid_record(), "extra_field": 1})
    with pytest.raises(MD.MemberDeclarationError):
        MD.parse_member_declaration(_valid_record(uid=True))
    with pytest.raises(MD.MemberDeclarationError):
        MD.parse_member_declaration(_valid_record(uid=-1))
    with pytest.raises(MD.MemberDeclarationError):
        MD.parse_member_declaration(_valid_record(hotkey="not-ss58"))
    with pytest.raises(MD.MemberDeclarationError):
        MD.parse_member_declaration(_valid_record(linked_uids=[True]))


def test_build_members_from_declarations_matches_chain_and_links_operator_group() -> None:
    MD = _import_md()
    k1, c1 = throwaway_keypair(), throwaway_keypair()
    k2, c2 = throwaway_keypair(), throwaway_keypair()
    d1 = MD.seal_member_declaration(
        MD.parse_member_declaration(_valid_record(uid=10, hotkey=k1.ss58_address, model_family="kimi", linked_uids=[11])),
        k1,
    ).to_dict()
    d2 = MD.seal_member_declaration(
        MD.parse_member_declaration(_valid_record(uid=11, hotkey=k2.ss58_address, model_family="glm", linked_uids=[10])),
        k2,
    ).to_dict()
    decls = MD.read_member_declarations([d1, d2], signed_only=True)
    registered = {
        10: (k1.ss58_address, c1.ss58_address),
        11: (k2.ss58_address, c2.ss58_address),
    }
    members = MD.build_members_from_declarations(decls, registered=registered, admitted_day="2026-12-04")
    assert len(members) == 2
    assert members.related(k1.ss58_address, k2.ss58_address) == "same-operator-group"
    # wrong chain hotkey must be refused
    wrong_reg = {10: (throwaway_keypair().ss58_address, c1.ss58_address), 11: (k2.ss58_address, c2.ss58_address)}
    with pytest.raises(MD.MemberDeclarationError, match="chain"):
        MD.build_members_from_declarations(decls, registered=wrong_reg, admitted_day="2026-12-04")


# ---- Mutual-link grouping, signing command, and input edge-case checks ----


def test_one_sided_link_is_recorded_visibly_but_never_groups() -> None:
    MD = _import_md()
    ka, ca = throwaway_keypair(), throwaway_keypair()
    kb, cb = throwaway_keypair(), throwaway_keypair()
    da = MD.parse_member_declaration(_valid_record(uid=10, hotkey=ka.ss58_address, linked_uids=[11, 99]))
    db = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[]))
    reg = {
        10: (ka.ss58_address, ca.ss58_address),
        11: (kb.ss58_address, cb.ss58_address),
    }

    report = MD.build_members_report([da, db], registered=reg, admitted_day="2026-12-04")
    assert report.mutual_links == ()
    assert report.one_sided_links == (
        MD.OneSidedLink(declarant_uid=10, target_uid=11, reason="not-reciprocated"),
        MD.OneSidedLink(declarant_uid=10, target_uid=99, reason="target-undeclared"),
    )
    assert MD.find_one_sided_links([da, db]) == report.one_sided_links
    assert report.members.related(ka.ss58_address, kb.ss58_address) is None
    assert report.members.by_uid(10).operator_group == ""
    assert report.members.by_uid(11).operator_group == ""

    # build_members_from_declarations also enforces mutual-only and populates optional one_sided_out
    captured: list = []
    members = MD.build_members_from_declarations(
        [da, db], registered=reg, admitted_day="2026-12-04", one_sided_out=captured
    )
    assert members.related(ka.ss58_address, kb.ss58_address) is None
    assert tuple(captured) == report.one_sided_links


def test_mutual_link_and_transitive_chain_vs_mixed_one_sided() -> None:
    MD = _import_md()
    ka, ca = throwaway_keypair(), throwaway_keypair()
    kb, cb = throwaway_keypair(), throwaway_keypair()
    kc, cc = throwaway_keypair(), throwaway_keypair()
    reg = {
        10: (ka.ss58_address, ca.ss58_address),
        11: (kb.ss58_address, cb.ss58_address),
        12: (kc.ss58_address, cc.ss58_address),
    }

    # Chain A <-> B <-> C: transitive closure of mutual links groups A, B, C into one operator group
    da = MD.parse_member_declaration(_valid_record(uid=10, hotkey=ka.ss58_address, linked_uids=[11]))
    db = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[10, 12]))
    dc = MD.parse_member_declaration(_valid_record(uid=12, hotkey=kc.ss58_address, linked_uids=[11]))
    chain_report = MD.build_members_report([da, db, dc], registered=reg, admitted_day="2026-12-04")
    assert chain_report.mutual_links == ((10, 11), (11, 12))
    assert chain_report.one_sided_links == ()
    assert chain_report.members.by_uid(10).operator_group == "linked-uid-10"
    assert chain_report.members.by_uid(11).operator_group == "linked-uid-10"
    assert chain_report.members.by_uid(12).operator_group == "linked-uid-10"
    assert chain_report.members.related(ka.ss58_address, kb.ss58_address) == "same-operator-group"
    assert chain_report.members.related(kb.ss58_address, kc.ss58_address) == "same-operator-group"
    assert chain_report.members.related(ka.ss58_address, kc.ss58_address) == "same-operator-group"

    # Mixed: A <-> B mutual, B -> C one-sided (C does not list B) => A,B grouped; C ungrouped; B->C recorded
    dc_unlinked = MD.parse_member_declaration(_valid_record(uid=12, hotkey=kc.ss58_address, linked_uids=[]))
    mixed = MD.build_members_report([da, db, dc_unlinked], registered=reg, admitted_day="2026-12-04")
    assert mixed.mutual_links == ((10, 11),)
    assert mixed.one_sided_links == (
        MD.OneSidedLink(declarant_uid=11, target_uid=12, reason="not-reciprocated"),
    )
    assert mixed.members.related(ka.ss58_address, kb.ss58_address) == "same-operator-group"
    assert mixed.members.related(ka.ss58_address, kc.ss58_address) is None
    assert mixed.members.related(kb.ss58_address, kc.ss58_address) is None
    assert mixed.members.by_uid(12).operator_group == ""


def test_members_doc_implies_no_intake_service_and_sign_cli_works(tmp_path: Path) -> None:
    MD = _import_md()
    text = MEMBERS_DOC.read_text(encoding="utf-8")
    assert "no intake service" in text.lower()
    assert "library functions" in text.lower()
    assert "before adding the entry to" not in text

    # Behavioural test of documented command:
    # python -m roa.economy sign --domain ROA-MEMBER/1 --record my-member.json --key-path /path/to/hotkey-file
    key = throwaway_keypair()
    key_path = tmp_path / "throwaway_hotkey"
    Keyfile(str(key_path)).set_keypair(key, encrypt=False, overwrite=True)
    key_path.chmod(0o600)

    record = _valid_record(uid=21, hotkey=key.ss58_address, model_family="qwen", linked_uids=[22], netuid=615)
    rec_path = tmp_path / "my-member.json"
    rec_path.write_text(json.dumps(record), encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "roa.economy",
            "sign",
            "--domain",
            "ROA-MEMBER/1",
            "--record",
            str(rec_path),
            "--key-path",
            str(key_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    envelope = json.loads(res.stdout)
    assert envelope["domain"] == S.DOMAIN_MEMBER
    opened = MD.open_member_declaration(envelope)
    assert opened == MD.parse_member_declaration(record)


def test_no_assert_statements_in_member_declarations_module() -> None:
    src = (ROOT / "roa" / "economy" / "member_declarations.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    asserts = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    assert asserts == [], f"production assert statement(s) found on line(s): {asserts}"


@pytest.mark.parametrize("non_object_payload", [[1, 2, 3], "not-an-object", 42])
def test_open_member_declaration_refuses_non_object_payload_cleanly(non_object_payload, monkeypatch) -> None:
    MD = _import_md()
    key = throwaway_keypair()
    # 1. Wire-format envelope with a non-object JSON payload must fail with MemberDeclarationError
    raw_payload = json.dumps(non_object_payload, separators=(",", ":"))
    from roa.common.canonical import sha256_hex
    from roa.common.keys import sign_message, signature_to_hex, signer_key_type

    digest = sha256_hex(raw_payload.encode("utf-8"))
    wire_env = {
        "schema": S.ENVELOPE_SCHEMA,
        "domain": S.DOMAIN_MEMBER,
        "payload": raw_payload,
        "payload_sha256": digest,
        "signer": str(key.ss58_address),
        "key_type": signer_key_type(key),
        "signature": signature_to_hex(sign_message(key, S.signing_message(S.DOMAIN_MEMBER, digest))),
    }
    with pytest.raises(MD.MemberDeclarationError):
        MD.open_member_declaration(wire_env)

    # 2. Defensive guard inside open_member_declaration if signed.record() returns a non-Mapping
    valid_env = S.seal(_valid_record(hotkey=key.ss58_address), S.DOMAIN_MEMBER, key).to_dict()
    monkeypatch.setattr(S.Signed, "record", lambda self: non_object_payload)
    with pytest.raises(MD.MemberDeclarationError, match="object"):
        MD.open_member_declaration(valid_env)


@pytest.mark.parametrize("padded", [" custom-model", "custom-model ", "  custom-model  "])
def test_rejects_leading_or_trailing_whitespace_in_other_text_and_operator_group(padded: str) -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="whitespace"):
        MD.parse_member_declaration(_valid_record(model_family="other", other_text=padded))
    with pytest.raises(MD.MemberDeclarationError, match="whitespace"):
        MD.parse_member_declaration(_valid_record(operator_group=padded))


@pytest.mark.parametrize("reserved", ["linked-uid-", "linked-uid-1", "linked-uid-12"])
def test_rejects_reserved_linked_uid_prefix_in_explicit_operator_group(reserved: str) -> None:
    MD = _import_md()
    with pytest.raises(MD.MemberDeclarationError, match="linked-uid-"):
        MD.parse_member_declaration(_valid_record(operator_group=reserved))


# ---- Explicit operator_group label and mutual-link relatedness checks ----


def test_unlinked_uids_with_same_explicit_operator_group_are_not_related() -> None:
    MD = _import_md()
    kv, cv = throwaway_keypair(), throwaway_keypair()
    kx, cx = throwaway_keypair(), throwaway_keypair()
    reg = {
        10: (kv.ss58_address, cv.ss58_address),
        11: (kx.ss58_address, cx.ss58_address),
    }

    # Two unlinked singletons declaring the same explicit operator_group must NOT be related
    dv = MD.parse_member_declaration(_valid_record(uid=10, hotkey=kv.ss58_address, linked_uids=[], operator_group="acme"))
    dx = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kx.ss58_address, linked_uids=[], operator_group="acme"))
    report = MD.build_members_report([dv, dx], registered=reg, admitted_day="2026-12-04")
    assert report.members.related(kv.ss58_address, kx.ss58_address) is None
    assert report.members.by_uid(10).operator_group == ""
    assert report.members.by_uid(11).operator_group == ""
    assert report.ignored_operator_groups == (
        MD.IgnoredOperatorGroup(uid=10, label="acme", reason="no-mutual-link"),
        MD.IgnoredOperatorGroup(uid=11, label="acme", reason="no-mutual-link"),
    )

    # One-sided link plus copied label still must NOT relate them
    dx_one_sided = MD.parse_member_declaration(
        _valid_record(uid=11, hotkey=kx.ss58_address, linked_uids=[10], operator_group="acme")
    )
    report2 = MD.build_members_report([dv, dx_one_sided], registered=reg, admitted_day="2026-12-04")
    assert report2.members.related(kv.ss58_address, kx.ss58_address) is None
    assert report2.members.by_uid(10).operator_group == ""
    assert report2.members.by_uid(11).operator_group == ""


def test_mutual_group_sharing_explicit_label_stays_related() -> None:
    MD = _import_md()
    ka, ca = throwaway_keypair(), throwaway_keypair()
    kb, cb = throwaway_keypair(), throwaway_keypair()
    kc, cc = throwaway_keypair(), throwaway_keypair()
    reg = {
        10: (ka.ss58_address, ca.ss58_address),
        11: (kb.ss58_address, cb.ss58_address),
        12: (kc.ss58_address, cc.ss58_address),
    }

    da = MD.parse_member_declaration(_valid_record(uid=10, hotkey=ka.ss58_address, linked_uids=[11], operator_group="acme"))
    db = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[10, 12], operator_group="acme"))
    dc = MD.parse_member_declaration(_valid_record(uid=12, hotkey=kc.ss58_address, linked_uids=[11], operator_group="acme"))

    report = MD.build_members_report([da, db, dc], registered=reg, admitted_day="2026-12-04")
    assert report.ignored_operator_groups == ()
    assert report.members.by_uid(10).operator_group == "acme"
    assert report.members.by_uid(11).operator_group == "acme"
    assert report.members.by_uid(12).operator_group == "acme"
    assert report.members.related(ka.ss58_address, kb.ss58_address) == "same-operator-group"
    assert report.members.related(kb.ss58_address, kc.ss58_address) == "same-operator-group"
    assert report.members.related(ka.ss58_address, kc.ss58_address) == "same-operator-group"

    # Conflicting explicit labels inside one mutual component fail closed
    db_conflict = MD.parse_member_declaration(
        _valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[10], operator_group="beta")
    )
    with pytest.raises(MD.MemberDeclarationError, match="conflicting operator_group"):
        MD.build_members_report([da, db_conflict], registered=reg, admitted_day="2026-12-04")


def test_copied_label_across_unlinked_groups_never_relates_groups() -> None:
    MD = _import_md()
    kv1, cv1 = throwaway_keypair(), throwaway_keypair()
    kv2, cv2 = throwaway_keypair(), throwaway_keypair()
    kx1, cx1 = throwaway_keypair(), throwaway_keypair()
    kx2, cx2 = throwaway_keypair(), throwaway_keypair()
    reg_3 = {
        10: (kv1.ss58_address, cv1.ss58_address),
        11: (kv2.ss58_address, cv2.ss58_address),
        20: (kx1.ss58_address, cx1.ss58_address),
    }
    dv1 = MD.parse_member_declaration(_valid_record(uid=10, hotkey=kv1.ss58_address, linked_uids=[11], operator_group="acme"))
    dv2 = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kv2.ss58_address, linked_uids=[10], operator_group="acme"))
    dx_solo = MD.parse_member_declaration(_valid_record(uid=20, hotkey=kx1.ss58_address, linked_uids=[], operator_group="acme"))

    # Case 1: singleton X copies mutual group V's public label
    rep_solo = MD.build_members_report([dv1, dv2, dx_solo], registered=reg_3, admitted_day="2026-12-04")
    assert rep_solo.members.related(kv1.ss58_address, kv2.ss58_address) == "same-operator-group"
    assert rep_solo.members.related(kv1.ss58_address, kx1.ss58_address) is None
    assert rep_solo.members.related(kv2.ss58_address, kx1.ss58_address) is None
    assert rep_solo.members.by_uid(10).operator_group == "linked-uid-10"
    assert rep_solo.members.by_uid(11).operator_group == "linked-uid-10"
    assert rep_solo.members.by_uid(20).operator_group == ""
    assert rep_solo.ignored_operator_groups == (
        MD.IgnoredOperatorGroup(uid=10, label="acme", reason="shared-across-unlinked-groups"),
        MD.IgnoredOperatorGroup(uid=11, label="acme", reason="shared-across-unlinked-groups"),
        MD.IgnoredOperatorGroup(uid=20, label="acme", reason="no-mutual-link"),
    )

    # Case 2: a second mutual group {20, 21} copies mutual group {10, 11}'s public label
    reg_4 = {**reg_3, 21: (kx2.ss58_address, cx2.ss58_address)}
    dx1 = MD.parse_member_declaration(_valid_record(uid=20, hotkey=kx1.ss58_address, linked_uids=[21], operator_group="acme"))
    dx2 = MD.parse_member_declaration(_valid_record(uid=21, hotkey=kx2.ss58_address, linked_uids=[20], operator_group="acme"))
    captured_ignored: list = []
    members = MD.build_members_from_declarations(
        [dv1, dv2, dx1, dx2],
        registered=reg_4,
        admitted_day="2026-12-04",
        ignored_groups_out=captured_ignored,
    )
    assert members.related(kv1.ss58_address, kv2.ss58_address) == "same-operator-group"
    assert members.related(kx1.ss58_address, kx2.ss58_address) == "same-operator-group"
    assert members.related(kv1.ss58_address, kx1.ss58_address) is None
    assert members.related(kv2.ss58_address, kx2.ss58_address) is None
    assert members.by_uid(10).operator_group == "linked-uid-10"
    assert members.by_uid(20).operator_group == "linked-uid-20"
    assert tuple(captured_ignored) == (
        MD.IgnoredOperatorGroup(uid=10, label="acme", reason="shared-across-unlinked-groups"),
        MD.IgnoredOperatorGroup(uid=11, label="acme", reason="shared-across-unlinked-groups"),
        MD.IgnoredOperatorGroup(uid=20, label="acme", reason="shared-across-unlinked-groups"),
        MD.IgnoredOperatorGroup(uid=21, label="acme", reason="shared-across-unlinked-groups"),
    )


def test_empty_operator_group_is_documented_and_treated_as_no_label() -> None:
    MD = _import_md()
    ka, ca = throwaway_keypair(), throwaway_keypair()
    kb, cb = throwaway_keypair(), throwaway_keypair()
    reg = {
        10: (ka.ss58_address, ca.ss58_address),
        11: (kb.ss58_address, cb.ss58_address),
    }

    # Empty string "" is accepted as no label (same as null/omitted)
    da = MD.parse_member_declaration(_valid_record(uid=10, hotkey=ka.ss58_address, linked_uids=[], operator_group=""))
    db = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[], operator_group=""))
    assert da.operator_group == ""
    assert MD.parse_member_declaration(da.to_dict()) == da

    rep_unlinked = MD.build_members_report([da, db], registered=reg, admitted_day="2026-12-04")
    assert rep_unlinked.members.related(ka.ss58_address, kb.ss58_address) is None
    assert rep_unlinked.members.by_uid(10).operator_group == ""
    assert rep_unlinked.members.by_uid(11).operator_group == ""
    assert rep_unlinked.ignored_operator_groups == ()

    # Mutual pair where one declares "" and the other declares "team-a" has no conflict
    da_m = MD.parse_member_declaration(_valid_record(uid=10, hotkey=ka.ss58_address, linked_uids=[11], operator_group=""))
    db_m = MD.parse_member_declaration(_valid_record(uid=11, hotkey=kb.ss58_address, linked_uids=[10], operator_group="team-a"))
    rep_mutual = MD.build_members_report([da_m, db_m], registered=reg, admitted_day="2026-12-04")
    assert rep_mutual.members.by_uid(10).operator_group == "team-a"
    assert rep_mutual.members.by_uid(11).operator_group == "team-a"
    assert rep_mutual.ignored_operator_groups == ()

    # Docs explicitly document "" as no label and explicit-label rule
    doc_text = MEMBERS_DOC.read_text(encoding="utf-8")
    assert '""' in doc_text and "no label" in doc_text.lower()
    assert "ignored_operator_groups" in doc_text


# ---- JSON Schema pattern checks, reader authority, and label-copy fallback ----


def _matches_schema_node(value, node: dict) -> bool:
    """Evaluate the Draft 2020-12 JSON Schema keywords used in roa-member-v1.schema.json."""
    if "type" in node:
        types = node["type"] if isinstance(node["type"], list) else [node["type"]]
        ok = False
        for t in types:
            if t == "null" and value is None:
                ok = True
            elif t == "object" and isinstance(value, dict):
                ok = True
            elif t == "array" and isinstance(value, list):
                ok = True
            elif t == "string" and isinstance(value, str):
                ok = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                ok = True
        if not ok:
            return False
    if "const" in node and value != node["const"]:
        return False
    if "enum" in node and value not in node["enum"]:
        return False
    if isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in node and value < node["minimum"]:
            return False
        if "maximum" in node and value > node["maximum"]:
            return False
    if isinstance(value, str):
        if "minLength" in node and len(value) < node["minLength"]:
            return False
        if "maxLength" in node and len(value) > node["maxLength"]:
            return False
        if "pattern" in node and re.search(node["pattern"], value) is None:
            return False
    if isinstance(value, list):
        if "maxItems" in node and len(value) > node["maxItems"]:
            return False
        if node.get("uniqueItems") and len(set(value)) != len(value):
            return False
        if "items" in node and not all(_matches_schema_node(x, node["items"]) for x in value):
            return False
    if isinstance(value, dict):
        props = node.get("properties", {})
        if node.get("additionalProperties") is False:
            if any(k not in props for k in value):
                return False
        for req in node.get("required", ()):
            if req not in value:
                return False
        for k, sub in props.items():
            if k in value and not _matches_schema_node(value[k], sub):
                return False
    if "not" in node and _matches_schema_node(value, node["not"]):
        return False
    if "if" in node:
        branch = node.get("then") if _matches_schema_node(value, node["if"]) else node.get("else")
        if branch is not None and not _matches_schema_node(value, branch):
            return False
    return True


def test_schema_patterns_tightened_and_reader_authoritative_documented() -> None:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    assert schema["properties"]["model_family"]["enum"] == EXPECTED_FAMILIES

    # Normative reader-authority note present in both schema and docs/MEMBERS.md
    assert "member_declarations.py" in schema["description"]
    assert "authorit" in schema["description"].lower()
    doc_text = MEMBERS_DOC.read_text(encoding="utf-8")
    assert "member_declarations.py" in doc_text
    assert "enforcing authority" in doc_text.lower()
    assert "passing json schema alone does not accept a declaration" in doc_text.lower()

    other_rx = re.compile(schema["then"]["properties"]["other_text"]["pattern"])
    group_rx = re.compile(schema["properties"]["operator_group"]["pattern"])
    ss58_rx = re.compile(schema["properties"]["hotkey"]["pattern"])
    assert schema["properties"]["coldkey"]["pattern"] == schema["properties"]["hotkey"]["pattern"]

    # Valid single-line strings
    for ok in ("a", "custom-arch-7b", "custom arch 7b", "team-1"):
        assert other_rx.search(ok) is not None, ok
        assert group_rx.search(ok) is not None, ok
    # Empty string "" allowed for operator_group (no label), rejected for other_text
    assert group_rx.search("") is not None
    assert other_rx.search("") is None

    # Disallowed whitespace / control chars / Unicode line separators rejected by BOTH patterns
    for bad in (
        " ",
        " leading",
        "trailing ",
        "a\tb",
        "a\nb",
        "a\rb",
        "a\x00b",
        "a\x1fb",
        "a\x7fb",
        "a\x85b",
        "a\u2028b",
        "a\u2029b",
        "\u2028a",
        "a\u2029",
    ):
        assert other_rx.search(bad) is None, f"other_text pattern should reject {bad!r}"
        assert group_rx.search(bad) is None, f"operator_group pattern should reject {bad!r}"

    # Base58 pattern rejects whitespace, empty, and non-Base58 characters
    assert ss58_rx.search(throwaway_keypair().ss58_address) is not None
    for bad_addr in ("", " 5Grw", "5Grw ", "0OIl", "not-ss58"):
        assert ss58_rx.search(bad_addr) is None, bad_addr


def test_schema_valid_but_reader_invalid_cases_are_refused() -> None:
    """Cases JSON Schema cannot express alone pass the schema yet MUST be refused by the reader."""
    MD = _import_md()
    schema = MD.load_member_schema()

    # Baseline valid record passes both JSON Schema and Python reader
    baseline = _valid_record(uid=7, linked_uids=[8, 9], operator_group="")
    assert _matches_schema_node(baseline, schema) is True
    assert MD.parse_member_declaration(baseline).uid == 7

    # 1. Self-link: uid appears in linked_uids (JSON Schema cannot compare against sibling uid)
    self_link = _valid_record(uid=7, linked_uids=[5, 7, 9])
    assert _matches_schema_node(self_link, schema) is True
    with pytest.raises(MD.MemberDeclarationError, match="self-link"):
        MD.parse_member_declaration(self_link)

    # 2. Bad SS58 checksum in hotkey (syntactically valid Base58 within 1..64 chars)
    bad_hotkey = _valid_record(uid=7, hotkey="1" * 48, linked_uids=[])
    assert _matches_schema_node(bad_hotkey, schema) is True
    with pytest.raises(MD.MemberDeclarationError, match="SS58"):
        MD.parse_member_declaration(bad_hotkey)

    # 3. Bad SS58 checksum in optional coldkey
    bad_coldkey = _valid_record(uid=7, coldkey="1" * 48, linked_uids=[])
    assert _matches_schema_node(bad_coldkey, schema) is True
    with pytest.raises(MD.MemberDeclarationError, match="SS58"):
        MD.parse_member_declaration(bad_coldkey)

    # 4. Duplicate UID across two schema-valid records
    rec_a = _valid_record(uid=7, hotkey=throwaway_keypair().ss58_address, linked_uids=[])
    rec_b = _valid_record(uid=7, hotkey=throwaway_keypair().ss58_address, linked_uids=[])
    assert _matches_schema_node(rec_a, schema) is True
    assert _matches_schema_node(rec_b, schema) is True
    with pytest.raises(MD.MemberDeclarationError, match="duplicate uid"):
        MD.read_member_declarations([rec_a, rec_b])

    # 5. Duplicate hotkey across two schema-valid records
    dup_hk = throwaway_keypair().ss58_address
    hk_a = _valid_record(uid=1, hotkey=dup_hk, linked_uids=[])
    hk_b = _valid_record(uid=2, hotkey=dup_hk, linked_uids=[])
    assert _matches_schema_node(hk_a, schema) is True
    assert _matches_schema_node(hk_b, schema) is True
    with pytest.raises(MD.MemberDeclarationError, match="duplicate hotkey"):
        MD.read_member_declarations([hk_a, hk_b])

    # 6. Mismatched envelope signer on a schema-valid payload
    owner_key = throwaway_keypair()
    other_key = throwaway_keypair()
    payload = _valid_record(uid=12, hotkey=owner_key.ss58_address, linked_uids=[])
    assert _matches_schema_node(payload, schema) is True
    forged_env = S.seal(payload, S.DOMAIN_MEMBER, other_key).to_dict()
    with pytest.raises(MD.MemberDeclarationError, match="signer"):
        MD.open_member_declaration(forged_env)


def test_members_doc_notes_outsider_label_copy_fallback() -> None:
    doc_text = MEMBERS_DOC.read_text(encoding="utf-8")
    assert "outsider copying" in doc_text.lower()
    assert "linked-uid-<lowest_uid>" in doc_text
    assert "relatedness is unchanged" in doc_text.lower()
    assert "ignored_operator_groups" in doc_text
