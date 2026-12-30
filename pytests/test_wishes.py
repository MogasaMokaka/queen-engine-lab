import io

import chess
import chess.engine
import chess.pgn

from lab import wishes


class Referee:
    """Says the same about every position, and that the first legal move is best."""

    def __init__(self, scores=()):
        self.scores = list(scores)

    def analyse(self, b, limit, root_moves=None, **_):
        cp = self.scores.pop(0) if self.scores else 0
        move = (root_moves or list(b.legal_moves))[0]
        return {"score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE), "pv": [move]}


ENDING = "8/5p1k/2R5/2p4K/6PP/5r2/8/8 b - - 4 74"  # S1hn, 30 December


def test_the_pawn_against_s1hn_was_left_for_nothing_and_cost_nothing():
    row = wishes.loose(Referee(), chess.Board(ENDING), chess.Move.from_uci("h7g7"))
    assert row["kind"] == "level anyway" and row["piece"] == 1


def test_a_protected_pawn_is_not_loose():
    assert wishes.loose(Referee(), chess.Board(ENDING), chess.Move.from_uci("f3c3")) is None


def test_the_kinds():
    b, m = chess.Board(ENDING), chess.Move.from_uci("h7g7")
    # White's view: best for us, our move, their capture. We are Black.
    assert wishes.loose(Referee([0, 90, 90]), b, m)["kind"] == "cost something"
    assert wishes.loose(Referee([60, 60, -40]), b, m)["kind"] == "protected by tactics"
    assert wishes.loose(Referee([100, 100, 100]), b, m)["kind"] == "right sacrifice"
    assert wishes.loose(Referee([400, 400, 400]), b, m)["kind"] == "decided anyway"


def test_our_own_score_and_the_pawns_before_the_king():
    game = chess.pgn.read_game(io.StringIO("1. e4 { +0.31/20 0.8s } 1... e5 { -M12/20 1s } *"))
    assert [wishes.said(n) for n in game.mainline()] == [31, None]
    b = chess.Board("6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1")
    assert wishes.opens_king(b, chess.Move.from_uci("g2g4"))
    assert not wishes.opens_king(chess.Board(), chess.Move.from_uci("e2e4"))


def test_a_whole_game_and_the_summary():
    text = "1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. Ng5 d5 5. exd5 Nxd5 6. Nxf7 Kxf7 7. Qf3+ Ke6 8. Nc3 Nb4 *"
    game = chess.pgn.read_game(io.StringIO(text))
    rows = wishes.one(Referee(), "match", True, game, 3)
    assert {r["what"] for r in rows} >= {"loose", "other"}
    told = wishes.tell(rows)
    assert told["games"] == 1 and told["match"]["left something"] >= 1
