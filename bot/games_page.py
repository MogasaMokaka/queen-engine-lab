"""The live version's Lichess games in the planner's folder: LICHESS_GAMES.md, newest first.

python -m bot.games_page          writes it once
python -m bot.games_page watch    every minute

Only reads the store and the games the Lichess client has saved, and sends nothing. The planner
asked for it on 30 December: opponent, clock, result, link, our rating before and after, and
whether book, clock and connection are fine.
"""

import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import chess.pgn

from bot import planner
from bot.settings import GAMES, LICHESS, TZ
from bot.store import Store

EVERY = 60
NAME = "LICHESS_GAMES.md"
BOOK = re.compile(r"\[%eval [^\],]+,1\]")  # our book answers at once, with depth 1
WORDS = {"win": "won", "draw": "draw", "loss": "LOST"}


def from_file(game_id: str, white: bool, folder: Path = GAMES) -> dict:
    """Our moves from the book at the start, and what our clock showed after our last move."""
    file = next(iter(folder.glob(f"*{game_id}.pgn")), None)
    if not file:
        return {}
    with file.open(encoding="utf-8", errors="replace") as f:
        game = chess.pgn.read_game(f)
    book, still, left, node = 0, True, None, game
    while node and node.variations:
        before, node = node, node.variations[0]
        if (before.turn() == chess.WHITE) != white:
            continue
        said = [x for v in (node, *before.variations[1:]) for x in v.comments]
        still = still and any(BOOK.search(x) for x in said)
        book += still
        left = node.clock() if node.clock() is not None else left
    return {"book": book, "left": left}


def clock(seconds: float | None) -> str:
    return "?" if seconds is None else f"{int(seconds) // 60}:{int(seconds) % 60:02}"


def page(store: Store, now: float, folder: Path = GAMES) -> str:
    rows = [r for r in store.where("version IS NOT NULL ORDER BY started_at DESC LIMIT 300")]
    live = rows[0]["version"] if rows else "?"
    rows = [r for r in rows if r["version"] == live]
    out, books, lefts = [], [], []
    for r in rows:
        found = from_file(r["id"], r["colour"] == "white", folder) if r["result"] else {}
        if found:
            books.append(found["book"])
            lefts += [found["left"]] if found["left"] is not None else []
        after, diff = r["rating"], r["rating_diff"]
        ours = "not rated" if diff is None else f"{after - diff} -> {after} ({diff:+})"
        if not r["result"]:
            result, ours = "playing", ""
        else:
            result = WORDS.get(r["result"], r["result"]) + (" ON TIME" if r["lost_on_time"] else "")
        start = f"{datetime.fromtimestamp(r['started_at'], TZ):%d %b %H:%M}"
        who = f"{r['opponent']} ({r['opponent_rating'] or '?'})" + (" tournament" if r["arena"] else "")
        cells = [start, who, r["clock"], r["colour"], result, ours, str(found.get("book", ""))]
        cells += [clock(found.get("left")) if found else "", f"{LICHESS}/{r['id']}"]
        # A game that has just begun is there before its clock and colour are known.
        out.append("| " + " | ".join("?" if c is None else c for c in cells) + " |")
    done = [r["result"] for r in rows]
    won, drawn, lost = (done.count(x) for x in ("win", "draw", "loss"))
    lines = [
        f"# Version {live}: its games on Lichess",
        f"Written {datetime.fromtimestamp(now, TZ):%Y-%m-%d %H:%M}, Dar es Salaam time. Newest first.",
        f"{won} won, {drawn} drawn, {lost} lost, {sum(r['lost_on_time'] or 0 for r in rows)} on time.",
    ]
    if books:
        least = f", least {clock(min(lefts))}" if lefts else ""
        middle = f"Clock left at the end: average {clock(sum(lefts) / len(lefts))}{least}." if lefts else ""
        lines.append(f"Our moves from the book: average {sum(books) / len(books):.1f}. {middle}")
    head = "| Start | Opponent | Clock | We are | Result | Our rating | Book moves | Clock left | Link |"
    lines.append("\n".join([head, "|---" * 9 + "|", *out]))
    return planner.clean("\n\n".join(lines)) + "\n"


def write(store: Store, now: float | None = None) -> bool:
    if not planner.FOLDER.is_dir():
        return False
    draft = planner.FOLDER / f"{NAME}.{os.getpid()}.tmp"
    try:
        draft.write_text(page(store, now or time.time()), encoding="utf-8", newline="\n")
        os.replace(draft, planner.FOLDER / NAME)
    except OSError:  # the other side has it open; the next minute tries again
        draft.unlink(missing_ok=True)
        return False
    return True


def main() -> None:
    store = Store()
    print("written:", write(store))
    while sys.argv[1:] == ["watch"]:
        time.sleep(EVERY)
        write(store)


if __name__ == "__main__":
    main()
