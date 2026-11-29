"""scripts/bundle_documents.py: the copies of the founding documents in the package equal the document set."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
from pathlib import Path

import pytest

from roa import documents

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bundle_documents.py"


def load_script():
    spec = importlib.util.spec_from_file_location("bundle_documents", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name
    spec.loader.exec_module(module)
    return module


bundle = load_script()


def text_of(name: str, version: str = "v1.0-draft", body: str = "Text.") -> bytes:
    return f"# {name}\n\n| Field | Value |\n|---|---|\n| Version | {version} |\n\n{body}\n".encode("utf-8")


@pytest.fixture()
def folders(tmp_path):
    docs, package = tmp_path / "docs", tmp_path / "package"
    docs.mkdir()
    package.mkdir()
    for name, file in documents.FILES.items():
        (docs / file).write_bytes(text_of(name))
        (package / file).write_bytes(text_of(name))
    (docs / "02-VISION.md").write_bytes(b"not one of the four\n")
    return docs, package


def run(*args: str) -> tuple:
    out = io.StringIO()
    code = bundle.main(list(args), out=out)
    return code, out.getvalue()


def test_the_copies_in_this_package_equal_the_document_set():
    """The check a release runs. Skipped where the document set is not beside the code."""
    docs_dir = bundle.find_docs_dir()
    if docs_dir is None:
        pytest.skip("the document set (docs/) is not beside this repository")
    code, report = run("--check")
    assert code == bundle.EXIT_OK, report
    assert "are equal to the document set, byte for byte" in report
    rows = {row.name: row for row in bundle.compare(docs_dir)}
    for name, document in documents.all_bundled().items():  # what the Oath and form F-03 will name
        assert rows[name].state == "equal" and rows[name].copy_sha256 == document.sha256 == rows[name].source_sha256
        assert rows[name].version == document.version and rows[name].size == document.size


def test_the_script_and_the_package_use_one_list_of_documents():
    assert bundle.FILES is documents.FILES and set(documents.FILES) == {"declaration", "constitution", "laws", "incentive"}
    assert bundle.PACKAGE_DIR == ROOT / "roa" / "documents"


def test_equal_copies_pass_and_a_changed_source_is_named(folders):
    docs, package = folders
    code, report = run("--docs-dir", str(docs), "--package-dir", str(package))
    assert code == 0 and "the 4 copies are equal" in report and "v1.0-draft" in report
    (docs / "05-CONSTITUTION-V3.md").write_bytes(text_of("constitution", "v1.1-draft", "Article I, amended."))
    code, report = run("--docs-dir", str(docs), "--package-dir", str(package))
    assert code == 1 and "DIFFERS" in report and "Result: NOT EQUAL. 05-CONSTITUTION-V3.md." in report
    row = [row for row in bundle.compare(docs, package) if row.name == "constitution"][0]
    assert row.source_sha256 != row.copy_sha256 and row.source_sha256 == hashlib.sha256((docs / "05-CONSTITUTION-V3.md").read_bytes()).hexdigest()
    assert (package / "05-CONSTITUTION-V3.md").read_bytes() == text_of("constitution")  # a check changes nothing


def test_write_copies_byte_for_byte_and_touches_nothing_else(folders):
    docs, package = folders
    odd = "# Laws\r\n\r\n| Version | v2 |\r\n\r\nLine with a tab\tand no newline at the end".encode("utf-8") + b"\xe2\x80\x94"
    (docs / "07-LAWS.md").write_bytes(odd)
    (package / "08-DECLARATION-OF-ROA.md").unlink()
    untouched = package / "09-INCENTIVE-MECHANISM-SPEC.md"
    before = untouched.stat().st_mtime_ns
    code, report = run("--write", "--docs-dir", str(docs), "--package-dir", str(package))
    assert code == 0 and "Written: 08-DECLARATION-OF-ROA.md, 07-LAWS.md" in report
    assert (package / "07-LAWS.md").read_bytes() == odd  # line ends, tabs and the missing last newline are kept
    assert sorted(path.name for path in package.iterdir()) == sorted(documents.FILES.values())  # no other file, no temporary file
    assert untouched.stat().st_mtime_ns == before  # an equal copy is left alone
    assert run("--docs-dir", str(docs), "--package-dir", str(package))[0] == 0
    assert run("--write", "--docs-dir", str(docs), "--package-dir", str(package))[1].count("Written") == 0


def test_nothing_is_written_when_a_source_is_missing_or_has_no_version(folders):
    docs, package = folders
    (docs / "07-LAWS.md").write_bytes(b"# Laws\n\nNo version table here.\n")
    (docs / "05-CONSTITUTION-V3.md").write_bytes(text_of("constitution", "v9"))
    code, report = run("--write", "--docs-dir", str(docs), "--package-dir", str(package))
    assert code == 1 and "SOURCE HAS NO VERSION LINE" in report and "Written" not in report
    assert (package / "05-CONSTITUTION-V3.md").read_bytes() == text_of("constitution")  # not even the good one was copied
    states = {row.name: row.state for row in bundle.compare(docs, package)}
    assert states == {"declaration": "equal", "constitution": "differs", "laws": "source has no version line", "incentive": "equal"}
    (package / "09-INCENTIVE-MECHANISM-SPEC.md").unlink()
    assert {row.name: row.state for row in bundle.compare(docs, package)}["incentive"] == "copy missing"
    assert bundle.write_copies(docs, package) == []


def test_a_folder_without_the_four_documents_is_not_a_document_set(folders, tmp_path):
    docs, package = folders
    (docs / "09-INCENTIVE-MECHANISM-SPEC.md").unlink()
    code, report = run("--docs-dir", str(docs), "--package-dir", str(package))
    assert code == 2 and report == ""
    assert bundle.find_docs_dir(str(tmp_path / "nowhere")) is None
    # The search takes the nearest folder that holds all four: docs/ beside the code, then one and two folders up.
    root = tmp_path / "repo" / "code" / "roa-subnet"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "RUNBOOK.md").write_text("not the document set")
    far = tmp_path / "repo" / "docs"
    far.mkdir()
    for name, file in documents.FILES.items():
        (far / file).write_bytes(text_of(name))
    assert bundle.find_docs_dir(root=root) == far.resolve()


def test_bad_command_lines_exit_with_two(folders, capsys):
    docs, package = folders
    assert run("--write", "--check", "--docs-dir", str(docs))[0] == 2
    assert run("--no-such-option")[0] == 2
    capsys.readouterr()


def test_the_json_report_holds_the_same_facts(folders):
    docs, package = folders
    code, report = run("--json", "--docs-dir", str(docs), "--package-dir", str(package))
    data = json.loads(report)
    assert code == 0 and [row["name"] for row in data["documents"]] == list(documents.FILES)
    assert all(row["state"] == "equal" and row["source_sha256"] == row["copy_sha256"] for row in data["documents"])
    assert data["written"] == [] and data["docs_dir"] == str(docs.resolve())


def test_a_release_needs_the_copies_inside_the_built_package(folders, tmp_path, monkeypatch):
    docs, package = folders
    listed = tmp_path / "listed.toml"
    listed.write_text('[tool.setuptools.package-data]\n"roa.judges" = ["config/*.json"]\n"roa.documents" = ["*.md"]\n')
    unlisted = tmp_path / "unlisted.toml"
    unlisted.write_text('[tool.setuptools.package-data]\n"roa.judges" = ["config/*.json"]\n')
    assert bundle.package_ships_documents(listed) is True and bundle.package_ships_documents(unlisted) is False
    assert bundle.package_ships_documents(tmp_path / "missing.toml") is None
    for ships, expected in ((True, 0), (False, 1), (None, 1)):
        monkeypatch.setattr(bundle, "package_ships_documents", lambda ships=ships: ships)
        code, report = run("--release", "--docs-dir", str(docs), "--package-dir", str(package))
        assert code == expected, ships
        assert ("would ship without the documents" in report) == (ships is False)
        assert run("--docs-dir", str(docs), "--package-dir", str(package))[0] == 0  # without --release it is a note


def test_the_script_uses_no_network_and_no_key():
    source = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+(socket|urllib|http|requests|httpx|aiohttp|bittensor|subprocess)\b", source, re.MULTILINE)
    assert not re.search(r"Keypair|Wallet\(|\.sign\(|mnemonic|seed", source)
