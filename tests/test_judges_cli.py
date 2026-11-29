"""The judges command line: the public schedule, repeating a draw, the spend report, pause and resume."""

from __future__ import annotations

import json

from _ops_util import APPROVED, pulse
from roa.judges import __main__ as cli
from roa.judges import panel
from roa.judges.budget import SpendLedger
from roa.judges.drand import seed_from_pulse


def test_schedule_command_prints_the_public_schedule_and_names_what_is_missing(capsys, monkeypatch):
    for name in ("ROA_JUDGE_SCHEDULE", "ROA_JUDGE_CLAUDE_API_KEY", "ROA_JUDGE_CLAUDE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ROA_JUDGE_ZAI_API_KEY", "FAKE-TEST-KEY-zai-0000")
    monkeypatch.setenv("ROA_JUDGE_ZAI_BASE_URL", "https://zai.judge.test/v1")
    assert cli.main(["schedule"]) == 0
    printed = capsys.readouterr().out
    out = json.loads(printed)
    assert out["draw_pool"] == list(APPROVED) and len(out["schedule_hash"]) == 64
    claude = next(f for f in out["readiness"] if f["family_id"] == "claude")
    assert claude["ready"] is False and "ROA_JUDGE_CLAUDE_API_KEY" in claude["missing"]
    assert "FAKE-TEST-KEY" not in printed and "zai.judge.test" not in printed  # names only, never values
    openai = next(f for f in out["public_schedule"]["families"] if f["family_id"] == "openai")
    assert openai["enabled"] is True  # v3: enabled by the owner's decision recorded in approval_ref
    assert cli.main(["schedule", "--strict"]) == 2  # enabled families are not ready on this machine
    assert "enabled but not ready" in capsys.readouterr().err


def test_anyone_can_repeat_a_draw_offline(capsys):
    p = pulse(1000)
    assert cli.main(["draw", "--item", "item-1", "--round", "1000", "--signature", "0x" + p.signature.hex()]) == 0
    out = json.loads(capsys.readouterr().out)
    expected = panel.draw_panel("item-1", seed_from_pulse(p), APPROVED)
    assert out["draw"] == expected.to_dict() and out["drand"]["round"] == 1000
    assert out["sampled_half"] == panel.sampled_half("item-1", seed_from_pulse(p))
    assert cli.main(["draw", "--item", "item-1", "--round", "1000", "--signature", p.signature.hex(), "--exclude", "claude"]) == 0
    assert "claude" not in [s["family_id"] for s in json.loads(capsys.readouterr().out)["draw"]["seats"]]
    assert cli.main(["draw", "--item", "item-1", "--round", "1000", "--signature", "zz"]) == 1


def test_report_pause_and_resume(tmp_path, capsys):
    db = str(tmp_path / "spend.sqlite")
    ledger = SpendLedger(db)
    call_id = ledger.reserve(item_id="i", family_id="kimi", tier="A", paid=True, worst_microusd=1000, est_in_tokens=10, max_out_tokens=10)
    ledger.settle(call_id, actual_microusd=700, in_tokens=10, out_tokens=10, outcome="ok")
    ledger.close()
    assert cli.main(["report", "--db", db]) == 0
    assert json.loads(capsys.readouterr().out)["spent_microusd"] == 700
    assert cli.main(["pause", "--db", db, "--family", "kimi", "--reason", "bill looks wrong"]) == 0
    assert "kimi" in json.loads(capsys.readouterr().out)["paused_now"]
    assert cli.main(["resume", "--db", db, "--family", "kimi", "--reason", "price page re-read by the operator"]) == 0
    assert json.loads(capsys.readouterr().out)["paused_now"] == {}
    assert cli.main(["pause", "--db", db, "--family", "grok", "--reason", "x"]) == 1
    assert cli.main(["resume", "--db", db, "--family", "kimi", "--reason", "  "]) == 1
    events = [e["kind"] for e in SpendLedger(db).report()["events"]]
    assert events == ["family-paused", "family-resumed"]
