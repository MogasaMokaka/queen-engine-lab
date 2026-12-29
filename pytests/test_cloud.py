"""The queue on GitHub: the same rules, nothing lost, nothing played twice. Nothing is sent."""

import json
from datetime import datetime

import pytest

from bot import github
from bot.settings import TZ
from bot.store import Store
from lab import checkup, cloud, jobs, promote, sprt


def chunk(folder, number, results):
    """Ten games: five openings, both colours. results: points of side A."""
    text = ""
    for i, points in enumerate(results):
        white = i % 2 == 0
        result = {1: "1-0", 0: "0-1"}[points if white else 1 - points] if points != 0.5 else "1/2-1/2"
        names = ("A", "B") if white else ("B", "A")
        fen = f"4k3/8/8/8/8/8/4P3/4K3 w - - 0 {1 + number * 5 + i // 2}"
        text += (
            f'[White "{names[0]}"]\n[Black "{names[1]}"]\n[Result "{result}"]\n[SetUp "1"]\n[FEN "{fen}"]\n'
        )
        text += f"\n1. e3 Kd7 {result}\n\n"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"chunk_{number:04}.pgn").write_text(text)


@pytest.fixture
def there(tmp_path, monkeypatch):
    home = tmp_path / "cloud"
    home.mkdir()
    for name, file in (
        ("STATE", "state.json"),
        ("LAPTOP", "laptop.json"),
        ("FINAL", "final.json"),
        ("RATING", "rating.json"),
    ):
        monkeypatch.setattr(cloud, name, home / file)
    monkeypatch.setattr(cloud, "CLOUD", home)
    monkeypatch.setattr(cloud, "ROOT", tmp_path)
    monkeypatch.setattr(cloud, "saved", [], raising=False)
    monkeypatch.setattr(cloud, "save", lambda row: cloud.saved.append(row))
    monkeypatch.setattr(cloud, "frozen", lambda p: p)
    monkeypatch.setattr(promote, "FILE", home / "proven.json")
    monkeypatch.setattr(cloud, "minute_now", lambda: 0)
    (home / "laptop.json").write_text(
        json.dumps({"threads_2": {"verdict": "PASSED", "elo": 107.5, "margin": 39.3}, "threads": 3})
    )
    return tmp_path


READY = {"proved": {"games": 10}, "check": {"agrees": True}}


def plan_for(name):
    state = cloud.read(cloud.STATE)
    state |= READY
    state.setdefault("done", {}).update({j.name: {"time": 1} for j in cloud.queue() if j.name != name})
    cloud.write_text(cloud.STATE, json.dumps(state))
    plan = cloud.next_plan(state)
    assert plan["name"] == name
    return plan | cloud.parts_for(plan) | {"began": 0}


def test_order_and_no_laptop_work_on_github(there):
    names = [j.name for j in cloud.queue()]
    assert names[0] == cloud.CHECK and "S_buckets" in names
    assert not any(n.startswith(jobs.LAPTOP) for n in names)
    proof = cloud.next_plan({})
    assert proof["kind"] == "proof" and cloud.parts_for(proof)["machines"] == 1
    first = cloud.next_plan({"proved": {"games": 10}, "done": {cloud.CHECK: {}}})  # never skipped
    assert first["name"] == cloud.CHECK and "Threads=1" in first["b"] and "Threads=2" in first["a"]
    assert cloud.parts_for(first)["at_once"] == 1
    assert cloud.next_plan({"stopped": "x"}) is None


def test_a_test_goes_on_until_it_is_clear(there):
    plan = plan_for("S_singular")
    assert plan["machines"] == cloud.MACHINES and plan["at_once"] == 3
    for i in plan["chunks"][:4]:
        chunk(there / "one", i, [1, 0, 0.5, 0.5, 1, 0.5, 0.5, 0, 0.5, 0.5])
    cloud.combine_step(plan, there / "one")
    state = cloud.read(cloud.STATE)
    assert "S_singular" not in state["done"] and state["now"]["games"] == 40
    again = cloud.next_plan(state)
    again |= cloud.parts_for(again) | {"began": 0}
    assert not set(again["chunks"]) & set(plan["chunks"][:4])  # nothing twice
    for i in again["chunks"][:40]:
        chunk(there / "two", i, [1, 1, 1, 0.5, 1, 0.5, 0.5, 0.5, 1, 0])
    cloud.combine_step(again, there / "two")
    state = cloud.read(cloud.STATE)
    assert "S_singular" in state["done"] and cloud.saved[-1]["verdict"] == "PASSED"
    assert promote.read()["options"] == {"P SINGULAR": 1}
    assert state["passed"]["S_singular"]["new"] == ["P SINGULAR=1"]


