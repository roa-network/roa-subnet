"""Must-fail regression tests for core fix round r1av (M-B; M-A fixed in test_core_r1au_fixes.py).

Dedicated must-fail tests proving that a caller-supplied `commit_guard` whose `__exit__` returns
True can NEVER suppress a failed commit syscall (`os.replace` / `jpath.unlink`) or pre-yield
revocation across all guarded FenceStore paths:
- save_route file-backed `os.replace` failure + in-memory pre-yield revocation
- save_retired_proof file-backed `os.replace` failure
- compact_stop_journal empty-journal `jpath.unlink` and non-empty rewrite `os.replace` failures

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

import errno
from pathlib import Path
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from tests.test_core_r1aj_fixes import _close_if_supported


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


class _SuppressingMutexGuard:
    """Real mutual-exclusion context manager whose `__exit__` releases its lock and returns True
    (attempting to suppress exceptions)."""

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self.enter_count = 0
        self.exit_count = 0
        self.saw_exc_types: list[type | None] = []

    def __enter__(self) -> "_SuppressingMutexGuard":
        self._lock.acquire()
        self.enter_count += 1
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.exit_count += 1
        self.saw_exc_types.append(exc_type)
        self._lock.release()
        return True


def test_mustfail_r1av_mb_suppressing_guard_cannot_mask_save_route_replace_failure(
    tmp_path, monkeypatch
):
    """r1av M-B (MUST FAIL on core-r1au):
    1. Part A (file-backed `save_route` `os.replace` failure): a caller `commit_guard` returning
       True from `__exit__` must release its mutex and NEVER suppress `OSError` from `os.replace`;
       `save_route` must raise `GateRefused`, keep `durability_uncertain=True` and `.uncertain`
       on disk, leave disk bytes and `fs._data` unchanged, and clean up the `.tmp` file.
    2. Part B (in-memory `save_route` pre-yield revocation): when `authority_check()` turns False
       under a suppressing guard, `save_route` must raise `GateRefused('...policy_authority_invalidated...')`
       (never `RuntimeError` from a suppressed pre-yield generator), release the mutex, and leave
       in-memory `_data` unchanged."""
    w = _subdir(tmp_path, "r1av_mb_save_route")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="avmb-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="avmb-clr1",
            cleared=(h1,),
        )
        fs.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        disk_before = fp.read_bytes()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert h1 in fs._data["routes"]["R1"]["fence"]

        mu = threading.Lock()
        guard = _SuppressingMutexGuard(mu)
        orig_replace = G.os.replace

        def fail_fp_replace(src, dst):
            if Path(dst) == fp:
                raise OSError(errno.EIO, "simulated fence replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_fp_replace)
            with pytest.raises(G.GateRefused, match="durable gate store write failed"):
                fs.save_route(
                    "R1",
                    {},
                    {h1},
                    {},
                    spent_proofs={h1: clr1},
                    verified_spent={h1},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard,
                )

        assert guard.enter_count == 1 and guard.exit_count == 1
        assert guard.saw_exc_types == [OSError]
        acq = mu.acquire(blocking=False)
        assert acq is True, "r1av M-B: suppressing guard mutex was not released on replace failure"
        mu.release()
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
        assert fp.read_bytes() == disk_before
        assert h1 in fs._data["routes"]["R1"]["fence"], (
            "r1av M-B: in-memory FenceStore._data updated despite failed os.replace"
        )
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part B: in-memory save_route pre-yield revocation under a suppressing guard.
        fs_mem = G.FenceStore()
        fs_mem.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        mu_rev = threading.Lock()
        guard_rev = _SuppressingMutexGuard(mu_rev)
        with pytest.raises(G.GateRefused, match="policy_authority_invalidated"):
            fs_mem.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: not mu_rev.locked(),
                commit_guard=lambda: guard_rev,
            )
        assert guard_rev.enter_count == 1 and guard_rev.exit_count == 1
        assert guard_rev.saw_exc_types == [G._PolicyAuthorityRevoked]
        acq_rev = mu_rev.acquire(blocking=False)
        assert acq_rev is True
        mu_rev.release()
        assert h1 in fs_mem._data["routes"]["R1"]["fence"]
    finally:
        _close_if_supported(fs)


def test_mustfail_r1av_mb_suppressing_guard_cannot_mask_save_retired_proof_replace_failure(
    tmp_path, monkeypatch
):
    """r1av M-B (MUST FAIL on core-r1au):
    When `save_retired_proof` enters the guarded `os.replace` path (`used_spent_in_journal=True`)
    with a suppressing `commit_guard` and `os.replace` raises `OSError`, `_checked_commit_guard`
    must release the guard and re-raise `OSError` so `save_retired_proof` raises `GateRefused`,
    preserves `durability_uncertain=True` and `.uncertain`, leaves disk and `fs._data` unchanged,
    and removes the temp file."""
    w = _subdir(tmp_path, "r1av_mb_save_retired")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="avmb-s2")
        h2 = G.record_hash(s2)
        clr2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="avmb-clr2",
            cleared=(h2,),
        )
        ret_r2 = rec(
            3,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="avmb-ret-r2",
        )
        fs.save_route(
            "R2",
            {},
            {h2},
            {},
            spent_proofs={h2: clr2},
            verified_spent=set(),
        )
        fs.append_stop_journal(s2, base_known=True)
        disk_before = fp.read_bytes()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert "R2" not in fs._data.get("retired_proofs", {})

        mu = threading.Lock()
        guard = _SuppressingMutexGuard(mu)
        orig_replace = G.os.replace

        def fail_fp_replace(src, dst):
            if Path(dst) == fp:
                raise OSError(errno.EIO, "simulated retire replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_fp_replace)
            with pytest.raises(G.GateRefused, match="durable gate store write failed"):
                fs.save_retired_proof(
                    ret_r2,
                    verified_spent={h2},
                    verified_spent_proofs={h2: clr2},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard,
                )

        assert guard.enter_count == 1 and guard.exit_count == 1
        assert guard.saw_exc_types == [OSError]
        acq = mu.acquire(blocking=False)
        assert acq is True, "r1av M-B: suppressing guard mutex was not released on retire failure"
        mu.release()
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
        assert fp.read_bytes() == disk_before
        assert "R2" not in fs._data.get("retired_proofs", {}), (
            "r1av M-B: in-memory retired_proofs updated despite failed os.replace"
        )
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        _close_if_supported(fs)


def test_mustfail_r1av_mb_suppressing_guard_cannot_mask_compact_stop_journal_unlink_and_replace_failures(
    tmp_path, monkeypatch
):
    """r1av M-B (MUST FAIL on core-r1au):
    1. Part A (empty-journal `jpath.unlink` failure): a suppressing `commit_guard` must release
       its mutex and never suppress `OSError` from `jpath.unlink`; `compact_stop_journal` must
       raise `GateRefused('stop side journal compaction unlink failed ...')` while `.stopjournal`
       remains intact on disk.
    2. Part B (non-empty rewrite `os.replace(tmp_path, jpath)` failure): a suppressing
       `commit_guard` must release its mutex and never suppress `OSError` from `os.replace`;
       `compact_stop_journal` must raise `GateRefused('stop side journal compaction write failed ...')`,
       leave `.stopjournal` unchanged, and clean up the `.tmp` file."""
    w = _subdir(tmp_path, "r1av_mb_journal")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="avmb-j-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="avmb-j-clr1",
            cleared=(h1,),
        )
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="avmb-j-s2")

        fs.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        fs.append_stop_journal(s1, base_known=True)
        jpath = G._stop_journal_path(fp)
        assert jpath.exists()
        j_before_unlink = jpath.read_bytes()

        # Part A: empty-journal unlink failure under suppressing guard.
        mu_u = threading.Lock()
        guard_u = _SuppressingMutexGuard(mu_u)
        orig_unlink = Path.unlink

        def fail_jpath_unlink(self_path, *args, **kwargs):
            if self_path == jpath:
                raise OSError(errno.EIO, "simulated journal unlink EIO")
            return orig_unlink(self_path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "unlink", fail_jpath_unlink)
            with pytest.raises(G.GateRefused, match="stop side journal compaction unlink failed"):
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_u,
                )

        assert guard_u.enter_count == 1 and guard_u.exit_count == 1
        assert guard_u.saw_exc_types == [OSError]
        acq_u = mu_u.acquire(blocking=False)
        assert acq_u is True, "r1av M-B: suppressing guard mutex was not released on unlink failure"
        mu_u.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_unlink

        # Part B: non-empty rewrite os.replace failure under suppressing guard.
        fs.append_stop_journal(s2, base_known=True)
        j_before_replace = jpath.read_bytes()
        assert len(j_before_replace) > len(j_before_unlink)

        mu_r = threading.Lock()
        guard_r = _SuppressingMutexGuard(mu_r)
        orig_replace = G.os.replace

        def fail_jpath_replace(src, dst):
            if Path(dst) == jpath:
                raise OSError(errno.EIO, "simulated journal replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_jpath_replace)
            with pytest.raises(G.GateRefused, match="stop side journal compaction write failed"):
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_r,
                )

        assert guard_r.enter_count == 1 and guard_r.exit_count == 1
        assert guard_r.saw_exc_types == [OSError]
        acq_r = mu_r.acquire(blocking=False)
        assert acq_r is True, "r1av M-B: suppressing guard mutex was not released on replace failure"
        mu_r.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_replace
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        _close_if_supported(fs)
