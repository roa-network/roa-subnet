"""Frozen core policy guards (core build round 1, module R1-D).

Each guard answers allow or refuse and fails closed: a missing or non-boolean input is a refusal, never a pass.

- Route S (hosted M3b: other subnets' gamma with the users' own keys) opens only when the upstream chain check passes
  OR a test-network test has shown route S safe, AND the test-network proof, the legal-round clearing of the
  supplier's terms, a proven spending cap, the spend key on the user's own signer only, the exact GO for that route
  and the publish gate all hold. The supplier's optional written confirmation is tracked only: it never blocks or
  stops an otherwise cleared, capped route.
- The subnet's own gamma rail (M8) always needs the upstream chain check (a route-S safety test never stands in for
  it), the test-network proof, the acceptance test, a live read of the gamma flag on our own node and the exact
  enable GO. The legal round runs in parallel and does not block ONLY for the Republic's own fees and services and
  judged Rail G jobs; every other slice needs its legal clearing, and personal data always needs its own approval.
- Studio stays closed: no picture, video, sound or music output before Studio opens.
- The internal usage count starts only after the privacy notice is published; it stores no identifier, no key older
  than one UTC day, reads or writes nothing on a device without opt-in, and never shows daily-user figures in public
  or in the app. A pending separate personal-data approval does not block the identifier-free count.
- Platform spend: a slice's monthly USD ceiling is never above that month's realised 18% validator take; no spend
  past the ceiling; no carry-forward; never funded from the Treasury or the Buffer. A free tier runs only on a read,
  unchanged terms record; once it charges it is a paid service (price, exact GO, room in the take).
- Owner actions: one 48-hour clock from the public record's publication per call, and a single-use GO no older than
  seven days that names the exact call hash.

This is engineering, not legal advice.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, fields
from fractions import Fraction
from typing import Any, Iterable, Mapping, Optional

from .errors import RoaError

TAKE_RATE_BP = 1800
OWNER_CLOCK_SECONDS = 48 * 3600
GO_MAX_AGE_SECONDS = 7 * 86_400
COUNTER_KEY_MAX_AGE_SECONDS = 86_400
STUDIO_MEDIA = frozenset({"picture", "video", "sound", "music"})
#: fix round 1b (review M3): other names for the same media, matched after case and space folding
STUDIO_MEDIA_ALIASES = frozenset({"image", "images", "photo", "photos", "pictures", "videos", "audio", "voice", "speech",
                                  "song", "songs", "sounds", "animation", "film"})
#: fix round 1b: output kinds known to be no media; any other kind, while Studio is closed, is refused (fail closed)
NON_MEDIA_KINDS = frozenset({"text", "json", "code", "markdown", "html", "csv", "table", "number"})
_SHA256_HEX = re.compile(r"\A0x[0-9a-f]{64}\Z")
_CALL_HASH = re.compile(r"\A0x[0-9a-fA-F]{64}\Z")
SN57_LEGAL_CARVE_OUT = frozenset({"own_fees_services", "judged_rail_g"})
FORBIDDEN_FUNDING = frozenset({"treasury", "buffer"})


class PolicyRefused(RoaError):
    """A policy input is not usable (e.g. not a real boolean)."""


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason: str = ""


def _ok(reason: str = "allowed") -> Decision:
    return Decision(True, reason)


def _no(reason: str) -> Decision:
    return Decision(False, reason)


def _is_bool(value: Any) -> bool:
    return value is True or value is False


def _finite_number(value: Any) -> bool:
    """Fix round 1b (review H4): a real, finite number; bool, NaN and infinity are refused (fail closed)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):  # pragma: no cover
        return False


# -- route S / M3b -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteSGate:
    upstream_chain_check_ok: bool
    route_s_615_safety_ok: bool
    sp9_ok: bool
    supplier_terms_cleared: bool
    spending_cap_proven: bool
    user_own_signer_only: bool
    per_route_exact_go: bool
    publish_gate_ok: bool


