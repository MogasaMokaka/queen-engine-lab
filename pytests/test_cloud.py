"""The queue on GitHub: the same rules, nothing lost, nothing played twice. Nothing is sent."""

import json
import time
from datetime import datetime

import pytest

from bot import github
from bot.settings import TZ
from bot.store import Store
from lab import checkup, cloud, finals, jobs, promote, sprt


def at(minute):
    """Today, at this minute of the day."""
    return lambda: datetime.now(TZ).replace(hour=minute // 60, minute=minute % 60)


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
        ("LONG_FINAL", "long.json"),
    ):
        monkeypatch.setattr(cloud, name, home / file)
    monkeypatch.setattr(cloud, "CLOUD", home)
    monkeypatch.setattr(cloud.game_store, "HOME", home / "games")
    monkeypatch.setattr(cloud.game_store, "CACHE", home / "games-cache")
    monkeypatch.setattr(cloud, "ROOT", tmp_path)
    monkeypatch.setattr(cloud, "saved", [], raising=False)
    monkeypatch.setattr(cloud, "save", lambda row: cloud.saved.append(row))
    monkeypatch.setattr(cloud, "frozen", lambda p: p)
    monkeypatch.setattr(promote, "FILE", home / "proven.json")
    monkeypatch.setattr(cloud, "now", at(0))
    monkeypatch.setattr(finals, "SPECIAL", {})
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
    monkeypatch.setattr(cloud, "now", at(finals.FROM))
    plan = cloud.next_plan(dict(READY))
    assert plan["kind"] == "final" and "Threads=3" in plan["a"] and "Hash=512" in plan["a"]
    plan |= cloud.parts_for(plan) | {"began": 0}
    for i in range(60):
        chunk(there / "f", i, [1, 0, 1, 0.5, 1, 0.5, 0.5, 0.5, 1, 0])
    cloud.combine_step(plan, there / "f")
    final = cloud.read(cloud.FINAL)
    assert final["games"] == 600 and final["elo"] > 0 and final["options"]["Threads"] == 3
    assert cloud.read(cloud.STATE)["long_setup"]["a"] == plan["a"]  # it won: now the long match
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


def test_a_new_win_waits_until_the_version_of_the_final_match_is_live(there, monkeypatch):
    from lab import match

    monkeypatch.setattr(github, "CLOUD", cloud.CLOUD)
    monkeypatch.setattr(match, "RESULTS", there)
    monkeypatch.setattr(match, "frozen", lambda p: p)
    (cloud.CLOUD / "results").mkdir()
    lines = ["match,title,elo,margin,games,verdict"]
    lines += [f"{name},X,10,5,3000,PASSED" for name in ("S_first", "S_second")]
    (cloud.CLOUD / "results" / "matches.csv").write_text("\n".join(lines) + "\n")
    s, how = Store(there / "s.db"), {"new": ["P X=1"], "live": None}

    def arrive(*names: str) -> list[str]:
        state = {"done": {n: {"time": 5} for n in names}, "passed": {n: how for n in names}}
        cloud.STATE.write_text(json.dumps(state))
        github.take_over(s)
        return [w["name"] for w in promote.read()["waiting"]]

    assert arrive("S_first") == ["S_first"]
    today = datetime.now(TZ)
    cloud.FINAL.write_text(json.dumps({"day": str(today.date()), "elo": 50, "margin": 9}))
    assert github.release_pending(today.replace(hour=6)) and not github.release_pending(today.replace(hour=8))
    real = github.release_pending
    monkeypatch.setattr(github, "release_pending", lambda: real(today.replace(hour=6)))
    assert arrive("S_first", "S_second") == ["S_first"]
    state = promote.read() | {"waiting": []}  # the version is live
    promote.FILE.write_text(json.dumps(state))
    assert arrive("S_first", "S_second") == ["S_second"]
    s.close()


def test_long_training_never_delays_the_final_match(there, monkeypatch):
    others = {j.name: {} for j in cloud.queue() if not j.name.startswith("nn_")}
    assert cloud.next_plan(READY | {"done": others})["kind"] == "data"
    monkeypatch.setattr(cloud, "now", at(finals.FROM - 30))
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


