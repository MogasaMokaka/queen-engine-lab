"""Who we play next. Pure decisions without network, so they can be tested."""

from collections.abc import Sequence
from typing import Protocol

from bot.settings import (
    BASE,
    BOT_GAMES_PER_DAY,
    COMPUTER_GAMES_PER_DAY,
    COMPUTERS_IN_A_ROW,
    EXTRA,
    FIRST_STRENGTH,
    HUMAN_STREAK,
    MIN_BATTERY,
    NEVER,
    SECONDS_BEFORE_COMPUTER,
    TESTS_BATTERY,
)


class Challenger(Protocol):
    name: str
    is_bot: bool


class Challenge(Protocol):
    id: str
    challenger: Challenger


def blocked_because(
    paused: bool,
    power: tuple[bool, int],
    stopping: bool,
    restarting: bool = False,
    training: bool = False,
) -> str:
    """Why no new game may start now, or an empty string."""
    if stopping:
        return "stopping"
    if restarting:  # before "paused": a paused bot must still change to a new engine
        return "restarting"
    if paused:
        return "paused"
    if training:
        return "training hours"
    unplugged, percent = power
    return "battery is low" if unplugged and percent <= MIN_BATTERY else ""


def tests_may_run(power: tuple[bool, int]) -> bool:
    unplugged, percent = power
    return not unplugged or percent > TESTS_BATTERY


def stay_awake(
    power: tuple[bool, int], connected: bool, in_game: bool, may_play: bool, testing: bool = False
) -> bool:
    """On battery the laptop may sleep, unless we can really play: that needs internet, and
    a game in progress or enough charge for the next one. Or unless tests are due and there is
    enough charge for them. On the charger it never sleeps."""
    unplugged, percent = power
    if testing and tests_may_run(power):
        return True
    return not unplugged or (connected and (in_game or (may_play and percent > MIN_BATTERY)))


def human_on_a_streak(recent: Sequence) -> str | None:
    """The human who played all of our last few games, if there is one."""
    last = recent[:HUMAN_STREAK]
    if len(last) < HUMAN_STREAK or any(r["opponent_is_bot"] != 0 for r in last):
        return None
    names = {r["opponent"].lower() for r in last}
    return names.pop() if len(names) == 1 else None


def order(queue: Sequence[Challenge], streaker: str | None) -> list[Challenge]:
    """Humans first in order of arrival, then bots. A human who already had their
    games in a row goes last, but still plays if nobody else is waiting."""

    def place(c: Challenge) -> int:
        if streaker and c.challenger.name.lower() == streaker:
            return 2
        return 1 if c.challenger.is_bot else 0

    return sorted(queue, key=place)


def may_play_bot(bot_games_last_day: int) -> bool:
    return bot_games_last_day < BOT_GAMES_PER_DAY


def computers_in_a_row(recent: Sequence) -> int:
    """How many of our last games, newest first, were against the computer without a break."""
    return next((n for n, r in enumerate(recent) if not r["computer"]), len(recent))


def time_for_computer(
    idle_seconds: float, computer_games_last_day: int, in_a_row: int = 0, free_bots: int = 0, few: int = 8
) -> bool:
    """The computer steps in when no bot plays with us. Its few games a day are kept for quiet
    hours: while many bots are free it plays once, then a bot must come first.
    `free_bots`: how many we could still ask now."""
    if idle_seconds < SECONDS_BEFORE_COMPUTER or computer_games_last_day >= COMPUTER_GAMES_PER_DAY:
        return False
    most = 1 if free_bots >= few else COMPUTERS_IN_A_ROW
    return not free_bots or in_a_row < most


def strength(played: Sequence, start: int | None = None) -> int:
    """Where to look for opponents. Begins at our rating when this version went live and moves
    with every result, much faster than Lichess's own rating, so that we soon meet our equals."""
    rating = float(start or FIRST_STRENGTH)
    counted = [g for g in played if g["opponent_rating"]]
    for n, g in enumerate(counted):
        expected = 1 / (1 + 10 ** ((g["opponent_rating"] - rating) / 400))
        points = {"win": 1.0, "draw": 0.5}.get(g["result"], 0.0)
        rating += max(40, 160 - 10 * n) * (points - expected)
    return round(min(max(rating, 1200), 3200))


def clock_allowed(base: int | None, increment: int | None) -> bool:
    if base is None or increment is None:
        return False
    fits = BASE[0] <= base <= BASE[1] and EXTRA[0] <= increment <= EXTRA[1]
    return fits and (base, increment) not in NEVER
