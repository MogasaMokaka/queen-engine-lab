"""Build balanced openings of one move per side, checked by Stockfish.

Usage: python lab/openings.py STOCKFISH OUT.epd [--limit-cp 45] [--depth 14]
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine


def candidates() -> list[str]:
    fens = []
    board = chess.Board()
    for white in board.legal_moves:
        board.push(white)
        for black in board.legal_moves:
            board.push(black)
            fens.append(board.fen())
            board.pop()
        board.pop()
    return fens


def score_all(fens: list[str], engine_path: str, depth: int) -> list[tuple[str, int]]:
    out = []
    with chess.engine.SimpleEngine.popen_uci(engine_path) as engine:
        for fen in fens:
            info = engine.analyse(chess.Board(fen), chess.engine.Limit(depth=depth))
            out.append((fen, info["score"].white().score(mate_score=10_000)))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stockfish")
    ap.add_argument("out", type=Path)
    ap.add_argument("--limit-cp", type=int, default=45)
    ap.add_argument("--depth", type=int, default=14)
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()
    fens = candidates()
    with ThreadPoolExecutor(a.jobs) as pool:
        parts = pool.map(
            lambda part: score_all(part, a.stockfish, a.depth), [fens[i :: a.jobs] for i in range(a.jobs)]
        )
        scored = [x for part in parts for x in part]
    good = sorted(fen for fen, cp in scored if abs(cp) <= a.limit_cp)
    a.out.write_text("\n".join(good) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(fens)} openings checked, {len(good)} within {a.limit_cp} centipawns")


if __name__ == "__main__":
    main()
