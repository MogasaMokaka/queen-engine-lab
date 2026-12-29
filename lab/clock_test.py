"""Better use of the clock in games without extra seconds, such as 3+0. On GitHub only.

29 December: version 3 lost a 3+0 game with 76 of 180 seconds unused. It keeps the internet
delay of 180 moves in reserve from the first move on. The plans here spend more in the first 60
moves and keep a firm floor for very long endgames. An earlier plan without that floor was 56
Elo better, but its clock ran out in a game of 134 moves.

Played as on Lichess: both sides think on the other's time, and every move costs the measured
delay. Three times as fast, delay included.
"""

import argparse
from pathlib import Path

from lab import promote
from lab.match import TOOLS, frozen, openings
from lab.safe import write_text
from lab.stats import points_for, read_games

PLANS = {
    "1": ("more time for the first 60 moves", (130, 100, 16, 20)),
    "2": ("even more time for the first 60 moves", (110, 90, 17, 16)),
}
NAMES = ("RESERVE", "LEAST", "FLOOR", "SHARE")
MOST, PAIRS_EACH, GAIN = 720, 5, [0, 12]
BASE, SPEED, THREADS = 180, 3, 2  # both think all the time: together they fill the four threads
OVERHEAD = 435  # what the live bot allows for each move now


def name(plan: str) -> str:
    return f"K_clock_{plan}"


def setup(plan: str, begun: dict | None = None) -> dict:
    """A test that has begun keeps its two sides, whatever is proven in the meantime."""
    new = [f"P CLOCK_{k}={v}" for k, v in zip(NAMES, PLANS[plan][1], strict=True)]
    same = ["Hash=64", "QueenStyle=0", "OwnBook=false", f"Threads={THREADS}"]
    same += [f"Move Overhead={round(OVERHEAD / SPEED)}", *promote.options_for_tests()]
    return {"new": new, "max": MOST, **(begun or {"a": [*same, *new], "b": same})}


def play(plan: dict, part: int, out: Path) -> None:
    from lab import real_clock

    program = str(frozen(TOOLS / "builds" / "base-5.exe"))
    setups = {
        n: {"cmd": program, "options": promote.as_options(plan[n.lower()]), "ponder": True, "margin": 50}
        for n in "AB"
    }
    rules = argparse.Namespace(base=BASE, inc=0, speed=SPEED, endless=False, moves=400)
    fens = openings(plan["max"] // 2, 500, "varied.epd")
    for i in plan["chunks"][part :: plan["machines"]]:
        games = [real_clock.play(fens[i], white, setups, rules, 1000 * i + k) for k, white in enumerate("AB")]
        write_text(out / f"chunk_{i:04}.pgn", "\n\n".join(str(g) for g in games) + "\n\n")
        print(i, [(g.headers["Result"], g.headers["Termination"]) for g in games], flush=True)


def lost_on_time(files: list[Path]) -> bool:
    """A plan that ever runs out of time is never used."""
    late = [g for g in read_games(files) if "time" in g.headers.get("Termination", "")]
    return any(points_for(g, "A") == 0 for g in late)
