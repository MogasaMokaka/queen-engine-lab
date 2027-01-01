"""Loaded by lichess-bot in place of its own empty file, inside each game's process.

Sets the engine options for a game, and measures what every move really costs on the
clock beyond our own thinking. That number becomes the engine's safety margin.
"""

import contextlib
import functools
import json
import logging
import os
import statistics
import sys
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

log = logging.getLogger("queen-timing")
FILE = ROOT / "state" / "delay.json"
SEARCHES = ROOT / "logs" / "searches.jsonl"  # one line for each move we thought about
STREAM_WAIT = (3, 10)  # seconds to connect, and of silence; Lichess sends a sign of life every 7
LONGEST_PAUSE = 2  # seconds before the next try to get back into a game
FIRST_GUESS = 450  # milliseconds, measured in our first game
SLOW_SILENCE_MS = 10_000  # Lichess route goes idle after ~10 s without contact
FAST_GAME_MAX_SEC = 300  # games up to 5 min base use the quick-move delay bucket


def _clamp_overhead(ms: float) -> int:
    return max(100, min(1500, int(1.1 * ms)))


def read_delay(clock_initial: timedelta | None = None) -> int:
    """Milliseconds to allow for each move: a tenth above the usual delay.

    Tracks quick moves (<10 s silence) and slow moves (>=10 s silence) separately so a
    slow rapid/classical game never inflates the safety margin of a following 3+0 game.
    """
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        is_slow = clock_initial is not None and clock_initial.total_seconds() > FAST_GAME_MAX_SEC
        if is_slow and "slow_median" in data:
            return _clamp_overhead(data["slow_median"])
        if not is_slow and "quick_median" in data:
            return _clamp_overhead(data["quick_median"])
        return _clamp_overhead(data["median"])
    except (OSError, ValueError, KeyError, TypeError):
        return FIRST_GUESS


def already_played(error: Exception) -> bool:
    answer = getattr(error, "response", None)
    return answer is not None and answer.status_code == 400 and "not your turn" in answer.text.lower()


class Meter:
    def __init__(self) -> None:
        self.last: tuple[str, int, float, int | None] | None = None  # game, clock, thought ms, silence ms
        self.asked = 0.0
        self.last_sent: float | None = None
        self.costs: list[int] = []
        self.quick_costs: list[int] = []
        self.slow_costs: list[int] = []
        self.sending: list[int] = []

    def clock_seen(self, original, board, game, setup_timer, move_overhead):
        """Called when it is our turn and the clocks are known."""
        now = time.perf_counter()
        ours = game.state["wtime" if board.turn else "btime"]
        ours = int(ours.total_seconds() * 1000) if isinstance(ours, timedelta) else int(ours)
        waited = int(setup_timer.time_since_reset().total_seconds() * 1000)
        if self.last and self.last[0] == game.id:
            _, before, thought, silence = self.last
            increment = int(game.clock_increment.total_seconds() * 1000)
            cost = before + increment - ours - int(thought)
            if -200 < cost < 10_000:
                self.costs.append(cost)
                if silence is not None:
                    if silence >= SLOW_SILENCE_MS:
                        self.slow_costs.append(cost)
                    else:
                        self.quick_costs.append(cost)
        else:
            self.last_sent = None
        self.asked = now - waited / 1000
        self.last = (game.id, ours, 0.0, None)
        return original(board, game, setup_timer, move_overhead)

    def send_move(self, original, li, game_id, move):
        ready = time.perf_counter()
        silence = int((ready - self.last_sent) * 1000) if self.last_sent is not None else None
        if self.last and self.last[0] == game_id:
            self.last = (game_id, self.last[1], (ready - self.asked) * 1000, silence)
        try:
            result = original(li, game_id, move)
        except Exception as e:
            if not already_played(e):
                raise
            # Lichess had the move, only its answer was slow, and the client sent the move again.
            # The open game stream goes on; connecting again would cost many seconds.
            log.warning("The move had arrived already: %s", game_id)
            result = None
        self.last_sent = time.perf_counter()
        self.sending.append(int((self.last_sent - ready) * 1000))
        if len(self.costs) >= 10 and len(self.costs) % 10 == 0:
            self.save()
        return result

    def save(self) -> None:
        recent = sorted(self.costs[-200:])
        existing: dict = {}
        with contextlib.suppress(OSError, ValueError, TypeError):
            existing = json.loads(FILE.read_text(encoding="utf-8"))
        note = {
            "median": int(statistics.median(recent)),
            "p90": recent[int(0.9 * (len(recent) - 1))],
            "largest": recent[-1],
            "sending_median": int(statistics.median(self.sending[-200:])),
            "moves": len(recent),
            "time": time.time(),
        }
        if self.quick_costs:
            q = sorted(self.quick_costs[-200:])
            note["quick_median"] = int(statistics.median(q))
            note["quick_p90"] = q[int(0.9 * (len(q) - 1))]
            note["quick_moves"] = len(q)
        elif "quick_median" in existing:
            for k in ("quick_median", "quick_p90", "quick_moves"):
                if k in existing:
                    note[k] = existing[k]
        if self.slow_costs:
            s = sorted(self.slow_costs[-200:])
            note["slow_median"] = int(statistics.median(s))
            note["slow_p90"] = s[int(0.9 * (len(s) - 1))]
            note["slow_moves"] = len(s)
        elif "slow_median" in existing:
            for k in ("slow_median", "slow_p90", "slow_moves"):
                if k in existing:
                    note[k] = existing[k]
        fresh = FILE.with_suffix(f".{os.getpid()}")
        fresh.write_text(json.dumps(note), encoding="utf-8")
        os.replace(fresh, FILE)


