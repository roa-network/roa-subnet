"""FIX-Y part 3, finding 8, the decided closes (rel1 audit 4 review H: 'single and split payments and signed refunds').

A person's signed pay decision (one payment, job k), a signed refund decision (job k) and a decided seeded split
(task s), each cut right after the escrow ledger commit and before the first durable marker / outbox save: the start
finds the kept plan matching the close and the next sweep writes the closing records (time = the ledger entry's own,
an owner ruling / v15r5l one moment), once; two restarts later nothing changed. See test_merge_fixY3_ledger_commit_seam.

Expected to FAIL on the frozen tree. Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import pytest

import test_judges_v15r5 as r5
import test_judges_v15r5i as r5i
import test_judges_v15_s1c as s1c
from test_merge_fixY3_ledger_commit_seam import cut_right_after_the_ledger_commit

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve'
ROA_JUDGES_OPEN_CATEGORIES = True
end_every_process = s1c.end_every_process
configured = r5.configured


@pytest.mark.parametrize("case", ["pay", "refund", "split"])
def test_fixY3_f8_a_decided_close_cut_right_after_the_ledger_commit_is_finished_once(tmp_path, monkeypatch, configured, case):
    host, _w, job_id, _outcome = r5i._decided(tmp_path, monkeypatch, case)
    cut_right_after_the_ledger_commit(host, job_id, r5.SETTLE_AFTER, monkeypatch)
