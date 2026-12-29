"""Copies this repository to the public one: files only, without the old history.

python -m lab.publish "What changed"      checks every file first, then commits and pushes

Refuses if any file holds a value from .env, an e-mail address or a user folder.
"""

import os
import re
import subprocess
import sys

from bot.github import HERE
from bot.settings import ROOT, read_env

AUTHOR, MAIL = "MogasaMokaka", "100761623+MogasaMokaka@users.noreply.github.com"
BAD = {
    "a Lichess token": rb"lip_[A-Za-z0-9]{12,}",
    "a Telegram token": rb"\b\d{8,10}:[A-Za-z0-9_-]{30,}",
    "a GitHub token": rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9]{10,}",
    "an e-mail address": rb"[\w.%-]+@(?!users\.noreply\.github|anthropic\.com)[A-Za-z0-9-]+\.[a-z]{2,}",
    "a user folder": rb"[Uu]sers[\\/]+[a-z]+[\\/]",
}
KEPT_PRIVATE = (
    "cloud/",
    "kaggle/",
    "lab/kaggle.py",
    "pytests/test_kaggle.py",
)  # the owner wants the Kaggle work private
PUBLIC = {"LICHESS_USERNAME"}  # the name of the bot is on its Lichess page


def problems(files: dict[str, bytes]) -> list[str]:
    """Names what is wrong and where, never the value itself."""
    secret = {k: v.encode() for k, v in read_env().items() if len(v) >= 6 and k not in PUBLIC}
    out = [
        f"{name}: the value of {k}" for name, data in files.items() for k, v in secret.items() if v in data
    ]
    return out + [
        f"{name}: {k}" for name, data in files.items() for k, r in BAD.items() if re.search(r, data)
    ]


def git(*args: str, where=HERE) -> str:
    env = {**os.environ, "TZ": "UTC"}
    run = subprocess.run(
        ["git", "-C", str(where), *args], capture_output=True, text=True, env=env, check=True
    )
    return run.stdout


def main() -> int:
    names = [n for n in git("ls-files", where=ROOT).splitlines() if not n.startswith(KEPT_PRIVATE)]
    files = {n: (ROOT / n).read_bytes() for n in names}
    if found := problems(files):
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
