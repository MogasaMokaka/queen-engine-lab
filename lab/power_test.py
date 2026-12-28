"""Which processor speed and how many threads are best for the live bot on this laptop?

python -m lab.power_test measure     every setting with 1 to 4 threads, ten minutes each
python -m lab.power_test match       the best one against today's live setup

Measures positions a second and the temperature. Whatever passes 90 degrees is stopped, and
what would be hotter still is not tried. The fastest one that stays at 82 on average then
plays today's setup: one thread with boost on. Both sides of a game always run at the same
processor speed, so today's setup gets more time instead: as much as boost makes it faster. Boost is
never on in the match: its advantage is simulated, and every result says so.
"""

import argparse
import json
import os
import subprocess
import threading
import time
from datetime import datetime

import chess
import chess.engine

from bot.power import normal_priority, use_cores
from bot.settings import LIVE_CORES, PLAY_FROM, TZ
from bot.store import Store
from lab import power, sprt
from lab.heat import STOP, Thermometer
from lab.jobs import BASE, MATCH, MATCH_GAMES
from lab.match import PRACTICE, RESULTS, openings, save, summarise
from lab.safe import write_text

NOTE = RESULTS / "power.json"
SECONDS = 20 if PRACTICE else 600
WARM_UP = SECONDS // 10  # not counted in the average temperature
AVERAGE = 82
START = 60  # degrees before each measurement, so that all begin alike
MATCH_CLOCK = "10+0.1"
LAST_MINUTE = 4 * 60 + 30  # the owner: the morning must not wait for this match
SIMULATED = "speed difference simulated"
ORDER = ("mild boost", "2400 MHz", "2800 MHz", "3200 MHz", "3600 MHz")  # limits: cooler ones first


def plan() -> list[tuple[str, int]]:
    today = [(power.ON, 1)]  # what the live bot has used so far, for comparison
    return today + [(s, n) for s in ORDER for n in (1, 2, 3, 4)]


def hotter(results: dict, setting: str, threads: int) -> str:
    """The measurement that already passed 90 degrees and must be cooler than this one."""
    fixed = [s for s in ORDER if s != "mild boost"]
    for key, r in results.items():
        s, n = key.rsplit(" / ", 1)
        if not r.get("too_hot") or r.get("blocked") or r.get("skipped"):  # not measured itself
            continue
        slower = s == setting or (s in fixed and setting in fixed and fixed.index(s) <= fixed.index(setting))
        if slower and int(n) <= threads:
            return key
    return ""


def measure(threads: int, thermometer: Thermometer) -> dict:
    """Thinks without a break, on many different positions."""
    use_cores(LIVE_CORES[0], min(7, max(LIVE_CORES[1], threads)))  # as bot/launch.py does
    fens, readings, nodes, spent = openings(200, 5, "varied.epd"), [], 0, 0.0
    begun = time.monotonic()
    with chess.engine.SimpleEngine.popen_uci(BASE, timeout=60) as engine:
        engine.configure({"Threads": threads, "Hash": 128, "QueenStyle": 0, "OwnBook": False})
        for i in range(10**6):
            info = engine.analyse(chess.Board(fens[i % 200]), chess.engine.Limit(time=2), game=object())
            nodes, spent = nodes + info["nodes"], spent + info["time"]
            t, now = thermometer.read(), time.monotonic() - begun
            if t is None:
                raise SystemExit("the temperature cannot be read")
            readings.append((now, t))
            if t >= STOP or now >= SECONDS:
                break
    late = [t for when, t in readings if when >= WARM_UP] or [readings[-1][1]]
    return {
        "speed": round(nodes / spent),
        "average": round(sum(late) / len(late), 1),
        "highest": round(max(t for _, t in readings)),
        "too_hot": readings[-1][1] >= STOP,
        "seconds": round(readings[-1][0]),
    }


def best(results: dict) -> str | None:
    good = {
        k: r["speed"]
        for k, r in results.items()
        if not k.startswith(power.ON)
        and not r.get("blocked")
        and not r["too_hot"]
        and r["average"] <= AVERAGE
    }
    return max(good, key=good.get) if good else None


def table(results: dict) -> str:
    lines = ["Setting, threads: million positions/s, average / highest °C"]
    for key, r in results.items():
        setting, n = key.rsplit(" / ", 1)
        if r.get("blocked"):
            continue
        if r.get("skipped"):
            lines.append(f"{setting}, {n}: not tried, {r['skipped']} was already too hot")
        elif r["too_hot"]:
            lines.append(f"{setting}, {n}: stopped, {r['highest']} °C after {r['seconds']} s")
        else:
            lines.append(f"{setting}, {n}: {r['speed'] / 1e6:.2f}, {r['average']:.0f} / {r['highest']}")
    if any(r.get("blocked") for r in results.values()):
        lines.append("2400 to 3600 MHz: not possible while Windows' power mode is not Balanced")
    return "\n".join(lines)


