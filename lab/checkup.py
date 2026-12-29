"""Is the program that would go live healthy, and is it the one that was tested?

python -m lab.checkup --build    builds the engine from the source of now, then checks it
python -m lab.checkup            only checks what would go live now

Looks at the program itself, with the options and the network it would play with: every option
known and the network read, move counts (perft), tactics, speed, and 20 fast games without a
crash or a loss on time. The answer is kept in lab/results/checkup.json together with what was
checked. A release needs a good answer for exactly the same program, options and network.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine

from bot.settings import LIVE, ROOT
from bot.store import Store
from lab import promote, table_check
from lab.jobs import BASE
from lab.match import RESULTS, engine_args, openings, play_chunk
from lab.release import complaints, try_out
from lab.safe import write_text
from lab.stats import points_for, read_games

NOTE = RESULTS / "checkup.json"
SAME_MOVES = 860754  # positions in the fixed search with every new idea off
MOST_PERFT = 200_000_000
SLOWEST, SLOWEST_NETWORK = 0.90, 0.60  # of the live version's speed; of our own without the network
BAD = ("loses on time", "disconnect", "illegal", "stall", "crash")


def source_id() -> str:
    """The engine's source as one short text, the same on Windows and on GitHub."""
    files = [ROOT / "Cargo.toml", ROOT / "Cargo.lock"]
    files += [
        p
        for p in (ROOT / "src").rglob("*")
        if p.is_file() and not {"bin", "training"} & set(p.relative_to(ROOT).parts)
    ]
    whole = hashlib.sha256()
    for p in sorted(files, key=lambda p: p.relative_to(ROOT).as_posix()):
        whole.update(p.relative_to(ROOT).as_posix().encode() + b"\0")
        whole.update(p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return whole.hexdigest()[:16]


def checks_id() -> str:
    """Another answer is needed when the checks themselves change."""
    files = [Path(__file__), *(ROOT / "tests" / x for x in ("engine.rs", "perft.rs", "data/short_mates.txt"))]
    text = b"".join(p.read_bytes().replace(b"\r\n", b"\n") for p in files)
    return hashlib.sha256(text).hexdigest()[:16]


def network_id(options: dict) -> str:
    file = options.get("Network File")
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()[:16] if file else ""


def identity(state: dict) -> dict:
    """What would go live: program, source, network and options, whatever the folders are called."""
    options = dict(state["live_options"])
    if "Threads" in options:
        options["Threads"] = min(options["Threads"], promote.live_threads())
    built = state.get("built") or {}
    program = str(state.get("program", ""))
    return {
        "program": Path(program).name,
        "source": built.get("source", "") if built.get("program") == program else "",
        "network": network_id(options),
        "options": {k: v for k, v in options.items() if k not in {"Network File", "Syzygy Path"}},
    }


def ask(program: str, *lines: str, seconds: int = 120) -> str:
    text = "\n".join([*lines, "quit"]) + "\n"
    run = subprocess.run([program], input=text, capture_output=True, text=True, timeout=seconds, check=True)
    return run.stdout


def perft(program: str) -> str:
    """The published numbers of tests/perft.rs, asked of the program itself."""
    text = (ROOT / "tests" / "perft.rs").read_text(encoding="utf-8")
    found = re.findall(r'check\(\s*"([^"]+)",\s*&\[(.*?)\],?\s*\)', text, re.S)
    if len(found) < 6:
        raise RuntimeError("the perft positions were not found")
    for fen, table in found:
        pairs = [(int(d), int(n)) for d, n in re.findall(r"\((\d+), (\d+)\)", table)]
        depth, wanted = max(p for p in pairs if p[1] <= MOST_PERFT)
        got = re.search(r"Nodes searched: (\d+)", ask(program, f"position fen {fen}", f"go perft {depth}"))
        if not got or int(got[1]) != wanted:
            raise RuntimeError(f"perft {depth} of {fen}: {got and got[1]} instead of {wanted}")
    return f"{len(found)} positions right"


def mates_on_the_board(engine: chess.engine.SimpleEngine, board: chess.Board, moves: int) -> bool:
    """Seeing the mate is not enough, it has to be played too."""
    game = object()
    for _ in range(2 * moves - 1):
        board.push(engine.play(board, chess.engine.Limit(time=0.3), game=game).move)
        if board.is_game_over():
            break
    return board.is_checkmate()


def tactics(program: str, options: dict) -> str:
    """The positions of tests/engine.rs and tests/data/short_mates.txt, with everything on that
    will be on in live games. Every mate must be announced with the right number of moves."""
    text = (ROOT / "tests" / "engine.rs").read_text(encoding="utf-8")
    mates = re.findall(r'mates_in\(\s*"([^"]+)",\s*(\d+),?\s*\)', text)
    moves = re.findall(r'finds\(\s*"([^"]+)",\s*"(\w+)",?\s*\)', text)
    short = (ROOT / "tests" / "data" / "short_mates.txt").read_text(encoding="utf-8").splitlines()
    short = [x.split(";") for x in short if x and not x.startswith("#")]
    if len(mates) < 6 or len(moves) < 6 or len(short) < 27:
        raise RuntimeError("the tactical positions were not found")
    wrong = []
    with chess.engine.SimpleEngine.popen_uci(program, timeout=60) as engine:
        engine.configure({"QueenStyle": 0, "OwnBook": False, **options})
        for fen, n in [*mates, *short]:
            info = engine.analyse(chess.Board(fen), chess.engine.Limit(time=3), game=object())
            if info["score"].relative.mate() != int(n):
                wrong.append(f"mate in {n} not seen: {fen}")
        for fen, n in short:
            if not mates_on_the_board(engine, chess.Board(fen), int(n)):
                wrong.append(f"mate in {n} not played: {fen}")
        for fen, move in moves:
            got = engine.play(chess.Board(fen), chess.engine.Limit(time=3), game=object()).move
            if got.uci() != move:
                wrong.append(f"{got} instead of {move}: {fen}")
    if wrong:
        raise RuntimeError(f"{len(wrong)} wrong: " + "; ".join(wrong))
    return f"{len(mates)} + {len(short)} mates and {len(moves)} tactics solved"


# Won with 3 to 6 pieces, White or Black. The engine plays both sides, with its real clock habits.
WON = (
    "8/8/3k4/8/8/2Q1K3/8/8 w - - 0 1",
    "8/8/3k4/8/8/2R1K3/8/8 w - - 0 1",
    "8/8/3k4/8/8/2B1KB2/8/8 w - - 0 1",
    "8/8/3k4/8/8/2B1KN2/8/8 w - - 0 1",
    "8/8/4k3/8/8/4K3/4P3/8 w - - 0 1",
    "8/8/8/3qk3/8/8/3R4/3K4 b - - 0 1",
    "1K6/1P1k4/8/8/8/8/r7/2R5 w - - 0 1",
    "8/8/8/4k3/8/8/PPP5/2K5 w - - 0 1",
    "8/5pk1/8/8/8/1Q6/5PK1/8 w - - 0 1",
    "4k3/8/8/8/8/8/3RPP2/4K3 w - - 0 1",
)


def endgames(program: str, options: dict) -> str:
    """Won endgames must end in mate: no going round in circles, no draw."""
    most = 0
    with chess.engine.SimpleEngine.popen_uci(program, timeout=60) as engine:
        engine.configure({"QueenStyle": 0, "OwnBook": False, **options})
        for fen in WON:
            board, game = chess.Board(fen), object()
            if not board.is_valid():
                raise RuntimeError(f"impossible position in the list: {fen}")
            while not board.is_game_over(claim_draw=True) and board.ply() < 240:
                board.push(engine.play(board, chess.engine.Limit(time=0.05), game=game).move)
            winner = chess.WHITE if " w " in fen else chess.BLACK
            if not board.is_checkmate() or board.turn == winner:
                raise RuntimeError(f"not won: {fen}, {board.result(claim_draw=True)} after {board.ply()}")
            most = max(most, board.ply())
    return f"{len(WON)} won endgames all ended in mate, the longest after {most // 2 + 1} moves"


def speed(program: str, options: dict, live: Path) -> str:
    """By turns, so that warmth and other programs slow all of them alike."""

    def bench(path: str, *more: str) -> tuple[int, int]:
        run = subprocess.run([path, "bench", *more], capture_output=True, text=True, timeout=120, check=True)
        nodes, nps = re.search(r"(\d+) nodes (\d+) nps", run.stdout).groups()
        return int(nodes), int(nps)

    if (nodes := bench(program, "12")[0]) != SAME_MOVES:
        raise RuntimeError(f"plays other moves than before: {nodes} instead of {SAME_MOVES}")
    file, best = options.get("Network File"), {"new": 0, "live": 0, "network": 0}
    for _ in range(3):
        best["new"] = max(best["new"], bench(program, "14")[1])
        best["live"] = max(best["live"], bench(str(live), "14")[1])
        if file:
            best["network"] = max(best["network"], bench(program, "14", str(file))[1])
    text = ", ".join(f"{k} {v / 1e6:.2f}" for k, v in best.items() if v) + " million positions/s"
    if best["new"] < SLOWEST * best["live"] or (file and best["network"] < SLOWEST_NETWORK * best["new"]):
        raise RuntimeError(f"too slow: {text}")
    return text


def games(program: str, options: dict, live: Path, live_options: dict) -> str:
    """20 fast games against the live version, with as many threads as the live bot uses."""
    folder = RESULTS / "pgn" / f"V_checkup_{time.strftime('%m%d_%H%M%S')}"
    folder.mkdir(parents=True)
    plain = {"QueenStyle": 0, "OwnBook": "false"}

    def side(name: str, path: Path, more: dict) -> list[str]:
        return engine_args(name, path, [f"{k}={v}" for k, v in {**plain, **more, "Hash": 64}.items()])

    sides = side("A", Path(program), options) + side("B", live, live_options)
    fens = openings(10, int(time.time()) % 10_000, "varied.epd")
    files = [folder / f"chunk_{i:04}.pgn" for i in range(2)]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda i: play_chunk(files[i], fens[i * 5 : i * 5 + 5], sides, "3+0.03"), range(2)))
    said = "\n".join(p.with_suffix(".log").read_text(encoding="utf-8") for p in files)
    bad = [x.strip() for x in said.splitlines() if any(b in x.lower() for b in BAD)]
    # fastchess names the side: "A" is the new version.
    ours = [x for x in bad if not re.search(r"\bB\b", x) or re.search(r"\bA\b (loses|disc|made|stall)", x)]
    points = [points_for(g, "A") for g in read_games(files)]
    if ours:
        raise RuntimeError(f"{len(ours)} bad endings, first: {ours[0][:120]}")
    if len(points) != 20 or None in points:
        raise RuntimeError(f"only {len(points)} of 20 games were finished")
    return f"20 games, no crash, no loss on time, {sum(points):g} points" + (
        f" (the old version had {len(bad)} bad endings)" if bad else ""
    )


