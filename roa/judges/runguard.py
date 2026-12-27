"""Run-wide spend guard (judges v9 audit V8 review H2; v10 audit V9; v11 audit V10: a HARD cap on billed spend).

A test run (for example the testnet 615 judge-attack run) may use more than one SpendLedger
(MAIN and DRAIN) plus metered outside calls made without a ledger (the P0 canary). This guard
is ONE shared stop over all of them, enforced in code before a paid call leaves.

v11 (audit V10 review H1 / review H1 / review M1 / review INFO-1): the admission rule bounds BILLED spend
in aggregate, not one reservation:

    settled + overbill_pct/100 * SUM(open worst cases) + new call's (overbill_pct/100 * worst)
            + headroom_microusd  <=  hard_microusd

    overbill_pct       every open reservation is counted at overbill_pct percent of its worst case
                       (the Runner requires >= 200: each in-flight call may bill up to twice its
                       reservation and the total still fits);
    headroom_microusd  one more fixed margin kept free on every admission (the Runner requires
                       hard - abort, so the band between the abort line and the hard line is never
                       admitted: a single call billing up to that band above its counted share
                       still leaves billed spend <= hard);
    abort_microusd     once committed spend (settled + counted open) reaches this line the run is
                       ABORTED: the latch is sticky, PERSISTED and every later paid dispatch is refused.
                       Any settle above its reservation latches the abort at once.

What the code guarantees WITHOUT any assumption about how much a provider over-bills (v12, audit
V11 review H1 / review H1 / review M1 / review INFO-1 / review INFO-1):
    (a) admission: a call leaves only while settled + overbill_pct/100 * SUM(open worst) + its own
        counted share + headroom <= hard (and the abort latch is not set);
    (b) settle: the settle that records a charge above its reservation, or that takes billed (or
        committed) spend above the hard line, sets the persisted abort latch IN THE SAME transaction
        that records the charge, so no later reserve can admit another send;
    (c) the calls already in flight at that moment are the only spend that can still arrive. Their
        charges are recorded as billed (never clipped), the run stays aborted.
So billed <= hard holds whenever the in-flight over-bills above overbill_pct of their worst cases sum
to <= headroom (USD 2 on the 615 run); beyond that the code stops every further send at once but
cannot un-bill a charge that already happened. RESIDUAL (documented, accepted by the owner): the outer
stop for that case is provider-side: every ROA judge key is capped at USD 10/day by the owner on the
provider account (FIX-JUDGES-V12, open items).

v13 (audit V12 review H1 / review H1 / review H1 / review H1): the HARD aggregate ceiling is stated on the
MAXIMUM POSSIBLE BILL of each call, not on a 2x guess:

    worst_microusd of every reservation = the call's maximum possible bill = (prompt bytes + framing
    margin) x input price + max_out_tokens x output price, rounded up (families.worst_case_microusd:
    a token covers at least one byte; the request carries max_out_tokens as the provider's output cap).

    admission (require_bounded=True, the 615 run and every market-wired gateway):
        billed (settled + ledger base) + SUM(open reservations at their maximum bill) + this call's
        maximum bill  <=  hard                                            (the "run-max-bill" check)
    and, as before, the counted-share rule with headroom (stricter on the 615 run: <= abort line).

    A call whose maximum bill cannot be bounded (no price, worst <= 0) is REFUSED before dispatch
    ("unbounded-call"). A settle above the reservation (a bill above the call's own maximum), or a
    reported output above max_out_tokens (bound_broken), latches the abort IN THE SAME transaction.
    No admitted request may START after the latch: start(call_id) is the dispatch gate, called right
    before the HTTP request; it refuses (and releases) a reserved call once the latch is set.
    (v15 wording, audit V14 review M2: start() and recheck() are checks under the guard lock, not an atomic
    step with the send; see the v15 note on the gates below.)

So, as long as each provider bills no more than its own published price for the tokens it was allowed
to process, billed <= hard holds UNCONDITIONALLY for every interleaving. The ONLY residual is a
provider billing above its own maximum (price changed after signing, hidden tokens beyond max_tokens,
a billing error): that call is recorded unclipped, the run latches at once and nothing more starts.
The owner's USD 10/day caps on every ROA judge key are the outer stop for that residual.

v14 (audit V13): the BILLED ceiling. A guard denial (run-hard-cap, run-max-bill, unbounded-call) latches
the abort in the same committed transaction: the run is STOPPED, every later send is refused (cheaper
seats included) and the runner ends STOP (exit 3). A settle that takes billed above hard, or any bill above
the call's own published maximum (its reservation), latches at once. With every provider billing within its
published per-call maximum, billed <= hard holds for every interleaving. RESIDUAL (documented): a provider
billing ABOVE its own published maximum is recorded unclipped (billed - hard <= that provider's excess over
its maximum); the outer stop is the owner's USD 10/day cap on each ROA judge key. recheck(call_id) re-reads
the latch as the last re-check before the HTTP send (adapters call it through JudgeCall.gate).

v15 note on the gates (audit V14 review M2; INFO for the other seats): what start() and recheck() are and are
not. Both read the persisted latch under the guard lock and give the lock back BEFORE the HTTP library
builds and writes the request. recheck() is therefore the LAST RE-CHECK before the send, not an atomic step
with it: a latch that another thread commits after the re-check returned and before the bytes leave does
not stop that one request. Nothing is lost in the money bound: that request was admitted, it is counted at
its maximum bill, and the ceiling arithmetic above already includes every admitted call. The serial 615
run has no second sender. Socket-level atomicity is not claimed anywhere in this package.

v13 (audit V12 review H2 / review H2 / review M2 / review H2): ONE run id = ONE guard file. A new guard file
gets a random guard_uid; with a run_id it also writes a registry file (v14: in ONE host-wide folder,
roa-run-<sha(run_id)>.id, created exclusively). A FRESH guard file (or one at another path) naming a
run id already registered is refused; ledgers are bound to (run id, guard_uid), so a replacement guard
can never take over a run's ledgers and P0 spend + the latch survive in the one guard file.

v15 (audit V14 review M1 / review M1 / review M1 / review L1 / review L3): the registry folder is ONE FIXED
path of the host (RUN_REGISTRY_DIR = /var/lib/roa/run-registry). No environment variable and no HOME decide
it. The folder must be a plain folder (no link on the way), owned by the account that runs the guard, mode
exactly 0700; anything else is refused. A new entry counts only after the folder itself was synced to disk
(a failed folder sync refuses the run). Entries of older versions (v13: .roa-run-<sha>.id beside the guard
file; v14: <account home>/.roa/run-registry) are read, never written: an old entry of THIS guard file (same
path, same guard_uid) is carried over into the fixed folder, any other old entry for the run id is refused.
A v14 registry that lived somewhere else ($ROA_RUN_REGISTRY_DIR, another HOME) cannot be found: the runbook
requires fresh run ids on the first v15 run.

Persistence (state_path): ONE SQLite file is the write-ahead record of the run. The spend ledgers
settle the guard FIRST (inside their own open transaction) and commit their row second, so a crash
between the two leaves the actual charge and any abort latch in the guard; at attach the guard
re-applies its settled amounts to ledger rows left open (v11, audit V10 review H2 / review H2). A
single-writer lease (an exclusive lock on <state_path>.lock, held until close) refuses a second
process or a second guard object on the same run (v11, review L3: no concurrent crash recovery).
Calls left open by a crash are counted at overbill_pct of their worst case (assume billed). Limits:
a restart may tighten them and the tighter values are persisted; it may never loosen them.
It holds no key and no text; it only counts micro-dollars.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

try:  # POSIX only (the judging hosts are Linux)
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]
try:  # POSIX only: the account database (the v14 registry default lived under the account's home)
    import pwd
except ImportError:  # pragma: no cover
    pwd = None  # type: ignore[assignment]

MICRO = 1_000_000
#: testnet 615 judge-attack run (PLAN-615-JUDGE-ATTACK.md): hard ceiling USD 10, abort at USD 8.
HARD_615_MICROUSD = 10 * MICRO
ABORT_615_MICROUSD = 8 * MICRO
#: v11: the 615 run counts each open reservation at >= 2x its worst case.
MIN_OVERBILL_PCT_615 = 200
#: v15 (audit V14 D1): the ONE run-id registry folder of this host (one run id = one guard file, in ANY
#: directory, from ANY shell). A fixed path: no environment variable and no HOME decide it.
RUN_REGISTRY_DIR = "/var/lib/roa/run-registry"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS run (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    worst_microusd INTEGER NOT NULL,
    booked_microusd INTEGER,
    state TEXT NOT NULL CHECK (state IN ('open', 'settled', 'released')),
    at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledgers (label TEXT PRIMARY KEY, base_microusd INTEGER NOT NULL, at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, at_utc TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ledger_files (label TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS recovered (call_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS started (call_id TEXT PRIMARY KEY, at_utc TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RunAborted(RuntimeError):
    """The run-wide stop refused a paid call. kind says why:
        run-aborted     the abort latch is set (at reserve, at start, or at the re-check before the send);
        run-hard-cap    this reservation's counted share + headroom would pass the hard line;
        run-max-bill    billed + every open maximum bill + this call's maximum bill would pass the hard line;
        unbounded-call  the call has no maximum bill above 0 (require_bounded).
    v14: each of the last three SETS the latch in the same transaction, so every later call is 'run-aborted'.
    It is a run STOP, not a spend-cap vacancy: it is not a budget.CapExceeded and is never turned into one."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


