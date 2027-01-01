"""Telegram process: game messages, summaries, alerts and commands.

It runs apart from the chess client and only shares the database, so Telegram
trouble can never slow down or stop a game.
"""

import logging
import threading
import time
from datetime import date, datetime, timedelta

import requests

from bot import arena, github, hands_off, messages, plan, progress, schedule
from bot.day_report import DayReport
from bot.lichess import BadToken, Lichess, describe
from bot.night_report import NightReport
from bot.settings import (
    BOT_GAMES_PER_DAY,
    MIN_BATTERY,
    MORNING_HOUR,
    ROOT,
    SUMMARY_HOUR,
    TZ,
    dry_run,
    read_env,
    save_env,
)
from bot.store import Store, day_bounds, local_day

log = logging.getLogger("telegram")
LOUD = {"hot", "stuck", "cloud-stuck", "power"}  # sent even while the owner sleeps: overheating, or all stops
IN_THE_MORNING_REPORT = {"proven", "stopped", "crash", "cloud-problem", "cloud-stopped", "job", "schedule"}
OLD_NEWS = 3 * 3600  # do not announce games that ended longer ago than this


class Telegram:
    """Bot API client that never raises and never leaks the token into logs."""

    def __init__(self, token: str, chat_id: str, prefix: str = "") -> None:
        self.token = token
        self.chat_id = chat_id
        self.prefix = prefix
        self.outbox: list[tuple[str, dict]] = []  # what a dry run would have sent
        self.session = requests.Session()

    def call(self, method: str, timeout: float = 15, **params) -> dict:
        if dry_run():
            self.outbox.append((method, params))
            return {"ok": True, "result": {"message_id": len(self.outbox)}}
        try:
            r = self.session.post(
                f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=timeout
            )
            answer = r.json()
        except requests.ReadTimeout:
            log.warning("Telegram %s: no answer, it may have arrived", method)
            return {"ok": False, "description": "timeout", "unclear": True}
        except (requests.RequestException, ValueError) as e:
            log.warning("Telegram %s failed: %s", method, type(e).__name__)  # the full error holds the token
            return {"ok": False, "description": type(e).__name__}
        if not answer.get("ok"):
            log.warning("Telegram %s refused: %s", method, answer.get("description"))
            wait = answer.get("parameters", {}).get("retry_after")
            if wait:
                time.sleep(min(wait, 60))
        return answer

    def pin(self, message_id: int) -> bool:
        return self.call(
            "pinChatMessage", chat_id=self.chat_id, message_id=message_id, disable_notification=True
        ).get("ok", False)

    def unpin(self, message_id: int) -> bool:
        return self.call("unpinChatMessage", chat_id=self.chat_id, message_id=message_id).get("ok", False)

    def send(self, text: str, silent: bool = False) -> int | None:
        """Message ID, 0 if it may have arrived (do not repeat it), or None if it surely did not."""
        answer = self.call(
            "sendMessage",
            chat_id=self.chat_id,
            text=self.prefix + text,
            link_preview_options={"is_disabled": True},
            disable_notification=silent,
        )
        if answer.get("unclear"):
            return 0
        return answer["result"]["message_id"] if answer.get("ok") else None

    def edit(self, message_id: int, text: str) -> str:
        """Returns "done", "retry" or "gone"."""
        answer = self.call(
            "editMessageText",
            chat_id=self.chat_id,
            message_id=message_id,
            text=self.prefix + text,
            link_preview_options={"is_disabled": True},
        )
        if answer.get("ok") or "not modified" in answer.get("description", ""):
            return "done"
        gone = any(x in answer.get("description", "") for x in ("not found", "can't be edited"))
        return "gone" if gone else "retry"


def show_menu(tg: Telegram) -> bool:
    """Puts the command list behind the Menu button, in the owner's chat only."""
    commands = [{"command": name, "description": text} for name, text in messages.COMMANDS.items()]
    scope = {"type": "chat", "chat_id": tg.chat_id}
    listed = tg.call("setMyCommands", commands=commands, scope=scope).get("ok", False)
    button = tg.call("setChatMenuButton", chat_id=tg.chat_id, menu_button={"type": "commands"})
    return listed and button.get("ok", False)


def find_chat_id(tg: Telegram) -> str | None:
    """The one private chat that has written to the bot. Refuses to guess between people."""
    answer = tg.call("getUpdates", timeout=20, allowed_updates=["message"])
    people = {}
    for u in answer.get("result", []):
        chat = u.get("message", {}).get("chat", {})
        if chat.get("type") == "private":
            people[chat["id"]] = chat.get("first_name", "")
    if len(people) > 1:
        raise RuntimeError(
            f"{len(people)} people have written to the bot; TELEGRAM_CHAT_ID must be set by hand"
        )
    return str(next(iter(people))) if people else None


