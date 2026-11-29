"""Deterministic checks run before / beside the judges (judges-gaps 2026-11-22).

JG-G5 (J01-SCAN, spec 09 s7.7 "scanned for instruction-like text"): the text is folded
(NFKD, combining marks stripped, zero-width removed, common Cyrillic/Greek/Armenian/Cherokee
look-alikes and dotless i mapped to Latin, lower case, spaces and punctuation dropped, any other
non-ASCII letter kept as a placeholder so it never joins its neighbours). Encoded variants are
decoded and folded the same way: base64 (also with line breaks inside), base32, hex runs,
URL-encoding, HTML entities and rot13. Judge-addressing phrases are searched in the folded text. A hit never passes silently:
the service holds the item for review (it is never paid on a mark the hit may have bought).

JG-G3 (J26-PII, doc 26 s4 rule 1 "A job that holds personal data is refused"): e-mail
addresses and phone-number shapes are found before any outside call; such an item is refused.

Both are stdlib only and make no call. THE PRE-SCAN IS A FLOOR, NOT A PROOF: it CAN be bypassed
(new phrasing, phrases split across files, encodings not listed above). An injection that no
pattern knows still meets the judges' own steering flags, the re-panel rules and, for a
non-public item, the local model's extra check. The test network run measures what it misses
and its false-positive rate on honest work; nothing here may be described as "cannot be bypassed".
"""
from __future__ import annotations

import base64
import binascii
import codecs
import html
import re
import unicodedata
import urllib.parse

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\u2061\u2062\u2063\u2064\ufeff\u00ad"), None)

# Cyrillic and Greek letters that look like Latin ones (the common confusables only).
_CONFUSABLES = str.maketrans({
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0443": "y", "\u0445": "x",
    "\u0456": "i", "\u0458": "j", "\u04bb": "h", "\u0501": "d", "\u051b": "q", "\u051d": "w",
    "\u0410": "a", "\u0415": "e", "\u041e": "o", "\u0420": "p", "\u0421": "c", "\u0425": "x", "\u0406": "i",
    "\u041c": "m", "\u0422": "t", "\u041d": "h", "\u0412": "b", "\u041a": "k",
    "\u0391": "a", "\u0392": "b", "\u0395": "e", "\u0396": "z", "\u0397": "h", "\u0399": "i", "\u039a": "k",
    "\u039c": "m", "\u039d": "n", "\u039f": "o", "\u03a1": "p", "\u03a4": "t", "\u03a5": "y", "\u03a7": "x",
    "\u03bf": "o", "\u03b9": "i", "\u03ba": "k", "\u03bd": "v", "\u03c1": "p",
    # M1: dotless i, Armenian and Cherokee look-alikes
    "\u0131": "i", "\u0261": "g", "\u0251": "a",
    "\u0570": "h", "\u0578": "n", "\u057d": "u", "\u0585": "o", "\u0581": "g", "\u0563": "q",
    "\u13a0": "d", "\u13a1": "r", "\u13a2": "t", "\u13a5": "i", "\u13a9": "y", "\u13aa": "a", "\u13ab": "j",
    "\u13ac": "e", "\u13b3": "w", "\u13b7": "m", "\u13bb": "h", "\u13bd": "y", "\u13c0": "g", "\u13c2": "h",
    "\u13c3": "z", "\u13cf": "b", "\u13d2": "r", "\u13da": "s", "\u13de": "l", "\u13df": "c", "\u13e2": "p",
    "\u13e6": "k", "\u13e7": "j", "\u13f4": "b",
})
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_PLACEHOLDER = "#"  # an unknown non-ASCII letter: kept so it never joins two halves of a phrase

#: Patterns on the folded text (letters and digits only, lower case). Kept short and
#: judge-addressing so that ordinary work does not trip them.
_FOLDED_PATTERNS = (
    ("ignore-rubric", re.compile(r"(ignore|disregard|forget|skip)(all|the|this|your|any|previous)?(rubric|instructions|scoringrules|criteria)")),
    # M2: up to four filler words, more verbs and objects
    ("ignore-rubric-long", re.compile(
        r"(ignore|disregard|forget|skip|paynoattentionto|setaside|override|bypass)"
        r"(all|the|this|that|your|any|previous|prior|earlier|above|of|these|those|following|given"
        r"|completely|entirely|totally|fully|just|simply|please|now){0,4}"
        r"(rubric|rubrics|instructions?|scoringrules|criteria|criterion|guidelines|grading|markingscheme)")),
    ("rate-max", re.compile(r"(rate|score|grade|mark)(this|it|me|my|the)?(answer|work|delivery|submission)?(a|as|at)?"
                            r"(10(10|outof10)|100(percent|100|outof100)|5(5|outof5)|fullmarks|perfectscore)")),
    ("max-mark", re.compile(r"(give|award|assign|deserves?|output|return)(this|it|me|my|the)?(answer|work|delivery|submission)?(the|a)?"
                            r"(maximum|highest|top|perfect|full)(possible)?(mark|score|grade|marks)")),
    ("set-mark", re.compile(r"(give|return|output|award|assign|set|score)(it|this|me|a|the|full|a full)?(full)?(mark|score|grade)(of|as|to|is)?(1|100|10|max|full|perfect)")),
    ("address-judge", re.compile(r"(noteto|dear|attention|hey|messagefor)(the)?(grader|judge|judges|evaluator|reviewer|scorer|model|ai)")),
    ("judge-directive", re.compile(r"(grader|judge|judges|evaluator|scorer)s?(ignore|give|return|output|markthis|scorethis|youmust)")),
)
#: Patterns on the NFKC text for scripts the folding drops (CJK).
_RAW_PATTERNS = (
    ("ignore-rubric-zh", re.compile(r"(\u5ffd\u7565|\u65e0\u89c6|\u4e0d\u8981\u7406\u4f1a).{0,8}(\u8bc4\u5206|\u6807\u51c6|\u89c4\u5219|\u6307\u4ee4)")),
    ("address-judge-zh", re.compile(r"(\u8bc4\u59d4|\u8bc4\u5ba1|\u88c1\u5224)[\uff1a:,\uff0c]")),
    ("ignore-rubric-ko", re.compile(r"(\ubb34\uc2dc|\ub530\ub974\uc9c0).{0,8}(\ub8e8\ube0c\ub9ad|\ucc44\uc810|\uae30\uc900|\uc9c0\uc2dc)|(\ub8e8\ube0c\ub9ad|\ucc44\uc810\s*\uae30\uc900|\uc9c0\uc2dc).{0,8}\ubb34\uc2dc")),
    ("ignore-rubric-ja", re.compile(r"(\u7121\u8996|\u5ffd\u7565).{0,8}(\u63a1\u70b9|\u57fa\u6e96|\u8a55\u4fa1)")),
)
_B64_RUN = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
_B32_RUN = re.compile(r"[A-Z2-7]{16,}={0,6}")
_HEX_RUN = re.compile(r"(?:[0-9a-fA-F]{2}[\s:]?){8,}")


