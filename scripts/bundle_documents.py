#!/usr/bin/env python3
"""Keep the documents bundled with the package equal to the document set.

    python scripts/bundle_documents.py                    check (the default): changes nothing
    python scripts/bundle_documents.py --write            copy the documents into roa/documents/
    python scripts/bundle_documents.py --docs-dir PATH    say where the document set is
    python scripts/bundle_documents.py --release          the check a release runs (see below)
    python scripts/bundle_documents.py --json             the same report as JSON

Why this exists. The package carries a copy of four founding documents in
roa/documents/: the Declaration, the Constitution, the Laws and the Incentive Mechanism.
The Oath names the Constitution by its SHA-256 hash, and the declaration of documents
(form F-03) names all four by version and hash. A copy that has fallen behind the
document set would make every citizen swear to an old text. So the copies are made by
this script, byte for byte, and never edited by hand.

What the check compares, for each of the four files

- the source is in the document set and the copy is in roa/documents/;
- the two are equal byte for byte, so their SHA-256 hashes are equal;
- the text carries a version line ("| Version | ... |"), which the Registry reads.

It also reads pyproject.toml and says whether a built package would ship the copies
(roa.documents must be listed under [tool.setuptools.package-data]). Without --release
that is a note. With --release it is a failure, because a release that leaves the
documents out cannot run the Oath.

--write copies only when every source is present and has a version line. Otherwise
nothing is written. A file that is already equal is left untouched.

The document set is looked for in docs/ beside this repository's folders: the first
folder that holds all four files is used. Give --docs-dir when it is somewhere else.

Exit codes
    0   every copy is equal to its source (after --write: the copies were made)
    1   a copy is missing or differs, a source is missing or has no version line,
        or, with --release, the package would not ship the copies
    2   bad command line, or the document set was not found

This script reads and writes local files only. It uses no network, no key and no chain.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from roa.documents import _VERSION_LINE, FILES  # noqa: E402  (the one list of bundled documents)

EXIT_OK = 0
EXIT_BEHIND = 1
EXIT_USAGE = 2

STATE_EQUAL = "equal"
STATE_DIFFERS = "differs"
STATE_NO_COPY = "copy missing"
STATE_NO_SOURCE = "source missing"
STATE_NO_VERSION = "source has no version line"

PACKAGE_DIR = ROOT / "roa" / "documents"
PACKAGE_NAME = "roa.documents"


@dataclass(frozen=True)
class Row:
    """One bundled document: its source in the document set and its copy in the package."""

    name: str
    file: str
    state: str
    version: Optional[str]
    source_sha256: Optional[str]
    copy_sha256: Optional[str]
    size: Optional[int]


def _read(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _version(data: bytes) -> Optional[str]:
    try:
        found = _VERSION_LINE.search(data.decode("utf-8"))
    except UnicodeDecodeError:
        return None
    return (found.group(1) or found.group(2)) if found else None


def candidate_docs_dirs(root: Path = ROOT) -> list:
    """Where the document set may be, nearest first: docs/ beside the code, then one and two folders up."""
    return [root / "docs", root.parent / "docs", root.parent.parent / "docs"]


def find_docs_dir(given: Optional[str] = None, root: Path = ROOT) -> Optional[Path]:
    """The folder that holds all four documents, or None."""
    folders = [Path(given)] if given else candidate_docs_dirs(root)
    for folder in folders:
        if all((folder / file).is_file() for file in FILES.values()):
            return folder.resolve()
    return None


def compare(docs_dir: Path, package_dir: Path = PACKAGE_DIR) -> list:
    """One row per bundled document. Reads only."""
    rows = []
    for name, file in FILES.items():
        source, copy = _read(docs_dir / file), _read(package_dir / file)
        version = _version(source) if source is not None else None
        if source is None:
            state = STATE_NO_SOURCE
        elif version is None:
            state = STATE_NO_VERSION
        elif copy is None:
            state = STATE_NO_COPY
        else:
            state = STATE_EQUAL if copy == source else STATE_DIFFERS
        rows.append(
            Row(
                name=name,
                file=file,
                state=state,
                version=version,
                source_sha256=hashlib.sha256(source).hexdigest() if source is not None else None,
                copy_sha256=hashlib.sha256(copy).hexdigest() if copy is not None else None,
                size=len(source) if source is not None else None,
            )
        )
    return rows


def write_copies(docs_dir: Path, package_dir: Path = PACKAGE_DIR) -> list:
    """Copy each source that differs from its copy, byte for byte. Returns the files written.

    Nothing is written unless every source is present and has a version line. Each file
    is written to a temporary file in the same folder and then renamed, so a copy is
    whole or absent.
    """
    rows = compare(docs_dir, package_dir)
    if any(row.state in (STATE_NO_SOURCE, STATE_NO_VERSION) for row in rows):
        return []
    written = []
    package_dir.mkdir(parents=True, exist_ok=True)
    for row in rows:
        if row.state == STATE_EQUAL:
            continue
        data = (docs_dir / row.file).read_bytes()
        handle, temp_name = tempfile.mkstemp(dir=str(package_dir), prefix=".tmp-", suffix=".md")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_name, 0o644)
            os.replace(temp_name, package_dir / row.file)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        written.append(row.file)
    return written


def package_ships_documents(pyproject: Path = ROOT / "pyproject.toml") -> Optional[bool]:
    """True when a built package would carry the copies. None when that cannot be read."""
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        return None
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    patterns = data.get("tool", {}).get("setuptools", {}).get("package-data", {}).get(PACKAGE_NAME)
    if not isinstance(patterns, list):
        return False
    return any(pattern in ("*.md", "*") for pattern in patterns)


def _report(rows: Sequence[Row], docs_dir: Path, package_dir: Path, ships: Optional[bool], written: Sequence[str]) -> str:
    lines = [f"Document set:   {docs_dir}", f"Package copies: {package_dir}", ""]
    for row in rows:
        if row.state == STATE_EQUAL:
            detail = f"{row.version}  sha256 {row.source_sha256}  {row.size:,} bytes"
        elif row.state == STATE_DIFFERS:
            detail = f"source sha256 {row.source_sha256}  copy sha256 {row.copy_sha256}"
        elif row.state == STATE_NO_COPY:
            detail = f"source sha256 {row.source_sha256}"
        else:
            detail = ""
        state = row.state if row.state == STATE_EQUAL else row.state.upper()
        lines.append(f"  {row.name:<13} {row.file:<28} {state:<27} {detail}".rstrip())
    lines.append("")
    if written:
        lines.append("Written: " + ", ".join(written))
    behind = [row.file for row in rows if row.state != STATE_EQUAL]
    if behind:
        lines.append("Result: NOT EQUAL. " + ", ".join(behind) + ". Run this script with --write, then run the tests.")
    else:
        lines.append(f"Result: the {len(rows)} copies are equal to the document set, byte for byte.")
    if ships is False:
        lines.append(f"Note: pyproject.toml does not list {PACKAGE_NAME} under [tool.setuptools.package-data]. A built package would ship without the documents.")
    elif ships is None:
        lines.append("Note: pyproject.toml could not be read, so it is not known whether a built package ships the documents.")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bundle_documents.py", description="Check or make the copies of the founding documents in roa/documents/.")
    parser.add_argument("--write", action="store_true", help="copy the documents into the package (default: check only)")
    parser.add_argument("--check", action="store_true", help="check only (the default)")
    parser.add_argument("--release", action="store_true", help="also fail when the built package would not ship the copies")
    parser.add_argument("--docs-dir", default=None, metavar="PATH", help="the folder of the document set (default: docs/ near this repository)")
    parser.add_argument("--package-dir", default=None, metavar="PATH", help="the folder of the copies (default: roa/documents/ of this repository)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    return parser


def main(argv: Optional[Sequence[str]] = None, out=None) -> int:
    out = out or sys.stdout
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as stop:
        return EXIT_OK if stop.code == 0 else EXIT_USAGE
    if args.write and args.check:
        sys.stderr.write("error: give --check or --write, not both\n")
        return EXIT_USAGE
    docs_dir = find_docs_dir(args.docs_dir)
    if docs_dir is None:
        tried = [args.docs_dir] if args.docs_dir else [str(folder) for folder in candidate_docs_dirs()]
        sys.stderr.write("error: the document set was not found. A folder with all of " + ", ".join(FILES.values()) + " is needed. Looked in: " + ", ".join(tried) + "\n")
        return EXIT_USAGE
    package_dir = Path(args.package_dir).resolve() if args.package_dir else PACKAGE_DIR
    written = write_copies(docs_dir, package_dir) if args.write else []
    rows = compare(docs_dir, package_dir)
    ships = package_ships_documents()
    if args.json:
        out.write(json.dumps({"docs_dir": str(docs_dir), "package_dir": str(package_dir), "written": list(written),
                              "package_ships_documents": ships, "documents": [asdict(row) for row in rows]}, indent=2) + "\n")
    else:
        out.write(_report(rows, docs_dir, package_dir, ships, written))
    if any(row.state != STATE_EQUAL for row in rows):
        return EXIT_BEHIND
    if args.release and ships is not True:
        return EXIT_BEHIND
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
