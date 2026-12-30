"""Texts for Telegram. Pure functions of saved games, so they are easy to test."""

import sqlite3
from datetime import date

from bot import draws
from bot.settings import LICHESS, read_env
from bot.store import Store, Tally, best_win, day_bounds, local_day, tally

HEAD = {"win": "✅ WON", "loss": "❌ LOST", "draw": "🤝 DREW"}


def signed(n: int) -> str:
    return f"+{n}" if n > 0 else str(n)


def opponent(row: sqlite3.Row) -> str:
    if row["computer"]:
        return f"🖥 {row['opponent']}"
    kind = {1: "bot", 0: "human"}.get(row["opponent_is_bot"], "player")
    rating = f", {row['opponent_rating']}" if row["opponent_rating"] else ""
    return f"{row['opponent']} ({kind}{rating})"


def link(row: sqlite3.Row) -> str:
    return f"{LICHESS}/{row['id']}"


def tv_link() -> str:
    return f"{LICHESS}/@/{read_env().get('LICHESS_USERNAME', '')}/tv"


def game_start(row: sqlite3.Row) -> str:
    mode = "rated" if row["rated"] else "casual"
    return "\n".join(
        [
            *(["🏆 Tournament game"] if row["arena"] else []),
            f"♟ PLAYING {opponent(row)}",
            f"Clock: {row['clock']} ({mode} {row['speed']})",
            f"Our colour: {row['colour']}",
            "",
            f"👀 Watch live: {link(row)}",
            f"📺 Watch all games: {tv_link()}",
        ]
    )


def score_lines(t: Tally) -> list[str]:
    return [
        f"Games: {t.games}",
        f"Won: {t.won}",
        f"Lost: {t.lost}",
        f"Drawn: {t.drawn}",
        f"Win rate: {t.win_rate}%",
    ]


def with_version(store: Store, rows: list[sqlite3.Row]) -> list[str]:
    """The score lines with the current engine version's own numbers beside the total."""
    now = store.version()
    total = score_lines(tally(rows))
    own = score_lines(tally([r for r in rows if r["version"] == now]))
    pairs = zip(total, own, strict=True)
    return [f"(total | version {now} only)", *[f"{a} | {b.split(': ')[1]}" for a, b in pairs]]


def today_command(store: Store, day: date) -> str:
    rows = store.counted(*day_bounds(day))
    lines = ["📊 Today", *with_version(store, rows), f"Streak: {tally(rows).streak}"]
    return "\n".join(lines + computer_lines(store, *day_bounds(day)))


def today(store: Store, day: date) -> str:
    """The short score inside each game message."""
    t = tally(store.counted(*day_bounds(day)))
    lines = ["📊 Today", *score_lines(t), f"Streak: {t.streak}"]
    return "\n".join(lines + computer_lines(store, *day_bounds(day)))


def computer_lines(store: Store, start: float = 0, end: float = 1e12) -> list[str]:
    """Games against Lichess's computer, never mixed into the main score."""
    rows = store.counted(start, end, computer=True)
    return [side_line("🖥 Computer", rows) + " (not in the score)"] if rows else []


def ending(row: sqlite3.Row) -> str:
    text = row["ending"]
    if text in {"Checkmate"}:
        return f"{text} in {row['moves']} moves"
    return f"{text} ({row['moves']} moves)"


def rating_line(row: sqlite3.Row) -> str:
    if not row["rated"]:
        return "Rating: unchanged (casual game)"
    if row["rating"] is None:
        return "Rating: not known yet"
    change = f" ({signed(row['rating_diff'])})" if row["rating_diff"] is not None else ""
    return f"Rating: {row['rating']}{change}"


def game_end(store: Store, row: sqlite3.Row) -> str:
    if row["result"] == "aborted":
        return f"🚫 ABORTED vs {opponent(row)}\nThis game does not count.\n\n🔗 {link(row)}"
    queen = f"move {row['queen_move']}" if row["queen_move"] else "never moved"
    return "\n".join(
        [
            f"{HEAD[row['result']]} vs {opponent(row)}",
            ending(row),
            rating_line(row),
            f"Queen out: {queen}",
            "",
            today(store, local_day(row["ended_at"])),
            "",
            f"🔗 {link(row)}",
        ]
    )


def side_line(name: str, rows: list[sqlite3.Row]) -> str:
    t = tally(rows)
    return (
        f"{name}: {t.games} game{'' if t.games == 1 else 's'} ({t.won} won, {t.lost} lost, {t.drawn} drawn)"
    )


def rating_change(rows: list[sqlite3.Row]) -> list[str]:
    latest = {r["speed"]: r["rating"] for r in rows if r["rated"] and r["rating"] is not None}
    change = tally(rows).rating_change
    if not latest:
        return ["Rating change: none (no rated games)"]
    return [
        f"Rating {speed}: {rating - change.get(speed, 0)} at the start, {rating} now"
        f" ({signed(change.get(speed, 0))})"
        for speed, rating in sorted(latest.items())
    ]


