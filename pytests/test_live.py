"""Engine swap, morning message and background progress."""

import time
from datetime import date, datetime

from bot import messages, progress, supervisor, telegram
from bot.settings import TZ
from bot.store import Store
from bot.telegram import Notifier, Telegram


def test_engine_swap_and_way_back(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "LIVE", tmp_path)
    store = Store(tmp_path / "x.db")
    assert supervisor.live_engine(store).name == "queen-engine.exe"
    supervisor.swap_engine(store)  # nothing waits
    assert not store.open_alerts()
    store.set("next_engine", {"file": "gone.exe", "title": "v2", "why": "x"})
    supervisor.swap_engine(store)
    assert supervisor.live_engine(store).name == "queen-engine.exe"
    (tmp_path / "v2.exe").touch()
    store.set("next_engine", {"file": "v2.exe", "name": "2", "gain": 20, "title": "v2", "why": "+20"})
    supervisor.swap_engine(store)
    assert supervisor.live_engine(store).name == "v2.exe"
    assert store.get("version")["gain"] == 20
    assert supervisor.back_to_previous(store)
    assert store.get("version")["name"] == "1"
    assert supervisor.live_engine(store).name == "queen-engine.exe"
    assert not supervisor.back_to_previous(store)
    assert len(store.open_alerts()) == 3
    store.close()


def test_morning_message_once_a_day(tmp_path):
    store = Store(tmp_path / "x.db")
    store.set("first_run", 0)
    eight = datetime(2026, 12, 29, 8, 0, 5, tzinfo=TZ)
    store.set("jobs_done", {"B_style25": eight.timestamp() - 3600, "old": eight.timestamp() - 90_000})
    store.set(
        "lab",
        {"time": time.time(), "job": "Tuning", "done": 40, "total": 400, "waiting": 2, "seconds_left": 7300},
    )
    tg = Telegram("", "1")
    n = Notifier(store, tg, None, "me")
    n.morning(eight.replace(hour=7))
    assert not tg.outbox
    n.morning(eight)
    n.morning(eight)
    assert len(tg.outbox) == 1
    text = tg.outbox[0][1]["text"]
    assert "• B_style25" in text and "• old" not in text
    assert "Tuning (40 of 400 games)" in text and "about 2 h" in text
    store.close()


def test_progress_says_when_it_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(progress, "RESULTS", tmp_path / "matches.csv")  # not tonight's real ones
    store = Store(tmp_path / "x.db")
    assert "not running" in progress.now_lines(store)[0]
    store.set("lab", {"time": time.time(), "halted": "on battery"})
    assert "waiting (on battery)" in progress.now_lines(store)[0]
    assert "No test ended" in progress.morning(store, date(2026, 12, 29), {})
    store.close()


def test_start_message_ends_with_the_tv_link(tmp_path, monkeypatch):
    monkeypatch.setattr(messages, "read_env", lambda: {"LICHESS_USERNAME": "somebot"})
    store = Store(tmp_path / "x.db")
    store.add_game("abc", "rival", opponent_is_bot=1, clock="3+2", rated=0, speed="blitz", colour="white")
    last = messages.game_start(store.game("abc")).splitlines()[-1]
    assert last == "📺 Watch all games: https://lichess.org/@/somebot/tv"
    store.close()


def test_every_menu_command_has_its_own_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(messages, "read_env", lambda: {"LICHESS_USERNAME": "jaqcusbot"})
    store = Store(tmp_path / "x.db")
    answers = {name: telegram.answer(store, f"/{name}") for name in messages.COMMANDS}
    assert list(messages.COMMANDS) == [
        "today",
        "status",
        "last",
        "stats",
        "alltime",
        "watch",
        "pause",
        "resume",
        "help",
    ]
    assert answers["watch"].endswith("https://lichess.org/@/jaqcusbot/tv")
    assert answers["help"].count("\n") == len(messages.COMMANDS)
    assert all(text != messages.HELP for name, text in answers.items() if name != "help")
    telegram.answer(store, "/pause")
    assert store.get("paused")
    telegram.answer(store, "/resume@somebot")
    assert not store.get("paused")
    store.close()


def test_menu_is_only_for_the_owner():
    tg = Telegram("", "42")
    assert telegram.show_menu(tg)
    (method, params), (button, _) = tg.outbox
    assert (method, button) == ("setMyCommands", "setChatMenuButton")
    assert params["scope"] == {"type": "chat", "chat_id": "42"}
    assert all(len(c["description"]) <= 40 for c in params["commands"])


def test_the_3_0_clock_plan_touches_nothing_else(tmp_path, monkeypatch):
    import importlib.util
    import json

    import bot.store
    from bot import github
    from bot.settings import ROOT
    from lab import clock_switch, clock_test

    file = tmp_path / "s.db"
    monkeypatch.setattr(bot.store.Store.__init__, "__defaults__", (file,))
    monkeypatch.setattr(clock_switch, "LIVE", tmp_path)
    where = ROOT / "bot" / "client" / "extra_game_handlers.py"
    spec = importlib.util.spec_from_file_location("handlers", where)
    handlers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handlers)
    store = bot.store.Store()
    store.set("engine", "v3.exe")
    store.set("engine_options", {"Threads": 4})
    row = {"elo": 40, "margin": 20, "flags": 0, "errors": 0, "long": 60}
    found = {"1": row, "2": row | {"flags": 1}}
    monkeypatch.setattr(github, "read", lambda name: found)
    assert "refused" in clock_switch.on(store, "2") and "refused" in clock_switch.on(store, "1")
    (tmp_path / clock_switch.NAME).touch()
    assert handlers.clock_plan(180, 0) == {}
    assert "plays 3+0" in clock_switch.on(store, "1")
    assert store.get("engine") == "v3c.exe" and store.get("restart_client")
    assert handlers.clock_plan(180, 0) == dict(
        (k, int(v)) for k, v in (x.split("=") for x in clock_test.options("1"))
    )
    for other in ((180, 2), (300, 0), (300, 3), (60, 1), (600, 0)):
        assert handlers.clock_plan(*other) == {}
    assert store.get("engine_options") == {"Threads": 4} and json.dumps(store.get("version")) == "null"
    clock_switch.off(store)
    assert store.get("engine") == "v3.exe" and handlers.clock_plan(180, 0) == {}
    store.set("clock_3_0", {"engine": "v3c.exe", "options": {"P X": 1}})
    store.set("engine", "v4.exe")
    assert handlers.clock_plan(180, 0) == {}
    store.close()
