"""Sends every kind of message once, labelled TEST, from a throwaway database.

python -m bot.selftest            really send (needs TELEGRAM_CHAT_ID)
QUEEN_DRY_RUN=1 ...               only print what would be sent
"""

import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from bot import messages
from bot.settings import TZ, dry_run, read_env
from bot.store import Store, local_day
from bot.telegram import Notifier, Telegram, answer

PREFIX = "🧪 TEST\n"


def sample(store: Store, n: int, result: str, ended: float, changes: dict | None = None, **extra) -> str:
    game_id = f"test{n:04}"
    diff = {"win": 6, "loss": -5, "draw": 0}[result]
    ending = {"win": "Checkmate", "loss": "We resigned", "draw": "Draw by repetition"}[result]
    row = {
        "opponent_is_bot": 1,
        "opponent_rating": 1850 + n,
        "colour": "white",
        "speed": "blitz",
        "clock": "3+2",
        "rated": 1,
        "done": 1,
        "result": result,
        "ending": ending,
        "moves": 34,
        "rating": 1906 + diff,
        "rating_diff": diff,
        "queen_move": 3,
        "queen_out_by_6": 1,
        "castled": 1,
        "ended_at": ended,
        "start_tried": 1,
        "end_sent": 1,
        **extra,
        **(changes or {}),
    }
    store.add_game(game_id, row.pop("opponent", "SomeBot"), started_at=ended - 300, **row)
    return game_id


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    env = read_env()
    tg = Telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "0"), PREFIX)
    failures = 0

    def check(name: str, ok: bool) -> None:
        nonlocal failures
        failures += not ok
        print("PASS" if ok else "FAIL", name)

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "test.db"
        store = Store(path)
        now = time.time()
        store.set("first_run", now - 30 * 86_400)
        sample(store, 1, "win", now - 1200)
        sample(store, 2, "draw", now - 900)
        sample(store, 3, "loss", now - 600, opponent="SomeHuman", opponent_is_bot=0)

        # A game starts, the program restarts, and the same message turns into the result.
        live = {"result": None, "ended_at": None, "done": 0, "start_tried": 0, "end_sent": 0}
        game_id = sample(store, 4, "win", now, live)
        Notifier(store, tg, None, "me").announce_starts()
        first = store.game(game_id)["message_id"]
        check("game start message", bool(first))
        store.close()
        time.sleep(2)
        store = Store(path)
        store.update_game(game_id, result="win", ended_at=now, done=1)
        n = Notifier(store, tg, None, "me")
        n.finish_games()
        check("same message edited after a restart", store.game(game_id)["end_sent"] == 1)
        check("score survived the restart", "Games: 4\nWon: 2\nLost: 1\nDrawn: 1" in answer(store, "/today"))
        for i in (3, 2):
            check(
                f"{store.game(f'test{i:04}')['result']} message",
                bool(tg.send(messages.game_end(store, store.game(f"test{i:04}")))),
            )
        sample(store, 5, "loss", now, opponent="Computer level 6", computer=6, rated=0)
        check("computer game message", bool(tg.send(messages.game_end(store, store.game("test0005")))))

        day = local_day(now)
        check("daily summary", bool(tg.send(messages.daily_summary(store, day))))
        monday = day - timedelta(days=day.weekday())
        check(
            "weekly summary",
            bool(tg.send(messages.weekly_summary(store, monday, monday + timedelta(days=6)))),
        )
        late = Telegram("", "0")
        late.send = lambda text: late.outbox.append(("late", {"text": text})) or 1
        for _ in range(2):
            Notifier(store, late, None, "me").summaries(datetime.now(TZ).replace(hour=8) + timedelta(days=1))
        check("late summary sent once", sum("Daily" in p["text"] for _, p in late.outbox) == 1)
        store.alert("test", "⚠️ Alert example: the chess part stopped 3 times in 30 minutes.")
        n.send_alerts()
        check("alert", not store.open_alerts())
        for command in ("/status", "/today", "/stats", "/alltime", "/last", "/pause", "/resume", "/help"):
            reply = answer(store, command)
            check(f"command {command}", bool(tg.send(f"{command}\n{reply}")))
            time.sleep(0 if dry_run() else 1)
        store.close()
    if dry_run():
        for method, params in tg.outbox:
            print(f"--- {method}\n{params['text']}")
    print("FAILED" if failures else "ALL PASS")
    return failures


if __name__ == "__main__":
    sys.exit(main())
