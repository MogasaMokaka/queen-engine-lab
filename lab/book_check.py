"""Check every one of our book moves with Stockfish and drop what loses too much.

A line is cut just before the first of our moves that is more than --limit pawns
worse than the best move. The original stays in data/book.txt; the engine uses
data/book_checked.txt.
"""

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine

from lab.match import RESULTS, ROOT, tool


def read_book(path: Path) -> list[tuple[chess.Color, list[str]]]:
    lines = []
    for text in path.read_text(encoding="utf-8").splitlines():
        words = text.split("#")[0].split()
        if words:
            lines.append((words[0] == "white", words[1:]))
    return lines


def our_moves(lines: list[tuple[chess.Color, list[str]]]) -> dict[tuple[str, str], str]:
    """(position, move) for each of our moves, with the moves that lead there. Raises on illegal moves."""
    found = {}
    for side, moves in lines:
        board = chess.Board()
        for i, text in enumerate(moves):
            move = board.parse_san(text.rstrip("?"))
            if board.turn == side:
                found.setdefault((board.epd(), move.uci()), " ".join(moves[: i + 1]))
            board.push(move)
    return found


def losses(items: list[tuple[str, str]], depth: int) -> dict[tuple[str, str], tuple[float, str]]:
    out = {}
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as engine:
        engine.configure({"Hash": 128})
        limit = chess.engine.Limit(depth=depth)
        for epd, uci in items:
            board = chess.Board(epd + " 0 1")
            best = engine.analyse(board, limit)
            ours = engine.analyse(board, limit, root_moves=[chess.Move.from_uci(uci)])
            gap = best["score"].relative.score(mate_score=10_000) - ours["score"].relative.score(
                mate_score=10_000
            )
            out[epd, uci] = (max(gap, 0) / 100, board.san(best["pv"][0]))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=float, default=0.8)
    ap.add_argument("--depth", type=int, default=22)
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    lines = read_book(ROOT / "data" / "book.txt")
    where = our_moves(lines)
    items = list(where)
    with ThreadPoolExecutor(a.jobs) as pool:
        parts = pool.map(lambda i: losses(items[i :: a.jobs], a.depth), range(a.jobs))
        loss = {k: v for part in parts for k, v in part.items()}
    with (RESULTS / "book_check.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["line", "loss_in_pawns", "stockfish_prefers", "kept"])
        for key, (gap, best) in sorted(loss.items(), key=lambda x: -x[1][0]):
            writer.writerow([where[key], f"{gap:.2f}", best, gap <= a.limit])
    kept: list[str] = []
    for side, moves in lines:
        board, good = chess.Board(), []
        for text in moves:
            move = board.parse_san(text.rstrip("?"))
            if board.turn == side and loss[board.epd(), move.uci()][0] > a.limit:
                print(f"cut at {text}: {' '.join(moves)} ({loss[board.epd(), move.uci()][0]:.2f} pawns)")
                break
            good.append(text)
            board.push(move)
        while good and (len(good) % 2 == 1) != side:
            good.pop()  # a trailing reply without our answer is useless
        line = f"{'white' if side else 'black'} {' '.join(good)}"
        if good and line not in kept:
            kept.append(line)
    (ROOT / "data" / "book_checked.txt").write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(items)} moves checked at depth {a.depth}, {len(kept)} of {len(lines)} lines in use")


if __name__ == "__main__":
    main()
