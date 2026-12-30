import random

import chess

from lab import ideas_exam as x


def test_the_position_before_the_promotion_is_taken() -> None:
    row = {"FEN": "8/5P1k/8/8/8/8/p7/6K1 b - - 0 1", "Moves": "h7g7 f7f8n"}
    [(fen, move)] = x.puzzle_positions([row])
    assert move == "f7f8n" and chess.Board(fen).turn == chess.WHITE
    assert not x.puzzle_positions([row | {"Moves": "h7g7 f7f8q"}])


def test_kinds_of_pawn_moves() -> None:
    b = chess.Board("4k3/pp3ppp/3p4/8/2P1P3/8/PP3PPP/4K3 w - - 0 1")
    assert "break" in x.kinds(b, chess.Move.from_uci("c4c5"))
    assert x.kinds(b, chess.Move.from_uci("e1d2")) == []
    assert x.kinds(b, chess.Move.from_uci("h2h3")) == ["pawn"]
    made = chess.Board("4k3/8/8/3p4/8/4P3/8/4K3 w - - 0 1")
    assert x.kinds(made, chess.Move.from_uci("e3e4")) == ["pawn", "break"]
    beside = chess.Board("4k3/8/4p3/8/3P4/8/8/4K3 w - - 0 1")
    assert "passed" not in x.kinds(beside, chess.Move.from_uci("d4d5"))


def test_weak_pawns_are_the_same_for_both_colours() -> None:
    chance = random.Random(3)
    b = chess.Board()
    for _ in range(60):
        b.push(chance.choice(list(b.legal_moves)))
        if b.is_game_over():
            break
        assert x.weak(b, chess.WHITE) == x.weak(b.mirror(), chess.BLACK)


def test_an_isolated_pawn_is_weak() -> None:
    assert x.weak(chess.Board("4k3/8/8/8/8/8/P1P5/4K3 w - - 0 1"), chess.WHITE) == 2
    assert x.weak(chess.Board("4k3/8/8/8/8/8/PP6/4K3 w - - 0 1"), chess.WHITE) == 0


def test_only_clear_and_calm_pairs_count() -> None:
    r = {
        "fen": chess.STARTING_FEN,
        "best": "e2e4",
        "chance": "f2f3",
        "chance_is": ["pawn"],
        "chance_cost": 80,
    }
    [pair] = x.pairs([r])
    assert pair["kind"] == "other" and " b " in pair["best"]
    assert not x.pairs([r | {"chance_cost": 20}])
