"""Is the nightly learning still to do? For the backup starts, the queue and the morning warning.

GitHub drops scheduled starts when it is busy: on 1 January the one at 23:00 UTC never came. So there
are several starts, and each one asks here first: when the night's work is saved, it does nothing.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The same folder as lab.match.RESULTS. That one needs the package "chess", and this program is asked before
# anything is installed: in the night of 2 January every start failed for that reason.
RESULTS = Path(os.environ.get("QUEEN_RESULTS", Path(__file__).resolve().parent / "results"))
SEEN = RESULTS / "daily" / "seen.json"
UNCHECKED = RESULTS / "daily" / "unchecked.jsonl"
EAT = timezone(timedelta(hours=3))
HOUR = 2  # the day's games are collected from 02:00 EAT on


def night(now: float) -> float:
    """The last 02:00 EAT."""
    at = datetime.fromtimestamp(now, EAT)
    start = at.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    return (start if start <= at else start - timedelta(days=1)).timestamp()


def due(seen: dict, left: int, now: float, wait: float = 0) -> bool:
    """True when nothing was saved since the last 02:00, or when games are left unchecked."""
    return now >= night(now) + wait and (seen.get("updated", 0) < night(now) or left > 0)


def main() -> None:
    """Prints true or false. With "--wait MINUTES" not before that time after 02:00."""
    wait = 60 * float(sys.argv[2]) if sys.argv[1:2] == ["--wait"] else 0
    seen = json.loads(Path(SEEN).read_text(encoding="utf-8")) if SEEN.exists() else {}
    left = len(UNCHECKED.read_text(encoding="utf-8").split("\n")) - 1 if UNCHECKED.exists() else 0
    print("true" if due(seen, left, time.time(), wait) else "false")


if __name__ == "__main__":
    main()