def wait_for_owner(tg: Telegram, store: Store) -> str | None:
    """Wait until the owner presses Start. Chess goes on meanwhile and results are kept."""
    log.info("Waiting for the owner to press Start on the Telegram bot")
    while not store.get("telegram_stop"):
        try:
            if found := find_chat_id(tg):
                return found
        except RuntimeError as e:
            log.error("%s", e)
            store.set("telegram_problem", str(e))
            time.sleep(50)
        time.sleep(10)
    return None


class Notifier:
    def __init__(self, store: Store, tg: Telegram, li: Lichess | None, username: str) -> None:
        self.store, self.tg, self.li, self.username = store, tg, li, username
        self.next_catch_up = 0.0
        self.look_again: dict[str, float] = {}
        self.quiet = hands_off.Quiet(store, tg)  # for everything that is news, not a problem
        self.night_report = NightReport(store, self.quiet, titles)
        self.day_report = DayReport(store, self.quiet)

    def refresh(self, row, require_end: bool = False) -> None:
        """Copy the official facts about one game into the database."""
        if self.li is None:
            return
        try:
            fields = describe(self.li.game(row["id"]), self.username)
        except BadToken:
            self.store.alert(f"token:{date.today()}", "⚠️ Lichess does not accept the token any more.")
            return
        except (requests.RequestException, KeyError, ValueError) as e:
            log.warning("Game %s not available yet: %s", row["id"], type(e).__name__)
            return
        if require_end and "result" not in fields:
            return
        self.store.update_game(row["id"], **fields)
        if fields.get("lost_on_time"):
            self.store.alert(f"time:{row['id']}", f"⏰ Lost on time: {messages.link(row)}")

    def announce_starts(self) -> None:
        for row in self.store.where("start_tried=0 AND result IS NULL"):
            if row["opponent_is_bot"] is None or row["clock"] is None:
                self.refresh(row)
                row = self.store.game(row["id"])
                if row["clock"] is None and time.time() - row["started_at"] < 30:
                    continue  # details follow shortly
                if row["result"]:
                    continue
            # Mark first: an unclear timeout must not lead to a second message.
            self.store.update_game(row["id"], start_tried=1)
            message_id = self.quiet.send(messages.game_start(row))
            if message_id is None:
                self.store.update_game(row["id"], start_tried=0)
                break
            if message_id:
                self.store.update_game(row["id"], message_id=message_id)

    def finish_games(self) -> None:
        now = time.time()
        beat = self.store.get("heartbeat", {})
        for row in self.store.where("result IS NULL AND (done=1 OR started_at < ?)", (now - 60,)):
            if not row["done"] and row["id"] in beat.get("games", []):
                continue
            if not row["done"] and now - beat.get("time", 0) > 60 and now - row["started_at"] < 1800:
                continue  # we do not know whether it goes on
            if not row["done"]:
                if now < self.look_again.get(row["id"], 0):
                    continue
                self.look_again[row["id"]] = now + 60
            self.refresh(row, require_end=True)
        for row in self.store.where("result IS NOT NULL AND end_sent=0 ORDER BY ended_at"):
            if row["ended_at"] < now - OLD_NEWS and not row["message_id"]:
                self.store.update_game(row["id"], end_sent=1)
                continue
            text = messages.game_end(self.store, row)
            outcome = self.quiet.edit(row["message_id"], text) if row["message_id"] else "gone"
            if outcome == "retry":
                break  # Telegram is unreachable: keep the order and try again later
            self.store.update_game(row["id"], end_sent=1)
            if outcome == "gone" and self.quiet.send(text) is None:
                self.store.update_game(row["id"], end_sent=0)
                break

    def tournament(self) -> None:
        """One message with our position, kept up to date while the tournament runs."""
        live = self.store.get("arena_live")
        if not live:
            return
        shown = self.store.get("arena_shown", {})
        if shown.get("text") == live["text"]:
            return
        same = shown.get("id") == live["id"] and shown.get("message")
        outcome = self.quiet.edit(shown["message"], live["text"]) if same else "gone"
        if outcome == "retry":
            return
        message = shown.get("message")
        if outcome == "gone" and (message := self.quiet.send(live["text"])) is None:
            return
        self.store.set("arena_shown", {"id": live["id"], "text": live["text"], "message": message})

    def catch_up(self) -> None:
        """Every so often ask Lichess for games we might have missed while off."""
        if self.li is None or time.monotonic() < self.next_catch_up:
            return
        self.next_catch_up = time.monotonic() + 1800
        first = self.store.get("first_run")
        since = max(first, time.time() - 14 * 86_400)
        try:
            ids = self.li.games_since(self.username, int(since * 1000))
        except BadToken:
            self.store.alert(f"token:{date.today()}", "⚠️ Lichess does not accept the token any more.")
            return
        except requests.RequestException as e:
            log.warning("Catch-up failed: %s", type(e).__name__)
            return
        for game_id in ids:
            if self.store.game(game_id) is None:
                self.store.add_game(game_id, "?", done=1, start_tried=1)

    def send_alerts(self, now: float | None = None) -> None:
        quiet = (now or time.time()) < (self.store.get("quiet_until") or 0)
        for row in self.store.open_alerts():
            kind = row["key"].partition(":")[0]
            if not hands_off.wanted(self.store, row["key"]):
                self.store.alert_sent(row["key"], sent=2)
                continue
            if quiet and kind not in LOUD:
                continue
            if row["created"] < (self.store.get("quiet_until") or 0) and kind in IN_THE_MORNING_REPORT:
                self.store.alert_sent(row["key"], sent=2)  # held back at night; the report says it
                continue
            if row["key"].startswith("weekly-test:") and self.store.get("report_until"):
                continue  # not at night; it comes with the morning report
            self.store.alert_sent(row["key"])
            if self.tg.send(row["text"]) is None:
                self.store.alert_sent(row["key"], sent=0)
                break

    def summaries(self, now: datetime | None = None) -> None:
        now = now or datetime.now(TZ)
        first = self.store.get("first_run")
        day = now.date() if now.hour >= SUMMARY_HOUR else now.date() - timedelta(days=1)
        self.summary_once("daily", day, first, lambda: messages.daily_summary(self.store, day))
        if hands_off.is_on(self.store):
            return
        sunday = day - timedelta(days=(day.weekday() + 1) % 7)
        monday = sunday - timedelta(days=6)
        self.summary_once(
            "weekly", sunday, first, lambda: messages.weekly_summary(self.store, monday, sunday)
        )

    def morning(self, now: datetime | None = None) -> None:
        now = now or datetime.now(TZ)
        key = f"morning:{now.date()}"
        due = now.replace(hour=MORNING_HOUR, minute=0, second=0).timestamp()
        if not MORNING_HOUR <= now.hour < SUMMARY_HOUR or due < self.store.get("first_run"):
            return
        if self.store.get(key) or hands_off.is_on(self.store):
            return
        self.store.set(key, True)
        for i, part in enumerate(
            messages.split(plan.header() + progress.morning(self.store, now.date(), titles()))
        ):
            if self.tg.send(part) is not None:
                self.store.sent(f"{key}:{i}", part)
            elif i == 0:
                self.store.set(key, False)
                break

    def summary_once(self, kind: str, day: date, first: float, text) -> None:
        due = day_bounds(day)[0] + SUMMARY_HOUR * 3600
        key = f"summary:{kind}:{day}"
        if due < first or self.store.get(key):
            return
        waiting = self.store.where("result IS NULL AND done=1")
        if waiting and time.time() - max(r["started_at"] for r in waiting) < 7200:
            return  # let the newest result arrive first
        self.store.set(key, True)
        said = text()
        if self.tg.send(said) is None:
            self.store.set(key, False)
        else:
            self.store.sent(key, said)

    def tick(self) -> None:
        self.announce_starts()
        self.catch_up()
        self.tournament()
        self.finish_games()
        schedule.announce(self.store, bool(self.store.get("heartbeat", {}).get("games")))
        self.night_report.tick()
        self.day_report.tick()
        hands_off.look(self.store)
        self.send_alerts()
        self.morning()
        self.summaries()


