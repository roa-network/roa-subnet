"""Core build fix round 1r (Owner ruling #14265; CD-P-2295..2302).

Targets every r1r item (tests FIRST failing on unmodified r1q):
- M-1 (torn side-journal tail): a torn (half-written, lacking trailing newline) LAST line of
  `.<fence>.stopjournal` that fails to parse (UTF-8 or JSON) MUST be logged and ignored at
  replay so a crash mid-write never wedges all routes. Earlier bad lines, newline-terminated
  corrupt lines, and syntactically valid forged/bad-signature lines MUST STILL refuse.
  Subsequent journal appends after a torn tail also clean the torn tail so new stops are
  never corrupted by concatenation.
- M-2 (active-stop retirement refusal): `retire_route()` (and `submit(retire)`) MUST refuse
  with a named refusal (`active_stop_present` / `active_stop_check_unavailable`) whenever the
  route has any active or uncommitted one-key stop (local fence, uncommitted_stops, unreadable
  fence store, or uncleared head fence_hashes), before mutating any watermark or store state.
  Once operators clear active stops via a published 2-key record, retirement succeeds cleanly
  and `reconcile(None)` succeeds after a real disk-reload restart.
- L-2 (log every failed journal write): every failed side-journal write (`append_stop_journal`
  exception, caller-side `_append_unsaved_stop_journal` receiving `False` or exception, and
  `compact_stop_journal` write/unlink failure) MUST be logged at `ERROR` level with route/digest
  context while offline stops still apply in memory and freeze the route.

Every `test_mustfail_r1r_*` test fails on unmodified r1q at the behavioural/target check;
every `test_control_r1r_*` test passes on both r1q and r1r.
All restart tests perform real disk reloads and real public-API reopens (no `_routes` poking).
TEST DATA only; no network, no chain calls, no keys, no /tmp scripts.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from test_core_r1j_fixes import _CommitHead, _exits_ok
from test_core_r1o_fixes import _R1oPublic, _mk_verifier


class _DownCommitHead(_CommitHead):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.fail_commit = False

    def commit_one_key(self, record):
        if self.fail_commit:
            raise RuntimeError("head commit unreachable")
        return super().commit_one_key(record)


def _hold_lock_during(lock_path: Path, fn):
    """Hold an exclusive flock on `lock_path` in a background thread while executing `fn()`."""
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def _holder():
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_ev.set()
            release_ev.wait(timeout=10.0)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    assert locked_ev.wait(timeout=5.0)
    try:
        return fn()
    finally:
        release_ev.set()
        t.join(timeout=5.0)
        assert not t.is_alive()


# ---------------------------------------------------------------------------
# Group 1: Opus M-1 — Torn (half-written) LAST line of stop side journal
# ---------------------------------------------------------------------------


def test_mustfail_r1r_m1_torn_last_journal_line_ignored_at_replay_without_wedging_routes(tmp_path, caplog):
    """Opus M-1:
    1. R1 and R2 open at v1, reconciled.
    2. Main FenceStore lock held + head down -> valid stop_r2 appended as complete line 1 of
       `.e1.f.stopjournal` (persisted=False).
    3. Simulate a crash mid-write on a second append: write a half-written (no trailing newline)
       JSON fragment at EOF of `.e1.f.stopjournal`.
    4. Real crash + restart from disk (`g2`); heal head and reopen R1 and R2 via real public API
       (`r1_v2`, `r2_v2` published & submitted without clearing `stop_r2`, `reconcile(None)`).
    5. Behavioural assert FIRST: `g2.authorize('R1', 'pay')` MUST be ALLOWED (torn last line does
       NOT wedge all routes!), while `g2.authorize('R2', 'pay')` MUST STILL BE REFUSED (valid
       line 1 stop_r2 was replayed and enforced!).
    6. Also verify torn mid-UTF-8 EOF bytes are ignored AND appending a new stop onto a journal
       ending in a torn tail truncates the torn tail rather than corrupting the new stop."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _DownCommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Write one valid complete line to the side journal while main fence lock is held & head is down
    head.fail_commit = True
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m1-stop-r2")
    h_stop_r2 = G.record_hash(stop_r2)
    out = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_r2))
    assert out.applied is True and out.persisted is False and out.head_committed is False

    jpath = fp.parent / f".{fp.name}.stopjournal"
    assert jpath.exists()
    # Simulate mid-write crash: append a torn (no trailing newline) JSON fragment at EOF
    with open(jpath, "ab") as jf:
        jf.write(b'{"base_known":true,"record":{"acts":')

    # Real crash + restart from disk
    del g
    head.fail_commit = False
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="roa.common.gate_rv"):
        g2 = _mk_verifier(
            tmp_path,
            "e1",
            public,
            head,
            enforcers=("e1",),
            versions=G.VersionStore(path=vp),
            fence_store=G.FenceStore(path=fp),
        )
        # Reopen R1 and R2 via real public API (without clearing stop_r2)
        r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
        r2_v2 = rec(2, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v2")
        public.publish(r1_v2)
        public.publish(r2_v2)
        g2.submit(r1_v2)
        g2.submit(r2_v2)
        head.rv["R1"] = 2
        head.rv["R2"] = 2
        rec_out = g2.reconcile(None)

    # Behavioural outcomes FIRST: R1 MUST NOT be wedged; R2 MUST stay blocked by replayed line 1!
    dec_r1 = g2.authorize("R1", "pay", amount=10)
    assert dec_r1.allow is True, f"torn last journal line must NOT freeze healthy route R1: {dec_r1} (reconcile={rec_out})"
    dec_r2 = g2.authorize("R2", "pay", amount=10)
    assert dec_r2.allow is False, f"valid earlier journal stop on R2 must stay enforced: {dec_r2}"
    assert rec_out.applied is True
    assert h_stop_r2 in g2.one_key_hashes("R2")
    assert any("torn" in r.getMessage().lower() or "journal" in r.getMessage().lower() for r in caplog.records)
    assert not jpath.exists(), "compaction should remove journal file once stop_r2 is persisted"
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")

    # Part B: Torn mid-UTF-8 byte sequence at EOF (no newline) + subsequent append before compaction
    # must NOT concatenate onto the torn tail or wedge R1.
    with open(jpath, "wb") as jf:
        jf.write(b'{"base_known":true,"record":\xc3')
    stop_r2_b = rec(3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m1-stop-r2-b")
    h_stop_r2_b = G.record_hash(stop_r2_b)
    head.fail_commit = True
    out_b = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g2.submit(stop_r2_b))
    assert out_b.applied is True and out_b.persisted is False

    g2.close()
    del g2
    head.fail_commit = False
    g3 = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        versions=G.VersionStore(path=vp),
        fence_store=G.FenceStore(path=fp),
    )
    r1_v3 = rec(3, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v3")
    r2_v3 = rec(3, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v3")
    public.publish(r1_v3)
    public.publish(r2_v3)
    assert g3.submit(r1_v3).applied and g3.submit(r2_v3).applied
    head.rv["R1"] = 3
    head.rv["R2"] = 3
    assert g3.reconcile(None).applied is True
    assert g3.authorize("R1", "pay", amount=10).allow is True
    assert g3.authorize("R2", "pay", amount=10).allow is False
    assert h_stop_r2_b in g3.one_key_hashes("R2")
    assert _exits_ok(g3, "R1") and _exits_ok(g3, "R2")


def test_control_r1r_m1_earlier_or_newline_terminated_or_forged_journal_line_still_refuses(tmp_path):
    """Opus M-1 safety control (passes on both r1q and r1r):
    ONLY an unparsable final line lacking a trailing newline is ignored.
    1. A bad line BEFORE a later valid line (middle corruption) MUST refuse value acts.
    2. A bad LAST line WITH a trailing newline (completed write corrupted) MUST refuse value acts.
    3. A syntactically valid JSON final line without newline carrying a forged/bad signature MUST refuse."""
    for case in ("middle_bad", "newline_terminated_bad", "forged_no_newline"):
        sub = tmp_path / case
        sub.mkdir()
        public = _R1oPublic(zero_routes=("R1",))
        head = _DownCommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
        vp = sub / "e1.v"
        fp = sub / "e1.f"
        g = _mk_verifier(
            sub,
            "e1",
            public,
            head,
            enforcers=("e1",),
            known_routes=("R1",),
            versions=G.VersionStore.init(vp),
            fence_store=G.FenceStore.init(fp),
        )
        r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
        public.publish(r1_v1)
        assert g.submit(r1_v1).applied
        head.rv["R1"] = 1
        assert g.reconcile("R1").applied

        # Capture a valid journal line
        head.fail_commit = True
        stop_ok = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"ok-{case}")
        out = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop_ok))
        assert out.applied is True and out.persisted is False
        jpath = fp.parent / f".{fp.name}.stopjournal"
        valid_line = jpath.read_bytes()
        assert valid_line.endswith(b"\n")

        if case == "middle_bad":
            jpath.write_bytes(b'{"corrupt_earlier_line\n' + valid_line)
        elif case == "newline_terminated_bad":
            jpath.write_bytes(valid_line + b'{"corrupt_with_newline\n')
        else:
            # Valid JSON without trailing newline, but signature forged/corrupted
            obj = json.loads(valid_line.decode("utf-8"))
            obj["record"]["signatures"] = [[KEY_A, "00" * 32]]
            forged_rec = G._record_from_dict(obj["record"])
            obj["record_hash"] = G.record_hash(forged_rec)
            jpath.write_bytes(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8"))

        del g
        head.fail_commit = False
        g2 = _mk_verifier(
            sub,
            "e1",
            public,
            head,
            enforcers=("e1",),
            versions=G.VersionStore(path=vp),
            fence_store=G.FenceStore(path=fp),
        )
        r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
        public.publish(r1_v2)
        g2.submit(r1_v2)
        head.rv["R1"] = 2
        assert g2.reconcile("R1").applied is False, f"{case}: reconcile must refuse corrupt/forged journal"
        dec = g2.authorize("R1", "pay", amount=10)
        assert dec.allow is False, f"{case}: authorize must fail closed: {dec}"
        assert _exits_ok(g2, "R1")
        stop_off = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=f"off-{case}")
        assert g2.submit(stop_off).applied is True


