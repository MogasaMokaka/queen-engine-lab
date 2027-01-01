"""What the live bot did in each game: time per move, depth, unused clock, castling.

python -m lab.live_report games/*.pgn      (reads files only)
"""

import statistics
import sys
from pathlib import Path

import chess
import chess.pgn

US = "jaqcusbot"


def middle(values: list[float]) -> float:
    return statistics.median(values) if values else float("nan")


def castled(game: chess.pgn.Game, colour: bool) -> int | None:
    """Move number on which this side castled."""
    for node in game.mainline():
        board = node.parent.board()
        if board.turn == colour and board.is_castling(node.move):
            return board.fullmove_number
    return None


def report(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        game = chess.pgn.read_game(f)
    we = game.headers["White"] == US
    base = int(game.headers["TimeControl"].split("+")[0])
    clocks = {True: [float(base)], False: [float(base)]}
    depths = []
    for node in game.mainline():
        side = not node.board().turn
        if (c := node.clock()) is not None:
            clocks[side].append(c)
        # The client writes our evaluation on the line it expected, beside the move played.
        if side == we:
            for v in node.parent.variations[1:]:
                last = v.end()
                if (d := last.eval_depth()) is not None:
                    depths.append(d)
            if (d := node.eval_depth()) is not None:
                depths.append(d)
    used = [a - b for a, b in zip(clocks[we], clocks[we][1:], strict=False)]
    theirs = [a - b for a, b in zip(clocks[not we], clocks[not we][1:], strict=False)]
    head = game.headers
    return {
        "game": head["GameId"],
        "opponent": head["Black" if we else "White"],
        "rating": head.get("BlackElo" if we else "WhiteElo", "?"),
        "clock": f"{base // 60}+0",
        "result": {"1/2-1/2": "draw", "1-0": "win" if we else "loss", "0-1": "loss" if we else "win"}[
            head["Result"]
        ],
        "moves": len(used),
        "median_s": round(middle(used), 2),
        "longest_s": round(max(used), 1),
        "their_median_s": round(middle(theirs), 2),
        "left_s": round(clocks[we][-1]),
        "their_left_s": round(clocks[not we][-1]),
        "depths": len(depths),
        "median_depth": middle(depths),
        "lowest_depth": min(depths, default=None),
        "we_castled": castled(game, we),
        "they_castled": castled(game, not we),
    }


def main() -> None:
    rows = [report(Path(p)) for p in sys.argv[1:]]
    for r in rows:
        print("  ".join(f"{k}={v}" for k, v in r.items()))


if __name__ == "__main__":
    main()
