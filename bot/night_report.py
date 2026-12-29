"""One pinned Telegram message about the tests, edited every 5 minutes, and a normal message
when a change is proven or something stops.

It only reads what the tests have saved, and lives in the Telegram process, so it can neither
slow nor stop a test.
"""

import logging
import re
import time
from datetime import datetime
from pathlib import Path

from bot import plan, progress
from bot.power import battery
from bot.rules import tests_may_run
from bot.settings import LOGS, MIN_BATTERY, STATE, TZ
from bot.store import Store
from lab.stats import Elo, elo_from_pairs

log = logging.getLogger("report")
EVERY = 5 * 60  # at 20:00, 20:05, 20:10 and so on
AGAIN = 60  # after an update that failed
STABLE = 10 * 60  # a program that has run this long is fine again
CHARGER_OFF = 5 * 60  # seconds without the charger by day, then a message
LOOK = 30  # seconds between looks for trouble
STUCK = 20 * 60
PLANNED = 15  # seconds between a restart on purpose and its line in the log
PGN = progress.RESULTS.parent / "pgn"
SAVED = {".pgn", ".kept", ".partial"}
HEADER = re.compile(r'^\[(White|Result|FEN) "([^"]*)"\]', re.M)
POINTS = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}
ENDED = re.compile(r"^(\S+ \S+?),\d+ \w+ \w+: (\S+) ended with code (\S+)", re.M)


def score(folder: Path) -> tuple[int, Elo | None]:
    """All finished games, and the result of side A in the pairs that are complete."""
    pairs: dict[str, list[float]] = {}
    games = 0
    for p in sorted(folder.glob("*")):
        if p.suffix not in SAVED:
            continue
        for game in p.read_text(encoding="utf-8", errors="replace").split("[Event ")[1:]:
            h = dict(HEADER.findall(game))
            points = POINTS.get(h.get("Result", ""))
            if points is None:
                continue
            games += 1
            mine = points if h.get("White") == "A" else 1 - points
            pairs.setdefault(h.get("FEN", ""), []).append(mine)
    whole = [(v[i], v[i + 1]) for v in pairs.values() for i in range(0, len(v) - 1, 2)]
    return games, elo_from_pairs(whole) if whole else None


def leaning(r: Elo) -> str:
    if r.games < 20 or abs(r.elo) <= r.margin / 2:
        return "unclear"
    return "better" if r.elo > 0 else "worse"


def folder_of(title: str, titles: dict[str, str]) -> Path | None:
    name = next((n for n, t in titles.items() if t == title), None)
    if name is None:  # the final match of the night, numbered
        found = sorted(PGN.glob("Z_version_*"), key=lambda p: int(p.name.rsplit("_", 1)[1]))
        return found[-1] if found else None
    from lab import jobs

    job = next((j for j in jobs.JOBS if j.name == name), None)
    folder = PGN / (job.games_in if job else name)
    return folder if folder.exists() else None


def about(seconds: float | None) -> str:
    return f"about {progress.duration(seconds)}" if seconds else "not known yet"


def most_games(name: str | None) -> int | None:
    """The number of games after which the test ends without an answer."""
    from lab import jobs

    job = next((j for j in jobs.JOBS if j.name == name), None)
    if job and job.folder:
        return job.games
    if job is None or job.module not in {"lab.sprt", "lab.real_clock"}:
        return None
    for flag in ("--max", "--games"):
        if flag in job.args:
            return int(job.args[job.args.index(flag) + 1])
    return 3_000


def games_left(games: int, most: int | None, note: dict | None) -> float | None:
    """A test ends when the evidence is clear. Assume it goes on growing as it did so far."""
    if not most or games < 50:
        return None
    left = most - games
    value = abs((note or {}).get("evidence", 0))
    if value >= 0.3:
        left = min(left, games * max(0.0, note["bound"] - value) / value)
    return max(left, 10)


