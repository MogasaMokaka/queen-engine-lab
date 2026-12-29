"""Our own opening book against no book: the same engine, everything else equal. On GitHub only.

The rule written down before the first game: exactly GAMES games, and the book is kept only if the
gain is larger than its margin. Changed by the owner while the first games were played, before any
result was known: a clear answer of the usual sequential test (lab/sprt.py) ends it early. The games
begin after one or two moves of each side that our own books know, and both sides play every
beginning with both colours. One minute for the whole game without extra time is 3+0 made three
times shorter, so the share of the clock that the book saves is the same.
"""

import json
import random
import re
from pathlib import Path

import chess

from lab.match import RESULTS, ROOT, points_for
from lab.safe import write_text

NAME, OPTION = "B_own_book", "OwnBook=true"
GAMES, CLOCK = 2_400, "60+0"
GAIN = [0, 12]  # Elo: the two answers the sequential test chooses between, as in every other test
BOOK, STARTS = ROOT / "src" / "own_book.txt", "own_book_starts.epd"
RESULT = RESULTS / "own_book.json"
FIRST = 12  # moves that are compared for the clock
SECONDS = re.compile(r"([\d.]+)s\b")


def ready() -> bool:
    """The first file held four lines, only to try the engine with it."""
    starts = ROOT / "lab" / STARTS
    return starts.exists() and len(BOOK.read_text(encoding="utf-8").splitlines()) > 20


def known(side: str, book: Path | None = None) -> dict[str, set[str]]:
    """Our moves in each position of the book."""
    out: dict[str, set[str]] = {}
    for line in (book or BOOK).read_text(encoding="utf-8").splitlines():
        first, *words = line.split()
        board = chess.Board()
        for word in words if first == side else []:
            move = board.parse_san(word)
            if board.turn == (side == "white"):
                out.setdefault(board.epd(), set()).add(move.uci())
            board.push(move)
    return out


def starts() -> list[str]:
    """Each position after one or two moves of both sides, where both books are still in use."""
    white, black = known("white"), known("black")
    found = {}

    def follow(board: chess.Board) -> None:
        if board.ply() in {2, 4}:
            found[board.epd()] = board.fen()
        if board.ply() < 4:
            for m in sorted((white if board.turn else black).get(board.epd(), ())):
                board.push_uci(m)
                follow(board)
                board.pop()

    follow(chess.Board())
    out = [f for f in found.values() if chess.Board(f).epd() in white]
    random.Random(1).shuffle(out)
    return out


def used(game) -> tuple[float, float] | None:
    """Seconds for the first moves: with the book and without it."""
    spent = {True: [], False: []}
    for node in game.mainline():
        if m := SECONDS.search(" ".join(node.comments)):
            spent[not node.turn()].append(float(m[1]))
    if min(len(x) for x in spent.values()) < FIRST:
        return None
    a = game.headers["White"] == "A"
    return sum(spent[a][:FIRST]), sum(spent[not a][:FIRST])


def judge(row: dict, games: list, answer: str = "") -> dict:
    games = [g for g in games if points_for(g, "A") is not None]
    clocks = [x for g in games if (x := used(g))]
    different = {" ".join(m.uci() for m in g.mainline_moves()) for g in games}
    whole = float(CLOCK.split("+")[0])
    share = [100 * sum(x[i] for x in clocks) / max(1, len(clocks)) / whole for i in (0, 1)]
    return {
        **{k: row[k] for k in ("wins", "draws", "losses", "elo", "margin", "games")},
        "keep": answer == "PASSED" or (not answer and row["games"] >= GAMES and row["elo"] > row["margin"]),
        "ended_early": bool(answer),
        "different_games": len(different),
        "clock_used_with_book": round(share[0], 1),  # per cent after FIRST moves
        "clock_used_without": round(share[1], 1),
        "saved_in_3_0": round(1.8 * (share[1] - share[0]), 1),  # seconds
    }


def finish(row: dict, games: list, answer: str = "") -> dict:
    found = judge(row, games, answer)
    write_text(RESULT, json.dumps(found, indent=1))
    return found


if __name__ == "__main__":
    lines = starts()
    write_text(ROOT / "lab" / STARTS, "\n".join(lines) + "\n")
    print(len(lines), "beginnings")
