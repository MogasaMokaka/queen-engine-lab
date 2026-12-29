"""King attack study, promotion of proven changes, weekly test. No engine is started."""

import json
import subprocess
from pathlib import Path

import chess
import pytest

from bot import config, supervisor
from bot.store import Store
from lab import jobs, king_defence, promote, release, weekly

ATTACK = "r4rk1/1b5p/p1pqp3/3nN2Q/Pp3p2/3B2P1/5P1P/3R2RK b - - 1 25"


def test_attack_shield_and_defenders():
    board = chess.Board(ATTACK)
    assert king_defence.under_attack(board, chess.BLACK)
    assert not king_defence.under_attack(chess.Board(), chess.WHITE)
    assert king_defence.shield(board, chess.BLACK) == 1  # only the h-pawn is left
    assert king_defence.shield(chess.Board("6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1"), chess.WHITE) == 3
    assert king_defence.defenders(board, chess.BLACK) == 1


def test_report_counts_open_positions_only(tmp_path, monkeypatch):
    monkeypatch.setattr(king_defence, "HOME", tmp_path)
    row = {"live": False, "score": 0, "fen": ATTACK}
    out = king_defence.report(
        [
            {**row, "sf": 0, "cost": 0.2, "groups": ["shield", "late"]},
            {**row, "sf": -50, "cost": 0.1, "groups": ["late"]},
            {**row, "sf": 30, "cost": 0.0, "groups": []},
            {**row, "sf": -900, "cost": 0.3, "groups": ["score"]},
        ]
    )
    assert (out["balanced"], out["mistakes"]) == (3, 2) and out["groups"] == {"late": 2, "shield": 1}
    assert king_defence.biggest() == "saw the attack too late"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    store = tmp_path / "x.db"
    (tmp_path / "v2.exe").touch()
    (tmp_path / "new.exe").write_bytes(b"new")
    monkeypatch.setattr(promote, "FILE", tmp_path / "proven.json")
    monkeypatch.setattr(promote, "LIVE", tmp_path)
    monkeypatch.setattr(supervisor, "LIVE", tmp_path)
    monkeypatch.setattr(promote, "Store", lambda: Store(store))
    monkeypatch.setattr(promote, "examine", lambda _: "")
    monkeypatch.setattr(promote, "biggest", lambda: "saw the attack too late")
    return tmp_path


def test_proven_changes_become_one_new_version(lab, monkeypatch):
    new = lab / "new.exe"
    row = {"elo": 12.4, "margin": 6.0, "games": 3000}
    assert promote.passed("a", "King defence: x", new, ["P KING_CARE=1"], row)
    assert not promote.passed("a", "King defence: x", new, ["P KING_CARE=1"], row)  # never twice
    assert promote.passed("b", "Search: y", new, ["Threads=2", "P KPK=1"], row)
    assert promote.passed("c", "Hash", new, ["Hash=4"], row, ["Hash=512"])
    # Threads and memory stay out of the other tests.
    assert promote.options_for_tests() == ["P KING_CARE=1", "P KPK=1"]
    assert promote.threads_so_far() == 2

    store = Store(lab / "x.db")
    store.set("version", {"file": "v2.exe", "name": "2", "gain": 115, "title": "version 2"})
    store.set("cool_threads", 4)
    monkeypatch.setattr(promote, "cloud_final", lambda *_: {"elo": 31.0, "margin": 9.0, "games": 600})
    assert promote.release(40, 10) == "version 3 goes live"
    assert promote.release(40, 10) == "nothing new"
    supervisor.swap_engine(store)
    assert supervisor.live_engine(store).read_bytes() == b"new"
    options = store.get("engine_options")
    assert options == {"P KING_CARE": 1, "Threads": 2, "P KPK": 1, "Hash": 512}
    built = config.build(True, options=options)["engine"]["uci_options"]
    assert built["P KPK"] == 1 and built["Hash"] == 512 and built["Threads"] == 2
    text = store.open_alerts()[-1]["text"]
    assert "saw the attack too late" in text and "+31 ± 9" in text and "+12 ± 6" in text
    assert store.get("version")["gain"] == 146
    assert supervisor.back_to_previous(store) and store.get("engine_options") == {}

    # A version that loses to the live one stays out.
    promote.passed("d", "Eval: z", new, ["P RUNNER=1"], row)
    monkeypatch.setattr(promote, "cloud_final", lambda *_: {"elo": -3.0, "margin": 9.0, "games": 600})
    assert "Not live" in promote.release(40, 10) and not store.get("next_engine")
    store.close()


