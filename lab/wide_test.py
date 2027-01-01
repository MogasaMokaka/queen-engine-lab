"""The wider opening book against the current one: the same engine, everything else equal. On GitHub.

The rule, written down on 29 December before the wider book was finished and before any game:
- the usual sequential test (0 against 12 Elo). When it passes, the wider book is better and stays;
- it ends early the other way only when the wider book is clearly worse, by more than its margin;
- otherwise GAMES games are played. Then "equal, and saves clock time" means: not behind (0 Elo or
  more) and at least SAVED seconds saved in a game of 3+0. Everything else keeps the current book.
Each beginning is a position after one or two moves of both sides where one of us is in the wider book
and the other side has played what strong bots play, as often as they play it. Both sides play every
beginning with both colours, one minute for the whole game, as in lab/book_test.py.

30 December: the same rule for the next, larger book against the wider one (`python -m lab.wide_test
big` writes its beginnings).
"""

import json
import random
import sys
from dataclasses import dataclass
from pathlib import Path

import chess

from lab import book_test
from lab.match import RESULTS, ROOT
from lab.safe import write_text

NAME, TITLE = "B_wide_book", "Wider opening book against the current one"
BOOK, STARTS = ROOT / "lab" / "wide_book.txt", "wide_book_starts.epd"
OPTION = f"Own Book File={BOOK.as_posix()}"
RESULT = RESULTS / "wide_book.json"
GAMES, CLOCK, SAVED = book_test.GAMES, book_test.CLOCK, 2.0


@dataclass(frozen=True)
class Test:
    """One book against the one before it."""

    name: str
    title: str
    book: Path
    starts: str
    result: Path
    before: tuple[str, ...] = ()  # more options of the other side: its book

    @property
    def option(self) -> str:
        return f"Own Book File={self.book.as_posix()}"

    def ready(self) -> bool:
        """The engine must know the option too: without it both sides would play the same book."""
        engine = (ROOT / "src" / "uci.rs").read_text(encoding="utf-8")
        return self.book.exists() and (ROOT / "lab" / self.starts).exists() and "own book file" in engine


WIDE = Test(NAME, TITLE, BOOK, STARTS, RESULT)
BIG = Test(
    "B_big_book",
    "Larger opening book against the current one",
    ROOT / "lab" / "big_book.txt",
    "big_book_starts.epd",
    RESULTS / "big_book.json",
    (OPTION,),
)
TESTS = {t.name: t for t in (WIDE, BIG)}


def ready() -> bool:
    return WIDE.ready()


def starts(bots: dict[str, dict[str, int]], book: dict[str, dict[str, set[str]]], many: int) -> list[str]:
    """Half of them with White in the wider book, half with Black."""
    dice, out = random.Random(29), []
    for i in range(20 * many):
        side = "white" if i % 2 else "black"
        board, plies = chess.Board(), dice.choice((2, 4))
        while board.ply() < plies:
            if (board.turn == chess.WHITE) == (side == "white"):
                moves = {m: 1 for m in sorted(book[side].get(board.epd(), ()))}
            else:
                moves = bots.get(board.epd(), {})
            if not moves:
                break
            board.push_uci(dice.choices(list(moves), list(moves.values()))[0])
        else:
            out.append(board.fen())
        if len(out) == many:
            break
    return out


def over(row: dict, answer: str) -> bool:
    return answer == "PASSED" or row["elo"] < -row["margin"] or row["games"] >= GAMES


def judge(row: dict, games: list, answer: str = "") -> dict:
    found = book_test.judge(row, games, answer)
    equal = row["games"] >= GAMES and row["elo"] >= 0 and found["saved_in_3_0"] >= SAVED
    found["better"] = answer == "PASSED"
    found["keep"] = found["better"] or equal
    found["ended_early"] = row["games"] < GAMES
    return found


def finish(row: dict, games: list, answer: str = "", test: Test = WIDE) -> dict:
    found = judge(row, games, answer)
    write_text(test.result, json.dumps(found, indent=1))
    return found


def main() -> None:
    from lab.wide_book import BOTS

    bots = json.loads(BOTS.read_text(encoding="utf-8"))
    test = BIG if sys.argv[1:] == ["big"] else WIDE
    lines = starts(bots, {s: book_test.known(s, test.book) for s in ("white", "black")}, GAMES // 2)
    write_text(ROOT / "lab" / test.starts, "\n".join(lines) + "\n")
    print(len(lines), "beginnings,", len(set(lines)), "different")


if __name__ == "__main__":
    main()
