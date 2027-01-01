"""The day: playing on Lichess from 08:00 to 23:00, tests and training at night.

/pause and /resume win over the clock. A pause lasts until /resume. /resume during the
night means: keep playing, training starts again the next evening.
"""

import time
from datetime import datetime, timedelta

from bot.settings import PLAY_FROM, PLAY_UNTIL, TZ
from bot.store import Store

HOURS = f"{PLAY_FROM:02}:00 to {PLAY_UNTIL:02}:00"


def night_began(now: float) -> float | None:
    """When the current training night began, or None during playing hours."""
    t = datetime.fromtimestamp(now, TZ)
    if PLAY_FROM <= t.hour < PLAY_UNTIL:
        return None
    evening = t if t.hour >= PLAY_UNTIL else t - timedelta(days=1)
    return evening.replace(hour=PLAY_UNTIL, minute=0, second=0, microsecond=0).timestamp()


def seconds_of_play_left(now: float | None = None) -> float:
    """Until playing ends this evening; through a night of playing, until the next evening."""
    t = datetime.fromtimestamp(now or time.time(), TZ)
    evening = t.replace(hour=PLAY_UNTIL, minute=0, second=0, microsecond=0)
    if t.hour >= PLAY_UNTIL:
        evening += timedelta(days=1)
    return (evening - t).total_seconds()


def training(store: Store, now: float | None = None) -> bool:
    """True when the schedule wants no games. A pause is looked at separately."""
    now = now or time.time()
    if now < (store.get("train_until") or 0):
        return True
    began = night_began(now)
    return began is not None and store.get("resumed_at", 0) < began


def train_early(store: Store, now: float | None = None) -> float:
    """The night starts now, at full power, and ends at the usual time even after a /pause.
    A newer /pause or /resume wins."""
    now = now or time.time()
    t = datetime.fromtimestamp(now, TZ)
    morning = t.replace(hour=PLAY_FROM, minute=0, second=0, microsecond=0)
    if t.hour >= PLAY_FROM:
        morning += timedelta(days=1)
    store.set("train_from", now)
    store.set("train_until", morning.timestamp())
    store.set("resume_at", morning.timestamp())
    return morning.timestamp()


def wake(store: Store, now: float | None = None) -> None:
    """Ends a pause that was only meant to last until the morning."""
    due = store.get("resume_at")
    if due and (now or time.time()) >= due:
        store.set("paused", False)
        store.set("resume_at", None)


def pause(store: Store) -> str:
    store.set("paused", True)
    store.set("resume_at", None)
    return "⏸ Paused until you send /resume. A game in progress is finished first, then tests run."


def resume(store: Store, now: float | None = None) -> str:
    now = now or time.time()
    store.set("train_until", None)
    store.set("resume_at", None)
    store.set("resumed_at", now)
    store.set("paused", False)
    store.set("schedule_mode", "play")  # this answer replaces the "playing again" message
    if night_began(now) is None:
        return f"▶️ Playing again until {PLAY_UNTIL}:00."
    return f"▶️ Playing again, no training tonight. The next training starts at {PLAY_UNTIL}:00."


def announce(store: Store, playing: bool, now: float | None = None) -> None:
    """One message for each change. A game in progress is finished before training starts."""
    now = now or time.time()
    wake(store, now)
    mode = "train" if training(store, now) else "play"
    before = store.get("schedule_mode")
    if mode == before or (mode == "train" and playing):
        return
    store.set("schedule_mode", mode)
    if before is None or store.get("paused"):
        return  # paused: tests are running anyway, so nothing really changes
    if mode == "train":
        text = (
            f"🌙 Playing is over for today. Tests and training now run at full power until {PLAY_FROM:02}:00."
        )
    else:
        text = f"☀️ Training is over. I am playing on Lichess again until {PLAY_UNTIL}:00."
    store.alert(f"schedule:{mode}:{now:.0f}", text)


def allow_casual(store: Store, games: int, minutes: float, now: float | None = None) -> None:
    """A few casual games to check a new version, although we are paused. Nothing else changes."""
    now = now or time.time()
    store.set("casual_games", {"since": now, "games": games, "until": now + 60 * minutes})


def casual(store: Store, now: float | None = None) -> bool:
    """May one more of these games start?"""
    wanted = store.get("casual_games") or {}
    if (now or time.time()) >= wanted.get("until", 0):
        return False
    return len(store.where("started_at >= ?", (wanted["since"],))) < wanted["games"]


def lines(store: Store, now: float | None = None) -> list[str]:
    now = now or time.time()
    if store.get("paused") and store.get("resume_at"):
        state = f"🌙 Now: tests at full power. I play again by myself at {PLAY_FROM:02}:00"
    elif store.get("paused"):
        state = "⏸ Paused by you, so tests are running. /resume starts playing"
    elif training(store, now):
        state = f"🌙 Now: training until {PLAY_FROM:02}:00. /resume plays tonight instead"
    elif night_began(now) is not None:
        state = "♟ Now: playing through the night, because you sent /resume"
    else:
        state = f"♟ Now: playing until {PLAY_UNTIL}:00"
    return [f"🗓 Schedule: play {HOURS}, tests and training at night", state]