def queen_lines(rows: list[sqlite3.Row]) -> list[str]:
    if not rows:
        return []
    moves = [r["queen_move"] for r in rows if r["queen_move"]]
    average = f"{sum(moves) / len(moves):.1f}" if moves else "none"
    out = round(100 * sum(r["queen_out_by_6"] or 0 for r in rows) / len(rows))
    castled = round(100 * sum(r["castled"] or 0 for r in rows) / len(rows))
    return [
        f"👑 First queen move: {average} (average)",
        f"👑 Queen out by move 6: {out}%",
        f"👑 Castled: {castled}%",
    ]


def clocks_in(rows: list[sqlite3.Row]) -> list[str]:
    """Every clock that was played, shortest first."""
    seen = {r["clock"] for r in rows if r["clock"] and "+" in r["clock"]}
    return sorted(seen, key=lambda c: [float(x) for x in c.split("+")])


def body(rows: list[sqlite3.Row], score: list[str] | None = None) -> list[str]:
    best = best_win(rows)
    return [
        *(score or score_lines(tally(rows))),
        *rating_change(rows),
        f"Best win: {opponent(best)}" if best else "Best win: none",
        side_line("Humans", [r for r in rows if not r["opponent_is_bot"]]),
        side_line("Bots", [r for r in rows if r["opponent_is_bot"]]),
        *[f"⏱ {side_line(c, [r for r in rows if r['clock'] == c])}" for c in clocks_in(rows)],
        *queen_lines(rows),
    ]


def all_time(store: Store) -> str:
    return "\n".join(["🏆 All time", *body(store.counted()), *computer_lines(store)])


def short_all_time(store: Store) -> list[str]:
    t = tally(store.counted())
    return [
        "🏆 All time",
        f"Games: {t.games} ({t.won} won, {t.lost} lost, {t.drawn} drawn)",
        f"Win rate: {t.win_rate}%",
        *computer_lines(store),
    ]


def daily_summary(store: Store, day: date) -> str:
    rows = store.counted(*day_bounds(day))
    now = store.version()
    own = [r for r in store.counted() if r["version"] == now]
    return "\n".join(
        [
            f"🌙 Daily summary, {day:%d %b %Y}",
            *body(rows, with_version(store, rows)),
            *computer_lines(store, *day_bounds(day)),
            *draws.summary(store, *day_bounds(day)),
            "",
            *short_all_time(store),
            f"{side_line(f'Version {now}', own)}, win rate {tally(own).win_rate}%",
        ]
    )


def weekly_summary(store: Store, monday: date, sunday: date) -> str:
    start, end = day_bounds(monday)[0], day_bounds(sunday)[1]
    rows = store.counted(start, end)
    days: dict[date, list[sqlite3.Row]] = {}
    for r in rows:
        days.setdefault(local_day(r["ended_at"]), []).append(r)

    def merit(item: tuple[date, list[sqlite3.Row]]) -> tuple[int, int]:
        t = tally(item[1])
        return t.won - t.lost, t.won

    best = max(days.items(), key=merit, default=None)
    lines = [
        f"📅 Weekly summary, {monday:%d %b} to {sunday:%d %b %Y}",
        *body(rows),
        *computer_lines(store, start, end),
    ]
    if best:
        t = tally(best[1])
        lines.append(f"Best day: {best[0]:%A} ({t.won} won, {t.lost} lost, {t.drawn} drawn)")
    return "\n".join([*lines, "", *short_all_time(store)])


def last_game(store: Store) -> str:
    rows = sorted(store.counted() + store.counted(computer=True), key=lambda r: r["ended_at"])
    return game_end(store, rows[-1]) if rows else "No finished games yet."


# Command and description: the Menu button and /help both come from this list.
COMMANDS = {
    "today": "Today's score",
    "status": "What the bot is doing now",
    "last": "The last finished game",
    "stats": "Today in detail",
    "alltime": "The full record",
    "watch": "Link to watch the bot live",
    "pause": "Finish this game, then rest",
    "resume": "Start playing again",
    "away": "Quiet mode: play on, one summary a day",
    "back": "End the quiet mode",
    "help": "List of all commands",
}
HELP = "\n".join(["🤖 Commands", *[f"/{name}: {text}" for name, text in COMMANDS.items()]])


def split(text: str, most: int = 3900) -> list[str]:
    """Telegram takes at most 4096 characters in one message. Cuts between lines."""
    parts = [""]
    for line in text.split("\n"):
        if parts[-1] and len(parts[-1]) + len(line) + 1 > most:
            parts.append("")
        parts[-1] += ("\n" if parts[-1] else "") + line[:most]
    return parts
