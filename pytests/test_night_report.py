"""The pinned progress message: one message, edited, and alerts only when they matter."""

import csv

import pytest

from bot import night_report as nr
from bot import progress
from bot.store import Store
from bot.telegram import Notifier, Telegram

T0 = 1_798_472_410.0
TITLES = {"S_test": "Better pawns", "KD": "A study"}


def games(*scores):
    out = ""
    for i, (white, result) in enumerate(scores):
        black = "B" if white == "A" else "A"
        out += f'[Event "x"]\n[White "{white}"]\n[Black "{black}"]\n'
        out += f'[Result "{result}"]\n[FEN "f{i // 2}"]\n\n1. e4\n\n'
    return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "PGN", tmp_path / "pgn")
    monkeypatch.setattr(nr, "LOGS", tmp_path)
    monkeypatch.setattr(progress, "RESULTS", tmp_path / "matches.csv")
    monkeypatch.setattr(nr, "battery", lambda _=None: world_power[0])
    world_power = [(False, 99)]
    folder = tmp_path / "pgn" / "S_test"
    folder.mkdir(parents=True)
    pairs = [("A", "1-0"), ("B", "1/2-1/2")] * 11 + [("A", "0-1"), ("B", "1-0")] * 2
    (folder / "chunk_0.pgn").write_text(games(*pairs))
    (folder / "chunk_1.partial").write_text(games(("A", "1-0"), ("B", "*")).replace('"f0"', '"f99"'))
    store = Store(tmp_path / "s.db")
    store.set("train_from", T0)
    store.set("report_from", T0)
    store.set("report_until", T0 + 40_000)
    store.set("jobs_done", {"old": T0 - 5, "KD": T0 + 5})
    beat(store, T0)
    tg = Telegram("", "1")
    yield store, tg, nr.NightReport(store, tg, lambda: TITLES), world_power, tmp_path
    store.close()


def beat(store, now, **more):
    lab = {"time": now, "job": "Better pawns", "waiting": 3, "temperature": 87.0, "halted": ""}
    store.set("lab", lab | more)


def alerts(store):
    return [r["key"].split(":")[0] for r in store.open_alerts()]


def test_one_silent_pinned_message_that_is_edited(world):
    store, tg, report, _, _ = world
    for minute in range(0, 21):
        beat(store, T0 + minute * 60)
        report.tick(T0 + minute * 60)
    did = [m for m, _ in tg.outbox]
    assert did == ["sendMessage", "pinChatMessage"] + ["editMessageText"] * 4
    assert tg.outbox[0][1]["disable_notification"] and tg.outbox[1][1]["disable_notification"]
    lines = tg.outbox[0][1]["text"].split("\n")
    for line in (
        "Test: Better pawns",
        "Running on: laptop",
        "Score: 11 wins, 11 draws, 4 losses",
        "Looks: better",
        "Jobs finished: 1 of 2",
        "Time left for all jobs: not known yet",
        "✅ KEPT: none yet",
        "❌ REJECTED: none yet",
        "🌡 Laptop: 87 °C, charger plugged in",
        "⚠️ Problems: none",
    ):
        assert line in lines, line
    assert "(next update: " in lines[1] and lines[3] == "▶️ NOW"
    report.tick(T0 + 40_000)
    report.tick(T0 + 50_000)
    assert [m for m, _ in tg.outbox][-2:] == ["editMessageText", "unpinChatMessage"]


def test_lost_message_is_replaced_and_an_unreachable_one_is_not(world, monkeypatch):
    store, tg, report, _, _ = world
    report.tick(T0)
    monkeypatch.setattr(tg, "edit", lambda *_: "retry")
    report.tick(T0 + 300)
    assert len(tg.outbox) == 2
    monkeypatch.setattr(tg, "edit", lambda *_: "gone")
    report.tick(T0 + 360)
    assert [m for m, _ in tg.outbox][2:] == ["sendMessage", "pinChatMessage"]


def test_alerts_only_for_gains_and_trouble(world):
    store, _, report, power, tmp = world
    rows = [
        {"match": n, "title": n, "elo": e, "margin": 5, "games": 9, "verdict": v, "time": T0 + 10}
        for n, e, v in (("good", 20, "PASSED"), ("bad", -20, "FAILED"))
    ]
    with (tmp / "matches.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    report.tick(T0 + 20)
    report.tick(T0 + 60)
    assert alerts(store) == ["proven"]
    power[0] = (True, 80)
    for t in range(90, 3000, 60):
        report.tick(T0 + t)
    assert alerts(store) == ["proven", "power"]


def test_silence_and_crashes(world):
    store, _, report, _, tmp = world
    report.tick(T0)
    for t in range(60, 1300, 60):
        report.tick(T0 + t)
    assert alerts(store) == ["stuck"]
    (tmp / "lab.log").write_text(
        "2030-01-01 10:00:00,1 INFO lab: T_x ended with code 1\n"
        "2030-01-01 10:00:09,1 INFO lab: T_y ended with code 0\n"
        "2020-01-01 10:00:00,1 INFO lab: T_z ended with code 1\n"
    )
    report.tick(T0 + 1400)
    report.tick(T0 + 1500)
    assert alerts(store) == ["stuck", "stopped"]


def test_the_morning_report_counts_an_early_night(world):
    from bot.store import local_day

    store, _, _, _, tmp = world
    (tmp / "matches.csv").write_text(
        f"match,title,elo,margin,games,verdict,time\nm,Early,9,2,50,PASSED,{T0 + 60}\n"
    )
    from datetime import timedelta

    assert "Early" in progress.morning(store, local_day(T0) + timedelta(days=1), TITLES)


def test_weekly_message_waits_for_the_morning(world):
    store, tg, _, _, _ = world
    n = Notifier(store, tg, None, "me")
    store.alert("weekly-test:1", "x")
    n.send_alerts()
    assert not tg.outbox
    store.set("report_until", None)
    n.send_alerts()
    assert len(tg.outbox) == 1


def test_reasons_problems_and_time_left(world):
    store, *_ = world
    base = {"games": 100, "margin": 10, "verdict": "FAILED"}
    assert nr.why_not(base | {"elo": 55}).startswith("lost a game on time")
    assert nr.why_not(base | {"elo": 3}).startswith("no gain")
    assert nr.why_not(base | {"elo": -30}).startswith("weaker")
    assert nr.why_not(base | {"elo": 3, "verdict": "UNDECIDED"}).startswith("no clear answer")
    assert nr.games_left(20, 1000, None) is None
    assert nr.games_left(200, 1000, {"evidence": 1.5, "bound": 3.0}) == 200
    assert nr.games_left(900, 1000, {"evidence": 0.4, "bound": 3.0}) == 100
    store.alert("hot:1", "🌡 The processor reached 92 °C. Tests rest.")
    store.alert("proven:x", "fine")
    said = nr.problems(store, 0)
    assert len(said) == 1 and "The processor reached 92 °C" in said[0]
