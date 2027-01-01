"""Which engine and which network did a job on GitHub really use? Every job writes it into its
result and stops when it is wrong.

29 December: three checks ran without the network and nobody noticed, because the engine plays on
when it cannot read the file. So the engine itself is asked here, not only its settings.
"""

import csv
import hashlib
import json
import os
import subprocess
from pathlib import Path

from lab.match import RESULTS, TOOLS, frozen
from lab.safe import write_text

BENCH = 860754  # nodes of `bench 12`; also in scripts/cloud-tools.sh
STOCKFISH = "Stockfish 19"
ASK = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP2BPPP/R1BQ1RK1 w - - 0 9"
FILE = RESULTS / "stamps.json"


def digest(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()[:16]


def ask(program: Path, options: dict) -> list[str]:
    lines = ["uci", *[f"setoption name {k} value {v}" for k, v in options.items()]]
    text = "\n".join([*lines, "isready", f"position fen {ASK}", "go depth 8"]) + "\n"
    p = subprocess.Popen([str(program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    p.stdin.write(text)
    p.stdin.flush()
    out = []
    for line in p.stdout:
        out.append(line.strip())
        if line.startswith("bestmove"):
            break
    p.stdin.write("quit\n")
    p.stdin.close()
    p.wait(timeout=30)
    return out


def answer(lines: list[str]) -> str:
    """The last search line without the time."""
    words = [x for x in lines if x.startswith("info depth")][-1].split()
    return " ".join(words[words.index("score") :][:3] + words[words.index("pv") :])


def engine(options: list[str] | dict, program: Path | None = None) -> dict:
    """Asks the engine that will play. Raises if it does not use the network it was given."""
    program = program or frozen(TOOLS / "builds" / "base-5.exe")
    if not isinstance(options, dict):
        options = dict(x.split("=", 1) for x in options)
    given = {k: str(v).lower() if isinstance(v, bool) else v for k, v in options.items()}
    network = Path(str(given.get("Network File", "")))
    if not network.name:
        raise SystemExit("stamp: this engine was given no network")
    if not network.is_file():
        raise SystemExit(f"stamp: {network.name} is not there")
    said = ask(program, given)
    if wrong := [x for x in said if "not loaded" in x or "unknown option" in x]:
        raise SystemExit("stamp: " + "; ".join(wrong))
    same = given | {"Threads": 1}
    without = {k: v for k, v in same.items() if k != "Network File"}
    if answer(ask(program, same)) == answer(ask(program, without)):
        raise SystemExit(f"stamp: {network.name} makes no difference, it is not used")
    run = subprocess.run([str(program), "bench", "12"], capture_output=True, text=True, check=True)
    nodes = int(run.stdout.strip().splitlines()[-1].split()[0])
    if nodes != BENCH:
        raise SystemExit(f"stamp: another engine, bench {nodes} instead of {BENCH}")
    from lab import checkup

    name = next(x for x in said if x.startswith("id name")).removeprefix("id name ")
    out = {"engine": name, "source": checkup.source_id(), "bench": nodes}
    return out | {"network": network.name, "network_id": digest(network)}


def live(options: dict) -> dict:
    """The same for a check of the live version: it must be the network that plays on the laptop."""
    from lab import cloud

    note = cloud.read(cloud.LAPTOP)
    found = engine(options)
    # The newest approved version; the saved number belongs to the network the laptop played with.
    name = Path(cloud.live_options()["Network File"]).name
    same = name == Path(note.get("live_options", {}).get("Network File", "")).name
    wanted = name, note.get("live_network_id") if same else None
    if found["network"] != wanted[0] or wanted[1] and found["network_id"] != wanted[1]:
        raise SystemExit(f"stamp: {found['network']} is not the live network {wanted[0]}")
    return {"live_version": note.get("live_version", "")} | found


def stockfish(sf) -> dict:
    """For checks where only Stockfish thinks."""
    if sf.id.get("name") != STOCKFISH:
        raise SystemExit(f"stamp: {sf.id.get('name')} instead of {STOCKFISH}")
    return {"engine": STOCKFISH, "network": "its own"}


# --- the queue

LIVE = {"full", "hash", "book", "wide", "weekly"}  # one side or both are the live version
OURS_ALONE = {"full", "rating", "weekly"}  # the other side is Stockfish


def sides(plan: dict) -> dict[str, list[str]]:
    """Each engine of ours in this job, with its options."""
    from lab import cloud, promote

    kind, number = plan["kind"], cloud.network_number(plan)
    if "a" in plan:
        return {k: plan[k] for k in "ab" if k == "a" or kind not in OURS_ALONE}
    if kind == "weekly":
        return {"a": [f"{k}={v}" for k, v in cloud.live_options().items()]}
    network = {n: [f"Network File={(RESULTS / 'network' / f'network-{n}.nn').as_posix()}"] for n in range(99)}
    if kind == "learned":
        return {"a": network[number], "b": network[number - 1]}
    if kind in {"data", "hard"} and number > 1:
        return {"a": network[number - 1]}
    return {"a": promote.options_for_tests()} if kind == "numbers" else {}


def part(plan: dict, number: int, out: Path) -> None:
    """On every machine, before anything is played."""
    from lab import cloud

    found = {k: engine(v) for k, v in sides(plan).items()}
    if plan["kind"] in LIVE:
        live(cloud.live_options())
        name = Path(cloud.live_options()["Network File"]).name
        if any(x["network"] != name for x in found.values()):
            raise SystemExit(f"stamp: not the live network {name}")
    write_text(out / f"stamp_{number}.json", json.dumps(found))
    print("STAMP", json.dumps(found), flush=True)


def together(plan: dict, files: list[Path]) -> dict:
    """All machines must have used the same. Raises when one says something else, or nothing."""
    if not plan.get("stamped"):
        return {}  # began before stamps existed
    found = {f.name: json.loads(f.read_text(encoding="utf-8")) for f in files}
    if not found:
        raise SystemExit("stamp: no machine said which engine it used")
    first = next(iter(found.values()))
    if any(x != first for x in found.values()):
        raise SystemExit("stamp: the machines used different engines")
    for key, options in sides(plan).items():
        network = Path(dict(x.split("=", 1) for x in options)["Network File"])
        if (first[key]["network"], first[key]["network_id"]) != (network.name, digest(network)):
            raise SystemExit(f"stamp: side {key} used {first[key]['network']}, not {network.name}")
    return first


def write(name: str, stamp: dict, more: list[Path]) -> None:
    """Into the list of all stamps, the table of matches, and the result's own file."""
    if not stamp:
        return
    known = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    known[name] = stamp | {"run": os.environ.get("GITHUB_RUN_ID", "")}
    write_text(FILE, json.dumps(known, indent=1))
    table = RESULTS / "matches.csv"
    if table.exists():
        from lab.match import save

        with table.open(encoding="utf-8", newline="") as f:
            row = next((r for r in csv.DictReader(f) if r["match"] == name), None)
        if row:
            save(row | {f"{s}_{k}": x[k] for s, x in stamp.items() for k in ("source", "network")})
    for file in more:
        if file.exists():
            result = json.loads(file.read_text(encoding="utf-8"))
            write_text(file, json.dumps(result | {"played_by": stamp}, indent=1))
