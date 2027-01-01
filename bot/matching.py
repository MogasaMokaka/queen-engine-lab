"""Which bot to challenge, and for which game. Pure decisions without network.

Every offer and its answer is kept (table `offers`), so we learn what each bot accepts.
"""

import random
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

# Games we offer: (seconds, extra seconds a move) and how many minutes one usually takes.
GAMES = {
    (60, 1): 3.5,
    (120, 1): 5.5,
    (180, 0): 5.5,
    (180, 2): 8.0,
    (300, 0): 8.0,
    (300, 3): 13.0,
    (600, 0): 14.0,
    (600, 5): 22.0,
    (900, 10): 39.0,
    (1800, 0): 51.0,
    (1800, 20): 78.0,
}
# Rated ones of these are asked for first. 3+0 comes back when the engine uses its clock better there.
FIRST_GAMES = {(180, 2), (300, 0), (300, 3)}
# The owner, 30 December: a rating in every main speed. The clocks we ask for, by Lichess's classes.
CLOCKS = {
    "bullet": {(120, 1), (60, 1)},
    "blitz": FIRST_GAMES,
    "rapid": {(600, 0), (600, 5), (900, 10)},
    "classical": {(1800, 0), (1800, 20)},
}
MIX = {"blitz": 0.5, "rapid": 0.25, "bullet": 0.25}  # share of the day's games
MORNING = {"blitz": 0.5, "rapid": 0.5}  # until noon
NOON = 12
CLASSICAL_A_DAY = 1  # that we ask for, in the afternoon; we accept one more
USUAL = 22  # minutes: the longest game apart from 15+10 and the classical ones
LOWEST = 2000  # never weaker bots than this
MOSTLY = 0.8  # so often a bot from the middle of our range, while one is free
FEW_GAMES = 15  # Lichess gives new bots 3000; that says nothing yet
FEW = 8  # fewer free bots than this: a quiet hour
HOUR, DAY = 3600, 86_400
NO_FOLLOW_UP = {"later", "full", "nobot", "onlybot", "standard", "variant"}


def clock_name(base: int, increment: int) -> str:
    return f"{base / 60:g}+{increment}"


def minutes(base: int, increment: int) -> float:
    """How long a game usually takes."""
    return GAMES.get((base, increment), (1.7 * base + 80 * increment) / 60)


def speed(base: int, increment: int) -> str:
    """Lichess's own classes, by the length of a game of 40 moves."""
    length = base + 40 * increment
    return (
        "bullet" if length < 180 else "blitz" if length < 480 else "rapid" if length < 1500 else "classical"
    )


@dataclass
class Offer:
    clock: tuple[int, int]
    rated: bool
    answer: str  # "yes", "silent" or Lichess's reason for the refusal in small letters
    time: float


@dataclass
class Memory:
    """What bots answered before, from the oldest to the newest offer."""

    offers: dict[str, list[Offer]] = field(default_factory=dict)

    @classmethod
    def read(cls, rows: Iterable) -> "Memory":
        out = cls()
        for r in rows:
            offer = Offer((r["base"], r["increment"]), bool(r["rated"]), r["answer"], r["time"])
            out.offers.setdefault(r["bot"].lower(), []).append(offer)
        return out

    def of(self, bot: str) -> list[Offer]:
        return self.offers.get(bot.lower(), [])

    def popularity(self, clock: tuple[int, int]) -> float:
        """Share of all our offers of this game that were accepted, careful with few."""
        seen = [
            o
            for v in self.offers.values()
            for o in v
            if o.clock == clock and o.answer not in {"silent", "full"}
        ]
        return (2 + sum(o.answer == "yes" for o in seen)) / (4 + len(seen))


def leave_alone(offers: Sequence[Offer], now: float) -> bool:
    """Bots that would only cost us time: no bots wanted, busy, silent, or refused twice."""
    if not offers:
        return False
    last = offers[-1]
    age = now - last.time
    if last.answer in {"nobot", "onlybot", "standard", "variant"}:
        return age < 30 * DAY
    if last.answer == "later":
        return age < HOUR
    if last.answer == "full":  # it has played its 100 games against bots for today
        return age < 3 * HOUR
    if last.answer == "silent":
        twice = len(offers) > 1 and offers[-2].answer == "silent"
        return age < (DAY if twice else 3 * HOUR)
    return len(offers) > 1 and age < DAY and "yes" not in {last.answer, offers[-2].answer}


