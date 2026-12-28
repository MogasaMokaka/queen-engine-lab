"""Keeps the processor cool: around 80 degrees, not above 85 for more than a minute.

The number of games at once follows the temperature. At 90 degrees everything rests for
ten minutes. Finished games are always kept.
"""

import ctypes
import subprocess
from ctypes import wintypes

from bot.supervisor import NO_WINDOW

STOP, TOO_WARM, AIM, RESTED = 90, 85, 80, 70  # degrees Celsius
REST = 10 * 60  # seconds without work after 90 degrees
FEWER_AFTER, RESTART_AFTER = 10, 40  # seconds above 85
MORE_AFTER = 180  # seconds clearly below 80 before one more game is tried
REMEMBER = 45 * 60  # do not go back to a number that was too hot before this
FIRST = 2  # games at once to begin with


def slow_reading() -> float | None:
    command = (
        r"(Get-Counter '\Thermal Zone Information(*)\Temperature' -ErrorAction SilentlyContinue)"
        r".CounterSamples | Where-Object InstanceName -like '*cpu*' | ForEach-Object CookedValue"
    )
    try:
        run = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=NO_WINDOW,
        )
        return max(float(x) for x in run.stdout.split()) - 273
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


class _Value(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("number", ctypes.c_double)]


class Thermometer:
    """Asks Windows directly: a reading every few seconds costs next to nothing."""

    def __init__(self) -> None:
        self.pdh = ctypes.WinDLL("pdh")
        self.query, self.counter = ctypes.c_void_p(), ctypes.c_void_p()
        path = r"\Thermal Zone Information(\_TZ.CPUZ)\Temperature"
        ok = self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)) == 0
        self.ok = ok and not self.pdh.PdhAddEnglishCounterW(
            self.query, path, None, ctypes.byref(self.counter)
        )

    def read(self) -> float | None:
        if self.ok and self.pdh.PdhCollectQueryData(self.query) == 0:
            value = _Value()
            double = 0x200
            if self.pdh.PdhGetFormattedCounterValue(self.counter, double, None, ctypes.byref(value)) == 0:
                return value.number - 273
        return slow_reading()


class Thermostat:
    """Decides; the worker acts. All times come from outside, so it can be tested."""

    def __init__(self, most: int) -> None:
        self.most = most
        self.at_once = FIRST
        self.warm_since: float | None = None
        self.cool_since: float | None = None
        self.lowered = False
        self.rest_until = 0.0
        self.resting = False
        self.limit, self.limit_until = 99, 0.0  # this many games were too hot, until then

    def fewer(self, now: float) -> None:
        self.limit, self.limit_until = self.at_once, now + REMEMBER
        self.at_once = max(1, self.at_once - 1)

    def step(self, t: float | None, now: float, busy: bool = True) -> str:
        """ "stop": 90 degrees. "rest": one game is too much. "restart": with fewer games.
        "": go on."""
        if self.resting:
            if now < self.rest_until or (t or 0) > RESTED:
                return "resting"
            self.resting, self.warm_since, self.cool_since, self.lowered = False, None, None, False
        if t is None:  # blind: stay careful
            self.at_once = min(self.at_once, FIRST)
            return ""
        if t >= STOP:
            self.fewer(now)
            self.resting, self.rest_until = True, now + REST
            return "stop"
        if t > TOO_WARM:
            self.cool_since = None
            self.warm_since = now if self.warm_since is None else self.warm_since
            above = now - self.warm_since
            alone = self.at_once == 1 and not self.lowered
            if above >= FEWER_AFTER and not self.lowered and not alone:
                self.fewer(now)  # tests take this number as soon as a few games end
                self.lowered = True
            if above >= RESTART_AFTER:
                self.warm_since = None
                if alone:
                    self.resting, self.rest_until = True, now + 60
                    return "rest"
                self.lowered = False
                return "restart"
            return ""
        self.warm_since, self.lowered = None, False
        if t > AIM - 2 or not busy:
            self.cool_since = None
            return ""
        self.cool_since = now if self.cool_since is None else self.cool_since
        room = self.at_once + 1 < self.limit or now >= self.limit_until
        if now - self.cool_since >= MORE_AFTER and self.at_once < self.most and room:
            self.at_once += 1
            self.cool_since = None
        return ""
