"""A short practice run of the whole queue: every job once, with tiny numbers.

python -m lab.practice FOLDER [--only NAME]

Everything goes into FOLDER; no result, no version and no message comes out of it.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    if not a.only:
        shutil.rmtree(a.folder / "results", ignore_errors=True)
        shutil.rmtree(a.folder / "work", ignore_errors=True)
    a.folder.mkdir(parents=True, exist_ok=True)
    os.environ |= {"QUEEN_PRACTICE": str(a.folder), "QUEEN_DRY_RUN": "1", "PYTHONIOENCODING": "utf-8"}

    from bot.power import lowest_priority, use_cores
    from lab import jobs

    lowest_priority()
    use_cores(6, 7)
    bad = 0
    for job in jobs.JOBS:
        if not job.name.startswith(a.only) or job.name.endswith("_3"):
            continue  # the third network round is the second one again
        begun = time.monotonic()
        command = [sys.executable, "-m", job.module, *job.args, "--concurrency", "2"]
        run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        bad += run.returncode != 0
        print(
            f"{'OK  ' if run.returncode == 0 else 'FAIL'} {time.monotonic() - begun:5.0f} s  {job.name}",
            flush=True,
        )
        if run.returncode:
            print((run.stdout + run.stderr)[-1500:], flush=True)
    print(f"{bad} jobs failed" if bad else "every job works")
    return bad


if __name__ == "__main__":
    sys.exit(main())
