"""Tournaments, from the reminder to the final place, with a pretend Lichess and clock."""

from datetime import datetime
from types import SimpleNamespace

import pytest
import requests

from bot import arena, telegram
from bot.arena import Arena
from bot.settings import TZ
from bot.store import Store
from bot.telegram import Notifier, Telegram

START = datetime(2026, 12, 29, 13, 0, tzinfo=TZ).timestamp()
RAW = {
    "id": "PZ99YuUb",
    "fullName": "Bot Arena-3+0 Blitz-12-29-26 Arena",
    "clock": {"limit": 180, "increment": 0},
    "variant": {"key": "standard"},
    "startsAt": START * 1000,
    "minutes": 60,
}


def raw(**changes):
    return {**RAW, **changes}


def at(hour, minute=0):
    return datetime(2026, 12, 29, hour, minute, tzinfo=TZ).timestamp() * 1000


class Lichess:
    def __init__(self):
        self.asked, self.listed, self.finished, self.refuse = [], [RAW], False, False

    def request(self, method, path, **kw):
        self.asked.append((method, path, kw.get("data")))
        if method == "POST" and self.refuse:
            answer = SimpleNamespace(status_code=400, text="no")
            raise requests.HTTPError(response=answer)
        if path.endswith("/arena"):
            import json

            return SimpleNamespace(text="\n".join(json.dumps(x) for x in self.listed))
        data = {
            "isFinished": self.finished,
            "nbPlayers": 12,
            "standing": {"players": [{"name": "Me", "rank": 4, "score": 7}]},
        }
        return SimpleNamespace(json=lambda: data)

    def posts(self, end):
        return [x for x in self.asked if x[0] == "POST" and x[1].endswith(end)]


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "x.db")
    w = SimpleNamespace(store=store, li=Lichess(), why="", playing=[])
    w.arena = Arena(store, w.li, w.li, "me", lambda: w.why, lambda: w.playing)
    yield w
    store.close()


def test_which_tournaments_fit():
    def fits(**changes):
        return arena.fits(arena.read(raw(**changes)))

    assert fits() and fits(startsAt=at(8)) and fits(startsAt=at(22))
    assert not fits(startsAt=at(7, 59)) and not fits(startsAt=at(22, 1)) and not fits(startsAt=at(23, 30))
    assert not fits(variant={"key": "atomic"})
    assert not fits(clock={"limit": 60, "increment": 0})
    assert fits(clock={"limit": 600, "increment": 1})
    assert arena.most_games(arena.read(RAW)) >= 16


def test_a_whole_tournament(world):
    w, a = world, world.arena
    a.step(START - 7200)
    assert w.li.posts("/team/active-bot-arena/join") and w.li.posts("PZ99YuUb/join")
    a.step(START - 7100)
    assert len(w.li.posts("PZ99YuUb/join")) == 1 and not w.store.open_alerts()
    assert arena.reserved(w.store, START - 7200) >= 16
    for t in (1800, 1700, 60):
        a.step(START - t)
    (soon,) = w.store.open_alerts()
    assert "30 minutes" in soon["text"] and "lichess.org/tournament/PZ99YuUb" in soon["text"]
    assert not arena.quiet(w.store, START - 301) and arena.quiet(w.store, START - 299)

    def asked():
        return len(w.li.posts("PZ99YuUb/join")) - 1

    # While waiting we ask again before the last request ends, but never too often.
    for t in range(0, 600, 3):
        a.step(START + t)
    assert 12 <= asked() <= 15
    before = asked()
    w.playing = ["g1"]
    w.store.add_game("g1", "x", arena="PZ99YuUb", result="win", ended_at=START, opponent_is_bot=1)
    for t in range(600, 900, 3):
        a.step(START + t)
    assert asked() == before
    w.playing = []
    a.step(START + 900)
    assert asked() == before + 1  # at once after a game
    live = w.store.get("arena_live")
    assert "Position: 4 of 12" in live["text"] and "1 games: 1 won" in live["text"]
    # Nothing more when Lichess has stopped pairing.
    a.step(START + 3595)
    assert asked() == before + 1
    a.step(START + 3610)
    assert arena.planned(w.store)  # not finished yet
    w.li.finished = True
    a.step(START + 3620)
    end = w.store.open_alerts()[-1]["text"]
    assert "Final place: 4 of 12" in end and "Points: 7" in end
    assert not arena.planned(w.store) and arena.reserved(w.store, START + 3630) == 0


def test_a_pause_leaves_and_resume_comes_back(world):
    w, a = world, world.arena
    a.step(START - 7200)
    w.why = "paused"
    a.step(START + 10)
    a.step(START + 20)
    assert len(w.li.posts("/withdraw")) == 1 and len(w.li.posts("PZ99YuUb/join")) == 1
    w.why = ""
    a.step(START + 40)
    assert len(w.li.posts("PZ99YuUb/join")) == 2


def test_refused_or_cancelled(world):
    w, a = world, world.arena
    w.li.refuse = True
    a.step(START - 7200)
    assert not arena.planned(w.store)
    w.li.refuse = False
    a.step(START - 5000)
    assert arena.planned(w.store) and len(w.li.posts("/team/active-bot-arena/join")) == 2
    w.li.listed = []
    a.step(START - 3000)
    assert not arena.planned(w.store)


def test_position_is_one_message(world):
    tg = Telegram("", "1")
    n = Notifier(world.store, tg, None, "me")
    sent = []
    tg.send = lambda text: sent.append(text) or 5
    tg.edit = lambda number, text: sent.append((number, text)) or "done"
    for text in ("a", "a", "b"):
        world.store.set("arena_live", {"id": "t", "text": text, "rank": 1, "players": 2})
        n.tournament()
    world.store.set("arena_live", {"id": "u", "text": "c", "rank": 1, "players": 2})
    n.tournament()
    assert sent == ["a", (5, "b"), "c"]
    assert "tournament" in telegram.status_text(world.store) or not arena.planned(world.store)