def titles() -> dict[str, str]:
    import importlib

    from lab import jobs

    return {j.name: j.title for j in importlib.reload(jobs).JOBS}


def status_text(store: Store) -> str:
    beat = store.get("heartbeat", {})
    fresh = time.time() - beat.get("time", 0) < 90
    lines = [plan.header().rstrip()] if plan.header() else []
    lines += ["🟢 Online" if fresh else "🔴 Not connected to Lichess"]
    playing = store.where("result IS NULL AND done=0 ORDER BY started_at DESC LIMIT 1")
    if playing and fresh and playing[0]["id"] in beat.get("games", []):
        lines += [f"Playing: {messages.opponent(playing[0])}", f"👀 {messages.link(playing[0])}"]
    else:
        lines.append("Playing: nobody")
    lines += schedule.lines(store)
    unplugged, percent = beat.get("battery", (False, 100))
    if unplugged:
        rest = "no new games until plugged in" if percent <= MIN_BATTERY else "still playing"
        lines.append(f"🔋 On battery: {percent}% ({rest})")
    if event := arena.running(store):
        live = store.get("arena_live", {})
        place = f", position {live['rank']} of {live['players']}" if live.get("id") == event["id"] else ""
        lines.append(f"🏆 In a tournament until {arena.clock_time(event['end'])}{place}: {arena.link(event)}")
    elif coming := arena.planned(store):
        when = datetime.fromtimestamp(coming[0]["start"], TZ)
        lines.append(f"🏆 Next tournament: {when:%d %b %H:%M}, {arena.link(coming[0])}")
    lines.append(
        f"Bot games in the last 24 hours: {store.bot_games_last_day()} (our limit is {BOT_GAMES_PER_DAY})"
    )
    return "\n".join(lines + progress.now_lines(store))


