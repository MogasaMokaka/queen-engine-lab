"""The pinned Telegram message by day: how the live version does, edited every 15 minutes.

At night bot/night_report.py takes over. Both only read what others have saved.
"""

import logging
import time
from datetime import datetime

from bot import messages, plan, schedule
from bot.night_report import about, problems
from bot.power import battery
from bot.settings import MORNING_HOUR, STATE, TZ
from bot.store import Store, day_bounds, local_day

log = logging.getLogger("report")
EVERY = 15 * 60
AGAIN = 60  # after an update that failed
LOST, OF = 4, 10  # this many lost games against lower rated bots need a look


def next_update(now: float) -> float:
    return (now // EVERY + 1) * EVERY


def ratings(rows: list) -> list[str]:
    """For each speed: the rating before the first rated game, and now."""
    out = []
    for speed in sorted({r["speed"] for r in rows if r["rated"] and r["rating"] is not None}):
        own = [r for r in rows if r["speed"] == speed and r["rated"] and r["rating"] is not None]
        start = own[0]["rating"] - (own[0]["rating_diff"] or 0)
        out.append(f"Rating {speed}: {start} → {own[-1]['rating']}")
    return out


def github_lines(cloud: dict) -> list[str]:
    if cloud.get("stopped"):
        return [f"GitHub: stopped, {cloud['stopped']}"]
    job = cloud.get("now")
    if not job:
        return [f"GitHub: {cloud.get('next') or 'nothing to do'}"]
    lines = [f"GitHub: {job['title']}"]
    if job.get("starting") or not job.get("score"):
        return [*lines, "The first games are being played"]
    w, d, n, elo, margin = job["score"]
    return [
        *lines,
        f"{job['games']} of at most {job['most']} games: {w} wins, {d} draws, {n} losses",
        f"Elo so far: {elo:+.0f} ± {margin:.0f}, time left {about(job.get('left'))}",
    ]


def text(store: Store, power: tuple[bool, int], now: float) -> str:
    start, end = day_bounds(local_day(now))
    version = store.version()
    rows = [r for r in store.counted(start, end) if r["version"] == version]
    computer = [r for r in store.counted(start, end, computer=True) if r["version"] == version]

    def clock(t: float) -> str:
        return f"{datetime.fromtimestamp(t, TZ):%H:%M}"

    lines = [
        f"☀️ Version {version} today",
        f"Updated: {clock(now)} (next update: {clock(next_update(now))})",
        "",
        *messages.score_lines(messages.tally(rows)),
        *(ratings(rows) or ["Rating: no rated game yet"]),
    ]
    if computer:
        lines.append(messages.side_line("🖥 Computer", computer) + " (not in the score)")
    beat = store.get("heartbeat", {})
    fresh = now - beat.get("time", 0) < 90
    open_games = store.where("result IS NULL AND done=0 ORDER BY started_at DESC LIMIT 1")
    lines.append("")
    if open_games and fresh and open_games[0]["id"] in beat.get("games", []):
        lines += [f"♟ Now: {messages.opponent(open_games[0])}", f"👀 {messages.link(open_games[0])}"]
    elif store.get("paused"):
        lines.append("♟ Now: paused, /resume plays again")
    else:
        lines.append("♟ Now: looking for an opponent" if fresh else "♟ Now: not connected to Lichess")
    lines += ["", *github_lines(store.get("cloud") or {}), ""]
    lab, (unplugged, percent) = store.get("lab", {}), power
    heat = lab.get("temperature") if now - lab.get("time", 0) < 180 else None
    lines.append(
        f"🌡 Laptop: {f'{heat:.0f} °C' if heat else 'temperature not known'}, charger "
        + (f"NOT plugged in, battery {percent}%" if unplugged else "plugged in")
    )
    trouble = problems(store, start, now, not unplugged, now)
    return plan.header() + "\n".join([*lines, "⚠️ Problems:" if trouble else "⚠️ Problems: none", *trouble])


def start_night(store: Store, now: float) -> None:
    """At 23:00: the night report begins, and only trouble may make a sound until the morning."""
    t = datetime.fromtimestamp(now, TZ)
    began = schedule.night_began(now)
    morning = datetime.fromtimestamp(began, TZ).replace(hour=MORNING_HOUR, minute=0).timestamp() + 86_400
    log.info("The night report begins at %s", f"{t:%H:%M}")
    store.set("train_from", began)
    store.set("report_from", now)
    store.set("quiet_until", morning)
    store.set("report_until", morning)


def losing_to_weaker(store: Store) -> list | None:
    """The last ten games of this version against lower rated bots, if four of them were lost."""
    rows = [r for r in store.counted(store.get("fresh_start", 0)) if r["version"] == store.version()]
    lower = [
        r
        for r in rows
        if r["opponent_is_bot"]
        and r["opponent_rating"]
        and r["rating"] is not None
        and r["opponent_rating"] < r["rating"] - (r["rating_diff"] or 0)
    ][-OF:]
    lost = [r for r in lower if r["result"] == "loss"]
    return lost if len(lost) >= LOST else None


class DayReport:
    def __init__(self, store: Store, tg) -> None:
        self.store, self.tg = store, tg
        self.next_try = 0.0

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        if self.store.get("report_until"):
            return
        if schedule.night_began(now) and schedule.training(self.store, now):
            shown = self.store.get("day_shown") or {}
            if shown.get("message"):
                self.tg.unpin(shown["message"])
            self.store.set("day_shown", None)
            start_night(self.store, now)
            return
        self.warn()
        shown = self.store.get("day_shown") or {}
        if now < self.next_try or next_update(shown.get("time", 0)) > now:
            return
        self.next_try = now + AGAIN
        if self.show(shown, now):
            self.next_try = 0.0
            log.info("Pinned day report updated")

    def show(self, shown: dict, now: float) -> bool:
        new = text(self.store, battery(STATE / "test-battery"), now)
        self.store.set("pinned_text", new)
        message, pinned = shown.get("message"), shown.get("pinned", False)
        if message and shown.get("day") != str(local_day(now)):  # a new day, a new message
            self.tg.unpin(message)
            message = None
        outcome = self.tg.edit(message, new) if message else "gone"
        if outcome == "retry":
            return False
        if outcome == "gone":
            message, pinned = self.tg.send(new, silent=True), False
            if message is None:
                return False
        if message and not pinned:
            pinned = self.tg.pin(message)
        self.store.set(
            "day_shown", {"message": message, "pinned": pinned, "time": now, "day": str(local_day(now))}
        )
        return True

    def warn(self) -> None:
        if lost := losing_to_weaker(self.store):
            links = "\n".join(f"• {messages.opponent(r)}: {messages.link(r)}" for r in lost)
            self.store.alert(
                f"weaker:{lost[0]['id']}",
                f"⚠️ I lost {len(lost)} of my last {OF} games against lower rated bots.\n{links}\n"
                "The cause is being looked into.",
            )
