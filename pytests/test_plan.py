"""The progress lines: short, true, and never with an invented time."""

import subprocess
import sys
from datetime import datetime

from bot import plan
from bot.settings import ROOT

NOW = datetime(2026, 12, 29, 15, 32, 8).timestamp()
LIVE = {
    "time": NOW - 20,
    "kaggle": {
        "queen-speed-test": {"state": "queued", "since": NOW - 67 * 60, "begun": 0},
        "queen-data": {"state": "done", "since": NOW - 99, "begun": 0},
    },
    "github": {"title": "Our own book", "games": 640, "most": 1080, "score": [1, 2, 3, 4.2, 16.0]},
    "laptop": {"job": None, "heat": 61.4, "battery": 98, "plugged_in": True},
}


def made(*commands: list[str]) -> dict:
    p = {}
    for c in commands:
        p = plan.change(p, c, NOW)
    return p


TWO = (["phase", "Research", "done"], ["phase", "Network", "working", "40"])


def test_all_lines():
    p = made(*TWO, ["now", "kaggle", "result", "16:05"], ["now", "x", "Match"], ["end", "16:40"])
    p = plan.change(p, ["next", "github", "final match"], NOW)
    assert plan.lines(p, LIVE, NOW) == [
        "15:32:08 · Phase 2 of 2 · 70% · about 1h 07m left",
        "Kaggle: GPU queue: waiting 1h 07m, result: ready in 32m 52s",
        "GitHub: Our own book, 640 of 1,080 games, +4.2 ± 16 → next: final match",
        "Laptop: free, 61 °C, battery 98%",
        "Match, no time known",
        "Last check: 20s ago",
    ]
    assert plan.lines(p, LIVE, NOW, icons=True)[1] == "✅ Research  🔄 Network"


def test_an_unknown_time_is_not_invented():
    text = "\n".join(plan.lines(made(*TWO, ["now", "a", "GPU test waits"]), {}, NOW))
    assert "GPU test waits, no time known" in text and "left" not in text and "ready in" not in text


def test_late_old_and_stopped_are_said():
    p = made(*TWO, ["now", "a", "Data", "16:05"], ["end", "16:10"])
    text = "\n".join(plan.lines(p, LIVE, NOW + 3600))
    assert "Data: late by 27 min" in text and "⚠ helper stopped" in text
    assert "⚠ plan not updated since 15:32" in text and "left" not in text
    assert "helper stopped" not in "\n".join(plan.lines(p, LIVE, NOW + 60))


def test_what_runs_fails_or_does_not_answer():
    jobs = {"queen-train-test": {"state": "running", "since": NOW - 300}}
    jobs["queen-x"] = {"state": "failed", "since": NOW - 10}
    text = "\n".join(plan.lines(made(*TWO), LIVE | {"kaggle": jobs, "problems": {"kaggle": "Timeout"}}, NOW))
    assert "practice training: running 5m" in text and "❌ x failed" in text
    assert "⚠ no answer from Kaggle" in text


def test_things_end_and_midnight_is_no_problem():
    p = made(*TWO, ["now", "a", "x", "16:00"], ["now", "a"], ["end", "01:32"])
    assert not p["now"] and "about 9h 59m left" in plan.lines(p, {}, NOW)[0]


def test_no_file_or_half_a_file_is_harmless():
    assert plan.header() == ""
    with open(plan.FILE, "w", encoding="utf-8") as f:
        f.write("{")
    assert plan.lines(plan.read(), plan.read(plan.LIVE)) == ["No plan is running"]


def test_it_runs_from_any_folder_and_without_other_packages(tmp_path):
    r = subprocess.run(
        [sys.executable, "-S", "-E", str(ROOT / "bot" / "plan.py")],
        cwd=tmp_path,
        capture_output=True,
        timeout=20,
    )
    assert r.returncode == 0 and r.stdout
