"""Where did each live game really turn? Stockfish looks at every move we made.

python -m lab.diagnose games/*.pgn        reads the games only, changes nothing
"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from bot.power import lowest_priority, use_cores
from bot.settings import read_env
from lab.match import tool

QUICK, DEEP = 100_000, 2_000_000


@dataclass
class Step:
    number: int
    san: str
    ours: bool
    score: int  # after the move, from our side, centipawns
    better: str  # what Stockfish wanted instead
    clock: float | None
    queens: int
    pieces: int  # without kings and pawns
    fen: str


def expected(cp: int) -> float:
    """Expected points for a score, so that +9 to +7 does not look like a mistake."""
    return 1 / (1 + 10 ** (-cp / 350))


class Referee:
    """A few Stockfish processes that share all positions of all games."""

    def __init__(self, count: int) -> None:
        self.local = threading.local()
        self.engines: list[chess.engine.SimpleEngine] = []
        self.pool = ThreadPoolExecutor(count)

    def look(self, board: chess.Board, nodes: int) -> tuple[chess.engine.PovScore, chess.Move | None]:
        if not hasattr(self.local, "sf"):
            self.local.sf = chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe")))
            self.local.sf.configure({"Hash": 64})
            self.engines.append(self.local.sf)
        info = self.local.sf.analyse(board, chess.engine.Limit(nodes=nodes))
        return info["score"], info["pv"][0] if info.get("pv") else None

    def close(self) -> None:
        self.pool.shutdown()
        for e in self.engines:
            e.quit()


def study(game: chess.pgn.Game, us: bool, referee: Referee) -> list[Step]:
    nodes = [n for n in game.mainline() if not n.board().is_game_over()]
    boards = [n.board() for n in nodes]
    views = list(referee.pool.map(lambda b: referee.look(b, QUICK), boards))
    score = [v[0].pov(us).score(mate_score=10_000) for v in views]
    # Look much deeper on both sides of every jump.
    jumps = {
        k
        for i in range(1, len(score))
        if abs(expected(score[i]) - expected(score[i - 1])) > 0.05
        for k in (i - 1, i)
    }
    order = sorted(jumps)
    for k, v in zip(order, referee.pool.map(lambda k: referee.look(boards[k], DEEP), order), strict=True):
        views[k] = v
    steps, best = [], None
    for node, board, (value, pv) in zip(nodes, boards, views, strict=True):
        before = node.parent.board()
        steps.append(
            Step(
                before.fullmove_number,
                before.san(node.move),
                before.turn == us,
                value.pov(us).score(mate_score=10_000),
                before.san(best) if best else "",
                node.clock(),
                chess.popcount(board.queens),
                chess.popcount(board.occupied & ~(board.pawns | board.kings)),
                before.fen(),
            )
        )
        best = pv
    return steps


def show(path: Path, referee: Referee) -> str:
    with path.open(encoding="utf-8") as f:
        game = chess.pgn.read_game(f)
    us = game.headers["White"].lower() == read_env()["LICHESS_USERNAME"].lower()
    steps = study(game, us, referee)
    h = game.headers
    out = [
        f"\n=== {path.stem} | {h['Result']} | we are {'White' if us else 'Black'} | {h.get('TimeControl')}"
    ]
    queens = steps[0].queens
    ends_with_pawns = False
    for i, s in enumerate(steps):
        before = steps[i - 1].score if i else 20
        drop = expected(before) - expected(s.score)
        notes = []
        if s.queens < queens:
            notes.append(f"queens left: {s.queens}")
        if s.pieces == 0 and not ends_with_pawns:
            ends_with_pawns = True
            notes.append("PAWN ENDGAME STARTS")
        if s.ours and drop >= 0.06:
            notes.append(f"OUR MISTAKE, better {s.better}")
        if not s.ours and drop <= -0.10:
            notes.append("their mistake")
        queens = s.queens
        if notes:
            mover = "we" if s.ours else "they"
            out.append(
                f"{s.number:3} {mover:4} {s.san:7} {before / 100:+7.2f} -> {s.score / 100:+7.2f}"
                f"  clock {s.clock}  {'; '.join(notes)}\n      {s.fen}"
            )
    return "\n".join(out)


def main() -> None:
    lowest_priority()
    use_cores(3, 7)
    sys.stdout.reconfigure(encoding="utf-8")
    referee = Referee(4)
    for name in sys.argv[1:]:
        print(show(Path(name), referee), flush=True)
    referee.close()


if __name__ == "__main__":
    main()
