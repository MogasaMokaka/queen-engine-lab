"""Windows details: power source, low priority and the single-copy lock."""

import ctypes
import os
from ctypes import wintypes
from pathlib import Path


class PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class BatteryState(ctypes.Structure):
    _fields_ = [
        ("AcOnLine", ctypes.c_ubyte),
        ("BatteryPresent", ctypes.c_ubyte),
        ("Charging", ctypes.c_ubyte),
        ("Discharging", ctypes.c_ubyte),
        ("Spare", ctypes.c_ubyte * 4),
        ("MaxCapacity", wintypes.DWORD),
        ("RemainingCapacity", wintypes.DWORD),
        ("Rate", wintypes.DWORD),
        ("EstimatedTime", wintypes.DWORD),
        ("DefaultAlert1", wintypes.DWORD),
        ("DefaultAlert2", wintypes.DWORD),
    ]


def draining() -> bool | None:
    """Whether the battery is being emptied. None if Windows does not say."""
    state, system_battery_state = BatteryState(), 5
    try:
        failed = ctypes.windll.powrprof.CallNtPowerInformation(
            system_battery_state, None, 0, ctypes.byref(state), ctypes.sizeof(state)
        )
    except OSError:
        return None
    return None if failed or not state.BatteryPresent else bool(state.Discharging)


def battery(override: Path | None = None) -> tuple[bool, int]:
    """(running on battery, percent left). A battery that is not being emptied counts as
    plugged in, whatever Windows says about the charger. A file with a number in it replaces
    the real reading, for tests only."""
    if override is not None and override.exists():
        return True, int(override.read_text().strip() or 0)
    status = PowerStatus()
    ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
    percent = status.BatteryLifePercent if ok and status.BatteryLifePercent <= 100 else 100
    return bool(ok) and status.ACLineStatus == 0 and draining() is not False, percent


def keep_awake(yes: bool, screen: bool = False) -> None:
    """Ask Windows not to sleep while this program runs. No setting is changed: the
    request ends with the program. On battery Windows only respects it for long if the
    screen stays on too."""
    continuous, system_required, display_required = 0x80000000, 0x1, 0x2
    flags = continuous | (system_required if yes else 0) | (display_required if yes and screen else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(wintypes.DWORD(flags))


def lower_priority() -> None:
    """Below normal, so the laptop stays pleasant to use. Child processes inherit it."""
    below_normal = 0x4000
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass(wintypes.HANDLE(kernel.GetCurrentProcess()), below_normal)


_locks = []


def only_copy(name: str) -> bool:
    """False if another process already holds this name. Windows frees it if we crash."""
    already_exists = 183
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, f"Local\\{name}")
    if ctypes.get_last_error() == already_exists:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        return False
    _locks.append(handle)
    return True


def alive(pid: int) -> bool:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = wintypes.DWORD()
    kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
    kernel.CloseHandle(wintypes.HANDLE(handle))
    return code.value == 259 and pid != os.getpid()


def use_cores(first: int, last: int) -> None:
    """Keep this process, and all it starts, on physical cores first..last (two threads each)."""
    mask = sum(0b11 << (2 * core) for core in range(first, last + 1))
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetProcessAffinityMask(wintypes.HANDLE(kernel.GetCurrentProcess()), ctypes.c_size_t(mask))


def one_thread_each() -> None:
    """Keep this process, and all it starts, on the first thread of each of the eight cores. Two
    search threads then never share one core, which would cost each of them much of its speed."""
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetProcessAffinityMask(wintypes.HANDLE(kernel.GetCurrentProcess()), ctypes.c_size_t(0x5555))


def normal_priority() -> None:
    """Undo a lowered priority. Programs started from here get the same."""
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass(wintypes.HANDLE(kernel.GetCurrentProcess()), 0x20)


def lowest_priority() -> None:
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass(wintypes.HANDLE(kernel.GetCurrentProcess()), 0x40)


class _Basic(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _Extended(ctypes.Structure):
    _fields_ = [
        ("Basic", _Basic),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def children_die_with_me() -> bool:
    """If this program is killed, Windows ends everything it started. No strays are left."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)
    info = _Extended()
    info.Basic.LimitFlags = 0x2000  # kill on close
    extended_limits = 9
    handle = wintypes.HANDLE(job)
    ok = kernel.SetInformationJobObject(handle, extended_limits, ctypes.byref(info), ctypes.sizeof(info))
    ok = ok and kernel.AssignProcessToJobObject(handle, wintypes.HANDLE(kernel.GetCurrentProcess()))
    _locks.append(job)  # stays open until we end
    return bool(ok)
