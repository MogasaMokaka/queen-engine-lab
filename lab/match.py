"""Resumable engine matches. Work is split into small chunks and finished chunks are never replayed.

Example: python -m lab.match style100 --a QueenStyle=100 --b QueenStyle=0 --games 400
"""

import argparse
import csv
import hashlib
import io
import json
import os
import random
import re
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

import chess
import chess.pgn

from lab.safe import write_text
from lab.stats import elo_from_pairs, points_for, queen_game, queen_summary, read_games

ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(os.environ.get("QUEEN_TOOLS", ROOT.parent / "queen-tools"))
# A practice run of the queue keeps everything it makes in a folder of its own.
PRACTICE = os.environ.get("QUEEN_PRACTICE", "")
# On GitHub the results have a folder of their own, see lab/cloud.py.
RESULTS = Path(os.environ.get("QUEEN_RESULTS", ROOT / "lab" / "results"))
if PRACTICE:
    RESULTS = Path(PRACTICE) / "results"
WORK = Path(PRACTICE) / "work" if PRACTICE else TOOLS  # large files, never in the repository
ENGINE = ROOT / "target" / "release" / "queen-engine.exe"
CHUNK = 10  # games; many chunks run side by side so no core waits for a slow game
CLEAN = {"normal", "adjudication"}


def tool(pattern: str) -> Path:
    found = sorted(TOOLS.glob(pattern))
    if not found:
        raise SystemExit(f"{pattern} not found under {TOOLS}")
    return found[0]


def frozen(engine: Path) -> Path:
    """A private copy named after its contents, so a rebuild cannot change a running match."""
    data = engine.read_bytes()
    copy = TOOLS / "builds" / f"queen-{hashlib.sha256(data).hexdigest()[:12]}.exe"
    if not copy.exists():
        copy.parent.mkdir(parents=True, exist_ok=True)
        fresh = copy.with_suffix(f".{os.getpid()}")
        fresh.write_bytes(data)
        fresh.chmod(0o755)  # Linux starts only files that are marked as programs
        fresh.replace(copy)
    return copy


def openings(count: int, seed: int, book: str = "openings.epd") -> list[str]:
    lines = (ROOT / "lab" / book).read_text(encoding="utf-8").split("\n")
    lines = [x for x in lines if x.strip()]
    random.Random(seed).shuffle(lines)
    return [lines[i % len(lines)] for i in range(count)]


def finished(pgn: Path, games: int) -> bool:
    if not pgn.exists():
        return False
    text = pgn.read_text(encoding="utf-8", errors="replace")
    return len(re.findall(r'^\[Result "(?:1-0|0-1|1/2-1/2)"\]', text, re.M)) >= games


def engine_args(name: str, cmd: Path, options: list[str]) -> list[str]:
    last = {o.split("=", 1)[0]: o for o in options}  # each option once: the last one counts
    return ["-engine", f"name={name}", f"cmd={cmd}", *[f"option.{o}" for o in last.values()]]


