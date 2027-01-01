"""Match arithmetic and queen-style statistics from PGN games."""

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

POINTS = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}


def read_games(paths: Iterable[Path]) -> Iterator[chess.pgn.Game]:
    for path in paths:
        with path.open(encoding="utf-8", errors="replace") as f:
            while (game := chess.pgn.read_game(f)) is not None:
                yield game


def points_for(game: chess.pgn.Game, name: str) -> float | None:
    """1, 0.5 or 0 for the named player; None if the game has no result."""
    white = game.headers["White"] == name
    return {
        "1-0": 1.0 if white else 0.0,
        "0-1": 0.0 if white else 1.0,
        "1/2-1/2": 0.5,
    }.get(game.headers["Result"])


def elo_from_score(score: float) -> float:
    score = min(max(score, 1e-6), 1 - 1e-6)
    return -400 * math.log10(1 / score - 1)


@dataclass
class Elo:
    wins: int
    draws: int
    losses: int
    elo: float
    margin: float  # half width of the 95% interval

    @property
    def games(self) -> int:
        return self.wins + self.draws + self.losses


def elo_from_pairs(pairs: list[tuple[float, float]]) -> Elo:
    """Each pair is one opening played with both colours, so errors use pair variance."""
    flat = [p for pair in pairs for p in pair]
    wins, draws, losses = (sum(p == v for p in flat) for v in (1.0, 0.5, 0.0))
    means = [(a + b) / 2 for a, b in pairs]
    n = len(means)
    mean = sum(means) / n
    variance = sum((m - mean) ** 2 for m in means) / max(n - 1, 1)
    spread = 1.96 * math.sqrt(variance / n)
    margin = (elo_from_score(mean + spread) - elo_from_score(mean - spread)) / 2
    return Elo(wins, draws, losses, elo_from_score(mean), margin)


@dataclass
class QueenGame:
    first_move: int | None  # move number of the first queen move
    out_by_6: bool  # off the back rank at any time in the first 6 moves
    castled: bool
    castled_after_queen: bool
    lost_cheaply: bool  # queen gone for at least 2 points less than she was worth
    lost_cheaply_and_won: bool  # same, but we won the game: a real sacrifice


def balance(board: chess.Board, us: chess.Color) -> int:
    total = 0
    for piece in board.piece_map().values():
        total += POINTS[piece.piece_type] * (1 if piece.color == us else -1)
    return total


def queen_game(game: chess.pgn.Game, name: str) -> QueenGame:
    us = chess.WHITE if game.headers["White"] == name else chess.BLACK
    back = 0 if us == chess.WHITE else 7
    board = game.board()
    first_move = None
    out_by_6 = castled = castled_after = cheap = False
    balances = [balance(board, us)]
    captures = [False]
    queen_lost_at: list[int] = []
    for ply, move in enumerate(game.mainline_moves(), start=1):
        mover = board.turn
        number = board.fullmove_number
        if mover == us:
            if board.is_castling(move):
                castled = True
                castled_after |= first_move is not None
            if board.piece_type_at(move.from_square) == chess.QUEEN:
                first_move = first_move or number
                if number <= 6 and chess.square_rank(move.to_square) != back:
                    out_by_6 = True
        elif board.piece_type_at(move.to_square) == chess.QUEEN:
            queen_lost_at.append(ply)
        captures.append(board.is_capture(move))
        board.push(move)
        balances.append(balance(board, us))
    for ply in queen_lost_at:
        # From before our last move (it may have been queen takes queen) to the end of the exchange.
        before = balances[max(ply - 2, 0)]
        end = ply
        while end + 1 < len(balances) and end < ply + 8 and captures[end + 1]:
            end += 1
        cheap |= balances[end] - before <= -2
    won = points_for(game, name) == 1.0
    return QueenGame(first_move, out_by_6, castled, castled_after, cheap and not won, cheap and won)


def queen_summary(games: list[QueenGame]) -> dict[str, float]:
    n = len(games)
    moved = [g.first_move for g in games if g.first_move is not None]

    def percent(field: str) -> float:
        return round(100 * sum(getattr(g, field) for g in games) / n, 1)

    return {
        "games": n,
        "avg_first_queen_move": round(sum(moved) / len(moved), 2) if moved else float("nan"),
        "out_by_move_6_pct": percent("out_by_6"),
        "castled_pct": percent("castled"),
        "castled_after_queen_pct": percent("castled_after_queen"),
        "queen_lost_cheaply_pct": percent("lost_cheaply"),
        "queen_sacrificed_and_won_pct": percent("lost_cheaply_and_won"),
    }