def laptop_now(store: Store, titles: dict[str, str], now: float, speed) -> dict | None:
    lab = store.get("lab", {})
    if now - lab.get("time", 0) > 180 or lab.get("halted") or not lab.get("job"):
        return None
    folder = folder_of(lab["job"], titles)
    games, r = score(folder) if folder else (0, None)
    name = next((n for n, t in titles.items() if t == lab["job"]), None)
    most = most_games(name)
    left, rate = games_left(games, most, lab.get("sprt")), speed(name, games, now)
    seconds = left / rate if left and rate else None
    if name == "P_power_match":  # it stops at 04:30, see lab/power_test.py
        from lab.power_test import seconds_left

        seconds = min(seconds or 1e9, seconds_left()) or None
    return {
        "title": lab["job"],
        "where": "laptop",
        "games": games,
        "most": most,
        "score": [r.wins, r.draws, r.losses, r.elo, r.margin] if r else None,
        "left": seconds,
    }


def now_block(job: dict) -> list[str]:
    lines = [f"Test: {job['title']}", f"Running on: {job['where']}"]
    if job.get("starting"):
        lines.append("Games: the first ones are being played")
    elif job["games"] or job["most"]:
        lines.append(f"Games: {job['games']} / {job['most'] or 'not fixed'}")
    else:
        lines.append("Games: none, this job plays no games")
    if job["score"]:
        w, d, n, elo, margin = job["score"]
        r = Elo(w, d, n, elo, margin)
        early = r.games < 20
        lines += [
            f"Score: {w} wins, {d} draws, {n} losses",
            "Elo so far: too early to say" if early else f"Elo so far: {elo:+.0f} ± {margin:.0f}",
            f"Looks: {leaning(r)}",
        ]
    return [*lines, f"Time left for this test: {about(job['left'])}"]


def why_not(r: dict) -> str:
    """The reason a change was not kept, from its saved result."""
    elo, margin, games = float(r["elo"]), float(r["margin"]), r["games"]
    shown = f"{elo:+.0f} ± {margin:.0f} Elo in {games} games"
    if r.get("verdict") == "UNDECIDED":
        return f"no clear answer, {shown}"
    if elo > 0 and elo > margin:
        return f"lost a game on time, although {shown}"
    return f"{'weaker' if elo + margin < 0 else 'no gain'}, {shown}"


