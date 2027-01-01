"""Draws by repetition and by the 50-move rule: who began it, what we thought, and what Stockfish
says.

After every game the bot notes the first two from its own files. The positions go to GitHub,
where Stockfish looks at them deeply (.github/workflows/draws.yml, lab/draw_check.py). Its answer
comes back with the test results. The 21:00 report adds them up.
"""

import hashlib
import logging
import re
import sqlite3
import time

import chess
import chess.pgn

from bot.settings import GAMES, LOGS
from bot.store import Store, day_bounds, local_day

log = logging.getLogger("draws")
CLEAR = 100  # hundredths of a pawn: a clear advantage
LAST = 10  # of our own last moves
KINDS = {
    "saved": "saved a bad position",
    "equal": "equal",
    "threw": "threw away an advantage",
}


def turns(moves: list[chess.Move], us: bool) -> dict | None:
    """The first round of the final repetition: who drives it, and our turns in and just before it."""
    board, keys, checks = chess.Board(), [], []
    keys.append(board._transposition_key())
    for m in moves:
        board.push(m)
        keys.append(board._transposition_key())
        checks.append(board.is_check())
    seen = [i for i, k in enumerate(keys) if k == keys[-1]]
    if len(seen) < 3:
        return None
    first, second = seen[0], seen[1]
    mover = [i % 2 == 0 for i in range(len(moves))]  # White moves first
    side, perpetual = None, False
    for s in (True, False):  # who gives check on every move of the round drives it
        mine = [checks[i] for i in range(first, second) if mover[i] == s]
        if mine and all(mine):
            side, perpetual = s, True
    if side is None:  # else whoever first moved a piece back to where it came from
        for i in range(first + 2, second):
            if (moves[i].from_square, moves[i].to_square) == (
                moves[i - 2].to_square,
                moves[i - 2].from_square,
            ):
                side = mover[i]
                break
    at = [i for i in range(max(0, first - 2), second) if mover[i] == us]
    return {"begins": first, "ours": None if side is None else side == us, "checks": perpetual, "at": at}


def fifty(moves: list[chess.Move], us: bool) -> dict:
    """The last 50 moves: from the last capture or pawn move on, every turn of ours."""
    board, begins = chess.Board(), 0
    for i, m in enumerate(moves):
        if board.is_zeroing(m):
            begins = i + 1
        board.push(m)
    at = [i for i in range(begins, len(moves)) if (i % 2 == 0) == us]
    return {"why": "fifty", "begins": begins, "ours": None, "checks": False, "at": at}


def scores(game_id: str) -> dict[int, float | None]:
    """Our score for each move number, from the log of the client. None: answered at once."""
    out, inside, number = {}, False, 0
    for name in ("chess-output.log.2", "chess-output.log.1", "chess-output.log"):
        path = LOGS / name
        if not path.exists():
            continue
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if game_id in line and "+++" in line:
                    inside = True
                elif game_id in line and "Game over" in line:
                    inside = False
                elif inside and (found := re.search(r"INFO\s+move: (\d+)", line)):
                    number = int(found[1])
                elif inside and "Source: Engine" in line:
                    out[number] = None
                elif inside and number in out and (found := re.search(r"Evaluation: (-?[\d.]+)", line)):
                    out[number] = float(found[1])
    return out


def note(row: sqlite3.Row) -> dict | None:
    file = next(iter(GAMES.glob(f"*{row['id']}.pgn")), None)
    if not file:
        return None
    with file.open(encoding="utf-8", errors="replace") as f:
        game = chess.pgn.read_game(f)
    moves = list(game.mainline_moves())
    us = row["colour"] == "white"
    if not (found := fifty(moves, us) if reason(row) == "fifty" else turns(moves, us)):
        return None
    said = scores(row["id"])
    begin = found["begins"] // 2 + 1
    later = [said[n] for n in sorted(said) if n >= begin and said[n] is not None]
    earlier = [said[n] for n in sorted(said) if n < begin and said[n] is not None]
    last = [said[n] for n in sorted(said)][-LAST:]
    return {
        **found,
        "us": row["colour"],
        "moves": " ".join(m.uci() for m in moves),
        "said": later[0] if later else earlier[-1] if earlier else None,
        "said_best": max(later, default=None),
        "at_once": last.count(None),
        "of": len(last),
        "ended": row["ended_at"],
    }


