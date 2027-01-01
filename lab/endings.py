"""Collects balanced endgames from our own test games as starting positions: lab/endings.epd."""

import random
import re
import time

from bot.power import lowest_priority, use_cores
from lab.match import ROOT
from lab.stats import read_games

WANTED = 6_000


def value(comment: str) -> float | None:
    found = re.match(r"([+-]?[\d.]+)/", comment)
    return float(found[1]) if found else None


def main() -> None:
    lowest_priority()
    use_cores(6, 7)
    dice, out, until = random.Random(5), set(), time.monotonic() + 1200
    files = sorted((ROOT / "lab" / "results" / "pgn").rglob("*.pgn"))
    dice.shuffle(files)
    read = 0
    for path in files:
        read += 1
        for game in read_games([path]):
            found = []
            for node in game.mainline():
                b = node.board()
                men = (b.occupied & ~b.pawns & ~b.kings).bit_count()
                if men > 6 or not 3 <= b.pawns.bit_count() <= 12 or b.is_check():
                    continue
                score = value(" ".join(node.comments))
                if score is not None and abs(score) <= 1.2:
                    found.append(b.fen())
            if found:
                for fen in dice.sample(found, min(2, len(found))):
                    out.add(" ".join([*fen.split()[:4], "0", "1"]))
        if len(out) >= WANTED or time.monotonic() > until:
            break
    lines = sorted(out)
    dice.shuffle(lines)
    (ROOT / "lab" / "endings.epd").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(read, "files read,", len(lines), "endgames")


if __name__ == "__main__":
    main()
