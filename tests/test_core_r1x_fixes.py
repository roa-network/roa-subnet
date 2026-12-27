"""Core round r1x regression & must-fail tests (owner ruling #15301 A).

Every `test_mustfail_r1x_*` test MUST FAIL on frozen `r1w-b` for its exact behavioural defect
and PASS on `r1x`. Every `test_control_r1x_*` control MUST PASS on both `r1w-b` and `r1x`.

Items covered:
 1. Fix 1 (log redaction + errno preservation across lock wrapper): `compact_stop_journal()`,
    `append_stop_journal()`, `_mark_uncertain_on_disk()`, and `_persist_fence_with_prune()` emit
    errno + basename only — never leaking absolute filesystem paths — and preserve errno across
    `_store_file_lock`.
 2. Fix 2 (required verified_spent evidence): `compact_stop_journal(*, verified_spent_by_route=...)`
    and `save_retired_proof(record, *, verified_spent=...)` REQUIRE explicit verified evidence
    (raising `TypeError` if omitted and `GateRefused` if `None`/invalid), and `save_route()` treats
    omitted/`None` `verified_spent` as empty (`set()`) — never trusting raw disk `spent`.
 3. Fix 3 (threaded-fork lock fd lifecycle & fork-safety hardening):
    - 3a: inherited transient `_store_file_lock` fds are closed in a forked child without `LOCK_UN`,
          so an abrupt parent exit never strands a transient lock in a live child.
    - 3b: `bind_enforcer_id`, `bind_version_marker`, `rebind_version_marker`, `append_reconcile_log`
          enforce `_check_owner_process()` BEFORE entering `_store_file_lock`.
    - 3c: `GateVerifier.__init__` enforces `_check_owner_process()` even on `exclusive_owner=False`
          file-backed stores.
    - 3d: `_release_owner_lock` refuses `LOCK_UN` when `owner_pid is None`, AND the PID guard holds
          even when `after_in_child` is bypassed (store removed from `_LIVE_OWNER_STORES`).
    - 3e: `copy.copy`, `copy.deepcopy`, and `pickle.dumps` on `VersionStore`/`FenceStore` refuse
          with `GateRefused` instead of duplicating `_owner_fd`.
 4. Fix 4 (non-affirmative retired_floor readback): missing getter or malformed/negative return
    from `versions.retired_floor()` keeps the retired proof fail-closed and latches `_fence_error`.
 5. Fix 5 (same-hash rollback prev_proof): if a prior failed attempt left the same record's proof on
    disk, a confirmed pre-replace rollback removes it rather than writing it back.
 6. Fix 6 (idempotent post-barrier retire_route): retrying `retire_route(record)` after a landed
    floor + durability barrier converges idempotently (`applied=True`) for the exact matching proof
    while still refusing any different record or lower version.
 7. Fix 7 (reconcile post-load journal latch): `reconcile()` returns `Outcome(False, ...)` when the
    final `_persist_fence()` latches `_journal_probe_error`, without undoing the saved main stop.
 8. Controls 8a-8d: literal 6-exit oracle independent of `G.EXIT_ACTS`, store-isolated ctor owner
    lock I/O test, live guarding `pending_clear` retained in main JSON under journal fault, and
    positive persisted retirement + post-commit peer append checks.
"""

from __future__ import annotations

import copy
import errno
import json
import logging
import os
from pathlib import Path
import pickle
import select
import subprocess
import sys
import time
import pytest

from roa.common import gate_rv as G
from tests.test_core_r1j_fixes import KEY_A, KEY_B, NOW, _verify, rec, scope
from tests.test_core_r1s_fixes import _setup_open_r1_r2
from tests.test_core_r1u_fixes import _patch_stat_for_path
from tests.test_core_r1w_fixes import _close_if_supported

_LITERAL_SIX_EXITS = (
    "cap_to_zero",
    "delete_account",
    "destroy",
    "export",
    "leave",
    "unlink",
)


def _assert_literal_six_exits_open(verifier: G.GateVerifier, route_id: str) -> None:
    """Test-owned oracle: assert all six literal exit act names via authorize() first,
    then verify the production EXIT_ACTS constant matches the literal set."""
    for act in _LITERAL_SIX_EXITS:
        dec = verifier.authorize(route_id, act)
        assert dec.allow is True, f"literal exit act {act!r} was blocked on {route_id}: {dec}"
    assert frozenset(_LITERAL_SIX_EXITS) == G.EXIT_ACTS


