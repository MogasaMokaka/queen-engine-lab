from lab import ponder_check as c


def row(live, fresh, source="test"):
    def arm(true, finished="e2e4"):
        moves = {"move": "e2e4", "finished": finished, "true": true, "finished_true": 0}
        return moves | {"score": 0, "depth": 20, "late": 5}

    arms = {a: arm(fresh) for a in c.ARMS} | {"live": arm(live, "d2d4")}
    return {"from": source, "top": max(live, fresh), "arms": arms}


def test_an_unfinished_depth_is_told_apart():
    lines = [
        "info depth 8 score cp 10 nodes 100 nps 1 hashfull 1 time 1 pv e2e4 e7e5",
        "info depth 9 score cp 20 nodes 200 nps 1 hashfull 1 time 1 pv d2d4 d7d5",
        "info depth 9 score cp 20 nodes 250 nps 1 hashfull 1 time 1 pv g1f3",
        "bestmove g1f3 ponder d7d5",
    ]
    r = c.read_answer(lines)
    assert (r["move"], r["finished"], r["depth"], r["score"]) == ("g1f3", "d2d4", 9, 20)


def test_worse_play_while_waiting_is_seen():
    found = c.judge([row(-150, 0), row(-100, 0), row(-120, 0), row(-130, 0)])
    gain = found["compare"]["live - fresh"]
    assert gain["gain"] + gain["margin"] < 0 and gain["worse"] == 4
    assert found["arms"]["live"]["unfinished"] == 4 and found["arms"]["live"]["unfinished_gain"][0] < -10
    assert found["compare"]["again - fresh"]["gain"] == 0


def test_a_replay_shows_the_clocks_of_the_game():
    from lab import replay

    game = {"clocks": [18000, 18000, 17700, 17900, 17000, 17800], "increment": 200, "us": "white"}
    assert replay.used(game) == [0, 0, 5.0, 3.0, 9.0, 3.0]
    assert replay.clock_text(game, 4) == "wtime 177000 btime 179000 winc 2000 binc 2000"
    assert replay.clock_text(game, 5) == "wtime 170000 btime 179000 winc 2000 binc 2000"
    assert replay.clock_text(game, 0).startswith("wtime 180000 btime 180000")


def test_a_check_without_the_live_network_stops(tmp_path, monkeypatch):
    import pytest

    from lab import cloud

    monkeypatch.setattr(cloud, "RESULTS", tmp_path)
    monkeypatch.setattr(cloud, "read", lambda *_: {"live_options": {"Network File": "network-6.nn"}})
    with pytest.raises(SystemExit):
        cloud.live_engine()
    (tmp_path / "network").mkdir()
    (tmp_path / "network" / "network-6.nn").write_bytes(b"x")
    assert cloud.live_engine()["Network File"].endswith("network/network-6.nn")
    monkeypatch.setattr(cloud, "read", lambda *_: {})
    with pytest.raises(SystemExit):
        cloud.live_engine()


def test_every_check_with_our_engine_knows_where_the_networks_are():
    from lab.match import ROOT

    for f in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = f.read_text(encoding="utf-8")
        if any(x in text for x in ("lab.ponder_check", "lab.replay", "lab.look", "lab.cloud play")):
            assert "QUEEN_RESULTS:" in text, f.name
