"""Our mistakes as training positions: the same bytes as the trainer's own library makes."""

import random

import chess
import chess.engine

from lab import lessons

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
