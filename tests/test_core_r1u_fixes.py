"""Core build fix round 1u (owner ruling #14805 — 5 fixes from VERIFY-GPT-M1-M3.md).

Every approved fix has behavioural must-fail tests (fail on frozen r1t for the intended
behaviour, pass on r1u) plus controls:
- Fix 1 (REQUIRED / r1u-5): stop side journal `Path.exists()` -> `os.lstat` fail-closed via
  `_journal_present()` (`gate_rv.py` lines ~1350, 1454, 1510, 1521, 1524, 1538, 3262), matching C5.
- Fix 2 (M1 / r1u-1): `retire_route()` reloads the fence/stop store + side journal from disk
  first and refuses fail-closed on any error or peer-written stop/pending_clear.
- Fix 3 (Fable L1 / r1u-4): `pending_clear` prune exit on the verified active two-key record
  path drops the non-active-signers check and prunes once every named hash is in `spent` or
  absent from `fence`/`uncommitted_stops` (keeping entries whose hash is still in `fence`).
- Fix 4 (M2 / r1u-2): `recover_version_store()` calls `mark_restored()` immediately BEFORE the
  durable rebind is attempted (the r1w-1 P8 placement: it covers the post-replace fsync window),
  and reports `'stores rebound'` on post-rebind reload/readback failures.
- Fix 5 (M3 / r1u-3): `reconcile(None)` rechecks skipped `retired_dropped` routes against the
  final verified `post_head` snapshot in BOTH target-present and no-target branches, refusing
  and keeping `_reconcile_all_needed` if a retired route reappears in `rv` or has non-empty /
  non-list `fh[r]`.

TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, NOW, SPARE_A, SPARE_B, rec, scope
from test_core_r1j_fixes import _exits_ok, _verify
from test_core_r1o_fixes import _R1oPublic, _mk_verifier
from test_core_r1s_fixes import (
    _FaultHead,
    _hold_lock_during,
    _setup_open_r1_r2,
)


def _patch_stat_for_path(monkeypatch, target: Path, exc_factory):
    """Patch BOTH os.lstat and os.stat ONLY when called on `target` (never touches other paths)."""
    real_lstat = os.lstat
    real_stat = os.stat
    target_str = str(target)

    def _matches(p) -> bool:
        try:
            return os.fspath(p) == target_str
        except TypeError:
            return False

    def _wrapped_lstat(path, *args, **kwargs):
        if _matches(path):
            raise exc_factory()
        return real_lstat(path, *args, **kwargs)

    def _wrapped_stat(path, *args, **kwargs):
        if _matches(path):
            raise exc_factory()
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _wrapped_lstat)
    monkeypatch.setattr(os, "stat", _wrapped_stat)


class _MutatingHead(_FaultHead):
    """_FaultHead subclass that invokes an optional callback after the Nth head read."""

    def __init__(self, *args, on_read=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.read_count = 0
        self.on_read = on_read

    def read(self):
        self.read_count += 1
        snap = super().read()
        if self.on_read is not None:
            self.on_read(self.read_count, self)
        return snap


# ---------------------------------------------------------------------------
# Fix 1 (REQUIRED / r1u-5): stop side journal os.lstat fail-closed probe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory")),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied")),
    ],
)
def test_mustfail_r1u_1_journal_probe_oserror_fails_closed_on_restart(
    tmp_path, monkeypatch, exc_name, exc_factory
):
    """Fix 1 / r1u-5 (MUST FAIL on r1t, PASS on r1u):
    A stop written ONLY to `.stopjournal` (main FenceStore save blocked) must NEVER be dropped
    silently on restart when probing `.stopjournal` fails with ENOTDIR / EIO / EACCES:
    - On Python 3.12, `Path.exists()` swallows ENOTDIR -> r1t loses the stop and opens R2!
    - On Python 3.14, `Path.exists()` swallows ALL OSErrors (incl. EIO/EACCES)!
    - `load_stop_journal()` and `compact_stop_journal()` MUST raise `GateRefused` with
      `'stop side journal probe failed'`, and the restarted verifier MUST fail closed while
      keeping all 6 exits open."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head.fail_commit = True
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1u1-stop-{exc_name}")
    out_j = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_r2))
    assert out_j.applied is True and out_j.persisted is False
    head.fail_commit = False
    jpath = G._stop_journal_path(fp)
    assert jpath.is_file()
    del g

    _patch_stat_for_path(monkeypatch, jpath, exc_factory)

    # P10: Verifier-level behavioural asserts FIRST (before store-level pytest.raises)
    fs2 = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=fs2,
    )
    out_rec = g2.reconcile(None)
    assert out_rec.applied is False, f"reconcile must fail closed on journal probe {exc_name}: {out_rec}"
    assert "stop side journal probe failed" in out_rec.reason
    assert f"errno={exc_name}" in out_rec.reason
    dec_r2 = g2.authorize("R2", "pay", amount=10)
    assert dec_r2.allow is False, f"R2 value act must stay refused on journal probe {exc_name}: {dec_r2}"
    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is False, f"R1 value act must stay refused on journal probe {exc_name}: {dec_r1}"
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    with pytest.raises(G.GateRefused, match=f"stop side journal probe failed.*errno={exc_name}"):
        fs2.load_stop_journal()
    with pytest.raises(G.GateRefused, match=f"stop side journal probe failed.*errno={exc_name}"):
        fs2.compact_stop_journal(verified_spent_by_route={})


