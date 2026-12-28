"""Thousands of varied, balanced openings for testing: random legal moves for both sides,
kept when Stockfish calls the position level. Written to lab/varied.epd."""

import random
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine

from bot.power import lowest_priority, use_cores
from lab.match import ROOT, tool
from lab.safe import write_text

WANTED = 6000
LIMIT = 70  # centipawns


def start(dice: random.Random) -> chess.Board:
    while True:
        board = chess.Board()
        for _ in range(dice.choice([6, 7, 8])):
            moves = list(board.legal_moves)
            if not moves:
                break
            board.push(dice.choice(moves))
        else:
            if not board.is_check() and any(board.legal_moves):
                return board


def collect(seed: int, count: int) -> list[str]:
    dice = random.Random(seed)
    out: list[str] = []
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        while len(out) < count:
            board = start(dice)
            for nodes in (1_500, 25_000):  # throw out clear cases cheaply
                info = sf.analyse(board, chess.engine.Limit(nodes=nodes))
                if abs(info["score"].white().score(mate_score=10_000)) > (150 if nodes < 5_000 else LIMIT):
                    break
            else:
                out.append(board.fen())
    return out


def main() -> None:
    lowest_priority()
    use_cores(3, 7)
    parts = 10
    with ThreadPoolExecutor(parts) as pool:
        found = [f for x in pool.map(lambda s: collect(s, WANTED // parts), range(parts)) for f in x]
    fens = list(dict.fromkeys(found))
    write_text(ROOT / "lab" / "varied.epd", "\n".join(fens) + "\n")
    print(len(fens), "openings")


if __name__ == "__main__":
    main()
