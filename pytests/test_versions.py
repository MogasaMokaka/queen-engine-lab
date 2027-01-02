"""The versions on GitHub: one opponent, no match twice, one lost match ends a version, useful tests."""

import json
import os
import subprocess
import sys
import time

import chess
import pytest

from bot import updater
from bot.settings import ROOT
from lab import auto_manifest as am
from lab import cloud, daily_analyze, daily_collect, daily_due, daily_fixes, daily_openings, jobs, stamp

V7 = {
    "Network File": "/x/leela-21-1024-25.nn",
    "OwnBook": "true",
    "Own Book File": "/x/big_book.txt",
    "Hash": 512,
}
V7 |= {"P DELTA": 90, "P CLOCK_SHARE": 26, "P RFP_MARGIN": 39}


@pytest.fixture
def github(tmp_path, monkeypatch):
    """The saved files of GitHub, with version 7 approved."""
    for name in (
        "CANDIDATES_FILE",
        "FINGERPRINTS_FILE",
        "QUEUED_FILE",
        "STATE_JSON",
        "FINAL_JSON",
        "LAPTOP_JSON",
    ):
        monkeypatch.setattr(am, name, tmp_path / f"{name}.json")
    monkeypatch.setattr(am, "MATCHES_CSV", tmp_path / "matches.csv")
    v7 = {"version": "7", "fingerprint": am.setup_fingerprint(V7), "options": V7, "created_at": 100}
    put(am.CANDIDATES_FILE, {"approved_version": "7", "candidates": {"7": v7}})
    return tmp_path


