"""The owner's rule since 29 December 2026: full speed below 100 degrees. At 100 everything pauses,
and goes on as soon as the processor has cooled to 90. Finished games are always kept.

It replaces the old limits of 85 and 90 degrees, and the 82 degrees for the live bot.
"""

import ctypes
import subprocess
from ctypes import wintypes

from bot.supervisor import NO_WINDOW

STOP, RESTED = 100, 90  # degrees Celsius: pause, and go on again
CAREFUL = 2  # games at once while the temperature cannot be read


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
    """Decides; the worker acts."""

    def __init__(self, most: int) -> None:
        self.most = most
        self.at_once = most
        self.resting = False

    def step(self, t: float | None) -> str:
        """ "stop": 100 degrees. "resting": not yet down to 90. "": full speed."""
        if self.resting:
            if t is None or t > RESTED:
                return "resting"
            self.resting = False
        if t is None:  # blind: stay careful
            self.at_once = min(CAREFUL, self.most)
            return ""
        self.at_once = self.most
        if t >= STOP:
            self.resting = True
            return "stop"
        return ""
