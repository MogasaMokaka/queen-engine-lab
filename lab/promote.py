"""What happens when a change wins its test: it becomes part of every later test, and of the
next live version.

Kept in lab/results/proven.json. `python -m lab.promote` makes the next version: everything
proven since the last one, played against the live version, and live only if it is better.
The live bot gets the exact program that was tested.
"""

import argparse
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from bot.settings import LIVE, TZ
from bot.store import Store
from lab import finals, long_match
from lab.king_defence import biggest
from lab.match import (
    CHUNK,
    PRACTICE,
    RESULTS,
    engine_args,
    finished,
    frozen,
    openings,
    play_chunk,
    save,
    summarise,
)
from lab.safe import write_text

FILE = RESULTS / "proven.json"
ONLY_LIVE = {
    "Threads",
    "Hash",
    "OwnBook",
    "Own Book File",
}  # would make later tests slower or tell nothing more


def read() -> dict:
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8"))
    return {"options": {}, "live_options": {}, "waiting": [], "history": []}


def options_for_tests() -> list[str]:
    return [f"{k}={v}" for k, v in read()["options"].items()]


def as_options(items: list[str]) -> dict:
    pairs = (x.split("=", 1) for x in items)
    return {k: int(v) if v.lstrip("-").isdigit() else v for k, v in pairs}


def line(w: dict) -> str:
    kind = f", {w['part']}" if w.get("part") else ""
    return f"{w['title']}: {w['elo']:+.0f} ± {w['margin']:.0f} Elo in {w['games']} games{kind}"


def more_threads(name: str, threads: int) -> bool:
    return name.startswith("T_threads_") and int(name.removeprefix("T_threads_")) > threads


def message(waiting: list[dict], check: dict | None, threads: int = 99, long: dict | None = None) -> str:
    """Thread tests with more threads than go live are left out."""
    waiting = [w for w in waiting if not more_threads(w["name"], threads)]
    lines = []
    if any("king" in w["title"].lower() for w in waiting):
        wrong = biggest()
        lines.append("🛡 King defence is better.")
        if wrong:
            lines.append(f"What was wrong: most often I {wrong}.")
    lines += ["What changed:", *[f"• {line(w)}" for w in waiting]]
    if check:
        lines.append(
            f"All together against the version before: {check['elo']:+.0f} ± {check['margin']:.0f} Elo"
            f" in {check['games']} fast games."
        )
    else:
        lines.append("Each was tested alone. There was no time to test them together.")
    if long:
        lines.append(
            f"And in long games, 60 seconds a side at the laptop's speed: {long['elo']:+.0f} ±"
            f" {long['margin']:.0f} Elo in {long['games']} games."
        )
    return "\n".join(lines)


def passed(
    name: str, title: str, program: Path, options: list[str], row: dict, live: list[str] | None = None
) -> bool:
    """Remembers a proven change. False when it was known already."""
    state = read()
    if any(h["name"] == name for h in state["history"]):
        return False
    new = as_options(options)
    state["options"] |= {k: v for k, v in new.items() if k not in ONLY_LIVE}
    state["live_options"] |= as_options(live) if live else new
    note = {"name": name, "title": title, "time": time.time(), "part": row.get("part", "")}
    note |= {k: row[k] for k in ("elo", "margin", "games")}
    state["history"].append(note)
    state["waiting"].append(note)
    state["program"] = str(program)
    state["held"] = ""  # something new: worth another try together
    write_text(FILE, json.dumps(state, indent=1))
    return True


def rebuilt(program: Path, source: str = "") -> None:
    """The engine was built again: what goes live is this file from now on."""
    state = read()
    state["program"] = str(program)
    state["built"] = {"program": str(program), "source": source}  # see lab/checkup.py
    state["held"] = ""
    write_text(FILE, json.dumps(state, indent=1))


def own_copy(options: dict) -> dict:
    """The live bot keeps its own copy of the network, so no later step can change it."""
    out = dict(options)
    for name in ("Network File", "Own Book File"):
        if not (file := options.get(name)):
            continue
        copy = LIVE / Path(file).name
        if not copy.exists() or copy.read_bytes() != Path(file).read_bytes():
            shutil.copy(file, copy)
        out[name] = copy.as_posix()
    return out


def threads_so_far() -> int:
    return int(read()["live_options"].get("Threads", 1))