def _read_pipe_bounded(r_fd: int, *, timeout: float = 5.0) -> bytes:
    """Read from pipe fd until EOF with a hard deadline so fork tests can never hang."""
    deadline = time.monotonic() + timeout
    chunks: list[bytes] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"timed out reading child pipe after {timeout}s")
        ready, _, _ = select.select([r_fd], [], [], min(0.1, remaining))
        if not ready:
            continue
        data = os.read(r_fd, 65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def _waitpid_bounded(pid: int, *, timeout: float = 5.0) -> int:
    """Wait for forked child with a hard deadline; SIGKILL + bounded reap on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        wpid, status = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return status
        if time.monotonic() >= deadline:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
            reap_deadline = time.monotonic() + 2.0
            while time.monotonic() < reap_deadline:
                try:
                    rpid, _ = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    break
                if rpid == pid:
                    break
                time.sleep(0.01)
            raise TimeoutError(f"forked child pid={pid} timed out after {timeout}s")
        time.sleep(0.01)


def _probe_owner_lock_subprocess(vp: Path, fp: Path, *, timeout: float = 10.0) -> dict[str, str]:
    code = (
        "import json, sys\n"
        "from roa.common import gate_rv as G\n"
        "vp, fp = sys.argv[1], sys.argv[2]\n"
        "out = {}\n"
        "for name, cls, p in (('vs', G.VersionStore, vp), ('fs', G.FenceStore, fp)):\n"
        "    try:\n"
        "        s = cls(path=p)\n"
        "        s.close()\n"
        "        out[name] = 'ACQUIRED'\n"
        "    except G.GateRefused as exc:\n"
        "        out[name] = f'REFUSED:{exc}'\n"
        "print(json.dumps(out))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, os.fspath(vp), os.fspath(fp)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return json.loads(proc.stdout.strip())


# ---------------------------------------------------------------------------
# 1. Fix 1 (FIRST): Absolute paths never leak in compaction/journal/marker logs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "unlink_EIO",
        "write_EIO",
        "persist_compaction_EIO",
        "append_EIO",
        "uncertain_marker_EIO",
    ],
)
def test_mustfail_r1x_1_compaction_and_journal_logs_never_leak_absolute_paths(
    tmp_path, monkeypatch, caplog, case
):
    """Fix 1 (MUST FAIL on r1w-b, PASS on r1x):
    Inject a real path-bearing OSError(EIO, ..., '<sentinel-dir>/...') across compaction unlink,
    compaction write, _persist_fence compaction, append_stop_journal, and _mark_uncertain_on_disk:
    - On r1w-b: raw `exc` is logged with `%s`, leaking the absolute directory sentinel (and
      `_store_file_lock` strips compaction OSErrors into `'durable gate store lock failed (OSError)'`
      without errno).
    - On r1x: ZERO log record or latched error contains the directory sentinel; every surface
      reports `errno=EIO` and the file basename only; main-store stop saves keep `persisted=True`."""
    sentinel = "secret_operator_mount_sentinel_9941"
    work_dir = tmp_path / sentinel
    work_dir.mkdir(parents=True, exist_ok=True)
    g, public, head, vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(work_dir)
    jpath = G._stop_journal_path(fp)
    mpath = G._uncertain_marker_path(fp)

    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1x1-s1-{case}")
    stop2 = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid=f"r1x1-s2-{case}")
    assert g.submit(stop1).persisted is True

    if case == "unlink_EIO":
        assert fs.append_stop_journal(stop1, base_known=True) is True
        real_unlink = Path.unlink

        def spy_unlink(self_path, *a, **kw):
            if os.fspath(self_path) == os.fspath(jpath):
                raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
            return real_unlink(self_path, *a, **kw)

        monkeypatch.setattr(Path, "unlink", spy_unlink)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            with pytest.raises(G.GateRefused) as exc_info:
                fs.compact_stop_journal(verified_spent_by_route={})
        all_msgs = [r.getMessage() for r in caplog.records] + [str(exc_info.value)]
        assert all(sentinel not in m for m in all_msgs), f"absolute path leaked in {case}: {all_msgs}"
        assert any("errno=EIO" in m and jpath.name in m for m in all_msgs), f"missing errno+basename: {all_msgs}"
        assert "errno=EIO" in str(exc_info.value) and jpath.name in str(exc_info.value)

    elif case == "write_EIO":
        # stop1 is in main fence (dropped), stop2 is NOT in main fence (triggers rewrite via os.replace)
        assert fs.append_stop_journal(stop1, base_known=True) is True
        assert fs.append_stop_journal(stop2, base_known=True) is True
        real_replace = os.replace

        def spy_replace(src, dst, *a, **kw):
            if os.fspath(dst) == os.fspath(jpath):
                raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
            return real_replace(src, dst, *a, **kw)

        monkeypatch.setattr(os, "replace", spy_replace)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            with pytest.raises(G.GateRefused) as exc_info:
                fs.compact_stop_journal(verified_spent_by_route={})
        all_msgs = [r.getMessage() for r in caplog.records] + [str(exc_info.value)]
        assert all(sentinel not in m for m in all_msgs), f"absolute path leaked in {case}: {all_msgs}"
        assert any("errno=EIO" in m and jpath.name in m for m in all_msgs), f"missing errno+basename: {all_msgs}"
        assert "errno=EIO" in str(exc_info.value) and jpath.name in str(exc_info.value)

    elif case == "persist_compaction_EIO":
        assert fs.append_stop_journal(stop1, base_known=True) is True
        real_unlink = Path.unlink

        def spy_unlink(self_path, *a, **kw):
            if os.fspath(self_path) == os.fspath(jpath):
                raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
            return real_unlink(self_path, *a, **kw)

        monkeypatch.setattr(Path, "unlink", spy_unlink)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            out_sub = g.submit(stop2)
        assert out_sub.applied is True and out_sub.persisted is True
        assert g.journal_probe_error is not None
        all_msgs = [r.getMessage() for r in caplog.records] + [g.journal_probe_error]
        assert all(sentinel not in m for m in all_msgs), f"absolute path leaked in {case}: {all_msgs}"
        assert "errno=EIO" in g.journal_probe_error and jpath.name in g.journal_probe_error, (
            f"latched journal_probe_error must preserve errno+basename: {g.journal_probe_error!r}"
        )
        _assert_literal_six_exits_open(g, "R1")
        _assert_literal_six_exits_open(g, "R2")

    elif case == "append_EIO":
        real_open = os.open

        def spy_open(path, flags, mode=0o777, *a, **kw):
            if os.fspath(path) == os.fspath(jpath):
                raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
            return real_open(path, flags, mode, *a, **kw)

        monkeypatch.setattr(os, "open", spy_open)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            ok = fs.append_stop_journal(stop2, base_known=True)
        assert ok is False
        all_msgs = [r.getMessage() for r in caplog.records]
        assert all_msgs, "expected ERROR log from append_stop_journal failure"
        assert all(sentinel not in m for m in all_msgs), f"absolute path leaked in {case}: {all_msgs}"
        assert any("errno=EIO" in m and jpath.name in m for m in all_msgs), f"missing errno+basename: {all_msgs}"

    elif case == "uncertain_marker_EIO":
        real_open = os.open

        def spy_open(path, flags, mode=0o777, *a, **kw):
            if os.fspath(path) == os.fspath(mpath):
                raise OSError(errno.EIO, "Input/output error", os.fspath(mpath))
            return real_open(path, flags, mode, *a, **kw)

        monkeypatch.setattr(os, "open", spy_open)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
            G._mark_uncertain_on_disk(fp)
        all_msgs = [r.getMessage() for r in caplog.records]
        assert all_msgs, "expected WARNING log from _mark_uncertain_on_disk failure"
        assert all(sentinel not in m for m in all_msgs), f"absolute path leaked in {case}: {all_msgs}"
        assert any("errno=EIO" in m and mpath.name in m for m in all_msgs), f"missing errno+basename: {all_msgs}"

    monkeypatch.undo()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 2. Fix 2: verified_spent evidence REQUIRED on compact_stop_journal &
#    save_retired_proof; conservative empty set on save_route when omitted
# ---------------------------------------------------------------------------


def _seed_raw_spent_with_journal_stop(tmp_path):
    """Build a store where stop S (`h1`) is in raw disk `spent` + `spent_proofs` AND in `.stopjournal`,
    ready to test direct store calls with omitted/None/empty `verified_spent` evidence."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1x2-stop")
    h1 = G.record_hash(stop1)
    assert g.submit(stop1).persisted is True

    clr = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1x2-clr",
        cleared=(h1,),
    )
    public.publish(clr)
    assert g.submit(clr).applied is True
    assert g.complete_clear("R2", 2) is True
    assert fs.append_stop_journal(stop1, base_known=True) is True
    assert G._stop_journal_path(fp).is_file()
    return g, public, head, vp, fp, vs, fs, stop1, h1, clr


