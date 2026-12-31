"""Sequential test (SPRT): new against old until the answer is clear.

python -m lab.sprt NAME NEW.exe OLD.exe --gain 0 8 [--tc 3+0.03] [--a OPTION=VALUE] [--b ...]

Asks which fits the games better: "gains nothing" (first number) or "gains this much Elo"
(second number). Stops when one is 20 times as likely, or at --max games. Every opening is
played with both colours and each pair counts as one result, which is what makes the error
estimate right. Finished games are kept, so it can be stopped at any time.
"""

import argparse
import json
import math
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from bot.settings import STATE
from lab.match import (
    CHUNK,
    PRACTICE,
    RESULTS,
    engine_args,
    finished,
    frozen,
    openings,
    play_chunk,
    save,
    summarise,
)
from lab.promote import options_for_tests, passed
from lab.safe import write_text
from lab.stats import points_for, read_games

BOUND = math.log(0.95 / 0.05)
SPEED = STATE / "games-at-once"  # the worker changes this number with the temperature
CORES = 8
PLAIN = ["Hash=16", "QueenStyle=0", "OwnBook=false"]


def at_once(first: int, threads: int) -> int:
    """How many games run side by side now. Engines with several threads need whole cores."""
    try:
        wanted = int(SPEED.read_text()) if not PRACTICE else first
    except (OSError, ValueError):
        wanted = first
    # The number says how many threads may be busy, and a game keeps `threads` of them busy.
    return max(1, min(wanted, CORES) // threads) if threads > 1 else max(1, wanted)


def expected(elo: float) -> float:
    return 1 / (1 + 10 ** (-elo / 400))


def evidence(counts: list[int], elo0: float, elo1: float) -> float:
    """Log of how much better elo1 explains the pair results than elo0 does.
    counts: pairs that scored 0, 0.5, 1, 1.5 and 2 points. Normal approximation."""
    n = sum(counts)
    if n < 20:
        return 0.0
    scores = [0, 0.25, 0.5, 0.75, 1]
    mean = sum(c * s for c, s in zip(counts, scores, strict=True)) / n
    # Half a pair in every group keeps the variance honest in one-sided starts.
    spread = sum((c + 0.1) * (s - mean) ** 2 for c, s in zip(counts, scores, strict=True)) / n
    s0, s1 = expected(elo0), expected(elo1)
    return n * (s1 - s0) * (2 * mean - s0 - s1) / (2 * spread)


def pair_counts(pgn: Path) -> list[int]:
    by_opening: dict[str, list[float]] = {}
    for game in read_games([pgn]):
        points = points_for(game, "A")
        if points is not None:
            by_opening.setdefault(game.headers.get("FEN", ""), []).append(points)
    counts = [0] * 5
    for v in by_opening.values():
        for i in range(0, len(v) - 1, 2):
            counts[int(2 * (v[i] + v[i + 1]))] += 1
    return counts


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("new", type=Path)
    ap.add_argument("old", type=Path)
    ap.add_argument("--gain", nargs=2, type=float, default=[0, 12])
    ap.add_argument("--tc", default="2+0.02")
    ap.add_argument("--max", type=int, default=3_000)
    ap.add_argument("--openings", default="varied.epd")
    ap.add_argument("--a", nargs="*", default=[])
    ap.add_argument("--b", nargs="*", default=[])
    ap.add_argument("--a-file", type=Path, help="more options of the new side, one a line")
    ap.add_argument("--live", nargs="*", help="options for the live bot, when the test uses smaller ones")
    ap.add_argument("--b-time", type=float, help="so many times more time for the old side")
    ap.add_argument("--a-nodes", type=int, help="exact max nodes per move for side A")
    ap.add_argument("--b-nodes", type=int, help="exact max nodes per move for side B")
    ap.add_argument("--fixed", action="store_true", help="play all --max games; decide only at the end")
    ap.add_argument("--part", default="", help="what kind of games these are, when not whole games")
    ap.add_argument("--title", default="", help="with a title, a passed test is put to use")
    ap.add_argument("--concurrency", type=int, default=10)
    return ap.parse_args(argv)


def uneven(sides: list[str], tc: str, b_time: float) -> list[str]:
    """The clock written behind each engine: B gets `b_time` times the time of A."""
    base, inc = (float(x) for x in tc.split("+"))
    half = sides.index("-engine", 1)
    return [*sides[:half], f"tc={tc}", *sides[half:], f"tc={base * b_time:.2f}+{inc * b_time:.3f}"]


def with_nodes(sides: list[str], a_nodes: int | None, b_nodes: int | None) -> list[str]:
    """Per-engine fixed node limit per move (used to match phone NPS exactly)."""
    half = sides.index("-engine", 1)
    left = [*sides[:half], *([f"nodes={a_nodes}"] if a_nodes else [])]
    right = [*sides[half:], *([f"nodes={b_nodes}"] if b_nodes else [])]
    return [*left, *right]


def main(argv: list[str] | None = None) -> dict:
    a = arguments(argv)
    if a.a_file:
        if not a.a_file.exists():
            print("Nothing to test: the step before found no improvement.")
            return {}
        a.a += a.a_file.read_text(encoding="utf-8").split("\n")
        a.a = [x for x in a.a if x]
    for x in a.a:
        # A missing file would silently test the engine against itself.
        if x.startswith(("Network File=", "Syzygy Path=")):
            for file in x.split("=", 1)[1].split(";"):
                if not Path(file).exists():
                    raise SystemExit(f"{file} does not exist, nothing to test")
    if PRACTICE:
        a.max = 2
    own = {"new": a.new.name, "old": a.old.name, "a": a.a, "b": a.b}
    # What earlier tests have proven is on for both sides.
    plain = [*PLAIN, *options_for_tests()]
    sides = engine_args("A", frozen(a.new), [*plain, *a.a]) + engine_args("B", frozen(a.old), [*plain, *a.b])
    tc = a.tc
    if a.b_time:
        sides, tc = uneven(sides, a.tc, a.b_time), ""
    folder = RESULTS / "pgn" / a.name
    folder.mkdir(parents=True, exist_ok=True)
    setup = {"own": own, "sides": sides, "tc": a.tc, "gain": a.gain, "openings": a.openings}
    note = folder / "setup.json"
    before = json.loads(note.read_text(encoding="utf-8")) if note.exists() else setup
    sides = setup["sides"] = before["sides"]  # a test keeps the rules it began with
    if before != setup:
        raise SystemExit(f"{a.name} was started with other settings; choose a new name")
    write_text(note, json.dumps(setup, indent=1))

    half = CHUNK // 2
    fens = openings(a.max // 2, 1, a.openings)
    parts = [(folder / f"chunk_{i // half:04}.pgn", fens[i : i + half]) for i in range(0, len(fens), half)]
    counts = [0] * 5
    done = [p for p, f in parts if finished(p, 2 * len(f))]
    for p in done:
        counts = [x + y for x, y in zip(counts, pair_counts(p), strict=True)]
    todo = iter([x for x in parts if x[0] not in set(done)])
    print(f"{a.name}: {2 * sum(counts)} games already played", flush=True)

    threads = max([int(x.split("=")[1]) for x in [*a.a, *a.b] if x.startswith("Threads=")] or [1])

    def verdict() -> str:
        value = evidence(counts, *a.gain)
        return "PASSED" if value >= BOUND else "FAILED" if value <= -BOUND else ""

    with ThreadPoolExecutor(32) as pool:
        running = {}
        while not (answer := verdict()):
            while len(running) < at_once(a.concurrency, threads) and (job := next(todo, None)):
                running[pool.submit(play_chunk, job[0], job[1], sides, tc)] = job[0]
            if not running:
                answer = "UNDECIDED"
                break
            for f in wait(running, return_when=FIRST_COMPLETED)[0]:
                pgn = running.pop(f)
                f.result()
                done.append(pgn)
                counts = [x + y for x, y in zip(counts, pair_counts(pgn), strict=True)]
            shown = evidence(counts, *a.gain)
            print(f"{2 * sum(counts)} games, pairs {counts}, evidence {shown:+.2f}", flush=True)
            write_text(
                folder / "sprt.json",
                json.dumps({"games": 2 * sum(counts), "evidence": round(shown, 2), "bound": round(BOUND, 2)}),
            )
        for f in running:
            f.cancel()
        # The last running parts finish and count too, but cannot change the verdict.
    everything = [p for p, f in parts if finished(p, 2 * len(f))]
    row = summarise(a.name, everything)
    row |= {"verdict": answer, "title": a.title, "part": a.part, "time": round(time.time())}
    save(row)
    if answer == "PASSED" and a.title:
        live = passed(a.name, a.title, frozen(a.new), a.a, row, a.live)
        print("kept, goes live with the next version" if live else "kept already")
    for k in ("match", "verdict", "wins", "draws", "losses", "elo", "margin", "games", "problem_endings"):
        print(f"{k:16} {row[k]}")
    return row


if __name__ == "__main__":
    main()
