"""Regression tests for bugs found during the 31 December 2026 audit."""

import pytest

from bot.lichess import describe
from lab import cloud, jobs


def _sample_game():
    return {
        "id": "AbCdEfGh",
        "variant": "standard",
        "speed": "blitz",
        "rated": True,
        "status": "mate",
        "winner": "white",
        "createdAt": 1798710000000,
        "lastMoveAt": 1798710300000,
        "clock": {"initial": 180, "increment": 2},
        "players": {
            "white": {"user": {"name": "jaqcusbot", "title": "BOT"}, "rating": 2580, "ratingDiff": 10},
            "black": {"user": {"name": "SomeBot", "title": "BOT"}, "rating": 2550, "ratingDiff": -10},
        },
        "pgn": "1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0",
    }


def test_describe_refuses_empty_username():
    with pytest.raises(ValueError, match="LICHESS_USERNAME"):
        describe(_sample_game(), "")


def test_describe_white_game_correct_opponent_and_result():
    fields = describe(_sample_game(), "jaqcusbot")
    assert fields["opponent"] == "SomeBot"
    assert fields["colour"] == "white"
    assert fields["result"] == "win"
    assert fields["rating"] == 2590
    assert fields["rating_diff"] == 10
    assert fields["lost_on_time"] == 0


def test_sprt_setup_preserves_fixed_and_full_side_b_isolated(monkeypatch):
    monkeypatch.setattr(cloud.promote, "options_for_tests", lambda: ["P CLOCK_BY_WORK=1", "P TRADE_EXTENSION=1"])
    job = jobs.Job(
        name="Z_test_fixed",
        title="Test fixed full vs full",
        module="lab.sprt",
        args=[
            "Z_test_fixed",
            "a.exe",
            "b.exe",
            "--max",
            "3000",
            "--fixed",
            "--a",
            "Network File=net21.nn",
            "P CLOCK_BY_WORK=1",
            "--b",
            "Network File=net3.nn",
        ],
    )
    setup = cloud.sprt_setup(job)
    assert setup["fixed"] is True
    assert setup["max"] == 3000
    assert "P CLOCK_BY_WORK=1" not in setup["b"]
    assert "P TRADE_EXTENSION=1" not in setup["b"]
    assert "Network File=net3.nn" in setup["b"]
    assert "Network File=net21.nn" in setup["a"]


def test_auto_refill_queue_adds_non_duplicate_tests(tmp_path):
    import json
    from lab import auto_manifest

    state_p = tmp_path / "state.json"
    queued_p = tmp_path / "queued_tests.json"
    matches_p = tmp_path / "matches.csv"
    matches_p.write_text("name,wins,draws,losses\nold_match,1,2,3\n", encoding="utf-8")
    done = {j.name: {"time": 1} for j in jobs.JOBS if not jobs.on_laptop(j.name)}
    state_p.write_text(json.dumps({"done": done}), encoding="utf-8")
    queued_p.write_text("[]", encoding="utf-8")
    added = auto_manifest.auto_refill_queue(batch_size=3, state_path=state_p, queued_path=queued_p, matches_path=matches_p)
    assert len(added) == 3
    assert len(set(added)) == 3
    saved = json.loads(queued_p.read_text(encoding="utf-8"))
    assert [x["name"] for x in saved] == added
