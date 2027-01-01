"""Copies this repository to the public one: files only, without the old history.

python -m lab.publish "What changed"      checks every file first, then commits and pushes

Refuses what lab/guard.py refuses; that one looks again before every push.
"""

import os
import subprocess
import sys

from bot.github import HERE
from bot.settings import ROOT
from lab.guard import KEPT_PRIVATE, problems, unknown

AUTHOR, MAIL = "MogasaMokaka", "100761623+MogasaMokaka@users.noreply.github.com"


def git(*args: str, where=None) -> str:
    env = {**os.environ, "TZ": "UTC"}
    run = subprocess.run(
        ["git", "-C", str(where or HERE), *args], capture_output=True, text=True, env=env, check=True
    )
    return run.stdout


def main() -> int:
    names = [
        n for n in git("ls-files", where=ROOT).splitlines() if not n.startswith(("cloud/", *KEPT_PRIVATE))
    ]
    files = {n: (ROOT / n).read_bytes() for n in names}
    if found := problems(files) + unknown(names):
        print("NOT published:", *found, sep="\n")
        return 1
    if (HERE / ".git" / "refs" / "remotes" / "origin").exists():
        git("pull", "-q", "--rebase", "--autostash")
    for old in git("ls-files").splitlines():
        if old not in files and not old.startswith("cloud/"):
            (HERE / old).unlink()
    for n, data in files.items():
        (HERE / n).parent.mkdir(parents=True, exist_ok=True)
        (HERE / n).write_bytes(data)
    git("config", "core.hooksPath", (ROOT / "scripts" / "hooks").as_posix())
    git("config", "user.name", AUTHOR)
    git("config", "user.email", MAIL)
    git("add", "-A")
    if not git("status", "--porcelain"):
        print("nothing new")
        return 0
    everything = {n: (HERE / n).read_bytes() for n in git("ls-files").splitlines() if (HERE / n).exists()}
    if found := problems(everything):
        print("NOT published:", *found, sep="\n")
        return 1
    git("commit", "-qm", sys.argv[1])
    print(f"{len(everything)} files checked and committed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