def test_the_build_finds_the_newest_network_beside_other_files(tmp_path, monkeypatch):
    from lab import build

    monkeypatch.setattr(build, "ROOT", tmp_path / "queen-engine")
    folder = tmp_path / "queen-engine-lab" / "cloud" / "results" / "network"
    folder.mkdir(parents=True)
    for name in ("network-2.nn", "network-10.nn", "network-wide-4.nn", "worst-2.txt.gz"):
        (folder / name).touch()
    monkeypatch.setattr(promote, "read", lambda: {"options": {}})
    assert build.newest_network() == [str(folder / "network-10.nn")]
    best = folder / "leela-1-512-10.nn"
    monkeypatch.setattr(promote, "read", lambda: {"options": {"Network File": str(best)}})
    assert build.newest_network() == [str(folder / "network-10.nn")]  # it is not there
    best.write_text("")
    assert build.newest_network() == [str(best)]


def test_the_release_message_leaves_out_threads_that_do_not_go_live():
    row = {"part": "", "elo": 50, "margin": 9, "games": 100}
    waiting = [row | {"name": f"T_threads_{n}", "title": f"{n} threads"} for n in (2, 4, 6)]
    text = promote.message(waiting, None, 4)
    assert "4 threads" in text and "6 threads" not in text


def test_github_knows_what_is_live(there, monkeypatch):
    note = {"title": "x", "elo": 9, "margin": 3, "games": 900, "part": "", "time": 1}
    names = [note | {"name": n} for n in ("N_network_6", "S_new")]
    state = {"options": {}, "live_options": {"Threads": 4, "P NEW": 1}, "waiting": names, "history": names}
    promote.FILE.write_text(json.dumps(state))
    live = {"Threads": 4, "Network File": "C:/some/where/network-6.nn", "Syzygy Path": "C:/x/wdl;C:/x/dtz"}
    clean = github.without_folders(live)
    assert "C:" not in json.dumps(clean)
    laptop = {"threads": 4, "live_options": clean, "live_changes": ["N_network_6"]}
    cloud.LAPTOP.write_text(json.dumps(laptop))
    monkeypatch.setattr("lab.checkup.network_id", lambda _: "")
    setup = cloud.final_setup()
    assert setup["waiting"] == ["S_new"]
    there_net = (cloud.RESULTS / "network" / "network-6.nn").as_posix()
    assert f"Network File={there_net}" in setup["b"] and f"Syzygy Path={jobs.TABLES}" in setup["b"]
    monkeypatch.setattr(cloud, "now", at(finals.FROM))
    assert cloud.final_due({})
    cloud.LAPTOP.write_text(json.dumps(laptop | {"live_changes": ["N_network_6", "S_new"]}))
    assert not cloud.final_due({})  # everything proven is live already


def test_full_strength_is_fair(there):
    cloud.LAPTOP.write_text(json.dumps({"live_options": {"Threads": 4, "Syzygy Path": "tables", "P X": 1}}))
    plan = plan_for("F_stockfish_3")
    assert plan["machines"] == 18 and plan["tc"] == "60+0.6"
    for side in (plan["a"], plan["b"]):
        assert {"Threads=4", "Hash=128"} <= set(side) and any(x.startswith("Syzygy") for x in side)
    assert not any("Limit" in x or "Elo" in x for x in plan["b"])


def test_kept_games_are_never_trained_on(tmp_path, monkeypatch):
    import chess
    import chess.pgn

    from lab import hard

    games = []
    for first in list(chess.Board().legal_moves):
        g = chess.pgn.Game()
        g.add_variation(first)
        games.append(g)
    kept = [hard.aside(g) for g in games]
    assert 0 < sum(kept) < len(games) / 2 and kept == [hard.aside(g) for g in games]
    monkeypatch.setattr(hard, "HOME", tmp_path)
    (tmp_path / "seeds_00.txt").write_text("a\nb\n")
    (tmp_path / "aside_00.txt").write_text("c|10\n")
    (tmp_path / "x.bin").touch()
    assert hard.combine(7, sorted(tmp_path.iterdir())).startswith("2 badly judged")
    assert hard.seeds(7) == ["a", "b"] and hard.seeds(8) == []


