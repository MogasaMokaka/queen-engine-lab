"""How often is each early move played? Built from Lichess's free game files (CC0).

python -m lab.opening_db build FILE.pgn.zst     read a downloaded month and save the table
"""

import io
import pickle
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

import chess

from lab.match import TOOLS

TABLE = TOOLS / "opening-db" / "moves.pickle"
PLIES = 8
NOISE = re.compile(r"\{[^}]*\}|\([^)]*\)|\d+\.+|\$\d+|[?!+#]+")


def first_moves(line: str) -> list[str]:
    # The start of the line is enough and saves most of the work.
    words = NOISE.sub(" ", line[:900]).split()[:PLIES]
    return [w for w in words if w not in {"1-0", "0-1", "1/2-1/2", "*"}]


def build(path: Path) -> None:
    import zstandard

    paths: Counter = Counter()
    games = 0
    with path.open("rb") as raw:
        text = io.TextIOWrapper(
            zstandard.ZstdDecompressor().stream_reader(raw), encoding="utf-8", errors="replace"
        )
        for line in text:
            if not line.startswith("1."):
                continue
            games += 1
            key = ""
            for san in first_moves(line):
                key = f"{key} {san}" if key else san
                paths[key] += 1
    print(f"{games} games, {len(paths)} different beginnings", flush=True)

    # Turn move orders into positions, so transpositions are counted together.
    @lru_cache(maxsize=200_000)
    def board_after(key: str) -> chess.Board | None:
        if not key:
            return chess.Board()
        head, _, last = key.rpartition(" ")
        before = board_after(head)
        if before is None:
            return None
        board = before.copy(stack=False)
        try:
            board.push_san(last)
        except ValueError:
            return None
        return board

    table: dict[str, dict[str, int]] = {}
    for key, n in sorted(paths.items()):
        if n < 2 and key.count(" ") > 3:
            continue  # single games deep in the opening only cost memory
        head, _, last = key.rpartition(" ")
        board = board_after(head)
        if board is not None:
            moves = table.setdefault(board.epd(), {})
            moves[last] = moves.get(last, 0) + n
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    with TABLE.open("wb") as f:
        pickle.dump({"games": games, "source": path.name, "moves": table}, f)
    print(f"{len(table)} positions saved")


@lru_cache(maxsize=1)
def load() -> dict:
    """Our own file, written by build() above."""
    with TABLE.open("rb") as f:
        return pickle.load(f)


def played(board: chess.Board) -> dict[str, int]:
    """Moves played from this position and how often, most common first."""
    moves = load()["moves"].get(board.epd(), {})
    return dict(sorted(moves.items(), key=lambda x: -x[1]))


def reached(board: chess.Board) -> int:
    return sum(played(board).values())


if __name__ == "__main__":
    build(Path(sys.argv[2]))
