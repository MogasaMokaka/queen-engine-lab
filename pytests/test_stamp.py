import json

import pytest

from lab import cloud, match, stamp

GOOD = {"engine": "Queen Engine", "source": "s", "bench": stamp.BENCH}


@pytest.fixture
def world(tmp_path, monkeypatch):
    (tmp_path / "network").mkdir()
    for n in (6, 7):
        (tmp_path / "network" / f"network-{n}.nn").write_bytes(b"net%d" % n)
    monkeypatch.setattr(stamp, "RESULTS", tmp_path)
    monkeypatch.setattr(stamp, "FILE", tmp_path / "stamps.json")
    monkeypatch.setattr(match, "RESULTS", tmp_path)
    return tmp_path


def net(world, n):
    return f"Network File={(world / 'network' / f'network-{n}.nn').as_posix()}"


def said(score, *more):
    return ["id name Queen Engine", *more, f"info depth 8 score cp {score} nodes 5 pv e2e4", "bestmove e2e4"]


class Bench:
    stdout = f"{stamp.BENCH} nodes 1 nps\n"


def test_the_engine_itself_must_use_the_network(world, monkeypatch):
    monkeypatch.setattr(stamp.subprocess, "run", lambda *a, **k: Bench)
    monkeypatch.setattr(stamp, "ask", lambda p, o: said(30 if "Network File" in o else 10))
    found = stamp.engine([net(world, 6), "Threads=4"], world)
    assert found["network"] == "network-6.nn" and found["bench"] == stamp.BENCH
    with pytest.raises(SystemExit, match="no network"):
        stamp.engine(["Threads=4"], world)
    with pytest.raises(SystemExit, match="not there"):
        stamp.engine([net(world, 9)], world)
    monkeypatch.setattr(stamp, "ask", lambda p, o: said(30, "info string network not loaded: x"))
    with pytest.raises(SystemExit, match="not loaded"):
        stamp.engine([net(world, 6)], world)
    monkeypatch.setattr(stamp, "ask", lambda p, o: said(10))  # what happened on 29 December
    with pytest.raises(SystemExit, match="not used"):
        stamp.engine([net(world, 6)], world)
    monkeypatch.setattr(stamp, "ask", lambda p, o: said(30 if "Network File" in o else 10))
    monkeypatch.setattr(stamp, "BENCH", 1)
    with pytest.raises(SystemExit, match="another engine"):
        stamp.engine([net(world, 6)], world)


def test_the_result_is_not_kept_when_a_machine_used_something_else(world):
    plan = {
        "kind": "clock",
        "name": "K",
        "args": [],
        "stamped": True,
        "a": [net(world, 6)],
        "b": [net(world, 6)],
    }
    side = GOOD | {"network": "network-6.nn", "network_id": stamp.digest(world / "network" / "network-6.nn")}
    files = [world / f"stamp_{i}.json" for i in range(2)]
    for f in files:
        f.write_text(json.dumps({"a": side, "b": side}))
    used = stamp.together(plan, files)
    result = world / "clock.json"
    result.write_text('{"x": 1}')
    stamp.write("K", used, [result])
    assert json.loads(result.read_text())["played_by"]["a"]["network"] == "network-6.nn"
    assert json.loads(stamp.FILE.read_text())["K"]["b"]["bench"] == stamp.BENCH
    with pytest.raises(SystemExit, match="no machine"):
        stamp.together(plan, [])
    with pytest.raises(SystemExit, match="not network-7"):
        stamp.together(plan | {"a": [net(world, 7)]}, files)
    files[1].write_text(json.dumps({"a": side, "b": side | {"network": "network-7.nn"}}))
    with pytest.raises(SystemExit, match="different"):
        stamp.together(plan, files)
    assert stamp.together(plan | {"stamped": False}, []) == {}


def test_every_kind_of_job_names_its_engines(world):
    a, b = [net(world, 7)], [net(world, 6)]
    for kind in ("sprt", "final", "hash", "clock", "book"):
        assert set(stamp.sides({"kind": kind, "name": "x", "args": ["1"], "a": a, "b": b})) == {"a", "b"}
    for kind in ("full", "rating"):  # the other side is Stockfish
        assert set(stamp.sides({"kind": kind, "name": "x", "args": ["3"], "a": a, "b": b})) == {"a"}
    learned = stamp.sides({"kind": "learned", "name": "x", "args": ["learned", "--round", "7"]})
    assert "network-7" in learned["a"][0] and "network-6" in learned["b"][0]
    hard = stamp.sides({"kind": "hard", "name": "x", "args": ["hard", "--round", "7"]})
    assert "network-6" in hard["a"][0]


def test_a_check_of_the_live_version_needs_the_live_network(world, monkeypatch):
    monkeypatch.setattr(stamp, "engine", lambda o: GOOD | {"network": "network-6.nn", "network_id": "aa"})
    note = {"live_options": {"Network File": "network-6.nn"}, "live_network_id": "aa", "live_version": "3"}
    monkeypatch.setattr(cloud, "read", lambda *_: note)
    assert stamp.live({})["live_version"] == "3"
    note["live_network_id"] = "bb"
    with pytest.raises(SystemExit, match="not the live network"):
        stamp.live({})


def test_the_bench_number_is_the_one_the_build_checks():
    assert f'"{stamp.BENCH}"' in (match.ROOT / "scripts" / "cloud-tools.sh").read_text(encoding="utf-8")
