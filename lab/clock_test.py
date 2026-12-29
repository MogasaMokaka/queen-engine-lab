"""Better use of the clock in 3+0. On GitHub only.

29 December: version 3 lost a 3+0 game with 76 of 180 seconds unused. It keeps the internet
delay of 180 moves in reserve from the first move on. The plans here spend more in the first 60
moves and keep a firm floor for very long endgames. An earlier plan without that floor was 56
Elo better, but its clock ran out in a game of 134 moves.

Played as on Lichess: version 3 against itself, four threads each, both think on the other's
time, the real clock, and every move costs about 0.46 seconds more. A drawn game is counted as
a draw and then played on to move 150, only to see whether the clocks survive.

First round, 29 December, 72 games each: plan 1 was 49 +- 38 Elo better but lost a game on time
at move 156, plan 2 was not better and its clock ran out in 28 long games. Neither may play.
Plan 3 gives the first 40 moves a fifth more than today and lasts as long as today's plan. It is
for the next version, so it needs the usual evidence and no game lost on time.
"""

import argparse
import json
import random
import time
from pathlib import Path

from lab import promote, sprt
from lab.match import RESULTS, TOOLS, finished, frozen, openings, summarise
from lab.safe import write_text
from lab.stats import points_for, read_games

NAME = "K_clock_3_0_safe"
PLANS = {  # RESERVE, LEAST, FLOOR, SHARE
    "1": ("more time for the first 60 moves", (130, 100, 16, 20)),
    "2": ("even more time for the first 60 moves", (110, 90, 17, 16)),
    "3": ("a fifth more time early, the same care late", (180, 110, 13, 14)),
}
NOW = ("3",)  # the plans of this round
NAMES = ("RESERVE", "LEAST", "FLOOR", "SHARE")
MOST, PAIRS_EACH, GAIN = 1200, 4, [0, 12]
BASE, THREADS, HASH, OVERHEAD = 180, 4, 128, 435  # the live bot allows 435 ms for each move now
LONG, GO_ON, ENOUGH_LONG = 120, 150, 50
FILE = RESULTS / "clock_3_0_safe.json"


def options(plan: str) -> list[str]:
    return [f"P CLOCK_{k}={v}" for k, v in zip(NAMES, PLANS[plan][1], strict=True)]


def plan_of(i: int) -> str:
    """Pairs take turns, so that both plans meet the same openings."""
    return NOW[i % len(NOW)]


def setup(live: dict) -> dict:
    same = ["QueenStyle=0", "OwnBook=false"]
    same += [f"{k}={v}" for k, v in live.items() if k not in {"Threads", "Hash"}]
    return {"max": MOST, "b": [*same, f"Threads={THREADS}", f"Hash={HASH}", f"Move Overhead={OVERHEAD}"]}


def chunks(known: set[int], machines: int) -> list[int]:
    """What to play next. No more games for a plan that has lost on time or is clearly no better."""
    found = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    found.pop("played_by", None)
    out = {k for k, v in found.items() if v["flags"] or v.get("evidence", 0) <= -sprt.BOUND}
    left = [i for i in range(MOST // 2) if i not in known and plan_of(i) not in out]
    return left[: machines * PAIRS_EACH]


def delay(dice: random.Random) -> float:
    """Seconds that a move costs on Lichess beyond our thinking: 0.46 on average."""
    x = dice.random()
    if x < 0.8:
        return dice.uniform(0.38, 0.47)
    return dice.uniform(0.49, 0.62) if x < 0.96 else dice.uniform(0.62, 0.95)


def play(plan: dict, part: int, out: Path) -> None:
    from lab import real_clock

    program = str(frozen(TOOLS / "builds" / "base-5.exe"))
    rules = argparse.Namespace(base=BASE, inc=0, speed=1, endless=False, moves=400, go_on=GO_ON, delay=delay)
    fens = openings(plan["max"] // 4, 500, "varied.epd")
    for i in plan["chunks"][part :: plan["machines"]]:
        sides = {"A": [*plan["b"], *options(plan_of(i))], "B": plan["b"]}
        setups = {
            n: {"cmd": program, "options": promote.as_options(o), "ponder": True, "margin": 50}
            for n, o in sides.items()
        }
        games = [
            real_clock.play(fens[i // 2], white, setups, rules, 1000 * i + k) for k, white in enumerate("AB")
        ]
        for g in games:
            g.headers["Plan"] = plan_of(i)
        write_text(out / f"chunk_{i:04}.pgn", "\n\n".join(str(g) for g in games) + "\n\n")
        print(i, [(dict(g.headers)) for g in games], flush=True)


def judge(files: list[Path]) -> dict:
    """The result of each plan so far."""
    found = {}
    for p in NOW:
        title = PLANS[p][0]
        mine = [f for f in files if plan_of(int(f.stem.split("_")[1])) == p and finished(f, 2)]
        if not mine:
            continue
        games, counts, value = list(read_games(mine)), [0] * 5, 0.0
        for f in mine:
            counts = [x + y for x, y in zip(counts, sprt.pair_counts(f), strict=True)]
        value = sprt.evidence(counts, *GAIN)
        row = summarise(f"{NAME}_{p}", mine)

        def flags(side: str, games=games) -> int:
            late = [
                g
                for g in games
                if g.headers.get("LongFlag") == side
                or "time" in g.headers.get("Termination", "")
                and points_for(g, side) == 0
            ]
            return len(late)

        left = sorted(float(g.headers["LeftA"]) for g in games if "LeftA" in g.headers)
        lasted = [int(g.headers.get("Lasted", 0)) for g in games]
        found[p] = {k: row[k] for k in ("wins", "draws", "losses", "elo", "margin", "games")}
        found[p] |= {"title": title, "options": options(p), "evidence": round(value, 2)}
        found[p] |= {"flags": flags("A"), "old_flags": flags("B"), "long": sum(x > LONG for x in lasted)}
        found[p] |= {"least_left": left[0] if left else None, "time": round(time.time())}
        found[p]["errors"] = sum("error" in g.headers.get("Termination", "") for g in games)
    return found


def good(row: dict) -> bool:
    """May it play 3+0 on 29 December? Clearly better, never late, and tried in long games."""
    clean = not row["flags"] and not row["errors"]
    return clean and row["elo"] > row["margin"] and row["long"] >= ENOUGH_LONG


def best(found: dict, rule=good) -> str | None:
    fine = [p for p, row in found.items() if rule(row)]
    return max(fine, key=lambda p: found[p]["elo"]) if fine else None


def proven(row: dict) -> bool:
    """For the next version: the evidence that every other change needs too."""
    return row["evidence"] >= sprt.BOUND and not row["flags"] and not row["errors"]
