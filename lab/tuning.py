"""Finds better numbers for the search by playing, on GitHub's machines only.

In each round all games start from the same numbers. Every ten games both sides get opposite
small random changes of all numbers at once. Over thousands of games it shows for each number
which direction wins more. Then all numbers move a little and the next round begins. What
comes out is only a proposal: a normal test against the old numbers decides.

Rounds 1 to 3 were played with our own network 7. The networks from Leela data judge differently, so
their rounds are a series of their own, 11 to 15, which begins with the numbers of the engine again.
"""

import json
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lab import promote, sprt
from lab.match import CHUNK, RESULTS, engine_args, finished, openings, play_chunk
from lab.safe import write_text

HOME = RESULTS / "tuning"
ROUNDS = 5
SERIES = 10  # the first round of the series is the next one
MINUTES = 12
CLOCK = "1+0.01"
# Name: value in the engine, size of the change, least, most.
NUMBERS = {
    "RFP_MARGIN": (80, 10, 30, 150),
    "LMR_DIVISOR": (230, 20, 150, 350),
    "LMR_BASE": (60, 15, 0, 150),
    "LMR_HISTORY": (9000, 1500, 3000, 20000),
    "FUTILITY_BASE": (100, 20, 0, 250),
    "FUTILITY_STEP": (90, 12, 40, 180),
    "SEE_QUIET": (60, 12, 20, 120),
    "SEE_CAPTURE": (110, 18, 40, 200),
    "DELTA": (180, 30, 60, 350),
    "ASPIRATION": (18, 4, 6, 60),
}


def tuned(number: int) -> Path:
    """What the series of this round has learned."""
    return HOME / (f"tuned-{number // 10}.txt" if number > 10 else "tuned.txt")


def start(number: int) -> dict[str, float]:
    """The numbers this round begins with."""
    before = HOME / f"round-{number - 1}.json"
    if number % 10 != 1 and before.exists():
        return json.loads(before.read_text(encoding="utf-8"))["after"]
    return {k: float(v[0]) for k, v in NUMBERS.items()}


def options(middle: dict[str, float], signs: dict[str, int], side: int) -> list[str]:
    out = []
    for name, (_, step, least, most) in NUMBERS.items():
        out.append(f"P {name}={round(min(most, max(least, middle[name] + side * signs[name] * step)))}")
    return out


def play(number: int, part: int, out: Path, engine: Path, at_once: int) -> None:
    middle, until = start(number), time.time() + 60 * MINUTES
    chance = random.Random(1_000 * number + part)
    plain = [*sprt.PLAIN, *promote.options_for_tests()]
    fens, half = openings(30_000, 500 + number, "varied.epd")[part::18], CHUNK // 2
    work = [
        (i, {k: chance.choice((-1, 1)) for k in NUMBERS}, fens[i * half : (i + 1) * half])
        for i in range(len(fens) // half)
    ]

    def one(job: tuple) -> dict | None:
        i, signs, some = job
        if time.time() > until:
            return None
        sides = engine_args("A", engine, [*plain, *options(middle, signs, 1)])
        sides += engine_args("B", engine, [*plain, *options(middle, signs, -1)])
        pgn = out / f"chunk_{i:04}.pgn"
        play_chunk(pgn, some, sides, CLOCK)
        if not finished(pgn, 2 * len(some)):
            return None
        counts = sprt.pair_counts(pgn)
        pgn.unlink()
        won = sum((k - 2) / 2 * n for k, n in enumerate(counts)) / max(1, sum(counts))
        return {"signs": signs, "won": won, "games": 2 * sum(counts)}

    with ThreadPoolExecutor(at_once) as pool:
        rows = [x for x in pool.map(one, work) if x]
    write_text(out / f"tuning_{part:02}.jsonl", "".join(json.dumps(x) + "\n" for x in rows))


def learn(number: int, rows: list[dict]) -> dict:
    """Moves every number in the direction that won, by at most one step."""
    if not rows:
        raise SystemExit("no games arrived")
    middle, after, slopes = start(number), {}, {}
    count = len(rows)
    average = sum(r["won"] for r in rows) / count
    noise = (sum((r["won"] - average) ** 2 for r in rows) / count / count) ** 0.5 or 1.0
    for name, (_, step, least, most) in NUMBERS.items():
        slope = sum(r["won"] * r["signs"][name] for r in rows) / count
        slopes[name] = round(slope / noise, 2)  # beyond 2 it is hardly chance
        move = step * max(-1.0, min(1.0, slope / noise / 2.5))
        after[name] = round(min(most, max(least, middle[name] + move)), 1)
    result = {"games": sum(r["games"] for r in rows), "before": middle, "slopes": slopes, "after": after}
    HOME.mkdir(parents=True, exist_ok=True)
    write_text(HOME / f"round-{number}.json", json.dumps(result, indent=1))
    write_text(tuned(number), "\n".join(f"P {k}={round(v)}" for k, v in after.items()) + "\n")
    return result


def main() -> int:
    print("This runs on GitHub only, see lab/cloud.py.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
