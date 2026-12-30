"""Full speed below 100 degrees, a pause from there until 90."""

import pytest

from lab import live_heat, promote, sprt
from lab.heat import Thermometer, Thermostat


def test_full_speed_below_100_degrees():
    s = Thermostat(14)
    for t in (50, 82, 85, 90, 96, 99.9):
        assert s.step(t) == "" and s.at_once == 14


def test_a_pause_at_100_until_90():
    s = Thermostat(14)
    assert [s.step(t) for t in (100, 97, 91, 90, 95)] == ["stop", "resting", "resting", "", ""]
    assert s.at_once == 14  # not fewer games afterwards


def test_without_a_thermometer_it_stays_careful():
    s = Thermostat(14)
    assert s.step(None) == "" and s.at_once == 2
    assert s.step(70) == "" and s.at_once == 14
    s.step(101)
    assert s.step(None) == "resting"


def test_threads_count_as_busy_cores(tmp_path, monkeypatch):
    monkeypatch.setattr(sprt, "SPEED", tmp_path / "speed")
    (tmp_path / "speed").write_text("3")
    assert [sprt.at_once(10, t) for t in (1, 2, 4)] == [3, 1, 1]


def test_what_is_too_hot_for_the_live_bot():
    assert live_heat.judge([(i * 2, 97) for i in range(600)]) == ""
    assert "101" in live_heat.judge([(0, 70), (2, 101)])


@pytest.mark.parametrize(("allowed", "live"), [(None, 1), (3, 3), (4, 4)])
def test_the_next_version_respects_the_measured_heat(tmp_path, monkeypatch, allowed, live):
    from bot.store import Store

    monkeypatch.setattr(promote, "Store", lambda: Store(tmp_path / "s.db"))
    monkeypatch.setattr(promote, "LIVE", tmp_path)
    monkeypatch.setattr(promote, "FILE", tmp_path / "proven.json")
    monkeypatch.setattr(promote, "examine", lambda _: "")
    monkeypatch.setattr(promote, "cloud_final", lambda *_: {"elo": 9.0, "margin": 1.0, "games": 2})
    (tmp_path / "v2.exe").write_text("")
    (tmp_path / "new.exe").write_text("")
    note = {"name": "T", "title": "Threads", "elo": 9, "margin": 1, "games": 2}
    state = {"options": {}, "live_options": {"Threads": 4}, "waiting": [note], "history": [note]}
    monkeypatch.setattr(promote, "read", lambda: state | {"program": str(tmp_path / "new.exe")})
    s = Store(tmp_path / "s.db")
    if allowed:
        s.set("cool_threads", allowed)
    promote.release(40, 1)
    assert s.get("next_engine")["options"]["Threads"] == live
    s.close()


def test_the_thermometer_answers():
    t = Thermometer().read()
    assert t is None or 10 < t < 115