def key(game_id: str, why: str | None = None) -> str:
    """A name for GitHub. The 50-move games are judged with the real count since 29 December."""
    return hashlib.sha1(game_id.encode()).hexdigest()[:10] + ("-count" if why == "fifty" else "")


def kind(found: dict, seen: list[dict]) -> str:
    """`best`: our best move by Stockfish. `other`: our best way not to repeat."""
    if max(x["best"] for x in seen) >= CLEAR:
        return "threw"
    if min(x["best"] for x in seen) <= -CLEAR:
        return "saved"
    others = [x["other"] for x in seen if x["other"] is not None]
    if found["ours"] and others and min(others) <= -CLEAR:
        return "saved"
    return "equal"


def reason(row: sqlite3.Row) -> str:
    text = (row["ending"] or "").lower()
    return "repetition" if "repetition" in text else "fifty" if "50-move" in text else ""


def rows_of(store: Store, start: float, end: float) -> list[sqlite3.Row]:
    rows = store.counted(start, end) + store.counted(start, end, computer=True)
    return [r for r in rows if reason(r)]


def update(store: Store, verdicts: dict) -> list[dict]:
    """Notes today's new draws, takes over Stockfish's verdicts and returns what it shall look at."""
    notes = store.get("draw_notes") or {}
    for r in rows_of(store, *day_bounds(local_day(time.time()))):
        if r["id"] not in notes and (found := note(r)):
            notes[r["id"]] = found
    for game_id, n in notes.items():
        if "kind" in n or not (seen := verdicts.get(key(game_id, n.get("why")))):
            continue
        n["seen"], n["kind"] = seen, kind(n, seen)
        if n["kind"] == "threw":
            best = max(x["best"] for x in seen) / 100
            what = "We made no progress" if n.get("why") else "We repeated moves"
            store.alert(
                f"draw:{game_id}",
                f"⚠️ {what} although we were better\n"
                f"https://lichess.org/{game_id}\n"
                f"Stockfish says {best:+.1f} for us, we thought {said(n)}. "
                "This goes on the list for the next version.",
            )
    store.set("draw_notes", notes)
    return [
        {"key": key(i, n.get("why")), **{k: n.get(k) for k in ("us", "moves", "at", "checks", "why")}}
        for i, n in notes.items()
    ]


def said(n: dict) -> str:
    return "nothing, it answered at once" if n["said"] is None else f"{n['said']:+.1f}"


def summary(store: Store, start: float, end: float) -> list[str]:
    out, notes = [], store.get("draw_notes") or {}
    rows = rows_of(store, start, end)
    for why, name in (("repetition", "🔁 Draws by repetition"), ("fifty", "5️⃣0️⃣ Draws by the 50-move rule")):
        mine = [notes.get(r["id"], {}) for r in rows if reason(r) == why]
        if not mine:
            continue
        parts = [f"{sum(n.get('kind') == k for n in mine)} {text}" for k, text in KINDS.items()]
        if missing := sum("kind" not in n for n in mine):
            parts.append(f"{missing} not judged by Stockfish yet")
        out.append(f"{name}: {len(mine)}. {', '.join(parts)}")
        if why == "repetition":
            began = sum(bool(n.get("ours")) for n in mine)
            quick, of = sum(n.get("at_once", 0) for n in mine), sum(n.get("of", 0) for n in mine)
            out.append(
                f"We began it in {began}. Of our last {LAST} moves in each, "
                f"{quick} of {of} were answered at once"
            )
    return out
