"""The delay meter, with a made-up game: thinking 300 ms, clock down 700 ms, so 400 ms delay."""

import importlib.util
import json
import sys
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from bot.settings import CLIENT, ROOT


@pytest.fixture
def handlers(tmp_path, monkeypatch):
    if not CLIENT.exists():
        pytest.skip("the Lichess client is not installed here")
    monkeypatch.syspath_prepend(str(CLIENT))
    spec = importlib.util.spec_from_file_location("handlers", ROOT / "bot/client/extra_game_handlers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "FILE", tmp_path / "delay.json")
    yield module
    for name in [n for n in sys.modules if n == "lib" or n.startswith("lib.")]:
        del sys.modules[name]


def test_meter_finds_the_delay(handlers, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(time, "perf_counter", lambda: clock[0])
    meter = handlers.Meter()
    left = 180_000
    timer = SimpleNamespace(time_since_reset=lambda: timedelta(0))
    for _ in range(12):
        game = SimpleNamespace(id="g", state={"wtime": left}, clock_increment=timedelta(0))
        meter.clock_seen(lambda *a: None, SimpleNamespace(turn=True), game, timer, None)
        clock[0] += 0.3
        meter.send_move(lambda *a: None, None, "g", None)
        clock[0] += 5
        left -= 700
    note = json.loads(handlers.FILE.read_text())
    assert abs(note["p90"] - 400) <= 1 and note["moves"] == 10
    assert abs(handlers.read_delay() - 440) <= 1
    handlers.FILE.write_text("damaged")
    assert handlers.read_delay() == handlers.FIRST_GUESS


def test_a_move_sent_twice_is_no_error(handlers):
    def refuse(code, text):
        def send(*_):
            error = RuntimeError(text)
            error.response = SimpleNamespace(status_code=code, text=text)
            raise error

        return send

    meter = handlers.Meter()
    meter.send_move(refuse(400, '{"error":"Not your turn, or game already over"}'), None, "g", None)
    for code, text in [(400, "Piece on a1 cannot move to a9"), (500, "Not your turn")]:
        with pytest.raises(RuntimeError):
            meter.send_move(refuse(code, text), None, "g", None)


def test_a_dropped_connection_is_noticed_and_replaced_soon(handlers):
    asked = []
    li = SimpleNamespace(api_get=lambda *a, **kw: asked.append((a, kw)))
    handlers.quick_stream(None, li, "g")
    assert asked == [(("stream", "g"), {"stream": True, "timeout": (3, 10)})]
    pause = handlers.short_pause(lambda *_: timedelta(seconds=30), timedelta(seconds=16), None)
    assert pause == timedelta(seconds=2)
    from lib import lichess, lichess_bot

    assert callable(lichess_bot.game_stream_reopen_delay) and callable(lichess.Lichess.get_game_stream)


def test_slow_game_does_not_inflate_following_3_0_game(handlers, monkeypatch):
    """A slow game (>=10 s silence per move, ~500 ms delay) after a fast game (~170 ms)
    must keep quick_median intact so the next 3+0 game does not reserve 550 ms per move."""
    clock = [100.0]
    monkeypatch.setattr(time, "perf_counter", lambda: clock[0])
    timer = SimpleNamespace(time_since_reset=lambda: timedelta(0))

    # Game 1: fast game, ~3 s between moves, 170 ms delay
    fast_meter = handlers.Meter()
    left = 180_000
    for _ in range(12):
        game = SimpleNamespace(id="fast", state={"wtime": left}, clock_increment=timedelta(0))
        fast_meter.clock_seen(lambda *a: None, SimpleNamespace(turn=True), game, timer, None)
        clock[0] += 1.0
        fast_meter.send_move(lambda *a: None, None, "fast", None)
        clock[0] += 2.0
        left -= 1170

    # Game 2: slow game, ~15 s between moves, 500 ms delay
    slow_meter = handlers.Meter()
    left = 900_000
    for _ in range(12):
        game = SimpleNamespace(id="slow", state={"wtime": left}, clock_increment=timedelta(seconds=10))
        slow_meter.clock_seen(lambda *a: None, SimpleNamespace(turn=True), game, timer, None)
        clock[0] += 5.0
        slow_meter.send_move(lambda *a: None, None, "slow", None)
        clock[0] += 12.0
        left = left - 5500 + 10_000

    note = json.loads(handlers.FILE.read_text())
    assert abs(note["quick_median"] - 170) <= 2
    assert abs(note["slow_median"] - 500) <= 2
    # A 3+0 game right after the slow game must use the quick bucket (~187 ms), not ~550 ms.
    assert abs(handlers.read_delay(timedelta(seconds=180)) - 187) <= 2
    # A 15+10 game uses the slow bucket (~550 ms).
    assert abs(handlers.read_delay(timedelta(seconds=900)) - 550) <= 2
