"""Processor speed settings: what is skipped, what is chosen. Nothing is changed in Windows."""

import json

import pytest

from bot.store import Store
from lab import power, power_test, promote, sprt, worker


def r(speed, average, hot=False):
    return {"speed": speed, "average": average, "highest": average + 3, "too_hot": hot, "seconds": 600}


def test_the_fastest_cool_one_is_chosen():
    results = {
        "boost on / 1": r(2_100_000, 80),
        "2400 MHz / 4": r(4_000_000, 75),
        "2800 MHz / 4": r(5_000_000, 88),
        "3200 MHz / 4": r(6_000_000, 101, hot=True),
        "3600 MHz / 4": r(7_000_000, 70, hot=True),
        "mild boost / 4": {"too_hot": True, "skipped": "mild boost / 3"},
    }
    assert power_test.best(results) == "2800 MHz / 4"
    text = power_test.table(results)
    assert "2800 MHz, 4: 5.00, 88 / 91" in text and "stopped, 73 °C" in text and "not tried" in text
    assert power_test.best({"boost on / 1": r(1, 50)}) is None


def test_what_must_be_hotter_is_not_tried():
    results = {"2800 MHz / 3": r(1, 90, hot=True)}
    assert power_test.hotter(results, "2800 MHz", 4) and power_test.hotter(results, "3600 MHz", 3)
    for setting, n in (("2800 MHz", 2), ("2400 MHz", 4), ("mild boost", 4)):
        assert not power_test.hotter(results, setting, n)


@pytest.mark.parametrize(
    ("verdict", "said_so"), [("PASSED", "Clearly stronger"), ("FAILED", "Not clearly stronger")]
)
def test_the_fastest_cool_setting_is_used_whatever_the_match_says(tmp_path, monkeypatch, verdict, said_so):
    used, asked, saved = [], [], []
    monkeypatch.setattr(power_test, "save", saved.append)
    s = Store(tmp_path / "s.db")
    s.set("live_threads", 3)  # the safe setting of now
    s.close()
    monkeypatch.setattr(power, "use", used.append)
    monkeypatch.setattr(power_test, "Store", lambda: Store(tmp_path / "s.db"))
    monkeypatch.setattr(promote, "Store", lambda: Store(tmp_path / "s.db"))
    monkeypatch.setattr(power_test, "NOTE", tmp_path / "power.json")
    monkeypatch.setattr(power_test, "LAST_MINUTE", 24 * 60)  # whatever the time is now
    row = {"verdict": verdict, "elo": 50.0, "margin": 20.0, "games": 100}
    monkeypatch.setattr(sprt, "main", lambda args: asked.append(args) or row)
    results = {"boost on / 1": r(2_000_000, 80), "2800 MHz / 1": r(1_600_000, 70), "2800 MHz / 4": r(5e6, 80)}
    (tmp_path / "power.json").write_text(json.dumps({"results": results, "best": "2800 MHz / 4"}))
    power_test.match()
    assert asked[0][asked[0].index("--b-time") + 1] == "1.250"
    assert used == ["2800 MHz", power.OFF] and promote.live_threads() == 4
    s = Store(tmp_path / "s.db")
    assert s.get("live_power") == s.get("tests_power") == "2800 MHz"
    said = s.open_alerts()[0]["text"]
    assert (
        "+50 ± 20 Elo in 100 games" in said
        and "SIMULATED" in said
        and "1.25 times" in said
        and said_so in said
    )
    assert power_test.SIMULATED in asked[0] and "2800 MHz with 4 threads" in saved[0]["title"]
    s.close()


def test_the_old_side_can_have_more_time(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(sprt, "RESULTS", tmp_path)
    monkeypatch.setattr(sprt, "frozen", lambda p: p)
    monkeypatch.setattr(sprt, "options_for_tests", list)

    def play(pgn, fens, sides, tc):
        seen.append((sides, tc))
        raise KeyboardInterrupt

    monkeypatch.setattr(sprt, "play_chunk", play)
    with pytest.raises(KeyboardInterrupt):
        sprt.main(["x", "a.exe", "b.exe", "--tc", "3+0.03", "--b-time", "1.5", "--max", "10"])
    sides, tc = seen[0]
    half = sides.index("-engine", 1)
    assert tc == "" and "tc=3+0.03" in sides[:half] and "tc=4.50+0.045" in sides[half:]


def test_the_old_99_percent_limit_is_removed(monkeypatch):
    start = {"PERFBOOSTMODE": 0, "PROCFREQMAX": 0, "PROCTHROTTLEMAX": 99}
    both = {"AC": dict(start), "DC": {**start, "PROCFREQMAX": 3500}}
    values = both["AC"]
    monkeypatch.setattr(power, "value", lambda name, source="AC": both[source][name])

    def powercfg(*args):
        if args[0] in {"/setacvalueindex", "/setdcvalueindex"}:
            both[args[0][4:6].upper()][args[3]] = int(args[4])
        return ""

    monkeypatch.setattr(power, "powercfg", powercfg)
    assert power.use(power.OFF) and values["PROCTHROTTLEMAX"] == 100
    assert not power.use(power.OFF)
    assert power.use("2800 MHz") and power.current() == power.current("DC") == "2800 MHz"
    both["DC"]["PROCFREQMAX"] = 3500
    assert power.use("2800 MHz") and both["DC"]["PROCFREQMAX"] == 2800


@pytest.mark.parametrize("blocked", [True, False])
def test_without_the_owners_click_the_heat_test_is_left_out(tmp_path, monkeypatch, blocked):
    s = Store(tmp_path / "s.db")
    s.set("cloud_on", True)
    monkeypatch.setattr(worker, "Store", lambda: s)
    monkeypatch.setattr(power, "blocked", lambda setting: blocked)
    names = [j.name for j in worker.Worker().pending()]
    assert ("P_power" in names) != blocked and ("P_power_match" in names) != blocked
    assert "T_threads_6" in names or "C_reserve" in names  # everything else goes on
    s.close()
