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
    power[0] = (True, 51)  # the tests go on: no message
    report.tick(T0 + 90)
    assert alerts(store) == ["proven"]
    power[0] = (True, 50)
    for t in range(120, 3000, 60):
        report.tick(T0 + t)
    assert alerts(store) == ["proven", "power"]


def test_a_long_report_keeps_its_end():
    old = [f"• old result {i} " + "🌡" * 40 for i in range(80)]
    lines = [
        "🔬 Training progress",
        "✅ KEPT:",
        "• good",
        "• better",
        "❌ REJECTED:",
        *old,
        "",
        "⚠️ Problems: none",
    ]
    text = nr.shortened(lines)
    assert len(text.encode("utf-16-le")) // 2 < 4096 and text.endswith("⚠️ Problems: none")
    assert "• good" in text and "old result 79" in text and "older results are not shown" in text
    assert nr.shortened(lines[:4]) == "\n".join(lines[:4])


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


def test_a_restart_on_purpose_is_no_error(world):
    tmp = world[4]
    (tmp / "supervisor.log").write_text("2030-01-01 10:00:05,1 WARNING supervisor: lab ended with code 1\n")
    at = nr.datetime(2030, 1, 1, 10, 0, 0).timestamp()
    assert len(nr.crashes(at - 60)) == 1 and nr.crashes(at - 60, (at,)) == []
    assert len(nr.crashes(at - 60, (at - 60,))) == 1  # that one was something else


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


def test_a_failed_update_is_tried_again_after_a_minute(world, monkeypatch):
    store, tg, report, _, _ = world
    report.tick(T0)
    tried = []

    def broken(*_):
        tried.append(1)
        raise ImportError("a file was being changed")

    with monkeypatch.context() as m:  # undo() would also take away the lock against real messages
        m.setattr(nr, "text", broken)
        for t in range(290, 350, 3):  # the next one is due at T0 + 290
            report.tick(T0 + t)
    assert len(tried) == 1
    sent = len(tg.outbox)
    report.tick(T0 + 351)
    assert len(tg.outbox) == sent + 1 and store.get("report_shown")["time"] == T0 + 351
    report.tick(T0 + 580)  # the old rhythm goes on
    assert len(tg.outbox) == sent + 1
    report.tick(T0 + 590)
    assert len(tg.outbox) == sent + 2


def test_the_rhythm_survives_a_restart_and_trouble_with_looking(world, monkeypatch):
    store, tg, report, _, _ = world
    report.tick(T0)
    new = nr.NightReport(store, tg, lambda: TITLES)
    monkeypatch.setattr(new, "watch", lambda *_: 1 / 0)
    new.tick(T0 + 280)
    assert len(tg.outbox) == 2
    new.tick(T0 + 291)
    assert [m for m, _ in tg.outbox][2:] == ["editMessageText"]


def test_solved_problems_leave_the_list(world):
    store, *_ = world
    now = 2_000_000_000.0
    keys = ("hot:1", "power:1", "stuck:1", "job:KD2", "crash:lab:5", "crash:telegram:5")
    keys += ("stopped:2026-12-28 20:00:00 T_x", "cloud-problem:1", "cloud-stopped:1")
    for key in keys:
        store.alert(key, f"{key} happened")
    made = store.open_alerts()[0]["created"]
    beat(store, now, temperature=95.0, halted="resting")
    store.set("cloud", {"failures": 1})
    store.set("cloud_stopped", "2 runs failed")
    old = {k for k in keys if not nr.solved(store, k, made, now, False, 0)}
    assert old == set(keys) - {"crash:lab:5", "crash:telegram:5"}
    beat(store, now, temperature=70.0)
    store.set("cloud", {"failures": 0})
    store.set("cloud_stopped", None)
    store.set("jobs_done", {"KD2": 1, "T_x": 1})
    assert nr.problems(store, 0, now, True, made + 5) == []
    assert not nr.solved(store, "crash:telegram:5", now - 60, now, True, 0)  # too fresh to say


def test_quiet_nights(world):
    store, tg, _, _, _ = world
    n = Notifier(store, tg, None, "me")
    for key in ("hot:1", "proven:a", "power-table", "swap:1"):
        store.alert(key, key)
    until = store.open_alerts()[0]["created"] + 100
    store.set("quiet_until", until)
    n.send_alerts(until - 50)
    assert [p["text"] for _, p in tg.outbox] == ["hot:1"]
    n.send_alerts(until + 1)  # the gain is in the morning report already
    assert [p["text"] for _, p in tg.outbox] == ["hot:1", "power-table", "swap:1"]
    assert not store.open_alerts()


def test_long_reports_are_split():
    from bot.messages import split

    text = "\n".join(f"line {i} " + "x" * 90 for i in range(100))
    parts = split(text)
    assert len(parts) == 3 and max(map(len, parts)) <= 3900 and "\n".join(parts) == text


