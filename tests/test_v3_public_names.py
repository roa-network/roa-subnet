"""No owner, operator, host or internal name may appear in this public tree.

The words to look for are stored REVERSED, so that this file itself does not contain
them. The check reads every text file of the repository, splits it into words and
compares.

An IPv4 address is refused too, unless it is one that can belong to nobody: the
loopback, the unspecified address, or one of the three ranges reserved for
documentation (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24). Two test files are
fixtures for the secret scanner and for the address checks of the miner; they hold
public and reserved addresses on purpose and are listed by name below.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Reversed on purpose (see the docstring).
_REVERSED = (
    "semaj",
    "86t",
    "pukcab86t",
    "tob86t",
    "repyh86t",
    "akkep",
    "ihcom",
    "ihsus",
    "eillah",
    "renzteh",
    "1renzteh",
    "obatnoc",
    "sutol",
    "dnimsutol",
    "ibon",
    "ibontcejorp",
    "walcnepo",
    "hsadkraps",
    "xgd",
    "akia",
    "58reidlosgnillevart",
    "iaaim",
    "711ns",
)
FORBIDDEN = {word[::-1] for word in _REVERSED}
_HOST_ID = re.compile(r"^vmi\d+$")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
_DOCUMENTATION = tuple(ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))
# Fixtures that hold public or reserved addresses on purpose (scanner and address-check tests).
_ADDRESS_FIXTURES = {"tests/test_secret_scan.py", "tests/test_miner_chainops_cli.py"}
# Text that looks like an address and is not one: (file, text). The text is put together
# from its digits here, so that this file does not hold the dotted form itself.
_NOT_ADDRESSES = {
    ("roa/common/merkle.py", ".".join("2132")),  # a section number of the Merkle tree specification
    ("tests/test_governance_tally.py", ".".join("1234")),  # a made-up placeholder inside a test payload
}


def _belongs_to_nobody(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_loopback or ip.is_unspecified or any(ip in net for net in _DOCUMENTATION)
_TEXT_SUFFIXES = {
    ".py", ".md", ".json", ".toml", ".sh", ".txt", ".html", ".css", ".js", ".yml", ".yaml", ".service",
    ".timer", ".conf", ".lock", ".example", ".cfg", ".ini", ".svg", "",
}  # fmt: skip
_SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules", "data"}


def _files() -> list[Path]:
    out = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or any(part in _SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix.lower() in _TEXT_SUFFIXES:
            out.append(path)
    return out


def test_the_tree_is_walked() -> None:
    files = _files()
    assert len(files) > 100
    assert ROOT / "README.md" in files and ROOT / "roa" / "economy" / "market.py" in files


def test_no_owner_host_or_internal_name_in_the_tree() -> None:
    findings = []
    for path in _files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for word in re.findall(r"[A-Za-z0-9]+", line.lower()):
                if word in FORBIDDEN or _HOST_ID.match(word):
                    findings.append(f"{path.relative_to(ROOT)}:{number}")  # the word itself is not repeated
    assert findings == [], "names that must not be public were found at: " + ", ".join(sorted(set(findings))[:20])


def test_no_real_ip_address_in_the_tree() -> None:
    findings = []
    for path in _files():
        relative = path.relative_to(ROOT).as_posix()
        if relative in _ADDRESS_FIXTURES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for match in _IPV4.finditer(line):
                parts = [int(part) for part in match.groups()]
                address = ".".join(str(part) for part in parts)
                if any(part > 255 for part in parts) or (relative, address) in _NOT_ADDRESSES:
                    continue
                if not _belongs_to_nobody(address):
                    findings.append(f"{relative}:{number}")
    assert findings == [], "IPv4 addresses were found at: " + ", ".join(sorted(set(findings))[:20])
