"""Find games we were winning but did not win, with Stockfish as the referee.

python -m lab.lost_wins GAME.pgn ...
"""

import sys
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from bot.settings import read_env
from lab.match import tool


def main() -> None:
    us_name = read_env()["LICHESS_USERNAME"].lower()
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        sf.configure({"Hash": 64})
        for path in map(Path, sys.argv[1:]):
            with path.open(encoding="utf-8") as f:
                game = chess.pgn.read_game(f)
            us = game.headers["White"].lower() == us_name
            print(path.name, game.headers["Result"])
            before = None
            for node in game.mainline():
                board = node.board()
                info = sf.analyse(board, chess.engine.Limit(nodes=150_000))
                now = info["score"].pov(us).score(mate_score=10_000)
                if before is not None and node.turn() != us and before - now >= 80 and before > 60:
                    clock = node.clock()
                    move = node.parent.board().san(node.move)
                    print(
                        f"  {node.parent.board().fullmove_number}. {move}: {before} -> {now} (clock {clock})"
                    )
                before = now


if __name__ == "__main__":
    main()