def test_lost_lichess_games_carry_no_names(tmp_path, monkeypatch):
    s = Store(tmp_path / "s.db")
    s.set("version", {"name": "3"})
    monkeypatch.setattr(github, "GAMES", tmp_path)
    s.add_game("abc", "SomeBot", opponent_is_bot=1)
    s.update_game("abc", result="loss", ended_at=1798530000, colour="black", version="3")
    (tmp_path / "SomeBot vs me - abc.pgn").write_text(
        '[White "SomeBot"]\n[Black "me"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n'
    )
    text = github.lost_on_lichess(s)
    assert "SomeBot" not in text and '[Black "A"]' in text and "e4 e5" in text
    s.set("version", {"name": "4"})
    s.set("fresh_start", 1798599999)
    assert github.lost_on_lichess(s) == text  # a new version still learns from the old losses
    s.close()


def test_hash_sizes_are_tested_at_the_real_clock(there):
    from lab import hash_test

    cloud.LAPTOP.write_text(json.dumps({"live_options": {"Threads": 4, "P X": 1}}))
    plan = plan_for("H_hash_512_slow")
    assert plan["tc"] == "180+0" and plan["machines"] == 18 and len(plan["chunks"]) == 90
    assert set(plan["a"]) ^ set(plan["b"]) == {"Hash=512", "Hash=128"} and "Threads=4" in plan["a"]

    def best(small, big, margin=20):
        return hash_test.choose({512: {"elo": small, "margin": margin}, 1024: {"elo": big, "margin": margin}})

    assert best(10, 15) == 512 and best(0, -3) == 512  # about equal
    assert best(5, 60) == 1024 and best(-30, 0) == 128


def test_the_chosen_hash_goes_into_the_next_version_only(there, monkeypatch):
    rows = {n: {"elo": e, "margin": 15, "games": 540, "part": ""} for n, e in ((512, 12), (1024, 14))}
    monkeypatch.setattr(cloud.hash_test, "results", lambda: rows)
    plan, state = plan_for("H_hash_choice"), {}
    cloud.choose_hash(plan, state)
    proven = promote.read()
    assert proven["live_options"]["Hash"] == 512 and "Hash" not in proven["options"]
    assert state["passed"]["H_hash_choice"]["live"] == ["Hash=512"]
    monkeypatch.setattr("lab.checkup.network_id", lambda _: "")
    setup = cloud.final_setup()
    assert "Hash=512" in setup["a"] and "Hash=128" in setup["b"]
    assert promote.fits_in_memory({"Hash": 1024}, 8000)["Hash"] == 1024
    assert promote.fits_in_memory({"Hash": 1024}, 3600)["Hash"] == 512
    assert promote.fits_in_memory({"Threads": 4}, 3600) == {"Threads": 4}


