"""Switches the better 3+0 clock plan on or off for the live bot. The owner's one exception to
"no changes by day", 29 December 2026.

python -m lab.clock_switch check FILE   every check of a new version, for the program with the
                                        two new clock settings; it must play as version 3 does
python -m lab.clock_switch on 1|2       from the next game on, only in 3+0
python -m lab.clock_switch off          today's plan again, from the next game on, no restart

It is the source of version 3 plus two clock settings that are off by default, so all other
clocks are played exactly as before.
"""

import json
import shutil
import sys
from pathlib import Path

from bot import github
from bot.settings import LIVE
from bot.store import Store
from lab import checkup, clock_test

NAME = "v3c.exe"


def check(program: Path) -> bool:
    store = Store()
    options = store.get("engine_options") or {}
    store.close()
    state = {"program": str(program), "live_options": options}
    state["built"] = {"program": str(program), "source": checkup.source_id()}
    note = checkup.run(state)
    print(json.dumps(note["results"], indent=1, ensure_ascii=False))
    if note["ok"]:
        shutil.copy(program, LIVE / NAME)
    return note["ok"]


def on(store: Store, plan: str) -> str:
    found = github.read("results/clock_3_0.json")
    if plan not in found or not clock_test.good(found[plan]):
        return "refused: this plan has not passed"
    if not (LIVE / NAME).exists():
        return "refused: the program has not passed its checks"
    options = {x.split("=")[0]: int(x.split("=")[1]) for x in clock_test.options(plan)}
    if store.get("engine") != NAME:
        store.set("engine_before_clock", store.get("engine"))
        store.set("engine", NAME)
        store.set("restart_client", True)  # between games
    store.set("clock_3_0", {"engine": NAME, "options": options, "plan": plan})
    return f"plan {plan} plays 3+0 from the next game on"


def off(store: Store) -> str:
    store.set("clock_3_0", None)
    if before := store.get("engine_before_clock"):
        store.set("engine", before)
        store.set("engine_before_clock", None)
        store.set("restart_client", True)
    return "today's plan plays 3+0 again"


def main() -> int:
    what, *more = sys.argv[1:]
    if what == "check":
        return 0 if check(Path(more[0])) else 1
    store = Store()
    print(on(store, more[0]) if what == "on" else off(store))
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
