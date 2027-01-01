import os
import subprocess
import sys
import time

import pytest

from bot import power, rules, supervisor
from bot.power import alive, battery, only_copy
from bot.rules import stay_awake
from bot.store import Store


@pytest.fixture
def child(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "LOGS", tmp_path)
    (supervisor.ROOT / "state").mkdir(exist_ok=True)

    def make(code):
        return supervisor.Child("part", [sys.executable, "-u", "-c", code], dict(os.environ))

    return make


def test_crashing_part_is_restarted_slower_and_reported_once(child, tmp_path, monkeypatch):
    store = Store(tmp_path / "x.db")
    clock = [1000.0]
    monkeypatch.setattr(supervisor.time, "monotonic", lambda: clock[0])
    part = child("print('hello'); raise SystemExit(3)")
    waits = []
    for _ in range(4):
        part.watch(store)
        part.process.wait(20)
        part.watch(store)
        waits.append(part.next_start - clock[0])
        part.watch(store)
        assert part.process is None  # still waiting
        clock[0] = part.next_start
    assert waits == [5, 10, 20, 40]
    alerts = store.open_alerts()
    assert len(alerts) == 1 and "stopped 3 times" in alerts[0]["text"]
    store.close()
    time.sleep(0.3)
    assert "hello" in (tmp_path / "part-output.log").read_text(encoding="utf-8")


def test_a_planned_restart_is_no_crash(child, tmp_path):
    store = Store(tmp_path / "x.db")
    part = child("raise SystemExit(1)")
    for _ in range(4):
        store.set("planned_restarts", [time.time()])
        part.next_start = 0
        part.watch(store)
        part.process.wait(20)
        part.watch(store)
    assert not part.crashes and not store.open_alerts()
    store.close()


def test_single_copy_lock_is_freed_when_its_owner_dies():
    code = (
        "from bot.power import only_copy; import time;"
        "print(only_copy('queen-test-lock'), flush=True); time.sleep(60)"
    )
    owner = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, cwd=supervisor.ROOT
    )
    assert owner.stdout.readline().strip() == "True"
    assert not only_copy("queen-test-lock")
    assert alive(owner.pid)
    owner.kill()
    owner.wait()
    time.sleep(0.2)
    assert not alive(owner.pid)
    assert only_copy("queen-test-lock")


def test_awake_on_battery_only_when_we_can_play():
    full, low, plugged = (True, 90), (True, 40), (False, 10)
    assert stay_awake(plugged, connected=False, in_game=False, may_play=False)
    assert stay_awake(full, connected=True, in_game=False, may_play=True)
    assert stay_awake(low, connected=True, in_game=True, may_play=True)  # finish the game
    assert not stay_awake(low, connected=True, in_game=False, may_play=True)
    assert not stay_awake(full, connected=False, in_game=True, may_play=True)  # no internet
    assert not stay_awake(full, connected=True, in_game=False, may_play=False)  # paused or night


def test_the_main_loop_asks_windows(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(supervisor, "keep_awake", lambda yes, screen: asked.append((yes, screen)))
    monkeypatch.setattr(supervisor, "battery", lambda: (True, 80))
    monkeypatch.setattr(supervisor.schedule, "training", lambda _: False)
    store, cut = Store(tmp_path / "x.db"), supervisor.PowerCut()
    store.set("heartbeat", {"time": time.time(), "games": []})
    supervisor.stay_up(store, cut)
    store.set("heartbeat", {"time": time.time() - 600, "games": ["a"]})
    supervisor.stay_up(store, cut)
    store.close()
    assert asked == [(True, True), (False, True)]


def test_tests_go_on_above_half_a_battery():
    enough = rules.tests_may_run
    assert enough((True, 51)) and enough((False, 5)) and not enough((True, 50))
    assert stay_awake((True, 51), connected=False, in_game=False, may_play=False, testing=True)
    assert not stay_awake((True, 50), connected=True, in_game=False, may_play=False, testing=True)


@pytest.mark.parametrize(
    ("line", "draining", "unplugged"), [(0, True, True), (0, False, False), (0, None, True), (1, True, False)]
)
def test_a_battery_that_is_not_emptied_counts_as_plugged_in(monkeypatch, line, draining, unplugged):
    class Kernel:
        @staticmethod
        def GetSystemPowerStatus(status):
            status._obj.ACLineStatus, status._obj.BatteryLifePercent = line, 99
            return 1

    monkeypatch.setattr(power.ctypes.windll, "kernel32", Kernel)
    monkeypatch.setattr(power, "draining", lambda: draining)
    assert power.battery() == (unplugged, 99)


def test_a_late_report_is_restarted(tmp_path):
    store, late, now = Store(tmp_path / "x.db"), supervisor.LateReport(), 1e9
    store.set("report_until", now + 90_000)
    store.set("report_shown", {"time": now})
    found = []
    for t in range(0, 1200, 30):
        if late.late(store, now + t):
            found.append(t)
    assert found == [450, 900]  # after 7 minutes, and not again at once
    assert not late.late(store, now + 9000)  # the laptop slept: give it time
    assert not late.late(store, now + 9030)
    store.set("report_until", None)  # by day it comes every 15 minutes
    store.set("day_shown", {"time": now + 9030})
    found = [t for t in range(0, 1500, 30) if late.late(store, now + 9030 + t)]
    assert found == [1230]
    store.close()


def test_after_a_power_cut_the_laptop_wakes_up_for_good(tmp_path, monkeypatch):
    asked, clock, unplugged = [], [1000.0], [True]
    monkeypatch.setattr(supervisor, "keep_awake", lambda yes, screen: asked.append((yes, screen)))
    monkeypatch.setattr(supervisor, "battery", lambda: (unplugged[0], 45))
    monkeypatch.setattr(supervisor.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(supervisor.schedule, "training", lambda _: True)  # night
    store, cut = Store(tmp_path / "x.db"), supervisor.PowerCut()
    supervisor.stay_up(store, cut)  # power off: it may sleep
    unplugged[0] = False
    supervisor.stay_up(store, cut)  # power is back, no internet yet
    clock[0] += supervisor.SCREEN_ON + 1
    supervisor.stay_up(store, cut)
    store.close()
    assert asked == [(False, True), (True, True), (True, False)]


def test_battery_override(tmp_path):
    flag = tmp_path / "battery"
    unplugged, percent = battery(flag)
    assert isinstance(unplugged, bool) and 0 <= percent <= 100
    flag.write_text("35")
    assert battery(flag) == (True, 35)
