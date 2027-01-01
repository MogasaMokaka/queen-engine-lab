"""Brings the results of the tests on GitHub to the laptop. Runs in the Telegram process.

The public repository is kept as a folder beside this one. Every two minutes it is brought up
to date; new results are then saved here as if the laptop had played them, so the pinned
report, the morning report and the next version need to know nothing about GitHub.
"""

import csv
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import chess.pgn
import requests

from bot import draws, losses
from bot.settings import GAMES, PLAY_FROM, ROOT, TZ, USER_AGENT
from bot.store import Store
from lab import finals, long_match

log = logging.getLogger("github")
REPO = "MogasaMokaka/queen-engine-lab"
PAGE = f"https://github.com/{REPO}"
HERE = ROOT.parent / "queen-engine-lab"
CLOUD = HERE / "cloud"
PULL_EVERY = 120
ASK_EVERY = 240  # GitHub allows 60 questions an hour without signing in; this makes 30
NO_WINDOW = 0x08000000
FILES = ("Network File", "Syzygy Path", "Own Book File")


def git(*args: str) -> bool:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        run = subprocess.run(
            ["git", "-C", str(HERE), *args], capture_output=True, timeout=60, env=env, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return run.returncode == 0


def read(name: str) -> dict:
    path = CLOUD / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        return {}


def for_laptop(options: list[str]) -> list[str]:
    """File names on GitHub's machines are not the ones here."""
    from lab.jobs import TABLES

    out = []
    for x in options:
        name, _, value = x.partition("=")
        if name == "Syzygy Path":
            value = TABLES
        elif name == "Network File":
            value = (CLOUD / "results" / "network" / Path(value).name).as_posix()
        elif name == "Own Book File":
            value = (HERE / "lab" / Path(value).name).as_posix()
        out.append(f"{name}={value}")
    return out


def release_pending(now: datetime | None = None) -> bool:
    """The final match is played, but its version is not live yet. A win that arrived now would
    change the version, and the final match would no longer count for it."""
    from lab import promote

    t = now or datetime.now(TZ)
    final, long = read("final.json"), read("long.json")
    if (t.hour >= PLAY_FROM and not finals.special(t)) or final.get("day") != finals.name(t):
        return False
    if final["elo"] <= final["margin"] or long.get("day") == final["day"] and not long_match.good(long):
        return False  # it did not win: nothing goes live
    return bool(promote.read()["waiting"])  # also after a failed try: it may be tried again


def waiting() -> list[str]:
    """What GitHub has proven and the laptop does not play yet."""
    live = set(read("laptop.json").get("live_changes", []))
    return [w["name"] for w in read("results/proven.json").get("waiting", []) if w["name"] not in live]


def final_coming(t: datetime) -> bool:
    left = [] if read("state.json").get("left_leela") == 0 else [finals.REASON]
    return finals.due(waiting(), left, t) and read("final.json").get("day") != finals.name(t)


def tell_long_match(store: Store) -> None:
    """The result as soon as it is here; and by 07:00 at the latest that a version has to wait."""
    long, final, t = read("long.json"), read("final.json"), datetime.now(TZ)
    if long.get("complete"):
        word = "✅ The long match is won too" if long_match.good(long) else "⚠️ No clear win in the long match"
        if long["elo"] < -long["margin"]:
            word = "❌ Clearly worse in long games"
        about = "60 seconds + 0.6 a side, 4 threads, the laptop's speed simulated"
        store.alert(f"long:{long['day']}", f"{word}\n{long_match.text(long)}\n{about}")
    if final.get("day") != finals.name(t) or long.get("day") == final["day"] and long.get("complete"):
        return
    if final["elo"] > final["margin"] and finals.LONG_UNTIL <= finals.minute_of(t) < PLAY_FROM * 60:
        store.alert(
            f"long-late:{final['day']}", "⚠️ The long match was not over by 07:00. The new version waits."
        )


def take_over(store: Store) -> None:
    """New results of GitHub become results of the laptop."""
    from lab import promote
    from lab.jobs import BASE
    from lab.match import ROOT as LAB_ROOT
    from lab.match import frozen, save

    state = read("state.json")
    done = store.get("jobs_done", {})
    new = {n: x["time"] for n, x in state.get("done", {}).items() if n not in done}
    if release_pending():  # wins wait a few minutes, for the version after this one
        new = {n: when for n, when in new.items() if n not in state.get("passed", {})}
    table = CLOUD / "results" / "matches.csv"
    rows = {}
    if table.exists():
        with table.open(encoding="utf-8", newline="") as f:
            rows = {r["match"]: r for r in csv.DictReader(f)}
    for name in new:
        if row := rows.get(name):
            save({k: v for k, v in row.items() if v != ""})
        if name in state.get("passed", {}) and row:
            how = state["passed"][name]
            numbers = {k: float(row[k]) for k in ("elo", "margin")} | {"games": int(row["games"])}
            numbers["part"] = row.get("part") or ""
            live = for_laptop(how["live"]) if how["live"] else None
            program = frozen(LAB_ROOT / BASE)
            promote.passed(name, row["title"], program, for_laptop(how["new"]), numbers, live)
        if name.startswith("weekly_") and state.get("weekly_text"):
            store.alert(f"weekly-test:{name}", state["weekly_text"])
        log.info("From GitHub: %s", name)
    if new:
        done = store.get("jobs_done", {})
        for name, when in new.items():
            done[name] = when
            if name.startswith("nn_data_"):  # there one step, here two
                done[name.replace("data", "teach")] = when
        store.set("jobs_done", done)
    for p in state.get("problems", []):
        store.alert(
            f"cloud-problem:{p['time']:.0f}", f"⚠️ GitHub test failed, stays in the queue: {p['title']}"
        )
    laptop_goes_on(store, state.get("stopped"))
    if check := state.get("check"):
        a, b = check["laptop"], check["github"]
        good, bad = "✅ GitHub agrees with the laptop", "⚠️ GitHub does NOT agree. Its queue has stopped"
        lines = [good if check["agrees"] else bad, "2 threads instead of 1:"]
        for place, x in (("Laptop", a), ("GitHub", b)):
            lines.append(f"{place}: {x['elo']:+.0f} ± {x['margin']:.0f} Elo")
        store.alert("cloud-check", "\n".join(lines))


def laptop_goes_on(store: Store, why: str | None) -> None:
    """When GitHub's queue stops, the laptop does the tests itself, within its heat limits."""
    if why == store.get("cloud_stopped"):
        return
    store.set("cloud_stopped", why)
    if why:
        store.alert(
            f"cloud-stopped:{time.time():.0f}",
            f"⚠️ The GitHub queue has stopped: {why}\nNothing was skipped. The laptop goes on with the tests,"
            " within its temperature limits.",
        )


PLAYING = re.compile(r"^Play: (.+) \[\d+\]$")  # the name of a job in queue.yml


def machines() -> tuple[int, str | None, str] | None:
    """How many machines the test queue uses now, the page of that run and what they play. None if
    GitHub did not answer. Other checks do not count: they could hide that the queue stands still."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    base = f"https://api.github.com/repos/{REPO}/actions"
    try:
        r = requests.get(
            f"{base}/workflows/queue.yml/runs", params={"per_page": 5}, headers=headers, timeout=15
        )
        r.raise_for_status()
        runs = r.json()["workflow_runs"]
        # A run counts as queued while one of its jobs still waits for a machine.
        for run in [x for x in runs if x["status"] in {"in_progress", "queued"}][:2]:
            r = requests.get(
                f"{base}/runs/{run['id']}/jobs", params={"per_page": 50}, headers=headers, timeout=15
            )
            r.raise_for_status()
            busy = [x for x in r.json()["jobs"] if x["status"] == "in_progress"]
            if busy:
                named = [m[1] for x in busy if (m := PLAYING.match(x.get("name") or ""))]
                return len(busy), run["html_url"], named[0] if named else ""
        return 0, None, ""
    except (requests.RequestException, KeyError, ValueError):
        return None


def saved_games() -> int:
    """Games of all tests on GitHub, also of the one that is not decided yet."""
    table, state = CLOUD / "results" / "matches.csv", read("state.json")
    total = (state.get("now") or {}).get("games", 0)
    if table.exists():
        with table.open(encoding="utf-8", newline="") as f:
            total += sum(int(r["games"]) for r in csv.DictReader(f))
    return total


def describe(count: int, playing: str = "") -> dict:
    """For the pinned report."""
    from bot.night_report import games_left

    state = read("state.json")
    now, done = state.get("now"), len(state.get("done", {}))
    left_all = state["seconds"] / done * state["left"] if done >= 3 else None
    shown = None
    if playing and playing != (now or {}).get("title"):
        # Another test than the last one with a result: its first games are not back yet.
        shown = {"title": playing, "where": "GitHub", "games": 0, "most": None, "score": None}
        shown |= {"left": None, "starting": True}
    elif now:
        left = games_left(now["games"], now["most"], now["note"])
        speed = now["games_a_second"]
        shown = {k: now[k] for k in ("title", "games", "most", "score")}
        shown |= {"where": "GitHub", "left": left / speed if left and speed else None}
    elif count and state.get("next"):
        title, t = state["next"], datetime.now(TZ)
        if final_coming(t):
            title = "Final match of the new version"
        elif state.get("long_setup") and (state["long_setup"]["until"] or not state.get("left_leela")):
            title = "Long match of the new version"
        shown = {
            "title": title,
            "where": "GitHub",
            "games": 0,
            "most": None,
            "score": None,
            "left": None,
        }
        shown["starting"] = True
    return {
        "now": shown,
        "next": state.get("next") if now else None,
        "machines": count,
        "games": saved_games(),
        "left_all": left_all,
        "stopped": state.get("stopped"),
        "failures": state.get("failures", 0),
    }


OWN = {"Losses to look at", "Draws to look at", "Lost games to learn from", "What the laptop can cool"}


def push() -> bool:
    """Only our own notes. A change of the program that waits here for its check stays here."""
    run = subprocess.run(
        ["git", "log", "origin/main..HEAD", "--format=%s"],
        cwd=HERE,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        creationflags=NO_WINDOW,
    )
    waiting = set(run.stdout.splitlines()) - OWN
    if run.returncode or waiting:
        log.info("Not sent yet, a change waits for its check: %s", "; ".join(waiting))
        return False
    return git("push", "-q")


def without_folders(options: dict) -> dict:
    """The places of files on this laptop mean nothing elsewhere, and are nobody's business."""
    out = dict(options)
    if "Network File" in out:
        out["Network File"] = Path(out["Network File"]).name
    if "Syzygy Path" in out:
        out["Syzygy Path"] = "tables"
    if "Own Book File" in out:
        out["Own Book File"] = Path(out["Own Book File"]).name
    return out


def live_changes() -> list[str]:
    from lab import promote

    state = promote.read()
    waits = {w["name"] for w in state["waiting"]}
    return [h["name"] for h in state["history"] if h["name"] not in waits]


def lost_on_lichess(store: Store) -> str:
    """The lost and drawn games since version 3, for the next network. Only the moves: no
    names. A is us."""
    out, start = [], losses.SINCE
    for r in store.counted(start) + store.counted(start, computer=True):
        file = next(iter(GAMES.glob(f"*{r['id']}.pgn")), None)
        if r["result"] == "win" or not file:
            continue
        with file.open(encoding="utf-8", errors="replace") as f:
            game = chess.pgn.read_game(f)
        clean = chess.pgn.Game.from_board(game.end().board())
        clean.headers.clear()
        us = r["colour"] == "white"
        names = {"White": "A" if us else "B", "Black": "B" if us else "A"}
        clean.headers.update({"Event": "Lichess", **names, "Result": game.headers["Result"]})
        out.append(str(clean))
    return "\n\n".join(out) + "\n" if out else ""


def share_lost_games(store: Store) -> bool:
    path, new = CLOUD / "input" / "lichess.pgn", lost_on_lichess(store)
    if not new or not path.parent.exists() or path.exists() and path.read_text(encoding="utf-8") == new:
        return True
    path.write_text(new, encoding="utf-8", newline="\n")
    git("add", "cloud/input/lichess.pgn")
    return (
        git("commit", "-qm", "Lost games to learn from", "--", "cloud/input/lichess.pgn")
        and git("pull", "-q", "--rebase")
        and push()
    )


def share_list(name: str, items: list[dict], message: str) -> bool:
    path, new = CLOUD / "input" / name, json.dumps(items, indent=0)
    if not items or not path.parent.exists() or path.exists() and path.read_text(encoding="utf-8") == new:
        return True
    path.write_text(new, encoding="utf-8", newline="\n")
    git("add", f"cloud/input/{name}")
    done = git("commit", "-qm", message, "--", f"cloud/input/{name}")
    return done and git("pull", "-q", "--rebase") and push()


def share_draws(store: Store) -> bool:
    """Stockfish looks at our draws on GitHub; see bot/draws.py."""
    return share_list("draws.json", draws.update(store, read("results/draws.json")), "Draws to look at")


def share_losses(store: Store) -> bool:
    """And at our losses; see bot/losses.py."""
    return share_list("losses.json", losses.update(store, read("results/losses.json")), "Losses to look at")


def network_id(store: Store) -> str:
    """The content of the live network, so that GitHub can see whether it has the same one."""
    file = Path((store.get("engine_options") or {}).get("Network File", ""))
    return hashlib.sha256(file.read_bytes()).hexdigest()[:16] if file.is_file() else ""


def say_what_we_play(store: Store) -> bool:
    """Tells GitHub how many threads the laptop can cool and what the live version is."""
    path = CLOUD / "laptop.json"
    before = read("laptop.json")
    after = {
        **before,
        "threads": store.get("live_threads", store.get("cool_threads", 1)),
        "live_options": without_folders(store.get("engine_options") or {}),
        "live_changes": live_changes(),
        "live_version": store.version(),
        "live_network_id": network_id(store),
    }
    if after == before or not path.parent.exists():
        return True
    path.write_text(json.dumps(after, indent=1), encoding="utf-8", newline="\n")
    git("add", "cloud/laptop.json")
    return (
        git("commit", "-qm", "What the laptop can cool", "--", "cloud/laptop.json")
        and git("pull", "-q", "--rebase")
        and push()
    )


def wake_up() -> None:
    """If the chain on GitHub is asleep when the final match is due, start it again."""
    subprocess.run(
        ["gh", "workflow", "run", "queue.yml", "--repo", REPO],
        capture_output=True,
        timeout=60,
        creationflags=NO_WINDOW,
    )


IDLE = 20 * 60
TRY_AGAIN = 10 * 60  # a run that waits behind one that is over: start a new one


class GitHub:
    """A thread of its own: a slow connection never delays a Telegram message."""

    def __init__(self) -> None:
        self.next_pull = self.next_question = self.next_share = 0.0
        self.count, self.page, self.playing = 0, None, ""
        self.woken = 0.0
        self.idle_since: float | None = None  # when no machine worked any more

    def watch(self, store: Store, now: float) -> None:
        """When tests wait on GitHub and no machine works: a new start after 10 minutes, an alarm
        after 20."""
        state = read("state.json")
        if self.count or state.get("stopped") or not state.get("left"):
            self.idle_since = None
        elif self.idle_since is None:
            self.idle_since = now
        elif TRY_AGAIN <= now - self.idle_since < IDLE and self.woken < self.idle_since:
            log.warning("GitHub stands still: starting the queue again")
            self.woken = now
            wake_up()
        elif now - self.idle_since >= IDLE:
            title = (state.get("now") or {}).get("title") or state.get("next")
            store.alert(
                f"cloud-stuck:{self.idle_since:.0f}",
                f"⚠️ GitHub: no progress for 20 minutes.\nTest: {title}",
            )

    def tick(self, store: Store) -> None:
        now = time.time()
        if now >= self.next_pull:
            self.next_pull = now + PULL_EVERY
            if git("pull", "-q", "--rebase"):
                take_over(store)
                tell_long_match(store)
                say_what_we_play(store)
                share_draws(store)
                share_losses(store)
            if now >= self.next_share:
                self.next_share = now + 1800
                share_lost_games(store)
        if now >= self.next_question:
            self.next_question = now + ASK_EVERY
            answer = machines()
            if not answer:
                self.idle_since = None  # no internet here says nothing about GitHub
            else:
                self.count, self.page, self.playing = answer
                self.watch(store, now)
                t = datetime.now(TZ)
                if not self.count and final_coming(t) and now - self.woken > 900:
                    self.woken = now
                    wake_up()
            store.set("cloud", describe(self.count, self.playing))

    def run(self) -> None:
        store = Store()
        while not store.get("telegram_stop"):
            try:
                if store.get("cloud_on") and HERE.exists():
                    self.tick(store)
            except Exception:
                log.exception("GitHub problem")
            time.sleep(10)


def start() -> None:
    threading.Thread(target=GitHub().run, daemon=True).start()
