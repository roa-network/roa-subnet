"""The demo engine in the simulation: steps 2 to 6 without the Gazette server."""

from __future__ import annotations

from datetime import datetime, timezone

from roa.cli import demo
from roa.cli.datadir import DataDir

NOW = datetime(2026, 11, 12, 18, 0, 0, tzinfo=timezone.utc)


def run_engine(tmp_path, citizens=16, days=2, driver=None):
    datadir = DataDir(tmp_path / "roa-demo")
    datadir.create()
    lines: list[str] = []
    run = demo.Demo(mode="sim", citizens=citizens, days=days, port=8787, datadir=datadir, say=lines.append, clock=lambda: NOW, driver=driver)
    run.run()
    return run, datadir, lines


def test_the_engine_runs_two_demo_days_in_the_simulation(tmp_path):
    run, datadir, lines = run_engine(tmp_path)
    print("\n".join(lines))
    print("\n".join(run.summary(url="http://127.0.0.1:8787")))
    assert run.day_dates == ["2026-11-12", "2026-11-13"]
    assert run.read_back == {"2026-11-12": True, "2026-11-13": True}
    assert (datadir.path / "state.json").is_file()
