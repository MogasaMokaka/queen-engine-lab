"""The pinned message by day, and the change to the night report."""

import time
from datetime import datetime

import pytest

from bot import arena, day_report, matching
from bot.settings import TZ
from bot.store import Store
from bot.telegram import Telegram

NOON = datetime(2026, 12, 29, 12, 0, 10, tzinfo=TZ).timestamp()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "x.db")
    s.set("version", {"name": "3", "gain": 671})
    s.set("lab", {"time": NOON, "temperature": 76.0, "halted": "playing hours"})
    s.set("heartbeat", {"time": NOON, "games": ["open"]})
    yield s
    s.close()


def play(store, name, result, rating=2300, ours=2261, diff=5, **more):
    store.add_game(name, "Bot" + name, opponent_is_bot=1, started_at=NOON - 900)
    known = {"result": result, "ended_at": NOON - 600 + len(name), "opponent_rating": rating}
    known |= {"rated": 1, "rating": ours, "rating_diff": diff, "speed": "blitz", "done": 1, "version": "3"}
    store.update_game(name, **(known | more))


def test_the_day_report_says_what_the_owner_wants(store):
    play(store, "a", "win", ours=2266)
    play(store, "bb", "win", ours=2272, diff=6)
    play(store, "old", "loss", version="2.1")
    store.add_game("open", "Rival", opponent_is_bot=1)
    job = {
        "title": "Search: x",
        "games": 1080,
        "most": 3000,
        "score": [300, 500, 280, 6.4, 14.0],
        "left": 600,
    }
    store.set("cloud", {"now": job})
    text = day_report.text(store, (False, 100), NOON)
    for part in (
        "Version 3 today",
        "Games: 2",
        "Rating blitz: 2261 → 2272",
        "lichess.org/open",
        "GitHub: Search: x",
        "76 °C, charger plugged in",
        "Problems: none",
        "next update: 12:15",
    ):
        assert part in text, part


def test_updates_every_quarter_of_an_hour_and_gives_way_at_night(store):
    tg = Telegram("t", "1")
    report = day_report.DayReport(store, tg)
    for minute in range(16):
        report.tick(NOON + 60 * minute)
    assert [m for m, _ in tg.outbox] == ["sendMessage", "pinChatMessage", "editMessageText"]
    night = datetime(2026, 12, 29, 23, 0, 5, tzinfo=TZ)
    report.tick(night.timestamp())
    assert tg.outbox[-1][0] == "unpinChatMessage" and store.get("day_shown") is None
    morning = datetime(2026, 12, 30, 8, 0, tzinfo=TZ).timestamp()
    assert store.get("report_until") == store.get("quiet_until") == morning
    assert store.get("train_from") == night.replace(second=0).timestamp()
    report.tick(night.timestamp() + 900)
    assert store.get("day_shown") is None


def test_four_losses_in_ten_against_weaker_bots_are_reported_once(store):
    for n in range(3):
        play(store, "l" * (n + 1), "loss", rating=2200, diff=-8)
    play(store, "stronger", "loss", rating=2500, diff=-3)
    report = day_report.DayReport(store, Telegram("t", "1"))
    report.warn()
    assert not store.open_alerts()
    play(store, "llllll", "loss", rating=2200, diff=-8)
    report.warn()
    report.warn()
    assert len(store.open_alerts()) == 1


def test_new_bots_with_a_rating_of_3000_are_not_strong():
    perf = {"rating": 3000, "games": 0, "prov": True}
    assert not matching.in_range({"perfs": {"blitz": perf}}, (180, 0), 2500, 3100)
    assert matching.in_range({"perfs": {"blitz": perf | {"games": 40}}}, (180, 0), 2500, 3100)


def test_tournament_checks_and_its_end(store, monkeypatch):
    monkeypatch.setattr(arena, "battery", lambda: (False, 98))
    event = {"id": "T", "name": "Arena", "clock": [180, 0], "start": time.time(), "end": time.time() + 3600}
    store.set("arenas", {"T": event | {"joined": True}})
    now = NOON
    assert sum(x.startswith("✅") for x in arena.health(store, now)) == 4
    play(store, "w", "win", rating=2700, arena="T")
    play(store, "ll", "loss", rating=2800, arena="T")
    text = arena.final_text(store, event, {"rank": 2, "players": 30, "score": 20})
    assert "Best win: Botw (bot, 2700)" in text and "• Botll (bot, 2800)" in text and "2 of 30" in text