def next_update(now: float) -> float:
    return (now // EVERY + 1) * EVERY


def solved(store: Store, key: str, created: float, now: float, plugged_in: bool, moved: float) -> bool:
    """Whether a problem is over, judged by how things are now."""
    kind, _, what = key.partition(":")
    lab, cloud = store.get("lab", {}), store.get("cloud") or {}
    alive, halted = now - lab.get("time", 0) < 180, str(lab.get("halted") or "")
    if kind == "hot":
        resting = "resting" in halted or "degrees" in halted
        return alive and not resting and (lab.get("temperature") or 100) <= 85
    if kind == "power":
        return plugged_in
    if kind == "stuck":
        return moved > created
    if kind == "cloud-stuck":
        return bool(cloud.get("machines"))
    if kind == "cloud-problem":  # any later run that worked sets this to 0
        return cloud.get("failures") == 0 and not cloud.get("stopped")
    if kind == "cloud-stopped":
        return not store.get("cloud_stopped")
    if kind == "job":
        return what in store.get("jobs_done", {})
    # crash:<program>:<hour>, stopped:<date> <time> <program or test>
    name = what.split(":")[0] if kind == "crash" else what.split(" ")[-1]
    if now - created < STABLE:
        return False
    if name == "lab":
        return alive
    if name == "chess":
        return now - store.get("heartbeat", {}).get("time", 0) < 180
    if name == "telegram":
        return True  # it is writing this
    return name in store.get("jobs_done", {})


def watch_charger(store: Store, power: tuple[bool, int], now: float) -> None:
    """By day: a message once the charger has been off for a while, and again when it gets low."""
    unplugged, percent = power
    seen = store.get("charger_off")
    if not unplugged:
        if seen:
            store.set("charger_off", None)
            if seen["told"]:
                store.alert(f"charger-back:{seen['since']:.0f}", f"🔌 The charger works again, {percent}%.")
        return
    seen = seen or {"since": now, "told": 0}
    stage = 2 if percent <= MIN_BATTERY + 12 else 1 if now - seen["since"] >= CHARGER_OFF else 0
    if stage > seen["told"]:
        store.alert(
            f"charger:{seen['since']:.0f}:{stage}",
            f"🔌 The charger is NOT connected, battery {percent}%.\n"
            f"At {MIN_BATTERY}% the bot starts no more games. Please check the plug and the socket.",
        )
        seen["told"] = stage
    store.set("charger_off", seen)


def problems(
    store: Store, since: float, now: float | None = None, plugged_in: bool = True, moved: float = 0
) -> list[str]:
    """Only what is still wrong."""
    now = now or time.time()
    kinds = ("hot:", "power:", "stopped:", "stuck:", "job:", "crash:")
    kinds += ("cloud-problem:", "cloud-stopped:", "cloud-stuck:")
    rows = store.db.execute(
        "SELECT key, text, created FROM alerts WHERE created >= ? ORDER BY created DESC", (since,)
    )
    out = []
    for r in rows:
        if r["key"].startswith(kinds) and not solved(store, r["key"], r["created"], now, plugged_in, moved):
            at = datetime.fromtimestamp(r["created"], TZ)
            out.append(f"• {at:%H:%M} {r['text'].splitlines()[0].split('. ')[0].lstrip('⚠️🌡🔌 ')}")
    return out[:3]


def text(
    store: Store,
    titles: dict[str, str],
    power: tuple[bool, int],
    now: float | None = None,
    speed=lambda *_: None,
    moved: float = 0,
) -> str:
    now = now or time.time()
    start = store.get("train_from") or 0
    lab, cloud = store.get("lab", {}), store.get("cloud") or {}

    def clock(t: float) -> str:
        return f"{datetime.fromtimestamp(t, TZ):%H:%M}"

    lines = [
        *plan.header().splitlines(),
        "🔬 Training progress",
        f"Updated: {clock(now)} (next update: {clock(next_update(now))})",
        "",
        "▶️ NOW",
    ]
    running = [x for x in (cloud.get("now"), laptop_now(store, titles, now, speed)) if x]
    for i, job in enumerate(running):
        lines += ([""] if i else []) + now_block(job)
    if not running:
        lines.append(f"Test: none ({lab.get('halted') or 'waiting'})")
    if cloud:
        lines.append(f"GitHub machines working: {cloud.get('machines', 0)}")
        if cloud.get("stopped"):
            lines.append(f"GitHub queue stopped: {cloud['stopped']}")

    done = [n for n, t in store.get("jobs_done", {}).items() if t >= start]
    left = [n for n in titles if n not in store.get("jobs_done", {}) and (cloud or n != "check_threads_2")]
    busy = {x["title"] for x in running}
    coming = cloud.get("next") or next((titles[n] for n in left if titles[n] not in busy), None)
    pace = (now - start) / len(done) if len(done) >= 3 else None
    whole = cloud.get("left_all") or (pace * len(left) if pace else None)
    lines += [
        "",
        "📋 TONIGHT",
        f"Jobs finished: {len(done)} of {len(done) + len(left)}",
        f"Next: {coming or 'nothing'}",
        f"Total games: {progress.test_games(start, now + 60) + cloud.get('games', 0)}",
        f"Time left for all jobs: {about(whole)}",
    ]
    rows = progress.results(start, now + 1)
    kept = [f"• {progress.result_line(r)[2:]}" for r in rows if r.get("verdict") == "PASSED"]
    lost = [
        f"• {r.get('title') or r['match']}: {why_not(r)}"
        for r in rows
        if r.get("verdict") in {"FAILED", "UNDECIDED"}
    ]
    lines += ["", "✅ KEPT:" if kept else "✅ KEPT: none yet", *kept]
    lines += ["", "❌ REJECTED:" if lost else "❌ REJECTED: none yet", *lost]
    heat, alive = lab.get("temperature"), now - lab.get("time", 0) < 180
    unplugged, percent = power
    trouble = problems(store, start, now, not unplugged, moved)
    lines += [
        "",
        f"🌡 Laptop: {f'{heat:.0f} °C' if heat and alive else 'temperature not known'}, charger "
        + (f"NOT plugged in, battery {percent}%" if unplugged else "plugged in"),
        "⚠️ Problems:" if trouble else "⚠️ Problems: none",
        *trouble,
    ]
    return shortened(lines)


def shortened(lines: list[str], most: int = 3900) -> str:
    """Telegram refuses more than 4096 characters. The oldest results go first, never the end
    with the temperature and the problems."""
    lines, left_out = list(lines), 0
    size = lambda: len("\n".join(lines).encode("utf-16-le")) // 2  # noqa: E731, as Telegram counts
    while size() > most:
        for head in ("❌ REJECTED:", "✅ KEPT:"):
            at = lines.index(head) + 1 if head in lines else 0
            if at and at + 1 < len(lines) and lines[at].startswith("• ") and lines[at + 1].startswith("• "):
                del lines[at]
                left_out += 1
                break
        else:
            return "\n".join(lines)[:most]
    if left_out:
        at = lines.index("✅ KEPT:") if "✅ KEPT:" in lines else len(lines)
        lines.insert(at, f"({left_out} older results are not shown; the morning message has all)")
    return "\n".join(lines)


def crashes(since: float, planned: tuple[float, ...] = ()) -> list[tuple[str, str]]:
    """Programs of ours that ended with an error, from the logs. A restart on purpose, noted
    under "planned_restarts" just before, looks the same there but is none."""
    out = []
    for name in ("lab", "supervisor"):
        path = LOGS / f"{name}.log"
        if not path.exists():
            continue
        with path.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 20_000))
            tail = f.read().decode("utf-8", errors="replace")
        for stamp, what, code in ENDED.findall(tail):
            at = datetime.fromisoformat(stamp).timestamp()
            if code != "0" and at >= since and not any(-1 <= at - t <= PLANNED for t in planned):
                out.append((f"{stamp} {what}", what))
    return out