@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
        ("EACCES", lambda: PermissionError(errno.EACCES, "Permission denied")),
    ],
)
def test_mustfail_r1v_p10_fix1_journal_probe_py314_exists_false_fails_closed(
    tmp_path, monkeypatch, exc_name, exc_factory
):
    """P10 (3.14 semantics on ANY interpreter): patch Path.exists / os.path.exists for `.stopjournal`
    to return False (matching Python 3.14 Path.exists swallowing EIO/EACCES) while os.lstat raises
    EIO/EACCES. Any code using Path.exists/os.path.exists fails open and drops the journal stop;
    r1u/r1v uses os.lstat directly and fails closed on reconcile and value acts."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    head.fail_commit = True
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"p10-314-{exc_name}")
    out_j = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_r2))
    assert out_j.applied is True and out_j.persisted is False
    head.fail_commit = False
    jpath = G._stop_journal_path(fp)
    assert jpath.is_file()
    del g

    _patch_stat_for_path(monkeypatch, jpath, exc_factory)
    orig_os_exists = os.path.exists
    orig_path_exists = Path.exists
    jpath_str = str(jpath)

    def _py314_os_exists(p):
        try:
            if os.fspath(p) == jpath_str:
                return False
        except TypeError:
            pass
        return orig_os_exists(p)

    def _py314_path_exists(self, *args, **kwargs):
        if str(self) == jpath_str:
            return False
        return orig_path_exists(self, *args, **kwargs)

    monkeypatch.setattr(os.path, "exists", _py314_os_exists)
    monkeypatch.setattr(Path, "exists", _py314_path_exists)

    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    out_rec = g2.reconcile(None)
    assert out_rec.applied is False, f"3.14-semantics probe {exc_name} must refuse reconcile: {out_rec}"
    assert "stop side journal probe failed" in out_rec.reason
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory")),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
    ],
)
def test_mustfail_r1u_1_append_stop_journal_handles_probe_oserror(
    tmp_path, monkeypatch, caplog, exc_name, exc_factory
):
    """Fix 1 / P10 split (append case): `append_stop_journal()` with a journal probe error
    MUST NOT treat the journal as absent or overwrite/append blindly; it returns False, leaves
    journal bytes untouched, and logs ERROR mentioning the probe failure."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    stop_a = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1u1-app-{exc_name}")
    assert fs.append_stop_journal(stop_a, base_known=True) is True
    assert jpath.is_file()
    before_bytes = jpath.read_bytes()

    _patch_stat_for_path(monkeypatch, jpath, exc_factory)

    stop_b = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid=f"r1u1-app2-{exc_name}")
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        caplog.clear()
        ok_app = fs.append_stop_journal(stop_b, base_known=True)
    assert ok_app is False, f"append_stop_journal must return False on probe {exc_name}"
    monkeypatch.undo()
    assert jpath.read_bytes() == before_bytes
    assert any(
        r.levelno >= logging.ERROR and "stop side journal probe failed" in r.getMessage()
        for r in caplog.records
    ), f"expected ERROR mentioning probe failure, got: {[r.getMessage() for r in caplog.records]}"
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


@pytest.mark.parametrize(
    "exc_name,exc_factory",
    [
        ("ENOTDIR", lambda: NotADirectoryError(errno.ENOTDIR, "Not a directory")),
        ("EIO", lambda: OSError(errno.EIO, "Input/output error")),
    ],
)
def test_mustfail_r1u_1_persist_fence_handles_journal_probe_oserror(
    tmp_path, monkeypatch, caplog, exc_name, exc_factory
):
    """Fix 1 / P10 split (persist case): `_persist_fence()` via public `submit()` persists to the
    main store (`persisted=True`) while the post-save journal probe error is caught and logged as
    WARNING without touching the journal file or blocking exits."""
    g, _public, _head, _vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    stop_a = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid=f"r1u1-per-{exc_name}")
    assert fs.append_stop_journal(stop_a, base_known=True) is True
    assert jpath.is_file()
    before_bytes = jpath.read_bytes()

    _patch_stat_for_path(monkeypatch, jpath, exc_factory)

    stop_b = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid=f"r1u1-per2-{exc_name}")
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        caplog.clear()
        out_sub = g.submit(stop_b)
    assert out_sub.applied is True and out_sub.persisted is True, (
        f"main FenceStore save succeeded so submit must persist=True despite journal probe {exc_name}: {out_sub}"
    )
    monkeypatch.undo()
    assert jpath.read_bytes() == before_bytes
    assert any(
        r.levelno >= logging.ERROR
        and "side stop journal compaction failed" in r.getMessage()
        and "stop side journal probe failed" in r.getMessage()
        for r in caplog.records
    ), f"expected ERROR for journal compaction probe failure (P6), got: {[r.getMessage() for r in caplog.records]}"
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