def test_mustfail_r1x_2a_compact_stop_journal_requires_verified_spent_evidence(tmp_path):
    """Fix 2a (MUST FAIL on r1w-b, PASS on r1x):
    `compact_stop_journal()` MUST require explicit `verified_spent_by_route` evidence:
    - On r1w-b: calling `compact_stop_journal()` or `compact_stop_journal(verified_spent_by_route=None)`
      trusted raw disk `spent` and deleted the signed stop from `.stopjournal`!
    - On r1x: omitting the kwarg raises `TypeError`; passing `None` or non-mapping raises `GateRefused`
      and leaves `.stopjournal` intact; passing explicit verified evidence compacts cleanly."""
    g, _public, _head, _vp, fp, _vs, fs, _stop1, h1, _clr = _seed_raw_spent_with_journal_stop(tmp_path)
    jpath = G._stop_journal_path(fp)

    with pytest.raises(TypeError):
        fs.compact_stop_journal()  # type: ignore[call-arg]
    assert jpath.is_file()
    assert h1 in {d for _r, d, _bk in fs.load_stop_journal()}

    with pytest.raises(G.GateRefused, match="verified_spent_by_route"):
        fs.compact_stop_journal(verified_spent_by_route=None)  # type: ignore[arg-type]
    assert jpath.is_file()
    assert h1 in {d for _r, d, _bk in fs.load_stop_journal()}

    # Empty verified evidence keeps journal stop
    fs.compact_stop_journal(verified_spent_by_route={})
    assert jpath.is_file()
    assert h1 in {d for _r, d, _bk in fs.load_stop_journal()}

    # Positive control: explicit verified evidence compacts and unlinks journal
    fs.compact_stop_journal(verified_spent_by_route={"R2": {h1}})
    assert not jpath.exists()
    _close_if_supported(g)