def note_search(original, engine, move, board):
    """How full the hash table was, how deep and how fast: the client shows only a part of it."""
    result = original(engine, move, board)
    try:
        info = move.info or {}
        if "nodes" in info:
            keep = ("depth", "nodes", "nps", "hashfull", "time")
            line = {k: info[k] for k in keep if k in info}
            line |= {"at": round(time.time()), "pid": os.getpid(), "ply": len(board.move_stack)}
            with SEARCHES.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
    except Exception as e:  # a note is never worth a game
        log.warning("The search was not noted: %s", e)
    return result


def install() -> None:
    """Once in each process, when its first game starts. The client imports this file
    while it is still loading itself, so its parts can only be reached later."""
    from lib import engine_wrapper, lichess, lichess_bot

    if hasattr(engine_wrapper, "queen_meter"):
        return
    engine_wrapper.queen_meter = meter = Meter()

    def wrap(owner, name, hook):
        original = getattr(owner, name)

        @functools.wraps(original)
        def replacement(*args, **kw):
            return hook(original, *args, **kw)

        setattr(owner, name, replacement)

    wrap(engine_wrapper, "game_clock_time", meter.clock_seen)
    wrap(lichess.Lichess, "make_move", meter.send_move)
    wrap(lichess.Lichess, "get_game_stream", quick_stream)
    wrap(lichess_bot, "game_stream_reopen_delay", short_pause)
    wrap(engine_wrapper, "first_move_time", first_move)
    wrap(engine_wrapper.EngineWrapper, "add_comment", note_search)


def quick_stream(original, li, game_id):
    """The client waits 15 seconds for a dead connection, and 15 more for each new try. On
    29 December that cost three times 20 to 40 seconds and a game."""
    return li.api_get("stream", game_id, stream=True, timeout=STREAM_WAIT)


def short_pause(original, previous_delay, last_reopen):
    """Up to 30 seconds in the client: too long while our clock runs."""
    return min(original(previous_delay, last_reopen), timedelta(seconds=LONGEST_PAUSE))


def first_move(original, game):
    """In a tournament the first move must come within 16 to 25 seconds. The client thinks
    for 10, which is too close; 3 are enough."""
    from bot import arena
    from bot.store import Store

    limit = original(game)
    store = Store()
    try:
        if arena.quiet(store, time.time() - 60):
            limit.time = min(limit.time or 3, 3)
    finally:
        store.close()
    return limit


def live_engine() -> str:
    from bot.store import Store

    store = Store()
    try:
        return store.get("engine", "queen-engine.exe")
    finally:
        store.close()


def game_specific_options(game) -> dict:
    install()
    options = {"Move Overhead": read_delay(getattr(game, "clock_initial", None))}
    # The first engine version needs a fixed limit; later ones plan the whole game themselves.
    if live_engine() == "queen-engine.exe":
        options["Max Move Time"] = 500 if game.clock_initial <= timedelta(seconds=60) else 1000
    log.info("Engine options for this game: %s", options)
    return options


def is_supported_extra(challenge) -> bool:
    return True
