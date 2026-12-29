"""How fast the live engine thinks, so that GitHub can play with the laptop's thinking power.

A clock alone says little: a faster machine sees more in the same minute. Before a long match every
machine therefore measures the engine for a few seconds and gives both sides as much time as the
laptop would need for the same number of positions. The laptop's own number is written down here.

python -m lab.laptop_speed      measures this machine, with nothing else running
"""

import statistics
import subprocess
from pathlib import Path

LAPTOP = 2_306_000  # positions a second, four threads, 2400 MHz, network 7; 29 December
THREADS, SECONDS = 4, 2.0
LEAST, MOST = 0.33, 3.0  # beyond this the measurement itself is wrong
PLACES = (
    "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R1BQ1RK1 w - - 0 9",
    "r2q1rk1/1b2bppp/p1n1pn2/1p6/3P4/PBN2N2/1P2QPPP/R1BR2K1 w - - 0 14",
    "2r2rk1/pp1bqppp/4p3/3pP3/3n4/2NB4/PP3PPP/R2QR1K1 w - - 0 17",
    "8/pp3pk1/2p3p1/3r3p/3P3P/1P3KP1/P4P2/3R4 w - - 0 32",
)


def measure(program: Path, given: list[str]) -> int:
    """Positions a second, the middle of a few places, with the threads the live bot uses."""
    wanted = dict(x.split("=", 1) for x in given) | {"Threads": THREADS}
    p = subprocess.Popen([str(program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(text: str, end: str) -> list[str]:
        p.stdin.write(text + "\n")
        p.stdin.flush()
        out = []
        for line in p.stdout:
            out.append(line)
            if line.startswith(end):
                return out
        raise SystemExit("the engine ended while its speed was measured")

    options = [f"setoption name {k} value {v}" for k, v in wanted.items()]
    ask("\n".join(["uci", *options, "isready"]), "readyok")
    speeds = []
    for place in PLACES:
        ask("ucinewgame\nisready", "readyok")
        out = ask(f"position fen {place}\ngo movetime {round(1000 * SECONDS)}", "bestmove")
        words = [x for x in out if " nodes " in x][-1].split()
        nodes, ms = (int(words[words.index(k) + 1]) for k in ("nodes", "time"))
        speeds.append(1000 * nodes / max(1, ms))
    p.communicate("quit\n", timeout=20)
    return round(statistics.median(speeds))


def clock(base: float, more: float, here: int) -> str:
    """The clock on this machine that is worth `base` + `more` seconds on the laptop."""
    factor = LAPTOP / here
    if not LEAST <= factor <= MOST:
        raise SystemExit(f"{here} positions a second here against {LAPTOP} on the laptop: not possible")
    return f"{base * factor:.2f}+{more * factor:.3f}"


def main() -> None:
    from bot.store import Store

    store = Store()
    options = [f"{k}={v}" for k, v in (store.get("engine_options") or {}).items()]
    engine = Path.home() / "queen-tools" / "live" / store.get("engine")
    store.close()
    print([measure(engine, options) for _ in range(3)])


if __name__ == "__main__":
    main()