class RunStateInUse(RuntimeError):
    """v11: another process (or guard object) holds this run's state file."""


def _whole(name: str, value: Any, *, zero_ok: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or (value == 0 and not zero_ok):
        raise ValueError(f"{name} must be a whole number {'0 or more' if zero_ok else 'above 0'}")
    return value


class _Tx:
    def __init__(self, guard: "RunGuard"):
        self.g = guard

    def __enter__(self) -> None:
        self.g._lock.acquire()
        try:
            self.g._db.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.g._lock.release()
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            self.g._db.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.g._lock.release()
        return False


class RunGuard:
    #: v15: the registry folder. Tests point this class constant at a folder of their own (tests/conftest.py);
    #: at run time nothing reads an environment variable or HOME for it.
    REGISTRY_DIR = RUN_REGISTRY_DIR
    #: v15: the folders where v14 kept registry files (read only). None = the v14 default of this account:
    #: <account home>/.roa/run-registry, the home taken from the account database, never from $HOME.
    LEGACY_REGISTRY_DIRS: "tuple[str, ...] | None" = None

    def __init__(
        self,
        hard_microusd: int = HARD_615_MICROUSD,
        abort_microusd: int = ABORT_615_MICROUSD,
        *,
        headroom_microusd: int = 0,
        overbill_pct: int = 100,
        state_path: str | None = None,
        run_id: str | None = None,
        require_bounded: bool = False,
    ):
        self.hard_microusd = _whole("hard_microusd", hard_microusd)
        self.abort_microusd = _whole("abort_microusd", abort_microusd)
        self.headroom_microusd = _whole("headroom_microusd", headroom_microusd, zero_ok=True)
        self.overbill_pct = _whole("overbill_pct", overbill_pct)
        if self.overbill_pct < 100:
            raise ValueError("overbill_pct is at least 100 (an open call counts at least its worst case)")
        if abort_microusd > hard_microusd:
            raise ValueError("abort_microusd must be at or below hard_microusd")
        if headroom_microusd and abort_microusd + headroom_microusd > hard_microusd:
            raise ValueError("abort_microusd + headroom_microusd must fit under hard_microusd")
        if state_path is not None and (not str(state_path).strip() or str(state_path).strip() == ":memory:"):
            raise ValueError("state_path is a file on disk (':memory:' is not a persisted run)")
        if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
            raise ValueError("run_id is a non-empty text")
        self.state_path = state_path
        #: v13: every reservation must carry a maximum bill above 0 (unbounded calls refused)
        self.require_bounded = bool(require_bounded)
        self._lease = None
        self._ledger_leases: list[Any] = []
        if state_path:
            self._lease = self._take_lease(state_path)
            if run_id is not None:
                try:
                    self._precheck_registry(state_path, run_id)  # v13: before any file of a fresh guard is made
                except BaseException:
                    self._release_lease()
                    raise
        self._lock = threading.RLock()
        try:
            self._db = sqlite3.connect(state_path or ":memory:", isolation_level=None, check_same_thread=False, timeout=30.0)
            self._db.execute("PRAGMA busy_timeout = 30000")
            if state_path:
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.execute("PRAGMA synchronous = FULL")
            self._db.executescript(_SCHEMA)
            self._caps_total = 0
            self._ledgers: list[Any] = []  # v12 (review F-2): strong references, never id() of a dead object
            with self._tx():
                self._load_limits()
                self.run_key = self._bind_run(run_id)
                self.guard_uid = self._guard_uid()
                # crash recovery: an open call of a previous process is counted at its counted share
                # (overbill_pct of its worst case: "assume billed"); the persisted latch is kept as is
                opened = self._db.execute("SELECT COUNT(*) FROM calls WHERE state = 'open'").fetchone()[0]
                if opened:
                    # v12 (audit V11 review M1): remembered, so attach() books these ledger rows at their
                    # worst case (close_stale) instead of treating the 2x crash count as a provider charge
                    self._db.execute("INSERT OR IGNORE INTO recovered (call_id) SELECT call_id FROM calls WHERE state = 'open'")
                    self._db.execute(
                        "UPDATE calls SET state = 'settled', booked_microusd = (worst_microusd * ? + 99) / 100 WHERE state = 'open'",
                        (self.overbill_pct,),
                    )
                    self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'crash-recovery', ?)",
                                     (_now(), f"{opened} open call(s) of an earlier process counted at {self.overbill_pct}% of worst"))
                self._latch_if_needed()
            if state_path and run_id is not None:
                self._register(run_id)
        except BaseException:
            self._release_lease()
            raise

    def _guard_uid(self) -> str:
        row = self._db.execute("SELECT v FROM run WHERE k = 'guard_uid'").fetchone()
        if row is None:
            uid = uuid.uuid4().hex
            self._db.execute("INSERT INTO run (k, v) VALUES ('guard_uid', ?)", (uid,))
            return uid
        return str(row[0])

    @staticmethod
    def _sync_folder(folder: str) -> None:
        """v15 (audit V14 review M1 / review M1): the folder entry must reach the disk; a failed sync is a refusal,
        never a silent pass (v14 swallowed the error)."""
        try:
            dfd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            raise RunStateInUse("the run registry folder could not be synced to disk (refused)") from None

    @classmethod
    def registry_dir(cls) -> str:
        """v15 (audit V14 review M1 / review M1 / review M1 / review L1 / review L3): ONE run-id registry for the
        whole host at ONE FIXED path (REGISTRY_DIR), independent of the guard file's directory, of HOME and
        of every environment variable. Made 0700 when missing. It must be a plain folder with no link on the
        way, owned by the account that runs the guard, mode exactly 0700: anything else is refused."""
        folder = cls.REGISTRY_DIR
        if not isinstance(folder, str) or not os.path.isabs(folder) or os.path.normpath(folder) != folder:
            raise RunStateInUse("the run registry folder must be one fixed absolute path (refused)")
        made = False
        new_folders: list[str] = []  # every folder on the way that this call makes, the registry folder last
        try:
            probe = os.path.dirname(folder)
            while not os.path.lexists(probe):
                new_folders.insert(0, probe)
                probe = os.path.dirname(probe)
            os.makedirs(os.path.dirname(folder), exist_ok=True)
            try:
                os.mkdir(folder, 0o700)
                made = True
                new_folders.append(folder)
            except FileExistsError:
                pass
            if made:
                os.chmod(folder, 0o700)  # an odd umask can only take bits away
            info = os.lstat(folder)
            through_link = os.path.realpath(folder) != folder
        except OSError:
            raise RunStateInUse("the run registry folder cannot be made or read (refused)") from None
        if through_link or not stat.S_ISDIR(info.st_mode):
            raise RunStateInUse("the run registry folder must be a plain folder with no link on the way (refused)")
        if info.st_uid != os.geteuid():
            raise RunStateInUse("the run registry folder belongs to another account (refused)")
        if stat.S_IMODE(info.st_mode) != 0o700:
            raise RunStateInUse("the run registry folder must have mode 0700, owner only (refused)")
        for new in new_folders:
            cls._sync_folder(os.path.dirname(new))  # the NAME of each folder made here must reach the disk too
        return folder

    @staticmethod
    def _registry_name(run_id: str) -> str:
        return f"roa-run-{hashlib.sha256(run_id.encode('utf-8')).hexdigest()[:32]}.id"

    @classmethod
    def _registry_path(cls, state_path: str, run_id: str) -> str:
        return os.path.join(cls.registry_dir(), cls._registry_name(run_id))

    @classmethod
    def _legacy_registry_paths(cls, state_path: str, run_id: str) -> list[str]:
        """v15: where an older version would have put this run id's registry file. v13: beside the guard file
        (.roa-run-<sha>.id). v14: LEGACY_REGISTRY_DIRS (default: <account home>/.roa/run-registry)."""
        name = cls._registry_name(run_id)
        paths = [os.path.join(os.path.dirname(os.path.realpath(str(state_path))), "." + name)]
        folders = cls.LEGACY_REGISTRY_DIRS
        if folders is None:
            folders = ()
            if pwd is not None:
                try:
                    folders = (os.path.join(pwd.getpwuid(os.geteuid()).pw_dir, ".roa", "run-registry"),)
                except KeyError:  # pragma: no cover - an account without an entry has no v14 default folder
                    folders = ()
        for folder in folders:
            path = os.path.join(folder, name)
            if path not in paths and os.path.realpath(folder) != os.path.realpath(cls.REGISTRY_DIR):
                paths.append(path)
        return paths

    @staticmethod
    def _read_registry_file(path: str) -> tuple[bool, Any]:
        """(False, None) when there is no file; (True, entry) otherwise. A link, a file that is not a plain
        file, or text that is not JSON is refused: a person must review it."""
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except (FileNotFoundError, NotADirectoryError):
            return False, None
        except OSError:
            raise RunStateInUse("the run registry file is unreadable: a person must review it (refused)") from None
        try:
            # checked on the OPEN descriptor, before it is wrapped: a folder or a device is closed again here
            # (a failed wrap would leave the descriptor open)
            plain = stat.S_ISREG(os.fstat(fd).st_mode)
        except OSError:
            plain = False
        if not plain:
            os.close(fd)
            raise RunStateInUse("the run registry file is unreadable: a person must review it (refused)")
        try:
            with os.fdopen(fd, encoding="utf-8") as handle:
                return True, json.load(handle)
        except (OSError, ValueError):
            raise RunStateInUse("the run registry file is unreadable: a person must review it (refused)") from None

    @classmethod
    def _precheck_registry(cls, state_path: str, run_id: str) -> None:
        """v13: a run id already registered to ANOTHER path, or to this path whose guard file is gone (a
        fresh file would replace it), is refused before the fresh guard file is created. v15: the same rule
        for an entry an older version left (beside the guard file, or in the v14 folder)."""
        real = os.path.realpath(str(state_path))
        for reg in [cls._registry_path(state_path, run_id), *cls._legacy_registry_paths(state_path, run_id)]:
            found, owner = cls._read_registry_file(reg)
            if not found:
                continue
            if not isinstance(owner, dict) or owner.get("state_path") != real or not os.path.exists(real):
                raise RunStateInUse("this run id is already owned by another guard file (one run id = one guard file; refused)")

    def _register(self, run_id: str) -> None:
        """v13 (audit V12 review H2 / review H2): one run id = one guard file. The registry file names the
        guard_uid and path that own the run id; a fresh or other guard file is refused. v15: the file lives
        in the one fixed folder; an older version's entry must be this very guard file (then it is carried
        over), else the run id is refused; the folder is synced at EVERY start and the sync must succeed."""
        real = os.path.realpath(str(self.state_path))
        reg = self._registry_path(real, run_id)
        mine = {"run_id": run_id, "guard_uid": self.guard_uid, "state_path": real}
        carried = []
        for old in self._legacy_registry_paths(real, run_id):
            found, owner = self._read_registry_file(old)
            if not found:
                continue
            if owner != mine:
                raise RunStateInUse("this run id is already owned by another guard file (an entry of an older version; "
                                    "one run id = one guard file; refused)")
            carried.append(old)
        try:
            fd = os.open(reg, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            found, owner = self._read_registry_file(reg)
            if not found or owner != mine:
                raise RunStateInUse("this run id is already owned by another guard file (one run id = one guard file; refused)") from None
            self._sync_folder(os.path.dirname(reg))
            return
        except OSError:
            raise RunStateInUse("the run registry file could not be written (refused)") from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(mine, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            raise RunStateInUse("the run registry file could not be written (refused)") from None
        self._sync_folder(os.path.dirname(reg))  # v15: must succeed (v14 let a failed folder sync pass)
        if carried:
            with self._tx():
                self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'registry-carried-over', ?)",
                                 (_now(), f"{len(carried)} entry(ies) of an older version named this guard file"))

    def bind_pin(self, name: str, value: str) -> None:
        """v13 (audit V12 review M4 / review M4): a reviewed setting (schedule/models/phases sha, caps, key
        folder) is bound to the run at first use; a resume with another value is refused."""
        if not isinstance(name, str) or not name or not isinstance(value, str):
            raise ValueError("a pin is a name and a text value")
        with self._tx():
            row = self._db.execute("SELECT v FROM run WHERE k = ?", ("pin:" + name,)).fetchone()
            if row is None:
                self._db.execute("INSERT INTO run (k, v) VALUES (?, ?)", ("pin:" + name, value))
            elif str(row[0]) != value:
                raise RunStateInUse(f"{name} differs from the one this run started with (resume refused)")

    def pin(self, name: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT v FROM run WHERE k = ?", ("pin:" + name,)).fetchone()
            return None if row is None else str(row[0])

    def _bind_run(self, run_id: str | None) -> str:
        """v12 (audit V11 review M1 / review M1 / review L3): the state file belongs to ONE run. A restart
        must name the same run id (resume bound to the same run); the run key also binds the ledgers."""
        row = self._db.execute("SELECT v FROM run WHERE k = 'run_id'").fetchone()
        if row is None:
            key = run_id or ("anon-" + uuid.uuid4().hex)
            self._db.execute("INSERT INTO run (k, v) VALUES ('run_id', ?)", (key,))
            return key
        if run_id is not None and str(row[0]) != run_id:
            raise RunStateInUse("this run state file belongs to another run id (resume needs the same run)")
        return str(row[0])

    # -- lease / limits ----------------------------------------------------

    @staticmethod
    def _take_lease(state_path: str) -> Any:
        if fcntl is None:  # pragma: no cover
            raise RunStateInUse("no file locking on this platform: a persisted run cannot be guarded")
        handle = open(state_path + ".lock", "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RunStateInUse("the run state file is in use by another process or guard (single writer)") from None
        return handle

    def _release_lease(self) -> None:
        for handle in getattr(self, "_ledger_leases", []):
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        self._ledger_leases = []
        if self._lease is not None:
            try:
                fcntl.flock(self._lease.fileno(), fcntl.LOCK_UN)
            finally:
                self._lease.close()
                self._lease = None

    def _load_limits(self) -> None:
        row = self._db.execute("SELECT v FROM run WHERE k = 'limits'").fetchone()
        mine = (self.hard_microusd, self.abort_microusd, self.headroom_microusd, self.overbill_pct)
        if row is None:
            self._db.execute("INSERT INTO run (k, v) VALUES ('limits', ?)", ("/".join(map(str, mine)),))
            self._db.execute("INSERT INTO run (k, v) VALUES ('started_utc', ?)", (_now(),))
            return
        parts = [int(x) for x in str(row[0]).split("/")]
        old_hard, old_abort, old_head = parts[:3]
        old_over = parts[3] if len(parts) > 3 else 100
        # v11 (audit V10 review M2 / review H2): compared with the LAST persisted (tightest) limits
        if (self.hard_microusd > old_hard or self.abort_microusd > old_abort or self.headroom_microusd < old_head
                or self.overbill_pct < old_over):
            raise ValueError("a restarted run may not raise its hard/abort line or lower its headroom/over-bill margin")
        if mine != (old_hard, old_abort, old_head, old_over):
            self._db.execute("UPDATE run SET v = ? WHERE k = 'limits'", ("/".join(map(str, mine)),))
            self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'limits-tightened', ?)",
                             (_now(), "/".join(map(str, mine))))

    # -- storage ------------------------------------------------------------

    def _tx(self) -> _Tx:
        return _Tx(self)

    def _counted(self, worst: int) -> int:
        return (int(worst) * self.overbill_pct + 99) // 100

    def _committed_db(self) -> int:
        base = int(self._db.execute("SELECT COALESCE(SUM(base_microusd), 0) FROM ledgers").fetchone()[0])
        settled = int(self._db.execute("SELECT COALESCE(SUM(booked_microusd), 0) FROM calls WHERE state = 'settled'").fetchone()[0])
        open_worst = int(self._db.execute("SELECT COALESCE(SUM(worst_microusd), 0) FROM calls WHERE state = 'open'").fetchone()[0])
        return base + settled + self._counted(open_worst)

    def _aborted_db(self) -> str | None:
        row = self._db.execute("SELECT v FROM run WHERE k = 'aborted'").fetchone()
        return None if row is None else str(row[0])

    def _set_abort(self, reason: str) -> None:
        if self._aborted_db() is None:
            self._db.execute("INSERT INTO run (k, v) VALUES ('aborted', ?)", (reason[:200],))
            self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'abort', ?)", (_now(), reason[:200]))

    def _latch_if_needed(self) -> None:
        if self._committed_db() >= self.abort_microusd:
            self._set_abort(f"committed spend reached the abort line ({self.abort_microusd} micro-USD)")

    # -- ledgers ------------------------------------------------------------

    def attach(self, ledger: Any, label: str | None = None) -> None:
        """Route a ledger's paid reservations through this guard. The SUM of the attached ledgers'
        month caps must fit under the hard line. Before the guard lock is taken (v11, one lock
        order: ledger, then guard): ledger rows the guard already settled (a crash between the two
        commits) get the guard's ACTUAL amount; any other open row is settled at its worst case.
        The ledger's whole spend so far (every month) is the starting spend, taken ONCE per label."""
        if any(x is ledger for x in self._ledgers):
            return
        month_cap = int(ledger.caps.month_microusd)
        if self._caps_total + month_cap > self.hard_microusd:
            raise ValueError("the attached ledgers' month caps add up to more than the run's hard ceiling")
        path = getattr(ledger, "path", None)
        on_disk = isinstance(path, str) and path not in ("", ":memory:")
        if self.state_path and not on_disk:
            raise ValueError("a persisted run guard only attaches ledgers stored on disk")
        name = label or (path if on_disk else None) or f"memory:{id(ledger)}"
        lease = None
        if on_disk and self.state_path:
            real = os.path.realpath(path)
            # v12 (audit V11 review M1 / review M1): the single-writer lease covers the ledgers too, and
            # each ledger file is bound to this run (label <-> path, and the run key in the ledger)
            lease = self._take_lease(real)
            try:
                with self._lock:
                    by_label = self._db.execute("SELECT path FROM ledger_files WHERE label = ?", (name,)).fetchone()
                    by_path = self._db.execute("SELECT label FROM ledger_files WHERE path = ?", (real,)).fetchone()
                if (by_label is not None and by_label[0] != real) or (by_path is not None and by_path[0] != name):
                    raise RunStateInUse(f"ledger {name} is bound to another file in this run (refused)")
                bind = getattr(ledger, "bind_run", None)
                if bind is not None:
                    bind(self.run_key, self.guard_uid)  # v13: the run id AND this guard file
            except BaseException:
                fcntl.flock(lease.fileno(), fcntl.LOCK_UN)
                lease.close()
                raise
        with self._lock:
            known = {r[0]: (r[1], int(r[2] or 0)) for r in self._db.execute(
                "SELECT call_id, state, booked_microusd FROM calls WHERE kind = 'ledger'")}
            recovered = {r[0] for r in self._db.execute("SELECT call_id FROM recovered")}
        recover = getattr(ledger, "recover_from_guard", None)
        if recover is not None:
            for call_id in ledger.open_call_ids():
                state = known.get(call_id)
                if call_id in recovered:
                    continue  # v12 (review M1): a crash-recovered in-flight row: close_stale books its worst case
                if state is not None and state[0] == "settled":
                    recover(call_id, state[1])
                elif state is not None and state[0] == "released":
                    ledger.release(call_id, "released in the run guard before a crash")
        ledger.close_stale(0)  # v10 (review H2.4 / review L3): pre-attach open rows = settled at worst
        try:
            with self._tx():
                if self._db.execute("SELECT 1 FROM ledgers WHERE label = ?", (name,)).fetchone() is None:
                    self._db.execute("INSERT INTO ledgers (label, base_microusd, at_utc) VALUES (?, ?, ?)",
                                     (name, int(ledger.spent_total()), _now()))
                if lease is not None:
                    self._db.execute("INSERT OR IGNORE INTO ledger_files (label, path) VALUES (?, ?)", (name, os.path.realpath(path)))
                self._latch_if_needed()
        except BaseException:
            if lease is not None:
                fcntl.flock(lease.fileno(), fcntl.LOCK_UN)
                lease.close()
            raise
        with self._lock:
            self._caps_total += month_cap
            self._ledgers.append(ledger)
            if lease is not None:
                self._ledger_leases.append(lease)
        ledger.guard = self

    # -- reading ------------------------------------------------------------

    def committed(self) -> int:
        with self._lock:
            return self._committed_db()

    def _billed_db(self) -> int:
        base = int(self._db.execute("SELECT COALESCE(SUM(base_microusd), 0) FROM ledgers").fetchone()[0])
        return base + int(self._db.execute("SELECT COALESCE(SUM(booked_microusd), 0) FROM calls WHERE state = 'settled'").fetchone()[0])

    def billed(self) -> int:
        """Settled (billed or assumed-billed) spend only, plus the ledgers' starting spend."""
        with self._lock:
            return self._billed_db()

    @property
    def aborted(self) -> str | None:
        with self._lock:
            return self._aborted_db()

    def abort(self, reason: str) -> None:
        with self._tx():
            self._set_abort(reason)

    def events(self) -> list[tuple[str, str]]:
        with self._lock:
            return [(r[0], r[1]) for r in self._db.execute("SELECT kind, detail FROM events ORDER BY id")]

    def log_event(self, kind: str, detail: str) -> None:
        with self._tx():
            self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, ?, ?)", (_now(), kind[:40], detail[:300]))

    def call_state(self, call_id: str) -> tuple[str, int | None] | None:
        with self._lock:
            row = self._db.execute("SELECT state, booked_microusd FROM calls WHERE call_id = ?", (call_id,)).fetchone()
            return None if row is None else (str(row[0]), None if row[1] is None else int(row[1]))

    # -- calls --------------------------------------------------------------

    def reserve(self, call_id: str, worst_microusd: int, kind: str = "ledger") -> None:
        """Admit one paid call's worst case or raise RunAborted. Called before dispatch. The abort
        latch is checked first and set again right after the admission, so the NEXT send is refused."""
        _whole("worst_microusd", worst_microusd, zero_ok=True)
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty text")
        denied: tuple[str, str] | None = None
        with self._tx():
            self._latch_if_needed()
            reason = self._aborted_db()
            if reason is not None:
                raise RunAborted("run-aborted", reason)
            if self._db.execute("SELECT 1 FROM calls WHERE call_id = ?", (call_id,)).fetchone() is not None:
                raise ValueError("duplicate call_id: refused")  # v10 (review L1); v11 (review INFO): before the cap check
            committed = self._committed_db()
            share = self._counted(worst_microusd)
            open_max = int(self._db.execute("SELECT COALESCE(SUM(worst_microusd), 0) FROM calls WHERE state = 'open'").fetchone()[0])
            max_bill = self._billed_db() + open_max + int(worst_microusd)
            if self.require_bounded and worst_microusd <= 0:
                # v13: a call whose maximum bill cannot be bounded is refused before dispatch
                denied = ("unbounded-call", "no maximum bill (price x maximum tokens) above 0 for this call")
            elif committed + share + self.headroom_microusd > self.hard_microusd:
                denied = ("run-hard-cap", f"{committed} + {share} + headroom {self.headroom_microusd} > {self.hard_microusd}")
            elif max_bill > self.hard_microusd:
                # v13: the HARD aggregate ceiling on maximum bills: billed + every open call at its maximum
                # bill + this call's maximum bill <= hard (the counted share above is >= this)
                denied = ("run-max-bill", f"{max_bill} > {self.hard_microusd} (billed + open maximum bills + this call)")
            if denied is not None:
                # v14 (audit V13 review M2 / review M2 / review M3, owner rule): a guard denial is a run STOP, never a
                # vacancy: the abort latch is set and COMMITTED with this transaction, so every later send is
                # refused too, cheaper seats included (RunAborted 'run-aborted'); the runner ends STOP, exit 3.
                self._set_abort(f"guard denial ({denied[0]}): {denied[1]}")
            else:
                self._db.execute("INSERT INTO calls (call_id, kind, worst_microusd, state, at_utc) VALUES (?, ?, ?, 'open', ?)",
                                 (call_id, kind[:40], worst_microusd, _now()))
                self._latch_if_needed()  # v10: latch at admission, not at settle
        if denied is not None:
            raise RunAborted(denied[0], denied[1])

    def start(self, call_id: str) -> None:
        """v13 (audit V12 review M2 / review M2): the dispatch gate, called right before the request leaves.
        Once the abort latch is set, no admitted request may start: it is released (costs nothing) and
        RunAborted is raised. Only an open reservation can start, and only once."""
        reason = None
        with self._tx():
            row = self._db.execute("SELECT state FROM calls WHERE call_id = ?", (call_id,)).fetchone()
            if row is None or row[0] != "open":
                raise ValueError(f"call {call_id} has no open reservation to start")
            if self._db.execute("SELECT 1 FROM started WHERE call_id = ?", (call_id,)).fetchone() is not None:
                raise ValueError(f"call {call_id} was already started")
            reason = self._aborted_db()
            if reason is not None:
                # committed with this transaction (the RunAborted is raised after the commit)
                self._db.execute("UPDATE calls SET state = 'released', booked_microusd = 0 WHERE call_id = ?", (call_id,))
                self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'refused-after-latch', ?)",
                                 (_now(), call_id[:200]))
            else:
                self._db.execute("INSERT INTO started (call_id, at_utc) VALUES (?, ?)", (call_id, _now()))
        if reason is not None:
            raise RunAborted("run-aborted", reason)

    def recheck(self, call_id: str) -> None:
        """v14 (audit V13 review M1 / review M1 / review L1 / review): the LAST RE-CHECK before the request bytes
        leave (called by the HTTP adapter right before the send, after start()). Under the guard lock it
        re-reads the persisted latch; once set, the started-but-unsent call is refused (RunAborted) and the
        caller releases it (nothing left this machine).

        v15 wording (audit V14 review M2): a re-check, not an atomic step with the send. The lock is given back
        before the HTTP library writes the request, so a latch set after this method returns cannot stop or
        un-send that one request; it is already admitted and counted at its maximum bill in the ceiling."""
        with self._tx():
            reason = self._aborted_db()
            row = self._db.execute("SELECT state FROM calls WHERE call_id = ?", (call_id,)).fetchone()
            if reason is None and (row is None or row[0] != "open"):
                reason = f"call {call_id} has no open reservation at send time"
            if reason is not None:
                self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'refused-at-send', ?)", (_now(), call_id[:200]))
        if reason is not None:
            raise RunAborted("run-aborted", reason)

    def settle(self, call_id: str, booked_microusd: int, *, assumed: bool = False, bound_broken: bool = False) -> None:
        """Record one call's charge. assumed=True (v12, audit V11 review L1 / review INFO-1: an unknown outcome)
        books the call at its COUNTED share (overbill_pct of its worst case, like crash recovery) and is
        not itself an over-bill. Any charge above the reservation, or billed/committed spend above the hard
        line, latches the abort in this same transaction (before any further send can be admitted)."""
        booked = _whole("booked_microusd", int(booked_microusd), zero_ok=True)
        with self._tx():
            if assumed:
                row = self._db.execute("SELECT worst_microusd FROM calls WHERE call_id = ?", (call_id,)).fetchone()
                if row is not None:
                    booked = max(booked, self._counted(int(row[0])))
            row = self._db.execute("SELECT state, worst_microusd FROM calls WHERE call_id = ?", (call_id,)).fetchone()
            if row is None:
                # never reserved here: counted anyway (safe direction) and the run stops for review
                self._db.execute("INSERT INTO calls (call_id, kind, worst_microusd, booked_microusd, state, at_utc)"
                                 " VALUES (?, 'unreserved', 0, ?, 'settled', ?)", (call_id, booked, _now()))
                self._set_abort("a call settled without a reservation")
            elif row[0] != "open":
                raise ValueError(f"call {call_id} is already {row[0]}")
            else:
                self._db.execute("UPDATE calls SET state = 'settled', booked_microusd = ? WHERE call_id = ?", (booked, call_id))
                if booked > int(row[1]) and not assumed:
                    self._set_abort("a provider settled above its reservation")  # = above the call's maximum bill (v13)
                if bound_broken:
                    # v13: the provider reported more than the call's bound (output above max_out_tokens)
                    self._set_abort("a provider reported usage above the call's maximum (bound broken)")
            billed = self._billed_db()
            if billed > self.hard_microusd:
                self._set_abort(f"billed spend is above the hard line ({billed} > {self.hard_microusd} micro-USD)")
                self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, 'billed-over-hard', ?)",
                                 (_now(), f"{billed} > {self.hard_microusd} after {call_id}"[:300]))
            if self._committed_db() > self.hard_microusd:
                self._set_abort("committed spend is above the hard line")
            self._latch_if_needed()

    def release(self, call_id: str) -> None:
        with self._tx():
            self._db.execute("UPDATE calls SET state = 'released', booked_microusd = 0 WHERE call_id = ? AND state = 'open'", (call_id,))

    def metered(self, ask: Callable[[str, str], Any], worst_microusd: int, *, floor_microusd: int = 1,
                cost_of: Callable[[Any], int | None] | None = None) -> Callable[[str, str], Any]:
        """Wrap an outside call made without a ledger. v11 (audit V10 review H1 / review L2 / review L1):
        a zero or below-floor worst case is refused; the call is booked at its ACTUAL cost when
        cost_of(result) reports one (above the reservation = abort), else at the worst case."""
        _whole("worst_microusd", worst_microusd)
        _whole("floor_microusd", floor_microusd)
        if worst_microusd < floor_microusd:
            raise ValueError("worst_microusd is below the floor for this call (refused)")

        def wrapped(family_id: str, prompt: str) -> Any:
            call_id = f"metered:{family_id}:{uuid.uuid4().hex}"
            self.reserve(call_id, worst_microusd, kind="metered")
            booked = worst_microusd
            try:
                result = ask(family_id, prompt)
                actual = cost_of(result) if cost_of is not None else None
                if actual is not None:
                    booked = int(actual)
                return result
            finally:
                self.settle(call_id, booked)

        return wrapped

    def report(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hard_microusd": self.hard_microusd,
                "abort_microusd": self.abort_microusd,
                "headroom_microusd": self.headroom_microusd,
                "overbill_pct": self.overbill_pct,
                "committed_microusd": self._committed_db(),
                "billed_microusd": self._billed_db(),
                "run_id": self.run_key,
                "guard_uid": self.guard_uid,
                "require_bounded": self.require_bounded,
                "open_max_bill_microusd": int(self._db.execute(
                    "SELECT COALESCE(SUM(worst_microusd), 0) FROM calls WHERE state = 'open'").fetchone()[0]),
                "open_calls": int(self._db.execute("SELECT COUNT(*) FROM calls WHERE state = 'open'").fetchone()[0]),
                "aborted": self._aborted_db(),
                "persisted": bool(self.state_path),
            }

    def close(self) -> None:
        with self._lock:
            try:
                self._db.close()
            finally:
                self._release_lease()
