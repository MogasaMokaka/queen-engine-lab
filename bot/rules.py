"""Who we play next. Pure decisions without network, so they can be tested."""

from collections.abc import Sequence
from typing import Protocol

from bot.settings import (
    BASE,
    BOT_GAMES_PER_DAY,
    COMPUTER_GAMES_PER_DAY,
    EXTRA,
    FIRST_COMPUTER_LEVEL,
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


def time_for_computer(idle_seconds: float, computer_games_last_day: int) -> bool:
    """The computer steps in when no bot plays with us."""
    return idle_seconds >= SECONDS_BEFORE_COMPUTER and computer_games_last_day < COMPUTER_GAMES_PER_DAY


def computer_level(played: Sequence) -> int:
    """One level up after a win and down after a loss, so the games stay close.
    `played` is every finished computer game, oldest first."""
    if not played:
        return FIRST_COMPUTER_LEVEL
    step = {"win": 1, "loss": -1}.get(played[-1]["result"], 0)
    return min(max(played[-1]["computer"] + step, 1), 8)


def strength(played: Sequence) -> int:
    """Our Lichess strength from finished games, oldest first. Each result moves it towards
    the rating at which we would score half; early games move it more."""
    rating = float(FIRST_STRENGTH)
    counted = [g for g in played if g["opponent_rating"]]
    for n, g in enumerate(counted):
        expected = 1 / (1 + 10 ** ((g["opponent_rating"] - rating) / 400))
        points = {"win": 1.0, "draw": 0.5}.get(g["result"], 0.0)
        rating += max(24, 80 - 4 * n) * (points - expected)
    return round(min(max(rating, 1200), 3000))


def clock_allowed(base: int | None, increment: int | None) -> bool:
    if base is None or increment is None:
        return False
    fits = BASE[0] <= base <= BASE[1] and EXTRA[0] <= increment <= EXTRA[1]
    return fits and (base, increment) not in NEVER
