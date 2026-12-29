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
