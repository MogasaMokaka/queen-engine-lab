import chess

from lab.openings import candidates


def test_every_opening_is_one_legal_move_each():
    fens = candidates()
    assert len(fens) == 400
    assert len(set(fens)) == 400
    for fen in fens:
        board = chess.Board(fen)
        assert board.is_valid()
        assert board.turn == chess.WHITE
        assert board.fullmove_number == 2