def cloud_final(state: dict, file: str = "final.json") -> dict | None:
    """The fast or the long match, if GitHub played it with exactly what would go live now."""
    from bot import github

    final = github.read(file)
    if final.get("complete") is False:  # the long match did not end in time
        return None
    if PRACTICE or final.get("day") != finals.name() or final.get("failed"):
        return None
    # Thread tests may end on the laptop alone; the number of threads itself is compared below.
    new = {w["name"] for w in state["waiting"]} ^ set(final["waiting"])
    if any(not name.startswith("T_threads_") for name in new):
        return None
    if not same_version(final, state):
        return None
    threads = min(state["live_options"].get("Threads", 1), live_threads())
    if final["options"].get("Threads", 1) != threads:
        return None
    return {k: final[k] for k in ("elo", "margin", "games")}


def final_played() -> bool:
    """Both matches of this version are over: the fast one and the long one. Never while the
    owner is away (/away): then the version that is live stays."""
    from bot import github, hands_off

    if hands_off.is_on(Store()):
        return False
    files = (github.read(x) for x in ("final.json", "long.json"))
    return all(x.get("day") == finals.name() and "elo" in x for x in files)


def same_version(final: dict, state: dict) -> bool:
    """The same engine source, the same network and the same numbers as on this laptop."""
    from lab import checkup

    here = checkup.identity(state)

    def numbers(options: dict) -> dict:
        return {k: v for k, v in options.items() if k.startswith("P ")}

    return (
        bool(here["source"])
        and final.get("source") == here["source"]
        and final.get("network") == here["network"]
        and numbers(final["options"]) == numbers(here["options"])
    )


def examine(state: dict) -> str:
    """What is wrong with the program that would go live, if anything."""
    from lab import checkup

    try:
        return checkup.problem(state)
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def most_threads() -> int:
    """What the practice run in lab/live_heat.py allows. Not measured yet: one."""
    store = Store()
    most = store.get("cool_threads", 1)
    store.close()
    return most


def live_threads() -> int:
    """What the live bot may use: only what has beaten today's setup, see lab/power_test.py."""
    store = Store()
    most = store.get("live_threads", store.get("cool_threads", 1))
    store.close()
    return most


