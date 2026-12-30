"""What decides our 3+0 games: the time every move loses on its way, and the size of the network.

The planner's questions of 30 December, after the diagnosis in lab/short_games.py. Not a change of
the engine but three measurements, each over a fixed number of games written down before the first:
- the live version against itself, one side loses no time per move, the other 0.2 s as today;
- the same with 0.45 s, as it was until 29 December 13:00, against 0.2 s;
- network 1 (512 wide, faster) against the live one, both with 0.2 s.

Real 3+0 at the laptop's speed: every machine measures the engine and stretches the clock and the
lost time until both are worth as much as on the laptop (lab/laptop_speed.py). Then all of it is
halved, so that one evening is enough. Each side allows for its own delay, as the live bot does.
Nobody thinks on the other's time: two engines at once would share the four processors.
Nothing here goes live by itself.
"""

import argparse
import random
import time
from pathlib import Path

from lab import laptop_speed
from lab.jobs import RESULTS
from lab.safe import write_text

BASE, FAST, GAMES = 180, 2, 360
THREADS, HASH, MINUTES = 4, 128, 25  # minutes of play in one run
TODAY = 0.2
MEASURED_WITH = "network-7.nn"  # the laptop's number in laptop_speed belongs to this network
TESTS = {  # name: title, seconds lost by A, network of A ("" = the live one)
    "D_lost_none": ("3+0: nothing lost per move instead of 0.2 s", 0.0, ""),
    # Before the first bullet game (30 December): both sides are equal, only losses on time count.
    "D_bullet_1_1": ("1+1: does the clock hold? Losses on time", TODAY, ""),
    "D_bullet_2_1": ("2+1: does the clock hold? Losses on time", TODAY, ""),
    "D_lost_half": ("3+0: 0.45 s lost per move instead of 0.2 s", 0.45, ""),
    "D_network_1": ("3+0: network 1 (512 wide, faster) instead of the live one", TODAY, "leela-1-512-10.nn"),
}
CLOCKS = {"D_bullet_1_1": (60, 1, 120), "D_bullet_2_1": (120, 1, 120)}  # seconds, extra, games
TWO_SPEED_TESTS = {
    "K_clock_3_0_share18": (
        "3+0: use clock better (share 18, early 6) with real 0.17/0.50 s delays",
        ["P CLOCK_SHARE=18", "P CLOCK_EARLY=6"],
        360,
    ),
    "K_clock_3_0_res200": (
        "3+0: slightly larger end reserve (200, least 90) with real 0.17/0.50 s delays",
        ["P CLOCK_RESERVE=200", "P CLOCK_LEAST=90"],
        360,
    ),
}
QUICK_DELAY, SLOW_DELAY, SLOW_AFTER = 0.17, 0.50, 10.0


def clock_of(name: str) -> tuple[int, int, int]:
    if name in TWO_SPEED_TESTS:
        return (BASE, 0, TWO_SPEED_TESTS[name][2])
    return CLOCKS.get(name, (BASE, 0, GAMES))


def file(network: str) -> str:
    return (RESULTS / "network" / network).as_posix()


def ready() -> bool:
    return all(Path(file(n)).exists() for n in (MEASURED_WITH, TESTS["D_network_1"][2]))


def setup(live: dict, name: str) -> dict:
    skip = {"Threads", "Hash", "Move Overhead"}
    same = [
        "QueenStyle=0",
        "OwnBook=false",
        *(f"{k}={v}" for k, v in live.items() if k not in skip | {"OwnBook"}),
    ]
    same += [f"Threads={THREADS}", f"Hash={HASH}"]
    if name in TWO_SPEED_TESTS:
        title, extra_a, games = TWO_SPEED_TESTS[name]
        a = [*same, *extra_a]
        return {
            "title": title,
            "max": games,
            "a": a,
            "b": same,
            "lost": [QUICK_DELAY, QUICK_DELAY],
            "slow_lost": [SLOW_DELAY, SLOW_DELAY],
            "two_speed": True,
            "seed": 900,
            "clock": [BASE, 0],
        }
    title, lost, network = TESTS[name]
    a = [f"Network File={file(network)}" if network and x.startswith("Network File=") else x for x in same]
    base, extra, games = clock_of(name)
    plan = {"title": title, "max": games, "a": a, "b": same, "lost": [lost, TODAY], "seed": 900}
    return plan | {"clock": [base, extra]}


def cost(seconds: float):
    """Four of five moves close to the usual, some up to twice as slow, as measured in live games."""

    def one(dice: random.Random) -> float:
        return seconds * (dice.uniform(0.85, 1.1) if dice.random() < 0.8 else dice.uniform(1.1, 2.0)) / 1.09

    return one


def two_speed_cost(quick: float, slow: float):
    """Real Lichess delay: ~0.17 s for quick moves (<10 s), ~0.50 s after 10+ s of silence."""

    def one(dice: random.Random, thought_s: float) -> float:
        base = slow if thought_s >= SLOW_AFTER else quick
        return base * dice.uniform(0.9, 1.15)

    return one


def sides(plan: dict, program: str, speed: float) -> dict:
    from lab.promote import as_options

    if plan.get("two_speed"):
        return {
            n: {
                "cmd": program,
                "options": as_options([*plan[k], f"Move Overhead={max(1, round(1100 * lost / speed))}"]),
                "margin": 50,
                "cost": two_speed_cost(lost, slow),
                "two_speed": True,
            }
            for n, k, lost, slow in zip("AB", "ab", plan["lost"], plan["slow_lost"], strict=True)
        }
    return {
        n: {
            "cmd": program,
            "options": as_options([*plan[k], f"Move Overhead={max(1, round(1100 * lost / speed))}"]),
            "margin": 50,
            "cost": cost(lost),
        }
        for n, k, lost in zip("AB", "ab", plan["lost"], strict=True)
    }


def play(plan: dict, part: int, out: Path) -> None:
    from lab import real_clock
    from lab.match import TOOLS, frozen, openings

    program = frozen(TOOLS / "builds" / "base-5.exe")
    known = [x for x in plan["b"] if not x.startswith("Network File=")]
    here = laptop_speed.measure(program, [*known, f"Network File={file(MEASURED_WITH)}"])
    base, extra = plan.get("clock", (BASE, 0))
    laptop_speed.clock(base, extra, here)  # stops when the measurement makes no sense
    speed = FAST * here / laptop_speed.LAPTOP
    print(f"SPEED {here}, the laptop {laptop_speed.LAPTOP}: {base / speed:.0f} s for a game", flush=True)
    rules = argparse.Namespace(base=base, inc=extra, speed=speed, endless=False, moves=300)
    fens, until = openings(plan["max"] // 2, plan["seed"], "varied.epd"), time.time() + 60 * MINUTES
    for i in plan["chunks"][part :: plan["machines"]]:
        if time.time() > until:
            break
        setups = sides(plan, str(program), speed)
        games = [real_clock.play(fens[i], white, setups, rules, 1000 * i + k) for k, white in enumerate("AB")]
        write_text(out / f"chunk_{i:04}.pgn", "\n\n".join(str(g) for g in games) + "\n\n")
        print(i, [dict(g.headers) for g in games], flush=True)
