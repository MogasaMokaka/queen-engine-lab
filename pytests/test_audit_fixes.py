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
    monkeypatch.setattr(
        cloud.promote, "options_for_tests", lambda: ["P CLOCK_BY_WORK=1", "P TRADE_EXTENSION=1"]
    )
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


def test_auto_refill_queue_end_to_end_and_loads_into_jobs(tmp_path, monkeypatch):
    import json

    from lab import auto_manifest

    state_p = tmp_path / "state.json"
    queued_p = tmp_path / "queued_tests.json"
    matches_p = tmp_path / "matches.csv"
    cands_p = tmp_path / "candidates.json"
    matches_p.write_text("name,wins,draws,losses\nold_match,1,2,3\n", encoding="utf-8")
    cands_p.write_text(
        json.dumps({"approved_version": "7", "candidates": {"7": {"options": {"P KING_DANGER": 90}}}}),
        encoding="utf-8",
    )
    done = {j.name: {"time": 1} for j in jobs.JOBS if not jobs.on_laptop(j.name)}
    state_p.write_text(json.dumps({"done": done}), encoding="utf-8")
    queued_p.write_text("[]", encoding="utf-8")

    monkeypatch.setattr(cloud.promote, "options_for_tests", lambda: ["P CLOCK_BY_WORK=1"])
    added = auto_manifest.auto_refill_queue(
        batch_size=3,
        state_path=state_p,
        queued_path=queued_p,
        matches_path=matches_p,
        candidates_path=cands_p,
    )
    assert len(added) == 3 and len(set(added)) == 3

    loaded = jobs.daily_queued_tests(queued_path=queued_p)
    assert [j.name for j in loaded] == added
    for job in loaded:
        setup = cloud.sprt_setup(job)
        assert setup["max"] == auto_manifest.MOST_GAMES
        assert setup["a"] and setup["b"]


def test_auto_refill_beyond_catalog_generates_non_repeating_v8_perturbations(tmp_path, monkeypatch):
    import json

    from lab import auto_manifest

    state_p = tmp_path / "state.json"
    queued_p = tmp_path / "queued_tests.json"
    matches_p = tmp_path / "matches.csv"
    cands_p = tmp_path / "candidates.json"
    matches_p.write_text("name,wins,draws,losses\n", encoding="utf-8")
    cands_p.write_text(
        json.dumps(
            {
                "approved_version": "8",
                "candidates": {"8": {"options": {"P KING_DANGER": 96, "P RFP_MARGIN": 44}}},
            }
        ),
        encoding="utf-8",
    )
    done = {j.name: {"time": 1} for j in jobs.JOBS if not jobs.on_laptop(j.name)}
    # Exhaust all 12 curated catalog items
    for name, *_ in auto_manifest.AUTO_REFILL_CATALOG:
        done[name] = {"time": 1}
    state_p.write_text(json.dumps({"done": done}), encoding="utf-8")
    queued_p.write_text("[]", encoding="utf-8")

    monkeypatch.setattr(cloud.promote, "options_for_tests", lambda: ["P CLOCK_BY_WORK=1"])
    first = auto_manifest.auto_refill_queue(
        batch_size=3,
        state_path=state_p,
        queued_path=queued_p,
        matches_path=matches_p,
        candidates_path=cands_p,
    )
    assert len(first) == 3
    assert all(n.startswith("T_auto_v8_") for n in first)
    for n in first:  # played: nothing is added while a test is waiting
        done[n] = {"time": 2}
    state_p.write_text(json.dumps({"done": done}), encoding="utf-8")
    second = auto_manifest.auto_refill_queue(
        batch_size=3,
        state_path=state_p,
        queued_path=queued_p,
        matches_path=matches_p,
        candidates_path=cands_p,
    )
    assert len(second) == 3
    assert set(first).isdisjoint(set(second))

    loaded = jobs.daily_queued_tests(queued_path=queued_p)
    assert len(loaded) == 6
    for job in loaded:
        setup = cloud.sprt_setup(job)
        assert setup["max"] == auto_manifest.MOST_GAMES


def test_version_8_candidate_preserves_fixed_and_nodes_end_to_end(tmp_path, monkeypatch):
    from lab import auto_manifest

    queued_p = tmp_path / "queued_tests.json"
    fp_p = tmp_path / "match_fingerprints.json"
    queued_p.write_text("[]", encoding="utf-8")
    fp_p.write_text("{}", encoding="utf-8")

    v8_opts = {
        "Network File": "leela-22-1024-25.nn",
        "OwnBook": True,
        "Own Book File": "big_book.txt",
        "P KING_DANGER": 96,
    }
    v7_opts = {
        "Network File": "leela-21-1024-25.nn",
        "OwnBook": True,
        "Own Book File": "big_book.txt",
        "P KING_DANGER": 90,
    }
    fp = auto_manifest.setup_fingerprint(v8_opts)

    queued_names = auto_manifest.queue_candidate_matches(
        "8", v8_opts, v7_opts, fp, queued_path=queued_p, fp_path=fp_p
    )
    assert len(queued_names) == 3

    monkeypatch.setattr(cloud.promote, "options_for_tests", lambda: ["P TRADE_EXTENSION=1"])
    loaded = {j.name: j for j in jobs.daily_queued_tests(queued_path=queued_p)}
    assert set(queued_names) == set(loaded)

    fast = cloud.sprt_setup(loaded[f"Z_final_v8_{fp[:6]}"])
    long_m = cloud.sprt_setup(loaded[f"Z_long_v8_{fp[:6]}_3000"])
    phone = cloud.sprt_setup(loaded[f"Z_phone_v8_{fp[:6]}_2000"])

    assert fast["fixed"] is True and fast["max"] == 600 and fast["tc"] == "10+0.1"
    assert long_m["fixed"] is True and long_m["max"] == 3000 and long_m["tc"] == "60+0.6"
    assert phone["fixed"] is True and phone["max"] == 2000
    assert phone["a_nodes"] == 684126 and phone["b_nodes"] == 684126
    for s in (fast, long_m, phone):
        assert "P TRADE_EXTENSION=1" not in s["b"]


def test_bad_entry_in_queued_tests_is_skipped_and_valid_kept(tmp_path, capsys):
    import json

    queued_p = tmp_path / "queued_tests.json"
    queued_p.write_text(
        json.dumps(
            [
                {"name": "bad_old_format", "title": "Broken", "module": "lab.sprt", "args": []},
                "not_even_a_dict",
                {
                    "name": "T_valid_entry",
                    "title": "Valid entry",
                    "options_a": ["P KING_DANGER=94"],
                    "options_b": ["P KING_DANGER=90"],
                    "tc": "10+0.1",
                    "max_games": 500,
                    "fixed": True,
                },
            ]
        ),
        encoding="utf-8",
    )
    loaded = jobs.daily_queued_tests(queued_path=queued_p)
    assert [j.name for j in loaded] == ["T_valid_entry"]
    err = capsys.readouterr().err
    assert "bad_old_format" in err
    assert "WARNING" in err