def run(state: dict) -> dict:
    """Every check, one after the other; the first failure ends it."""
    what, store = identity(state), Store()
    live = LIVE / store.get("engine", "queen-engine.exe")
    live_options = store.get("engine_options") or {}
    store.close()
    program = str(state["program"])
    options = dict(state["live_options"]) | {k: v for k, v in what["options"].items() if k == "Threads"}

    def loads() -> str:
        if not what["source"]:
            raise RuntimeError("this program was not built from the known source")
        if wrong := complaints(program, {**options, "Hash": 64}):
            raise RuntimeError("; ".join(wrong))
        return f"every option known, network {what['network'] or 'none'}"

    def trial() -> str:
        try_out(program, {"Hash": 128, **options})  # with the hash table it will really have
        return "one game against itself"

    def tables() -> str:
        folders = options.get("Syzygy Path")
        if not folders:
            return "not used"
        traps, wrong = table_check.compare(program, folders)
        if wrong or traps < 10:
            raise RuntimeError(f"{len(wrong)} mistakes, {traps} traps: {'; '.join(wrong[:3])}")
        return f"{table_check.POSITIONS} positions as an independent reader sees them, {traps} traps avoided"

    steps = {
        "network and options": loads,
        "perft": lambda: perft(program),
        "tactics": lambda: tactics(program, {**options, "Hash": 64}),
        "endgame tables": tables,
        "won endgames": lambda: endgames(program, {**options, "Hash": 64}),
        "speed": lambda: speed(program, options, live),
        "trial game": trial,
        "20 fast games": lambda: games(program, options, live, live_options),
    }
    note = {"what": what, "checks": checks_id(), "time": time.time(), "results": {}, "ok": False, "why": ""}
    for name, step in steps.items():
        try:
            note["results"][name] = "PASS: " + step()
        except Exception as e:  # any failure keeps the old version live
            note["results"][name] = f"FAIL: {e}"
            note["why"] = f"{name}: {e}"
        print(name, "-", note["results"][name], flush=True)
        if note["why"]:
            break
    note["ok"] = not note["why"]
    write_text(NOTE, json.dumps(note, indent=1))
    return note


def problem(state: dict) -> str:
    """Empty when exactly this version has passed. Checks it now if it was not checked yet."""
    note = json.loads(NOTE.read_text(encoding="utf-8")) if NOTE.exists() else {}
    if note.get("checks") != checks_id() or note.get("what") != identity(state) or not note.get("ok"):
        note = run(state)
    return note["why"]


def build() -> None:
    """Source first: if it changes during the build, the names no longer fit and nothing goes live."""
    source = source_id()
    subprocess.run([sys.executable, "-m", "lab.build", Path(BASE).stem], cwd=ROOT, check=True)
    if source != source_id():
        raise SystemExit("the source changed during the build")
    promote.rebuilt(Path(promote.read()["program"]), source)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    a = ap.parse_args()
    if not shutil.which("cargo"):
        import os

        os.environ["PATH"] = str(Path.home() / ".cargo" / "bin") + os.pathsep + os.environ["PATH"]
    if a.build:
        build()
    note = run(promote.read())
    if not note["ok"]:
        store = Store()
        store.alert(f"job:checkup-{time.time():.0f}", f"⚠️ The new version failed a check: {note['why']}")
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
