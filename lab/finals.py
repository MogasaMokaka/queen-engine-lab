"""When the matches of a new version are played, and what they are called.

The owner, 29 December: every new version needs two matches against the live one on GitHub. First
the fast final match, which it must win. Then a long one (lab/long_match.py), with the clock and
the thinking power of real games, which it must win too. The long one takes about two hours and
must be over before 07:00, so the night's fast match starts at 03:45. Whatever is not ready by
then waits for the next night.

SPECIAL holds times in which the owner wants a version as soon as there is a reason for one: a
network from the Leela data that won its test. In the evening of 29 December the first win starts its
matches at once, so that there is a safe version early. The slot after it is for a stronger network
of the big training session: all of those are tested first, but not beyond HURRY.
"""

from datetime import datetime, timedelta

from bot.settings import TZ

FROM, UNTIL = 3 * 60 + 45, 5 * 60  # minutes after midnight, laptop time: the fast match starts
LONG_UNTIL = 7 * 60  # the long match is over, or the version waits
SPECIAL = {
    "2026-12-29-late": (datetime(2026, 12, 29, 17, tzinfo=TZ), datetime(2026, 12, 29, 22, 30, tzinfo=TZ)),
    "2026-12-30-night": (
        datetime(2026, 12, 29, 22, 30, tzinfo=TZ),
        datetime(2026, 12, 30, 3, 30, tzinfo=TZ),
    ),
    "2026-12-31-v7": (datetime(2026, 12, 31, 9, tzinfo=TZ), datetime(2027, 1, 3, 23, 59, tzinfo=TZ)),
}
AT_ONCE = {"2026-12-29-late", "2026-12-31-v7"}  # the first win is enough
HURRY = 60, FROM  # minutes after midnight: now the best network so far has to do
REASON = "N_leela"


def minute_of(t: datetime) -> int:
    return t.hour * 60 + t.minute


def special(t: datetime | None = None) -> str:
    t = t or datetime.now(TZ)
    return next((n for n, (start, end) in SPECIAL.items() if start <= t < end), "")


def name(t: datetime | None = None) -> str:
    """Of the matches that belong to this time: "2026-12-30", or "2026-12-29-late"."""
    t = t or datetime.now(TZ)
    return special(t) or str(t.date())


def due(waiting: list[str], left: list[str], t: datetime | None = None) -> bool:
    """Is it time for the fast match? `waiting`: proven, but not live yet. `left`: tests to come."""
    t = t or datetime.now(TZ)
    if not waiting:
        return False
    if FROM <= minute_of(t) < UNTIL:
        return True
    slot, left = special(t), [x for x in left if x.startswith(REASON)]
    enough = slot in AT_ONCE or not left or HURRY[0] <= minute_of(t) < HURRY[1]
    return bool(slot) and any(x.startswith(REASON) for x in waiting) and enough


def near(t: datetime | None = None) -> bool:
    """No long steps now: they would hold up the match."""
    return FROM - 60 <= minute_of(t or datetime.now(TZ)) < UNTIL


def over(t: datetime | None = None) -> bool:
    """Too late to play the fast match on: what was played has to do."""
    return UNTIL <= minute_of(t or datetime.now(TZ)) < 12 * 60


def deadline(t: datetime | None = None) -> datetime:
    """The next 07:00."""
    t = t or datetime.now(TZ)
    end = t.replace(hour=LONG_UNTIL // 60, minute=LONG_UNTIL % 60, second=0, microsecond=0)
    return end if t < end else end + timedelta(days=1)