def route_s_allowed(gate: RouteSGate, supplier_written_confirmation: Any = None) -> Decision:
    """supplier_written_confirmation is metadata only: it is never read to refuse."""
    if not isinstance(gate, RouteSGate):
        raise PolicyRefused("no route S gate record")
    for f in fields(gate):
        if not _is_bool(getattr(gate, f.name)):
            raise PolicyRefused(f"route S: {f.name} is not a yes/no value")
    if not (gate.upstream_chain_check_ok or gate.route_s_615_safety_ok):
        return _no("route S: the upstream chain check fails and no test-network test shows route S safe")
    standing = ("sp9_ok", "supplier_terms_cleared", "spending_cap_proven", "user_own_signer_only",
                "per_route_exact_go", "publish_gate_ok")
    missing = [name for name in standing if getattr(gate, name) is not True]
    if missing:
        return _no("route S: standing gates not met: " + ", ".join(missing))
    return _ok("route S: every gate holds")


# -- SN57 own gamma (M8) -----------------------------------------------------------------------------


def legal_round_non_blocking(rail: str, slice_kind: str) -> bool:
    """The legal round runs in parallel without blocking ONLY on the subnet's own gamma rail for the Republic's own
    fees/services and judged Rail G jobs."""
    return rail == "sn57_own_gamma" and isinstance(slice_kind, str) and slice_kind in SN57_LEGAL_CARVE_OUT


def sn57_gamma_allowed(*, proof_615: Any, acceptance_test: Any, upstream_chain_check_ok: Any, live_flag_read: Any,
                       exact_enable_go: Any, slice_kind: str, legal_round_cleared: Any, personal_data: Any,
                       personal_data_approved: Any, route_s_615_safety_ok: Any = None) -> Decision:
    """route_s_615_safety_ok is accepted and ignored on purpose: it never stands in for the upstream chain check."""
    if upstream_chain_check_ok is not True:
        return _no("own gamma: the upstream chain check is required (a route-S test does not replace it)")
    for name, value in (("test-network proof", proof_615), ("acceptance test", acceptance_test),
                        ("live gamma-flag read on our own node", live_flag_read), ("exact enable GO", exact_enable_go)):
        if value is not True:
            return _no(f"own gamma: {name} missing")
    if not legal_round_non_blocking("sn57_own_gamma", slice_kind) and legal_round_cleared is not True:
        return _no("own gamma: this slice needs its legal clearing (the parallel legal round covers only the "
                   "Republic's own fees/services and judged Rail G jobs)")
    if not _is_bool(personal_data):
        return _no("own gamma: whether personal data is processed is not a yes/no value (refused)")
    if personal_data is not False and personal_data_approved is not True:
        return _no("own gamma: personal data needs its own written approval")
    return _ok("own gamma: allowed")


# -- Studio ------------------------------------------------------------------------------------------


def _media_kind(kind: str) -> Optional[str]:
    folded = "".join(kind.split()).lower().replace("-", "").replace("_", "")
    if folded in STUDIO_MEDIA or folded in STUDIO_MEDIA_ALIASES:
        return folded
    lowered = "".join(kind.split()).lower()
    for prefix in ("image/", "video/", "audio/"):  # a media MIME type
        if lowered.startswith(prefix):
            return lowered
    return None


def studio_output_allowed(output_kinds: Iterable[str], studio_open: Any) -> Decision:
    """Fix round 1b (review M3): kinds are matched after case and space folding; while Studio is closed a
    bare string, a missing or unreadable list, or a kind not known to be text-like is refused."""
    if studio_open is True:
        return _ok("Studio is open")
    if output_kinds is None or isinstance(output_kinds, (str, bytes, bytearray, memoryview, Mapping)):
        return _no("Studio is closed: the output kinds are not a readable list (refused)")
    try:
        kinds = list(output_kinds)
    except TypeError:
        return _no("Studio is closed: the output kinds are not a readable list (refused)")
    media: set = set()
    for kind in kinds:
        if not isinstance(kind, str) or not kind.strip():
            return _no("Studio is closed: an output kind is not readable (refused)")
        found = _media_kind(kind)
        if found is not None:
            media.add(found)
        elif "".join(kind.split()).lower() not in NON_MEDIA_KINDS:
            return _no(f"Studio is closed: the output kind {kind.strip()!r} is not known to be text (refused)")
    if not media:
        return _ok("no media output")
    return _no("Studio is closed: no " + ", ".join(sorted(media)) + " output")


