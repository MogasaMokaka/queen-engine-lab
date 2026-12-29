"""Replays whole games with their real clock times, to see what the engine answers at chosen
moves. On GitHub only (.github/workflows/waiting.yml).

The engine hears just what it heard in the game: the same clocks, it waits on the other's time
for as long as the other really thought, and it decides itself how long to think. After every
answer the move of the game is played, whatever it said.

replay.json: [{"name", "us", "moves": [...], "clocks": [hundredths, one for each half move],
"increment": hundredths, "at": [moves played before a position we want to know], "times": weight}]
"""

import json
import sys
import time
from pathlib import Path

from lab import cloud, stamp
from lab.match import TOOLS, frozen
from lab.ponder_check import Ours, position, read_answer

INPUT = cloud.CLOUD / "input" / "replay.json"
DELAY = 0.45  # of the time a move took on Lichess, this was not thinking


def used(game: dict) -> list[float]:
    """Seconds each half move took by the clock."""
    c, inc = game["clocks"], game["increment"]
    return [0.0, 0.0] + [max(0, c[i - 2] - c[i] + inc) / 100 for i in range(2, len(c))]


def clock_text(game: dict, ply: int) -> str:
    """Both clocks as they stand before this half move."""
    c, inc = game["clocks"], game["increment"] * 10
    white = c[ply - 2 + ply % 2] if ply >= 2 else c[0]
    black = c[ply - 1 - ply % 2] if ply >= 2 else c[0]
    return f"wtime {10 * white} btime {10 * black} winc {inc} binc {inc}"


def replay(ours: Ours, game: dict) -> list[dict]:
    moves, took, out = game["moves"], used(game), []
    first = 0 if game["us"] == "white" else 1
    ours.forget()
    guess, waiting = None, False
    for ply in range(first, max(game["at"]) + 1, 2):
        guessed = waiting and guess == moves[ply - 1]
        begun = time.perf_counter()
        if waiting:
            ours.say("ponderhit" if guessed else "stop")
            lines = ours.until("bestmove")
        if not guessed:
            ours.say(position(moves, ply, None))
            ours.say("go " + clock_text(game, ply))
            lines = ours.until("bestmove")
        spent = time.perf_counter() - begun
        if ply in game["at"]:
            row = read_answer(lines) | {"ply": ply, "guessed": guessed, "spent": round(spent, 2)}
            out.append(row | {"game": moves[ply], "waited": round(took[ply - 1], 2)})
        if ply + 1 >= len(moves):
            break
        words = lines[-1].split()
        same = words[1] == moves[ply]
        guess = words[3] if same and len(words) > 3 else moves[ply + 1]
        if ply + 2 < len(took) and took[ply + 2] <= DELAY + 0.1:
            guess = moves[ply + 1]  # answered at once in the game, so it was guessed there
        waiting = True
        ours.say(position([*moves[: ply + 1], guess], ply + 2, None))
        ours.say("go ponder " + clock_text(game, ply + 1))
        time.sleep(took[ply + 1] + DELAY)
    if waiting:
        ours.say("stop")
        ours.until("bestmove")
    return out


def main() -> None:
    part, minutes, out = int(sys.argv[1]), float(sys.argv[2]), Path(sys.argv[3])
    end = time.time() + 60 * minutes
    games = [g for g in json.loads(INPUT.read_text(encoding="utf-8")) for _ in range(g["times"])]
    options = cloud.live_engine() | {"Threads": 4, "Hash": 128, "QueenStyle": 0, "OwnBook": False}
    ours = Ours(str(frozen(TOOLS / "builds" / "base-5.exe")), options | {"Move Overhead": 435})
    n = part
    with out.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"stamp": stamp.live(options)}) + "\n")
        while time.time() < end:
            game = games[n % len(games)]
            n += 1
            for row in replay(ours, game):
                f.write(json.dumps({"name": game["name"], **row}) + "\n")
                print(game["name"], row, flush=True)
            f.flush()


if __name__ == "__main__":
    main()
