"""Where the work on the plan stands: one small file, shown in Claude Code's status line, at the top
of the Telegram reports and in /status.

python bot/plan.py                                   prints the lines (the status line runs this)
python bot/plan.py phase "Network" working 40        status, and how much is done in per cent
python bot/plan.py now KEY "what is happening" 16:05     without a time: "no time known"
python bot/plan.py now KEY                           this is over
python bot/plan.py next github "the hash tests"      what kaggle, github or laptop does after this
python bot/plan.py end 23:30                         the end of the whole plan; without a time: unknown
python bot/plan.py fresh                             looked, and all of it is still true

Only the standard library, and nothing of the bot is loaded: the status line has to be fast.
"""

import json
import os
import sys
import time

FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state")
FILE = os.path.join(FOLDER, "progress.json")  # the plan: only this program writes it
LIVE = os.path.join(FOLDER, "live.json")  # only bot/live.py writes it
SIGNS = {"done": "✅", "working": "🔄", "waiting": "⏳", "not started": "⬜", "failed": "❌"}
OLD = 30 * 60
STOPPED = 150  # seconds without a word from bot/live.py, which looks every minute
SHOWN = 2  # of the things with a known time
NAMES = {"queen-speed-test": "GPU speed test", "queen-train-test": "practice training"}


def read(file: str | None = None) -> dict:
    try:
        with open(file or FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write(plan: dict, file: str | None = None) -> None:
    file = str(file or FILE)
    os.makedirs(os.path.dirname(file), exist_ok=True)
    fresh = f"{file}.{os.getpid()}.new"
    with open(fresh, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=1, ensure_ascii=False)
    for attempt in range(5):
        try:
            return os.replace(fresh, file)  # nobody ever reads half a file
        except PermissionError:  # Windows: somebody is reading it this very moment
            if attempt == 4:
                raise
            time.sleep(0.05)


def clock(text: str, now: float) -> float:
    """The next time the clock shows this."""
    here = time.localtime(now)
    hour, minute = map(int, text.split(":"))
    then = time.mktime((*here[:3], hour, minute, 0, 0, 0, -1))
    return then if then > now - 7200 else then + 86400


def at(moment: float) -> str:
    return time.strftime("%H:%M", time.localtime(moment))


def length(seconds: float, exact: bool = False) -> str:
    """1h 07m, or 33m 10s when it is less than an hour and somebody is counting."""
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02}m"
    return f"{seconds // 60}m {seconds % 60:02}s" if exact else f"{seconds // 60}m"


