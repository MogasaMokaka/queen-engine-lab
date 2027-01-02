"""What the background work is doing, in plain words, for /status and the morning message."""

import csv
import time
from datetime import date, timedelta

from bot.settings import MORNING_HOUR, PLAY_UNTIL, ROOT
from bot.store import Store, day_bounds

RESULTS = ROOT / "lab" / "results" / "matches.csv"


def duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    hours = minutes / 60
    return f"{hours:.0f} h" if hours < 48 else f"{hours / 24:.0f} days"


def outcome(name: str) -> str:
    """The measured result of a match, as saved."""
    if RESULTS.exists():
        with RESULTS.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                if row["match"] == name:
                    verdict = {"PASSED": "✅ proven, ", "FAILED": "❌ no gain, "}.get(
                        row.get("verdict") or "", ""
                    )
                    return f": {verdict}{float(row['elo']):+.0f} ± {float(row['margin']):.0f} Elo"
    return ""


def now_lines(store: Store) -> list[str]:
    lab = store.get("lab", {})
    if not lab or time.time() - lab.get("time", 0) > 180:
        return ["🔬 Background work: not running"]
    if lab.get("halted"):
        return [f"🔬 Background work: waiting ({lab['halted']})"]
    if not lab.get("job"):
        return ["🔬 Background work: nothing left in the queue"]
    count = f" ({lab['done']} of {lab['total']} games)" if lab.get("total") else ""
    lines = [f"🔬 Now: {lab['job']}{count}"]
    if sprt := lab.get("sprt"):
        lines.append(
            f"{sprt['games']} games so far, evidence {sprt['evidence']:+.1f}"
            f" (proven at +{sprt['bound']:.1f}, dropped at -{sprt['bound']:.1f})"
        )
    if lab.get("waiting"):
        lines.append(f"Waiting after that: {lab['waiting']}")
    left = lab.get("seconds_left")
    lines.append(f"Time left for the queue: about {duration(left)}" if left else "Time left: not known yet")
    return lines


def version_lines(store: Store) -> list[str]:
    """Filled in when a new version goes live or a rating test ends."""
    v = store.get("version", {"name": "1", "gain": 0})
    rating = store.get("estimated_rating")
    return [
        f"♟ Version {v['name']}"
        + (f", {v['gain']:+} Elo gained so far" if v.get("gain") is not None else ""),
        f"Estimated rating: {rating['text']}" if rating else "Estimated rating: not measured yet",
    ]


def results(start: float, end: float) -> list[dict]:
    """The tests that ended in this time, as saved, oldest first."""
    if not RESULTS.exists():
        return []
    with RESULTS.open(encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if start <= float(r.get("time") or 0) < end]
    return sorted(rows, key=lambda r: float(r["time"]))


def result_line(r: dict) -> str:
    part = f", {r['part']}" if r.get("part") else ""
    return (
        f"• {r.get('title') or r['match']}: {float(r['elo']):+.0f} ± {float(r['margin']):.0f} Elo"
        f" ({r['games']} games{part})"
    )


def test_games(start: float, end: float) -> int:
    """Finished test games, also those of a test that still runs."""
    total = 0
    for p in (RESULTS.parent / "pgn").rglob("*"):
        if p.suffix in {".pgn", ".kept", ".partial"} and start <= p.stat().st_mtime < end:
            total += p.read_text(encoding="utf-8", errors="replace").count("[Result ")
    return total


def morning(store: Store, day: date, titles: dict[str, str]) -> str:
    """What the night brought."""
    evening = day_bounds(day - timedelta(days=1))[0]
    start = evening + PLAY_UNTIL * 3600
    if evening <= (early := store.get("train_from") or 0) < start:
        start = early
    end = day_bounds(day)[0] + MORNING_HOUR * 3600
    rows = results(start, end)
    known = {r["match"] for r in rows}
    done = store.get("jobs_done", {}).items()
    others = [
        titles.get(n, n) for n, t in sorted(done, key=lambda x: x[1]) if start <= t < end and n not in known
    ]
    lines = [f"☀️ Good morning, {day:%d %b %Y}", "", f"Test games played: {test_games(start, end)}"]
    for title, verdict in (
        ("✅ Kept", "PASSED"),
        ("❌ Rejected", "FAILED"),
        ("➖ No clear answer, not kept", "UNDECIDED"),
    ):
        if part := [result_line(r) for r in rows if r.get("verdict") == verdict]:
            lines += ["", f"{title}:", *part]
    if part := [result_line(r) for r in rows if not r.get("verdict")]:
        lines += ["", "Other matches:", *part]
    if others:
        lines += ["", "Also finished:", *[f"• {t}" for t in others]]
    if not rows and not others:
        lines += ["", "No test ended this night."]
    failed = [
        r["text"]
        for r in store.db.execute(
            "SELECT text FROM alerts WHERE key LIKE 'job:%' AND created >= ? AND created < ?", (start, end)
        )
    ]
    lines += ["", *failed] if failed else []
    waiting = store.get("lab", {}).get("next")
    if waiting:
        lines += ["", f"Not finished, goes on next: {waiting}"]
    lines += ["", "Still running:", *now_lines(store)]
    lines += ["", *total(day)]
    for title, fact in (("🧭 What I decided without you", "decisions"), ("➡️ What is next", "whats_next")):
        if said := store.get(fact):
            lines += ["", f"{title}:", *[f"• {x}" for x in said]]
    return "\n".join([*lines, "", *version_lines(store)])


def total(day: date) -> list[str]:
    """All changes of the night together, as measured in the final match. Gains do not simply add up."""
    from bot import github
    from lab import promote, rating

    final = github.read("final.json")
    if final.get("day") != str(day) or "elo" not in final:
        lines = ["📈 Total Elo gained: not known, there was no final match on GitHub"]
    else:
        lines = [
            f"📈 Total Elo gained: {final['elo']:+.0f} ± {final['margin']:.0f} in the final match"
            f" ({final['games']} games against the old version: {final['wins']} wins, {final['draws']} draws,"
            f" {final['losses']} losses)"
        ]
    found = github.read("rating.json")
    if found.get("day") == str(day):
        lines += ["", *rating.lines(found)]
    else:
        lines += ["", "🏆 The rating against Stockfish's levels is not ready yet."]
    if held := promote.read().get("held"):
        lines.append(held)
    return lines
