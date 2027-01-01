"""The laboratory's own match queue on GitHub, apart from the normal one (lab/cloud.py).

python -m laboratory.matches plan               which match comes next
python -m laboratory.matches play PART          one machine plays its part, results in out/
python -m laboratory.matches combine FOLDER     all parts together: verdict and the three report lines
python -m laboratory.matches report             only the three lines again

It uses only the two machines that the normal queue leaves free, so the normal matches come first. Side A
is the laboratory's engine with one thing switched on, side B the live engine with the same settings, both
as the newest approved version plays. Notes: cloud/laboratory/ on the branch "laboratory", nowhere else.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from lab import sprt
from lab.match import CHUNK, ROOT, TOOLS, engine_args, finished, openings, play_chunk
from lab.safe import write_text
from lab.stats import elo_from_pairs, points_for, read_games
from laboratory import ideas

HOME = ROOT / "cloud" / "laboratory"
STATE, REPORT, KAGGLE = HOME / "state.json", HOME / "report.json", HOME / "kaggle.json"
NETWORKS = HOME / "networks" / "endgame.json"
OUT, NETS = ROOT / "out", TOOLS / "networks"
LIVE = Path(os.environ.get("LIVE_ENGINE_FOLDER", ROOT / "live"))  # a copy of the branch main
RAW = "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/"
MACHINES = 2  # GitHub allows 20 at once; the normal queue uses 18
LEARNING = (22, 23, 0, 1, 2, 3)  # hours (UTC) of the nightly learning, which needs a machine: one less
MINUTES = 30  # of play in one run, so that nothing else waits long
PLAIN = ["QueenStyle=0", "OwnBook=false"]
FILES = ("Network File", "Second Network File", "Endgame Network File")
CHECK_FEN = "8/5pk1/6p1/1p1R3p/1P2r2P/6P1/5PK1/8 b - - 4 40"


def read(path: Path, other=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else (other or {})


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, json.dumps(data, indent=1) + "\n")


def record(name: str) -> Path:
    return HOME / "matches" / f"{name}.json"


def results() -> dict[str, dict]:
    """Every match of the laboratory that is over."""
    folder = HOME / "matches"
    every = {f.stem: read(f) for f in sorted(folder.glob("*.json"))} if folder.exists() else {}
    return {n: r["result"] for n, r in every.items() if "result" in r}


# --- what to play


def approved() -> dict:
    """The newest approved version's settings, asked from the live code itself. Endgame tables are left
    out on both sides: the phone has none."""
    code = (
        "import json; from lab import auto_manifest as m; "
        "print(json.dumps([m.approved_entry().get('version'), m.test_base()]))"
    )
    env = {**os.environ, "QUEEN_RESULTS": str(LIVE / "cloud" / "results"), "PYTHONPATH": str(LIVE)}
    run = subprocess.run([sys.executable, "-c", code], cwd=LIVE, env=env, capture_output=True, text=True)
    if run.returncode:
        raise SystemExit("the approved version is not known: " + run.stderr[-500:])
    version, options = json.loads(run.stdout.strip().splitlines()[-1])
    options.pop("Syzygy Path", None)
    if "Network File" not in options:
        raise SystemExit("the approved version has no network")
    options["Network File"] = Path(options["Network File"]).name
    return {"version": str(version), "options": [f"{k}={v}" for k, v in options.items()]}


def next_plan(state: dict, live: dict, when: datetime) -> dict | None:
    """One match. The idea that waited longest goes first, so that none stands still."""
    done, nets = results(), read(NETWORKS)
    found = [(i, ideas.next_match(i, state["ideas"], done, nets)) for i in ("A", "B")]
    found = [(i, m) for i, m in found if m]
    if not found:
        return None
    idea, match = min(found, key=lambda x: state["played"].get(x[0], 0))
    notes = read(record(match["name"])) or {"match": match, "live": live, "chunks": {}}
    return make_plan(idea, notes, when)


def make_plan(idea: str, notes: dict, when: datetime) -> dict | None:
    """A match keeps the rules and the opponent it began with."""
    match, same = notes["match"], [f"Threads={notes['match']['threads']}", f"Hash={notes['match']['hash']}"]
    both = [*PLAIN, *notes["live"]["options"], *same]
    machines = 1 if when.hour in LEARNING else MACHINES
    at_once = 3 if match["threads"] == 1 else 1
    left = [i for i in range(match["max"] // CHUNK) if str(i) not in notes["chunks"]]
    # Without the results so far: they stay on the branch, and a plan must fit into one setting of GitHub.
    short = {k: notes[k] for k in ("match", "live")}
    plan = {"idea": idea, "notes": short, "a": [*both, *match["new"]], "b": both, "at_once": at_once}
    return plan | {"machines": machines, "chunks": left[: machines * at_once * 12], "began": time.time()}


def plan_step() -> None:
    state = read(STATE, {"ideas": {}, "played": {}})
    if os.environ.get("MODE") == "proof":
        plan = proof_plan()
    else:
        before = json.dumps(state)
        plan = next_plan(state, approved(), datetime.now(UTC))
        if json.dumps(state) != before or not plan:
            report(state)
            save(STATE, state)  # kept when the match is saved; without a match nothing is lost either
    lines = {
        "go": "true" if plan else "false",
        "plan": json.dumps(plan or {}),
        "parts": json.dumps(list(range(plan["machines"])) if plan else []),
    }
    if target := os.environ.get("GITHUB_OUTPUT"):
        with open(target, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in lines.items())
    print(lines["go"], plan and plan["notes"]["match"])


def proof_plan() -> dict:
    """A few games with everything switched on. They are kept apart and count for nothing."""
    net = (read(NETWORKS).get("proof") or [{}])[0].get("file") or ideas.SECOND[1]
    new = [f"Second Network File={ideas.SECOND[0]}", f"Endgame Network File={net}", "Endgame Pieces=17"]
    rules = {**ideas.PROOF, "threads": 4, "hash": 64}
    match = ideas.match("L_proof", "proof: everything on", rules, new)
    plan = make_plan("proof", {"match": match, "live": approved(), "chunks": {}}, datetime.now(UTC))
    return plan | {"machines": 2}


# --- one machine


def near(options: list[str]) -> list[str]:
    """Fetches the networks from the public repository. The list comes back with their places here."""
    out = []
    for x in options:
        name, _, value = x.partition("=")
        if name in FILES:
            place = NETS / value
            if not place.exists():
                ours = value.startswith("endgame-")
                where = "laboratory/cloud/laboratory/networks/" if ours else "main/cloud/results/network/"
                NETS.mkdir(parents=True, exist_ok=True)
                with urllib.request.urlopen(RAW + where + value, timeout=120) as r:
                    place.write_bytes(r.read())
            x = f"{name}={place.as_posix()}"
        out.append(x)
    return out


def answers(engine: Path, options: list[str]) -> None:
    """A missing file or an unknown setting would silently test the engine against itself."""
    lines = [f"setoption name {n} value {v}" for n, _, v in (x.partition("=") for x in options)]
    lines += ["isready", f"position fen {CHECK_FEN}", "go depth 6"]
    with subprocess.Popen(
        [str(engine)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
    ) as p:
        assert p.stdin and p.stdout
        p.stdin.write("\n".join(lines) + "\n")
        p.stdin.flush()
        said = []
        for line in p.stdout:
            said.append(line)
            if line.startswith("bestmove"):
                break
        p.stdin.write("quit\n")
        p.stdin.close()
    text = "".join(said)
    if "bestmove" not in text or "not loaded" in text or "unknown option" in text:
        raise SystemExit(f"{engine.name} does not take these settings:\n{text[-1000:]}")


def play_step(plan: dict, part: int) -> None:
    OUT.mkdir(exist_ok=True)
    new, live = TOOLS / "builds" / "laboratory.exe", TOOLS / "builds" / "live.exe"
    a, b, match = near(plan["a"]), near(plan["b"]), plan["notes"]["match"]
    answers(new, a)
    answers(live, b)
    sides = engine_args("A", new, a) + engine_args("B", live, b)
    if "a_nodes" in match:
        sides = sprt.with_nodes(sides, match["a_nodes"], match["b_nodes"])
    # Every match has openings of its own: what was chosen with some games is proven with others.
    seed = 1000 + sum(map(ord, match["name"]))
    fens, half = openings(match["max"] // 2, seed, "varied.epd"), CHUNK // 2
    until = time.time() + 60 * MINUTES

    def play(i: int) -> None:
        if time.time() < until:
            play_chunk(OUT / f"chunk_{i:04}.pgn", fens[i * half : (i + 1) * half], sides, match["tc"])

    with ThreadPoolExecutor(plan["at_once"]) as pool:
        list(pool.map(play, plan["chunks"][part :: plan["machines"]]))
    for f in OUT.iterdir():
        if f.suffix not in {".pgn", ".log"}:
            f.unlink()


# --- all parts together


def count(pgn: Path) -> dict:
    """What is kept of ten games: pairs by points, wins, draws and losses, and who broke down."""
    wdl, broken = [0, 0, 0], [0, 0]
    for game in read_games([pgn]):
        points = points_for(game, "A")
        if points is None:
            continue
        wdl[{1.0: 0, 0.5: 1, 0.0: 2}[points]] += 1
        if game.headers.get("Termination", "normal") not in {"normal", "adjudication"}:
            broken[0 if points == 0.0 else 1] += 1
    return {"pairs": sprt.pair_counts(pgn), "wdl": wdl, "broken": broken}


def totals(chunks: dict[str, dict]) -> dict:
    """In the order the games were planned: that decides a match that may end early."""
    rows = [chunks[k] for k in sorted(chunks, key=int)]
    pairs = [sum(r["pairs"][i] for r in rows) for i in range(5)]
    score = elo_from_pairs([(i / 4, i / 4) for i, n in enumerate(pairs) for _ in range(n)])
    out = {"games": 2 * sum(pairs), "elo": round(score.elo, 1), "margin": round(score.margin, 1)}
    out |= {k: sum(r["wdl"][i] for r in rows) for i, k in enumerate(("wins", "draws", "losses"))}
    return out | {"broken": [sum(r["broken"][i] for r in rows) for i in (0, 1)]}


def verdict(match: dict, chunks: dict[str, dict]) -> dict | None:
    """None: more games are needed."""
    score, whole = totals(chunks), len(chunks) * CHUNK >= match["max"]
    ours, theirs = score["broken"]
    if ours > theirs + 5 and ours > score["games"] / 100:
        return score | {"verdict": "BROKEN", "won": False}
    if match["rule"] == "sprt":
        seen = [0] * 5
        for k in sorted(chunks, key=int):
            seen = [x + y for x, y in zip(seen, chunks[k]["pairs"], strict=True)]
            value = sprt.evidence(seen, *match["gain"])
            if abs(value) >= sprt.BOUND:
                word = "PASSED" if value > 0 else "FAILED"
                return score | {"verdict": word, "won": value > 0}
        return score | {"verdict": "UNDECIDED", "won": False} if whole else None
    if not whole:
        return None
    limit = -score["margin"] if match["rule"] == "not worse" else score["margin"]
    won = score["elo"] >= limit if match["rule"] == "not worse" else score["elo"] > limit
    word = "CHOICE" if match["rule"] == "choice" else "PASSED" if won else "FAILED"
    return score | {"verdict": word, "won": won}


def combine_step(plan: dict, folder: Path) -> None:
    name = plan["notes"]["match"]["name"]
    file = HOME / "proof.json" if plan["idea"] == "proof" else record(name)
    notes = (read(file) if plan["idea"] != "proof" else None) or plan["notes"] | {"chunks": {}}
    new = {str(int(f.stem.split("_")[1])): count(f) for f in folder.rglob("*.pgn") if finished(f, CHUNK)}
    if not new:
        raise SystemExit("no games arrived")
    notes["chunks"] |= new
    notes["now"] = totals(notes["chunks"])
    if result := verdict(notes["match"], notes["chunks"]):
        notes["result"] = result | {"time": round(time.time()), "version": notes["live"]["version"]}
    save(file, notes)
    print(name, notes["now"], notes.get("result", {}).get("verdict", "goes on"))
    if plan["idea"] == "proof":
        return
    state = read(STATE, {"ideas": {}, "played": {}})
    state["played"][plan["idea"]] = time.time()
    done, nets = results(), read(NETWORKS)
    for idea in ("A", "B"):
        ideas.next_match(idea, state["ideas"], done, nets)
    report(state)
    save(STATE, state)


# --- three lines for the Monday report


def about(idea: str, state: dict) -> str:
    s, title = state["ideas"].get(idea) or {"state": "open", "attempt": 1, "failed": []}, ideas.TITLES[idea]
    if s["state"] == "won":
        return f"{title}: WON all matches, waits for you"
    if s["state"] == "closed":
        return f"{title}: closed after {len(s['failed'])} failed attempts"
    start = f"{title}: attempt {s['attempt']} of {ideas.MOST_ATTEMPTS}, "
    match = ideas.next_match(idea, {idea: json.loads(json.dumps(s))}, results(), read(NETWORKS))
    if not match:
        return start + (read(KAGGLE).get("text") or "waits for its networks")
    now = read(record(match["name"])).get("now")
    score = f" {now['elo']:+.1f} ± {now['margin']:.1f} after {now['games']} games" if now else " begins"
    return start + match["title"] + score


def report(state: dict) -> None:
    hours = read(KAGGLE).get("hours", 0)
    lines = [f"🔬 Lab A, {about('A', state)}", f"🔬 Lab B, {about('B', state)}"]
    lines.append(
        f"🔬 Lab C, threats as inputs: a plan for March. Kaggle: {hours:.1f} of at most 15 h this week"
    )
    save(REPORT, {"lines": lines, "updated": round(time.time())})


def main() -> int:
    what, *more = sys.argv[1:]
    if what == "plan":
        plan_step()
    elif what == "play":
        play_step(json.loads(os.environ["PLAN"]), int(more[0]))
    elif what == "report":
        report(read(STATE, {"ideas": {}, "played": {}}))
    else:
        combine_step(json.loads(os.environ["PLAN"]), Path(more[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
