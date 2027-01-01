"""Both matches of a new version, the fast one and the long one. Nothing is sent or started."""

import json
from datetime import datetime

import pytest

from bot import github, hands_off
from bot.settings import TZ
from bot.store import Store
from lab import cloud, finals, jobs, laptop_speed, long_match, promote, worker

LATE, NIGHT = "2026-12-29-late", "2026-12-30-night"


def t(hour, minute=0, day=29):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def test_a_leela_network_starts_the_match_at_once_this_night():
    won, left = ["S_x", "N_leela_1"], ["N_leela_2"]
    assert finals.due(won, ["S_y"], t(18)) and finals.due(won, [], t(1, 0, 30))
    assert finals.due(won, left, t(18))  # a safe version early
    assert not finals.due(won, left, t(23)) and finals.due(won, [], t(23))  # then the best of all
    assert finals.due(won, left, t(1, 5, 30))  # but not beyond this
    assert not finals.due(["S_x"], [], t(18)) and not finals.due([], [], t(4, 0, 30))
    assert not finals.due(won, [], t(5, 30, 30))  # too late for the long match
    assert not finals.due(won, [], t(18, 0, 30))  # an ordinary day


def test_the_night_leaves_time_for_the_long_match():
    assert finals.due(["S_x"], ["N_leela_2"], t(3, 45, 31)) and not finals.due(["S_x"], [], t(3, 44, 31))
    assert finals.near(t(2, 45, 31)) and not finals.near(t(2, 44, 31)) and not finals.near(t(5, 0, 31))
    assert finals.over(t(5, 1, 31)) and not finals.over(t(4, 50, 31)) and not finals.over(t(20))
    assert finals.name(t(18)) == finals.name(t(22, 29)) == LATE
    assert finals.name(t(23)) == finals.name(t(3, 29, 30)) == NIGHT  # the same version over midnight
    assert finals.name(t(3, 45, 30)) == "2026-12-30"
    assert finals.name(t(8, 0, 30)) == "2026-12-30" and finals.name(t(4, 0, 31)) == "2026-12-31"
    assert finals.deadline(t(23)) == t(7, 0, 30) == finals.deadline(t(4, 0, 30))


FINAL = {
    "a": ["Threads=4", "P X=1"],
    "b": ["Threads=4"],
    "openings": "varied.epd",
    "seed": 5,
    "options": {"Threads": 4, "P X": 1},
    "waiting": ["S_x"],
    "source": "s",
    "network": "n",
    "day": LATE,
}


def test_the_leela_networks_go_before_a_long_match_nobody_waits_for(monkeypatch):
    monkeypatch.setattr(jobs, "JOBS", [jobs.Job("N_leela_1", "x", "lab.sprt", [])])
    state = {"long_setup": long_match.setup(FINAL, None)}
    assert not cloud.long_due(state) and cloud.long_due(state | {"done": {"N_leela_1": {}}})
    later = datetime.now(TZ).timestamp() + 99
    assert cloud.long_due({"long_setup": long_match.setup(FINAL, later)})  # a version waits for it
    assert not cloud.long_due({"long_setup": long_match.setup(FINAL, later - 999)})
    plan = {"kind": "long", "name": long_match.name(LATE), **state["long_setup"]}
    monkeypatch.setattr(cloud, "known_chunks", lambda _: {0, 1, 2})
    parts = cloud.parts_for(plan)
    assert plan["tc"] == "60+0.6" and parts["machines"] == 18 and parts["chunks"][:2] == [3, 4]
    assert len(parts["chunks"]) == 297


@pytest.mark.parametrize(("games", "until", "ends"), [(600, None, True), (400, None, False), (400, 1, True)])
def test_the_long_match_ends_with_its_last_game_or_at_seven(tmp_path, monkeypatch, games, until, ends):
    row = {"elo": 5.0, "margin": 9.0, "games": games, "wins": 1, "draws": 2, "losses": 0}
    monkeypatch.setattr(cloud, "show_games", lambda *_: ([], row))
    monkeypatch.setattr(cloud, "save", lambda _: None)
    monkeypatch.setattr(cloud, "LONG_FINAL", tmp_path / "long.json")
    state = {"long_setup": long_match.setup(FINAL, until)}
    plan = {"title": "x", **state["long_setup"]}
    assert cloud.combine_long(plan, [], state) == ends
    assert ("long_setup" in state) != ends and (tmp_path / "long.json").exists() == ends
    if ends:
        assert json.loads((tmp_path / "long.json").read_text())["complete"] == (games == 600)