class NightReport:
    def __init__(self, store: Store, tg, titles) -> None:
        self.store, self.tg, self.titles = store, tg, titles
        self.next_look = self.next_show = 0.0
        self.seen: tuple = ()
        self.moved = time.time()
        self.pace: list[tuple[str | None, int, float]] = []

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        until = self.store.get("report_until")
        if not until:
            if now >= self.next_look:  # by day too: tests run while the bot is paused
                self.next_look = now + LOOK
                power = battery(STATE / "test-battery")
                watch_charger(self.store, power, now)
                self.watch_progress(now, not tests_may_run(power))
            return
        if now >= until:
            if now >= self.next_show:
                self.next_show = now + AGAIN
                self.finish(now)
            return
        power = battery(STATE / "test-battery")
        if now >= self.next_look:
            self.next_look = now + LOOK
            try:
                self.watch(now, power)
            except Exception:  # trouble here must not keep the report from being updated
                log.exception("Looking for trouble failed")
        shown = (self.store.get("report_shown") or {}).get("time", 0)
        if now < self.next_show or next_update(shown) > now:
            return
        self.next_show = now + AGAIN
        try:
            if self.show(now, power):
                self.next_show = 0.0
                log.info("Pinned report updated")
                return
        except Exception:
            log.exception("The pinned report failed")
        log.warning("The pinned report was not updated, next try in %s seconds", AGAIN)

    def show(self, now: float, power: tuple[bool, int]) -> bool:
        shown = self.store.get("report_shown") or {}
        new = text(self.store, self.titles(), power, now, self.speed, self.moved)
        self.store.set("pinned_text", new)
        outcome = self.tg.edit(shown["message"], new) if shown.get("message") else "gone"
        if outcome == "retry":
            return False
        message = shown.get("message")
        pinned = shown.get("pinned", False)
        if outcome == "gone":
            message, pinned = self.tg.send(new, silent=True), False
            if message is None:
                return False
        if message and not pinned:
            pinned = self.tg.pin(message)
        self.store.set("report_shown", {"message": message, "pinned": pinned, "time": now})
        return True

    def speed(self, name: str | None, games: int, now: float) -> float | None:
        """Games a second in this test, from the last half hour of reports."""
        self.pace = [x for x in self.pace if x[0] == name and now - x[2] < 1800 and x[1] <= games]
        self.pace.append((name, games, now))
        _, first, began = self.pace[0]
        return (games - first) / (now - began) if games > first and now - began >= 60 else None

    def finish(self, now: float) -> None:
        shown = self.store.get("report_shown") or {}
        if shown.get("message"):
            last = text(self.store, self.titles(), battery(STATE / "test-battery"), now)
            if self.tg.edit(shown["message"], last + "\n\n☀️ The night is over.") == "retry":
                return
            self.tg.unpin(shown["message"])
        self.store.set("report_until", None)
        self.store.set("report_shown", None)

    def watch(self, now: float, power: tuple[bool, int]) -> None:
        start = self.store.get("report_from") or now
        for r in progress.results(self.store.get("train_from") or now, now + 1):
            if r.get("verdict") == "PASSED":
                self.store.alert(f"proven:{r['match']}", f"✅ Proven gain\n{progress.result_line(r)[2:]}")
        for key, what in crashes(start, tuple(self.store.get("planned_restarts") or ())):
            self.store.alert(
                f"stopped:{key}", f"⚠️ {what} stopped with an error. It is tried again by itself."
            )

        unplugged, percent = power
        if unplugged != bool(self.store.get("report_unplugged")):
            self.store.set("report_unplugged", unplugged)
            if unplugged:
                # The pinned report shows it. A message only when tests really stop.
                log.info("On battery, %s%%", percent)
        stopped = not tests_may_run(power)
        if stopped != bool(self.store.get("report_battery_low")):
            self.store.set("report_battery_low", stopped)
            if stopped:
                self.store.alert(
                    f"power:{now:.0f}",
                    f"🔌 No power from the charger, battery {percent}%. Tests have stopped.",
                )

        # Heat is watched in lab/worker.py, which also acts on it.
        self.watch_progress(now, stopped)

    def watch_progress(self, now: float, stopped: bool) -> None:
        """A silent job is stuck, but not while it waits on purpose: for the schedule, a live
        game, the charger or a cooler processor. After such a pause the 20 minutes begin again."""
        lab = self.store.get("lab", {})
        if stopped or lab.get("halted"):
            self.seen, self.moved = (), now
            return
        seen = self.signs(lab)
        if seen != self.seen:
            self.seen, self.moved = seen, now
        elif now - self.moved >= STUCK and lab.get("job"):
            self.store.alert(f"stuck:{self.moved:.0f}", f"⚠️ No progress for 20 minutes.\nTest: {lab['job']}")

    def signs(self, lab: dict) -> tuple:
        """Changes whenever the running job gets further: its log and its saved games."""
        titles = self.titles()
        name = next((n for n, t in titles.items() if t == lab.get("job")), None)
        folder = folder_of(lab.get("job") or "", titles)
        files = [LOGS / f"job-{name}.log"] if name else list(LOGS.glob("job-release_*.log"))
        files += [p for p in folder.glob("*") if p.suffix in SAVED] if folder else []
        size = 0
        for p in files:
            try:
                with p.open("rb") as f:  # Windows shows the size of an open file late
                    size += f.seek(0, 2)
            except OSError:
                continue  # just renamed
        return lab.get("job"), size
