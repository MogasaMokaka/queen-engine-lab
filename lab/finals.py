"""When the final match of a new version is played, and what it is called.

Normally once a night, in time for the morning. EVENINGS holds the days on which the owner wants
a second one, in the evening: it starts when the tests in BEFORE are over, or at the first time
given here at the latest, so that a version is not held up by a test that takes longer.
"""

from datetime import datetime

from bot.settings import TZ

FROM, UNTIL = 6 * 60 + 15, 7 * 60 + 40  # minutes after midnight, laptop time
EVENINGS = {"2026-12-29": (19 * 60 + 45, 23 * 60 + 30)}
BEFORE = ("B_own_book", "H_hash_")  # what may still join; the rest waits for the next version
EARLIEST = 16 * 60  # an evening match belongs to the time after this


def minute_of(t: datetime) -> int:
    return t.hour * 60 + t.minute


def evening(t: datetime | None = None) -> bool:
    t = t or datetime.now(TZ)
    return str(t.date()) in EVENINGS and minute_of(t) >= EARLIEST


def name(t: datetime | None = None) -> str:
    """Of the match that belongs to this time: "2026-12-29", or "2026-12-29-evening"."""
    t = t or datetime.now(TZ)
    return f"{t.date()}-evening" if evening(t) else str(t.date())


def due(left: list[str], t: datetime | None = None) -> bool:
    """Is it time to play? `left`: the names of the tests that are not over."""
    t = t or datetime.now(TZ)
    if not evening(t):
        return FROM <= minute_of(t) < UNTIL
    latest, until = EVENINGS[str(t.date())]
    ready = not any(x.startswith(BEFORE) for x in left)
    return minute_of(t) < until and (ready or minute_of(t) >= latest)


def near(t: datetime | None = None) -> bool:
    """No long steps now: they would hold up the match."""
    t = t or datetime.now(TZ)
    if evening(t):
        latest, until = EVENINGS[str(t.date())]
        return latest - 60 <= minute_of(t) < until
    return 4 * 60 <= minute_of(t) < UNTIL


def over(t: datetime | None = None) -> bool:
    """Too late to play on: what was played has to do."""
    t = t or datetime.now(TZ)
    return minute_of(t) >= (EVENINGS[str(t.date())][1] if evening(t) else UNTIL)
