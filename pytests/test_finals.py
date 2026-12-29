"""The second final match, on evenings the owner asked for one. Nothing is sent or started."""

from datetime import datetime

import pytest

from bot import github
from bot.settings import TZ
from lab import finals, promote, worker

DAY = "2026-12-29"


def t(hour, minute=0, day=29):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


@pytest.fixture(autouse=True)
def evening(monkeypatch):
    monkeypatch.setattr(finals, "EVENINGS", {DAY: (19 * 60 + 45, 23 * 60 + 30)})


def test_it_starts_when_book_and_hash_are_over_or_at_the_latest_time():
    left = ["H_hash_1024_slow", "S_triple"]
    assert not finals.due(left, t(18)) and finals.due(left, t(19, 45))
    assert finals.due(["S_triple"], t(18)) and not finals.due(["S_triple"], t(15))
    assert not finals.due([], t(23, 31)) and finals.over(t(23, 31)) and not finals.over(t(22))


def test_the_morning_stays_as_it_was():
    for day in (29, 30):
        assert finals.name(t(6, 30, day)) == f"2026-12-{day}"
        assert finals.due(["B_own_book"], t(6, 15, day)) and not finals.due([], t(7, 40, day))
        assert finals.near(t(4, 0, day)) and not finals.near(t(3, 59, day))
    assert finals.name(t(20)) == DAY + "-evening" and finals.name(t(20, day=30)) == "2026-12-30"
    assert not finals.due([], t(20, day=30))
    assert finals.near(t(19)) and not finals.near(t(18)) and not finals.near(t(19, day=30))


def test_the_version_is_made_only_after_the_match_on_github(tmp_path, monkeypatch):
    values, played = {"cloud_on": True}, [False]
    w = worker.Worker.__new__(worker.Worker)
    w.store = type("S", (), {"get": lambda _, k, d=None: values.get(k, d)})()
    now = [t(20)]
    monkeypatch.setattr(worker, "datetime", type("C", (datetime,), {"now": classmethod(lambda c, z: now[0])}))
    monkeypatch.setattr(promote, "read", lambda: {"waiting": [{"name": "x"}], "held": ""})
    monkeypatch.setattr(promote, "final_played", lambda: played[0])
    assert w.release_due(False) is None
    played[0], values["released"] = True, DAY  # this morning's version does not count
    assert w.release_due(False).module == "lab.promote"
    values["released"] = DAY + "-evening"
    assert w.release_due(False) is None
    now[0] = t(7, 10, 30)  # and the next morning may have one again
    assert w.release_due(True).name == "release_2026-12-30"


def test_wins_wait_while_the_evening_version_is_made(monkeypatch):
    monkeypatch.setattr(promote, "read", lambda: {"waiting": [1]})
    monkeypatch.setattr(github, "read", lambda _: {"day": DAY + "-evening"})
    assert github.release_pending(t(20)) and not github.release_pending(t(0, 5, 30))
    monkeypatch.setattr(github, "read", lambda _: {"day": DAY})
    assert not github.release_pending(t(17))
