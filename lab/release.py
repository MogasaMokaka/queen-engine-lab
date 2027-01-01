"""Put a tested engine version live, between two games.

python -m lab.release --name 2 --gain 45 --title "Better use of the clock" --why "..."
    builds this source for this laptop, checks it, keeps it as live/v2.exe and asks the
    bot to change over after its current game
python -m lab.release --back
    the same with the version that was live before

Refuses when the source has changes that are not committed.
"""

import argparse
import os
import shutil
import subprocess
import sys

import chess
import chess.engine

from bot.settings import LIVE, ROOT
from bot.store import Store


def build() -> str:
    env = {
        **os.environ,
        "RUSTFLAGS": "-C target-cpu=native",
        "CARGO_TARGET_DIR": str(ROOT / "target-native"),
        "CARGO_BUILD_JOBS": "2",
        "PATH": os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ["PATH"],
    }
    cargo = os.path.expanduser("~/.cargo/bin/cargo.exe")  # Windows ignores the PATH given to a child here
    command = [cargo, "build", "--release", "--features", "pext", "--quiet"]
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    return str(ROOT / "target-native" / "release" / "queen-engine.exe")


def complaints(path: str, options: dict) -> list[str]:
    """What the engine says about options it does not know and files it cannot read. It would
    play on without them, so without this look a new version could be weaker than its test."""
    asked = ["uci", *[f"setoption name {k} value {v}" for k, v in options.items()], "isready", "quit"]
    text = "\n".join(asked) + "\n"
    run = subprocess.run([path], input=text, capture_output=True, text=True, timeout=60, check=True)
    return [x for x in run.stdout.splitlines() if "not loaded" in x or "unknown option" in x]


def try_out(path: str, options: dict | None = None) -> None:
    """A short game against itself with real clocks. Any illegal move or crash raises."""
    if wrong := complaints(path, options or {}):
        raise RuntimeError("; ".join(wrong))
    with chess.engine.SimpleEngine.popen_uci(path) as engine:
        engine.configure({"QueenStyle": 0, "OwnBook": False, "Move Overhead": 20, **(options or {})})
        board, clocks = chess.Board(), {True: 4.0, False: 4.0}
        while not board.is_game_over(claim_draw=True) and board.ply() < 200:
            limit = chess.engine.Limit(white_clock=clocks[True], black_clock=clocks[False])
            begun = engine.protocol.loop.time()
            move = engine.play(board, limit).move
            clocks[board.turn] -= engine.protocol.loop.time() - begun
            if clocks[board.turn] <= 0:
                raise RuntimeError("lost on time in the trial game")
            board.push(move)
    print(f"trial game: {board.ply()} half moves, clocks left {clocks[True]:.1f} and {clocks[False]:.1f} s")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name")
    ap.add_argument("--gain", type=int, default=0, help="Elo over the version before")
    ap.add_argument("--title", default="")
    ap.add_argument("--why", default="")
    ap.add_argument("--back", action="store_true")
    a = ap.parse_args()
    store = Store()
    if a.back:
        old = store.get("previous_version")
        if not old:
            print("There is no earlier version to go back to.")
            return 1
        note = {**old, "why": "Going back to the version before."}
    else:
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "src"], cwd=ROOT, capture_output=True, text=True
        )
        if dirty.stdout.strip():
            print("The engine source has changes that are not committed.")
            return 1
        target = LIVE / f"v{a.name}.exe"
        if target.exists():
            print(f"{target.name} exists already; versions are never overwritten.")
            return 1
        built = build()
        try_out(built)
        shutil.copy(built, target)
        total = store.get("version", {}).get("gain", 0) + a.gain
        note = {"file": target.name, "name": a.name, "gain": total, "title": f"version {a.name}, {a.title}"}
        note["why"] = f"{a.why}\nTotal gained so far: {total:+} Elo"
    store.set("next_engine", note)
    store.set("restart_client", True)
    print(f"{note['file']} goes live after the current game.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
