"""The processor stays around 80 degrees, and rests at 90."""

import pytest

from lab import live_heat, promote, sprt
from lab.heat import REST, Thermometer, Thermostat


def follow(stat, temperatures, start=0.0, every=3):
    return [stat.step(t, start + i * every) for i, t in enumerate(temperatures)]


def test_ninety_degrees_means_ten_minutes_of_rest():
    s = Thermostat(14)
    assert s.step(90, 0) == "stop" and s.at_once == 1
    assert s.step(60, REST - 1) == "resting"
    assert s.step(75, REST + 1) == "resting"  # still warm
    assert s.step(65, REST + 4) == ""


def test_not_above_85_for_more_than_a_minute():
    s = Thermostat(14)
    s.at_once = 6
    said = follow(s, [87] * 20)
    assert "restart" in said and said.index("restart") * 3 <= 60 and s.at_once < 6
    s = Thermostat(14)
    s.at_once = 1
    said = follow(s, [87] * 20)
    assert "rest" in said and said.index("rest") * 3 <= 60
    assert follow(Thermostat(14), [87, 87, 84] * 30) == [""] * 90  # short peaks are fine


def test_more_games_only_while_clearly_cool_and_never_back_to_too_many():
    s = Thermostat(4)
    follow(s, [80] * 300)
    assert s.at_once == 2
    follow(s, [70] * 300, 1000)
    assert s.at_once == 4
    follow(s, [88] * 5, 2000)
    assert s.at_once == 3
    follow(s, [70] * 300, 2100)
    assert s.at_once == 3
    assert s.step(None, 9000) == "" and s.at_once == 2  # no thermometer: careful


def test_a_simulated_laptop_settles_near_80():
    """Each game adds heat, slowly, as measured here: 4 busy threads end at 100."""
    s, t, now, seen = Thermostat(14), 50.0, 0.0, []
    while now < 4 * 3600:
        games = 0 if s.resting else s.at_once
        t += (50 + 12.5 * games - t) * 0.08
        s.step(t, now, not s.resting)
        seen.append(t)
        now += 3
    assert max(seen) < 90 and 70 < sum(seen[600:]) / len(seen[600:]) < 85


def test_threads_count_as_busy_cores(tmp_path, monkeypatch):
    monkeypatch.setattr(sprt, "SPEED", tmp_path / "speed")
    (tmp_path / "speed").write_text("3")
    assert [sprt.at_once(10, t) for t in (1, 2, 4)] == [3, 1, 1]


def test_what_is_too_hot_for_the_live_bot():
    assert live_heat.judge([(i * 2, 84) for i in range(600)]) == ""
    assert "stayed" in live_heat.judge([(i * 2, 87) for i in range(40)])
    assert live_heat.judge([(i * 2, 87 if i % 20 else 80) for i in range(600)]) == ""
    assert "91" in live_heat.judge([(0, 70), (2, 91)])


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