def test_the_verdict_is_the_one_of_the_first_clear_moment(there):
    good, bad = [1, 1, 1, 0.5, 1, 0.5, 0.5, 0.5, 1, 1], [0] * 10
    for i in range(20):
        chunk(there / "x", i, good)
    for i in range(20, 60):
        chunk(there / "x", i, bad)
    files = sorted((there / "x").glob("*.pgn"))
    answer, counts, _ = cloud.ordered_verdict(files, [0, 12])
    assert answer == "PASSED" and sum(counts) < 100


def test_two_failures_stop_the_queue_and_nothing_is_skipped(there):
    plan = plan_for("S_singular")
    (there / "none").mkdir()
    cloud.combine_step(plan, there / "none")
    state = cloud.read(cloud.STATE)
    assert state["failures"] == 1 and cloud.next_plan(state)["name"] == "S_singular"
    cloud.combine_step(plan, there / "none")
    state = cloud.read(cloud.STATE)
    assert "S_singular" not in state["done"] and "no games" in state["stopped"]
    assert cloud.next_plan(state) is None


def test_the_laptop_goes_on_when_github_stops(there, monkeypatch):
    from lab import worker

    s = Store(there / "s.db")
    monkeypatch.setattr(worker, "Store", lambda: s)
    s.set("cloud_on", True)
    w = worker.Worker()
    assert all(jobs.on_laptop(j.name) for j in w.pending())
    for _ in range(2):
        github.laptop_goes_on(s, "2 runs in a row failed")
    assert any(j.name == "S_buckets" for j in w.pending()) and len(s.open_alerts()) == 1
    github.laptop_goes_on(s, None)
    assert all(jobs.on_laptop(j.name) for j in w.pending())
    s.close()


@pytest.mark.parametrize(("elo", "agrees"), [(130.0, True), (20.0, False)])
def test_github_must_agree_with_the_laptop(there, elo, agrees):
    state = {}
    cloud.compare(state, {"verdict": "PASSED", "elo": elo, "margin": 30.0})
    assert state["check"]["agrees"] == agrees and ("stopped" in state) != agrees