# ---------------------------------------------------------------------------
# Group 2: Opus M-2 + Kimi M-1/L-1 — Refuse retiring a route with active stop
# ---------------------------------------------------------------------------


def test_mustfail_r1r_m2_retire_route_refuses_while_active_stop_present_and_succeeds_after_clear(tmp_path):
    """Opus M-2 + Kimi M-1/L-1:
    1. R1 and R2 open at v1, reconciled.
    2. One-key stop `stop_r2` is active on R2 (committed to head and persisted locally).
    3. Attempting to retire R2 (`retire_route` and `submit`) MUST be refused with named refusal
       `active_stop_present` without dropping R2's head watermark.
    4. Behavioural outcome FIRST: dropping R2 from head after the refused retirement MUST still
       refuse `authorize('R1', 'pay')` (watermark was NOT dropped!), whereas on unmodified r1q
       retirement wrongly succeeded, dropped the watermark, and wedged `reconcile(None)` forever.
    5. Also verify refusal for an uncommitted local stop AND an uncleared head-only stop.
    6. Once operators clear `stop_r2` via a published 2-key revoke + `complete_clear`, retirement
       succeeds, dropping R2 from head works, and after a REAL disk-reload restart + real reopen
       of R1, `reconcile(None)` succeeds and `authorize('R1', 'pay')` is allowed (R2 refused,
       exits open)."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _DownCommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied
    assert g.authorize("R1", "pay", amount=10).allow is True
    assert g.authorize("R2", "pay", amount=10).allow is True

    # Apply an active one-key stop on R2
    stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="m2-stop-r2")
    h_stop_r2 = G.record_hash(stop_r2)
    out_stop = g.submit(stop_r2)
    assert out_stop.applied is True and out_stop.persisted is True and out_stop.head_committed is True
    assert g.authorize("R2", "pay", amount=10).allow is False

    # Publish a 2-key retire record for R2 while stop_r2 is STILL active
    ret_blocked = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-blocked")
    public.publish(ret_blocked)
    out_ret_direct = g.retire_route(ret_blocked)
    out_ret_submit = g.submit(ret_blocked)

    # Behavioural check FIRST: if head drops R2 without clearing stop_r2, watermark MUST still be intact
    # so authorize('R1', 'pay') refuses (retirement was NOT applied!).
    saved_r2_rv = head.rv.pop("R2")
    saved_r2_fh = head.fh.pop("R2")
    dec_r1_unretired = g.authorize("R1", "pay", amount=10)
    assert dec_r1_unretired.allow is False, (
        f"retiring R2 with active stop must be refused so R2 watermark stays intact: {dec_r1_unretired} "
        f"(direct={out_ret_direct}, submit={out_ret_submit})"
    )
    assert out_ret_direct.applied is False
    assert "active_stop_present" in out_ret_direct.reason
    assert out_ret_submit.applied is False
    assert "active_stop_present" in out_ret_submit.reason
    assert g.versions.retired_floor("R2") == 0
    assert g.versions.head_floor("R2") == 1
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Restore R2 in head, clear stop_r2 properly via a published 2-key revoke + complete_clear
    head.rv["R2"] = saved_r2_rv
    head.fh["R2"] = saved_r2_fh
    clear_v3 = rec(
        3, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B),
        route="R2", rid="r2-clear-v3", cleared=(h_stop_r2,),
    )
    public.publish(clear_v3)
    assert g.submit(clear_v3).applied is True
    assert g.complete_clear("R2", 3) is True
    head.rv["R2"] = 3
    head.fh["R2"] = []

    # Before retiring, verify that an uncleared HEAD-ONLY stop digest on R2 also triggers active_stop_present
    foreign_stop = rec(4, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="r2-head-only-stop")
    h_foreign = G.record_hash(foreign_stop)
    head.fh["R2"] = [h_foreign]
    ret_v4 = rec(4, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-v4")
    public.publish(ret_v4)
    out_head_stop = g.retire_route(ret_v4)
    assert out_head_stop.applied is False
    assert "active_stop_present" in out_head_stop.reason

    # Clear the head-only stop -> now NO active stops remain; retirement MUST succeed!
    head.fh["R2"] = []
    out_ok = g.retire_route(ret_v4)
    assert out_ok.applied is True, f"retire_route after clearing all active stops must succeed: {out_ok}"

    # Head drops R2; real restart from disk + real reopen of R1 -> reconcile(None) MUST succeed cleanly!
    del head.rv["R2"]
    del head.fh["R2"]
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
    r1_v2 = rec(2, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v2")
    public.publish(r1_v2)
    assert g2.submit(r1_v2).applied is True
    head.rv["R1"] = 2
    rec_all = g2.reconcile(None)
    assert rec_all.applied is True, f"reconcile(None) after clean retirement + restart must succeed: {rec_all}"
    assert g2.authorize("R1", "pay", amount=10).allow is True
    assert g2.authorize("R2", "pay", amount=10).allow is False
    assert _exits_ok(g2, "R1") and _exits_ok(g2, "R2")


def test_mustfail_r1r_m2_retire_route_refuses_uncommitted_stop_and_fence_error(tmp_path):
    """Opus M-2 + Kimi M-1: retirement MUST also refuse with named refusal when R2 has an
    uncommitted stop (head down) or when the fence store has an error (cannot prove no stops)."""
    public = _R1oPublic(zero_routes=("R1", "R2"))
    head = _DownCommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    r2_v1 = rec(1, "open", scope(routes=("R2",), limit=100), route="R2", rid="r2-v1")
    public.publish(r1_v1)
    public.publish(r2_v1)
    assert g.submit(r1_v1).applied and g.submit(r2_v1).applied
    head.rv["R1"] = 1
    head.rv["R2"] = 1
    assert g.reconcile(None).applied

    # Head commit fails -> uncommitted stop on R2
    head.fail_commit = True
    stop_uncomm = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="r2-uncomm-stop")
    out_s = g.submit(stop_uncomm)
    assert out_s.applied is True and out_s.head_committed is False

    ret_v2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-uncomm")
    public.publish(ret_v2)
    out_ret = g.retire_route(ret_v2)
    del head.rv["R2"]
    del head.fh["R2"]
    # Behavioural check FIRST: watermark intact -> R1 refuses when R2 is dropped
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert out_ret.applied is False
    assert "active_stop_present" in out_ret.reason
    assert _exits_ok(g, "R1") and _exits_ok(g, "R2")

    # Part B: Corrupt/unreadable FenceStore on restart -> cannot prove R2 has no stops -> named refusal!
    sub = tmp_path / "fence_err"
    sub.mkdir()
    pub2 = _R1oPublic(zero_routes=("R1", "R2"))
    head2 = _DownCommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    vp2 = sub / "e1.v"
    fp2 = sub / "e1.f"
    ga = _mk_verifier(
        sub, "e1", pub2, head2, enforcers=("e1",), known_routes=("R1", "R2"),
        versions=G.VersionStore.init(vp2), fence_store=G.FenceStore.init(fp2),
    )
    pub2.publish(r1_v1)
    pub2.publish(r2_v1)
    assert ga.submit(r1_v1).applied and ga.submit(r2_v1).applied
    head2.rv["R1"] = 1
    head2.rv["R2"] = 1
    assert ga.reconcile(None).applied
    del ga

    fp2.write_text("{corrupt-json", encoding="utf-8")
    gb = _mk_verifier(
        sub, "e1", pub2, head2, enforcers=("e1",),
        versions=G.VersionStore(path=vp2), fence_store=G.FenceStore(path=fp2),
    )
    ret_fe = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="r2-ret-fe")
    pub2.publish(ret_fe)
    out_fe = gb.retire_route(ret_fe)
    assert out_fe.applied is False
    assert "active_stop_check_unavailable" in out_fe.reason
    assert gb.versions.retired_floor("R2") == 0
    assert gb.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(gb, "R1") and _exits_ok(gb, "R2")


# ---------------------------------------------------------------------------
# Group 3: Kimi L-2 — Log every failed journal write
# ---------------------------------------------------------------------------


def test_mustfail_r1r_l2_failed_journal_writes_are_logged_at_error_level(tmp_path, monkeypatch, caplog):
    """Kimi L-2: every failed side-journal write MUST be logged at ERROR level:
    1. Real OSError ('No space left on device') during `append_stop_journal`: stop still applies
       in memory (authorize('R1', 'pay') is refused, persisted=False, exits stay open) AND an
       ERROR log records route, digest, and OSError cause.
    2. Caller-side `_append_unsaved_stop_journal` when `append_stop_journal` returns False
       (without logging): an ERROR log records the failed journal write.
    3. `compact_stop_journal` write/unlink failure: logs at ERROR level before propagating."""
    public = _R1oPublic(zero_routes=("R1",))
    head = _DownCommitHead(rv={"R1": 0}, fh={"R1": []}, fresh=True)
    vp = tmp_path / "e1.v"
    fp = tmp_path / "e1.f"
    g = _mk_verifier(
        tmp_path,
        "e1",
        public,
        head,
        enforcers=("e1",),
        known_routes=("R1",),
        versions=G.VersionStore.init(vp),
        fence_store=G.FenceStore.init(fp),
    )
    r1_v1 = rec(1, "open", scope(routes=("R1",), limit=100), route="R1", rid="r1-v1")
    public.publish(r1_v1)
    assert g.submit(r1_v1).applied
    head.rv["R1"] = 1
    assert g.reconcile("R1").applied
    assert g.authorize("R1", "pay", amount=10).allow is True

    jpath = (fp.parent / f".{fp.name}.stopjournal").resolve()
    real_open = os.open
    real_write = os.write
    real_close = os.close
    j_fds: set[int] = set()
    fail_journal_write = True

    def spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        try:
            if Path(path).resolve() == jpath:
                j_fds.add(fd)
        except OSError:
            pass
        return fd

    def spy_write(fd, data):
        if fail_journal_write and fd in j_fds:
            raise OSError("No space left on device")
        return real_write(fd, data)

    def spy_close(fd):
        j_fds.discard(fd)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "write", spy_write)
    monkeypatch.setattr(os, "close", spy_close)

    # Part A: Real os.write failure during append_stop_journal
    head.fail_commit = True
    stop1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="l2-fail-write")
    h1 = G.record_hash(stop1)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
        out1 = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop1))

    # Behavioural outcome FIRST: offline stop still freezes route in memory; exits stay open
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert _exits_ok(g, "R1")
    assert out1.applied is True and out1.persisted is False
    err_msgs_a = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("journal" in m.lower() and "R1" in m and h1 in m and "No space left on device" in m for m in err_msgs_a), (
        f"expected ERROR log for failed journal write with route/digest/cause, got: {err_msgs_a}"
    )

    # Part B: Caller-side _append_unsaved_stop_journal logs ERROR even if append_stop_journal returns False silently
    fail_journal_write = False
    orig_append = g._fence_store.append_stop_journal
    monkeypatch.setattr(g._fence_store, "append_stop_journal", lambda *a, **kw: False)
    stop2 = rec(3, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="l2-silent-false")
    h2 = G.record_hash(stop2)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
        out2 = _hold_lock_during(fp.parent / f".{fp.name}.lock", lambda: g.submit(stop2))
    assert g.authorize("R1", "pay", amount=10).allow is False
    assert out2.applied is True and out2.persisted is False
    err_msgs_b = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("journal" in m.lower() and "R1" in m and h2 in m for m in err_msgs_b), (
        f"expected ERROR log when append_stop_journal returns False, got: {err_msgs_b}"
    )

    # Part C: compact_stop_journal failure logs at ERROR level
    monkeypatch.setattr(g._fence_store, "append_stop_journal", orig_append)
    assert g._fence_store.append_stop_journal(stop1, base_known=True) is True
    assert jpath.exists()
    monkeypatch.setattr(os, "replace", lambda *a, **kw: (_ for _ in ()).throw(OSError("simulated compact write fail")))
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="roa.common.gate_rv"):
        with pytest.raises((OSError, G.GateRefused)):
            g._fence_store.compact_stop_journal(verified_spent_by_route={})
    err_msgs_c = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("journal" in m.lower() and "compact" in m.lower() for m in err_msgs_c), (
        f"expected ERROR log for failed journal compaction write, got: {err_msgs_c}"
    )
