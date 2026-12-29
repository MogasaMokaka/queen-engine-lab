"""Where the work on the plan stands: one small file, shown in Claude Code's status line, at the top
of the Telegram reports and in /status.

python bot/plan.py                                   prints the lines (the status line runs this)
python bot/plan.py phase "Network" working 40        status, and how much is done in per cent
python bot/plan.py now KEY "what is happening" 16:05     without a time: "no time known"
python bot/plan.py now KEY                           this is over
python bot/plan.py end 23:30                         the end of the whole plan; without a time: unknown
python bot/plan.py fresh                             looked, and all of it is still true

Only the standard library, and nothing of the bot is loaded: the status line has to be fast.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "state" / "progress.json"
SIGNS = {"done": "✅", "working": "🔄", "waiting": "⏳", "not started": "⬜", "failed": "❌"}
OLD = 30 * 60
SHOWN = 2  # of the things that happen now


def read(file: Path | None = None) -> dict:
    try:
        return json.loads((file or FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write(plan: dict, file: Path | None = None) -> None:
    file = file or FILE
    file.parent.mkdir(parents=True, exist_ok=True)
    fresh = file.with_suffix(f".{os.getpid()}.new")
    fresh.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(fresh, file)  # nobody ever reads half a file


def clock(text: str, now: float) -> float:
    """The next time the clock shows this."""
    here = datetime.fromtimestamp(now)
    hour, minute = map(int, text.split(":"))
    then = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (then if then > here - timedelta(hours=2) else then + timedelta(days=1)).timestamp()


def at(moment: float) -> str:
    return datetime.fromtimestamp(moment).strftime("%H:%M")


def left(seconds: float) -> str:
    minutes = round(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    return f"about {hours}h {minutes:02}m left" if hours else f"about {minutes}m left"


def doing(item: dict, now: float) -> str:
    until = item.get("until")
    if not until:
        return f"{item['text']}, no time known"
    if until < now - 60:
        return f"{item['text']}, expected {at(until)}, late"
    return f"{item['text']}, ready about {at(until)}"


def lines(plan: dict, now: float | None = None) -> list[str]:
    now = now or time.time()
    phases = plan.get("phases")
    if not phases:
        return ["No plan is running"]
    share = sum(100 if p["status"] == "done" else p.get("done", 0) for p in phases) / len(phases)
    open_ones = [i for i, p in enumerate(phases) if p["status"] != "done"]
    busy = [i for i in open_ones if phases[i]["status"] == "working"]
    end = plan.get("end")
    head = [
        f"Phase {(busy or open_ones or [len(phases) - 1])[0] + 1} of {len(phases)}",
        f"{share:.0f}%",
        "all done" if not open_ones else left(end - now) if end and end > now else "end not known yet",
    ]
    out = [" · ".join(head), "  ".join(f"{SIGNS[p['status']]} {p['name']}" for p in phases)]
    items = list(plan.get("now", {}).values())
    # What ends first is the most interesting; what has no known time comes last.
    items.sort(key=lambda x: x.get("until") or float("inf"))
    if items:
        more = f" (+{len(items) - SHOWN} more)" if len(items) > SHOWN else ""
        out.append("Now: " + " | ".join(doing(x, now) for x in items[:SHOWN]) + more)
    updated = plan.get("updated", 0)
    out.append(("⚠ not updated since " if now - updated > OLD else "Updated ") + at(updated))
    return out


def header() -> str:
    """For the top of a Telegram report; empty when there is no plan."""
    plan = read()
    return "\n".join(lines(plan)) + "\n\n" if plan.get("phases") else ""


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
    print("\n".join(lines(read())))


if __name__ == "__main__":
    main()
