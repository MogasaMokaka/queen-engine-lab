"""The quiet mode for weeks in which nobody looks after the bot: /away and /back on Telegram.

It plays on as always, with the version that is live now. No new version goes live. Telegram gets
one summary a day and real problems, nothing else: no message for each game, no pinned report.
Everything is still saved. Needs no agent and no other program.

python -m bot.hands_off on | off | status
"""

import sys
import time

from bot import schedule
from bot.settings import MIN_BATTERY
from bot.store import Store

# What the owner can or should do something about. The rest waits in the database.
PROBLEMS = {"token", "crash", "charger", "charger-back", "swap", "hot", "idle", "test"}
NO_GAME = 3 * 3600  # seconds without a new game while the bot should play


def is_on(store: Store) -> bool:
    return bool(store.get("hands_off"))


def start(store: Store, now: float | None = None) -> str:
    if not is_on(store):
        store.set("hands_off", now or time.time())
    return (
        "🧳 Quiet mode. I play every day as usual and keep this version.\n"
        "You get one summary a day at 21:00, and a message only for real problems.\n"
        "/back ends it. /pause and /resume work as always."
    )


def stop(store: Store) -> str:
    was = is_on(store)
    store.set("hands_off", None)
    return "👋 Welcome back. All messages are on again." if was else "Quiet mode is not on."


def wanted(store: Store, key: str) -> bool:
    """Whether this message goes out."""
    return not is_on(store) or key.partition(":")[0] in PROBLEMS


class Quiet:
    """Stands between a report and Telegram: in the quiet mode everything counts as sent."""

    def __init__(self, store: Store, tg) -> None:
        self.store, self.tg = store, tg

    def send(self, text: str, **more) -> int | None:
        return 0 if is_on(self.store) else self.tg.send(text, **more)

    def edit(self, message_id: int, text: str) -> str:
        return "done" if is_on(self.store) else self.tg.edit(message_id, text)

    def pin(self, message_id: int) -> bool:
        return is_on(self.store) or self.tg.pin(message_id)

    def unpin(self, message_id: int) -> bool:
        return self.tg.unpin(message_id)


def look(store: Store, now: float | None = None) -> None:
    """The one problem that no other part reports: the bot runs, should play, and does not."""
    now = now or time.time()
    if not is_on(store):
        return
    beat, idle = store.get("heartbeat", {}), store.get("idle_since")
    unplugged, percent = beat.get("battery", (False, 100))
    may = not store.get("paused") and not schedule.training(store, now)
    may = may and not (unplugged and percent <= MIN_BATTERY)
    if not may or beat.get("games"):
        store.set("idle_since", None)
        return
    if not idle:
        store.set("idle_since", now)
        return
    if now - idle >= NO_GAME:
        store.alert(
            f"idle:{idle:.0f}",
            "⚠️ No game for 3 hours, although I should be playing.\n"
            "Please check the internet and whether the laptop is awake. /status shows more.",
        )


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    store, what = Store(), sys.argv[1] if len(sys.argv) > 1 else "status"
    if what == "status":
        print("Quiet mode is " + ("on" if is_on(store) else "off"))
    else:
        print({"on": start, "off": stop}[what](store))


if __name__ == "__main__":
    main()
