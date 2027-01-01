"""The laboratory's rules: what comes next, when an idea is closed, and when a match is over."""

import json
import random
from datetime import UTC, datetime

import pytest

from laboratory import ideas, matches

NETS = {
    str(n): [
        {"file": f"endgame-{n}-e17.nn", "title": "x", "borders": [17, 9]},
        {"file": f"endgame-{n}-e13.nn", "title": "y", "borders": [13]},
    ]
    for n in (1, 2, 3)
}
DAY, NIGHT = (datetime(2027, 1, 5, h, tzinfo=UTC) for h in (12, 23))
LIVE = {"version": "7", "options": ["P SINGULAR=1", "Network File=leela-21-1024-25.nn"]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name, file in (("STATE", "state"), ("REPORT", "report"), ("KAGGLE", "kaggle")):
        monkeypatch.setattr(matches, name, tmp_path / f"{file}.json")
    monkeypatch.setattr(matches, "HOME", tmp_path)
    monkeypatch.setattr(matches, "NETWORKS", tmp_path / "networks" / "endgame.json")
    return tmp_path


def run(idea: str, answer, nets=None) -> tuple[list[str], dict]:
    """Plays an idea to its end. `answer` says for each match (won, elo)."""
    state, results, order = {}, {}, []
    while m := ideas.next_match(idea, state, results, nets if nets is not None else NETS):
        won, elo = answer(m)
        order.append(m["name"])
        results[m["name"]] = {"won": won, "elo": elo}
        assert len(order) < 50, "endless"
    return order, state[idea]


def test_an_idea_is_closed_after_three_failures_and_never_comes_back():
    order, end = run("A", lambda m: (False, -3.0))
    assert order == ["L_A1_fast4", "L_A2_fast4", "L_A3_fast4"]
    assert end["state"] == "closed" and end["failed"] == order


def test_all_four_matches_must_be_won():
    order, end = run("A", lambda m: (True, 6.0))
    assert order == ["L_A1_fast4", "L_A1_fast8", "L_A1_long", "L_A1_phone"]
    assert end["state"] == "won" and end["new"] == ["Second Network File=leela-20-1024-25.nn"]
    order, end = run("A", lambda m: ("phone" not in m["name"], 6.0))
    assert len(order) == 12 and end["state"] == "closed"


def test_the_best_border_is_proven_with_other_matches():
    elo = {"e17_17": -4.0, "e17_9": 5.0, "e13_13": 2.0}
    order, end = run("B", lambda m: (True, next((v for k, v in elo.items() if k in m["name"]), 4.0)))
    assert order[:3] == ["L_B1_choice_e17_17", "L_B1_choice_e17_9", "L_B1_choice_e13_13"]
    assert order[3:] == ["L_B1_fast", "L_B1_long", "L_B1_phone"]
    assert end["new"] == ["Endgame Network File=endgame-1-e17.nn", "Endgame Pieces=9"]


def test_no_border_with_a_gain_ends_the_attempt_and_missing_networks_are_waited_for():
    order, end = run("B", lambda m: (True, -1.0))
    assert end["state"] == "closed" and len(order) == 9 and not any("fast" in x for x in order)
    order, end = run("B", lambda m: (True, -1.0), {"1": NETS["1"]})
    assert end == {"state": "open", "attempt": 2, "failed": ["L_B1_choice_e13_13"]} or end["attempt"] == 2


def test_same_settings_on_both_sides_and_phone_speed(home):
    for m in (*ideas.threads_matches(1), *ideas.endgame_matches(1, ["Endgame Pieces=9"])):
        plan = matches.make_plan("A", {"match": m, "live": LIVE, "chunks": {}})
        assert plan["a"] == [*plan["b"], *m["new"]]
        assert ("a_nodes" in m) == (m["tc"] == "inf") == m["name"].endswith("phone")
        assert plan["machines"] == 1 and plan["at_once"] * m["threads"] <= 8
        assert len(json.dumps(plan)) < 20_000


def test_no_matches_during_the_nightly_learning(home):
    state = {"ideas": {}, "played": {}}
    assert matches.next_plan(state, LIVE, DAY) and matches.next_plan(state, LIVE, NIGHT) is None


def chunk(dice: random.Random, gain: float) -> dict:
    """Ten games: mostly draws; `gain` is how much more often we win."""
    pairs = [0] * 5
    for _ in range(5):
        pairs[2 + (dice.random() < 0.2 + gain) - (dice.random() < 0.2)] += 1
    return {"pairs": pairs, "wdl": [pairs[3], 10 - pairs[1] - pairs[3], pairs[1]], "broken": [0, 0]}


@pytest.mark.parametrize("gain,won", [(0.1, True), (-0.1, False)])
def test_a_clear_match_ends_early(gain, won):
    dice, rule, chunks = random.Random(3), ideas.STAGES["B"][0][2], {}
    while not (end := matches.verdict(rule, chunks) if chunks else None):
        chunks[str(len(chunks))] = chunk(dice, gain)
    assert end["won"] is won and len(chunks) < 900
    assert end["verdict"] == ("PASSED" if won else "FAILED")


def test_a_fixed_match_plays_to_its_end_and_phone_speed_may_be_equal():
    dice = random.Random(5)
    chunks = {str(i): chunk(dice, 0.0) for i in range(200)}
    phone, long = ideas.STAGES["B"][2][2], ideas.STAGES["B"][1][2]
    assert matches.verdict(long, chunks) is None
    assert matches.verdict(phone, chunks)["won"]
    assert not matches.verdict(long | {"max": 2000}, chunks)["won"]


def test_an_engine_that_breaks_down_has_lost():
    bad = {str(i): chunk(random.Random(i), 0.3) | {"broken": [1, 0]} for i in range(30)}
    assert matches.verdict(ideas.STAGES["B"][0][2], bad)["verdict"] == "BROKEN"


def test_three_short_lines_at_every_moment(home):
    state = {"ideas": {}, "played": {}}
    for ideas_state in (
        {},
        {"A": {"state": "won"}, "B": {"state": "closed", "attempt": 3, "failed": [1, 2, 3]}},
    ):
        state["ideas"] = ideas_state
        matches.report(state)
        lines = matches.read(matches.REPORT)["lines"]
        assert len(lines) == 3 and all(len(x) < 120 and "\n" not in x for x in lines)
    assert "WON" in lines[0] and "closed after 3" in lines[1]


def test_ideas_take_turns_and_a_match_keeps_its_opponent(home):
    matches.save(matches.NETWORKS, NETS)
    state = {"ideas": {}, "played": {"A": 5.0}}
    plan = matches.next_plan(state, LIVE, DAY)
    assert plan["idea"] == "B"
    state["played"]["B"] = 9.0
    name = "L_A1_fast4"
    old = {
        "match": ideas.threads_matches(1)[0],
        "live": {"version": "6", "options": ["P X=1"]},
        "chunks": {"0": {}},
    }
    matches.save(matches.record(name), old)
    plan = matches.next_plan(state, LIVE, DAY)
    assert plan["notes"]["match"]["name"] == name and "P X=1" in plan["b"] and plan["chunks"][0] == 1
