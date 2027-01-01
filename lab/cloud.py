"""The test queue on GitHub's free machines. The same tests and the same rules as on the laptop.

python -m lab.cloud plan               what comes next: one test, cut into parts
python -m lab.cloud play PART          one machine plays its part, results in out/
python -m lab.cloud combine FOLDER     all parts together: verdict, saved in cloud/

Each run of .github/workflows/queue.yml does these three steps for one test and then starts
the next run, so the queue goes on without the laptop. Everything is saved in cloud/:
state.json (what is done), results/ (as lab/results on the laptop), games/ (every game).
"""

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from bot.settings import TZ
from lab import (
    auto_manifest,
    book_test,
    clock_test,
    finals,
    full,
    hard,
    hash_test,
    jobs,
    laptop_speed,
    long_match,
    promote,
    rating,
    short_test,
    sprt,
    stamp,
    weaker,
    wide_test,
)
from lab.match import (
    CHUNK,
    RESULTS,
    ROOT,
    TOOLS,
    WORK,
    engine_args,
    finished,
    frozen,
    openings,
    play_chunk,
    save,
    summarise,
    tool,
)
from lab.safe import write_text
from lab.stats import points_for, read_games

CLOUD = ROOT / "cloud"
STATE, LAPTOP, FINAL = CLOUD / "state.json", CLOUD / "laptop.json", CLOUD / "final.json"
RATING = CLOUD / "rating.json"
LONG_FINAL = CLOUD / "long.json"
OUT = ROOT / "out"
MACHINES = 18  # GitHub allows 20 jobs at once on a free account
AT_ONCE = 3  # games side by side on one machine, which has 4 threads
LONG = {
    "lab.nn",
    "lab.hard",
    "lab.full",
    "lab.hash_test",
    "lab.clock_test",
    "lab.short_test",
    "lab.weaker",
}  # may take more than half an hour
EACH = 2  # chunks one after the other in one run
CHECK = "check_threads_2"  # played on both, to see whether GitHub agrees with the laptop
FINAL_GAMES = 600
RATING_UNTIL = 12 * 60  # the rating belongs to the morning; later it waits for the next final match
PROOF = "proof"  # ten games and one try of every program, before anything counts
MOST_FAILURES = 2  # two failures in a row stop the queue; nothing is skipped
TRY_AGAIN = 12 * 3600  # seconds after such a stop


