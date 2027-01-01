import io

import chess
import chess.pgn
import pytest

from lab import book_test as bt
from lab import cloud, jobs, match, promote

BOOK = "white d4 Nf6 c4 e6 Nc3\nwhite e4 e5 Nf3\nblack d4 Nf6 c4 e6\nblack e4 e5 Nf3 Nc6\n"


@pytest.fixture
def book(tmp_path, monkeypatch):
    (tmp_path / "own_book.txt").write_text(BOOK)
    monkeypatch.setattr(bt, "BOOK", tmp_path / "own_book.txt")


def test_games_begin_where_both_books_still_have_a_move(book):
    found = {chess.Board(f).epd() for f in bt.starts()}
    after = chess.Board()
    for m in ("d4", "Nf6"):
        after.push_san(m)
    assert after.epd() in found
    white = bt.known("white")
    assert found and all(epd in white for epd in found)


def test_the_book_is_not_tested_before_it_is_finished(book):
    assert not bt.ready()
    if not (match.ROOT / "lab" / bt.STARTS).exists():
        assert bt.NAME not in [j.name for j in jobs.JOBS]


def test_only_the_book_differs_and_the_last_option_counts():
    plan = cloud.book_setup()
    a, b = (match.engine_args(n, "x", plan[n]) for n in "ab")
    assert set(a) - set(b) == {"name=a", "option.OwnBook=true"} and "option.OwnBook=false" in b
    assert not [x for x in a if x == "option.OwnBook=false"]
    assert plan["max"] >= 2000 and "OwnBook" in promote.ONLY_LIVE


def test_the_clock_and_the_rule():
    slow = " ".join(f"{i + 1}. {w} {{ +0.10/9 0.000s }} {b} {{ -0.10/9 1.500s }}" for i, (w, b) in MOVES)
    game = chess.pgn.read_game(io.StringIO(f'[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n{slow} 1-0\n'))
    assert bt.used(game) == (0, 18)
    row = {"wins": 1, "draws": 0, "losses": 0, "elo": 12.0, "margin": 11.0, "games": 2400}
    found = bt.judge(row, [game])
    assert found["keep"] and found["clock_used_without"] == 30 and found["saved_in_3_0"] == 54
    assert not bt.judge(row | {"elo": 10.0}, [game])["keep"]
    assert not bt.judge(row | {"games": 2000}, [game])["keep"]


MOVES = list(enumerate([("Nf3", "Nf6"), ("Ng1", "Ng8")] * 6))


def test_a_clear_answer_ends_it_early_and_decides():
    row = {"wins": 30, "draws": 40, "losses": 30, "elo": 0.0, "margin": 40.0, "games": 100}
    assert bt.judge(row, [], "PASSED")["keep"] and not bt.judge(row, [], "FAILED")["keep"]
    assert not bt.judge(row, [])["keep"]  # not clear and not all games: nothing is decided
    assert not bt.judge(row | {"games": bt.GAMES, "elo": 20.0}, [], "FAILED")["keep"]