def check(state: dict, minutes: float, concurrency: int, games: int) -> dict | None:
    """The next version against the live one, whole games, as many as fit in the time."""
    store = Store()
    old = LIVE / store.get("engine", "queen-engine.exe")
    old_options = store.get("engine_options") or {}
    number = len(list((RESULTS / "pgn").glob("Z_version_*"))) + 1
    store.close()
    folder = RESULTS / "pgn" / f"Z_version_{number}"
    folder.mkdir(parents=True)
    plain = {"Hash": 64, "QueenStyle": 0, "OwnBook": "false"}
    threads = max(int(x.get("Threads", 1)) for x in (state["live_options"], old_options))
    hash_size = {"Hash": 64}  # the same for both, so that many games fit into memory

    def side(name: str, program: Path, options: dict) -> list[str]:
        return engine_args(name, program, [f"{k}={v}" for k, v in {**plain, **options, **hash_size}.items()])

    sides = side("A", Path(state["program"]), state["live_options"]) + side("B", frozen(old), old_options)
    half, until = CHUNK // 2, time.time() + 60 * minutes
    fens = openings(games // 2, 100 + number)
    files = [folder / f"chunk_{i:04}.pgn" for i in range(max(1, len(fens) // half))]

    def play(i: int) -> None:
        if time.time() < until:
            play_chunk(files[i], fens[i * half : (i + 1) * half], sides, "3+0.03")

    with ThreadPoolExecutor(max(1, min(concurrency, 8) // threads)) as pool:
        list(pool.map(play, range(len(files))))
    done = [f for f in files if finished(f, 2)]
    if not done:
        return None
    row = summarise(folder.name, done)
    row |= {"title": f"Version check {number}", "time": round(time.time())}
    save(row)
    return row


def up_to_date(state: dict) -> dict:
    """Builds the engine if its source changed since the last build. Here, because no test runs
    now: at any other time building would slow the games of a test."""
    from lab import checkup

    if checkup.identity(state)["source"] == checkup.source_id():
        return state
    try:
        checkup.build()
    except (Exception, SystemExit) as e:  # the check of the version then says that it does not fit
        print("the engine was not built:", e)
    new = read()
    return {**state, "program": new["program"], "built": new.get("built"), "held": ""}


def old_engine_new_setting() -> None:
    """The live version stays, but it too uses the threads that belong to the processor setting."""
    from lab.release import try_out

    store = Store()
    name, options = store.get("engine", "queen-engine.exe"), store.get("engine_options") or {}
    threads = live_threads()
    if store.get("live_power") and int(options.get("Threads", 1)) != threads:
        new = {**options, "Threads": threads}
        try:
            try_out(str(LIVE / name), {**new, "Hash": 64})
            store.set("engine_options", new)
            store.set("restart_client", True)
        except Exception as e:  # it goes on as it was
            print("the live version keeps its threads:", e)
    store.close()


MEMORY_LEFT = 3000  # MB that stay free for everything else on the laptop


def free_memory() -> int:
    """MB that programs can still use, as Windows counts it."""
    import ctypes
    import sys

    if sys.platform != "win32":  # only the laptop puts versions live
        return 1 << 20

    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32)]
        _fields_ += [(f"n{i}", ctypes.c_uint64) for i in range(7)]

    s = Status(size=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
    return s.n1 >> 20


def fits_in_memory(options: dict, free: int | None = None) -> dict:
    """The hash table is made smaller until enough memory stays free."""
    size = options.get("Hash", 0)
    if size > 128 and free is None:
        free = free_memory()
    while size > 128 and free - size < MEMORY_LEFT:
        size //= 2
    return {**options, "Hash": size} if size else options


def release(minutes: float, concurrency: int, games: int = 600) -> str:
    """Makes everything proven since the last version live. Returns what happened."""
    from bot import github
    from lab import rating

    state = read()
    if not state["waiting"]:
        return "nothing new"
    if "Threads" in state["live_options"] and not PRACTICE:  # the laptop must stay cool
        live = state["live_options"]
        state["live_options"] = {**live, "Threads": min(live["Threads"], live_threads())}
    if not PRACTICE:
        state["live_options"] = fits_in_memory(state["live_options"])
        state = up_to_date(state)
        minutes = 0  # since 29 December both matches are played on GitHub; without them it waits
    if wrong := examine(state):
        state["held"] = f"Not live, the version of before stays: a check failed. {wrong[:300]}"
        write_text(FILE, json.dumps(state, indent=1))
        old_engine_new_setting()
        return state["held"]
    row = cloud_final(state) or (check(state, minutes, concurrency, games) if minutes else None)
    if row is None or row["elo"] <= row["margin"]:  # the owner: live only if it wins
        text = "Not live: the final match could not be played."
        if row:
            result = f"{row['elo']:+.0f} ± {row['margin']:.0f} Elo in {row['games']} games"
            text = f"Not live, no clear win: {result}."
        state["held"] = text
        write_text(FILE, json.dumps(state, indent=1))
        old_engine_new_setting()
        return text
    long = None if PRACTICE else cloud_final(state, "long.json")
    if not PRACTICE and not (long and long_match.good(long)):
        text = "Not live: the long match was not over in time."
        if long:
            text = f"Not live, no clear win in the long match: {long['elo']:+.0f} ± {long['margin']:.0f} Elo."
        state["held"] = text
        write_text(FILE, json.dumps(state, indent=1))
        old_engine_new_setting()
        return text
    store = Store()
    version = store.get("version", {"name": "1", "gain": 0})
    number = 1 + max(int(p.stem[1:]) for p in LIVE.glob("v*.exe") if p.stem[1:].isdigit())
    if not PRACTICE:
        target = LIVE / f"v{number}.exe"
        shutil.copy(state["program"], target)
        store.set(
            "next_engine",
            {
                "file": target.name,
                "name": str(number),
                "gain": version["gain"] + round(row["elo"] if row else 0),
                "title": f"version {number}",
                "why": message(state["waiting"], row, int(state["live_options"].get("Threads", 1)), long),
                "options": own_copy(state["live_options"]),
            },
        )
        store.set("released", finals.name())
        store.set("restart_client", True)
        found = github.read("rating.json")
        if found.get("day") == str(datetime.now(TZ).date()):
            store.set("estimated_rating", {"text": rating.estimate(found)})
    store.close()
    state["waiting"], state["held"] = [], ""
    write_text(FILE, json.dumps(state, indent=1))
    return f"version {number} goes live"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=0, help="0: no games, only a trial game")
    ap.add_argument("--games", type=int, default=600)
    ap.add_argument("--concurrency", type=int, default=10)
    a = ap.parse_args()
    print(release(a.minutes, a.concurrency, 2 if PRACTICE else a.games))


if __name__ == "__main__":
    main()
