"""Runs the background jobs without getting in the way of the live bot.

Cores: the bot keeps the first ones, the jobs get the rest at the lowest priority.
Power: on battery the tests go on while it is above 50%, then they stop until power is back.
Heat:  the number of games at once follows the temperature, see lab/heat.py.
Every job can be killed at any moment and carries on from what it saved.
"""

import importlib
import json
import logging
import subprocess
import sys
import time
from datetime import datetime

from bot import schedule
from bot.power import battery, children_die_with_me, lowest_priority, use_cores
from bot.rules import tests_may_run
from bot.settings import LOGS, PLAY_FROM, PLAY_UNTIL, ROOT, STATE, TZ
from bot.store import Store
from bot.supervisor import NO_WINDOW, rotating_log
from lab import finals, jobs, power, promote
from lab.heat import STOP, Thermometer, Thermostat
from lab.jobs import Job
from lab.match import RESULTS
from lab.sprt import SPEED

log = logging.getLogger("lab")
FIRST_CORE, LAST_CORE = 3, 7  # cores 0 to 2 belong to the live bot and the user
FULL, NIGHT = 10, 14  # the most games at once by day and at night, if it stays cool
QUIET = 60  # seconds without a live game before background work starts again
MEASURES_HEAT = {"lab.live_heat", "lab.power_test"}  # these watch it themselves; 90 stops them too
HEAT_EVERY = 3  # seconds between two looks at the temperature
RENEW_AFTER = 600  # seconds: broken code must not make it start again and again
STALL = 45 * 60  # seconds without a word from a job: something is wrong with it
RELEASE_AT = 7 * 60 + 5  # minutes after midnight: the night's proven changes become a version
FALLBACK_AT = 7 * 60 + 20  # no final match from GitHub by then: the laptop plays it
RELEASE_MINUTES = 40  # games of the new version against the live one


def live_bot_busy(store: Store) -> bool:
    """Playing, or looking for a game that may start any second. Measured on this laptop:
    background work slows the live engine by up to 41% even on other cores, since power,
    heat and memory are shared. So it only runs while the live bot does not play."""
    beat = store.get("heartbeat", {})
    return time.time() - beat.get("time", 0) < 60 and bool(beat.get("games"))


def playing_hours(store: Store) -> bool:
    """The live bot may start a game: not paused, not at night, and connected."""
    connected = time.time() - store.get("heartbeat", {}).get("time", 0) < 180
    return connected and not store.get("paused") and not schedule.training(store)


def games_done(job: Job) -> int:
    folder = RESULTS / "pgn" / job.games_in
    files = [p for p in folder.glob("chunk_*") if p.suffix in {".pgn", ".kept", ".partial"}]
    return sum(p.read_text(encoding="utf-8", errors="replace").count("[Result ") for p in files)