def countdown(item: dict, now: float) -> str:
    until = item["until"]
    if until > now:
        return f"{item['text']}: ready in {length(until - now, True)}"
    late = int((now - until) // 60)
    return f"{item['text']}: late by {late} min" if late else f"{item['text']}: should be ready now"


def kaggle_jobs(jobs: dict, now: float) -> list[str]:
    name = lambda n: NAMES.get(n, n.removeprefix("queen-"))  # noqa: E731
    out = [
        f"{name(n)}: running {length(now - j['since'])}" for n, j in jobs.items() if j["state"] == "running"
    ]
    queued = [j["since"] for j in jobs.values() if j["state"] == "queued"]
    if queued:
        more = f" ({len(queued)} jobs)" if len(queued) > 1 else ""
        out.append(f"GPU queue: waiting {length(now - min(queued))}{more}")
    failed = [n for n, j in jobs.items() if j["state"] == "failed" and now - j["since"] < 3600]
    return out + [f"❌ {name(n)} failed" for n in failed]


def kaggle_line(live: dict, now: float) -> str:
    return "Kaggle: " + (" · ".join(kaggle_jobs(live["kaggle"], now)) or "free")


def github_line(g: dict) -> str:
    if g.get("stopped"):
        return "GitHub: stopped"
    if not g.get("title"):
        return f"GitHub: {g.get('machines', 0)} machines working"
    title = g["title"].split(": ", 1)[-1]
    if not g.get("games"):
        return f"GitHub: {title}, first games are being played"
    most = f" of {g['most']:,}" if g.get("most") else ""
    elo = f", {g['score'][3]:+.1f} ± {g['score'][4]:.0f}" if g.get("score") else ""
    return f"GitHub: {title}, {g['games']:,}{most} games{elo}"


def laptop_line(x: dict) -> str:
    what = "playing" if x.get("playing") else x.get("job") or "free"
    heat = f", {x['heat']:.0f} °C" if x.get("heat") else ""
    power = "" if x.get("plugged_in", True) else " (on battery)"
    return f"Laptop: {what}{heat}, battery {x.get('battery', 0)}%{power}"


def lines(plan: dict, live: dict, now: float | None = None, icons: bool = False) -> list[str]:
    now = now or time.time()
    phases = plan.get("phases")
    if not phases:
        return ["No plan is running"]
    share = sum(100 if p["status"] == "done" else p.get("done", 0) for p in phases) / len(phases)
    open_ones = [i for i, p in enumerate(phases) if p["status"] != "done"]
    busy = [i for i in open_ones if phases[i]["status"] == "working"]
    number = (busy or open_ones or [len(phases) - 1])[0] + 1
    head = [
        time.strftime("%H:%M:%S", time.localtime(now)),
        f"Phase {number} of {len(phases)}",
        f"{share:.0f}%",
    ]
    if (end := plan.get("end")) and end > now:
        head.append(f"about {length(end - now)} left")
    if now - plan.get("updated", 0) > OLD:
        head.append(f"⚠ plan not updated since {at(plan.get('updated', 0))}")
    out = [" · ".join(head)]
    if icons:
        out.append("  ".join(f"{SIGNS[p['status']]} {p['name']}" for p in phases))
    items, coming = dict(plan.get("now", {})), plan.get("next", {})
    for machine, line in (("kaggle", kaggle_line), ("github", None), ("laptop", None)):
        mine = items.pop(machine, None)
        if machine not in live:
            continue
        text = (
            line(live, now) if line else (github_line if machine == "github" else laptop_line)(live[machine])
        )
        if mine:
            text += f", {countdown(mine, now)}" if mine.get("until") else f", {mine['text']}, no time known"
        out.append(text + (f" → next: {coming[machine]}" if coming.get(machine) else ""))
    timed = sorted((x for x in items.values() if x.get("until")), key=lambda x: x["until"])
    others = [f"{x['text']}, no time known" for x in items.values() if not x.get("until")]
    if more := ([countdown(x, now) for x in timed] + others)[:SHOWN]:
        out.append(" · ".join(more))
    age = now - live.get("time", 0)
    last = [f"Last check: {length(age, True) if age >= 60 else f'{int(max(0, age))}s'} ago"] if live else []
    if age > STOPPED:
        last.append("⚠ helper stopped")
    last += [f"⚠ no answer from {name.capitalize()}" for name in live.get("problems", {})]
    out.append(" · ".join(x for x in last if x))
    return out


def header() -> str:
    """For the top of a Telegram report; empty when there is no plan."""
    plan = read()
    return "\n".join(lines(plan, read(LIVE), icons=True)) + "\n\n" if plan.get("phases") else ""


def change(plan: dict, args: list[str], now: float) -> dict:
    what, *more = args
    if what == "phase":
        name, status, *done = more
        if status not in SIGNS:
            raise SystemExit(f"status must be one of {', '.join(SIGNS)}")
        phase = next((p for p in plan.setdefault("phases", []) if p["name"] == name), None)
        if phase is None:
            phase = {"name": name}
            plan["phases"].append(phase)
        phase["status"] = status
        if done:
            phase["done"] = int(done[0])
    elif what == "now":
        key, *rest = more
        if rest:
            item = {"text": rest[0]}
            if len(rest) > 1:
                item["until"] = clock(rest[1], now)
            plan.setdefault("now", {})[key] = item
        else:
            plan.get("now", {}).pop(key, None)
    elif what == "next":
        machine, *rest = more
        plan.setdefault("next", {})[machine] = rest[0] if rest else ""
    elif what == "check":  # the next important result, for the planner
        text, *when = more
        plan["check"] = {"text": text, "time": clock(when[0], now) if when else None}
    elif what == "end":
        plan["end"] = clock(more[0], now) if more else None
    elif what != "fresh":
        raise SystemExit(__doc__)
    plan["updated"] = now
    return plan


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) > 1:
        write(change(read(), sys.argv[1:], time.time()))
    print("\n".join(lines(read(), read(LIVE))))


if __name__ == "__main__":
    main()