def refused(offers: Sequence[Offer], clock: tuple[int, int], rated: bool, now: float) -> bool:
    """Has this bot, in the last two weeks, said something that rules this game out?"""
    for o in offers:
        if now - o.time > 14 * DAY or o.answer in {"yes", "silent", "later", "full"}:
            continue
        if o.answer == "casual" and rated or o.answer == "rated" and not rated:
            return True
        if o.answer == "timecontrol" and o.clock == clock:
            return True
        if o.answer == "toofast" and GAMES[clock] <= GAMES.get(o.clock, 0):
            return True
        if o.answer == "tooslow" and GAMES[clock] >= GAMES.get(o.clock, 99):
            return True
        if (o.clock, o.rated) == (clock, rated) and o.answer not in {"casual", "rated"}:
            return True
    return False


@dataclass
class Choice:
    clock: tuple[int, int]
    rated: bool
    score: float


def best_games(
    bot: dict, memory: Memory, now: float, longest: float = 99, gap: float = 0, casual: bool = False
) -> list[Choice]:
    """What this bot will most likely accept, best first; rated wherever that is possible.
    `gap`: minutes from one game to the next that make our daily games last until the evening;
    longer games are better then. `longest`: no game may take more minutes than this."""
    offers = memory.of(bot["username"])
    perfs = bot.get("perfs", {})
    played = {s: perfs.get(s, {}).get("games", 0) for s in CLOCKS}
    everything = sum(played.values()) or 1
    out = []
    for clock, minutes in GAMES.items():
        kind = speed(*clock)
        if minutes > longest or not played[kind]:
            continue
        rated = not casual and not refused(offers, clock, True, now)
        if not rated and refused(offers, clock, False, now):
            continue
        score = memory.popularity(clock) * (0.25 + played[kind] / everything)
        if any(o.answer == "yes" and o.clock == clock for o in offers):
            score *= 3
        elif any(o.answer == "yes" for o in offers):
            score *= 1.5
        if gap > minutes:
            score *= (minutes / gap) ** 2
        out.append(Choice(clock, rated, score))
    return sorted(out, key=lambda c: -c.score)


def follow_up(bot: dict, memory: Memory, last: Offer, now: float, longest: float = 99) -> Choice | None:
    """One other game after a refusal. `memory` holds that refusal already."""
    if last.answer in NO_FOLLOW_UP or last.answer in {"yes", "silent"}:
        return None
    if last.answer in {"casual", "rated"}:
        return Choice(last.clock, last.answer == "rated", 1)
    kinds = {speed(*last.clock), "blitz"}  # not suddenly a bullet or a classical game
    others = [c for c in best_games(bot, memory, now, longest) if c.clock != last.clock]
    others = [c for c in others if speed(*c.clock) in kinds]
    if not others:
        return None
    # No reason given for a rated game: change both, the clock and the rating.
    if last.answer == "generic" and last.rated:
        return Choice(others[0].clock, False, 1)
    return others[0]


@dataclass(frozen=True)
class Range:
    """Whom we ask. The owner, 29 December, at a rating of 2355: 2300 to 2850, mostly 2400 to
    2700. It moves up with our rating, and never below these numbers."""

    low: int = 2300
    high: int = 2850
    core_low: int = 2400
    core_high: int = 2700

    @classmethod
    def at(cls, rating: int | None) -> "Range":
        up = max(0, (rating or 0) - 2355)
        return cls(2300 + up, 2850 + up, 2400 + up, 2700 + up)


def in_range(bot: dict, clock: tuple[int, int], low: int, high: int) -> bool:
    perf = bot.get("perfs", {}).get(speed(*clock), {})
    new = perf.get("prov") and perf.get("games", 0) < FEW_GAMES
    return not new and low <= perf.get("rating", 0) <= high


