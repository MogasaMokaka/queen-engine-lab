"""The day plan: play 08:00 to 23:00, train at night, /pause and /resume win."""

import time
from datetime import datetime

import pytest

from bot import rules, schedule, telegram
from bot.settings import TZ
from bot.store import Store
from lab import worker


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ).timestamp()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "x.db")
    yield s
    s.close()


def said(store):
    out = [r["text"] for r in store.open_alerts()]
    for r in store.open_alerts():
        store.alert_sent(r["key"])
    return out


def test_hours(store):
    plan = {(7, 59): True, (8, 0): False, (15, 0): False, (22, 59): False, (23, 0): True, (0, 0): True}
    for (hour, minute), trains in plan.items():
        assert schedule.training(store, at(29, hour, minute)) == trains, (hour, minute)


def test_resume_at_night_lasts_until_the_next_evening(store):
    for when in (at(29, 23, 30), at(30, 2)):
        schedule.resume(store, when)
        assert not schedule.training(store, when + 60)
        assert not schedule.training(store, at(30, 7))
        assert schedule.training(store, at(30, 23))
    schedule.resume(store, at(30, 12))  # by day it changes nothing about the night
    assert schedule.training(store, at(30, 23))


def test_a_pause_outlasts_the_morning(store):
    store.set("paused", True)
    plugged = (False, 100)
    assert rules.blocked_because(True, plugged, False, False, False) == "paused"
    assert rules.blocked_because(False, plugged, False, False, True) == "training hours"
    assert "tests are running" in schedule.lines(store, at(30, 9))[1]


def test_one_message_for_each_change(store):
    schedule.announce(store, False, at(29, 12))  # first start says nothing
    schedule.announce(store, True, at(29, 23))  # the game in progress goes on
    assert said(store) == [] and "playing" not in str(store.get("schedule_mode"))
    schedule.announce(store, False, at(29, 23, 4))
    schedule.announce(store, False, at(30, 3))
    assert ["🌙" in t for t in said(store)] == [True]
    schedule.announce(store, False, at(30, 8))
    schedule.announce(store, False, at(30, 9))
    assert ["☀️" in t for t in said(store)] == [True]
    store.set("paused", True)
    schedule.announce(store, False, at(30, 23))
    assert said(store) == []
    schedule.resume(store, at(31, 1))
    schedule.announce(store, False, at(31, 1))
    schedule.announce(store, False, at(31, 8))
    assert said(store) == []  # the answer to /resume was enough


def test_tests_run_when_paused_or_at_night_only(store, monkeypatch):
    store.set("heartbeat", {"time": time.time(), "games": []})
    night = [False]
    monkeypatch.setattr(schedule, "training", lambda *_: night[0])
    assert worker.playing_hours(store)
    store.set("paused", True)
    assert not worker.playing_hours(store)
    store.set("paused", False)
    night[0] = True
    assert not worker.playing_hours(store)
    store.set("heartbeat", {"time": time.time(), "games": ["abc"]})
    assert worker.live_bot_busy(store)  # the last game still counts


def test_status_shows_the_schedule(store):
    text = telegram.status_text(store)
    assert "Schedule: play 08:00 to 23:00" in text and "Now:" in text


def test_night_that_starts_early_and_ends_by_itself(tmp_path):
    store = Store(tmp_path / "s.db")
    store.set("schedule_mode", "play")
    schedule.pause(store)
    assert schedule.train_early(store, at(29, 18, 45)) == at(30, 8)
    for when in (at(29, 18, 46), at(29, 23), at(30, 3), at(30, 7, 59)):
        schedule.announce(store, False, when)
        assert schedule.training(store, when) and store.get("paused")
        assert "by myself at 08:00" in schedule.lines(store, when)[1]
    schedule.announce(store, False, at(30, 8))
    assert not schedule.training(store, at(30, 8)) and not store.get("paused")
    assert schedule.training(store, at(30, 23))  # the next night is a normal one


def test_newer_commands_win_over_an_early_night(tmp_path):
    store = Store(tmp_path / "s.db")
    schedule.train_early(store, at(29, 18, 45))
    schedule.pause(store)
    schedule.wake(store, at(30, 8))
    assert store.get("paused")
    schedule.train_early(store, at(29, 18, 45))
    schedule.resume(store, at(29, 19))
    assert not store.get("paused") and not schedule.training(store, at(29, 19, 1))


def test_a_few_casual_games_during_a_pause(store):
    now = at(29, 17)
    assert not schedule.casual(store, now)
    schedule.allow_casual(store, 2, 60, now)
    assert schedule.casual(store, now + 60) and not schedule.casual(store, now + 3600)
    for i in range(2):
        assert schedule.casual(store, now + 60)
        store.add_game(f"g{i}", "Rival", opponent_is_bot=1)
        store.update_game(f"g{i}", started_at=now + 5 + i)
    assert not schedule.casual(store, now + 60) and not store.get("paused")
