"""Would more time have avoided our mistakes? Reads "position | move played | game" lines.

python -m lab.more_time FILE     (our engine against Stockfish's judgement; sends nothing)
"""

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine

from bot.power import lowest_priority, use_cores
from bot.settings import LIVE_ENGINE
from lab.match import tool

TIMES = (1, 4, 12)


def cost(sf, board: chess.Board, best: int, move: chess.Move) -> int:
    after = board.copy()
    after.push(move)
    info = sf.analyse(after, chess.engine.Limit(nodes=1_000_000))
    return max(0, best + info["score"].relative.score(mate_score=3000))


def study(line: str) -> tuple[str, list[int]]:
    fen, san, name = (x.strip() for x in line.split("|"))
    board = chess.Board(fen)
    with (
        chess.engine.SimpleEngine.popen_uci(str(LIVE_ENGINE)) as ours,
        chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf,
    ):
        ours.configure({"Hash": 128, "QueenStyle": 0, "OwnBook": False})
        best = sf.analyse(board, chess.engine.Limit(nodes=1_500_000))["score"].relative.score(mate_score=3000)
        lost = [cost(sf, board, best, board.parse_san(san))]
        text = f"{name} {san}: cost {lost[0]}"
        for seconds in TIMES:
            r = ours.play(board, chess.engine.Limit(time=seconds), info=chess.engine.INFO_ALL, game=object())
            lost.append(cost(sf, board, best, r.move))
            text += f" | {seconds}s {board.san(r.move)} d{r.info.get('depth')} cost {lost[-1]}"
    return text, lost


def main() -> None:
    lowest_priority()
    use_cores(6, 7)
    lines = [x for x in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if x.strip()]
    totals = [0] * (1 + len(TIMES))
    with ThreadPoolExecutor(4) as pool:
        for text, lost in pool.map(study, lines):
            print(text, flush=True)
            totals = [a + min(b, 600) for a, b in zip(totals, lost, strict=True)]
    names = ["played", *[f"{t} s" for t in TIMES]]
    print(
        "average cost in centipawns:", {n: round(t / len(lines)) for n, t in zip(names, totals, strict=True)}
    )


if __name__ == "__main__":
    main()
