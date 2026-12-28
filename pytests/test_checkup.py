"""The last look before a version goes live. No engine is started."""

import json
from datetime import datetime

import chess
import chess.engine
import pytest

from bot.settings import TZ
from bot.store import Store
from lab import checkup, jobs, power_test, promote


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(checkup, "NOTE", tmp_path / "checkup.json")
    monkeypatch.setattr(checkup, "Store", lambda: Store(tmp_path / "x.db"))
    monkeypatch.setattr(promote, "Store", lambda: Store(tmp_path / "x.db"))
    monkeypatch.setattr(promote, "FILE", tmp_path / "proven.json")
    network = tmp_path / "network-2.nn"
    network.write_bytes(b"two")
    options = {"Threads": 1, "Network File": str(network), "P SINGULAR": 1}
    return {
        "program": "new.exe",
        "built": {"program": "new.exe", "source": "abc"},
        "live_options": options,
        "options": options,
        "waiting": [{"name": "n"}],
        "history": [],
        "held": "",
    }


def all_fine(monkeypatch):
    for name in ("perft", "tactics", "endgames", "speed", "try_out", "games"):
        monkeypatch.setattr(checkup, name, lambda *_: "fine")
    monkeypatch.setattr(checkup, "complaints", lambda *_: [])


def test_a_good_answer_counts_only_for_the_same_version(state, tmp_path, monkeypatch):
    all_fine(monkeypatch)
    assert checkup.problem(state) == ""
    monkeypatch.setattr(checkup, "perft", lambda *_: pytest.fail("checked twice"))
    assert checkup.problem(state) == ""  # known already

    def wrong(*_):
        raise RuntimeError("wrong count")

    monkeypatch.setattr(checkup, "perft", wrong)
    (tmp_path / "network-2.nn").write_bytes(b"three")  # another network: everything again
    assert "wrong count" in checkup.problem(state)
    assert not json.loads(checkup.NOTE.read_text())["ok"]


def test_any_failure_keeps_the_old_version(state, monkeypatch):
    all_fine(monkeypatch)
    promote.FILE.write_text(json.dumps(state))
    monkeypatch.setattr(checkup, "complaints", lambda *_: ["info string network not loaded: x"])
    monkeypatch.setattr(promote, "cloud_final", lambda _: pytest.fail("not before the checks"))
    assert "network not loaded" in promote.release(40, 1)
    store = Store(checkup.NOTE.parent / "x.db")
    assert not store.get("next_engine") and "a check failed" in promote.read()["held"]
    store.close()


def test_a_program_of_unknown_source_never_goes_live(state, monkeypatch):
    all_fine(monkeypatch)
    state["program"] = "older.exe"
    assert "known source" in checkup.problem(state)


def test_positions_are_read_from_the_engine_tests(monkeypatch):
    asked = []

    def ask(program, position, go, **_):
        asked.append(go)
        return "Nodes searched: 1"

    monkeypatch.setattr(checkup, "ask", ask)
    with pytest.raises(RuntimeError, match="1 instead of"):
        checkup.perft("x.exe")
    assert asked == ["go perft 6"]


@pytest.mark.parametrize(("moves", "mate"), [("b1b7 h8g8 a2a8", True), ("b1b7 h8g8 a2a7", False)])
def test_a_table_win_must_end_in_mate(moves, mate):
    left = iter(moves.split())

    class Engine:
        def play(self, *_, **__):
            return chess.engine.PlayResult(chess.Move.from_uci(next(left)), None)

    board = chess.Board("7k/8/8/8/8/8/R7/1R4K1 w - - 0 1")
    assert checkup.mates_on_the_board(Engine(), board, 2) is mate


def test_source_id_ignores_the_training_programs():
    assert checkup.source_id() == checkup.source_id() and len(checkup.source_id()) == 16


@pytest.mark.parametrize(
    ("clock", "left"), [("23:40", 290 * 60), ("04:29", 60), ("04:30", 0), ("07:10", 0), ("08:00", 1230 * 60)]
)
def test_the_match_ends_at_half_past_four(monkeypatch, clock, left):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(f"2026-12-29T{clock}:00").replace(tzinfo=TZ)

    monkeypatch.setattr(power_test, "datetime", Clock)
    assert power_test.seconds_left() == left


def test_building_comes_before_the_match():
    names = [j.name for j in jobs.JOBS]
    assert names.index("P_power") < names.index("P_build") < names.index("P_power_match")
    assert jobs.on_laptop("P_build")


def test_the_lists_hold_enough_possible_positions():
    text = (checkup.ROOT / "tests" / "data" / "short_mates.txt").read_text(encoding="utf-8")
    boards = [chess.Board(x.split(";")[0]) for x in text.splitlines() if not x.startswith("#")]
    assert all(b.is_valid() for b in boards) and all(chess.Board(f).is_valid() for f in checkup.WON)
    assert sum(3 <= len(b.piece_map()) <= 5 for b in boards) >= 20