# -- internal usage count ------------------------------------------------------------------------------


def usage_counter_allowed(*, privacy_notice_published: Any, stores_identifier: Any, key_age_seconds: Any,
                          device_read_write: Any, device_opt_in: Any, public_daily_users_output: Any,
                          real_personal_data: Any, personal_data_approved: Any = False,
                          own_servers_only: Any = True) -> Decision:
    """personal_data_approved is not read for the identifier-free count: a pending approval never blocks it, and real
    personal data is refused here whatever it says (that processing is not this counter's)."""
    if privacy_notice_published is not True:
        return _no("usage count: the privacy notice is not published yet")
    if stores_identifier is not False:
        return _no("usage count: no identifier is stored")
    if own_servers_only is not True:
        return _no("usage count: counted on our own servers only")
    if not _finite_number(key_age_seconds) or not 0 <= key_age_seconds <= COUNTER_KEY_MAX_AGE_SECONDS:
        return _no("usage count: no key older than one UTC day")
    if device_read_write is not False and device_opt_in is not True:
        return _no("usage count: nothing is read or written on a device without opt-in")
    if public_daily_users_output is not False:
        return _no("usage count: daily-user figures are never shown in public or in the app")
    if real_personal_data is not False:
        return _no("usage count: real personal data is refused")
    return _ok("usage count: identifier-free count allowed")


# -- 18% take, spend, funding ---------------------------------------------------------------------------


def _num(value: Any) -> Optional[Fraction]:
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction, str)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        out = Fraction(str(value))
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return out if out >= 0 else None


def realised_take_usd(validator_income_usd: Any) -> Fraction:
    """18% of the month's realised validator income: GROSS income in, the TAKE out. Its result is what
    slice_spend_allowed takes as realised_take_usd; never apply it twice. Fix round 1b (review L2): a negative,
    non-finite or unreadable income is refused."""
    income = _num(validator_income_usd)
    if income is None:
        raise PolicyRefused("the validator income is not a readable, non-negative amount")
    return income * TAKE_RATE_BP / 10_000


def slice_spend_allowed(*, ceiling_usd: Any, realised_take_usd: Any, spend_usd: Any, carry_forward_usd: Any = 0,
                        source: str = "take", committed_usd: Any = 0) -> Decision:
    """realised_take_usd is the month's realised 18% TAKE (already the take: see realised_take_usd()), not gross
    income. Fix round 1b: committed_usd is what the month's envelope has already committed; the spend stops
    at BOTH the slice ceiling and the month's realised take: committed + spend <= min(ceiling, take)."""
    ceiling, take, spend, carry = _num(ceiling_usd), _num(realised_take_usd), _num(spend_usd), _num(carry_forward_usd)
    committed = _num(committed_usd)
    if None in (ceiling, take, spend, carry, committed):
        return _no("spend: an amount is not readable")
    if not isinstance(source, str) or source in FORBIDDEN_FUNDING or source != "take":
        return _no("spend: never funded from the Treasury or the Buffer, only from the take")
    if carry != 0:
        return _no("spend: no carry-forward")
    if ceiling > take:
        return _no("spend: the slice ceiling is above the month's realised 18% take")
    if spend > ceiling:
        return _no("spend: past the slice ceiling")
    if committed + spend > min(ceiling, take):
        return _no("spend: with what is already committed this month it passes the ceiling or the realised take")
    return _ok("spend: within ceiling and take")


