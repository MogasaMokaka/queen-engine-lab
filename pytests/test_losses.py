import chess
import chess.engine

from bot import losses

ROW = {"opponent": "x", "opponent_rating": 2616, "clock": "3+2", "lost_on_time": 0, "id": "abcd1234"}


def test_three_lines_say_where_it_was_lost():
    n = {"left": 95.0, "said": {"17": 0.96}, "took": {"17": 4.0}}
    worst = {"move": 17, "played": "Qe3", "before": 0, "after": -167, "best_move": "Qd1"}
    seen = {"worst": worst, "opening": -20, "wrong": ["a", "b"]}
    text = losses.message(ROW | {"queen_move": 4}, n, seen).split("\n")
    assert len(text) == 3 and "3+2, 1:35 left" in text[0]
    assert text[1] == "Wrong at move 17: Qe3 (+0.0 → -1.7), better Qd1; we thought +1.0, 4 s"
    assert "Opening: fine" in text[2] and "queen out on move 4" in text[2] and "2 wrongly" in text[2]
    slow = losses.message(ROW | {"queen_move": 9}, n, seen | {"worst": None, "opening": -120}).split("\n")
    assert len(slow) == 3 and "already worse" in slow[2]


def test_the_losing_move_and_wrong_scores_are_found():
    from lab import loss_check as c

    class Fake:
        """Everything is equal until the white queen has gone to h5."""

        def analyse(self, board, limit, root_moves=None):
            gone = board.piece_at(chess.H5) or (root_moves and root_moves[0].uci() == "d1h5")
            score = chess.engine.PovScore(chess.engine.Cp(-300 if gone else 0), chess.WHITE)
            return {"score": score, "pv": [next(iter(board.legal_moves))]}

    moves = "e2e4 e7e5 d1h5 b8c6 a2a3 a7a6"
    found = c.look(Fake(), {"us": "white", "moves": moves, "said": {"1": 0.1, "3": 0.5}})
    assert found["worst"]["move"] == 2 and found["worst"]["played"] == "Qh5" and not found["others"]
    assert found["opening"] == -300 and len(found["wrong"]) == 1
