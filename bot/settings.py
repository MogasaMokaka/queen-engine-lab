"""Paths, limits and secrets. Secrets come from .env only and are never printed."""

import os
from datetime import timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
LOGS = ROOT / "logs"
GAMES = ROOT / "games"  # one PGN file per game
DB = STATE / "bot.db"
CLIENT = Path(os.environ.get("LICHESS_BOT_DIR", ROOT.parent / "lichess-bot"))
LIVE = ROOT.parent / "queen-tools" / "live"  # every engine version stays here
LIVE_ENGINE = LIVE / "queen-engine.exe"  # the first one

# The laptop's time is UTC+3 all year, so no time zone database is needed.
TZ = timezone(timedelta(hours=3), "EAT")
SUMMARY_HOUR = 21
MORNING_HOUR = 8
PLAY_FROM, PLAY_UNTIL = 8, 23  # hours for Lichess; the rest is for tests and training

# Lichess allows 100 bot-vs-bot games a day (lila, modules/bot/BotLimit.scala, key bot.vsBot.day).
BOT_GAMES_PER_DAY = 90
# Computer games do not count there, but bots may start only 20 a day (lila, Limiters.scala, setupBotAi).
COMPUTER_GAMES_PER_DAY = 18
# Challenges to bots: 200 a day and 25 a minute (lila, Limiters.scala, challengeUser).
CHALLENGES_PER_DAY = 180
SECONDS_BETWEEN_CHALLENGES = 3
SECONDS_FOR_ANSWER = 15  # then the challenge is taken back and the next bot is asked
SECONDS_AFTER_GAME = 1
SECONDS_FOR_OUR_RANGE = 120  # nobody in our range accepted for this long: ask weaker bots too
SECONDS_FOR_WEAKER = 60  # then this long before the computer
SECONDS_BEFORE_COMPUTER = 120  # no bot accepted for this long: play the computer
COMPUTERS_IN_A_ROW = 2  # then only bots, as long as one can be asked; 1 when many bots are free
COMPUTER_LEVEL = 8  # the strongest
# 0 plays for strength only; 100 brings the queen out first.
QUEEN_STYLE = 0
LIVE_CORES = (0, 2)  # only the live bot, Windows and the user; tests stay on the others
# Opponents are chosen by our own results, not by the 3000 Lichess gives to new bots:
# at first around our rating, then around the strength our finished games show.
FIRST_STRENGTH = 2050
# Challenges we accept: seconds on the clock and extra seconds a move. What we offer ourselves
# is in matching.py.
BASE, EXTRA, NEVER = (60, 1800), (0, 20), {(60, 0)}
TEAM = "active-bot-arena"  # we play its tournaments, see arena.py
HUMAN_STREAK = 5  # games in a row for one human while others wait
TESTS_BATTERY = 50  # percent; on battery, tests go on only above this
MIN_BATTERY = 40  # percent; at or below this no new games start on battery
RECENT_BOTS = 5  # do not challenge the last few bots again

LICHESS = "https://lichess.org"
USER_AGENT = "queen-engine-bot/1.0"


def read_env(path: Path = ROOT / ".env") -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    return values


def save_env(key: str, value: str, path: Path = ROOT / ".env") -> None:
    """Set one key in .env and leave every other line as it is."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    lines = [f"{key}={value}" if x.partition("=")[0].strip() == key else x for x in lines]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def dry_run() -> bool:
    """True during tests: nothing may be sent anywhere."""
    return os.environ.get("QUEEN_DRY_RUN") == "1"
