"""Where the games of the tests on GitHub are kept: as free release files, not in git. Git would keep every
version for ever, and every machine would download all of it.

For each test there is one small list, cloud/games/NAME.json: which zip files it has, where they are, their
SHA-256 and which chunks are in them. So a match goes on after a break, and nothing has to be downloaded
only to plan. A zip whose upload cannot be proven stays in cloud/games/ and is saved in git as before; the
next runs try again. Only the public lab's own workflow uploads (QUEEN_GAMES_AWAY).
"""

import hashlib
import json
import os
import subprocess
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from lab.match import ROOT
from lab.safe import write_text

LAB = "MogasaMokaka/queen-engine-lab"
HOME = ROOT / "cloud" / "games"
CACHE = ROOT / "games-cache"  # downloaded, never committed
AT_A_TIME = 80  # older zips that one run takes out of git
TRIES, WAIT = 4, 5


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def listed(name: str) -> list[dict]:
    file = HOME / f"{name}.json"
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else []


def chunks_in(file: Path) -> list[int]:
    with zipfile.ZipFile(file) as z:
        return sorted({int(Path(x).stem.split("_")[1]) for x in z.namelist()})


def here(name: str) -> list[Path]:
    return sorted(HOME.glob(f"{name}.*.zip"))


def known_chunks(name: str) -> set[int]:
    """Which parts of a test are played. Without any download."""
    out = {c for row in listed(name) for c in row["chunks"]}
    return out.union(*(chunks_in(f) for f in here(name)))


def next_file(name: str) -> Path:
    files = [*(r["file"] for r in listed(name)), *(f.name for f in here(name))]
    number = max((int(f.split(".")[-2]) for f in files), default=-1) + 1
    return HOME / f"{name}.{number:03}.zip"


def download(row: dict) -> bytes:
    url = f"https://github.com/{LAB}/releases/download/{row['release']}/{row['file']}"
    why: object = ""
    for n in range(TRIES):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                data = r.read()
            if digest(data) == row["sha256"]:
                return data
            why = "other content than saved"
        except OSError as e:
            why = e
        time.sleep(WAIT * (n + 1))
    raise RuntimeError(f"{row['file']} could not be read back: {why}")


def zips(name: str) -> list[Path]:
    """All zip files of a test, in the order they were played. Downloads what is not here. `name` may end
    with * for several tests."""
    lists = sorted(HOME.glob(f"{name}.json"))
    out = {f.name: f for f in HOME.glob(f"{name}.*.zip")}
    for row in (r for f in lists for r in json.loads(f.read_text(encoding="utf-8"))):
        file = CACHE / row["file"]
        if row["file"] in out:
            continue
        if not file.exists() or digest(file.read_bytes()) != row["sha256"]:
            CACHE.mkdir(parents=True, exist_ok=True)
            file.write_bytes(download(row))
        out[row["file"]] = file
    return [out[n] for n in sorted(out)]


def gh(*args: str) -> bool:
    run = subprocess.run(["gh", *args, "-R", LAB], capture_output=True, text=True, check=False)
    if run.returncode:
        print("gh", *args[:3], "failed:", run.stderr.strip()[-200:])
    return not run.returncode


def upload(files: list[Path], release: str) -> bool:
    if not gh("release", "view", release, "--json", "tagName"):
        text = "Games of the engine tests, kept outside git. The lists are in cloud/games/."
        gh("release", "create", release, "--title", release, "--notes", text, "--latest=false")
    return gh("release", "upload", release, *map(str, files), "--clobber")


def send_away() -> int:
    """Uploads what lies in cloud/games/, reads it back, and only then replaces it by a line in the list."""
    files = sorted(HOME.glob("*.zip"), key=lambda f: f.stat().st_mtime, reverse=True)[:AT_A_TIME]
    if not files or not os.environ.get("QUEEN_GAMES_AWAY"):
        return 0
    week = datetime.now(UTC).strftime("games-%G-w%V")
    # A release holds at most 1,000 files: the second one is for a week with more.
    release = next((r for r in (week, f"{week}-more") if upload(files, r)), None)
    gone = 0
    for f in files if release else []:
        name = f.name.rsplit(".", 2)[0]
        row = {"file": f.name, "release": release, "sha256": digest(f.read_bytes()), "size": f.stat().st_size}
        try:
            row["chunks"] = chunks_in(f)
            download(row)
        except (RuntimeError, ValueError, IndexError) as e:
            print("STAYS IN GIT:", f.name, e)
            continue
        rows = [r for r in listed(name) if r["file"] != f.name]
        rows = sorted([*rows, row], key=lambda r: r["file"])
        write_text(HOME / f"{name}.json", "[\n" + ",\n".join(json.dumps(r) for r in rows) + "\n]\n")
        f.unlink()
        gone += 1
    print(f"Games: {gone} of {len(files)} zip files are in the release {release}")
    return gone
