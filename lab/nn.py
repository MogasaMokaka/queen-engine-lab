"""Our own network, in rounds, as background jobs. Every program is our own (src/bin).

python -m lab.nn data --round 1     games against ourselves, from varied starting positions
python -m lab.nn teach --round 1    Stockfish, as a separate program, scores every position
python -m lab.nn train --round 1    train on those scores and on the results of the games

Round 2 and later also start games from the positions the last network got most wrong, and
train on the data of all rounds. Everything saves as it goes and continues after any stop.
"""

import argparse
import shutil
import subprocess
import sys

from lab.king_defence import WORK
from lab.match import PRACTICE, ROOT, TOOLS, tool
from lab.match import WORK as LARGE

HOME = LARGE / "network"
PROGRAMS = TOOLS / "builds"
NODES = 3_000  # Stockfish's search for each position
POSITIONS, EPOCHS = 12_000_000, 20  # for each round


def freeze() -> None:
    """Copy freshly built programs to where the jobs use them, so later builds do not disturb."""
    for name in ("datagen", "trainer", "teacher", "tune"):
        shutil.copy(ROOT / "target-native" / "release" / f"{name}.exe", PROGRAMS / f"{name}.exe")


def starts(number: int) -> str:
    """King attacks from our games, and in later rounds the worst positions of the last one."""
    out = HOME / f"round-{number}" / "starts.txt"
    if not out.exists():
        from lab import hard

        lines = (WORK / "positions.txt").read_text(encoding="utf-8").splitlines()
        fens = [x.split("|")[0] for x in lines if "|king:" in x]
        if number > 1:
            worst = HOME / f"round-{number - 1}" / "worst.txt"
            # Twice, so that many games start from them as well.
            fens += 2 * worst.read_text(encoding="utf-8").splitlines()
        fens += 5 * hard.seeds(number)  # positions of lost games that we judged wrong
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(fens) + "\n", encoding="utf-8")
    return str(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["data", "teach", "train", "freeze"])
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--wide", action="store_true", help="twice as wide, on GitHub only")
    ap.add_argument("--positions", type=int, default=POSITIONS)
    ap.add_argument("--epochs", type=int, default=EPOCHS)
    ap.add_argument("--concurrency", type=int, default=10)
    a = ap.parse_args()
    if PRACTICE:
        a.positions, a.epochs = 20_000, 1
    if a.what == "freeze":
        freeze()
        return 0

    threads, here = a.concurrency, HOME / f"round-{a.round}"
    games, scored = here / "games", HOME / "scored"
    if a.what == "data":
        command = [PROGRAMS / "datagen.exe", games, threads, a.positions, starts(a.round)]
        if a.round > 1:  # the last network plays the games
            command.append(HOME / f"round-{a.round - 1}" / "network.nn")
    elif a.what == "teach":
        sf = tool("stockfish/**/stockfish*.exe")
        command = [
            PROGRAMS / "teacher.exe",
            "records",
            games,
            scored,
            sf,
            threads,
            500 if PRACTICE else NODES,
        ]
    else:
        command = [PROGRAMS / "trainer.exe", scored, here, threads, a.epochs]
    return subprocess.call([str(x) for x in command])


if __name__ == "__main__":
    sys.exit(main())
