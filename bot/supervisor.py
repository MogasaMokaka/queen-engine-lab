"""Keeps the chess client and the Telegram process running. This is what Windows starts.

python -m bot.supervisor           run until told to stop (at login, or by start.ps1)
python -m bot.supervisor watch     the same, unless it was stopped on purpose (every few minutes)
python -m bot.supervisor stop      finish the current game, then stop
python -m bot.supervisor status    show what is going on
"""

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from bot import config, schedule
from bot.power import (
    battery,
    children_die_with_me,
    keep_awake,
    lower_priority,
    only_copy,
)
from bot.rules import stay_awake
from bot.settings import LICHESS, LIVE, LIVE_ENGINE, LOGS, ROOT, USER_AGENT, read_env
from bot.store import Store

log = logging.getLogger("supervisor")
NO_WINDOW = 0x08000000
REPORT_LATE = 7 * 60  # seconds without an update of the pinned report; it comes every 5 minutes
DAY_LATE = 20 * 60  # by day it comes every 15 minutes
SCREEN_ON = 120  # seconds after a power cut, so that Windows really wakes up


def rotating_log(name: str) -> logging.Handler:
    LOGS.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        LOGS / f"{name}.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    return handler


def online() -> bool:
    try:
        requests.get(LICHESS + "/api/status", timeout=8, headers={"User-Agent": USER_AGENT})
        return True
    except requests.RequestException:
        return False


