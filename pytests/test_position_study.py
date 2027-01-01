"""Free pieces and passed pawns are found where they are, and only there."""

import chess

from lab import position_study as s


def san(b: chess.Board, moves: list[chess.Move]) -> set[str]:
    return {b.san(m) for m in moves}


def test_free_pieces():
    b = chess.Board("4k3/8/8/3n4/8/8/8/3RK3 w - - 0 1")
    assert san(b, s.free_pieces(b)) == {"Rxd5"}
    assert not s.free_pieces(chess.Board("4k3/8/4p3/3n4/8/8/8/3RK3 w - - 0 1"))  # defended
    assert not s.free_pieces(chess.Board("4k3/8/8/3p4/8/8/8/3RK3 w - - 0 1"))  # only a pawn
    b = chess.Board("3rk3/8/8/3n4/8/8/8/3RK3 w - - 0 1")
    assert not s.free_pieces(b)  # the rook behind it takes back


def test_passed_pawns():
    b = chess.Board("4k3/7p/8/1P6/8/8/6P1/4K3 w - - 0 1")
    assert san(b, s.pushes(b)) == {"b6"}
    b = chess.Board("4k3/7p/8/1P6/8/8/6P1/4K3 b - - 0 1")
    assert not s.pushes(b)
    b = chess.Board("4k3/8/8/8/7p/8/1P6/4K3 b - - 0 1")
    assert san(b, s.pushes(b)) == {"h3"}


def test_counting():
    fen = "4k3/8/8/1P6/8/8/8/4K3 {} - - 0 30"
    row = {"move": 30, "fen": fen.format("w"), "free": [], "push": ["b5b6"], "score": 20}
    rows = [
        {**row, "best": "b5b6", "played": "e1e2", "cost": 80},
        {**row, "best": "b5b6", "played": "b5b6", "cost": 0},
        {**row, "best": "e1e2", "played": "b5b6", "cost": 60},
        {**row, "best": "e1e2", "played": "e1d2", "cost": 5},
        {**row, "best": "b5b6", "played": "e1e2", "cost": 90, "score": 400},  # not balanced
        {**row, "best": "d1d5", "played": "e1e2", "cost": 300, "free": ["d1d5"], "score": 400},
        {"asked": "x", "best": []},
    ]
    found = s.tell(rows)
    assert (found["free"], found["left"], len(found["left_wrongly"])) == (1, 1, 1)
    assert (found["level"], found["push_was_best"], found["not_pushed"]) == (4, 2, 1)
    assert len(found["not_pushed_wrongly"]) == len(found["pushed_wrongly"]) == found["others"] == 1
    assert found["missed_by_rank"] == {6: 1} and found["other_mistakes"] == 0


def test_our_games_carry_no_names():
    text = '[White "someone"]\n[Black "jaqcusbot"]\n[GameId "abc"]\n[Result "1-0"]\n\n1. e4 e5 2. Nf3 1-0\n'
    clean = s.collect(text)
    assert "someone" not in clean and '[Us "black"]' in clean and "2. Nf3" in clean
