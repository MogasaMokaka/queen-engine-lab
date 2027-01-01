"""Our mistakes as training positions: the same bytes as the trainer's own library makes."""

import random

import chess
import chess.engine

from lab import daily_analyze, lessons

FEN = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R1BQ1RK1 b - - 0 9"
# Made with bulletformat 1.8.0 from "FEN | -137 | 1.0": White's score, and White won.
KNOWN = "6df334080c34f36d23340520001010809898888a88abbc0d8900000606000000"


def test_the_bytes_are_those_of_the_trainers_library():
    assert lessons.pack(chess.Board(FEN), 137, 0).hex() == KNOWN


def test_only_calm_positions_become_lessons():
    def asked(fen, move, wins=500, draws=300):
        wdl = chess.engine.PovWdl(chess.engine.Wdl(wins, draws, 1000 - wins - draws), chess.Board(fen).turn)
        info = {"pv": [chess.Move.from_uci(move)], "wdl": wdl}
        return lessons.lesson(chess.Board(fen), info, random.Random(1))

    assert asked(FEN, "b7b6") and len(asked(FEN, "b7b6")) == lessons.SIZE
    assert asked(FEN, "d5c4") is None  # a capture
    assert int.from_bytes(asked(FEN, "b7b6")[24:26], "little", signed=True) == 186  # 65% of the points


def test_every_real_mistake_comes_first_and_a_night_has_its_limit():
    def row(n: int, drop: int) -> dict:
        return {"fen": f"{n}", "played_uci": "a2a3", "best_uci": "a2a4", "drop_cp": drop}

    real = [row(n, 100) for n in range(3)]
    small = [row(100 + n, n % 50) for n in range(300)]
    found = lessons.next_mistakes(real, small, {"0", "299"})
    assert [r["fen"] for r in found[:2]] == ["1", "2"] and len(found) == lessons.A_NIGHT
    assert all(int(r["fen"]) >= 200 and r["drop_cp"] >= 40 for r in found[2:])  # the newest, the largest
    many = [row(n, 100) for n in range(40)]
    assert len(lessons.next_mistakes(many, small, set())) == 40  # a real mistake is never left out


def test_a_small_mistake_is_a_lesson_but_never_in_the_exam(monkeypatch):
    """A won game: one move loses 0.04 points, another one 0.2."""
    game = {"id": "g", "us": "white", "result": "won", "moves": ["e4", "e5", "Nf3", "Nc6"]}
    monkeypatch.setattr(daily_analyze, "_parse_moves", lambda g: g["moves"])
    monkeypatch.setattr(daily_analyze, "is_technical_loss", lambda _: False)
    after = {0: 100, 1: 60, 2: 60, 3: -60, 4: -60}

    class Fake:
        def analyse(self, board, limit, root_moves=None):
            worth = after[board.ply() + (1 if root_moves else 0)]
            best = chess.Move.from_uci("d2d4" if board.ply() == 0 else "d2d3")
            score = chess.engine.PovScore(chess.engine.Cp(worth), chess.WHITE)
            return {"score": score, "pv": [best]}

    found, _ = daily_analyze.analyze_game(Fake(), game)
    assert {m["played"]: m["small"] for m in found} == {"e4": True, "Nf3": False}