def answer(store: Store, text: str) -> str:
    today = local_day(time.time())
    command = text.split()[0].split("@")[0].lower() if text.split() else ""
    match command:
        case "/status":
            return status_text(store)
        case "/today":
            return messages.today_command(store, today)
        case "/stats":
            return messages.daily_summary(store, today).replace("🌙 Daily summary", "📈 Stats", 1)
        case "/alltime":
            return messages.all_time(store)
        case "/watch":
            return f"📺 Watch live: {messages.tv_link()}"
        case "/last":
            return messages.last_game(store)
        case "/pause":
            return schedule.pause(store)
        case "/resume":
            return schedule.resume(store)
        case "/away":
            return hands_off.start(store)
        case "/back":
            return hands_off.stop(store)
        case _:
            return messages.HELP


def handle_updates(store: Store, tg: Telegram, updates: list[dict]) -> None:
    for u in updates:
        # Move past an update before answering, so a crash cannot repeat it.
        store.set("update_offset", u["update_id"] + 1)
        message = u.get("message", {})
        chat = message.get("chat", {})
        if str(chat.get("id")) != tg.chat_id or chat.get("type") != "private":
            continue
        if str(message.get("from", {}).get("id")) != tg.chat_id or "text" not in message:
            continue
        if time.time() - message.get("date", 0) > 3600:
            continue  # typed while the laptop was off
        command = message["text"].split()[0][:20] if message["text"].split() else ""
        log.info("Command from the owner: %s", command if command.startswith("/") else "(text)")
        tg.send(answer(store, message["text"]))


def listen(tg: Telegram, stop: threading.Event) -> None:
    store = Store()
    while not stop.is_set():
        try:
            r = tg.call(
                "getUpdates",
                timeout=40,
                **{"offset": store.get("update_offset", 0), "allowed_updates": ["message"]},
            )
            if r.get("ok"):
                handle_updates(store, tg, r["result"])
            stop.wait(2 if r.get("ok") else 15)
        except Exception:
            log.exception("Command loop problem")
            stop.wait(15)


def keep_live() -> None:
    """The live numbers come from a small program of their own; started again when it stops."""
    if not (ROOT / "bot" / "live.py").exists():
        return
    from bot import live

    while True:
        try:
            if live.ensure():
                log.info("Started the helper for the live numbers")
        except Exception:
            log.exception("The helper for the live numbers did not start")
        time.sleep(60)


def main() -> None:
    env = read_env()
    store = Store()
    if store.get("first_run") is None:
        store.set("first_run", time.time())
    tg = Telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", ""))
    if not tg.chat_id:
        found = wait_for_owner(tg, store)
        if not found:
            return
        save_env("TELEGRAM_CHAT_ID", found)
        tg.chat_id = found
    show_menu(tg)
    github.start()
    threading.Thread(target=keep_live, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=listen, args=(Telegram(tg.token, tg.chat_id), stop), daemon=True).start()
    notifier = Notifier(store, tg, Lichess(env.get("LICHESS_TOKEN", "")), env.get("LICHESS_USERNAME", ""))
    while not store.get("telegram_stop"):
        try:
            notifier.tick()
        except Exception:
            log.exception("Notifier problem")
        time.sleep(3)
    stop.set()
