"""How hot does the live bot get with 4 search threads? If it stays too hot: 3, then 2.

python -m lab.live_heat

Plays practice games like the ones on Lichess, 20 minutes for each number of threads: we
think, and we go on thinking while the opponent does. The opponent itself costs no
processor time, as on Lichess. The next version never uses more threads than this allows.
Sends nothing to Lichess.
"""

import json
import random
import threading
import time

import chess
import chess.engine

from bot.power import normal_priority, use_cores
from bot.settings import LIVE, LIVE_CORES
from bot.store import Store
from lab import promote
from lab.heat import RESTED, STOP, TOO_WARM, Thermometer
from lab.match import PRACTICE, RESULTS
from lab.safe import write_text

MINUTES = 20
STAYS = 60  # seconds above 85 in a row
NOTE = RESULTS / "live_heat.json"


def judge(readings: list[tuple[float, float]]) -> str:
    """Why this is too hot, or an empty string. Readings: (second, degrees)."""
    since = None
    for when, t in readings:
        if t >= STOP:
            return f"reached {t:.0f} °C"
        since = (when if since is None else since) if t > TOO_WARM else None
        if since is not None and when - since >= STAYS:
            return f"stayed above {TOO_WARM} °C"
    return ""


def play(engine: chess.engine.SimpleEngine, over: threading.Event, dice: random.Random) -> None:
    while not over.is_set():
        board, left, us, guess = chess.Board(), 180.0, dice.random() < 0.5, None
        while not board.is_game_over(claim_draw=True) and not over.is_set():
            if board.turn != us:
                over.wait(dice.uniform(0.5, 5))  # the opponent thinks, and so do we
                board.push(guess if guess in board.legal_moves else dice.choice(list(board.legal_moves)))
                continue
            limit = chess.engine.Limit(white_clock=left, black_clock=left, white_inc=2, black_inc=2)
            begun = time.monotonic()
            reply = engine.play(board, limit, ponder=True)
            left = max(5.0, left - (time.monotonic() - begun) + 1.5)
            guess = reply.ponder
            board.push(reply.move)
        over.wait(5)  # until the next opponent


def measure(threads: int, minutes: float, thermometer: Thermometer) -> tuple[str, list[float]]:
    """Why it is too hot, or an empty string, and the readings."""
    use_cores(LIVE_CORES[0], min(7, max(LIVE_CORES[1], threads)))  # as bot/launch.py does
    state = promote.read()
    store = Store()
    program = state.get("program") or str(LIVE / store.get("engine"))
    store.close()
    options = {"Hash": 128, "QueenStyle": 0, "OwnBook": False, **state["live_options"], "Threads": threads}
    over, readings, begun = threading.Event(), [], time.monotonic()
    with chess.engine.SimpleEngine.popen_uci(program, timeout=60) as engine:
        engine.configure(options)
        player = threading.Thread(target=play, args=(engine, over, random.Random(threads)))
        player.start()
        why = ""
        while not why and player.is_alive() and time.monotonic() - begun < 60 * minutes:
            time.sleep(2)
            t = thermometer.read()
            if t is not None:
                readings.append((time.monotonic() - begun, t))
                if len(readings) % 15 == 0:
                    print(f"{threads} threads, {readings[-1][0]:.0f} s: {t:.0f} °C", flush=True)
            why = judge(readings)
        broken = not player.is_alive()
        over.set()
        player.join(60)
    if broken or not readings:
        raise SystemExit("the practice games stopped, or the temperature cannot be read")
    return why, [t for _, t in readings]


def main() -> None:
    normal_priority()  # as the live engine
    store, thermometer = Store(), Thermometer()
    note = json.loads(NOTE.read_text(encoding="utf-8")) if NOTE.exists() else {"results": {}}
    for threads in (4, 3, 2):
        if str(threads) in note["results"]:
            continue
        # The worker stops everything at 90 degrees, this practice too.
        if note.get("trying") == threads and store.get("too_hot", 0) > note["since"]:
            why, seen = f"reached {store.get('too_hot_degrees'):.0f} °C", []
        else:
            while (thermometer.read() or 0) > RESTED:
                time.sleep(5)
            note |= {"trying": threads, "since": time.time()}
            write_text(NOTE, json.dumps(note, indent=1))
            why, seen = measure(threads, 0.1 if PRACTICE else MINUTES, thermometer)
        late = sorted(seen[len(seen) // 4 :])
        note["results"][str(threads)] = {
            "too_hot": why,
            "middle": round(late[len(late) // 2]) if late else None,
            "highest": round(max(seen)) if seen else None,
        }
        note.pop("trying", None)
        write_text(NOTE, json.dumps(note, indent=1))
        print(threads, note["results"][str(threads)], flush=True)
        if not why:
            break
    results = note["results"]
    best = max((int(n) for n, r in results.items() if not r["too_hot"]), default=1)
    if PRACTICE:
        return
    store.set("cool_threads", best)
    lines = [
        f"• {n} threads: {r['too_hot'] or 'fine'}" + (f", mostly {r['middle']} °C" if r["middle"] else "")
        for n, r in results.items()
    ]
    text = "\n".join(["🌡 Practice run of the live bot", *lines, f"It will use at most {best}."])
    store.alert("live-heat", text)
    print(text)


if __name__ == "__main__":
    main()