def free_tier_allowed(*, terms_record_sha256: Any, terms_now_sha256: Any, charging: Any, price_usd: Any = None,
                      exact_go: Any = False, take_room_usd: Any = 0) -> Decision:
    if not isinstance(terms_record_sha256, str) or not _SHA256_HEX.fullmatch(terms_record_sha256):
        return _no("free tier: no terms record (a 0x sha256 hash): off")
    if terms_now_sha256 != terms_record_sha256:
        return _no("free tier: the terms changed: off until they are read again")
    if not _is_bool(charging):
        return _no("free tier: whether it charges is not a yes/no value (refused)")
    if charging is False:
        return _ok("free tier: terms read and unchanged")
    price, room = _num(price_usd), _num(take_room_usd)
    if price is None or price <= 0 or exact_go is not True or room is None or room < price:
        return _no("free tier: it charges, so it is a paid service: price, exact GO and room in the take are required")
    return _ok("paid service: price, GO and take room present")


# -- owner action clock --------------------------------------------------------------------------------


class OwnerActionClock:
    """One 48-hour clock per call (from the public record's publication) and single-use GOs."""

    def __init__(self) -> None:
        self._clocks: dict[str, float] = {}
        self._used: set = set()

    def start(self, call_hash: str, *, published_at: float) -> bool:
        """Fix round 1b (review L2) + round 1h (M1/L1): the call hash is a 0x 32-byte hash (strict fullmatch,
        normalized to lowercase) and the publication time is finite."""
        if not isinstance(call_hash, str) or not _CALL_HASH.fullmatch(call_hash):
            raise PolicyRefused("owner action: the call hash is not a 0x 32-byte hash")
        if not _finite_number(published_at):
            raise PolicyRefused("owner action: the publication time is not a finite time")
        norm = call_hash.lower()
        if norm in self._clocks:
            return False
        self._clocks[norm] = float(published_at)
        return True

    def started_at(self, call_hash: str) -> Optional[float]:
        if not isinstance(call_hash, str) or not _CALL_HASH.fullmatch(call_hash):
            return None
        return self._clocks.get(call_hash.lower())

    def allow(self, *, record_published_at: Any, now: Any, go_issued_at: Any, go_id: Any, go_call_hash: Any,
              call_hash: Any) -> Decision:
        # fix round 1b (review H4): NaN and infinity are refused (fail closed): a NaN compares False everywhere
        if not all(_finite_number(v) for v in (record_published_at, now, go_issued_at)):
            return _no("owner action: no published record, time or GO time (or one that is not a finite time)")
        if record_published_at > now:
            return _no("owner action: the public record is not published yet")
        # fix round 1h (M1/L1): validate call_hash and go_call_hash with _CALL_HASH and normalize to lowercase
        if (not isinstance(call_hash, str) or not _CALL_HASH.fullmatch(call_hash)
                or not isinstance(go_call_hash, str) or not _CALL_HASH.fullmatch(go_call_hash)):
            return _no("owner action: the call hash or GO call hash is not a 0x 32-byte hash")
        norm_call = call_hash.lower()
        if go_call_hash.lower() != norm_call:
            return _no("owner action: the GO does not name this exact call")
        started = self._clocks.get(norm_call)
        if started is not None and started != float(record_published_at):
            return _no("owner action: one clock per call; another publication time is refused")
        if now - record_published_at < OWNER_CLOCK_SECONDS:
            return _no("owner action: the 48-hour public-record wait has not passed")
        if go_issued_at < record_published_at + OWNER_CLOCK_SECONDS:
            return _no("owner action: the GO was given before the public record's full 48-hour wait had passed")
        if go_issued_at > now or now - go_issued_at > GO_MAX_AGE_SECONDS:
            return _no("owner action: the GO is not valid now (older than seven days or in the future)")
        if not isinstance(go_id, str) or not go_id or go_id != go_id.strip() or go_id in self._used:
            return _no("owner action: the GO id is missing, blank or was already used")
        self._clocks.setdefault(norm_call, float(record_published_at))
        self._used.add(go_id)
        return _ok("owner action: allowed once")
