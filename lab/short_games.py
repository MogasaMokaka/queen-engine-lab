"""Are we worse in short games, and where does the time go? Only reads our saved games and the
client's log; plays and searches nothing.

python -m lab.short_games [OUT.json]

Against the ratings: for each game the score the two ratings predict (ours before the game). What
is left over is given in Elo with its margin. Lost time: what our clock paid for a move beyond the
time between "Searching" and "Source" in the log, so internet, Lichess and the client together.
"""

import json
import math
import re
import statistics as st
import sys

import chess
import chess.pgn

from bot.games_page import from_file
from bot.settings import GAMES, LOGS
from bot.store import Store
from lab.quick_moves import said

SCORE = {"win": 1.0, "draw": 0.5, "loss": 0.0}
CLOCKS = ("3+0", "3+2", "5+0", "5+3")


def expected(us: float, them: float) -> float:
    return 1 / (1 + 10 ** ((them - us) / 400))


def over(games: list[dict]) -> tuple[float, float]:
    """Elo above or below what the ratings predict, and twice its standard error."""
    diff = sum(g["score"] - g["expected"] for g in games)
    per_elo = sum(g["expected"] * (1 - g["expected"]) for g in games) * math.log(10) / 400
    spread = math.sqrt(sum((g["score"] - g["expected"]) ** 2 for g in games))
    return diff / per_elo, 2 * spread / per_elo


def log_lines() -> list[str]:
    out = []
    for name in [*(f"chess-output.log.{n}" for n in (5, 4, 3, 2, 1)), "chess-output.log"]:
        if (LOGS / name).exists():
            out += (LOGS / name).read_text(encoding="utf-8", errors="replace").splitlines()
    return out


def moves_of(game_id: str) -> list[str]:
    file = next(iter(GAMES.glob(f"*{game_id}.pgn")), None)
    if not file:
        return []
    with file.open(encoding="utf-8", errors="replace") as f:
        game, out = chess.pgn.read_game(f), []
    board = game.board()
    for m in game.mainline_moves():
        out.append(board.san(m))
        board.push(m)
    return out


def timing(searches: list[tuple[int, int, dict]], white: bool, extra: float, played: list[str]) -> dict:
    """Of one game: what each move cost beyond the thinking, and how the time was used."""
    lost, spent, depth, hits, asked, theirs, quick = [], [], [], 0, 0, [], 0
    for (w, b, x), nxt in zip(searches, [*searches[1:], None], strict=False):
        if "spent" not in x:
            continue
        spent.append(x["spent"])
        quick += x["spent"] < 0.1
        if x.get("depth", "").isdigit() and int(x["depth"]) > 1:
            depth.append(int(x["depth"]))
        if not nxt or "begun" not in nxt[2]:
            continue
        cost = ((w - nxt[0]) if white else (b - nxt[1])) / 1000 + extra - x["spent"]
        if -0.5 < cost < 10:
            lost.append(cost)
        away = nxt[2]["begun"] - x["begun"] - x["spent"]
        want = re.sub(r"^\d+\.+\s*", "", x.get("pv", "")).split()
        want = [m for m in want if not re.fullmatch(r"\d+\.+", m)]
        number = x.get("number")
        if len(want) > 1 and number and number < len(played):
            asked += 1
            if played[number] == want[1]:
                hits += 1
                theirs.append(away)
    return {
        "lost": lost,
        "spent": spent,
        "depth": depth,
        "hits": hits,
        "asked": asked,
        "theirs": theirs,
        "quick": quick,
    }


def collect() -> list[dict]:
    by_game: dict[str, list] = {}
    for (game, w, b), x in said(log_lines()).items():
        by_game.setdefault(game, []).append((w, b, x))
    ours, out = None, []
    for r in Store().where("result IS NOT NULL ORDER BY started_at"):
        before = r["rating"] - (r["rating_diff"] or 0) if r["rating"] else ours
        ours = r["rating"] or ours
        if r["result"] not in SCORE or not r["opponent_is_bot"] or r["clock"] not in CLOCKS:
            continue
        if not before or not r["opponent_rating"] or r["computer"]:
            continue
        white = r["colour"] == "white"
        game = {
            k: r[k]
            for k in ("id", "version", "clock", "result", "opponent", "opponent_rating", "lost_on_time")
        }
        game |= {
            "score": SCORE[r["result"]],
            "expected": expected(before, r["opponent_rating"]),
            "ours": before,
        }
        game |= from_file(r["id"], white)
        played = moves_of(r["id"])
        searches = by_game.get(r["id"], [])
        for i, (_, _, x) in enumerate(searches):
            first = re.match(r"(\d+)(\.\.\.|\.)", x.get("pv", ""))
            if first:
                x["number"] = 2 * int(first[1]) - (1 if white else 0)
            elif i and "number" in searches[i - 1][2]:
                x["number"] = searches[i - 1][2]["number"] + 2
        game["moves"] = (len(played) + (1 if white else 0)) // 2
        extra = float(r["clock"].split("+")[1])
        game |= timing(searches, white, extra, played)
        out.append(game)
    return out


def average(xs: list) -> str:
    return f"{st.mean(xs):.2f}" if xs else "-"


def table(games: list[dict], key) -> None:
    head = ("group", "games", "W/D/L", "opp", "against ratings", "lost s: middle, 90 %", "book", "left s")
    sizes = (12, 5, 9, 5, 15, 20, 5, 6, 6, 8, 8)
    lines = [(*head, "depth", "guessed", "s a move")]
    for name in sorted({key(g) for g in games}):
        some = [g for g in games if key(g) == name]
        elo, margin = over(some)
        lost = sorted(x for g in some for x in g["lost"])
        middle = f"{st.median(lost):.2f} {lost[int(len(lost) * 0.9)]:.2f} n={len(lost)}" if lost else "-"
        asked, hits = (sum(g[k] for g in some) for k in ("asked", "hits"))
        lines.append(
            (
                name,
                str(len(some)),
                "/".join(str(sum(g["result"] == r for g in some)) for r in SCORE),
                f"{st.mean(g['opponent_rating'] for g in some):.0f}",
                f"{elo:+.0f} +- {margin:.0f}",
                middle,
                average([g["book"] for g in some if "book" in g]),
                average([g["left"] for g in some if g.get("left") is not None]),
                average([d for g in some for d in g["depth"]]),
                f"{100 * hits / asked:.0f} %" if asked else "-",
                average([s for g in some for s in g["spent"] if s > 0.1]),
            )
        )
    for line in lines:
        print("  ".join(x.rjust(n) for x, n in zip(line, sizes, strict=True)))


def main() -> None:
    games = collect()
    print(len(games), "games against bots")
    table(games, lambda g: f"v{g['version']} {g['clock']}")
    print()
    table([g for g in games if g["version"] in ("3", "4", "5", "6")], lambda g: f"v3-6 {g['clock']}")
    print()
    table(games, lambda g: f"all {g['clock']}")
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as f:
            json.dump(games, f)


if __name__ == "__main__":
    main()