class Child:
    """One process that is started again when it dies, more slowly each time."""

    def __init__(self, name: str, command: list[str], env: dict[str, str]) -> None:
        self.name, self.command, self.env = name, command, env
        self.process: subprocess.Popen | None = None
        self.started = 0.0
        self.next_start = 0.0
        self.crashes: list[float] = []
        self.output = rotating_log(f"{name}-output")
        self.output.setFormatter(logging.Formatter("%(asctime)s %(message)s"))

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self) -> None:
        self.process = subprocess.Popen(
            self.command,
            cwd=ROOT / "state",
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        threading.Thread(target=self.copy_output, args=(self.process,), daemon=True).start()
        self.started = time.monotonic()
        log.info("%s started (pid %s)", self.name, self.process.pid)

    def copy_output(self, process: subprocess.Popen) -> None:
        """Everything the process prints goes to a log file that is rotated by size."""
        for line in process.stdout:
            self.output.handle(logging.LogRecord(self.name, logging.INFO, "", 0, line.rstrip(), None, None))

    def watch(self, store: Store) -> None:
        now = time.monotonic()
        if self.running() or now < self.next_start:
            return
        if self.process is not None:
            code, self.process = self.process.returncode, None
            log.warning("%s ended with code %s", self.name, code)
            self.crashes = [t for t in self.crashes if now - t < 1800]
            planned = store.get("planned_restarts") or []
            if any(0 <= time.time() - t < 120 for t in planned):  # stopped on purpose for new code
                self.next_start = now + 5
                return
            self.crashes.append(now)
            self.next_start = now + min(5 * 2 ** (len(self.crashes) - 1), 300)
            if len(self.crashes) == 3:
                store.alert(
                    f"crash:{self.name}:{int(time.time() // 3600)}",
                    f"⚠️ The {self.name} part stopped 3 times in 30 minutes.\nIt keeps being restarted.",
                )
            return
        self.start()


def token_ok(token: str) -> bool | None:
    """None when Lichess could not be asked."""
    try:
        r = requests.get(
            LICHESS + "/api/account",
            timeout=10,
            headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
        )
    except requests.RequestException:
        return None
    return False if r.status_code == 401 else True if r.ok else None


class PowerCut:
    """Remembers when the charger came back."""

    def __init__(self) -> None:
        self.unplugged, self.back = False, -1e9

    def just_over(self, unplugged: bool) -> bool:
        if self.unplugged and not unplugged:
            self.back = time.monotonic()
            log.info("Power is back")
        self.unplugged = unplugged
        return not unplugged and time.monotonic() - self.back < SCREEN_ON


class LateReport:
    """Restarts the Telegram part when the pinned night report is late."""

    def __init__(self) -> None:
        self.since = self.last_look = -1e9

    def late(self, store: Store, now: float) -> bool:
        """Something hangs when the report is late. The clock starts again after a restart, and
        after the laptop slept: nothing could be sent then."""
        slept, self.last_look = now - self.last_look > 60, now
        if slept:
            self.since = now
        night = store.get("report_until")
        if night and now >= night:
            self.since = now
            return False
        shown = (store.get("report_shown" if night else "day_shown") or {}).get("time", 0)
        if now - max(shown, self.since) <= (REPORT_LATE if night else DAY_LATE):
            return False
        self.since = now
        return True


def watch_power() -> None:
    """In a thread of its own that never waits for anything else. When the charger comes back Windows
    wakes the laptop for five seconds only; the main loop was waiting for the internet then, asked
    too late, and the laptop slept on for two hours (29 December 2026, 02:08)."""
    store, cut = Store(), PowerCut()
    while True:
        try:
            stay_up(store, cut)
        except Exception:
            log.exception("Cannot ask Windows to stay awake")
        time.sleep(0.5)


def stay_up(store: Store, cut: PowerCut) -> None:
    """The request belongs to the thread that makes it."""
    power, beat = battery(), store.get("heartbeat", {})
    connected = time.time() - beat.get("time", 0) < 180
    night = schedule.training(store)
    may_play = not store.get("paused") and not night
    awake = stay_awake(power, connected, bool(beat.get("games")), may_play, testing=night)
    just_over = cut.just_over(power[0])  # first, so that it sees every change
    keep_awake(awake, screen=power[0] or just_over)


def live_engine(store: Store) -> Path:
    return LIVE / store.get("engine", LIVE_ENGINE.name)


def write_config(store: Store) -> Path:
    options = store.get("engine_options", {})
    return config.write(
        bool(store.get("rated_ok")), int(store.get("threads", 1)), live_engine(store), options
    )


def swap_engine(store: Store) -> None:
    """Between games: use the engine that is waiting, and remember the old one."""
    new = store.get("next_engine")
    store.set("restart_client", False)
    if not new:
        return
    store.set("next_engine", None)
    if not (LIVE / new["file"]).exists():
        store.alert(f"swap:{time.time()}", f"⚠️ New engine file is missing: {new['file']}. The old one stays.")
        return
    store.set("previous_engine", live_engine(store).name)
    store.set("engine", new["file"])
    store.set("previous_options", store.get("engine_options", {}))
    store.set("engine_options", new.get("options", {}))
    first = {"file": LIVE_ENGINE.name, "name": "1", "gain": 0, "title": "version 1"}
    store.set("previous_version", store.get("version", first))
    store.set("version", {k: new.get(k) for k in ("file", "name", "gain", "title")})
    store.set("swapped_at", time.time())
    store.set("fresh_start", time.time())  # its strength is found again, see rules.strength
    store.alert(f"swap:{time.time()}", f"🔄 New engine version is live: {new['title']}\n{new['why']}")
    log.info("Engine is now %s", new["file"])


def back_to_previous(store: Store) -> bool:
    """If a new version keeps failing in its first half hour, return to the old one."""
    old = store.get("previous_engine")
    if not old or time.time() - store.get("swapped_at", 0) > 1800:
        return False
    store.set("engine", old)
    store.set("engine_options", store.get("previous_options", {}))
    store.set("version", store.get("previous_version"))
    store.set("previous_engine", None)
    store.alert(f"swap:{time.time()}", "↩️ The new engine version kept stopping. The old one is back.")
    return True


def watch() -> int:
    """Brings the bot back after a crash of this program itself, but respects a wanted stop."""
    return 0 if Store().get("stay_stopped") else run()


def run() -> int:
    if not only_copy("queen-engine-bot"):
        print("Already running.")
        return 0
    logging.basicConfig(level=logging.INFO, handlers=[rotating_log("supervisor")])
    logging.getLogger("requests").setLevel(logging.WARNING)
    lower_priority()
    store = Store()
    log.info("Children end with this program: %s", children_die_with_me())
    for key in ("stopping", "telegram_stop", "stay_stopped", "restart_client"):
        store.set(key, False)
    if store.get("first_run") is None:
        store.set("first_run", time.time())
    env = read_env()
    # The console version with a hidden window: the engine then never opens one of its own.
    python = str(Path(sys.executable).with_name("python.exe"))
    base = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
    conf = write_config(store)
    client = Child(
        "chess",
        [python, str(ROOT / "bot" / "launch.py"), "--config", str(conf), "--disable_auto_logging"],
        {**base, "LICHESS_BOT_TOKEN": env.get("LICHESS_TOKEN", ""), "COLUMNS": "200"},
    )
    telegram = Child("telegram", [python, "-m", "bot.telegram_main"], base)
    # Tests and training, on other cores and at the lowest priority.
    lab = Child("lab", [python, "-m", "lab.worker"], base)
    log.info("Supervisor started. Unplugged, percent: %s", battery())
    threading.Thread(target=watch_power, daemon=True).start()
    late_report = LateReport()
    waited = False
    next_token_check = 0.0
    while True:
        stopping = bool(store.get("stopping"))
        schedule.wake(store)
        if late_report.late(store, time.time()) and telegram.running() and online():
            log.warning("The pinned report is late: restarting the Telegram part")
            telegram.process.kill()
            telegram.process.wait(10)
            telegram.process = None  # not a crash; it starts again at once
        telegram.watch(store)
        if not stopping:
            lab.watch(store)
        if stopping and not client.running():
            break
        if not stopping and not client.running():
            if not online():
                if not waited:
                    log.info("Waiting for internet")
                waited = True
                time.sleep(10)
                continue
            waited = False
            if time.monotonic() >= next_token_check:
                next_token_check = time.monotonic() + 600
                if token_ok(env.get("LICHESS_TOKEN", "")) is False:
                    store.alert(
                        f"token:{time.strftime('%F')}", "⚠️ Lichess does not accept the token any more."
                    )
                    client.next_start = time.monotonic() + 600
            if client.process is not None and store.get("restart_client"):
                client.process = None  # it left on purpose; not a crash
            if client.process is None:
                swap_engine(store)
                if len(client.crashes) >= 3 and back_to_previous(store):
                    client.crashes = []
                write_config(store)
            client.watch(store)
        time.sleep(2)
    log.info("Chess client has stopped; letting Telegram send the last messages")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and store.where("done=1 AND end_sent=0"):
        time.sleep(1)
    store.set("telegram_stop", True)
    if telegram.running():
        try:
            telegram.process.wait(30)
        except subprocess.TimeoutExpired:
            telegram.process.terminate()
    log.info("Stopped")
    return 0


def request_stop() -> int:
    store = Store()
    store.set("stay_stopped", True)
    if only_copy("queen-engine-bot"):
        print("The bot is not running.")
        return 0
    store.set("stopping", True)
    print("Stopping. A game in progress is finished first.", flush=True)
    while not only_copy("queen-engine-bot"):
        store.set("stopping", True)
        time.sleep(2)
    print("Stopped.")
    return 0


def show_status() -> int:
    from bot.telegram import status_text

    sys.stdout.reconfigure(encoding="utf-8")
    running = not only_copy("queen-engine-bot")
    print("Background program: " + ("running" if running else "not running"))
    print(status_text(Store()))
    return 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    Path(ROOT / "state").mkdir(exist_ok=True)
    return {"run": run, "watch": watch, "stop": request_stop, "status": show_status}[command]()


if __name__ == "__main__":
    sys.exit(main())