def test_control_r1u_1_absent_journal_is_clean_and_present_journal_replays(tmp_path):
    """Fix 1 control: genuine FileNotFoundError (no journal file) returns [] / no-ops cleanly;
    a readable journal replays its stop on restart and freezes R2 while exits stay open."""
    g, public, head, vp, fp, _vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    assert not jpath.exists()
    assert fs.load_stop_journal() == []
    fs.compact_stop_journal(verified_spent_by_route={})

    head.fail_commit = True
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r1u1-ctrl-stop")
    out_j = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_r2))
    assert out_j.applied is True and out_j.persisted is False
    head.fail_commit = False
    del g

    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    assert G.record_hash(stop_r2) in g2.one_key_hashes("R2")
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# Fix 2 (M1 / r1u-1): retire_route reloads fence/stop store from disk first
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("peer_case", ["uncommitted_main", "journal_only", "pending_clear"])
def test_mustfail_r1u_2_m1_retire_route_reloads_peer_stop_or_pending_from_disk(tmp_path, peer_case):
    """Fix 2 / M1 (MUST FAIL on r1t, PASS on r1u):
    Handle A and Handle B share the same VersionStore and FenceStore. Both start clean for R2.
    Handle B writes a stop (uncommitted in main store, or side-journal only) or a pending_clear
    on R2 while head.fh['R2'] stays []. Handle A (with stale cache) calls retire_route(R2).
    - On r1t: retire_route skips reload and returns applied=True (inconsistent retire/stop state).
    - On r1u: retire_route reloads from disk first, refuses fail-closed, writes no retired_proof
      or retired_floor, and keeps all 6 exits open."""
    g_a, public, head, vp, fp, vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # Open sibling handle B on the SAME stores
    head_b = _FaultHead(rv=dict(head.rv), fh={k: list(v) for k, v in head.fh.items()}, fresh=True)
    g_b = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head_b,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp, exclusive_owner=False),  # r1w-P4: intentional peer-handle test
        fence_store=G.FenceStore(path=fp, exclusive_owner=False),
    )

    ret_ver = 2
    if peer_case == "uncommitted_main":
        head_b.fail_commit = True
        stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m1-uncomm")
        out_b = g_b.submit(stop)
        assert out_b.applied is True and out_b.head_committed is False and out_b.persisted is True
        expected_reason = "active_stop_present"
    elif peer_case == "journal_only":
        head_b.fail_commit = True
        stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m1-journal")
        out_b = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g_b.submit(stop))
        assert out_b.applied is True and out_b.head_committed is False and out_b.persisted is False
        expected_reason = "active_stop_present"
    else:
        dummy = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="m1-pend-dummy")
        rev_v2 = rec(
            2,
            "revoke",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="m1-pend-rev2",
            cleared=(G.record_hash(dummy),),
        )
        out_b = g_b.submit(rev_v2)
        assert out_b.applied is True and out_b.persisted is True
        ret_ver = 3
        expected_reason = "pending_clear_present"

    # Head fh['R2'] is still [] (B never committed to head); A's cache has NOT seen B's write!
    assert head.fh["R2"] == []
    ret_r2 = rec(
        ret_ver,
        "retire",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid=f"m1-ret-{peer_case}",
    )
    public.publish(ret_r2)

    out_ret = g_a.retire_route(ret_r2)
    assert out_ret.applied is False, f"M1 ({peer_case}): stale-cache retire_route MUST refuse: {out_ret}"
    assert expected_reason in out_ret.reason, f"M1 ({peer_case}): unexpected reason {out_ret.reason!r}"
    assert vs_a.retired_floor("R2") == 0
    assert "R2" not in fs_a.load_retired_proofs()
    assert _exits_ok(g_a, "R1") and _exits_ok(g_a, "R2")


def test_mustfail_r1u_2_m1_retire_route_refuses_when_stop_journal_corrupt_after_startup(tmp_path):
    """Fix 2 / M1 (MUST FAIL on r1t, PASS on r1u):
    Handle A starts cleanly, then `.stopjournal` becomes corrupt on disk. On r1t, retire_route
    never reloads FenceStore/side-journal and succeeds (`applied=True`). On r1u, reload fails
    closed and retire_route refuses with `active_stop_check_unavailable`."""
    g_a, public, head, vp, fp, vs_a, fs_a, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    jpath = G._stop_journal_path(fp)
    jpath.write_text("{corrupt-journal-line\n", encoding="utf-8")

    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m1-ret-corrupt-j")
    public.publish(ret_r2)

    out_ret = g_a.retire_route(ret_r2)
    assert out_ret.applied is False, f"retire_route MUST refuse on corrupt side journal: {out_ret}"
    assert "active_stop_check_unavailable" in out_ret.reason
    assert vs_a.retired_floor("R2") == 0
    assert "R2" not in fs_a.load_retired_proofs()
    assert _exits_ok(g_a, "R1") and _exits_ok(g_a, "R2")