class Worker:
    def __init__(self) -> None:
        self.store = Store()
        self.process: subprocess.Popen | None = None
        self.current: Job | None = None
        self.thermostat = Thermostat(FULL)
        self.thermometer = Thermometer()
        self.at_once = self.thermostat.at_once
        self.next_heat_check = 0.0
        self.night = False
        self.last_live = -1e9  # when the live bot was last busy
        self.heat: float | None = None
        self.samples: list[tuple[float, int]] = []
        self.started_with = 0
        self.output = LOGS / "none"
        self.began, self.wants_renewal = time.monotonic(), False
        self.said = (-1, 0.0)  # how much the job has said, and since when

    def finished(self) -> dict:
        return self.store.get("jobs_done", {})

    def pending(self) -> list[Job]:
        """What this laptop still has to do. GitHub does the rest, see lab/cloud.py."""
        done = self.finished()
        cloud = self.store.get("cloud_on") and not self.store.get("cloud_stopped")
        mine = [j for j in jobs.JOBS if j.name not in done and not j.name.startswith("check_")]
        # The owner's rule: without the power mode Balanced there is no speed and heat test.
        if any(j.name.startswith("P_power") for j in mine) and power.blocked("2400 MHz"):
            mine = [j for j in mine if not j.name.startswith("P_power")]
        return [j for j in mine if jobs.on_laptop(j.name)] if cloud else mine

    def set_power(self, setting: str) -> None:
        """Only while no test runs. A measurement that was stopped may have left another one."""
        try:
            if power.blocked(setting):  # Windows would ignore the limit, and boost gets too hot
                setting = power.OFF
            if self.process is None and power.use(setting):
                log.info("Processor setting: %s", setting)
        except (OSError, subprocess.TimeoutExpired, StopIteration) as e:
            log.error("Processor setting %s: %s", setting, e)

    def start(self, job: Job) -> None:
        self.set_power(self.store.get("tests_power", power.OFF))
        command = [sys.executable, "-m", job.module, *job.args]
        if job.parallel:
            command += ["--concurrency", str(self.at_once)]
        self.started_with = self.at_once
        SPEED.write_text(str(self.at_once))
        self.output = LOGS / f"job-{job.name}.log"
        self.said = (-1, time.monotonic())
        out = self.output.open("ab")
        out.write(f"\n--- {time.strftime('%F %T')}\n".encode())
        self.process = subprocess.Popen(
            command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW
        )
        out.close()
        self.samples = []
        self.current = job
        log.info("%s started, %s at once", job.name, self.at_once)

    def halt(self, why: str) -> None:
        if self.process and self.process.poll() is None:
            log.info("Halting the current job: %s", why)
            pid = str(self.process.pid)
            subprocess.run(
                ["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=NO_WINDOW
            )
            self.process.wait(30)
        self.process = None

    def stalled(self) -> bool:
        # Windows shows the time and size of an open file late, so ask the file itself.
        with self.output.open("rb") as f:
            size = f.seek(0, 2)
        size += games_done(self.current) if self.current and self.current.games else 0
        if size != self.said[0]:
            self.said = (size, time.monotonic())
        return time.monotonic() - self.said[1] > STALL

    def release_due(self, night: bool) -> Job | None:
        """Near the end of the night everything proven becomes the next live version, if it wins
        the final match. Never by day: what was not ready waits for the next night."""
        waiting = promote.read()
        if not waiting["waiting"] or waiting.get("held"):
            return None
        t = datetime.now(TZ)
        minute = t.hour * 60 + t.minute
        if self.store.get("released") == finals.name(t):
            return None  # one new version for each final match: the one that played it
        if finals.evening(t):  # a day on which the owner wants one in the evening too, from GitHub
            if minute >= PLAY_UNTIL * 60 + 45 or not promote.final_played():
                return None
            return Job(f"release_{finals.name(t)}", "Making the next version", "lab.promote", [])
        if not night or not RELEASE_AT <= minute < PLAY_FROM * 60:
            return None
        if minute < FALLBACK_AT and self.store.get("cloud_on") and not promote.final_played():
            return None  # the final match is still being played on GitHub
        left = PLAY_FROM * 60 - 10 - minute
        minutes = max(0, min(RELEASE_MINUTES, left))
        return Job(
            f"release_{t.date()}", "Making the next version", "lab.promote", ["--minutes", str(minutes)]
        )

    def full_power(self, night: bool) -> None:
        """All cores at night. By day three stay free for the user, even while paused."""
        if night == self.night:
            return
        self.night = night
        self.halt("changing between day and night")
        use_cores(0 if night else FIRST_CORE, LAST_CORE)  # the next job inherits this
        self.thermostat.most = NIGHT if night else FULL
        self.thermostat.at_once = self.at_once = min(self.at_once, self.thermostat.most)
        log.info("Night: all cores" if night else "Day: some cores stay free")

    def check_heat(self) -> str:
        """Every few seconds. Fewer games when it gets warm, a rest when it gets hot."""
        if time.monotonic() < self.next_heat_check:
            return "resting" if self.thermostat.resting else ""
        self.next_heat_check = time.monotonic() + HEAT_EVERY
        self.heat = self.thermometer.read()
        before = self.thermostat.at_once
        running = self.process is not None
        if running and self.current and self.current.module in MEASURES_HEAT and (self.heat or 0) < STOP:
            return ""  # it measures the heat itself
        answer = self.thermostat.step(self.heat, time.monotonic(), running)
        self.at_once = self.thermostat.at_once
        if self.at_once != before:
            log.info("Now %s games at once (temperature %s)", self.at_once, self.heat)
            SPEED.write_text(str(self.at_once))  # tests read that number themselves
        if answer == "stop":
            self.store.set("too_hot_degrees", self.heat)
            self.store.set("too_hot", time.time())
            self.store.alert(
                f"hot:{time.time():.0f}",
                f"🌡 The processor reached {self.heat:.0f} °C. Tests rest for 10 minutes, then go on"
                f" with {self.at_once} at once. Finished games are kept.",
            )
        if answer in {"stop", "rest", "restart"}:
            self.halt(f"{self.heat:.0f} degrees, {answer}")
        # Work with a fixed number of threads only grows by starting again: not for one more.
        alone = self.current and (
            not self.current.parallel or self.current.module in {"lab.sprt", *MEASURES_HEAT}
        )
        if self.process and not alone and self.at_once >= self.started_with + 3:
            self.halt("changing speed")
        return "resting" if self.thermostat.resting else ""

    def renew(self) -> bool:
        """New code can need new versions of modules that are in memory already: then this program
        ends, between two jobs, and the supervisor starts it again. The laptop once did nothing for
        hours because of that (29 December 2026). Also on request: "restart_lab" in the store."""
        if self.process or not (self.wants_renewal or self.store.get("restart_lab")):
            return False
        self.store.set("restart_lab", False)
        self.store.set("planned_restarts", [time.time()])
        log.info("Starting again with the newest code")
        return True

    def report(self, job: Job | None, why: str) -> None:
        """For /status and the morning message."""
        done = games_done(job) if job and job.games else 0
        self.samples = [*self.samples, (time.time(), done)][-120:]
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        speed = (
            (d1 - d0) / (t1 - t0) if t1 - t0 > 120 and d1 > d0 else self.store.get("lab", {}).get("speed", 0)
        )
        waiting = self.pending()
        left = sum(j.games for j in waiting) - done
        note = RESULTS / "pgn" / (job.games_in if job else "-") / "sprt.json"
        self.store.set(
            "lab",
            {
                "sprt": json.loads(note.read_text(encoding="utf-8")) if note.exists() else None,
                "time": time.time(),
                "job": job.title if job else None,
                "next": waiting[0].title if waiting else None,
                "done": done,
                "total": job.games if job else 0,
                "waiting": len(waiting) - (1 if job else 0),
                "speed": speed,
                "seconds_left": left / speed if speed else None,
                "halted": why,
                "temperature": self.heat,
                "at_once": self.at_once,
            },
        )

    def run(self) -> None:
        failures: dict[str, int] = {}
        while True:
            try:
                importlib.reload(jobs)  # the list may have grown
            except Exception:
                log.exception("Cannot read the job list, keeping the old one")
                self.wants_renewal = time.monotonic() - self.began > RENEW_AFTER
            if self.renew():
                return
            running = self.current if self.process else None
            job = running or next((j for j in self.pending() if failures.get(j.name, 0) < 3), None)
            power_now = battery(STATE / "test-battery")
            why = self.store.get("lab_hold", "") if tests_may_run(power_now) else "on battery"
            busy = live_bot_busy(self.store)
            if busy:
                self.last_live = time.monotonic()
            # Paused or at night no new game follows, so there is nothing to wait for.
            next_game = not self.store.get("paused") and not schedule.training(self.store)
            if not why and (busy or (next_game and time.monotonic() - self.last_live < QUIET)):
                why = "live game"
            if not why and playing_hours(self.store):
                why = "playing hours"
            night = schedule.training(self.store)
            self.full_power(night)
            release = self.release_due(night)
            ready = release and failures.get(release.name, 0) < 3 and not why
            if ready and (not running or running.name != release.name):
                self.halt("making the next version")
                job = release
            if not why and self.check_heat():
                why = "cooling down"
            if why:
                self.heat = self.thermometer.read()  # for the reports; nothing of ours runs
                self.halt(why)
                if why in {"playing hours", "live game"} and not live_bot_busy(self.store):
                    self.set_power(self.store.get("live_power", power.OFF))
            else:
                if self.process and self.process.poll() is None and self.stalled():
                    self.halt("no sign of life for 45 minutes")
                    failures[job.name] = failures.get(job.name, 0) + 1
                    log.error("%s hangs, attempt %s", job.name, failures[job.name])
                    continue
                if self.process is None and job:
                    self.start(job)
                elif self.process and self.process.poll() is not None:
                    code, self.process = self.process.returncode, None
                    log.info("%s ended with code %s", job.name if job else "?", code)
                    if job and code == 0 and job.module == "lab.promote":
                        log.info(
                            "Version step: %s",
                            self.output.read_text(encoding="utf-8", errors="replace")[-200:],
                        )
                    elif job and code == 0:
                        self.store.set("jobs_done", {**self.finished(), job.name: time.time()})
                    elif job:
                        failures[job.name] = failures.get(job.name, 0) + 1
                        if failures[job.name] == 3:
                            self.store.alert(
                                f"job:{job.name}", f"⚠️ Background job failed 3 times: {job.title}"
                            )
            self.report(job, why)
            # Look at the battery often: jobs must stop at once when it gets low.
            for _ in range(10):
                time.sleep(1)
                if not why and self.process and self.check_heat():
                    break
                enough = tests_may_run(battery(STATE / "test-battery"))
                if self.process and (not enough or live_bot_busy(self.store)):
                    break


def main() -> None:
    logging.basicConfig(level=logging.INFO, handlers=[rotating_log("lab")])
    children_die_with_me()
    lowest_priority()
    use_cores(FIRST_CORE, LAST_CORE)
    Worker().run()


if __name__ == "__main__":
    main()
