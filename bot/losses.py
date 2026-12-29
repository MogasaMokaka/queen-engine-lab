"""After every loss: where it went wrong, in three lines on Telegram.

The bot notes its own scores and clocks. The moves go to GitHub, where Stockfish finds the move
that lost the game (lab/loss_check.py). The positions that we judged wrongly are used in the next
network round (lab/hard.py).
"""

import sqlite3
import time
from pathlib import Path

import chess
import chess.pgn

from bot.draws import key, scores
from bot.settings import GAMES, LICHESS
from bot.store import Store

SINCE = 1798518600  # 29 December, 07:30: version 3
MESSAGES_SINCE = 1798530400  # the owner asked for the messages with the loss to Silitho
LATE = 4 * 3600  # GitHub is busy at times, but not that long
OPENING = 10  # our move after which the opening is judged
FINE = -50  # hundredths of a pawn: the opening was no problem


def note(row: sqlite3.Row) -> dict | None:
    file = next(iter(GAMES.glob(f"*{row['id']}.pgn")), None)
    if not file:
        return None
    with file.open(encoding="utf-8", errors="replace") as f:
        game = chess.pgn.read_game(f)
    us, said = row["colour"] == "white", scores(row["id"])
    base, _, extra = game.headers.get("TimeControl", "").partition("+")
    left, took, moves, thought = float(base) if base.isdigit() else 0.0, {}, [], {}
    for node in game.mainline():
        ply, mine = len(moves), node.parent.turn() == us
        moves.append(node.move.uci())
        if not mine:
            continue
        number = ply // 2 + 1
        if (clock := node.clock()) is not None:
            took[number] = round(max(0, left - clock + float(extra or 0)), 1)
            left = clock
        if said.get(number) is not None:
            thought[number] = said[number]
    return {
        "us": row["colour"],
        "moves": " ".join(moves),
        "said": thought,
        "took": took,
        "left": left,
        "ended": row["ended_at"],
        "version": row["version"],
    }


def score(cp: int) -> str:
    return "mate" if abs(cp) >= 2900 else f"{cp / 100:+.1f}"


def message(row: sqlite3.Row, n: dict, seen: dict) -> str:
    """Three lines, no more."""
    left = f"{int(n['left']) // 60}:{int(n['left']) % 60:02}"
    late = "lost on time" if row["lost_on_time"] else f"{left} left"
    rating = f" ({row['opponent_rating']})" if row["opponent_rating"] else ""
    lines = [f"🔎 Loss to {row['opponent']}{rating}, {row['clock']}, {late}: {LICHESS}/{row['id']}"]
    if w := seen["worst"]:
        number = str(w["move"])
        thought = n["said"].get(number)
        ours = f"we thought {thought:+.1f}" if thought is not None else "we answered at once"
        lines.append(
            f"Wrong at move {w['move']}: {w['played']} ({score(w['before'])} → {score(w['after'])}), "
            f"better {w['best_move']}; {ours}, {n['took'].get(number, 0):.0f} s"
        )
    else:
        lines.append("No single mistake: it went down slowly")
    opening = "fine" if seen["opening"] > FINE else "already worse"
    text = f"Opening: {opening} ({score(seen['opening'])} after move {OPENING})"
    if row["queen_move"] and row["queen_move"] <= 6:
        text += f", queen out on move {row['queen_move']}"
    lines.append(f"{text}. {len(seen['wrong'])} wrongly judged positions for the training")
    return "\n".join(lines)


def update(store: Store, verdicts: dict) -> list[dict]:
    """Notes new losses, sends what Stockfish found, and returns what it shall look at."""
    notes = store.get("loss_notes") or {}
    rows = store.counted(SINCE) + store.counted(SINCE, computer=True)
    lost = {r["id"]: r for r in rows if r["result"] == "loss"}
    for game_id, r in lost.items():
        if game_id not in notes and (found := note(r)):
            network = (store.get("engine_options") or {}).get("Network File", "")
            notes[game_id] = found | {"network": Path(network).name}
    store.set("loss_notes", notes)
    notes = store.get("loss_notes") or {}  # as it is read later: every key is text
    for game_id, n in notes.items():
        seen = verdicts.get(key(game_id))
        if not n.get("told") and not seen and time.time() - n["ended"] > LATE:
            store.alert(f"loss-late:{game_id}", f"⚠️ No loss check from GitHub yet for {LICHESS}/{game_id}")
        if n.get("told") or not seen or game_id not in lost:
            continue
        if n["ended"] >= MESSAGES_SINCE:
            store.alert(f"loss:{game_id}", message(lost[game_id], n, seen))
        n["told"] = True
    store.set("loss_notes", notes)
    shared = ("us", "moves", "said", "version", "network")
    return [{"key": key(i), **{k: n[k] for k in shared if k in n}} for i, n in notes.items()]
