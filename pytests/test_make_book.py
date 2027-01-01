import io
import json

import chess
import chess.engine

from lab import make_book as mb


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

    def analyse(self, board, limit, multipv=None, root_moves=None):
        bad = board.piece_at(chess.E2) == chess.Piece.from_symbol("K")
        score = chess.engine.PovScore(chess.engine.Cp(-90 if bad else 0), chess.WHITE)
        moves = sorted(board.legal_moves, key=chess.Move.uci)
        return [{"score": score, "pv": [m]} for m in moves[: multipv or 1]] if multipv else {"score": score}


def test_a_small_book_is_built_and_read_back(monkeypatch):
    monkeypatch.setattr(mb.chess.engine.SimpleEngine, "popen_uci", Fake)
    monkeypatch.setattr(mb, "tool", lambda _: "x")
    monkeypatch.setattr(mb, "MOVES", 3)
    known = {"replies": {}, "games": [{"us": "white", "moves": ["e2e4", "e7e5", "g1f3", "b8c6"]}]}
    for side in ("white", "black"):
        out = io.StringIO()
        mb.Builder(side, known, 1, out).run(1)
        rows = [json.loads(x) for x in out.getvalue().splitlines()]
        text = mb.lines(mb.sound(rows, side == "white", mb.LIMIT), side == "white")
        assert text and all(x.startswith(side) for x in text)
        for line in text:
            board = chess.Board()
            for word in line.split()[1:]:
                board.push_san(word)
            assert board.turn != (side == "white")  # every line ends with our own move


def test_we_do_not_walk_into_a_bad_line():
    rows = [
        {"path": [], "moves": {"e2e4": 20, "d2d4": 15}},
        {"path": ["e2e4", "e7e5"], "moves": {"g1f3": -80}},  # one common reply refutes 1.e4
        {"path": ["d2d4", "d7d5"], "moves": {"c2c4": 10, "g1f3": -40}},
        {"path": ["d2d4", "g8f6"], "moves": {"c2c4": -20}},
    ]
    good = mb.sound(rows, True, -30)
    assert good[chess.Board().epd()] == {"d2d4": -20}
    assert mb.lines(good, True) == ["white d4 Nf6 c4", "white d4 d5 c4"]


def test_a_second_run_goes_on_from_the_first(monkeypatch):
    monkeypatch.setattr(mb.chess.engine.SimpleEngine, "popen_uci", Fake)
    monkeypatch.setattr(mb, "tool", lambda _: "x")
    monkeypatch.setattr(mb, "MOVES", 2)
    known, first, second = {"replies": {}, "games": []}, io.StringIO(), io.StringIO()
    mb.Builder("white", known, 1, first).run(1)
    rows = [json.loads(x) for x in first.getvalue().splitlines()]
    for r in rows:
        r["moves"] = dict.fromkeys(r["moves"], 7)
    monkeypatch.setattr(mb, "MOVES", 3)
    mb.Builder("white", known, 1, second, rows).run(1)
    again = [json.loads(x) for x in second.getvalue().splitlines()]
    kept = {tuple(r["path"]): r["moves"] for r in again}
    assert len(again) > len(rows)
    assert all(kept[tuple(r["path"])] == r["moves"] for r in rows)  # nothing is looked at twice