def put(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def get(path):
    return json.loads(path.read_text(encoding="utf-8"))


def register():
    files = (
        am.CANDIDATES_FILE,
        am.FINAL_JSON,
        am.LAPTOP_JSON,
        am.STATE_JSON,
        am.QUEUED_FILE,
        am.FINGERPRINTS_FILE,
    )
    return am.register_and_queue_candidates(*files)


def proven(**changes):
    put(
        am.STATE_JSON,
        {
            "done": {n: {"time": 200 + i} for i, n in enumerate(changes)},
            "passed": {n: {"new": [x]} for n, x in changes.items()},
        },
    )


def result(name, elo, margin):
    with am.MATCHES_CSV.open("a", encoding="utf-8") as f:
        f.write(",".join([name, "1", "1", "1", str(elo), str(margin), "600", *[""] * 16, str(margin)]) + "\n")


def reject():
    return am.reject_failed(am.CANDIDATES_FILE, am.MATCHES_CSV, am.FINGERPRINTS_FILE)


def test_one_lost_match_ends_a_version_and_it_is_never_tried_again(github):
    proven(T_auto_x="P DELTA=110")
    fast, long, phone = register()
    assert not am.stopped_matches() and not reject()
    result(fast, -3.5, 11.4)
    assert reject() == ["8"]
    saved = get(am.CANDIDATES_FILE)["candidates"]["8"]["rejected"]
    assert saved["kind"] == "fast" and saved["elo"] == -3.5
    assert am.stopped_matches() == {fast, long, phone}
    assert not reject() and not register()


def test_the_phone_match_only_has_to_be_not_worse(github):
    proven(T_auto_x="P DELTA=110")
    _, _, phone = register()
    result(phone, -3.5, 11.4)
    assert not reject()
    result(phone, -12.5, 11.5)
    assert reject() == ["8"]


def test_the_queue_leaves_the_matches_of_a_rejected_version_out(github, monkeypatch):
    proven(T_auto_x="P DELTA=110")
    fast, *others = register()
    monkeypatch.setattr(jobs, "JOBS", jobs.daily_queued_tests(am.QUEUED_FILE))
    assert [j.name for j in cloud.queue()] == [fast, *others]
    result(fast, 5, 11)
    reject()
    assert not cloud.queue()


def test_every_side_b_is_the_approved_version_and_no_rejected_change_is_in_it(github, monkeypatch):
    monkeypatch.setattr(
        cloud.promote, "options_for_tests", lambda: ["P SEE_QUIET=99"]
    )  # proven, but rejected
    job = jobs.sprt("T_x", "x", ["P RFP_MARGIN=50"], "--b", "P RFP_MARGIN=39")
    assert "P SEE_QUIET=99" not in cloud.sprt_setup(job)["b"]
    assert "P DELTA=90" in cloud.sprt_setup(job)["b"]
    assert cloud.live_options()["Network File"].endswith("leela-21-1024-25.nn")
    assert not cloud.final_due({})  # the nightly match would repeat the version's own fast match


def test_a_new_network_becomes_a_version_and_old_ones_do_not_come_back(github):
    put(
        am.STATE_JSON,
        {
            "done": {"N_leela_3": {"time": 50}, "N_leela_22": {"time": 200}},
            "passed": {
                "N_leela_3": {"new": ["Network File=/x/leela-3.nn"]},
                "N_leela_22": {"new": ["Network File=/x/leela-22.nn", "Hash=16"]},
            },
        },
    )
    assert len(register()) == 3
    new = get(am.CANDIDATES_FILE)["candidates"]["8"]
    assert new["options"]["Network File"] == "/x/leela-22.nn" and new["options"]["Hash"] == 512
    assert new["against_version"] == "7"


def test_one_version_at_a_time_and_each_change_alone_after_a_lost_mixture(github):
    proven(T_auto_x="P DELTA=110", T_auto_y="P RFP_MARGIN=50")
    fast = register()[0]
    assert not register()  # version 8 is still playing
    result(fast, -9, 5)
    reject()
    register()
    nine = get(am.CANDIDATES_FILE)["candidates"]["9"]["options"]
    assert (nine["P DELTA"], nine["P RFP_MARGIN"]) == (110, 39)


def test_a_second_version_after_an_approved_one_plays_against_that_one(github):
    proven(T_auto_x="P DELTA=110")
    old = register()
    c = get(am.CANDIDATES_FILE)
    put(am.CANDIDATES_FILE, c | {"approved_version": "8"})
    c["candidates"]["8"]["created_at"] = 150
    put(am.CANDIDATES_FILE, c | {"approved_version": "8"})
    assert set(old) == am.stopped_matches()
    proven(T_auto_x="P DELTA=110", T_auto_z="P RFP_MARGIN=50")
    register()
    nine = get(am.CANDIDATES_FILE)["candidates"]["9"]
    assert nine["against_version"] == "8"
    assert nine["options"]["P DELTA"] == 110 and nine["options"]["P RFP_MARGIN"] == 50


def test_clock_settings_are_only_tested_with_a_real_clock():
    for name, _, new, played in am.AUTO_REFILL_CATALOG:
        clock = [p for p in new if p.startswith("CLOCK_")]
        assert bool(clock) == played.startswith("clock"), name
        if am.NO_INCREMENT & set(clock):
            assert am.PLAYED[played]["tc"].endswith("+0"), name
    for param, _, phone in am.TUNABLE_STEPS:
        how = am.PLAYED[am.played_as(param, phone)]
        assert not (param.startswith("CLOCK_") and "a_nodes" in how), param


def test_settings_without_effect_are_never_tested_and_never_make_a_version(github):
    """Version 8 was version 7 with KING_DEFENDER=8, and the network does not use that number."""
    assert not am.has_effect("P KING_DEFENDER") and am.has_effect("P KING_CARE") and am.has_effect("P DELTA")
    tested = {p for x in am.AUTO_REFILL_CATALOG for p in x[2]} | {x[0] for x in am.TUNABLE_STEPS}
    assert all(am.has_effect(p) for p in tested)
    proven(T_auto_king_defender_8="P KING_DEFENDER=8")
    assert not register()


def test_the_ten_check_positions_are_legal():
    for fen in {*am.KNOWN_POSITIONS, *updater.KNOWN_POSITIONS}:
        assert chess.Board(fen).is_valid(), fen


def test_every_listed_setting_exists_and_is_allowed():
    bounds = am._param_bounds()
    for name, _, new, _ in am.AUTO_REFILL_CATALOG:
        for param, value in new.items():
            _, least, most = bounds[param]
            assert least <= value <= most, (name, param)


def test_the_stamp_expects_the_approved_network(monkeypatch):
    monkeypatch.setattr(cloud, "live_options", lambda: {"Network File": "/x/new.nn"})
    monkeypatch.setattr(
        cloud, "read", lambda _: {"live_options": {"Network File": "/x/old.nn"}, "live_network_id": "1"}
    )
    monkeypatch.setattr(stamp, "engine", lambda _: {"network": "new.nn", "network_id": "2"})
    assert stamp.live({})["network"] == "new.nn"
    monkeypatch.setattr(stamp, "engine", lambda _: {"network": "old.nn", "network_id": "1"})
    with pytest.raises(SystemExit):
        stamp.live({})


def test_only_the_exam_of_this_version_counts(tmp_path):
    def manifest(exams):
        cand = {"version": "8", "fingerprint": "abcdef12", "options": V7}
        put(tmp_path / "c.json", {"approved_version": "7", "candidates": {"8": cand}})
        kinds = ("fast", "long", "phone")
        put(tmp_path / "f.json", {k: {"version": "8", "kind": k, "fingerprint": "abcdef12"} for k in kinds})
        row = ["1", "1", "1", "20", "5", "600", *[""] * 16, "1"]
        (tmp_path / "m.csv").write_text("".join(",".join([k, *row]) + "\n" for k in kinds), encoding="utf-8")
        put(tmp_path / "e.json", exams)
        paths = {
            "candidates_path": "c.json",
            "fp_path": "f.json",
            "matches_path": "m.csv",
            "exam_path": "e.json",
        }
        return am.build_manifest(
            **{k: tmp_path / v for k, v in paths.items()},
            out_path=tmp_path / "out.json",
            results_dir=tmp_path,
            repo_root=tmp_path,
            expected_moves=[{"fen": f, "move": "e2e4"} for f in am.KNOWN_POSITIONS],
            exam_size=60,
        )

    other = {"v7_x": {"passed": True, "total": 60, "time": 9}}
    assert "exam" in manifest(other)["note"]
    assert "exam" in manifest(other | {"v8_abcdef": {"passed": False, "total": 60, "time": 1}})["note"]
    assert "exam" not in manifest(other | {"v8_abcdef": {"passed": True, "total": 60, "time": 1}}).get(
        "note", ""
    )


# --- the nightly learning

NIGHT = 1798758000  # 1 January 2027, 02:00 EAT


def test_a_backup_start_does_nothing_when_the_night_is_done():
    assert daily_due.night(NIGHT + 5) == NIGHT and daily_due.night(NIGHT - 5) == NIGHT - 86400
    assert daily_due.due({"updated": NIGHT - 9 * 3600}, 0, NIGHT + 60)
    assert not daily_due.due({"updated": NIGHT + 600}, 0, NIGHT + 7200)
    assert daily_due.due({"updated": NIGHT + 600}, 3, NIGHT + 7200)  # games left
    assert daily_due.due({}, 0, NIGHT + 60)
    assert not daily_due.due({}, 0, NIGHT + 60, wait=1500)


def test_the_first_question_needs_nothing_installed(tmp_path):
    """GitHub asks it before "pip install": with a bare Python it must answer, not break off."""
    (tmp_path / "daily").mkdir()
    (tmp_path / "daily" / "seen.json").write_text('{"updated": 0}', encoding="utf-8")
    env = {**os.environ, "QUEEN_RESULTS": str(tmp_path)}
    command = [sys.executable, "-S", "-m", "lab.daily_due"]  # -S: without any installed package
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert done.stdout.strip() == "true", done.stderr


def test_games_over_the_limit_are_kept_for_the_next_run(tmp_path, monkeypatch):
    class Stockfish:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def configure(self, _):
            return None

    monkeypatch.setattr(daily_analyze.chess.engine.SimpleEngine, "popen_uci", lambda _: Stockfish())
    monkeypatch.setattr(daily_analyze, "find_stockfish", lambda: "x")
    monkeypatch.setattr(daily_analyze, "analyze_game", lambda *_, **__: ([], None))
    games, analysis, left = tmp_path / "games.jsonl", tmp_path / "analysis.json", tmp_path / "unchecked.jsonl"
    games.write_text("".join(json.dumps({"id": str(i)}) + "\n" for i in range(5)), encoding="utf-8")
    daily_analyze.analyze_new(games, analysis, max_games=3)
    assert len(left.read_text(encoding="utf-8").splitlines()) == 2
    games.unlink()  # the next night has another machine
    assert len(daily_analyze.analyze_new(games, analysis, max_games=3)["games"]) == 5
    assert not left.read_text(encoding="utf-8")


def test_an_opening_mistake_changes_the_candidate_book_in_the_engine_s_format(tmp_path):
    book, analysis, out = tmp_path / "book.txt", tmp_path / "analysis.json", tmp_path / "candidate.txt"
    book.write_text("white e4 e5 Qh5 Nc6\nwhite e4 c5 Nf3\nblack e4 e5\n", encoding="utf-8")
    bad = {
        "id": "a",
        "us": "white",
        "reason": "opening",
        "after_cp": -200,
        "played_uci": "d1h5",
        "best_uci": "g1f3",
        "best_move": "Nf3",
        "fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2",
        "line": "e4 e5",
    }
    put(analysis, {"games": {"a": {}}, "mistakes": [bad]})
    report = daily_openings.analyze_openings(analysis, book, tmp_path / "report.json", out)
    assert len(report["bad_lines"]) == 1 and report["needs_book_match"]
    assert out.read_text(encoding="utf-8").splitlines() == [
        "white e4 c5 Nf3",
        "black e4 e5",
        "white e4 e5 Nf3",
    ]


def test_repeated_mistakes_choose_a_test_of_the_list(github, tmp_path):
    put(tmp_path / "a.json", {"mistakes": [{"reason": "endgame"}] * 2 + [{"reason": "opening"}] * 9})
    put(am.QUEUED_FILE, [])
    v7 = get(am.CANDIDATES_FILE)
    v7["candidates"]["7"]["options"] = V7 | {"P NET_MATERIAL": 1}
    put(am.CANDIDATES_FILE, v7)
    args = tmp_path / "a.json", tmp_path / "o.json", am.QUEUED_FILE, am.CANDIDATES_FILE
    assert daily_fixes.plan_fixes(*args)["newly_queued"] == ["T_auto_net_full_endgame"]
    assert not daily_fixes.plan_fixes(*args)["newly_queued"]
    assert daily_due  # the same file format as the queue reads
    assert [j.name for j in jobs.daily_queued_tests(am.QUEUED_FILE)] == ["T_auto_net_full_endgame"]


def test_people_are_not_named_in_the_public_files():
    def opponent(**user):
        players = {"white": {"user": {"name": "jaqcusbot"}}, "black": {"user": {"name": "Somebody", **user}}}
        return daily_collect.normalize_game({"id": "x", "status": "mate", "players": players})["opponent"]

    assert opponent(title="BOT") == "Somebody" and opponent() == "a human"


def sides(job):
    setup = cloud.sprt_setup(job)
    return [[x for x in setup[s] if not x.startswith("Network File=")] for s in "ab"]


def test_a_new_network_plays_with_everything_that_is_proven(monkeypatch):
    """From 31 December a new network had 40 settings less than its opponent and could only lose."""
    proven = {"Network File": "leela-21-1024-25.nn", "P LMR_BASE": 100, "P HASH_FIFTY": 1}
    monkeypatch.setattr(cloud.auto_manifest, "test_base", lambda: proven)
    a, b = sides(jobs.sprt("N_leela_22", "t", ["Network File=/x/leela-22-1024-25.nn"]))
    assert a == b and "P LMR_BASE=100" in a
    duel = jobs.sprt("D_x", "t", ["Network File=/x/a.nn"], "--b", "Network File=/x/b.nn")
    a, b = sides(duel)
    assert a == b and "P LMR_BASE=100" in a
    setup = cloud.sprt_setup(duel)
    assert setup["a"][-1].endswith("a.nn") and setup["b"][-1].endswith("b.nn")


def test_a_duel_is_played_but_never_becomes_a_version(tmp_path, monkeypatch):
    home = tmp_path / "network"
    home.mkdir()
    (home / "leela-30-1024-25.nn").write_bytes(b"x")
    (home / "leela-31-768-25.nn").write_bytes(b"y")
    rows = [{"name": "D_1", "title": "t", "a": "leela-31-768-25.nn", "b": "leela-30-1024-25.nn"}]
    rows += [{"name": "D_2", "title": "t", "a": "leela-99-768-25.nn", "b": "leela-30-1024-25.nn"}]
    (home / "duels.json").write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(jobs, "RESULTS", tmp_path)
    assert [j.name for j in jobs.duels()] == ["D_1"]  # the other network is not there yet
    passed = {"passed": {"D_1": {"new": ["Network File=x.nn"]}}, "done": {"D_1": {"time": time.time()}}}
    assert am.new_changes(passed, {}) == {}


def test_the_phone_can_read_what_was_proposed(tmp_path):
    """Its morning report reads p["reason"], p["count"] and p["job_hint"]; without one it sent an error."""
    found = [{"reason": "endgame", "fen": str(n)} for n in range(3)]
    (tmp_path / "analysis.json").write_text(json.dumps({"mistakes": found}), encoding="utf-8")
    files = [tmp_path / x for x in ("analysis.json", "fixes.json", "queued.json", "none.json")]
    for p in daily_fixes.plan_fixes(*files)["proposed"]:
        assert {"reason", "count", "job_hint"} <= set(p) and p["job_hint"]
    assert all("job_hint" not in q for q in json.loads((tmp_path / "queued.json").read_text()))
