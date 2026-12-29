import time

import chess
import chess.pgn

from bot import draws
from bot.store import Store

SHUFFLE = "g1f3 g8f6 b1c3 b8c6 f3g1 c6b8 g1f3 b8c6 f3g1 c6b8 g1f3 b8c6"


def moves(text):
    return [chess.Move.from_uci(m) for m in text.split()]


def test_who_goes_back_first():
    found = draws.turns(moves(SHUFFLE), True)
    assert found["begins"] == 4 and not found["checks"]
    # White's knight returns first, so with White we began it and with Black we did not.
    assert draws.turns(moves(SHUFFLE), True)["ours"] != draws.turns(moves(SHUFFLE), False)["ours"]
    assert draws.turns(moves("e2e4 e7e5"), True) is None
    assert all(i % 2 == 0 for i in found["at"]) and found["at"]


def test_kinds():
    we, they = {"ours": True}, {"ours": False}
    assert draws.kind(we, [{"best": 0, "other": -400}]) == "saved"
    assert draws.kind(they, [{"best": 0, "other": -400}]) == "equal"  # they saved themselves
    assert draws.kind(they, [{"best": -300, "other": None}]) == "saved"
    assert draws.kind(we, [{"best": 10, "other": 5}, {"best": 250, "other": 250}]) == "threw"
    assert draws.kind(we, [{"best": 40, "other": 35}]) == "equal"


def test_the_evening_report_counts_them(tmp_path, monkeypatch):
    monkeypatch.setattr(draws, "GAMES", tmp_path)
    monkeypatch.setattr(draws, "LOGS", tmp_path)
    store, now = Store(tmp_path / "s.db"), time.time()
    log = "INFO +++ https://lichess.org/abcd1234/white\n"
    board = chess.Board()
    for i, m in enumerate(moves(SHUFFLE)):
        if i % 2 == 0:
            log += f"INFO     move: {i // 2 + 1}\nINFO  Source: Engine\n"
            log += "" if i == 8 else "INFO   Evaluation: 0.4\n"
        board.push(m)
    (tmp_path / "chess-output.log").write_text(log + "INFO --- https://lichess.org/abcd1234 Game over\n")
    (tmp_path / "us vs x - abcd1234.pgn").write_text(str(chess.pgn.Game.from_board(board)))
    fields = {"colour": "white", "result": "draw", "ending": "Draw by repetition", "opponent_is_bot": 1}
    store.add_game("abcd1234", "x", started_at=now - 60, **{k: v for k, v in fields.items() if k == "colour"})
    store.update_game("abcd1234", ended_at=now, done=1, **fields)
    sent = draws.update(store, {})
    assert len(sent) == 1 and "abcd1234" not in str(sent)
    assert "not judged" in draws.summary(store, now - 100, now + 1)[0]
    draws.update(store, {draws.key("abcd1234"): [{"best": 300, "other": 300}]})
    lines = draws.summary(store, now - 100, now + 1)
    assert "1 threw away an advantage" in lines[0] and "1 of 6 were answered at once" in lines[1]
    assert [a["key"] for a in store.open_alerts()] == ["draw:abcd1234"]
    store.close()
