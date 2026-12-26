"""The founding documents, bundled with the package.

The Oath names the Constitution by its SHA-256 hash, and
the declaration of documents (form F-03) names four documents by version and hash.
The one-command demo needs these texts on the user's machine without any download, so
a copy of each travels inside the package. Their hashes are computed when they are
read, never typed into the code.

The copies are the signed v4 texts (document set v4 final, approved by the Owner,
2026-12-16). They are copied byte for byte from the document set (docs/) by
scripts/bundle_documents.py, which also tells whether the copies have fallen behind. A
release must run that check.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from importlib import resources

FILES = {
    "declaration": "08-DECLARATION-OF-ROA.md",
    "constitution": "05-CONSTITUTION-V3.md",
    "laws": "07-LAWS.md",
    "incentive": "09-INCENTIVE-MECHANISM-SPEC.md",
}
"""Name used in the code -> file in this folder (the same file names as in docs/)."""

_VERSION_LINE = re.compile(
    r"^(?:\|\s*Version\s*\|\s*([^|]+?)\s*\||\*\*Version:\*\*\s*(.+?))\s*$", re.MULTILINE
)  # v3 docs: "| Version | v3.0-draft |" table row, or "**Version:** v3.0-draft" (doc 09).
# v4 final docs: "**Version:** v4 final, approved by the Owner" - the whole line is the version text.


class DocumentMissing(LookupError):
    """A bundled document is not in the package, or carries no version line."""


@dataclass(frozen=True)
class BundledDocument:
    name: str
    file: str
    version: str
    sha256: str
    size: int


def read_bytes(name: str) -> bytes:
    """The exact bytes of one bundled document."""
    if name not in FILES:
        raise DocumentMissing(f"there is no bundled document called {name!r}")
    try:
        return resources.files(__name__).joinpath(FILES[name]).read_bytes()
    except (FileNotFoundError, OSError):
        raise DocumentMissing(f"the bundled document {FILES[name]} is not in the package") from None


def bundled(name: str) -> BundledDocument:
    data = read_bytes(name)
    found = _VERSION_LINE.search(data.decode("utf-8"))
    if found is None:
        raise DocumentMissing(f"the bundled document {FILES[name]} has no version line")
    return BundledDocument(
        name=name,
        file=FILES[name],
        version=found.group(1) or found.group(2),
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )


def all_bundled() -> dict[str, BundledDocument]:
    return {name: bundled(name) for name in FILES}


def document_set():
    """The four documents as the Registry wants them (version and hash of each)."""
    from roa.registry.forms import DocumentRef
    from roa.registry.store import DocumentSet

    refs = {name: DocumentRef(doc.version, doc.sha256) for name, doc in all_bundled().items()}
    return DocumentSet(**refs)
