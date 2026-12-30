import io

import chess
import chess.pgn

from lab import cloud, sprt, weaker


def test_only_the_new_side_has_the_switch_and_the_opponent_has_less_time():
    plan = weaker.setup("D_weaker_keep")
    assert plan["a"] == [*plan["b"], "P DRAW_KEEP=20"]
    assert weaker.setup("D_weaker_plain")["a"] == plan["b"]
    sides = sprt.uneven(["-engine", "name=A", "-engine", "name=B"], plan["tc"], plan["b_time"])
    assert sides == ["-engine", "name=A", "tc=2+0.02", "-engine", "name=B", "tc=0.40+0.004"]


def test_a_good_result_against_a_weak_opponent_is_never_a_pass(monkeypatch):
    saved, plan = [], weaker.setup("D_weaker_keep")
    monkeypatch.setattr(cloud, "save", saved.append)
    row = {"games": plan["max"] - 10, "elo": 200.0}
    monkeypatch.setattr(cloud, "show_games", lambda *_: ([], row))
    assert not cloud.combine_weaker(plan, [], {}) and not saved
    row["games"] = plan["max"]
    assert cloud.combine_weaker(plan, [], {})
    assert saved[0]["verdict"] == "MEASURED"


def test_starts_are_level_endgames_that_went_on():
    note, moves = "{ 0.00/20 0.1s }", ""
    for n in range(1, 20):
        white, black = ("Kd2", "Kd7") if n % 2 else ("Ke2", "Ke7")
        moves += f"{n}. {white} {note} {n}... {black} {note} "
    head = '[SetUp "1"]\n[FEN "4k3/2p2ppp/8/8/8/8/2P2PPP/4K3 w - - 0 1"]\n[Result "1/2-1/2"]\n\n'
    game = chess.pgn.read_game(io.StringIO(head + moves + "1/2-1/2"))
    found = weaker.drawn(game)
    assert found and all(chess.Board(x).is_valid() for x in found)
    game.headers["Result"] = "1-0"
    assert not weaker.drawn(game)


def test_the_file_is_ready():
    lines = (weaker.ROOT / "lab" / weaker.STARTS).read_text(encoding="utf-8").splitlines()
    assert len(set(lines)) >= weaker.GAMES // 2
    assert all(chess.Board(x).is_valid() for x in lines[:200])
