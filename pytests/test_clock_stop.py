import json

import pytest

from lab import clock_test as c
from lab import cloud, jobs, stamp

GOOD = {"flags": 0, "errors": 0, "evidence": 3.0, "elo": 20.0, "margin": 9.0, "games": 700}


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "FILES", {b: tmp_path / f"{b}.json" for b in c.BASES})
    return c.FILES


def test_a_plan_that_is_clearly_no_better_gets_no_more_games(files):
    assert c.chunks(set(), 18)
    row = {"flags": 0, "evidence": -1.0}
    files[180].write_text(json.dumps({"4": row, "5": row, "played_by": {"a": {}}}))
    assert len(c.chunks(set(), 18)) == 72
    files[180].write_text(json.dumps({"4": row | {"evidence": -4.97}, "5": row}))
    assert {c.plan_of(i) for i in c.chunks(set(), 18)} == {"5"}
    files[180].write_text(json.dumps({"4": row | {"flags": 1}, "5": row | {"evidence": -3.0}}))
    assert c.chunks(set(), 18) == []


def test_five_minutes_only_for_what_is_proven_in_three(files):
    assert c.plans(300) == () and c.chunks(set(), 18, 300) == []
    files[180].write_text(json.dumps({"4": GOOD | {"evidence": 1.0}, "5": GOOD}))
    assert c.plans(300) == ("5",) and len(c.chunks(set(), 18, 300)) == 36
    files[180].write_text(json.dumps({"4": GOOD | {"flags": 1}, "5": GOOD | {"flags": 1}}))
    assert c.plans(300) == ()


def test_the_rule_for_five_minutes():
    row = GOOD | {"games": c.ALSO, "elo": 1.0, "evidence": 0.2}
    assert c.also(row)
    for bad in ({"elo": -1.0}, {"flags": 1}, {"games": 200}, {"errors": 1}):
        assert not c.also(row | bad)


def test_both_sides_use_the_same_network_and_only_the_clock_differs(files):
    plan = c.setup(cloud.live_options() | {"Network File": "x/leela-1-512-10.nn"})
    assert plan["a"] == plan["b"] and "Network File=x/leela-1-512-10.nn" in plan["a"]
    assert c.options("5") == [f"P CLOCK_{x}" for x in ("BY_PIECES=1", "SHARE=16", "EARLY=30", "BY_WORK=1")]
    assert "clock" not in stamp.LIVE and set(stamp.sides(plan | {"kind": "clock", "args": []})) == {"a", "b"}


def test_the_test_waits_for_the_engine_that_knows_the_clock():
    names = [j.name for j in jobs.JOBS]
    assert ("K_clock_smart_180" in names) == c.ready()
