"""Print one line for every finished game, alert, finished job and supervisor warning."""

import time

from bot.settings import LOGS
from bot.store import Store

store = Store()
games = {r["id"] for r in store.where("end_sent=1 OR result IS NOT NULL")}
alerts = {r[0] for r in store.db.execute("SELECT key FROM alerts")}
jobs = set(store.get("jobs_done", {}))
log = LOGS / "supervisor.log"
size = log.stat().st_size
while True:
    for r in store.where("result IS NOT NULL"):
        if r["id"] not in games:
            games.add(r["id"])
            print(
                "GAME",
                r["id"],
                r["opponent"],
                r["opponent_rating"],
                r["clock"],
                r["result"],
                r["ending"],
                "queen move",
                r["queen_move"],
                flush=True,
            )
    for r in store.db.execute("SELECT key, text FROM alerts").fetchall():
        if r["key"] not in alerts:
            alerts.add(r["key"])
            print("ALERT", r["text"].encode("ascii", "ignore").decode(), flush=True)
    for name in set(store.get("jobs_done", {})) - jobs:
        jobs.add(name)
        print("JOB DONE", name, flush=True)
    now = log.stat().st_size
    if now != size:
        with log.open("rb") as f:
            f.seek(size if now > size else 0)
            for line in f.read().decode("utf-8", "replace").splitlines():
                if "WARNING" in line or "ERROR" in line or "Supervisor started" in line:
                    print(line, flush=True)
        size = now
    time.sleep(3)