def measure_all() -> None:
    normal_priority()  # as the live engine
    store, thermometer = Store(), Thermometer()
    note = json.loads(NOTE.read_text(encoding="utf-8")) if NOTE.exists() else {"results": {}}
    results = note["results"]

    def keep(key: str, result: dict) -> None:
        results[key] = result
        note.pop("trying", None)
        write_text(NOTE, json.dumps(note, indent=1))
        print(key, result, flush=True)

    try:
        for setting, threads in plan():
            key = f"{setting} / {threads}"
            if key in results and not results[key].get("blocked"):
                continue
            if power.blocked(setting):
                keep(key, {"blocked": True})
                continue
            # At 90 degrees the worker may have stopped us before we could write it down.
            if note.get("trying") == key and store.get("too_hot", 0) > note["since"]:
                seconds = round(store.get("too_hot") - note["since"])
                degrees = round(store.get("too_hot_degrees"))
                keep(key, {"too_hot": True, "highest": degrees, "seconds": seconds})
                continue
            if before := hotter(results, setting, threads):
                keep(key, {"too_hot": True, "skipped": before})
                continue
            power.use(power.OFF)
            waited = time.monotonic()
            while (thermometer.read() or 0) > START and time.monotonic() - waited < 300:
                time.sleep(3)
            power.use(setting)
            note |= {"trying": key, "since": time.time()}
            write_text(NOTE, json.dumps(note, indent=1))
            keep(key, measure(threads, thermometer))
    finally:
        power.use(power.OFF)
    note["best"] = best(results)
    write_text(NOTE, json.dumps(note, indent=1))
    store.alert(
        "power-table",
        f"⚡ Processor speed and heat, 10 minutes each\n{table(results)}\n\n"
        + (
            f"Best: {note['best']} threads. Now it plays today's setup."
            if note["best"]
            else "None is cool enough."
        ),
    )


def seconds_left() -> float:
    """Until 04:30, when the match must end. Nothing between 04:30 and the start of play."""
    t = datetime.now(TZ)
    minute = t.hour * 60 + t.minute
    if LAST_MINUTE <= minute < PLAY_FROM * 60:
        return 0
    return ((LAST_MINUTE - minute) % (24 * 60)) * 60 - t.second


def put_to_use(store: Store, setting: str, threads: str) -> None:
    """The owner's rule: the live bot and the final match use the fastest measured setting that
    stays cool, whatever the match says. Boost on reached 90 degrees; boost off was not measured."""
    store.set("live_threads", int(threads))
    store.set("live_power", setting)
    store.set("tests_power", setting)


def stopped_early(store: Store) -> None:
    """Out of time: the games stay. The setting is in use already, see put_to_use."""
    files = sorted((RESULTS / "pgn" / MATCH).glob("chunk_*.pgn"))
    text = "no pair of games was finished"
    if files:
        row = summarise(MATCH, files)
        title = "Laptop: best setting against today's, stopped at 04:30"
        save(row | {"verdict": "UNDECIDED", "title": title, "part": SIMULATED})
        text = (
            f"{row['elo']:+.0f} ± {row['margin']:.0f} Elo in {row['games']} games, SIMULATED speed difference"
        )
    store.alert(
        "power-match",
        f"⚡ The match of the best processor setting was stopped at 04:30: {text}. It is used anyway.",
    )


def match() -> None:
    note = json.loads(NOTE.read_text(encoding="utf-8"))
    results, chosen, store = note["results"], note["best"], Store()
    if not chosen:
        return
    put_to_use(store, *chosen.rsplit(" / ", 1))
    left = seconds_left()
    if left <= 0:
        return stopped_early(store)
    # The worker then starts this again, which ends at once in the lines above.
    end = ["taskkill", "/PID", str(os.getpid()), "/T", "/F"]
    clock = threading.Timer(left, lambda: subprocess.run(end, capture_output=True))
    clock.daemon = True
    clock.start()
    setting, threads = chosen.rsplit(" / ", 1)
    today, same = results[f"{power.ON} / 1"]["speed"], results[f"{setting} / 1"]["speed"]
    more_time = today / same
    power.use(setting)
    try:
        args = [
            MATCH,
            BASE,
            BASE,
            "--tc",
            MATCH_CLOCK,
            "--b-time",
            f"{more_time:.3f}",
            "--max",
            str(MATCH_GAMES),
        ]
        args += ["--part", SIMULATED]
        row = sprt.main([*args, "--a", f"Threads={threads}", "Hash=64", "--b", "Threads=1", "Hash=64"])
    finally:
        power.use(power.OFF)
    save(row | {"title": f"Laptop: {setting} with {threads} threads against 1 thread with boost"})
    won = row["verdict"] == "PASSED"
    store.alert(
        "power-match",
        f"⚡ {setting} with {threads} threads against today's setup (1 thread, boost on):"
        f" {row['elo']:+.0f} ± {row['margin']:.0f} Elo in {row['games']} games.\n"
        "The speed difference was SIMULATED: boost was not on in this match. Both sides played at"
        f" {setting}, and today's setup got {more_time:.2f} times the thinking time.\n"
        f"Measured, million positions/s: today's setup {today / 1e6:.2f}, the new one"
        f" {results[chosen]['speed'] / 1e6:.2f}.\n"
        + (
            "Clearly stronger: the live bot uses it."
            if won
            else "Not clearly stronger. The live bot uses it all the same: today's setup overheats, and this"
            " is the fastest measured setting that stays at 82 °C or less on average."
        ),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["measure", "match"])
    ap.add_argument("--concurrency", type=int, default=1)
    {"measure": measure_all, "match": match}[ap.parse_args().what]()


if __name__ == "__main__":
    main()