def candidates(
    bots: Sequence[dict],
    memory: Memory,
    skip: set[str],
    now: float,
    longest: float = 99,
    gap: float = 0,
    first: bool = False,
    only: tuple[int, int] | None = None,
    wanted_range: Range = Range(),
    weaker: bool = False,
    dice: random.Random | None = None,
    casual: bool = False,
    clocks: set[tuple[int, int]] | None = None,
) -> list[tuple[dict, Choice]]:
    """Bots in our range and a game for each. `first`: only rated games of the usual blitz clocks,
    or of `clocks`. Without it: any game of `clocks`, but not the longest. `only`: just this clock,
    for a trial. `casual`: never a rated game. `weaker`: bots below our range too, when nobody in it
    accepts."""
    out, low = [], min(LOWEST, wanted_range.low) if weaker else wanted_range.low
    for bot in bots:
        name = bot["username"]
        if name.lower() in skip or leave_alone(memory.of(name), now):
            continue
        choices = best_games(bot, memory, now, longest, gap, casual)
        fitting = [c for c in choices if in_range(bot, c.clock, low, wanted_range.high)]
        if first:
            wanted = {only} if only else clocks or FIRST_GAMES
            fitting = [c for c in fitting if c.rated != casual and c.clock in wanted]
        else:
            allowed = clocks or set(GAMES)
            fitting = [c for c in fitting if GAMES[c.clock] <= USUAL and c.clock in allowed]
        if fitting:
            # Mostly the likeliest game, but others too: that is how we learn what bots accept.
            chosen = dice.choices(fitting, [c.score for c in fitting])[0] if dice else fitting[0]
            out.append((bot, chosen))
    return sorted(out, key=lambda x: -x[1].score)


def pick(
    found: Sequence[tuple[dict, Choice]], dice: random.Random, wanted_range: Range = Range()
) -> tuple[dict, Choice] | None:
    """Mostly from the middle of our range, then rather stronger than weaker bots. Among those
    mostly the likeliest to accept, but not always the same ones."""

    def rating(x: tuple[dict, Choice]) -> int:
        return x[0]["perfs"][speed(*x[1].clock)]["rating"]

    r = wanted_range
    core = [x for x in found if r.core_low <= rating(x) <= r.core_high]
    others = [x for x in found if x not in core and rating(x) >= r.low]
    groups = [core, others] if dice.random() < MOSTLY else [others, core]
    group = next((g for g in groups if g), list(found))
    return dice.choices(group, [x[1].score ** 2 for x in group])[0] if group else None


def next_speed(played: dict[str, int], hour: int, tournament_ahead: bool, bullet: bool) -> str:
    """The speed that is furthest behind its share of today's games against bots. `bullet`: whether
    our clock is safe there."""
    if hour >= NOON and not tournament_ahead and played.get("classical", 0) < CLASSICAL_A_DAY:
        return "classical"
    shares = dict(MORNING if hour < NOON else MIX)
    if not bullet:
        shares.pop("bullet", None)
    games = 1 + sum(played.get(s, 0) for s in shares)
    return max(shares, key=lambda s: shares[s] / sum(shares.values()) * games - played.get(s, 0))


def minutes_between(games_left: int, seconds_left: float) -> float:
    """How far apart games must start so that they last until the evening."""
    return seconds_left / 60 / games_left if games_left > 0 else 1e9


def must_wait(gap: float, since_last_start: float) -> bool:
    """Even the longest games would use up our daily games too early: leave a pause."""
    return gap > USUAL and since_last_start < 60 * gap


def coming_back(times: Sequence[float], seconds_left: float, now: float | None = None) -> int:
    """Lichess counts the last 24 hours. What we did yesterday leaves that window during today,
    and may be done again before the evening."""
    now = now or time.time()
    return sum(now - DAY < t <= now - DAY + seconds_left for t in times)


def may_send(sent: Sequence[float], per_day: int, seconds_left: float, now: float | None = None) -> bool:
    """Spreads the challenges we may send over the rest of the day, in bursts when needed."""
    now = now or time.time()
    left = per_day - len(sent)
    quarter = sum(t > now - 900 for t in sent)
    until_evening = left + coming_back(sent, seconds_left, now)
    return left > 0 and quarter < 5 + 2 * 900 * until_evening / max(seconds_left, 900)
