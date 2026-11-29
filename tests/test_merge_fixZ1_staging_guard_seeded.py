"""FIX-Z part 1, finding Z1-c, the SEEDED REVIEW-MARK shortcut (RC2 audit review H2): verdict() on a seeded task in review
whose appeal window is open writes the panel's mark with its own pending copy (FIX-H NC-F3). With a pending copy of the
task that the journal does not hold, the shared staging guard refuses the mark: nothing changes (Desk file, journal,
review_mark_bp, the waiting copy); once that copy is gone the mark is taken.

Set-up: the DEFS test world with a Desk file (test_defs_j1_j7.test_fix5_m2_* pattern: _restart_market + _seed_delivered,
the requester's part acceptance with its criterion, then the timely panel mark). FAILS on CANDIDATE-RELEASE-2
(an earlier candidate tree): there the shortcut replaced the waiting copy. Written on a host without pytest: NOT run here.
"""

from __future__ import annotations

import pytest

import test_defs_j1_j7 as J
from _eco_util import H, NETUID, make_world
from roa.economy import market as M
from roa.economy import signed as S

GUARD = "the Desk file still holds a signed record of this job that the journal lacks"


def test_fixZ1_guard_seeded_review_mark_shortcut(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = J._restart_market(world, path)
    J._seed_delivered(world)
    m = world.market
    m.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))  # the requester's part: the panel reviews
    job = m._jobs["seed-1"]
    assert job.status == M.STATUS_REVIEW and job.review_mark_bp is None
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "seed-1", "by": world.addr("cy"),
              "reason_sha256": H, "dispute_utc": world.clock.now}
    waiting = S.seal(record, S.DOMAIN_DISPUTE, world.keys["cy"]).to_dict()  # a signed record the journal lacks
    assert waiting["payload_sha256"] not in {item.get("payload_sha256") for item in m.journal()}
    m._pending["seed-1"] = dict(waiting)
    before, journal = open(path, "rb").read(), list(m.journal())
    with pytest.raises(M.MarketError, match=GUARD) as caught:
        m.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # timely panel mark, appeal window open
    assert not isinstance(caught.value, M.MarketStopped)
    assert open(path, "rb").read() == before and list(m.journal()) == journal
    assert m._pending["seed-1"] == waiting and job.review_mark_bp is None
    del m._pending["seed-1"]
    m.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    assert job.review_mark_bp == 9000