def read(path: Path, other=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else (other or {})


def now() -> datetime:
    return datetime.now(TZ)


def today() -> str:
    return str(datetime.now(TZ).date())


def kind_of(job: jobs.Job) -> str:
    if job.module == "lab.sprt":
        return "sprt"
    if job.module == "lab.weekly":
        return "weekly"
    return job.args[0]  # study, labels, tune, data, teach, train


def queue() -> list[jobs.Job]:
    """Without the matches of a rejected version: one match not passed ends all of them."""
    stopped = auto_manifest.stopped_matches()
    return [j for j in jobs.JOBS if not jobs.on_laptop(j.name) and j.name not in stopped]


def pending(state: dict) -> list[jobs.Job]:
    return [j for j in queue() if j.name not in state.get("done", {})]


def threads_of(options: list[str]) -> int:
    return max([int(x.split("=")[1]) for x in options if x.startswith("Threads=")] or [1])


# --- games of a test, saved as one zip for each run


def saved_games(name: str, folder: Path) -> list[Path]:
    """Unpacks all games of a test. In the order they were played: that decides the verdict."""
    out = []
    for z in sorted((CLOUD / "games").glob(f"{name}.*.zip")):
        with zipfile.ZipFile(z) as f:
            for item in sorted(f.namelist()):
                f.extract(item, folder)
                out.append(folder / item)
    return out


def store_games(name: str, files: list[Path]) -> None:
    home = CLOUD / "games"
    home.mkdir(parents=True, exist_ok=True)
    number = len(list(home.glob(f"{name}.*.zip")))
    with zipfile.ZipFile(home / f"{name}.{number:03}.zip", "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(files):
            z.write(f, f.name)


def known_chunks(name: str) -> set[int]:
    out = set()
    for z in (CLOUD / "games").glob(f"{name}.*.zip"):
        with zipfile.ZipFile(z) as f:
            out |= {int(Path(x).stem.split("_")[1]) for x in f.namelist()}
    return out


# --- what to play


def sprt_setup(job: jobs.Job) -> dict | None:
    """Both sides as text, or None if the step before found nothing to test."""
    a = sprt.arguments(job.args)
    if a.a_file:
        if not a.a_file.exists():
            return None
        a.a += [x for x in a.a_file.read_text(encoding="utf-8").split("\n") if x]
    # The newest approved version, and nothing that only a rejected one had.
    base = for_github(auto_manifest.test_base())
    proven = [f"{k}={v}" for k, v in base.items()] or promote.options_for_tests()
    # A network alone is one change like any other: it plays with everything proven, or it would play with
    # 40 settings less than its opponent. Sides that bring their own settings get none of ours.
    nets = [any(x.startswith("Network File=") for x in side) for side in (a.a, a.b)]
    whole = any(net and len(side) > 1 for net, side in zip(nets, (a.a, a.b), strict=True))
    full_a, full_b = (net and whole for net in nets)
    return {
        "new": a.a,
        "live": a.live,
        "title": a.title,
        "part": a.part,
        "gain": a.gain,
        "max": a.max,
        "tc": a.tc,
        "openings": a.openings,
        "seed": 1,
        "fixed": bool(a.fixed),
        "a_nodes": a.a_nodes,
        "b_nodes": a.b_nodes,
        "a": [*sprt.PLAIN, *([] if full_a else proven), *a.a],
        "b": [*sprt.PLAIN, *([] if full_b else proven), *a.b],
    }


def for_github(options: dict) -> dict:
    """The laptop's note names the network and the tables; their places here are others."""
    out = dict(options)
    if "Network File" in out:
        out["Network File"] = (RESULTS / "network" / Path(out["Network File"]).name).as_posix()
    if "Syzygy Path" in out:
        out["Syzygy Path"] = jobs.TABLES
    if "Own Book File" in out:
        out["Own Book File"] = (ROOT / "lab" / Path(out["Own Book File"]).name).as_posix()
    return out


def live_options() -> dict:
    """The newest approved version; what the laptop once played only if nothing newer is known."""
    newest = auto_manifest.approved_entry().get("options")
    return for_github(newest or read(LAPTOP).get("live_options", {}))


def live_engine() -> dict:
    """The live version's options for a check outside the queue. A missing file would let the engine
    play on without its network, and the check would look at another engine."""
    options = live_options()
    if "Network File" not in options:
        raise SystemExit("nobody knows which network is live")
    for name in ("Network File", "Syzygy Path"):
        for file in str(options.get(name, "")).split(";"):
            if file and not Path(file).exists():
                raise SystemExit(f"{file} does not exist: this would not be the live engine")
    return options


def waiting() -> list[str]:
    """Proven changes that are not live yet. The laptop knows what is live."""
    live = set(read(LAPTOP).get("live_changes", []))
    return [w["name"] for w in promote.read()["waiting"] if w["name"] not in live]


def final_setup() -> dict:
    """Everything proven together against the live version, as the laptop would play it."""
    from lab import checkup

    laptop, state = read(LAPTOP), promote.read()
    new, old = dict(state["live_options"]), live_options()
    if "Threads" in new:  # never more than the laptop can cool
        new["Threads"] = min(new["Threads"], laptop.get("threads", 1))
    plain = ["QueenStyle=0", "OwnBook=false"]

    def side(options: dict) -> list[str]:
        size = options.get("Hash", hash_test.TODAY)  # as it plays on the laptop
        return [*plain, *[f"{k}={v}" for k, v in options.items() if k != "Hash"], f"Hash={size}"]

    return {
        "max": FINAL_GAMES,
        "tc": "3+0.03",
        "openings": "varied.epd",
        "seed": 100 + int(today().replace("-", "")) % 1000 + 500 * bool(finals.special(now())),
        "a": side(new),
        "b": side(old),
        "source": checkup.source_id(),
        "network": checkup.network_id(new),
        "options": new,
        "waiting": waiting(),
        "day": finals.name(now()),
    }


def final_due(state: dict) -> bool:
    """Only without approved versions. With them every candidate gets its own three matches once, against
    the newest approved version (lab/auto_manifest.py); the nightly match would repeat them, and it
    still played against version 6 on 1 January."""
    if auto_manifest.approved_entry():
        return False
    if read(FINAL).get("day") == finals.name(now()):
        return False
    return finals.due(waiting(), [j.name for j in pending(state)], now())


def long_due(state: dict) -> bool:
    """After a won fast match. The Leela networks go first, unless a version waits for this."""
    setup = state.get("long_setup")
    if not setup:
        return False
    if setup["until"]:
        return time.time() < setup["until"]
    return not any(j.name.startswith(finals.REASON) for j in pending(state))


def rating_due() -> bool:
    final = read(FINAL)
    played = final.get("day") == today() and "elo" in final
    return played and read(RATING).get("day") != today() and finals.minute_of(now()) < RATING_UNTIL


def rating_plan() -> dict:
    """The version that played the final match, just as it played there."""
    options = {k: v for k, v in read(FINAL)["options"].items() if k != "Hash"}
    return {
        "kind": "rating",
        "name": f"R_rating_{today()}",
        "title": "Rating of the new version, against Stockfish's levels",
        "a": ["QueenStyle=0", "OwnBook=false", *[f"{k}={v}" for k, v in options.items()], "Hash=64"],
    }


def training_for(name: str) -> str:
    """The step that makes the network this test needs: N_network_4 needs nn_train_4."""
    if not name.startswith("N_"):
        return ""
    return "nn_train_" + name.removeprefix("N_").removeprefix("network_")


def stands_still(state: dict) -> bool:
    """A stop after failed runs is tried again half a day later: GitHub itself may have been the reason.
    Every other stop lasts until somebody has looked."""
    if not state.get("stopped"):
        return False
    return state.get("failures", 0) < MOST_FAILURES or time.time() - state.get("updated", 0) < TRY_AGAIN


def next_plan(state: dict) -> dict | None:
    if stands_still(state):
        return None
    if not state.get("proved"):
        side = [*sprt.PLAIN, "Threads=1"]
        return {
            "kind": "proof",
            "name": PROOF,
            "title": "GitHub: ten games to prove that it works",
            "max": CHUNK,
            "tc": "1+0.01",
            "openings": "varied.epd",
            "seed": 1,
            "a": [*side, "Threads=2"],
            "b": side,
        }
    if not (state.get("check") or {}).get("agrees"):  # nothing counts before this
        job = next(j for j in queue() if j.name == CHECK)
        return {"kind": "sprt", "name": CHECK, "title": job.title, "args": job.args, **sprt_setup(job)}
    if final_due(state):
        setup = state.get("final_setup") or final_setup()
        name = f"Z_final_{finals.name(now())}"
        return {"kind": "final", "name": name, "title": "Final match of the new version", **setup}
    if long_due(state):
        setup = state["long_setup"]
        title = "Long match of the new version"
        return {"kind": "long", "name": long_match.name(setup["day"]), "title": title, **setup}
    if rating_due():
        return rating_plan()
    # The final match must be on time: until then no network steps, and no tests that need one.
    late = finals.near(now()) and read(FINAL).get("day") != finals.name(now())
    missing = {j.name for j in pending(state) if j.module in LONG}
    for job in pending(state):
        kind = kind_of(job)
        if late and (job.module in LONG or training_for(job.name) in missing):
            continue
        plan = {"kind": kind, "name": job.name, "title": job.title, "args": job.args}
        if kind == "sprt":
            setup = (state.get("setups") or {}).get(job.name) or sprt_setup(job)
            if setup is None:
                return {**plan, "kind": "nothing"}
            plan |= setup
        if kind == "full":
            plan |= full_setup()
        if kind == "clock":
            best_so_far = live_options() | promote.as_options(promote.options_for_tests())
            plan |= clock_test.setup(best_so_far, int(job.args[-1]))
        if kind == "short":
            plan |= short_test.setup(live_options(), job.name)
        if kind == "weaker":
            plan |= weaker.setup(job.name)
        if kind == "hash":
            plan |= hash_setup(int(job.args[-1]))
        if kind == "book":
            plan |= book_setup()
        if kind == "wide":
            plan |= wide_setup(wide_test.TESTS[job.name])
        return plan
    return None


def full_setup() -> dict:
    ours = [f"{k}={v}" for k, v in live_options().items() if k not in {"Threads", "Hash"}]
    same = [f"Threads={full.THREADS}", f"Hash={full.HASH}"]
    return {
        "a": ["QueenStyle=0", "OwnBook=false", *ours, *same],
        "b": [*same, "SyzygyPath=" + ":".join(jobs.TABLES.split(";"))],
        "tc": full.CLOCK,
    }


def wide_setup(test: wide_test.Test = wide_test.WIDE) -> dict:
    plan = book_setup()
    both = [*plan["b"], book_test.OPTION]
    ours = [x for x in both if not x.startswith("Own Book File=")]
    return plan | {
        "max": wide_test.GAMES,
        "tc": wide_test.CLOCK,
        "openings": test.starts,
        "a": [*ours, test.option],
        "b": [*ours, *test.before],
    }


def book_setup() -> dict:
    ours = [f"{k}={v}" for k, v in live_options().items() if k not in promote.ONLY_LIVE]
    same = [*sprt.PLAIN, *ours, "Hash=64"]
    return {
        "max": book_test.GAMES,
        "tc": book_test.CLOCK,
        "openings": book_test.STARTS,
        "seed": 1,
        "a": [*same, book_test.OPTION],
        "b": same,
    }


def hash_setup(size: int) -> dict:
    """The live version against itself. Only the hash table differs."""
    ours = [f"{k}={v}" for k, v in live_options().items() if k not in {"Threads", "Hash"}]
    same = ["QueenStyle=0", "OwnBook=false", *ours, f"Threads={hash_test.THREADS}"]
    return {
        "max": hash_test.GAMES,
        "tc": hash_test.CLOCK,
        "a": [*same, f"Hash={size}"],
        "b": [*same, f"Hash={hash_test.TODAY}"],
    }


def parts_for(plan: dict) -> dict:
    """Which chunks are played in this run, and on how many machines."""
    kind = plan["kind"]
    if kind in {"sprt", "final", "book", "wide", "weaker"}:
        side_by_side = AT_ONCE if threads_of([*plan["a"], *plan["b"]]) == 1 else 1
        known = known_chunks(plan["name"])
        left = [i for i in range(plan["max"] // CHUNK) if i not in known]
        chunks = left if kind == "final" else left[: MACHINES * side_by_side * EACH]
        return {"chunks": chunks, "at_once": side_by_side, "machines": min(MACHINES, max(1, len(chunks)))}
    if kind == "proof":
        return {"chunks": [0], "at_once": 1, "machines": 1}
    if kind == "clock":
        chunks = clock_test.chunks(known_chunks(plan["name"]), MACHINES, plan["base"])
        return {"chunks": chunks, "machines": min(MACHINES, max(1, len(chunks)))}
    if kind == "short":
        known = known_chunks(plan["name"])
        chunks = [i for i in range(plan["max"] // 2) if i not in known][: MACHINES * 4]
        return {"chunks": chunks, "machines": min(MACHINES, max(1, len(chunks)))}
    if kind == "long":  # a chunk is one opening with both colours
        known = known_chunks(plan["name"])
        chunks = [i for i in range(plan["max"] // 2) if i not in known]
        return {"chunks": chunks, "machines": min(MACHINES, max(1, len(chunks)))}
    if kind == "hash":
        known = known_chunks(plan["name"])
        left = [i for i in range(plan["max"] // 2) if i not in known]
        chunks = left[: MACHINES * hash_test.PAIRS_EACH]
        return {"chunks": chunks, "machines": min(MACHINES, max(1, len(chunks)))}
    machines = {
        "choose": 1,
        "rating": len(rating.LEVELS) * rating.MACHINES_EACH,
        "weekly": 10,
        "tune": 1,
        "train": 1,
        "nothing": 1,
        "learned": 1,
    }.get(kind, MACHINES)
    return {"machines": machines}


def plan_step() -> None:
    state = read(STATE)
    plan = next_plan(state)
    if plan:
        plan |= parts_for(plan)
        plan["began"], plan["stamped"] = time.time(), True
        more = pending(state)
        plan["next"] = next((j.title for j in more if j.name != plan["name"]), None)
    lines = {
        "go": "true" if plan else "false",
        "plan": json.dumps(plan or {}),
        "parts": json.dumps(list(range(plan["machines"])) if plan else []),
        "tables": "true" if plan and "Syzygy Path" in json.dumps(plan) else "false",
        "network": str(network_number(plan)) if plan else "0",
    }
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in lines.items())
    print({k: v for k, v in lines.items() if k != "plan"}, plan and plan["name"])


def network_number(plan: dict) -> int:
    """For network training: the round. 0 for everything else."""
    return int(plan["args"][-1]) if plan["kind"] in {"data", "train", "hard", "learned"} else 0


# --- one machine


def play_games(plan: dict, part: int) -> None:
    mine = plan["chunks"][part :: plan["machines"]]
    engine = frozen(TOOLS / "builds" / "base-5.exe")
    for x in plan["a"]:  # a missing file would silently test the engine against itself
        if x.startswith(("Network File=", "Syzygy Path=", "Own Book File=")):
            for file in x.split("=", 1)[1].split(";"):
                if not Path(file).exists():
                    raise SystemExit(f"{file} does not exist, nothing to test")
    sides = engine_args("A", engine, plan["a"]) + engine_args("B", engine, plan["b"])
    tc = plan["tc"]
    if plan.get("a_nodes") or plan.get("b_nodes"):
        sides, tc = sprt.with_nodes(sides, plan.get("a_nodes"), plan.get("b_nodes")), "inf"
    elif plan.get("b_time"):
        sides, tc = sprt.uneven(sides, tc, plan["b_time"]), ""
    fens, half = openings(plan["max"] // 2, plan["seed"], plan["openings"]), CHUNK // 2
    until = time.time() + 45 * 60

    def play(i: int) -> None:
        if time.time() < until:
            play_chunk(OUT / f"chunk_{i:04}.pgn", fens[i * half : (i + 1) * half], sides, tc)

    with ThreadPoolExecutor(plan["at_once"]) as pool:
        list(pool.map(play, mine))


def play_weekly(plan: dict, part: int) -> None:
    from lab import weekly

    middle = weekly.last_rating(plan["args"][0])
    level = weekly.levels(middle)[part // 2]
    options = [f"{k}={v}" for k, v in live_options().items()]
    options = [x for x in options if not x.startswith(("Threads=", "Hash="))]
    us = engine_args("A", frozen(TOOLS / "builds" / "base-5.exe"), ["Hash=64", *sprt.PLAIN[1:], *options])
    strength = ["Hash=64", "UCI_LimitStrength=true", f"UCI_Elo={level}"]
    them = engine_args("B", tool("stockfish/**/stockfish*.exe"), strength)
    half = CHUNK // 2
    fens = openings(weekly.GAMES_EACH // 2, level, "varied.epd")[(part % 2) * half :][:half]

    # Two halves side by side, so that this part takes half as long.
    def play(k: int) -> None:
        some = fens[k::2]
        play_chunk(OUT / f"chunk_{level}_{part % 2}{k}.pgn", some, [*us, *them], "20+0.2")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(play, range(2)))


def play_full(plan: dict, part: int) -> None:
    """One game at a time: each side uses all four threads of the machine."""
    us = engine_args("A", frozen(TOOLS / "builds" / "base-5.exe"), plan["a"])
    them = engine_args("B", tool("stockfish/**/stockfish*.exe"), plan["b"])
    for i, fen in enumerate(openings(full.GAMES // 2, 300, "varied.epd")):
        if i % plan["machines"] == part:
            play_chunk(OUT / f"chunk_{i:04}.pgn", [fen], [*us, *them], plan["tc"])


def play_hash(plan: dict, part: int) -> None:
    """One game at a time, as on the laptop. A chunk is one opening with both colours."""
    engine = frozen(TOOLS / "builds" / "base-5.exe")
    sides = engine_args("A", engine, plan["a"]) + engine_args("B", engine, plan["b"])
    fens = openings(plan["max"] // 2, 400, "varied.epd")
    for i in plan["chunks"][part :: plan["machines"]]:
        play_chunk(OUT / f"chunk_{i:04}.pgn", [fens[i]], sides, plan["tc"])


def play_long(plan: dict, part: int) -> None:
    """One game at a time, with as much time as the laptop would need for the same thinking."""
    engine = frozen(TOOLS / "builds" / "base-5.exe")
    sides = engine_args("A", engine, plan["a"]) + engine_args("B", engine, plan["b"])
    here = laptop_speed.measure(engine, plan["b"])
    tc = laptop_speed.clock(long_match.BASE, long_match.MORE, here)
    print(f"SPEED {here} positions a second, the laptop {laptop_speed.LAPTOP}: clock {tc}", flush=True)
    fens = openings(plan["max"] // 2, plan["seed"], plan["openings"])
    until = min(time.time() + 60 * long_match.MINUTES, plan["until"] or float("inf"))
    for i in plan["chunks"][part :: plan["machines"]]:
        if time.time() < until:
            play_chunk(OUT / f"chunk_{i:04}.pgn", [fens[i]], sides, tc)


def lost_games() -> list:
    """Every game against full-strength Stockfish and the lost and drawn ones on Lichess."""
    folder = ROOT / "lost-games"
    files = [f for z in (CLOUD / "games").glob("F_stockfish_*.zip") for f in unpack(z, folder)]
    lichess = CLOUD / "input" / "lichess.pgn"
    return list(read_games([*sorted(files), *([lichess] if lichess.exists() else [])]))


def unpack(z: Path, folder: Path) -> list[Path]:
    with zipfile.ZipFile(z) as f:
        f.extractall(folder / z.stem)
        return [folder / z.stem / n for n in f.namelist()]


def study_part(part: int, machines: int) -> None:
    from lab import king_defence as king

    items = json.loads((king.HOME / "positions.json").read_text(encoding="utf-8"))[part::machines]

    def work(some: list[dict]) -> list[dict]:
        pair = king.Pair()
        try:
            return [king.study_one(pair, x) for x in some]
        finally:
            pair.close()

    with ThreadPoolExecutor(4) as pool:
        done = [x for v in pool.map(work, [items[i::4] for i in range(4)]) for x in v]
    write_text(OUT / f"study_{part:02}.jsonl", "".join(json.dumps(x) + "\n" for x in done))


def label_part(part: int, machines: int) -> None:
    lines = gzip.decompress((CLOUD / "input" / "positions.txt.gz").read_bytes()).decode().splitlines()
    source = OUT / "source.txt"
    write_text(source, "\n".join(lines[part::machines]) + "\n")
    sf = tool("stockfish/**/stockfish*.exe")
    command = [TOOLS / "builds" / "teacher.exe", "fens", source, OUT / f"labels_{part:02}.txt", sf, 4, 40_000]
    subprocess.run([str(x) for x in command], check=True)
    source.unlink()
    shutil.rmtree(OUT / f"labels_{part:02}.parts", ignore_errors=True)


def network_part(plan: dict, part: int) -> None:
    from lab import nn

    number, sf = network_number(plan), tool("stockfish/**/stockfish*.exe")
    if plan["kind"] == "data":
        home = WORK / "king-defence"
        home.mkdir(parents=True, exist_ok=True)
        text = gzip.decompress((CLOUD / "input" / "positions.txt.gz").read_bytes())
        (home / "positions.txt").write_bytes(text)
        if number > 1:
            worst = nn.HOME / f"round-{number - 1}" / "worst.txt"
            worst.parent.mkdir(parents=True, exist_ok=True)
            worst.write_bytes(
                gzip.decompress((RESULTS / "network" / f"worst-{number - 1}.txt.gz").read_bytes())
            )
        games = ROOT / "games-here"
        command = [nn.PROGRAMS / "datagen.exe", games, 4, nn.POSITIONS // plan["machines"], nn.starts(number)]
        if number > 1:  # the last network plays the games
            command.append(RESULTS / "network" / f"network-{number - 1}.nn")
        subprocess.run([str(x) for x in command], check=True)
        command = [nn.PROGRAMS / "teacher.exe", "records", games, OUT, sf, 4, nn.NODES]
        subprocess.run([str(x) for x in command], check=True)
        return
    here, scored = ROOT / "training", nn.HOME / "scored"  # scored comes from the cache
    program = "trainer_wide.exe" if "--wide" in plan["args"] else "trainer.exe"
    command = [nn.PROGRAMS / program, scored, here, 4, nn.EPOCHS]
    subprocess.run([str(x) for x in command], check=True)
    shutil.copy(here / "network.nn", OUT / "network.nn")
    (OUT / "worst.txt.gz").write_bytes(gzip.compress((here / "worst.txt").read_bytes()))


def try_everything() -> None:
    """Every program and every file that a later test needs, for a moment each."""
    from lab import king_defence as king
    from lab import nn

    for job in queue():
        if kind_of(job) == "sprt":
            openings(2, 1, sprt.arguments(job.args).openings)
    item = json.loads((king.HOME / "positions.json").read_text(encoding="utf-8"))[0]
    pair = king.Pair()
    try:
        king.DEEP = king.CHECK = king.OUR_NODES = king.MORE_NODES = 50_000
        king.study_one(pair, item)
    finally:
        pair.close()
    text = gzip.decompress((CLOUD / "input" / "positions.txt.gz").read_bytes()).decode()
    tried = ROOT / "tried"
    tried.mkdir()
    write_text(tried / "some.txt", "\n".join(text.splitlines()[:2000:20]) + "\n")
    home = WORK / "king-defence"
    home.mkdir(parents=True, exist_ok=True)
    write_text(home / "positions.txt", text)
    sf, builds = tool("stockfish/**/stockfish*.exe"), TOOLS / "builds"
    for command in (
        [builds / "teacher.exe", "fens", tried / "some.txt", tried / "labels.txt", sf, 2, 1000],
        [builds / "datagen.exe", tried / "games", 4, 24_000, nn.starts(1)],
        [builds / "teacher.exe", "records", tried / "games", tried / "scored", sf, 4, 200],
        [builds / "trainer.exe", tried / "scored", tried / "net", 4, 1],
    ):
        subprocess.run([str(x) for x in command], check=True)
    tuning = [builds / "tune.exe", tried / "labels.txt", tried / "tuned.txt", 4, "KING_DANGER"]
    if subprocess.run([str(x) for x in tuning]).returncode not in {0, 3}:  # 3: no gain
        raise SystemExit("the tuning program does not work")
    if not (tried / "net" / "network.nn").exists():
        raise SystemExit("training gave no network")
    print("every program and file works")


def play_rating(plan: dict, part: int) -> None:
    level, turn = rating.LEVELS[part // rating.MACHINES_EACH], part % rating.MACHINES_EACH
    us = engine_args("A", frozen(TOOLS / "builds" / "base-5.exe"), plan["a"])
    limit = ["Hash=64", "UCI_LimitStrength=true", f"UCI_Elo={level}"]
    them = engine_args("B", tool("stockfish/**/stockfish*.exe"), limit)
    each, half = rating.OPENINGS_EACH, CHUNK // 2
    fens = openings(each * rating.MACHINES_EACH, level, "varied.epd")[turn * each :][:each]
    until = time.time() + 30 * 60
    for i in range(0, each, half):  # one game at a time: it uses all threads of the machine
        if time.time() < until:
            some = fens[i : i + half]
            play_chunk(OUT / f"chunk_{level}_{turn}{i // half}.pgn", some, [*us, *them], rating.CLOCK)


def play_step(plan: dict, part: int) -> None:
    OUT.mkdir(exist_ok=True)
    kind = plan["kind"]
    if plan.get("stamped"):
        stamp.part(plan, part, OUT)
    if kind in {"sprt", "final", "book", "wide", "weaker"}:
        play_games(plan, part)
    elif kind == "proof":
        try_everything()
        play_games(plan, part)
    elif kind == "weekly":
        play_weekly(plan, part)
    elif kind == "rating":
        play_rating(plan, part)
    elif kind == "full":
        play_full(plan, part)
    elif kind == "hash":
        play_hash(plan, part)
    elif kind == "long":
        play_long(plan, part)
    elif kind == "clock":
        clock_test.play(plan, part, OUT)
    elif kind == "short":
        short_test.play(plan, part, OUT)
    elif kind == "hard":
        hard.work(network_number(plan), part, plan["machines"], lost_games(), OUT)
    elif kind == "learned":
        hard.learned(network_number(plan), OUT)
    elif kind == "study":
        study_part(part, plan["machines"])
    elif kind == "labels":
        label_part(part, plan["machines"])
    elif kind == "tune":
        from lab import king_defence as king

        king.WORK.mkdir(parents=True, exist_ok=True)
        text = gzip.decompress((RESULTS / "king_defence" / "labels.txt.gz").read_bytes())
        (king.WORK / "labels.txt").write_bytes(text)
        if king.tune(4):
            raise SystemExit("tuning failed")
        for name in ("tuned.txt", "tuning.log"):
            if (king.HOME / name).exists():
                shutil.copy(king.HOME / name, OUT / name)
    elif kind in {"data", "train"}:
        network_part(plan, part)
    elif kind == "numbers":
        from lab import tuning

        tuning.play(int(plan["args"][-1]), part, OUT, frozen(TOOLS / "builds" / "base-5.exe"), AT_ONCE)
    kinds = {".pgn", ".jsonl", ".txt", ".log", ".bin", ".nn", ".gz"}
    for f in OUT.iterdir():  # only results are kept
        if f.name.startswith("stamp_"):
            continue
        if f.suffix not in kinds or (f.name.startswith("chunk_") and f.suffix != ".pgn"):
            f.unlink() if f.is_file() else shutil.rmtree(f)


# --- all parts together


def ordered_verdict(files: list[Path], gain: list[float]) -> tuple[str, list[int], float]:
    """Goes through the games in the order they were planned, and stops where the laptop's
    test would have stopped."""
    counts = [0] * 5
    value = 0.0
    for f in files:
        counts = [x + y for x, y in zip(counts, sprt.pair_counts(f), strict=True)]
        value = sprt.evidence(counts, *gain)
        if abs(value) >= sprt.BOUND:
            return ("PASSED" if value > 0 else "FAILED"), counts, value
    return "", counts, value


def combine_games(plan: dict, new: list[Path], state: dict) -> bool:
    """True when the test is over."""
    name = plan["name"]
    new = [f for f in new if finished(f, CHUNK)]
    if not new:
        raise SystemExit("no games arrived")
    store_games(name, new)
    folder = ROOT / "all-games"
    files = saved_games(name, folder)
    if plan["kind"] == "final":
        if len(files) * CHUNK < plan["max"] // 2 and not finals.over(now()):
            return False
        row = summarise(name, files) | {"title": "Final match", "time": round(time.time())}
        save(row)
        final = {
            "day": plan.get("day", finals.name(now())),
            "time": time.time(),
            "options": plan["options"],
            "waiting": plan["waiting"],
        }
        final |= {k: plan.get(k, "") for k in ("source", "network")}
        final |= {k: row[k] for k in ("elo", "margin", "games", "wins", "draws", "losses")}
        write_text(FINAL, json.dumps(final, indent=1))
        state.pop("final_setup", None)
        if row["elo"] > row["margin"]:
            state["long_setup"] = long_match.setup(plan, finals.deadline(now()).timestamp())
        return True
    is_fixed = bool(plan.get("fixed")) or ("--fixed" in (plan.get("args") or []))
    if is_fixed:
        row = summarise(name, files)
        done_games = len(files) * CHUNK >= plan["max"]
        answer = (
            (
                "PASSED"
                if row["elo"] > row["margin"]
                else "FAILED"
                if row["elo"] < -row["margin"]
                else "UNDECIDED"
            )
            if done_games
            else ""
        )
        counts, value = [0] * 5, 0.0
    else:
        answer, counts, value = ordered_verdict(files, plan["gain"])
        if not answer and len(files) * CHUNK >= plan["max"]:
            answer = "UNDECIDED"
        row = summarise(name, files)
    state["now"] = {
        "name": name,
        "title": plan["title"],
        "games": row["games"],
        "most": plan["max"],
        "score": [row["wins"], row["draws"], row["losses"], row["elo"], row["margin"]],
        "note": {"evidence": round(value, 2), "bound": round(sprt.BOUND, 2)},
        "games_a_second": 10 * len(new) / max(1, time.time() - plan["began"]),
    }
    print(f"{row['games']} games, pairs {counts}, evidence {value:+.2f} {answer}")
    if not answer:
        return False
    row |= {"verdict": answer, "title": plan["title"], "part": plan["part"], "time": round(time.time())}
    save(row)
    if answer == "PASSED" and name != CHECK:
        engine = frozen(TOOLS / "builds" / "base-5.exe")
        promote.passed(name, plan["title"], engine, plan["new"], row, plan["live"])
        state.setdefault("passed", {})[name] = {"new": plan["new"], "live": plan["live"]}
    if name == CHECK:
        compare(state, row)
    return True


def show_games(plan: dict, new: list[Path], state: dict, each: int) -> tuple[list[Path], dict]:
    """Keeps the new games of a match with a fixed length, and shows how it stands."""
    new = [f for f in new if finished(f, each)]
    if not new:
        raise SystemExit("no games arrived")
    store_games(plan["name"], new)
    files = saved_games(plan["name"], ROOT / "all-games")
    row = summarise(plan["name"], files)
    state["now"] = {
        "name": plan["name"],
        "title": plan["title"],
        "games": row["games"],
        "most": plan["max"],
        "score": [row["wins"], row["draws"], row["losses"], row["elo"], row["margin"]],
        "note": {"evidence": 0.0, "bound": round(sprt.BOUND, 2)},
        "games_a_second": each * len(new) / max(1, time.time() - plan["began"]),
    }
    return files, row


def combine_long(plan: dict, new: list[Path], state: dict) -> bool:
    _, row = show_games(plan, new, state, 2)
    late = bool(plan["until"]) and time.time() >= plan["until"]
    if row["games"] < plan["max"] and not late:
        return False
    save(row | {"title": plan["title"], "time": round(time.time())})
    keep = ("day", "options", "waiting", "source", "network")
    found = {k: plan[k] for k in keep} | {"time": time.time(), "complete": row["games"] >= plan["max"]}
    found |= {k: row[k] for k in ("elo", "margin", "games", "wins", "draws", "losses")}
    write_text(LONG_FINAL, json.dumps(found, indent=1))
    state.pop("long_setup", None)
    return True


def combine_short(plan: dict, new: list[Path], state: dict) -> bool:
    """A measurement, no change of the engine: over after the last game, and nothing goes live."""
    files, row = show_games(plan, new, state, 2)
    if row["games"] < plan["max"]:
        return False
    late = [g for g in read_games(files) if "time" in g.headers.get("Termination", "")]
    print("lost on time:", {s: sum(points_for(g, s) == 0 for g in late) for s in "AB"})
    base, extra = plan.get("clock", [180, 0])
    part = f"{base // 60}+{extra}"
    save(row | {"verdict": "MEASURED", "title": plan["title"], "part": part, "time": round(time.time())})
    return True


def combine_weaker(plan: dict, new: list[Path], state: dict) -> bool:
    """A measurement against a weaker opponent: a good result proves nothing, so nothing goes live."""
    _, row = show_games(plan, new, state, CHUNK)
    if row["games"] < plan["max"]:
        return False
    save(
        row
        | {"verdict": "MEASURED", "title": plan["title"], "part": plan["part"], "time": round(time.time())}
    )
    return True


def combine_book(plan: dict, new: list[Path], state: dict) -> bool:
    files, row = show_games(plan, new, state, CHUNK)
    # The owner, 29 December, during the match: a clear answer ends it early, by the rule all our
    # tests have. Without one it goes on to the last game and the rule of lab/book_test.py.
    answer, _, value = ordered_verdict(files, book_test.GAIN)
    state["now"]["note"] = {"evidence": round(value, 2), "bound": round(sprt.BOUND, 2)}
    print(f"evidence {value:+.2f} {answer}")
    if not answer and row["games"] < plan["max"]:
        return False
    found = book_test.finish(row, list(read_games(files)), answer)
    print(found)
    verdict = "PASSED" if found["keep"] else "FAILED"
    save(row | {"verdict": verdict, "title": plan["title"], "part": "openings", "time": round(time.time())})
    if found["keep"]:
        engine, new_option = frozen(TOOLS / "builds" / "base-5.exe"), [book_test.OPTION]
        promote.passed(
            plan["name"], plan["title"], engine, new_option, row | {"part": "openings"}, new_option
        )
        state.setdefault("passed", {})[plan["name"]] = {"new": new_option, "live": new_option}
    return True


def combine_wide(plan: dict, new: list[Path], state: dict) -> bool:
    files, row = show_games(plan, new, state, CHUNK)
    answer, _, value = ordered_verdict(files, book_test.GAIN)
    state["now"]["note"] = {"evidence": round(value, 2), "bound": round(sprt.BOUND, 2)}
    if not wide_test.over(row, answer):
        return False
    test = wide_test.TESTS[plan["name"]]
    found = wide_test.finish(row, list(read_games(files)), answer, test)
    print(found)
    verdict = "PASSED" if found["keep"] else "FAILED"
    save(row | {"verdict": verdict, "title": plan["title"], "part": "openings", "time": round(time.time())})
    if found["keep"]:
        engine, new_option = frozen(TOOLS / "builds" / "base-5.exe"), [book_test.OPTION, test.option]
        note = row | {"part": "openings"}
        promote.passed(plan["name"], plan["title"], engine, new_option, note, new_option)
        state.setdefault("passed", {})[plan["name"]] = {"new": new_option, "live": new_option}
    return True


def combine_hash(plan: dict, new: list[Path], state: dict) -> bool:
    """True when all games of this size are played."""
    files, row = show_games(plan, new, state, 2)
    if 2 * len(files) < plan["max"]:
        return False
    save(row | {"title": plan["title"], "time": round(time.time())})
    return True


def combine_clock(plan: dict, new: list[Path], state: dict) -> bool:
    """Over when all games are played, a plan is proven or no plan is left."""
    new = [f for f in new if finished(f, 2)]
    if new:
        store_games(plan["name"], new)
    files = saved_games(plan["name"], ROOT / "all-games")
    if not files:
        raise SystemExit("no games arrived")
    base = plan["base"]
    found = clock_test.judge(files, tuple(plan["now"]))
    if not found:
        raise SystemExit("no finished pair of games")
    file = clock_test.FILES[base]
    file.parent.mkdir(parents=True, exist_ok=True)
    write_text(file, json.dumps(found, indent=1))
    rule, kind = (clock_test.proven, "3+0") if base == clock_test.BASES[0] else (clock_test.also, "5+0")
    first = max(found, key=lambda p: found[p]["elo"])
    row = found[first]
    state["now"] = {
        "name": plan["name"],
        "title": plan["title"],
        "games": sum(x["games"] for x in found.values()),
        "most": plan["max"],
        "score": [row["wins"], row["draws"], row["losses"], row["elo"], row["margin"]],
        "note": {"evidence": row["evidence"], "bound": round(sprt.BOUND, 2)},
        "games_a_second": 2 * len(new) / max(1, time.time() - plan["began"]),
    }
    print(json.dumps(found, indent=1))
    if clock_test.chunks(known_chunks(plan["name"]), MACHINES, base) and not rule(row):
        return False
    winner = clock_test.best(found, rule)
    for p, x in found.items():
        verdict = "PASSED" if p == winner else "FAILED" if x["flags"] or x["elo"] < 0 else "UNDECIDED"
        numbers = {k: x[k] for k in ("wins", "draws", "losses", "elo", "margin", "games")}
        name = plan["name"] if p == (winner or first) else f"{plan['name']}_{p}"
        save(
            {
                "match": name,
                **numbers,
                "verdict": verdict,
                "title": f"Clock in {kind}: {x['title']}",
                "part": kind,
                "time": round(time.time()),
            }
        )
    if winner and base != clock_test.BASES[0]:  # both are done: now it may join a version
        x = clock_test.found(clock_test.BASES[0])[winner]
        engine, title = frozen(TOOLS / "builds" / "base-5.exe"), f"Clock in 3+0 and 5+0: {x['title']}"
        promote.passed(plan["name"], title, engine, x["options"], x | {"part": "3+0"})
        state.setdefault("passed", {})[plan["name"]] = {"new": x["options"], "live": None}
    return True


def choose_hash(plan: dict, state: dict) -> None:
    rows = hash_test.results()
    size = hash_test.choose(rows)
    print("the best size:", size, {n: (r["elo"], r["margin"]) for n, r in rows.items()})
    if size == hash_test.TODAY:
        return
    row = {k: v for k, v in rows[size].items() if v != ""}
    numbers = {k: float(row[k]) for k in ("elo", "margin")} | {"games": int(row["games"])}
    title = f"Hash table: {size} MB instead of {hash_test.TODAY}, 3-minute games"
    save(row | {"match": plan["name"], "title": title, "time": round(time.time())})
    new = [f"Hash={size}"]
    promote.passed(plan["name"], title, frozen(TOOLS / "builds" / "base-5.exe"), new, numbers, new)
    state.setdefault("passed", {})[plan["name"]] = {"new": new, "live": new}


def compare(state: dict, row: dict) -> None:
    """GitHub's machines may only replace the laptop if both give the same answer."""
    here = read(LAPTOP)["threads_2"]
    room = (here["margin"] ** 2 + row["margin"] ** 2) ** 0.5
    same = row["verdict"] == here["verdict"] and abs(row["elo"] - here["elo"]) <= room
    state["check"] = {"agrees": same, "laptop": here, "github": {k: row[k] for k in here}}
    if not same:
        state["stopped"] = "GitHub does not agree with the laptop"


def combine_other(plan: dict, new: list[Path], state: dict) -> None:
    from lab import king_defence as king

    kind = plan["kind"]
    if len({f.parent.name for f in new}) < plan["machines"]:
        raise SystemExit("a part is missing")
    if kind == "study":
        lines = [json.loads(x) for f in new for x in f.read_text(encoding="utf-8").splitlines()]
        write_text(king.HOME / "study.jsonl", "".join(json.dumps(x) + "\n" for x in lines))
        king.report(lines)
    elif kind == "labels":
        king.HOME.mkdir(parents=True, exist_ok=True)
        text = b"".join(f.read_bytes() for f in new)
        (king.HOME / "labels.txt.gz").write_bytes(gzip.compress(text))
        print(text.count(b"\n"), "positions with scores")
    elif kind == "tune":
        for f in new:
            shutil.copy(f, king.HOME / f.name)
    elif kind == "full":
        store_games(plan["name"], new)
        print(full.judge(plan["args"][1], new))
    elif kind == "hard":
        print(hard.combine(network_number(plan), new))
    elif kind == "learned":
        for f in new:
            shutil.copy(f, hard.HOME / f.name)
    elif kind == "train":
        home = RESULTS / "network"
        home.mkdir(parents=True, exist_ok=True)
        number = network_number(plan)
        for f in new:
            wide = "-wide" if "--wide" in plan["args"] else ""
            name = f"network{wide}-{number}.nn" if f.suffix == ".nn" else f"worst{wide}-{number}.txt.gz"
            shutil.copy(f, home / name)
    elif kind == "numbers":
        from lab import tuning

        rows = [json.loads(x) for f in new for x in f.read_text(encoding="utf-8").splitlines()]
        print(tuning.learn(int(plan["args"][-1]), rows))
    elif kind == "weekly":
        from lab import weekly

        folder = RESULTS / "weekly"
        folder.mkdir(parents=True, exist_ok=True)
        store_games(plan["name"], new)
        state["weekly_text"] = weekly.judge(plan["args"][0], new, 4)


def combine_rating(plan: dict, new: list[Path]) -> None:
    games = [(int(f.stem.split("_")[1]), g) for f in new if f.suffix == ".pgn" for g in read_games([f])]
    scores = [(level, p) for level, g in games if (p := points_for(g, "A")) is not None]
    if {level for level, _ in scores} != set(rating.LEVELS):
        raise SystemExit("a level is missing")
    store_games(plan["name"], new)
    found = rating.judge(scores) | {"day": today(), "threads": threads_of(plan["a"])}
    write_text(RATING, json.dumps(found, indent=1))


def result_files(plan: dict) -> list[Path]:
    """The result's own file, if this kind of job has one."""
    kind = plan["kind"]
    if kind == "full":
        return [RESULTS / "stockfish" / f"{plan['args'][1]}.json"]
    if kind == "learned":
        return [hard.HOME / f"learned-{network_number(plan)}.log"]
    known = {
        "rating": RATING,
        "final": FINAL,
        "clock": clock_test.FILES.get(plan.get("base")),
        "book": book_test.RESULT,
        "wide": wide_test.TESTS.get(plan["name"], wide_test.WIDE).result,
        "long": LONG_FINAL,
    }
    return [known[kind]] if kind in known else []


def combine_step(plan: dict, folder: Path) -> None:
    """Never raises. A failed test stays in the queue; two failures in a row stop the queue."""
    state = read(STATE)
    name = plan["name"]
    new = sorted((f for f in folder.rglob("*") if f.is_file()), key=lambda f: (f.name, str(f)))
    stamps = [f for f in new if f.name.startswith("stamp_")]
    new = [f for f in new if f not in stamps]
    over, why = False, ""
    try:
        used = {} if plan["kind"] == "nothing" else stamp.together(plan, stamps)
        if plan["kind"] == "nothing":
            state["now"], over = None, True
        elif plan["kind"] == "proof":
            row = summarise(name, [f for f in new if finished(f, CHUNK)])
            state["proved"] = {"time": time.time(), "games": row["games"]}
        elif plan["kind"] in {"sprt", "final"}:
            setups = state.setdefault("setups", {})
            if plan["kind"] == "sprt":  # a test keeps the rules it began with
                keep = ["new", "live", "title", "part", "gain", "max", "tc", "openings", "seed", "a", "b"]
                setups[name] = {k: plan[k] for k in keep}
            else:
                state["final_setup"] = {k: v for k, v in plan.items() if k in final_setup()}
            over = combine_games(plan, new, state)
            if over:
                setups.pop(name, None)
        elif plan["kind"] == "hash":
            over = combine_hash(plan, new, state)
        elif plan["kind"] == "long":
            over = combine_long(plan, new, state)
        elif plan["kind"] == "book":
            over = combine_book(plan, new, state)
        elif plan["kind"] == "wide":
            over = combine_wide(plan, new, state)
        elif plan["kind"] == "weaker":
            over = combine_weaker(plan, new, state)
        elif plan["kind"] == "short":
            over = combine_short(plan, new, state)
        elif plan["kind"] == "clock":
            over = combine_clock(plan, new, state)
        elif plan["kind"] == "choose":
            choose_hash(plan, state)
            over = True
        elif plan["kind"] == "rating":
            combine_rating(plan, new)
            over = True
        else:
            combine_other(plan, new, state)
            over = True
        stamp.write(name, used, result_files(plan))
        if state.get("failures", 0) >= MOST_FAILURES:
            state.pop("stopped", None)  # the new try after a stop worked
        state["failures"] = 0
    except (Exception, SystemExit) as e:
        why = f"{type(e).__name__}: {e}"
        print("FAILED:", why)
        # Nothing is skipped: a test that could not be played stays in the queue.
        state["failures"] = state.get("failures", 0) + 1
        problem = {"time": time.time(), "name": name, "title": plan["title"], "why": why[:200]}
        state["problems"] = [*state.get("problems", []), problem][-20:]
        if state["failures"] >= MOST_FAILURES:
            state["stopped"] = f"{state['failures']} runs in a row failed: {why[:120]}"
    if over:
        state["now"] = None
        if plan["kind"] not in {"final", "long", "rating"}:
            state.setdefault("done", {})[name] = {"time": time.time()}
    left = pending(state)
    state["left"] = len(left)
    state["left_leela"] = sum(j.name.startswith(finals.REASON) for j in left)
    state["next"] = next((j.title for j in left if j.name != (state.get("now") or {}).get("name")), None)
    state["seconds"] = state.get("seconds", 0) + time.time() - plan["began"]
    state["updated"] = time.time()
    CLOUD.mkdir(exist_ok=True)
    write_text(STATE, json.dumps(state, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["plan", "play", "combine"])
    ap.add_argument("where", nargs="?")
    a = ap.parse_args()
    if a.what == "plan":
        plan_step()
        return 0
    plan = json.loads(os.environ["PLAN"])
    if a.what == "play":
        play_step(plan, int(a.where))
    else:
        combine_step(plan, Path(a.where))
    return 0


if __name__ == "__main__":
    sys.exit(main())
