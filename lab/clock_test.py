"""Better use of the clock in 3+0 and 5+0. On GitHub only.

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
for the next version, so it needs the usual evidence and no game lost on time. It was 20 +- 16 Elo
worse in 288 games.

Second round, 29 December evening, plans 4 and 5: no fixed plan any more. The reserve follows the
pieces on the board, and moves 21 to 40, where our lost games were decided, get about a third more
time. Plan 5 also gives hard decisions more and clear ones less. Both sides use the best network
proven so far. Rules, written down before the first game: a plan needs the usual evidence in 3+0 and
no game lost on time. Then it plays 5+0, where it must not be behind (0 Elo or more) after ALSO
games, again without losing on time. Only then it joins a version.
"""

import argparse
import json
import random
import time
from pathlib import Path

from lab import promote, sprt
from lab.match import RESULTS, ROOT, TOOLS, finished, frozen, openings, summarise
from lab.safe import write_text
from lab.stats import points_for, read_games

NAME = "K_clock_smart"
PLANS = {  # RESERVE, LEAST, FLOOR, SHARE
    "1": ("more time for the first 60 moves", (130, 100, 16, 20)),
    "2": ("even more time for the first 60 moves", (110, 90, 17, 16)),
    "3": ("a fifth more time early, the same care late", (180, 110, 13, 14)),
    "4": ("the reserve follows the pieces", {"BY_PIECES": 1, "SHARE": 16, "EARLY": 30}),
    "5": (
        "the reserve follows the pieces, hard moves get more",
        {"BY_PIECES": 1, "SHARE": 16, "EARLY": 30, "BY_WORK": 1},
    ),
}
NOW = ("4", "5")  # the plans of this round
NAMES = ("RESERVE", "LEAST", "FLOOR", "SHARE")
BASES = (180, 300)  # seconds for a game
MOST, ALSO, PAIRS_EACH, GAIN = 1600, 288, {180: 4, 300: 2}, [0, 12]
THREADS, HASH, OVERHEAD = 4, 128, 435  # the live bot allows 435 ms for each move now
LONG, GO_ON, ENOUGH_LONG = 120, 150, 50
FILES = {b: RESULTS / f"clock_smart_{b}.json" for b in BASES}


def ready() -> bool:
    """The engine must know the new clock, and the first Leela networks must be here: their matches go
    first, and the clock is tested with the winner."""
    engine = "CLOCK_BY_PIECES" in (ROOT / "src" / "params.rs").read_text(encoding="utf-8")
    return engine and any((RESULTS / "network").glob("leela-*.nn"))


def found(base: int) -> dict:
    rows = json.loads(FILES[base].read_text(encoding="utf-8")) if FILES[base].exists() else {}
    rows.pop("played_by", None)
    return rows


def plans(base: int) -> tuple[str, ...]:
    """In 5+0 only what is proven in 3+0."""
    if base == BASES[0]:
        return NOW
    winner = best(found(BASES[0]), proven)
    return (winner,) if winner else ()


def options(plan: str) -> list[str]:
    new = PLANS[plan][1]
    pairs = new.items() if isinstance(new, dict) else zip(NAMES, new, strict=True)
    return [f"P CLOCK_{k}={v}" for k, v in pairs]


def plan_of(i: int, now: tuple[str, ...] = NOW) -> str:
    """Pairs take turns, so that both plans meet the same openings."""
    return now[i % len(now)]


def setup(live: dict, base: int = BASES[0]) -> dict:
    same = ["QueenStyle=0", "OwnBook=false"]
    same += [f"{k}={v}" for k, v in live.items() if k not in {"Threads", "Hash"}]
    same += [f"Threads={THREADS}", f"Hash={HASH}", f"Move Overhead={OVERHEAD}"]
    most = MOST if base == BASES[0] else ALSO
    return {"max": most, "base": base, "now": list(plans(base)), "a": same, "b": same}


def chunks(known: set[int], machines: int, base: int = BASES[0]) -> list[int]:
    """What to play next. No more games for a plan that has lost on time or is clearly no better."""
    now, rows = plans(base), found(base)
    out = {k for k, v in rows.items() if v["flags"] or v.get("evidence", 0) <= -sprt.BOUND}
    if base == BASES[0]:
        most = MOST
    else:
        most, out = ALSO, {k for k in out if rows[k]["flags"]}
    left = [i for i in range(most // 2) if i not in known and now and plan_of(i, now) not in out]
    return left[: machines * PAIRS_EACH[base]]


def delay(dice: random.Random) -> float:
    """Seconds that a move costs on Lichess beyond our thinking: 0.46 on average."""
    x = dice.random()
    if x < 0.8:
        return dice.uniform(0.38, 0.47)
    return dice.uniform(0.49, 0.62) if x < 0.96 else dice.uniform(0.62, 0.95)


def play(plan: dict, part: int, out: Path) -> None:
    from lab import real_clock

    base, now = plan["base"], tuple(plan["now"])
    program = str(frozen(TOOLS / "builds" / "base-5.exe"))
    rules = argparse.Namespace(base=base, inc=0, speed=1, endless=False, moves=400, go_on=GO_ON, delay=delay)
    fens = openings(plan["max"] // 4, 500, "varied.epd")
    for i in plan["chunks"][part :: plan["machines"]]:
        sides = {"A": [*plan["b"], *options(plan_of(i, now))], "B": plan["b"]}
        setups = {
            n: {"cmd": program, "options": promote.as_options(o), "ponder": True, "margin": 50}
            for n, o in sides.items()
        }
        games = [
            real_clock.play(fens[i // 2], white, setups, rules, 1000 * i + k) for k, white in enumerate("AB")
        ]
        for g in games:
            g.headers["Plan"] = plan_of(i, now)
        write_text(out / f"chunk_{i:04}.pgn", "\n\n".join(str(g) for g in games) + "\n\n")
        print(i, [(dict(g.headers)) for g in games], flush=True)


def judge(files: list[Path], now: tuple[str, ...] = NOW) -> dict:
    """The result of each plan so far."""
    found = {}
    for p in now:
        title = PLANS[p][0]
        mine = [f for f in files if plan_of(int(f.stem.split("_")[1]), now) == p and finished(f, 2)]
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


def also(row: dict) -> bool:
    """In 5+0, for a plan that is proven in 3+0."""
    return row["games"] >= ALSO and row["elo"] >= 0 and not row["flags"] and not row["errors"]


def proven(row: dict) -> bool:
    """For the next version: the evidence that every other change needs too."""
    return row["evidence"] >= sprt.BOUND and not row["flags"] and not row["errors"]
