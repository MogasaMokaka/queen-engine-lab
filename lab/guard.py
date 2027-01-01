"""Stands before every push to the public repository, also the automatic ones of the laptop.

Git starts it through scripts/hooks/pre-push. It looks at everything that would become public, also
at files that a later commit removes again, and refuses the push if there is
  * a private file, or a public one that needs a private one,
  * a file that has never been public and was not approved by name in data/public.txt,
  * a token, the chat ID, an e-mail address, a user folder or the name of the Kaggle account.
It says where, never what.

python -m lab.guard approve FILE...    after reading them: these new files may be public
"""

import gzip
import io
import re
import subprocess
import sys
import zipfile

from bot.settings import ROOT, read_env

KEPT_PRIVATE = (
    "AGENTS.md",
    "HANDOVER.md",
    "docs/",
    "bot/live.py",
    "bot/planner.py",
    "bot/statusbar.py",
    "pytests/test_planner.py",
    "pytests/test_live.py",
    "pytests/test_statusbar.py",
    "kaggle/",
    "lab/kaggle.py",
    "lab/kaggle_auto.py",
    "lab/loop.py",
    "lab/loop_data.py",
    "lab/tidy_networks.py",
    "pytests/test_tidy_networks.py",
    "pytests/test_loop.py",
    ".github/workflows/kaggle-auto.yml",
    ".github/workflows/post-v7.yml",
    "pytests/test_kaggle.py",
    "pytests/test_kaggle_auto.py",
    "scripts/lab-key.ps1",
    "scripts/publish-laboratory.py",
    "laboratory/kaggle_side.py",
    "laboratory/endgame_data.py",
    "laboratory/scores.py",
    "laboratory/trainer/",
    "laboratory/kaggle.json",
    "pytests/test_laboratory_kaggle.py",
    ".github/workflows/laboratory-kaggle.yml",
    "scripts/phone-away.ps1",
    "pytests/test_phone_away.py",
    "logs/",
    "state/",
    ".env",
    "server/",
    ".github/workflows/server.yml",
    "bot/client/keep_alive.py",
)
MODULES = (
    rb"(?m)^\s*(?:from lab import [^\n]*\b(?:kaggle|loop|loop_data)\b"
    rb"|import lab\.(?:kaggle|loop)|from lab\.(?:kaggle|loop)"
    rb"|from laboratory import [^\n]*\bkaggle_side\b|(?:import|from) laboratory\.kaggle_side)"
)
APPROVED = ROOT / "data" / "public.txt"
RESULTS = (
    "cloud/games/",
    "cloud/results/",
    "cloud/input/",
    "cloud/laboratory/",
)  # made by our programs, checked inside
BAD = {
    "a Lichess token": rb"lip_[A-Za-z0-9]{12,}",
    "a Telegram token": rb"\b\d{8,10}:[A-Za-z0-9_-]{30,}",
    "a GitHub token": rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9]{10,}",
    "a Kaggle token": rb"KGAT_[A-Za-z0-9]{8,}",
    "an e-mail address": rb"[\w.%-]+@(?!users\.noreply\.github|anthropic\.com)[A-Za-z0-9-]+\.[a-z]{2,}",
    "a user folder": rb"[Uu]sers[\\/]+[a-z]+[\\/]",
}
PUBLIC = {"LICHESS_USERNAME"}  # the name of the bot is on its Lichess page
MAIL = "users.noreply.github.com"


def own_names() -> dict[str, bytes]:
    """The Kaggle account is written only in the private file, so that this one can be public."""
    file = ROOT / "lab" / "kaggle.py"
    found = re.search(r'USER = [^\n]*"(\w+)"', file.read_text(encoding="utf-8")) if file.exists() else None
    return {"the Kaggle account": rb"\b" + found[1].encode() + rb"\b"} if found else {}


def inside(name: str, data: bytes) -> list[bytes]:
    """What is in a file: packed files are opened, because their raw bytes say nothing."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return [z.read(n) for n in z.namelist()]
    return [gzip.decompress(data)] if name.endswith(".gz") else [data]


def problems(files: dict[str, bytes]) -> list[str]:
    """Names what is wrong and where, never the value itself."""
    secret = {k: v.encode() for k, v in read_env().items() if len(v) >= 6 and k not in PUBLIC}
    out, bad = [], BAD | own_names()
    for name, data in files.items():
        if name.startswith(KEPT_PRIVATE):
            out.append(f"{name}: a private file")
        for part in inside(name, data):
            out += [f"{name}: the value of {k}" for k, v in secret.items() if v in part]
            out += [f"{name}: {k}" for k, r in bad.items() if re.search(r, part)]
            if name.endswith(".py") and re.search(MODULES, part):
                out.append(f"{name}: needs a private file")
    return sorted(set(out))


def approved() -> set[str]:
    return set(APPROVED.read_text(encoding="utf-8").split()) if APPROVED.exists() else set()


def unknown(names: list[str]) -> list[str]:
    """Files nobody has said yes to."""
    yes = approved()
    return [f"{n}: new, not approved" for n in names if n not in yes and not n.startswith(RESULTS)]


def git(*args: str, **more) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True, **more).stdout


def new_files(commits: list[str]) -> dict[str, bytes]:
    """Every version of every file that these commits bring, by name."""
    out = {}
    for c in commits:
        text = git("diff-tree", "--root", "-r", "-m", "--no-commit-id", "--diff-filter=d", "-z", c)
        parts = text.decode("utf-8").split("\0")
        for head, name in zip(parts[::2], parts[1::2], strict=False):
            out[name, head.split()[3]] = None
    return {f"{n}\0{sha}": git("cat-file", "blob", sha) for n, sha in out}


def check(lines: list[str]) -> list[str]:
    """`lines` as git gives them: local name, its commit, name there, its commit."""
    commits = []
    for line in lines:
        _, here, _, _ = line.split()
        if set(here) != {"0"}:  # zeros: a branch is deleted
            commits += git("rev-list", here, "--not", "--remotes=origin").decode().split()
    commits = list(dict.fromkeys(commits))
    out = []
    for c in commits:
        author, committer, *text = git("show", "-s", "--format=%ae%n%ce%n%B", c).decode().split("\n")
        if not (author.endswith(MAIL) and committer.endswith(MAIL)):
            out.append(f"commit {c[:7]}: a private e-mail address as its author")
        out += problems({f"message of {c[:7]}": "\n".join(text).encode()})
    names = set()
    for key, data in new_files(commits).items():
        name = key.split("\0")[0]
        names.add(name)
        out += problems({name: data})
    return sorted({*out, *unknown(sorted(names))})


def main() -> int:
    if sys.argv[1:2] == ["approve"]:
        APPROVED.write_text("\n".join(sorted(approved() | set(sys.argv[2:]))) + "\n", encoding="utf-8")
        return 0
    try:
        found = check([x for x in sys.stdin.read().splitlines() if x.strip()])
    except Exception as e:  # what cannot be checked is not published
        found = [f"the check itself failed: {type(e).__name__}"]
    if found:
        print("PUSH REFUSED, nothing became public:", *found[:20], sep="\n  ", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