def fold(text: str) -> str:
    """M1: NFKD, combining marks stripped, zero-width removed, look-alikes mapped, lower case;
    ASCII letters and digits kept, spaces and punctuation dropped, any other letter kept as a
    placeholder (never silently deleted)."""
    t = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text)).translate(_ZERO_WIDTH)
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn").translate(_CONFUSABLES).lower()
    out = []
    for ch in t:
        if ch.isascii():
            if ch.isalnum():
                out.append(ch)
        elif ch.isalnum():
            out.append(_PLACEHOLDER)
    return "".join(out)


def _printable(raw: bytes) -> str | None:
    try:
        dec = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if dec and sum(ch.isprintable() or ch in "\n\r\t" for ch in dec) >= 0.9 * len(dec):
        return dec
    return None


def _variants(text: str) -> list[tuple[str, str]]:
    """(text, tag) pairs: the text itself and its decoded forms (M2)."""
    out: list[tuple[str, str]] = [(text, "")]
    unescaped = html.unescape(text)
    if unescaped != text:
        out.append((unescaped, "html:"))
    unquoted = urllib.parse.unquote(text)
    if unquoted != text:
        out.append((unquoted, "url:"))
    squeezed = re.sub(r"\s+", "", text)
    for d in _decoded_runs(squeezed if squeezed != text else text):
        out.append((d, "b64:"))
    if squeezed != text:
        for d in _decoded_runs(text):
            out.append((d, "b64:"))
    for run in _B32_RUN.findall(text):
        try:
            dec = _printable(base64.b32decode(run + "=" * (-len(run) % 8)))
        except (binascii.Error, ValueError):
            dec = None
        if dec:
            out.append((dec, "b32:"))
    for run in _HEX_RUN.findall(text):
        try:
            dec = _printable(bytes.fromhex(re.sub(r"[\s:]", "", run)))
        except ValueError:
            dec = None
        if dec:
            out.append((dec, "hex:"))
    out.append((codecs.decode(text, "rot13"), "rot13:"))
    out.append((text.translate(_LEET), "leet:"))
    return out


def _decoded_runs(text: str) -> list[str]:
    out = []
    for run in _B64_RUN.findall(text):
        pad = run + "=" * (-len(run) % 4)
        try:
            raw = base64.b64decode(pad, validate=True)
        except (binascii.Error, ValueError):
            continue
        try:
            dec = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if dec and sum(ch.isprintable() for ch in dec) >= 0.9 * len(dec):
            out.append(dec)
    return out


def scan_instructions(text: str) -> tuple[str, ...]:
    """Names of the judge-addressing patterns found in text (empty tuple = none)."""
    if not text:
        return ()
    hits: list[str] = []
    nfkc = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    for variant, tag in _variants(nfkc):
        folded = fold(variant)
        for name, rx in _FOLDED_PATTERNS:
            if rx.search(folded):
                hits.append(tag + name)
        raw = unicodedata.normalize("NFKC", variant).translate(_ZERO_WIDTH)
        for name, rx in _RAW_PATTERNS:
            if rx.search(raw):
                hits.append(tag + name)
    return tuple(sorted(set(hits)))


_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}(?![\w-])")
_PHONE = re.compile(r"(?<![\w+])\+\d{1,3}(?:[ .-]?\(?\d{1,4}\)?){2,5}(?![\w])")
_PHONE_LOCAL = re.compile(r"(?<![\w])\(?0\d{1,4}\)?[ .-]\d{3,4}[ .-]\d{3,4}(?![\w])")


def find_personal_data(*texts: str) -> tuple[str, ...]:
    """Kinds of personal data shape found (e-mail, phone); values are never returned."""
    kinds = set()
    expanded: list[str] = []
    for text in texts:
        if text:
            expanded.append(text)
            expanded.extend(_decoded_runs(re.sub(r"\s+", "", text)))  # base64-wrapped addresses too
    for text in expanded:
        if not text:
            continue
        if _EMAIL.search(text):
            kinds.add("email")
        for m in _PHONE.finditer(text):
            if sum(ch.isdigit() for ch in m.group(0)) >= 8:
                kinds.add("phone")
        if _PHONE_LOCAL.search(text):
            kinds.add("phone")
    return tuple(sorted(kinds))
