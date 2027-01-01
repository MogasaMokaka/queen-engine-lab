"""Try every discovered queen setup in real games and make the new book from the good ones.

Each setup is played 40 times by the same engine against itself (QueenStyle 100, no book),
starting right after our queen move and the opponent's ten most sensible answers. The score
is that of the side with the setup. Setups that score badly are dropped.

python -m lab.line_trial            play (resumable) and write the results and the book
"""

import argparse
import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess

from lab.discover import ENGINE, FOLDER, QUICK, Judge
from lab.match import RESULTS, ROOT, engine_args, finished, frozen, play_chunk, tool
from lab.safe import write_text
from lab.stats import points_for, read_games

GAMES = 40
STARTS = GAMES // 4  # different answers; each is played twice with both colours
# White should score a little over half and Black a little under. Below this a setup goes.
LOWEST = {"white": 0.46, "black": 0.42}
OWN_BOOK = ROOT / "data" / "own_book.txt"
TABLE = RESULTS / "own_openings.csv"


def key(line: dict) -> str:
    return line["side"][0] + "_" + "_".join(line["moves"]).replace("+", "").replace("=", "")


def starts(line: dict, judge: Judge) -> list[str]:
    board = chess.Board()
    for san in line["moves"]:
        board.push_san(san)
    losses = judge.losses(board, list(board.legal_moves), QUICK)
    fens = []
    for move in sorted(losses, key=losses.get)[:STARTS]:
        child = board.copy(stack=False)
        child.push(move)
        fens.append(child.fen())
    return [fens[i % len(fens)] for i in range(GAMES // 2)]


def score(line: dict, pgns: list[Path]) -> tuple[int, int, int]:
    """Wins, draws and losses of the side with the setup."""
    us = "White" if line["side"] == "white" else "Black"
    found = [points_for(g, g.headers[us]) for g in read_games(pgns)]
    return found.count(1.0), found.count(0.5), found.count(0.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=5)
    a = ap.parse_args()
    lines = json.loads((FOLDER / "lines.json").read_text(encoding="utf-8"))["lines"]
    tool("fastchess/**/fastchess.exe")  # fail early when it is missing
    judge = Judge(a.concurrency)
    options = ["Hash=16", "OwnBook=false"]
    engine = frozen(ENGINE)
    sides = engine_args("A", engine, options) + engine_args("B", engine, options)
    folder = RESULTS / "pgn" / "L_lines"
    folder.mkdir(parents=True, exist_ok=True)
    jobs = []
    for line in lines:
        fens = starts(line, judge)
        for part in range(0, len(fens), 5):
            jobs.append((folder / f"chunk_{key(line)}_{part // 5}.pgn", fens[part : part + 5]))
    judge.close()
    todo = [(p, f) for p, f in jobs if not finished(p, 2 * len(f))]
    print(f"{len(lines)} setups, {len(jobs) - len(todo)} of {len(jobs)} parts already done", flush=True)
    with ThreadPoolExecutor(a.concurrency) as pool:
        for _ in pool.map(lambda job: play_chunk(job[0], job[1], sides, "2+0.02"), todo):
            pass

    rows = []
    for line in lines:
        won, drawn, lost = score(line, [p for p, _ in jobs if p.name.startswith(f"chunk_{key(line)}_")])
        rate = (won + drawn / 2) / max(won + drawn + lost, 1)
        rows.append(
            {
                "side": line["side"],
                "moves": " ".join(line["moves"]),
                "won": won,
                "drawn": drawn,
                "lost": lost,
                "score_pct": round(100 * rate, 1),
                "kept": int(rate >= LOWEST[line["side"]]),
                "largest_loss": max(line["losses"]),
                "db_games_before": line["games_before_queen_move"],
                "db_games_same_queen_move": line["games_with_queen_move"],
            }
        )
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    write_text(TABLE, out.getvalue())
    kept = [r for r in rows if r["kept"]]
    write_text(OWN_BOOK, "".join(f"{r['side']} {r['moves']}\n" for r in kept))
    for side in LOWEST:
        print(side, sum(r["side"] == side for r in kept), "kept of", sum(r["side"] == side for r in rows))


if __name__ == "__main__":
    main()
