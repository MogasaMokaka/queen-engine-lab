"""What the night worker decides by itself. No job is started."""

from datetime import datetime

import pytest

from bot.settings import TZ
from bot.store import Store
from lab import finals, jobs, promote, sprt, worker


@pytest.fixture
def night(tmp_path, monkeypatch):
    clock = [datetime(2026, 12, 29, 7, 6, tzinfo=TZ)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    state = {"waiting": [{"name": "x"}], "held": ""}
    monkeypatch.setattr(worker, "Store", lambda: Store(tmp_path / "s.db"))
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(finals, "EVENINGS", {})
    monkeypatch.setattr(promote, "read", lambda: state)
    return worker.Worker(), clock, state


def test_proven_changes_go_live_before_eight(night):
    w, clock, state = night
    job = w.release_due(True)
    assert job.module == "lab.promote" and job.args == ["--minutes", "40"]
    clock[0] = datetime(2026, 12, 29, 7, 45, tzinfo=TZ)
    assert w.release_due(True).args == ["--minutes", "5"]
    clock[0] = datetime(2026, 12, 29, 3, 0, tzinfo=TZ)
    assert w.release_due(True) is None
    # Never by day, and never at night while games are played because of /resume.
    for hour in (9, 14, 22):
        clock[0] = datetime(2026, 12, 29, hour, 0, tzinfo=TZ)
        assert w.release_due(False) is None
    clock[0] = datetime(2026, 12, 29, 7, 30, tzinfo=TZ)
    assert w.release_due(False) is None and w.release_due(True)
    w.store.set("released", "2026-12-29")  # only one new version a night
    assert w.release_due(True) is None
    w.store.set("released", "2026-12-28")
    assert w.release_due(True)
    state["held"] = "Not live"
    assert w.release_due(True) is None
    state.update(held="", waiting=[])
    assert w.release_due(True) is None


def test_a_job_that_says_nothing_is_noticed(night, tmp_path, monkeypatch):
    w, *_ = night
    now = [1000.0]
    monkeypatch.setattr(worker.time, "monotonic", lambda: now[0])
    w.output = tmp_path / "job.log"
    w.output.write_text("a")
    assert not w.stalled()
    now[0] += worker.STALL + 1
    assert w.stalled()
    w.output.write_text("ab")
    assert not w.stalled()


def test_threads_share_the_cores(tmp_path, monkeypatch):
    monkeypatch.setattr(sprt, "SPEED", tmp_path / "speed")
    assert sprt.at_once(10, 1) == 10
    (tmp_path / "speed").write_text("14")
    assert [sprt.at_once(10, t) for t in (1, 2, 4, 6)] == [14, 4, 2, 1]
    order = [j.name for j in jobs.JOBS]
    wanted = ["T_threads_2", "KD_study", "K_king_tuned", "nn_data_1", "S_singular", "S_king_pawns", "weekly_"]
    places = [next(i for i, n in enumerate(order) if n.startswith(w)) for w in wanted]
    assert places == sorted(places)


def test_the_laptop_waits_for_the_final_match_on_github(night, monkeypatch):
    w, clock, _ = night
    w.store.set("cloud_on", True)
    monkeypatch.setattr(promote, "final_played", lambda: False)
    assert w.release_due(True) is None
    clock[0] = datetime(2026, 12, 29, 7, 21, tzinfo=TZ)
    assert w.release_due(True).args == ["--minutes", "29"]  # it did not come: play it here
    clock[0] = datetime(2026, 12, 29, 7, 6, tzinfo=TZ)
    monkeypatch.setattr(promote, "final_played", lambda: True)
    assert w.release_due(True)
    assert all(jobs.on_laptop(j.name) for j in w.pending())


def test_it_starts_again_for_new_code_but_never_during_a_job(night):
    w, *_ = night
    assert not w.renew()
    w.store.set("restart_lab", True)
    w.process = object()
    assert not w.renew()
    w.process = None
    assert w.renew() and not w.store.get("restart_lab") and w.store.get("planned_restarts")
    assert not w.renew()
    w.wants_renewal = True
    assert w.renew()
