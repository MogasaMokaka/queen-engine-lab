import io

import chess.pgn
import pytest

from lab.stats import elo_from_pairs, elo_from_score, queen_game


def game(moves: str, result: str = "*") -> chess.pgn.Game:
    return chess.pgn.read_game(
        io.StringIO(f'[White "A"]\n[Black "B"]\n[Result "{result}"]\n\n{moves} {result}\n')
    )


def test_elo_basics():
    assert elo_from_score(0.5) == 0
    assert elo_from_score(0.75) == pytest.approx(190.85, abs=0.01)
    even = elo_from_pairs([(1.0, 0.0), (0.5, 0.5), (1.0, 0.0)])
    assert (even.wins, even.draws, even.losses, even.elo) == (2, 2, 2, 0)
    assert even.margin == 0


def test_queen_development_is_counted():
    g = queen_game(game("1. e4 e5 2. Qh5 Nc6 3. Bc4 g6 4. Qf3 Nf6 5. Ne2 Bg7 6. O-O"), "A")
    assert g.first_move == 2
    assert g.out_by_6 and g.castled and g.castled_after_queen
    assert not g.lost_cheaply


def test_queen_blunder_and_fair_trade():
    assert queen_game(game("1. e4 e5 2. Qh5 Nf6 3. Qxh7 Rxh7"), "A").lost_cheaply
    trade = "1. e4 d5 2. exd5 Qxd5 3. Qf3 Qxf3 4. Nxf3"
    assert not queen_game(game(trade), "A").lost_cheaply
    assert not queen_game(game(trade), "B").lost_cheaply
    won = queen_game(game("1. e4 e5 2. Qh5 Nf6 3. Qxh7 Rxh7", "1-0"), "A")
    assert won.lost_cheaply_and_won and not won.lost_cheaply


def test_rating_fit_recovers_a_known_rating():
    from lab.report import rating

    levels = {o: (100 / (1 + 10 ** ((o - 2500) / 400)), 100) for o in (2300, 2500, 2800)}
    r, margin = rating(levels)
    assert r == pytest.approx(2500, abs=0.5)
    assert 30 < margin < 60
