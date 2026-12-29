"""Gate RV: the enforcers' check of gate records (core build round 1, module R1-C; fix round 1b).

A pure verifier: it holds NO private key. Signatures are checked with an injected verify(public_key, message_hash,
signature) against two pinned gate public keys (A and B, each with an optional spare). What it enforces, from the
frozen core design (part 2, 2.5; part 4, MF-58 and the Gate RV items (i) to (xi)):

- Open, widen and renew need BOTH gate keys: one signature from slot A (its key or its spare) and one from slot B.
  One key alone, the same key twice, a key with its own spare, a retired or not-yet-confirmed pin, or any operator,
  server or agent key does not count. A build that pins fewer than two distinct keys opens nothing. Pinning an
  operator key is refused outright.
- Widening is MEASURED, not labelled: every field of a new record is compared with the scope in effect. Adding a
  route, act, key class or receiver, raising or dropping a limit, moving an expiry later, changing the finding hash
  or the ruling id, a re-issue or renewal of the same scope, or anything that cannot be compared is a widening.
- A widening also needs the record read back from the public record on OUR OWN node (hash, route id, version,
  expiry); a repo copy is never read in its place.
- One-key records (revoke and narrow), by either gate key alone, also under a pin not yet confirmed: they take no
  version of their own (they carry their base) and are never refused because a higher version was seen; they are
  checked against their own base only (a narrowing must be a strict removal) and applied as a removal only (the
  scope in effect becomes the intersection). They need no public record, no version store and no head. A revocation
  shown again or on an empty scope is accepted and changes nothing. Two one-key records on one base give their
  intersection in either order.
- A one-key record is cleared ONLY BY NAME: a later two-key record of the route (version above its base) names its
  hash (or its record id) in cleared_one_key_ids; once named it is spent. Records no two-key record names go on
  applying to every later two-key record. A two-key revoke stops at once; the records it names are cleared only
  after that revoke is read back from the public record.
- Two-key versions only rise; the floor is the higher of the version store and the highest record this enforcer
  holds. If the highest two-key record has expired, was revoked, or rests on a pin that is now retired or not
  confirmed, the scope in effect is EMPTY: there is no fallback to an older record.
- Every value-raising act needs a proven head no older than 60 seconds (a proposal to be confirmed on the test
  network) AND a readable version store not behind this enforcer's own state. Every time and number is checked to be
  finite (NaN and infinity are refused: fail closed). Exit acts (leave, export, destroy, unlink, cap to zero, delete
  account) are never blocked by any state.
- Durable file-backed stores (fix round 1j/1k/1l/1m; R1I-H1..L2, R1J-H1..L3, R1K-H1/M1/L1..L3, R1L-H1/L1/L3,
  CD-P-2295..2302):
  - `enforcer_set` and `enforcer_id` are MANDATORY whenever a file-backed VersionStore or FenceStore is used, and
    cross-store marker bindings are keyed strictly by `enforcer_id` (never by filesystem path).
  - Independent monotonic own-node public-record floor (fix round 1k/1l/1m; R1J-H1/M1, R1K-H1/M1/L1..L3,
    R1L-H1/L1/L3, CD-P-2300): every enforcer with `enforcer_set` maintains a monotonic floor across local durable
    state (`highest`, `recovery_floors`, and durable `public_floors`), fresh committed head versions, and own-node
    public-record reads (strictly read-only; no new external write path).
    - Strict provenance, completeness & cross-view consistency (`R1K-H1`, `R1K-L2`, `R1L-H1`, `R1L-L1`): `source`
      never defaults to `"own_node"`; `None` from `highest_version()` is an error (never `0`); explicit
      `complete is True` is required on EVERY source type (bulk `highest_versions()`/`published_versions()`,
      per-route `highest_version()`/`latest_version()` mapping or bare int, and `.published` test index); raw
      `.published` index is REFUSED by default in production config (`allow_raw_published_index=False`) and
      permitted only for explicit test doubles (`allow_raw_published_index=True` AND `complete is True`). Every
      read cross-checks `read(route, ver)` (when `ver > 0`), `read(route, ver + 1) is None`, AND every other
      highest-version view the source exposes (per-route vs bulk vs enabled index), retaining the maximum
      monotonically and failing closed on any disagreement (including across version gaps). Honest trust boundary:
      in this pure verifier layer, `source == "own_node"` and `complete == True` are verified against the injected
      reader's contract plus cross-view and readback checks; cryptographic node/head/finality provenance (including
      a uniformly lying reader across a version gap) belongs to the real own-node adapter milestone (production
      blocker before any real-value route).
    - Absence is never evidence of version 0 (`INV-M6`, `R1L-H1`): absence of a route in an initial public
      bulk snapshot (even `complete=True`), a `.published` index, `head["route_versions"]`, or an empty
      `VersionStore` is NEVER proof of version `0`. Any route whose first observed public version is `> 0` after
      init while local has nothing (and not explicitly pre-observed at version `0`) is treated as the total-loss
      case (`recovery_floor = pub_ver`, refusing `<= floor` and requiring a fresh active two-key record `> floor`).
    - Monotonic public high-water mark (`R1K-M1`): observed public versions are persisted monotonically in
      `VersionStore.public_floors` and in memory; any public-floor rollback or stale same-height answer fails closed
      for value acts across reads and restarts.
    - Startup / runtime durable floor-write failures (`R1K-L3`): never swallowed; surfaced via `floor_error`,
      failing closed for value acts/opens/reconcile while keeping all 6 exit acts and offline one-key stops open.
      Invalid `head["route_versions"]` entries/types during startup are logged (`R1L-L3`) and left uncached.
    - Operator rule for first use, restarts & degraded paths (`R1K-L1`, `INV-M6`, `R1M-M1`, `R1M-L1`/`R1M-L2`,
      `T-H1`, `T-M1`, `T-M5`, `L10`):
      (a) Brand-new route `r` (`v1`): pre-observe `r` explicitly at version `0` before publishing `v1` via
      `known_routes=(r,)` or `observe_route(r)` against BOTH explicit `head.route_versions[r] == 0` AND an
      affirmative own-node public zero (`highest_version(r) == 0` with `route_id == r`, `source == "own_node"`,
      `complete=True`, OR an explicit `0` entry in `highest_versions()` / raw test index, plus
      `read(r, 1) is None`). Absence in any source is NEVER evidence of version `0`. `observe_route(r)` refuses
      (`applied=False`) in legacy mode (`enforcer_set is None`).
      (b) Publish-before-start / late joiner (`v2`): if `v1` is already published or committed to the head when
      an enforcer starts with an empty store, both bulk and per-route-only public adapters pin their post-init
      head and public floors once per process on the first non-zero observation (absence never pins a floor),
      refusing `<= floor` and `< head_ver` while letting a behind enforcer catch up cleanly on `v2 == head_ver`
      even after a sibling enforcer advances the shared head first (stops on head still pull in at `reconcile()`).
      (c) Restart ratchet (`CD-P-2300`): because per-process snapshot sets live in memory, an enforcer with an
      empty `VersionStore` (`highest(r) == 0`) that restarts after a sibling advanced head/public to `vN` pins
      its floor at `vN` and refuses `vN` once (requiring fresh two-key `v(N+1)`); once `highest(r) > 0` is
      persisted, ordinary restarts do not re-pin a recovery floor.
      (d) Head-0 / head-absence ratchet (`INV-M6`): neither `head.route_versions[r] == 0` nor absence of `r` in
      `head.route_versions` pins the head floor unless explicitly zero-verified; if `r` first appears on public at
      `v1` while absent from head and head later first reports `v2`, the first non-zero head read pins at `2`.
      (e) Degraded-path ratchet (`R1M-L1`/`R1M-L2`): after a disagreeing pre-observation or a durable floor-write
      outage flushed by `reconcile()`, an un-snapshotted route with `local_highest == 0` retains seen floors
      monotonically without marking the route public-snapshotted, so it may floor the first post-recovery record
      (strictly fail-closed; exits and offline stops stay open) and recover on one extra fresh two-key record.
      (f) Committed-head watermark & authenticated route retirement (`T-H1`, `r1p H1`, `r1q M-1` Option A):
      every verified head read monotonically persists `head_floors[r]` for EVERY valid `(r, hv)` in
      `route_versions` (with or without `route_id`, including reads ending in refusal) in one batched atomic
      `VersionStore.record_head_floors(updates)` write (malformed entries are logged and skipped without
      dropping valid ones). `_head_binding_problem` checks ALL active watermarked routes globally, refusing any
      head snapshot where any unretired watermarked route moved backward or was omitted across reads and
      restarts; during a head outage or stale head, `submit()` retains the watermark and refuses `< watermark`.
      A route's active head watermark may be retired ONLY via a published two-key route-retirement record
      (`kind="retire"`, `signer_slot=None`, empty `scope.acts`, signed by both active confirmed gate keys A and
      B, published and read back by our own node before it counts, submitted via `retire_route()` or `submit()`).
      Until such a record is applied, a dropped/missing route still refuses globally across all routes. Retirement
      removes ONLY that route's active head watermark, never lowers any other route's watermark, survives a
      restart via monotonic `retired_floors[r]` + raised `versions[r]`, keeps that route's value acts refused
      (exits stay open), and can NEVER be used to re-admit a lower version of the same route id.
    - Durable spent clearing proofs (`T-M2`, `r1p M3`): every persisted `spent` proof is bound to a published
      clearing record via own-node `_readback_ok(proof_rec)` on `FenceStore` reload and before a spent hash
      satisfies a committed head stop; if readback is missing or unavailable, affected routes fail closed for
      value acts while active stops stay preserved, healthy sibling routes can still recover via
      `recover_version_store()` and reopen via `reconcile(None)` (which skips and reports erring routes), and
      exits plus offline one-key stops stay open. Honest trust boundary (`L8`): production wiring must provide an
      append-only, finality-bound own-node public record so historical receipts cannot vanish.
    - Crash-durable atomic replace, persistent durability barriers & bounded lock (`T-M3`, `r1p M1/M2`,
      `r1q Decision 2 / L-2 / L-3`): `_atomic_write_json` fsyncs the parent directory after `os.replace`; any
      write failure marks the store durability-uncertain AND persists a same-directory `.uncertain` marker across
      restarts so a retry (even after a crash) runs a real file + parent-dir fsync barrier before succeeding or
      clearing `_floor_write_error`. `_flush_pending_floors()` verifies durability barriers for BOTH
      `VersionStore` and `FenceStore`. Store RMW operations acquire `fcntl.LOCK_EX | fcntl.LOCK_NB` with a bounded
      per-lock retry budget (~2 s; L8 production daemon wiring isolates storage I/O — not a global wall-time ceiling
      across sequential locks or stalled kernel syscalls), then raise `GateRefused("store lock busy")`;
      an offline one-key stop stays applied in memory, keeps the route frozen and the stop in `uncommitted_stops`,
      appends the signed stop to an independent-lock fsynced same-directory side journal (never blocked by
      ordinary main-store operations, except briefly within the ~2 s per-lock retry budget while `save_route()`,
      `save_retired_proof()`, or `compact_stop_journal()` commits under strict main -> journal lock order;
      replayed on startup/reload and compacted once saved in the main `FenceStore`), and returns
      `Outcome(applied=True, ..., persisted=False)`.
      **CO-M1 class rule:** ANY stop that is active in memory but not confirmed in the main `FenceStore` — on any
      route, live or after a restart — refuses value acts store-wide. Every producer records it through the one
      helper `_note_unsaved_stop()` (the only writer of `_unsaved_stop_routes` / unsaved `uncommitted_stops`),
      and `_memory_denial()` reads the one predicate `_has_any_unsaved_stop()` (route flag OR an uncommitted digest
      that is neither spent nor in the main-store witness `persisted_stops`). The hold ends only when the stop is
      persisted to the main store (see `docs/GATE-RV-DESIGN.md` §5 items 1 and 8).
      **Caller operator rule (Decision 2; full operator contract, fork/copy restrictions, local-POSIX requirement,
      verified-evidence rules, and retirement guarantees are recorded in `docs/GATE-RV-DESIGN.md`):** callers MUST
      keep any stop whose `submit()` returns `persisted=False` and **re-send the stop until `persisted=True`**
      (distinct from two-key revoke clearing: a two-key revoke that cannot take the normal path at once — verifier
      busy, stop lock busy, or version write failed — is kept as a plain stop and clears nothing, ever; an exact
      re-send persists if unsaved and answers `already in force: nothing changes (two-key revoke kept as a stop;
      it clears nothing)`; to clear or retire, issue a fresh higher two-key record naming the listed stops AND
      this revoke's hash). Legacy stored self-proofs can NEVER pass after S1: on restart they return to the active
      stop list (`fence`, fail-closed) until a fresh two-key record explicitly names them; spent proofs require
      explicit naming by a two-key `open`, `widen`, `renew`, or `revoke` record (never `retire` or `narrow`). A
      superseded two-key revoke (in `state.history` below a higher different top, or cleared by name into
      `state.spent`) answers truthfully (`superseded by two-key record version N: not in force; ...`) across all
      entry points and is never re-applied. `mark_restored()` is lock-free (never touches `_op_lock`, never raises
      for contention); `_effective_scope()` and `authorize()` run a final non-I/O re-check before returning an
      open scope or allow decision (no `prechecked=True` shortcut). Head and public-record adapters MUST carry
      their own bounded timeouts and head adapters MUST tolerate concurrent `commit_one_key()` + `read()`. A
      main-store save fault on a stop latches `_fence_error` globally and heals conditionally at the next clean
      reload only if `_stop_seq` is unchanged and `_pending_stops` is empty. Exit acts never take any store lock.
    - Single-snapshot vs multi-phase head reads & malformed-input recovery (`r1p-L1`, `r1q L-1`): `authorize()`,
      `effective_scope()`, and `observe_route()` make each decision from one verified head snapshot. `reconcile()`
      and `recover_version_store()` are explicitly multi-phase workflows: Phase 1 reads a verified pre-mutation
      head snapshot (advancing watermarks for all routes; `recover_version_store()` skips and logs unrelated
      malformed `route_versions` entries without accepting them while refusing malformed target/intact/watermarked
      routes), Phase 2 performs targeted stop-reflection checks via `_head_has_fence_hash()` (which never
      establishes a verified watermark or replaces final bindings), and Phase 3 reads a verified post-mutation
      head snapshot before clearing reconcile (returning early on post-rebind `submit()` refusal while keeping
      reconcile required so callers can retry `submit()` + `reconcile()` once the head is clean).
  - Shared-head catch-up vs rolled-back stores (`R1J-L1`, `R1K-M1`): `submit()` and `_two_key_revoke()` refuse
    versions strictly `< head_ver` and accept `== head_ver` when `record.version > max(local_highest, own, rec_floor)`,
    own-node readback matches, and `pub_ver == record.version` (enabling lagging enforcers on a shared head while
    keeping total-loss recovery and rolled-back stale replays refused; stops on head still pull in at `reconcile()`).
  - Locally admitted one-key stops commit immediately to the committed head via `commit_one_key` when reachable,
    and `_head_has_fence_hash()` is ALWAYS verified whenever a commit hook is invoked (including in-memory mode,
    fix round 1k R1J-L3, so a no-op hook never marks stops committed); while any local stop is uncommitted at the
    head (or absent from head `fence_hashes`), the stop stays durable and the route stays frozen for value-raising
    acts (all 6 exit acts stay open).
  - R1I-L1 (pending clear after key rotation): persisted `pending_clear` entries are verified on reload via
    `admitted_two_key_slot_of` (so key rotation never wedges the fence store or sibling routes), while
    `complete_clear()` enforces active `slot_of` (still fail closed, no auto-clear under retired keys). Safe exit
    path: issue a fresh active two-key record naming the stop's canonical hash in `cleared_one_key_ids` (own-node
    readback); once all hashes named by a pre-rotation `pending_clear` entry are in `spent`, that obsolete entry is
    pruned on disk.
  - R1I-L2 / R1J-L2 / R1K-L1 (version-store loss recovery with intact fence): if the file-backed VersionStore is lost
    while the local FenceStore is intact, creating a replacement via `VersionStore.init(path)` fails closed on
    `version_marker` mismatch while preserving all intact stops and keeping exits open. Documented recovery path:
    call `GateVerifier.recover_version_store(record)` with a fresh active two-key record strictly above the
    committed head and pre-recovery floor (matching `pub_ver == record.version`, own-node readback, proven fresh
    head, intact verified fence; works for both bulk and per-route-only adapters even after a public init outage).
    Refuses unless `FenceStore.version_marker` currently mismatches `VersionStore.marker` (never acts as a second
    open path on healthy/bound stores), records `recovery_floors` only for routes whose `highest` is behind the
    head/public floor, logs before rebinding, atomically rebinds `version_marker` without dropping any stop,
    submits the record, and requires `reconcile()` before value acts resume.
- No hosted mainnet work key, no hosted spend key and no route K open in any state.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import secrets
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Union

from .errors import RoaError

_LOG = logging.getLogger(__name__)

EXIT_ACTS = frozenset({"leave", "export", "destroy", "unlink", "cap_to_zero", "delete_account"})
FORBIDDEN_KEY_CLASSES = frozenset({"hosted_mainnet_work_key", "hosted_spend_key"})
FORBIDDEN_ROUTES = frozenset({"K"})
HEAD_MAX_AGE_SECONDS = 60.0  # proposal, to be confirmed on the test network
STORE_LOCK_TIMEOUT_SECONDS = 2.0  # M2: bounded non-blocking flock retry (~2 s) so offline stops never stall
_VERIFIER_OP_LOCK_TIMEOUT_SECONDS = STORE_LOCK_TIMEOUT_SECONDS  # r1ae: bounded per-verifier op-lock acquire
_STOP_LOCK_TIMEOUT_SECONDS = STORE_LOCK_TIMEOUT_SECONDS  # r1af: bounded per-verifier short stop-lock acquire
ONE_KEY_KINDS = frozenset({"revoke", "narrow"})
KINDS = frozenset({"open", "widen", "renew", "narrow", "revoke", "retire"})
_STORE_FORMAT = 2
_STORE_MARKER = re.compile(r"\A[0-9a-f]{64}\Z")


class GateRefused(RoaError):
    """A gate set-up or record was refused."""


class _VersionStoreReadFault(GateRefused):
    """r1aq: read fault from VersionStore (distinct from public-record or malformed-head refusals
    so exact K-7 pending retries never report applied=False after raise_to() succeeded)."""


class _PolicyAuthorityRevoked(GateRefused):
    """r1at (M1): internal signal that policy authority was invalidated before the file-commit
    syscall (`os.replace` / `unlink` / in-memory commit)."""


_ACTIVE_COMMIT_GUARD_TLS = threading.local()


class _ScopedCommitGuard:
    """r1at (M1) / r1ay: class-based context manager attaching a commit-time revocation guard
    for `target_path` on the current thread while preserving 1-arg `_write_raw(payload)` and
    2-arg `_atomic_write_json(path, payload)` signatures, without mutating propagating frozen
    exceptions."""

    def __init__(self, target_path: Optional[Path], guard: Optional[Callable[[], Any]]) -> None:
        self._target_path = target_path
        self._guard = guard
        self._prev: Any = None
        self._entered: bool = False

    def __enter__(self) -> None:
        self._prev = getattr(_ACTIVE_COMMIT_GUARD_TLS, "entry", None)
        _ACTIVE_COMMIT_GUARD_TLS.entry = (self._target_path, self._guard)
        self._entered = True

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> bool:
        if self._entered:
            self._entered = False
            _ACTIVE_COMMIT_GUARD_TLS.entry = self._prev
        return False


def _scoped_commit_guard(
    target_path: Optional[Path], guard: Optional[Callable[[], Any]]
) -> _ScopedCommitGuard:
    """r1at (M1) / r1ay: attach a commit-time revocation guard for `target_path` on the current
    thread without mutating propagating frozen exceptions."""
    return _ScopedCommitGuard(target_path, guard)


class _AlwaysRevokedCommitGuard:
    """r1au (U1) / r1ay: unconditional commit-guard refusal for already-invalidated policy
    authority (class-based, no `@contextmanager`)."""

    def __enter__(self) -> None:
        raise _PolicyAuthorityRevoked("policy authority invalidated before commit")

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> bool:
        return False


def _always_revoked_commit_guard() -> _AlwaysRevokedCommitGuard:
    """r1au (U1) / r1ay: unconditional commit-guard refusal for already-invalidated policy authority."""
    return _AlwaysRevokedCommitGuard()


def _detach_exc_cycle(err: BaseException, target: BaseException) -> bool:
    """r1aw / r1ax: best-effort break of any __context__/__cause__ link from `err` back to
    `target` before chaining `err` onto `target.__cause__`. Never raises; returns True only if
    the reachable chain has no remaining link to `target`, or False if any link could not be
    inspected or cleared (for example on a frozen-dataclass or custom immutable exception)."""
    detached = True
    try:
        seen: set[int] = set()
        stack: list[BaseException] = [err]
        while stack:
            cur = stack.pop()
            if id(cur) in seen:
                continue
            seen.add(id(cur))
            try:
                ctx = cur.__context__
            except BaseException:
                detached = False
                ctx = None
            if ctx is target:
                try:
                    cur.__context__ = None
                except BaseException:
                    detached = False
            elif ctx is not None:
                stack.append(ctx)
            try:
                cause = cur.__cause__
            except BaseException:
                detached = False
                cause = None
            if cause is target:
                try:
                    cur.__cause__ = None
                except BaseException:
                    detached = False
            elif cause is not None:
                stack.append(cause)
    except BaseException:
        return False
    return detached


def _attach_cleanup_exit_error(
    primary: BaseException,
    exit_exc: BaseException,
    *,
    label: str = "cleanup __exit__",
    attr: Optional[str] = None,
) -> None:
    """r1aw / r1ax / r1ay: best-effort attachment of a cleanup `__exit__` exception to `primary`
    without ever raising, replacing the original failure, mutating a frozen exception, or creating
    an exception `__cause__`/`__context__` cycle."""
    try:
        if exit_exc is primary:
            return
        detached = _detach_exc_cycle(exit_exc, primary)
        chained = False
        if detached:
            try:
                cur_cause = primary.__cause__
            except BaseException:
                cur_cause = primary
            if cur_cause is None:
                try:
                    primary.__cause__ = exit_exc
                    chained = True
                except BaseException:
                    chained = False
        if not chained:
            try:
                add_note = getattr(primary, "add_note", None)
                if callable(add_note):
                    add_note(f"{label} failed ({type(exit_exc).__name__})")
            except BaseException:
                pass
        if attr is not None:
            try:
                setattr(primary, attr, exit_exc)
            except BaseException:
                pass
    except BaseException:
        pass


def _attach_commit_guard_exit_error(primary: BaseException, exit_exc: BaseException) -> None:
    """r1aw / r1ax / r1ay: best-effort attachment of a commit-guard `__exit__` cleanup exception to
    `primary` without ever raising, replacing the original failure, or mutating a frozen exception."""
    _attach_cleanup_exit_error(
        primary,
        exit_exc,
        label="commit guard __exit__",
        attr="_commit_guard_exit_error",
    )


class _OneShotCloser:
    """r1bd (M4): tracks a single owned file descriptor from ownership transfer through the
    one-shot kernel `os.close(fd)` call. `attempted` is set True immediately before invoking
    `os.close(fd)`.
    - If a BaseException interrupts AFTER ownership was marked closed/discarded (`_ClosingFD._closed`,
      `_owner_fd = None`, `_LIVE_TRANSIENT_LOCK_FDS.discard`, or after an interrupted `LOCK_UN`) and
      BEFORE `os.close(fd)` was attempted (`attempted is False`), the fd integer cannot yet have
      been reused by another thread, so an unwind `finally` handler still safely closes it once.
    - Once `attempted` is True (immediately before calling `os.close(fd)`), `os.close(fd)` is NEVER
      retried on any OSError, Exception, or KeyboardInterrupt/SystemExit, protecting unrelated
      descriptors that may reuse the integer."""

    __slots__ = ("_fd", "_attempted")

    def __init__(self, fd: Optional[int]) -> None:
        self._fd: Optional[int] = fd
        self._attempted: bool = fd is None

    @property
    def attempted(self) -> bool:
        return self._attempted

    def close_raw(self) -> None:
        if self._attempted:
            return
        fd = self._fd
        if fd is None or os is None:
            self._attempted = True
            return
        close_fn = os.close
        self._attempted = True
        close_fn(fd)


def _dispose_unattempted_closer(
    closer: _OneShotCloser,
    *,
    primary: Optional[BaseException] = None,
    label: str = "fd close",
    cleanup_errors: Optional[list[tuple[str, BaseException]]] = None,
    ignore_oserror_without_primary: bool = True,
) -> None:
    """r1bd (M4): unwind backstop — executes the single `os.close(fd)` ONLY when `closer.attempted`
    is still False (kernel close was never entered yet, so `fd` cannot be a reused number)."""
    if os is None or closer.attempted:
        return
    try:
        closer.close_raw()
    except OSError as close_exc:
        if cleanup_errors is not None:
            cleanup_errors.append((label, close_exc))
        if primary is not None:
            _attach_cleanup_exit_error(primary, close_exc, label=label)
            return
        if ignore_oserror_without_primary:
            return
        raise
    except BaseException as close_exc:
        if primary is None:
            raise
        if isinstance(close_exc, (KeyboardInterrupt, SystemExit)) and isinstance(primary, Exception):
            raise
        if cleanup_errors is not None:
            cleanup_errors.append((label, close_exc))
        _attach_cleanup_exit_error(primary, close_exc, label=label)


def _close_fd_best_effort_closer(
    closer: _OneShotCloser,
    *,
    primary: Optional[BaseException] = None,
    label: str = "fd close",
    cleanup_errors: Optional[list[tuple[str, BaseException]]] = None,
) -> None:
    """r1az / r1ba (M1) / r1bc / r1bd (M4): close `closer` AT MOST ONCE on an error/unwind path
    without ever retrying `os.close(fd)` after attempt and without ever replacing `primary`
    (ordinary, frozen, or BaseException) with a non-interrupt close error. If `primary` is already
    a non-Exception BaseException (e.g. KeyboardInterrupt/SystemExit), a secondary interrupt during
    close is attached best-effort so `primary` is preserved; otherwise KeyboardInterrupt/SystemExit
    propagates."""
    if os is None or closer.attempted:
        return
    try:
        closer.close_raw()
    except (KeyboardInterrupt, SystemExit) as close_exc:
        if primary is not None and not isinstance(primary, Exception):
            if cleanup_errors is not None:
                cleanup_errors.append((label, close_exc))
            _attach_cleanup_exit_error(primary, close_exc, label=label)
            return
        raise
    except BaseException as close_exc:
        if cleanup_errors is not None:
            cleanup_errors.append((label, close_exc))
        if primary is not None:
            _attach_cleanup_exit_error(primary, close_exc, label=label)


def _close_fd_best_effort(
    fd: int,
    *,
    primary: Optional[BaseException] = None,
    label: str = "fd close",
    cleanup_errors: Optional[list[tuple[str, BaseException]]] = None,
) -> None:
    _close_fd_best_effort_closer(
        _OneShotCloser(fd),
        primary=primary,
        label=label,
        cleanup_errors=cleanup_errors,
    )


def _close_fd_once_closer(
    closer: _OneShotCloser,
    *,
    primary: Optional[BaseException] = None,
    label: str = "fd close",
    ignore_oserror_without_primary: bool = False,
) -> None:
    """r1bc / r1bd (M4): one-shot descriptor close via `_OneShotCloser`. Invokes `os.close(fd)` AT
    MOST ONCE — never retries after OSError, Exception, or KeyboardInterrupt/SystemExit once
    attempted. Never replaces `primary` with an OSError or ordinary/frozen Exception, preserves a
    non-Exception BaseException `primary` across a secondary close interrupt (attaching
    best-effort), and propagates a close KeyboardInterrupt/SystemExit when `primary` is None or
    an ordinary Exception."""
    if os is None or closer.attempted:
        return
    try:
        closer.close_raw()
    except OSError as close_exc:
        if primary is not None:
            _attach_cleanup_exit_error(primary, close_exc, label=label)
            return
        if ignore_oserror_without_primary:
            return
        raise
    except BaseException as close_exc:
        if primary is None:
            raise
        if isinstance(close_exc, (KeyboardInterrupt, SystemExit)) and isinstance(primary, Exception):
            raise
        _attach_cleanup_exit_error(primary, close_exc, label=label)


def _close_fd_once(
    fd: int,
    *,
    primary: Optional[BaseException] = None,
    label: str = "fd close",
    ignore_oserror_without_primary: bool = False,
) -> None:
    _close_fd_once_closer(
        _OneShotCloser(fd),
        primary=primary,
        label=label,
        ignore_oserror_without_primary=ignore_oserror_without_primary,
    )


def _attach_collected_cleanup_errors(
    primary: BaseException,
    cleanup_errors: Sequence[tuple[str, BaseException]],
) -> None:
    """r1ba (M1): best-effort attach any collected descriptor/handle cleanup errors onto a
    translated refusal (e.g. `GateRefused`) without replacing primary or clobbering `__cause__`."""
    for label, c_exc in cleanup_errors:
        _attach_cleanup_exit_error(primary, c_exc, label=label)


class _ClosingFD:
    """r1az / r1ba (M1) / r1bc / r1bd (M4): class-based one-shot descriptor closer. Clears
    `self._fd` and marks `self._closed = True` BEFORE the single `os.close(fd)` attempt so the
    same descriptor number is never closed twice even if `os.close(fd)` raises or is interrupted.
    Tracks the underlying `_OneShotCloser`: if a pre-kernel interrupt hits AFTER mark-closed and
    BEFORE `os.close(fd)` is attempted (`closer.attempted is False`), the unwind `finally` still
    closes `fd` once safely (cannot be a reused number); once attempted, never retries. On normal
    exit closes `fd` once and lets any close error propagate (fail-closed). On exception/
    BaseException exit closes `fd` once best-effort and attaches any non-interrupt close error (or
    secondary interrupt when primary is already a BaseException) without replacing or mutating
    ordinary, frozen, or BaseException primaries."""

    def __init__(
        self,
        fd: int,
        *,
        label: str = "fd close",
        cleanup_errors: Optional[list[tuple[str, BaseException]]] = None,
    ) -> None:
        self._fd: Optional[int] = fd
        self._closed: bool = False
        self._closer: _OneShotCloser = _OneShotCloser(fd)
        self._label = label
        self._cleanup_errors = cleanup_errors

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> int:
        assert self._fd is not None and not self._closed
        return self._fd

    def _finish_close(self, *, primary: Optional[BaseException]) -> None:
        closer = self._closer
        if self._closed and closer.attempted:
            return
        if closer.attempted:
            self._fd = None
            self._closed = True
            return
        pre_exc: Optional[BaseException] = None
        try:
            self._fd = None
            self._closed = True
            if primary is None:
                closer.close_raw()
                return
            _close_fd_best_effort_closer(
                closer,
                primary=primary,
                label=self._label,
                cleanup_errors=self._cleanup_errors,
            )
        except BaseException as exc:
            pre_exc = exc
            raise
        finally:
            if not closer.attempted:
                eff_primary = pre_exc if pre_exc is not None else primary
                _dispose_unattempted_closer(
                    closer,
                    primary=eff_primary,
                    label=self._label,
                    cleanup_errors=self._cleanup_errors,
                    ignore_oserror_without_primary=False,
                )

    def close(self, *, primary: Optional[BaseException] = None) -> None:
        """One-shot close: marks this guard closed BEFORE invoking `os.close(fd)` once, while still
        closing once on unwind if interrupted before `os.close(fd)` is actually attempted."""
        self._finish_close(primary=primary)

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        self._finish_close(primary=None if (exc_type is None and exc is None) else exc)
        return False


class _ClosingHandle:
    """r1az / r1ba (M1): class-based stream closer. On normal exit closes `handle` (fail-closed);
    on exception/BaseException exit closes `handle` best-effort and attaches any non-interrupt close
    error to the primary failure without replacing or mutating it."""

    def __init__(
        self,
        handle: Any,
        *,
        label: str = "handle close",
        cleanup_errors: Optional[list[tuple[str, BaseException]]] = None,
    ) -> None:
        self._handle = handle
        self._label = label
        self._cleanup_errors = cleanup_errors

    def __enter__(self) -> Any:
        return self._handle

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        handle = self._handle
        self._handle = None
        if handle is None:
            return False
        if exc_type is None and exc is None:
            handle.close()
            return False
        try:
            handle.close()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as close_exc:
            if self._cleanup_errors is not None:
                self._cleanup_errors.append((self._label, close_exc))
            if exc is not None:
                _attach_cleanup_exit_error(exc, close_exc, label=self._label)
        return False


class _TmpPathCleanup:
    """r1az (M1): class-based temp-file unlink guard. Unlinks `self.path` on exit if not cleared
    after `os.replace`, attaching any non-interrupt unlink error best-effort to an active primary
    exception without replacing or mutating it."""

    def __init__(self) -> None:
        self.path: Optional[Path] = None

    def __enter__(self) -> "_TmpPathCleanup":
        return self

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        p = self.path
        self.path = None
        if p is None:
            return False
        try:
            p.unlink(missing_ok=True)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as unlink_exc:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, unlink_exc, label="tmp file unlink cleanup")
                return False
            raise
        return False


def _commit_guard_exit_error(exc: BaseException) -> Optional[BaseException]:
    """r1aw / r1ax: best-effort lookup of any commit-guard `__exit__` cleanup exception attached
    to `exc`, or None. Never raises."""
    try:
        attached = getattr(exc, "_commit_guard_exit_error", None)
        return attached if isinstance(attached, BaseException) else None
    except BaseException:
        return None


class _CheckedCommitGuard:
    """r1au (U1) / r1av (M-B) / r1aw / r1ax: class-based context manager for
    `_checked_commit_guard()` (avoiding `contextlib._GeneratorContextManager`'s
    `exc.__traceback__ = tb` mutation, which fails on frozen primary exceptions)."""

    def __init__(
        self,
        commit_guard: Callable[[], Any],
        authority_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._commit_guard = commit_guard
        self._authority_check = authority_check
        self._cm: Any = None

    def __enter__(self) -> None:
        cm = self._commit_guard()
        if not (hasattr(cm, "__enter__") and hasattr(cm, "__exit__")):
            raise GateRefused("commit_guard must return a context manager")
        try:
            cm.__enter__()
        except _PolicyAuthorityRevoked:
            raise
        except GateRefused as exc:
            raise _PolicyAuthorityRevoked(str(exc)) from None
        self._cm = cm
        try:
            if self._authority_check is not None and not self._authority_check():
                raise _PolicyAuthorityRevoked("policy authority invalidated before commit")
        except BaseException as exc:
            self._cm = None
            try:
                cm.__exit__(type(exc), exc, exc.__traceback__)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exit_exc:
                _attach_commit_guard_exit_error(exc, exit_exc)
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        cm = self._cm
        self._cm = None
        if exc_type is not None or exc is not None:
            try:
                cm.__exit__(exc_type, exc, tb)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exit_exc:
                if exc is not None:
                    _attach_commit_guard_exit_error(exc, exit_exc)
            return False
        try:
            cm.__exit__(None, None, None)
        except (KeyboardInterrupt, SystemExit):
            raise
        except _PolicyAuthorityRevoked as exit_exc:
            err = GateRefused(f"commit guard exit failed after commit ({exit_exc})")
            _attach_commit_guard_exit_error(err, exit_exc)
            raise err from exit_exc
        except Exception as exit_exc:
            err = GateRefused(
                f"commit guard exit failed after commit ({type(exit_exc).__name__})"
            )
            _attach_commit_guard_exit_error(err, exit_exc)
            raise err from exit_exc
        return False


def _checked_commit_guard(
    commit_guard: Callable[[], Any],
    authority_check: Optional[Callable[[], bool]] = None,
) -> _CheckedCommitGuard:
    """r1au (U1) / r1av (M-B) / r1aw / r1ax: hold the caller's mutual-exclusion `commit_guard`
    context manager across the commit syscall and re-check `authority_check()` while that guard
    is held so revocation cannot interleave between check and commit. Converts a `GateRefused`
    raised on `__enter__` into `_PolicyAuthorityRevoked` so direct FenceStore callers using the
    public exception abort cleanly. Always propagates any pre-yield or body failure as the
    primary error after releasing `commit_guard`, ignoring any truthy return value and attaching
    any non-interrupt exception raised by `cm.__exit__` on a strictly best-effort basis (never
    raising from attachment, never replacing the original failure even when primary or exit
    errors are frozen, never demoting `KeyboardInterrupt`/`SystemExit`, and normalizing
    post-commit `Exception` exit errors to plain `GateRefused`)."""
    return _CheckedCommitGuard(commit_guard, authority_check)


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason: str = ""


@dataclass(frozen=True)
class Scope:
    routes: frozenset
    acts: frozenset
    key_classes: frozenset
    receivers: frozenset
    limits: tuple  # ((name, int), ...)
    expiry: float

    def limit_map(self) -> dict:
        return dict(self.limits)


EMPTY_ACTS = frozenset()


def _finite(value: Any) -> bool:
    """A real, finite number (bool, NaN and infinity are not)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):  # pragma: no cover - an int too large for a float
        return False


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def scope_problems(scope: Any) -> list[str]:
    """What makes a scope unreadable ([] = readable)."""
    if not isinstance(scope, Scope):
        return ["no scope"]
    problems: list[str] = []
    for name in ("routes", "acts", "key_classes", "receivers"):
        value = getattr(scope, name)
        if not isinstance(value, frozenset) or not all(isinstance(item, str) and item for item in value):
            problems.append(f"the scope's {name} is not a set of names")
    if not isinstance(scope.limits, tuple):
        problems.append("the scope's limits are not readable")
    else:
        names = []
        for item in scope.limits:
            if not (isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) and item[0]
                    and _whole(item[1]) and item[1] >= 0):
                problems.append("a limit of the scope is not a name and a whole number")
                break
            names.append(item[0])
        if len(set(names)) != len(names):
            problems.append("a limit is named twice")
    if not _finite(scope.expiry):
        problems.append("the scope's expiry is not a finite time")
    return problems


def intersect(a: Scope, b: Scope) -> Scope:
    la, lb = a.limit_map(), b.limit_map()
    names = set(la) & set(lb)
    limits = tuple(sorted((name, min(la[name], lb[name])) for name in names))
    return Scope(a.routes & b.routes, a.acts & b.acts, a.key_classes & b.key_classes, a.receivers & b.receivers,
                 limits, min(a.expiry, b.expiry))


@dataclass(frozen=True)
class Record:
    record_id: str
    route_id: str
    version: int
    kind: str
    scope: Scope
    issued_at: float
    expiry: float
    finding_hash: str
    ruling_id: str
    cleared_one_key_ids: tuple = ()
    signatures: tuple = ()  # ((public_key, signature), ...)
    #: CD-P-2296: a one-key record's signed bytes carry the version and the hash of its base. Fix round 1c: both are
    #: REQUIRED for a narrow (no fallback to the enforcer's current top, so every enforcer judges the same signed
    #: narrow against the same base); a revoke may name its base (a revocation needs no further check).
    base_version: Optional[int] = None
    base_hash: Optional[str] = None
    #: CD-P-2296 (fix round 1c): the label, A or B, of the key that signs a one-key record, inside the signed bytes.
    #: Required for a narrow and for a revoke signed by one key; None on a two-key record.
    signer_slot: Optional[str] = None

    def with_signatures(self, signatures: tuple) -> "Record":
        return replace(self, signatures=tuple(signatures))


def _plain(value: Any) -> Any:
    if isinstance(value, (frozenset, set)):
        return sorted(_plain(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, Scope):
        return {"routes": _plain(value.routes), "acts": _plain(value.acts), "key_classes": _plain(value.key_classes),
                "receivers": _plain(value.receivers), "limits": _plain(value.limits), "expiry": value.expiry}
    return value


def record_hash(record: Record) -> str:
    """The sha256 of everything a record says except its signatures (canonical JSON), as 0x-hex."""
    body = {"record_id": record.record_id, "route_id": record.route_id, "version": record.version,
            "kind": record.kind, "scope": _plain(record.scope), "issued_at": record.issued_at,
            "expiry": record.expiry, "finding_hash": record.finding_hash, "ruling_id": record.ruling_id,
            "cleared_one_key_ids": list(record.cleared_one_key_ids)}
    if record.base_version is not None or record.base_hash is not None:
        body["base_version"] = record.base_version
        body["base_hash"] = record.base_hash
    if record.signer_slot is not None:
        body["signer_slot"] = record.signer_slot
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))  # non-finite times are refused by record_problems
    return "0x" + hashlib.sha256(text.encode()).hexdigest()


_RECORD_HASH = re.compile(r"\A0x[0-9a-f]{64}\Z")


def _is_valid_spent_proof_record(route_id: str, digest: str, proof_rec: Record) -> bool:
    """True when `proof_rec` proves `digest` is spent on `route_id`: a two-key clearing record
    (`open`, `widen`, `renew`, or `revoke`; never `narrow` or `retire`) explicitly naming
    `digest` in `cleared_one_key_ids`. Self-proofs are never accepted (S1 also closes L4)."""
    return (
        proof_rec.route_id == route_id
        and proof_rec.kind in ("open", "widen", "renew", "revoke")
        and digest in proof_rec.cleared_one_key_ids
    )


def _is_legacy_self_spent_two_key_revoke(route_id: str, digest: str, proof_rec: Record) -> bool:
    """AMENDMENT-2 item 2 / r1an+r1ao MF: True ONLY for a candidate legacy stored self-spent true
    two-key revoke (pre-S1 rounds: `kind == 'revoke'`, `signer_slot`, `base_version`, and
    `base_hash` all `None`, at least two distinct signing keys with non-empty signature values,
    and `record_hash(proof_rec) == digest`). Under S1 such entries NEVER pass as spent; on
    FenceStore reload they return to the active `fence` stop list (fail-closed) carrying the
    original stored `proof_rec` in `legacy_demoted_proof` until `_verify_fence_contents()`
    verifies both historical A and B slots on that original proof independently (a partly invalid
    legacy A+B proof trips the corruption latch even when an overlapping valid fence copy exists)."""
    if (
        proof_rec.route_id != route_id
        or proof_rec.kind != "revoke"
        or proof_rec.signer_slot is not None
        or proof_rec.base_version is not None
        or proof_rec.base_hash is not None
        or len(proof_rec.signatures) < 2
    ):
        return False
    signers = {
        sig[0]
        for sig in proof_rec.signatures
        if (
            isinstance(sig, (tuple, list))
            and len(sig) == 2
            and isinstance(sig[0], str)
            and sig[0]
            and sig[1] not in (None, "")
        )
    }
    return len(signers) >= 2 and record_hash(proof_rec) == digest


def record_problems(record: Any) -> list[str]:
    """What makes a record unreadable ([] = readable). NaN or infinite times are refused (fail closed)."""
    if not isinstance(record, Record):
        return ["not a gate record"]
    problems: list[str] = []
    if not isinstance(record.kind, str) or record.kind not in KINDS:
        problems.append("not a gate record kind")
    if not isinstance(record.record_id, str) or not record.record_id:
        problems.append("the record has no id")
    if not isinstance(record.route_id, str) or not record.route_id:
        problems.append("the record names no route")
    if not _whole(record.version) or record.version < 1:
        problems.append("the record's version is not a whole number of 1 or more")
    for name in ("issued_at", "expiry"):
        if not _finite(getattr(record, name)):
            problems.append(f"the record's {name} is not a finite time")
    if not isinstance(record.finding_hash, str) or not isinstance(record.ruling_id, str):
        problems.append("the record's finding hash or ruling id is not text")
    if not isinstance(record.cleared_one_key_ids, tuple) or not all(
            isinstance(item, str) and bool(_RECORD_HASH.fullmatch(item))
            for item in record.cleared_one_key_ids):
        problems.append("the record's list of cleared one-key records must name canonical record hashes "
                        "(0x and 64 lowercase hex digits)")
    if record.base_version is not None and (not _whole(record.base_version) or record.base_version < 1):
        problems.append("the record's base version is not a whole number")
    if record.base_hash is not None and (not isinstance(record.base_hash, str) or not record.base_hash):
        problems.append("the record's base hash is not text")
    one_key = record.kind == "narrow" or record.signer_slot is not None
    if one_key and (record.base_version is None or record.base_hash is None):
        problems.append("a one-key record carries the version and the hash of its base in its signed bytes "
                        "(CD-P-2296)")
    if (record.base_version is None) != (record.base_hash is None):
        problems.append("a base is named by its version AND its hash, never one alone")
    if record.base_hash is not None and not (isinstance(record.base_hash, str) and _RECORD_HASH.fullmatch(record.base_hash)):
        problems.append("the record's base hash is not a record hash (0x and 64 lowercase hex digits)")
    if record.signer_slot is not None and record.signer_slot not in ("A", "B"):
        problems.append("the signer slot is not A or B")
    if record.kind == "narrow" and record.signer_slot is None:
        problems.append("a narrow carries the label of the key that signs it (CD-P-2296)")
    if record.kind == "retire":
        if record.signer_slot is not None:
            problems.append("a retire record is always a two-key record (signer_slot must be None)")
        if record.base_version is not None or record.base_hash is not None:
            problems.append("a retire record must not carry a one-key base")
        if isinstance(record.scope, Scope) and record.scope.acts:
            problems.append("a retire record must carry empty acts")
    problems += scope_problems(record.scope)
    if not problems:
        try:
            record_hash(record)
        except (TypeError, ValueError):
            problems.append("the record cannot be hashed")
    return problems


@dataclass(frozen=True)
class Pins:
    key_a: Optional[str]
    key_b: Optional[str]
    spare_a: Optional[str] = None
    spare_b: Optional[str] = None
    retired: frozenset = frozenset()
    unconfirmed: frozenset = frozenset()
    #: Fix round 1i (R1H-L3, CD-P-2302): historical slot pins for retired keys so previously admitted
    #: one-key stops and historical two-key clearing proofs keep strict A/B signer_slot verification.
    retired_a: frozenset = frozenset()
    retired_b: frozenset = frozenset()

    def _all_retired(self) -> frozenset:
        return self.retired | self.retired_a | self.retired_b

    def _slot(self, key: Any) -> Optional[str]:
        if not isinstance(key, str) or not key:
            return None
        in_a = key in (self.key_a, self.spare_a)
        in_b = key in (self.key_b, self.spare_b)
        if in_a and in_b:
            return None
        if in_a:
            return "A"
        if in_b:
            return "B"
        return None

    def slot_of(self, key: str) -> Optional[str]:
        """The slot of a key that may sign a record that opens or widens: pinned, not retired, confirmed."""
        if key in self._all_retired() or key in self.unconfirmed:
            return None
        return self._slot(key)

    def one_key_slot_of(self, key: str) -> Optional[str]:
        """Fix round 1b (CD-N-52): the slot of a key that may sign a NEW one-key revoke or narrow: pinned and not
        retired (a retired key issues nothing new, CD-P-2302); a pin not yet confirmed counts here."""
        if key in self._all_retired():
            return None
        return self._slot(key)

    def admitted_one_key_slot_of(self, key: str) -> Optional[str]:
        """Fix round 1i (R1H-L3/L4, CD-P-2302): verify-only historical slot lookup for ALREADY-admitted one-key
        stops (from durable FenceStore or committed head during reconcile) and historical two-key clearing proofs.
        Returns strictly 'A', 'B', or None — never a wildcard 'RETIRED' sentinel."""
        if not isinstance(key, str) or not key:
            return None
        slot_a = {k for k in (self.key_a, self.spare_a) if isinstance(k, str) and k} | {
            k for k in self.retired_a if isinstance(k, str) and k
        }
        slot_b = {k for k in (self.key_b, self.spare_b) if isinstance(k, str) and k} | {
            k for k in self.retired_b if isinstance(k, str) and k
        }
        if key in slot_a and key in slot_b:
            return None
        if key in slot_a:
            return "A"
        if key in slot_b:
            return "B"
        return None

    def admitted_two_key_slot_of(self, key: str) -> Optional[str]:
        """Verify-only historical slot lookup for already-admitted two-key records (spent clearing proofs,
        pre-rotation two-key revokes): accepts active confirmed pins and retired_a/retired_b, never unconfirmed."""
        if key in self.unconfirmed:
            return None
        return self.admitted_one_key_slot_of(key)

    def distinct(self) -> bool:
        a = {k for k in (self.key_a, self.spare_a) if k}
        b = {k for k in (self.key_b, self.spare_b) if k}
        ra = {k for k in self.retired_a if k}
        rb = {k for k in self.retired_b if k}
        return bool(self.key_a) and bool(self.key_b) and not ((a | ra) & (b | rb))


_FORK_LOCK = threading.RLock()
_LIVE_TRANSIENT_LOCK_FDS: set[int] = set()
_DEFERRED_TRANSIENT_LOCK_FDS: set[int] = set()


def _drain_deferred_transient_fds_locked() -> None:
    """C4 / r1bc / r1bd / restart-R1 (M2): close any transient store-lock fds whose release timed
    out or was interrupted waiting on `_FORK_LOCK`. Caller MUST hold `_FORK_LOCK`. Keeps `dfd` in
    `_DEFERRED_TRANSIENT_LOCK_FDS` until its `_OneShotCloser` is constructed and its protected
    `try/finally` is active, so an interrupt before entering the guard leaves `dfd` queued for
    the next drain; once inside the guard, removes `dfd` from both tracking sets BEFORE invoking
    one-shot close while guaranteeing pre-attempt unwind still closes once."""
    if not _DEFERRED_TRANSIENT_LOCK_FDS:
        return
    for dfd in list(_DEFERRED_TRANSIENT_LOCK_FDS):
        if dfd not in _LIVE_TRANSIENT_LOCK_FDS:
            _DEFERRED_TRANSIENT_LOCK_FDS.discard(dfd)
            continue
        closer = _OneShotCloser(dfd)
        pre_exc: Optional[BaseException] = None
        try:
            _DEFERRED_TRANSIENT_LOCK_FDS.discard(dfd)
            _LIVE_TRANSIENT_LOCK_FDS.discard(dfd)
            _close_fd_once_closer(
                closer,
                primary=None,
                label="deferred transient lock fd close",
                ignore_oserror_without_primary=True,
            )
        except BaseException as exc:
            pre_exc = exc
            raise
        finally:
            if not closer.attempted:
                try:
                    set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, dfd)
                    set.discard(_LIVE_TRANSIENT_LOCK_FDS, dfd)
                except BaseException:
                    pass
                _dispose_unattempted_closer(
                    closer,
                    primary=pre_exc,
                    label="deferred transient lock fd close",
                    ignore_oserror_without_primary=True,
                )


class _StoreFileLock:
    """T-M3 / M2 / r1x / r1y / r1al (C4) / r1ay / r1bb / restart-R1: class-based exclusive
    non-blocking flock (`LOCK_EX | LOCK_NB`) on a sidecar lock in `path.parent` (never `/tmp`)
    with a bounded retry (~2 s), raising `GateRefused("store lock busy")` on timeout so offline
    stops never stall indefinitely. Runs `mkdir` outside `_FORK_LOCK`, acquires `_FORK_LOCK` with
    bounded timeouts on BOTH acquire and release (deferring `os.close(fd)` after `LOCK_UN` into
    `_DEFERRED_TRANSIENT_LOCK_FDS` if release times out or is interrupted without holding
    `_FORK_LOCK`, drained on the next `_FORK_LOCK` entry or closed without `LOCK_UN` in a forked
    child), preserves `errno` + basename on lock-open/flock failures via `_format_safe_io_error`,
    and tracks live transient lock fds under `_FORK_LOCK`. Class-based (not `@contextmanager`) so
    `__exit__` never assigns `exc.__traceback__` or wraps body exceptions, preserving frozen
    `Exception`/`KeyboardInterrupt`/`SystemExit` intact and attaching any non-interrupt cleanup
    error best-effort."""

    def __init__(self, path: Optional[Path], *, timeout: Optional[float] = None) -> None:
        self._path = path
        self._timeout = timeout
        self._lock_path: Optional[Path] = None
        self._effective_timeout: float = 0.0
        self._fd: Optional[int] = None
        self._closer: Optional[_OneShotCloser] = None
        self._lock_pid: Optional[int] = None
        self._locked: bool = False

    @staticmethod
    def _release_fd(
        fd: int,
        lock_path: Path,
        effective_timeout: float,
        *,
        primary: Optional[BaseException] = None,
        closer: Optional[_OneShotCloser] = None,
    ) -> None:
        try:
            eff_closer = closer if closer is not None else _OneShotCloser(fd)
            fork_lock = globals().get("_FORK_LOCK")
            if fork_lock is not None:
                fork_acquired: Any = False
                deferred = False
                rel_exc: Optional[BaseException] = None
                try:
                    try:
                        try:
                            try:
                                fork_acquired = fork_lock.acquire(timeout=max(0.0, effective_timeout))
                            except BaseException as acq_exc:
                                _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
                                deferred = True
                                if primary is None:
                                    raise
                                if isinstance(acq_exc, (KeyboardInterrupt, SystemExit)) and isinstance(primary, Exception):
                                    raise
                                _attach_cleanup_exit_error(primary, acq_exc, label="store file lock _FORK_LOCK acquire")
                                return
                            if fork_acquired:
                                drain_exc: Optional[BaseException] = None
                                try:
                                    _drain_deferred_transient_fds_locked()
                                except BaseException as exc:
                                    drain_exc = exc
                                    raise
                                finally:
                                    if fd in _LIVE_TRANSIENT_LOCK_FDS and not eff_closer.attempted:
                                        rel_close_primary = drain_exc if drain_exc is not None else primary
                                        pre_close_exc: Optional[BaseException] = None
                                        try:
                                            _LIVE_TRANSIENT_LOCK_FDS.discard(fd)
                                            _DEFERRED_TRANSIENT_LOCK_FDS.discard(fd)
                                            _close_fd_once_closer(
                                                eff_closer,
                                                primary=rel_close_primary,
                                                label="store file lock fd close",
                                                ignore_oserror_without_primary=True,
                                            )
                                        except BaseException as exc:
                                            if rel_close_primary is not None and not isinstance(rel_close_primary, Exception):
                                                _attach_cleanup_exit_error(
                                                    rel_close_primary, exc, label="store file lock fd close"
                                                )
                                            else:
                                                pre_close_exc = exc
                                                raise
                                        finally:
                                            if not eff_closer.attempted:
                                                try:
                                                    set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                                    set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                                except BaseException:
                                                    pass
                                                eff_primary = (
                                                    pre_close_exc
                                                    if (
                                                        pre_close_exc is not None
                                                        and (
                                                            rel_close_primary is None
                                                            or isinstance(rel_close_primary, Exception)
                                                        )
                                                    )
                                                    else rel_close_primary
                                                )
                                                _dispose_unattempted_closer(
                                                    eff_closer,
                                                    primary=eff_primary,
                                                    label="store file lock fd close",
                                                    ignore_oserror_without_primary=True,
                                                )
                            else:
                                # C4 / r1bc: defer os.close(fd) rather than hanging unboundedly on _FORK_LOCK
                                # (LOCK_UN already ran unless interrupted; if interrupted, closing on the next
                                # _FORK_LOCK entry self-heals the flock). Kept in _LIVE_TRANSIENT_LOCK_FDS so a
                                # forked child still closes it without LOCK_UN, and drained on next _FORK_LOCK entry.
                                _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
                                deferred = True
                                _LOG.warning(
                                    "gate_rv deferred transient store lock fd close (lock=%s): _FORK_LOCK busy",
                                    lock_path.name,
                                )
                        except BaseException as exc:
                            rel_exc = exc
                            raise
                        finally:
                            # restart-R1 (M2 + R1-M1): preserve explicit immediate-or-deferred
                            # fd ownership BEFORE releasing `_FORK_LOCK`.
                            try:
                                if not eff_closer.attempted and fd in _LIVE_TRANSIENT_LOCK_FDS:
                                    if fork_acquired:
                                        try:
                                            set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                            set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                        except BaseException:
                                            pass
                                        eff_primary = (
                                            rel_exc
                                            if (
                                                rel_exc is not None
                                                and (primary is None or isinstance(primary, Exception))
                                            )
                                            else (primary if primary is not None else rel_exc)
                                        )
                                        _dispose_unattempted_closer(
                                            eff_closer,
                                            primary=eff_primary,
                                            label="store file lock fd close",
                                            ignore_oserror_without_primary=True,
                                        )
                                    elif not deferred:
                                        if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                                            set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                        else:
                                            _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
                                        deferred = True
                            finally:
                                # restart-R1 (M1): non-premature release; `fork_acquired` stays
                                # True until C `release()` returns `None`.
                                if fork_acquired:
                                    fork_acquired = fork_lock.release()
                    finally:
                        # Outer backstop for both unattempted fd ownership and `_FORK_LOCK` release.
                        try:
                            if not eff_closer.attempted and fd in _LIVE_TRANSIENT_LOCK_FDS:
                                if fork_acquired:
                                    try:
                                        set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                        set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                    except BaseException:
                                        pass
                                    eff_primary = (
                                        rel_exc
                                        if (
                                            rel_exc is not None
                                            and (primary is None or isinstance(primary, Exception))
                                        )
                                        else (primary if primary is not None else rel_exc)
                                    )
                                    _dispose_unattempted_closer(
                                        eff_closer,
                                        primary=eff_primary,
                                        label="store file lock fd close",
                                        ignore_oserror_without_primary=True,
                                    )
                                elif not deferred:
                                    if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                                        set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                    else:
                                        _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
                                    deferred = True
                        finally:
                            if fork_acquired:
                                fork_acquired = fork_lock.release()
                finally:
                    if fork_acquired:
                        fork_acquired = fork_lock.release()
            else:
                if fd in _LIVE_TRANSIENT_LOCK_FDS and not eff_closer.attempted:
                    pre_close_exc = None
                    try:
                        _LIVE_TRANSIENT_LOCK_FDS.discard(fd)
                        _DEFERRED_TRANSIENT_LOCK_FDS.discard(fd)
                        _close_fd_once_closer(
                            eff_closer,
                            primary=primary,
                            label="store file lock fd close",
                            ignore_oserror_without_primary=True,
                        )
                    except BaseException as exc:
                        if primary is not None and not isinstance(primary, Exception):
                            _attach_cleanup_exit_error(primary, exc, label="store file lock fd close")
                        else:
                            pre_close_exc = exc
                            raise
                    finally:
                        if not eff_closer.attempted:
                            try:
                                set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                            except BaseException:
                                pass
                            eff_primary = (
                                pre_close_exc
                                if (
                                    pre_close_exc is not None
                                    and (primary is None or isinstance(primary, Exception))
                                )
                                else primary
                            )
                            _dispose_unattempted_closer(
                                eff_closer,
                                primary=eff_primary,
                                label="store file lock fd close",
                                ignore_oserror_without_primary=True,
                            )
        finally:
            # Head-interrupt backstop (if interrupted before entering the `_FORK_LOCK` guard):
            # if `fd` is still live and unattempted, defer it so the next `_FORK_LOCK` entry
            # (or forked child) closes it cleanly without violating fork synchronization.
            loc = locals()
            c = loc.get("eff_closer")
            if c is None:
                c = closer
            if (c is None or not c.attempted) and fd in _LIVE_TRANSIENT_LOCK_FDS:
                if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                    set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                else:
                    _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)

    def __enter__(self) -> None:
        if self._path is None:
            return
        lock_path = self._path.parent / f".{self._path.name}.lock"
        effective_timeout = (
            STORE_LOCK_TIMEOUT_SECONDS if self._timeout is None else float(self._timeout)
        )
        deadline = time.monotonic() + max(0.0, effective_timeout)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 - fail closed on any lock error
            raise GateRefused(
                f"durable gate store lock failed ({_format_safe_io_error(exc, lock_path.name)})"
            ) from None
        remaining_fork = max(0.0, deadline - time.monotonic())
        fd: Optional[int] = None
        closer: Optional[_OneShotCloser] = None
        lock_pid: Optional[int] = None
        open_completed = False
        flocked = False
        fork_acquired: Any = False
        try:
            try:
                try:
                    fork_acquired = _FORK_LOCK.acquire(timeout=remaining_fork)
                    if not fork_acquired:
                        raise GateRefused("store lock busy") from None
                    try:
                        _drain_deferred_transient_fds_locked()
                        try:
                            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
                            closer = _OneShotCloser(fd)
                            _LIVE_TRANSIENT_LOCK_FDS.add(fd)
                            lock_pid = os.getpid()
                            open_completed = True
                        except Exception as exc:  # noqa: BLE001 - fail closed on any lock error
                            err: Optional[GateRefused] = GateRefused(
                                f"durable gate store lock failed ({_format_safe_io_error(exc, lock_path.name)})"
                            )
                            if fd is not None:
                                # restart-R1 (M3): keep persistent `closer` and `fd` authority
                                # across inner cleanup, fallback `finally`, and outer rollback;
                                # never clear `fd` before a close backstop exists and never retry
                                # once `closer.attempted` is True.
                                eff_closer = closer if closer is not None else _OneShotCloser(fd)
                                closer = eff_closer
                                pre_exc: Optional[BaseException] = None
                                try:
                                    _LIVE_TRANSIENT_LOCK_FDS.discard(fd)
                                    _close_fd_once_closer(
                                        eff_closer, primary=err, label="store file lock open cleanup"
                                    )
                                except BaseException as cexc:
                                    pre_exc = cexc
                                    raise
                                finally:
                                    if not eff_closer.attempted:
                                        try:
                                            set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                        except BaseException:
                                            pass
                                        _dispose_unattempted_closer(
                                            eff_closer,
                                            primary=pre_exc if pre_exc is not None else err,
                                            label="store file lock open cleanup",
                                            ignore_oserror_without_primary=False,
                                        )
                                err.__suppress_context__ = True
                                raise err
                            raise err from None
                        except BaseException as exc:
                            if fd is not None:
                                eff_closer = closer if closer is not None else _OneShotCloser(fd)
                                closer = eff_closer
                                try:
                                    _LIVE_TRANSIENT_LOCK_FDS.discard(fd)
                                    _close_fd_once_closer(
                                        eff_closer, primary=exc, label="store file lock open cleanup"
                                    )
                                except BaseException as cexc:
                                    _attach_cleanup_exit_error(
                                        exc, cexc, label="store file lock open cleanup"
                                    )
                                finally:
                                    if not eff_closer.attempted:
                                        try:
                                            set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                        except BaseException:
                                            pass
                                        _dispose_unattempted_closer(
                                            eff_closer,
                                            primary=exc,
                                            label="store file lock open cleanup",
                                            ignore_oserror_without_primary=True,
                                        )
                            raise
                    finally:
                        if not open_completed and fd is not None and (closer is None or not closer.attempted):
                            eff_closer = closer if closer is not None else _OneShotCloser(fd)
                            closer = eff_closer
                            pre_exc = None
                            try:
                                _LIVE_TRANSIENT_LOCK_FDS.discard(fd)
                                _close_fd_once_closer(
                                    eff_closer,
                                    primary=None,
                                    label="store file lock open cleanup",
                                    ignore_oserror_without_primary=True,
                                )
                            except BaseException as cexc:
                                pre_exc = cexc
                                raise
                            finally:
                                if not eff_closer.attempted:
                                    try:
                                        set.discard(_LIVE_TRANSIENT_LOCK_FDS, fd)
                                    except BaseException:
                                        pass
                                    _dispose_unattempted_closer(
                                        eff_closer,
                                        primary=pre_exc,
                                        label="store file lock open cleanup",
                                        ignore_oserror_without_primary=True,
                                    )
                finally:
                    # restart-R1 (M1): non-premature `_FORK_LOCK` release.
                    if fork_acquired:
                        fork_acquired = _FORK_LOCK.release()
            finally:
                if fork_acquired:
                    fork_acquired = _FORK_LOCK.release()

            assert fd is not None
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        flocked = True
                        break
                    except BlockingIOError:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise GateRefused("store lock busy") from None
                        time.sleep(min(0.01, remaining))
                    except OSError as exc:
                        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise GateRefused("store lock busy") from None
                            time.sleep(min(0.01, remaining))
                        else:
                            raise
            except GateRefused:
                raise
            except Exception as exc:  # noqa: BLE001
                err = GateRefused(
                    f"durable gate store lock failed ({_format_safe_io_error(exc, lock_path.name)})"
                )
                err.__suppress_context__ = True
                raise err

            self._lock_path = lock_path
            self._effective_timeout = effective_timeout
            self._lock_pid = lock_pid
            self._closer = closer
            self._locked = True
            self._fd = fd
        except BaseException as exc:
            try:
                self._fd = None
                self._closer = None
                self._lock_path = None
                self._lock_pid = None
                self._locked = False
            finally:
                if self._fd is not None:
                    try:
                        object.__setattr__(self, "_fd", None)
                    except BaseException:
                        pass
                if self._closer is not None and self._fd is None:
                    try:
                        object.__setattr__(self, "_closer", None)
                    except BaseException:
                        pass
                if fd is not None and (closer is None or not closer.attempted):
                    eff_closer = closer if closer is not None else _OneShotCloser(fd)
                    closer = eff_closer
                    unlock_interrupt: Optional[BaseException] = None
                    try:
                        if flocked and os is not None and lock_pid is not None and os.getpid() == lock_pid:
                            try:
                                fcntl.flock(fd, fcntl.LOCK_UN)
                            except OSError:
                                pass
                            except (KeyboardInterrupt, SystemExit) as ki_exc:
                                if not isinstance(exc, Exception):
                                    _attach_cleanup_exit_error(
                                        exc, ki_exc, label="store file lock rollback unlock"
                                    )
                                else:
                                    unlock_interrupt = ki_exc
                                    raise
                            except BaseException as unlock_err:
                                _attach_cleanup_exit_error(
                                    exc, unlock_err, label="store file lock rollback unlock"
                                )
                    finally:
                        try:
                            rel_primary: Optional[BaseException] = (
                                unlock_interrupt
                                if (unlock_interrupt is not None and isinstance(exc, Exception))
                                else exc
                            )
                            if open_completed or fd in _LIVE_TRANSIENT_LOCK_FDS:
                                try:
                                    self._release_fd(
                                        fd,
                                        lock_path,
                                        effective_timeout,
                                        primary=rel_primary,
                                        closer=eff_closer,
                                    )
                                except (KeyboardInterrupt, SystemExit) as rel_ki:
                                    if not isinstance(rel_primary, Exception):
                                        _attach_cleanup_exit_error(
                                            rel_primary, rel_ki, label="store file lock cleanup"
                                        )
                                    else:
                                        raise
                                except BaseException as rel_exc:
                                    _attach_cleanup_exit_error(
                                        rel_primary, rel_exc, label="store file lock cleanup"
                                    )
                            elif not eff_closer.attempted:
                                _dispose_unattempted_closer(
                                    eff_closer,
                                    primary=rel_primary,
                                    label="store file lock open cleanup",
                                    ignore_oserror_without_primary=True,
                                )
                        finally:
                            # restart-R2 (M-1): caller-side defer backstop if `_release_fd` is
                            # interrupted at entry (RESUME) before its own head `try:`.
                            if (
                                not eff_closer.attempted
                                and fd in _LIVE_TRANSIENT_LOCK_FDS
                                and fd not in _DEFERRED_TRANSIENT_LOCK_FDS
                            ):
                                if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                                    set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                                else:
                                    _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
                            # Break exc -> __traceback__ -> frame -> local reference cycle so
                            # callers/GateVerifier handles drop refcount to 0 immediately.
                            rel_primary = None
                            unlock_interrupt = None
                err = None
                pre_exc = None
            raise

    def _exit_backstop(
        self,
        exc_type: Any,
        exc: Any,
        *,
        primary: Optional[BaseException] = None,
    ) -> None:
        """restart-R1 (R1-M2) / restart-R2 (M-1, Low 2): unwind backstop for
        `_StoreFileLock.__exit__` if interrupted after offset-0 RESUME (e.g. on line 1 or on
        entry to `_exit_guarded`) before `_exit_guarded` disarms `self._fd`."""
        fd = self._fd
        lock_path = self._lock_path
        effective_timeout = self._effective_timeout
        closer = self._closer
        try:
            if self._fd is not None:
                self._fd = None
            if self._closer is not None:
                self._closer = None
            if self._lock_path is not None:
                self._lock_path = None
            if self._lock_pid is not None:
                self._lock_pid = None
            if self._locked:
                self._locked = False
        finally:
            if self._fd is not None:
                try:
                    object.__setattr__(self, "_fd", None)
                except BaseException:
                    pass
            if self._closer is not None and self._fd is None:
                try:
                    object.__setattr__(self, "_closer", None)
                except BaseException:
                    pass
            if fd is not None:
                try:
                    if closer is None or closer._fd != fd:
                        closer = _OneShotCloser(fd)
                    eff_lock_path = (
                        lock_path
                        if lock_path is not None
                        else (
                            self._path.parent / f".{self._path.name}.lock"
                            if self._path is not None
                            else Path(".store.lock")
                        )
                    )
                    rel_primary = primary if primary is not None else (
                        exc if (exc_type is not None or exc is not None) else None
                    )
                    try:
                        self._release_fd(
                            fd,
                            eff_lock_path,
                            effective_timeout,
                            primary=rel_primary,
                            closer=closer,
                        )
                    except (KeyboardInterrupt, SystemExit) as rel_ki:
                        if rel_primary is not None and not isinstance(rel_primary, Exception):
                            _attach_cleanup_exit_error(
                                rel_primary, rel_ki, label="store file lock __exit__ release"
                            )
                        else:
                            raise
                    except BaseException as rel_err:
                        if rel_primary is not None:
                            _attach_cleanup_exit_error(
                                rel_primary, rel_err, label="store file lock __exit__ release"
                            )
                        else:
                            raise
                finally:
                    # restart-R2 (M-1): caller-side defer backstop if `_release_fd` is
                    # interrupted at entry (RESUME) before its own head `try:`.
                    if (
                        (closer is None or not closer.attempted)
                        and fd in _LIVE_TRANSIENT_LOCK_FDS
                        and fd not in _DEFERRED_TRANSIENT_LOCK_FDS
                    ):
                        if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                            set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                        else:
                            _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)

    def _exit_guarded(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        fd = self._fd
        lock_path = self._lock_path
        lock_pid = self._lock_pid
        locked = self._locked
        effective_timeout = self._effective_timeout
        closer = self._closer
        if fd is None or lock_path is None:
            self._fd = None
            self._closer = None
            self._lock_path = None
            self._lock_pid = None
            self._locked = False
            return False
        if closer is None or closer._fd != fd:
            closer = _OneShotCloser(fd)
            self._closer = closer
        cleanup_exc: Optional[BaseException] = None
        unlock_interrupt: Optional[BaseException] = None
        try:
            try:
                try:
                    self._fd = None
                    self._closer = None
                    self._lock_path = None
                    self._lock_pid = None
                    self._locked = False
                    if locked and os is not None and os.getpid() == lock_pid:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        except OSError:
                            pass
                except (KeyboardInterrupt, SystemExit) as ki_exc:
                    unlock_interrupt = ki_exc
                    raise
                except BaseException as err:
                    cleanup_exc = err
            finally:
                try:
                    if self._fd is not None:
                        self._fd = None
                    if self._closer is not None:
                        self._closer = None
                    if self._lock_path is not None:
                        self._lock_path = None
                    if self._lock_pid is not None:
                        self._lock_pid = None
                    if self._locked:
                        self._locked = False
                finally:
                    if self._fd is not None:
                        try:
                            object.__setattr__(self, "_fd", None)
                        except BaseException:
                            pass
                    if self._closer is not None and self._fd is None:
                        try:
                            object.__setattr__(self, "_closer", None)
                        except BaseException:
                            pass
                    rel_primary = (
                        unlock_interrupt
                        if unlock_interrupt is not None
                        else (exc if (exc_type is not None or exc is not None) else cleanup_exc)
                    )
                    try:
                        self._release_fd(
                            fd,
                            lock_path,
                            effective_timeout,
                            primary=rel_primary,
                            closer=closer,
                        )
                    except (KeyboardInterrupt, SystemExit) as rel_ki:
                        if unlock_interrupt is not None:
                            _attach_cleanup_exit_error(
                                unlock_interrupt, rel_ki, label="store file lock __exit__ release"
                            )
                        else:
                            raise
                    except BaseException as rel_err:
                        if unlock_interrupt is not None:
                            _attach_cleanup_exit_error(
                                unlock_interrupt, rel_err, label="store file lock __exit__ release"
                            )
                        elif cleanup_exc is None:
                            cleanup_exc = rel_err
                        elif exc is not None:
                            _attach_cleanup_exit_error(exc, rel_err, label="store file lock __exit__ release")
                        else:
                            _attach_cleanup_exit_error(
                                cleanup_exc, rel_err, label="store file lock __exit__ release"
                            )
        finally:
            # restart-R2 (M-1 + Low 4): caller-side defer backstop enclosing both disarm and
            # `_release_fd(...)`. Only defers once `self._fd` has been disarmed (`None`) so
            # pre-disarm interrupts still delegate directly to `__exit__` -> `_exit_backstop`
            # without racing a deferred drain against `closer`.
            if (
                self._fd is None
                and not closer.attempted
                and fd in _LIVE_TRANSIENT_LOCK_FDS
                and fd not in _DEFERRED_TRANSIENT_LOCK_FDS
            ):
                if isinstance(_DEFERRED_TRANSIENT_LOCK_FDS, set):
                    set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)
                else:
                    _DEFERRED_TRANSIENT_LOCK_FDS.add(fd)
        if cleanup_exc is not None:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, cleanup_exc, label="store file lock __exit__")
                return False
            raise cleanup_exc
        return False

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        # restart-R1 (R1-M2) / restart-R2 (Low 2): single-line `try: return ...` places bytecode
        # offset 2 (first instruction after RESUME, with zero leading NOP) inside the exception
        # table so a line-1 / post-RESUME interrupt triggers `_exit_backstop` reading live
        # `self._fd`. A real CPython 3.11 signal at offset-0 `RESUME` itself precedes the
        # exception table and is an irreducible pure-Python boundary (documented in DESIGN).
        try: return self._exit_guarded(exc_type, exc, _tb)
        except BaseException as head_exc:
            if self._fd is not None:
                self._exit_backstop(exc_type, exc, primary=head_exc)
            raise
        finally:
            if self._fd is not None:
                self._exit_backstop(exc_type, exc, primary=exc)


def _store_file_lock(path: Optional[Path], *, timeout: Optional[float] = None) -> _StoreFileLock:
    """T-M3 / M2 / r1x / r1y / r1al (C4) / r1ay: serialize read-modify-write store operations
    with an exclusive non-blocking flock without mutating propagating frozen exceptions."""
    return _StoreFileLock(path, timeout=timeout)


class _DeferredLockGuard:
    """r1ay: class-based replacement for `contextlib.ExitStack` holding an optional inner lock
    entered mid-block without ever mutating propagating or cleanup frozen exceptions."""

    def __init__(self) -> None:
        self._cm: Any = None

    def enter(self, cm: Any) -> Any:
        val = cm.__enter__()
        self._cm = cm
        return val

    def __enter__(self) -> "_DeferredLockGuard":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        cm = self._cm
        self._cm = None
        if cm is None:
            return False
        try:
            cm.__exit__(exc_type, exc, tb)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exit_exc:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, exit_exc, label="deferred lock __exit__")
                return False
            raise
        return False


def _uncertain_marker_path(path: Path) -> Path:
    """r1q L-2: same-directory marker persisting durability_uncertain across restarts (never /tmp)."""
    return path.parent / f".{path.name}.uncertain"


def _marker_uncertain_on_disk(path: Optional[Path]) -> bool:
    """r1s F2 / r1t T5: live on-disk check of the same-directory .uncertain marker via os.lstat so
    already-open peer handles never skip the fsync barrier or report healthy while another handle's
    post-replace dir fsync failed, and no OSError other than FileNotFoundError is suppressed."""
    if path is None:
        return False
    try:
        os.lstat(_uncertain_marker_path(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _stop_journal_path(path: Path) -> Path:
    """r1q Decision 2: same-directory append-only side journal for unsaved stops (never /tmp)."""
    return path.parent / f".{path.name}.stopjournal"


def _owner_lock_path(path: Path) -> Path:
    """r1w-P4: same-directory exclusive single-owner lock file held for a store handle's lifetime
    (never /tmp)."""
    return path.parent / f".{path.name}.owner"


class _OwnerLockIOError(GateRefused):
    """Retryable I/O failure acquiring the single-owner lock file (e.g. EROFS/EACCES/EIO),
    distinct from live lock contention ('already owned') so store constructors stay open for EXIT_ACTS and
    offline one-key stops while all value paths fail closed."""


def _format_safe_io_error(exc: BaseException, path_name: str, *, allow_pathless_msg: bool = False) -> str:
    """r1x: format I/O errors with errno + basename only so absolute paths never leak into logs or latches."""
    if isinstance(exc, OSError):
        if exc.errno is not None:
            err_name = errno.errorcode.get(exc.errno, str(exc.errno))
            return f"{type(exc).__name__}, errno={err_name}, path={path_name}"
        if allow_pathless_msg and exc.filename is None and getattr(exc, "filename2", None) is None:
            raw_msg = str(exc)
            if raw_msg and "/" not in raw_msg and "\\" not in raw_msg:
                return f"{type(exc).__name__}, path={path_name}: {raw_msg}"
        return f"{type(exc).__name__}, errno=unknown, path={path_name}"
    if isinstance(exc, GateRefused):
        msg = str(exc)
        if "/" not in msg and "\\" not in msg:
            return msg
        return f"{type(exc).__name__}, path={path_name}"
    return f"{type(exc).__name__}, path={path_name}"


def _acquire_owner_lock(path: Path, label: str) -> int:
    """r1w-P4 / r1bd (M3) / restart-R1 (M3): acquire a non-blocking exclusive flock on
    `.<name>.owner` held for the handle's lifetime (matching clerk.py / runguard.py). Fails closed
    with GateRefused if another handle or process already owns the store. Keeps `os.open` through
    `fcntl.flock` under one persistent `_OneShotCloser` ownership authority across inner and outer
    cleanup scopes (never clearing `fd` before a close backstop exists and never retrying once
    `closer.attempted` is True)."""
    lock_path = _owner_lock_path(path)
    fd: Optional[int] = None
    closer: Optional[_OneShotCloser] = None
    try:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            err_name = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno is not None else "unknown"
            raise _OwnerLockIOError(
                f"{label} single-owner lock failed ({type(exc).__name__}, errno={err_name}, path={lock_path.name})"
            ) from None
        closer = _OneShotCloser(fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            err = GateRefused(
                f"{label} is already owned by another handle or process (single-owner lock held)"
            )
            _close_fd_best_effort_closer(closer, primary=err, label="owner lock acquire close")
            err.__suppress_context__ = True
            raise err
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                err = GateRefused(
                    f"{label} is already owned by another handle or process (single-owner lock held)"
                )
            else:
                err_name = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno is not None else "unknown"
                err = _OwnerLockIOError(
                    f"{label} single-owner lock failed ({type(exc).__name__}, errno={err_name}, path={lock_path.name})"
                )
            _close_fd_best_effort_closer(closer, primary=err, label="owner lock acquire close")
            err.__suppress_context__ = True
            raise err
        return fd
    except BaseException as exc:
        if closer is not None:
            if not closer.attempted:
                _dispose_unattempted_closer(
                    closer,
                    primary=exc,
                    label="owner lock acquire close",
                    ignore_oserror_without_primary=True,
                )
        elif fd is not None:
            _close_fd_best_effort(fd, primary=exc, label="owner lock acquire close")
        raise


_LIVE_OWNER_STORES: "weakref.WeakSet[Any]" = weakref.WeakSet()


def _at_fork_before() -> None:
    _FORK_LOCK.acquire()


def _at_fork_after_parent() -> None:
    _FORK_LOCK.release()


def _close_inherited_owner_fds_in_child() -> None:
    """r1w-b / r1x / r1bb / r1bc / r1bd (M4): immediately close inherited owner-lock AND transient
    store-lock fds in a forked child WITHOUT calling LOCK_UN (which would release the parent's
    shared open-file-description flock). Clears each tracking entry BEFORE the single one-shot
    close, while ensuring a pre-attempt interrupt still closes the fd once on unwind. Leaves
    `_created_pid` and `_owner_pid` at the parent PID so every inherited store operation in the
    child fails closed."""
    try:
        for tfd in list(_LIVE_TRANSIENT_LOCK_FDS):
            closer = _OneShotCloser(tfd)
            pre_exc: Optional[BaseException] = None
            try:
                _LIVE_TRANSIENT_LOCK_FDS.discard(tfd)
                _DEFERRED_TRANSIENT_LOCK_FDS.discard(tfd)
                _close_fd_once_closer(
                    closer,
                    primary=None,
                    label="child inherited transient lock fd close",
                    ignore_oserror_without_primary=True,
                )
            except BaseException as exc:
                pre_exc = exc
                raise
            finally:
                if not closer.attempted:
                    try:
                        set.discard(_LIVE_TRANSIENT_LOCK_FDS, tfd)
                        set.discard(_DEFERRED_TRANSIENT_LOCK_FDS, tfd)
                    except BaseException:
                        pass
                    _dispose_unattempted_closer(
                        closer,
                        primary=pre_exc,
                        label="child inherited transient lock fd close",
                        ignore_oserror_without_primary=True,
                    )
        _DEFERRED_TRANSIENT_LOCK_FDS.clear()
        for store in list(_LIVE_OWNER_STORES):
            store._owner_acquiring = False
            store._owner_releasing = False
            fd = getattr(store, "_owner_fd", None)
            if fd is not None:
                closer = getattr(store, "_owner_closer", None)
                if closer is None or closer._fd != fd:
                    closer = _OneShotCloser(fd)
                    try:
                        object.__setattr__(store, "_owner_closer", closer)
                    except BaseException:
                        try:
                            store._owner_closer = closer
                        except BaseException:
                            pass
                pre_exc = None
                try:
                    store._owner_fd = None
                    _close_fd_once_closer(
                        closer,
                        primary=None,
                        label="child inherited owner lock fd close",
                        ignore_oserror_without_primary=True,
                    )
                except BaseException as exc:
                    pre_exc = exc
                    raise
                finally:
                    # restart-R1 (M4): retire authoritative `_owner_fd` slot BEFORE fallback
                    # disposal; and because `store._owner_closer` holds this exact `_OneShotCloser`
                    # (cleared only after both slot retirement and attempt), no later child
                    # `close()`/`__del__()` can construct a fresh closer targeting a retired fd.
                    slot_cleared = getattr(store, "_owner_fd", None) != fd
                    if not slot_cleared:
                        try:
                            object.__setattr__(store, "_owner_fd", None)
                            slot_cleared = getattr(store, "_owner_fd", None) != fd
                        except BaseException:
                            try:
                                store._owner_fd = None
                                slot_cleared = getattr(store, "_owner_fd", None) != fd
                            except BaseException:
                                pass
                    if not closer.attempted:
                        _dispose_unattempted_closer(
                            closer,
                            primary=pre_exc,
                            label="child inherited owner lock fd close",
                            ignore_oserror_without_primary=True,
                        )
                    if slot_cleared and closer.attempted:
                        try:
                            if getattr(store, "_owner_closer", None) is closer:
                                object.__setattr__(store, "_owner_closer", None)
                        except BaseException:
                            pass
    finally:
        _FORK_LOCK.release()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_at_fork_before,
        after_in_parent=_at_fork_after_parent,
        after_in_child=_close_inherited_owner_fds_in_child,
    )


def _release_owner_lock_closer_guarded(
    closer: _OneShotCloser,
    owner_pid: Optional[int] = None,
) -> None:
    if closer.attempted:
        return
    unlock_exc: Optional[BaseException] = None
    try:
        try:
            same_pid = owner_pid is not None and os is not None and os.getpid() == owner_pid
            if same_pid and fcntl is not None and closer._fd is not None:
                fcntl.flock(closer._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        except BaseException as exc:
            unlock_exc = exc
            raise
    finally:
        pre_close_exc: Optional[BaseException] = None
        try:
            _close_fd_once_closer(
                closer,
                primary=unlock_exc,
                label="owner lock release close",
                ignore_oserror_without_primary=True,
            )
        except BaseException as exc:
            if unlock_exc is not None and not isinstance(unlock_exc, Exception):
                _attach_cleanup_exit_error(
                    unlock_exc, exc, label="owner lock release close"
                )
            else:
                pre_close_exc = exc
                raise
        finally:
            if not closer.attempted:
                eff_primary = (
                    pre_close_exc
                    if (
                        pre_close_exc is not None
                        and (unlock_exc is None or isinstance(unlock_exc, Exception))
                    )
                    else unlock_exc
                )
                _dispose_unattempted_closer(
                    closer,
                    primary=eff_primary,
                    label="owner lock release close",
                    ignore_oserror_without_primary=True,
                )


def _release_owner_lock_closer(
    closer: _OneShotCloser,
    owner_pid: Optional[int] = None,
) -> None:
    """r1bd (M4) / restart-R1 / restart-R2 (Low 2): release an acquired single-owner flock tracked
    by `_OneShotCloser`. Requires a confirmed matching `owner_pid` before calling LOCK_UN;
    single-line `try: return ...` places bytecode offset 2 (after `RESUME`, zero leading `NOP`)
    inside the exception table so a line-1 / post-`RESUME` interrupt closes an unattempted closer
    once and never retries once attempted (offset-0 `RESUME` remains an irreducible pure-Python
    signal boundary when called without an enclosing caller backstop)."""
    try: return _release_owner_lock_closer_guarded(closer, owner_pid)
    except BaseException as exc:
        if not closer.attempted:
            _dispose_unattempted_closer(
                closer,
                primary=exc,
                label="owner lock release close",
                ignore_oserror_without_primary=True,
            )
        raise


def _release_store_owner_slot(store: Any, *, clear_pid_when_none: bool = True) -> None:
    """r1bd (M4) / restart-R1 (M4): release a store handle's `_owner_fd` under its persistent
    `_owner_closer` (`_OneShotCloser`) so an interrupt before or after `store._owner_fd = None`
    retires the authoritative slot BEFORE disposal, closes an unattempted fd once, never retries
    an already-attempted closer even if a stale `_owner_fd` survived, and always clears
    `_owner_releasing`."""
    fd = getattr(store, "_owner_fd", None)
    owner_pid = getattr(store, "_owner_pid", None)
    if fd is not None:
        closer = getattr(store, "_owner_closer", None)
        if closer is None or closer._fd != fd:
            closer = _OneShotCloser(fd)
            try:
                object.__setattr__(store, "_owner_closer", closer)
            except BaseException:
                try:
                    store._owner_closer = closer
                except BaseException:
                    pass
        if closer.attempted:
            try:
                if getattr(store, "_owner_fd", None) == fd:
                    try:
                        object.__setattr__(store, "_owner_fd", None)
                    except BaseException:
                        store._owner_fd = None
                if getattr(store, "_owner_fd", None) != fd and getattr(store, "_owner_closer", None) is closer:
                    try:
                        object.__setattr__(store, "_owner_closer", None)
                    except BaseException:
                        store._owner_closer = None
                if getattr(store, "_owner_pid", None) is not None:
                    store._owner_pid = None
            finally:
                store._owner_releasing = False
            return
        rel_exc: Optional[BaseException] = None
        try:
            store._owner_releasing = True
            store._owner_fd = None
            store._owner_pid = None
            _release_owner_lock_closer(closer, owner_pid)
        except BaseException as exc:
            rel_exc = exc
            raise
        finally:
            try:
                if getattr(store, "_owner_fd", None) == fd:
                    try:
                        object.__setattr__(store, "_owner_fd", None)
                    except BaseException:
                        try:
                            store._owner_fd = None
                        except BaseException:
                            pass
                if not closer.attempted:
                    _dispose_unattempted_closer(
                        closer,
                        primary=rel_exc,
                        label="owner lock release close",
                        ignore_oserror_without_primary=True,
                    )
            finally:
                try:
                    if getattr(store, "_owner_fd", None) == fd:
                        try:
                            object.__setattr__(store, "_owner_fd", None)
                        except BaseException:
                            store._owner_fd = None
                    if getattr(store, "_owner_fd", None) != fd and getattr(store, "_owner_closer", None) is closer:
                        try:
                            object.__setattr__(store, "_owner_closer", None)
                        except BaseException:
                            store._owner_closer = None
                    if getattr(store, "_owner_pid", None) is not None:
                        store._owner_pid = None
                finally:
                    store._owner_releasing = False
    elif clear_pid_when_none:
        store._owner_pid = None
        if getattr(store, "_owner_closer", None) is not None:
            try:
                object.__setattr__(store, "_owner_closer", None)
            except BaseException:
                store._owner_closer = None


_CLOSE_DEADLINE_TLS = threading.local()


def _close_store_owner_bounded(
    store: Any,
    *,
    clear_pid_when_none: bool,
    timeout: float,
    raise_on_timeout: bool,
) -> None:
    """Close-out GPT-N1: acquire `_FORK_LOCK` with a bounded timeout before releasing a store's
    single-owner slot so an orphaned `_FORK_LOCK` never hangs `close()` or `__del__()`. The
    caller has already marked the store handle `_closed = True` (fail-closed); on timeout we keep
    the owner slot untouched (never racing fork or releasing unsynchronized), log at ERROR, and
    raise `GateRefused` when `raise_on_timeout` is True."""
    fork_lock = globals().get("_FORK_LOCK")
    if fork_lock is None:
        _release_store_owner_slot(store, clear_pid_when_none=clear_pid_when_none)
        return
    fork_acquired: Any = False
    try:
        try:
            fork_acquired = fork_lock.acquire(timeout=max(0.0, float(timeout)))
            if not fork_acquired:
                store_path = getattr(store, "_path", None)
                store_name = store_path.name if isinstance(store_path, Path) else "<store>"
                _LOG.error(
                    "gate_rv store close timed out waiting on _FORK_LOCK (store=%s); handle marked closed",
                    store_name,
                )
                if raise_on_timeout:
                    raise GateRefused("store close failed: _FORK_LOCK busy") from None
                return
            _release_store_owner_slot(store, clear_pid_when_none=clear_pid_when_none)
        finally:
            if fork_acquired:
                fork_acquired = fork_lock.release()
    finally:
        if fork_acquired:
            fork_acquired = fork_lock.release()


def _release_owner_lock(fd: Optional[int], owner_pid: Optional[int] = None) -> None:
    """Release an acquired single-owner flock fd safely (including during interpreter shutdown).
    r1w-b / r1x / r1bb / r1bc / r1bd (M4): fork-safe — requires a confirmed matching `owner_pid`
    (`owner_pid is not None` and `os.getpid() == owner_pid`) before calling LOCK_UN; a forked child
    or caller without a confirmed PID must NEVER call LOCK_UN on the shared open file description
    and only closes its own duplicate descriptor. Always attempts one-shot close inside nested
    try/finally even if unlock is interrupted or a pre-kernel interrupt hits before `os.close(fd)`
    is entered (never retrying `os.close(fd)` once attempted so a reused fd number can never be
    closed twice) and re-raises the original failure without replacing it with ordinary close
    errors."""
    if fd is None:
        return
    _release_owner_lock_closer(_OneShotCloser(fd), owner_pid)


def _path_present(path: Path, label: str) -> bool:
    """r1v-P1 / r1u-5 / r1w-P6 (C5 class): fail-closed existence probe via os.lstat so Python 3.12
    (ENOTDIR/EBADF/ELOOP) and Python 3.14 (any OSError incl. EIO/EACCES) never treat an
    unreadable store or journal path as absent. Only FileNotFoundError means absent."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        err_name = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno is not None else "unknown"
        raise GateRefused(
            f"{label} probe failed ({type(exc).__name__}, errno={err_name}, path={path.name})"
        ) from None
    return True


def _journal_present(jpath: Path) -> bool:
    """r1u-5 / r1v-P1 (C5 class): fail-closed side-journal probe via shared os.lstat helper."""
    return _path_present(jpath, "stop side journal")


def _mark_uncertain_on_disk(path: Path) -> None:
    """Best-effort persist the same-directory durability-uncertainty marker so a crash never loses the flag."""
    marker_path = _uncertain_marker_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(marker_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with _ClosingFD(fd, label="uncertain marker fd close"):
            os.write(fd, b'{"uncertain":true}\n')
            try:
                os.fsync(fd)
            except OSError:
                pass
    except OSError as exc:
        _LOG.warning(
            "gate_rv could not write durability uncertainty marker (%s)",
            _format_safe_io_error(exc, marker_path.name),
        )


def _clear_uncertain_on_disk(path: Path) -> None:
    """Remove the persisted durability-uncertainty marker ONLY after a successful fsync barrier."""
    marker_path = _uncertain_marker_path(path)
    try:
        os.lstat(marker_path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise GateRefused(f"durable gate store uncertainty marker clear failed ({type(exc).__name__})") from None
    cleanup_errors: list[tuple[str, BaseException]] = []
    try:
        marker_path.unlink(missing_ok=True)
        dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        with _ClosingFD(
            dir_fd,
            label="uncertain marker clear dir fd close",
            cleanup_errors=cleanup_errors,
        ):
            os.fsync(dir_fd)
    except Exception as exc:  # noqa: BLE001
        err = GateRefused(f"durable gate store uncertainty marker clear failed ({type(exc).__name__})")
        if cleanup_errors:
            err.__suppress_context__ = True
            _attach_collected_cleanup_errors(err, cleanup_errors)
            raise err
        raise err from None


def _fsync_path_and_parent(path: Path) -> None:
    """M1 durability barrier: fsync both the target file and its parent directory so an already-replaced
    file on disk is never acknowledged as durable without a successful barrier."""
    cleanup_errors: list[tuple[str, BaseException]] = []
    try:
        file_fd = os.open(str(path), os.O_RDONLY)
        with _ClosingFD(
            file_fd,
            label="fsync barrier file fd close",
            cleanup_errors=cleanup_errors,
        ):
            os.fsync(file_fd)
        dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        with _ClosingFD(
            dir_fd,
            label="fsync barrier dir fd close",
            cleanup_errors=cleanup_errors,
        ):
            os.fsync(dir_fd)
    except Exception as exc:  # noqa: BLE001 - fail closed on any fsync error
        err = GateRefused(f"durable gate store fsync barrier failed ({type(exc).__name__})")
        if cleanup_errors:
            err.__suppress_context__ = True
            _attach_collected_cleanup_errors(err, cleanup_errors)
            raise err
        raise err from None


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Crash-durable atomic JSON write in path.parent (flush + file fsync + os.replace + parent-dir fsync;
    never uses /tmp)."""
    with _TmpPathCleanup() as tmp_cleanup:
        cleanup_errors: list[tuple[str, BaseException]] = []
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
            fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
            tmp_cleanup.path = Path(tmp_name)
            with _ClosingFD(fd, label="atomic write temp fd close", cleanup_errors=cleanup_errors):
                handle = os.fdopen(fd, "w", encoding="utf-8", closefd=False)
                with _ClosingHandle(
                    handle,
                    label="atomic write handle close",
                    cleanup_errors=cleanup_errors,
                ):
                    handle.write(text)
                    handle.flush()
                    os.fsync(fd)
            guard_entry = getattr(_ACTIVE_COMMIT_GUARD_TLS, "entry", None)
            commit_guard = (
                guard_entry[1]
                if (guard_entry is not None and guard_entry[0] == path and guard_entry[1] is not None)
                else None
            )
            if commit_guard is not None:
                replaced = False
                with commit_guard():
                    _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = True
                    os.replace(tmp_cleanup.path, path)
                    tmp_cleanup.path = None
                    replaced = True
                if not replaced:
                    raise GateRefused("durable gate store write commit guard suppressed replace failure")
            else:
                _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = True
                os.replace(tmp_cleanup.path, path)
                tmp_cleanup.path = None
            dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            with _ClosingFD(dir_fd, label="atomic write dir fd close", cleanup_errors=cleanup_errors):
                os.fsync(dir_fd)
        except _PolicyAuthorityRevoked:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed on any I/O or serialization error
            err = GateRefused(f"durable gate store write failed ({type(exc).__name__})")
            guard_cause = _commit_guard_exit_error(exc)
            if guard_cause is not None:
                if cleanup_errors:
                    err.__cause__ = guard_cause
                    err.__suppress_context__ = True
                    _attach_collected_cleanup_errors(err, cleanup_errors)
                    raise err
                raise err from guard_cause
            if cleanup_errors:
                err.__suppress_context__ = True
                _attach_collected_cleanup_errors(err, cleanup_errors)
                raise err
            raise err from None


def _record_to_dict(record: Record) -> dict[str, Any]:
    return {
        "record_id": record.record_id,
        "route_id": record.route_id,
        "version": record.version,
        "kind": record.kind,
        "scope": {
            "routes": sorted(record.scope.routes),
            "acts": sorted(record.scope.acts),
            "key_classes": sorted(record.scope.key_classes),
            "receivers": sorted(record.scope.receivers),
            "limits": [[k, v] for k, v in record.scope.limits],
            "expiry": record.scope.expiry,
        },
        "issued_at": record.issued_at,
        "expiry": record.expiry,
        "finding_hash": record.finding_hash,
        "ruling_id": record.ruling_id,
        "cleared_one_key_ids": list(record.cleared_one_key_ids),
        "signatures": [[k, s] for k, s in record.signatures],
        "base_version": record.base_version,
        "base_hash": record.base_hash,
        "signer_slot": record.signer_slot,
    }


def _record_from_dict(data: Any) -> Record:
    if not isinstance(data, Mapping):
        raise GateRefused("corrupt persisted gate record")
    sc_data = data.get("scope")
    if not isinstance(sc_data, Mapping):
        raise GateRefused("corrupt persisted gate scope")
    try:
        routes = frozenset(sc_data["routes"])
        acts = frozenset(sc_data["acts"])
        key_classes = frozenset(sc_data["key_classes"])
        receivers = frozenset(sc_data["receivers"])
        raw_limits = sc_data["limits"]
        if not isinstance(raw_limits, list) or not all(isinstance(item, list) and len(item) == 2 for item in raw_limits):
            raise GateRefused("corrupt persisted scope limits")
        limits = tuple((item[0], item[1]) for item in raw_limits)
        sc = Scope(routes=routes, acts=acts, key_classes=key_classes, receivers=receivers,
                   limits=limits, expiry=sc_data["expiry"])
        raw_sigs = data.get("signatures", [])
        if not isinstance(raw_sigs, list) or not all(isinstance(item, list) and len(item) == 2 for item in raw_sigs):
            raise GateRefused("corrupt persisted signatures")
        signatures = tuple((item[0], item[1]) for item in raw_sigs)
        raw_cleared = data.get("cleared_one_key_ids", [])
        if not isinstance(raw_cleared, list):
            raise GateRefused("corrupt persisted cleared list")
        record = Record(
            record_id=data["record_id"],
            route_id=data["route_id"],
            version=data["version"],
            kind=data["kind"],
            scope=sc,
            issued_at=data["issued_at"],
            expiry=data["expiry"],
            finding_hash=data["finding_hash"],
            ruling_id=data["ruling_id"],
            cleared_one_key_ids=tuple(raw_cleared),
            signatures=signatures,
            base_version=data.get("base_version"),
            base_hash=data.get("base_hash"),
            signer_slot=data.get("signer_slot"),
        )
    except GateRefused:
        raise
    except Exception as exc:  # noqa: BLE001
        raise GateRefused(f"corrupt persisted gate record ({type(exc).__name__})") from None
    if record_problems(record):
        raise GateRefused("persisted gate record failed validation")
    return record


class VersionStore:
    """The highest version seen per route, kept outside backups; it never moves backward.

    Fix round 1i/1j (R1H-M1 / K-H1 / R1I-H1 / R1I-M1, CD-N-47 / CD-P-2295 / CD-P-2300): a file-backed store must
    be explicitly initialized via init(), which writes a durable creation marker. Thereafter, a missing file (or a
    file lacking a valid creation marker or whose marker changed) counts as LOST and raises GateRefused (fail
    closed). Also binds FenceStore creation markers strictly by enforcer_id (never by path) and persists durable
    recovery_floors when init() runs against a committed head that already knows routes (CD-P-2300).
    """

    def __init__(self, path: Optional[Union[str, Path]] = None, *, exclusive_owner: bool = True) -> None:
        if not isinstance(exclusive_owner, bool):
            raise GateRefused("exclusive_owner must be a boolean")
        self._path: Optional[Path] = Path(path) if path is not None else None
        self._exclusive_owner: bool = exclusive_owner
        self._created_pid: int = os.getpid()
        self._owner_pid: Optional[int] = None
        self._owner_fd: Optional[int] = None
        self._owner_closer: Optional[_OneShotCloser] = None
        self._owner_acquiring: bool = False
        self._owner_releasing: bool = False
        self._closed: bool = False
        self._attached_verifier: Any = None
        if self._path is not None:
            _LIVE_OWNER_STORES.add(self)
        self._highest: dict[str, int] = {}
        self._fence_markers: dict[str, str] = {}
        self._recovery_floors: dict[str, int] = {}
        self._public_floors: dict[str, int] = {}
        self._head_floors: dict[str, int] = {}
        self._retired_floors: dict[str, int] = {}
        self._marker: Optional[str] = None
        self.down = False
        self._corrupt = False
        self._lost = False
        self._probe_error: Optional[str] = None
        self._ever_seen = False
        self._durability_uncertain = _marker_uncertain_on_disk(self._path)
        if self._path is not None:
            try:
                present = _path_present(self._path, "version store")
            except GateRefused as exc:
                self._probe_error = str(exc)
            else:
                if not present:
                    self._lost = True
                else:
                    # r1w-P4 / r1w-b: acquire exclusive single-owner lock when opening an existing
                    # store; propagate GateRefused on live contention ('already owned'), while recording a
                    # retryable I/O failure (e.g. EROFS/EACCES) in _probe_error so constructors still return
                    # and EXIT_ACTS + offline one-key stops stay open while value acts fail closed.
                    try:
                        self._ensure_owner_lock()
                    except _OwnerLockIOError as exc:
                        self._probe_error = str(exc)
                    else:
                        try:
                            versions, marker, fence_markers, recovery_floors, public_floors, head_floors, retired_floors = self._read_disk()
                            self._highest = versions
                            self._marker = marker
                            self._fence_markers = fence_markers
                            self._recovery_floors = recovery_floors
                            self._public_floors = public_floors
                            self._head_floors = head_floors
                            self._retired_floors = retired_floors
                            self._ever_seen = True
                        except GateRefused:
                            if self._probe_error is None:
                                self._corrupt = True

    def _check_owner_process(self) -> None:
        if self._closed:
            raise GateRefused("the version store handle is closed")
        if self._path is not None:
            cur_pid = os.getpid()
            if cur_pid != self._created_pid or (self._owner_pid is not None and cur_pid != self._owner_pid):
                raise GateRefused(
                    "the version store handle was inherited across fork(); child process must not use parent store handles"
                )

    def _ensure_owner_lock(self) -> None:
        self._check_owner_process()
        if self._path is not None and self._exclusive_owner and self._owner_fd is None:
            fork_acquired: Any = False
            fd: Optional[int] = None
            owner_closer: Optional[_OneShotCloser] = None
            owner_pid: Optional[int] = None
            acq_exc: Optional[BaseException] = None
            try:
                try:
                    fork_acquired = _FORK_LOCK.acquire(timeout=max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS)))
                    if not fork_acquired:
                        raise _OwnerLockIOError("store lock busy") from None
                    try:
                        self._owner_acquiring = True
                        self._check_owner_process()
                        if self._owner_fd is None:
                            try:
                                fd = _acquire_owner_lock(self._path, "version store")
                                owner_closer = _OneShotCloser(fd)
                                owner_pid = os.getpid()
                                if self._closed:
                                    raise GateRefused("the version store handle is closed")
                                self._owner_pid = owner_pid
                                self._owner_closer = owner_closer
                                self._owner_fd = fd
                            except BaseException as exc:
                                acq_exc = exc
                                raise
                            finally:
                                if fd is not None and (acq_exc is not None or self._owner_fd != fd):
                                    # r1bc / r1bd (M3) / restart-R1 (M4): retire authoritative slot
                                    # BEFORE disposal under persistent `eff_closer` so no disarm
                                    # fault can leave a stale `_owner_fd` targeting a closed fd.
                                    eff_closer = owner_closer if owner_closer is not None else _OneShotCloser(fd)
                                    owner_closer = eff_closer
                                    if self._owner_fd == fd and self._owner_closer is not eff_closer:
                                        try:
                                            object.__setattr__(self, "_owner_closer", eff_closer)
                                        except BaseException:
                                            pass
                                    disarm_exc: Optional[BaseException] = None
                                    try:
                                        if self._owner_fd == fd:
                                            try:
                                                self._owner_fd = None
                                            except BaseException as derr:
                                                try:
                                                    object.__setattr__(self, "_owner_fd", None)
                                                except BaseException:
                                                    pass
                                                if acq_exc is not None:
                                                    if isinstance(derr, (KeyboardInterrupt, SystemExit)) and isinstance(acq_exc, Exception):
                                                        disarm_exc = derr
                                                        raise
                                                    _attach_cleanup_exit_error(
                                                        acq_exc, derr, label="owner lock acquire rollback disarm"
                                                    )
                                                else:
                                                    disarm_exc = derr
                                                    raise
                                        if self._owner_fd != fd and self._owner_closer is eff_closer:
                                            try:
                                                self._owner_closer = None
                                            except BaseException:
                                                try:
                                                    object.__setattr__(self, "_owner_closer", None)
                                                except BaseException:
                                                    pass
                                        try:
                                            self._owner_pid = None
                                        except BaseException as perr:
                                            try:
                                                object.__setattr__(self, "_owner_pid", None)
                                            except BaseException:
                                                pass
                                            if acq_exc is not None:
                                                if isinstance(perr, (KeyboardInterrupt, SystemExit)) and isinstance(acq_exc, Exception):
                                                    disarm_exc = perr
                                                    raise
                                                _attach_cleanup_exit_error(
                                                    acq_exc, perr, label="owner lock acquire rollback disarm"
                                                )
                                            else:
                                                disarm_exc = perr
                                                raise
                                    finally:
                                        if self._owner_fd == fd:
                                            try:
                                                object.__setattr__(self, "_owner_fd", None)
                                            except BaseException:
                                                pass
                                        if self._owner_fd != fd and self._owner_closer is eff_closer:
                                            try:
                                                object.__setattr__(self, "_owner_closer", None)
                                            except BaseException:
                                                pass
                                        eff_primary = disarm_exc if disarm_exc is not None else acq_exc
                                        try:
                                            _release_owner_lock_closer(eff_closer, owner_pid)
                                        except (KeyboardInterrupt, SystemExit) as rel_ki:
                                            if eff_primary is not None and not isinstance(eff_primary, Exception):
                                                _attach_cleanup_exit_error(
                                                    eff_primary, rel_ki, label="owner lock acquire rollback"
                                                )
                                            else:
                                                raise
                                        except BaseException as rel_exc:
                                            if eff_primary is not None:
                                                _attach_cleanup_exit_error(
                                                    eff_primary, rel_exc, label="owner lock acquire rollback"
                                                )
                                            else:
                                                raise
                                        finally:
                                            if not eff_closer.attempted:
                                                _dispose_unattempted_closer(
                                                    eff_closer,
                                                    primary=eff_primary,
                                                    label="owner lock acquire rollback",
                                                    ignore_oserror_without_primary=True,
                                                )
                    finally:
                        self._owner_acquiring = False
                finally:
                    # restart-R1 (M1): non-premature `_FORK_LOCK` release.
                    if fork_acquired:
                        fork_acquired = _FORK_LOCK.release()
            finally:
                if fork_acquired:
                    fork_acquired = _FORK_LOCK.release()

    def close(self) -> None:
        """Release the single-owner flock synchronized with fork (only in the confirmed owning PID;
        never LOCK_UN from a forked child) and mark this handle closed. Skips _FORK_LOCK only when
        no acquisition is in flight, no owner fd is held, and no release is in flight on this
        handle (checked in that order so publication/release transitions cannot be missed). Uses a
        bounded `_FORK_LOCK` wait so an orphaned `_FORK_LOCK` fails closed within the deadline
        instead of hanging."""
        self._closed = True
        self._attached_verifier = None
        if not self._owner_acquiring and self._owner_fd is None and not self._owner_releasing:
            self._owner_pid = None
            return
        shared_deadline = getattr(_CLOSE_DEADLINE_TLS, "deadline", None)
        timeout = (
            max(0.0, shared_deadline - time.monotonic())
            if shared_deadline is not None
            else max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
        )
        _close_store_owner_bounded(
            self, clear_pid_when_none=True, timeout=timeout, raise_on_timeout=True
        )

    def __copy__(self) -> Any:
        raise GateRefused("version store handles cannot be copied or pickled")

    def __deepcopy__(self, _memo: Any) -> Any:
        raise GateRefused("version store handles cannot be copied or pickled")

    def __getstate__(self) -> Any:
        raise GateRefused("version store handles cannot be copied or pickled")

    def __enter__(self) -> "VersionStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        try:
            self.close()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as close_exc:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, close_exc, label="version store close __exit__")
                return False
            raise
        return False

    def __del__(self) -> None:
        if (
            not getattr(self, "_owner_acquiring", False)
            and getattr(self, "_owner_fd", None) is None
            and not getattr(self, "_owner_releasing", False)
        ):
            return
        timeout = min(0.1, max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS)))
        _close_store_owner_bounded(
            self, clear_pid_when_none=False, timeout=timeout, raise_on_timeout=False
        )

    @property
    def path(self) -> Optional[Path]:
        return self._path

    @property
    def marker(self) -> Optional[str]:
        return self._marker

    @property
    def probe_error(self) -> Optional[str]:
        """r1v-P1 / r1w-5: last retryable stat/read I/O error (None when absent or readable; heals on reload)."""
        return self._probe_error

    @property
    def durability_uncertain(self) -> bool:
        """M1 / r1s F2: True after any write failure (including by a peer handle via the same-dir
        .uncertain marker) until a real file + parent-dir fsync barrier succeeds."""
        return bool(self._durability_uncertain or _marker_uncertain_on_disk(self._path))

    @classmethod
    def init(cls, path: Union[str, Path], *, exclusive_owner: bool = True) -> "VersionStore":
        """Provision a brand-new durable VersionStore with a creation marker. Refuses to overwrite an existing file."""
        target = Path(path)
        with _store_file_lock(target):
            if _path_present(target, "version store"):
                raise GateRefused("version store already exists; refusing to re-initialize")
            marker = secrets.token_hex(32)
            payload = {
                "format": _STORE_FORMAT,
                "store": "version_store",
                "created": True,
                "marker": marker,
                "versions": {},
                "fence_markers": {},
                "recovery_floors": {},
                "public_floors": {},
                "head_floors": {},
                "retired_floors": {},
            }
            _atomic_write_json(target, payload)
            _clear_uncertain_on_disk(target)
        return cls(path=target, exclusive_owner=exclusive_owner)

    def _read_disk(self) -> tuple[dict[str, int], str, dict[str, str], dict[str, int], dict[str, int], dict[str, int], dict[str, int]]:
        self._check_owner_process()
        assert self._path is not None
        try:
            present = _path_present(self._path, "version store")
        except GateRefused as exc:
            self._probe_error = str(exc)
            raise
        if not present:
            self._probe_error = None
            self._lost = True
            raise GateRefused("the version store file is missing (lost or uninitialized)")
        try:
            self._ensure_owner_lock()
        except _OwnerLockIOError as exc:
            self._probe_error = str(exc)
            raise
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._probe_error = None
            self._lost = True
            raise GateRefused("the version store file is missing (lost or uninitialized)") from None
        except OSError as exc:
            err_name = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno is not None else "unknown"
            msg = f"version store read failed ({type(exc).__name__}, errno={err_name}, path={self._path.name})"
            self._probe_error = msg
            raise GateRefused(msg) from None
        except Exception as exc:  # noqa: BLE001 - e.g. UnicodeDecodeError is corrupt, not retryable I/O
            self._probe_error = None
            raise GateRefused(f"the version store cannot be read ({type(exc).__name__})") from None
        self._probe_error = None
        try:
            raw = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"the version store cannot be read ({type(exc).__name__})") from None
        if not isinstance(raw, dict):
            raise GateRefused("the version store is corrupt")
        if (raw.get("format") != _STORE_FORMAT or raw.get("store") != "version_store"
                or raw.get("created") is not True):
            raise GateRefused("the version store is missing a valid creation marker")
        marker = raw.get("marker")
        if not isinstance(marker, str) or not _STORE_MARKER.fullmatch(marker):
            raise GateRefused("the version store has an invalid creation marker")
        if self._marker is not None and marker != self._marker:
            self._corrupt = True
            raise GateRefused("the version store creation marker changed (store replaced)")
        raw_versions = raw.get("versions")
        raw_fm = raw.get("fence_markers", {})
        raw_rf = raw.get("recovery_floors", {})
        raw_pf = raw.get("public_floors", {})
        raw_hf = raw.get("head_floors", {})
        raw_ret = raw.get("retired_floors", {})
        if (not isinstance(raw_versions, dict) or not isinstance(raw_fm, dict)
                or not isinstance(raw_rf, dict) or not isinstance(raw_pf, dict)
                or not isinstance(raw_hf, dict) or not isinstance(raw_ret, dict)):
            raise GateRefused("the version store structure is corrupt")
        out: dict[str, int] = {}
        for k, v in raw_versions.items():
            if not isinstance(k, str) or not k or not _whole(v) or v < 0:
                raise GateRefused("the version store contains an invalid entry")
            out[k] = v
        fm: dict[str, str] = {}
        for k, v in raw_fm.items():
            if not isinstance(k, str) or not k or not isinstance(v, str) or not _STORE_MARKER.fullmatch(v):
                raise GateRefused("the version store contains an invalid fence marker binding")
            fm[k] = v
        rf: dict[str, int] = {}
        for k, v in raw_rf.items():
            if not isinstance(k, str) or not k or not _whole(v) or v < 1:
                raise GateRefused("the version store contains an invalid recovery floor")
            rf[k] = v
        pf: dict[str, int] = {}
        for k, v in raw_pf.items():
            if not isinstance(k, str) or not k or not _whole(v) or v < 1:
                raise GateRefused("the version store contains an invalid public floor")
            pf[k] = v
        hf: dict[str, int] = {}
        for k, v in raw_hf.items():
            if not isinstance(k, str) or not k or not _whole(v) or v < 1:
                raise GateRefused("the version store contains an invalid head floor")
            hf[k] = v
        ret_f: dict[str, int] = {}
        for k, v in raw_ret.items():
            if not isinstance(k, str) or not k or not _whole(v) or v < 1:
                raise GateRefused("the version store contains an invalid retired floor")
            ret_f[k] = v
        for k, own_v in self._highest.items():
            if out.get(k, 0) < own_v:
                self._corrupt = True
                raise GateRefused("the version store moved backward on disk (rollback or tamper)")
        for k, own_rf in self._recovery_floors.items():
            if rf.get(k, 0) < own_rf:
                self._corrupt = True
                raise GateRefused("the version store recovery floor moved backward on disk (rollback or tamper)")
        for k, own_pf in self._public_floors.items():
            if pf.get(k, 0) < own_pf:
                self._corrupt = True
                raise GateRefused("the version store public floor moved backward on disk (rollback or tamper)")
        for k, own_ret in self._retired_floors.items():
            if ret_f.get(k, 0) < own_ret:
                self._corrupt = True
                raise GateRefused("the version store retired floor moved backward on disk (rollback or tamper)")
        for k, own_hf in self._head_floors.items():
            # M-1: an active head_floor may disappear from disk ONLY when retired_floors[k] >= own_hf
            # AND versions[k] >= own_hf (authenticated route retirement). Any other drop is rollback/tamper.
            if k not in hf and ret_f.get(k, 0) >= own_hf and out.get(k, 0) >= own_hf:
                continue
            if hf.get(k, 0) < own_hf:
                self._corrupt = True
                raise GateRefused("the version store head floor moved backward on disk (rollback or tamper)")
        return out, marker, fm, rf, pf, hf, ret_f

    def _sync_from_disk(self) -> None:
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if self._path is not None:
            disk, marker, fm, rf, pf, hf, ret_f = self._read_disk()
            if self._marker is None:
                self._marker = marker
            self._ever_seen = True
            for k, v in disk.items():
                if v > self._highest.get(k, 0):
                    self._highest[k] = v
            self._fence_markers = fm
            for k, v in rf.items():
                if v > self._recovery_floors.get(k, 0):
                    self._recovery_floors[k] = v
            for k, v in pf.items():
                if v > self._public_floors.get(k, 0):
                    self._public_floors[k] = v
            for k, v in ret_f.items():
                if v > self._retired_floors.get(k, 0):
                    self._retired_floors[k] = v
            for k in list(self._head_floors):
                if k not in hf and self._retired_floors.get(k, 0) >= self._head_floors[k]:
                    del self._head_floors[k]
            for k, v in hf.items():
                if v > self._head_floors.get(k, 0) and v > self._retired_floors.get(k, 0):
                    self._head_floors[k] = v

    def check_readable(self) -> None:
        """Public readability / resync check (symmetric with FenceStore.check_readable)."""
        self._sync_from_disk()

    def _write_disk(self, versions: dict[str, int], fence_markers: dict[str, str],
                    recovery_floors: Optional[dict[str, int]] = None,
                    public_floors: Optional[dict[str, int]] = None,
                    head_floors: Optional[dict[str, int]] = None,
                    retired_floors: Optional[dict[str, int]] = None) -> None:
        assert self._path is not None and self._marker is not None
        payload = {
            "format": _STORE_FORMAT,
            "store": "version_store",
            "created": True,
            "marker": self._marker,
            "versions": dict(versions),
            "fence_markers": dict(fence_markers),
            "recovery_floors": dict(self._recovery_floors if recovery_floors is None else recovery_floors),
            "public_floors": dict(self._public_floors if public_floors is None else public_floors),
            "head_floors": dict(self._head_floors if head_floors is None else head_floors),
            "retired_floors": dict(self._retired_floors if retired_floors is None else retired_floors),
        }
        was_uncertain = bool(self._durability_uncertain or _marker_uncertain_on_disk(self._path))
        _mark_uncertain_on_disk(self._path)
        prev_attempted = getattr(_ACTIVE_COMMIT_GUARD_TLS, "replace_attempted", False)
        _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = False
        try:
            _atomic_write_json(self._path, payload)
            _clear_uncertain_on_disk(self._path)
            self._durability_uncertain = False
        except Exception as exc:
            self._durability_uncertain = True
            try:
                _mark_uncertain_on_disk(self._path)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
            raise
        except BaseException as exc:
            if not getattr(_ACTIVE_COMMIT_GUARD_TLS, "replace_attempted", False) and not was_uncertain:
                try:
                    _clear_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as clr_exc:  # noqa: BLE001 - fail closed if marker clear fails
                    _attach_cleanup_exit_error(exc, clr_exc, label="version store uncertain clear")
                    self._durability_uncertain = True
                    try:
                        _mark_uncertain_on_disk(self._path)
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                        _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
            else:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
            raise
        finally:
            _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = prev_attempted

    def ensure_durable(self) -> None:
        """M1 / L-2 / r1s F2: run a real file + parent-dir fsync barrier under the store lock so a retry (even
        after a crash/restart or from a peer handle) never acknowledges an already-replaced file as durable
        without a successful barrier."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if self._path is None:
            self._durability_uncertain = False
            return
        with _store_file_lock(self._path):
            self._sync_from_disk()
            try:
                _fsync_path_and_parent(self._path)
                _clear_uncertain_on_disk(self._path)
                self._durability_uncertain = False
            except Exception as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                    _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
                raise
            except BaseException as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
                raise

    def _finish_noop_if_uncertain(self) -> None:
        """Called inside _store_file_lock before an early no-op return; forces a real fsync barrier
        whenever this handle or a peer handle left durability uncertain (M1 / L-2 / r1s F2)."""
        if self._path is not None and (self._durability_uncertain or _marker_uncertain_on_disk(self._path)):
            try:
                _fsync_path_and_parent(self._path)
                _clear_uncertain_on_disk(self._path)
                self._durability_uncertain = False
            except Exception as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                    _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
                raise
            except BaseException as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="version store uncertain mark")
                raise

    def check_fence_marker(self, binding_key: str, fence_marker: str) -> None:
        if not isinstance(binding_key, str) or not binding_key:
            raise GateRefused("invalid fence marker binding key")
        if not isinstance(fence_marker, str) or not _STORE_MARKER.fullmatch(fence_marker):
            raise GateRefused("invalid fence creation marker")
        self._sync_from_disk()
        bound = self._fence_markers.get(binding_key)
        if bound is not None and bound != fence_marker:
            raise GateRefused("fence store creation marker mismatch in version store (fence store lost or replaced)")

    def bind_fence_marker(self, binding_key: str, fence_marker: str) -> None:
        self._check_owner_process()
        if not isinstance(binding_key, str) or not binding_key:
            raise GateRefused("invalid fence marker binding key")
        if not isinstance(fence_marker, str) or not _STORE_MARKER.fullmatch(fence_marker):
            raise GateRefused("invalid fence creation marker")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            bound = self._fence_markers.get(binding_key)
            if bound is not None and bound != fence_marker:
                raise GateRefused("fence store creation marker mismatch in version store (fence store lost or replaced)")
            if bound == fence_marker:
                self._finish_noop_if_uncertain()
                return
            updated_fm = dict(self._fence_markers)
            updated_fm[binding_key] = fence_marker
            if self._path is not None:
                self._write_disk(self._highest, updated_fm, self._recovery_floors, self._public_floors, self._head_floors)
            self._fence_markers = updated_fm

    def recovery_floor(self, route_id: str) -> int:
        self._sync_from_disk()
        return self._recovery_floors.get(route_id, 0)

    def record_recovery_floor(self, route_id: str, version: int) -> None:
        """CD-P-2300 (fix round 1j/1o/1p): durably record a committed-head or own-node public version observed
        after store init(), requiring a fresh two-key record strictly above `version` before the route can re-open."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(route_id, str) or not route_id or not _whole(version) or version < 1:
            raise GateRefused("invalid route or recovery floor version")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            current = self._recovery_floors.get(route_id, 0)
            if version <= current:
                self._finish_noop_if_uncertain()
                return
            updated_rf = dict(self._recovery_floors)
            updated_rf[route_id] = version
            if self._path is not None:
                self._write_disk(self._highest, self._fence_markers, updated_rf, self._public_floors, self._head_floors)
            self._recovery_floors = updated_rf

    def public_floor(self, route_id: str) -> int:
        """CD-P-2300 (fix round 1l; R1K-M1): highest own-node public-record version ever observed for `route_id`."""
        self._sync_from_disk()
        return self._public_floors.get(route_id, 0)

    def public_floors_snapshot(self) -> dict[str, int]:
        """Read-only snapshot of all durably observed own-node public-record floors."""
        self._sync_from_disk()
        return dict(self._public_floors)

    def record_public_floor(self, route_id: str, version: int) -> None:
        """CD-P-2300 (fix round 1l/1o/1p; R1K-M1): durably record the highest own-node public-record version
        observed for `route_id` so a public-floor rollback or stale answer never re-enables value acts."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(route_id, str) or not route_id or not _whole(version) or version < 1:
            raise GateRefused("invalid route or public floor version")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            current = self._public_floors.get(route_id, 0)
            if version <= current:
                self._finish_noop_if_uncertain()
                return
            updated_pf = dict(self._public_floors)
            updated_pf[route_id] = version
            if self._path is not None:
                self._write_disk(self._highest, self._fence_markers, self._recovery_floors, updated_pf, self._head_floors)
            self._public_floors = updated_pf

    def head_floor(self, route_id: str) -> int:
        """T-H1 (CD-P-2300): highest verified committed-head version ever observed for `route_id`."""
        self._sync_from_disk()
        return self._head_floors.get(route_id, 0)

    def head_floors_snapshot(self) -> dict[str, int]:
        """Read-only snapshot of all durably observed committed-head watermarks."""
        self._sync_from_disk()
        return dict(self._head_floors)

    def record_head_floor(self, route_id: str, version: int) -> None:
        """T-H1 (CD-P-2300): durably record a monotonic per-route committed-head watermark so a head rollback
        or route omission inside the freshness window never re-opens value acts across reads or restarts."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(route_id, str) or not route_id or not _whole(version) or version < 1:
            raise GateRefused("invalid route or head floor version")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            if version <= self._retired_floors.get(route_id, 0):
                self._finish_noop_if_uncertain()
                return
            current = self._head_floors.get(route_id, 0)
            if version <= current:
                self._finish_noop_if_uncertain()
                return
            updated_hf = dict(self._head_floors)
            updated_hf[route_id] = version
            if self._path is not None:
                self._write_disk(self._highest, self._fence_markers, self._recovery_floors, self._public_floors, updated_hf)
            self._head_floors = updated_hf

    def record_head_floors(self, updates: Mapping[str, int]) -> None:
        """H1 / M1 / r1p-L3 (CD-P-2300): durably record monotonic per-route committed-head watermarks for
        every valid (route_id, version >= 1) in `updates` via ONE locked read-modify-write and ONE atomic
        write. Malformed entries are skipped and logged without dropping valid updates; if durability is
        uncertain from a prior write failure, enforces a real file + parent-dir fsync barrier even when
        on-disk values already match."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(updates, Mapping):
            raise GateRefused("invalid head_floors updates mapping")
        valid: dict[str, int] = {}
        for route_id, version in updates.items():
            if not isinstance(route_id, str) or not route_id or not _whole(version) or version < 1:
                _LOG.warning(
                    "gate_rv invalid head_floors update skipped (route=%r, version=%r)",
                    route_id,
                    version,
                )
                continue
            if version > valid.get(route_id, 0):
                valid[route_id] = version
        if not valid and not self.durability_uncertain:
            return
        with _store_file_lock(self._path):
            self._sync_from_disk()
            updated_hf = dict(self._head_floors)
            changed = False
            for route_id, version in valid.items():
                if version <= self._retired_floors.get(route_id, 0):
                    continue
                if version > updated_hf.get(route_id, 0):
                    updated_hf[route_id] = version
                    changed = True
            if changed:
                if self._path is not None:
                    self._write_disk(
                        self._highest,
                        self._fence_markers,
                        self._recovery_floors,
                        self._public_floors,
                        updated_hf,
                    )
                self._head_floors = updated_hf
            else:
                self._finish_noop_if_uncertain()

    def retired_floor(self, route_id: str) -> int:
        """r1q M-1 (Option A): highest authenticated two-key route-retirement version recorded for `route_id`."""
        self._sync_from_disk()
        return self._retired_floors.get(route_id, 0)

    def retired_floors_snapshot(self) -> dict[str, int]:
        """r1q M-1 (Option A): read-only snapshot of all durably recorded route-retirement floors."""
        self._sync_from_disk()
        return dict(self._retired_floors)

    def retire_head_floor(self, route_id: str, retire_version: int) -> None:
        """r1q M-1 (Option A): atomically retire ONLY `route_id`'s active head watermark at `retire_version`
        (after GateVerifier has verified the published two-key route-retirement record on our own node).
        Raises `versions[route_id]` to `retire_version`, removes ONLY `route_id` from `head_floors`, records
        monotonic `retired_floors[route_id] = retire_version`, and NEVER lowers any sibling route's watermark."""
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(route_id, str) or not route_id or not _whole(retire_version) or retire_version < 1:
            raise GateRefused("invalid route or retirement version")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            if retire_version <= self._highest.get(route_id, 0):
                raise GateRefused("retirement version must be strictly above highest version seen")
            if retire_version <= self._retired_floors.get(route_id, 0):
                raise GateRefused("retirement version must be strictly above prior retired floor")
            if retire_version < self._head_floors.get(route_id, 0):
                raise GateRefused("retirement version cannot be below observed head watermark")
            updated_versions = dict(self._highest)
            updated_versions[route_id] = retire_version
            updated_hf = dict(self._head_floors)
            updated_hf.pop(route_id, None)
            updated_ret = dict(self._retired_floors)
            updated_ret[route_id] = retire_version
            if self._path is not None:
                self._write_disk(
                    updated_versions,
                    self._fence_markers,
                    self._recovery_floors,
                    self._public_floors,
                    updated_hf,
                    updated_ret,
                )
            self._highest = updated_versions
            self._head_floors = updated_hf
            self._retired_floors = updated_ret

    def highest(self, route_id: str) -> int:
        self._sync_from_disk()
        return self._highest.get(route_id, 0)

    def raise_to(self, route_id: str, version: int) -> None:
        self._check_owner_process()
        if self.down or self._corrupt or self._lost:
            raise GateRefused("the version store is not available")
        if not isinstance(route_id, str) or not route_id or not _whole(version) or version < 1:
            raise GateRefused("invalid route or version")
        with _store_file_lock(self._path):
            self._sync_from_disk()
            current = self._highest.get(route_id, 0)
            if version <= current:
                raise GateRefused("a version never moves backward")
            updated = dict(self._highest)
            updated[route_id] = version
            if self._path is not None:
                self._write_disk(updated, self._fence_markers, self._recovery_floors, self._public_floors, self._head_floors)
            self._highest = updated


def _sanitize_reconcile_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise GateRefused("corrupt reconcile log entry in local fence store")
    route_id = entry.get("route_id")
    if route_id is not None and (not isinstance(route_id, str) or not route_id):
        raise GateRefused("corrupt route_id in reconcile log entry")
    at = entry.get("at")
    if at is not None and not _finite(at):
        raise GateRefused("corrupt timestamp in reconcile log entry")
    cleaned: dict[str, Any] = {"route_id": route_id, "at": float(at) if at is not None else None}
    for key in ("applied_hashes", "head_hashes", "local_hashes"):
        if key not in entry and key != "applied_hashes":
            continue
        raw_list = entry.get(key)
        if not isinstance(raw_list, list) or not all(
                isinstance(item, str) and bool(_RECORD_HASH.fullmatch(item)) for item in raw_list):
            raise GateRefused(f"corrupt {key} in reconcile log entry")
        cleaned[key] = list(raw_list)
    return cleaned


class _StoreSaveLockLocalBusy(GateRefused):
    """Close-out P1-07: typed refusal raised ONLY when `_StoreSaveLock` times out on the
    per-store local admission RLock. Matched with `isinstance` in the save_route error handler
    so neither external `"store lock busy"`, orphaned-lock refusals, nor any unrelated
    `GateRefused("store lock local busy")` can take the local-busy exemption."""


class _StoreSaveLock:
    """Close-out P1-03 / P1-07 / P1-08 / P1-09: bounded local admission RLock around the main
    store file lock, sharing one `STORE_LOCK_TIMEOUT_SECONDS` deadline across admission + flock.

    Ownership comes solely from `FenceStore._save_admission` (a `threading.RLock`), whose C
    implementation records the owning thread atomically inside `acquire()` and rejects any
    non-owner release. There is no separate `_held` flag:
    - If the current thread already owns `_save_admission` at `__enter__` (re-entry or prior
      same-thread orphan), `__enter__` raises a non-exempt `GateRefused("store save lock orphaned")`
      without re-entering or releasing the existing hold, so callers latch `_fence_error`.
    - Cross-thread local contention within the shared deadline raises the typed
      `_StoreSaveLockLocalBusy("store lock local busy")` without touching the main flock.
    - `_release_all()` acts only when this thread owns `_save_admission`. It exits `self._file_lock`
      first, clears `self._file_lock` only AFTER `file_lock.__exit__` returns, and releases
      `_save_admission` last — never clearing a lock reference before releasing it and never
      releasing another thread's admission lock.
    - `__exit__` does not unpublish `self._file_lock` before delegating and uses single-line
      `try: return ...` to place post-`RESUME` instructions inside the exception table.

    Residual async-signal window (pure Python): an async signal at offset-0 `RESUME` of
    `_StoreSaveLock.__exit__` can still escape before `__exit__`'s `try:` table begins and leave
    the admission/flock held. That state stays strictly fail-closed: any unsaved stop freezes value
    acts store-wide (`_memory_denial`), cross-thread contenders fail within the bounded deadline,
    and a subsequent same-thread save raises non-exempt `"store save lock orphaned"`."""

    __slots__ = ("_store", "_file_lock")

    def __init__(self, store: "FenceStore") -> None:
        self._store = store
        self._file_lock: Optional[_StoreFileLock] = None

    def __enter__(self) -> None:
        if self._store._path is None:
            return
        admission = self._store._save_admission
        if admission._is_owned():
            raise GateRefused("store save lock orphaned") from None
        deadline = time.monotonic() + max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
        try:
            remaining_adm = max(0.0, deadline - time.monotonic())
            if not admission.acquire(timeout=remaining_adm):
                raise _StoreSaveLockLocalBusy("store lock local busy") from None
            remaining_flock = max(0.0, deadline - time.monotonic())
            file_lock = _store_file_lock(self._store._path, timeout=remaining_flock)
            self._file_lock = file_lock
            file_lock.__enter__()
        except BaseException:
            self._release_all()
            raise

    def _exit_guarded(self, _exc_type: Any, _exc: Any, _tb: Any) -> bool:
        try:
            file_lock = self._file_lock
            if file_lock is not None:
                res = bool(file_lock.__exit__(_exc_type, _exc, _tb))
                self._file_lock = None
                return res
            return False
        finally:
            self._release_all()

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> bool:
        try: return self._exit_guarded(_exc_type, _exc, _tb)
        finally:
            self._release_all()

    def _release_all(self) -> None:
        """Backstop release when the current thread owns `_save_admission`.

        Does nothing unless `admission._is_owned()` is True. Exits `self._file_lock` first,
        clears `self._file_lock` only after `__exit__` returns, and releases `_save_admission`
        last. May propagate `BaseException` if interrupted mid-release while leaving unclosed
        references intact for an outer `finally` backstop."""
        if self._store._path is None:
            return
        admission = self._store._save_admission
        if not admission._is_owned():
            return
        try:
            file_lock = self._file_lock
            if file_lock is not None:
                file_lock.__exit__(None, None, None)
                self._file_lock = None
        finally:
            if admission._is_owned():
                admission.release()


class FenceStore:
    """Fix round 1i (R1H-M1 / K-H1 / K-H2 / R1H-L1 / R1H-L2, CD-P-2295 / CD-P-2299..2302): durable local fence
    outside backups storing admitted one-key stops, spent stop hashes with two-key clearing record proofs,
    two-key revokes awaiting public-record readback (bound to signed record digest & cleared_one_key_ids),
    and the durable reconcile log written before applying stops.

    A file-backed FenceStore must be explicitly initialized via init(), which writes a creation marker.
    Thereafter, a missing file counts as LOST and raises GateRefused (fail closed).
    """

    def __init__(self, path: Optional[Union[str, Path]] = None, *, exclusive_owner: bool = True) -> None:
        if not isinstance(exclusive_owner, bool):
            raise GateRefused("exclusive_owner must be a boolean")
        self._path: Optional[Path] = Path(path) if path is not None else None
        self._exclusive_owner: bool = exclusive_owner
        self._created_pid: int = os.getpid()
        self._owner_pid: Optional[int] = None
        self._owner_fd: Optional[int] = None
        self._owner_closer: Optional[_OneShotCloser] = None
        self._owner_acquiring: bool = False
        self._owner_releasing: bool = False
        self._save_admission: Any = threading.RLock()
        self._closed: bool = False
        self._attached_verifier: Any = None
        if self._path is not None:
            _LIVE_OWNER_STORES.add(self)
        self.down = False
        self._corrupt = False
        self._lost = False
        self._probe_error: Optional[str] = None
        self._ever_seen = False
        self._durability_uncertain = _marker_uncertain_on_disk(self._path)
        self._marker: Optional[str] = None
        if self._path is None:
            self._marker = secrets.token_hex(32)
            self._data: dict[str, Any] = {
                "format": _STORE_FORMAT,
                "store": "fence_store",
                "created": True,
                "marker": self._marker,
                "version_marker": None,
                "enforcer_id": None,
                "routes": {},
                "retired_proofs": {},
                "retired_proofs_prev": {},
                "reconcile_log": [],
            }
            self._ever_seen = True
        else:
            self._data = {}
            try:
                present = _path_present(self._path, "local fence store")
            except GateRefused as exc:
                self._probe_error = str(exc)
            else:
                if not present:
                    self._lost = True
                else:
                    # r1w-P4 / r1w-b: acquire exclusive single-owner lock when opening an existing
                    # store; propagate GateRefused on live contention ('already owned'), while recording a
                    # retryable I/O failure (e.g. EROFS/EACCES) in _probe_error so constructors still return
                    # and EXIT_ACTS + offline one-key stops stay open while value acts fail closed.
                    try:
                        self._ensure_owner_lock()
                    except _OwnerLockIOError as exc:
                        self._probe_error = str(exc)
                    else:
                        try:
                            raw = self._read_raw()
                            self._marker = raw["marker"]
                            self._data = raw
                            self._ever_seen = True
                        except GateRefused:
                            if self._probe_error is None:
                                self._corrupt = True

    def _check_owner_process(self) -> None:
        if self._closed:
            raise GateRefused("the local fence store handle is closed")
        if self._path is not None:
            cur_pid = os.getpid()
            if cur_pid != self._created_pid or (self._owner_pid is not None and cur_pid != self._owner_pid):
                raise GateRefused(
                    "the local fence store handle was inherited across fork(); child process must not use parent store handles"
                )

    def _ensure_owner_lock(self) -> None:
        self._check_owner_process()
        if self._path is not None and self._exclusive_owner and self._owner_fd is None:
            fork_acquired: Any = False
            fd: Optional[int] = None
            owner_closer: Optional[_OneShotCloser] = None
            owner_pid: Optional[int] = None
            acq_exc: Optional[BaseException] = None
            try:
                try:
                    fork_acquired = _FORK_LOCK.acquire(timeout=max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS)))
                    if not fork_acquired:
                        raise _OwnerLockIOError("store lock busy") from None
                    try:
                        self._owner_acquiring = True
                        self._check_owner_process()
                        if self._owner_fd is None:
                            try:
                                fd = _acquire_owner_lock(self._path, "local fence store")
                                owner_closer = _OneShotCloser(fd)
                                owner_pid = os.getpid()
                                if self._closed:
                                    raise GateRefused("the local fence store handle is closed")
                                self._owner_pid = owner_pid
                                self._owner_closer = owner_closer
                                self._owner_fd = fd
                            except BaseException as exc:
                                acq_exc = exc
                                raise
                            finally:
                                if fd is not None and (acq_exc is not None or self._owner_fd != fd):
                                    # r1bc / r1bd (M3) / restart-R1 (M4): retire authoritative slot
                                    # BEFORE disposal under persistent `eff_closer` so no disarm
                                    # fault can leave a stale `_owner_fd` targeting a closed fd.
                                    eff_closer = owner_closer if owner_closer is not None else _OneShotCloser(fd)
                                    owner_closer = eff_closer
                                    if self._owner_fd == fd and self._owner_closer is not eff_closer:
                                        try:
                                            object.__setattr__(self, "_owner_closer", eff_closer)
                                        except BaseException:
                                            pass
                                    disarm_exc: Optional[BaseException] = None
                                    try:
                                        if self._owner_fd == fd:
                                            try:
                                                self._owner_fd = None
                                            except BaseException as derr:
                                                try:
                                                    object.__setattr__(self, "_owner_fd", None)
                                                except BaseException:
                                                    pass
                                                if acq_exc is not None:
                                                    if isinstance(derr, (KeyboardInterrupt, SystemExit)) and isinstance(acq_exc, Exception):
                                                        disarm_exc = derr
                                                        raise
                                                    _attach_cleanup_exit_error(
                                                        acq_exc, derr, label="owner lock acquire rollback disarm"
                                                    )
                                                else:
                                                    disarm_exc = derr
                                                    raise
                                        if self._owner_fd != fd and self._owner_closer is eff_closer:
                                            try:
                                                self._owner_closer = None
                                            except BaseException:
                                                try:
                                                    object.__setattr__(self, "_owner_closer", None)
                                                except BaseException:
                                                    pass
                                        try:
                                            self._owner_pid = None
                                        except BaseException as perr:
                                            try:
                                                object.__setattr__(self, "_owner_pid", None)
                                            except BaseException:
                                                pass
                                            if acq_exc is not None:
                                                if isinstance(perr, (KeyboardInterrupt, SystemExit)) and isinstance(acq_exc, Exception):
                                                    disarm_exc = perr
                                                    raise
                                                _attach_cleanup_exit_error(
                                                    acq_exc, perr, label="owner lock acquire rollback disarm"
                                                )
                                            else:
                                                disarm_exc = perr
                                                raise
                                    finally:
                                        if self._owner_fd == fd:
                                            try:
                                                object.__setattr__(self, "_owner_fd", None)
                                            except BaseException:
                                                pass
                                        if self._owner_fd != fd and self._owner_closer is eff_closer:
                                            try:
                                                object.__setattr__(self, "_owner_closer", None)
                                            except BaseException:
                                                pass
                                        eff_primary = disarm_exc if disarm_exc is not None else acq_exc
                                        try:
                                            _release_owner_lock_closer(eff_closer, owner_pid)
                                        except (KeyboardInterrupt, SystemExit) as rel_ki:
                                            if eff_primary is not None and not isinstance(eff_primary, Exception):
                                                _attach_cleanup_exit_error(
                                                    eff_primary, rel_ki, label="owner lock acquire rollback"
                                                )
                                            else:
                                                raise
                                        except BaseException as rel_exc:
                                            if eff_primary is not None:
                                                _attach_cleanup_exit_error(
                                                    eff_primary, rel_exc, label="owner lock acquire rollback"
                                                )
                                            else:
                                                raise
                                        finally:
                                            if not eff_closer.attempted:
                                                _dispose_unattempted_closer(
                                                    eff_closer,
                                                    primary=eff_primary,
                                                    label="owner lock acquire rollback",
                                                    ignore_oserror_without_primary=True,
                                                )
                    finally:
                        self._owner_acquiring = False
                finally:
                    # restart-R1 (M1): non-premature `_FORK_LOCK` release.
                    if fork_acquired:
                        fork_acquired = _FORK_LOCK.release()
            finally:
                if fork_acquired:
                    fork_acquired = _FORK_LOCK.release()

    def close(self) -> None:
        """Release the single-owner flock synchronized with fork (only in the confirmed owning PID;
        never LOCK_UN from a forked child) and mark this handle closed. Skips _FORK_LOCK only when
        no acquisition is in flight, no owner fd is held, and no release is in flight on this
        handle (checked in that order so publication/release transitions cannot be missed). Uses a
        bounded `_FORK_LOCK` wait so an orphaned `_FORK_LOCK` fails closed within the deadline
        instead of hanging."""
        self._closed = True
        self._attached_verifier = None
        if not self._owner_acquiring and self._owner_fd is None and not self._owner_releasing:
            self._owner_pid = None
            return
        shared_deadline = getattr(_CLOSE_DEADLINE_TLS, "deadline", None)
        timeout = (
            max(0.0, shared_deadline - time.monotonic())
            if shared_deadline is not None
            else max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
        )
        _close_store_owner_bounded(
            self, clear_pid_when_none=True, timeout=timeout, raise_on_timeout=True
        )

    def __copy__(self) -> Any:
        raise GateRefused("local fence store handles cannot be copied or pickled")

    def __deepcopy__(self, _memo: Any) -> Any:
        raise GateRefused("local fence store handles cannot be copied or pickled")

    def __getstate__(self) -> Any:
        raise GateRefused("local fence store handles cannot be copied or pickled")

    def __enter__(self) -> "FenceStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        try:
            self.close()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as close_exc:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, close_exc, label="fence store close __exit__")
                return False
            raise
        return False

    def __del__(self) -> None:
        if (
            not getattr(self, "_owner_acquiring", False)
            and getattr(self, "_owner_fd", None) is None
            and not getattr(self, "_owner_releasing", False)
        ):
            return
        timeout = min(0.1, max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS)))
        _close_store_owner_bounded(
            self, clear_pid_when_none=False, timeout=timeout, raise_on_timeout=False
        )

    @property
    def path(self) -> Optional[Path]:
        return self._path

    @property
    def marker(self) -> Optional[str]:
        return self._marker

    @property
    def probe_error(self) -> Optional[str]:
        """r1v-P1 / r1w-5: last retryable stat/read I/O error (None when absent or readable; heals on reload)."""
        return self._probe_error

    @property
    def durability_uncertain(self) -> bool:
        """M1 / r1s F2: True after any write failure (including by a peer handle via the same-dir
        .uncertain marker) until a real file + parent-dir fsync barrier succeeds."""
        return bool(self._durability_uncertain or _marker_uncertain_on_disk(self._path))

    def _write_raw(self, payload: Mapping[str, Any]) -> None:
        assert self._path is not None
        was_uncertain = bool(self._durability_uncertain or _marker_uncertain_on_disk(self._path))
        _mark_uncertain_on_disk(self._path)
        prev_attempted = getattr(_ACTIVE_COMMIT_GUARD_TLS, "replace_attempted", False)
        _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = False
        try:
            _atomic_write_json(self._path, payload)
            _clear_uncertain_on_disk(self._path)
            self._durability_uncertain = False
        except _PolicyAuthorityRevoked as rev_exc:
            if not was_uncertain:
                try:
                    _clear_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as clr_exc:  # noqa: BLE001 - fail closed if marker clear fails
                    _attach_cleanup_exit_error(rev_exc, clr_exc, label="fence store uncertain clear")
                    self._durability_uncertain = True
                    try:
                        _mark_uncertain_on_disk(self._path)
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except BaseException as mark_exc:  # noqa: BLE001 - preserve revocation
                        _attach_cleanup_exit_error(rev_exc, mark_exc, label="fence store uncertain mark")
            raise
        except Exception as exc:
            self._durability_uncertain = True
            try:
                _mark_uncertain_on_disk(self._path)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
            raise
        except BaseException as exc:
            if not getattr(_ACTIVE_COMMIT_GUARD_TLS, "replace_attempted", False) and not was_uncertain:
                try:
                    _clear_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as clr_exc:  # noqa: BLE001 - fail closed if marker clear fails
                    _attach_cleanup_exit_error(exc, clr_exc, label="fence store uncertain clear")
                    self._durability_uncertain = True
                    try:
                        _mark_uncertain_on_disk(self._path)
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                        _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
            else:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
            raise
        finally:
            _ACTIVE_COMMIT_GUARD_TLS.replace_attempted = prev_attempted

    def ensure_durable(self) -> None:
        """M1 / L-2 / r1s F2: run a real file + parent-dir fsync barrier under the store lock."""
        self._check_owner_process()
        if self._path is None:
            self._durability_uncertain = False
            return
        with _StoreSaveLock(self):
            self._read_raw()
            try:
                _fsync_path_and_parent(self._path)
                _clear_uncertain_on_disk(self._path)
                self._durability_uncertain = False
            except Exception as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                    _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
                raise
            except BaseException as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
                raise

    def _finish_noop_if_uncertain(self) -> None:
        if self._path is not None and (self._durability_uncertain or _marker_uncertain_on_disk(self._path)):
            try:
                _fsync_path_and_parent(self._path)
                _clear_uncertain_on_disk(self._path)
                self._durability_uncertain = False
            except Exception as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve primary error
                    _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
                raise
            except BaseException as exc:
                self._durability_uncertain = True
                try:
                    _mark_uncertain_on_disk(self._path)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as mark_exc:  # noqa: BLE001 - preserve interrupt
                    _attach_cleanup_exit_error(exc, mark_exc, label="fence store uncertain mark")
                raise

    def append_stop_journal(self, record: Record, *, base_known: bool) -> bool:
        """r1q Decision 2 / r1r M-1 / r1s L3: append an unsaved one-key stop to a separate-lock fsynced
        same-directory side journal so an immediate crash before caller retry never loses the stop (never
        takes the main store lock `_store_file_lock(self._path)`). Truncates an unparsable unterminated
        torn tail before appending, inserts a separating newline if a prior crash left a syntactically
        complete JSON line missing only its trailing newline, and deduplicates identical complete entries
        so repeated retries never grow the journal without bound."""
        self._check_owner_process()
        if self._path is None:
            return False
        jpath = _stop_journal_path(self._path)
        digest = record_hash(record)
        base_known_bool = bool(base_known)
        line_bytes_no_nl = json.dumps(
            {
                "record": _record_to_dict(record),
                "record_hash": digest,
                "base_known": base_known_bool,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        line = line_bytes_no_nl + b"\n"

        def _classify_journal_entry(raw_trimmed: bytes, obj: Any) -> tuple[bool, bool]:
            if raw_trimmed == line_bytes_no_nl:
                return True, False
            if not isinstance(obj, Mapping):
                return False, False
            try:
                canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
                if canon == line_bytes_no_nl:
                    return True, False
            except (TypeError, ValueError):
                pass
            same_digest = obj.get("record_hash") == digest
            if not same_digest:
                try:
                    if record_hash(_record_from_dict(obj.get("record"))) == digest:
                        same_digest = True
                except Exception:  # noqa: BLE001
                    pass
            return False, same_digest

        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with _store_file_lock(jpath):
                try:
                    prefix = b""
                    already_present = False
                    mismatch_seen = False
                    if _journal_present(jpath):
                        existing = jpath.read_bytes()
                        complete_part = existing
                        if existing and not existing.endswith(b"\n"):
                            last_nl = existing.rfind(b"\n")
                            tail = existing[last_nl + 1 :].strip()
                            complete_part = existing[: last_nl + 1] if last_nl >= 0 else b""
                            tail_obj = None
                            tail_torn = False
                            if tail:
                                try:
                                    tail_obj = json.loads(tail.decode("utf-8"))
                                except (UnicodeDecodeError, ValueError):
                                    tail_torn = True
                            if tail_torn or not tail:
                                trunc_len = last_nl + 1 if last_nl >= 0 else 0
                                tfd = os.open(str(jpath), os.O_WRONLY, 0o600)
                                with _ClosingFD(tfd, label="stop journal truncate fd close"):
                                    os.ftruncate(tfd, trunc_len)
                                    os.fsync(tfd)
                                if tail_torn:
                                    _LOG.warning(
                                        "gate_rv truncated torn final line in stop side journal %s before append",
                                        jpath.name,
                                    )
                            else:
                                # r1s L3 / r1t T4: syntactically complete JSON tail missing only its trailing '\n'
                                # (crash 1 byte before newline) must never fuse with the next append; dedup only on
                                # full signed envelope equality (including signatures and base_known).
                                prefix = b"\n"
                                is_exact, is_mismatch = _classify_journal_entry(tail, tail_obj)
                                if is_exact:
                                    already_present = True
                                elif is_mismatch:
                                    mismatch_seen = True
                        if not already_present and complete_part:
                            for raw_line in complete_part.split(b"\n"):
                                trimmed = raw_line.strip()
                                if not trimmed:
                                    continue
                                if trimmed == line_bytes_no_nl:
                                    already_present = True
                                    break
                                try:
                                    item = json.loads(trimmed.decode("utf-8"))
                                except (UnicodeDecodeError, ValueError):
                                    continue
                                is_exact, is_mismatch = _classify_journal_entry(trimmed, item)
                                if is_exact:
                                    already_present = True
                                    break
                                if is_mismatch:
                                    mismatch_seen = True
                    if mismatch_seen:
                        _LOG.warning(
                            "gate_rv stop side journal envelope mismatch in %s; appending authentic stop (route=%s)",
                            jpath.name,
                            record.route_id,
                        )
                    to_write = prefix if already_present else (prefix + line)
                    fd = os.open(str(jpath), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
                    with _ClosingFD(fd, label="stop journal append fd close"):
                        if to_write:
                            view = memoryview(to_write)
                            written = 0
                            while written < len(view):
                                n = os.write(fd, view[written:])
                                if n <= 0:
                                    raise OSError("short zero-byte write to stop side journal")
                                written += n
                        os.fsync(fd)
                    dir_fd = os.open(str(self._path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    with _ClosingFD(dir_fd, label="stop journal dir fd close"):
                        os.fsync(dir_fd)
                    return True
                except Exception as exc:  # noqa: BLE001 - preserve real I/O error before lock wrapper
                    _LOG.error(
                        "gate_rv side stop journal write failed (route=%s, digest=%s, %s)",
                        record.route_id,
                        digest,
                        _format_safe_io_error(exc, jpath.name, allow_pathless_msg=True),
                    )
                    return False
        except Exception as exc:  # noqa: BLE001 - caller rule still requires re-send until persisted=True
            _LOG.error(
                "gate_rv side stop journal write failed (route=%s, digest=%s, %s)",
                record.route_id,
                digest,
                _format_safe_io_error(exc, jpath.name, allow_pathless_msg=True),
            )
            return False

    def _read_stop_journal_unlocked(self, jpath: Path) -> list[tuple[Record, str, bool]]:
        if not _journal_present(jpath):
            return []
        try:
            raw = jpath.read_bytes()
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"the stop side journal cannot be read ({type(exc).__name__})") from None
        if not raw:
            return []
        has_trailing_nl = raw.endswith(b"\n")
        parts = raw.split(b"\n")
        if has_trailing_nl:
            line_items = [(chunk, True) for chunk in parts[:-1]]
        else:
            line_items = [(chunk, True) for chunk in parts[:-1]] + [(parts[-1], False)]
        entries: list[tuple[Record, str, bool]] = []
        last_idx = len(line_items) - 1
        for idx, (raw_bytes, has_nl) in enumerate(line_items):
            trimmed = raw_bytes.strip()
            if not trimmed:
                continue
            try:
                line = trimmed.decode("utf-8")
                item = json.loads(line)
            except (UnicodeDecodeError, ValueError) as exc:
                # r1r M-1: tolerate (log and drop) ONLY a torn (half-written, lacking trailing
                # newline) final line that fails to parse; any earlier or newline-terminated bad line
                # still refuses fail-closed.
                if idx == last_idx and not has_nl:
                    _LOG.warning(
                        "gate_rv ignoring torn final line in stop side journal %s (%s: %s)",
                        jpath.name,
                        type(exc).__name__,
                        exc,
                    )
                    continue
                raise GateRefused(f"the stop side journal is corrupt ({type(exc).__name__})") from None
            if not isinstance(item, Mapping):
                raise GateRefused("corrupt entry in stop side journal")
            base_known = item.get("base_known")
            if not isinstance(base_known, bool):
                raise GateRefused("corrupt base_known flag in stop side journal")
            rec = _record_from_dict(item.get("record"))
            digest = item.get("record_hash")
            if (rec.kind not in ONE_KEY_KINDS
                    or not isinstance(digest, str)
                    or not _RECORD_HASH.fullmatch(digest)
                    or record_hash(rec) != digest):
                raise GateRefused("stop side journal record hash or kind mismatch")
            entries.append((rec, digest, base_known))
        return entries

    def load_stop_journal(self) -> list[tuple[Record, str, bool]]:
        """r1q Decision 2 / r1u-5: read and validate all signed stops recorded in the same-directory side journal."""
        self._check_owner_process()
        if self._path is None:
            return []
        jpath = _stop_journal_path(self._path)
        if not _journal_present(jpath):
            return []
        with _store_file_lock(jpath):
            return self._read_stop_journal_unlocked(jpath)

    def compact_stop_journal(
        self,
        *,
        verified_spent_by_route: Mapping[str, Iterable[str]],
        verified_spent_proofs_by_route: Optional[Mapping[str, Mapping[str, Record]]] = None,
        authority_check: Optional[Callable[[], bool]] = None,
        commit_guard: Optional[Callable[[], Any]] = None,
    ) -> None:
        """r1q Decision 2 / r1u-5 / r1w-b / r1x / r1as / r1at (M1/M2/R1-L2): under main store lock ->
        journal lock ordering, drop side-journal entries already durably present in the main
        FenceStore (active in fence with an equal parsed Record and equal-or-stronger base_known,
        or recorded in spent AND explicitly present in `verified_spent_by_route` with matching disk
        proof when `verified_spent_proofs_by_route` is supplied and live `authority_check()` /
        `commit_guard()` holds through unlink/`os.replace`) and unlink if empty. Explicit
        readback-verified evidence is REQUIRED; raw disk spent or key-only disk fence entries never
        authorize compaction."""
        self._check_owner_process()
        if not isinstance(verified_spent_by_route, Mapping):
            raise GateRefused("compact_stop_journal requires explicit verified_spent_by_route mapping")
        if verified_spent_proofs_by_route is not None and not isinstance(
            verified_spent_proofs_by_route, Mapping
        ):
            raise GateRefused("compact_stop_journal verified_spent_proofs_by_route must be a mapping")
        if authority_check is not None and not callable(authority_check):
            raise GateRefused("compact_stop_journal authority_check must be callable")
        if commit_guard is not None and not callable(commit_guard):
            raise GateRefused("compact_stop_journal commit_guard must be callable")
        if authority_check is not None and commit_guard is None:
            raise GateRefused(
                "compact_stop_journal: commit_guard_required: revocable authority_check requires "
                "a commit_guard context manager for mutual exclusion with the commit"
            )
        if self._path is None:
            return
        jpath = _stop_journal_path(self._path)
        if not _journal_present(jpath):
            return
        active_commit_guard: Optional[Callable[[], Any]] = (
            (lambda: _checked_commit_guard(commit_guard, authority_check))
            if commit_guard is not None
            else None
        )
        with _StoreSaveLock(self):
            if not _journal_present(jpath):
                return
            raw = self._read_raw()
            routes = raw.get("routes", {})
            spent_auth_ok = authority_check is None or bool(authority_check())
            fence_persisted: dict[str, dict[str, tuple[Record, bool]]] = {}
            spent_persisted: dict[str, set[str]] = {}
            for r_id, entry in routes.items():
                if isinstance(entry, Mapping):
                    f_records: dict[str, tuple[Record, bool]] = {}
                    raw_fence_map = entry.get("fence")
                    if isinstance(raw_fence_map, Mapping):
                        # r1at (M2): a disk fence key counts as a durable duplicate ONLY when its
                        # parsed Record equals the journal Record (including signatures) and its
                        # base_known is equal or stronger; corrupt or conflicting disk entries
                        # never authorize compacting away unmatched valid journal evidence.
                        for f_digest, f_item in raw_fence_map.items():
                            if (
                                not isinstance(f_digest, str)
                                or not _RECORD_HASH.fullmatch(f_digest)
                                or not isinstance(f_item, Mapping)
                                or not isinstance(f_item.get("base_known"), bool)
                            ):
                                continue
                            try:
                                disk_f_rec = _record_from_dict(f_item.get("record"))
                            except Exception:  # noqa: BLE001 - corrupt disk record never drops journal copy
                                continue
                            if (
                                disk_f_rec.route_id != r_id
                                or disk_f_rec.kind not in ONE_KEY_KINDS
                                or record_hash(disk_f_rec) != f_digest
                            ):
                                continue
                            f_records[f_digest] = (disk_f_rec, f_item["base_known"])
                    fence_persisted[r_id] = f_records
                    s_hashes: set[str] = set()
                    if isinstance(entry.get("spent"), list) and spent_auth_ok:
                        raw_allowed = verified_spent_by_route.get(r_id, ())
                        if isinstance(raw_allowed, (str, bytes, bytearray, memoryview)):
                            raise GateRefused(
                                "compact_stop_journal verified_spent_by_route entry must be an iterable of digests"
                            )
                        try:
                            allowed_spent = set(raw_allowed)
                        except TypeError:
                            raise GateRefused(
                                "compact_stop_journal verified_spent_by_route entry must be an iterable of digests"
                            ) from None
                        proof_map = (
                            verified_spent_proofs_by_route.get(r_id)
                            if verified_spent_proofs_by_route is not None
                            else None
                        )
                        raw_disk_proofs = (
                            entry.get("spent_proofs")
                            if isinstance(entry.get("spent_proofs"), Mapping)
                            else {}
                        )
                        for d in entry["spent"]:
                            if d not in allowed_spent:
                                continue
                            if verified_spent_proofs_by_route is not None:
                                if not isinstance(proof_map, Mapping) or d not in proof_map:
                                    continue
                                disk_p_raw = raw_disk_proofs.get(d)
                                if not isinstance(disk_p_raw, Mapping):
                                    continue
                                try:
                                    disk_p_rec = _record_from_dict(disk_p_raw)
                                except Exception:  # noqa: BLE001 - corrupt disk proof never authorizes compaction
                                    continue
                                if disk_p_rec != proof_map[d]:
                                    continue
                            s_hashes.add(d)
                    spent_persisted[r_id] = s_hashes
            with _store_file_lock(jpath):
                if not _journal_present(jpath):
                    return
                if authority_check is not None and not authority_check():
                    spent_auth_ok = False
                    spent_persisted = {}
                entries = self._read_stop_journal_unlocked(jpath)

                def _compute_remaining(
                    use_spent: bool,
                ) -> tuple[list[tuple[Record, str, bool]], bool]:
                    rem: list[tuple[Record, str, bool]] = []
                    dropped_by_spent = False
                    for rec, digest, bk in entries:
                        disk_fence_entry = fence_persisted.get(rec.route_id, {}).get(digest)
                        if (
                            disk_fence_entry is not None
                            and disk_fence_entry[0] == rec
                            and (not bk or disk_fence_entry[1])
                        ):
                            continue
                        if use_spent and digest in spent_persisted.get(rec.route_id, ()):
                            dropped_by_spent = True
                            continue
                        rem.append((rec, digest, bk))
                    return rem, dropped_by_spent

                remaining, used_spent_authority = _compute_remaining(spent_auth_ok)
                if used_spent_authority and authority_check is not None and not authority_check():
                    remaining, used_spent_authority = _compute_remaining(False)
                if not remaining:
                    unlink_cleanup_errors: list[tuple[str, BaseException]] = []
                    try:
                        if used_spent_authority and active_commit_guard is not None:
                            try:
                                unlinked = False
                                with active_commit_guard():
                                    jpath.unlink(missing_ok=True)
                                    unlinked = True
                                if not unlinked:
                                    raise GateRefused("stop side journal unlink guard suppressed failure")
                            except _PolicyAuthorityRevoked as rev_exc:
                                exit_err = _commit_guard_exit_error(rev_exc)
                                if exit_err is not None:
                                    _LOG.warning(
                                        "gate_rv commit guard exit failed during revoked stop journal unlink (%s)",
                                        type(exit_err).__name__,
                                    )
                                return
                        else:
                            jpath.unlink(missing_ok=True)
                        dir_fd = os.open(str(self._path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                        with _ClosingFD(
                            dir_fd,
                            label="stop journal unlink dir fd close",
                            cleanup_errors=unlink_cleanup_errors,
                        ):
                            os.fsync(dir_fd)
                    except Exception as exc:  # noqa: BLE001
                        safe_detail = _format_safe_io_error(exc, jpath.name)
                        _LOG.error(
                            "gate_rv side stop journal compaction unlink failed (%s)",
                            safe_detail,
                        )
                        err = GateRefused(
                            f"stop side journal compaction unlink failed ({safe_detail})"
                        )
                        guard_cause = _commit_guard_exit_error(exc)
                        if guard_cause is not None:
                            if unlink_cleanup_errors:
                                err.__cause__ = guard_cause
                                err.__suppress_context__ = True
                                _attach_collected_cleanup_errors(err, unlink_cleanup_errors)
                                raise err
                            raise err from guard_cause
                        if unlink_cleanup_errors:
                            err.__suppress_context__ = True
                            _attach_collected_cleanup_errors(err, unlink_cleanup_errors)
                            raise err
                        raise err from None
                    return
                with _TmpPathCleanup() as tmp_cleanup:
                    rewrite_cleanup_errors: list[tuple[str, BaseException]] = []
                    try:
                        fd, tmp_name = tempfile.mkstemp(dir=str(self._path.parent), prefix=f".{jpath.name}.", suffix=".tmp")
                        tmp_cleanup.path = Path(tmp_name)
                        with _ClosingFD(
                            fd,
                            label="stop journal rewrite temp fd close",
                            cleanup_errors=rewrite_cleanup_errors,
                        ):
                            handle = os.fdopen(fd, "w", encoding="utf-8", closefd=False)
                            with _ClosingHandle(
                                handle,
                                label="stop journal rewrite handle close",
                                cleanup_errors=rewrite_cleanup_errors,
                            ):
                                for rec, digest, bk in remaining:
                                    handle.write(
                                        json.dumps(
                                            {
                                                "record": _record_to_dict(rec),
                                                "record_hash": digest,
                                                "base_known": bool(bk),
                                            },
                                            sort_keys=True,
                                            separators=(",", ":"),
                                            allow_nan=False,
                                        )
                                        + "\n"
                                    )
                                handle.flush()
                                os.fsync(fd)
                        if used_spent_authority and active_commit_guard is not None:
                            try:
                                replaced = False
                                with active_commit_guard():
                                    os.replace(tmp_cleanup.path, jpath)
                                    tmp_cleanup.path = None
                                    replaced = True
                                if not replaced:
                                    raise GateRefused("stop side journal replace guard suppressed failure")
                            except _PolicyAuthorityRevoked as rev_exc:
                                if tmp_cleanup.path is not None:
                                    try:
                                        tmp_cleanup.path.unlink(missing_ok=True)
                                    except (KeyboardInterrupt, SystemExit):
                                        raise
                                    except BaseException:  # noqa: BLE001 - best-effort cleanup on revocation
                                        pass
                                    tmp_cleanup.path = None
                                exit_err = _commit_guard_exit_error(rev_exc)
                                if exit_err is not None:
                                    _LOG.warning(
                                        "gate_rv commit guard exit failed during revoked stop journal rewrite (%s)",
                                        type(exit_err).__name__,
                                    )
                                return
                        else:
                            os.replace(tmp_cleanup.path, jpath)
                            tmp_cleanup.path = None
                        dir_fd = os.open(str(self._path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                        with _ClosingFD(
                            dir_fd,
                            label="stop journal rewrite dir fd close",
                            cleanup_errors=rewrite_cleanup_errors,
                        ):
                            os.fsync(dir_fd)
                    except Exception as exc:  # noqa: BLE001
                        safe_detail = _format_safe_io_error(exc, jpath.name)
                        _LOG.error(
                            "gate_rv side stop journal compaction write failed (%s)",
                            safe_detail,
                        )
                        err = GateRefused(
                            f"stop side journal compaction write failed ({safe_detail})"
                        )
                        guard_cause = _commit_guard_exit_error(exc)
                        if guard_cause is not None:
                            if rewrite_cleanup_errors:
                                err.__cause__ = guard_cause
                                err.__suppress_context__ = True
                                _attach_collected_cleanup_errors(err, rewrite_cleanup_errors)
                                raise err
                            raise err from guard_cause
                        if rewrite_cleanup_errors:
                            err.__suppress_context__ = True
                            _attach_collected_cleanup_errors(err, rewrite_cleanup_errors)
                            raise err
                        raise err from None

    @property
    def version_marker(self) -> Optional[str]:
        """Read-only accessor for the currently bound VersionStore creation marker (None if unbound)."""
        raw = self._read_raw()
        vm = raw.get("version_marker")
        return vm if isinstance(vm, str) else None

    @classmethod
    def init(cls, path: Union[str, Path], *, exclusive_owner: bool = True) -> "FenceStore":
        """Provision a brand-new durable FenceStore with a creation marker. Refuses to overwrite an existing file."""
        target = Path(path)
        with _store_file_lock(target):
            if _path_present(target, "local fence store"):
                raise GateRefused("local fence store already exists; refusing to re-initialize")
            marker = secrets.token_hex(32)
            payload = {
                "format": _STORE_FORMAT,
                "store": "fence_store",
                "created": True,
                "marker": marker,
                "version_marker": None,
                "enforcer_id": None,
                "routes": {},
                "retired_proofs": {},
                "retired_proofs_prev": {},
                "reconcile_log": [],
            }
            _atomic_write_json(target, payload)
            _clear_uncertain_on_disk(target)
        return cls(path=target, exclusive_owner=exclusive_owner)

    def _read_raw(self) -> dict[str, Any]:
        self._check_owner_process()
        if self.down:
            raise GateRefused("the local fence store is not available")
        if self._corrupt:
            raise GateRefused("the local fence store is corrupt")
        if self._lost:
            raise GateRefused("the local fence store file is missing (lost or uninitialized)")
        if self._path is None:
            return self._data
        try:
            present = _path_present(self._path, "local fence store")
        except GateRefused as exc:
            self._probe_error = str(exc)
            raise
        if not present:
            self._probe_error = None
            self._lost = True
            raise GateRefused("the local fence store file is missing (lost)")
        try:
            self._ensure_owner_lock()
        except _OwnerLockIOError as exc:
            self._probe_error = str(exc)
            raise
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._probe_error = None
            self._lost = True
            raise GateRefused("the local fence store file is missing (lost)") from None
        except OSError as exc:
            err_name = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno is not None else "unknown"
            msg = f"local fence store read failed ({type(exc).__name__}, errno={err_name}, path={self._path.name})"
            self._probe_error = msg
            raise GateRefused(msg) from None
        except Exception as exc:  # noqa: BLE001 - e.g. UnicodeDecodeError is corrupt, not retryable I/O
            self._probe_error = None
            raise GateRefused(f"the local fence store is corrupt ({type(exc).__name__})") from None
        self._probe_error = None
        try:
            raw = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"the local fence store is corrupt ({type(exc).__name__})") from None
        if not isinstance(raw, dict):
            raise GateRefused("the local fence store is corrupt")
        if (raw.get("format") != _STORE_FORMAT or raw.get("store") != "fence_store"
                or raw.get("created") is not True):
            raise GateRefused("the local fence store is missing a valid creation marker")
        marker = raw.get("marker")
        if not isinstance(marker, str) or not _STORE_MARKER.fullmatch(marker):
            raise GateRefused("the local fence store has an invalid creation marker")
        if self._marker is not None and marker != self._marker:
            self._corrupt = True
            raise GateRefused("the local fence store creation marker changed (store replaced)")
        vm = raw.get("version_marker")
        if vm is not None and (not isinstance(vm, str) or not _STORE_MARKER.fullmatch(vm)):
            raise GateRefused("the local fence store has an invalid version marker binding")
        eid = raw.get("enforcer_id")
        if eid is not None and (not isinstance(eid, str) or not eid):
            raise GateRefused("the local fence store has an invalid enforcer_id binding")
        routes = raw.get("routes")
        rlog = raw.get("reconcile_log")
        if not isinstance(routes, dict) or not isinstance(rlog, list):
            raise GateRefused("the local fence store structure is corrupt")
        self._parse_retired_proofs(raw.get("retired_proofs", {}))
        self._parse_retired_proofs(raw.get("retired_proofs_prev", {}), field_name="retired_proofs_prev")
        for entry in rlog:
            _sanitize_reconcile_entry(entry)
        if self._marker is None:
            self._marker = marker
            self._ever_seen = True
        return raw

    @staticmethod
    def _parse_retired_proofs(raw_retired: Any, *, field_name: str = "retired_proofs") -> dict[str, Record]:
        if not isinstance(raw_retired, Mapping):
            raise GateRefused("the local fence store structure is corrupt")
        out: dict[str, Record] = {}
        for route_id, rec_data in raw_retired.items():
            if not isinstance(route_id, str) or not route_id:
                raise GateRefused(f"corrupt {field_name} entry in local fence store")
            rec = _record_from_dict(rec_data)
            if (rec.kind != "retire" or rec.route_id != route_id or record_problems(rec)
                    or rec.route_id in FORBIDDEN_ROUTES or rec.route_id not in rec.scope.routes):
                raise GateRefused(f"corrupt {field_name} record in local fence store")
            out[route_id] = rec
        return out

    def load_retired_proofs(self) -> dict[str, Record]:
        """r1s F3: load all durably recorded authenticated route-retirement proofs."""
        raw = self._read_raw()
        return self._parse_retired_proofs(raw.get("retired_proofs", {}))

    def load_retired_proofs_prev(self) -> dict[str, Record]:
        """r1y (X5): load durable rollback backup slots for overwritten prior retirement proofs."""
        raw = self._read_raw()
        return self._parse_retired_proofs(raw.get("retired_proofs_prev", {}), field_name="retired_proofs_prev")

    def save_retired_proof(
        self,
        record: Record,
        *,
        verified_spent: Iterable[str],
        verified_spent_proofs: Optional[Mapping[str, Record]] = None,
        min_backup_version: Optional[int] = None,
        authority_check: Optional[Callable[[], bool]] = None,
        commit_guard: Optional[Callable[[], Any]] = None,
    ) -> None:
        """Monotonically persist a verified two-key route-retirement record in FenceStore so
        recover_version_store() can distinguish cleanly retired routes omitted from head after
        VersionStore loss. Under main store lock -> journal lock ordering (held through _write_raw
        even when the journal is initially absent), refuses fail-closed if the route currently has
        any active/uncommitted stop or pending_clear in FenceStore, or any journal stop not
        explicitly in `verified_spent` (required evidence; raw disk spent is never trusted alone).
        When overwriting a distinct lower prior proof, preserves that prior proof in
        `retired_proofs_prev[route_id]` in the same atomic write; when `min_backup_version` is
        supplied (the validated on-disk retired floor), backs up an eligible prior primary
        (`prev.version >= min_backup_version`) when no eligible backup exists, replaces any stale
        below-floor backup with an eligible prior primary (`prev.version >= min_backup_version`),
        replaces an unlanded above-floor backup (`existing_backup.version > min_backup_version`)
        when the prior primary is the landed proof (`min_backup_version > 0 and prev.version ==
        min_backup_version`), preserves any existing landed backup (`existing_backup.version ==
        min_backup_version`; on a direct-store equal-floor tie where both `prev` and
        `existing_backup` are distinct records at `min_backup_version > 0`, keeps `existing_backup`
        and logs a WARNING), or drops a stale below-floor backup when the prior primary is also
        below the floor. Refuses fail-closed (`conflicting_retired_proof`) if a distinct record
        with a different hash is already stored at the exact same version (exact same-hash retries
        remain idempotent no-ops; strictly lower versions remain monotonic no-ops)."""
        if (record.kind != "retire" or record_problems(record)
                or record.route_id in FORBIDDEN_ROUTES or record.route_id not in record.scope.routes):
            raise GateRefused("invalid retired proof record for local fence store")
        if verified_spent is None or isinstance(verified_spent, (str, bytes, bytearray, memoryview)):
            raise GateRefused("save_retired_proof requires explicit verified_spent evidence")
        if verified_spent_proofs is not None and not isinstance(verified_spent_proofs, Mapping):
            raise GateRefused("save_retired_proof verified_spent_proofs must be a mapping")
        if min_backup_version is not None and (not _whole(min_backup_version) or min_backup_version < 0):
            raise GateRefused("invalid min_backup_version for retired proof save")
        if authority_check is not None and not callable(authority_check):
            raise GateRefused("save_retired_proof authority_check must be callable")
        if commit_guard is not None and not callable(commit_guard):
            raise GateRefused("save_retired_proof commit_guard must be callable")
        if authority_check is not None and commit_guard is None:
            raise GateRefused(
                "save_retired_proof: commit_guard_required: revocable authority_check requires "
                "a commit_guard context manager for mutual exclusion with the commit"
            )
        try:
            verified_set = set(verified_spent)
        except TypeError:
            raise GateRefused("save_retired_proof requires explicit verified_spent evidence") from None
        self._check_owner_process()
        with _StoreSaveLock(self):
            with _store_file_lock(_stop_journal_path(self._path) if self._path is not None else None):
                raw = dict(self._read_raw())
                routes = raw.get("routes", {})
                ex_spent: set[str] = set()
                ex_proofs: dict[str, Record] = {}
                if record.route_id in routes:
                    ex_fence, ex_spent, ex_pending, ex_proofs, ex_uncomm = self._parse_route_entry(
                        record.route_id, routes[record.route_id]
                    )
                    if ex_fence or ex_uncomm:
                        raise GateRefused(
                            f"retire_route: active_stop_present: local fence store has active or uncommitted "
                            f"one-key stops for route {record.route_id}"
                        )
                    if ex_pending:
                        raise GateRefused(
                            f"retire_route: pending_clear_present: local fence store has pending_clear entries "
                            f"for route {record.route_id}"
                        )
                auth_ok = authority_check is None or bool(authority_check())
                effective_spent = (ex_spent & verified_set) if auth_ok else set()
                used_spent_in_journal = False
                if self._path is not None:
                    jpath = _stop_journal_path(self._path)
                    if _journal_present(jpath):
                        for jrec, jdigest, _jbk in self._read_stop_journal_unlocked(jpath):
                            if jrec.route_id == record.route_id:
                                proof_ok = (
                                    verified_spent_proofs is None
                                    or (
                                        jdigest in verified_spent_proofs
                                        and ex_proofs.get(jdigest) == verified_spent_proofs[jdigest]
                                    )
                                )
                                if jdigest in effective_spent and proof_ok:
                                    used_spent_in_journal = True
                                else:
                                    raise GateRefused(
                                        f"retire_route: active_stop_present: stop side journal holds an active "
                                        f"one-key stop for route {record.route_id}"
                                    )
                existing = self._parse_retired_proofs(raw.get("retired_proofs", {}))
                prev = existing.get(record.route_id)
                if prev is not None and record.version <= prev.version:
                    if record.version == prev.version and record_hash(prev) != record_hash(record):
                        raise GateRefused(
                            f"retire_route: conflicting_retired_proof: a different retirement proof for route "
                            f"{record.route_id} is already stored at version {record.version}"
                        )
                    self._finish_noop_if_uncertain()
                    return
                updated = dict(raw.get("retired_proofs", {}))
                updated[record.route_id] = _record_to_dict(record)
                raw["retired_proofs"] = updated
                # Persist the prior eligible retirement proof into `retired_proofs_prev[route_id]`
                # in the SAME atomic write. When `min_backup_version` (validated on-disk retired
                # floor) is supplied: back up any eligible prior primary (`prev.version >=
                # min_backup_version`) when no eligible backup exists, replace a stale below-floor
                # backup with an eligible prior primary (or drop it if `prev` is also below floor),
                # replace an unlanded above-floor backup when `prev` is the landed proof
                # (`min_backup_version > 0 and prev.version == min_backup_version`), and never
                # overwrite an existing landed backup (`existing_backup.version == min_backup_version`).
                if prev is not None:
                    prev_backup = dict(raw.get("retired_proofs_prev", {}))
                    existing_backup_map = self._parse_retired_proofs(
                        raw.get("retired_proofs_prev", {}), field_name="retired_proofs_prev"
                    )
                    existing_backup = existing_backup_map.get(record.route_id)
                    if min_backup_version is None:
                        if existing_backup is None:
                            prev_backup[record.route_id] = _record_to_dict(prev)
                    else:
                        if existing_backup is None:
                            if prev.version >= min_backup_version:
                                prev_backup[record.route_id] = _record_to_dict(prev)
                        elif existing_backup.version < min_backup_version:
                            if prev.version >= min_backup_version:
                                prev_backup[record.route_id] = _record_to_dict(prev)
                                _LOG.warning(
                                    "gate_rv replaced stale retired_proofs_prev backup during save "
                                    "(route=%s, stale_version=%d, backup_version=%d, floor=%d)",
                                    record.route_id,
                                    existing_backup.version,
                                    prev.version,
                                    min_backup_version,
                                )
                            else:
                                prev_backup.pop(record.route_id, None)
                                _LOG.warning(
                                    "gate_rv dropped stale retired_proofs_prev backup during save "
                                    "(route=%s, stale_version=%d, floor=%d)",
                                    record.route_id,
                                    existing_backup.version,
                                    min_backup_version,
                                )
                        elif (
                            min_backup_version > 0
                            and prev.version == min_backup_version
                            and existing_backup.version > min_backup_version
                        ):
                            prev_backup[record.route_id] = _record_to_dict(prev)
                            _LOG.warning(
                                "gate_rv replaced unlanded retired_proofs_prev backup with landed primary during save "
                                "(route=%s, unlanded_backup_version=%d, landed_version=%d, floor=%d)",
                                record.route_id,
                                existing_backup.version,
                                prev.version,
                                min_backup_version,
                            )
                        elif (
                            min_backup_version > 0
                            and prev.version == min_backup_version
                            and existing_backup.version == min_backup_version
                            and record_hash(prev) != record_hash(existing_backup)
                        ):
                            _LOG.warning(
                                "gate_rv kept existing landed retired_proofs_prev backup on equal-floor tie during save "
                                "(route=%s, kept_backup_version=%d, dropped_primary_version=%d, floor=%d)",
                                record.route_id,
                                existing_backup.version,
                                prev.version,
                                min_backup_version,
                            )
                    raw["retired_proofs_prev"] = prev_backup
                if used_spent_in_journal and authority_check is not None and not authority_check():
                    raise GateRefused(
                        f"retire_route: active_stop_present: spent authority invalidated before "
                        f"saving retirement proof for route {record.route_id}"
                    )
                active_ret_commit_guard: Optional[Callable[[], Any]] = (
                    (lambda: _checked_commit_guard(commit_guard, authority_check))
                    if (used_spent_in_journal and commit_guard is not None)
                    else None
                )
                try:
                    if self._path is not None:
                        if active_ret_commit_guard is not None:
                            with _scoped_commit_guard(self._path, active_ret_commit_guard):
                                self._write_raw(raw)
                        else:
                            self._write_raw(raw)
                        self._data = raw
                    elif active_ret_commit_guard is not None:
                        committed = False
                        with active_ret_commit_guard():
                            self._data = raw
                            committed = True
                        if not committed:
                            raise GateRefused("retire_route commit guard suppressed in-memory commit failure")
                    else:
                        self._data = raw
                except _PolicyAuthorityRevoked as rev_exc:
                    raise GateRefused(
                        f"retire_route: active_stop_present: spent authority invalidated before "
                        f"saving retirement proof for route {record.route_id}"
                    ) from _commit_guard_exit_error(rev_exc)

    def rollback_retired_proof(
        self,
        route_id: str,
        expected_record_hash: str,
        previous: Optional[Record] = None,
        *,
        min_restore_version: Optional[int] = None,
    ) -> None:
        """Roll back a just-written retirement proof when VersionStore.retire_head_floor()
        subsequently refuses, only if the persisted proof for `route_id` still matches
        `expected_record_hash`. Validates `previous` with the same strict retirement checks as
        `save_retired_proof()` before writing. When `min_restore_version` is supplied:
        - A proof counts as landed ONLY when `min_restore_version > 0` and its version equals
          `min_restore_version` (exact equality; version-only evidence because `VersionStore`
          persists an integer floor rather than a record hash). A floor-version proof occupying
          either primary or `retired_proofs_prev` is NEVER deleted from both slots while an
          unlanded above-floor copy (`> min_restore_version`) is restored.
        - Defence-in-depth for direct `FenceStore` callers (not reachable from live `retire_route()`,
          which rolls back only its just-written strictly above-floor proof): a landed primary
          (`cur.version == min_restore_version > 0`) is never removed or overwritten by a
          below-floor or equal-floor candidate (only stale/redundant backup slots are cleared;
          on an equal-floor tie, `cur` wins); if an eligible strictly above-floor
          (`> min_restore_version`) `previous` or durable backup is restored to primary, the
          displaced landed primary `cur` is preserved in `retired_proofs_prev[route_id]` in the
          same atomic write.
        - When `cur` is NOT landed (`cur.version < min_restore_version` or `cur.version >
          min_restore_version`), restores `previous` or any durable `retired_proofs_prev[route_id]`
          backup if its version is >= `min_restore_version` (falling back to an eligible durable
          backup if an explicit `previous` is stale). When restoring an unlanded strictly
          above-floor `previous` (`> min_restore_version`) while the durable backup is landed
          (`backup_rec.version == min_restore_version > 0`), the landed backup is kept in
          `retired_proofs_prev[route_id]` rather than popped. On a direct-call equal-floor tie
          with an unlanded primary (`previous.version == min_restore_version > 0` and a distinct
          `backup_rec.version == min_restore_version`), the caller's `previous` becomes primary
          and the backup is popped (an at-floor proof remains in primary).
        - If no eligible `previous`/backup exists while `min_restore_version > 0`, drops any stale
          backup with a warning and keeps the current primary rather than leaving `retired_proofs`
          empty while an on-disk retirement floor exists (fail-closed; never mislabeled as landed
          when `cur.version < min_restore_version`). When `min_restore_version` is `0` or `None`
          (nothing landed) and no candidate exists, removes the unlanded primary."""
        if not isinstance(route_id, str) or not route_id:
            raise GateRefused("invalid route id for retired proof rollback")
        if min_restore_version is not None and (not _whole(min_restore_version) or min_restore_version < 0):
            raise GateRefused("invalid min_restore_version for retired proof rollback")
        if previous is not None:
            if (
                not isinstance(previous, Record)
                or previous.kind != "retire"
                or previous.route_id != route_id
                or not _whole(previous.version)
                or previous.version < 1
                or record_problems(previous)
                or previous.route_id in FORBIDDEN_ROUTES
                or previous.route_id not in previous.scope.routes
            ):
                raise GateRefused("invalid previous retired proof record for local fence store")
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            existing = self._parse_retired_proofs(raw.get("retired_proofs", {}))
            cur = existing.get(route_id)
            if cur is None or record_hash(cur) != expected_record_hash:
                return
            prev_backup_parsed = self._parse_retired_proofs(
                raw.get("retired_proofs_prev", {}), field_name="retired_proofs_prev"
            )
            updated = dict(raw.get("retired_proofs", {}))
            prev_backup = dict(raw.get("retired_proofs_prev", {}))
            backup_rec = prev_backup_parsed.get(route_id)
            is_landed_primary = (
                min_restore_version is not None
                and min_restore_version > 0
                and cur.version == min_restore_version
            )
            is_landed_backup = (
                backup_rec is not None
                and min_restore_version is not None
                and min_restore_version > 0
                and backup_rec.version == min_restore_version
            )
            restored = False
            if previous is not None:
                if min_restore_version is not None and previous.version < min_restore_version:
                    _LOG.warning(
                        "gate_rv dropped stale previous retired proof on rollback "
                        "(route=%s, version=%d, min_restore_version=%d, primary_version=%d)",
                        route_id,
                        previous.version,
                        min_restore_version,
                        cur.version,
                    )
                elif is_landed_primary and previous.version == min_restore_version:
                    _LOG.warning(
                        "gate_rv skipped equal-floor previous on rollback for landed primary "
                        "(route=%s, primary_version=%d, previous_version=%d, min_restore_version=%d)",
                        route_id,
                        cur.version,
                        previous.version,
                        min_restore_version,
                    )
                else:
                    updated[route_id] = _record_to_dict(previous)
                    if is_landed_primary:
                        # Defence-in-depth for direct FenceStore callers only (live retire_route
                        # rolls back only its just-written strictly above-floor proof).
                        prev_backup[route_id] = _record_to_dict(cur)
                        _LOG.warning(
                            "gate_rv preserved landed retired proof in backup while restoring above-floor previous "
                            "(route=%s, primary_version=%d, backup_version=%d, min_restore_version=%d)",
                            route_id,
                            previous.version,
                            cur.version,
                            min_restore_version,
                        )
                    elif (
                        is_landed_backup
                        and min_restore_version is not None
                        and previous.version > min_restore_version
                    ):
                        _LOG.warning(
                            "gate_rv kept landed retired_proofs_prev backup while restoring above-floor previous "
                            "(route=%s, primary_version=%d, backup_version=%d, min_restore_version=%d)",
                            route_id,
                            previous.version,
                            backup_rec.version,
                            min_restore_version,
                        )
                    else:
                        prev_backup.pop(route_id, None)
                    restored = True
            if not restored and backup_rec is not None:
                if min_restore_version is not None and backup_rec.version < min_restore_version:
                    if is_landed_primary:
                        _LOG.warning(
                            "gate_rv kept landed retired proof on rollback and cleared stale backup "
                            "(route=%s, primary_version=%d, backup_version=%d, min_restore_version=%d)",
                            route_id,
                            cur.version,
                            backup_rec.version,
                            min_restore_version,
                        )
                    else:
                        _LOG.warning(
                            "gate_rv dropped stale retired_proofs_prev backup on rollback; kept current primary "
                            "(route=%s, version=%d, min_restore_version=%d, kept_primary_version=%d)",
                            route_id,
                            backup_rec.version,
                            min_restore_version,
                            cur.version,
                        )
                    prev_backup.pop(route_id, None)
                elif is_landed_primary and backup_rec.version == min_restore_version:
                    _LOG.warning(
                        "gate_rv kept landed retired proof on rollback and cleared redundant backup "
                        "(route=%s, primary_version=%d, backup_version=%d, min_restore_version=%d)",
                        route_id,
                        cur.version,
                        backup_rec.version,
                        min_restore_version,
                    )
                    prev_backup.pop(route_id, None)
                else:
                    updated[route_id] = _record_to_dict(backup_rec)
                    if is_landed_primary:
                        # Defence-in-depth for direct FenceStore callers only (live retire_route
                        # rolls back only its just-written strictly above-floor proof).
                        prev_backup[route_id] = _record_to_dict(cur)
                        _LOG.warning(
                            "gate_rv preserved landed retired proof in backup while restoring above-floor backup "
                            "(route=%s, primary_version=%d, backup_version=%d, min_restore_version=%d)",
                            route_id,
                            backup_rec.version,
                            cur.version,
                            min_restore_version,
                        )
                    else:
                        prev_backup.pop(route_id, None)
                    restored = True
            if not restored:
                if is_landed_primary:
                    if backup_rec is None:
                        return
                elif min_restore_version is not None and min_restore_version > 0:
                    if previous is None and backup_rec is None:
                        _LOG.warning(
                            "gate_rv kept current retired proof on rollback with no eligible backup "
                            "(route=%s, min_restore_version=%d, kept_primary_version=%d)",
                            route_id,
                            min_restore_version,
                            cur.version,
                        )
                elif previous is None and backup_rec is None:
                    updated.pop(route_id, None)
            raw["retired_proofs"] = updated
            raw["retired_proofs_prev"] = prev_backup
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def clear_retired_proof_prev(self, route_id: str, expected_record_hash: str) -> None:
        """r1y (X5): clear `retired_proofs_prev[route_id]` after VersionStore.retire_head_floor()
        has durably landed for `expected_record_hash`. No-op (no write) when no backup exists."""
        if not isinstance(route_id, str) or not route_id:
            raise GateRefused("invalid route id for retired proof backup cleanup")
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            prev_backup = dict(raw.get("retired_proofs_prev", {}))
            if route_id not in prev_backup:
                return
            existing = self._parse_retired_proofs(raw.get("retired_proofs", {}))
            cur = existing.get(route_id)
            if cur is None or record_hash(cur) != expected_record_hash:
                return
            prev_backup.pop(route_id, None)
            raw["retired_proofs_prev"] = prev_backup
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def check_readable(self) -> None:
        self._read_raw()

    def check_enforcer_id(self, enforcer_id: str) -> None:
        if not isinstance(enforcer_id, str) or not enforcer_id:
            raise GateRefused("invalid enforcer_id for local fence store")
        raw = self._read_raw()
        bound_eid = raw.get("enforcer_id")
        if bound_eid is not None and bound_eid != enforcer_id:
            raise GateRefused("enforcer_id mismatch in local fence store")

    def bind_enforcer_id(self, enforcer_id: str) -> None:
        if not isinstance(enforcer_id, str) or not enforcer_id:
            raise GateRefused("invalid enforcer_id for local fence store")
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            bound_eid = raw.get("enforcer_id")
            if bound_eid is not None and bound_eid != enforcer_id:
                raise GateRefused("enforcer_id mismatch in local fence store")
            if bound_eid == enforcer_id:
                self._finish_noop_if_uncertain()
                return
            raw["enforcer_id"] = enforcer_id
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def check_version_marker(self, version_marker: str, *, enforcer_id: Optional[str] = None) -> None:
        if not isinstance(version_marker, str) or not _STORE_MARKER.fullmatch(version_marker):
            raise GateRefused("invalid version creation marker")
        raw = self._read_raw()
        if enforcer_id is not None:
            self.check_enforcer_id(enforcer_id)
        bound = raw.get("version_marker")
        if bound is not None and bound != version_marker:
            raise GateRefused("version store creation marker mismatch in local fence store (version store lost or replaced)")

    def bind_version_marker(self, version_marker: str, *, enforcer_id: Optional[str] = None) -> None:
        if not isinstance(version_marker, str) or not _STORE_MARKER.fullmatch(version_marker):
            raise GateRefused("invalid version creation marker")
        if enforcer_id is not None and (not isinstance(enforcer_id, str) or not enforcer_id):
            raise GateRefused("invalid enforcer_id for local fence store")
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            if enforcer_id is not None:
                bound_eid = raw.get("enforcer_id")
                if bound_eid is not None and bound_eid != enforcer_id:
                    raise GateRefused("enforcer_id mismatch in local fence store")
            bound = raw.get("version_marker")
            if bound is not None and bound != version_marker:
                raise GateRefused("version store creation marker mismatch in local fence store (version store lost or replaced)")
            changed = False
            if raw.get("version_marker") != version_marker:
                raw["version_marker"] = version_marker
                changed = True
            if enforcer_id is not None and raw.get("enforcer_id") != enforcer_id:
                raw["enforcer_id"] = enforcer_id
                changed = True
            if not changed:
                self._finish_noop_if_uncertain()
                return
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def rebind_version_marker(self, version_marker: str, *, enforcer_id: Optional[str] = None) -> None:
        """R1I-L2: atomically rebind version_marker during two-key-authorised VersionStore loss recovery,
        preserving all routes, stops, spent proofs, pending_clear, and reconcile_log intact."""
        if not isinstance(version_marker, str) or not _STORE_MARKER.fullmatch(version_marker):
            raise GateRefused("invalid version creation marker")
        if enforcer_id is not None and (not isinstance(enforcer_id, str) or not enforcer_id):
            raise GateRefused("invalid enforcer_id for local fence store")
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            if enforcer_id is not None:
                bound_eid = raw.get("enforcer_id")
                if bound_eid is not None and bound_eid != enforcer_id:
                    raise GateRefused("enforcer_id mismatch in local fence store")
                raw["enforcer_id"] = enforcer_id
            raw["version_marker"] = version_marker
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def append_reconcile_log(self, entry: Mapping[str, Any]) -> None:
        """Fix round 1i/1o (R1H-L1 / T-M3, CD-P-2300): durably append a reconcile log entry under lock BEFORE
        applying stops."""
        cleaned = _sanitize_reconcile_entry(entry)
        self._check_owner_process()
        with _StoreSaveLock(self):
            raw = dict(self._read_raw())
            rlog = list(raw.get("reconcile_log", []))
            rlog.append(cleaned)
            raw["reconcile_log"] = rlog
            if self._path is not None:
                self._write_raw(raw)
            self._data = raw

    def load_reconcile_log(self) -> list[dict[str, Any]]:
        raw = self._read_raw()
        return [_sanitize_reconcile_entry(entry) for entry in raw.get("reconcile_log", [])]

    @staticmethod
    def _parse_route_entry(
        route_id: str, entry: Any
    ) -> tuple[dict[str, "_Admitted"], set[str], dict[int, tuple[Record, tuple]], dict[str, Record], set[str]]:
        if not isinstance(route_id, str) or not route_id or not isinstance(entry, Mapping):
            raise GateRefused("corrupt route entry in local fence store")
        raw_fence = entry.get("fence", {})
        raw_spent = entry.get("spent", [])
        raw_spent_proofs = entry.get("spent_proofs", {})
        raw_pending = entry.get("pending_clear", {})
        raw_uncommitted = entry.get("uncommitted_stops", [])
        if (not isinstance(raw_fence, Mapping) or not isinstance(raw_spent, list)
                or not isinstance(raw_spent_proofs, Mapping) or not isinstance(raw_pending, Mapping)
                or not isinstance(raw_uncommitted, list)):
            raise GateRefused("corrupt fence structure in local fence store")
        fence: dict[str, _Admitted] = {}
        for digest, item in raw_fence.items():
            if not isinstance(digest, str) or not _RECORD_HASH.fullmatch(digest) or not isinstance(item, Mapping):
                raise GateRefused("corrupt fence record entry in local fence store")
            base_known = item.get("base_known")
            if not isinstance(base_known, bool):
                raise GateRefused("corrupt base_known flag in local fence store")
            rec = _record_from_dict(item.get("record"))
            if rec.route_id != route_id or rec.kind not in ONE_KEY_KINDS or record_hash(rec) != digest:
                raise GateRefused("fence record hash or route mismatch in local fence store")
            fence[digest] = _Admitted(rec, digest, base_known)
        spent: set[str] = set()
        for digest in raw_spent:
            if not isinstance(digest, str) or not _RECORD_HASH.fullmatch(digest):
                raise GateRefused("corrupt spent hash in local fence store")
            spent.add(digest)
        spent_proofs: dict[str, Record] = {}
        demoted_legacy_digests: set[str] = set()
        for digest, rec_data in raw_spent_proofs.items():
            if not isinstance(digest, str) or not _RECORD_HASH.fullmatch(digest) or digest not in spent:
                raise GateRefused("corrupt spent_proofs entry in local fence store")
            proof_rec = _record_from_dict(rec_data)
            if not _is_valid_spent_proof_record(route_id, digest, proof_rec):
                if _is_legacy_self_spent_two_key_revoke(route_id, digest, proof_rec):
                    # AMENDMENT-2 item 2 / r1an+r1ao MC+MF: legacy stored self-proofs can NEVER
                    # pass after S1; return them to the active stop list (`fence`, fail-closed)
                    # while attaching the ORIGINAL stored `proof_rec` in `legacy_demoted_proof`
                    # so `_verify_fence_contents()` verifies both historical A+B slots on the
                    # original proof independently (never masked by an overlapping fence copy),
                    # and drop the demoted revoke's own `pending_clear` entry below (matched by
                    # record identity).
                    spent.discard(digest)
                    demoted_legacy_digests.add(digest)
                    if digest in fence:
                        fence[digest] = _Admitted(
                            fence[digest].record,
                            digest,
                            fence[digest].base_known,
                            legacy_demoted_proof=proof_rec,
                        )
                    else:
                        fence[digest] = _Admitted(
                            proof_rec, digest, True, legacy_demoted_proof=proof_rec
                        )
                    _LOG.warning(
                        "gate_rv demoted legacy self-spent two-key revoke back to stop list "
                        "(route=%s, digest=%s)",
                        route_id,
                        digest,
                    )
                    continue
                raise GateRefused("spent proof record does not clear spent hash in local fence store")
            spent_proofs[digest] = proof_rec
        if spent != set(spent_proofs):
            raise GateRefused("spent hash missing signed clearing record proof in local fence store")
        pending: dict[int, tuple[Record, tuple]] = {}
        for ver_str, item in raw_pending.items():
            if not isinstance(ver_str, str) or not ver_str.isdigit() or not isinstance(item, Mapping):
                raise GateRefused("corrupt pending_clear entry in local fence store")
            ver = int(ver_str)
            rec = _record_from_dict(item.get("record"))
            if rec.route_id != route_id or rec.version != ver or rec.kind != "revoke" or not rec.cleared_one_key_ids:
                raise GateRefused("corrupt pending_clear record in local fence store")
            stored_hash = item.get("record_hash")
            if stored_hash != record_hash(rec):
                raise GateRefused("pending_clear record_hash mismatch in local fence store")
            if "names" in item:
                names = item.get("names")
                if (not isinstance(names, list)
                        or not all(isinstance(n, str) and bool(_RECORD_HASH.fullmatch(n)) for n in names)
                        or tuple(names) != rec.cleared_one_key_ids):
                    raise GateRefused("pending_clear names do not match signed record.cleared_one_key_ids")
            if stored_hash in demoted_legacy_digests:
                _LOG.warning(
                    "gate_rv dropped pending_clear owned by demoted legacy self-spent two-key revoke "
                    "(route=%s, version=%s, digest=%s)",
                    route_id,
                    ver,
                    stored_hash,
                )
                continue
            pending[ver] = (rec, rec.cleared_one_key_ids)
        uncommitted: set[str] = set()
        for digest in raw_uncommitted:
            if not isinstance(digest, str) or not _RECORD_HASH.fullmatch(digest) or digest not in fence:
                raise GateRefused("corrupt uncommitted_stops entry in local fence store")
            uncommitted.add(digest)
        return fence, spent, pending, spent_proofs, uncommitted

    def save_route(self, route_id: str, fence: Mapping[str, "_Admitted"], spent: set[str],
                   pending_clear: Mapping[int, tuple[Record, tuple]],
                   spent_proofs: Optional[Mapping[str, Record]] = None,
                   uncommitted_stops: Optional[Iterable[str]] = None,
                   cleared_pending_versions: Optional[Iterable[int]] = None,
                   prune_pending_versions: Optional[Iterable[int]] = None,
                   pruned_out: Optional[set[int]] = None,
                   journal_error_out: Optional[list[str]] = None,
                   verified_spent: Optional[Iterable[str]] = None,
                   stale_check: Optional[Callable[[], bool]] = None,
                   stale_out: Optional[list[bool]] = None,
                   verified_legacy_demoted: Optional[Mapping[str, Record]] = None,
                   authority_check: Optional[Callable[[], bool]] = None,
                   commit_guard: Optional[Callable[[], Any]] = None) -> None:
        if not isinstance(route_id, str) or not route_id:
            raise GateRefused("invalid route id for fence store")
        if verified_spent is None:
            verified_set: set[str] = set()
        else:
            if isinstance(verified_spent, (str, bytes, bytearray, memoryview)):
                raise GateRefused("save_route verified_spent must be an iterable of digests")
            try:
                verified_set = set(verified_spent)
            except TypeError:
                raise GateRefused("save_route verified_spent must be an iterable of digests") from None
        if verified_legacy_demoted is None:
            verified_legacy_map: dict[str, Record] = {}
        elif isinstance(verified_legacy_demoted, Mapping):
            verified_legacy_map = dict(verified_legacy_demoted)
        else:
            raise GateRefused("save_route verified_legacy_demoted must be a mapping")
        if authority_check is not None and not callable(authority_check):
            raise GateRefused("save_route authority_check must be callable")
        if commit_guard is not None and not callable(commit_guard):
            raise GateRefused("save_route commit_guard must be callable")
        if authority_check is not None and commit_guard is None:
            raise GateRefused(
                "save_route: commit_guard_required: revocable authority_check requires "
                "a commit_guard context manager for mutual exclusion with the commit"
            )
        self._check_owner_process()
        with _StoreSaveLock(self):
            if stale_check is not None and stale_check():
                if stale_out is not None:
                    stale_out.append(True)
                return
            if (
                authority_check is not None
                and (verified_set or verified_legacy_map)
                and not authority_check()
            ):
                if stale_out is not None:
                    stale_out.append(True)
                    return
                verified_set = set()
                verified_legacy_map = {}
            raw = dict(self._read_raw())
            routes = dict(raw["routes"])
            caller_spent = set(spent)
            caller_proofs = dict(spent_proofs or {})
            caller_uncomm = set(uncommitted_stops or ())
            caller_cleared_pending = {int(v) for v in (cleared_pending_versions or ()) if _whole(v)}
            candidate_prunes = {int(v) for v in (prune_pending_versions or ()) if _whole(v)}
            ex_pending: dict[int, tuple[Record, tuple]] = {}
            if route_id in routes and self._path is not None:
                ex_fence, ex_spent, ex_pending, ex_proofs, ex_uncomm = self._parse_route_entry(
                    route_id, routes[route_id]
                )
                # r1ap (M3/MF) / r1aq (L3) / r1as (L1): never silently rewrite or drop an unverified
                # legacy self-spent proof before GateVerifier has verified both A+B slots on that
                # exact stored proof record under the current pins (including its signatures), or a
                # later reload could clear the corruption latch unverified.
                for d, adm in ex_fence.items():
                    if adm.legacy_demoted_proof is not None:
                        if verified_legacy_map.get(d) != adm.legacy_demoted_proof:
                            raise GateRefused(
                                f"save_route: unverified_legacy_proof: cannot rewrite route "
                                f"{route_id} with unverified legacy self-spent two-key revoke "
                                "in local fence store; later stops stay active in memory and fall "
                                "back to the side stop journal only when writable (persisted=False) "
                                "until an operator repairs the store or restores valid pins"
                            )
                merged_spent = ex_spent | caller_spent
                # r1x: missing verified_spent means NO destructive authority (never trust raw disk spent).
                effective_spent = merged_spent & verified_set
                merged_proofs: dict[str, Record] = {
                    d: r for d, r in ex_proofs.items() if d in merged_spent
                }
                # r1as (M2): cached proof must NEVER overwrite conflicting disk evidence; disk
                # evidence wins and a typed refusal is raised fail-closed.
                for d, r in caller_proofs.items():
                    if d in merged_spent:
                        if d in ex_proofs:
                            if ex_proofs[d] != r:
                                raise GateRefused(
                                    f"save_route: conflicting_spent_proof: cannot overwrite "
                                    f"conflicting disk spent proof for route {route_id} digest {d} "
                                    "in local fence store; disk evidence preserved fail-closed"
                                )
                        else:
                            merged_proofs[d] = r
                merged_fence: dict[str, _Admitted] = {}
                for d, adm in ex_fence.items():
                    if d not in effective_spent:
                        merged_fence[d] = adm
                for d, adm in fence.items():
                    if d not in effective_spent:
                        prev = merged_fence.get(d)
                        if prev is not None:
                            if prev.record != adm.record:
                                raise GateRefused(
                                    f"save_route: conflicting_fence_record: cannot overwrite "
                                    f"conflicting disk fence record for route {route_id} digest {d} "
                                    "in local fence store; disk evidence preserved fail-closed"
                                )
                            if prev.base_known and not adm.base_known:
                                merged_fence[d] = prev
                            else:
                                merged_fence[d] = adm
                        else:
                            merged_fence[d] = adm
                merged_uncomm = sorted(
                    d for d in merged_fence
                    if (d in caller_uncomm if d in fence else d in ex_uncomm)
                )
            else:
                merged_spent = caller_spent
                effective_spent = merged_spent & verified_set
                merged_proofs = caller_proofs
                merged_fence = {d: adm for d, adm in fence.items() if d not in effective_spent}
                merged_uncomm = sorted(d for d in caller_uncomm if d in merged_fence)
            # r1w-2 / r1w-b: acquire main lock -> journal lock even when the journal file is initially
            # absent and KEEP the journal lock held through _write_raw so a concurrent append_stop_journal()
            # can NEVER interleave between journal observation and commit. If the side journal lock/probe/read
            # faults (e.g. lstat EIO or corrupt journal), do NOT block the main FenceStore save: conservatively
            # treat every pending_clear as guarding an active stop (prune nothing) and report the error so
            # _persist_fence_with_prune latches _journal_probe_error (P6) while keeping persisted=True.
            journal_active_hashes: set[str] = set()
            journal_unknown = False
            with _DeferredLockGuard() as jlock_guard:
                if self._path is not None and (caller_cleared_pending or candidate_prunes):
                    jpath = _stop_journal_path(self._path)
                    try:
                        jlock_guard.enter(_store_file_lock(jpath))
                        if _journal_present(jpath):
                            for jrec, jdigest, _jbk in self._read_stop_journal_unlocked(jpath):
                                if jrec.route_id == route_id and jdigest not in effective_spent:
                                    journal_active_hashes.add(jdigest)
                    except Exception as exc:  # noqa: BLE001 - never block main-store stop save on journal fault
                        journal_unknown = True
                        if journal_error_out is not None:
                            journal_error_out.append(_format_safe_io_error(exc, jpath.name))
                active_unspent = set(merged_fence) | set(merged_uncomm) | journal_active_hashes

                def _guards_active(p_rec: Record) -> bool:
                    if journal_unknown:
                        return True
                    return any(
                        h not in effective_spent and h in active_unspent
                        for h in p_rec.cleared_one_key_ids
                    )

                merged_pending: dict[int, tuple[Record, tuple]] = dict(pending_clear)
                for p_ver, (p_rec, p_names) in ex_pending.items():
                    if p_ver in merged_pending:
                        if merged_pending[p_ver] != (p_rec, p_names):
                            raise GateRefused(
                                f"save_route: conflicting_pending_clear: cannot overwrite "
                                f"conflicting disk pending_clear for route {route_id} version {p_ver} "
                                "in local fence store; disk evidence preserved fail-closed"
                            )
                        continue
                    if _guards_active(p_rec):
                        merged_pending[p_ver] = (p_rec, p_names)
                    elif (p_ver not in caller_cleared_pending
                          and not all(h in effective_spent for h in p_rec.cleared_one_key_ids)):
                        merged_pending[p_ver] = (p_rec, p_names)
                actually_pruned: set[int] = set()
                if not journal_unknown:
                    for p_ver in candidate_prunes:
                        item = merged_pending.get(p_ver)
                        if item is None:
                            actually_pruned.add(p_ver)
                        else:
                            p_rec, _p_names = item
                            if not _guards_active(p_rec):
                                del merged_pending[p_ver]
                                actually_pruned.add(p_ver)
                # r1p-L4c: fail closed before persisting if any spent digest lacks its clearing proof.
                if merged_spent != set(merged_proofs):
                    raise GateRefused("spent hash missing signed clearing record proof in local fence store")
                if (
                    authority_check is not None
                    and (verified_set or verified_legacy_map)
                    and not authority_check()
                ):
                    if stale_out is not None:
                        stale_out.append(True)
                        return
                    raise GateRefused(
                        f"save_route: policy_authority_invalidated: spent or legacy proof authority "
                        f"for route {route_id} was invalidated before commit"
                    )
                routes[route_id] = {
                    "fence": {
                        digest: {"record": _record_to_dict(admitted.record), "base_known": bool(admitted.base_known)}
                        for digest, admitted in merged_fence.items()
                    },
                    "spent": sorted(merged_spent),
                    "spent_proofs": {
                        digest: _record_to_dict(proof_rec)
                        for digest, proof_rec in sorted(merged_proofs.items())
                    },
                    "pending_clear": {
                        str(ver): {
                            "record": _record_to_dict(rec),
                            "record_hash": record_hash(rec),
                            "names": list(rec.cleared_one_key_ids),
                        }
                        for ver, (rec, _names) in merged_pending.items()
                    },
                    "uncommitted_stops": merged_uncomm,
                }
                raw["routes"] = routes
                uses_policy_auth = bool(verified_set or verified_legacy_map)
                active_route_commit_guard: Optional[Callable[[], Any]] = (
                    (lambda: _checked_commit_guard(commit_guard, authority_check))
                    if (uses_policy_auth and commit_guard is not None)
                    else None
                )
                try:
                    if self._path is not None:
                        if active_route_commit_guard is not None:
                            with _scoped_commit_guard(self._path, active_route_commit_guard):
                                self._write_raw(raw)
                        else:
                            self._write_raw(raw)
                        self._data = raw
                    elif active_route_commit_guard is not None:
                        committed = False
                        with active_route_commit_guard():
                            self._data = raw
                            committed = True
                        if not committed:
                            raise GateRefused("save_route commit guard suppressed in-memory commit failure")
                    else:
                        self._data = raw
                except _PolicyAuthorityRevoked as rev_exc:
                    exit_err = _commit_guard_exit_error(rev_exc)
                    if stale_out is not None:
                        if exit_err is not None:
                            _LOG.warning(
                                "gate_rv commit guard exit failed during revoked save_route (%s)",
                                type(exit_err).__name__,
                            )
                        stale_out.append(True)
                        return
                    raise GateRefused(
                        f"save_route: policy_authority_invalidated: spent or legacy proof authority "
                        f"for route {route_id} was invalidated before commit"
                    ) from exit_err
                if pruned_out is not None:
                    pruned_out.update(actually_pruned)

    def load_all(self) -> dict[str, tuple[dict[str, "_Admitted"], set[str], dict[int, tuple[Record, tuple]], dict[str, Record], set[str]]]:
        raw = self._read_raw()
        routes = raw["routes"]
        out: dict[str, tuple[dict[str, _Admitted], set[str], dict[int, tuple[Record, tuple]], dict[str, Record], set[str]]] = {}
        for route_id, entry in routes.items():
            out[route_id] = self._parse_route_entry(route_id, entry)
        return out


@dataclass(frozen=True)
class Outcome:
    applied: bool
    reason: str
    pending_clear: tuple = ()
    head_committed: Optional[bool] = None
    already_spent: bool = False
    persisted: bool = True
    skipped_routes: tuple = ()


@dataclass
class _Admitted:
    record: Record
    digest: str
    base_known: bool
    upgrade_in_flight: bool = False
    legacy_demoted_proof: Optional[Record] = None


@dataclass
class _RouteState:
    top: Optional[Record] = None  # the highest two-key record committed (open, widen, renew or revoke)
    top_signers: tuple = ()  # the keys whose signatures made top a two-key record
    two_key: Optional[Record] = None  # the highest two-key record that opened or widened
    history: dict = field(default_factory=dict)  # record hash -> two-key record (known bases)
    fence: dict = field(default_factory=dict)  # record hash -> _Admitted (one-key records that apply)
    spent: set = field(default_factory=set)  # hashes of one-key records cleared by name (readback-verified)
    spent_proofs: dict = field(default_factory=dict)  # spent hash -> signed two-key clearing record (R1H-L2)
    spent_verified_epoch: dict = field(default_factory=dict)  # spent hash -> pin_epoch at verification (r1ar)
    unverified_spent_proofs: dict = field(default_factory=dict)  # spent hash -> proof awaiting own-node readback (r1w-b)
    pending_clear: dict = field(default_factory=dict)  # version -> (record, names)
    uncommitted_stops: set = field(default_factory=set)  # local stop hashes not yet committed at head (R1I-M1)
    persisted_stops: set = field(default_factory=set)  # stop hashes confirmed saved to/loaded from main FenceStore (P1-02)
    completed_pending_clears: set = field(default_factory=set)  # pending_clear versions completed/pruned (r1p-L1)
    verified_legacy_demoted_proofs: dict = field(default_factory=dict)  # digest -> (pin_epoch, Record) (r1ap M3 / r1ar)

    @property
    def highest(self) -> Optional[Record]:  # kept for readers of round 1
        return self.top


class GateVerifier:
    def __init__(self, *, pins: Pins, verify: Callable[[str, str, Any], bool], versions: VersionStore, head: Any,
                 public_records: Any, forbidden_keys: frozenset = frozenset(), clock: Callable[[], float],
                 head_max_age: float = HEAD_MAX_AGE_SECONDS, fence_store: Optional[FenceStore] = None,
                 require_reconcile: Optional[bool] = None, enforcer_set: Optional[Iterable[str]] = None,
                 enforcer_id: Optional[str] = None, allow_raw_published_index: bool = False,
                 known_routes: Optional[Iterable[str]] = None) -> None:
        pinned = (
            {k for k in (pins.key_a, pins.key_b, pins.spare_a, pins.spare_b) if k}
            | set(pins.retired) | set(pins.retired_a) | set(pins.retired_b)
        )
        if pinned & set(forbidden_keys):
            raise GateRefused("an operator, server or agent key is never a gate key")
        if not _finite(head_max_age) or head_max_age <= 0:
            raise GateRefused("the head freshness bound is not a finite positive number")
        if require_reconcile is not None and not isinstance(require_reconcile, bool):
            raise GateRefused("require_reconcile must be a boolean")
        if not isinstance(allow_raw_published_index, bool):
            raise GateRefused("allow_raw_published_index must be a boolean")
        parsed_known_routes: tuple[str, ...] = ()
        if known_routes is not None:
            if isinstance(known_routes, (str, bytes, bytearray, memoryview, Mapping)):
                raise GateRefused("known_routes must be an iterable of non-empty route names")
            try:
                kr_items = list(known_routes)
            except TypeError:
                raise GateRefused("known_routes must be an iterable of non-empty route names") from None
            if not all(isinstance(item, str) and item for item in kr_items):
                raise GateRefused("known_routes must contain non-empty route names")
            parsed_known_routes = tuple(sorted(set(kr_items)))
        parsed_enforcers: Optional[frozenset[str]] = None
        if enforcer_set is not None:
            if isinstance(enforcer_set, (str, bytes, bytearray, memoryview, Mapping)):
                raise GateRefused("enforcer_set must be an iterable of non-empty enforcer names")
            try:
                items = list(enforcer_set)
            except TypeError:
                raise GateRefused("enforcer_set must be an iterable of non-empty enforcer names") from None
            if not items or not all(isinstance(item, str) and item for item in items):
                raise GateRefused("enforcer_set must contain non-empty enforcer names")
            parsed_enforcers = frozenset(items)
        if enforcer_id is not None:
            if not isinstance(enforcer_id, str) or not enforcer_id:
                raise GateRefused("enforcer_id must be a non-empty string")
            if parsed_enforcers is not None and enforcer_id not in parsed_enforcers:
                raise GateRefused("enforcer_id must belong to enforcer_set")
        file_backed_versions = getattr(versions, "path", None) is not None
        file_backed_fence = fence_store is not None and getattr(fence_store, "path", None) is not None
        if file_backed_versions or file_backed_fence:
            if parsed_enforcers is None:
                raise GateRefused("enforcer_set is mandatory when using a file-backed store (CD-P-2300/2301)")
            if enforcer_id is None:
                raise GateRefused("enforcer_id is mandatory when using a file-backed store (CD-P-2300/2301)")
        if (parsed_enforcers is None) != (enforcer_id is None):
            raise GateRefused("enforcer_set and enforcer_id must be configured together")
        # Legacy enforcer_set=None with any file-backed store is rejected above; enforce owning-process
        # and closed checks on ALL file-backed store handles (including exclusive_owner=False opt-out
        # handles), and enforce single live GateVerifier ownership on exclusive-owner handles so two
        # live verifiers can never share one store object.
        if file_backed_versions:
            v_check = getattr(versions, "_check_owner_process", None)
            if callable(v_check):
                v_check()
            elif getattr(versions, "_closed", False):
                raise GateRefused("the version store handle is closed")
            if getattr(versions, "_exclusive_owner", False):
                prev_v_ref = getattr(versions, "_attached_verifier", None)
                if prev_v_ref is not None and prev_v_ref() is not None:
                    raise GateRefused("version store handle is already attached to another live GateVerifier")
        if file_backed_fence:
            f_check = getattr(fence_store, "_check_owner_process", None)
            if callable(f_check):
                f_check()
            elif getattr(fence_store, "_closed", False):
                raise GateRefused("the local fence store handle is closed")
            if getattr(fence_store, "_exclusive_owner", False):
                prev_f_ref = getattr(fence_store, "_attached_verifier", None)
                if prev_f_ref is not None and prev_f_ref() is not None:
                    raise GateRefused("local fence store handle is already attached to another live GateVerifier")
        self._policy_lock = threading.Lock()
        self._policy_commit_lock = threading.Lock()
        self._policy_inflight: int = 0
        self._reload_inflight: int = 0
        self._pin_state: tuple[Pins, int] = (pins, 0)
        self._verify = verify
        self.versions = versions
        self._head = head
        self._public = public_records
        self._forbidden = frozenset(forbidden_keys)
        self._clock = clock
        self._head_max_age = float(head_max_age)
        self._routes: dict[str, _RouteState] = {}
        self._fence_store = fence_store
        self._enforcer_set = parsed_enforcers
        self._enforcer_id = enforcer_id
        self._allow_raw_published_index = allow_raw_published_index
        # R1H-M1 / K-H1: reconcile defaults to REQUIRED when a fence_store or enforcer_set is configured.
        # K-M1: track reconcile state per route so reconciling R1 never releases R2.
        need_reconcile = (
            require_reconcile
            if require_reconcile is not None
            else (fence_store is not None or parsed_enforcers is not None)
        )
        self._reconcile_all_needed: bool = need_reconcile
        self._reconciled_routes: set[str] = set()
        self._routes_needing_reconcile: set[str] = set()
        self._fence_error: Optional[str] = None
        self._journal_probe_error: Optional[str] = None
        self._floor_write_error: Optional[str] = None
        self._spent_readback_errors: dict[str, str] = {}
        self.reconcile_log: list[dict[str, Any]] = []
        self._head_init_read_ok: bool = False
        self._head_init_snapshot_ok: bool = False
        self._head_init_floors: dict[str, int] = {}
        self._head_observed_floors: dict[str, int] = {}
        self._head_persisted_floors: dict[str, int] = {}
        self._head_snapshotted_routes: set[str] = set()
        self._retired_observed_floors: dict[str, int] = {}
        self._recovery_observed_floors: dict[str, int] = {}
        self._local_highest_floors: dict[str, int] = {}
        self._public_init_bulk_read_ok: bool = False
        self._public_init_snapshot_ok: bool = False
        self._public_init_floors: dict[str, int] = {}
        self._public_observed_floors: dict[str, int] = {}
        self._public_persisted_floors: dict[str, int] = {}
        self._public_snapshotted_routes: set[str] = set()
        self._zero_verified_routes: set[str] = set()
        # Per-verifier locks:
        # - `_op_lock` (main): serializes retire_route, non-stop submit (and uncontended two-key
        #   revoke), reconcile, recover_version_store, complete_clear, and observe_route.
        # - `_stop_lock` (in-memory leaf): serializes ONLY brief in-memory stop/fence/restore-mark
        #   state updates and snapshots; NEVER held across disk I/O, store locks, head/network/public
        #   reads, or VersionStore writes. One-key stop admission and `mark_restored()` NEVER acquire
        #   `_op_lock`, and if `_stop_lock` is ever busy, stops enter lock-free `_pending_stops` and
        #   restoration marks stay in lock-free `_restore_pending_*` so neither is ever refused for
        #   lock contention.
        # - `_policy_lock` (in-memory leaf): serializes `pins.setter`, `_policy_op_guard()`
        #   (including one-key stop admission), `_pin_state`, `_policy_inflight`, `_reload_inflight`,
        #   and `_fence_error` latching; NEVER held across disk I/O (`os.replace`/`unlink`),
        #   callbacks, or other locks (strict inner leaf).
        # - `_policy_commit_lock` (commit/reload mutex): serializes ONLY checked file/in-memory
        #   commit syscalls (`os.replace` / `jpath.unlink` / `self._data = raw` inside
        #   `_policy_commit_guard()`) against fence-store reload start (`_policy_op_guard(reload=True)`).
        #   NEVER acquired by one-key stop admission (`submit()`), `_policy_op_guard(reload=False)`,
        #   `pins.setter`, `_latch_fence_error()`, `_stop_lock` holders, `authorize()`,
        #   `effective_scope()`, or `close()`/`__del__()`, so a stalled disk commit can NEVER delay
        #   an unrelated stop.
        # Strict acyclic lock order: `_op_lock -> _stop_lock -> _policy_lock` (strict inner leaf),
        # `_op_lock -> _store_file_lock(main) -> _store_file_lock(journal) -> _policy_commit_lock ->
        # _policy_lock` (strict inner leaf), and `_store_file_lock -> _FORK_LOCK`
        # (`_stop_lock` is never nested with store locks or `_policy_commit_lock`). NEVER acquired by
        # authorize(), effective_scope(), or close()/__del__(). Neither lock is reset by
        # os.register_at_fork: a forked child must construct fresh stores and a fresh GateVerifier
        # rather than reusing an inherited one.
        self._op_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stop_seq: int = 0
        self._route_stop_seq: dict[str, int] = {}
        self._route_clear_gen: dict[str, int] = {}
        self._pending_stops: dict[tuple[str, str], _Admitted] = {}
        self._unsaved_stop_routes: set[str] = set()
        self._unsaved_two_key_pending_clears: set[tuple[str, str]] = set()
        self._pending_open_installs: dict[str, tuple[str, int]] = {}
        self._restore_pending_all: bool = False
        self._restore_pending_routes: set[str] = set()
        self._restore_pending_marks: list[tuple[object, Optional[str]]] = []
        self._restore_gen: int = 0
        self._last_complete_clear_reason: Optional[str] = None
        if file_backed_versions and getattr(versions, "_exclusive_owner", False):
            versions._attached_verifier = weakref.ref(self)
        if file_backed_fence and getattr(fence_store, "_exclusive_owner", False):
            fence_store._attached_verifier = weakref.ref(self)
        if self._fence_store is not None:
            self._load_fence_store()
        if self._enforcer_set is not None:
            self._capture_head_recovery_floors()
            self._capture_public_recovery_floors()
            for r in parsed_known_routes:
                self.observe_route(r)

    def close(self) -> None:
        """r1w-P4 / r1az / close-out GPT-N1: release single-owner store locks held by this
        verifier's stores within one shared bounded deadline so an orphaned `_FORK_LOCK` fails
        closed without hanging; always attempts fence-store close even if version-store close
        fails, preserving the first failure and attaching any second non-interrupt close error
        best-effort."""
        first_exc: Optional[BaseException] = None
        prev_deadline = getattr(_CLOSE_DEADLINE_TLS, "deadline", None)
        _CLOSE_DEADLINE_TLS.deadline = time.monotonic() + max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
        try:
            v_close = getattr(self.versions, "close", None)
            if callable(v_close):
                try:
                    v_close()
                except BaseException as exc:
                    first_exc = exc
            if self._fence_store is not None:
                f_close = getattr(self._fence_store, "close", None)
                if callable(f_close):
                    try:
                        f_close()
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except BaseException as exc:
                        if first_exc is None:
                            first_exc = exc
                        else:
                            _attach_cleanup_exit_error(first_exc, exc, label="fence store close")
        finally:
            if prev_deadline is None:
                try:
                    delattr(_CLOSE_DEADLINE_TLS, "deadline")
                except AttributeError:
                    pass
            else:
                _CLOSE_DEADLINE_TLS.deadline = prev_deadline
        if first_exc is not None:
            if isinstance(first_exc, GateRefused) and "_FORK_LOCK busy" in str(first_exc):
                self._latch_fence_error(str(first_exc))
            raise first_exc

    def __copy__(self) -> Any:
        raise GateRefused("gate verifier handles cannot be copied or pickled")

    def __deepcopy__(self, _memo: Any) -> Any:
        raise GateRefused("gate verifier handles cannot be copied or pickled")

    def __getstate__(self) -> Any:
        raise GateRefused("gate verifier handles cannot be copied or pickled")

    def __enter__(self) -> "GateVerifier":
        return self

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
        try:
            self.close()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as close_exc:
            if exc_type is not None or exc is not None:
                if exc is not None:
                    _attach_cleanup_exit_error(exc, close_exc, label="gate verifier close __exit__")
                return False
            raise
        return False

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001 - safe during interpreter shutdown
            pass

    class _PolicyOpGuard:
        """r1ar / r1as / r1at / r1au / r1ay / r1az: class-based context manager for
        `_policy_op_guard()` so `__exit__` never assigns `exc.__traceback__` or mutates
        propagating frozen exceptions. On any exception/BaseException exit when `reload=True`,
        atomically invalidates policy epoch and latches `_fence_error` under `_policy_lock`
        BEFORE decrementing `_reload_inflight` so stale pre-reload authority cannot be reused."""

        def __init__(self, verifier: "GateVerifier", *, reload: bool = False) -> None:
            self._verifier = verifier
            self._reload = reload
            self._entered: bool = False
            self._enter_epoch: int = -1

        def __enter__(self) -> tuple[Pins, int]:
            if self._reload:
                commit_lock = self._verifier._policy_commit_lock
                commit_acquired: Any = False
                try:
                    try:
                        commit_acquired = commit_lock.acquire(
                            timeout=max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
                        )
                        if not commit_acquired:
                            raise GateRefused("policy commit lock busy") from None
                        with self._verifier._policy_lock:
                            self._verifier._policy_inflight += 1
                            self._verifier._reload_inflight += 1
                            pins_snap, epoch_snap = self._verifier._pin_state
                            self._enter_epoch = epoch_snap
                            self._entered = True
                    finally:
                        if commit_acquired:
                            commit_acquired = commit_lock.release()
                finally:
                    if commit_acquired:
                        commit_acquired = commit_lock.release()
            else:
                with self._verifier._policy_lock:
                    self._verifier._policy_inflight += 1
                    pins_snap, epoch_snap = self._verifier._pin_state
                    self._enter_epoch = epoch_snap
                    self._entered = True
            return pins_snap, epoch_snap

        def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
            if not self._entered:
                return False
            self._entered = False
            try:
                with self._verifier._policy_lock:
                    if self._reload:
                        if exc_type is not None or exc is not None:
                            cur_p, cur_e = self._verifier._pin_state
                            if cur_e == self._enter_epoch:
                                self._verifier._pin_state = (cur_p, cur_e + 1)
                            if self._verifier._fence_error is None:
                                err_name = (
                                    type(exc).__name__
                                    if exc is not None
                                    else (exc_type.__name__ if exc_type is not None else "BaseException")
                                )
                                self._verifier._fence_error = (
                                    f"fence store reload interrupted ({err_name})"
                                )
                        self._verifier._reload_inflight -= 1
                    self._verifier._policy_inflight -= 1
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exit_exc:
                if exc_type is not None or exc is not None:
                    if exc is not None:
                        _attach_cleanup_exit_error(exc, exit_exc, label="policy op guard __exit__")
                    return False
                raise
            return False

    def _policy_op_guard(self, *, reload: bool = False) -> "GateVerifier._PolicyOpGuard":
        """r1ar / r1as / r1at / r1au (M1/L2/M4/U3) / r1ay: serialize submit, complete_clear,
        retire_route, recover_version_store, reconcile/head-stop admission, fence-store
        reload/merge, save_route, compact_stop_journal, and save_retired_proof with `pins.setter`,
        and track in-flight reloads (`_reload_inflight`) so a concurrent or failed reload
        immediately revokes save/compaction authority. While `_policy_inflight > 0`, any pin
        change refuses with a typed `GateRefused('pins: pin_change_in_flight: ...')` without
        blocking concurrent stops or holding `_policy_lock` across disk I/O. When `reload=True`,
        acquires `_policy_commit_lock -> _policy_lock` briefly on entry (releasing both before any
        I/O) to linearize reload start against any in-flight checked commit; `reload=False`
        (including stop admission) acquires ONLY leaf `_policy_lock` and NEVER waits on
        `_policy_commit_lock`. Class-based so frozen exceptions propagate intact."""
        return self._PolicyOpGuard(self, reload=reload)

    def _latch_fence_error(self, err_msg: str, *, bump_epoch: bool = False) -> None:
        """r1au (U3/R1-L1): latch `_fence_error` (and optionally bump policy epoch on failed
        reload) under leaf `_policy_lock` without waiting on `_policy_commit_lock`."""
        with self._policy_lock:
            if bump_epoch:
                cur_p, cur_e = self._pin_state
                self._pin_state = (cur_p, cur_e + 1)
            self._fence_error = err_msg

    def _has_live_policy_authority(self, snap_pins: Pins, snap_epoch: int) -> bool:
        """r1as (M1): True iff `snap_pins`/`snap_epoch` are still the active policy state,
        no fence-store reload is currently in flight, and `_fence_error` is not latched."""
        with self._policy_lock:
            cur_pins, cur_epoch = self._pin_state
            return (
                cur_epoch == snap_epoch
                and cur_pins == snap_pins
                and self._reload_inflight == 0
                and self._fence_error is None
            )

    class _PolicyCommitGuard:
        """r1at / r1au / r1ay: class-based context manager for `_policy_commit_guard()` so
        `__exit__` never assigns `exc.__traceback__` or mutates propagating frozen exceptions."""

        def __init__(self, verifier: "GateVerifier", snap_pins: Pins, snap_epoch: int) -> None:
            self._verifier = verifier
            self._snap_pins = snap_pins
            self._snap_epoch = snap_epoch
            self._entered: bool = False

        def __enter__(self) -> None:
            commit_lock = self._verifier._policy_commit_lock
            commit_acquired: Any = False
            inflight_inc = False
            published = False
            try:
                try:
                    commit_acquired = commit_lock.acquire(
                        timeout=max(0.0, float(STORE_LOCK_TIMEOUT_SECONDS))
                    )
                    if not commit_acquired:
                        raise _PolicyAuthorityRevoked("policy commit lock busy") from None
                    with self._verifier._policy_lock:
                        cur_pins, cur_epoch = self._verifier._pin_state
                        if not (
                            cur_epoch == self._snap_epoch
                            and cur_pins == self._snap_pins
                            and self._verifier._reload_inflight == 0
                            and self._verifier._fence_error is None
                        ):
                            raise _PolicyAuthorityRevoked("policy authority invalidated before commit")
                        self._verifier._policy_inflight += 1
                        inflight_inc = True
                    self._entered = True
                    published = True
                finally:
                    if not published:
                        try:
                            if self._entered:
                                try:
                                    self._entered = False
                                except BaseException:
                                    try:
                                        object.__setattr__(self, "_entered", False)
                                    except BaseException:
                                        pass
                        finally:
                            try:
                                if inflight_inc:
                                    with self._verifier._policy_lock:
                                        self._verifier._policy_inflight -= 1
                                        inflight_inc = False
                            finally:
                                if commit_acquired:
                                    commit_acquired = commit_lock.release()
            finally:
                if not published:
                    try:
                        if self._entered:
                            try:
                                object.__setattr__(self, "_entered", False)
                            except BaseException:
                                pass
                    finally:
                        try:
                            if inflight_inc:
                                with self._verifier._policy_lock:
                                    self._verifier._policy_inflight -= 1
                                    inflight_inc = False
                        finally:
                            if commit_acquired:
                                commit_acquired = commit_lock.release()

        def _exit_guarded(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
            if not self._entered:
                return False
            commit_lock = self._verifier._policy_commit_lock
            need_release: Any = True
            inflight_pending = True
            cleanup_exc: Optional[BaseException] = None
            try:
                try:
                    self._entered = False
                except BaseException as err:
                    try:
                        object.__setattr__(self, "_entered", False)
                    except BaseException:
                        pass
                    if isinstance(err, (KeyboardInterrupt, SystemExit)):
                        raise
                    cleanup_exc = err
                try:
                    with self._verifier._policy_lock:
                        self._verifier._policy_inflight -= 1
                        inflight_pending = False
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as err:
                    if cleanup_exc is None:
                        cleanup_exc = err
                try:
                    need_release = commit_lock.release()
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as err:
                    if cleanup_exc is None:
                        cleanup_exc = err
            finally:
                try:
                    if inflight_pending:
                        try:
                            with self._verifier._policy_lock:
                                self._verifier._policy_inflight -= 1
                                inflight_pending = False
                        except BaseException:
                            pass
                finally:
                    if need_release:
                        need_release = commit_lock.release()
            if cleanup_exc is not None:
                if exc_type is not None or exc is not None:
                    if exc is not None:
                        _attach_cleanup_exit_error(
                            exc, cleanup_exc, label="policy commit guard __exit__"
                        )
                    return False
                raise cleanup_exc
            return False

        def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> bool:
            try: return self._exit_guarded(exc_type, exc, _tb)
            finally:
                if self._entered:
                    try:
                        object.__setattr__(self, "_entered", False)
                    except BaseException:
                        pass
                    try:
                        with self._verifier._policy_lock:
                            self._verifier._policy_inflight -= 1
                    finally:
                        self._verifier._policy_commit_lock.release()

    def _policy_commit_guard(
        self, snap_pins: Pins, snap_epoch: int
    ) -> "GateVerifier._PolicyCommitGuard":
        """r1at / r1au (M1/U3) / r1ay: hold separate `_policy_commit_lock` (NEVER leaf
        `_policy_lock`) across the actual commit syscall (`os.replace` / `jpath.unlink` / in-memory
        store commit) so neither a concurrent reload start (`_reload_inflight > 0`) nor a failed
        reload's epoch invalidation / `_fence_error` latch can race between the authority check
        and the commit, while a stalled disk commit can NEVER delay unrelated stop admission or
        `pins.setter`. Class-based so frozen exceptions propagate intact."""
        return self._PolicyCommitGuard(self, snap_pins, snap_epoch)

    def _reverify_stale_spent_proofs(
        self,
        route_id: str,
        stale_proofs: Mapping[str, Record],
        use_pins: Pins,
    ) -> dict[str, Record]:
        """r1as (R1-L2): re-verify prior-epoch ordinary `state.spent` clearing proofs OUTSIDE
        `_stop_lock` against `use_pins.admitted_two_key_slot_of` (pure CPU signature check;
        entries in `state.spent` already passed own-node readback). Returns `{digest: proof}`
        for entries valid under `use_pins` so already-cleared stops can be cleaned up on valid
        pin rotation without waiting for a clean reload."""
        if not stale_proofs or not use_pins.distinct():
            return {}
        verified: dict[str, Record] = {}
        for digest, proof_rec in stale_proofs.items():
            if not isinstance(proof_rec, Record):
                continue
            if not _is_valid_spent_proof_record(route_id, digest, proof_rec):
                continue
            if set(self._signers(proof_rec, use_pins.admitted_two_key_slot_of)) == {"A", "B"}:
                verified[digest] = proof_rec
        return verified

    @property
    def pins(self) -> Pins:
        return self._pin_state[0]

    @pins.setter
    def pins(self, value: Pins) -> None:
        if not isinstance(value, Pins):
            raise GateRefused("pins: invalid_pins: expected Pins instance")
        pinned = (
            {k for k in (value.key_a, value.key_b, value.spare_a, value.spare_b) if k}
            | set(value.retired) | set(value.retired_a) | set(value.retired_b)
        )
        if pinned & self._forbidden:
            raise GateRefused("an operator, server or agent key is never a gate key")
        with self._policy_lock:
            if self._policy_inflight > 0:
                raise GateRefused(
                    "pins: pin_change_in_flight: cannot change gate pins while a submit, "
                    "clear, retire, reconcile, recovery, fence store save, or reload is in flight"
                )
            cur_pins, cur_epoch = self._pin_state
            if cur_pins != value:
                self._pin_state = (value, cur_epoch + 1)

    @property
    def journal_probe_error(self) -> Optional[str]:
        """r1w-P6: read-only surface for latched stop side-journal probe/compaction errors."""
        return self._journal_probe_error

    @property
    def floor_error(self) -> Optional[str]:
        """Read-only surface for durable floor-write errors (R1K-L3; never silently swallowed)."""
        return self._floor_write_error

    @property
    def last_complete_clear_reason(self) -> Optional[str]:
        """r1af: read-only diagnostic surface for the last complete_clear() refusal (None on success)."""
        return self._last_complete_clear_reason

    def _store_basename(self, store: Any, fallback: str) -> str:
        """Return a store's basename safely, never raising if a custom store `.path` property faults."""
        try:
            p = getattr(store, "path", None)
            if isinstance(p, (str, Path)):
                name = Path(p).name
                return name or fallback
        except Exception:  # noqa: BLE001 - secondary accessor failure must never mask refusal
            pass
        return fallback

    def _format_recover_error(self, exc: Exception, path_name: str) -> str:
        """Sanitize OSError and any path-bearing exception via `_format_safe_io_error` while
        preserving pathless non-OSError messages (e.g. transient adapter errors)."""
        if isinstance(exc, (OSError, GateRefused)):
            return _format_safe_io_error(exc, path_name)
        raw_msg = str(exc)
        if "/" in raw_msg or "\\" in raw_msg:
            return _format_safe_io_error(exc, path_name)
        return raw_msg

    def _record_floor_write_error(
        self, context: str, exc: Exception, *, store_kind: str = "version"
    ) -> str:
        if store_kind == "fence" and self._fence_store is not None:
            store_name = self._store_basename(self._fence_store, "<fence_store>")
        else:
            store_name = self._store_basename(self.versions, "<version_store>")
        safe_detail = _format_safe_io_error(exc, store_name)
        msg = f"durable floor write failed during {context} ({safe_detail})"
        self._floor_write_error = msg
        _LOG.warning("gate_rv %s", msg)
        return msg

    def _binding_key(self) -> Optional[str]:
        """Fix round 1j (R1I-M1 N4): cross-store marker bindings are keyed STRICTLY by enforcer_id,
        never by filesystem path."""
        return self._enforcer_id

    def _mem_local_highest(self, route_id: str) -> int:
        st = self._routes.get(route_id)
        own = st.top.version if st is not None and st.top is not None else 0
        return max(self._local_highest_floors.get(route_id, 0), own)

    def _record_local_highest(self, route_id: str, version: int) -> None:
        if _whole(version) and version > self._local_highest_floors.get(route_id, 0):
            self._local_highest_floors[route_id] = version

    def _read_local_highest(self, route_id: str) -> int:
        """Read raw `versions.highest(route_id)` while monotonically retaining it in
        `_local_highest_floors` so a pending route never forgets a higher local version across
        a subsequent store outage, while callers still detect a reset/tampered store."""
        try:
            val = self.versions.highest(route_id)
        except GateRefused as exc:
            raise _VersionStoreReadFault(str(exc)) from None
        if not _whole(val) or val < 0:
            raise _VersionStoreReadFault("the version store gave no whole number")
        self._record_local_highest(route_id, val)
        return val

    def _observed_local_highest(self, route_id: str) -> int:
        """Monotonic highest local version observed for `route_id` (disk + retained memory)."""
        disk_hi = self._read_local_highest(route_id)
        return max(disk_hi, self._mem_local_highest(route_id))

    def _mem_retired_floor(self, route_id: str) -> int:
        return self._retired_observed_floors.get(route_id, 0)

    def _record_retired_floor(self, route_id: str, version: int) -> None:
        """r1at (M3): monotonically retain a validated retired_floor observation in
        `_retired_observed_floors` so a subsequent store read fault or outage never loses
        a newly observed retirement."""
        if _whole(version) and version > self._retired_observed_floors.get(route_id, 0):
            self._retired_observed_floors[route_id] = version

    def _record_confirmed_retirement(self, route_id: str, version: int) -> None:
        """r1au (U2): retain a confirmed VersionStore retirement monotonically in memory and
        clear any superseded head watermarks <= version immediately upon write success,
        independently of subsequent backup cleanup, rebind, or `_stop_lock` acquisition."""
        self._record_retired_floor(route_id, version)
        if self._head_observed_floors.get(route_id, 0) <= version:
            self._head_observed_floors.pop(route_id, None)
        if self._head_persisted_floors.get(route_id, 0) <= version:
            self._head_persisted_floors.pop(route_id, None)

    def _read_local_retired_floor(self, route_id: str) -> int:
        """r1at (M3): read raw `versions.retired_floor(route_id)` while monotonically retaining
        validated observations in `_retired_observed_floors` so a subsequent read fault or outage
        never loses a newly observed retirement, while callers still observe raw disk values for
        exact equality/reset checks."""
        try:
            val = self.versions.retired_floor(route_id)
        except GateRefused as exc:
            raise _VersionStoreReadFault(str(exc)) from None
        if not _whole(val) or val < 0:
            raise _VersionStoreReadFault("the version store gave no whole number for retired floor")
        self._record_retired_floor(route_id, val)
        return val

    def _mem_recovery_floor(self, route_id: str) -> int:
        return max(
            self._recovery_observed_floors.get(route_id, 0),
            self._public_init_floors.get(route_id, 0),
            self._head_init_floors.get(route_id, 0),
        )

    def _mem_observed_public_floor(self, route_id: str) -> int:
        return max(
            self._public_observed_floors.get(route_id, 0),
            self._public_persisted_floors.get(route_id, 0),
            self._public_init_floors.get(route_id, 0),
        )

    def _mem_observed_head_floor(self, route_id: str, *, retired: Optional[int] = None) -> int:
        ret = self._mem_retired_floor(route_id) if retired is None else retired
        obs_h = self._head_observed_floors.get(route_id, 0)
        pers_h = self._head_persisted_floors.get(route_id, 0)
        init_h = self._head_init_floors.get(route_id, 0)
        return max(
            obs_h if obs_h > ret else 0,
            pers_h if pers_h > ret else 0,
            init_h if init_h > ret else 0,
        )

    def _recovery_floor(self, route_id: str) -> int:
        getter = getattr(self.versions, "recovery_floor", None)
        disk_floor = 0
        if callable(getter):
            try:
                val = getter(route_id)
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            if not _whole(val) or val < 0:
                raise _VersionStoreReadFault("the version store gave no whole number for recovery floor")
            disk_floor = val
            if disk_floor > self._recovery_observed_floors.get(route_id, 0):
                self._recovery_observed_floors[route_id] = disk_floor
        return max(disk_floor, self._mem_recovery_floor(route_id))

    def _observed_public_floor(self, route_id: str) -> int:
        """INV-L1 (R1K-M1): monotonic highest own-node public-record version ever observed for `route_id`."""
        getter = getattr(self.versions, "public_floor", None)
        disk_pf = 0
        if callable(getter):
            try:
                val = getter(route_id)
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            if not _whole(val) or val < 0:
                raise _VersionStoreReadFault("the version store gave no whole number for public floor")
            disk_pf = val
            if disk_pf > self._public_persisted_floors.get(route_id, 0):
                self._public_persisted_floors[route_id] = disk_pf
        return max(disk_pf, self._mem_observed_public_floor(route_id))

    def _all_observed_public_floors(self) -> dict[str, int]:
        out: dict[str, int] = {}
        snap_fn = getattr(self.versions, "public_floors_snapshot", None)
        if callable(snap_fn):
            try:
                snap = snap_fn()
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            for r, v in snap.items():
                if v > out.get(r, 0):
                    out[r] = v
                if v > self._public_persisted_floors.get(r, 0):
                    self._public_persisted_floors[r] = v
        for src in (self._public_observed_floors, self._public_persisted_floors, self._public_init_floors):
            for r, v in src.items():
                if v > out.get(r, 0):
                    out[r] = v
        return out

    def _record_observed_public_floor(self, route_id: str, version: int, *, context: str = "public_floor") -> None:
        if version <= 0:
            return
        if version > self._public_observed_floors.get(route_id, 0):
            self._public_observed_floors[route_id] = version
        recorder = getattr(self.versions, "record_public_floor", None)
        if callable(recorder):
            try:
                recorder(route_id, version)
                if version > self._public_persisted_floors.get(route_id, 0):
                    self._public_persisted_floors[route_id] = version
            except Exception as exc:  # noqa: BLE001
                msg = self._record_floor_write_error(context, exc)
                raise GateRefused(msg) from None

    def _retired_floor(self, route_id: str) -> int:
        """r1q M-1 (Option A): highest authenticated two-key route-retirement version observed for `route_id`."""
        getter = getattr(self.versions, "retired_floor", None)
        disk_rf = 0
        if callable(getter):
            try:
                val = getter(route_id)
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            if not _whole(val) or val < 0:
                raise _VersionStoreReadFault("the version store gave no whole number for retired floor")
            disk_rf = val
            if disk_rf > self._retired_observed_floors.get(route_id, 0):
                self._retired_observed_floors[route_id] = disk_rf
        return max(disk_rf, self._mem_retired_floor(route_id))

    def _all_retired_floors(self) -> dict[str, int]:
        """r1q M-1 (Option A): read-only monotonic view of all durably recorded route-retirement floors."""
        out: dict[str, int] = {}
        snap_fn = getattr(self.versions, "retired_floors_snapshot", None)
        if callable(snap_fn):
            try:
                snap = snap_fn()
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            for r, v in snap.items():
                if not isinstance(r, str) or not r or not _whole(v) or v < 0:
                    raise _VersionStoreReadFault("the version store gave no whole number for retired floor")
                if v > out.get(r, 0):
                    out[r] = v
                if v > self._retired_observed_floors.get(r, 0):
                    self._retired_observed_floors[r] = v
        for r, v in self._retired_observed_floors.items():
            if v > out.get(r, 0):
                out[r] = v
        return out

    def _observed_head_floor(self, route_id: str) -> int:
        """T-H1 / r1q M-1 / r1aq M1 (CD-P-2300): durable monotonic highest verified committed-head version
        observed for `route_id` (excluding watermarks retired at or above their version)."""
        ret = self._retired_floor(route_id)
        getter = getattr(self.versions, "head_floor", None)
        disk_hf = 0
        if callable(getter):
            try:
                val = getter(route_id)
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            if not _whole(val) or val < 0:
                raise _VersionStoreReadFault("the version store gave no whole number for head floor")
            if val > ret:
                disk_hf = val
                if disk_hf > self._head_persisted_floors.get(route_id, 0):
                    self._head_persisted_floors[route_id] = disk_hf
        return max(disk_hf, self._mem_observed_head_floor(route_id, retired=ret))

    def _all_observed_head_floors(self) -> dict[str, int]:
        """H1 / r1q M-1 / r1aq M1: read-only monotonic view of all active (unretired) observed committed-head
        watermarks across VersionStore and memory (including retained persisted floors)."""
        retired = self._all_retired_floors()
        out: dict[str, int] = {}
        snap_fn = getattr(self.versions, "head_floors_snapshot", None)
        if callable(snap_fn):
            try:
                snap = snap_fn()
            except GateRefused as exc:
                raise _VersionStoreReadFault(str(exc)) from None
            for r, v in snap.items():
                if not isinstance(r, str) or not r or not _whole(v) or v < 0:
                    raise _VersionStoreReadFault("the version store gave no whole number for head floor")
                if v <= retired.get(r, 0):
                    continue
                if v > out.get(r, 0):
                    out[r] = v
                if v > self._head_persisted_floors.get(r, 0):
                    self._head_persisted_floors[r] = v
        for src in (self._head_observed_floors, self._head_persisted_floors, self._head_init_floors):
            for r, v in src.items():
                if v <= retired.get(r, 0):
                    continue
                if v > out.get(r, 0):
                    out[r] = v
        return out

    def _advance_head_watermarks(
        self, updates: Mapping[str, int], *, context: str = "head_floor", persist: bool = True
    ) -> Optional[str]:
        """H1 / M1 / r1q M-1: monotonically advance per-route committed-head watermarks for EVERY valid
        (r, v > 0) not superseded by a durable route retirement in memory and durably in VersionStore via ONE
        batched record_head_floors(updates) write. Surfaces durable write failures via _floor_write_error."""
        try:
            retired = self._all_retired_floors()
        except Exception as exc:  # noqa: BLE001
            _LOG.warning(
                "gate_rv _advance_head_watermarks could not read durable retired floors (%s); using in-memory view",
                type(exc).__name__,
            )
            retired = dict(self._retired_observed_floors)
        valid: dict[str, int] = {}
        for route_id, version in updates.items():
            if not isinstance(route_id, str) or not route_id or not _whole(version) or version <= 0:
                continue
            if version <= retired.get(route_id, 0):
                continue
            if version > valid.get(route_id, 0):
                valid[route_id] = version
        if not valid:
            return None
        for route_id, version in valid.items():
            if version > self._head_observed_floors.get(route_id, 0):
                self._head_observed_floors[route_id] = version
        if not persist:
            return None
        to_persist = {
            r: v for r, v in valid.items() if v > self._head_persisted_floors.get(r, 0)
        }
        uncertain = bool(getattr(self.versions, "durability_uncertain", False))
        if not to_persist and not uncertain:
            return None
        batch_recorder = getattr(self.versions, "record_head_floors", None)
        if callable(batch_recorder):
            try:
                batch_recorder(to_persist if to_persist else valid)
                for r, v in to_persist.items():
                    if v > self._head_persisted_floors.get(r, 0):
                        self._head_persisted_floors[r] = v
            except Exception as exc:  # noqa: BLE001
                return self._record_floor_write_error(context, exc)
            return None
        recorder = getattr(self.versions, "record_head_floor", None)
        if callable(recorder):
            for r, v in (to_persist if to_persist else valid).items():
                try:
                    recorder(r, v)
                    if v > self._head_persisted_floors.get(r, 0):
                        self._head_persisted_floors[r] = v
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error(context, exc)
        return None

    def _advance_head_watermark(
        self, route_id: str, version: int, *, context: str = "head_floor", persist: bool = True
    ) -> Optional[str]:
        """T-H1: single-route wrapper over _advance_head_watermarks."""
        return self._advance_head_watermarks({route_id: version}, context=context, persist=persist)

    def _read_verified_head_snapshot(
        self, route_id: Optional[str] = None, *, persist_watermark: bool = True
    ) -> tuple[Optional[Mapping[str, Any]], Optional[str]]:
        """T-H1 / H1 / T-M4 / r1p-L3: read ONE committed-head snapshot, verify proven + finite committed_at +
        fresh age, and IMMEDIATELY advance the durable monotonic per-route committed-head watermark for EVERY
        valid (r, hv > 0) in route_versions (with or without route_id, including reads that end in refusal) via
        one batched VersionStore.record_head_floors() write. Malformed route_versions entries are skipped and
        logged without dropping valid ones."""
        try:
            head = self._head.read()
        except Exception as exc:  # noqa: BLE001 - no head = refused
            return None, f"the gate head cannot be read ({type(exc).__name__})"
        if not isinstance(head, Mapping) or head.get("proven") is not True:
            return None, "the gate head is not proven"
        committed = head.get("committed_at")
        if not _finite(committed):
            return None, "the gate head has no finite time"
        now = self._now()
        if now is None:
            return None, "this enforcer has no finite time"
        age = now - float(committed)
        if not math.isfinite(age) or age < 0 or age > self._head_max_age:
            return None, "the gate head is stale"
        rv = head.get("route_versions")
        if isinstance(rv, Mapping):
            valid_positive: dict[str, int] = {}
            for r, hv in rv.items():
                if not isinstance(r, str) or not r or not _whole(hv) or hv < 0:
                    _LOG.warning(
                        "gate_rv invalid head route_versions entry in verified snapshot (route=%r, version=%r)",
                        r,
                        hv,
                    )
                    continue
                if hv > 0:
                    valid_positive[r] = hv
            if valid_positive:
                err = self._advance_head_watermarks(
                    valid_positive, context="verified_head_snapshot", persist=persist_watermark
                )
                if err is not None:
                    return head, err
        return head, None

    def _flush_pending_floors(self, *, mark_snapshotted: bool = True) -> Optional[str]:
        """Retry persisting all in-memory floors to VersionStore so a transient disk error can recover cleanly
        during reconcile() or recover_version_store(). M1: if durability is uncertain from a prior write failure,
        runs a real file + parent-dir fsync barrier before clearing _floor_write_error; stays fail closed if any
        durable floor write or barrier still fails."""
        rec_fn = getattr(self.versions, "record_recovery_floor", None)
        pub_fn = getattr(self.versions, "record_public_floor", None)
        head_batch_fn = getattr(self.versions, "record_head_floors", None)
        head_fn = getattr(self.versions, "record_head_floor", None)
        all_rec: dict[str, int] = {}
        for src in (self._public_init_floors, self._head_init_floors):
            for r, v in src.items():
                if v > all_rec.get(r, 0):
                    all_rec[r] = v
        for r, v in all_rec.items():
            if v > 0 and callable(rec_fn):
                try:
                    rec_fn(r, v)
                    if v > self._recovery_observed_floors.get(r, 0):
                        self._recovery_observed_floors[r] = v
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error("reconcile_flush_recovery_floor", exc)
        for r, v in self._public_observed_floors.items():
            if v > 0 and callable(pub_fn):
                try:
                    pub_fn(r, v)
                    if v > self._public_persisted_floors.get(r, 0):
                        self._public_persisted_floors[r] = v
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error("reconcile_flush_public_floor", exc)
        positive_heads = {r: v for r, v in self._head_observed_floors.items() if v > 0}
        if positive_heads:
            if callable(head_batch_fn):
                try:
                    head_batch_fn(positive_heads)
                    for r, v in positive_heads.items():
                        if v > self._head_persisted_floors.get(r, 0):
                            self._head_persisted_floors[r] = v
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error("reconcile_flush_head_floor", exc)
            elif callable(head_fn):
                for r, v in positive_heads.items():
                    try:
                        head_fn(r, v)
                        if v > self._head_persisted_floors.get(r, 0):
                            self._head_persisted_floors[r] = v
                    except Exception as exc:  # noqa: BLE001
                        return self._record_floor_write_error("reconcile_flush_head_floor", exc)
        # M1 / L-2: guarantee a real durability barrier ran if VersionStore was marked durability-uncertain.
        if getattr(self.versions, "durability_uncertain", False):
            ensure_fn = getattr(self.versions, "ensure_durable", None)
            if callable(ensure_fn):
                try:
                    ensure_fn()
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error("reconcile_flush_durability_barrier", exc)
        # r1q L-3 / L-2: symmetry — guarantee a real durability barrier ran if FenceStore is durability-uncertain.
        if self._fence_store is not None and getattr(self._fence_store, "durability_uncertain", False):
            f_ensure_fn = getattr(self._fence_store, "ensure_durable", None)
            if callable(f_ensure_fn):
                try:
                    f_ensure_fn()
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error(
                        "reconcile_flush_fence_durability_barrier", exc, store_kind="fence"
                    )
        self._floor_write_error = None
        if mark_snapshotted:
            if self._public_init_bulk_read_ok:
                for r, v in self._public_init_floors.items():
                    if v > 0:
                        self._public_snapshotted_routes.add(r)
                self._public_init_snapshot_ok = True
            for r, v in self._head_init_floors.items():
                if v > 0:
                    self._head_snapshotted_routes.add(r)
            if self._head_init_read_ok:
                self._head_init_snapshot_ok = True
        return None

    def _public_source_ok(self) -> bool:
        """R1K-L2: strict label check with NO default 'own_node' (missing source fails closed).
        Honest trust boundary: real cryptographic node/head/finality provenance belongs to the own-node adapter."""
        return getattr(self._public, "source", None) == "own_node"

    def _retain_seen_public_floor(self, route_id: str, ver: int, *, context: str) -> None:
        """INV-L1: monotonically retain any valid observed public version (> 0) into both public_floor and
        (when local highest == 0) recovery_floor before raising on incomplete/stale/disagreeing sources."""
        if not isinstance(route_id, str) or not route_id or not _whole(ver) or ver <= 0:
            return
        if ver > self._public_observed_floors.get(route_id, 0):
            self._public_observed_floors[route_id] = ver
        pub_fn = getattr(self.versions, "record_public_floor", None)
        if callable(pub_fn):
            try:
                pub_fn(route_id, ver)
            except Exception as exc:  # noqa: BLE001
                self._record_floor_write_error(f"{context}_public", exc)
        try:
            sv = self._read_local_highest(route_id)
        except Exception:  # noqa: BLE001
            sv = 0
        if sv == 0:
            if ver > self._public_init_floors.get(route_id, 0):
                self._public_init_floors[route_id] = ver
            rec_fn = getattr(self.versions, "record_recovery_floor", None)
            if callable(rec_fn):
                try:
                    rec_fn(route_id, ver)
                except Exception as exc:  # noqa: BLE001
                    self._record_floor_write_error(f"{context}_recovery", exc)

    def _verify_public_readback_boundary(self, route_id: str, ver: int) -> None:
        """INV-L1/L3 (R1K-M1 / R1K-L2 / R1L-L1): cross-check reported highest version `ver` against
        read(route_id, ver) (when ver > 0) AND probe read(route_id, ver + 1) is None to catch stale/omitting
        answers immediately. Cross-view highest checks (single vs bulk vs index) run alongside this so version
        gaps cannot fool split readers."""
        read_fn = getattr(self._public, "read", None)
        if not callable(read_fn):
            raise GateRefused("own-node public record reader is not callable")
        if ver > 0:
            try:
                got = read_fn(route_id, ver)
            except Exception as exc:  # noqa: BLE001
                raise GateRefused(f"own-node public record cannot be read ({type(exc).__name__})") from None
            if (not isinstance(got, Mapping) or got.get("source") != "own_node"
                    or got.get("route_id") != route_id or got.get("version") != ver):
                raise GateRefused("own-node public record readback disagreed with highest published version")
        try:
            nxt = read_fn(route_id, ver + 1)
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"own-node public record cannot be read ({type(exc).__name__})") from None
        if nxt is not None:
            # A later version exists above the reported highest! Advance monotonic floors and fail closed.
            higher = ver + 1
            if isinstance(nxt, Mapping) and _whole(nxt.get("version")) and nxt["version"] > higher:
                higher = nxt["version"]
            self._retain_seen_public_floor(route_id, higher, context="stale_probe")
            raise GateRefused("own-node public record floor is stale or incomplete (a later version is readable)")

    def _retain_partial_bulk_floors(self, vers: Any) -> None:
        """R1K-H1: an incomplete/unattested bulk response MUST NOT be cached as first use,
        yet any valid route versions it did report are still retained monotonically."""
        if not isinstance(vers, Mapping):
            return
        for r, v in vers.items():
            if not isinstance(r, str) or not r or not _whole(v) or v <= 0:
                continue
            self._retain_seen_public_floor(r, v, context="partial_bulk")

    def _retain_partial_index_floors(self, published: Any) -> None:
        """R1L-H1: an incomplete/unattested .published index MUST NOT be cached as first use,
        yet any valid route versions it did list are still retained monotonically."""
        if not isinstance(published, Mapping):
            return
        seen: dict[str, int] = {}
        for key, entry in published.items():
            if not (isinstance(key, tuple) and len(key) == 2):
                continue
            r, v = key
            if not isinstance(r, str) or not r or not _whole(v) or v < 1:
                continue
            if (not isinstance(entry, Mapping) or entry.get("source") != "own_node"
                    or entry.get("route_id") != r or entry.get("version") != v):
                continue
            if v > seen.get(r, 0):
                seen[r] = v
        for r, v in seen.items():
            self._retain_seen_public_floor(r, v, context="partial_index")

    def _read_public_single_raw(self, route_id: str) -> Optional[int]:
        """Fix round 1m (R1L-H1): raw per-route highest_version()/latest_version() query requiring explicit
        source == 'own_node' AND explicit complete is True (no silent default on mapping or bare int)."""
        single_fn = getattr(self._public, "highest_version", None) or getattr(self._public, "latest_version", None)
        if not callable(single_fn):
            return None
        try:
            got = single_fn(route_id)
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"own-node public record floor cannot be read ({type(exc).__name__})") from None
        if got is None:
            raise GateRefused("own-node public record floor returned None (missing or unavailable)")
        if isinstance(got, Mapping):
            if got.get("source") != "own_node":
                raise GateRefused("public record floor source is not own_node")
            if got.get("route_id") != route_id:
                raise GateRefused("own-node public record floor route_id missing or mismatched")
            ver = got.get("version")
            if got.get("partial") is True or got.get("complete") is not True:
                if _whole(ver) and ver > 0:
                    self._retain_seen_public_floor(route_id, ver, context="incomplete_single")
                raise GateRefused("own-node public record floor response is incomplete or lacks complete=True")
            if not _whole(ver) or ver < 0:
                raise GateRefused("own-node public record floor returned an invalid version")
            return ver
        if _whole(got) and got >= 0:
            if getattr(self._public, "source", None) != "own_node":
                raise GateRefused("public record floor source is not own_node")
            if getattr(self._public, "partial", False) or getattr(self._public, "complete", None) is not True:
                if got > 0:
                    self._retain_seen_public_floor(route_id, got, context="incomplete_single_int")
                raise GateRefused("own-node public record floor response is incomplete or lacks complete=True")
            return got
        raise GateRefused("own-node public record floor returned an invalid version")

    def _read_public_bulk_raw(self) -> Optional[dict[str, int]]:
        """Fix round 1m (R1K-H1 / R1L-H1): raw bulk highest_versions()/published_versions() query requiring
        explicit source == 'own_node' AND explicit complete is True (retaining seen versions before raising)."""
        bulk_fn = getattr(self._public, "highest_versions", None) or getattr(self._public, "published_versions", None)
        if not callable(bulk_fn):
            return None
        try:
            raw = bulk_fn()
        except Exception as exc:  # noqa: BLE001
            raise GateRefused(f"own-node public record floor cannot be read ({type(exc).__name__})") from None
        if not isinstance(raw, Mapping):
            raise GateRefused("own-node public record floor returned an invalid mapping")
        if "versions" in raw:
            if raw.get("source") != "own_node":
                raise GateRefused("public record floor source is not own_node")
            vers = raw.get("versions")
            if raw.get("partial") is True or raw.get("complete") is not True:
                self._retain_partial_bulk_floors(vers)
                raise GateRefused("own-node public record bulk floor response is incomplete or lacks complete=True")
        else:
            if getattr(self._public, "source", None) != "own_node":
                raise GateRefused("public record floor source is not own_node")
            vers = raw
            if getattr(self._public, "partial", False) or getattr(self._public, "complete", None) is not True:
                self._retain_partial_bulk_floors(vers)
                raise GateRefused("own-node public record bulk floor response is incomplete or lacks complete=True")
        if not isinstance(vers, Mapping):
            raise GateRefused("own-node public record floor versions mapping is invalid")
        out: dict[str, int] = {}
        for r, v in vers.items():
            if not isinstance(r, str) or not r or not _whole(v) or v < 0:
                raise GateRefused("own-node public record floor contains an invalid entry")
            # T-M1 (INV-M6): preserve explicit zero entries separately from absent routes.
            out[r] = v
        return out

    def _read_public_index_raw(self, *, as_primary: bool) -> Optional[dict[str, int]]:
        """Fix round 1m (R1L-H1): raw .published index is refused by default in production config
        (allow_raw_published_index=False) and permitted ONLY for explicit test doubles with explicit
        source == 'own_node' AND explicit complete is True (never defaulting complete to True)."""
        published = getattr(self._public, "published", None)
        if not isinstance(published, Mapping):
            return None
        if not self._allow_raw_published_index:
            if as_primary:
                raise GateRefused(
                    "raw .published index is only permitted for explicit test doubles "
                    "(allow_raw_published_index=True); production config must expose highest_version/highest_versions"
                )
            return None
        if not self._public_source_ok():
            raise GateRefused("public record floor source is not own_node")
        if getattr(self._public, "down", False) or getattr(self._public, "fail", False):
            raise GateRefused("own-node public record source is unavailable")
        if getattr(self._public, "partial", False) or getattr(self._public, "complete", None) is not True:
            self._retain_partial_index_floors(published)
            raise GateRefused("own-node public record index is incomplete or lacks complete=True")
        out: dict[str, int] = {}
        for key, entry in published.items():
            if not (isinstance(key, tuple) and len(key) == 2):
                raise GateRefused("own-node public record index has an invalid key")
            r, v = key
            if not isinstance(r, str) or not r or not _whole(v) or v < 0:
                raise GateRefused("own-node public record index has an invalid route or version")
            if (not isinstance(entry, Mapping) or entry.get("source") != "own_node"
                    or entry.get("route_id") != r or entry.get("version") != v):
                raise GateRefused("own-node public record index entry failed source or metadata check")
            # T-M1 (INV-M6): preserve explicit (route, 0) entries separately from absent routes.
            if r not in out or v > out[r]:
                out[r] = v
        return out

    def _read_public_versions_bulk(self) -> Optional[dict[str, int]]:
        """Fix round 1k/1l/1m (R1J-H1/M1, R1K-H1/M1/L2, R1L-H1/L1, CD-P-2300): read-only own-node public-record
        query returning {route_id: highest_published_version} for all explicitly present published routes, or None
        if the adapter provides only per-route highest_version()/latest_version(). Requires explicit complete=True
        on EVERY source type, refuses raw .published index unless allow_raw_published_index=True, cross-checks
        bulk vs per-route vs enabled index (catching version-gap split views), verifies readback on EVERY route,
        and enforces monotonic public floors. Absence in the returned dict is NEVER evidence of version 0 (INV-M6)."""
        out = self._read_public_bulk_raw()
        from_index = False
        if out is None:
            if isinstance(getattr(self._public, "published", None), Mapping):
                out = self._read_public_index_raw(as_primary=True)
                from_index = True
            elif (callable(getattr(self._public, "highest_version", None))
                  or callable(getattr(self._public, "latest_version", None))):
                return None
            else:
                raise GateRefused("own-node public record does not provide a highest-version floor read")
        assert out is not None

        has_single = (
            callable(getattr(self._public, "highest_version", None))
            or callable(getattr(self._public, "latest_version", None))
        )
        idx_secondary = None if from_index else self._read_public_index_raw(as_primary=False)
        read_fn = getattr(self._public, "read", None)
        if not callable(read_fn):
            raise GateRefused("own-node public record reader is not callable")

        all_routes = set(out)
        if idx_secondary is not None:
            all_routes.update(idx_secondary)

        verified_out: dict[str, int] = {}
        try:
            if all_routes:
                for r in sorted(all_routes):
                    v = out.get(r, 0)
                    if idx_secondary is not None:
                        iv = idx_secondary.get(r, 0)
                        if iv != v:
                            self._retain_seen_public_floor(r, max(v, iv), context="bulk_vs_index_disagreement")
                            raise GateRefused(
                                f"own-node public record bulk and index highest views disagree for route {r} "
                                f"(bulk={v}, index={iv})"
                            )
                    if has_single:
                        sv = self._read_public_single_raw(r)
                        assert sv is not None
                        if sv != v:
                            self._retain_seen_public_floor(r, max(v, sv), context="bulk_vs_single_disagreement")
                            raise GateRefused(
                                f"own-node public record bulk and per-route highest views disagree for route {r} "
                                f"(bulk={v}, per-route={sv})"
                            )
                    self._verify_public_readback_boundary(r, v)
                    if v > 0:
                        verified_out[r] = v
            else:
                try:
                    probe_got = read_fn("__probe__", 1)
                except Exception as exc:  # noqa: BLE001
                    raise GateRefused(f"own-node public record cannot be read ({type(exc).__name__})") from None
                if probe_got is not None and (not isinstance(probe_got, Mapping) or probe_got.get("source") != "own_node"):
                    raise GateRefused("public record source is not own_node")

            prev_all = self._all_observed_public_floors()
            for r, prev_v in prev_all.items():
                if out.get(r, 0) < prev_v:
                    raise GateRefused(
                        f"own-node public record bulk floor moved backward for route {r} ({out.get(r, 0)} < {prev_v})"
                    )
            ctx = "index_public_floor" if from_index else "bulk_public_floor"
            for r, v in out.items():
                self._record_observed_public_floor(r, v, context=ctx)
            return out
        except Exception:
            for r, v in verified_out.items():
                if v > self._public_observed_floors.get(r, 0):
                    self._public_observed_floors[r] = v
            raise

    def _public_highest_version(self, route_id: str) -> int:
        """Fix round 1k/1l/1m (R1J-H1/M1, R1K-M1/L2, R1L-H1/L1, CD-P-2300): read-only own-node public-record
        query returning the highest published version for `route_id` (0 if currently unpublished). Requires
        explicit source == 'own_node' AND explicit complete is True on EVERY source type, refuses raw .published
        unless allow_raw_published_index=True, cross-checks per-route vs bulk vs enabled index (catching version
        gaps on split views), verifies read(route, ver) and read(route, ver+1) is None, and enforces monotonic
        public high-water mark across reads and restarts."""
        if not isinstance(route_id, str) or not route_id:
            raise GateRefused("invalid route id for public record floor")
        single_ver = self._read_public_single_raw(route_id)
        bulk_map = self._read_public_bulk_raw()
        idx_map = self._read_public_index_raw(as_primary=(single_ver is None and bulk_map is None))

        if single_ver is None and bulk_map is None and idx_map is None:
            raise GateRefused("own-node public record does not provide a highest-version floor read")

        views: list[tuple[str, int]] = []
        if single_ver is not None:
            views.append(("per-route", single_ver))
        if bulk_map is not None and route_id in bulk_map:
            views.append(("bulk", bulk_map[route_id]))
        if idx_map is not None and route_id in idx_map:
            views.append(("index", idx_map[route_id]))

        # T-M1 (INV-M6): absence in bulk or raw index is NEVER evidence of version 0; require an
        # affirmative per-route answer or an explicit 0/>0 entry in bulk/index.
        if not views:
            raise GateRefused(
                f"own-node public record omitted route {route_id} "
                f"(absence is never evidence of version 0; INV-M6)"
            )

        # R1L-L1 / R1L-H1 / T-M1: all exposed views on the source MUST agree (catches split-view gaps and
        # omitting bulk/index snapshots while retaining the maximum monotonically).
        ver = views[0][1]
        for label, other_v in views[1:]:
            if other_v != ver:
                higher = max(v for _, v in views)
                if higher > 0:
                    self._retain_seen_public_floor(route_id, higher, context="cross_view_disagreement")
                raise GateRefused(
                    f"own-node public record {views[0][0]} and {label} highest views disagree for route {route_id} "
                    f"({views[0][0]}={ver}, {label}={other_v})"
                )
        if ver > 0 and bulk_map is not None and route_id not in bulk_map:
            self._retain_seen_public_floor(route_id, ver, context="bulk_omission_disagreement")
            raise GateRefused(
                f"own-node public record bulk view omitted published route {route_id} (expected {ver})"
            )
        if ver > 0 and idx_map is not None and route_id not in idx_map:
            self._retain_seen_public_floor(route_id, ver, context="index_omission_disagreement")
            raise GateRefused(
                f"own-node public record index view omitted published route {route_id} (expected {ver})"
            )

        # Also check rollback across all previously observed routes when a bulk/index map was read
        try:
            if bulk_map is not None:
                for r, prev_v in self._all_observed_public_floors().items():
                    if bulk_map.get(r, 0) < prev_v:
                        raise GateRefused(
                            f"own-node public record bulk floor moved backward for route {r} "
                            f"({bulk_map.get(r, 0)} < {prev_v}; CD-P-2300)"
                        )
            if idx_map is not None:
                for r, prev_v in self._all_observed_public_floors().items():
                    if idx_map.get(r, 0) < prev_v:
                        raise GateRefused(
                            f"own-node public record index floor moved backward for route {r} "
                            f"({idx_map.get(r, 0)} < {prev_v}; CD-P-2300)"
                        )
        except _VersionStoreReadFault:
            if ver > 0:
                try:
                    self._verify_public_readback_boundary(route_id, ver)
                except Exception:  # noqa: BLE001 - preserve original VersionStoreReadFault
                    pass
                else:
                    if ver > self._public_observed_floors.get(route_id, 0):
                        self._public_observed_floors[route_id] = ver
            raise

        self._verify_public_readback_boundary(route_id, ver)
        try:
            prev_pub = self._observed_public_floor(route_id)
        except _VersionStoreReadFault:
            if ver > self._public_observed_floors.get(route_id, 0):
                self._public_observed_floors[route_id] = ver
            raise
        if ver < prev_pub:
            raise GateRefused(
                f"own-node public record floor moved backward for route {route_id} ({ver} < {prev_pub}; CD-P-2300)"
            )
        if ver > prev_pub:
            self._record_observed_public_floor(route_id, ver, context="single_public_floor")
        return ver

    def observe_route(self, route_id: str) -> Outcome:
        """Fix round 1m (INV-M6, CD-P-2300): explicit read-only pre-publication version-0 observation for a
        brand-new route. Absence in any source is NEVER evidence of version 0; a route is marked zero-verified
        ONLY when ALL of the following hold explicitly:
          1. Local highest, recovery floor, and observed public floor for route_id are all 0 (no floor_error).
          2. Committed head is proven & fresh and EXPLICITLY maps route_versions[route_id] == 0 (not absent).
          3. Live own-node public query returns 0 with complete=True, all exposed views agreeing, and
             read(route_id, 1) is None.
        If head or public already shows > 0, durably records recovery_floor and refuses."""
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "observe_route: verifier operation in progress", persisted=False)
        try:
            return self._observe_route_locked(route_id)
        finally:
            self._op_lock.release()

    def _observe_route_locked(self, route_id: str) -> Outcome:
        if not isinstance(route_id, str) or not route_id:
            return Outcome(False, "observe_route: invalid route id")
        if self._enforcer_set is None:
            return Outcome(
                False,
                "observe_route requires enforcer_set (refused in legacy in-memory mode; route not zero-verified)",
            )
        if self._floor_write_error:
            return Outcome(False, self._floor_write_error)
        try:
            store_ver = self._read_local_highest(route_id)
            rec_floor = self._recovery_floor(route_id)
            pub_max = self._observed_public_floor(route_id)
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            return Outcome(False, f"observe_route: {_format_safe_io_error(exc, v_name)}")
        head, head_err = self._read_verified_head_snapshot(route_id)
        if head_err or head is None:
            return Outcome(False, f"observe_route: committed head must be proven ({head_err})")
        if not isinstance(head, Mapping) or not isinstance(head.get("route_versions"), Mapping):
            return Outcome(False, "observe_route: committed head missing route_versions")
        rv = head["route_versions"]
        if route_id not in rv:
            return Outcome(False, "observe_route: absence of a route in head route_versions is never evidence "
                                  "of version 0 (INV-M6)")
        hv = rv[route_id]
        if not _whole(hv) or hv < 0:
            return Outcome(False, "observe_route: head route version is not a whole number")
        if hv > 0:
            if store_ver == 0:
                self._head_init_floors[route_id] = max(self._head_init_floors.get(route_id, 0), hv)
                recorder = getattr(self.versions, "record_recovery_floor", None)
                if callable(recorder):
                    try:
                        recorder(route_id, hv)
                    except Exception as exc:  # noqa: BLE001
                        return Outcome(False, self._record_floor_write_error("observe_route_head_floor", exc))
                self._head_snapshotted_routes.add(route_id)
        try:
            pv = self._public_highest_version(route_id)
        except GateRefused as exc:
            return Outcome(False, f"observe_route: {_format_safe_io_error(exc, '<public_records>')}")
        if pv > 0 and store_ver == 0:
            self._public_init_floors[route_id] = max(self._public_init_floors.get(route_id, 0), pv)
            recorder = getattr(self.versions, "record_recovery_floor", None)
            if callable(recorder):
                try:
                    recorder(route_id, pv)
                except Exception as exc:  # noqa: BLE001
                    return Outcome(False, self._record_floor_write_error("observe_route_public_floor", exc))
            self._public_snapshotted_routes.add(route_id)
            return Outcome(False, "observe_route: route is already published on own-node public record (INV-M6)")
        if store_ver > 0 or rec_floor > 0 or pub_max > 0 or hv > 0 or pv > 0:
            return Outcome(False, "observe_route: route already has a non-zero version or floor")
        self._zero_verified_routes.add(route_id)
        self._public_snapshotted_routes.add(route_id)
        self._head_snapshotted_routes.add(route_id)
        return Outcome(True, "route explicitly verified at version 0")

    def _capture_public_recovery_floors(self) -> None:
        """Fix round 1k/1l/1m/1o (R1J-H1/M1, R1K-H1/L1/L3, R1L-H1, INV-M6, T-M5, L15, CD-P-2300): snapshot
        already-published own-node public-record versions at init for routes EXPLICITLY PRESENT in the bulk
        snapshot (or, for per-route-only adapters where bulk is None, for routes already known to have a
        positive version at the committed head) when local VersionStore is still at 0. NEVER treats absence
        or 0 as snapshotted here: only routes with pv > 0 are added to _public_snapshotted_routes (after
        durable write succeeds). Any durable write failure is surfaced via floor_error (never silently
        swallowed); skipped startup snapshots log a warning."""
        try:
            bulk = self._read_public_versions_bulk()
        except Exception as exc:  # noqa: BLE001 - unavailable or incomplete at init; stays uncached and fails closed
            _LOG.warning(
                "gate_rv startup public floor snapshot skipped (%s)",
                _format_safe_io_error(exc, "<public_records>"),
            )
            return
        recorder = getattr(self.versions, "record_recovery_floor", None)
        if bulk is None:
            # T-M5: per-route-only adapter (no bulk method). Snapshot per-route public floors at init
            # for routes already known with a positive version at the committed head so a late joiner
            # pins its public floor once at init and catches up cleanly on v2 == head_ver.
            head_known: set[str] = {
                r for r, v in self._head_observed_floors.items() if v > 0
            } | {
                r for r, v in self._head_init_floors.items() if v > 0
            }
            hf_snap_fn = getattr(self.versions, "head_floors_snapshot", None)
            if callable(hf_snap_fn):
                try:
                    for r, v in hf_snap_fn().items():
                        if v > 0:
                            head_known.add(r)
                except Exception as exc:  # noqa: BLE001
                    v_name = self._store_basename(self.versions, "<version_store>")
                    _LOG.warning(
                        "gate_rv startup head_floors_snapshot skipped during per-route public init (%s)",
                        _format_safe_io_error(exc, v_name),
                    )
            for r in sorted(head_known):
                try:
                    pv = self._public_highest_version(r)
                except Exception as exc:  # noqa: BLE001
                    _LOG.warning(
                        "gate_rv startup per-route public floor snapshot skipped for %s (%s)",
                        r,
                        _format_safe_io_error(exc, "<public_records>"),
                    )
                    continue
                if pv <= 0:
                    continue
                try:
                    store_ver = self._read_local_highest(r)
                except Exception as exc:  # noqa: BLE001
                    self._public_init_floors[r] = max(self._public_init_floors.get(r, 0), pv)
                    self._record_floor_write_error("startup_public_highest", exc)
                    continue
                route_write_failed = False
                if store_ver == 0:
                    self._public_init_floors[r] = max(self._public_init_floors.get(r, 0), pv)
                    if callable(recorder):
                        try:
                            recorder(r, pv)
                        except Exception as exc:  # noqa: BLE001
                            self._record_floor_write_error("startup_public_recovery_floor", exc)
                            route_write_failed = True
                if not route_write_failed:
                    self._public_snapshotted_routes.add(r)
            return
        self._public_init_bulk_read_ok = True
        write_failed = self._floor_write_error is not None
        for r, pv in bulk.items():
            if pv <= 0:
                continue
            try:
                store_ver = self._read_local_highest(r)
            except Exception as exc:  # noqa: BLE001 - lost/corrupt store stays fail closed; keep in-memory floor too
                self._public_init_floors[r] = max(self._public_init_floors.get(r, 0), pv)
                self._record_floor_write_error("startup_public_highest", exc)
                write_failed = True
                continue
            route_write_failed = False
            if store_ver == 0:
                self._public_init_floors[r] = max(self._public_init_floors.get(r, 0), pv)
                if callable(recorder):
                    try:
                        recorder(r, pv)
                    except Exception as exc:  # noqa: BLE001 - surface via floor_error; never swallow!
                        self._record_floor_write_error("startup_public_recovery_floor", exc)
                        write_failed = True
                        route_write_failed = True
            if not route_write_failed:
                self._public_snapshotted_routes.add(r)
        if not write_failed:
            self._public_init_snapshot_ok = True

    def _ensure_post_init_public_floor(
        self, route_id: str, *, read_fault_out: Optional[list[str]] = None
    ) -> Optional[str]:
        """Fix round 1k/1l/1m (R1J-H1/M1, R1K-H1/L3, R1L-H1, INV-M6, CD-P-2300): cross-check every route
        that was not explicitly snapshotted at init or explicitly zero-verified before publication. NEVER skips
        an absent route merely because an initial bulk snapshot succeeded: if local highest == 0 and the first
        observed public version for `route_id` is > 0, treat as the total-loss case (durably record
        recovery_floor = pv and mark route snapshotted so caller refuses <= floor and requires fresh > floor)."""
        if self._enforcer_set is None:
            return None
        if self._floor_write_error:
            return self._floor_write_error
        if route_id in self._public_snapshotted_routes:
            return None
        try:
            sv = self._read_local_highest(route_id)
        except GateRefused as exc:
            err_msg = _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
            if read_fault_out is not None:
                read_fault_out.append(err_msg)
            return err_msg
        except Exception as exc:  # noqa: BLE001
            return self._record_floor_write_error("post_init_per_route_highest", exc)
        if sv > 0:
            self._public_snapshotted_routes.add(route_id)
            return None
        try:
            pv = self._public_highest_version(route_id)
        except _VersionStoreReadFault as exc:
            err_msg = _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
            if read_fault_out is not None:
                read_fault_out.append(err_msg)
            return err_msg
        except GateRefused as exc:
            return _format_safe_io_error(exc, "<public_records>")
        if pv > 0:
            self._public_init_floors[route_id] = max(self._public_init_floors.get(route_id, 0), pv)
            recorder = getattr(self.versions, "record_recovery_floor", None)
            if callable(recorder):
                try:
                    recorder(route_id, pv)
                except Exception as exc:  # noqa: BLE001
                    return self._record_floor_write_error("post_init_per_route_recovery_floor", exc)
            self._public_snapshotted_routes.add(route_id)
        return None

    def _public_floor_fresh(self, route_id: str) -> Optional[str]:
        """Fix round 1k/1l (R1J-H1/M1, R1K-M1/L3, CD-P-2300): enforce the independent monotonic own-node
        public-record floor for value-raising acts and reconcile. Fails closed on floor-write errors,
        unavailable/incomplete/backward-moving public reads, or any disagreement with local state."""
        if self._enforcer_set is None:
            return None
        if self._floor_write_error:
            return self._floor_write_error
        try:
            pub_ver = self._public_highest_version(route_id)
            store_ver = self._read_local_highest(route_id)
            rec_floor = self._recovery_floor(route_id)
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            return f"own-node public record floor check failed ({_format_safe_io_error(exc, v_name)})"
        state = self._routes.get(route_id)
        if state is not None and state.top is not None:
            if pub_ver > state.top.version:
                return "a later gate record version is published on our own node's public record (CD-P-2300)"
            if state.top.kind != "revoke" and pub_ver < state.top.version:
                return "own-node public record highest version is behind this enforcer's open record (CD-P-2300)"
        if store_ver < pub_ver:
            return "the version store is behind our own node's public record (CD-P-2300)"
        if (state is None or state.top is None or state.top.kind != "revoke") and pub_ver < store_ver:
            return "own-node public record highest version is behind the version store (CD-P-2300)"
        if rec_floor > 0 and (store_ver <= rec_floor or state is None or state.top is None
                              or state.top.version <= rec_floor):
            return ("after store init on an already-published route, a fresh two-key record strictly above "
                    "the recovery floor is required before value acts (CD-P-2300)")
        return None

    def _head_route_version_if_fresh(
        self,
        route_id: str,
        *,
        head_snapshot: Optional[Mapping[str, Any]] = None,
        read_fault_out: Optional[list[str]] = None,
    ) -> tuple[Optional[int], Optional[str]]:
        """Fix round 1k/1l/1o (R1J-L1 / R1K-M1 / T-H1): whenever a fresh proven head is readable and supplies
        route_versions, return (max(head_ver, watermark), None) and persist the durable monotonic watermark;
        when the head is stale, unproven, or unreadable (or omits route_id), return the durable watermark (> 0)
        instead of None so submit() keeps refusing records < watermark across head outages."""
        try:
            watermark = self._observed_head_floor(route_id)
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            err_msg = _format_safe_io_error(exc, v_name)
            if read_fault_out is not None:
                read_fault_out.append(err_msg)
            return None, err_msg
        if head_snapshot is not None:
            head, err = head_snapshot, None
        else:
            head, err = self._read_verified_head_snapshot(route_id)
        if err is not None or head is None:
            if self._floor_write_error:
                return None, self._floor_write_error
            return (watermark if watermark > 0 else None), None
        if "route_versions" not in head:
            return (watermark if watermark > 0 else None), None
        rv = head.get("route_versions")
        if not isinstance(rv, Mapping):
            return None, "the gate head route_versions is not readable"
        if route_id not in rv:
            return (watermark if watermark > 0 else None), None
        hv = rv[route_id]
        if not _whole(hv) or hv < 0:
            return None, "the gate head route version is not a whole number"
        if hv > 0:
            w_err = self._advance_head_watermark(route_id, hv, context="head_route_version")
            if w_err is not None:
                return None, w_err
        return max(hv, watermark, self._head_observed_floors.get(route_id, 0)), None

    def _capture_head_recovery_floors(self) -> None:
        """Fix round 1j/1l/1o (R1I-H1/M1, R1K-M1/L3, T-H1, CD-P-2300): when a freshly initialized store
        (highest==0 for a route) starts against a proven committed head that already knows the route
        (route_versions[r] > 0), durably record recovery_floors[r] = head_ver and head_floors[r] = head_ver
        from a single verified head snapshot; surface any durable write failure via floor_error."""
        recorder = getattr(self.versions, "record_recovery_floor", None)
        if not callable(recorder):
            return
        head, head_err = self._read_verified_head_snapshot(persist_watermark=False)
        if head_err is not None or not isinstance(head, Mapping):
            return
        rv = head.get("route_versions")
        if not isinstance(rv, Mapping):
            if "route_versions" in head:
                _LOG.warning(
                    "gate_rv invalid head route_versions type during startup snapshot (%s)",
                    type(rv).__name__,
                )
            return
        valid_rv: dict[str, int] = {}
        had_malformed = False
        for r, hv in rv.items():
            if not isinstance(r, str) or not r or not _whole(hv) or hv < 0:
                _LOG.warning(
                    "gate_rv invalid head route_versions entry during startup snapshot (route=%r, version=%r)",
                    r, hv,
                )
                had_malformed = True
                continue
            valid_rv[r] = hv
        if not had_malformed:
            self._head_init_read_ok = True
        write_failed = self._floor_write_error is not None
        positive_rv = {r: hv for r, hv in valid_rv.items() if hv > 0}
        if positive_rv:
            w_err = self._advance_head_watermarks(positive_rv, context="startup_head_watermark")
            if w_err is not None:
                write_failed = True
        for r, hv in positive_rv.items():
            try:
                sv = self._read_local_highest(r)
            except Exception as exc:  # noqa: BLE001 - lost/corrupt store stays fail closed; keep in-memory floor
                self._head_init_floors[r] = max(self._head_init_floors.get(r, 0), hv)
                self._record_floor_write_error("startup_head_highest", exc)
                write_failed = True
                continue
            route_write_failed = False
            if sv == 0:
                self._head_init_floors[r] = max(self._head_init_floors.get(r, 0), hv)
                try:
                    recorder(r, hv)
                except Exception as exc:  # noqa: BLE001 - surface via floor_error; never swallow!
                    self._record_floor_write_error("startup_head_recovery_floor", exc)
                    write_failed = True
                    route_write_failed = True
            if not route_write_failed:
                self._head_snapshotted_routes.add(r)
        if not write_failed and not had_malformed:
            self._head_init_snapshot_ok = True

    def _bind_and_check_store_markers(self, *, bind: bool) -> None:
        if self._fence_store is None:
            return
        fence_marker = self._fence_store.marker
        if self._fence_store.path is not None and fence_marker is None:
            if getattr(self._fence_store, "probe_error", None):
                self._fence_store.check_readable()
                fence_marker = self._fence_store.marker
        version_marker = getattr(self.versions, "marker", None)
        if getattr(self.versions, "path", None) is not None and version_marker is None:
            if getattr(self.versions, "probe_error", None):
                check_fn = getattr(self.versions, "check_readable", None) or getattr(self.versions, "_sync_from_disk", None)
                if callable(check_fn):
                    check_fn()
                version_marker = getattr(self.versions, "marker", None)
        if self._fence_store.path is not None and fence_marker is None:
            raise GateRefused("the local fence store file is missing (lost or uninitialized)")
        if getattr(self.versions, "path", None) is not None and version_marker is None:
            raise GateRefused("the version store file is missing (lost or uninitialized)")
        key = self._binding_key()
        if key is None:
            return
        if version_marker is None:
            # File-backed FenceStore paired with an in-memory VersionStore: still bind/check enforcer_id.
            if bind:
                self._fence_store.bind_enforcer_id(key)
            else:
                self._fence_store.check_enforcer_id(key)
            return
        if fence_marker is None:
            return
        # Always verify BOTH sides before writing either binding so a replaced store never pollutes the other.
        self.versions.check_fence_marker(key, fence_marker)
        self._fence_store.check_version_marker(version_marker, enforcer_id=key)
        if bind:
            self.versions.bind_fence_marker(key, fence_marker)
            self._fence_store.bind_version_marker(version_marker, enforcer_id=key)

    def _verify_fence_contents(
        self,
        *,
        check_spent_readback: bool = True,
        verified_legacy_out: Optional[dict[str, dict[str, Record]]] = None,
        pins: Optional[Pins] = None,
    ):
        """Verify all persisted FenceStore entries (one-key stops, spent proofs, pending_clear, reconcile_log).
        R1I-L1: pending_clear is verified on reload via admitted_two_key_slot_of (accepting retired_a/retired_b,
        refusing unconfirmed/forged) so key rotation never wedges the fence store or sibling routes, while
        complete_clear() keeps active slot_of so rotated pending_clear entries never auto-clear.
        T-M2: when check_spent_readback is True, every spent proof must also pass own-node _readback_ok."""
        assert self._fence_store is not None
        use_pins = self.pins if pins is None else pins
        loaded = self._fence_store.load_all()
        durable_log = self._fence_store.load_reconcile_log()
        retired_loader = getattr(self._fence_store, "load_retired_proofs", None)
        retired_proofs_raw = retired_loader() if callable(retired_loader) else {}
        if not isinstance(retired_proofs_raw, Mapping):
            _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", "<store>", "invalid_mapping")
            raise GateRefused("persisted retired_proofs mapping is not readable")
        retired_proofs: dict[str, Record] = {}
        for r_id, ret_rec in retired_proofs_raw.items():
            safe_route = r_id if isinstance(r_id, str) and r_id else "<invalid>"
            if (not isinstance(r_id, str) or not r_id or not isinstance(ret_rec, Record)
                    or ret_rec.kind != "retire" or ret_rec.route_id != r_id or record_problems(ret_rec)):
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", safe_route, "invalid_record")
                raise GateRefused("persisted retired proof is not a valid gate retire record")
            ret_signers = self._signers(ret_rec, use_pins.admitted_two_key_slot_of)
            if not use_pins.distinct() or set(ret_signers) != {"A", "B"}:
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", safe_route, "invalid_signature")
                raise GateRefused("persisted retired proof lacks valid two-key gate signatures")
            retired_proofs[r_id] = ret_rec
        verified_legacy: dict[str, dict[str, Record]] = {}
        for route_id, (fence, spent, pending, spent_proofs, _uncommitted) in loaded.items():
            for digest, admitted in fence.items():
                if admitted.legacy_demoted_proof is not None:
                    # r1an/r1ao MF: verify BOTH historical A and B slots on the ORIGINAL stored
                    # spent proof independently (not on a potentially distinct overlapping fence
                    # copy sharing the unsigned digest); a partly invalid legacy A+B proof trips
                    # the corruption latch.
                    two_signers = self._signers(
                        admitted.legacy_demoted_proof, use_pins.admitted_two_key_slot_of
                    )
                    if not use_pins.distinct() or set(two_signers) != {"A", "B"}:
                        raise GateRefused(
                            "persisted legacy self-spent two-key revoke lacks valid two-key gate signatures"
                        )
                    verified_legacy.setdefault(route_id, {})[digest] = admitted.legacy_demoted_proof
                    admitted.legacy_demoted_proof = None
                signers = self._signers(admitted.record, use_pins.admitted_one_key_slot_of)
                if not signers:
                    raise GateRefused("persisted one-key stop has no valid pinned gate signature")
                if admitted.record.signer_slot is not None and admitted.record.signer_slot not in signers:
                    raise GateRefused("persisted one-key stop signer slot mismatch")
            for digest in spent:
                proof_rec = spent_proofs.get(digest)
                if proof_rec is None or not _is_valid_spent_proof_record(route_id, digest, proof_rec):
                    raise GateRefused("persisted spent hash lacks a clearing record proof")
                proof_signers = self._signers(proof_rec, use_pins.admitted_two_key_slot_of)
                if not use_pins.distinct() or set(proof_signers) != {"A", "B"}:
                    raise GateRefused("persisted spent clearing record lacks valid two-key gate signatures")
                if check_spent_readback and not self._readback_ok(proof_rec):
                    raise GateRefused("persisted spent clearing record failed own-node public-record readback (CD-P-2296)")
            for _ver, (rec, names) in pending.items():
                if tuple(names) != rec.cleared_one_key_ids:
                    raise GateRefused("persisted pending_clear names do not match signed record")
                two_signers = self._signers(rec, use_pins.admitted_two_key_slot_of)
                if not use_pins.distinct() or set(two_signers) != {"A", "B"}:
                    raise GateRefused("persisted pending_clear record lacks valid two-key gate signatures")
        journal_loader = getattr(self._fence_store, "load_stop_journal", None)
        journal_entries = journal_loader() if callable(journal_loader) else []
        for jrec, _jdigest, _jbk in journal_entries:
            if record_problems(jrec):
                raise GateRefused("journaled one-key stop is not a valid gate record")
            signers = self._signers(jrec, use_pins.admitted_one_key_slot_of)
            if not signers:
                raise GateRefused("journaled one-key stop has no valid pinned gate signature")
            if jrec.signer_slot is not None and jrec.signer_slot not in signers:
                raise GateRefused("journaled one-key stop signer slot mismatch")
        if verified_legacy_out is not None:
            verified_legacy_out.update(verified_legacy)
        return loaded, durable_log, journal_entries, retired_proofs

    def _pending_for_route(self, route_id: str) -> list[_Admitted]:
        """r1ag / r1ah: lock-free snapshot of pending stops for `route_id` (read BEFORE
        `state.fence` so `_drain_pending_stops_under_stop_lock`'s fence-then-pop order leaves
        zero gap under CPython 3.12 GIL). Filters out digests already in `state.spent`."""
        if not self._pending_stops:
            return []
        st = self._routes.get(route_id)
        spent = set(st.spent) if st is not None and st.spent else ()
        return [
            adm for (r_id, d), adm in list(self._pending_stops.items())
            if r_id == route_id and d not in spent
        ]

    def _has_any_pending_stop(self) -> bool:
        """Close-out P1-01: pure in-memory lock-free check (zero I/O) returning True iff any
        route currently holds an unspent entry in `_pending_stops`."""
        if not self._pending_stops:
            return False
        for r_id, d in list(self._pending_stops.keys()):
            st = self._routes.get(r_id)
            if st is None or d not in st.spent:
                return True
        return False

    def _note_unsaved_stop(self, route_id: str, digest: str, *, track: bool = True) -> None:
        """CO-M1 class fix: THE single producer-side recording point for "a one-key stop is active
        in memory but is NOT yet confirmed in the main FenceStore".

        Contract (docs/GATE-RV-DESIGN.md §5.1 "unsaved stop helper"):
        - Call ONLY while holding `_stop_lock` (pure in-memory, zero I/O, never raises).
        - Records the route store-wide unsaved (`_unsaved_stop_routes`: the set `_flush_unsaved_stops()`
          persists to the main store and clears only after a confirmed save). No-op for the route flag
          when no FenceStore is configured (nothing to persist).
        - Marks `digest` in the route's `uncommitted_stops` unless `track=False` (caller does not track
          head commits, i.e. the stop is complete once saved to main) or the digest is already spent.
        - The caller stays responsible for installing the stop into `state.fence` and for bumping
          `_stop_seq` / `_route_stop_seq`.
        Every producer of an unsaved/uncommitted stop (drain, journal merge, reload merge, failed main
        saves, `_submit_one_key` installs) MUST record through this helper. The only sanctioned direct
        writes are (a) reload marking `uncommitted_stops` bits that came FROM the main store (by
        definition already persisted) and reconcile's head-reflection bookkeeping for stops already in
        main, and (b) `complete_clear` re-flagging a route whose stop sequence changed during its save
        (digest-less re-persist hint; the stops themselves were already recorded here). Guarded by
        `tests/test_core_com1_class_fix.py`.
        """
        if self._fence_store is not None:
            self._unsaved_stop_routes.add(route_id)
        if track:
            st = self._routes.get(route_id)
            if st is not None and digest not in st.spent:
                st.uncommitted_stops.add(digest)

    def _has_any_unsaved_stop(self) -> bool:
        """CO-M1 class fix: pure in-memory lock-free predicate (zero I/O). True iff ANY route holds a
        one-key stop that is active in memory but NOT confirmed in the main FenceStore, i.e.
        `_unsaved_stop_routes` is non-empty, or (FenceStore configured) some route's
        `uncommitted_stops` carries a digest that is neither spent nor in `persisted_stops` (the
        main-store durability witness). Reading the witness directly means a stop rebuilt from the
        side journal on reload — or any producer that forgot `_note_unsaved_stop()` — still freezes
        value acts store-wide. Main-persisted-but-head-uncommitted stops keep their documented
        route-local hold only."""
        if self._unsaved_stop_routes:
            return True
        if self._fence_store is None:
            return False
        for st in list(self._routes.values()):
            if not st.uncommitted_stops:
                continue
            for digest in list(st.uncommitted_stops):
                if digest not in st.spent and digest not in st.persisted_stops:
                    return True
        return False

    def _has_drainable_pending_stops(self) -> bool:
        """r1ah: True if `_pending_stops` holds at least one entry not owned by an in-flight
        `_two_key_revoke` upgrade."""
        if not self._pending_stops:
            return False
        return any(not adm.upgrade_in_flight for adm in list(self._pending_stops.values()))

    def _drain_pending_stops_under_stop_lock(
        self, *, exclude_key: Optional[tuple[str, str]] = None
    ) -> bool:
        """r1ag / r1ah / close-out P1-02: merge any lock-free `_pending_stops` into per-route
        `state.fence` + `state.uncommitted_stops` while holding `_stop_lock`. Sets durability
        marks BEFORE installing `state.fence` and pops `_pending_stops` LAST so lock-free readers
        never observe a gap and an interrupt can never drop durability marks."""
        if not self._pending_stops:
            return False
        merged_any = False
        for key, admitted in list(self._pending_stops.items()):
            if exclude_key is not None and key == exclude_key:
                continue
            if admitted.upgrade_in_flight:
                continue
            route_id, digest = key
            st = self._routes.setdefault(route_id, _RouteState())
            if digest in st.spent:
                self._pending_stops.pop(key, None)
                continue
            rec_obj = admitted.record
            if rec_obj.kind == "narrow" and not admitted.base_known:
                base = self._base_of(st, rec_obj)
                if base is not None and not self._widens(rec_obj, self._record_scope(base), base):
                    admitted = _Admitted(rec_obj, digest, True)
            self._note_unsaved_stop(route_id, digest)
            if digest not in st.fence:
                self._stop_seq += 1
                self._route_stop_seq[route_id] = self._route_stop_seq.get(route_id, 0) + 1
                st.fence[digest] = admitted
                merged_any = True
            self._pending_stops.pop(key, None)
        return merged_any

    def _read_verified_journal_stops(
        self, route_id: Optional[str] = None, *, pins: Optional[Pins] = None
    ) -> list[tuple[Record, str, bool]]:
        """r1ag: read and verify crash-durable side-journal stops OUTSIDE `_stop_lock` so
        `_stop_lock` is NEVER held across disk I/O or store locks."""
        if self._fence_store is None or self._fence_store.path is None:
            return []
        jpath = _stop_journal_path(self._fence_store.path)
        journal_loader = getattr(self._fence_store, "load_stop_journal", None)
        if not callable(journal_loader):
            return []
        use_pins = self.pins if pins is None else pins
        verified: list[tuple[Record, str, bool]] = []
        try:
            if not _journal_present(jpath):
                return []
            journal_entries = journal_loader()
            for jrec, jdigest, jbk in journal_entries:
                if route_id is not None and jrec.route_id != route_id:
                    continue
                if record_problems(jrec):
                    raise GateRefused("journaled one-key stop is not a valid gate record")
                signers = self._signers(jrec, use_pins.admitted_one_key_slot_of)
                if not signers:
                    raise GateRefused("journaled one-key stop has no valid pinned gate signature")
                if jrec.signer_slot is not None and jrec.signer_slot not in signers:
                    raise GateRefused("journaled one-key stop signer slot mismatch")
                verified.append((jrec, jdigest, jbk))
            return verified
        except Exception as exc:  # noqa: BLE001 - fail closed if side journal unreadable/corrupt
            j_msg = _format_safe_io_error(exc, jpath.name)
            self._journal_probe_error = j_msg
            _LOG.error("gate_rv side stop journal re-read failed (%s: %s)", type(exc).__name__, j_msg)
            return []

    def _merge_journal_stops_under_stop_lock(self, entries: Iterable[tuple[Record, str, bool]]) -> None:
        """r1ag / close-out P1-02: pure in-memory merge of pre-verified side-journal entries under
        `_stop_lock` (marks uncommitted before inserting into fence)."""
        for jrec, jdigest, jbk in entries:
            st = self._routes.setdefault(jrec.route_id, _RouteState())
            if jdigest in st.spent:
                continue
            if jdigest not in st.fence:
                # CO-M1 class fix (F2): a journal entry that is new to memory is by construction not
                # confirmed in the main store -> record it through the one helper (store-wide hold + flush).
                self._note_unsaved_stop(jrec.route_id, jdigest)
                self._stop_seq += 1
                self._route_stop_seq[jrec.route_id] = self._route_stop_seq.get(jrec.route_id, 0) + 1
                st.fence[jdigest] = _Admitted(jrec, jdigest, jbk)

    def _snapshot_route_for_persist_under_stop_lock(
        self, route_id: str, state: _RouteState
    ) -> dict[str, Any]:
        """r1ag / r1ar / r1as: pure in-memory copy of route fence state and policy-epoch-scoped
        spent/legacy authorities under `_stop_lock` (NEVER calls signature callbacks or disk I/O).
        Prior-epoch ordinary `state.spent` proofs are also captured separately so persistence can
        re-verify them OUTSIDE `_stop_lock` under valid rotated pins without waiting for a clean
        reload (while legacy-demoted and failed-reload entries stay gated on clean reload)."""
        snap_pins, snap_epoch = self._pin_state
        caller_spent = set(state.spent) | set(state.unverified_spent_proofs)
        caller_proofs = dict(state.unverified_spent_proofs)
        for d in state.spent:
            if d in state.spent_proofs:
                caller_proofs[d] = state.spent_proofs[d]
        verified_spent = {
            d for d in state.spent
            if state.spent_verified_epoch.get(d) == snap_epoch
        }
        stale_spent_proofs = {
            d: state.spent_proofs[d]
            for d in state.spent
            if state.spent_verified_epoch.get(d) != snap_epoch and d in state.spent_proofs
        }
        verified_spent_by_route: dict[str, set[str]] = {}
        verified_spent_proofs_by_route: dict[str, dict[str, Record]] = {}
        stale_spent_proofs_by_route: dict[str, dict[str, Record]] = {}
        for r_id, st in list(self._routes.items()):
            v_set: set[str] = set()
            v_proofs: dict[str, Record] = {}
            s_proofs: dict[str, Record] = {}
            for d in st.spent:
                prec = st.spent_proofs.get(d)
                if st.spent_verified_epoch.get(d) == snap_epoch:
                    v_set.add(d)
                    if isinstance(prec, Record):
                        v_proofs[d] = prec
                elif isinstance(prec, Record):
                    s_proofs[d] = prec
            verified_spent_by_route[r_id] = v_set
            if v_proofs:
                verified_spent_proofs_by_route[r_id] = v_proofs
            if s_proofs:
                stale_spent_proofs_by_route[r_id] = s_proofs
        verified_legacy: dict[str, Record] = {}
        if self._fence_error is None and snap_pins.distinct():
            for digest, entry in list(state.verified_legacy_demoted_proofs.items()):
                if isinstance(entry, tuple) and len(entry) == 2:
                    entry_epoch, lproof = entry
                    if entry_epoch == snap_epoch and isinstance(lproof, Record):
                        verified_legacy[digest] = lproof
        return {
            "route_id": route_id,
            "clear_gen": self._route_clear_gen.get(route_id, 0),
            "fence": dict(state.fence),
            "caller_spent": caller_spent,
            "pending_clear": dict(state.pending_clear),
            "caller_proofs": caller_proofs,
            "uncommitted_stops": set(state.uncommitted_stops),
            "cleared_pending_versions": set(state.completed_pending_clears),
            "verified_spent": verified_spent,
            "verified_spent_by_route": verified_spent_by_route,
            "verified_spent_proofs_by_route": verified_spent_proofs_by_route,
            "stale_spent_proofs": stale_spent_proofs,
            "stale_spent_proofs_by_route": stale_spent_proofs_by_route,
            "verified_legacy_demoted": verified_legacy,
            "pins": snap_pins,
            "pin_epoch": snap_epoch,
        }

    def _load_fence_store(self, *, bind: bool = True) -> None:
        """Load persisted local fence/spent/pending_clear/uncommitted_stops/reconcile_log and any crash-durable
        side-journal stops monotonically, re-verifying all signatures, enforcer_id-keyed cross-store creation
        markers, and own-node public-record readback of spent clearing proofs (T-M2, r1q Decision 2;
        CD-P-2295/2296/2300/2302). Serialized with `pins.setter` via `_policy_op_guard(reload=True)`
        so pins cannot change during verification, merge, or latch clearing, and any in-flight save or
        compaction loses spent/legacy authority while reload is in flight or after a failed reload."""
        assert self._fence_store is not None
        try:
            self._load_fence_store_guarded(bind=bind)
        except Exception as exc:  # noqa: BLE001 - e.g. policy commit lock busy on reload entry (P1-04)
            err_msg = _format_safe_io_error(
                exc, self._store_basename(self._fence_store, "<fence_store>")
            )
            self._latch_fence_error(err_msg, bump_epoch=True)

    def _load_fence_store_guarded(self, *, bind: bool = True) -> None:
        assert self._fence_store is not None
        stop_seq_before = self._stop_seq
        with self._policy_op_guard(reload=True) as (pins_at_verify, epoch_at_verify):
            try:
                verified_legacy_by_route: dict[str, dict[str, Record]] = {}
                loaded, durable_log, journal_entries, _retired_proofs = self._verify_fence_contents(
                    check_spent_readback=False,
                    verified_legacy_out=verified_legacy_by_route,
                    pins=pins_at_verify,
                )
                self._bind_and_check_store_markers(bind=bind)
                journal_by_route: dict[str, set[str]] = {}
                for jrec, jdigest, _jbk in journal_entries:
                    journal_by_route.setdefault(jrec.route_id, set()).add(jdigest)
                # Snapshot candidate spent digests and proofs OUTSIDE _stop_lock before running
                # network/public _readback_ok calls so _stop_lock is NEVER held across public reads.
                if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    raise GateRefused("stop lock busy during fence store reload")
                try:
                    self._drain_pending_stops_under_stop_lock()
                    mem_snapshots: dict[str, tuple[set[str], dict[str, Record], dict[str, Record]]] = {
                        r_id: (set(st.spent), dict(st.spent_proofs), dict(st.unverified_spent_proofs))
                        for r_id, st in list(self._routes.items())
                    }
                finally:
                    self._stop_lock.release()
                spent_rb_errors: dict[str, str] = {}
                verified_by_route: dict[str, tuple[set[str], dict[str, Record], dict[str, Record]]] = {}
                for route_id, (_fence, spent, _pending, spent_proofs, _uncommitted) in loaded.items():
                    mem_spent, mem_proofs, mem_unver = mem_snapshots.get(route_id, (set(), {}, {}))
                    all_spent_candidates = spent | mem_spent | set(mem_unver)
                    verified_spent: set[str] = set()
                    new_proofs: dict[str, Record] = {}
                    new_unver: dict[str, Record] = {}
                    for digest in all_spent_candidates:
                        disk_proof = spent_proofs.get(digest)
                        proof_rec = disk_proof or mem_proofs.get(digest) or mem_unver.get(digest)
                        if proof_rec is not None and disk_proof is None:
                            # r1aq/r1ar: re-verify in-memory spent proofs against current pins on reload.
                            if (
                                not _is_valid_spent_proof_record(route_id, digest, proof_rec)
                                or not pins_at_verify.distinct()
                                or set(self._signers(proof_rec, pins_at_verify.admitted_two_key_slot_of)) != {"A", "B"}
                            ):
                                raise GateRefused(
                                    "persisted spent clearing record lacks valid two-key gate signatures"
                                )
                        if proof_rec is not None and self._readback_ok(proof_rec):
                            verified_spent.add(digest)
                            new_proofs[digest] = proof_rec
                        else:
                            if proof_rec is not None:
                                new_unver[digest] = proof_rec
                            spent_rb_errors[route_id] = (
                                "persisted spent clearing record failed own-node public-record readback (CD-P-2296)"
                            )
                    verified_by_route[route_id] = (verified_spent, new_proofs, new_unver)
                mem_only_verified: dict[str, tuple[set[str], dict[str, Record], dict[str, Record]]] = {}
                for route_id, (mem_spent, mem_proofs, mem_unver) in mem_snapshots.items():
                    if route_id in loaded:
                        continue
                    mem_candidates = mem_spent | set(mem_unver)
                    if not mem_candidates:
                        continue
                    verified_mem: set[str] = set()
                    new_proofs_m: dict[str, Record] = {}
                    new_unver_m: dict[str, Record] = {}
                    for digest in mem_candidates:
                        proof_rec = mem_proofs.get(digest) or mem_unver.get(digest)
                        if proof_rec is not None:
                            if (
                                not _is_valid_spent_proof_record(route_id, digest, proof_rec)
                                or not pins_at_verify.distinct()
                                or set(self._signers(proof_rec, pins_at_verify.admitted_two_key_slot_of)) != {"A", "B"}
                            ):
                                raise GateRefused(
                                    "persisted spent clearing record lacks valid two-key gate signatures"
                                )
                        if proof_rec is not None and self._readback_ok(proof_rec):
                            verified_mem.add(digest)
                            new_proofs_m[digest] = proof_rec
                        else:
                            if proof_rec is not None:
                                new_unver_m[digest] = proof_rec
                            spent_rb_errors[route_id] = (
                                "persisted spent clearing record failed own-node public-record readback (CD-P-2296)"
                            )
                    mem_only_verified[route_id] = (verified_mem, new_proofs_m, new_unver_m)

                # Merge monotonically under _stop_lock while _policy_op_guard() holds pins frozen
                # so no pin change can interleave before _fence_error is cleared.
                if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    raise GateRefused("stop lock busy during fence store merge")
                try:
                    self._drain_pending_stops_under_stop_lock()
                    # r1ar (Option B): reset all policy-scoped verification authorities across all
                    # routes and repopulate strictly from entries verified at `epoch_at_verify`.
                    for _r_id, _st in list(self._routes.items()):
                        _st.verified_legacy_demoted_proofs.clear()
                        _st.spent_verified_epoch.clear()
                    for route_id, (fence, _spent, pending, _spent_proofs, uncommitted) in loaded.items():
                        state = self._routes.setdefault(route_id, _RouteState())
                        state.verified_legacy_demoted_proofs = {
                            d: (epoch_at_verify, lproof)
                            for d, lproof in verified_legacy_by_route.get(route_id, {}).items()
                        }
                        verified_spent, new_proofs, new_unver = verified_by_route[route_id]
                        for d, prec in new_proofs.items():
                            state.spent_proofs[d] = prec
                            state.unverified_spent_proofs.pop(d, None)
                        for d, prec in new_unver.items():
                            state.unverified_spent_proofs[d] = prec
                        prev_spent = set(state.spent)
                        prev_completed = set(state.completed_pending_clears)
                        state.spent = set(verified_spent)
                        state.spent_verified_epoch = {d: epoch_at_verify for d in verified_spent}
                        for digest in verified_spent:
                            state.fence.pop(digest, None)
                            state.uncommitted_stops.discard(digest)
                            state.persisted_stops.discard(digest)
                        for ver in list(state.pending_clear):
                            p_rec, _p_names = state.pending_clear[ver]
                            if all(h in verified_spent for h in p_rec.cleared_one_key_ids):
                                del state.pending_clear[ver]
                                state.completed_pending_clears.add(ver)
                        for digest, admitted in fence.items():
                            if digest not in verified_spent:
                                state.persisted_stops.add(digest)
                                if digest not in state.fence:
                                    state.fence[digest] = admitted
                        for digest in uncommitted:
                            if digest in state.fence and digest not in verified_spent:
                                state.uncommitted_stops.add(digest)
                        active_unspent = (
                            set(fence)
                            | set(uncommitted)
                            | set(state.fence)
                            | set(state.uncommitted_stops)
                            | journal_by_route.get(route_id, set())
                        ) - verified_spent
                        for ver, (p_rec, p_names) in pending.items():
                            if all(h in verified_spent for h in p_rec.cleared_one_key_ids):
                                state.completed_pending_clears.add(ver)
                                continue
                            guards_active = any(h in active_unspent for h in p_rec.cleared_one_key_ids)
                            if guards_active:
                                state.completed_pending_clears.discard(ver)
                                if ver not in state.pending_clear:
                                    state.pending_clear[ver] = (p_rec, p_names)
                            elif ver not in state.pending_clear and ver not in state.completed_pending_clears:
                                state.pending_clear[ver] = (p_rec, p_names)
                        if state.spent != prev_spent or state.completed_pending_clears != prev_completed:
                            self._route_clear_gen[route_id] = self._route_clear_gen.get(route_id, 0) + 1
                    for route_id, (verified_mem, new_proofs_m, new_unver_m) in mem_only_verified.items():
                        state = self._routes.get(route_id)
                        if state is None:
                            continue
                        for d, prec in new_proofs_m.items():
                            state.spent_proofs[d] = prec
                            state.unverified_spent_proofs.pop(d, None)
                        for d, prec in new_unver_m.items():
                            state.unverified_spent_proofs[d] = prec
                        state.spent = set(verified_mem)
                        state.spent_verified_epoch = {d: epoch_at_verify for d in verified_mem}
                    for jrec, jdigest, jbk in journal_entries:
                        state = self._routes.setdefault(jrec.route_id, _RouteState())
                        if jdigest in state.spent:
                            continue
                        loaded_route = loaded.get(jrec.route_id)
                        if loaded_route is None or jdigest not in loaded_route[0]:
                            # CO-M1 class fix (F1): a verified journal-only stop (active in memory, NOT in the
                            # main store) must keep the store-wide hold after a restart AND stay queued for
                            # the next main-store flush. It was previously marked uncommitted only, so the
                            # hold silently ended at the restart and the stop was never flushed to main.
                            self._note_unsaved_stop(jrec.route_id, jdigest)
                        if jdigest not in state.fence:
                            state.fence[jdigest] = _Admitted(jrec, jdigest, jbk)
                    self.reconcile_log = durable_log
                    self._spent_readback_errors = spent_rb_errors
                    if self._stop_seq == stop_seq_before and not self._pending_stops:
                        with self._policy_lock:
                            self._fence_error = None
                        self._journal_probe_error = None
                finally:
                    self._stop_lock.release()
            except Exception as exc:  # noqa: BLE001 - corrupt, missing, or tampered local fence fails closed
                # r1ar / r1as / r1au (M1/U3): atomically bump policy epoch AND latch `_fence_error`
                # under `_policy_lock` (while `_reload_inflight > 0` blocks any new commit) so ALL
                # cached spent and legacy-proof save/compaction authorities are invalidated AND no
                # in-flight save/compaction can commit after reload fails.
                err_msg = _format_safe_io_error(
                    exc, self._store_basename(self._fence_store, "<fence_store>")
                )
                self._latch_fence_error(err_msg, bump_epoch=True)
            except BaseException as exc:
                # r1az / r1ba (M2): interrupted reload (KeyboardInterrupt/SystemExit/etc.) MUST ALSO
                # atomically bump policy epoch AND latch `_fence_error` under `_policy_lock`
                # BEFORE `_reload_inflight` drops to 0 so stale pre-reload proof authority is
                # refused fail-closed until a clean reload succeeds; re-raise original interrupt.
                try:
                    err_msg = _format_safe_io_error(
                        exc, self._store_basename(self._fence_store, "<fence_store>")
                    )
                    self._latch_fence_error(err_msg, bump_epoch=True)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as latch_exc:  # noqa: BLE001 - never replace original interrupt
                    _attach_cleanup_exit_error(exc, latch_exc, label="reload invalidation")
                raise

    def _persist_fence_snapshot_with_prune(
        self,
        snap: Mapping[str, Any],
        *,
        prune_candidates: Optional[Iterable[int]] = None,
        require_persist: bool = False,
    ) -> tuple[bool, set[int]]:
        """r1ag / r1ah / r1ar / r1as (M1/M2/R1-L2): persist a pre-copied route fence snapshot
        OUTSIDE `_stop_lock` and inside `_policy_op_guard()` so `pins.setter` cannot change pins
        while `save_route`, `_write_raw`, `os.fsync`, or `compact_stop_journal` is in flight.
        Live policy authority (`_has_live_policy_authority`) is re-checked before `save_route`,
        inside `save_route`, before `compact_stop_journal`, and inside `compact_stop_journal`,
        so any failed or in-flight reload immediately strips spent/compaction/legacy authority
        and stops the save from using it. When live authority holds (no `_fence_error`, no reload
        in flight), prior-epoch ordinary `state.spent` proofs are re-verified OUTSIDE `_stop_lock`
        against the current pins so valid pin rotations clean up already-cleared stops without
        waiting for a clean reload."""
        candidate_set = {int(v) for v in (prune_candidates or ()) if _whole(v)}
        if self._fence_store is None:
            return True, candidate_set
        cur_snap = snap
        with self._policy_op_guard():
            for _attempt in range(4):
                route_id = cur_snap["route_id"]
                snap_clear_gen = cur_snap.get("clear_gen", 0)
                pruned_out: set[int] = set()
                journal_errors: list[str] = []
                stale_out: list[bool] = []
                is_stale = self._route_clear_gen.get(route_id, 0) != snap_clear_gen
                snap_pins = cur_snap.get("pins")
                snap_epoch = cur_snap.get("pin_epoch")
                auth_ok = (
                    isinstance(snap_pins, Pins)
                    and isinstance(snap_epoch, int)
                    and self._has_live_policy_authority(snap_pins, snap_epoch)
                )
                promoted_by_route: dict[str, dict[str, Record]] = {}
                if auth_ok:
                    assert isinstance(snap_pins, Pins) and isinstance(snap_epoch, int)
                    auth_cb: Callable[[], bool] = (
                        lambda _p=snap_pins, _e=snap_epoch: self._has_live_policy_authority(_p, _e)
                    )
                    commit_guard_cb: Callable[[], Any] = (
                        lambda _p=snap_pins, _e=snap_epoch: self._policy_commit_guard(_p, _e)
                    )
                    eff_verified_spent = set(cur_snap["verified_spent"])
                    eff_verified_spent_by_route = {
                        r_id: set(ds) for r_id, ds in cur_snap["verified_spent_by_route"].items()
                    }
                    eff_verified_proofs_by_route = {
                        r_id: dict(pm)
                        for r_id, pm in cur_snap.get("verified_spent_proofs_by_route", {}).items()
                    }
                    stale_target = cur_snap.get("stale_spent_proofs") or {}
                    if stale_target and auth_cb():
                        reverified_target = self._reverify_stale_spent_proofs(
                            route_id, stale_target, snap_pins
                        )
                        if reverified_target and auth_cb():
                            eff_verified_spent.update(reverified_target)
                            eff_verified_spent_by_route.setdefault(route_id, set()).update(
                                reverified_target
                            )
                            eff_verified_proofs_by_route.setdefault(route_id, {}).update(
                                reverified_target
                            )
                            promoted_by_route[route_id] = reverified_target
                    raw_v_legacy = cur_snap.get("verified_legacy_demoted")
                    eff_v_legacy = (
                        dict(raw_v_legacy)
                        if (raw_v_legacy and auth_cb() and snap_pins.distinct())
                        else {}
                    )
                else:
                    auth_cb = lambda: False
                    commit_guard_cb = _always_revoked_commit_guard
                    eff_verified_spent = set()
                    eff_verified_spent_by_route = {}
                    eff_verified_proofs_by_route = {}
                    eff_v_legacy = {}
                if not is_stale:
                    save_succeeded = False
                    local_busy = False
                    save_err_msg: Optional[str] = None
                    try:
                        save_kwargs: dict[str, Any] = {
                            "cleared_pending_versions": cur_snap["cleared_pending_versions"],
                            "journal_error_out": journal_errors,
                            "verified_spent": eff_verified_spent,
                            "stale_check": (
                                lambda _r=route_id, _g=snap_clear_gen, _has_vl=bool(eff_v_legacy): (
                                    self._route_clear_gen.get(_r, 0) != _g
                                    or (_has_vl and self._fence_error is not None)
                                )
                            ),
                            "stale_out": stale_out,
                            "authority_check": auth_cb,
                            "commit_guard": commit_guard_cb,
                        }
                        if candidate_set:
                            save_kwargs["prune_pending_versions"] = candidate_set
                            save_kwargs["pruned_out"] = pruned_out
                        if eff_v_legacy:
                            save_kwargs["verified_legacy_demoted"] = eff_v_legacy
                        self._fence_store.save_route(
                            route_id,
                            cur_snap["fence"],
                            cur_snap["caller_spent"],
                            cur_snap["pending_clear"],
                            cur_snap["caller_proofs"],
                            cur_snap["uncommitted_stops"],
                            **save_kwargs,
                        )
                        save_succeeded = True
                    except _StoreSaveLockLocalBusy:
                        # Close-out P1-07: typed local-busy refusal ONLY (spares commit authority;
                        # P1-01 still freezes value acts store-wide while any stop is unsaved).
                        local_busy = True
                        return False, set()
                    except Exception as exc:  # noqa: BLE001 - keep in-memory stop, freeze value acts until recovered
                        save_err_msg = _format_safe_io_error(
                            exc, self._store_basename(self._fence_store, "<fence_store>")
                        )
                        self._latch_fence_error(save_err_msg)
                        return False, set()
                    except BaseException as exc:
                        # Close-out P1-06: latch on BaseException (e.g. KeyboardInterrupt) before
                        # re-raising so an interrupt inside save_route or its handler never skips latch.
                        save_err_msg = _format_safe_io_error(
                            exc, self._store_basename(self._fence_store, "<fence_store>")
                        )
                        raise
                    finally:
                        if not save_succeeded and not local_busy and self._fence_error is None:
                            self._latch_fence_error(
                                save_err_msg
                                or f"{self._store_basename(self._fence_store, '<fence_store>')}: save_route interrupted"
                            )
                    if stale_out:
                        is_stale = True
                if is_stale:
                    # Generation or policy-authority mismatch: stale snapshot was dropped before
                    # writing disk. If policy authority was invalidated (clear_gen unchanged),
                    # abort fail-closed without retrying/replacing the file (r1at M1). Otherwise
                    # re-snapshot fresh only when stops remain active / explicit prune candidates
                    # remain, or drop cleanly without touching disk.
                    clear_gen_changed = self._route_clear_gen.get(route_id, 0) != snap_clear_gen
                    if not clear_gen_changed:
                        return False, set()
                    if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        _LOG.warning(
                            "gate_rv stale snapshot re-check skipped on busy stop lock (route=%s); caller may retry",
                            route_id,
                        )
                        return False, set()
                    try:
                        self._drain_pending_stops_under_stop_lock()
                        st = self._routes.get(route_id)
                        still_needed = (
                            bool(candidate_set)
                            or require_persist
                            or (st is not None and any(d in st.fence for d in cur_snap["fence"]))
                        )
                        if not still_needed or st is None:
                            return True, set()
                        cur_snap = self._snapshot_route_for_persist_under_stop_lock(route_id, st)
                    finally:
                        self._stop_lock.release()
                    continue
                # Close-out P1-02: record confirmed main-store persisted digests ONLY after
                # `save_route()` succeeded and was not stale.
                if cur_snap["fence"]:
                    st_p = self._routes.get(route_id)
                    if st_p is not None:
                        st_p.persisted_stops.update(cur_snap["fence"].keys())
                if journal_errors:
                    # r1w-b: main FenceStore save succeeded while side-journal probe/read faulted;
                    # latch _journal_probe_error at ERROR level and keep return True (P6).
                    self._journal_probe_error = journal_errors[0]
                    _LOG.error("gate_rv side stop journal read failed during save (%s)", journal_errors[0])
                elif self._fence_store.path is not None:
                    jpath: Optional[Path] = None
                    try:
                        jpath = _stop_journal_path(self._fence_store.path)
                        if _journal_present(jpath):
                            if auth_cb():
                                assert isinstance(snap_pins, Pins)
                                for r_id, stale_map in cur_snap.get(
                                    "stale_spent_proofs_by_route", {}
                                ).items():
                                    if r_id == route_id or not stale_map:
                                        continue
                                    if not auth_cb():
                                        break
                                    reverified_sib = self._reverify_stale_spent_proofs(
                                        r_id, stale_map, snap_pins
                                    )
                                    if reverified_sib and auth_cb():
                                        eff_verified_spent_by_route.setdefault(r_id, set()).update(
                                            reverified_sib
                                        )
                                        eff_verified_proofs_by_route.setdefault(r_id, {}).update(
                                            reverified_sib
                                        )
                                        promoted_by_route[r_id] = reverified_sib
                            if auth_cb():
                                compact_verified = eff_verified_spent_by_route
                                compact_proofs = eff_verified_proofs_by_route
                            else:
                                compact_verified = {}
                                compact_proofs = {}
                            self._fence_store.compact_stop_journal(
                                verified_spent_by_route=compact_verified,
                                verified_spent_proofs_by_route=compact_proofs,
                                authority_check=auth_cb,
                                commit_guard=commit_guard_cb,
                            )
                    except Exception as exc:  # noqa: BLE001 - main store save already succeeded
                        # r1w-P6 / r1x / r1y: latch dedicated _journal_probe_error (errno + basename only),
                        # log at ERROR, keep return True because the main FenceStore save succeeded.
                        # Only a clean _load_fence_store() clears it.
                        jpath_name = jpath.name if jpath is not None else "<journal>"
                        j_msg = _format_safe_io_error(exc, jpath_name)
                        self._journal_probe_error = j_msg
                        _LOG.error("gate_rv side stop journal compaction failed (%s: %s)", type(exc).__name__, j_msg)
                if promoted_by_route and auth_cb():
                    assert isinstance(snap_epoch, int)
                    if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        try:
                            if auth_cb():
                                for r_id, p_map in promoted_by_route.items():
                                    st_r = self._routes.get(r_id)
                                    if st_r is None:
                                        continue
                                    for d, prec in p_map.items():
                                        if d in st_r.spent and st_r.spent_proofs.get(d) == prec:
                                            st_r.spent_verified_epoch[d] = snap_epoch
                        finally:
                            self._stop_lock.release()
                return True, pruned_out
            return False, set()

    def _persist_fence_with_prune(
        self,
        route_id: str,
        state: _RouteState,
        *,
        prune_candidates: Optional[Iterable[int]] = None,
    ) -> tuple[bool, set[int]]:
        """r1ag / r1ah: always called OUTSIDE `_stop_lock`; snapshots route state under a brief
        `_stop_lock`, releases it, and runs disk persistence outside `_stop_lock`. Transient
        `_stop_lock` contention returns `(False, set())` without latching store-wide `_fence_error`."""
        candidate_set = {int(v) for v in (prune_candidates or ()) if _whole(v)}
        if self._fence_store is None:
            return True, candidate_set
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            _LOG.warning(
                "gate_rv fence snapshot skipped on busy stop lock (route=%s); caller may retry",
                route_id,
            )
            return False, set()
        try:
            self._drain_pending_stops_under_stop_lock()
            snap = self._snapshot_route_for_persist_under_stop_lock(route_id, state)
        finally:
            self._stop_lock.release()
        return self._persist_fence_snapshot_with_prune(snap, prune_candidates=candidate_set)

    def _persist_fence(self, route_id: str, state: _RouteState) -> bool:
        persisted, _pruned = self._persist_fence_with_prune(route_id, state)
        return persisted

    def _flush_unsaved_stops(self) -> None:
        """r1ag / r1ah: best-effort durable flush of any pending or unsaved in-memory stops once a
        major store operation releases its file locks or on the next stop opportunity. Runs OUTSIDE
        `_stop_lock` (taking `_stop_lock` only for brief in-memory drain/snapshot). Never clears an
        existing error latch and never removes or weakens any stop."""
        if self._fence_store is None:
            if self._has_drainable_pending_stops() or self._unsaved_stop_routes:
                if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    try:
                        self._drain_pending_stops_under_stop_lock()
                        self._unsaved_stop_routes.clear()
                    finally:
                        self._stop_lock.release()
            return
        for _ in range(4):
            if not self._has_drainable_pending_stops() and not self._unsaved_stop_routes:
                return
            if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                return
            try:
                self._drain_pending_stops_under_stop_lock()
                snaps: list[tuple[str, dict[str, Any], int, set[int]]] = []
                for r_id in sorted(self._unsaved_stop_routes):
                    st = self._routes.get(r_id)
                    if st is None or (not st.fence and not st.completed_pending_clears):
                        self._unsaved_stop_routes.discard(r_id)
                        continue
                    snap = self._snapshot_route_for_persist_under_stop_lock(r_id, st)
                    snaps.append((
                        r_id,
                        snap,
                        self._route_stop_seq.get(r_id, 0),
                        set(snap["cleared_pending_versions"]),
                    ))
            finally:
                self._stop_lock.release()
            if not snaps:
                return
            all_ok = True
            for r_id, snap, rseq, prune_vers in snaps:
                persisted, _ = self._persist_fence_snapshot_with_prune(
                    snap, prune_candidates=(prune_vers or None)
                )
                if persisted:
                    if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        try:
                            if (
                                self._route_stop_seq.get(r_id, 0) == rseq
                                and not self._pending_for_route(r_id)
                            ):
                                self._unsaved_stop_routes.discard(r_id)
                        finally:
                            self._stop_lock.release()
                else:
                    all_ok = False
                    for d, adm in snap["fence"].items():
                        self._append_unsaved_stop_journal_with_base(adm.record, d, adm.base_known)
            if not all_ok:
                return

    def mark_restored(self, route_id: Optional[str] = None) -> None:
        """CD-P-2299 / K-M1 / r1al / r1am (M2, K-2): mark all routes (route_id=None) or one
        specific route restored so value-raising acts stay frozen until reconcile() succeeds for
        that route.
        Lock order (K-2): global lock order is strictly acyclic (`_op_lock -> _stop_lock` as a
        pure in-memory leaf, never held across disk/head/public/store-lock I/O, and
        `_op_lock -> _store_file_lock(main) -> _store_file_lock(journal) -> _FORK_LOCK`).
        `mark_restored()` NEVER acquires `_op_lock` and NEVER raises for lock contention;
        `recover_version_store()` holds `_op_lock` and calls `self.mark_restored()`, preserving
        `_op_lock -> _stop_lock`.
        Pending-flag rule (K-2): `_restore_pending_all` / `_restore_pending_routes` /
        `_restore_pending_marks` are written atomically (under CPython 3.12 GIL) or folded/cleared
        under `_stop_lock` AFTER authoritative reconcile flags and `_restore_gen` advance, and
        `_route_needs_reconcile()` reads them lock-free FIRST, exactly like `_pending_stops`."""
        if route_id is not None and not (isinstance(route_id, str) and route_id):
            raise GateRefused("invalid route id for mark_restored")
        mark_sentinel = object()
        self._restore_pending_marks.append((mark_sentinel, route_id))
        if route_id is None:
            self._restore_pending_all = True
        else:
            self._restore_pending_routes.add(route_id)
        if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            try:
                self._fold_restore_pending_under_stop_lock()
            finally:
                self._stop_lock.release()

    def _fold_restore_pending_under_stop_lock(self) -> bool:
        """M2: fold all lock-free pending restoration marks into `_reconcile_all_needed` /
        `_routes_needing_reconcile` while holding `_stop_lock`. Applies authoritative reconcile
        flags and advances `_restore_gen` BEFORE consuming the exact folded prefix from
        `_restore_pending_marks` and clearing pending flags, so no later mark is ever erased
        and there is zero visibility gap under CPython 3.12 GIL."""
        if (
            not self._restore_pending_marks
            and not self._restore_pending_all
            and not self._restore_pending_routes
        ):
            return False
        folded_any = False
        for _ in range(4):
            batch = list(self._restore_pending_marks)
            if not batch:
                if self._restore_pending_all:
                    self._reconciled_routes.clear()
                    self._reconcile_all_needed = True
                    self._routes_needing_reconcile.clear()
                    self._restore_gen += 1
                    self._restore_pending_all = False
                    folded_any = True
                if self._restore_pending_routes:
                    routes = list(self._restore_pending_routes)
                    for r_id in routes:
                        self._routes_needing_reconcile.add(r_id)
                        self._reconciled_routes.discard(r_id)
                    self._restore_gen += 1
                    for r_id in routes:
                        self._restore_pending_routes.discard(r_id)
                    folded_any = True
                break
            for _tok, r_id in batch:
                if r_id is None:
                    self._reconciled_routes.clear()
                    self._reconcile_all_needed = True
                    self._routes_needing_reconcile.clear()
                else:
                    self._routes_needing_reconcile.add(r_id)
                    self._reconciled_routes.discard(r_id)
            self._restore_gen += len(batch)
            folded_any = True
            del self._restore_pending_marks[: len(batch)]
            remaining = list(self._restore_pending_marks)
            if not any(r is None for _t, r in remaining):
                self._restore_pending_all = False
            rem_routes = {r for _t, r in remaining if r is not None}
            for _tok, r_id in batch:
                if r_id is not None and r_id not in rem_routes:
                    self._restore_pending_routes.discard(r_id)
            if not self._restore_pending_marks:
                break
        for _tok, r_id in list(self._restore_pending_marks):
            if r_id is None:
                self._restore_pending_all = True
            else:
                self._restore_pending_routes.add(r_id)
        return folded_any

    def _route_needs_reconcile(self, route_id: str) -> bool:
        """M2 / K-2: reads `_restore_pending_all`, `_restore_pending_routes`, and
        `_restore_pending_marks` lock-free FIRST (exactly like `_pending_stops`), then reads
        `_routes_needing_reconcile` / `_reconcile_all_needed` (matching fold-before-clear order
        under `_stop_lock` so there is zero visibility gap under CPython 3.12 GIL)."""
        if self._restore_pending_all or route_id in self._restore_pending_routes:
            return True
        if self._restore_pending_marks:
            for _tok, r_id in list(self._restore_pending_marks):
                if r_id is None or r_id == route_id:
                    return True
        if route_id in self._routes_needing_reconcile:
            return True
        if self._reconcile_all_needed and route_id not in self._reconciled_routes:
            return True
        return False

    # -- time ------------------------------------------------------------------------------------------

    def _now(self) -> Optional[float]:
        try:
            now = self._clock()
        except Exception:  # noqa: BLE001 - no clock = no time = fail closed
            return None
        return float(now) if _finite(now) else None

    # -- signatures ------------------------------------------------------------------------------------

    def _signers(self, record: Record, slot_of: Callable[[str], Optional[str]]) -> dict:
        """slot -> the first key of that slot whose signature verifies over the record hash."""
        digest = record_hash(record)
        slots: dict = {}
        seen: set = set()
        for item in record.signatures:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                continue
            key, signature = item
            if not isinstance(key, str) or key in seen or key in self._forbidden:
                continue
            seen.add(key)
            slot = slot_of(key)
            if slot is None:
                continue
            try:
                ok = self._verify(key, digest, signature) is True
            except Exception:  # noqa: BLE001 - a signature that cannot be checked does not count
                ok = False
            if ok and slot not in slots:
                slots[slot] = key
        return slots

    def _slots(self, record: Record) -> set:
        return set(self._signers(record, self.pins.slot_of))

    def _still_two_key(self, signers: tuple) -> bool:
        """CD-N-47: a two-key record that now rests on a retired or unconfirmed pin gives an empty scope."""
        cur_pins = self.pins
        if not cur_pins.distinct():
            return False
        return {cur_pins.slot_of(key) for key in signers} == {"A", "B"}

    def _readback_ok(self, record: Record) -> bool:
        try:
            got = self._public.read(record.route_id, record.version)
        except Exception:  # noqa: BLE001 - no readback = not read back
            return False
        if not isinstance(got, Mapping) or got.get("source") != "own_node":
            return False
        return (got.get("hash") == record_hash(record) and got.get("route_id") == record.route_id
                and got.get("version") == record.version and got.get("expiry") == record.expiry)

    # -- measuring ---------------------------------------------------------------------------------------

    @staticmethod
    def _record_scope(record: Record) -> Scope:
        """What a record leaves in effect, its expiry the earlier of the scope's and the record's."""
        return replace(record.scope, expiry=min(record.scope.expiry, record.expiry))

    def effective_scope(self, route_id: str) -> Optional[Scope]:
        """The scope in effect, or None (empty). T-M4: verifies committed-head freshness (proven, finite
        committed_at, age <= head_max_age) and bindings on one head snapshot."""
        return self._effective_scope(route_id, head_snapshot=None)

    def _effective_scope(
        self,
        route_id: str,
        *,
        head_snapshot: Optional[Mapping[str, Any]] = None,
        snapshot_out: Optional[list[tuple[Any, Any, set[str]]]] = None,
    ) -> Optional[Scope]:
        if not isinstance(route_id, str) or not route_id:
            return None
        state = self._routes.get(route_id)
        if state is None:
            return None
        now = self._now()
        if now is None:
            return None
        top = state.top
        if top is None or top.kind in ("revoke", "retire") or state.two_key is not top:
            return None
        if not self._still_two_key(state.top_signers):
            return None
        # fix round 1i/1o (R1H-M1 / K-H1 / K-M1 / T-H1 / T-M4, CD-N-47 / CD-P-2299..2301): verify per-route
        # reconcile, local fence + marker binding, version store, public floor, and proven fresh head + bindings
        # on one snapshot (fail closed).
        if self._fence_fresh(route_id) is not None:
            return None
        if self._store_fresh(route_id) is not None:
            return None
        if self._public_floor_fresh(route_id) is not None:
            return None
        if head_snapshot is None:
            if self._head_fresh(route_id, check_binding=True) is not None:
                return None
        scope = self._record_scope(top)
        if route_id not in scope.routes or scope.expiry <= now:
            return None
        # r1ag / r1al (M1): read lock-free `_pending_stops` FIRST, then `state.fence` (matches
        # fence/top-before-pop order in writers so there is zero visibility gap).
        pending_stops = self._pending_for_route(route_id)
        fence_vals = list(state.fence.values())
        seen_fence_digests = {adm.digest for adm in fence_vals}
        for admitted in pending_stops + fence_vals:
            if not admitted.base_known:
                return None  # CD-P-2297: a narrowing on an unknown base: the route is state not proved
            record = admitted.record
            if record.kind == "revoke":
                return None  # a revocation by either key wins over every narrowing
            scope = intersect(scope, self._record_scope(record))
        if not _finite(scope.expiry) or scope.expiry <= now or route_id not in scope.routes:
            return None
        # M1 final non-I/O re-check (linearization point of effective_scope):
        # Order: pending -> fence -> route/top/two_key identity + active signers + pure-memory denial.
        # Writers set state.fence / state.top BEFORE popping `_pending_stops`, so this catches any
        # stop, narrower two-key record, retirement, or restore mark acknowledged before we return.
        if self._pending_for_route(route_id):
            return None
        if any(d not in seen_fence_digests for d in list(state.fence)):
            return None
        if (
            self._routes.get(route_id) is not state
            or state.top is not top
            or state.two_key is not top
            or not self._still_two_key(state.top_signers)
            or self._memory_denial(route_id) is not None
        ):
            return None
        if snapshot_out is not None:
            snapshot_out.append((state, top, seen_fence_digests))
        return scope

    @staticmethod
    def _widens(new: Record, current: Optional[Scope], base: Optional[Record]) -> bool:
        """CD-N-44: True unless the new record removes or lowers at least one thing and adds or raises nothing."""
        if current is None or base is None:
            return True  # nothing in effect: any record is a widening
        sc = new.scope
        try:
            if scope_problems(sc) or scope_problems(current):
                return True
            cl, nl = current.limit_map(), sc.limit_map()
            if not (sc.routes <= current.routes and sc.acts <= current.acts and sc.key_classes <= current.key_classes
                    and sc.receivers <= current.receivers):
                return True
            if set(nl) - set(cl) or any(nl[n] > cl[n] for n in nl if n in cl):
                return True
            if set(cl) - set(nl):
                return True  # a limit dropped = no longer limited = a widening
            if not (_finite(sc.expiry) and _finite(new.expiry) and _finite(current.expiry)):
                return True
            if sc.expiry > current.expiry or new.expiry > current.expiry:
                return True
            if new.finding_hash != base.finding_hash or new.ruling_id != base.ruling_id:
                return True
            new_expiry = min(sc.expiry, new.expiry)
            removes = (sc.routes < current.routes or sc.acts < current.acts or sc.key_classes < current.key_classes
                       or sc.receivers < current.receivers or any(nl[n] < cl[n] for n in nl)
                       or new_expiry < current.expiry)
            # a re-issue or renewal of the same scope is treated as opening or widening (CD-N-44)
            return not removes
        except Exception:  # noqa: BLE001 - what cannot be compared is a widening
            return True

    # -- records -----------------------------------------------------------------------------------------

    def _floor(self, route_id: str, state: Optional[_RouteState]) -> int:
        """The version floor: the version store's highest, never below this enforcer's own highest record,
        any retained local highest version, any durable recovery floor observed after store init(), or any
        durable route-retirement floor (M-1). Raises GateRefused when the store cannot be read."""
        highest = self._observed_local_highest(route_id)
        own = state.top.version if state is not None and state.top is not None else 0
        rec_floor = self._recovery_floor(route_id)
        ret_floor = self._retired_floor(route_id)
        return max(highest, own, rec_floor, ret_floor)

    def _named(self, state: _RouteState, names: tuple, *, clearing_version: Optional[int] = None) -> list:
        """Fix round 1h (R1G-M1, CD-P-2296): match admitted one-key records ONLY by exact canonical record hash
        (0x + 64 lowercase hex digits), never by unbound display record_id.
        r1an (MD): for fallback/demoted two-key stops in `state.fence`, named clearing also requires
        `clearing_version` to be strictly greater than the fallback stop's version."""
        wanted = {name for name in names if isinstance(name, str) and _RECORD_HASH.fullmatch(name)}
        matched: list[str] = []
        for digest, admitted in state.fence.items():
            if digest not in wanted:
                continue
            if self._is_two_key_revoke_form(admitted.record):
                if not _whole(clearing_version) or clearing_version <= admitted.record.version:
                    continue
            matched.append(digest)
        return matched

    def _base_of(self, state: _RouteState, record: Record) -> Optional[Record]:
        """Fix round 1c (CD-P-2296/2297): the base is the two-key record the signed bytes name (hash AND version),
        known to this enforcer; never the enforcer's current top. None = unknown base."""
        if record.base_hash is None or record.base_version is None:
            return None
        base = state.history.get(record.base_hash)
        if base is None or base.version != record.base_version or base.kind in ("revoke", "retire"):
            return None
        return base

    def _head_has_fence_hash(self, route_id: str, digest: str) -> bool:
        """r1p-L1: targeted stop-reflection check used only to confirm whether a stop digest appears in
        head['fence_hashes'][route_id] after commit_one_key(); never establishes or advances a verified
        head watermark and never replaces final verified-snapshot binding checks."""
        try:
            head = self._head.read()
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(head, Mapping):
            return False
        fh = head.get("fence_hashes")
        if not isinstance(fh, Mapping) or route_id not in fh:
            return False
        raw_hashes = fh[route_id]
        if raw_hashes is None or isinstance(raw_hashes, (str, bytes, bytearray, memoryview, Mapping)):
            return False
        try:
            return digest in list(raw_hashes)
        except TypeError:
            return False

    def _commit_stop_to_head_only(self, record: Record, digest: str, *, from_head: bool = False) -> bool:
        """Attempt head stop commit/reflection without touching the local fence store lock."""
        committer = getattr(self._head, "commit_one_key", None)
        if from_head and self._head_has_fence_hash(record.route_id, digest):
            return True
        if callable(committer):
            try:
                committer(record)
                # Fix round 1k (R1J-L3): ALWAYS verify head fence_hashes reflection whenever a commit hook is
                # invoked (including in-memory mode), so a no-op commit hook can never mark a stop committed.
                return self._head_has_fence_hash(record.route_id, digest)
            except Exception:  # noqa: BLE001 - local stop still stands offline; route stays frozen until committed
                return False
        return False

    def _append_unsaved_stop_journal_with_base(
        self, record: Record, digest: str, base_known: bool
    ) -> bool:
        """r1ag: append an unsaved stop to the crash-durable side stop journal OUTSIDE `_stop_lock`."""
        if self._fence_store is None:
            return False
        append_fn = getattr(self._fence_store, "append_stop_journal", None)
        has_path = getattr(self._fence_store, "path", None) is not None
        if not callable(append_fn):
            if has_path:
                _LOG.error(
                    "gate_rv side stop journal unavailable for unsaved stop (route=%s, digest=%s); "
                    "caller must re-send until persisted=True",
                    record.route_id,
                    digest,
                )
            return False
        try:
            ok = bool(append_fn(record, base_known=base_known))
        except Exception as exc:  # noqa: BLE001
            f_path = getattr(self._fence_store, "path", None)
            try:
                jpath_name = _stop_journal_path(Path(f_path)).name if f_path is not None else "<journal>"
            except Exception:  # noqa: BLE001
                jpath_name = "<journal>"
            safe_detail = _format_safe_io_error(exc, jpath_name)
            _LOG.error(
                "gate_rv side stop journal write raised for unsaved stop (route=%s, digest=%s, %s); "
                "caller must re-send until persisted=True",
                record.route_id,
                digest,
                safe_detail,
            )
            return False
        if not ok and has_path:
            _LOG.error(
                "gate_rv side stop journal write failed for unsaved stop (route=%s, digest=%s); "
                "stop is in memory only — caller must re-send until persisted=True",
                record.route_id,
                digest,
            )
        return ok

    def _append_unsaved_stop_journal(self, record: Record, state: _RouteState, digest: str) -> bool:
        admitted = state.fence.get(digest)
        base_known = admitted.base_known if admitted is not None else (record.kind == "revoke")
        return self._append_unsaved_stop_journal_with_base(record, digest, base_known)

    def _persist_stop_snapshot_outside_stop_lock(
        self,
        record: Record,
        state: _RouteState,
        snap: Mapping[str, Any],
        digest: str,
        base_known: bool,
        route_seq_snap: int,
        *,
        track: bool,
    ) -> tuple[bool, bool]:
        """r1ag: persist a stop that is ALREADY in `state.fence` entirely OUTSIDE `_stop_lock`
        so disk I/O / fsync / store flock waits NEVER hold `_stop_lock`. Returns
        `(persisted_main, journal_saved)`."""
        persisted, _ = self._persist_fence_snapshot_with_prune(snap)
        if not persisted:
            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                try:
                    self._note_unsaved_stop(record.route_id, digest)
                    self._stop_seq += 1
                    self._route_stop_seq[record.route_id] = self._route_stop_seq.get(record.route_id, 0) + 1
                finally:
                    self._stop_lock.release()
            else:
                self._pending_stops[(record.route_id, digest)] = _Admitted(record, digest, base_known)
            journal_saved = self._append_unsaved_stop_journal_with_base(record, digest, base_known)
            if not journal_saved:
                _LOG.error(
                    "gate_rv STOP NOT SAVED: stop could not be saved to main fence store or side stop journal "
                    "(route=%s, kind=%s, digest=%s); stop kept in memory only — caller must re-send until persisted=True",
                    record.route_id,
                    record.kind,
                    digest,
                )
            return False, journal_saved
        if not track:
            need_clear_uncomm = False
            snap2: Optional[dict[str, Any]] = None
            seq2 = route_seq_snap
            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                try:
                    if digest in state.uncommitted_stops:
                        state.uncommitted_stops.discard(digest)
                        need_clear_uncomm = True
                        snap2 = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                        seq2 = self._route_stop_seq.get(record.route_id, 0)
                    elif (
                        self._route_stop_seq.get(record.route_id, 0) == route_seq_snap
                        and not self._pending_for_route(record.route_id)
                    ):
                        self._unsaved_stop_routes.discard(record.route_id)
                finally:
                    self._stop_lock.release()
            if need_clear_uncomm and snap2 is not None:
                persisted2, _ = self._persist_fence_snapshot_with_prune(snap2)
                if not persisted2:
                    if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        try:
                            self._note_unsaved_stop(record.route_id, digest)
                            self._stop_seq += 1
                            self._route_stop_seq[record.route_id] = (
                                self._route_stop_seq.get(record.route_id, 0) + 1
                            )
                        finally:
                            self._stop_lock.release()
                    else:
                        self._pending_stops[(record.route_id, digest)] = _Admitted(record, digest, base_known)
                    journal_saved = self._append_unsaved_stop_journal_with_base(record, digest, base_known)
                    if not journal_saved:
                        _LOG.error(
                            "gate_rv STOP NOT SAVED: stop could not be saved to main fence store or side stop journal "
                            "(route=%s, kind=%s, digest=%s); stop kept in memory only — caller must re-send until persisted=True",
                            record.route_id,
                            record.kind,
                            digest,
                        )
                    return False, journal_saved
                if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    try:
                        if (
                            self._route_stop_seq.get(record.route_id, 0) == seq2
                            and not self._pending_for_route(record.route_id)
                        ):
                            self._unsaved_stop_routes.discard(record.route_id)
                    finally:
                        self._stop_lock.release()
        else:
            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                try:
                    if (
                        self._route_stop_seq.get(record.route_id, 0) == route_seq_snap
                        and not self._pending_for_route(record.route_id)
                    ):
                        self._unsaved_stop_routes.discard(record.route_id)
                finally:
                    self._stop_lock.release()
        return True, False

    @staticmethod
    def _is_two_key_revoke_form(record: Record) -> bool:
        """True when `record` has canonical two-key revoke shape (`kind == 'revoke'` with
        `signer_slot`, `base_version`, and `base_hash` all `None`)."""
        return (
            record.kind == "revoke"
            and record.signer_slot is None
            and record.base_version is None
            and record.base_hash is None
        )

    def _superseded_two_key_revoke_outcome(
        self, record: Record, digest: str, state: Optional[_RouteState]
    ) -> Optional[Outcome]:
        """r1al (L2/L3/S13): single supersession oracle used across normal, contended, and
        head-reconciliation entry points. Returns a truthful refusal (never re-applying) when a
        two-key revoke is already in `state.history` while `state.top` is a different record at a
        strictly higher version, OR when it was cleared by name into `state.spent`. Returns `None`
        when the record is not superseded."""
        if not self._is_two_key_revoke_form(record) or state is None:
            return None
        top = state.top
        if digest in state.history:
            if top is not None and record_hash(top) != digest and top.version > record.version:
                return Outcome(
                    False,
                    f"superseded by two-key record version {top.version}: not in force; "
                    "to stop now send a one-key revoke or a fresh two-key revoke",
                )
        if digest in set(state.spent):
            proof = state.spent_proofs.get(digest)
            sup_ver: Optional[int] = None
            if top is not None and record_hash(top) != digest and top.version > record.version:
                sup_ver = top.version
            elif proof is not None and _whole(proof.version) and proof.version > record.version:
                sup_ver = proof.version
            elif proof is not None and _whole(proof.version):
                sup_ver = proof.version
            if sup_ver is not None:
                return Outcome(
                    False,
                    f"superseded by two-key record version {sup_ver}: not in force; "
                    "to stop now send a one-key revoke or a fresh two-key revoke",
                    already_spent=True,
                )
            return Outcome(
                False,
                "superseded by a later two-key record: not in force; "
                "to stop now send a one-key revoke or a fresh two-key revoke",
                already_spent=True,
            )
        return None

    def _submit_one_key(
        self,
        record: Record,
        state: Optional[_RouteState] = None,
        *,
        from_head: bool = False,
        defer_head_commit: bool = False,
    ) -> Outcome:
        """CD-P-2295 to CD-P-2298 / r1af / r1ag / r1ah / r1al: a revoke or a strict narrowing,
        by either key alone (an unconfirmed pin counts), with no store, head or public record.
        Enters lock-free `_pending_stops` BEFORE any disk/lstat/lock check (zero filesystem/syscall
        calls of any kind under `_stop_lock`), acquires ONLY the brief in-memory `_stop_lock`
        (NEVER `_op_lock`), persists outside `_stop_lock` to main `FenceStore` (falling back to
        the side stop journal), and automatically flushes any previously pending/unsaved stops on
        completion. If `_stop_lock` is ever busy, NEVER refuses the stop: leaves it active in
        lock-free `_pending_stops` and returns `Outcome(applied=True, persisted=False)` with
        distinct `'STOP NOT SAVED'` reason and ERROR log (`'STOP NOT APPLIED'` is reserved
        strictly for real refusals where `applied=False`)."""
        digest = record_hash(record)
        key = (record.route_id, digest)
        committer = getattr(self._head, "commit_one_key", None)
        track = self._enforcer_set is not None or callable(committer)

        # r1ah (M1) / r1al (L2/L3/S13): pure in-memory pre-check & immediate `_pending_stops`
        # admission BEFORE any disk/lstat probe or `_stop_lock` wait.
        st_ro = state if state is not None else self._routes.get(record.route_id)
        sup_out = self._superseded_two_key_revoke_outcome(record, digest, st_ro)
        if sup_out is not None:
            return sup_out
        if st_ro is not None and digest in set(st_ro.spent):
            return Outcome(
                False,
                "this one-key record was cleared by name and is spent: it never applies again",
                already_spent=True,
            )
        base_known_pre = True
        if record.kind != "revoke":
            if st_ro is not None:
                known = st_ro.history.get(record.base_hash) if record.base_hash is not None else None
                if known is not None and (
                    known.version != record.base_version or known.kind in ("revoke", "retire")
                ):
                    return Outcome(False, "a one-key record names a known base with the wrong version: refused")
                base = self._base_of(st_ro, record)
                if base is None:
                    base_known_pre = False
                elif self._widens(record, self._record_scope(base), base):
                    return Outcome(False, "a one-key record must be a strict removal against its base: refused")
                else:
                    base_known_pre = True
            else:
                base_known_pre = False

        was_in_fence_before = bool(st_ro is not None and digest in st_ro.fence)
        my_pending_obj: Optional[_Admitted] = None
        if not was_in_fence_before:
            my_pending_obj = _Admitted(record, digest, base_known_pre)
            self._pending_stops[key] = my_pending_obj

        # r1ah (M1): evaluate `FenceStore.durability_uncertain` (which calls `os.lstat`) strictly
        # OUTSIDE `_stop_lock` so ZERO filesystem/syscalls ever execute while `_stop_lock` is held.
        fence_uncertain_checked = False
        fence_uncertain_pre = False
        if was_in_fence_before:
            fence_uncertain_pre = bool(
                self._fence_store is not None and getattr(self._fence_store, "durability_uncertain", False)
            )
            fence_uncertain_checked = True

        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            # Lock-free admission into `_pending_stops`: NEVER refuse a valid stop for a busy lock.
            # Close-out P1-05 / N-03: also append to the crash-durable side stop journal (dedicated
            # lock, does not acquire `_stop_lock`) so a stop admitted under contention or an
            # orphaned `_stop_lock` survives a crash.
            st_cur = state if state is not None else self._routes.get(record.route_id)
            if st_cur is None or digest not in st_cur.fence:
                self._pending_stops[key] = my_pending_obj or _Admitted(record, digest, base_known_pre)
            journal_saved = self._append_unsaved_stop_journal_with_base(
                record, digest, base_known_pre
            )
            _LOG.error(
                "gate_rv STOP NOT SAVED: stop lock busy; stop applied in memory as pending "
                "(route=%s, kind=%s, digest=%s, journal_saved=%s) — caller must re-send until persisted=True",
                record.route_id,
                record.kind,
                digest,
                journal_saved,
            )
            return Outcome(
                True,
                f"STOP NOT SAVED: stop lock busy for route {record.route_id}; stop active in memory "
                f"(pending{'; saved to side stop journal only' if journal_saved else ''}) — caller must re-send until persisted=True",
                head_committed=(False if track else None),
                persisted=False,
            )
        needs_head_commit = False
        need_persist = False
        already_clean_duplicate = False
        persist_snap: Optional[dict[str, Any]] = None
        route_seq_snap = 0
        base_known = record.kind == "revoke"
        base_reason = ""
        try:
            our_pending_waiting = (
                my_pending_obj is not None and self._pending_stops.get(key) is my_pending_obj
            )
            self._drain_pending_stops_under_stop_lock(
                exclude_key=(key if our_pending_waiting else None)
            )
            if state is None:
                state = self._routes.setdefault(record.route_id, _RouteState())
            sup_out_locked = self._superseded_two_key_revoke_outcome(record, digest, state)
            if sup_out_locked is not None:
                if our_pending_waiting:
                    self._pending_stops.pop(key, None)
                return sup_out_locked
            if digest in state.spent:
                if our_pending_waiting:
                    self._pending_stops.pop(key, None)
                return Outcome(
                    False,
                    "this one-key record was cleared by name and is spent: it never applies again",
                    already_spent=True,
                )
            if digest in state.fence:
                if our_pending_waiting:
                    self._pending_stops.pop(key, None)
                admitted_cur = state.fence[digest]
                base_known = admitted_cur.base_known
                if my_pending_obj is not None and admitted_cur is my_pending_obj:
                    # Another thread drained our brand-new pending stop into `state.fence` while
                    # we waited for `_stop_lock`: preserve the first-admission reason & persist it.
                    self._note_unsaved_stop(record.route_id, digest, track=track)
                    persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                    route_seq_snap = self._route_stop_seq.get(record.route_id, 0)
                    need_persist = True
                    needs_head_commit = track
                    if record.kind == "revoke":
                        base_reason = "revoked at once"
                    elif base_known:
                        base_reason = "narrowed at once"
                    else:
                        base_reason = (
                            "narrowing on an unknown base: the route is not proved until a two-key record names this record"
                        )
                else:
                    # Pure in-memory check only (ZERO syscalls under `_stop_lock`).
                    # Close-out P1-02: require positive durability witness (`digest in state.persisted_stops`)
                    # when a FenceStore is configured rather than trusting `state.fence` alone.
                    mem_uncertain = bool(
                        self._fence_store is not None
                        and getattr(self._fence_store, "_durability_uncertain", False)
                    )
                    fence_uncertain = (
                        fence_uncertain_pre
                        or mem_uncertain
                        or (
                            not fence_uncertain_checked
                            and self._fence_store is not None
                            and self._fence_store.path is not None
                        )
                    )
                    if (
                        digest in state.uncommitted_stops
                        or fence_uncertain
                        or record.route_id in self._unsaved_stop_routes
                        or (self._fence_store is not None and digest not in state.persisted_stops)
                    ):
                        self._note_unsaved_stop(record.route_id, digest, track=track)
                        persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                        route_seq_snap = self._route_stop_seq.get(record.route_id, 0)
                        need_persist = True
                        base_reason = "already in force: nothing changes"
                        needs_head_commit = track
                    else:
                        already_clean_duplicate = True
            elif record.kind == "revoke":
                base_known = True
                self._note_unsaved_stop(record.route_id, digest, track=track)
                self._stop_seq += 1
                self._route_stop_seq[record.route_id] = self._route_stop_seq.get(record.route_id, 0) + 1
                state.fence[digest] = _Admitted(record, digest, True)
                if our_pending_waiting:
                    self._pending_stops.pop(key, None)
                persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                route_seq_snap = self._route_stop_seq[record.route_id]
                need_persist = True
                base_reason = "revoked at once"
                needs_head_commit = track
            else:
                known = state.history.get(record.base_hash) if record.base_hash is not None else None
                if known is not None and (known.version != record.base_version or known.kind in ("revoke", "retire")):
                    # fix round 1d/1s (R1C-L3 / r1s L2): a base hash this enforcer holds, paired with another version
                    # (or naming a revocation or route retirement), is provably contradictory: refused, never fenced as
                    # an unknown base
                    if our_pending_waiting:
                        self._pending_stops.pop(key, None)
                    return Outcome(False, "a one-key record names a known base with the wrong version: refused")
                base = self._base_of(state, record)
                if base is None:
                    # CD-P-2297: a base still unknown: the route stays state not proved until a two-key record names it
                    base_known = False
                    self._note_unsaved_stop(record.route_id, digest, track=track)
                    self._stop_seq += 1
                    self._route_stop_seq[record.route_id] = self._route_stop_seq.get(record.route_id, 0) + 1
                    state.fence[digest] = _Admitted(record, digest, False)
                    if our_pending_waiting:
                        self._pending_stops.pop(key, None)
                    persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                    route_seq_snap = self._route_stop_seq[record.route_id]
                    need_persist = True
                    base_reason = (
                        "narrowing on an unknown base: the route is not proved until a two-key record names this record"
                    )
                    needs_head_commit = track
                elif self._widens(record, self._record_scope(base), base):
                    if our_pending_waiting:
                        self._pending_stops.pop(key, None)
                    return Outcome(False, "a one-key record must be a strict removal against its base: refused")
                else:
                    base_known = True
                    self._note_unsaved_stop(record.route_id, digest, track=track)
                    self._stop_seq += 1
                    self._route_stop_seq[record.route_id] = self._route_stop_seq.get(record.route_id, 0) + 1
                    state.fence[digest] = _Admitted(record, digest, True)
                    if our_pending_waiting:
                        self._pending_stops.pop(key, None)
                    persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
                    route_seq_snap = self._route_stop_seq[record.route_id]
                    need_persist = True
                    base_reason = "narrowed at once"
                    needs_head_commit = track
        finally:
            self._stop_lock.release()

        if already_clean_duplicate:
            if self._has_drainable_pending_stops() or self._unsaved_stop_routes:
                self._flush_unsaved_stops()
            return Outcome(
                True,
                "already in force: nothing changes",
                head_committed=(True if track else None),
            )

        # Outside _stop_lock: never hold _stop_lock across disk I/O or head/network reads!
        assert state is not None
        persisted = True
        journal_saved = False
        if need_persist and persist_snap is not None:
            persisted, journal_saved = self._persist_stop_snapshot_outside_stop_lock(
                record, state, persist_snap, digest, base_known, route_seq_snap, track=track
            )

        committed: Optional[bool] = None
        if needs_head_commit:
            if from_head or not defer_head_commit:
                committed_bool = self._commit_stop_to_head_only(record, digest, from_head=from_head)
                committed = committed_bool
                if persisted and committed_bool:
                    post_snap: Optional[dict[str, Any]] = None
                    post_seq = 0
                    if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        try:
                            if digest in state.fence and digest not in state.spent:
                                state.uncommitted_stops.discard(digest)
                                post_snap = self._snapshot_route_for_persist_under_stop_lock(
                                    record.route_id, state
                                )
                                post_seq = self._route_stop_seq.get(record.route_id, 0)
                        finally:
                            self._stop_lock.release()
                    if post_snap is not None:
                        persisted, _ = self._persist_fence_snapshot_with_prune(post_snap)
                        if not persisted:
                            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                                try:
                                    self._note_unsaved_stop(record.route_id, digest)
                                    self._stop_seq += 1
                                    self._route_stop_seq[record.route_id] = (
                                        self._route_stop_seq.get(record.route_id, 0) + 1
                                    )
                                finally:
                                    self._stop_lock.release()
                            else:
                                self._pending_stops[(record.route_id, digest)] = _Admitted(
                                    record, digest, base_known
                                )
                            journal_saved = self._append_unsaved_stop_journal_with_base(
                                record, digest, base_known
                            )
                            if not journal_saved:
                                _LOG.error(
                                    "gate_rv STOP NOT SAVED: stop could not be saved to main fence store "
                                    "or side stop journal after head commit (route=%s, kind=%s, digest=%s)",
                                    record.route_id,
                                    record.kind,
                                    digest,
                                )
                        else:
                            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                                try:
                                    if (
                                        self._route_stop_seq.get(record.route_id, 0) == post_seq
                                        and not self._pending_for_route(record.route_id)
                                    ):
                                        self._unsaved_stop_routes.discard(record.route_id)
                                finally:
                                    self._stop_lock.release()
            else:
                committed = False

        # r1ah (L3): automatically flush any previously contended/pending stops on other routes
        # once this stop persists cleanly so durability does not depend solely on explicit retries.
        if persisted and (self._has_drainable_pending_stops() or self._unsaved_stop_routes):
            self._flush_unsaved_stops()

        reason = base_reason
        if committed is False and base_reason != "already in force: nothing changes":
            reason += "; stop not yet committed to head (route frozen until committed)"
        if not persisted:
            if not journal_saved:
                reason = (
                    f"STOP NOT SAVED: {reason}; stop in memory only — neither main fence store "
                    f"nor side stop journal saved (persisted=False) — caller must re-send until persisted=True"
                )
            else:
                reason = (
                    f"STOP NOT SAVED: {reason}; stop saved to side stop journal only, not main "
                    f"durable fence store (persisted=False)"
                )
        return Outcome(True, reason, head_committed=committed, persisted=persisted)

    def _ensure_post_init_head_floor(
        self,
        route_id: str,
        *,
        head_snapshot: Optional[Mapping[str, Any]] = None,
        read_fault_out: Optional[list[str]] = None,
    ) -> tuple[Optional[Mapping[str, Any]], Optional[str]]:
        """Fix round 1j/1l/1m/1n/1o (R1I-H1/M1, R1K-M1/L3, R1M-M1, INV-M6, T-H1, CD-P-2300): when enforcer_set
        is configured (mandatory for file-backed stores) and this VersionStore has never committed a version for
        route_id (highest == 0) AND route_id was NOT explicitly zero-verified before publication AND has not
        yet pinned its once-per-process head floor, verify the committed head (single snapshot) before admitting
        any open/widen/renew and durably record its route_versions[route_id] as a recovery floor once if > 0.
        Never treats absence (or 0) in head route_versions as evidence of version 0 and never pins on absence."""
        if self._enforcer_set is None:
            return head_snapshot, None
        if self._floor_write_error:
            return head_snapshot, self._floor_write_error
        if route_id in self._head_snapshotted_routes:
            return head_snapshot, None
        try:
            store_ver = self._read_local_highest(route_id)
        except GateRefused as exc:
            err_msg = _format_safe_io_error(
                exc, self._store_basename(self.versions, "<version_store>")
            )
            if read_fault_out is not None:
                read_fault_out.append(err_msg)
            return head_snapshot, err_msg
        if store_ver > 0:
            self._head_snapshotted_routes.add(route_id)
            return head_snapshot, None
        if route_id in self._zero_verified_routes:
            return head_snapshot, None
        if head_snapshot is None:
            head, head_err = self._read_verified_head_snapshot(route_id)
            if head_err or head is None:
                return None, f"after store init, committed head must be proven before admitting a route ({head_err})"
        else:
            head = head_snapshot
        if not isinstance(head, Mapping) or not isinstance(head.get("route_versions"), Mapping):
            return head, "after store init, committed head must supply route_versions (CD-P-2300)"
        head_ver = head["route_versions"].get(route_id, 0)
        if not _whole(head_ver) or head_ver < 0:
            return head, "the gate head route version is not a whole number"
        if head_ver > 0:
            self._head_init_floors[route_id] = max(self._head_init_floors.get(route_id, 0), head_ver)
            recorder = getattr(self.versions, "record_recovery_floor", None)
            if callable(recorder):
                try:
                    recorder(route_id, head_ver)
                except Exception as exc:  # noqa: BLE001
                    return head, self._record_floor_write_error("post_init_head_recovery_floor", exc)
            self._head_snapshotted_routes.add(route_id)
        return head, None

    def submit(self, record: Record) -> Outcome:
        # r1af: run pure record validation first so authenticated one-key stops (and contended
        # two-key revokes) NEVER wait on `_op_lock` and take ONLY the short `_stop_lock`.
        problems = record_problems(record)
        if problems:
            return Outcome(False, "not a gate record: " + "; ".join(problems))
        if record.kind in ONE_KEY_KINDS:
            with self._policy_op_guard() as (submit_pins, _submit_epoch):
                one_signers = self._signers(record, submit_pins.one_key_slot_of)
                if not one_signers:
                    return Outcome(False, f"a {record.kind} needs a pinned gate key")
                two_signers = self._signers(record, submit_pins.slot_of)
                two = set(two_signers) == {"A", "B"} and submit_pins.distinct()
                if record.kind == "revoke" and two:
                    if self._op_lock.acquire(blocking=False):
                        try:
                            state = self._routes.setdefault(record.route_id, _RouteState())
                            return self._two_key_revoke(record, state, two_signers)
                        finally:
                            self._op_lock.release()
                    # r1al (D1/S1, L2/L3/S13): check unified supersession oracle first; otherwise
                    # admit immediately as an offline plain stop under _stop_lock only (clears nothing,
                    # ever; never refused or delayed behind _op_lock).
                    st_ro = self._routes.get(record.route_id)
                    sup_out = self._superseded_two_key_revoke_outcome(record, record_hash(record), st_ro)
                    if sup_out is not None:
                        return sup_out
                    outcome = self._submit_one_key(record, defer_head_commit=True)
                    if outcome.applied:
                        return Outcome(
                            outcome.applied,
                            outcome.reason + " (two-key revoke kept as a stop; it clears nothing)",
                            head_committed=outcome.head_committed,
                            already_spent=outcome.already_spent,
                            persisted=outcome.persisted,
                        )
                    return outcome
                # CD-P-2296 (fix round 1c): the slot label in the signed bytes is the slot whose key signed
                if record.signer_slot not in one_signers:
                    return Outcome(
                        False,
                        f"a one-key {record.kind} must be signed by the key of the slot its signed bytes name",
                    )
                outcome = self._submit_one_key(record, defer_head_commit=self._op_lock.locked())
                if not outcome.applied and "strict removal" in outcome.reason:
                    return Outcome(
                        False,
                        "a record labelled narrow that widens is refused: an opening or a widening is "
                        "an open or widen record signed by both gate keys",
                    )
                return outcome
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            if getattr(record, "kind", None) == "retire":
                return Outcome(False, "retire_route: retire in progress", persisted=False)
            return Outcome(False, "submit: verifier operation in progress", persisted=False)
        try:
            return self._submit_locked(record)
        finally:
            self._op_lock.release()

    def _known_stale_watermark_reason(self, route_id: str, version: int) -> Optional[str]:
        """r1ap (M2) / r1aq (M1): check ALL retained committed-head, own-node public-record,
        recovery, and retired floors (disk + all in-memory retained caches including
        `_head_persisted_floors` and `_public_persisted_floors`) without writing. Returns the
        standard refusal reason when `version` is stale against any known unretired watermark
        or floor, or None otherwise."""
        try:
            known_head = self._observed_head_floor(route_id)
        except Exception:  # noqa: BLE001 - fall back to all retained in-memory unretired head watermarks
            known_head = self._mem_observed_head_floor(route_id)
        if known_head > version:
            return "a version below the committed head version is refused (stale replay)"
        try:
            known_pub = self._observed_public_floor(route_id)
        except Exception:  # noqa: BLE001 - fall back to all retained in-memory public watermarks
            known_pub = self._mem_observed_public_floor(route_id)
        if known_pub > version:
            return (
                "a later gate record version is already published on our own node's "
                "public record (CD-P-2300)"
            )
        try:
            known_rec = self._recovery_floor(route_id)
        except Exception:  # noqa: BLE001 - fall back to retained in-memory recovery floor
            known_rec = self._mem_recovery_floor(route_id)
        if known_rec >= version:
            return (
                "after store init on an already-known route (or when v1 was published "
                "before enforcer startup), a fresh two-key record strictly above the "
                "recovery floor is required (CD-P-2300)"
            )
        try:
            known_ret = self._retired_floor(route_id)
        except Exception:  # noqa: BLE001 - fall back to retained in-memory retired floor
            known_ret = self._mem_retired_floor(route_id)
        if known_ret >= version:
            return "a version that is not above the highest seen is refused (replay)"
        try:
            known_local = self._observed_local_highest(route_id)
        except Exception:  # noqa: BLE001 - fall back to retained in-memory local highest floor
            known_local = self._mem_local_highest(route_id)
        if known_local > version:
            return "a version that is not above the highest seen is refused (replay)"
        return None

    def _deferred_k7_retry_outcome(self, record: Record, detail: str) -> Outcome:
        """r1ap (M2 / L1): return a consistent Outcome when an exact K-7 pending install cannot
        complete due to a store floor/read/durability fault. Always refuses as stale if any
        retained committed-head or public-record watermark is already above `record.version`;
        otherwise returns `applied=True, persisted=False` (never `applied=False` after
        `raise_to()` succeeded)."""
        stale_reason = self._known_stale_watermark_reason(record.route_id, record.version)
        if stale_reason is not None:
            return Outcome(False, stale_reason)
        return Outcome(
            True,
            f"submit: version {record.version} raised on disk, in-memory install deferred "
            f"({detail}); retry submit()",
            persisted=False,
        )

    def _submit_locked(self, record: Record) -> Outcome:
        # r1as (L2): hold `_policy_op_guard()` across signature verification, floor checks,
        # version raise, and in-memory install so a pin change mid-submit refuses with
        # `pins: pin_change_in_flight:` and never installs a record checked under old pins.
        with self._policy_op_guard() as (submit_pins, submit_epoch):
            return self._submit_locked_impl(record, submit_pins, submit_epoch)

    def _submit_locked_impl(self, record: Record, submit_pins: Pins, submit_epoch: int) -> Outcome:
        problems = record_problems(record)
        if problems:
            return Outcome(False, "not a gate record: " + "; ".join(problems))
        if record.route_id in FORBIDDEN_ROUTES and record.kind not in ONE_KEY_KINDS:
            return Outcome(False, "route K never opens")
        if record.kind not in ONE_KEY_KINDS and (record.scope.key_classes & FORBIDDEN_KEY_CLASSES
                                                 or record.scope.routes & FORBIDDEN_ROUTES):
            return Outcome(False, "no hosted mainnet work key, hosted spend key or route K opens in any state")
        state = self._routes.setdefault(record.route_id, _RouteState())
        two_signers = self._signers(record, submit_pins.slot_of)
        two = set(two_signers) == {"A", "B"} and submit_pins.distinct()

        if record.kind in ONE_KEY_KINDS:
            one_signers = self._signers(record, submit_pins.one_key_slot_of)
            if not one_signers:
                return Outcome(False, f"a {record.kind} needs a pinned gate key")
            if record.kind == "revoke" and two:
                return self._two_key_revoke(record, state, two_signers)
            # CD-P-2296 (fix round 1c): the slot label in the signed bytes is the slot whose key signed
            if record.signer_slot not in one_signers:
                return Outcome(False, f"a one-key {record.kind} must be signed by the key of the slot its signed "
                                      "bytes name")
            outcome = self._submit_one_key(record, state)
            if not outcome.applied and "strict removal" in outcome.reason:
                # fix round 1c: a record labelled narrow that widens is refused, whoever signs it; it never falls
                # into the widening path (an opening or widening is an open or widen record, public record first)
                return Outcome(False, "a record labelled narrow that widens is refused: an opening or a widening is "
                                      "an open or widen record signed by both gate keys")
            return outcome

        if record.kind == "retire":
            return self._retire_route_locked(record)

        # open, widen or renew (a widening, CD-N-44): the forbidden invariants are checked again here (CD-P-2124)
        if (record.route_id in FORBIDDEN_ROUTES or record.scope.key_classes & FORBIDDEN_KEY_CLASSES
                or record.scope.routes & FORBIDDEN_ROUTES):
            return Outcome(False, "no hosted mainnet work key, hosted spend key or route K opens in any state")
        if not submit_pins.distinct():
            return Outcome(False, "this build pins fewer than two distinct gate keys: nothing opens or widens")
        if not two:
            return Outcome(False, "open or widen needs both gate keys (slot A and slot B)")
        if record.route_id not in record.scope.routes:
            return Outcome(False, "the record's scope does not name its own route")
        digest = record_hash(record)
        pending_inst = self._pending_open_installs.get(record.route_id)
        exact_pending_retry = (
            pending_inst is not None
            and pending_inst == (digest, record.version)
            and (state.top is None or state.top.version < record.version)
        )
        if exact_pending_retry:
            try:
                pre_rec_floor = self._recovery_floor(record.route_id)
                pre_ret_floor = self._retired_floor(record.route_id)
                pre_local_floor = self._floor(record.route_id, state)
                pre_head_floor = self._observed_head_floor(record.route_id)
                pre_pub_floor = self._observed_public_floor(record.route_id)
            except GateRefused as exc:
                safe_err = _format_safe_io_error(
                    exc, self._store_basename(self.versions, "<version_store>")
                )
                return self._deferred_k7_retry_outcome(record, safe_err)
            exact_pending_retry = (
                record.version == pre_local_floor
                and record.version > pre_rec_floor
                and record.version > pre_ret_floor
            )
            if exact_pending_retry:
                if pre_head_floor > record.version:
                    return Outcome(
                        False, "a version below the committed head version is refused (stale replay)"
                    )
                if pre_pub_floor > record.version:
                    return Outcome(
                        False,
                        "a later gate record version is already published on our own node's "
                        "public record (CD-P-2300)",
                    )
        if exact_pending_retry and getattr(self.versions, "durability_uncertain", False):
            # r1an/r1ao MB (K-7): handle durability of an exact pending install BEFORE
            # `_head_route_version_if_fresh()` can run a head-floor no-op fsync barrier (which
            # would otherwise latch `_floor_write_error` and return applied=False on a disk
            # error, or clear uncertainty without calling `ensure_durable()`). All freshness
            # checks still run below before installation.
            ensure_fn = getattr(self.versions, "ensure_durable", None)
            if not callable(ensure_fn):
                return Outcome(
                    True,
                    f"submit: version {record.version} raised on disk, version store durability "
                    "is uncertain and cannot run fsync barrier; retry submit()",
                    persisted=False,
                )
            try:
                ensure_fn()
            except Exception as exc:  # noqa: BLE001 - K-7: never applied=False after raise_to succeeded
                safe_err = _format_safe_io_error(
                    exc, self._store_basename(self.versions, "<version_store>")
                )
                return Outcome(
                    True,
                    f"submit: version {record.version} raised on disk, durability barrier failed "
                    f"({safe_err}); retry submit()",
                    persisted=False,
                )
        if self._floor_write_error:
            if exact_pending_retry:
                return self._deferred_k7_retry_outcome(record, self._floor_write_error)
            return Outcome(False, self._floor_write_error)
        init_read_faults: list[str] = []
        head_snap, init_err = self._ensure_post_init_head_floor(
            record.route_id, read_fault_out=init_read_faults
        )
        if init_err:
            if exact_pending_retry and (
                (self._floor_write_error and init_err == self._floor_write_error)
                or bool(init_read_faults)
            ):
                return self._deferred_k7_retry_outcome(record, init_err)
            return Outcome(False, init_err)
        pub_init_read_faults: list[str] = []
        pub_init_err = self._ensure_post_init_public_floor(
            record.route_id, read_fault_out=pub_init_read_faults
        )
        if pub_init_err:
            if exact_pending_retry and (
                (self._floor_write_error and pub_init_err == self._floor_write_error)
                or bool(pub_init_read_faults)
            ):
                return self._deferred_k7_retry_outcome(record, pub_init_err)
            return Outcome(False, pub_init_err)
        head_read_faults: list[str] = []
        head_ver, head_ver_err = self._head_route_version_if_fresh(
            record.route_id, head_snapshot=head_snap, read_fault_out=head_read_faults
        )
        if head_ver_err:
            if exact_pending_retry and (
                (self._floor_write_error and head_ver_err == self._floor_write_error)
                or bool(head_read_faults)
            ):
                return self._deferred_k7_retry_outcome(record, head_ver_err)
            return Outcome(False, head_ver_err)
        try:
            rec_floor = self._recovery_floor(record.route_id)
            ret_floor = self._retired_floor(record.route_id)
            local_floor = self._floor(record.route_id, state)
        except GateRefused as exc:
            safe_err = _format_safe_io_error(
                exc, self._store_basename(self.versions, "<version_store>")
            )
            if exact_pending_retry:
                if head_ver is not None and record.version < head_ver:
                    return Outcome(
                        False, "a version below the committed head version is refused (stale replay)"
                    )
                return self._deferred_k7_retry_outcome(record, safe_err)
            return Outcome(False, safe_err)
        retrying_raised_install = (
            pending_inst is not None
            and pending_inst == (digest, record.version)
            and record.version == local_floor
            and (state.top is None or state.top.version < record.version)
            and record.version > rec_floor
            and record.version > ret_floor
        )
        if record.version <= local_floor and not retrying_raised_install:
            if rec_floor > 0 and record.version <= rec_floor:
                return Outcome(False, "after store init on an already-known route (or when v1 was published "
                                      "before enforcer startup), a fresh two-key record strictly above the "
                                      "recovery floor is required (CD-P-2300)")
            return Outcome(False, "a version that is not above the highest seen is refused (replay)")
        # Fix round 1l (R1K-M1): refuse versions strictly < head_ver; accept == head_ver when
        # record.version > local_floor (and own-node readback + pub_ver == record.version below) so a
        # lagging enforcer in a multi-enforcer set catches up cleanly on a shared head.
        if head_ver is not None and record.version < head_ver:
            return Outcome(False, "a version below the committed head version is refused (stale replay)")
        pub_ver: Optional[int] = None
        if self._enforcer_set is not None:
            try:
                pub_ver = self._public_highest_version(record.route_id)
            except _VersionStoreReadFault as exc:
                safe_err = _format_safe_io_error(
                    exc, self._store_basename(self.versions, "<version_store>")
                )
                if retrying_raised_install:
                    return self._deferred_k7_retry_outcome(record, safe_err)
                return Outcome(False, safe_err)
            except GateRefused as exc:
                if retrying_raised_install and self._floor_write_error and str(exc) == self._floor_write_error:
                    return self._deferred_k7_retry_outcome(record, self._floor_write_error)
                return Outcome(False, _format_safe_io_error(exc, "<public_records>"))
            if pub_ver > record.version:
                return Outcome(False, "a later gate record version is already published on our own node's "
                                      "public record (CD-P-2300)")
        if not self._readback_ok(record):
            return Outcome(False, "open or widen waits for the public-record readback on our own node")
        if pub_ver is not None and pub_ver < record.version:
            return Outcome(False, "own-node public record highest version disagrees with read-back record")
        if not retrying_raised_install:
            try:
                self.versions.raise_to(record.route_id, record.version)
            except GateRefused as exc:
                return Outcome(
                    False, _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
                )
            self._record_local_highest(record.route_id, record.version)
        elif getattr(self.versions, "durability_uncertain", False):
            # Defense-in-depth if a peer handle marked uncertainty after the pre-head barrier.
            ensure_fn = getattr(self.versions, "ensure_durable", None)
            if not callable(ensure_fn):
                return Outcome(
                    True,
                    f"submit: version {record.version} raised on disk, version store durability "
                    "is uncertain and cannot run fsync barrier; retry submit()",
                    persisted=False,
                )
            try:
                ensure_fn()
            except Exception as exc:  # noqa: BLE001 - K-7: never applied=False after raise_to succeeded
                safe_err = _format_safe_io_error(
                    exc, self._store_basename(self.versions, "<version_store>")
                )
                return Outcome(
                    True,
                    f"submit: version {record.version} raised on disk, durability barrier failed "
                    f"({safe_err}); retry submit()",
                    persisted=False,
                )
        # r1v-P3(a) / r1w-2,3,6: reload the fence/stop store + side journal before named clearing and
        # pending_clear pruning (bind=False so a concurrent main-store lock still allows read-only
        # reload while verifying markers). If reload sets _fence_error, skip pruning AND surface the
        # store reload failure in Outcome(persisted=False, reason=...).
        reload_error: Optional[str] = None
        if self._fence_store is not None:
            self._load_fence_store(bind=False)
            reload_error = self._fence_error
        # r1ag / r1al / r1am (L5, K-7): read verified journal stops OUTSIDE `_stop_lock`, then
        # acquire brief `_stop_lock` for BOTH named clearing AND installing
        # `state.top/top_signers/two_key/history` in one region so a timeout on the optional
        # second `_stop_lock` (memory prune only) never leaves the route wedged. After `raise_to`
        # succeeded, the outcome is NEVER `applied=False` (K-7): if this first `_stop_lock`
        # acquire times out, record `_pending_open_installs[route_id] = (digest, record.version)`
        # and return `Outcome(True, ... retry submit(), persisted=False)` so the route stays
        # fail-closed (`state.top.version < versions.highest`) until exact retry installs
        # `state.top` and clears named stops (while different same-version records remain refused
        # as replay).
        journal_entries = self._read_verified_journal_stops(record.route_id)
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            self._pending_open_installs[record.route_id] = (digest, record.version)
            return Outcome(
                True,
                f"submit: version {record.version} raised on disk, in-memory install deferred "
                "(stop lock busy); retry submit()",
                persisted=False,
            )
        persist_snap: Optional[dict[str, Any]] = None
        prune_candidates: set[int] = set()
        remaining: list[str] = []
        try:
            self._drain_pending_stops_under_stop_lock()
            self._merge_journal_stops_under_stop_lock(journal_entries)
            # the clearing by name (read back above): only the records this record names, never the others (CD-P-2296)
            fence_changed = False
            for named in self._named(state, record.cleared_one_key_ids, clearing_version=record.version):
                base = state.fence[named].record
                if base.kind == "narrow" or base.kind == "revoke":
                    state.spent.add(named)
                    state.spent_proofs[named] = record
                    state.spent_verified_epoch[named] = submit_epoch
                    state.uncommitted_stops.discard(named)
                    state.persisted_stops.discard(named)
                    del state.fence[named]
                    fence_changed = True
            # R1I-L1 / r1u-4 / r1v-P3(a) / r1w-2,3: collect candidate superseded pending_clear versions
            # WITHOUT mutating state.pending_clear or completed_pending_clears before save_route commits under
            # main->journal locks against merged fence + journal. Commit deletions and tombstones in memory
            # ONLY after save succeeds and ONLY for versions actually pruned under lock.
            if not self._fence_error and not self._journal_probe_error:
                for p_ver, (p_rec, _p_names) in state.pending_clear.items():
                    if (p_ver < record.version
                            and all(
                                h in state.spent or (h not in state.fence and h not in state.uncommitted_stops)
                                for h in p_rec.cleared_one_key_ids
                            )):
                        prune_candidates.add(p_ver)
            if fence_changed:
                self._route_clear_gen[record.route_id] = self._route_clear_gen.get(record.route_id, 0) + 1
            if fence_changed or prune_candidates:
                persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
            state.top = record
            state.top_signers = (two_signers["A"], two_signers["B"])
            state.two_key = record
            state.history[digest] = record
            self._pending_open_installs.pop(record.route_id, None)
            remaining = sorted(admitted.record.record_id for admitted in list(state.fence.values()))
        finally:
            self._stop_lock.release()

        persisted = True
        actually_pruned: set[int] = set()
        if persist_snap is not None:
            persisted, actually_pruned = self._persist_fence_snapshot_with_prune(
                persist_snap, prune_candidates=prune_candidates
            )
        if reload_error:
            persisted = False

        # Optional second `_stop_lock` region (L5): memory bookkeeping prune only (`state.top` is
        # already installed). If `_stop_lock` is busy here, keep `applied=True` with computed
        # `persisted` (deferred memory prune heals cleanly on next reload/reconcile).
        if persisted and actually_pruned:
            if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                try:
                    self._drain_pending_stops_under_stop_lock()
                    pruned_any_mem = False
                    for p_ver in actually_pruned:
                        p_entry = state.pending_clear.get(p_ver)
                        if p_entry is not None and any(h in state.fence for h in p_entry[0].cleared_one_key_ids):
                            continue
                        state.pending_clear.pop(p_ver, None)
                        state.completed_pending_clears.add(p_ver)
                        pruned_any_mem = True
                    if pruned_any_mem:
                        self._route_clear_gen[record.route_id] = (
                            self._route_clear_gen.get(record.route_id, 0) + 1
                        )
                    remaining = sorted(admitted.record.record_id for admitted in list(state.fence.values()))
                finally:
                    self._stop_lock.release()
        self._flush_unsaved_stops()
        reason = "opened or widened"
        if remaining:
            reason += "; one-key records not named stay in force: " + ", ".join(remaining)
        if reload_error:
            reason += f"; local fence store reload failed ({reload_error}); run reconcile()"
        return Outcome(True, reason, persisted=persisted)

    def retire_route(self, record: Record) -> Outcome:
        """r1q M-1 / r1r M-2 (Owner ruling #14201 Decision 1 Option A + #14265): retire ONLY `record.route_id`'s
        active committed-head watermark via a published two-key route-retirement record (`kind="retire"`,
        `signer_slot=None`, empty `scope.acts`, signed by both active confirmed gate keys A and B, published and
        read back by our own node before it counts). Refuses (`active_stop_present` / `active_stop_check_unavailable`)
        while the route has any active or uncommitted one-key stop (local fence, uncommitted_stops, unreadable fence
        store, or uncleared committed-head fence_hashes) so operators clear stops first. Removes ONLY that route's
        active watermark, never lowers any sibling route's watermark, survives a restart via durable
        `retired_floors[route_id]` + raised `versions[route_id]`, keeps that route's value acts refused (exits stay
        open), and can NEVER re-admit a lower version of the same route id. Serialized per-verifier via
        `self._op_lock` across the entire retire transaction (floor read through cleanup)."""
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "retire_route: retire in progress", persisted=False)
        try:
            return self._retire_route_locked(record)
        finally:
            self._op_lock.release()

    def _retire_route_locked(self, record: Record) -> Outcome:
        with self._policy_op_guard() as (retire_pins, _retire_epoch):
            return self._retire_route_locked_impl(record, retire_pins)

    def _retire_route_locked_impl(self, record: Record, retire_pins: Pins) -> Outcome:
        problems = record_problems(record)
        if problems:
            return Outcome(False, "retire_route: not a gate record: " + "; ".join(problems))
        if record.kind != "retire":
            return Outcome(False, "retire_route requires a retire record")
        if (record.route_id in FORBIDDEN_ROUTES or record.scope.key_classes & FORBIDDEN_KEY_CLASSES
                or record.scope.routes & FORBIDDEN_ROUTES):
            return Outcome(False, "no hosted mainnet work key, hosted spend key or route K opens in any state")
        if record.route_id not in record.scope.routes:
            return Outcome(False, "retire_route: the record's scope does not name its own route")
        if not retire_pins.distinct():
            return Outcome(False, "retire_route: this build pins fewer than two distinct gate keys")
        two_signers = self._signers(record, retire_pins.slot_of)
        if set(two_signers) != {"A", "B"}:
            return Outcome(False, "retire_route requires both active confirmed gate keys (slot A and slot B)")
        if self._floor_write_error:
            return Outcome(False, self._floor_write_error)
        if getattr(self.versions, "durability_uncertain", False):
            return Outcome(
                False,
                "retire_route: active_stop_check_unavailable: version store durability is uncertain until a fsync barrier succeeds",
            )
        if self._fence_store is not None and getattr(self._fence_store, "durability_uncertain", False):
            return Outcome(
                False,
                "retire_route: active_stop_check_unavailable: local fence store durability is uncertain until a fsync barrier succeeds",
            )
        retire_fn = getattr(self.versions, "retire_head_floor", None)
        if not callable(retire_fn):
            return Outcome(False, "retire_route: version store does not support durable route retirement")
        # r1u-1 (M1) / r1v-P7: reload the fence/stop store + side journal monotonically from disk
        # BEFORE checking self._fence_error (one reload, then one check) so a transient lock-busy or read
        # hiccup heals on retry without requiring reconcile() (#14713(b)) and never leaves sibling routes frozen.
        if self._fence_store is not None:
            self._load_fence_store()
        if self._fence_error:
            return Outcome(
                False,
                f"retire_route: active_stop_check_unavailable: local fence store error ({self._fence_error}); run reconcile()",
            )
        if self._journal_probe_error:
            return Outcome(
                False,
                f"retire_route: active_stop_check_unavailable: stop side journal error ({self._journal_probe_error}); run reconcile()",
            )
        if record.route_id in self._spent_readback_errors:
            return Outcome(
                False,
                f"retire_route: active_stop_check_unavailable: {self._spent_readback_errors[record.route_id]}",
            )
        state = self._routes.setdefault(record.route_id, _RouteState())
        if state.fence or state.uncommitted_stops:
            return Outcome(
                False,
                f"retire_route: active_stop_present: cannot retire route {record.route_id} while active or "
                "uncommitted one-key stops remain in force (clear stops first)",
            )
        if state.pending_clear:
            return Outcome(
                False,
                f"retire_route: pending_clear_present: cannot retire route {record.route_id} while "
                "pending clear entries remain (complete_clear first)",
            )
        # r1s F1: require ONE fresh verified committed-head snapshot usable for BOTH active-stop and version
        # checks. Never fall back to a second head read or cached watermark when the head is stale, unproven,
        # unreadable, or experienced a floor-write error.
        head_snap, head_snap_err = self._read_verified_head_snapshot(record.route_id)
        if head_snap_err is not None or not isinstance(head_snap, Mapping):
            return Outcome(
                False,
                f"retire_route: active_stop_check_unavailable: committed head snapshot unavailable "
                f"({head_snap_err or 'not readable'})",
            )
        required = self._enforcer_set is not None
        if required or "enforcer_fences_fresh" in head_snap:
            if head_snap.get("enforcer_fences_fresh") is not True:
                return Outcome(
                    False,
                    "retire_route: active_stop_check_unavailable: not every enforcer has a fresh fence statement at the committed head",
                )
        rv = head_snap.get("route_versions")
        if required or "route_versions" in head_snap:
            if not isinstance(rv, Mapping):
                return Outcome(
                    False,
                    "retire_route: active_stop_check_unavailable: the gate head route_versions is not readable",
                )
        fh = head_snap.get("fence_hashes")
        if required or "fence_hashes" in head_snap:
            if not isinstance(fh, Mapping):
                return Outcome(
                    False,
                    "retire_route: active_stop_check_unavailable: the gate head fence_hashes is not readable",
                )
            if required and isinstance(rv, Mapping) and record.route_id in rv and record.route_id not in fh:
                return Outcome(
                    False,
                    f"retire_route: active_stop_check_unavailable: the gate head fence_hashes is missing active route {record.route_id}",
                )
            if record.route_id in fh:
                raw_hashes = fh[record.route_id]
                if raw_hashes is None or isinstance(raw_hashes, (str, bytes, bytearray, memoryview, Mapping)):
                    return Outcome(
                        False,
                        "retire_route: active_stop_check_unavailable: the gate head fence_hashes for this route is not readable",
                    )
                try:
                    head_stop_hashes = list(raw_hashes)
                except TypeError:
                    return Outcome(
                        False,
                        "retire_route: active_stop_check_unavailable: the gate head fence_hashes for this route is not readable",
                    )
                for h_digest in head_stop_hashes:
                    if (not isinstance(h_digest, str) or not _RECORD_HASH.fullmatch(h_digest)
                            or h_digest not in state.spent
                            or not self._spent_proof_satisfies_head_stop(record.route_id, h_digest, state)):
                        return Outcome(
                            False,
                            f"retire_route: active_stop_present: cannot retire route {record.route_id} while the "
                            "committed head still names an uncleared stop (clear stops first)",
                        )
        head_ver, head_ver_err = self._head_route_version_if_fresh(record.route_id, head_snapshot=head_snap)
        if head_ver_err:
            return Outcome(False, head_ver_err)
        try:
            local_floor = self._floor(record.route_id, state)
            obs_head = self._observed_head_floor(record.route_id)
            obs_pub = self._observed_public_floor(record.route_id)
        except GateRefused as exc:
            return Outcome(
                False, _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
            )
        if record.version <= local_floor:
            # r1x (L2/L3) / r1y / r1z: after a post-replace dir-fsync fault + durability barrier (e.g.
            # reconcile()), the authenticated retire record is already recorded on disk (retired_floor ==
            # highest == record.version). With a FenceStore configured, exact disk-hash identity is
            # enforced against retired_proofs; without a FenceStore, idempotent convergence is accepted
            # ONLY with a file-backed VersionStore (path is not None) AND an active enforcer_set
            # (public-highest check enabled), plus own-node readback. Every other mode, any lower version,
            # or any hash mismatch in FenceStore mode falls through to the fail-closed refusal.
            already_recorded = False
            if record.version == local_floor:
                min_head_chk = max(obs_head, head_ver if head_ver is not None else 0)
                if record.version >= min_head_chk and record.version >= obs_pub:
                    ret_floor_chk = getattr(self.versions, "retired_floor", None)
                    # Intentionally fail-closed: any read error on retired_floor/highest here
                    # leaves disk_rf/disk_hi as None so `already_recorded` stays False and
                    # retire_route falls through to the strict refusal below (never accepting
                    # convergence and never reaching save_retired_proof). Retain any validated
                    # raw `retired_floor` observation BEFORE reading `highest` so a fault on
                    # `highest` never discards a newly observed retirement (r1at M3), while
                    # keeping raw equality (`disk_rf == record.version`).
                    disk_rf: Optional[int] = None
                    disk_hi: Optional[int] = None
                    try:
                        raw_rf = ret_floor_chk(record.route_id) if callable(ret_floor_chk) else None
                    except Exception:  # noqa: BLE001
                        raw_rf = None
                    if _whole(raw_rf) and raw_rf >= 0:
                        self._record_retired_floor(record.route_id, raw_rf)
                        disk_rf = raw_rf
                    try:
                        disk_hi = self._read_local_highest(record.route_id)
                    except Exception:  # noqa: BLE001
                        disk_hi = None
                    if (
                        _whole(disk_rf)
                        and disk_rf == record.version
                        and _whole(disk_hi)
                        and disk_hi == record.version
                    ):
                        digest = record_hash(record)
                        proof_matches = False
                        if self._fence_store is not None:
                            load_ret_chk = getattr(self._fence_store, "load_retired_proofs", None)
                            if callable(load_ret_chk):
                                try:
                                    ex_proof = load_ret_chk().get(record.route_id)
                                except Exception:  # noqa: BLE001
                                    ex_proof = None
                                proof_matches = ex_proof is not None and record_hash(ex_proof) == digest
                        else:
                            # r1y (X6 fix a) / r1z: no FenceStore configured; accept idempotent
                            # convergence ONLY with a file-backed VersionStore (on-disk floors) AND
                            # an active enforcer_set (public-highest check enabled), plus own-node
                            # _readback_ok (validated below) — never state.top, memory-only stores,
                            # or legacy enforcer_set=None mode.
                            proof_matches = (
                                getattr(self.versions, "path", None) is not None
                                and self._enforcer_set is not None
                            )
                        if proof_matches:
                            pub_ok = True
                            if self._enforcer_set is not None:
                                try:
                                    pv = self._public_highest_version(record.route_id)
                                except GateRefused:
                                    pub_ok = False
                                else:
                                    pub_ok = pv == record.version
                            if pub_ok and self._readback_ok(record):
                                already_recorded = True
            if already_recorded:
                self._record_confirmed_retirement(record.route_id, record.version)
                digest = record_hash(record)
                if self._fence_store is not None:
                    clear_prev_fn = getattr(self._fence_store, "clear_retired_proof_prev", None)
                    if callable(clear_prev_fn):
                        try:
                            clear_prev_fn(record.route_id, digest)
                        except Exception as exc:  # noqa: BLE001
                            f_name = self._store_basename(self._fence_store, "<fence_store>")
                            safe_detail = _format_safe_io_error(exc, f_name)
                            self._latch_fence_error(
                                f"retired_proofs_prev cleanup failed during idempotent retirement ({safe_detail})"
                            )
                            return Outcome(
                                False,
                                f"retire_route: retired proof backup cleanup failed ({safe_detail}); retry retire_route()",
                                persisted=False,
                            )
                if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    self._flush_unsaved_stops()
                    return Outcome(
                        False,
                        f"retire_route: retirement recorded on disk (version {record.version}); "
                        "in-memory finish skipped (stop lock busy); retry retire_route()",
                        persisted=False,
                    )
                try:
                    self._drain_pending_stops_under_stop_lock()
                    state.top = record
                    state.two_key = None
                    state.top_signers = (two_signers["A"], two_signers["B"])
                    state.history[digest] = record
                    self._pending_open_installs.pop(record.route_id, None)
                finally:
                    self._stop_lock.release()
                self._flush_unsaved_stops()
                return Outcome(True, f"route {record.route_id} already retired at version {record.version}")
            return Outcome(False, "retire_route: retirement version must be strictly above highest/recovery/retired floor")
        min_head = max(obs_head, head_ver if head_ver is not None else 0)
        if record.version < min_head:
            return Outcome(False, "retire_route: retirement version cannot be below observed head watermark")
        if record.version < obs_pub:
            return Outcome(False, "retire_route: retirement version cannot be below observed public floor")
        pub_ver: Optional[int] = None
        if self._enforcer_set is not None:
            try:
                pub_ver = self._public_highest_version(record.route_id)
            except GateRefused as exc:
                return Outcome(False, _format_safe_io_error(exc, "<public_records>"))
            if pub_ver > record.version:
                return Outcome(False, "retire_route: a later gate record version is already published on our "
                                      "own node's public record (CD-P-2300)")
        if not self._readback_ok(record):
            return Outcome(False, "retire_route waits for the public-record readback on our own node")
        if pub_ver is not None and pub_ver < record.version:
            return Outcome(False, "retire_route: own-node public record highest version disagrees with read-back record")
        # Durably retain the authenticated two-key retire record in FenceStore (with locked
        # main->journal stop/pending recheck) before retiring the VersionStore watermark so recovery
        # after VersionStore loss can distinguish cleanly retired routes. Pass the validated prior
        # on-disk retired floor (`prior_disk_ret_floor`) so save_retired_proof replaces any stale
        # below-floor backup with the landed prior proof rather than discarding it. If
        # retire_head_floor() subsequently refuses, roll back the just-written proof (failing closed
        # if rollback also fails).
        save_ret_fn = getattr(self._fence_store, "save_retired_proof", None) if self._fence_store is not None else None
        prev_proof: Optional[Record] = None
        proof_saved = False
        f_name = self._store_basename(self._fence_store, "<fence_store>")
        v_name = self._store_basename(self.versions, "<version_store>")
        if callable(save_ret_fn):
            ret_floor_pre = getattr(self.versions, "retired_floor", None)
            if not callable(ret_floor_pre):
                return Outcome(
                    False,
                    "retire_route: version store has no retired_floor method; refusing proof save",
                    persisted=False,
                )
            try:
                pre_rf = ret_floor_pre(record.route_id)
            except Exception as exc:  # noqa: BLE001
                safe_pre = _format_safe_io_error(exc, v_name)
                return Outcome(
                    False,
                    f"retire_route: could not read retired floor before proof save ({safe_pre})",
                    persisted=False,
                )
            if not (_whole(pre_rf) and pre_rf >= 0):
                return Outcome(
                    False,
                    "retire_route: version store returned invalid retired floor before proof save",
                    persisted=False,
                )
            self._record_retired_floor(record.route_id, pre_rf)
            if pre_rf >= record.version:
                return Outcome(
                    False,
                    "retire_route: retirement version must be strictly above retired floor",
                    persisted=False,
                )
            prior_disk_ret_floor: int = pre_rf
            reload_after_stop_refusal = False
            stop_refusal_detail = ""
            # r1ag: NEVER hold `_stop_lock` across disk I/O (`load_stop_journal`,
            # `load_retired_proofs`, `save_retired_proof`, `rollback_retired_proof`).
            # Step 1: read journal stops outside `_stop_lock`.
            journal_entries = self._read_verified_journal_stops(record.route_id)
            # Step 2: take `_stop_lock` briefly ONLY for pure in-memory checks and snapshots.
            if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                return Outcome(
                    False,
                    "retire_route: active_stop_check_unavailable: stop lock busy",
                    persisted=False,
                )
            try:
                self._drain_pending_stops_under_stop_lock()
                self._merge_journal_stops_under_stop_lock(journal_entries)
                if self._fence_error:
                    return Outcome(
                        False,
                        f"retire_route: active_stop_check_unavailable: local fence store error ({self._fence_error}); run reconcile()",
                        persisted=False,
                    )
                if self._journal_probe_error:
                    return Outcome(
                        False,
                        f"retire_route: active_stop_check_unavailable: stop side journal error ({self._journal_probe_error}); run reconcile()",
                        persisted=False,
                    )
                if state.fence or state.uncommitted_stops:
                    return Outcome(
                        False,
                        f"retire_route: active_stop_present: cannot retire route {record.route_id} while active or "
                        "uncommitted one-key stops remain in force (clear stops first)",
                        persisted=False,
                    )
                if state.pending_clear:
                    return Outcome(
                        False,
                        f"retire_route: pending_clear_present: cannot retire route {record.route_id} while "
                        "pending clear entries remain (complete_clear first)",
                        persisted=False,
                    )
                _ret_pins, ret_epoch = self._pin_state
                verified_spent_snap = {
                    d for d in state.spent
                    if state.spent_verified_epoch.get(d) == ret_epoch
                }
                verified_spent_proofs_snap = {
                    d: state.spent_proofs[d]
                    for d in verified_spent_snap
                    if d in state.spent_proofs and isinstance(state.spent_proofs[d], Record)
                }
                route_stop_seq_before = self._route_stop_seq.get(record.route_id, 0)
                retire_refresh_snap: Optional[dict[str, Any]] = None
                if state.spent or state.completed_pending_clears:
                    retire_refresh_snap = self._snapshot_route_for_persist_under_stop_lock(
                        record.route_id, state
                    )
            finally:
                self._stop_lock.release()
            # r1ah (M3): when the route has cleared stops / completed pending clears, save the
            # route fresh OUTSIDE `_stop_lock` before `save_retired_proof`'s stop check so no
            # stale pre-clear disk envelope can block a legitimate retirement.
            if retire_refresh_snap is not None:
                refreshed, _ = self._persist_fence_snapshot_with_prune(
                    retire_refresh_snap,
                    prune_candidates=retire_refresh_snap["cleared_pending_versions"],
                )
                if not refreshed or self._fence_error or self._journal_probe_error:
                    err_detail = self._fence_error or self._journal_probe_error or "stop lock busy"
                    return Outcome(
                        False,
                        f"retire_route: active_stop_check_unavailable: could not refresh route fence state "
                        f"before retirement ({err_detail})",
                        persisted=False,
                    )
            # Step 3: run `load_retired_proofs` and `save_retired_proof` OUTSIDE `_stop_lock`
            # (under `_op_lock` and `_policy_op_guard()`) so concurrent stops can enter memory at
            # once while `pins.setter` cannot change pins mid-save.
            with self._policy_op_guard() as (cur_pins, cur_epoch):
                ret_auth_cb: Callable[[], bool] = (
                    (lambda _p=cur_pins, _e=cur_epoch: self._has_live_policy_authority(_p, _e))
                    if cur_epoch == ret_epoch and cur_pins == _ret_pins
                    else (lambda: False)
                )
                ret_commit_guard: Callable[[], Any] = (
                    (lambda _p=cur_pins, _e=cur_epoch: self._policy_commit_guard(_p, _e))
                    if cur_epoch == ret_epoch and cur_pins == _ret_pins
                    else _always_revoked_commit_guard
                )
                eff_ret_verified_spent = verified_spent_snap if ret_auth_cb() else set()
                eff_ret_verified_proofs = verified_spent_proofs_snap if ret_auth_cb() else {}
                load_ret_fn = getattr(self._fence_store, "load_retired_proofs", None)
                if callable(load_ret_fn):
                    try:
                        prev_proof = load_ret_fn().get(record.route_id)
                    except Exception as exc:  # noqa: BLE001
                        safe_detail = _format_safe_io_error(exc, f_name)
                        self._latch_fence_error(safe_detail)
                        return Outcome(
                            False,
                            f"retire_route: could not read existing retirement proofs in fence store ({safe_detail})",
                        )
                    # If a higher retirement proof is already stored in primary, refuse before save so
                    # a monotonic no-op in save_retired_proof can never let a lower version land on
                    # VersionStore without its own proof.
                    if prev_proof is not None and prev_proof.version > record.version:
                        return Outcome(
                            False,
                            f"retire_route: conflicting_retired_proof: a higher retirement proof for route "
                            f"{record.route_id} is already stored at version {prev_proof.version}",
                            persisted=False,
                        )
                    # If a prior failed attempt left the same record's proof on disk, do not pass it
                    # back as `previous` to rollback_retired_proof() (which would re-write it).
                    if prev_proof is not None and record_hash(prev_proof) == record_hash(record):
                        prev_proof = None
                try:
                    save_ret_fn(
                        record,
                        verified_spent=eff_ret_verified_spent,
                        verified_spent_proofs=eff_ret_verified_proofs,
                        min_backup_version=prior_disk_ret_floor,
                        authority_check=ret_auth_cb,
                        commit_guard=ret_commit_guard,
                    )
                    proof_saved = True
                except Exception as exc:  # noqa: BLE001
                    err_txt = str(exc)
                    safe_detail = _format_safe_io_error(exc, f_name)
                    if "conflicting_retired_proof" in err_txt:
                        return Outcome(False, safe_detail, persisted=False)
                    if "active_stop_present" in err_txt or "pending_clear_present" in err_txt:
                        reload_after_stop_refusal = True
                        stop_refusal_detail = safe_detail
                    else:
                        self._latch_fence_error(safe_detail)
                        return Outcome(
                            False, f"retire_route: could not durably record retirement proof in fence store ({safe_detail})"
                        )
            if reload_after_stop_refusal:
                if self._fence_store is not None:
                    self._load_fence_store(bind=False)
                self._flush_unsaved_stops()
                return Outcome(False, stop_refusal_detail)
            # Step 4: retake `_stop_lock` briefly AFTER `save_retired_proof` (before `retire_fn`)
            # and roll back the just-written proof + refuse if a same-route stop or pending_clear
            # arrived while the proof write/fsync ran. Never proceed to `retire_fn` with a stop present.
            stop_arrived_tag: Optional[str] = None
            if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                stop_arrived_tag = "stop_lock_busy"
            else:
                try:
                    self._drain_pending_stops_under_stop_lock()
                    if (
                        self._route_stop_seq.get(record.route_id, 0) != route_stop_seq_before
                        or state.fence
                        or state.uncommitted_stops
                    ):
                        stop_arrived_tag = "active_stop_present"
                    elif state.pending_clear:
                        stop_arrived_tag = "pending_clear_present"
                finally:
                    self._stop_lock.release()
            if stop_arrived_tag is not None:
                rollback_fn = getattr(self._fence_store, "rollback_retired_proof", None)
                rb_note = ""
                if callable(rollback_fn):
                    try:
                        rollback_fn(
                            record.route_id,
                            record_hash(record),
                            prev_proof,
                            min_restore_version=prior_disk_ret_floor,
                        )
                        rb_note = "; retirement proof rolled back"
                    except Exception as rb_exc:  # noqa: BLE001
                        safe_rb = _format_safe_io_error(rb_exc, f_name)
                        self._latch_fence_error(
                            f"retirement proof rollback failed after concurrent stop ({safe_rb})"
                        )
                        rb_note = f"; retirement proof rollback failed ({safe_rb})"
                self._flush_unsaved_stops()
                if stop_arrived_tag == "pending_clear_present":
                    return Outcome(
                        False,
                        f"retire_route: pending_clear_present: cannot retire route {record.route_id} while "
                        f"pending clear entries remain (complete_clear first){rb_note}",
                        persisted=False,
                    )
                if stop_arrived_tag == "stop_lock_busy":
                    return Outcome(
                        False,
                        f"retire_route: active_stop_check_unavailable: stop lock busy after proof save{rb_note}",
                        persisted=False,
                    )
                return Outcome(
                    False,
                    f"retire_route: active_stop_present: cannot retire route {record.route_id} while active or "
                    f"uncommitted one-key stops remain in force (clear stops first){rb_note}",
                    persisted=False,
                )
        else:
            # No FenceStore configured: still re-check in-memory stops under _stop_lock before
            # writing to VersionStore so a concurrent one-key stop blocks retirement cleanly.
            if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                return Outcome(
                    False,
                    "retire_route: active_stop_check_unavailable: stop lock busy",
                    persisted=False,
                )
            try:
                self._drain_pending_stops_under_stop_lock()
                if state.fence or state.uncommitted_stops:
                    return Outcome(
                        False,
                        f"retire_route: active_stop_present: cannot retire route {record.route_id} while active or "
                        "uncommitted one-key stops remain in force (clear stops first)",
                        persisted=False,
                    )
                if state.pending_clear:
                    return Outcome(
                        False,
                        f"retire_route: pending_clear_present: cannot retire route {record.route_id} while "
                        "pending clear entries remain (complete_clear first)",
                        persisted=False,
                    )
            finally:
                self._stop_lock.release()
        try:
            retire_fn(record.route_id, record.version)
        except Exception as exc:  # noqa: BLE001
            safe_exc = _format_safe_io_error(exc, v_name)
            if proof_saved:
                # Before rolling back the retired proof, re-read the on-disk retired floor from
                # VersionStore. Start unknown (None): missing getter, raised error, or
                # non-whole/negative value is NOT affirmative proof that the floor is absent, so keep
                # the retired proof fail-closed and latch _fence_error. Roll back ONLY when a validated
                # whole integer >= 0 confirms disk_ret_floor < record.version.
                floor_landed: Optional[bool] = None
                disk_ret_floor_val: Optional[int] = None
                rb_read_exc: Optional[Exception] = None
                ret_floor_fn = getattr(self.versions, "retired_floor", None)
                if not callable(ret_floor_fn):
                    rb_read_exc = GateRefused("version store has no retired_floor readback method")
                else:
                    try:
                        disk_ret_floor = ret_floor_fn(record.route_id)
                    except Exception as read_exc:  # noqa: BLE001
                        rb_read_exc = read_exc
                    else:
                        if _whole(disk_ret_floor) and disk_ret_floor >= 0:
                            self._record_retired_floor(record.route_id, disk_ret_floor)
                            disk_ret_floor_val = disk_ret_floor
                            floor_landed = disk_ret_floor >= record.version
                        else:
                            rb_read_exc = GateRefused("version store returned invalid retired_floor readback")
                if floor_landed is True:
                    self._record_confirmed_retirement(record.route_id, record.version)
                    self._flush_unsaved_stops()
                    return Outcome(
                        False,
                        f"retire_route: retirement already recorded on disk (version {record.version}) but durability "
                        f"is uncertain ({safe_exc}); retirement proof kept — run reconcile() to complete the fsync barrier",
                        persisted=False,
                    )
                if floor_landed is None:
                    safe_rb_read = (
                        _format_safe_io_error(rb_read_exc, v_name)
                        if rb_read_exc is not None
                        else "unknown readback error"
                    )
                    self._latch_fence_error(
                        f"retirement floor readback failed after version store error ({safe_rb_read})"
                    )
                    self._flush_unsaved_stops()
                    return Outcome(
                        False,
                        f"retire_route: version store retirement failed ({safe_exc}) and retired floor readback "
                        f"failed ({safe_rb_read}); retirement proof kept fail-closed",
                        persisted=False,
                    )
                rollback_fn = getattr(self._fence_store, "rollback_retired_proof", None)
                if callable(rollback_fn):
                    # r1ag: run rollback_retired_proof OUTSIDE `_stop_lock` (under `_op_lock`).
                    try:
                        rollback_fn(
                            record.route_id,
                            record_hash(record),
                            prev_proof,
                            min_restore_version=disk_ret_floor_val,
                        )
                        self._flush_unsaved_stops()
                        return Outcome(
                            False,
                            f"retire_route: version store retirement failed ({safe_exc}); retirement proof rolled back",
                            persisted=False,
                        )
                    except Exception as rb_exc:  # noqa: BLE001
                        safe_rb = _format_safe_io_error(rb_exc, f_name)
                        self._latch_fence_error(
                            f"retirement proof rollback failed after version store error ({safe_rb})"
                        )
                        self._flush_unsaved_stops()
                        return Outcome(
                            False,
                            f"retire_route: version store retirement failed ({safe_exc}); "
                            f"retirement proof rollback also failed ({safe_rb}); "
                            f"retry retire_route() after store recovery",
                            persisted=False,
                        )
            else:
                ret_floor_fn = getattr(self.versions, "retired_floor", None)
                if callable(ret_floor_fn):
                    try:
                        disk_rf = ret_floor_fn(record.route_id)
                    except Exception:  # noqa: BLE001 - best-effort retention; preserve primary refusal
                        disk_rf = None
                    if _whole(disk_rf) and disk_rf >= 0:
                        if disk_rf >= record.version:
                            self._record_confirmed_retirement(record.route_id, disk_rf)
                        else:
                            self._record_retired_floor(record.route_id, disk_rf)
            self._flush_unsaved_stops()
            return Outcome(False, safe_exc, persisted=False)
        # r1au (U2): VersionStore.retire_head_floor() succeeded; cache the confirmed retirement
        # immediately in memory independently of backup cleanup or `_stop_lock` availability so
        # a subsequent outage never forgets the retirement.
        self._record_confirmed_retirement(record.route_id, record.version)
        digest = record_hash(record)
        if proof_saved:
            clear_prev_fn = getattr(self._fence_store, "clear_retired_proof_prev", None)
            if callable(clear_prev_fn):
                try:
                    clear_prev_fn(record.route_id, digest)
                except Exception as exc:  # noqa: BLE001
                    safe_detail = _format_safe_io_error(exc, f_name)
                    self._latch_fence_error(
                        f"retired_proofs_prev cleanup failed after version store retirement ({safe_detail})"
                    )
                    self._flush_unsaved_stops()
                    return Outcome(
                        False,
                        f"retire_route: retirement recorded on disk (version {record.version}) but backup cleanup "
                        f"failed ({safe_detail}); retry retire_route() after fence store recovery",
                        persisted=False,
                    )
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            self._flush_unsaved_stops()
            return Outcome(
                False,
                f"retire_route: retirement recorded on disk (version {record.version}); "
                "in-memory finish skipped (stop lock busy); retry retire_route()",
                persisted=False,
            )
        try:
            self._drain_pending_stops_under_stop_lock()
            state.top = record
            state.two_key = None
            state.top_signers = (two_signers["A"], two_signers["B"])
            state.history[digest] = record
            self._pending_open_installs.pop(record.route_id, None)
        finally:
            self._stop_lock.release()
        self._flush_unsaved_stops()
        return Outcome(True, f"route {record.route_id} retired at version {record.version}")

    def _two_key_revoke(self, record: Record, state: _RouteState, signers: dict) -> Outcome:
        """CD-P-2126 / CD-P-2302 / r1ag / r1ah / r1al (D1/S1, L2/L3/S13): the stop is in effect at
        once BEFORE any head/public/version/disk read (via lock-free `_pending_stops` with
        `upgrade_in_flight`), whatever its list holds; the clearing of the records its list names
        waits until this enforcer has read the revoke back from the public record.
        S1 rule: a two-key revoke that cannot take the normal path at once (verifier busy, stop
        lock busy, or version write failed) is kept as a plain stop; it clears nothing, ever; an
        exact re-send persists if unsaved and answers `already in force: nothing changes (two-key
        revoke kept as a stop; it clears nothing)`; to clear or retire, issue a fresh higher
        two-key record that names the listed stops AND this revoke's hash.
        If a fresh two-key revoke's `pending_clear` failed to persist after upgrading to top, an
        exact re-send retries persistence rather than blindly returning `persisted=True`.
        If a previously applied two-key revoke has been superseded by a higher-version different
        record (or cleared by name into `state.spent`), answers truthfully without re-applying."""
        digest = record_hash(record)
        pending_key = (record.route_id, digest)
        sup_out = self._superseded_two_key_revoke_outcome(record, digest, state)
        if sup_out is not None:
            return sup_out
        if digest in state.fence or (
            pending_key in self._pending_stops
            and not self._pending_stops[pending_key].upgrade_in_flight
        ):
            outcome = self._submit_one_key(record, state, defer_head_commit=False)
            if outcome.applied:
                return Outcome(
                    outcome.applied,
                    outcome.reason + " (two-key revoke kept as a stop; it clears nothing)",
                    head_committed=outcome.head_committed,
                    already_spent=outcome.already_spent,
                    persisted=outcome.persisted,
                )
            return outcome
        if digest in state.history:
            # r1ah (L3): if this fresh two-key revoke's `pending_clear` previously failed to save
            # (or fence durability is uncertain while pending_clear is live), verify/retry
            # persistence on exact re-send rather than blindly returning persisted=True.
            if self._fence_store is not None:
                has_live_pc = record.version in state.pending_clear
                fence_uncertain = (
                    bool(getattr(self._fence_store, "durability_uncertain", False))
                    if has_live_pc
                    else False
                )
                if pending_key in self._unsaved_two_key_pending_clears or (has_live_pc and fence_uncertain):
                    retry_snap: Optional[dict[str, Any]] = None
                    if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        try:
                            self._drain_pending_stops_under_stop_lock()
                            retry_snap = self._snapshot_route_for_persist_under_stop_lock(
                                record.route_id, state
                            )
                        finally:
                            self._stop_lock.release()
                    persisted_retry = False
                    if retry_snap is not None:
                        persisted_retry, _ = self._persist_fence_snapshot_with_prune(
                            retry_snap, require_persist=True
                        )
                    if persisted_retry:
                        if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                            try:
                                self._unsaved_two_key_pending_clears.discard(pending_key)
                            finally:
                                self._stop_lock.release()
                        else:
                            self._unsaved_two_key_pending_clears.discard(pending_key)
                        self._flush_unsaved_stops()
                        return Outcome(
                            True,
                            "already in force: nothing changes",
                            tuple(record.cleared_one_key_ids) if record.version in state.pending_clear else (),
                            persisted=True,
                        )
                    _LOG.error(
                        "gate_rv STOP NOT SAVED: two-key revoke stop is active in memory, "
                        "but pending_clear still could not be saved to durable fence store "
                        "(route=%s, version=%s, digest=%s) — caller must re-send until persisted=True",
                        record.route_id,
                        record.version,
                        digest,
                    )
                    return Outcome(
                        True,
                        "STOP NOT SAVED: already in force; stop active in memory, "
                        "but pending_clear still not saved to durable fence store (persisted=False) — "
                        "caller must re-send until persisted=True",
                        tuple(record.cleared_one_key_ids) if record.version in state.pending_clear else (),
                        persisted=False,
                    )
            if self._has_drainable_pending_stops() or self._unsaved_stop_routes:
                self._flush_unsaved_stops()
            # CD-P-2126 (fix round 1c): a revocation shown twice is accepted and nothing changes
            return Outcome(True, "already in force: nothing changes")

        # r1ah (M2): publish stop into lock-free `_pending_stops` IMMEDIATELY before ANY
        # head/public/version/disk read so value acts fail closed at once even if adapters stall.
        added_early_pending = False
        if digest not in set(state.spent) and digest not in state.fence:
            self._pending_stops[pending_key] = _Admitted(
                record, digest, True, upgrade_in_flight=True
            )
            added_early_pending = True

        try:
            if self._floor_write_error:
                fresh = False
            else:
                head_snap, init_err = self._ensure_post_init_head_floor(record.route_id)
                pub_init_err = None if init_err else self._ensure_post_init_public_floor(record.route_id)
                head_ver, head_ver_err = (
                    (None, None)
                    if (init_err or pub_init_err)
                    else self._head_route_version_if_fresh(record.route_id, head_snapshot=head_snap)
                )
                if init_err or pub_init_err or head_ver_err:
                    fresh = False
                else:
                    try:
                        local_floor = self._floor(record.route_id, state)
                        fresh = record.version > local_floor and (head_ver is None or record.version >= head_ver)
                        if fresh and self._enforcer_set is not None:
                            pub_ver = self._public_highest_version(record.route_id)
                            if pub_ver > record.version:
                                fresh = False
                        if fresh:
                            self.versions.raise_to(record.route_id, record.version)
                            self._record_local_highest(record.route_id, record.version)
                    except GateRefused:
                        fresh = False
        except BaseException:
            if added_early_pending:
                self._pending_stops[pending_key] = _Admitted(record, digest, True)
            raise

        if not fresh:
            # Downgrade `upgrade_in_flight` to a regular pending stop (zero gap) and hand off to
            # `_submit_one_key` (clears nothing).
            if added_early_pending:
                self._pending_stops[pending_key] = _Admitted(record, digest, True)
            outcome = self._submit_one_key(record, state, defer_head_commit=False)
            if outcome.applied:
                return Outcome(
                    outcome.applied,
                    outcome.reason + " (two-key revoke kept as a stop; it clears nothing)",
                    head_committed=outcome.head_committed,
                    already_spent=outcome.already_spent,
                    persisted=outcome.persisted,
                )
            return outcome
        try:
            journal_entries = self._read_verified_journal_stops(record.route_id)
            stop_lock_acquired = self._stop_lock.acquire(
                timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))
            )
        except BaseException:
            if added_early_pending:
                self._pending_stops[pending_key] = _Admitted(record, digest, True)
            raise
        if not stop_lock_acquired:
            # S1 / close-out P1-05 / N-03: never refuse a valid revoke for a busy lock; keep in
            # lock-free pending stops as a plain drainable stop (`upgrade_in_flight=False`, clears
            # nothing, ever) and append to the side stop journal so it survives a crash.
            self._pending_stops[pending_key] = _Admitted(record, digest, True)
            journal_saved = self._append_unsaved_stop_journal_with_base(record, digest, True)
            _LOG.error(
                "gate_rv STOP NOT SAVED: stop lock busy during two-key revoke; stop applied in memory as pending "
                "(route=%s, digest=%s, journal_saved=%s) — caller must re-send until persisted=True",
                record.route_id,
                digest,
                journal_saved,
            )
            return Outcome(
                True,
                f"STOP NOT SAVED: stop lock busy for route {record.route_id}; stop active in memory "
                f"(pending{'; saved to side stop journal only' if journal_saved else ''}; "
                f"two-key revoke kept as a stop; it clears nothing) — caller must re-send until persisted=True",
                persisted=False,
            )
        pending: tuple = ()
        persist_snap: Optional[dict[str, Any]] = None
        upgraded_to_top = False
        try:
            self._drain_pending_stops_under_stop_lock(exclude_key=pending_key)
            self._merge_journal_stops_under_stop_lock(journal_entries)
            # Upgrade BEFORE popping `_pending_stops`:
            # `state.top.kind == "revoke"` makes `_effective_scope` return None immediately with zero gap.
            top_signers_pair = (signers["A"], signers["B"])
            if record.cleared_one_key_ids and self._fence_store is not None:
                self._unsaved_two_key_pending_clears.add(pending_key)
            state.top = record
            state.top_signers = top_signers_pair
            state.history[digest] = record
            self._pending_open_installs.pop(record.route_id, None)
            upgraded_to_top = True
            if added_early_pending:
                self._pending_stops.pop(pending_key, None)
            if record.cleared_one_key_ids:
                pending = tuple(record.cleared_one_key_ids)
                state.pending_clear[record.version] = (record, pending)
                persist_snap = self._snapshot_route_for_persist_under_stop_lock(record.route_id, state)
        except BaseException:
            if not upgraded_to_top:
                if added_early_pending:
                    self._pending_stops[pending_key] = _Admitted(record, digest, True)
            else:
                if added_early_pending and pending_key in self._pending_stops:
                    self._pending_stops.pop(pending_key, None)
                if record.cleared_one_key_ids:
                    self._unsaved_two_key_pending_clears.add(pending_key)
            raise
        finally:
            self._stop_lock.release()
        persisted = True
        if persist_snap is not None:
            persisted, _ = self._persist_fence_snapshot_with_prune(
                persist_snap, require_persist=True
            )
            if not persisted:
                if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    try:
                        self._unsaved_two_key_pending_clears.add(pending_key)
                    finally:
                        self._stop_lock.release()
                else:
                    self._unsaved_two_key_pending_clears.add(pending_key)
                _LOG.error(
                    "gate_rv STOP NOT SAVED: two-key revoke stop is active in memory and version raised, "
                    "but pending_clear could not be saved to durable fence store "
                    "(route=%s, version=%s, digest=%s) — caller must re-send until persisted=True",
                    record.route_id,
                    record.version,
                    digest,
                )
            else:
                if self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                    try:
                        self._unsaved_two_key_pending_clears.discard(pending_key)
                    finally:
                        self._stop_lock.release()
                else:
                    self._unsaved_two_key_pending_clears.discard(pending_key)
        self._flush_unsaved_stops()
        if not persisted:
            reason = (
                "STOP NOT SAVED: revoked at once; stop active in memory (version raised), "
                "but pending_clear not saved to durable fence store (persisted=False) — "
                "caller must re-send until persisted=True"
            )
        else:
            reason = "revoked at once"
        return Outcome(True, reason, pending, persisted=persisted)

    def one_key_ids(self, route_id: str) -> set:
        pending_ids = {adm.record.record_id for adm in self._pending_for_route(route_id)}
        state = self._routes.get(route_id)
        fence_ids = {admitted.record.record_id for admitted in list(state.fence.values())} if state else set()
        return pending_ids | fence_ids

    def one_key_hashes(self, route_id: str) -> set:
        pending_hashes = {adm.digest for adm in self._pending_for_route(route_id)}
        state = self._routes.get(route_id)
        fence_hashes = set(list(state.fence)) if state else set()
        return pending_hashes | fence_hashes

    def complete_clear(self, route_id: str, version: int) -> bool:
        """Clears the one-key records a two-key revoke listed, only once that revoke is read back.
        K-H2 / R1H-L2 / R1I-L1: derives cleared hashes strictly from the signed record's cleared_one_key_ids
        and re-verifies ACTIVE confirmed two-key signatures (pins.slot_of) before clearing. A pre-rotation
        pending_clear never auto-clears under retired keys; safe exit path is a fresh active two-key record
        naming the stop's canonical hash in cleared_one_key_ids (with own-node readback).
        On `_op_lock` timeout, returns `False`, surfaces the diagnostic reason via
        `last_complete_clear_reason`, and logs a WARNING without latching error fields."""
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            self._last_complete_clear_reason = "complete_clear: verifier operation in progress"
            _LOG.warning(
                "gate_rv complete_clear refused on lock timeout (route=%s, version=%s): verifier operation in progress",
                route_id,
                version,
            )
            return False
        try:
            return self._complete_clear_locked(route_id, version)
        finally:
            self._op_lock.release()

    def _complete_clear_locked(self, route_id: str, version: int) -> bool:
        with self._policy_op_guard() as (clear_pins, clear_epoch):
            return self._complete_clear_locked_impl(route_id, version, clear_pins, clear_epoch)

    def _complete_clear_locked_impl(
        self, route_id: str, version: int, clear_pins: Pins, clear_epoch: int
    ) -> bool:
        if self._fence_error or self._journal_probe_error:
            self._last_complete_clear_reason = "complete_clear: local fence store or side journal error latched"
            return False
        state = self._routes.get(route_id)
        if state is None or version not in state.pending_clear:
            self._last_complete_clear_reason = "complete_clear: pending clear entry not found"
            return False
        record, names = state.pending_clear[version]
        if tuple(names) != record.cleared_one_key_ids:
            self._last_complete_clear_reason = "complete_clear: pending clear names mismatch"
            return False
        two_signers = self._signers(record, clear_pins.slot_of)
        if not clear_pins.distinct() or set(two_signers) != {"A", "B"}:
            self._last_complete_clear_reason = "complete_clear: active two-key signatures required"
            return False
        if not self._readback_ok(record):
            self._last_complete_clear_reason = "complete_clear: own-node public-record readback not verified"
            return False
        # r1ag: NEVER hold `_stop_lock` across disk I/O (`load_stop_journal`, `save_route`, `fsync`).
        # Step 1: read verified journal stops outside `_stop_lock`.
        journal_entries = self._read_verified_journal_stops(route_id)
        # Step 2: take `_stop_lock` briefly ONLY for pure in-memory clear & snapshot.
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            self._last_complete_clear_reason = "complete_clear: stop lock busy"
            _LOG.warning(
                "gate_rv complete_clear refused on stop lock timeout (route=%s, version=%s)",
                route_id,
                version,
            )
            return False
        try:
            self._drain_pending_stops_under_stop_lock()
            self._merge_journal_stops_under_stop_lock(journal_entries)
            if self._fence_error or self._journal_probe_error:
                self._last_complete_clear_reason = "complete_clear: local fence store or side journal error latched"
                return False
            if version not in state.pending_clear:
                self._last_complete_clear_reason = "complete_clear: pending clear entry not found"
                return False
            if record_hash(record) in state.fence:
                self._last_complete_clear_reason = (
                    "complete_clear: revoke record is an active fallback stop in fence and clears nothing"
                )
                return False
            stop_seq_at_clear = self._route_stop_seq.get(route_id, 0)
            blocked_fallback = [
                d
                for d in record.cleared_one_key_ids
                if d in state.fence
                and self._is_two_key_revoke_form(state.fence[d].record)
                and record.version <= state.fence[d].record.version
            ]
            for digest in self._named(state, record.cleared_one_key_ids, clearing_version=record.version):
                state.spent.add(digest)
                state.spent_proofs[digest] = record
                state.spent_verified_epoch[digest] = clear_epoch
                state.uncommitted_stops.discard(digest)
                state.persisted_stops.discard(digest)
                del state.fence[digest]
            # r1ah (M3): bump per-route clear generation BEFORE taking `persist_snap` so any
            # earlier pre-clear snapshot waiting outside `_stop_lock` sees a generation mismatch
            # and is dropped without resurrecting cleared entries on disk.
            self._route_clear_gen[route_id] = self._route_clear_gen.get(route_id, 0) + 1
            persist_snap = self._snapshot_route_for_persist_under_stop_lock(route_id, state)
        finally:
            self._stop_lock.release()
        # Step 3: run disk persistence (`save_route` + `compact_stop_journal`) OUTSIDE `_stop_lock`.
        persisted, actually_pruned = self._persist_fence_snapshot_with_prune(
            persist_snap, prune_candidates={version}
        )
        # Step 4: retake `_stop_lock` briefly to commit `pending_clear` removal (refusing if a
        # named stop arrived mid-save; unnamed new stops stay intact in memory and are flushed).
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            self._last_complete_clear_reason = "complete_clear: stop lock busy after persistence"
            self._flush_unsaved_stops()
            return False
        try:
            self._drain_pending_stops_under_stop_lock()
            late_named = any(h in state.fence for h in record.cleared_one_key_ids)
            if persisted and version in actually_pruned and not late_named:
                state.pending_clear.pop(version, None)
                state.completed_pending_clears.add(version)
                self._unsaved_two_key_pending_clears.discard((route_id, record_hash(record)))
                self._route_clear_gen[route_id] = self._route_clear_gen.get(route_id, 0) + 1
                if self._route_stop_seq.get(route_id, 0) != stop_seq_at_clear:
                    self._unsaved_stop_routes.add(route_id)
                self._last_complete_clear_reason = None
                cleared_ok = True
            else:
                if blocked_fallback and late_named:
                    self._last_complete_clear_reason = (
                        "complete_clear: fallback two-key stop requires a strictly higher clearing version"
                    )
                elif late_named:
                    self._last_complete_clear_reason = "complete_clear: named stop arrived during persistence"
                else:
                    self._last_complete_clear_reason = (
                        "complete_clear: durable persistence or pending_clear prune failed"
                    )
                cleared_ok = False
        finally:
            self._stop_lock.release()
        # Step 5: flush any stops that arrived while complete_clear held store locks.
        self._flush_unsaved_stops()
        return cleared_ok

    def recover_version_store(self, record: Record) -> Outcome:
        """Fix round 1j/1k/1l/1o/1p (R1I-L2, R1J-L2, R1K-L1, L7, L19, M3, M4, r1p-L1, CD-P-2300): documented
        two-key-authorised recovery when a file-backed VersionStore was lost and re-initialized via
        VersionStore.init(path) while the local FenceStore is intact.

        Multi-phase workflow (r1p-L1):
        - Phase 1 (pre-rebind verification): verifies intact FenceStore schema & signatures across all routes,
          verifies spent-proof own-node readback ONLY for `record.route_id` (M3: sibling routes with missing
          receipts stay frozen with stops preserved rather than blocking healthy routes' recovery), reads a
          verified pre-mutation committed-head snapshot (advancing watermarks for all routes), checks
          `pub_ver == record.version` and `record.version > max(head_ver, highest, recovery_floor)`.
        - Phase 2 (flush BEFORE rebind — M4): records `recovery_floors` for routes behind head/public and runs
          `_flush_pending_floors(mark_snapshotted=False)` (must return None) BEFORE `append_reconcile_log`,
          `rebind_version_marker`, and `bind_fence_marker`. Snapshot flags (`_public_snapshotted_routes`,
          `_head_snapshotted_routes`, `_public_init_snapshot_ok`, `_head_init_snapshot_ok`) are set ONLY after
          both flush and rebind succeed, so a transient flush error never traps recovery in an already-bound state.
        - Phase 3 (reload & submit): reloads the fence monotonically (populating `_spent_readback_errors` for
          any erring sibling routes while preserving all stops), submits `record` (verified post-rebind read),
          and marks routes needing `reconcile()`.
        """
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "recover_version_store: verifier operation in progress", persisted=False)
        try:
            return self._recover_version_store_locked(record)
        finally:
            self._op_lock.release()

    def _recover_version_store_locked(self, record: Record) -> Outcome:
        with self._policy_op_guard() as (recover_pins, _recover_epoch):
            return self._recover_version_store_locked_impl(record, recover_pins)

    def _recover_version_store_locked_impl(self, record: Record, recover_pins: Pins) -> Outcome:
        if self._enforcer_set is None or self._enforcer_id is None:
            return Outcome(False, "recover_version_store requires enforcer_set and enforcer_id")
        if self._fence_store is None or self._fence_store.path is None:
            return Outcome(False, "recover_version_store requires a file-backed FenceStore")
        if getattr(self.versions, "path", None) is None:
            return Outcome(False, "recover_version_store requires a file-backed VersionStore")
        problems = record_problems(record)
        if problems:
            return Outcome(False, "recover_version_store: not a gate record: " + "; ".join(problems))
        if record.kind in ("narrow", "retire"):
            return Outcome(False, "recover_version_store requires an open, widen, renew, or two-key revoke record")
        if record.kind != "revoke":
            if (record.route_id in FORBIDDEN_ROUTES or record.scope.key_classes & FORBIDDEN_KEY_CLASSES
                    or record.scope.routes & FORBIDDEN_ROUTES):
                return Outcome(False, "no hosted mainnet work key, hosted spend key or route K opens in any state")
            if record.route_id not in record.scope.routes:
                return Outcome(False, "recover_version_store: record scope does not name its own route")
        if not recover_pins.distinct():
            return Outcome(False, "recover_version_store: build pins fewer than two distinct gate keys")
        two_signers = self._signers(record, recover_pins.slot_of)
        if set(two_signers) != {"A", "B"}:
            return Outcome(False, "recover_version_store requires active confirmed two-key signatures (slot A and B)")
        if not self._readback_ok(record):
            return Outcome(False, "recover_version_store requires own-node public-record readback")
        try:
            # M3 / Decision 2: verify schema + signatures for EVERY route in FenceStore and side journal, then
            # verify spent-proof readback specifically for record.route_id; sibling routes with readback errors
            # stay frozen (stops intact).
            loaded, _durable_log, journal_entries, retired_proofs = self._verify_fence_contents(
                check_spent_readback=False,
                pins=recover_pins,
            )
            self._fence_store.check_enforcer_id(self._enforcer_id)
            fence_marker = self._fence_store.marker
            if fence_marker is None:
                return Outcome(False, "recover_version_store: intact local fence store has no valid creation marker")
            bound_vm = self._fence_store.version_marker
            self.versions._sync_from_disk()
            version_marker = self.versions.marker
            if version_marker is None:
                return Outcome(False, "recover_version_store: replacement version store has no valid creation marker")
            # Fix round 1k (R1J-L2): refuse unless FenceStore.version_marker currently mismatches
            # VersionStore.marker (never act as a second open path on healthy or already-bound stores).
            if bound_vm is None:
                return Outcome(False, "recover_version_store refused: local fence store has no bound version_marker "
                                      "(no version-store mismatch to recover)")
            if bound_vm == version_marker:
                return Outcome(False, "recover_version_store refused: version store and local fence store are "
                                      "already bound and healthy (no version_marker mismatch)")
            # Crucial boundary: refuses if VersionStore already bound this enforcer_id to a DIFFERENT FenceStore!
            self.versions.check_fence_marker(self._enforcer_id, fence_marker)
        except Exception as exc:  # noqa: BLE001
            f_name = self._store_basename(self._fence_store, "<fence_store>")
            return Outcome(False, f"recover_version_store: {self._format_recover_error(exc, f_name)}")
        sibling_spent_errors: set[str] = set()
        for r_id, (_rf, r_spent, _rp, r_proofs, _ru) in loaded.items():
            for digest in r_spent:
                proof_rec = r_proofs.get(digest)
                if proof_rec is None or not self._readback_ok(proof_rec):
                    if r_id == record.route_id:
                        return Outcome(
                            False,
                            "recover_version_store: persisted spent clearing record failed own-node "
                            "public-record readback (CD-P-2296)",
                        )
                    sibling_spent_errors.add(r_id)
                    break
        raw_head, head_err = self._read_verified_head_snapshot(record.route_id)
        if head_err or raw_head is None:
            return Outcome(False, f"recover_version_store: {head_err}")
        if (not isinstance(raw_head, Mapping) or raw_head.get("enforcer_fences_fresh") is not True
                or not isinstance(raw_head.get("route_versions"), Mapping)
                or not isinstance(raw_head.get("fence_hashes"), Mapping)):
            return Outcome(False, "recover_version_store: committed head missing required enforcer-set bindings")
        rv = raw_head["route_versions"]
        fh = raw_head["fence_hashes"]
        journal_routes = {jrec.route_id for jrec, _, _ in journal_entries}
        intact_routes = set(loaded) | journal_routes | set(retired_proofs)
        # r1s F3 / r1t T2-T3: use the single authenticated retired_proofs snapshot returned by
        # _verify_fence_contents(). Every authenticated proof key joins intact_routes; omission from head
        # is permitted ONLY through verified_retired_proofs, while anti-downgrade floors from authenticated
        # proofs remain separate from permission to omit.
        verified_retired_proofs: dict[str, Record] = {}
        for r, ret_rec in retired_proofs.items():
            if r == record.route_id:
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "target_route")
                continue
            if r in journal_routes:
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "journal_stop")
                continue
            if r in sibling_spent_errors:
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "spent_readback_error")
                continue
            if r in loaded:
                r_fence, _r_spent, r_pending, r_proofs, r_uncomm = loaded[r]
                if r_fence or r_uncomm:
                    _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "active_stop")
                    continue
                if r_pending:
                    _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "pending_clear")
                    continue
                if any(proof.version >= ret_rec.version for proof in r_proofs.values()):
                    _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "spent_version_conflict")
                    continue
            if not self._readback_ok(ret_rec):
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "readback_failed")
                continue
            try:
                r_pub_ver = self._public_highest_version(r)
            except Exception:  # noqa: BLE001
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "public_version_error")
                continue
            if r_pub_ver != ret_rec.version:
                _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "public_version_mismatch")
                continue
            if r in fh:
                raw_fh = fh[r]
                if raw_fh is None or isinstance(raw_fh, (str, bytes, bytearray, memoryview, Mapping)):
                    _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "malformed_head_fences")
                    continue
                try:
                    fh_list = list(raw_fh)
                except TypeError:
                    _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "malformed_head_fences")
                    continue
                if fh_list:
                    r_spent_set = loaded[r][1] if r in loaded else set()
                    r_proofs_map = loaded[r][3] if r in loaded else {}
                    all_cleared = True
                    for hd in fh_list:
                        if not isinstance(hd, str) or not _RECORD_HASH.fullmatch(hd) or hd not in r_spent_set:
                            all_cleared = False
                            break
                        prec = r_proofs_map.get(hd)
                        if (prec is None or prec.version >= ret_rec.version
                                or not recover_pins.distinct()
                                or set(self._signers(prec, recover_pins.admitted_two_key_slot_of)) != {"A", "B"}
                                or not self._readback_ok(prec)):
                            all_cleared = False
                            break
                    if not all_cleared:
                        _LOG.warning("gate_rv rejected retired_proof (route=%s, reason=%s)", r, "head_stop_uncleared")
                        continue
            verified_retired_proofs[r] = ret_rec
        try:
            active_watermarks = self._all_observed_head_floors()
            retired_floors = self._all_retired_floors()
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            return Outcome(False, f"recover_version_store: {self._format_recover_error(exc, v_name)}")
        effective_retired_floors = dict(retired_floors)
        for r_route, ret_rec in retired_proofs.items():
            if ret_rec.version > effective_retired_floors.get(r_route, 0):
                effective_retired_floors[r_route] = ret_rec.version
        protected_routes = (
            intact_routes
            | {record.route_id}
            | {r for r, w in active_watermarks.items() if w > 0}
            | {r for r, rf in effective_retired_floors.items() if rf > 0}
        )
        for r in intact_routes:
            if r not in rv:
                if r in verified_retired_proofs and (
                    r not in fh or (isinstance(fh[r], list) and len(fh[r]) == 0)
                ):
                    continue
                return Outcome(False, f"recover_version_store: committed head route_versions missing intact route {r}")
        # r1q L-1: skip and log unrelated malformed route_versions entries (never accept them into floors or
        # snapshots) while still failing closed on malformed entries for target/intact/watermarked/retired routes.
        valid_rv: dict[str, int] = {}
        for r, hv in rv.items():
            if not isinstance(r, str) or not r or not _whole(hv) or hv < 0:
                if isinstance(r, str) and r in protected_routes:
                    return Outcome(
                        False,
                        f"recover_version_store: malformed route_versions entry for protected route {r}",
                    )
                _LOG.warning(
                    "gate_rv recover_version_store skipped malformed head route_versions entry (route=%r, version=%r)",
                    r,
                    hv,
                )
                continue
            valid_rv[r] = hv
        for r_route, ret_v in sorted(effective_retired_floors.items()):
            if ret_v > 0 and r_route in valid_rv and valid_rv[r_route] < ret_v:
                return Outcome(
                    False,
                    f"recover_version_store: committed head re-introduced retired route {r_route} below retired floor",
                )
        head_ver = valid_rv.get(record.route_id, 0)
        # Fix round 1l/1m (R1K-L1, INV-M6): do NOT call _ensure_post_init_public_floor(record.route_id), which
        # would snapshot the newly published recovery `record` itself as a floor and block recovery after a
        # public init outage. Under INV-M6, absence in head route_versions or in an init bulk snapshot is NEVER
        # evidence of version 0, so ALWAYS require record.route_id in valid_rv with head_ver >= 1.
        if record.route_id not in valid_rv or head_ver < 1:
            return Outcome(False, "recover_version_store requires a proven pre-recovery head version >= 1 "
                                  "(absence in head route_versions is never evidence of version 0; CD-P-2300)")
        try:
            pub_ver = self._public_highest_version(record.route_id)
            pub_bulk_raw = self._read_public_versions_bulk()
            if pub_bulk_raw is not None:
                pub_bulk = pub_bulk_raw
            else:
                pub_bulk = {}
                for r in (set(valid_rv) | intact_routes):
                    if r == record.route_id:
                        continue
                    try:
                        pub_bulk[r] = self._public_highest_version(r)
                    except Exception:  # noqa: BLE001
                        if r in sibling_spent_errors:
                            pub_bulk[r] = max(valid_rv.get(r, 0), self._observed_public_floor(r))
                        else:
                            raise
        except Exception as exc:  # noqa: BLE001
            return Outcome(False, f"recover_version_store: {self._format_recover_error(exc, '<public_records>')}")
        if pub_ver > record.version:
            return Outcome(False, "recover_version_store: a later gate record version is already published on "
                                  "our own node's public record (CD-P-2300)")
        if pub_ver < record.version:
            return Outcome(False, "recover_version_store: own-node public record highest version disagrees with "
                                  "read-back record")
        try:
            min_ver = max(
                head_ver,
                self._read_local_highest(record.route_id),
                self._recovery_floor(record.route_id),
                self._retired_floor(record.route_id),
                effective_retired_floors.get(record.route_id, 0),
            )
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            return Outcome(False, f"recover_version_store: {self._format_recover_error(exc, v_name)}")
        if record.version <= min_ver:
            return Outcome(False, "recover_version_store requires a fresh two-key record strictly above the "
                                  "committed head version and recovery floor (CD-P-2300)")
        pending_pub_init_floors: dict[str, int] = {}
        try:
            # r1s F3: re-seed authenticated retired floors on the replacement VersionStore BEFORE flush/rebind
            # so anti-downgrade and reconcile(None) retired_dropped exclusions survive VersionStore loss.
            retire_fn = getattr(self.versions, "retire_head_floor", None)
            if callable(retire_fn):
                for r, ret_rec in sorted(verified_retired_proofs.items()):
                    if r in valid_rv and valid_rv[r] > ret_rec.version:
                        continue
                    if self._read_local_retired_floor(r) < ret_rec.version and self._read_local_highest(r) < ret_rec.version:
                        try:
                            retire_fn(r, ret_rec.version)
                        except Exception:
                            try:
                                disk_rf = self._read_local_retired_floor(r)
                                if disk_rf >= ret_rec.version:
                                    self._record_confirmed_retirement(r, disk_rf)
                            except Exception:  # noqa: BLE001 - preserve primary retire_fn failure
                                pass
                            raise
                        # r1au (U2): retain confirmed retirement immediately upon write success,
                        # independently of subsequent floor writes, flush, or rebind.
                        self._record_confirmed_retirement(r, ret_rec.version)
            # Fix round 1k/1l (R1J-L2 / R1K-L1): record recovery floors ONLY for routes whose highest < target,
            # leaving healthy siblings unfloored. For record.route_id itself, pub_ver already reflects the newly
            # published recovery `record`, so its pre-recovery floor is max(head_ver, existing recovery_floor).
            for r in set(valid_rv) | set(pub_bulk):
                if r == record.route_id:
                    target_ver = max(valid_rv.get(r, 0), self._recovery_floor(r))
                else:
                    target_ver = max(valid_rv.get(r, 0), pub_bulk.get(r, 0))
                if target_ver > 0 and self._read_local_highest(r) < target_ver:
                    self.versions.record_recovery_floor(r, target_ver)
                    if r != record.route_id:
                        pending_pub_init_floors[r] = max(self._public_init_floors.get(r, 0), target_ver)
        except Exception as exc:  # noqa: BLE001
            self._record_floor_write_error("recover_version_store_recovery_floor", exc)
            v_name = self._store_basename(self.versions, "<version_store>")
            safe_detail = _format_safe_io_error(exc, v_name)
            return Outcome(False, f"recover_version_store: durable recovery floor write failed ({safe_detail})")
        # M4: flush ALL pending floors (must return None) BEFORE append_reconcile_log / rebind_version_marker /
        # bind_fence_marker, and do NOT mutate snapshot flags until BOTH flush AND rebind succeed!
        flush_err = self._flush_pending_floors(mark_snapshotted=False)
        if flush_err:
            return Outcome(False, f"recover_version_store: {flush_err}")
        # r1w-1 (P8 priority) / r1al (M2): mark all routes restored BEFORE attempting
        # rebind_version_marker() so even a post-replace parent-directory fsync failure (where the
        # new marker is already visible on disk while rebind_version_marker raises) keeps every
        # route — including siblings — requiring reconcile(). `mark_restored()` never acquires
        # `_op_lock` (only `_stop_lock`), preserving strict `_op_lock -> _stop_lock` lock order.
        self.mark_restored()
        try:
            intact_hashes = sorted(
                {
                    digest for _r, (fence, _spent, _pending, _proofs, _uncomm) in loaded.items() for digest in fence
                }
                | {jdigest for _jrec, jdigest, _jbk in journal_entries}
            )
            log_entry = {
                "route_id": record.route_id,
                "applied_hashes": intact_hashes,
                "head_hashes": [],
                "local_hashes": intact_hashes,
                "at": self._now(),
            }
            self._fence_store.append_reconcile_log(log_entry)
            self._fence_store.rebind_version_marker(version_marker, enforcer_id=self._enforcer_id)
        except Exception as exc:  # noqa: BLE001
            f_name = self._store_basename(self._fence_store, "<fence_store>")
            safe_detail = _format_safe_io_error(exc, f_name)
            self._latch_fence_error(safe_detail)
            return Outcome(False, f"recover_version_store: durable rebind failed ({safe_detail})")
        # M4 / r1v-P8: all recovery floors were already durably flushed above and the fence-side rebind
        # is now committed on disk; record snapshot bookkeeping before bind_fence_marker so operator
        # recovery (`reconcile() -> submit(same_record) -> reconcile()`) can submit the same record.
        for r, ret_rec in verified_retired_proofs.items():
            if r not in valid_rv or valid_rv[r] <= ret_rec.version:
                self._record_confirmed_retirement(r, ret_rec.version)
        for r, tv in pending_pub_init_floors.items():
            self._public_init_floors[r] = max(self._public_init_floors.get(r, 0), tv)
        self._public_snapshotted_routes.add(record.route_id)
        self._head_snapshotted_routes.add(record.route_id)
        for r, hv in valid_rv.items():
            if hv > 0:
                self._head_snapshotted_routes.add(r)
        if self._head_init_read_ok:
            for r, v in self._head_init_floors.items():
                if v > 0:
                    self._head_snapshotted_routes.add(r)
            self._head_init_snapshot_ok = True
        if pub_bulk_raw is not None:
            for r, pv in pub_bulk_raw.items():
                if pv > 0:
                    self._public_snapshotted_routes.add(r)
            self._public_init_snapshot_ok = True
        elif self._public_init_bulk_read_ok:
            for r, v in self._public_init_floors.items():
                if v > 0:
                    self._public_snapshotted_routes.add(r)
            self._public_init_snapshot_ok = True
        try:
            self.versions.bind_fence_marker(self._enforcer_id, fence_marker)
        except Exception as exc:  # noqa: BLE001
            v_name = self._store_basename(self.versions, "<version_store>")
            safe_detail = _format_safe_io_error(exc, v_name)
            self._latch_fence_error(safe_detail)
            return Outcome(
                False,
                f"recover_version_store: stores rebound on the fence side (committed); "
                f"version-store bind failed ({safe_detail}); "
                f"run reconcile() (reloads; may still refuse), submit() the same record, then reconcile()",
            )
        self._load_fence_store()
        if self._fence_error:
            return Outcome(
                False,
                f"recover_version_store: stores rebound (committed); reload failed ({self._fence_error}); "
                f"run reconcile() (reloads; may still refuse), submit() the same record, then reconcile()",
            )
        if record.route_id in self._spent_readback_errors:
            return Outcome(
                False,
                f"recover_version_store: stores rebound (committed); reload failed "
                f"({self._spent_readback_errors[record.route_id]}); "
                f"run reconcile() (reloads; may still refuse), submit() the same record, then reconcile()",
            )
        out = self._submit_locked(record)
        if not out.applied:
            return Outcome(
                False,
                f"recover_version_store: stores rebound, but post-rebind submit refused ({out.reason}); "
                f"retry submit() and reconcile() once the committed head is healthy",
            )
        return out

    def _admit_head_stop(self, record: Record) -> Outcome:
        """Fix round 1i / r1at (R1H-L3 / R1H-L4 / M4 / R1-L1, CD-P-2302): admit a one-key stop
        already held on the proven committed head during reconcile(), allowing verify-only
        historical pins (retired_a/retired_b) with strict A/B signer_slot verification so
        pre-rotation stops apply without leaving reconcile stuck. Holds `_policy_op_guard()`
        across signature verification, version raise, and top/fence installation so a pin change
        can never supersede pins mid-admission. Direct submit() continues to refuse retired keys
        via one_key_slot_of."""
        problems = record_problems(record)
        if problems:
            return Outcome(False, "not a gate record: " + "; ".join(problems))
        if record.kind not in ONE_KEY_KINDS:
            return Outcome(False, "head stop is not a one-key record")
        with self._policy_op_guard() as (admit_pins, _admit_epoch):
            state = self._routes.setdefault(record.route_id, _RouteState())
            two_signers = self._signers(record, admit_pins.slot_of)
            two = set(two_signers) == {"A", "B"} and admit_pins.distinct()
            if record.kind == "revoke" and two:
                return self._two_key_revoke(record, state, two_signers)
            if record.kind == "revoke" and record.signer_slot is None:
                hist_two = self._signers(record, admit_pins.admitted_two_key_slot_of)
                if set(hist_two) == {"A", "B"}:
                    return self._submit_one_key(record, state, from_head=True)
            one_signers = self._signers(record, admit_pins.admitted_one_key_slot_of)
            if not one_signers:
                return Outcome(False, f"a head {record.kind} needs a pinned (or historical-slot retired) gate key")
            if record.signer_slot not in one_signers:
                return Outcome(False, f"a head one-key {record.kind} signer slot does not match its signing key")
            outcome = self._submit_one_key(record, state, from_head=True)
            if not outcome.applied and "strict removal" in outcome.reason:
                return Outcome(False, "a head narrow that widens is refused")
            return outcome

    # -- reconciliation & acts ---------------------------------------------------------------------------

    def _memory_denial(self, route_id: str) -> Optional[str]:
        """r1al (M1) / close-out P1-01: pure in-memory denial checks (zero filesystem/syscall/adapter
        I/O). Checks restore/reconcile flags, latched store/readback errors, per-route lock-free
        `_pending_stops`, store-wide unsaved stops (`_pending_stops` first, then
        `_unsaved_stop_routes` — freezing value acts across every route while any stop is unsaved
        without latching `_fence_error`), and route `uncommitted_stops` / `top` / `fence`."""
        if self._route_needs_reconcile(route_id):
            return f"this enforcer was restored or restarted and has not reconciled route {route_id} yet (CD-P-2299)"
        if self._fence_error:
            return f"the local fence store failed ({self._fence_error})"
        if self._journal_probe_error:
            return f"the stop side journal probe failed ({self._journal_probe_error})"
        if route_id in self._spent_readback_errors:
            return self._spent_readback_errors[route_id]
        if self._pending_for_route(route_id):
            return f"route {route_id} is frozen while a local one-key stop is pending persistence (CD-P-2295/2300)"
        if self._has_any_pending_stop():
            return (
                "value acts are frozen store-wide while a local stop is pending persistence "
                "(stop unsaved; stop lock busy/orphaned if persistent, restart required)"
            )
        # CO-M1 class fix: store-wide refusal for ANY route holding an unsaved/uncommitted stop that is
        # not confirmed in the main store (not only the route asked about).
        if self._has_any_unsaved_stop():
            return (
                "value acts are frozen store-wide while a local stop is unsaved on the main fence store "
                "(stop unsaved; retry submit or restart if persistent)"
            )
        state = self._routes.get(route_id)
        if state is not None:
            if state.uncommitted_stops:
                return f"route {route_id} is frozen while a local one-key stop is uncommitted at the head (CD-P-2295/2300)"
            top = state.top
            if top is not None and top.kind in ("revoke", "retire"):
                return "no scope in effect"
            for adm in list(state.fence.values()):
                if not adm.base_known or adm.record.kind == "revoke":
                    return "no scope in effect"
        return None

    def _fence_fresh(self, route_id: str) -> Optional[str]:
        mem_err = self._memory_denial(route_id)
        if mem_err is not None:
            return mem_err
        if self._fence_store is not None and getattr(self._fence_store, "durability_uncertain", False):
            return "the local fence store durability is uncertain until a fsync barrier succeeds (L-2)"
        if self._fence_store is not None:
            # r1w-11: split fence readability from cross-store marker check so a VersionStore
            # probe/read failure is labelled as a version store error, never a fence store error.
            try:
                self._fence_store.check_readable()
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, GateRefused) and (
                    getattr(self._fence_store, "probe_error", None)
                    or "probe failed" in str(exc)
                    or "read failed" in str(exc)
                ):
                    safe_msg = _format_safe_io_error(
                        exc, self._store_basename(self._fence_store, "<fence_store>")
                    )
                    return f"the local fence store cannot be read ({safe_msg})"
                return f"the local fence store cannot be read ({type(exc).__name__})"
            try:
                self._bind_and_check_store_markers(bind=False)
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, GateRefused):
                    msg = str(exc)
                    if (getattr(self.versions, "probe_error", None)
                            or msg.startswith("version store")
                            or "the version store" in msg):
                        safe_msg = _format_safe_io_error(
                            exc, self._store_basename(self.versions, "<version_store>")
                        )
                        return f"the version store cannot be read ({safe_msg})"
                    if (getattr(self._fence_store, "probe_error", None)
                            or "probe failed" in msg
                            or "read failed" in msg):
                        safe_msg = _format_safe_io_error(
                            exc, self._store_basename(self._fence_store, "<fence_store>")
                        )
                        return f"the local fence store cannot be read ({safe_msg})"
                return f"the local fence store cannot be read ({type(exc).__name__})"
        return None

    def _spent_proof_satisfies_head_stop(self, route_id: str, digest: str, state: _RouteState) -> bool:
        """T-M2: before a spent stop hash satisfies a committed head stop, verify its clearing record proof
        matches route_id/digest, carries valid historical two-key signatures, AND passes live own-node
        public-record readback (`_readback_ok`)."""
        if digest not in state.spent:
            return False
        proof_rec = state.spent_proofs.get(digest)
        if proof_rec is None:
            return False
        if not _is_valid_spent_proof_record(route_id, digest, proof_rec):
            return False
        cur_pins = self.pins
        proof_signers = self._signers(proof_rec, cur_pins.admitted_two_key_slot_of)
        if not cur_pins.distinct() or set(proof_signers) != {"A", "B"}:
            return False
        return self._readback_ok(proof_rec)

    def _head_binding_problem(self, route_id: str, head: Mapping[str, Any]) -> Optional[str]:
        """CD-P-2300 / CD-P-2301 (fix round 1i/1j/1o/1p R1H-M1/R1I-H1/R1I-M1/T-H1/T-M2/H1): enforce committed-head
        bindings on ONE verified head snapshot (fence_hashes bidirectional check with live spent-proof readback,
        route_versions + global durable committed-head watermarks across ALL routes + post-init recovery floor,
        enforcer_fences_fresh). When enforcer_set is configured (mandatory for file-backed stores), ALL THREE keys
        (and route_id entries) are REQUIRED and missing keys fail closed."""
        required = self._enforcer_set is not None
        try:
            all_watermarks = self._all_observed_head_floors()
            all_retired = self._all_retired_floors()
            watermark = all_watermarks.get(route_id, 0)
        except Exception as exc:  # noqa: BLE001
            return f"the version store cannot be read ({type(exc).__name__})"
        any_watermark = any(wm > 0 for wm in all_watermarks.values())
        any_retired = any(ret_v > 0 for ret_v in all_retired.values())
        if required or "enforcer_fences_fresh" in head:
            if head.get("enforcer_fences_fresh") is not True:
                return "not every enforcer has a fresh fence statement at the committed head (CD-P-2300/2301)"
        state = self._routes.get(route_id)
        if required or "fence_hashes" in head:
            fh = head.get("fence_hashes")
            if not isinstance(fh, Mapping):
                return "the gate head fence_hashes is not readable"
            if required and route_id not in fh:
                return "the gate head fence_hashes is missing this route (CD-P-2301)"
            if route_id in fh:
                raw_hashes = fh[route_id]
                if raw_hashes is None or isinstance(raw_hashes, (str, bytes, bytearray, memoryview, Mapping)):
                    return "the gate head fence_hashes for this route is not readable"
                try:
                    required_hashes = list(raw_hashes)
                except TypeError:
                    return "the gate head fence_hashes for this route is not readable"
                head_hash_set: set[str] = set()
                for digest in required_hashes:
                    if not isinstance(digest, str) or not _RECORD_HASH.fullmatch(digest):
                        return "the gate head names an invalid fence hash"
                    head_hash_set.add(digest)
                    if state is None:
                        return "this enforcer has not applied every one-key stop named by the committed head (CD-P-2301)"
                    if digest not in state.fence:
                        if digest not in state.spent:
                            return "this enforcer has not applied every one-key stop named by the committed head (CD-P-2301)"
                        if not self._spent_proof_satisfies_head_stop(route_id, digest, state):
                            return (
                                "a spent one-key stop cannot satisfy a committed head stop without verified "
                                "own-node public-record readback of its clearing record (CD-P-2296/2301)"
                            )
                if required:
                    if self._pending_for_route(route_id):
                        return "route frozen while a local one-key stop is pending persistence (CD-P-2295/2300)"
                    if state is not None:
                        if state.uncommitted_stops:
                            return "route frozen while a local one-key stop is uncommitted at the head (CD-P-2295/2300)"
                        for local_digest in list(state.fence):
                            if local_digest not in head_hash_set:
                                return "a local one-key stop is not yet reflected in the committed head fence_hashes (CD-P-2295/2301)"
        if required or "route_versions" in head or any_watermark or any_retired:
            rv = head.get("route_versions")
            if not isinstance(rv, Mapping):
                if any_watermark or any_retired:
                    return "the committed head omitted route_versions after a head watermark was observed (rollback; CD-P-2300)"
                return "the gate head route_versions is not readable"
            # H1 global check: refuse ANY head snapshot where ANY unretired route with watermark > 0 is missing or regressed.
            for w_route, wm in sorted(all_watermarks.items()):
                if wm <= 0:
                    continue
                if w_route not in rv:
                    return (
                        f"the committed head omitted route {w_route} that had a previously observed head watermark "
                        f"(rollback; CD-P-2300)"
                    )
                w_hv = rv[w_route]
                if not _whole(w_hv) or w_hv < 0:
                    return "the gate head route version is not a whole number"
                if w_hv < wm:
                    return (
                        f"the committed head route version for {w_route} moved backward below the observed head "
                        f"watermark ({w_hv} < {wm}; rollback; CD-P-2300)"
                    )
            # r1q M-1 anti-downgrade check: a retired route may be omitted from head, but may NEVER be re-admitted
            # at any version strictly below its durable retired_floor.
            for r_route, ret_v in sorted(all_retired.items()):
                if ret_v <= 0:
                    continue
                if r_route in rv:
                    r_hv = rv[r_route]
                    if not _whole(r_hv) or r_hv < 0:
                        return "the gate head route version is not a whole number"
                    if r_hv < ret_v:
                        return (
                            f"the committed head re-introduced retired route {r_route} at a lower version "
                            f"({r_hv} < {ret_v}; anti-downgrade; CD-P-2300)"
                        )
            if route_id not in rv:
                if watermark > 0:
                    return "the committed head omitted a route that had a previously observed head watermark (rollback; CD-P-2300)"
                if required:
                    return "the gate head route_versions is missing this route (CD-P-2300)"
            if route_id in rv:
                head_ver = rv[route_id]
                if not _whole(head_ver) or head_ver < 0:
                    return "the gate head route version is not a whole number"
                if head_ver < watermark:
                    return "the committed head route version moved backward below the observed head watermark (rollback; CD-P-2300)"
                if state is None or state.top is None:
                    if head_ver > 0:
                        return "this enforcer has no two-key record matching the committed head version (CD-P-2300)"
                elif head_ver != state.top.version:
                    return "this enforcer's route version disagrees with the committed head (CD-P-2300)"
                # r1as (M3): validate and retain highest BEFORE reading recovery_floor so a
                # subsequent read fault never loses a higher version observation.
                try:
                    store_ver = self.versions.highest(route_id)
                except Exception as exc:  # noqa: BLE001
                    return f"the version store cannot be read ({type(exc).__name__})"
                if not _whole(store_ver) or store_ver < 0:
                    return "the version store gave no whole number"
                self._record_local_highest(route_id, store_ver)
                try:
                    rec_floor = self._recovery_floor(route_id)
                except Exception as exc:  # noqa: BLE001
                    return f"the version store cannot be read ({type(exc).__name__})"
                if head_ver != store_ver:
                    return "the version store disagrees with the committed head route version (CD-P-2300)"
                if rec_floor > 0 and (head_ver <= rec_floor or store_ver <= rec_floor
                                      or state is None or state.top is None or state.top.version <= rec_floor):
                    return "after store init on a route the head already knows, a fresh two-key record above the " \
                           "head version is required before value acts (CD-P-2300)"
        return None

    def _head_fresh(self, route_id: Optional[str] = None, *, check_binding: bool = True) -> Optional[str]:
        head, err = self._read_verified_head_snapshot(route_id)
        if err is not None or head is None:
            return err or "the gate head is not readable"
        if check_binding and route_id is not None:
            return self._head_binding_problem(route_id, head)
        return None

    def reconcile(self, route_id: Optional[str] = None, *, head_records: Iterable[Record] = ()) -> Outcome:
        """CD-P-2300 / CD-P-2302 (fix round 1i/1o/1p R1H-M1/L1/L3/L4, K-H1/K-M1, T-H1, T-M2, L16, M3, r1p-L1):
        multi-phase post-outage/restart reconciliation:
        - Phase 1 (reload & pre-mutation snapshot): reloads local fence monotonically (failing closed on
          missing/lost/corrupt store or marker mismatch), flushes any pending floors, and reads one verified
          committed-head snapshot (`raw_head`, advancing watermarks for all routes). On `reconcile(route_id)`,
          refuses if `route_id` has a spent-proof readback error; on `reconcile(None)` (M3), skips and reports
          routes with spent-proof readback errors (keeping them frozen with stops intact) and reconciles the rest.
        - Phase 2 (log & stop sync): durably appends `reconcile_log` BEFORE applying head stops, applies head
          stops (allowing historical retired-slot pins), and commits local stops to head (checking reflection via
          `_head_has_fence_hash`, which never establishes watermarks or replaces final binding checks).
        - Phase 3 (post-mutation verified snapshot): reads a fresh verified committed-head snapshot (`post_head`),
          verifies head/watermark/store/public-floor bindings and persists fence state for every reconciled route,
          then clears reconcile ONLY for reconciled routes (skipped routes stay needing reconcile and frozen)."""
        if not self._op_lock.acquire(timeout=max(0.0, float(_VERIFIER_OP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "reconcile: verifier operation in progress", persisted=False)
        try:
            return self._reconcile_locked(route_id, head_records=head_records)
        finally:
            self._op_lock.release()

    def _reconcile_locked(self, route_id: Optional[str] = None, *, head_records: Iterable[Record] = ()) -> Outcome:
        # r1at (M4 / R1-L1): hold `_policy_op_guard()` across reconcile (including head-stop
        # admission and persistence) so pins cannot be superseded while head stops or two-key
        # revokes are being verified, version-raised, and installed.
        with self._policy_op_guard():
            return self._reconcile_locked_impl(route_id, head_records=head_records)

    def _reconcile_locked_impl(self, route_id: Optional[str] = None, *, head_records: Iterable[Record] = ()) -> Outcome:
        if route_id is not None and (not isinstance(route_id, str) or not route_id):
            return Outcome(False, "reconcile: invalid route id")
        # r1al (M2) fold ownership point: fold all lock-free pending restoration marks present
        # when reconcile begins and capture `restore_gen_start` under `_stop_lock`. Only marks
        # folded here belong to this reconcile; any mark arriving later advances `_restore_gen`
        # (or sits in `_restore_pending_*`) and causes final commit to refuse so no later mark
        # is ever erased.
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "reconcile: stop lock busy", persisted=False)
        try:
            self._fold_restore_pending_under_stop_lock()
            restore_gen_start = self._restore_gen
        finally:
            self._stop_lock.release()
        if self._fence_store is not None:
            self._load_fence_store()
            if self._fence_error:
                return Outcome(False, f"reconcile: {self._fence_error}")
            if route_id is not None and route_id in self._spent_readback_errors:
                return Outcome(False, f"reconcile: {self._spent_readback_errors[route_id]}")
        if (self._floor_write_error
                or getattr(self.versions, "durability_uncertain", False)
                or (self._fence_store is not None and getattr(self._fence_store, "durability_uncertain", False))):
            flush_err = self._flush_pending_floors()
            if flush_err:
                return Outcome(False, f"reconcile: {flush_err}")
        raw_head, head_err = self._read_verified_head_snapshot(route_id)
        if head_err or raw_head is None:
            return Outcome(False, f"reconcile: {head_err}")
        to_apply: list[Record] = []
        try:
            to_apply.extend(head_records)
            reader = getattr(self._head, "one_key_records", None)
            if callable(reader):
                to_apply.extend(reader(route_id))
        except Exception as exc:  # noqa: BLE001
            return Outcome(False, f"reconcile: could not read head one-key records ({type(exc).__name__})")
        filtered: list[Record] = []
        for rec in to_apply:
            if not isinstance(rec, Record) or rec.kind not in ONE_KEY_KINDS:
                return Outcome(False, "reconcile: head supplied a non-one-key record")
            if record_problems(rec):
                return Outcome(False, "reconcile: head supplied an unreadable one-key record")
            if route_id is not None and rec.route_id != route_id:
                continue
            filtered.append(rec)

        skipped_routes: list[str] = []
        retired_dropped: set[str] = set()
        if route_id is not None:
            target_routes = [route_id]
        else:
            all_routes = (
                set(list(self._routes))
                | {r_id for (r_id, _d) in list(self._pending_stops)}
                | set(self._routes_needing_reconcile)
                | set(list(self._restore_pending_routes))
                | {r.route_id for r in filtered}
            )
            head_rv_map = raw_head.get("route_versions") if isinstance(raw_head, Mapping) else None
            head_fh_map = raw_head.get("fence_hashes") if isinstance(raw_head, Mapping) else None
            if isinstance(raw_head, Mapping):
                for key in ("route_versions", "fence_hashes"):
                    sub = raw_head.get(key)
                    if isinstance(sub, Mapping):
                        all_routes.update(k for k in sub if isinstance(k, str) and k)
            # r1q M-1 / r1v-P2: exclude durably retired routes already dropped from head with no
            # active local stops and no incoming head stops. If retired-route data cannot be read from
            # VersionStore, refuse BEFORE writing the reconcile log and without clearing reconcile flags.
            try:
                retired_map = self._all_retired_floors()
            except Exception as exc:  # noqa: BLE001
                _LOG.warning(
                    "gate_rv reconcile(None) could not read retired floors (%s); refusing reconcile",
                    type(exc).__name__,
                )
                detail = (
                    _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
                    if isinstance(exc, GateRefused)
                    else type(exc).__name__
                )
                return Outcome(
                    False,
                    f"reconcile: version store cannot be read (unreadable while classifying retired routes: {detail})",
                )
            head_stop_routes = {
                r.route_id for r in filtered
                if not (r.route_id in self._routes and record_hash(r) in set(self._routes[r.route_id].spent))
            }
            for r in all_routes | set(retired_map):
                ret_v = retired_map.get(r, 0)
                if ret_v <= 0 or r in head_stop_routes:
                    continue
                in_rv = isinstance(head_rv_map, Mapping) and r in head_rv_map
                in_fh_nonempty = (
                    isinstance(head_fh_map, Mapping)
                    and r in head_fh_map
                    and not (isinstance(head_fh_map[r], list) and len(head_fh_map[r]) == 0)
                )
                st_r = self._routes.get(r)
                has_active_stops = bool(
                    self._pending_for_route(r) or (st_r is not None and (st_r.fence or st_r.uncommitted_stops))
                )
                try:
                    highest_r = self._read_local_highest(r)
                except Exception as exc:  # noqa: BLE001
                    _LOG.warning(
                        "gate_rv reconcile(None) could not read version store highest for retired route %s (%s); "
                        "refusing reconcile",
                        r,
                        type(exc).__name__,
                    )
                    detail = (
                        _format_safe_io_error(exc, self._store_basename(self.versions, "<version_store>"))
                        if isinstance(exc, GateRefused)
                        else type(exc).__name__
                    )
                    return Outcome(
                        False,
                        f"reconcile: version store cannot be read (unreadable while classifying retired routes: {detail})",
                    )
                if not in_rv and not in_fh_nonempty and not has_active_stops and highest_r <= ret_v:
                    retired_dropped.add(r)
            skipped_routes = sorted(set(self._spent_readback_errors))
            target_routes = [
                r for r in sorted(all_routes)
                if r not in self._spent_readback_errors and r not in retired_dropped
            ]
            if skipped_routes and not target_routes:
                return Outcome(
                    False,
                    f"reconcile: all routes skipped due to spent-proof readback errors ({', '.join(skipped_routes)})",
                    skipped_routes=tuple(skipped_routes),
                )

        # R1H-L1 (CD-P-2300) / r1ag (copy-before-iterate under brief `_stop_lock`):
        # snapshot local route fence hashes and spent sets under `_stop_lock` before writing
        # reconcile_log so a concurrently admitted stop can never raise RuntimeError during iteration.
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "reconcile: stop lock busy", persisted=False)
        try:
            self._drain_pending_stops_under_stop_lock()
            local_hashes = sorted({
                digest
                for r in target_routes
                if r in self._routes
                for digest in list(self._routes[r].fence)
            })
            spent_by_route_snap = {
                r: set(self._routes[r].spent)
                for r in {rec.route_id for rec in filtered}
                if r in self._routes
            }
        finally:
            self._stop_lock.release()
        head_hashes = sorted({record_hash(rec) for rec in filtered})
        planned_hashes = sorted(
            set(local_hashes)
            | {
                record_hash(rec) for rec in filtered
                if record_hash(rec) not in spent_by_route_snap.get(rec.route_id, ())
            }
        )
        log_entry = {
            "route_id": route_id,
            "applied_hashes": planned_hashes,
            "head_hashes": head_hashes,
            "local_hashes": local_hashes,
            "at": self._now(),
        }
        if self._fence_store is not None:
            try:
                self._fence_store.append_reconcile_log(log_entry)
            except Exception as exc:  # noqa: BLE001
                f_name = self._store_basename(self._fence_store, "<fence_store>")
                self._latch_fence_error(_format_safe_io_error(exc, f_name))
                return Outcome(False, f"reconcile: could not durably write reconcile log ({type(exc).__name__})")
        self.reconcile_log.append(dict(log_entry))

        for rec in filtered:
            out = self._admit_head_stop(rec)
            if not out.applied and not out.already_spent:
                return Outcome(False, f"reconcile: failed to apply head stop ({out.reason})")

        committer = getattr(self._head, "commit_one_key", None)
        planned_set = set(planned_hashes)
        phase2_items: list[tuple[str, _RouteState, list[tuple[str, _Admitted]]]] = []
        late_local_hashes: list[str] = []
        for r in target_routes:
            if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                return Outcome(False, "reconcile: stop lock busy", persisted=False)
            try:
                self._drain_pending_stops_under_stop_lock()
                state = self._routes.get(r)
                fence_items = list(state.fence.items()) if state is not None else []
            finally:
                self._stop_lock.release()
            if state is None:
                continue
            phase2_items.append((r, state, fence_items))
            for d, _adm in fence_items:
                if d not in planned_set:
                    late_local_hashes.append(d)
        if late_local_hashes:
            late_sorted = sorted(set(late_local_hashes))
            addendum_entry = {
                "route_id": route_id,
                "applied_hashes": sorted(planned_set | set(late_sorted)),
                "head_hashes": head_hashes,
                "local_hashes": sorted(set(local_hashes) | set(late_sorted)),
                "at": self._now(),
            }
            if self._fence_store is not None:
                try:
                    self._fence_store.append_reconcile_log(addendum_entry)
                except Exception as exc:  # noqa: BLE001
                    f_name = self._store_basename(self._fence_store, "<fence_store>")
                    self._latch_fence_error(_format_safe_io_error(exc, f_name))
                    return Outcome(False, f"reconcile: could not durably write reconcile log ({type(exc).__name__})")
            self.reconcile_log.append(dict(addendum_entry))
        for r, state, fence_items in phase2_items:
            for digest, admitted in fence_items:
                if callable(committer):
                    try:
                        committer(admitted.record)
                    except Exception as exc:  # noqa: BLE001
                        return Outcome(False, f"reconcile: could not commit local stop to head ({type(exc).__name__})")
                    has_hash = self._head_has_fence_hash(r, digest)
                    if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        return Outcome(False, "reconcile: stop lock busy", persisted=False)
                    try:
                        if has_hash:
                            state.uncommitted_stops.discard(digest)
                        else:
                            state.uncommitted_stops.add(digest)
                    finally:
                        self._stop_lock.release()
                    if not has_hash:
                        return Outcome(False, "reconcile: committed head fence_hashes did not record local stop")
                elif self._head_has_fence_hash(r, digest):
                    if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        return Outcome(False, "reconcile: stop lock busy", persisted=False)
                    try:
                        state.uncommitted_stops.discard(digest)
                    finally:
                        self._stop_lock.release()
                elif self._enforcer_set is not None:
                    if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
                        return Outcome(False, "reconcile: stop lock busy", persisted=False)
                    try:
                        state.uncommitted_stops.add(digest)
                    finally:
                        self._stop_lock.release()
                    return Outcome(False, "reconcile: local stop is uncommitted and head has no commit_one_key hook")

        if not target_routes and self._enforcer_set is not None:
            if (not isinstance(raw_head, Mapping) or raw_head.get("enforcer_fences_fresh") is not True
                    or not isinstance(raw_head.get("route_versions"), Mapping)
                    or not isinstance(raw_head.get("fence_hashes"), Mapping)):
                return Outcome(False, "reconcile: committed head is missing required enforcer-set bindings")
            try:
                self._read_public_versions_bulk()
            except GateRefused as exc:
                return Outcome(False, f"reconcile: {_format_safe_io_error(exc, '<public_records>')}")

        post_head: Optional[Mapping[str, Any]] = None
        if target_routes or retired_dropped:
            post_head, post_head_err = self._read_verified_head_snapshot(route_id)
            if post_head_err or post_head is None:
                return Outcome(False, f"reconcile: {post_head_err}")
            # r1u-3 (M3): recheck skipped retired_dropped routes against the final verified post_head snapshot
            # (both when target_routes is non-empty and in the no-target branch) so a peer stop or route
            # reappearance between raw_head and post_head cannot slip past reconcile(None).
            if retired_dropped:
                required = self._enforcer_set is not None
                if (required or (isinstance(post_head, Mapping) and "enforcer_fences_fresh" in post_head)) and (
                    not isinstance(post_head, Mapping) or post_head.get("enforcer_fences_fresh") is not True
                ):
                    return Outcome(
                        False,
                        "reconcile: not every enforcer has a fresh fence statement at the committed head",
                    )
                post_rv = post_head.get("route_versions") if isinstance(post_head, Mapping) else None
                post_fh = post_head.get("fence_hashes") if isinstance(post_head, Mapping) else None
                if (required or (isinstance(post_head, Mapping) and "route_versions" in post_head)) and not isinstance(post_rv, Mapping):
                    return Outcome(
                        False,
                        "reconcile: committed head route_versions is not readable while rechecking retired routes",
                    )
                if (required or (isinstance(post_head, Mapping) and "fence_hashes" in post_head)) and not isinstance(post_fh, Mapping):
                    return Outcome(
                        False,
                        "reconcile: committed head fence_hashes is not readable while rechecking retired routes",
                    )
                for r in sorted(retired_dropped):
                    if isinstance(post_rv, Mapping) and r in post_rv:
                        return Outcome(
                            False,
                            f"reconcile: retired route {r} reappeared in committed head route_versions during reconcile",
                        )
                    if isinstance(post_fh, Mapping) and r in post_fh:
                        raw_r_fh = post_fh[r]
                        if not isinstance(raw_r_fh, list) or len(raw_r_fh) > 0:
                            return Outcome(
                                False,
                                f"reconcile: retired route {r} has non-empty or invalid fence_hashes in committed head during reconcile",
                            )
            for r in target_routes:
                err = (
                    self._head_binding_problem(r, post_head)
                    or self._store_fresh(r)
                    or self._public_floor_fresh(r)
                )
                if err:
                    return Outcome(False, f"reconcile: {err}")

        # r1ag: NEVER hold `_stop_lock` across disk I/O (`load_stop_journal`, `save_route`,
        # `compact_stop_journal`, `os.fsync`).
        # Step 1: read verified journal stops outside `_stop_lock`.
        journal_entries = self._read_verified_journal_stops(route_id)
        # Step 2: acquire `_stop_lock` briefly ONLY to drain pending stops, merge journal entries,
        # and collect target routes to persist.
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "reconcile: stop lock busy", persisted=False)
        try:
            self._drain_pending_stops_under_stop_lock()
            self._merge_journal_stops_under_stop_lock(journal_entries)
            routes_to_persist: list[tuple[str, _RouteState]] = [
                (r, self._routes[r]) for r in target_routes if r in self._routes
            ]
        finally:
            self._stop_lock.release()

        # Step 3: persist fence state OUTSIDE `_stop_lock` (under `_op_lock` only), then flush any
        # stops that arrived while store locks were held.
        if self._fence_store is not None:
            for r, state in routes_to_persist:
                persisted_r = self._persist_fence(r, state)
                if not persisted_r:
                    self._flush_unsaved_stops()
                    if self._fence_error:
                        return Outcome(False, f"reconcile: {self._fence_error}")
                    return Outcome(
                        False,
                        f"reconcile: stop lock busy while persisting route {r}",
                        persisted=False,
                    )
                if self._fence_error:
                    self._flush_unsaved_stops()
                    return Outcome(False, f"reconcile: {self._fence_error}")
                if self._journal_probe_error:
                    self._flush_unsaved_stops()
                    return Outcome(
                        False,
                        f"reconcile: stop side journal error during persistence ({self._journal_probe_error})",
                    )
        self._flush_unsaved_stops()

        # Step 4: retake `_stop_lock` briefly (pure in-memory, ZERO disk I/O) to verify no
        # uncommitted/unreflected stop landed during head reads or persistence, verify error
        # latches & restore generation, and atomically commit reconcile flags.
        if not self._stop_lock.acquire(timeout=max(0.0, float(_STOP_LOCK_TIMEOUT_SECONDS))):
            return Outcome(False, "reconcile: stop lock busy", persisted=False)
        try:
            self._drain_pending_stops_under_stop_lock()
            post_fh_map = post_head.get("fence_hashes") if isinstance(post_head, Mapping) else None
            check_fh = self._enforcer_set is not None or (
                isinstance(post_head, Mapping) and "fence_hashes" in post_head
            )
            for r in target_routes:
                state = self._routes.get(r)
                if state is not None:
                    if state.uncommitted_stops:
                        return Outcome(
                            False,
                            f"reconcile: route {r} has an uncommitted local stop admitted during reconcile; run reconcile() again",
                        )
                    if check_fh and state.fence:
                        fh_for_r = post_fh_map.get(r) if isinstance(post_fh_map, Mapping) else None
                        fh_set = set(fh_for_r) if isinstance(fh_for_r, (list, tuple, set, frozenset)) else set()
                        for d in list(state.fence):
                            if d not in fh_set:
                                return Outcome(
                                    False,
                                    f"reconcile: route {r} has a local stop not yet reflected in committed head fence_hashes; run reconcile() again",
                                )
            for r in sorted(retired_dropped):
                st_r = self._routes.get(r)
                if st_r is not None and (st_r.fence or st_r.uncommitted_stops):
                    return Outcome(
                        False,
                        f"reconcile: retired route {r} received a local stop during reconcile; run reconcile() again",
                    )
            if route_id is None:
                for r, st_r in list(self._routes.items()):
                    if r in skipped_routes:
                        continue
                    if st_r.uncommitted_stops:
                        return Outcome(
                            False,
                            f"reconcile: route {r} has an uncommitted local stop admitted during reconcile; run reconcile() again",
                        )
                    if check_fh and st_r.fence:
                        fh_for_r = post_fh_map.get(r) if isinstance(post_fh_map, Mapping) else None
                        fh_set = set(fh_for_r) if isinstance(fh_for_r, (list, tuple, set, frozenset)) else set()
                        for d in list(st_r.fence):
                            if d not in fh_set:
                                return Outcome(
                                    False,
                                    f"reconcile: route {r} has a local stop not yet reflected in committed head fence_hashes; run reconcile() again",
                                )

            # r1y (X7 corner): unconditional latch check before clearing reconcile flags, even if no
            # target route entered `_persist_fence` (e.g. a head stop on a skipped route latched
            # `_fence_error` or `_journal_probe_error` while remaining target routes had no local state).
            if self._fence_error:
                return Outcome(False, f"reconcile: {self._fence_error}")
            if self._journal_probe_error:
                return Outcome(
                    False,
                    f"reconcile: stop side journal error during persistence ({self._journal_probe_error})",
                )
            # r1al (M2) final commit point: fold any newly arrived pending marks under `_stop_lock`
            # and refuse whenever any mark newer than this reconcile's initial fold exists.
            self._fold_restore_pending_under_stop_lock()
            has_pending_mark = (
                self._restore_pending_all
                or bool(self._restore_pending_routes)
                or bool(self._restore_pending_marks)
            )
            if has_pending_mark or self._restore_gen != restore_gen_start:
                return Outcome(
                    False,
                    "reconcile: verifier was marked restored during reconcile; run reconcile() again",
                )

            # K-M1 / M3: only clear reconcile state for reconciled routes; skipped routes stay frozen & needing reconcile.
            if route_id is not None:
                self._reconciled_routes.add(route_id)
                self._routes_needing_reconcile.discard(route_id)
            else:
                self._reconciled_routes.update(target_routes)
                for r in target_routes:
                    self._routes_needing_reconcile.discard(r)
                if skipped_routes:
                    for r in skipped_routes:
                        self._reconciled_routes.discard(r)
                        self._routes_needing_reconcile.add(r)
                    self._reconcile_all_needed = True
                    return Outcome(
                        True,
                        f"reconciled ({', '.join(target_routes)}); skipped routes with spent-proof readback errors: "
                        f"{', '.join(skipped_routes)}",
                        skipped_routes=tuple(skipped_routes),
                    )
                self._routes_needing_reconcile.clear()
                self._reconcile_all_needed = False
        finally:
            self._stop_lock.release()
        return Outcome(True, "reconciled")

    def _store_fresh(self, route_id: str) -> Optional[str]:
        """CD-N-47 (fix round 1h H1 / 1j R1I-H1 / 1l R1K-L3): if the version store is unreadable, invalid,
        behind this enforcer's own state (stale or reset), ahead of this enforcer's own state (superseded scope,
        e.g. post-restore or lagging peer), has a surfaced floor-write error, or is still at/below a post-init
        recovery floor, the route stays frozen for value-raising acts."""
        if not isinstance(route_id, str) or not route_id:
            return "no route named"
        if self._floor_write_error:
            return self._floor_write_error
        if getattr(self.versions, "durability_uncertain", False):
            return "the version store durability is uncertain until a fsync barrier succeeds (L-2)"
        def _fmt_store_read_err(exc: Exception) -> str:
            if isinstance(exc, GateRefused) and (
                getattr(self.versions, "probe_error", None)
                or "probe failed" in str(exc)
                or "read failed" in str(exc)
            ):
                safe_msg = _format_safe_io_error(
                    exc, self._store_basename(self.versions, "<version_store>")
                )
                return f"the version store cannot be read ({safe_msg})"
            return f"the version store cannot be read ({type(exc).__name__})"

        # r1as (M3): validate and retain highest BEFORE reading recovery_floor so a subsequent
        # read fault never loses a higher version observation.
        try:
            highest = self.versions.highest(route_id)
        except Exception as exc:  # noqa: BLE001
            return _fmt_store_read_err(exc)
        if not _whole(highest) or highest < 0:
            return "the version store gave no whole number"
        self._record_local_highest(route_id, highest)
        try:
            rec_floor = self._recovery_floor(route_id)
        except Exception as exc:  # noqa: BLE001
            return _fmt_store_read_err(exc)
        state = self._routes.get(route_id)
        if rec_floor > 0:
            if highest <= rec_floor or state is None or state.top is None or state.top.version <= rec_floor:
                return "after store init on a route the head already knows, a fresh two-key record above the " \
                       "head version is required before value acts (CD-P-2300)"
        if state is not None and state.top is not None:
            if highest < state.top.version:
                return "the version store is behind this enforcer's own records (stale or reset)"
            if highest > state.top.version:
                return "this enforcer is behind the version store (superseded scope; fail closed)"
        return None

    def authorize(self, route_id: str, act: str, amount: Optional[int] = None, limit_name: str = "per_day", *,
                  key_class: Optional[str] = None, receiver: Optional[str] = None) -> Decision:
        if isinstance(act, str) and act in EXIT_ACTS:
            return Decision(True, "an exit act is never blocked")
        if not isinstance(route_id, str) or not route_id:
            return Decision(False, "no route named")
        if not isinstance(act, str) or not act:
            return Decision(False, "no act named")
        if key_class is not None and not isinstance(key_class, str):
            return Decision(False, "this key class is not in the scope in effect")
        if receiver is not None and not isinstance(receiver, str):
            return Decision(False, "this receiver is not in the scope in effect")
        if route_id in FORBIDDEN_ROUTES or (key_class is not None and key_class in FORBIDDEN_KEY_CLASSES):
            return Decision(False, "no hosted mainnet work key, hosted spend key or route K acts in any state")
        fence_err = self._fence_fresh(route_id)
        if fence_err:
            return Decision(False, fence_err)
        head_snap, stale = self._read_verified_head_snapshot(route_id)
        if stale or head_snap is None:
            return Decision(False, stale or "the gate head is not readable")
        binding_err = self._head_binding_problem(route_id, head_snap)
        if binding_err:
            return Decision(False, binding_err)
        store = self._store_fresh(route_id)
        if store:
            return Decision(False, store)
        pub_err = self._public_floor_fresh(route_id)
        if pub_err:
            return Decision(False, pub_err)
        scope_snap: list[tuple[Any, Any, set[str]]] = []
        try:
            scope = self._effective_scope(route_id, head_snapshot=head_snap, snapshot_out=scope_snap)
        except Exception as exc:  # noqa: BLE001
            return Decision(False, f"the scope cannot be read ({type(exc).__name__})")
        if scope is None:
            return Decision(False, "no scope in effect")
        if route_id not in scope.routes:
            return Decision(False, "the scope in effect does not name this route")
        if act not in scope.acts:
            return Decision(False, f"{act} is not in the scope in effect")
        if key_class is not None and key_class not in scope.key_classes:
            return Decision(False, "this key class is not in the scope in effect")
        if receiver is not None and receiver not in scope.receivers:
            return Decision(False, "this receiver is not in the scope in effect")
        if amount is not None:
            if not isinstance(limit_name, str) or not limit_name:
                return Decision(False, "above the limit in effect")
            limit = scope.limit_map().get(limit_name)
            if limit is None or not _whole(amount) or amount > limit or amount < 0:
                return Decision(False, "above the limit in effect")
        # r1al (M1) final non-I/O re-check at authorize allow return (linearization point):
        # Order: pending -> fence -> route/top/two_key identity + active signers -> _memory_denial.
        if self._pending_for_route(route_id):
            return Decision(False, self._memory_denial(route_id) or "no scope in effect")
        if scope_snap:
            snap_state, snap_top, snap_fence = scope_snap[0]
            if (
                any(d not in snap_fence for d in list(snap_state.fence))
                or self._routes.get(route_id) is not snap_state
                or snap_state.top is not snap_top
                or snap_state.two_key is not snap_top
                or not self._still_two_key(snap_state.top_signers)
            ):
                return Decision(False, self._memory_denial(route_id) or "no scope in effect")
        final_denial = self._memory_denial(route_id)
        if final_denial is not None:
            return Decision(False, final_denial)
        return Decision(True, "in scope")
