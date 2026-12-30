import io

import chess
import chess.pgn

from lab import trap_starts


def game(ours: str, theirs: str) -> chess.pgn.Game:
    """Knights go back and forth from move 14 on; White always says `ours`, Black `theirs`."""
    moves, text = (("Nf3", "Nf6"), ("Ng1", "Ng8")), ""
    for n in range(14, 22):
        w, b = moves[n % 2]
        text += f"{n}. {w} {{ {ours}/20 0.5s }} {n}... {b} {{ {theirs}/20 0.5s }} "
    fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 14"
    return chess.pgn.read_game(io.StringIO(f'[SetUp "1"]\n[FEN "{fen}"]\n\n{text}*\n'))


def test_only_positions_that_both_call_worse():
    found = trap_starts.worse(game("-1.80", "+1.70"))
    assert found and all(chess.Board(e + " 0 1").turn for e in found)
    assert not trap_starts.worse(game("-1.80", "+0.50"))
    assert not trap_starts.worse(game("-5.00", "+5.10"))
    assert not trap_starts.worse(game("0.00", "0.00"))
