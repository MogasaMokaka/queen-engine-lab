"""The progress lines: short, true, and never with an invented time."""

import subprocess
import sys
from datetime import datetime

from bot import plan
from bot.settings import ROOT

NOW = datetime(2026, 12, 29, 15, 20).timestamp()


def made(*commands: list[str]) -> dict:
    p = {}
    for c in commands:
        p = plan.change(p, c, NOW)
    return p


TWO = (["phase", "Research", "done"], ["phase", "Network", "working", "40"])


def test_the_four_lines():
    p = made(*TWO, ["now", "a", "picking positions", "16:05"], ["end", "16:40"])
    assert plan.lines(p, NOW) == [
        "Phase 2 of 2 · 70% · about 1h 20m left",
        "✅ Research  🔄 Network",
        "Now: picking positions, ready about 16:05",
        "Updated 15:20",
    ]


def test_an_unknown_time_is_not_invented():
    text = "\n".join(plan.lines(made(*TWO, ["now", "a", "GPU test waits"]), NOW))
    assert "end not known yet" in text and "GPU test waits, no time known" in text


def test_old_and_late_are_said():
    p = made(*TWO, ["now", "a", "picking positions", "16:05"], ["end", "16:10"])
    text = "\n".join(plan.lines(p, NOW + 3600))
    assert "⚠ not updated since 15:20" in text and "expected 16:05, late" in text
    assert "left" not in text


def test_things_end_and_midnight_is_no_problem():
    p = made(*TWO, ["now", "a", "x", "16:00"], ["now", "a"], ["end", "01:20"])
    assert not p["now"]
    assert "about 10h 00m left" in plan.lines(p, NOW)[0]


def test_no_file_or_half_a_file_is_harmless(tmp_path):
    assert plan.header() == ""
    plan.FILE.write_text("{", encoding="utf-8")
    assert plan.lines(plan.read()) == ["No plan is running"]


def test_it_runs_from_any_folder(tmp_path):
    r = subprocess.run(
        [sys.executable, str(ROOT / "bot" / "plan.py")], cwd=tmp_path, capture_output=True, timeout=20
    )
    assert r.returncode == 0 and r.stdout
