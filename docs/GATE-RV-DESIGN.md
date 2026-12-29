# Gate RV Operator Rules & Durability Contract (CD-P-2295..2302)

This document records the operator and caller rules enforced by `roa/common/gate_rv.py`
(`GateVerifier`, `VersionStore`, `FenceStore`). It covers engineering mechanics only and
is not legal advice.

## 1. Unconditional Invariants

- All six exit acts (`leave`, `export`, `destroy`, `unlink`, `cap_to_zero`, `delete_account`)
  stay open in every state and never acquire any store lock.
- Offline one-key stops (`revoke` and `narrow` signed by either pinned gate key) never
  require a public record, version store, or committed head to freeze a route in memory.
- No hosted mainnet work key, no hosted spend key, and no route `K` opens in any state.

## 2. Caller Stop-Persistence Rule (Decision 2)

Store read-modify-write operations use a non-blocking exclusive file lock with a bounded
per-lock retry budget (~2.0 s; this bounds lock contention per acquisition rather than acting
as a global wall-time ceiling across sequential locks or blocking filesystem syscalls) so an
offline one-key stop never stalls indefinitely behind lock contention:

1. **Caller rule:** whenever `GateVerifier.submit(stop)` returns
   `Outcome(applied=True, ..., persisted=False)`, the caller **MUST keep the stop and
   re-send the stop until `persisted=True`**.
2. **Crash-safe side journal:** on a file-backed `FenceStore`, if main-store persistence
   fails during stop admission (for example, `store lock busy` or a transient write failure),
   the enforcer ALSO appends the signed stop to a dedicated-lock (never blocked by ordinary
   main-store operations, except briefly within the ~2 s per-lock retry budget while
   `save_route()` evaluating pending clears, `save_retired_proof()`, or
   `compact_stop_journal()` commits under strict `main -> journal` lock order), `fsync`-flushed
   side journal (`.<fence_store_name>.stopjournal` in the same directory as the fence store,
   never `/tmp`).
   On startup or `reconcile()`, `_load_fence_store()` replays and verifies every journaled
   stop, keeps the route frozen until committed to the head and persisted into the main
   `FenceStore`, and compacts the journal only after durable main-store persistence.
   A torn (half-written, lacking trailing newline) final journal line that fails to parse is
   logged and ignored at replay (and truncated before any later append) so a crash mid-write
   never wedges all routes; any earlier or newline-terminated corrupt line or invalid signature
   still fails closed. Every failed journal write, compaction, or lock-open error is logged and
   raised using `errno` and file basename only (never leaking absolute filesystem paths).
