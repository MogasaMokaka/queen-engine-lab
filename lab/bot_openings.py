"""What strong bots really play in the opening, from their public rated games on Lichess.

python -m lab.bot_openings [GAMES_EACH]     on the laptop; writes cloud/input/bots.json

One request at a time and with a pause, as Lichess asks. Only counts of moves are kept: no names,
no games. A move counts when the bot that played it was rated STRONG or higher.
"""

import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import chess
import requests

from lab.safe import write_text

STRONG, HIGHEST = 2300, 3100  # blitz rating of the bots we may meet
BOTS, EACH = 70, 200
PLIES = 26
LEAST = 2  # a move seen once in one position says little


def choose(bots: list[dict], met: set[str]) -> list[str]:
    """First the bots we have met, then others from the same range with many games."""

    def rating(b: dict) -> int:
        return b.get("perfs", {}).get("blitz", {}).get("rating", 0)

    fitting = [b for b in bots if STRONG <= rating(b) <= HIGHEST and b["perfs"]["blitz"]["games"] >= 100]
    fitting.sort(key=lambda b: (b["username"].lower() not in met, -b["perfs"]["blitz"]["games"]))
    return [b["username"] for b in fitting[:BOTS]]


def add(counts: dict[str, Counter], game: dict, seen: set[str]) -> bool:
    """Counts the moves of the strong sides of one game, each game once."""
    if game["id"] in seen or game.get("variant") != "standard" or game.get("initialFen"):
        return False
    seen.add(game["id"])
    strong = [game["players"][c].get("rating", 0) >= STRONG for c in ("black", "white")]
    board = chess.Board()
    for san in game.get("moves", "").split()[:PLIES]:
        move = board.parse_san(san)
        if strong[board.turn]:
            counts[board.epd()][move.uci()] += 1
        board.push(move)
    return True


def kept(counts: dict[str, Counter]) -> dict[str, dict[str, int]]:
    some = {p: {m: n for m, n in c.most_common() if n >= LEAST} for p, c in counts.items()}
    return {p: c for p, c in some.items() if c}


def main() -> None:
    from bot.lichess import Lichess
    from bot.settings import ROOT, read_env
    from bot.store import Store

    li = Lichess(read_env()["LICHESS_TOKEN"])
    each = int(sys.argv[1]) if len(sys.argv) > 1 else EACH
    store = Store()
    met = {r["opponent"].lower() for r in store.where("computer = 0 AND opponent_is_bot = 1")}
    names = choose(li.bots(), met | {r["bot"].lower() for r in store.answers()})
    counts: dict[str, Counter] = defaultdict(Counter)
    seen: set[str] = set()
    began = time.time()
    for i, name in enumerate(names):
        params = {"max": each, "rated": "true", "perfType": "blitz,rapid", "ongoing": "false"}
        for wait in (60, 120, 0):
            try:
                headers = {"Accept": "application/x-ndjson"}
                r = li.request("GET", f"/api/games/user/{name}", params=params, headers=headers)
                for line in r.text.splitlines():
                    add(counts, json.loads(line), seen)
                break
            except (requests.RequestException, ValueError, KeyError) as e:
                print(f"bot {i}: {type(e).__name__}", flush=True)
                time.sleep(wait)
        if i % 10 == 9:
            print(f"{i + 1} of {len(names)} bots, {len(seen)} games, {time.time() - began:.0f} s", flush=True)
        time.sleep(1)
    out = kept(counts)
    path = Path(ROOT).parent / "queen-engine-lab" / "cloud" / "input" / "bots.json"
    write_text(path, json.dumps(out, separators=(",", ":")))
    print(len(seen), "games,", len(out), "positions,", path.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