def full_pairs(pgn: Path) -> list[chess.pgn.Game]:
    """Games of every opening that was played with both colours. fastchess adds each game
    as it ends, so after a power cut at most the last one is damaged."""
    if not pgn.exists():
        return []
    by_opening: dict[str, list[chess.pgn.Game]] = defaultdict(list)
    for game in read_games([pgn]):
        if points_for(game, "A") is not None and not game.errors:
            by_opening[game.board().epd()].append(game)
    return [g for games in by_opening.values() for g in games[: len(games) // 2 * 2]]


def keep_partial(pgn: Path, partial: Path) -> list[chess.pgn.Game]:
    """Move finished pairs of an interrupted run into the .kept file and return all kept games."""
    kept = pgn.with_suffix(".kept")
    games = full_pairs(kept) + full_pairs(partial)
    if games:
        write_text(kept, "\n\n".join(str(g) for g in games) + "\n\n")
    partial.unlink(missing_ok=True)
    return games


def play_chunk(pgn: Path, fens: list[str], sides: list[str], tc: str) -> None:
    partial = pgn.with_suffix(".partial")
    done = Counter(g.board().epd() for g in keep_partial(pgn, partial))
    todo = []
    for fen in fens:
        epd = chess.Board(fen).epd()
        if done[epd] >= 2:
            done[epd] -= 2
        else:
            todo.append(fen)
    if todo:
        book = pgn.with_suffix(".epd")
        write_text(book, "\n".join(todo) + "\n")
        cmd = [str(tool("fastchess/**/fastchess.exe")), *sides]
        # An empty tc: each side brings its own.
        each = [f"tc={tc}"] if tc else []
        cmd += ["-each", *each, "timemargin=0", "-rounds", str(len(todo)), "-games", "2", "-repeat"]
        cmd += ["-openings", f"file={book}", "format=epd", "order=sequential"]
        cmd += ["-concurrency", "1", "-recover", "-pgnout", f"file={partial}", "notation=san"]
        cmd += ["-config", f"outname={pgn.with_suffix('.json')}"]
        run = subprocess.run(
            cmd, capture_output=True, text=True, cwd=pgn.parent, encoding="utf-8", errors="replace"
        )
        pgn.with_suffix(".log").write_text(run.stdout + run.stderr, encoding="utf-8")
        book.unlink()
    games = keep_partial(pgn, partial)
    if len(games) < 2 * len(fens):
        raise SystemExit(f"chunk {pgn.name} is not complete, see {pgn.with_suffix('.log')}")
    pgn.with_suffix(".kept").replace(pgn)


def summarise(name: str, pgns: list[Path]) -> dict:
    pairs: dict[str, list[float]] = defaultdict(list)
    endings: Counter = Counter()
    ours, theirs = [], []
    for game in read_games(pgns):
        points = points_for(game, "A")
        if points is None:
            continue
        pairs[game.headers.get("FEN", "")].append(points)
        endings[game.headers.get("Termination", "normal")] += 1
        ours.append(queen_game(game, "A"))
        theirs.append(queen_game(game, "B"))
    # The same opening can appear in two chunks: cut its games into pairs again.
    complete = [tuple(v[i : i + 2]) for v in pairs.values() for i in range(0, len(v) - 1, 2)]
    row = {"match": name, **asdict(elo_from_pairs(complete)), "games": 2 * len(complete)}
    row["elo"], row["margin"] = round(row["elo"], 1), round(row["margin"], 1)
    row["problem_endings"] = sum(n for k, n in endings.items() if k not in CLEAN)
    row |= {f"a_{k}": v for k, v in queen_summary(ours).items() if k != "games"}
    row |= {f"b_{k}": v for k, v in queen_summary(theirs).items() if k != "games"}
    print("endings:", dict(endings))
    return row


def save(row: dict) -> None:
    path = RESULTS / "matches.csv"
    rows = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["match"] != row["match"]]
    rows.append(row)
    out = io.StringIO()
    writer = csv.DictWriter(
        out, fieldnames=list(dict.fromkeys(k for r in rows for k in r)), lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    write_text(path, out.getvalue())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--a", nargs="*", default=[], help="UCI options of side A, like QueenStyle=100")
    ap.add_argument("--b", nargs="*", default=[])
    ap.add_argument("--a-cmd", type=Path, default=ENGINE)
    ap.add_argument("--b-cmd", type=Path, default=ENGINE)
    ap.add_argument("--stockfish-elo", type=int, help="make side B Stockfish at this UCI_Elo")
    ap.add_argument("--games", type=int, default=400)
    ap.add_argument("--tc", default="4+0.04")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--openings", default="openings.epd", help="file inside lab/")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()

    b_cmd, b_options = a.b_cmd if a.stockfish_elo else frozen(a.b_cmd), a.b
    if a.stockfish_elo:
        b_cmd = tool("stockfish/**/stockfish*.exe")
        b_options = ["UCI_LimitStrength=true", f"UCI_Elo={a.stockfish_elo}"]
    sides = engine_args("A", frozen(a.a_cmd), ["Hash=16", *a.a]) + engine_args(
        "B", b_cmd, ["Hash=16", *b_options]
    )
    folder = RESULTS / "pgn" / a.name
    folder.mkdir(parents=True, exist_ok=True)
    # Resuming with another engine or other settings would mix results: refuse.
    setup = {"sides": sides, "tc": a.tc, "seed": a.seed}
    note = folder / "setup.json"
    if note.exists() and json.loads(note.read_text(encoding="utf-8")) != setup:
        raise SystemExit(f"{a.name} was started with other settings; choose a new name")
    note.write_text(json.dumps(setup, indent=1), encoding="utf-8")
    fens = openings(a.games // 2, a.seed, a.openings)
    half = CHUNK // 2
    parts = [fens[i : i + half] for i in range(0, len(fens), half)]
    pgns = [folder / f"chunk_{i:03}.pgn" for i in range(len(parts))]
    todo = [(p, f) for p, f in zip(pgns, parts, strict=True) if not finished(p, 2 * len(f))]
    print(f"{a.name}: {len(pgns) - len(todo)} of {len(pgns)} chunks already done", flush=True)
    with ThreadPoolExecutor(a.concurrency) as pool:
        jobs = [pool.submit(play_chunk, p, f, sides, a.tc) for p, f in todo]
        for job in as_completed(jobs):
            job.result()
    row = summarise(a.name, pgns)
    save(row)
    for k, v in row.items():
        print(f"{k:34} {v}")


if __name__ == "__main__":
    main()
