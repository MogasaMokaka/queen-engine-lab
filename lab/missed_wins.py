"""Collect positions from our test games that one side was winning but only drew.

Stockfish confirms each as winning (at least 2.5 pawns). They are the openings for the
test of playing on: lab/missed_wins.epd.
"""

import re
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine
import chess.pgn

from bot.power import lowest_priority, use_cores
from lab.match import RESULTS, ROOT, tool
from lab.safe import write_text
from lab.stats import read_games

SCORE = re.compile(r"\s*([+-]?)(M?)([\d.]+)")


def white_score(node: chess.pgn.ChildNode) -> float | None:
    m = SCORE.match(" ".join(node.comments))
    if not m:
        return None
    value = 100.0 if m[2] else float(m[3])
    value = -value if m[1] == "-" else value
    return value if not node.turn() else -value


def candidates() -> list[str]:
    found = []
    for game in read_games(sorted(RESULTS.glob("pgn/*/chunk_*.pgn"))):
        if game.headers["Result"] != "1/2-1/2":
            continue
        # The first moment the score is clearly winning leaves the most work to do.
        for node in game.mainline():
            score = white_score(node)
            if score is not None and 2.5 <= abs(score) < 50:
                board = node.board()
                if not board.is_game_over():
                    board.halfmove_clock = 0
                    found.append(board.fen())
                break
    return list(dict.fromkeys(found))


def winning(fens: list[str]) -> list[str]:
    out = []
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        for fen in fens:
            info = sf.analyse(chess.Board(fen), chess.engine.Limit(nodes=700_000))
            if abs(info["score"].white().score(mate_score=10_000)) >= 250:
                out.append(fen)
    return out


def main() -> None:
    lowest_priority()
    use_cores(3, 7)
    fens = candidates()
    with ThreadPoolExecutor(5) as pool:
        good = [f for part in pool.map(winning, [fens[i::5] for i in range(5)]) for f in part]
    write_text(ROOT / "lab" / "missed_wins.epd", "\n".join(good) + "\n")
    print(f"{len(fens)} drawn games with a big score, {len(good)} confirmed as winning")


if __name__ == "__main__":
    main()
