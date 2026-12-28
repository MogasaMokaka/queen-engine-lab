"""Builds the engine in two steps: first a version that counts which code runs most, then the
real one, laid out for that. It plays exactly the same moves, only faster.

python -m lab.build NAME      makes queen-tools/builds/NAME.exe
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from bot.power import lowest_priority, use_cores
from lab.match import ROOT, TOOLS

TARGET = TOOLS / "pgo"
FLAGS = "-C target-cpu=native"


def cargo(flags: str, folder: str) -> str:
    env = {**os.environ, "RUSTFLAGS": f"{FLAGS} {flags}".strip(), "CARGO_TARGET_DIR": str(TARGET / folder)}
    env.setdefault("CARGO_BUILD_JOBS", "2")
    command = ["cargo", "build", "--release", "--features", "pext", "-q", "--bin", "queen-engine"]
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    return str(TARGET / folder / "release" / "queen-engine.exe")


def bench(program: str, depth: int = 12) -> str:
    run = subprocess.run([program, "bench", str(depth)], capture_output=True, text=True, check=True)
    return run.stdout.strip().splitlines()[-1]


def main() -> None:
    lowest_priority()
    use_cores(6, 7)
    root = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True, text=True, check=True)
    profdata = next(Path(root.stdout.strip()).rglob("llvm-profdata.exe"))
    counts = TARGET / "counts"
    shutil.rmtree(counts, ignore_errors=True)
    print("counting:", bench(cargo(f"-Cprofile-generate={counts.as_posix()}", "count"), 14))
    merged = TARGET / "merged.profdata"
    subprocess.run([profdata, "merge", "-o", merged, counts], check=True)
    plain, fast = cargo("", "plain"), cargo(f"-Cprofile-use={merged.as_posix()}", "fast")
    for _ in range(3):
        print("before:", bench(plain), "| after:", bench(fast))
    if bench(plain).split()[0] != bench(fast).split()[0]:
        raise SystemExit("the two versions do not play the same moves")
    shutil.copy(fast, TOOLS / "builds" / f"{sys.argv[1]}.exe")


if __name__ == "__main__":
    main()
