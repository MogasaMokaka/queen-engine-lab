import io

import chess
import chess.pgn

from lab import progress

ROOK = "8/8/4k3/8/8/8/4P3/R3K3 w - - 0 1"


def test_shuffling_is_counted():
    back_and_forth = ["a1b1", "e6e7", "b1a1", "e7e6", "a1b1", "e6e7", "e2e4", "e7e6"]
    assert progress.shuffling(ROOK, back_and_forth) == (3, 2)
    assert progress.shuffling(ROOK, ["e2e4", "e6e5"]) == (0, 0)


def test_the_endgame_starts_with_our_first_turn_in_it():
    text = f'[FEN "{ROOK}"]\n[SetUp "1"]\n[White "A"]\n[Result "1-0"]\n\n1. e4 Ke5 2. Rb1 Kxe4 1-0\n'
    game = chess.pgn.read_game(io.StringIO(text))
    white = progress.candidates(game, True)
    assert white["start"] == ROOK and white["ended"] == "win" and len(white["moves"]) == 4
    black = progress.candidates(game, False)
    assert black["ended"] == "loss" and black["moves"] == ["e6e5", "a1b1", "e5e4"]
    assert not progress.endgame(chess.Board())


def test_a_playout_ends_with_mate_and_the_summary_counts_it():
    class Mover:
        def __init__(self, *moves):
            self.moves = list(moves)

        def play(self, board, limit, game):
            return type("P", (), {"move": chess.Move.from_uci(self.moves.pop(0))})

    b = chess.Board("7k/8/6K1/8/8/8/8/R7 w - - 0 1")
    played = progress.play_out(b, Mover("a1b1", "b1b8"), Mover("h8g8"), "x")
    assert (played["end"], played["moves"], played["stretch"]) == ("mate", 2, 2)
    row = {"game": "x", "fen": b.fen(), "value": 900, "stockfish": played, "ours": played | {"end": "draw"}}
    row["real"] = {"end": "win", "stretch": 25, "back": 0}
    told = progress.tell([row])
    assert told["ours"]["draw"] == 1 and told["real games"]["20 or more moves without progress"] == 1
    assert len(told["Stockfish mates, we don't"]) == 1