# ---------------------------------------------------------------------------
# Fix 3 (Fable L1 / r1u-4): pending_clear prune exit via verified current two-key record
# ---------------------------------------------------------------------------


def test_mustfail_r1u_3_fable_l1_unpublished_active_revoke_pruned_by_fresh_two_key_clear(tmp_path):
    """Fix 3 / Fable L1 S1 (MUST FAIL on r1t, PASS on r1u):
    An active-key two-key revoke at v2 naming stop `h1` is accepted locally but NEVER published
    (so `complete_clear` can never succeed). A fresh verified active two-key record at v3 clears
    `h1` (moving `h1` to `spent`).
    - On r1t: pending_clear[2] is NOT pruned because v2's signers are still active, wedging
      `retire_route` forever.
    - On r1u: v3 prunes superseded pending_clear[2] on disk & in memory, and `retire_route(v4)`
      succeeds (surviving restart)."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    # 1. One-key stop s1 on R2
    s1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l1-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).applied is True
    assert h1 in g.one_key_hashes("R2")

    # 2. Active-key two-key revoke v2 naming h1, NEVER published -> pending_clear[2]
    rev_v2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="l1-rev-v2-unpub",
        cleared=(h1,),
    )
    out_rev = g.submit(rev_v2)
    assert out_rev.applied is True and out_rev.pending_clear == (h1,)
    assert g.complete_clear("R2", 2) is False  # never published!

    # 3. Fresh verified active two-key open v3 naming h1 -> clears h1 and MUST prune pending_clear[2]
    clr_v3 = rec(
        3,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="l1-clr-v3",
        cleared=(h1,),
    )
    public.publish(clr_v3)
    out_clr = g.submit(clr_v3)
    assert out_clr.applied is True
    assert g.one_key_hashes("R2") == set()
    head.rv["R2"] = 3
    head.fh["R2"] = []

    # 4. P11: behavioural retire_route assert FIRST (surviving restart), THEN on-disk JSON shape check
    del g
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    ret_v4 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="l1-ret-v4")
    public.publish(ret_v4)
    out_ret = g2.retire_route(ret_v4)
    assert out_ret.applied is True, f"retire_route after pruned pending_clear must succeed: {out_ret}"
    assert g2.versions.retired_floor("R2") == 4
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert disk_f["routes"]["R2"]["pending_clear"] == {}, (
        f"verified active two-key clear v3 must prune superseded pending_clear[2]: {disk_f['routes']['R2']['pending_clear']}"
    )
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1u_3_fable_l1_unheld_hash_after_rotation_pruned_by_fresh_two_key_record(tmp_path):
    """Fix 3 / Fable L1 S2 (MUST FAIL on r1t, PASS on r1u):
    A pending_clear names a foreign stop hash this enforcer never held in `fence`. After key
    rotation, a fresh active two-key record prunes the superseded entry because the named hash
    is absent from `fence`, unblocking `retire_route`."""
    g, public, head, vp, fp, vs, fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    foreign_stop = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="l1-foreign")
    h_foreign = G.record_hash(foreign_stop)
    rev_v2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="l1-rev-v2-rot",
        cleared=(h_foreign,),
    )
    assert g.submit(rev_v2).applied is True
    del g

    # Rotate KEY_A -> SPARE_A (KEY_A becomes retired_a)
    rotated_pins = G.Pins(
        key_a=SPARE_A,
        key_b=KEY_B,
        retired_a=frozenset({KEY_A}),
    )
    g2 = G.GateVerifier(
        pins=rotated_pins,
        verify=_verify,
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    open_v3 = rec(
        3,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(SPARE_A, KEY_B),
        route="R2",
        rid="l1-open-v3-rot",
    )
    public.publish(open_v3)
    assert g2.submit(open_v3).applied is True
    head.rv["R2"] = 3
    head.fh["R2"] = []

    # P11: behavioural retire_route assert FIRST, then on-disk JSON shape check
    ret_v4 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(SPARE_A, KEY_B), route="R2", rid="l1-ret-v4-rot")
    public.publish(ret_v4)
    out_ret = g2.retire_route(ret_v4)
    assert out_ret.applied is True, f"retire_route after S2 prune must succeed: {out_ret}"
    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert disk_f["routes"]["R2"]["pending_clear"] == {}, (
        f"pending_clear naming unheld hash must be pruned after verified active two-key v3: {disk_f['routes']['R2']['pending_clear']}"
    )
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_control_r1u_3_fable_l1_pending_clear_with_active_fence_stop_is_kept(tmp_path):
    """Fix 3 control: a pending_clear naming a hash that is STILL in `state.fence` MUST NOT be
    pruned by a fresh active two-key record that does not clear that stop."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)

    s1 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="l1-ctrl-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).applied is True

    rev_v2 = rec(
        2,
        "revoke",
        scope(routes=("R2",), acts=()),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="l1-ctrl-rev2",
        cleared=(h1,),
    )
    assert g.submit(rev_v2).applied is True

    # Fresh active two-key open v3 that does NOT clear h1
    open_v3 = rec(
        3,
        "open",
        scope(routes=("R2",), limit=100),
        keys=(KEY_A, KEY_B),
        route="R2",
        rid="l1-ctrl-open3",
        cleared=(),
    )
    public.publish(open_v3)
    assert g.submit(open_v3).applied is True
    assert h1 in g.one_key_hashes("R2")

    disk_f = json.loads(fp.read_text(encoding="utf-8"))
    assert "2" in disk_f["routes"]["R2"]["pending_clear"], (
        "pending_clear naming a still-active fence stop MUST be kept!"
    )
    assert g.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")


