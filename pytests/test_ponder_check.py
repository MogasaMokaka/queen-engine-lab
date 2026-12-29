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
