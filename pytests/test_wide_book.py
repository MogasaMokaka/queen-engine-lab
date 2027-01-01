"""The wider book: the most likely replies first, our moves compared with the best one."""

import io
import json
from pathlib import Path

import chess
import chess.engine
import pytest

from lab import book_depth, bot_openings
from lab import wide_book as wb


class Fake:
    """Every position is equal, except after 1.e4 e5 2.Ke2, which is bad for white."""

    id = {"name": "Stockfish 19"}

    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def configure(self, _):
        pass

    def analyse(self, board, limit, multipv=None):
        bad = board.piece_at(chess.E2) == chess.Piece.from_symbol("K")
        score = chess.engine.PovScore(chess.engine.Cp(-90 if bad else 0), chess.WHITE)
        moves = sorted(board.legal_moves, key=chess.Move.uci)
        return [{"score": score, "pv": [m]} for m in moves[:multipv]] if multipv else {"score": score}


def epd(moves: str) -> str:
    board = chess.Board()
    for m in moves.split():
        board.push_san(m)
    return board.epd()


@pytest.mark.parametrize("side", ["white", "black"])
def test_a_book_is_built_and_can_be_read_back(monkeypatch, side):
    monkeypatch.setattr(wb.chess.engine.SimpleEngine, "popen_uci", Fake)
    monkeypatch.setattr(wb, "tool", lambda _: "x")
    monkeypatch.setattr(wb, "our_options", dict)
    monkeypatch.setattr(wb, "MOVES", 3)
    bots = {epd(""): {"e2e4": 30, "d2d4": 10}, epd("a3"): {"e7e5": 50}, epd("a4"): {"d7d5": 50}}
    out = io.StringIO()
    builder = wb.Builder(side, bots, 1, out, {})
    builder.run(1)
    rows = [json.loads(x) for x in out.getvalue().splitlines()]
    assert 2.85 < builder.total <= 3.01  # three moves in every game, less what comes back by another way
    text = wb.lines(rows, side == "white")
    assert text and all(x.startswith(side) for x in text)
    moves, _ = book_depth.positions("\n".join(text), side == "white")
    paths = [r["path"] for r in rows]
    assert len(moves) == len({tuple(p) for p in paths})
    if side == "black":  # the first moves of the bots, the most common one first
        assert [p[0] for p in paths[:2]] == ["e2e4", "d2d4"]


def test_a_move_is_only_measured_against_the_best_one():
    assert wb.pick({"e7e5": -33}, {}, 1) == {"e7e5": -33}  # the old limit of -30 closed this line
    assert wb.pick({"a": 20, "b": 10, "c": 2}, {}, 3) == {"a": 20}
    assert wb.pick({"a": 20, "b": 17, "c": 2}, {}, 3) == {"a": 20, "b": 17}
    assert wb.pick({"a": 20, "b": 14}, {"a": -40, "b": 20}, 1) == {"b": 14}  # our engine likes it better
    assert wb.pick({"a": 20, "b": 2}, {"a": -400, "b": 200}, 1) == {"a": 20}  # but never a worse move


def test_replies_come_from_games_and_a_guess_fills_the_gaps():
    assert wb.shares({"x": 3, "y": 1}, {}) == {"x": 0.75, "y": 0.25}
    some = wb.shares({"x": 6}, {"y": 1.0})
    assert some == {"x": 0.5, "y": 0.5} and wb.shares({}, {"y": 1.0}) == {"y": 1.0}


def test_depth_of_a_game_in_the_book():
    moves, _ = book_depth.positions("white d4 d5 c4 e6 Nc3\nwhite d4 Nf6 c4", True)

    def game(text):
        board = chess.Board()
        return [board.push_san(m) for m in text.split()]

    assert book_depth.leave(moves, True, game("d4 d5 c4 c6 Nf3")) == (2, "reply", "d4 d5 c4 c6")
    assert book_depth.leave(moves, True, game("d4 d5 Nf3 c6"))[:2] == (2, "ours")
    assert book_depth.leave(moves, True, game("d4 d5 c4"))[:2] == (2, "over")


def test_only_moves_of_strong_bots_count_and_each_game_once():
    from collections import Counter, defaultdict

    counts, seen = defaultdict(Counter), set()
    players = {"white": {"rating": 2500}, "black": {"rating": 2100}}
    game = {"id": "a", "variant": "standard", "players": players, "moves": "e4 e5 Nf3"}
    assert bot_openings.add(counts, game, seen) and not bot_openings.add(counts, game, seen)
    assert counts[epd("")] == {"e2e4": 1} and epd("e4") not in counts and counts[epd("e4 e5")] == {"g1f3": 1}
    assert bot_openings.kept(counts) == {}
    assert Path(wb.BOTS).name == "bots.json"
