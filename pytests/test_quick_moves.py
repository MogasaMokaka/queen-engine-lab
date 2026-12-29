"""Finding quick bad moves in our own games, with a pretend log, Stockfish and engine."""

import json

import chess
import chess.engine

from lab import cloud, match, ponder_check, stamp
from lab import quick_moves as qm

LOG = """\
2026-12-29 13:31:48,711           INFO     Searching for wtime 82048 btime 82740 for game abc  engine_wrapper.py:728
2026-12-29 13:31:50,250 [12/29/26 13:31:50] INFO     Source: Engine  engine_wrapper.py:336
2026-12-29 13:31:50,253           INFO     Evaluation: -0.62  engine_wrapper.py:336
2026-12-29 13:31:50,256           INFO     Depth: 22  engine_wrapper.py:336
2026-12-29 13:31:50,277           INFO     Pv: 1. e4 e5 2. Nf3  engine_wrapper.py:336
2026-12-29 13:31:52,308           INFO     move: 39  lichess_bot.py:939
"""


def test_the_log_is_understood():
    found = qm.said(LOG.splitlines())
    x = found[("abc", 82048, 82740)]
    assert (x["spent"], x["evaluation"], x["depth"], x["pv"]) == (1.54, "-0.62", "22", "1. e4 e5 2. Nf3")


def test_was_the_reply_expected():
    game = {"moves": ["e2e4", "e7e5", "g1f3"], "searches": [{"ply": 0, "pv": "1. e4 e5 2. Nf3"}, {"ply": 2}]}
    assert qm.expected(game, 2) is True
    assert qm.expected(game | {"moves": ["e2e4", "c7c5", "g1f3"]}, 2) is False
    assert qm.expected(game | {"searches": [{"ply": 2}]}, 2) is None


class Stockfish:
    """Thinks that everything is equal until our knight has gone to the edge."""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def configure(self, _):
        pass

    def analyse(self, board, limit, game):
        cp = -300 if board.piece_at(chess.H3) else 0
        best = next(iter(board.legal_moves))
        return {"score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE), "pv": [best]}


def test_a_quick_bad_move_is_found_and_looked_at_again(tmp_path, monkeypatch, capsys):
    class Ours:
        def __init__(self, *_):
            pass

        def forget(self):
            pass

        def think(self, position, seconds, waiting):
            assert position.endswith("moves e2e4 e7e5")
            return {"move": "g1h3" if seconds < 2 else "g1f3", "score": 10}

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda *_: Stockfish())
    monkeypatch.setattr(qm, "tool", lambda _: "x")
    monkeypatch.setattr(match, "frozen", lambda p: p)
    monkeypatch.setattr(ponder_check, "Ours", Ours)
    monkeypatch.setattr(cloud, "live_engine", dict)
    monkeypatch.setattr(stamp, "live", lambda _: {})
    monkeypatch.setattr(stamp, "stockfish", lambda _: {"engine": "Stockfish 19"})
    searches = [
        {"ply": 0, "spent": 3.0, "pv": "1. e4 c5", "evaluation": "0.1", "depth": "20"},
        {"ply": 2, "spent": 1.0, "pv": "2. Nh3", "evaluation": "0.1", "depth": "20"},
    ]
    game = {"id": "g", "clock": "3+0", "us": "white", "moves": ["e2e4", "e7e5", "g1h3"], "searches": searches}
    source, out = tmp_path / "in.json", tmp_path / "out.jsonl"
    source.write_text(json.dumps([game]))
    qm.judge(source, 0, 1, out)
    rows = [json.loads(x) for x in out.read_text().splitlines()][1:]
    assert [r["ply"] for r in rows] == [0, 2] and "again" not in rows[0]
    again = {(s, m, true) for s, m, _, true in rows[1]["again"]}
    assert again == {(1, "g1h3", -300), (2, "g1f3", 0), (4, "g1f3", 0), (8, "g1f3", 0)}
    qm.report(source, [out])
    text = capsys.readouterr().out
    assert "reply NOT expected" in text and "1 bad" in text
