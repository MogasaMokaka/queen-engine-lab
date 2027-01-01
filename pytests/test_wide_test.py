import chess

from lab import book_test, cloud, jobs, wide_test
from lab.match import engine_args

ROW = {"wins": 9, "draws": 9, "losses": 9, "elo": 3.0, "margin": 9.0, "games": wide_test.GAMES}


def test_only_the_book_differs():
    plan = cloud.wide_setup()
    a, b = (engine_args(n, "x", plan[n]) for n in "ab")
    assert set(a) - set(b) == {"name=a", f"option.{wide_test.OPTION}"}
    assert "option.OwnBook=true" in a and "option.OwnBook=true" in b
    assert not {"option.OwnBook=false"} & {*a, *b}


def test_the_larger_book_plays_against_the_wider_one():
    plan = cloud.wide_setup(wide_test.BIG)
    a, b = (engine_args(n, "x", plan[n]) for n in "ab")
    assert set(a) - set(b) == {"name=a", f"option.{wide_test.BIG.option}"}
    assert set(b) - set(a) == {"name=b", f"option.{wide_test.WIDE.option}"}
    assert plan["openings"] == wide_test.BIG.starts and wide_test.BIG.result != wide_test.WIDE.result


def test_the_rule(monkeypatch):
    monkeypatch.setattr(book_test, "used", lambda g: (10.0, 14.0))
    games = [chess.pgn.Game({"White": "A", "Black": "B", "Result": "1-0"})]
    assert wide_test.judge(ROW, games)["saved_in_3_0"] == 12
    assert wide_test.judge(ROW, games)["keep"]  # equal, and saves time
    assert not wide_test.judge(ROW | {"elo": -0.1}, games)["keep"]
    assert not wide_test.judge(ROW | {"games": 1200}, games)["keep"]
    monkeypatch.setattr(book_test, "used", lambda g: (10.0, 10.1))
    assert not wide_test.judge(ROW, games)["keep"]  # equal, but no time saved
    assert wide_test.judge(ROW | {"games": 700}, games, "PASSED")["keep"]


def test_when_it_is_over():
    early = ROW | {"games": 600}
    assert not wide_test.over(early, "") and not wide_test.over(early, "FAILED")
    assert wide_test.over(early, "PASSED") and wide_test.over(early | {"elo": -20.0}, "FAILED")
    assert wide_test.over(ROW, "")


def test_beginnings_follow_the_book_and_the_bots():
    first, reply = chess.Board(), chess.Board()
    reply.push_uci("d2d4")
    bots = {first.epd(): {"d2d4": 5}, reply.epd(): {"g8f6": 3, "d7d5": 1}}
    book = {"white": {first.epd(): {"d2d4"}}, "black": {reply.epd(): {"g8f6"}}}
    found = wide_test.starts(bots, book, 40)
    assert len(found) == 40 and all(chess.Board(f).turn for f in found) and len(set(found)) == 2


def test_it_waits_for_the_book_and_the_engine():
    assert (wide_test.NAME in [j.name for j in jobs.JOBS]) == wide_test.ready()
