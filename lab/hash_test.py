"""A bigger hash table for the live bot, at the clock it really plays. On GitHub only.

The owner, 29 December: 512 MB and 1024 MB against today's 128 MB, four threads, three-minute
games. A fast game never fills the table, so the fast tests could not answer this.

The rule was written down before the first game: 1024 MB only if it is clearly better than
512 MB and than today's; otherwise 512 MB, unless it did worse than today's. The laptop decides
last, before a version goes live, whether enough memory stays free (see lab/promote.py).
"""

import csv

from lab.match import RESULTS

TODAY, SIZES = 128, (512, 1024)
CLOCK, THREADS = "180+0", 4
GAMES = 540  # for each size
PAIRS_EACH = 5  # on each machine in one run, about an hour
ROOM = 5  # Elo: as good as equal; far less than the games can tell apart


def name(size: int) -> str:
    return f"H_hash_{size}_slow"


def choose(rows: dict[int, dict]) -> int:
    """The size for the next version, from the results against today's size."""
    elo = {n: float(rows[n]["elo"]) for n in SIZES}
    margin = {n: float(rows[n]["margin"]) for n in SIZES}
    between = (margin[512] ** 2 + margin[1024] ** 2) ** 0.5
    if elo[1024] > margin[1024] and elo[1024] - elo[512] > between:
        return 1024
    return 512 if elo[512] >= -ROOM else TODAY


def results() -> dict[int, dict]:
    with (RESULTS / "matches.csv").open(encoding="utf-8", newline="") as f:
        rows = {r["match"]: r for r in csv.DictReader(f)}
    return {n: rows[name(n)] for n in SIZES}