def test_a_live_version_keeps_its_own_network_and_the_newest_build(lab, monkeypatch):
    network = lab / "somewhere" / "network-2.nn"
    network.parent.mkdir()
    network.write_bytes(b"numbers")
    row = {"elo": 186.0, "margin": 20.0, "games": 1080}
    promote.passed("n", "Our own network", lab / "old.exe", [f"Network File={network}"], row)
    promote.rebuilt(lab / "new.exe")
    assert "Not live" in promote.release(0, 1)  # nobody saw it win
    promote.rebuilt(lab / "new.exe")
    monkeypatch.setattr(promote, "cloud_final", lambda *_: {"elo": 99.0, "margin": 9.0, "games": 600})
    promote.release(40, 1)
    store = Store(lab / "x.db")
    note = store.get("next_engine")
    store.close()
    network.write_bytes(b"changed later")
    assert (lab / note["file"]).read_bytes() == b"new"
    assert Path(note["options"]["Network File"]).read_bytes() == b"numbers"


def test_the_old_version_uses_the_new_setting_too(lab, monkeypatch):
    monkeypatch.setattr(release, "try_out", lambda *_: None)
    monkeypatch.setattr(promote, "cloud_final", lambda *_: {"elo": -5.0, "margin": 9.0, "games": 600})
    store = Store(lab / "x.db")
    store.set("engine", "v2.exe")
    store.set("live_threads", 4)
    store.set("live_power", "2400 MHz")
    promote.passed("e", "x", lab / "new.exe", ["P KPK=1"], {"elo": 9.0, "margin": 1.0, "games": 2})
    assert "Not live" in promote.release(40, 1)
    assert store.get("engine") == "v2.exe" and store.get("engine_options") == {"Threads": 4}
    store.close()


def test_an_engine_that_ignores_an_option_is_found(tmp_path, monkeypatch):
    said = "uciok\ninfo string network not loaded: no such file\ninfo string unknown option P X\nreadyok\n"
    answer = subprocess.CompletedProcess([], 0, stdout=said)
    monkeypatch.setattr(release.subprocess, "run", lambda *_, **__: answer)
    with pytest.raises(RuntimeError, match="unknown option P X"):
        release.try_out("engine.exe", {"P X": 1})


def test_weekly_levels_and_rating():
    assert weekly.levels(2400) == [2200, 2300, 2400, 2500, 2600]
    assert weekly.levels(3300)[-1] == weekly.HIGHEST
    assert abs(weekly.strength([(2400, 1.0), (2400, 0.0), (2500, 0.5), (2300, 0.5)]) - 2400) <= 2


def test_queue_puts_the_largest_group_first(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "REPORT", tmp_path / "none.json")
    assert [j.name for j in jobs.king_fixes()] == ["K_king_tuned", "K_king_care", "K_king_centre"]
    monkeypatch.setattr(jobs, "REPORT", tmp_path / "r.json")
    Path(tmp_path / "r.json").write_text(json.dumps({"groups": {"score": 5, "castling": 9}}))
    assert [j.name for j in jobs.king_fixes()][0] == "K_king_centre"
    names = [j.name for j in jobs.JOBS]
    assert len(names) == len(set(names)) and names[:2] == ["check_threads_2", "T_threads_2"]
