"""The list of games for the planner. Made-up games, nothing is sent."""

import time

import pytest

from bot import games_page, planner
from bot.store import Store

GAME = """[White "us"]
[Black "them"]

1. e4 { [%clk 0:05:00] } ( 1. e4 { [%eval 0.00,1] } ) 1... e5 { [%clk 0:04:50] }
2. Nf3 { [%clk 0:04:58] } ( 2. Nf3 { [%eval 0.00,1] } ) 2... Nc6 { [%clk 0:04:40] }
3. Bb5 { [%clk 0:01:42] } ( 3. Bb5 { [%eval 0.21,24] } ) 1/2-1/2
"""


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, "FOLDER", tmp_path)
    monkeypatch.setattr(planner, "read_env", lambda: {})
    (tmp_path / "us vs them - g1.pgn").write_text(GAME, encoding="utf-8")
    store = Store(tmp_path / "g.db")
    yield store, tmp_path
    store.close()


def test_book_moves_and_clock_come_from_the_game(desk):
    assert games_page.from_file("g1", True, desk[1]) == {"book": 2, "left": 102.0}
    assert games_page.from_file("g1", False, desk[1]) == {"book": 0, "left": 280.0}
    assert games_page.from_file("g9", True, desk[1]) == {}


def test_only_the_live_version_is_listed(desk):
    store, folder = desk
    add = "INSERT INTO games (id, started_at, opponent, opponent_rating, colour, clock, result, rating,"
    add += " rating_diff, version) VALUES (?, ?, ?, 2600, 'white', '5+3', ?, ?, ?, ?)"
    t = time.time()
    store.db.execute(add, ("g0", t - 900, "before", "win", 2450, 5, "5"))
    store.db.execute(add, ("g1", t - 600, "them", "draw", 2457, 3, "6"))
    store.db.execute(add, ("g2", t - 10, "now", None, None, None, "6"))
    text = games_page.page(store, t, folder)
    assert "before" not in text and "0 won, 1 drawn, 0 lost" in text
    assert "them (2600)" in text and "2454 -> 2457 (+3)" in text and "| 2 | 1:42 |" in text
    assert text.index("now (2600)") < text.index("them (2600)") and "playing" in text
    assert games_page.write(store, t) and (folder / games_page.NAME).exists()


def test_a_game_that_has_just_begun_does_not_stop_the_list(desk):
    store, folder = desk
    add = "INSERT INTO games (id, started_at, opponent, version) VALUES ('g3', ?, 'new', '6')"
    store.db.execute(add, (time.time(),))
    assert "| new (?) | ? | ? | playing |" in games_page.page(store, time.time(), folder)