def test_mustfail_r1x_2b_save_retired_proof_requires_verified_spent_evidence(tmp_path):
    """Fix 2b (MUST FAIL on r1w-b, PASS on r1x):
    `save_retired_proof()` MUST require explicit `verified_spent` evidence:
    - On r1w-b: calling `save_retired_proof(ret)` or `save_retired_proof(ret, verified_spent=None)`
      trusted raw disk `spent` and persisted the retirement proof despite the journaled stop!
    - On r1x: omitting raises `TypeError`; `None` raises `GateRefused`; empty `set()` refuses with
      `active_stop_present`; explicit `{h1}` succeeds cleanly."""
    g, _public, _head, _vp, _fp, _vs, fs, _stop1, h1, _clr = _seed_raw_spent_with_journal_stop(tmp_path)
    ret_r2 = rec(3, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1x2b-ret")

    with pytest.raises(TypeError):
        fs.save_retired_proof(ret_r2)  # type: ignore[call-arg]
    assert "R2" not in fs.load_retired_proofs()

    with pytest.raises(G.GateRefused, match="verified_spent"):
        fs.save_retired_proof(ret_r2, verified_spent=None)  # type: ignore[arg-type]
    assert "R2" not in fs.load_retired_proofs()

    with pytest.raises(G.GateRefused, match="active_stop_present"):
        fs.save_retired_proof(ret_r2, verified_spent=set())
    assert "R2" not in fs.load_retired_proofs()

    # Positive control: explicit verified evidence permits persisting the retired proof
    fs.save_retired_proof(ret_r2, verified_spent={h1})
    proofs = fs.load_retired_proofs()
    assert "R2" in proofs and G.record_hash(proofs["R2"]) == G.record_hash(ret_r2)
    _close_if_supported(g)


def test_mustfail_r1x_2c_save_route_without_verified_spent_never_evicts_fence_or_pending(tmp_path):
    """Fix 2c (MUST FAIL on r1w-b, PASS on r1x):
    Calling `FenceStore.save_route()` without `verified_spent` (or with `verified_spent=None`)
    must grant ZERO destructive authority (`effective_spent = set()`):
    - On r1w-b: `verified_spent=None` fell back to raw `merged_spent`, evicting the stop from
      `fence` and dropping the guarding `pending_clear`!
    - On r1x: `fence` and `pending_clear` stay preserved while raw `spent` + exact `spent_proofs`
      record remain retained on disk; explicit `verified_spent={h1}` evicts and prunes cleanly."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    stop1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1x2c-stop")
    h1 = G.record_hash(stop1)
    clr = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="r1x2c-clr",
        cleared=(h1,),
    )
    adm = G._Admitted(stop1, h1, True)

    # Seed disk with fence={h1}, spent={h1}, spent_proofs={h1: clr}, pending_clear={2: (clr, (h1,))}
    fs.save_route(
        "R2",
        {h1: adm},
        {h1},
        {2: (clr, (h1,))},
        spent_proofs={h1: clr},
        verified_spent=set(),
    )

    # Now call save_route WITHOUT verified_spent (omitted -> None) asking to prune pending_clear[2]
    pruned: set[int] = set()
    fs.save_route(
        "R2",
        {h1: adm},
        {h1},
        {2: (clr, (h1,))},
        spent_proofs={h1: clr},
        prune_pending_versions={2},
        pruned_out=pruned,
    )
    loaded = fs.load_all()["R2"]
    fence_after, spent_after, pending_after, proofs_after, _uncomm = loaded
    assert h1 in fence_after, "save_route(verified_spent=None) must NOT evict stop using raw spent"
    assert 2 in pending_after, "save_route(verified_spent=None) must NOT drop guarding pending_clear"
    assert 2 not in pruned
    assert h1 in spent_after
    assert h1 in proofs_after and proofs_after[h1] == clr  # exact record equality

    # Positive control: explicit verified_spent={h1} evicts h1 and prunes pending_clear[2]
    pruned_ok: set[int] = set()
    fs.save_route(
        "R2",
        {h1: adm},
        {h1},
        {2: (clr, (h1,))},
        spent_proofs={h1: clr},
        prune_pending_versions={2},
        pruned_out=pruned_ok,
        verified_spent={h1},
    )
    fence_fin, spent_fin, pending_fin, proofs_fin, _uncomm_fin = fs.load_all()["R2"]
    assert h1 not in fence_fin
    assert 2 not in pending_fin and 2 in pruned_ok
    assert h1 in spent_fin and proofs_fin[h1] == clr
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 3. Fix 3: Threaded-fork lock fd lifecycle & fork-safety hardening
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX os.fork required")
def test_mustfail_r1x_3a_fork_closes_inherited_transient_store_lock_fd(tmp_path):
    """Fix 3a (MUST FAIL on r1w-b, PASS on r1x):
    Process A holds a transient `_store_file_lock(fp)` and forks Child B (which stays alive).
    Process A then exits abruptly (`os._exit(0)`) without calling `LOCK_UN`:
    - On r1w-b: Child B inherited the transient lock fd untouched -> the test process gets
      `GateRefused('store lock busy')` even after Process A died!
    - On r1x: Child B's `after_in_child` hook closed the inherited transient lock fd immediately
      without `LOCK_UN` -> as soon as Process A exits, the test process acquires the lock cleanly."""
    fp = tmp_path / "f3a.json"
    ready_r, ready_w = os.pipe()
    hold_r, hold_w = os.pipe()
    pid_a = os.fork()
    if pid_a == 0:
        os.close(ready_r)
        os.close(hold_w)
        try:
            with G._store_file_lock(fp):
                pid_b = os.fork()
                if pid_b == 0:
                    os.close(ready_w)
                    # Wait until parent closes hold_w (bounded so child B can never linger)
                    try:
                        select.select([hold_r], [], [], 4.0)
                    except OSError:
                        pass
                    os._exit(0)
                os.close(hold_r)
                os.write(ready_w, f"{pid_b}\n".encode("ascii"))
                os.close(ready_w)
                # Abrupt exit while holding the transient flock (no LOCK_UN)
                os._exit(0)
        except BaseException:
            os._exit(99)

    os.close(ready_w)
    os.close(hold_r)
    pid_b = -1
    try:
        raw = _read_pipe_bounded(ready_r, timeout=5.0).decode("ascii").strip()
        os.close(ready_r)
        ready_r = -1
        status_a = _waitpid_bounded(pid_a, timeout=5.0)
        assert os.WIFEXITED(status_a) and os.WEXITSTATUS(status_a) == 0
        pid_b = int(raw)

        # While Child B is STILL alive, acquiring the transient lock MUST succeed cleanly!
        acquired = False
        with G._store_file_lock(fp, timeout=0.4):
            acquired = True
        assert acquired is True
    finally:
        if ready_r >= 0:
            try:
                os.close(ready_r)
            except OSError:
                pass
        try:
            os.close(hold_w)
        except OSError:
            pass
        if pid_b > 0:
            try:
                os.kill(pid_b, 9)
            except OSError:
                pass


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX os.fork required")
def test_mustfail_r1x_3b_forked_child_rejects_bind_and_log_methods_before_path_lock(tmp_path):
    """Fix 3b (MUST FAIL on r1w-b, PASS on r1x):
    While the parent holds `_store_file_lock(fp)`, a forked child invokes `bind_enforcer_id`,
    `bind_version_marker`, `rebind_version_marker`, and `append_reconcile_log`:
    - On r1w-b: those 4 methods entered `_store_file_lock(fp)` BEFORE `_check_owner_process()`,
      blocking for 2s each and failing with `'store lock busy'` instead of fork refusal!
    - On r1x: all 4 methods check `_check_owner_process()` FIRST and refuse immediately with
      `'inherited across fork()'` without touching or waiting on the path lock."""
    g, _public, _head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    vm = vs.marker
    assert vm is not None

    r_fd, w_fd = os.pipe()
    with G._store_file_lock(fp):
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            try:
                t0 = time.monotonic()
                results: dict[str, str] = {}
                calls = (
                    ("bind_enforcer_id", lambda: fs.bind_enforcer_id("e1")),
                    ("bind_version_marker", lambda: fs.bind_version_marker(vm, enforcer_id="e1")),
                    ("rebind_version_marker", lambda: fs.rebind_version_marker(vm, enforcer_id="e1")),
                    (
                        "append_reconcile_log",
                        lambda: fs.append_reconcile_log({"route_id": "R1", "at": NOW, "applied_hashes": []}),
                    ),
                )
                for name, fn in calls:
                    try:
                        fn()
                        results[name] = "ALLOWED"
                    except G.GateRefused as exc:
                        results[name] = str(exc)
                results["_elapsed"] = f"{time.monotonic() - t0:.3f}"
                os.write(w_fd, json.dumps(results).encode("utf-8"))
                os.close(w_fd)
                os._exit(0)
            except BaseException:
                os._exit(99)

        os.close(w_fd)
        status = -1
        try:
            raw = _read_pipe_bounded(r_fd, timeout=15.0)
        finally:
            try:
                os.close(r_fd)
            except OSError:
                pass
            status = _waitpid_bounded(pid, timeout=5.0)
        assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0

    report = json.loads(raw.decode("utf-8"))
    for name in ("bind_enforcer_id", "bind_version_marker", "rebind_version_marker", "append_reconcile_log"):
        assert "inherited across fork()" in report[name], (
            f"child {name} must refuse via fork PID check BEFORE path lock; got: {report[name]!r}"
        )
    assert float(report["_elapsed"]) < 1.0, f"child waited on path lock instead of failing fast: {report}"
    _close_if_supported(g)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX os.fork required")
def test_mustfail_r1x_3c_forked_child_refuses_attaching_opt_out_file_backed_store(tmp_path):
    """Fix 3c (MUST FAIL on r1w-b, PASS on r1x):
    A forked child attaching `exclusive_owner=False` file-backed `VersionStore`/`FenceStore`
    handles to `GateVerifier(...)` MUST be refused immediately at `GateVerifier.__init__`:
    - On r1w-b: `GateVerifier.__init__` only ran `_check_owner_process` when `_exclusive_owner=True`,
      so construction succeeded in the child!
    - On r1x: `GateVerifier.__init__` runs `_check_owner_process` for ALL file-backed stores."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g)
    del g

    vs_opt = G.VersionStore(path=vp, exclusive_owner=False)
    fs_opt = G.FenceStore(path=fp, exclusive_owner=False)

    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        try:
            try:
                G.GateVerifier(
                    pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
                    verify=_verify,
                    versions=vs_opt,
                    fence_store=fs_opt,
                    head=head,
                    public_records=public,
                    clock=lambda: NOW,
                    require_reconcile=False,
                    enforcer_set=("e1",),
                    enforcer_id="e1",
                )
                msg = "CONSTRUCTED"
            except G.GateRefused as exc:
                msg = f"REFUSED:{exc}"
            os.write(w_fd, msg.encode("utf-8"))
            os.close(w_fd)
            os._exit(0)
        except BaseException:
            os._exit(99)

    os.close(w_fd)
    try:
        raw = _read_pipe_bounded(r_fd, timeout=5.0).decode("utf-8")
    finally:
        try:
            os.close(r_fd)
        except OSError:
            pass
        status = _waitpid_bounded(pid, timeout=5.0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    assert raw.startswith("REFUSED:") and "inherited across fork()" in raw, (
        f"child attaching exclusive_owner=False file-backed stores must raise fork GateRefused; got {raw!r}"
    )
    vs_opt.close()
    fs_opt.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX os.fork required")
def test_mustfail_r1x_3d_release_owner_lock_requires_confirmed_pid_and_pid_guard_without_hook(tmp_path):
    """Fix 3d (MUST FAIL on r1w-b, PASS on r1x):
    Part A: `_release_owner_lock(dup_fd, owner_pid=None)` must NOT call `LOCK_UN` (confirmed by a
    third subprocess still seeing `'already owned'`).
    Part B: Even when `_LIVE_OWNER_STORES` does NOT contain the stores (simulating a C-level fork
    where Python's `after_in_child` hook does not run), child `close()` + `__del__()` still skip
    `LOCK_UN` via the `_release_owner_lock` PID guard and preserve the live parent's flock."""
    g, _public, _head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Part A: dup parent's owner fd and call _release_owner_lock(..., owner_pid=None)
    assert vs._owner_fd is not None and fs._owner_fd is not None
    dup_v = os.dup(vs._owner_fd)
    dup_f = os.dup(fs._owner_fd)
    try:
        G._release_owner_lock(dup_v, owner_pid=None)
        G._release_owner_lock(dup_f, owner_pid=None)
        probe_a = _probe_owner_lock_subprocess(vp, fp)
    finally:
        for dfd in (dup_v, dup_f):
            try:
                os.close(dfd)
            except OSError:
                pass
    assert "already owned" in probe_a["vs"] and "already owned" in probe_a["fs"], (
        f"_release_owner_lock(fd, owner_pid=None) must NEVER call LOCK_UN; got {probe_a}"
    )

    # Part B: bypass after_in_child hook by removing stores from _LIVE_OWNER_STORES before fork
    G._LIVE_OWNER_STORES.discard(vs)
    G._LIVE_OWNER_STORES.discard(fs)
    try:
        pid = os.fork()
        if pid == 0:
            try:
                # Verify after_in_child did NOT clear _owner_fd, so close()/__del__() truly hit the PID guard!
                assert vs._owner_fd is not None and fs._owner_fd is not None
                vs.close()
                fs.close()
                vs.__del__()
                fs.__del__()
                os._exit(0)
            except BaseException:
                os._exit(99)
        status = _waitpid_bounded(pid, timeout=5.0)
        assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    finally:
        G._LIVE_OWNER_STORES.add(vs)
        G._LIVE_OWNER_STORES.add(fs)

    probe_b = _probe_owner_lock_subprocess(vp, fp)
    assert "already owned" in probe_b["vs"] and "already owned" in probe_b["fs"], (
        f"PID guard alone (without at-fork hook) must preserve parent lock; got {probe_b}"
    )
    _close_if_supported(g)
    probe_after = _probe_owner_lock_subprocess(vp, fp)
    assert probe_after == {"vs": "ACQUIRED", "fs": "ACQUIRED"}


def test_mustfail_r1x_3e_store_handles_refuse_copy_deepcopy_and_pickle(tmp_path):
    """Fix 3e (MUST FAIL on r1w-b, PASS on r1x):
    Shallow copy, deep copy, and pickling of `VersionStore`/`FenceStore` must fail closed with
    `GateRefused` rather than duplicating `_owner_fd` (whose GC would unlock the live handle)."""
    g, _public, _head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    for store in (vs, fs):
        with pytest.raises(G.GateRefused, match="copied or pickled"):
            copy.copy(store)
        with pytest.raises(G.GateRefused, match="copied or pickled"):
            copy.deepcopy(store)
        with pytest.raises(G.GateRefused, match="copied or pickled"):
            pickle.dumps(store)
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 4. Fix 4: Non-affirmative retired_floor readback keeps proof fail-closed
# ---------------------------------------------------------------------------


class _VersionStoreAdapter:
    """Adapter exposing VersionStore methods with post-fault configurable `retired_floor` behavior."""

    def __init__(self, inner: G.VersionStore, mode: str) -> None:
        self._inner = inner
        self._mode = mode
        self._after_fault = False

    def __getattr__(self, name: str):
        if name == "retired_floor":
            if self._mode == "missing_getter" and self._after_fault:
                raise AttributeError("retired_floor")
            return self._custom_retired_floor
        return getattr(self._inner, name)

    def _custom_retired_floor(self, route_id: str):
        if not self._after_fault:
            return self._inner.retired_floor(route_id)
        if self._mode == "returns_None":
            return None
        if self._mode == "returns_negative":
            return -1
        if self._mode == "returns_string":
            return "not-an-int"
        return self._inner.retired_floor(route_id)

    def retire_head_floor(self, route_id: str, retire_version: int) -> None:
        self._after_fault = True
        raise G.GateRefused("simulated version store write fault")


@pytest.mark.parametrize(
    "mode",
    ["missing_getter", "returns_None", "returns_negative", "returns_string"],
)
def test_mustfail_r1x_4_retire_route_non_affirmative_floor_readback_keeps_proof(tmp_path, mode):
    """Fix 4 (MUST FAIL on r1w-b, PASS on r1x):
    When `retire_head_floor()` fails and `versions.retired_floor()` is missing or returns a
    non-whole/negative value, that is NOT affirmative confirmation of absence:
    - On r1w-b: `retire_route()` treated missing/malformed readback as `floor_landed=False` and
      rolled back the retired proof (`{}`)!
    - On r1x: `retire_route()` treats non-affirmative readback as unknown (`None`), keeps the
      retired proof fail-closed, latches `_fence_error`, refuses pay, and keeps all 6 exits open."""
    g, public, head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid=f"r1x4-{mode}")
    public.publish(ret_r2)

    orig_versions = g.versions
    g.versions = _VersionStoreAdapter(vs, mode)  # type: ignore[assignment]
    try:
        out_ret = g.retire_route(ret_r2)
    finally:
        g.versions = orig_versions

    assert out_ret.applied is False and out_ret.persisted is False
    proofs = fs.load_retired_proofs()
    assert "R2" in proofs and G.record_hash(proofs["R2"]) == G.record_hash(ret_r2), (
        f"non-affirmative retired_floor ({mode}) must KEEP proof fail-closed, not roll back; got {proofs}"
    )
    assert g.authorize("R1", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 5. Fix 5: Rollback does not re-write a prior kept copy of the SAME record
# ---------------------------------------------------------------------------


def test_mustfail_r1x_5_retire_route_rollback_does_not_rewrite_same_hash_prev_proof(tmp_path, monkeypatch):
    """Fix 5 (MUST FAIL on r1w-b, PASS on r1x):
    Attempt 1: `retire_head_floor()` raises AND `retired_floor()` readback raises -> proof `ret_r2`
    is kept on disk fail-closed (also exercises the readback-error branch).
    Attempt 2: `retired_floor()` readback heals (returns `0`), `retire_head_floor()` fails BEFORE
    replace -> rollback runs:
    - On r1w-b: `prev_proof` was `ret_r2` itself, so `rollback_retired_proof()` wrote `ret_r2`
      right back onto disk while claiming `'retirement proof rolled back'`!
    - On r1x: same-hash `prev_proof` is cleared to `None`, so rollback genuinely removes `ret_r2`
      (`fs.load_retired_proofs() == {}`), and Attempt 3 succeeds cleanly without reconcile."""
    g, public, _head, _vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1x5-ret")
    public.publish(ret_r2)

    orig_retire = vs.retire_head_floor
    orig_ret_floor = vs.retired_floor

    # Attempt 1: retire_head_floor fails AND retired_floor readback fails -> proof kept + _fence_error latched
    monkeypatch.setattr(vs, "retire_head_floor", lambda r, v: (_ for _ in ()).throw(G.GateRefused("write fault 1")))
    fail_readback = {"on": False}

    def flaky_ret_floor(route_id: str) -> int:
        if fail_readback["on"]:
            raise G.GateRefused("simulated retired_floor readback EIO")
        return orig_ret_floor(route_id)

    monkeypatch.setattr(vs, "retired_floor", flaky_ret_floor)
    orig_save_ret = fs.save_retired_proof

    def arm_readback_fault(record, **kw):
        res = orig_save_ret(record, **kw)
        fail_readback["on"] = True
        return res

    monkeypatch.setattr(fs, "save_retired_proof", arm_readback_fault)
    out1 = g.retire_route(ret_r2)
    assert out1.applied is False and out1.persisted is False
    assert "R2" in fs.load_retired_proofs()
    assert g.authorize("R1", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")

    # Attempt 2: readback heals (returns 0), retire_head_floor fails pre-replace -> MUST genuinely roll back!
    fail_readback["on"] = False
    monkeypatch.setattr(fs, "save_retired_proof", orig_save_ret)
    out2 = g.retire_route(ret_r2)
    assert out2.applied is False and out2.persisted is False
    assert "rolled back" in out2.reason
    assert "R2" not in fs.load_retired_proofs(), (
        f"rollback must remove unlanded proof, not re-write same-hash prev_proof; got: {fs.load_retired_proofs()}"
    )

    # Attempt 3: fault cleared -> direct retry succeeds without reconcile (#14713(b))
    monkeypatch.setattr(vs, "retire_head_floor", orig_retire)
    out3 = g.retire_route(ret_r2)
    assert out3.applied is True and out3.persisted is True
    assert vs.retired_floor("R2") == 2
    assert "R2" in fs.load_retired_proofs()
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 6. Fix 6: Idempotent retire_route retry after landed floor + barrier
# ---------------------------------------------------------------------------


def test_mustfail_r1x_6_retire_route_retry_after_landed_floor_and_barrier_converges(tmp_path, monkeypatch):
    """Fix 6 (MUST FAIL on r1w-b, PASS on r1x):
    After a post-replace parent-dir fsync EIO (`floor_landed=True`) followed by `reconcile(None)`:
    - On r1w-b: retrying `retire_route(ret_r2)` returned `Outcome(False, '...strictly above...')`
      and left `state.top` at old open v1 forever!
    - On r1x: the floor-landed refusal advises `reconcile()`, retrying `retire_route(ret_r2)`
      after the barrier returns `Outcome(True, '...already retired...')` and updates `state.top`
      to `ret_r2` (while value acts stay refused and a different v2 retire record still refuses)."""
    g, public, head, vp, _fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1x6-ret")
    public.publish(ret_r2)

    real_replace = os.replace
    real_fsync = os.fsync
    orig_retire_head_floor = vs.retire_head_floor
    spy = {"in_retire": False, "replaced": False, "faulted": False}

    def wrapped_retire(r, v):
        spy["in_retire"] = True
        try:
            return orig_retire_head_floor(r, v)
        finally:
            spy["in_retire"] = False

    def spy_replace(src, dst, *a, **kw):
        res = real_replace(src, dst, *a, **kw)
        if spy["in_retire"] and os.fspath(dst) == os.fspath(vp):
            spy["replaced"] = True
        return res

    def spy_fsync(fd):
        if spy["in_retire"] and spy["replaced"] and not spy["faulted"]:
            spy["faulted"] = True
            raise OSError(errno.EIO, "simulated post-replace dir fsync EIO")
        return real_fsync(fd)

    monkeypatch.setattr(vs, "retire_head_floor", wrapped_retire)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)

    out_fault = g.retire_route(ret_r2)
    assert out_fault.applied is False and out_fault.persisted is False
    monkeypatch.undo()

    # Complete durability barrier via reconcile(None) after head drops R2
    head.rv.pop("R2", None)
    head.fh.pop("R2", None)
    assert g.reconcile(None).applied is True

    # Behavioural check FIRST: retry the exact same retire record -> converges idempotently!
    out_retry = g.retire_route(ret_r2)
    assert out_retry.applied is True, f"exact post-barrier retry must converge idempotently: {out_retry}"
    assert "already retired" in out_retry.reason
    assert "reconcile()" in out_fault.reason
    assert g._routes["R2"].top == ret_r2
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert g.authorize("R1", "pay", amount=10).allow is True
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Control: a DIFFERENT retire record at the same version v2 MUST STILL be refused!
    ret_r2_diff = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1x6-diff")
    out_diff = g.retire_route(ret_r2_diff)
    assert out_diff.applied is False
    assert "strictly above" in out_diff.reason
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 7. Fix 7: reconcile() surfaces post-load _journal_probe_error at final persist
# ---------------------------------------------------------------------------


def test_mustfail_r1x_7_reconcile_surfaces_post_load_journal_fault_during_final_persist(tmp_path, monkeypatch):
    """Fix 7 (MUST FAIL on r1w-b, PASS on r1x):
    `_load_fence_store()` succeeds cleanly at the start of `reconcile(None)`, then the side
    journal faults ONLY during the final `_persist_fence()` inside `reconcile(None)`:
    - On r1w-b: `reconcile(None)` only checked `self._fence_error` and returned
      `Outcome(True, 'reconciled')` while `authorize('R1', 'pay')` immediately refused!
    - On r1x: `reconcile(None)` returns `Outcome(False, ...)` surfacing the journal error while
      keeping the main-store stop durable, value acts refused, all 6 exits open, and heals on
      clean retry."""
    g, _public, head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    # Seed an active stop on R2 AND a journal file so final _persist_fence probes/compacts the journal
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1x7-stop")
    h_stop = G.record_hash(stop_r2)
    assert g.submit(stop_r2).persisted is True
    assert fs.append_stop_journal(stop_r2, base_known=True) is True
    assert jpath.is_file()

    # Fault os.lstat(jpath) ONLY once we enter _persist_fence during reconcile(None)
    arm = {"fault": False}
    orig_persist = g._persist_fence

    def spy_persist(route_id, state):
        arm["fault"] = True
        return orig_persist(route_id, state)

    real_lstat = os.lstat

    def spy_lstat(path, *a, **kw):
        if arm["fault"] and os.fspath(path) == os.fspath(jpath):
            raise OSError(errno.EIO, "Input/output error", os.fspath(jpath))
        return real_lstat(path, *a, **kw)

    monkeypatch.setattr(g, "_persist_fence", spy_persist)
    monkeypatch.setattr(os, "lstat", spy_lstat)

    out_rec = g.reconcile(None)
    assert out_rec.applied is False, (
        f"reconcile() must NOT return applied=True when final _persist_fence latched journal_probe_error: {out_rec}"
    )
    assert "journal" in out_rec.reason.lower()
    assert g.journal_probe_error is not None
    # Main-store stop remains durable on disk; value acts refused; all 6 literal exits open
    assert h_stop in fs.load_all()["R2"][0]
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert g.authorize("R2", "pay", amount=10).allow is False
    _assert_literal_six_exits_open(g, "R1")
    _assert_literal_six_exits_open(g, "R2")

    # Clear fault -> clean retry of reconcile(None) heals and opens R1 (R2 remains stopped)
    monkeypatch.undo()
    out_heal = g.reconcile(None)
    assert out_heal.applied is True, f"clean retry of reconcile(None) must heal: {out_heal}"
    assert g.journal_probe_error is None
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is False
    _close_if_supported(g)


# ---------------------------------------------------------------------------
# 8. Strengthened control / audit-Low regression tests (pass on r1w-b & r1x)
# ---------------------------------------------------------------------------


def test_control_r1x_8a_literal_six_exits_and_malformed_non_exit_inputs(tmp_path):
    """Control 8a: literal 6-exit contract independent of `G.EXIT_ACTS`, including malformed/forbidden
    non-act inputs (exits stay open; forbidden route/key_class still refused for non-exit acts)."""
    g, _public, _head, _vp, _fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _assert_literal_six_exits_open(g, "R1")
    for act in _LITERAL_SIX_EXITS:
        assert g.authorize("K", act, key_class="hosted_spend_key").allow is True
    assert g.authorize("K", "pay", amount=1).allow is False
    assert g.authorize("R1", "pay", amount=1, key_class="hosted_mainnet_work_key").allow is False
    assert g.authorize("R1", "", amount=1).allow is False
    assert g.authorize("", "pay", amount=1).allow is False
    _close_if_supported(g)


@pytest.mark.parametrize("fault_store", ["version_only", "fence_only"])
def test_control_r1x_8b_ctor_owner_lock_io_isolated_per_store(tmp_path, monkeypatch, fault_store):
    """Control 8b: isolate constructor owner-lock EROFS to ONE store at a time, assert exact
    errno diagnostic from that store, assert first reconcile outcome, and assert strict
    `already owned` contention after heal."""
    g1, public, head, vp, fp, _vs1, _fs1, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    _close_if_supported(g1)
    del g1

    target_owner = os.fspath(G._owner_lock_path(vp if fault_store == "version_only" else fp))
    real_open = os.open

    def spy_open(path, flags, mode=0o777, *a, **kw):
        if os.fspath(path) == target_owner:
            raise OSError(errno.EROFS, "Read-only file system", target_owner)
        return real_open(path, flags, mode, *a, **kw)

    monkeypatch.setattr(os, "open", spy_open)
    vs2 = G.VersionStore(path=vp)
    fs2 = G.FenceStore(path=fp)
    if fault_store == "version_only":
        assert vs2.probe_error is not None and "errno=EROFS" in vs2.probe_error
        assert fs2.probe_error is None
    else:
        assert fs2.probe_error is not None and "errno=EROFS" in fs2.probe_error
        assert vs2.probe_error is None

    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs2,
        fence_store=fs2,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        require_reconcile=False,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    _assert_literal_six_exits_open(g2, "R1")
    assert g2.authorize("R1", "pay", amount=10).allow is False

    monkeypatch.undo()
    out_rec1 = g2.reconcile(None)
    # Freshly restarted verifier has no in-memory v1 top yet; first reconcile acquires the recovered
    # store's owner lock and clears probe_error cleanly before submitting v2.
    assert out_rec1.applied is False
    assert vs2.probe_error is None
    assert fs2.probe_error is None
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid=f"r1x8b-r1-v2-{fault_store}")
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), keys=(KEY_A, KEY_B), route="R2", rid=f"r1x8b-r2-v2-{fault_store}")
    public.publish(r1_v2)
    public.publish(r2_v2)
    assert g2.submit(r1_v2).applied is True
    assert g2.submit(r2_v2).applied is True
    head.rv["R1"] = 2
    head.rv["R2"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True

    # Strict live-contention check (must say 'already owned', never 'lock failed')
    with pytest.raises(G.GateRefused, match=r"already owned"):
        G.VersionStore(path=vp)
    with pytest.raises(G.GateRefused, match=r"already owned"):
        G.FenceStore(path=fp)
    _close_if_supported(g2)


def test_control_r1x_8c_save_route_journal_fault_preserves_live_pending_clear_in_json(tmp_path, monkeypatch):
    """Control 8c: when a live guarding `pending_clear` is on disk AND a journal `lstat` EIO hits
    during `save_route()`, the new stop persists AND the live `pending_clear` remains in main JSON."""
    g, public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)

    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1x8c-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).persisted is True

    # Two-key revoke naming h1 (NOT published yet -> pending_clear[2] stays live on disk!)
    clr2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1x8c-clr2", cleared=(h1,))
    assert g.submit(clr2).persisted is True
    assert "2" in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["pending_clear"]

    # Also record a completed tombstone (v3) so save_route enters the journal-observation path
    s2 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="r1x8c-s2")
    h2 = G.record_hash(s2)
    assert g.submit(s2).persisted is True
    clr3 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="r1x8c-clr3", cleared=(h2,))
    public.publish(clr3)
    assert g.submit(clr3).persisted is True
    assert g.complete_clear("R1", 3) is True

    # Fault journal lstat and submit new one-key stop s3
    _patch_stat_for_path(monkeypatch, jpath, lambda: OSError(errno.EIO, "Input/output error", os.fspath(jpath)))
    s3 = rec(4, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="r1x8c-s3")
    h3 = G.record_hash(s3)
    out_s3 = g.submit(s3)
    assert out_s3.applied is True and out_s3.persisted is True
    disk = json.loads(fp.read_text(encoding="utf-8"))
    assert h3 in disk["routes"]["R1"]["fence"]
    assert "2" in disk["routes"]["R1"]["pending_clear"], "live guarding pending_clear[2] must be preserved in JSON"
    assert g.journal_probe_error is not None
    monkeypatch.undo()
    _close_if_supported(g)


def test_control_r1x_8d_save_retired_proof_positive_durability_and_post_commit_peer_append(tmp_path):
    """Control 8d: positive control verifying `retire_route()` succeeds (`applied=True, persisted=True`),
    writes matching durable proof + floor on disk, and allows a healthy peer journal append immediately
    after commit (releasing the journal lock cleanly)."""
    g, public, _head, _vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r1x8d-ret")
    public.publish(ret_r2)

    out_ret = g.retire_route(ret_r2)
    assert out_ret.applied is True and out_ret.persisted is True
    assert vs.retired_floor("R2") == 2
    proofs = fs.load_retired_proofs()
    assert "R2" in proofs and proofs["R2"] == ret_r2

    # Immediately after commit, a peer append on the journal lock MUST succeed cleanly
    peer = G.FenceStore(path=fp, exclusive_owner=False)
    try:
        peer_stop = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_B,), route="R1", rid="r1x8d-peer")
        assert peer.append_stop_journal(peer_stop, base_known=True) is True
        assert G.record_hash(peer_stop) in {d for _r, d, _bk in peer.load_stop_journal()}
    finally:
        peer.close()
    _close_if_supported(g)