def test_a_faster_machine_gets_less_time():
    assert laptop_speed.clock(60, 0.6, laptop_speed.LAPTOP) == "60.00+0.600"
    assert laptop_speed.clock(60, 0.6, 2 * laptop_speed.LAPTOP) == "30.00+0.300"
    with pytest.raises(SystemExit):
        laptop_speed.clock(60, 0.6, 1000)


@pytest.fixture
def played(monkeypatch):
    files = {"final.json": {"day": LATE, "elo": 30, "margin": 9}, "long.json": {}}
    monkeypatch.setattr(github, "read", lambda name: files.get(name, {}))
    monkeypatch.setattr(finals, "name", lambda t=None: LATE)
    monkeypatch.setattr(hands_off, "is_on", lambda _: False)  # not the real /away of this laptop
    return files


def test_a_version_needs_both_matches(played, monkeypatch):
    monkeypatch.setattr(promote, "read", lambda: {"waiting": [1], "held": ""})
    assert not promote.final_played() and github.release_pending(t(20))
    played["long.json"] = {"day": "2026-12-29-evening", "elo": 9, "margin": 5}  # of another version
    assert not promote.final_played() and github.release_pending(t(20))
    played["long.json"] = {"day": LATE, "elo": 9, "margin": 5}
    assert promote.final_played() and github.release_pending(t(20))
    played["long.json"]["elo"] = -1  # it does not go live, so new wins need not wait
    assert not github.release_pending(t(20))


@pytest.mark.parametrize(
    ("long", "text"),
    [({}, "not over in time"), ({"elo": 5.0}, "no clear win"), ({"complete": False}, "not over in time")],
)
def test_no_release_without_a_good_long_match(played, tmp_path, monkeypatch, long, text):
    state = {"waiting": [{"name": "S_x"}], "live_options": {}, "options": {}, "history": []}
    same = {"waiting": ["S_x"], "options": {"Threads": 1}, "elo": 30.0, "margin": 9.0, "games": 600}
    played["final.json"] |= same
    if long:
        played["long.json"] = {"day": LATE, **same, **long}
    monkeypatch.setattr(promote, "FILE", tmp_path / "proven.json")
    monkeypatch.setattr(promote, "read", lambda: state)
    monkeypatch.setattr(promote, "up_to_date", lambda s: s)
    monkeypatch.setattr(promote, "examine", lambda _: "")
    monkeypatch.setattr(promote, "same_version", lambda *_: True)
    monkeypatch.setattr(promote, "live_threads", lambda: 1)
    monkeypatch.setattr(promote, "old_engine_new_setting", lambda: None)
    assert text in promote.release(0, 1)


def test_the_result_is_told_once(played, tmp_path):
    s = Store(tmp_path / "s.db")
    row = {"elo": 12.0, "margin": 15.0, "games": 600, "wins": 9, "draws": 2, "losses": 1}
    played["long.json"] = {"day": "2026-12-29-evening", "complete": True, **row}
    for _ in range(2):
        github.tell_long_match(s)
    texts = [r["text"] for r in s.open_alerts() if r["key"].startswith("long:")]
    assert len(texts) == 1 and "+12.0 ± 15.0" in texts[0] and "No clear win" in texts[0]
    s.close()


def test_the_version_is_made_after_the_matches_also_in_the_evening(monkeypatch):
    values, over = {}, [False]
    w = worker.Worker.__new__(worker.Worker)
    w.store = type("S", (), {"get": lambda _, k, d=None: values.get(k, d)})()
    monkeypatch.setattr(worker, "datetime", type("C", (datetime,), {"now": classmethod(lambda c, z: t(20))}))
    monkeypatch.setattr(promote, "read", lambda: {"waiting": [{"name": "x"}], "held": ""})
    monkeypatch.setattr(promote, "final_played", lambda: over[0])
    assert w.release_due(False) is None
    over[0], values["released"] = True, "2026-12-29-evening"  # version 4 does not count
    assert w.release_due(False).name == "release_" + LATE
    values["released"] = LATE
    assert w.release_due(False) is None
