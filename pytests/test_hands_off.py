"""The quiet mode: the bot plays on alone, with one summary a day and real problems only."""

import time

import pytest

from bot import hands_off
from bot.store import Store
from bot.telegram import Notifier, Telegram, answer

HOUR = 3600


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("QUEEN_DRY_RUN", "1")
    store = Store(tmp_path / "g.db")
    tg = Telegram("t", "1")
    yield store, tg, Notifier(store, tg, None, "me")
    store.close()


def said(tg) -> list[str]:
    return [p.get("text", "") for m, p in tg.outbox if m in {"sendMessage", "editMessageText"}]


def game(store, name="g1", **more):
    store.add_game(name, "them", opponent_is_bot=1, clock="5+3", colour="white", **more)


def test_no_message_for_a_game_and_none_later(desk):
    store, tg, n = desk
    answer(store, "/away")
    game(store)
    n.announce_starts()
    store.update_game("g1", done=1, result="win", ended_at=time.time())
    n.finish_games()
    assert not said(tg)
    answer(store, "/back")
    n.announce_starts()
    n.finish_games()
    assert not said(tg)  # no flood of old news
    game(store, "g2")
    n.announce_starts()
    assert len(said(tg)) == 1


def test_only_real_problems_come_through(desk):
    store, tg, n = desk
    hands_off.start(store)
    for key in ("proven:x", "schedule:play:1", "loss:x", "stuck:1", "cloud-problem:1"):
        store.alert(key, key)
    for key in ("token:1", "crash:chess:1", "charger:1:1", "hot:1"):
        store.alert(key, key)
    n.send_alerts()
    assert said(tg) == ["token:1", "crash:chess:1", "charger:1:1", "hot:1"]
    hands_off.stop(store)
    n.send_alerts()
    assert len(said(tg)) == 4


def test_pinned_report_is_silent(desk):
    store, tg, n = desk
    hands_off.start(store)
    n.day_report.show({}, time.time())
    assert not said(tg) and store.get("day_shown")["time"] > time.time() - 60  # so it is not "late"


def test_a_long_time_without_a_game_is_a_problem(desk):
    store, _, _ = desk
    noon = 1798621200  # 30 December 2026, 12:00 in Dar es Salaam
    hands_off.start(store)
    store.set("heartbeat", {"time": noon, "games": [], "battery": (False, 100)})
    for hours in (0, 2.9):
        hands_off.look(store, noon + hours * HOUR)
    assert not store.open_alerts()
    hands_off.look(store, noon + 3 * HOUR)
    hands_off.look(store, noon + 4 * HOUR)
    assert [r["key"].split(":")[0] for r in store.open_alerts()] == ["idle"]


def test_a_pause_is_no_problem(desk):
    store, _, _ = desk
    hands_off.start(store)
    store.set("paused", True)
    for hours in range(9):
        hands_off.look(store, 1798621200 + hours * HOUR)
    assert not store.open_alerts()


def test_no_new_version_goes_live(desk, monkeypatch):
    from bot import github
    from lab import finals, promote

    store, _, _ = desk
    monkeypatch.setattr(promote, "Store", lambda: store)
    monkeypatch.setattr(github, "read", lambda _: {"day": finals.name(), "elo": 20})
    assert promote.final_played()
    hands_off.start(store)
    assert not promote.final_played()


def test_the_commands_answer(desk):
    store, _, _ = desk
    assert "Quiet mode" in answer(store, "/away") and hands_off.is_on(store)
    assert "Welcome back" in answer(store, "/back") and not hands_off.is_on(store)
    assert "not on" in answer(store, "/back")