# ---------------------------------------------------------------------------
# Fix 4 (M2 / r1u-2): mark_restored BEFORE the durable rebind (r1w-1 P8 order) + 'stores rebound' message
# ---------------------------------------------------------------------------


def test_mustfail_r1v_p9_fix4_post_rebind_reload_fault_forces_sibling_reconcile_without_require_reconcile(
    tmp_path, monkeypatch
):
    """P9 behavioural must-fail for Fix 4 (NO spy, NO private attributes):
    Build the verifier with `require_reconcile=False`, fault the post-rebind reload once (via
    public `load_all`), then reload via `reconcile('R1')` and give sibling R2 a fresh two-key
    record above its recovery floor with a matching committed head.
    - On r1t (no `mark_restored()` after rebind): sibling R2 is authorized WITHOUT reconcile!
    - On r1u/r1v (`mark_restored()` called right after rebind): sibling R2 stays refused until
      `reconcile('R2')` succeeds, while all 6 exits remain open throughout."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    fs_intact = G.FenceStore(path=fp)
    g2 = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
        verify=_verify,
        versions=vs_new,
        fence_store=fs_intact,
        head=head,
        public_records=public,
        clock=lambda: NOW,
        enforcer_set=("e1",),
        enforcer_id="e1",
        require_reconcile=False,
    )

    rebound_seen = {"done": False, "faulted": False}
    orig_rebind = fs_intact.rebind_version_marker
    orig_load_all = fs_intact.load_all

    def _spy_rebind(*args, **kwargs):
        res = orig_rebind(*args, **kwargs)
        rebound_seen["done"] = True
        return res

    def _fault_post_rebind_load_all(*args, **kwargs):
        if rebound_seen["done"] and not rebound_seen["faulted"]:
            rebound_seen["faulted"] = True
            raise G.GateRefused("simulated post-rebind transient fence read error")
        return orig_load_all(*args, **kwargs)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", _spy_rebind)
    monkeypatch.setattr(fs_intact, "load_all", _fault_post_rebind_load_all)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="p9-r1-v2")
    public.publish(r1_v2)

    out_recov = g2.recover_version_store(r1_v2)
    assert rebound_seen["done"] is True and rebound_seen["faulted"] is True
    assert out_recov.applied is False
    assert "stores rebound" in out_recov.reason
    assert "(reloads; may still refuse)" in out_recov.reason

    # Clear the transient reload error via single-route reconcile('R1') (does NOT reconcile R2)
    out_r1_reload = g2.reconcile("R1")
    assert out_r1_reload.applied is False  # R1 still at local v0 vs head v1

    # Give sibling R2 a fresh two-key record above its recovery floor (1) with a matching head
    r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="p9-r2-v2")
    public.publish(r2_v2)
    out_sub_r2 = g2.submit(r2_v2)
    assert out_sub_r2.applied is True, f"submit(r2_v2) must succeed: {out_sub_r2}"
    head.rv["R2"] = 2
    head.fh["R2"] = []

    # Behavioural must-fail: even with require_reconcile=False, R2 MUST be refused until reconciled!
    dec_r2_before = g2.authorize("R2", "pay", amount=10)
    assert dec_r2_before.allow is False, (
        f"P9/Fix 4: sibling R2 must stay refused until reconcile() runs after post-rebind fault: {dec_r2_before}"
    )
    assert "reconcile" in dec_r2_before.reason.lower()
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Owner exit: reconcile('R2') opens R2 cleanly
    assert g2.reconcile("R2").applied is True
    assert g2.authorize("R2", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1u_4_m2_post_rebind_reload_fault_marks_restored_and_reports_stores_rebound(
    tmp_path, monkeypatch
):
    """Fix 4 / M2 placement test (MUST FAIL on r1t, PASS on r1u/r1v; see P9 behavioural test above):
    Fault public `FenceStore.load_all` ONLY on the reload immediately after `rebind_version_marker`.
    Verifies `mark_restored()` placement, `'stores rebound'` + `'(reloads; may still refuse)'`
    reason, retry semantics, and full operator recovery path."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    del g

    # Lose & replace VersionStore while FenceStore stays intact
    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    fs_intact = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=vs_new,
        fence_store=fs_intact,
    )

    rebound_seen = {"done": False, "faulted": False}
    orig_rebind = fs_intact.rebind_version_marker
    orig_load_all = fs_intact.load_all

    def _spy_rebind(*args, **kwargs):
        res = orig_rebind(*args, **kwargs)
        rebound_seen["done"] = True
        return res

    def _fault_post_rebind_load_all(*args, **kwargs):
        if rebound_seen["done"] and not rebound_seen["faulted"]:
            rebound_seen["faulted"] = True
            raise G.GateRefused("simulated post-rebind transient fence read error")
        return orig_load_all(*args, **kwargs)

    mark_calls = []
    orig_mark_restored = g2.mark_restored

    def _spy_mark_restored(*args, **kwargs):
        mark_calls.append((args, kwargs))
        return orig_mark_restored(*args, **kwargs)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", _spy_rebind)
    monkeypatch.setattr(fs_intact, "load_all", _fault_post_rebind_load_all)
    monkeypatch.setattr(g2, "mark_restored", _spy_mark_restored)

    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="m2-r1-v2")
    public.publish(r1_v2)

    out_recov = g2.recover_version_store(r1_v2)
    assert rebound_seen["done"] is True and rebound_seen["faulted"] is True
    assert out_recov.applied is False
    assert len(mark_calls) >= 1, "M2 placement: mark_restored() MUST be called before the durable rebind is attempted (r1w-1 P8 order)"
    assert "stores rebound" in out_recov.reason, (
        f"M2: post-rebind reload failure must report 'stores rebound': {out_recov.reason!r}"
    )
    assert "(reloads; may still refuse)" in out_recov.reason

    # Markers are bound on disk -> retry of recover_version_store sees already bound and healthy
    out_retry = g2.recover_version_store(r1_v2)
    assert out_retry.applied is False
    assert "already bound and healthy" in out_retry.reason

    # Both R1 and sibling R2 stay refused before operator recovery
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Operator recovery path: first reconcile() reloads FenceStore (may still refuse while R1 is at v0),
    # submit(r1_v2) raises above floor, reconcile('R1') clears reconcile for R1 -> R1 opens while sibling R2 stays frozen!
    out_first_rec = g2.reconcile(None)
    assert out_first_rec.applied is False, f"first reconcile before submit(r1_v2) is expected to refuse: {out_first_rec}"
    out_sub = g2.submit(r1_v2)
    assert out_sub.applied is True, f"post-reload submit(r1_v2) must succeed: {out_sub}"
    head.rv["R1"] = 2
    assert g2.authorize("R1", "pay", amount=10).allow is False  # still needs reconcile!
    assert g2.reconcile("R1").applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert g2.authorize("R2", "pay", amount=10).allow is False  # sibling still frozen until fresh record + reconcile
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1u_4_m2_post_rebind_spent_readback_fault_marks_restored_and_reports_stores_rebound(
    tmp_path, monkeypatch
):
    """Fix 4 / M2 second branch placement test (MUST FAIL on r1t, PASS on r1u/r1v):
    If R1's spent-proof public readback fails ONLY on the post-rebind reload (via public `read`
    wrapper, no private `_entries` poke), `mark_restored()` is still called right after rebind
    and the refusal reason reports `'stores rebound'` and `'(reloads; may still refuse)'`."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    # Create a spent stop on R1 (stop -> clear at v2)
    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="m2-s1")
    h1 = G.record_hash(s1)
    assert g.submit(s1).applied is True
    clr_v2 = rec(
        2, "open", scope(routes=("R1",), limit=100), keys=(KEY_A, KEY_B), route="R1", rid="m2-clr-v2", cleared=(h1,)
    )
    public.publish(clr_v2)
    assert g.submit(clr_v2).applied is True
    head.rv["R1"] = 2
    head.fh["R1"] = []
    assert g.reconcile(None).applied is True
    del g

    vp.unlink()
    vs_new = G.VersionStore.init(vp)
    fs_intact = G.FenceStore(path=fp)
    g2 = _mk_verifier(
        tmp_path, "e1", public, head, enforcers=("e1",), versions=vs_new, fence_store=fs_intact
    )

    drop_receipt = {"active": False}
    orig_rebind = fs_intact.rebind_version_marker
    orig_pub_read = public.read

    def _spy_rebind_drop_receipt(*args, **kwargs):
        res = orig_rebind(*args, **kwargs)
        # Drop spent proof receipt via public read() wrapper ONLY after rebind succeeded!
        drop_receipt["active"] = True
        return res

    def _wrapped_pub_read(route_id, version):
        if drop_receipt["active"] and route_id == "R1" and version == 2:
            return None
        return orig_pub_read(route_id, version)

    mark_calls = []
    orig_mark_restored = g2.mark_restored

    def _spy_mark_restored(*args, **kwargs):
        mark_calls.append(True)
        return orig_mark_restored(*args, **kwargs)

    monkeypatch.setattr(fs_intact, "rebind_version_marker", _spy_rebind_drop_receipt)
    monkeypatch.setattr(public, "read", _wrapped_pub_read)
    monkeypatch.setattr(g2, "mark_restored", _spy_mark_restored)

    r1_v3 = rec(3, "open", scope(routes=("R1",), limit=100), route="R1", rid="m2-r1-v3")
    public.publish(r1_v3)

    out_recov = g2.recover_version_store(r1_v3)
    assert out_recov.applied is False
    assert len(mark_calls) >= 1, "M2 placement: mark_restored() MUST be called before post-rebind spent-readback check"
    assert "stores rebound" in out_recov.reason, (
        f"M2: post-rebind spent-readback failure must report 'stores rebound': {out_recov.reason!r}"
    )
    assert "(reloads; may still refuse)" in out_recov.reason
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


# ---------------------------------------------------------------------------
# Fix 5 (M3 / r1u-3): recheck skipped retired_dropped routes vs post_head
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mutation", ["fh_stop_added", "rv_reappeared", "fh_non_list"])
def test_mustfail_r1u_5_m3_reconcile_refuses_when_retired_dropped_changes_before_post_head(
    tmp_path, mutation
):
    """Fix 5 / M3 target-present branch (MUST FAIL on r1t, PASS on r1u):
    R2 is cleanly retired and omitted from `raw_head` (`rv={'R1': 1}`, `fh={'R1': [], 'R2': []}`),
    so R2 enters `retired_dropped`. Between `raw_head` and `post_head`, a peer commits a stop on
    R2, reintroduces R2 in `rv`, or supplies a non-list `fh['R2']`.
    - On r1t: reconcile(None) ignores `retired_dropped` on `post_head`, returns True, and opens R1.
    - On r1u: reconcile(None) refuses and keeps `_reconcile_all_needed` set (R1 stays refused)."""
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(tmp_path)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m3-ret-r2")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g

    peer_stop = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="m3-peer-stop")
    h_peer = G.record_hash(peer_stop)

    def _mutate_after_first_read(n: int, h: _MutatingHead):
        if n == 1:
            if mutation == "fh_stop_added":
                h.fh["R2"] = [h_peer]
            elif mutation == "rv_reappeared":
                h.rv["R2"] = 3
            elif mutation == "fh_non_list":
                h.fh["R2"] = "not-a-list"

    mhead = _MutatingHead(rv={"R1": 1}, fh={"R1": [], "R2": []}, fresh=True)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        mhead,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid=f"m3-r1-v2-{mutation}")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    mhead.rv["R1"] = 2

    # Arm mutation callback right before reconcile(None) so n==1 is raw_head and n==2 is post_head
    mhead.read_count = 0
    mhead.on_read = _mutate_after_first_read

    out = g2.reconcile(None)
    assert out.applied is False, f"M3 ({mutation}): reconcile(None) MUST refuse when retired_dropped changed: {out}"
    assert "R2" in out.reason
    # Global restart reconcile flag must stay set so R1 stays refused
    assert g2.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


@pytest.mark.parametrize("mutation", ["fh_stop_added", "rv_reappeared"])
def test_mustfail_r1u_5_m3_no_target_branch_rechecks_retired_dropped_against_post_head(
    tmp_path, mutation
):
    """Fix 5 / M3 no-target branch (MUST FAIL on r1t, PASS on r1u):
    Only route R2 exists and is cleanly retired + dropped (`target_routes == []`,
    `retired_dropped == {'R2'}`). Between `raw_head` and `post_head`, R2 changes in head.
    - On r1t: no-target branch skips `post_head` completely and returns applied=True.
    - On r1u: no-target branch reads `post_head`, detects the change, refuses, and keeps
      `_reconcile_all_needed` set."""
    vdir = tmp_path / "vdir"
    fdir = tmp_path / "fdir"
    vdir.mkdir()
    fdir.mkdir()
    vp = vdir / "e1.v"
    fp = fdir / "e1.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    public = _R1oPublic(zero_routes=("R2",))
    head = _FaultHead(rv={"R2": 0}, fh={"R2": []}, fresh=True)
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R2",),
        versions=vs,
        fence_store=fs,
    )
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="m3nt-r2-v1")
    public.publish(r2_v1)
    assert g.submit(r2_v1).applied is True
    head.rv["R2"] = 1
    assert g.reconcile(None).applied is True
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m3nt-ret-r2")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g

    peer_stop = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="m3nt-peer-stop")
    h_peer = G.record_hash(peer_stop)

    def _mutate_after_first_read(n: int, h: _MutatingHead):
        if n == 1:
            if mutation == "fh_stop_added":
                h.fh["R2"] = [h_peer]
            elif mutation == "rv_reappeared":
                h.rv["R2"] = 3

    mhead = _MutatingHead(rv={}, fh={}, fresh=True)
    g2 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        mhead,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    mhead.read_count = 0
    mhead.on_read = _mutate_after_first_read

    out = g2.reconcile(None)
    assert out.applied is False, f"M3 no-target ({mutation}): reconcile(None) MUST refuse: {out}"
    assert "R2" in out.reason
    assert mhead.read_count >= 2, "M3 no-target branch must read post_head when retired_dropped is non-empty"
    # P11: prove global restart reconcile requirement stays set via public API (no private attribute poke)
    mhead.on_read = None
    mhead.rv = {"R3": 0}
    mhead.fh = {"R3": []}
    public.declare_zero("R3")
    assert g2.observe_route("R3").applied is True
    r3_v1 = rec(1, "open", scope(routes=("R3",), limit=100), route="R3", rid=f"m3nt-r3-{mutation}")
    public.publish(r3_v1)
    assert g2.submit(r3_v1).applied is True
    mhead.rv["R3"] = 1
    dec_r3 = g2.authorize("R3", "pay", amount=10)
    assert dec_r3.allow is False and "reconcile" in dec_r3.reason.lower()
    assert _exits_ok(g2, "R2") and _exits_ok(g2, "R3")


def test_control_r1u_5_m3_steady_empty_retired_dropped_reconciles_cleanly(tmp_path):
    """Fix 5 control: steady-empty retired_dropped routes pass reconcile(None) in both
    target-present (with fh['R2'] == [] or omitted) and no-target branches."""
    # Case A: R1 active + R2 retired-dropped with steady fh['R2'] == []
    sub_a = tmp_path / "case_a"
    sub_a.mkdir()
    g, public, head, vp, fp, _vs, _fs, _vdir, _fdir = _setup_open_r1_r2(sub_a)
    ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m3c-ret-a")
    public.publish(ret_r2)
    assert g.retire_route(ret_r2).applied is True
    del g

    head.rv.pop("R2", None)
    head.fh["R2"] = []
    g2 = _mk_verifier(
        sub_a, "e1", public, head, enforcers=("e1",), versions=G.VersionStore(path=vp), fence_store=G.FenceStore(path=fp)
    )
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="m3c-r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    assert g2.reconcile(None).applied is True
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Case B: no-target branch (only R2 retired-dropped, steady empty head)
    sub_b = tmp_path / "case_b"
    sub_b.mkdir()
    vp_b = sub_b / "e1.v"
    fp_b = sub_b / "e1.f"
    pub_b = _R1oPublic(zero_routes=("R2",))
    head_b = _FaultHead(rv={"R2": 0}, fh={"R2": []}, fresh=True)
    gb = _mk_verifier(
        sub_b,
        "e1",
        pub_b,
        head_b,
        enforcers=("e1",),
        known_routes=("R2",),
        versions=G.VersionStore.init(vp_b),
        fence_store=G.FenceStore.init(fp_b),
    )
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="m3c-r2-v1")
    pub_b.publish(r2_v1)
    assert gb.submit(r2_v1).applied is True
    head_b.rv["R2"] = 1
    assert gb.reconcile(None).applied is True
    ret_b = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="m3c-ret-b")
    pub_b.publish(ret_b)
    assert gb.retire_route(ret_b).applied is True
    del gb

    head_b.rv.clear()
    head_b.fh.clear()
    gb2 = _mk_verifier(
        sub_b,
        "e1",
        pub_b,
        head_b,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp_b),
        fence_store=G.FenceStore(path=fp_b),
    )
    assert gb2.reconcile(None).applied is True
    # P11: prove global reconcile requirement was cleared via public API (no private attribute poke)
    head_b.rv["R3"] = 0
    head_b.fh["R3"] = []
    pub_b.declare_zero("R3")
    assert gb2.observe_route("R3").applied is True
    r3_v1 = rec(1, "open", scope(routes=("R3",), limit=100), route="R3", rid="m3c-r3-v1")
    pub_b.publish(r3_v1)
    assert gb2.submit(r3_v1).applied is True
    head_b.rv["R3"] = 1
    assert gb2.authorize("R3", "pay", amount=10).allow is True
    assert _exits_ok(gb2, "R2") and _exits_ok(gb2, "R3")
