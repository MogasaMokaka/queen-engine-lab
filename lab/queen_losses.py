"""When does each side lose its queen for less than she is worth, and was the game already lost?

Usage: python -m lab.queen_losses A_style100
"""

import re
import sys
from collections import Counter

import chess

from lab.match import RESULTS
from lab.stats import balance, read_games


def engine_score(node) -> float | None:
    """The mover's own score in pawns, as fastchess writes it in the comment."""
    m = re.match(r"\s*([+-]?)(M?)([\d.]+)", " ".join(node.comments))
    if not m:
        return None
    value = 100.0 if m[2] else float(m[3])
    return -value if m[1] == "-" else value


def cheap_loss(game, us: chess.Color) -> tuple[int, float | None] | None:
    """(move number, our score before it) of the first cheap queen loss."""
    board = game.board()
    balances, captures, scores, taken = [balance(board, us)], [False], [None], []
    for ply, node in enumerate(game.mainline(), start=1):
        score = scores[-1]
        if board.turn == us:
            score = engine_score(node)
        elif board.piece_type_at(node.move.to_square) == chess.QUEEN:
            taken.append((ply, board.fullmove_number))
        captures.append(board.is_capture(node.move))
        board.push(node.move)
        balances.append(balance(board, us))
        scores.append(score)
    for ply, number in taken:
        end = ply
        while end + 1 < len(balances) and end < ply + 8 and captures[end + 1]:
            end += 1
        if balances[end] - balances[max(ply - 2, 0)] <= -2:
            return number, scores[max(ply - 3, 0)]
    return None


def main() -> None:
    pgns = sorted((RESULTS / "pgn" / sys.argv[1]).glob("*.pgn"))
    counts = {"A": Counter(), "B": Counter()}
    games = 0
    for game in read_games(pgns):
        games += 1
        for name, counter in counts.items():
            loss = cheap_loss(game, game.headers["White"] == name)
            if loss:
                early = "by move 20" if loss[0] <= 20 else "after move 20"
                lost = loss[1] is not None and loss[1] < -3
                counter[f"{early}, {'already lost' if lost else 'not yet lost'}"] += 1
    print(f"{games} games")
    for name, counter in counts.items():
        print(name, sum(counter.values()), dict(counter))


if __name__ == "__main__":
    main()