3. **Production daemon ledger & single-owner store lock:** production wiring must run the
   enforcer daemon on an isolated **local POSIX filesystem** (never NFS or network mounts,
   where `flock(2)` may be emulated via `fcntl` byte-range locks with different fork/ownership
   and `EACCES` semantics) so lock waits remain well within the ~2.0 s bound. **Exactly one
   process and one `GateVerifier` / `VersionStore` / `FenceStore` handle may own a given store
   path pair at a time.** No CLI, migration, or inspection tool may open the live store files
   while the daemon runs (stop the daemon first, or read a copy). By default
   (`exclusive_owner=True`), both `VersionStore` and `FenceStore` acquire a handle-lifetime
   non-blocking exclusive `flock` (`LOCK_EX | LOCK_NB`) on `.<store_name>.owner` in the store
   directory (and `GateVerifier` refuses attaching a second live verifier to the same
   file-backed store object), failing closed with `GateRefused` on live lock contention
   (`already owned`) until the owning handle calls `close()` (or exits). If acquiring the owner
   lock fails with a retryable filesystem I/O error at construction (for example `EROFS` or
   `EACCES` on a read-only mount), the store records the error in `probe_error` without aborting
   construction so all six exit acts and offline one-key stops stay open while every main-store
   read/write and value act fails closed (if only the `.owner` file returns a retryable I/O
   error while the directory is writable, offline stops may still append to the dedicated-lock
   deduplicated side journal — strictly fail-safe, with value acts refused until a single handle
   acquires the owner lock). Under the CD-P-2300 degraded-startup ratchet, healing after a
   construction-time I/O or owner-lock fault requires `reconcile()` plus a fresh two-key record
   above the head-known floor for routes observed while the store was unreadable. Store handles
   (`VersionStore`, `FenceStore`) and `GateVerifier` instances are **not fork-safe** and cannot
   be copied or pickled: daemon forking must precede store construction (and `os.fork()` must
   not be called concurrently with active store I/O). For transient store locks, the retry
   deadline is initialized before parent-directory `mkdir` runs outside `_FORK_LOCK` (so slow
   blocking filesystem syscalls consume the retry budget rather than being capped by it). Bounded
   `_FORK_LOCK` waits fail closed without continuing without the lock: an owner-lock timeout raises
   `_OwnerLockIOError("store lock busy")` (a `GateRefused` subclass) recorded in `probe_error` at
   store construction and on later lazy owner-lock acquisition, whereas a transient
   `_store_file_lock` timeout raises `GateRefused("store lock busy")` directly to the caller
   (including from `init()`). `_store_file_lock` bounds `_FORK_LOCK` waits on BOTH acquire and
   release (C4): on release, `fcntl.flock(fd, LOCK_UN)` runs before `_FORK_LOCK`, and if
   `_FORK_LOCK.acquire(timeout=...)` times out (for example behind a stalled `open(2)` on the
   store directory), `os.close(fd)` is deferred into `_DEFERRED_TRANSIENT_LOCK_FDS` (kept in
   `_LIVE_TRANSIENT_LOCK_FDS` so a forked child still closes it without `LOCK_UN`, and drained
   under `_FORK_LOCK` on the next lock acquire/release). Owner-handle disposal
   (`VersionStore.close()`/`FenceStore.close()`/`__del__()` ONLY when an owner fd is held or an
   owner-lock acquisition or release is actively in flight on that handle) and the
   `_at_fork_before` hook synchronize on `_FORK_LOCK` without performing sleep, yield, or
   blocking flock waits under it so handle disposal never leaks an active owner flock or races
   `os.fork()`; `close()`/`__del__` returns without taking `_FORK_LOCK` when no acquisition is in
   flight, no owner fd is held, and no release is in flight on that handle (checked in that order
   so publication and release transitions cannot be missed). Stops and authorization denials
   never acquire `_FORK_LOCK`. This lock-free three-attribute fast-path snapshot relies on
   CPython attribute-store ordering under the GIL (validated on CPython 3.12) and must be
   revalidated before running on free-threaded (3.13t+) builds. Descriptor
   registration/close plus transient store-lock fds are synchronized with `os.register_at_fork` so
   a forked child closes inherited owner and transient lock fds without calling `LOCK_UN`, refuses
   all inherited store operations (and `GateVerifier` attachment, including `exclusive_owner=False`
   handles) before acquiring any path lock, and never calls `LOCK_UN` without a confirmed matching
   owning PID. **Close-once descriptor rule & pure-Python async-signal boundaries:** every owned
   file descriptor (temp files, fsync descriptors, owner-lock fds, transient store-lock fds,
   deferred drain fds, and forked-child inherited fds) is closed **at most once** through
   `_OneShotCloser.close_raw()`, which sets `_attempted = True` immediately before invoking
   `os.close(fd)`. Once `os.close(fd)` has been attempted, it is **never retried** on `OSError`,
   `Exception`, `KeyboardInterrupt`, or `SystemExit`: after `close(2)` is entered, the kernel
   may already have freed `fd` and another thread may have reused the exact integer, so a
   possible leak on an interrupted close is strictly preferable to closing an unrelated
   descriptor. Conversely, if a `BaseException` interrupts after ownership is marked closed or
   discarded (`_ClosingFD._closed = True`, `_owner_fd = None`, `_LIVE_TRANSIENT_LOCK_FDS.discard`,
   or an interrupted `LOCK_UN`) and *before* `os.close(fd)` is attempted (`attempted is False`),
   the integer cannot yet have been reused, so unwind `finally` backstops still perform the
   single `os.close(fd)` call (releasing both fd and flock at the OS level). Bounded `_FORK_LOCK`
   acquisitions (`_StoreFileLock.__enter__`, `_StoreFileLock._release_fd`,
   `VersionStore._ensure_owner_lock`, `FenceStore._ensure_owner_lock`) initialize locals before
   acquiring and use a double-guarded non-premature release (`if fork_acquired: fork_acquired =
   _FORK_LOCK.release()`) independent of fd cleanup so real post-acquire and pre-release
   eval-breaker interrupts (after `acquire()` stores `fork_acquired`, and across release
   backstops) do not strand `_FORK_LOCK`. `_PolicyCommitGuard.__enter__` guards
   acquire-through-publication (mutex acquisition, `_policy_inflight` increment, and
   `self._entered = True`) as one unwindable transaction, and `_PolicyCommitGuard.__exit__`
   guards teardown from bytecode offset 2 (first instruction after `RESUME`).
   `_StoreFileLock._release_fd` preserves explicit immediate-or-deferred fd ownership across
   every branch (closing under `_FORK_LOCK` when held or adding `fd` to
   `_DEFERRED_TRANSIENT_LOCK_FDS` when not held), all three `_release_fd` callers
   (`_StoreFileLock.__enter__` rollback, `_StoreFileLock._exit_backstop`, and
   `_StoreFileLock._exit_guarded` — with `_exit_guarded`'s backstop enclosing its disarm region)
   wrap the call in a caller-side `try/finally` defer backstop (adding `fd` via unbound
   `set.add(_DEFERRED_TRANSIENT_LOCK_FDS, fd)` if the closer is unattempted and `fd` is still
   live and not yet deferred, so even a CPython 3.11 signal at `_release_fd`'s function-entry
   `RESUME` eval-breaker defers the fd for drain on the next `_FORK_LOCK` entry), and
   `_drain_deferred_transient_fds_locked` keeps each queued `dfd` in
   `_DEFERRED_TRANSIENT_LOCK_FDS` until its `_OneShotCloser` is constructed and its protected
   `try/finally` is active. `_acquire_owner_lock` and `_StoreFileLock.__enter__` retain one
   persistent `_OneShotCloser` owner across inner and outer cleanup scopes without clearing `fd`
   before a close backstop exists. `VersionStore` and `FenceStore` retain their handle-owned
   `_owner_closer` (`_OneShotCloser`) across acquisition rollback, `close()`/`__del__()`, and
   fork-child cleanup, retiring `_owner_fd = None` before fallback disposal so a stale handle slot
   can never construct a fresh closer targeting a reused fd number. `_StoreFileLock.__exit__`,
   `_PolicyCommitGuard.__exit__`, and `_release_owner_lock_closer` use single-line
   `try: return ...` to place bytecode offset 2 (first body instruction after `RESUME`, with
   zero leading `NOP`) inside the exception table — covering line-1 / post-`RESUME` interrupts
   (with `_StoreFileLock.__exit__` reading live `self._*` fields in `_exit_backstop`), but
   **not** CPython 3.11's offset-0 `RESUME` eval-breaker before the `try:` table begins.
   **Residual async-signal window & trace-model distinction:** without C-level signal masking,
   pure Python retains irreducible async-signal boundaries — specifically: (1) CPython's
   offset-0 function-entry `RESUME` eval-breaker on top-level exit/release entrypoints
   (`_StoreFileLock.__exit__`, `_StoreSaveLock.__exit__`, `_PolicyCommitGuard.__exit__`, and
   `_release_owner_lock_closer` when called without an enclosing caller backstop; because Python's
   `with` statement never retries `__exit__`, a signal at `__exit__` `RESUME` escapes before
   offset 2 and can leave the fd/flock, admission lock, or commit lock held); (2) single-bytecode
   windows between a C `acquire()`/`release()`/`os.open()`/`_acquire_owner_lock()` return and its
   immediate `STORE_FAST`/`STORE_ATTR`; (3) between `self._attempted = True` and entering C
   `posix.close(fd)`; (4) between final attribute publication in `__enter__` and Python entering
   the `with` body; and (5) multiple nested async interrupts arriving inside successive `finally`
   backstops themselves. These boundaries cannot be closed further in pure Python; every
   resulting orphaned-lock outcome is strictly fail-closed and bounded (see §5 below).
   Separately, CPython delivers pending real signals ONLY at eval-breaker checks (function-entry
   `RESUME`, after a `CALL` returns, and at `JUMP_BACKWARD`), never on standalone `try:` header
   `NOP`s or normal-path `finally` header lines that have no exception-table entry and no
   eval-breaker check; synthetic line-tracer-only faults on `try:`/`finally` headers do not
   represent real signal windows (and close-out/audit tests must inject real signals only at
   reachable eval-breaker points or via opcode-level post-`CALL` / function-`call` tracing). Within a single process, each `GateVerifier` serializes its mutating non-stop
   operations (`retire_route()`, `submit()` for `open`/`widen`/`renew`/`retire` and uncontended
   two-key revokes, `reconcile()`, `recover_version_store()`, `complete_clear()`, and
   `observe_route()`) under a per-verifier `threading.Lock` (`_op_lock`)
   with a bounded acquire timeout (`_VERIFIER_OP_LOCK_TIMEOUT_SECONDS = 2.0 s`, refusing
   fail-closed with `"retire in progress"` / `"verifier operation in progress"` on timeout; for
   `complete_clear()`, returning `False`, logging a WARNING, and surfacing `"complete_clear:
   verifier operation in progress"` via `last_complete_clear_reason` without latching error
   fields) so concurrent threads sharing one `GateVerifier` handle cannot interleave
   retirement floor reads, proof saves, floor writes, readbacks/rollbacks, or cleanup.
   **Adapter concurrency & timeout contract (L7, B-07/B-15/B-28):** note that the `_op_lock`
   acquire timeout bounds waiting to acquire a held lock, not the wall time of an operation
   whose external head or public-record adapter blocks while holding `_op_lock`; Python cannot
   preempt a blocked adapter syscall, so **every head and public-record adapter MUST carry its
   own bounded network/RPC timeout**, and **every head adapter MUST tolerate concurrent
   `commit_one_key()` and `read()` calls** (for example an offline stop committing to the head
   while another thread reads the head).
   **Lock-free `mark_restored()` & fold ownership/commit point (M2, K-2):** `mark_restored()` NEVER
   acquires `_op_lock` and NEVER raises for contention. Global lock order is strictly acyclic:
   `GateVerifier._op_lock -> GateVerifier._stop_lock` (pure in-memory leaf, never held across
   disk/head/public/store-lock I/O) and `GateVerifier._op_lock -> _store_file_lock(main) ->
   _store_file_lock(journal) -> _FORK_LOCK`; `mark_restored()` takes ONLY `_stop_lock` (optional
   bounded fold) and `recover_version_store()` calls `self.mark_restored()` directly while
   holding `_op_lock` (preserving `_op_lock -> _stop_lock`). Pending-flag rule (K-2):
   `_restore_pending_all` / `_restore_pending_routes` / `_restore_pending_marks` are written
   atomically (under CPython 3.12 GIL) in `mark_restored()` or folded/cleared under `_stop_lock`
   AFTER updating `_reconcile_all_needed` / `_routes_needing_reconcile` and advancing
   `_restore_gen`, and `_route_needs_reconcile()` reads them lock-free FIRST (before
   `_routes_needing_reconcile` / `_reconcile_all_needed`), exactly like `_pending_stops`.
   `mark_restored()` validates `route_id`, appends an immutable mark entry to
   `_restore_pending_marks` and sets lock-free `_restore_pending_all` / `_restore_pending_routes`
   FIRST (immediately in force for `_route_needs_reconcile()` and `_memory_denial()`), and then
   attempts a bounded `_stop_lock` fold into `_reconcile_all_needed` / `_routes_needing_reconcile`
   (returning normally if `_stop_lock` is busy, with the pending mark preserving the freeze).
   `reconcile()` defines an explicit fold ownership and commit point: it folds pending marks at
   its initial `_stop_lock` region at the start of `_reconcile_locked()` (capturing
   `restore_gen_start`), and its final `_stop_lock` commit region re-folds and refuses whenever
   any pending mark exists or `_restore_gen` advanced since `restore_gen_start`, so no mark
   arriving after `reconcile()` began is ever erased.
   Authenticated one-key stops (`revoke` and `narrow`, plus
   contended two-key revokes when `_op_lock` is busy) NEVER acquire `_op_lock` and instead take
   a separate pure in-memory leaf `threading.Lock` (`_stop_lock`, bounded acquire
   `_STOP_LOCK_TIMEOUT_SECONDS = 2.0 s`) that is NEVER held across any filesystem/syscall
   (including `os.lstat`, `os.stat`, `open`, `os.replace`, `os.fsync`, or transitive properties
   such as `FenceStore.durability_uncertain`), disk I/O (`save_route`, `save_retired_proof`,
   `rollback_retired_proof`, `load_stop_journal`, `compact_stop_journal`), store locks,
   head/network/public reads, or `VersionStore` writes. **Every stop — both one-key stops and
   uncontended two-key revokes — enters the lock-free `_pending_stops` map BEFORE any head,
   public-record, version-store, or disk read (and before waiting on `_stop_lock`)**, so
   lock-free `authorize()` and `effective_scope()` refuse value acts at once even if adapters or
   syscalls stall; once checks complete, the stop upgrades under `_stop_lock` (inserting into
   `state.fence` or `state.top` BEFORE popping `_pending_stops`, leaving zero visibility gap)
   and persists outside `_stop_lock` to the main `FenceStore`, falling back to the crash-durable
   side stop journal (head commit runs outside `_stop_lock` and is deferred to `reconcile()`
   when `_op_lock` is held).
   **Final non-I/O decision re-check / linearization point (M1, K-6, K-8):** the optional
   `prechecked=True` shortcut is NOT used (removed / never added, K-6), so `_effective_scope()`
   always runs its freshness checks plus the final non-I/O re-check, and immediately before
   returning `Decision(True, "in scope")` in `authorize()` the verifier runs the final pure
   in-memory re-check (zero syscalls/I/O) in strict order: `_pending_stops`, then `state.fence`,
   then route / `state.top` / `state.two_key` identity, active top signers, and `_memory_denial()`
   (split from `_fence_fresh()`). Because writers install `state.fence` or `state.top` before
   popping `_pending_stops` (verified by a two-pause-point writer-order test, K-8: paused before
   `state.top = record` denies via `_pending_stops`, and paused between `state.top = record` and
   `_pending_stops.pop` already has `state.top` set and denies concurrently), and `mark_restored()`
   sets `_restore_pending_*` before folding, any `authorize()` or `effective_scope()` that returns
   after an acknowledged one-key stop, two-key revoke, narrower two-key open, retirement, or
   `mark_restored()` denies value acts.
   An authenticated stop is NEVER refused solely for lock contention:
   if `_stop_lock` is busy, `_submit_one_key()` and `_two_key_revoke()` leave the stop active in
   `_pending_stops` (consulted by `authorize()`, `effective_scope()`, `one_key_hashes()`, and
   `one_key_ids()`), return `Outcome(applied=True, ..., persisted=False)` with a distinct
   `'STOP NOT SAVED'` reason (including retry instructions) and `ERROR` log, and automatically
   drain and flush pending/unsaved stops on the next `_stop_lock` / stop / verifier opportunity
   (in addition to caller retry). **CPython 3.12 (GIL-only) note for lock-free `_pending_stops`
   and `_restore_pending_*`:**
   the lock-free `_pending_stops` map and `_restore_pending_*` fields, their fence/top-before-pop
   and fold-before-clear ordering versus pending-before-fence-before-top lock-free reads in
   `authorize()` / `effective_scope()` / `one_key_hashes()` / `one_key_ids()`, and unlocked
   dict/set snapshots rely on CPython's GIL (validated on CPython 3.12) and are **not guaranteed
   on free-threaded (CPython 3.13t+ `--disable-gil`) builds**, which would require explicit
   synchronization (e.g. a dedicated lightweight lock or atomic immutable snapshot) before
   deployment. Whenever a stop is active in memory (`applied=True`)
   but not yet persisted to the main `FenceStore` (`persisted=False`) — including a fresh two-key
   revoke whose stop is active and version raised while its `pending_clear` failed to save —
   `submit()` uses the distinct `'STOP NOT SAVED'` prefix (distinguishing stop durability from
   clearing-intent durability and logging at `ERROR` level when not durably saved), and an exact
   re-send of a fresh two-key revoke with an unsaved `pending_clear` verifies and retries
   persistence rather than returning `persisted=True` early; `'STOP NOT APPLIED'` is reserved
   strictly for true non-admission (`applied=False`). Transient `_stop_lock` or local
   save-admission contention returns `persisted=False` without latching a store-wide
   `_fence_error` (preserving concurrent `complete_clear` commit authority) and ALSO appends the
   stop to the crash-durable side stop journal (dedicated lock, never taking `_stop_lock`),
   while `_memory_denial()` refuses value acts store-wide across all routes for as long as ANY
   stop remains pending in `_pending_stops` or unsaved in `_unsaved_stop_routes` (close-out
   P1-01; exit acts and offline stops remain open, and sibling routes reopen automatically as
   soon as the unsaved stop persists cleanly; see §5). **Conditional healing of main-store stop
   save errors (L8, B-41c):** if a stop's main `FenceStore.save_route()` write fails with any
   non-local-busy `Exception` or `BaseException` (including external `store lock busy`, orphaned
   save-lock refusal, or an async `KeyboardInterrupt` inside `save_route` or its error handler),
   `_fence_error` latches store-wide across routes (strictly fail-closed while the stop remains
   active in memory and appends to the side stop journal); it heals conditionally at the next
   clean `_load_fence_store()` (during `reconcile()`, `submit()`, or `retire_route()`) ONLY when
   `_stop_seq` is unchanged across the reload and `_pending_stops` is empty.
   Each route maintains a monotonic clear generation counter (`_route_clear_gen`)
   bumped under `_stop_lock` at `complete_clear()` and named clears/reloads; every snapshot
   records its generation and `_persist_fence_snapshot_with_prune()` re-checks it both before
   calling `FenceStore.save_route()` and inside `save_route()` under `_store_file_lock`,
   dropping stale pre-clear snapshots so they can never resurrect cleared stops or
   `pending_clear` entries on disk (re-snapshotting fresh only when unspent stops remain active).
   **Two-key revoke fallback rule (S1 ADOPTED, K-3), L1 closed by deletion, legacy self-proof
   demotion (AMENDMENT-2 item 2), & unified supersession oracle (L2/L3/S13):** the contended
   two-key revoke upgrade path is DELETED (S1 adopted; L1 is closed by deletion because the
   contended-upgrade/self-spent code it relied on is removed, with the supersession case covered
   by the unified supersession oracle below). A two-key revoke that cannot take the normal path
   at once (verifier busy, stop lock busy, or version write failed) is kept as a plain stop; it
   clears nothing, ever; an exact re-send persists if unsaved and answers `"already in force:
   nothing changes (two-key revoke kept as a stop; it clears nothing)"`; to clear or retire,
   issue a fresh higher two-key record that names the listed stops AND this revoke's hash.
   Self-proofs are never accepted: `_is_valid_spent_proof_record()` requires explicit naming in
   `cleared_one_key_ids` by a two-key record whose `kind` is in `("open", "widen", "renew",
   "revoke")` (never `narrow` or `retire`, so S1 also closes L4, K-3). **Legacy stored
   self-proofs (AMENDMENT-2 item 2):** after S1 they can NEVER pass; on restart
   `FenceStore._parse_route_entry()` demotes any legacy self-spent true two-key revoke back into
   the active stop list (`fence`, fail-closed, never trusted as spent) until a fresh two-key
   record explicitly names its hash (while tampered/padded one-key or non-naming spent proofs
   still raise `GateRefused` and latch `_fence_error`). Whenever a route still holds a legacy
   self-spent proof that does not verify under the current pins, `FenceStore.save_route()`
   refuses every main-store rewrite of that route fail-closed (`save_route:
   unverified_legacy_proof`), keeping later stops active in memory and falling back to the
   side stop journal when writable (`persisted=False`; if the side journal also fails, the
   stop remains active in memory only with a `STOP NOT SAVED` warning until retried) until
   an operator repairs the store or restores valid pins; likewise, conflicting on-disk
   evidence in `spent_proofs`, `fence`, or `pending_clear` is never overwritten by cached
   memory data and raises a typed refusal (`save_route: conflicting_spent_proof` /
   `conflicting_fence_record` / `conflicting_pending_clear`) so disk evidence wins fail-closed;
   likewise, `compact_stop_journal()` treats a disk `fence` entry as a durable duplicate ONLY
   when its parsed `Record` equals the journal `Record` (including signatures) with
   equal-or-stronger `base_known`, preserving unmatched journal evidence even with the
   corruption latch set. Pin changes are serialized against in-flight submits, clears,
   retirements, reconciliations (including `_admit_head_stop()`), recoveries, fence-store saves,
   and reloads (`pins: pin_change_in_flight` typed refusal while any guarded operation is in
   flight, so neither record installation nor `_fence_error` clearing can race a pin change).
   Any failed or in-flight reload immediately invalidates cached spent-proof and legacy-proof
   save/compaction/retirement authority and coordinates revocation with the actual commit
   syscall (`os.replace` / `unlink` / in-memory commit under dedicated `_policy_commit_lock`,
   separate from strict in-memory leaf `_policy_lock` so a stalled disk commit can never delay
   unrelated stop admission or `pins.setter`, while direct `FenceStore` callers supplying
   revocable `authority_check` must also supply a `commit_guard` context manager for mutual
   exclusion or are refused fail-closed with `commit_guard_required`, and
   `_checked_commit_guard()` and all enclosing store/guard context managers (`_store_file_lock`,
   `_scoped_commit_guard`, `_always_revoked_commit_guard`, `_DeferredLockGuard`,
   `_policy_op_guard`, `_policy_commit_guard`, `_ClosingFD`, `_ClosingHandle`,
   `_TmpPathCleanup`, and store/verifier `__exit__`) are class-based
   so they never mutate propagating frozen exceptions or frozen `KeyboardInterrupt`/`SystemExit`
   subclasses (no generator `exc.__traceback__` assignment or `ExitStack` `__context__` write),
   release all locks and close file descriptors/handles/temp files cleanly (preserving the
   original failure as the main error when descriptor/stream/unlink/marker cleanup faults and
   attaching non-interrupt cleanup errors best-effort), and always re-raise any pre-yield revocation or commit syscall
   failure as the primary error regardless of a guard's `__exit__` return value or any
   non-interrupt exception raised by `__exit__` (attaching cleanup errors on a strictly
   best-effort basis via guarded `__cause__`/`__notes__`/wrapper field so frozen-dataclass or
   immutable exceptions never raise a secondary error or replace the primary failure, never
   demoting `KeyboardInterrupt`/`SystemExit`, cleaning `.tmp` and clearing clean `.uncertain` on
   pre-commit revocations or interrupts before `os.replace` while keeping `.uncertain` fail-closed
   after `os.replace`, setting `stale_out`, preserving syscall errno on journal failures,
   atomically bumping policy epoch and latching `_fence_error` before decrementing
   `_reload_inflight` on BOTH `Exception` and `BaseException` reload failures so an interrupted
   reload never restores stale pre-reload proof authority until a clean reload succeeds, and
   normalizing any post-commit `Exception` exit error—whether `_PolicyAuthorityRevoked` or
   non-revocation—into a plain `GateRefused`) so a suppressing or raising guard or enclosing lock
   can never mask a failed replace/unlink/commit, corrupt a clean store's uncertainty state, or
   lose revocation handling) so no checked
   save, journal compaction, or retirement proof write can commit after invalidation until a
   clean reload succeeds; after a valid pin rotation with no `_fence_error` latch,
   already-cleared ordinary `state.spent` proofs re-verify on demand outside `_stop_lock`
   against the current pins (with exact disk proof matching) so cleanup of already-cleared
   stops from the disk fence and side journal does not wait for a clean reload. Raw
   `retired_floor` reads (`retire_route()` idempotent convergence, pre-proof-save check,
   rollback readback, and `recover_version_store()`) retain every validated retirement
   observation monotonically before any subsequent read can fault while keeping raw equality
   checks, and confirmed `VersionStore.retire_head_floor()` writes in both `retire_route()` and
   `recover_version_store()` are cached immediately in memory independently of subsequent backup
   cleanup, rebind, or `_stop_lock` contention, so observed or confirmed retirements always
   suppress exact K-7 retries across store outages. For NEW clears (`submit`
   open/widen/renew/two-key revoke and `complete_clear`), two distinct ACTIVE confirmed gate keys
   A and B are strictly required (retired or unconfirmed keys rejected; an eligible spare may
   stand in for its slot, M3); historical spent proofs on reload are re-verified via
   `admitted_two_key_slot_of` (accepting active or mapped retired A/B, rejecting unconfirmed or
   ambiguous keys) plus explicit naming and live own-node readback. Across all entry points
   (normal `submit()`, contended `submit()`, and head reconciliation `_admit_head_stop()`), a
   single supersession oracle (`_superseded_two_key_revoke_outcome()`) answers
   `Outcome(False, "superseded by two-key record version N: not in force; to stop now send a
   one-key revoke or a fresh two-key revoke")` whenever a two-key revoke is already in
   `state.history` while `state.top` is a different record at a strictly higher version (or was
   cleared by name into `state.spent`), and never re-applies it. The shared suite
   `suite_shared.py` S13b/S13c is re-pinned as a declared acceptance change to this single
   truthful supersession oracle (old sha `5f39203592f964216d155333a942dd9e0b7664cf1fa16a99871694c9f83e2dcc`,
   new sha `ab972e9041843020a31759f4121d07f67792f27c67cfa3b2d4d301f3efb05b03`, seed `16097`).
   **Post-raise `_stop_lock` timeout convergence (L5/K-7 & L6):** in `submit()`
   (open/widen/renew), once `VersionStore.raise_to()` succeeds, the outcome is NEVER
   `applied=False` on either post-raise `_stop_lock` timeout path (K-7): if the first
   `_stop_lock` acquire times out, the verifier records the exact pending install `(digest,
   version)` and returns `Outcome(True, "submit: version N raised on disk, in-memory install
   deferred (stop lock busy); retry submit()", persisted=False)` (value acts stay refused
   fail-closed because `state.top.version < versions.highest`, named stops stay active in
   `state.fence`, different same-version records are refused as replay, and an exact retry
   converges cleanly); `state.top`/`top_signers`/`two_key`/`history` are installed inside that
   first `_stop_lock` region so a timeout on the optional second `_stop_lock` (memory-only
   `pending_clear` prune) returns `Outcome(True, ..., persisted=...)` cleanly without wedging
   the route. In `retire_route()` (L6, r1ak `gate_rv.py:6567-6574`, idempotent finish
   `6178-6200`), a busy `_stop_lock` at the post-landing in-memory finalization tail (after
   `VersionStore.retire_head_floor()` and any `clear_retired_proof_prev()` completed) does NOT
   latch store-wide `_fence_error` (unrelated sibling routes stay payable) and returns
   `Outcome(False, "retire_route: retirement recorded on disk (version N); in-memory finish
   skipped (stop lock busy); retry retire_route()", persisted=False)` so an exact retry installs
   `state.top` idempotently.
   **Host acceptance line (K-10, AMENDMENT-2 item 7):** executed by the designated host-run
   operator role via the ported host acceptance launcher (`HOSTRUN` with `HOSTRUN_GO=1`, one
   HIGH round on each target host — primary and secondary — x3), using the declared pinned
   `suite_shared.py` (seed `16097`; exact launcher command and pin hash kept in the private
   acceptance receipt), plus the full pytest suite. Before writing fence/retirement state or
   clearing reconcile flags, `reconcile()`, `complete_clear()`, `retire_route()`, and
   `submit()` read side-journal stops outside `_stop_lock`, take `_stop_lock` only for quick
   in-memory checks/snapshots, perform proof/fence I/O outside `_stop_lock` (under `_op_lock`;
   `retire_route()` also saves the route fresh before its durable `save_retired_proof()`
   active-stop check when cleared stops or completed clears exist), retake `_stop_lock` briefly
   after the write (rolling back the unlanded proof and refusing in `retire_route()`, preserving
   unnamed stops in `complete_clear()`, and refusing flag commit in `reconcile()` if a stop
   or newer restore mark arrived), and flush any unsaved/pending stops once store locks release.
   Lock order is
   strictly acyclic (`GateVerifier._op_lock -> GateVerifier._stop_lock` as a pure in-memory leaf,
   and `GateVerifier._op_lock -> _store_file_lock(main) -> _store_file_lock(journal) ->
   _FORK_LOCK`; `_stop_lock` and store locks are never nested). `authorize()` (including all six
   exit acts, which return immediately before any I/O), `effective_scope()`, and
   `close()`/`__del__()` never acquire `_op_lock` or `_stop_lock`;
   note that non-exit `authorize()` and `effective_scope()` calls still observe head/public
   watermarks, may monotonically persist head/public/recovery floors under `VersionStore`'s
   per-path file lock, and may latch `_floor_write_error` (never modifying retired-proof slots).
   Neither `_op_lock` nor `_stop_lock` is reset by `os.register_at_fork`: if a parent thread
   holds a lock at `os.fork()`, calls on an inherited verifier refuse after the bounded timeout
   while inherited file-backed stores independently reject child use; a forked child must always
   construct fresh store handles and a fresh `GateVerifier`.
4. **Stop side-journal probe/compaction error latch (P6) & lock coverage:** `FenceStore`
   holds main-store lock -> side-journal lock across both observation and `_write_raw()` commit
   (including when the side journal is initially absent) in `save_retired_proof()`,
   `compact_stop_journal()`, and when `save_route()` evaluates pending-clear pruning. If the
   side journal faults (including a >2 s lock timeout) during `save_route()`, pending-clear
   entries are conservatively preserved (nothing pruned) and the main-store stop write still
   persists (`persisted=True`) while `journal_probe_error` latches at `ERROR` level (using
   `errno` + basename only). Likewise, when `_persist_fence()` succeeds on the main
   `FenceStore` (`persisted=True`) but the subsequent side-journal existence probe or
   compaction fails, `GateVerifier` logs at `ERROR` level (basename + `errno` only) and latches
   `journal_probe_error`; `reconcile()` also checks both `fence_error` and `journal_probe_error`
   unconditionally before clearing reconcile flags and returns `Outcome(False, ...)` rather than
   reporting success while latched. While latched, value-raising acts across all routes,
   `retire_route()`, `complete_clear()`, and `pending_clear` pruning fail closed; all six exit
   acts and offline one-key stop admission stay open. Owner exit: resolve the underlying journal
   I/O fault and run `reconcile()` (or a clean reload), which clears the latch only after a clean
   `_load_fence_store()`. Destructive removal of active/journaled stop envelopes or guarding
   `pending_clear` entries requires explicit readback-verified clearing evidence:
   `compact_stop_journal(*, verified_spent_by_route=...)` and
   `save_retired_proof(record, *, verified_spent=...)` **require** explicit verified evidence
   (never trusting raw disk `spent`), and omitting `verified_spent` on `save_route()` grants
   zero destructive authority (`effective_spent = set()`) while retaining raw `spent` proofs on
   disk. Under the L8 append-only own-node trust boundary, store write APIs accept the
   verifier's readback-verified digest set while retaining the exact signed clearing proof
   records (`spent_proofs`) on disk and re-verifying every proof via own-node readback on reload
   and before settling any committed head stop.

## 3. Committed-Head Watermarks & Route Retirement (Option A)

1. **Global watermark enforcement (fail closed):** every verified committed-head snapshot
   monotonically advances durable per-route watermarks (`VersionStore.head_floors`) for every
   valid `(route_id, version > 0)` in `route_versions` in a single atomic write. Any later
   head snapshot that rolls back OR omits any active watermarked route refuses value-raising
   acts globally across all routes (immediately and across restarts). Exits and offline
   one-key stops stay open.
2. **Authenticated route retirement:** a route's active head watermark may be retired **ONLY**
   through a published two-key route-retirement record (`kind="retire"`, `signer_slot=None`,
   empty `scope.acts`, signed by both active confirmed gate keys A and B, published and read
   back from our own node's public record before it counts, with `version` strictly above
   `max(highest, local_top, recovery_floor, retired_floor)` and `>= max(observed_head_floor,
   observed_public_floor)`).
3. **Retirement guarantees:**
   - A route with any active or uncommitted one-key stop (local fence, uncommitted stops,
     unreadable fence store, or uncleared committed-head `fence_hashes`) **cannot** be retired
     (`active_stop_present` / `active_stop_check_unavailable`); operators must clear active
     stops via a published two-key record before retiring the route. Inside
     `FenceStore.save_retired_proof()`, the store re-verifies under main-store lock ->
     side-journal lock ordering (held through `_write_raw()` even when the journal is initially
     absent) that the route has no active/uncommitted stop, no `pending_clear`, and no unspent
     side-journal stop before writing the retirement proof. Because `retire_route()` does not
     hold `_stop_lock` across `save_retired_proof()` disk I/O, it retakes `_stop_lock` briefly
     after the proof save (before `VersionStore.retire_head_floor()`): if a same-route stop or
     `pending_clear` arrived during the proof write or `fsync`, `retire_route()` rolls back the
     unlanded proof, flushes the stop, and refuses (`active_stop_present` /
     `pending_clear_present`) without calling `retire_head_floor()`. **Design note (concurrent
     stop during `retire_head_floor()` write):** `_stop_lock` is intentionally not held across
     `VersionStore.retire_head_floor()` so emergency stops stay immediately responsive during
     floor writes. Consequently, a same-route stop admitted *after* the post-proof-save check
     while `retire_head_floor()` is in flight may coexist with a successful retirement; this
     state is strictly more restrictive (fail-closed) — the stop stands in memory and on disk,
     value acts remain refused, all six exit acts stay open, and `reconcile(None)` refuses while
     the retired route holds an active stop until cleared by an explicitly named, read-back
     verified two-key record. Before calling `save_retired_proof()`,
     `retire_route()` validates the on-disk retired floor from `VersionStore.retired_floor()`
     (refusing fail-closed with disk unchanged if the method is absent, unreadable,
     non-whole/negative, or already at or above the attempted version); whenever
     `save_retired_proof()` overwrites a distinct lower-version prior retirement proof, it
     persists that prior proof into `retired_proofs_prev[route_id]` in the same atomic write —
     when `min_backup_version` (the validated on-disk retired floor supplied by `retire_route()`)
     is provided, an eligible prior primary (`prev.version >= min_backup_version`) is backed up
     when no eligible backup exists and replaces any stale below-floor backup (or a stale
     below-floor backup is dropped when the prior primary is also below the floor); an unlanded
     above-floor backup (`existing_backup.version > min_backup_version`) is replaced when the
     prior primary is the landed proof (`min_backup_version > 0 and prev.version ==
     min_backup_version`), while an existing landed backup (`existing_backup.version ==
     min_backup_version`) is never overwritten by an unlanded prior primary (on a direct-store
     equal-floor tie where both `prev` and `existing_backup` are distinct records at
     `min_backup_version > 0`, `existing_backup` is kept and a WARNING is logged).
     `save_retired_proof()` refuses fail-closed (`conflicting_retired_proof`) if a distinct record
     with a different hash is already stored at the exact same version (exact same-hash retries
     remain idempotent no-ops; direct lower-version calls remain monotonic no-ops, and live
     `retire_route()` also refuses before save if a higher proof is already stored in primary,
     handling `conflicting_retired_proof` without latching `_fence_error`). **Operator note:** if
     a failed higher retirement leaves an unlanded higher primary in `retired_proofs` (for example
     after a readback fault), any subsequent lower-version `retire_route()` is deliberately
     refused fail-closed with `conflicting_retired_proof` (without latching `_fence_error`);
     ordinary `reconcile()` does not delete that stored primary (it only completes durability
     barriers and clears latched store errors) — operators converge by retrying the authentic
     higher retirement record or retiring a fresh strictly higher record (subject to normal head,
     public-record, readback, and durability checks). Because
     `VersionStore.retired_floor()` persists an integer version rather than a record hash,
     direct-store helpers identify a landed proof by version equality (`version == floor > 0`)
     alone; live `retire_route()` preserves exact landed-record identity per version by
     serializing concurrent calls on `_op_lock` and refusing conflicting same-version records.
     A floor-version landed proof (`version == on-disk retired_floor > 0`) occupying either
     `retired_proofs[route_id]` or `retired_proofs_prev[route_id]` is never deleted from both
     slots by `save_retired_proof()` or `rollback_retired_proof()` until a strictly higher
     retirement lands on `VersionStore`.
     `retired_proofs_prev` is a rollback slot only, is **never** read as
     retirement, admission, or recovery evidence, and may hold a stale entry after a crash between
     floor landing and cleanup. If `VersionStore.retire_head_floor()` subsequently fails,
     `retire_route()` re-reads the on-disk retired floor first: if the floor for the attempted
     version already landed on disk (for example a post-replace directory `fsync` error), it keeps
     the retired proof (and any existing `retired_proofs_prev` backup) fail-closed and advises
     `reconcile()` to complete the fsync barrier; if readback is unavailable or malformed, it
     likewise keeps the proof fail-closed and latches `_fence_error` with a distinct readback-error
     refusal. Retrying the exact same `retire_route(record)` after recovery converges idempotently
     once verified against the durable `FenceStore` exact-hash proof, or — when no `FenceStore` is
     configured — strictly against a file-backed on-disk `VersionStore` (`path is not None`)
     retired floor plus active `enforcer_set` public-highest check and own-node readback (without
     asserting exact record-hash identity in no-`FenceStore` mode); memory-only `VersionStore` and
     legacy `enforcer_set=None` modes fall through to the existing fail-closed `strictly above`
     refusal. Only when a validated whole retired floor confirms the floor for the attempted
     version did not land (`disk_ret_floor < record.version`) does `retire_route()` roll back the
     just-written proof (treating a proof as landed **only** when `min_restore_version > 0` and
     its version equals `min_restore_version` — as defence-in-depth for direct `FenceStore`
     callers, since live `retire_route()` rolls back only its just-written strictly above-floor
     proof, never removing or overwriting a landed primary with a below-floor or equal-floor
     candidate where `cur` wins any equal-floor tie, and whenever an eligible strictly above-floor
     `> min_restore_version` `previous` or durable backup is restored over a landed primary,
     preserving the displaced landed primary in `retired_proofs_prev[route_id]` in the same
     atomic write — and for any non-landed primary, including `cur.version < min_restore_version`,
     restoring any explicit `previous` or durable `retired_proofs_prev[route_id]` backup in the
     same atomic write **only** if its version is `>=` `min_restore_version` when supplied by the
     caller, keeping any landed `retired_proofs_prev[route_id]` backup intact when restoring an
     unlanded strictly above-floor `previous`, on a direct-call equal-floor tie with an unlanded
     primary letting the caller's explicit equal-floor `previous` take primary and popping a
     different equal-floor backup so an at-floor proof remains in primary, falling back to an
     eligible durable backup when an explicit `previous` is stale, never writing back a prior copy
     of the same record, validating any explicit `previous` record identically to
     `save_retired_proof()`, dropping stale below-floor backups with a warning while keeping the
     current primary whenever `min_restore_version > 0` and no eligible restore candidate exists,
     removing an unlanded primary when `min_restore_version` is `0` or `None` and no candidate
     exists, preserving legacy restore/pop semantics when `min_restore_version is None`, and
     latching `_fence_error` if rollback also fails), returning `Outcome(False, ..., persisted=False)`. Note that when
     rollback retains an unlanded above-floor primary in `retired_proofs`, `recover_version_store()`
     raises `effective_retired_floors` from every authenticated primary retirement proof whose
     version exceeds the durable retired floor; a retained unlanded primary may therefore act as a
     stricter (fail-closed) anti-downgrade floor during recovery (omission from the committed head
     still requires separate verification through `verified_retired_proofs`, and re-introduction
     below the effective floor refuses). After `VersionStore.retire_head_floor()`
     succeeds (or idempotent convergence completes), `retire_route()` attempts to clear
     `retired_proofs_prev[route_id]`; if cleanup fails, `_fence_error` is latched and `retire_route()`
     returns `Outcome(False, ..., persisted=False)` while keeping the landed floor and proof
     intact: a pre-replace cleanup fault retains the backup and heals via a direct `retire_route()`
     retry, whereas a post-replace parent-directory `fsync` fault may leave the backup already
     absent in the visible file while `FenceStore.durability_uncertain` requires an fsync barrier
     (for example `reconcile()` / `ensure_durable()`) before retrying `retire_route()`.
   - Until a valid published two-key retirement record is applied via `retire_route()` or
     `submit()`, dropping or omitting a watermarked route continues to refuse globally.
   - Retirement removes **ONLY** that route's active entry from `head_floors`, never lowers
     or removes any sibling route's watermark, and persists `retired_floors[route_id]` plus
     the raised `versions[route_id]` atomically across restarts.
   - A retired route's value acts remain refused (`effective_scope` is `None`; exits stay open).
   - Retirement can **NEVER** be used to re-admit a lower version of the same route id:
     any head snapshot re-introducing the route below `retired_floors[route_id]` is refused,
     and `submit()` refuses any open/widen/renew at or below `retired_floors[route_id]`.

## 4. Crash-Persistent Durability Barriers & Recovery Hygiene

1. **Crash-persistent `durability_uncertain`:** both `VersionStore` and `FenceStore` persist
   a same-directory `.uncertain` marker across write failures (including post-replace
   parent-directory `fsync` failures) and reloads. The flag is cleared ONLY after a real
   file + parent-directory `fsync` barrier succeeds (`ensure_durable()`, `_flush_pending_floors()`,
   or a subsequent full atomic write). While either store is `durability_uncertain`, value
   acts fail closed.
2. **Flush symmetry:** `_flush_pending_floors()` verifies and runs durability barriers for
   BOTH `VersionStore` and `FenceStore` before clearing `_floor_write_error`.
3. **Malformed `route_versions` entries during recovery:** `recover_version_store()` skips
   and logs unrelated malformed `route_versions` entries (never accepting them into floors
   or snapshot sets) while still failing closed on malformed entries for the target route,
   intact fence routes, or active watermarked routes. If post-rebind `submit()` refuses a
   malformed snapshot, reconcile remains required and the caller can retry `submit()` +
   `reconcile()` cleanly once the head is healthy.

## 5. Save-Lock, Store-Wide Unsaved-Stop Hold & Bounded Lock Lifecycle (Close-Out)

Because pure Python retains irreducible async-signal boundaries (see §2 "Residual async-signal
window"), any lock can in principle be orphaned by an async signal at an entry/exit boundary.
The close-out contract enforces fail-closed consequences and bounded waits across every lock:

1. **Store-wide unsaved-stop hold (P1-01, CO-M1 class fix):** `_memory_denial(route_id)`
   checks per-route `_pending_for_route(route_id)` FIRST (preserving per-route `"pending"` denial
   wording), immediately thereafter store-wide `_pending_stops` (`_has_any_pending_stop()`), then
   the store-wide unsaved predicate `_has_any_unsaved_stop()` (item 8): `_unsaved_stop_routes`
   OR any route whose `uncommitted_stops` holds a digest that is neither spent nor in
   `persisted_stops`. Whenever ANY stop on ANY route is pending, unsaved on the main `FenceStore`,
   or uncommitted WITHOUT a main-store durability witness — LIVE or after a restart — value acts
   are refused across ALL routes without latching `_fence_error`. Exit acts and offline one-key
   stops stay open. The hold lifts only when the stop is actually persisted to the main
   `FenceStore` (the next `_flush_unsaved_stops()` / `reconcile()` / `submit()` does this); sibling
   routes then reopen automatically without operator intervention. A stop that IS in the main
   store but not yet reflected in the committed head keeps its documented ROUTE-LOCAL hold only
   (no new wrong refusal).
2. **Durability-mark ordering & re-send durability witness (P1-02):** whenever a stop enters
   `state.fence` (in `_submit_one_key()` and `_drain_pending_stops_under_stop_lock()`),
   durability marks (`_unsaved_stop_routes`, `state.uncommitted_stops`, and sequence counters)
   are updated BEFORE inserting into `state.fence`, and `_pending_stops.pop(key, None)` runs
   LAST. In addition, `_RouteState.persisted_stops` records stop digests ONLY after a clean
   `FenceStore.save_route()` return or main-store `_load_fence_store()` load (never from
   journal-only entries). On duplicate re-send, `_submit_one_key()` refuses to take the
   `already_clean_duplicate` (`persisted=True`) fast path unless the digest is in
   `state.persisted_stops` (and neither uncommitted, unsaved, nor durability-uncertain),
   ensuring an interrupted first submit can never cause a re-send to report `persisted=True`
   without the stop on disk.
3. **Owner-recorded `_StoreSaveLock`, typed local-busy exemption & shared deadline
   (P1-03, P1-07, P1-08):** `FenceStore` serializes same-instance main-store saves under
   `_StoreSaveLock`, backed by a `threading.RLock` (`FenceStore._save_admission`) as the single
   atomic ownership record (no separate `_held` flag):
   - **Shared deadline (P1-08):** `_StoreSaveLock.__enter__` computes ONE deadline
     `time.monotonic() + STORE_LOCK_TIMEOUT_SECONDS` and passes the remaining budget to both
     `_save_admission.acquire(timeout=...)` and `_store_file_lock(..., timeout=...)`, keeping
     total wait bounded to ~2.0 s instead of ~4.0 s.
   - **Typed local-busy exemption (P1-07):** a cross-thread admission timeout raises the typed
     subclass `_StoreSaveLockLocalBusy("store lock local busy")`. `_persist_fence_snapshot_with_prune()`
     matches ONLY `isinstance(exc, _StoreSaveLockLocalBusy)` (never string-matching `str(exc)`),
     so an unrelated `GateRefused("store lock local busy")` or any external/orphan error always
     latches `_fence_error`. The exemption spares commit authority only (it can no longer open
     sibling value acts because of P1-01).
   - **Non-exempt same-thread orphan/re-entry refusal (P1-03):** if `_save_admission._is_owned()`
     is already True on `__enter__`, `_StoreSaveLock` raises non-exempt
     `GateRefused("store save lock orphaned")` without re-entering or releasing the existing
     hold, latching `_fence_error`.
   - **Release-before-clear & owner-checked backstop (P1-03):** `_StoreSaveLock.__exit__` never
     unpublishes `self._file_lock` before delegating and uses single-line `try: return ...` to
     protect post-`RESUME` teardown. `_release_all()` acts ONLY when `_save_admission._is_owned()`
     is True (so an interrupted cross-thread waiter can never release another thread's admission),
     exits `self._file_lock` FIRST, clears `self._file_lock = None` only AFTER `__exit__`
     returns, and releases `_save_admission` LAST.
4. **Bounded `_policy_commit_lock` waits (P1-04, N-02):** both `_PolicyCommitGuard.__enter__`
   and `_PolicyOpGuard.__enter__(reload=True)` acquire `_policy_commit_lock` with
   `timeout=STORE_LOCK_TIMEOUT_SECONDS` (never blocking unboundedly). A commit-guard timeout
   raises `_PolicyAuthorityRevoked("policy commit lock busy")` and releases `_StoreSaveLock`
   cleanly; a reload timeout raises `GateRefused("policy commit lock busy")`, which
   `_load_fence_store()` catches and latches into `_fence_error` with an epoch bump so
   `reconcile()`, `retire_route()`, `complete_clear()`, and `submit()` fail closed within the
   bounded timeout.
5. **Bounded `close()` on orphaned `_FORK_LOCK` (GPT-N1):** `VersionStore.close()`,
   `FenceStore.close()`, and `GateVerifier.close()` set `_closed = True` and clear
   `_attached_verifier` immediately, then acquire `_FORK_LOCK` under a single shared
   `STORE_LOCK_TIMEOUT_SECONDS` deadline (via thread-local deadline sharing in
   `GateVerifier.close()`). If `_FORK_LOCK` is orphaned by another thread, `close()` leaves the
   owner slot untouched (never racing `os.fork()`), logs at `ERROR`, latches `_fence_error` on
   `GateVerifier.close()`, and raises `GateRefused("store close failed: _FORK_LOCK busy")` within
   its deadline instead of hanging. `__del__()` uses a short bounded non-raising timeout so GC
   never stalls.
6. **`BaseException`/`finally` latch on `save_route` (P1-06):**
   `_persist_fence_snapshot_with_prune()` wraps `save_route()` so any non-`_StoreSaveLockLocalBusy`
   failure — including `KeyboardInterrupt`, `SystemExit`, or an interrupt inside the error
   handler before `_latch_fence_error()` runs — latches `_fence_error` in `finally` before
   re-raising the original `BaseException` (storing only a formatted error string so no frame
   reference cycle retains handles across `del`).
7. **Documented fail-closed orphan outcomes (P1-12, N-03):**
   - **Orphaned `_stop_lock` (P1-05, N-03):** subsequent stops enter lock-free `_pending_stops`,
     append to the crash-durable side stop journal (dedicated lock), and return
     `Outcome(applied=True, persisted=False, reason="STOP NOT SAVED: ...")`; P1-01 freezes
     value acts store-wide while exit acts and offline stops remain open. The restart rebuilds the
     journal-only stop into `fence` + `uncommitted_stops` THROUGH `_note_unsaved_stop()` (item 8),
     so the store-wide hold SURVIVES the restart and ends only when the stop is persisted to the
     main `FenceStore` (CO-M1: previously the hold silently ended at the restart).
   - **Orphaned `_StoreSaveLock` (offset-0 `__exit__` `RESUME`):** any unsaved stop freezes
     value acts store-wide via P1-01; same-thread retry raises non-exempt `"store save lock
     orphaned"` and latches `_fence_error`; cross-thread contenders fail within the bounded
     deadline. Restart required to recover the orphaned lock.
   - **Orphaned `_PolicyOpGuard` counters (`_policy_inflight` / `_reload_inflight` > 0):**
     commit authority stays permanently revoked and pin changes refuse fail-closed until restart.
   - **Orphaned `_FORK_LOCK`:** store file locks and `close()` fail closed within the bounded
     deadline (`"store lock busy"` / `"store close failed: _FORK_LOCK busy"`); `os.fork()` from
     another thread via `_at_fork_before` would block (fork is not on the stop or pay path).
   - **Orphaned `_op_lock`:** mutating non-stop operations refuse fail-closed within
     `_VERIFIER_OP_LOCK_TIMEOUT_SECONDS` (`"verifier operation in progress"`); stops, exits,
     and `mark_restored()` do not take `_op_lock`.
8. **One rule, one helper — unsaved-stop recording (CO-M1 class fix, 2026-12-29):** the class
   F-A → RA-M1 → RA2-M1 → RA3-M1 → CO-M1 shared one shape: a producer recorded "a stop is active
   in memory but not persisted" in one structure while the denial path read another. The rule is
   now stated once and enforced structurally: **any unsaved/uncommitted stop anywhere ⇒ store-wide
   refusal of value acts**, live and after reload.
   - **Producer contract — `GateVerifier._note_unsaved_stop(route_id, digest, *, track=True)`:**
     the ONLY writer of `_unsaved_stop_routes.add` and `uncommitted_stops.add` for unsaved stops.
     Call it ONLY while holding `_stop_lock` (pure in-memory, zero I/O, never raises). It flags
     the route store-wide unsaved (`_unsaved_stop_routes`, the set `_flush_unsaved_stops()`
     persists and clears only after a confirmed `save_route()`; no-op when no `FenceStore` is
     configured) and marks `digest` in the route's `uncommitted_stops` unless `track=False` (the
     caller does not track head commits: the stop is complete once saved to main) or the digest is
     spent. The caller still installs the stop into `state.fence` and bumps `_stop_seq` /
     `_route_stop_seq`. Callers: `_drain_pending_stops_under_stop_lock`,
     `_merge_journal_stops_under_stop_lock`, the journal merge in `_load_fence_store_guarded`
     (journal-only = not in the loaded main fence), `_persist_stop_snapshot_outside_stop_lock`
     (failed main save, incl. the post-head-commit re-save) and every `_submit_one_key` install /
     re-persist branch. Sanctioned direct writes: reload marking `uncommitted_stops` bits that came
     FROM the main store; reconcile's head-reflection bookkeeping for stops already in main;
     `complete_clear` re-flagging a route whose stop sequence changed during its own save (a
     digest-less re-persist hint). `tests/test_core_com1_class_fix.py` guards this by source scan.
   - **Reader contract — `GateVerifier._has_any_unsaved_stop()`:** lock-free, zero I/O. True iff
     `_unsaved_stop_routes` is non-empty, OR (FenceStore configured) some route's
     `uncommitted_stops` carries a digest that is neither in `spent` nor in `persisted_stops` (the
     P1-02 durability witness, set only by a clean `save_route()` or a main-store load, never by a
     journal-only entry). Reading the witness directly means a stop rebuilt from the side journal
     on reload — or any future producer that forgets the helper — still freezes value acts
     store-wide. `_memory_denial()` uses this predicate (item 1).
   - **Heal:** `_flush_unsaved_stops()` persists every flagged route; the route is unflagged only
     after a confirmed save (sequence-guarded), which also adds the digest to `persisted_stops`.
     A journal-only stop therefore heals exactly once it reaches the main `FenceStore`; compaction
     may then drop the journal entry because the stop is in main (never because of raw unverified
     `spent`).
