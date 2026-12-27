"""Copied deliveries across hotkeys (security row B11; owner decision #6387 item 3).

The intake already refuses the same record twice. This module catches the next step:
one piece of work delivered again, by another hotkey, for another job. The same work is
counted ONCE: the first delivery keeps its credit, every later copy is credited zero,
and a copy from another hotkey becomes an offence report (INCIDENT_COPIED) for the
policing ladder. The epoch pipeline (pipeline.run_epoch, EpochInputs.copy_items) runs
this before scoring: a zeroed record's job supplies nothing, and the report (with its
incidents) is written into the evidence outputs, so rebuild() repeats it.

How two deliveries are found to be the same work (any one is enough):

1. the same delivery_sha256 (byte-identical work);
2. the same normalised fingerprint: the text in Unicode NFKC, case-folded, every run of
   non-letters/digits turned into one space (a copy with changed spacing, case or
   punctuation);
3. near copies: word shingles of SHINGLE_WORDS words, scored as the larger of Jaccard
   similarity and CONTAINMENT (shared shingles / shingles of the smaller text), at or above
   near_bp / 10,000 (default 90%), for texts of at least MIN_NEAR_WORDS words. Containment
   stops padding: a copy with many new words appended still contains the original.

Every earlier delivery is compared, including ones already zeroed as copies, so a chain of
small edits (A -> A' -> A'') still leads back to the first original (fix pass 2, #6400).

Which one is the original (fix pass 2): the earliest chain commit block (commit_block, the
block of the delivery's on-chain record); deliveries without a chain block come after every
delivery with one (an on-chain record proves when the work existed, a stated time does not),
and among themselves by delivered_utc read as a UTC time (Z or +00:00 only; any other offset
or a time without a zone is refused); then the lower record id. Nothing else (stake, rank,
cluster) can make a later copy the original.

Every non-deterministic delivery must carry its text (fix pass 2): a delivery the validator
cannot read cannot be checked, and a one-byte change would hide it.

Deterministic jobs (a program-checked job whose answer is fixed: deterministic=True) expect
identical answers, so the same answer is not an offence - but it is not paid without limit:
one cluster is paid once per answer (later ones are zeroed, no offence), and across clusters
at most deterministic_cap deliveries of one answer are paid (default DETERMINISTIC_CAP).
Short texts (under MIN_FINGERPRINT_CHARS after normalising, like "42") are never evidence.

Known limit, accepted and documented (fix pass 5, CG5-6): a text that normalises to fewer
than MIN_FINGERPRINT_CHARS (40) characters gets no fingerprint, and one of fewer than
MIN_NEAR_WORDS words gets no shingles. Such a short delivery is compared by its byte hash
only: a short answer copied with any change of spacing, case or punctuation is NOT flagged.
This is on purpose (short answers collide by chance and are not evidence of copying); the
judge rubric and the per-job pay limits are the guard for short work. find_copies compares
each text delivery with every earlier one (quadratic in the day's deliveries); the day's
intake cap bounds it.

Same hotkey, same work, two jobs: counted once, no offence (re-use of one's own work is
not theft, but it is not paid twice). Same cluster, other hotkey: counted once AND an
offence, because one Operator must not multiply credit by hotkeys (CN-MI2).

Fix pass 3 (CG3-2/3/4, owner decisions #6403/#6407):

- Copy evidence is hashes and fingerprints only (#6407). The published evidence carries the
  PUBLIC form of each delivery (record_id, job_id, hotkey, cluster, delivered_utc,
  commit_block, delivery_sha256, fingerprint, deterministic), never its text. The Clerk
  keeps the texts privately. rebuild() re-checks the report from the public form
  (report_from_public): every same-hash and same-fingerprint pair is re-derived, every
  finding is checked for order, reason and offence; given the Clerk's texts,
  verify_fingerprints() proves each published fingerprint is the hash of its text.
- "deterministic" comes from the JOB's program-checked spec (SettledJob.deterministic), not
  from the delivery: find_copies(job_deterministic=...) refuses an item whose flag differs.
- Task and rubric text is not evidence: shingles found in the job's task text are taken out
  before near copies are scored (task_texts=...), and containment counts only between texts
  of comparable length (the smaller has at least CONTAINMENT_MIN_RATIO_BP of the larger's
  shingles); Jaccard still applies at any length.

Fix pass 4 (CG4-3/4/5, owner decisions #6403 option A, #6407):

- Sliding-window containment (CG4-5). When the LATER delivery is much longer than the earlier
  one (the comparable-length guard fails), the later text is cut into windows of the
  earlier text's shingle count and the best window is scored. A copy padded to 3x its length
  is caught; the absolute floor (at least NEAR_MIN_SHARED_SHINGLES shared shingles) and the
  direction (only an earlier text contained in a later, longer one) keep a short quoted
  block inside a long original from being called a copy of it.
- Near-copy audit root (CG4-3). A near copy cannot be re-derived from fingerprints. Each
  near finding therefore publishes the hashes of the shingles it shares with the delivery it
  matched (shared_shingle_hashes: hashes only, never the words, #6407), and the report
  publishes near_audit_root = SHA-256 (canonical JSON) over the sorted
  (record_id, original_record_id, similarity_bp, shared_shingle_hashes) of every near finding.
  report_from_public recomputes the root from the published hashes and refuses a mismatch;
  the epoch pipeline requires the Clerk's signature over that root (pipeline.py). Without
  the Clerk's texts a public rebuild accepts a near finding ONLY under that signed root;
  with the texts it re-derives every finding in full.
- Deterministic findings name the exact original the rules give (CG4-4): the first paid
  answer of the same cluster, or the first delivery of that answer for the cap.

Fix pass 6 (#6416/#6442/#6447):

- Keyed shingle hashes (F6-B-1). An unkeyed hash of a five-word shingle can be tested
  against guessed phrases, and overlapping shingles rebuild the text, which #6407 keeps
  private. The published shared_shingle_hashes are therefore keyed with shingle_key():
  a key derived from every text delivery of the day (record id and text). Only someone
  who holds all of the day's texts - the Clerk, or an auditor she gives them to - can
  make the key, and the same texts always give the same key, so a rebuild with the
  Clerk's texts re-derives every hash.
- A near finding must name a first original, i.e. a credited delivery (F6-B-5, GLM6-2):
  report_from_public refuses a near finding whose named original is itself a copy.

Known limit (stated, open; F6-B-3): find_copies compares the deliveries it is given - one
day's deliveries in the epoch pipeline. A delivery copied on a later day is not compared
with earlier days. How many earlier days to compare is a question for the owner
(open questions in the fix log).

Pure: no clock, no network, no randomness. The same input gives the same report.
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex, tagged_hash
from roa.common.errors import RoaError

INCIDENT_COPIED = "copied-delivery"
REASON_SAME_BYTES = "same delivery hash"
REASON_SAME_TEXT = "same normalised text"
REASON_NEAR_TEXT = "near copy"
REASON_DETERMINISTIC_CLUSTER = "same fixed answer from one cluster"
REASON_DETERMINISTIC_CAP = "fixed answer paid the most times allowed"
ZEROED_JOB_REASON = "copied delivery: credited zero"
SHINGLE_WORDS = 5
MIN_NEAR_WORDS = 20
MIN_FINGERPRINT_CHARS = 40
DEFAULT_NEAR_BP = 9000
DETERMINISTIC_CAP = 5
CONTAINMENT_MIN_RATIO_BP = 5000  # containment only between texts of comparable length (fix pass 3, CG3-4)
NEAR_MIN_SHARED_SHINGLES = 30  # fix pass 4 (CG4-5): sliding-window containment needs at least this many shared shingles
NEAR_AUDIT_TAG = "roa-near-audit"  # the message the Clerk signs is NEAR_AUDIT_TAG + ":" + near_audit_root
SHINGLE_KEY_TAG = "delivery-shingle-key"  # fix pass 6 (F6-B-1): the day's key for the published shingle hashes
SHINGLE_KEY_BYTES = 32

_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


class CopyError(RoaError):
    """A delivery item is not well formed."""


def normalise(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold().replace("_", " ")
    return _NON_WORD.sub(" ", folded).strip()


def fingerprint(text: str) -> Optional[str]:
    """Hash of the normalised text, or None when it is too short to be evidence."""
    norm = normalise(text)
    if len(norm) < MIN_FINGERPRINT_CHARS:
        return None
    return tagged_hash("delivery-text", norm.encode("utf-8")).hex()


def _all_shingles(text: str) -> frozenset:
    words = normalise(text).split()
    return frozenset(" ".join(words[i : i + SHINGLE_WORDS]) for i in range(len(words) - SHINGLE_WORDS + 1))


def shingles(text: str, exclude: frozenset = frozenset()) -> frozenset:
    """Word shingles of a text, without the shingles of the task/rubric text (exclude).
    Too little left after that (fewer than a MIN_NEAR_WORDS-word text has) = no near evidence."""
    words = normalise(text).split()
    if len(words) < MIN_NEAR_WORDS:
        return frozenset()
    own = _all_shingles(text) - exclude
    if len(own) < MIN_NEAR_WORDS - SHINGLE_WORDS + 1:
        return frozenset()
    return own


def shingle_list(text: str, exclude: frozenset = frozenset()) -> list:
    """The shingles of a text in reading order (task shingles left out), for the sliding
    window (CG4-5). Empty when shingles() would give no near evidence."""
    if not shingles(text, exclude):
        return []
    words = normalise(text).split()
    return [s for s in (" ".join(words[i : i + SHINGLE_WORDS]) for i in range(len(words) - SHINGLE_WORDS + 1)) if s not in exclude]


def window_containment(earlier: frozenset, later: Sequence[str]) -> tuple[int, int]:
    """Fix pass 4 (CG4-5): the best share of the EARLIER text's shingles found inside one
    window of the later text, windows being len(earlier) shingles long. Returns
    (basis points, shared shingles of that window). Linear time (one sliding count)."""
    size = len(earlier)
    if not size or not later:
        return 0, 0
    counts: dict[str, int] = {}
    inside = best = 0
    for n, sh in enumerate(later):
        if sh in earlier:
            counts[sh] = counts.get(sh, 0) + 1
            if counts[sh] == 1:
                inside += 1
        if n >= size:
            old = later[n - size]
            if old in earlier:
                counts[old] -= 1
                if counts[old] == 0:
                    inside -= 1
        best = max(best, inside)
    return best * 10_000 // size, best


def shingle_key(items: Iterable[Any]) -> bytes:
    """Fix pass 6 (F6-B-1): the key for one day's published shingle hashes.

    Derived from every delivery of the day that carries a text (record id and text, in
    record-id order). Nobody without all of those texts can make it, so a published hash
    cannot be tested against a guessed phrase; the same texts always give the same key."""
    rows = sorted([item.record_id, item.text] for item in items if getattr(item, "text", None) is not None)
    return tagged_hash(SHINGLE_KEY_TAG, canonical_json(rows))


def shingle_hash(shingle: str, key: bytes) -> str:
    """The published hash of one shared shingle (never the words, #6407), keyed with the
    day's shingle_key() (fix pass 6, F6-B-1)."""
    if not isinstance(key, (bytes, bytearray)) or len(key) < SHINGLE_KEY_BYTES:
        raise CopyError("a shingle hash needs the day's 32-byte shingle key")
    return tagged_hash("delivery-shingle", bytes(key), shingle.encode("utf-8")).hex()


def similarity_bp(a: frozenset, b: frozenset) -> int:
    """Jaccard similarity in basis points."""
    if not a or not b:
        return 0
    return len(a & b) * 10_000 // len(a | b)


def containment_bp(a: frozenset, b: frozenset) -> int:
    """Shared shingles over the shingles of the smaller text, in basis points (padding-proof).
    Fix pass 3 (CG3-4): only between texts of comparable length - when the smaller holds
    fewer than CONTAINMENT_MIN_RATIO_BP of the larger's shingles this is 0 (a short shared
    block is not a copy of a long text); Jaccard still scores them."""
    if not a or not b:
        return 0
    small, large = min(len(a), len(b)), max(len(a), len(b))
    if small * 10_000 < CONTAINMENT_MIN_RATIO_BP * large:
        return 0
    return len(a & b) * 10_000 // small


def near_score_bp(a: frozenset, b: frozenset) -> int:
    return max(similarity_bp(a, b), containment_bp(a, b))


def near_score_ordered(later_set: frozenset, later_list: Sequence[str], earlier_set: frozenset) -> int:
    """The near score of a LATER delivery against an EARLIER one (CG4-5): Jaccard, plain
    containment between comparable lengths, and - when the later text is the longer one and
    the lengths are not comparable - sliding-window containment of the earlier text in the
    later one, counted only with at least NEAR_MIN_SHARED_SHINGLES shared shingles."""
    score = near_score_bp(later_set, earlier_set)
    if later_set and earlier_set and len(later_set) > len(earlier_set) \
            and len(earlier_set) * 10_000 < CONTAINMENT_MIN_RATIO_BP * len(later_set):
        bp, shared = window_containment(earlier_set, later_list)
        if shared >= NEAR_MIN_SHARED_SHINGLES:
            score = max(score, bp)
    return score


def near_audit_root(findings: Iterable["CopyFinding"]) -> Optional[str]:
    """Fix pass 4 (CG4-3): SHA-256 over the sorted (record_id, original_record_id,
    similarity_bp, shared_shingle_hashes) of every near finding; None when there is none."""
    rows = sorted([f.record_id, f.original_record_id, f.similarity_bp, sorted(f.shared_shingle_hashes)]
                  for f in findings if f.reason == REASON_NEAR_TEXT)
    if not rows:
        return None
    return hash_canonical(rows)


def near_audit_message(root: str) -> bytes:
    """The bytes the Clerk signs for one day's near-copy audit root."""
    return f"{NEAR_AUDIT_TAG}:{root}".encode("ascii")


def utc_key(text: str) -> str:
    """delivered_utc as one fixed UTC text (YYYY-MM-DDTHH:MM:SS.ffffffZ). Only Z or +00:00."""
    if not isinstance(text, str) or not text:
        raise CopyError("delivered_utc must be non-empty text")
    raw = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        moment = _dt.datetime.fromisoformat(raw)
    except ValueError:
        raise CopyError("delivered_utc must be an ISO 8601 time") from None
    if moment.tzinfo is None or moment.utcoffset() != _dt.timedelta(0):
        raise CopyError("delivered_utc must be a UTC time ending in Z or +00:00")
    return moment.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class DeliveryItem:
    record_id: str
    job_id: str
    hotkey: str
    cluster: str
    delivered_utc: str  # ISO 8601 UTC (Z or +00:00)
    delivery_sha256: str
    text: Optional[str] = None  # the work itself; required unless deterministic
    deterministic: bool = False  # the job expects one fixed answer
    commit_block: Optional[int] = None  # the block of the delivery's on-chain record

    def __post_init__(self) -> None:
        for name in ("record_id", "job_id", "hotkey", "cluster", "delivered_utc"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise CopyError(f"{name} must be non-empty text")
        if not is_sha256_hex(self.delivery_sha256):
            raise CopyError("delivery_sha256 must be a SHA-256 hash in lower-case hex")
        utc_key(self.delivered_utc)
        if not isinstance(self.deterministic, bool):
            raise CopyError("deterministic must be true or false")
        if self.text is not None and not isinstance(self.text, str):
            raise CopyError("text must be text")
        if not self.deterministic and self.text is None:
            raise CopyError("a delivery that is not a fixed answer must carry its text, or it cannot be checked for copies")
        if self.commit_block is not None and (isinstance(self.commit_block, bool) or not isinstance(self.commit_block, int) or self.commit_block < 0):
            raise CopyError("commit_block is a block number, zero or more, or null")

    def order_key(self) -> tuple:
        on_chain = self.commit_block is not None
        return (0 if on_chain else 1, self.commit_block if on_chain else 0, utc_key(self.delivered_utc), self.record_id)

    def to_dict(self) -> dict:
        """The Clerk's PRIVATE form (with the text). Never published (#6407): use public_dict()."""
        return {"record_id": self.record_id, "job_id": self.job_id, "hotkey": self.hotkey, "cluster": self.cluster,
                "delivered_utc": self.delivered_utc, "delivery_sha256": self.delivery_sha256, "text": self.text,
                "deterministic": self.deterministic, "commit_block": self.commit_block}

    def public(self) -> "PublicDeliveryItem":
        return PublicDeliveryItem(self.record_id, self.job_id, self.hotkey, self.cluster, self.delivered_utc,
                                  self.delivery_sha256, None if self.text is None else fingerprint(self.text),
                                  self.deterministic, self.commit_block)

    def public_dict(self) -> dict:
        """The published form (#6407): hashes and the fingerprint, never the text."""
        return self.public().to_dict()

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "DeliveryItem":
        wanted = {"record_id", "job_id", "hotkey", "cluster", "delivered_utc", "delivery_sha256", "text", "deterministic", "commit_block"}
        if not isinstance(raw, Mapping) or set(raw) != wanted:
            raise CopyError("a delivery item holds exactly: " + ", ".join(sorted(wanted)))
        return cls(**{name: raw[name] for name in wanted})


@dataclass(frozen=True)
class PublicDeliveryItem:
    """One delivery as the evidence file publishes it (fix pass 3, CG3-2, #6407): no text."""

    record_id: str
    job_id: str
    hotkey: str
    cluster: str
    delivered_utc: str
    delivery_sha256: str
    fingerprint: Optional[str]  # copies.fingerprint(text); None for a short or absent text
    deterministic: bool
    commit_block: Optional[int]

    FIELDS = ("record_id", "job_id", "hotkey", "cluster", "delivered_utc", "commit_block", "delivery_sha256", "fingerprint", "deterministic")

    def __post_init__(self) -> None:
        for name in ("record_id", "job_id", "hotkey", "cluster", "delivered_utc"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise CopyError(f"{name} must be non-empty text")
        if not is_sha256_hex(self.delivery_sha256):
            raise CopyError("delivery_sha256 must be a SHA-256 hash in lower-case hex")
        if self.fingerprint is not None and not is_sha256_hex(self.fingerprint):
            raise CopyError("fingerprint must be a SHA-256 hash in lower-case hex, or null")
        utc_key(self.delivered_utc)
        if not isinstance(self.deterministic, bool):
            raise CopyError("deterministic must be true or false")
        if self.commit_block is not None and (isinstance(self.commit_block, bool) or not isinstance(self.commit_block, int) or self.commit_block < 0):
            raise CopyError("commit_block is a block number, zero or more, or null")

    def order_key(self) -> tuple:
        on_chain = self.commit_block is not None
        return (0 if on_chain else 1, self.commit_block if on_chain else 0, utc_key(self.delivered_utc), self.record_id)

    def to_dict(self) -> dict:
        return {name: getattr(self, name) for name in self.FIELDS}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "PublicDeliveryItem":
        if not isinstance(raw, Mapping) or set(raw) != set(cls.FIELDS):
            raise CopyError("a published delivery item holds exactly: " + ", ".join(sorted(cls.FIELDS)) + " (never its text)")
        return cls(**{name: raw[name] for name in cls.FIELDS})


def verify_fingerprints(public_items: Sequence[PublicDeliveryItem], private_items: Sequence[DeliveryItem]) -> None:
    """The Clerk's texts against the published evidence: the same deliveries, and every
    published fingerprint is the fingerprint of the private text (fix pass 3, CG3-2)."""
    by_id = {item.record_id: item for item in private_items}
    if len(by_id) != len(private_items) or set(by_id) != {item.record_id for item in public_items}:
        raise CopyError("the private texts are not those of the published deliveries")
    for pub in public_items:
        if by_id[pub.record_id].public() != pub:
            raise CopyError(f"the published delivery {pub.record_id} does not match the Clerk's text (fingerprint or fields differ)")


@dataclass(frozen=True)
class CopyFinding:
    record_id: str
    original_record_id: str
    reason: str
    offence: bool  # another hotkey: an offence report; same hotkey: counted once only
    similarity_bp: int = 10_000
    shared_shingle_hashes: tuple = ()  # CG4-3: near copies only, sorted shingle hashes

    def to_dict(self) -> dict:
        out = {"record_id": self.record_id, "original_record_id": self.original_record_id,
               "reason": self.reason, "offence": self.offence, "similarity_bp": self.similarity_bp}
        if self.reason == REASON_NEAR_TEXT:
            out["shared_shingle_hashes"] = sorted(self.shared_shingle_hashes)
        return out


@dataclass(frozen=True)
class Incident:
    kind: str
    hotkey: str
    cluster: str
    record_id: str
    original_record_id: str
    same_cluster: bool


@dataclass
class CopyReport:
    credited: list = field(default_factory=list)  # record ids that keep their credit
    zeroed: dict = field(default_factory=dict)  # record id -> CopyFinding
    incidents: list = field(default_factory=list)

    def credit_factor(self, record_id: str) -> int:
        """1 when the record keeps its credit, 0 when it is a copy."""
        return 0 if record_id in self.zeroed else 1

    def near_audit_root(self) -> Optional[str]:
        return near_audit_root(self.zeroed.values())

    def to_dict(self) -> dict:
        out = {
            "credited": sorted(self.credited),
            "zeroed": [self.zeroed[key].to_dict() for key in sorted(self.zeroed)],
            "incidents": [
                {"kind": i.kind, "hotkey": i.hotkey, "cluster": i.cluster, "record_id": i.record_id,
                 "original_record_id": i.original_record_id, "same_cluster": i.same_cluster}
                for i in self.incidents
            ],
        }
        root = self.near_audit_root()
        if root is not None:
            out["near_audit_root"] = root  # CG4-3: only when there is a near finding
        return out


def check_deterministic(items: Iterable[Any], job_deterministic: Mapping[str, bool]) -> None:
    """Fix pass 3 (CG3-3): the deterministic flag is the JOB's (its program-checked spec),
    never the delivery's own claim. An item for an unknown job, or with another flag, is refused."""
    for item in items:
        if item.job_id not in job_deterministic:
            raise CopyError(f"the delivery {item.record_id} names a job that is not settled: {item.job_id}")
        if item.deterministic is not job_deterministic[item.job_id]:
            raise CopyError(f"the delivery {item.record_id} says deterministic={item.deterministic} but its job's spec says {job_deterministic[item.job_id]}")


def find_copies(
    items: Sequence[DeliveryItem],
    near_bp: int = DEFAULT_NEAR_BP,
    deterministic_cap: int = DETERMINISTIC_CAP,
    *,
    job_deterministic: Optional[Mapping[str, bool]] = None,
    task_texts: Optional[Mapping[str, str]] = None,
) -> CopyReport:
    """Count every piece of work once, across hotkeys and clusters.

    job_deterministic: job id -> the job spec's deterministic flag (CG3-3; the pipeline
    always passes it). task_texts: job id -> the task/rubric text, whose shingles are not
    evidence (CG3-4)."""
    if job_deterministic is not None:
        check_deterministic(items, job_deterministic)
    task_sh = {job: _all_shingles(text) for job, text in (task_texts or {}).items() if isinstance(text, str)}
    if not 5000 <= near_bp <= 10_000:
        raise CopyError("near_bp must be between 5000 and 10000")
    if isinstance(deterministic_cap, bool) or not isinstance(deterministic_cap, int) or deterministic_cap < 1:
        raise CopyError("deterministic_cap is a whole number, 1 or more")
    ids = [item.record_id for item in items]
    if len(set(ids)) != len(ids):
        raise CopyError("a record id appears twice")
    ordered = sorted(items, key=lambda item: item.order_key())
    report = CopyReport()
    key = shingle_key(items)  # fix pass 6 (F6-B-1): published shingle hashes are keyed
    root: dict[str, DeliveryItem] = {}  # record id -> the first original it leads back to
    seen: list[tuple[DeliveryItem, frozenset]] = []  # every earlier text delivery, zeroed ones too
    seen_sh: dict[str, frozenset] = {}  # record id -> its shingles (for the shared-shingle hashes)
    by_hash: dict[str, DeliveryItem] = {}
    by_print: dict[str, DeliveryItem] = {}
    det_paid: dict[str, int] = {}
    det_cluster: dict[tuple[str, str], DeliveryItem] = {}
    for item in ordered:
        if item.deterministic:
            key = (item.cluster, item.delivery_sha256)
            if key in det_cluster:
                report.zeroed[item.record_id] = CopyFinding(item.record_id, det_cluster[key].record_id, REASON_DETERMINISTIC_CLUSTER, False)
            elif det_paid.get(item.delivery_sha256, 0) >= deterministic_cap:
                first = next(i for i in ordered if i.deterministic and i.delivery_sha256 == item.delivery_sha256)
                report.zeroed[item.record_id] = CopyFinding(item.record_id, first.record_id, REASON_DETERMINISTIC_CAP, False)
            else:
                det_cluster[key] = item
                det_paid[item.delivery_sha256] = det_paid.get(item.delivery_sha256, 0) + 1
                report.credited.append(item.record_id)
            continue
        fp = fingerprint(item.text) if item.text is not None else None
        exclude = task_sh.get(item.job_id, frozenset())
        sh = shingles(item.text, exclude) if item.text is not None else frozenset()
        sh_list = shingle_list(item.text, exclude) if sh else []
        matched: Optional[DeliveryItem] = None
        reason, score = "", 10_000
        shared: tuple = ()
        if item.delivery_sha256 in by_hash:
            matched, reason = by_hash[item.delivery_sha256], REASON_SAME_BYTES
        elif fp is not None and fp in by_print:
            matched, reason = by_print[fp], REASON_SAME_TEXT
        elif sh:
            best, best_score = None, 0
            for candidate, candidate_sh in seen:
                value = near_score_ordered(sh, sh_list, candidate_sh)
                if value > best_score:
                    best, best_score = candidate, value
            if best is not None and best_score >= near_bp:
                matched, reason, score = best, REASON_NEAR_TEXT, best_score
                shared = tuple(sorted(shingle_hash(s, key) for s in sh & seen_sh[best.record_id]))
        if matched is None:
            report.credited.append(item.record_id)
            root[item.record_id] = item
            by_hash.setdefault(item.delivery_sha256, item)
            if fp is not None:
                by_print.setdefault(fp, item)
            if sh:
                seen.append((item, sh))
                seen_sh[item.record_id] = sh
            continue
        original = root[matched.record_id]
        root[item.record_id] = original
        by_hash.setdefault(item.delivery_sha256, item)
        if fp is not None:
            by_print.setdefault(fp, item)
        if sh:
            seen.append((item, sh))  # a later copy of this copy still leads back to the original
            seen_sh[item.record_id] = sh
        offence = original.hotkey != item.hotkey
        report.zeroed[item.record_id] = CopyFinding(item.record_id, original.record_id, reason, offence, score, shared)
        if offence:
            report.incidents.append(
                Incident(INCIDENT_COPIED, item.hotkey, item.cluster, item.record_id, original.record_id,
                         original.cluster == item.cluster)
            )
    return report


def report_from_public(public_items: Sequence[PublicDeliveryItem], published: Mapping[str, Any],
                       near_bp: int = DEFAULT_NEAR_BP, deterministic_cap: int = DETERMINISTIC_CAP) -> CopyReport:
    """Rebuild check of a published copy report from the PUBLIC deliveries only (fix pass 3,
    CG3-2). Re-derived, not trusted: every later delivery with the same hash or the same
    fingerprint as an earlier non-deterministic one must be zeroed; the deterministic rules
    are replayed in full; every finding names an EARLIER delivery, a reason the public form
    can show (or a near copy at or above near_bp, which needs the Clerk's texts:
    verify_fingerprints + find_copies), and offence exactly when the hotkeys differ. The
    incidents follow from the findings.

    Fix pass 4: a deterministic finding must name the exact original the rules give
    (CG4-4); a near finding must carry its sorted shared-shingle hashes, and the report's
    near_audit_root must be the root recomputed from them (CG4-3). The root is what the
    Clerk signs (pipeline.py checks the signature); this function proves the published
    near findings are exactly the ones under that root."""
    base = {"credited", "zeroed", "incidents"}
    if not isinstance(published, Mapping) or not base <= set(published) <= base | {"near_audit_root"}:
        raise CopyError("the published copy report holds exactly: credited, zeroed, incidents (and near_audit_root with a near copy)")
    by_id = {item.record_id: item for item in public_items}
    if len(by_id) != len(public_items):
        raise CopyError("a record id appears twice")
    try:
        findings = {}
        for raw in published["zeroed"]:
            shared: tuple = ()
            if raw["reason"] == REASON_NEAR_TEXT:
                hashes = raw["shared_shingle_hashes"]
                if not isinstance(hashes, list) or not hashes or not all(is_sha256_hex(h) for h in hashes) \
                        or hashes != sorted(set(hashes)):
                    raise CopyError(f"the near-copy finding on {raw['record_id']} must carry its shared shingle hashes, sorted and unique")
                shared = tuple(hashes)
            elif "shared_shingle_hashes" in raw:
                raise CopyError(f"only a near-copy finding carries shared shingle hashes ({raw['record_id']})")
            finding = CopyFinding(raw["record_id"], raw["original_record_id"], raw["reason"], raw["offence"], raw["similarity_bp"], shared)
            findings[finding.record_id] = finding
        credited = list(published["credited"])
    except (KeyError, TypeError):
        raise CopyError("the published copy report is malformed") from None
    if sorted(credited) != credited or set(credited) & set(findings) or set(credited) | set(findings) != set(by_id) \
            or len(credited) + len(findings) != len(by_id):
        raise CopyError("the published copy report does not cover every delivery exactly once")
    ordered = sorted(public_items, key=lambda item: item.order_key())
    rank = {item.record_id: n for n, item in enumerate(ordered)}
    # deterministic answers: replay the rules exactly (they use hashes only)
    det_paid: dict[str, int] = {}
    det_cluster: dict[tuple, str] = {}  # (cluster, answer) -> the record paid for it
    det_first: dict[str, str] = {}  # answer -> its first deterministic delivery
    by_hash: dict[str, str] = {}
    by_print: dict[str, str] = {}
    root: dict[str, str] = {}  # CG5-1: record id -> the first original it leads back to
    for item in ordered:
        finding = findings.get(item.record_id)
        if item.deterministic:
            key = (item.cluster, item.delivery_sha256)
            det_first.setdefault(item.delivery_sha256, item.record_id)
            expect_original = None
            if key in det_cluster:
                expect, expect_original = REASON_DETERMINISTIC_CLUSTER, det_cluster[key]
            elif det_paid.get(item.delivery_sha256, 0) >= deterministic_cap:
                expect, expect_original = REASON_DETERMINISTIC_CAP, det_first[item.delivery_sha256]
            else:
                expect = None
                det_cluster[key] = item.record_id
                det_paid[item.delivery_sha256] = det_paid.get(item.delivery_sha256, 0) + 1
            if (finding.reason if finding else None) != expect or (finding is not None and finding.offence):
                raise CopyError(f"the published report is wrong about the fixed answer {item.record_id}")
            # CG4-4: the original of a deterministic finding is the one the rules give, exactly
            if finding is not None and (finding.original_record_id != expect_original or finding.similarity_bp != 10_000):
                raise CopyError(f"the finding on the fixed answer {item.record_id} must name {expect_original} as its original")
            continue
        hash_hit = by_hash.get(item.delivery_sha256)
        print_hit = by_print.get(item.fingerprint) if item.fingerprint else None
        earlier = hash_hit or print_hit
        if earlier is not None and finding is None:
            raise CopyError(f"{item.record_id} has the same hash or fingerprint as {earlier} and is not zeroed")
        by_hash.setdefault(item.delivery_sha256, item.record_id)
        if item.fingerprint:
            by_print.setdefault(item.fingerprint, item.record_id)
        if finding is None:
            root[item.record_id] = item.record_id
            continue
        original = by_id.get(finding.original_record_id)
        if original is None or original.deterministic or rank[original.record_id] >= rank[item.record_id]:
            raise CopyError(f"the finding on {item.record_id} must name an earlier delivery as its original")
        if finding.reason == REASON_SAME_BYTES or finding.reason == REASON_SAME_TEXT:
            if earlier is None or finding.similarity_bp != 10_000:
                raise CopyError(f"the finding on {item.record_id} is not shown by any hash or fingerprint")
            # Fix pass 5 (CG5-1): the reason and the original are the ones find_copies gives -
            # the hash match first, then the fingerprint match - and the original is the first
            # original that match leads back to. SAME_TEXT needs a fingerprint hit.
            if hash_hit is not None:
                expect_reason, matched = REASON_SAME_BYTES, hash_hit
            else:
                expect_reason, matched = REASON_SAME_TEXT, print_hit
            if finding.reason != expect_reason:
                raise CopyError(f"the finding on {item.record_id} must give the reason {expect_reason!r}")
            if finding.original_record_id != root[matched]:
                raise CopyError(f"the finding on {item.record_id} must name {root[matched]} as its original (the true earlier match)")
        elif finding.reason == REASON_NEAR_TEXT:
            if earlier is not None:
                raise CopyError(f"the finding on {item.record_id} has a hash or fingerprint match and must be reported as such, not as a near copy")
            # Fix pass 6 (F6-B-5, GLM6-2): find_copies names the first original the match
            # leads back to, which is always a credited delivery - never a copy.
            if root.get(finding.original_record_id) != finding.original_record_id:
                raise CopyError(f"the near-copy finding on {item.record_id} must name a first original (a credited delivery), "
                                f"not the copy {finding.original_record_id}")
            if isinstance(finding.similarity_bp, bool) or not isinstance(finding.similarity_bp, int) or not near_bp <= finding.similarity_bp <= 10_000:
                raise CopyError(f"the near-copy finding on {item.record_id} is below the threshold")
        else:
            raise CopyError(f"unknown reason on {item.record_id}")
        if finding.offence is not (original.hotkey != item.hotkey):
            raise CopyError(f"the finding on {item.record_id} has the wrong offence flag")
        root[item.record_id] = finding.original_record_id
    report = CopyReport(credited=list(credited), zeroed=findings)
    for item in ordered:
        finding = findings.get(item.record_id)
        if finding is not None and finding.offence:
            original = by_id[finding.original_record_id]
            report.incidents.append(Incident(INCIDENT_COPIED, item.hotkey, item.cluster, item.record_id, original.record_id,
                                             original.cluster == item.cluster))
    # CG4-3: the near findings are exactly those under the published audit root
    if report.near_audit_root() != published.get("near_audit_root"):
        raise CopyError("the near-copy audit root does not match the published near-copy findings")
    if report.to_dict() != dict(published):
        raise CopyError("the published copy report does not follow from its findings")
    return report


def near_findings(report: CopyReport) -> list:
    """The near-copy findings of a report (the ones only the Clerk's texts or her signed root can show)."""
    return [f for f in report.zeroed.values() if f.reason == REASON_NEAR_TEXT]


def zeroed_job_ids(report: CopyReport, items: Iterable[DeliveryItem]) -> set:
    """The jobs whose supplier credit must be zero (for the epoch pipeline)."""
    return {item.job_id for item in items if item.record_id in report.zeroed}
