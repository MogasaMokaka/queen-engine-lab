"""The bot's memory: one row per game, keyed by game ID, so nothing is counted twice.

Every number shown on Telegram is calculated from these rows each time.
"""

import contextlib
import json
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from bot.settings import DB, TZ

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    ended_at REAL,
    opponent TEXT NOT NULL,
    opponent_is_bot INTEGER,
    computer INTEGER NOT NULL DEFAULT 0,  -- Stockfish level when Lichess's own computer played, else 0
    opponent_rating INTEGER,
    colour TEXT,
    speed TEXT,
    clock TEXT,
    rated INTEGER,
    done INTEGER NOT NULL DEFAULT 0,      -- our client finished playing it
    result TEXT,                          -- win, loss, draw or aborted; empty while playing
    ending TEXT,
    lost_on_time INTEGER NOT NULL DEFAULT 0,
    moves INTEGER,
    rating INTEGER,                       -- our rating after the game
    rating_diff INTEGER,
    queen_move INTEGER,
    queen_out_by_6 INTEGER,
    castled INTEGER,
    start_tried INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER,
    end_sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (
    key TEXT PRIMARY KEY, text TEXT NOT NULL, created REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS offers (       -- our challenges to bots and what they answered
    time REAL NOT NULL, bot TEXT NOT NULL, base INTEGER, increment INTEGER, rated INTEGER, answer TEXT
);
"""


class Store:
    """Small wrapper over SQLite. Each thread or process opens its own."""

    def __init__(self, path: Path = DB) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.know_versions()

    def know_versions(self) -> None:
        """Every game carries the engine version that played it. Added later, so older games
        are filled in from the time of the last change."""
        if "version" not in [c["name"] for c in self.db.execute("PRAGMA table_info(games)")]:
            # Another of our programs may add it at the same moment.
            with contextlib.suppress(sqlite3.OperationalError):
                self.db.execute("ALTER TABLE games ADD COLUMN version TEXT")
        if "arena" not in [c["name"] for c in self.db.execute("PRAGMA table_info(games)")]:
            with contextlib.suppress(sqlite3.OperationalError):
                self.db.execute("ALTER TABLE games ADD COLUMN arena TEXT")  # tournament ID
        if self.where("version IS NULL LIMIT 1"):
            old = (self.get("previous_version") or {}).get("name", "1")
            changed = self.get("swapped_at", 0)
            self.db.execute(
                "UPDATE games SET version = CASE WHEN started_at < ? THEN ? ELSE ? END WHERE version IS NULL",
                (changed, old, self.version()),
            )

    def version(self) -> str:
        """The engine version that plays now."""
        return (self.get("version") or {}).get("name", "1")

    def close(self) -> None:
        self.db.close()

    # --- small facts: paused, stopping, heartbeat and so on
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM facts WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        self.db.execute(
            "INSERT INTO facts VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    # --- alerts wait here until Telegram works
    def alert(self, key: str, text: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO alerts VALUES (?, ?, ?, 0)", (key, text, time.time()))

    def sent(self, key: str, text: str) -> None:
        """A report that went out another way: kept with the others, never sent again."""
        self.db.execute("INSERT OR IGNORE INTO alerts VALUES (?, ?, ?, 1)", (key, text, time.time()))

    def open_alerts(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM alerts WHERE sent=0 ORDER BY created").fetchall()

    def alert_sent(self, key: str, sent: int = 1) -> None:
        self.db.execute("UPDATE alerts SET sent=? WHERE key=?", (sent, key))

    # --- games
    def add_game(self, game_id: str, opponent: str, **fields) -> None:
        """Remember a game. A repeated start event changes nothing."""
        row = {
            "id": game_id,
            "opponent": opponent,
            "started_at": time.time(),
            "version": self.version(),
            **fields,
        }
        names, marks = ", ".join(row), ", ".join("?" * len(row))
        self.db.execute(f"INSERT OR IGNORE INTO games ({names}) VALUES ({marks})", tuple(row.values()))

    def update_game(self, game_id: str, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE games SET {sets} WHERE id=?", (*fields.values(), game_id))

    def game(self, game_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()

    def where(self, condition: str, args: Iterable = ()) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM games WHERE {condition}", tuple(args)).fetchall()

    def counted(self, start: float = 0, end: float = 1e12, computer: bool = False) -> list[sqlite3.Row]:
        """Finished games in [start, end), oldest first. Aborted games never count.
        Games against Lichess's computer are kept apart and only returned on request."""
        kind = "computer > 0" if computer else "computer = 0"
        finished = "result IN ('win','loss','draw') AND ended_at >= ? AND ended_at < ?"
        return self.where(f"{kind} AND {finished} ORDER BY ended_at, id", (start, end))

    def rating_before(self, when: float) -> int | None:
        """Our Lichess rating after the last rated game that ended before this moment."""
        rows = self.where(
            "computer=0 AND rated=1 AND rating IS NOT NULL AND ended_at < ? ORDER BY ended_at DESC LIMIT 1",
            (when,),
        )
        return rows[0]["rating"] if rows else None

    def bot_games_last_day(self) -> int:
        day_ago = (time.time() - 86_400,)
        return len(self.where("opponent_is_bot=1 AND computer=0 AND started_at > ?", day_ago))

    def bot_game_times(self) -> list[float]:
        day_ago = (time.time() - 86_400,)
        rows = self.where("opponent_is_bot=1 AND computer=0 AND started_at > ?", day_ago)
        return [r["started_at"] for r in rows]

    def computer_games_last_day(self) -> int:
        return len(self.where("computer>0 AND started_at > ?", (time.time() - 86_400,)))

    def challenges_last_day(self) -> list[float]:
        return [t for t in self.get("challenges", []) if t > time.time() - 86_400]

    def challenge_sent(self) -> None:
        self.set("challenges", [*self.challenges_last_day(), time.time()])

    def add_answer(self, bot: str, clock: tuple[int, int], rated: bool, answer: str) -> None:
        self.db.execute(
            "INSERT INTO offers VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), bot, *clock, int(rated), answer.lower()),
        )

    def answers(self, days: int = 60) -> list[sqlite3.Row]:
        since = time.time() - days * 86_400
        return self.db.execute("SELECT * FROM offers WHERE time > ? ORDER BY time", (since,)).fetchall()

    def recent_opponents(self, count: int) -> list[sqlite3.Row]:
        return self.where("1 ORDER BY started_at DESC LIMIT ?", (count,))


def day_bounds(day: date) -> tuple[float, float]:
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def local_day(timestamp: float) -> date:
    return datetime.fromtimestamp(timestamp, TZ).date()


@dataclass
class Tally:
    games: int
    won: int
    lost: int
    drawn: int
    streak: str
    rating_change: dict[str, int]  # by speed, rated games only

    @property
    def win_rate(self) -> int:
        return round(100 * self.won / self.games) if self.games else 0


def tally(rows: list[sqlite3.Row]) -> Tally:
    results = [r["result"] for r in rows]
    change: dict[str, int] = {}
    for r in rows:
        if r["rated"] and r["rating_diff"] is not None:
            change[r["speed"]] = change.get(r["speed"], 0) + r["rating_diff"]
    streak = "none"
    if results:
        length = 0
        for x in reversed(results):
            if x != results[-1]:
                break
            length += 1
        one, many = {"win": ("win", "wins"), "loss": ("loss", "losses"), "draw": ("draw", "draws")}[
            results[-1]
        ]
        streak = f"{length} {one if length == 1 else many}"
    return Tally(
        len(rows), results.count("win"), results.count("loss"), results.count("draw"), streak, change
    )


def best_win(rows: list[sqlite3.Row], self_name: str = "jaqcusbot") -> sqlite3.Row | None:
    low = self_name.lower()
    wins = [
        r
        for r in rows
        if r["result"] == "win" and (r["opponent"] or "").lower() != low
    ]
    return max(wins, key=lambda r: r["opponent_rating"] or 0, default=None)
