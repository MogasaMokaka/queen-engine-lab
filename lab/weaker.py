"""Drawn endgames against a weaker opponent: do we win more of them with a new switch?

Against ourselves a drawn endgame stays drawn, whatever we play (the planner, 30 December). So the
opponent is our engine with a fifth of the time. The same positions and the same opponent twice:
once with the switch, once without. The difference between both results is the answer. A fixed
number of games, and nothing here goes live by itself.

python -m lab.weaker starts FOLDER_WITH_ZIPS   writes lab/drawn_starts.epd, no engine needed
"""

import io
import random
import sys
import zipfile
from pathlib import Path

import chess.pgn

from lab import sprt
from lab.match import ROOT
from lab.promote import options_for_tests
from lab.safe import write_text
from lab.trap_starts import MATCHES, score

STARTS = "drawn_starts.epd"
GAMES, CLOCK, LESS, WANTED = 2_000, "2+0.02", 0.2, 3_000
LEVEL, PIECES, LEFT = 0.10, (6, 14), 20  # pawns; all men on the board; half-moves still played
TESTS = {
    "D_weaker_plain": ("Drawn endgames against a weaker opponent: as now", []),
    "D_weaker_keep": ("Drawn endgames against a weaker opponent: keeping the material", ["P DRAW_KEEP=20"]),
}


def setup(name: str) -> dict:
    title, new = TESTS[name]
    same = [*sprt.PLAIN, *options_for_tests()]
    plan = {"title": title, "a": [*same, *new], "b": same, "max": GAMES, "tc": CLOCK, "b_time": LESS}
    return plan | {"openings": STARTS, "seed": 1, "part": "drawn endgames, weaker opponent"}


def drawn(game: chess.pgn.Game) -> list[str]:
    """Both engines have said "level" four times, and pawns are left to play with."""
    if game.headers["Result"] != "1/2-1/2":
        return []
    nodes, out = list(game.mainline()), []
    values = [score(n) for n in nodes]
    b = game.board()
    for i, node in enumerate(nodes[: max(0, len(nodes) - LEFT)]):
        some = values[max(0, i - 4) : i]
        level = len(some) == 4 and all(v is not None and abs(v) <= LEVEL for v in some)
        men = len(b.piece_map())
        if level and PIECES[0] <= men <= PIECES[1] and b.pawns and not b.is_check():
            out.append(b.epd() + " 0 1")
        b.push(node.move)
    return out


def starts(folder: Path) -> None:
    chance, found = random.Random(74), set()
    for file in sorted(folder.glob("*.zip")):
        if not file.name.startswith(MATCHES):
            continue
        with zipfile.ZipFile(file) as z:
            for name in z.namelist():
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    if some := drawn(game):  # one from each game
                        found.add(chance.choice(some))
    rows = sorted(found)
    chance.shuffle(rows)
    write_text(ROOT / "lab" / STARTS, "\n".join(rows[:WANTED]) + "\n")
    print(len(found), "found,", min(len(rows), WANTED), "written")


if __name__ == "__main__":
    starts(Path(sys.argv[2]))