def test_a_better_clock_plan_must_win_and_never_flag(there, monkeypatch):
    from lab import clock_test as c

    monkeypatch.setattr(c, "FILES", {b: there / f"clock-{b}.json" for b in c.BASES})
    monkeypatch.setattr(c, "ready", lambda: True)
    monkeypatch.setattr(c, "ALSO", 160)
    monkeypatch.setattr(jobs, "JOBS", [*jobs.JOBS, *jobs.clock_plans()])
    monkeypatch.setattr(c, "MOST", 160)
    monkeypatch.setattr(c, "NOW", ("1", "2"))
    cloud.LAPTOP.write_text(json.dumps({"live_options": {"Threads": 4, "P X": 1}}))
    plan = plan_for(f"{c.NAME}_180")
    assert plan["machines"] == 18 and len(plan["chunks"]) == 72 and "Threads=4" in plan["b"]

    def play(folder, wins, flag=""):
        folder.mkdir()
        for i in range(80):
            a, b = ("1-0", "0-1") if i < wins else ("1/2-1/2", "1/2-1/2")
            text, fen = "", f"4k3/8/8/8/8/8/4P3/4K3 w - - 0 {i + 1}"
            late = f'[LongFlag "{flag}"]\n' if i == 1 and flag else ""
            for white, black, result in (("A", "B", a), ("B", "A", b)):
                text += f'[White "{white}"]\n[Black "{black}"]\n[FEN "{fen}"]\n'
                text += f'[Result "{result}"]\n[Lasted "151"]\n[LeftA "20.0"]\n{late}\n{result}\n\n'
            (folder / f"chunk_{i:04}.pgn").write_text(text)
        return sorted(folder.iterdir())

    found = c.judge(play(there / "late", 60, "A"), ("1", "2"))
    assert found["2"]["flags"] == 2 and not c.good(found["2"]) and c.good(found["1"])
    assert found["1"]["long"] == 80 and c.best(found) == "1"
    c.FILES[180].write_text(json.dumps(found))
    assert {i % 2 for i in c.chunks(set(), 18)} == {0}  # the late plan gets no more games
    c.FILES[180].unlink()
    state = {}
    assert cloud.combine_clock(plan, play(there / "good", 60), state)
    assert not state.get("passed")  # 3+0 is not enough, it has to hold in 5+0 too
    monkeypatch.setattr(jobs, "JOBS", [*jobs.JOBS, *jobs.clock_plans()])
    five = plan_for(f"{c.NAME}_300")
    assert five["now"] == ["1"] and five["base"] == 300
    assert cloud.combine_clock(five, play(there / "five", 60), state)
    assert state["passed"][f"{c.NAME}_300"]["new"] == c.options("1")
    assert promote.read()["options"]["P CLOCK_SHARE"] == 20
    assert not c.good(found["1"] | {"elo": 10, "margin": 20}) and not c.good(found["1"] | {"long": 49})


def test_short_games_are_measured_and_never_go_live(there, monkeypatch):
    from lab import short_test as s

    monkeypatch.setattr(s, "ready", lambda: True)
    monkeypatch.setattr(s, "GAMES", 8)
    monkeypatch.setattr(jobs, "JOBS", jobs.short_games())
    live = {"Threads": 4, "OwnBook": "true", "Network File": "net/leela-3-1024-10.nn", "P X": 1}
    cloud.LAPTOP.write_text(json.dumps({"live_options": live}))
    plan = plan_for("D_network_1")
    assert plan["machines"] == 4 and plan["lost"] == [0.2, 0.2] and "OwnBook=false" in plan["a"]
    assert [x for x in plan["a"] if x not in plan["b"]] == [f"Network File={s.file('leela-1-512-10.nn')}"]
    half = s.setup(live, "D_lost_half")
    assert half["a"] == half["b"]
    assert half["clock"] == [180, 0]
    bullet = s.setup(live, "D_bullet_1_1")
    assert bullet["clock"] == [60, 1] and bullet["max"] == 120 and bullet["a"] == bullet["b"]
    # Twice as fast as the real clock: the allowance shrinks with it, the lost time stays its share.
    two = s.sides(half, "engine", 2.0)
    assert (two["A"]["options"]["Move Overhead"], two["B"]["options"]["Move Overhead"]) == (248, 110)
    import random

    dice = random.Random(1)
    costs = [s.cost(0.45)(dice) for _ in range(5000)]
    assert abs(sum(costs) / len(costs) - 0.45) < 0.02 and s.cost(0.0)(dice) == 0

    folder = there / "short"
    folder.mkdir()
    for i in range(4):
        one = f'[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 {i + 1}"]\n[Result "1-0"]\n\n1-0\n\n'
        pair = f'[White "A"]\n[Black "B"]\n{one}[White "B"]\n[Black "A"]\n{one}'
        (folder / f"chunk_{i:04}.pgn").write_text(pair)
    state = {}
    assert cloud.combine_short(plan, sorted(folder.iterdir()), state)
    assert not state.get("passed")


def test_after_two_failures_the_queue_tries_again_half_a_day_later(there):
    state = {**READY, "failures": 2, "stopped": "2 runs in a row failed", "updated": time.time() - 3600}
    assert cloud.next_plan(state) is None
    state["updated"] -= cloud.TRY_AGAIN
    assert cloud.next_plan(state)
    assert cloud.next_plan(state | {"failures": 0}) is None  # stopped for another reason: somebody must look
