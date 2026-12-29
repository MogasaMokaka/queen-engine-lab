"""Windows' processor speed settings for this laptop, the same on the charger and on battery.

Every setting is a pair: boost mode and highest frequency in MHz (0: no limit). Only
powercfg is used, on the Balanced plan, without administrator rights.
"""

import subprocess
import winreg

from bot.supervisor import NO_WINDOW

PLAN = "381b4222-f694-41f0-9685-ff5bb260df2e"  # Balanced
OFF, ON = "boost off", "boost on"
SETTINGS = {
    OFF: (0, 0),
    "2400 MHz": (2, 2400),
    "2800 MHz": (2, 2800),
    "3200 MHz": (2, 3200),
    "3600 MHz": (2, 3600),
    "mild boost": (3, 0),
    ON: (2, 0),  # as Windows had it before 28 December 2026
}


def powercfg(*args: str) -> str:
    run = subprocess.run(
        ["powercfg", *args], capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW
    )
    if run.returncode:
        raise OSError(f"powercfg {args[0]}: {(run.stdout + run.stderr).strip()[:200]}")
    return run.stdout


def value(name: str, source: str = "AC") -> int:
    text = powercfg("/qh", PLAN, "SUB_PROCESSOR", name)
    line = next(x for x in text.splitlines() if f"{source} Power Setting Index" in x)
    return int(line.split(":")[1], 16)


def blocked(setting: str) -> bool:
    """Windows' power mode, when it is not Balanced, has a frequency limit of its own that wins.
    Only an administrator can change that one; the owner can choose the mode Balanced."""
    if not SETTINGS[setting][1]:
        return False
    key = r"SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
        try:
            mode = winreg.QueryValueEx(k, "ActiveOverlayAcPowerScheme")[0]
        except OSError:
            return False
    return mode.strip("0-") != ""


def current(source: str = "AC") -> str:
    now = (value("PERFBOOSTMODE", source), value("PROCFREQMAX", source))
    return next((k for k, v in SETTINGS.items() if v == now), "unknown")


def use(setting: str) -> bool:
    """True if something was changed."""
    done = [current(s) == setting and value("PROCTHROTTLEMAX", s) == 100 for s in ("AC", "DC")]
    if all(done):
        return False
    boost, frequency = SETTINGS[setting]
    for source, ready in zip(("ac", "dc"), done, strict=True):
        if ready:
            continue
        how = f"/set{source}valueindex"
        powercfg(how, PLAN, "SUB_PROCESSOR", "PERFBOOSTMODE", str(boost))
        powercfg(how, PLAN, "SUB_PROCESSOR", "PROCFREQMAX", str(frequency))
        # Anything below 100% would switch boost off by itself in the power mode Balanced.
        powercfg(how, PLAN, "SUB_PROCESSOR", "PROCTHROTTLEMAX", "100")
    powercfg("/setactive", PLAN)
    if current() != setting or current("DC") != setting:
        raise OSError(f"Windows did not take the setting {setting}")
    return True