def test_final_match_uses_what_the_laptop_can_cool(there, monkeypatch):
    note = {"name": "T", "title": "t", "elo": 1, "margin": 1, "games": 2}
    state = {"options": {}, "live_options": {"Threads": 4, "Hash": 512}, "waiting": [note], "history": []}
    promote.FILE.write_text(json.dumps(state))
    monkeypatch.setattr(cloud, "minute_now", lambda: cloud.FINAL_FROM)
    plan = cloud.next_plan(dict(READY))
    assert plan["kind"] == "final" and "Threads=3" in plan["a"] and "Hash=64" in plan["a"]
    plan |= cloud.parts_for(plan) | {"began": 0}
    for i in range(60):
        chunk(there / "f", i, [1, 0, 1, 0.5, 1, 0.5, 0.5, 0.5, 1, 0])
    cloud.combine_step(plan, there / "f")
    final = cloud.read(cloud.FINAL)
    assert final["games"] == 600 and final["elo"] > 0 and final["options"]["Threads"] == 3
    all_done = READY | {"done": {j.name: {} for j in cloud.queue()}}
    plan = cloud.next_plan(all_done)  # then the rating, with the options of the final match
    assert plan["kind"] == "rating" and "Threads=3" in plan["a"]
    plan |= cloud.parts_for(plan) | {"began": 0}
    assert plan["machines"] == 18
    for i, level in enumerate(cloud.rating.LEVELS):
        chunk(there / "r", i, [1, 1, 1, 1, 0.5] if i < 3 else [0, 0.5, 0, 1, 0.5])
        file = next((there / "r").rglob(f"chunk_{i:04}.pgn"))
        file.rename(file.with_name(f"chunk_{level}_00.pgn"))
    cloud.combine_step(plan, there / "r")
    found = cloud.read(cloud.RATING)
    assert found["threads"] == 3 and len(found["levels"]) == 6 and 2800 < found["rating"] < 3190
    said = "\n".join(cloud.rating.lines(found))
    assert "Level 2400: 4.5 of 5 points" in said and f"about {found['rating']} ± " in said
    assert cloud.next_plan(all_done) is None  # both once a day

    monkeypatch.setattr(github, "CLOUD", cloud.CLOUD)
    s = Store(there / "s.db")
    s.set("cool_threads", 3)
    monkeypatch.setattr(promote, "Store", lambda: Store(there / "s.db"))
    assert promote.cloud_final(state) is None  # not known which source this laptop's program is from
    state |= {"program": "x.exe", "built": {"program": "x.exe", "source": checkup.source_id()}}
    assert promote.cloud_final(state)["games"] == 600
    other = {**state, "live_options": {**state["live_options"], "P SINGULAR": 1}}
    assert promote.cloud_final(other) is None  # played with other numbers
    other = {**state, "built": {"program": "x.exe", "source": "older"}}
    assert promote.cloud_final(other) is None
    s.set("cool_threads", 2)  # measured again since: that match does not count
    assert promote.cloud_final(state) is None
    s.close()


def test_results_come_to_the_laptop_once(there, monkeypatch):
    import csv

    from lab import match

    monkeypatch.setattr(github, "CLOUD", cloud.CLOUD)
    monkeypatch.setattr(match, "RESULTS", there)
    monkeypatch.setattr(match, "frozen", lambda p: p)
    results = cloud.CLOUD / "results"
    results.mkdir()
    row = {
        "match": "Y_tables",
        "title": "Tables",
        "elo": 20.5,
        "margin": 5.0,
        "games": 900,
        "verdict": "PASSED",
    }
    with (results / "matches.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[*row, "part", "time"])
        w.writeheader()
        w.writerow(row | {"part": "endgames only", "time": 5})
    state = {
        "done": {"Y_tables": {"time": 5}, "nn_data_1": {"time": 6}},
        "passed": {"Y_tables": {"new": ["Syzygy Path=/home/x/wdl;/home/x/dtz"], "live": None}},
        "problems": [{"time": 1, "title": "x"}],
    }
    cloud.STATE.write_text(json.dumps(state))
    s = Store(there / "s.db")
    for _ in range(2):
        github.take_over(s)
    assert set(s.get("jobs_done")) == {"Y_tables", "nn_data_1", "nn_teach_1"}
    assert promote.read()["options"] == {"Syzygy Path": jobs.TABLES} and len(promote.read()["waiting"]) == 1
    assert (there / "matches.csv").read_text().count("Y_tables") == 1
    assert [r["key"] for r in s.open_alerts()] == ["cloud-problem:1"]
    assert github.saved_games() == 900
    s.close()


def test_long_training_never_delays_the_final_match(there, monkeypatch):
    others = {j.name: {} for j in cloud.queue() if not j.name.startswith("nn_")}
    assert cloud.next_plan(READY | {"done": others})["kind"] == "data"
    monkeypatch.setattr(cloud, "minute_now", lambda: cloud.NO_LONG_JOBS + 5)
    assert cloud.next_plan(READY | {"done": others}) is None


def test_days_and_bound():
    assert cloud.today() == str(datetime.now(TZ).date()) and sprt.BOUND > 2.9


def test_each_network_test_waits_for_its_own_training():
    names = [j.name for j in cloud.queue()]
    assert cloud.training_for("S_razor") == ""
    for name in names:
        if name.startswith("N_"):
            assert names.index(cloud.training_for(name)) < names.index(name)
    assert cloud.training_for("N_wide_4") == "nn_train_wide_4"
