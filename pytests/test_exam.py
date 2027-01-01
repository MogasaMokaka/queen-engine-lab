"""The exam for networks: the right positions, and marks that mean something."""

import chess

from lab import exam


def test_kinds():
    assert exam.kind(chess.Board()) == ""  # too early
    b = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 6")
    assert exam.kind(b, early=True) == "early" and exam.kind(chess.Board(), early=True) == ""
    b = chess.Board("r2q1rk1/ppp2ppp/2n2n2/8/8/2N2N2/PPP2PPP/R2Q1RK1 w - - 0 14")
    assert exam.kind(b) == "middle"
    assert exam.kind(chess.Board("8/5pk1/6p1/8/8/6P1/r4PK1/4R3 w - - 0 40")) == "end"
    assert exam.kind(chess.Board("8/8/6k1/8/8/8/6K1/4R3 w - - 0 40")) == ""  # tables know it


def test_quiet():
    b = chess.Board("4k3/8/8/3p4/8/8/8/3RK3 w - - 0 30")
    assert exam.quiet(b, chess.Move.from_uci("e1e2"))
    assert not exam.quiet(b, chess.Move.from_uci("d1d5"))


def test_marks():
    true = [0, 100, -200, 350]
    assert exam.mistake(true, true) == 0
    assert exam.mistake([x // 2 for x in true], true) > 0.03
    assert exam.mistake([x // 2 for x in true], true, 2.0) == 0


def test_right_pawn_moves_are_counted_from_the_opponents_side():
    from lab import exam

    rows = [{"kind": "weak"}, {"kind": "break"}]
    told = exam.pawn_moves(rows, [-50, 20], [10, 5])
    assert "all 50.0% of 2" in told and "weak pawn 100.0% of 1" in told and "break 0.0% of 1" in told
