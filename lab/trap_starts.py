"""Starting positions for the test of traps: one side is clearly worse, but not lost yet.

From the games of our matches on GitHub. Both engines agree on it, two moves in a row, and the worse
side is to move. No engine is needed. -> lab/trap_starts.epd, played with both colours changed, so
that each side has to defend each position once.

python -m lab.trap_starts FOLDER_WITH_ZIPS
"""

import io
import random
import re
import sys
import zipfile
from pathlib import Path

import chess
import chess.pgn

from lab.match import ROOT
from lab.safe import write_text

OUT = ROOT / "lab" / "trap_starts.epd"
WORSE = (-3.0, -1.2)  # pawns, for the side to move
MOVES = (12, 40)
MATCHES = ("Z_long", "Z_final", "N_leela_3.", "N_leela_8.", "B_wide_book")
WANTED = 3_000


def score(node: chess.pgn.ChildNode) -> float | None:
    """What the side that just moved thinks of its own position."""
    found = re.match(r"\s*([+-]?\d+\.\d+)/", " ".join(node.comments))
    return float(found[1]) if found else None


def worse(game: chess.pgn.Game) -> list[str]:
    nodes, out = list(game.mainline()), []
    values = [score(n) for n in nodes]
    b = game.board()
    for i, node in enumerate(nodes):
        if i:
            b.push(nodes[i - 1].move)  # now the side to move makes `node`
        if i < 4 or node.is_end() or not MOVES[0] <= b.fullmove_number <= MOVES[1] or b.is_check():
            continue
        mine, theirs = (values[i], values[i - 2]), (values[i - 1], values[i - 3])
        if None in mine or None in theirs:
            continue
        low, high = WORSE
        if all(low <= v <= high for v in mine) and all(low <= -v <= high for v in theirs):
            out.append(b.epd() + " 0 1")
    return out


def main() -> None:
    chance, found = random.Random(18), {}
    for file in sorted(Path(sys.argv[1]).glob("*.zip")):
        if not file.name.startswith(MATCHES):
            continue
        with zipfile.ZipFile(file) as z:
            for name in z.namelist():
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    if some := worse(game):  # one from each game
                        found[chance.choice(some)] = file.name.split(".")[0]
    rows = sorted(found)
    chance.shuffle(rows)
    write_text(OUT, "\n".join(rows[:WANTED]) + "\n")
    print(len(found), "found,", min(len(rows), WANTED), "written")


if __name__ == "__main__":
    main()