def test_a_match_with_another_folder_shows_its_own_games(tmp_path, monkeypatch):
    from lab import jobs

    monkeypatch.setattr(nr, "PGN", tmp_path)
    game = '[Event "x"]\n[White "{}"]\n[Black "{}"]\n[FEN "f"]\n[Result "1-0"]\n\n1-0\n\n'
    for folder, winner in (("P_power_match", "B"), (jobs.MATCH, "A")):  # the first one does not count
        (tmp_path / folder).mkdir()
        loser = "A" if winner == "B" else "B"
        text = game.format(winner, loser) + game.format(winner, loser)
        (tmp_path / folder / "chunk_0000.pgn").write_text(text)
    job = next(j for j in jobs.JOBS if j.name == "P_power_match")
    folder = nr.folder_of(job.title, {j.name: j.title for j in jobs.JOBS})
    games, r = nr.score(folder)
    assert folder.name == jobs.MATCH and (games, r.wins, r.losses) == (2, 2, 0)


@pytest.mark.parametrize("why", ["playing hours", "live game", "on battery", "cooling down"])
def test_a_pause_on_purpose_is_no_standstill(world, why):
    store, _, report, _, _ = world
    for night in (True, False):
        if not night:
            store.set("report_until", None)
        for t in range(0, 4000, 60):
            beat(store, T0 + t, halted=why)
            report.tick(T0 + t)
            assert nr.laptop_now(store, TITLES, T0 + t, lambda *_: None) is None
        assert alerts(store) == []
        report.next_look = 0.0
    # The test should run again: from now on 20 silent minutes are too many, also by day.
    for t in range(4000, 5100, 60):
        beat(store, T0 + t)
        report.tick(T0 + t)
    assert alerts(store) == []
    for t in range(5100, 5400, 60):
        beat(store, T0 + t)
        report.tick(T0 + t)
    assert alerts(store) == ["stuck"]
    made = store.open_alerts()[0]["created"]
    beat(store, made + 60, halted=why)
    assert nr.problems(store, 0, made + 60, True, made + 60) == []


def test_github_standing_still_gives_an_alarm(world, monkeypatch):
    from bot import github

    store, state = world[0], {"left": 5, "next": "Search: x"}
    monkeypatch.setattr(github, "read", lambda name: state)
    starts = []
    monkeypatch.setattr(github, "wake_up", lambda: starts.append(1))
    g = github.GitHub()
    g.count = 12
    g.watch(store, 0)
    g.count = 0
    for t in range(60, 1260, 60):
        g.watch(store, t)
    assert alerts(store) == [] and len(starts) == 1  # first it helps itself, once
    g.watch(store, 1300)
    assert alerts(store) == ["cloud-stuck"] and "Search: x" in store.open_alerts()[0]["text"]
    store.set("cloud", {"machines": 3})
    assert nr.problems(store, 0) == []
    state["left"] = 0  # nothing to do is no problem
    g.watch(store, 9_000)
    assert g.idle_since is None


def test_a_run_with_jobs_that_still_wait_is_no_standstill(monkeypatch):
    from bot import github

    class Answer:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    jobs = {1: ["queued"], 2: ["queued", "in_progress", "in_progress"]}

    def get(url, **_):
        if url.endswith("/runs"):
            runs = [{"id": i, "status": "queued", "html_url": f"u{i}"} for i in jobs]
            return Answer({"workflow_runs": runs})
        return Answer({"jobs": [{"status": x} for x in jobs[int(url.split("/")[-2])]]})

    monkeypatch.setattr(github.requests, "get", get)
    assert github.machines() == (2, "u2", "")
    jobs[2] = ["queued"]
    assert github.machines() == (0, None, "")


def test_what_github_really_plays_is_shown(monkeypatch):
    from bot import github

    old = {
        "title": "Hash",
        "games": 9,
        "most": 20,
        "score": [1, 1, 1, 0.0, 9.0],
        "note": {},
        "games_a_second": 1,
    }
    monkeypatch.setattr(github, "read", lambda name: {"now": old, "done": {}, "left": 3, "next": "Hash"})
    monkeypatch.setattr(github, "saved_games", lambda: 5)
    monkeypatch.setattr("bot.night_report.games_left", lambda *_: 4)
    assert github.describe(18)["now"]["games"] == github.describe(18, "Hash")["now"]["games"] == 9
    new = github.describe(18, "Leela network 1: 512 wide")["now"]
    assert new["title"].startswith("Leela") and new["starting"] and new["games"] == 0
    name = "Play: Leela network 1: 512 wide, game result 10% [17]"
    assert github.PLAYING.match(name)[1] == "Leela network 1: 512 wide, game result 10%"


def test_the_charger_is_missed_by_day_too(world):
    store = world[0]
    nr.watch_charger(store, (True, 95), 1000)
    nr.watch_charger(store, (True, 94), 1100)
    assert alerts(store) == []  # it may only have been moved
    nr.watch_charger(store, (True, 90), 1400)
    nr.watch_charger(store, (True, 80), 3000)
    assert alerts(store) == ["charger"]
    nr.watch_charger(store, (True, 52), 9000)
    nr.watch_charger(store, (True, 45), 9500)
    assert alerts(store) == ["charger"] * 2
    nr.watch_charger(store, (False, 46), 9600)
    assert alerts(store) == ["charger"] * 2 + ["charger-back"]
    nr.watch_charger(store, (True, 90), 20_000)
    nr.watch_charger(store, (False, 91), 20_060)
    assert len(alerts(store)) == 3 and not store.get("charger_off")
