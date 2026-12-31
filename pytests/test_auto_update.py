"""Tests for all 8 auto-update and manifest review findings."""

import json
from pathlib import Path

from bot import updater
from bot.store import Store
from lab import auto_manifest


def _make_store(tmp_path: Path) -> Store:
    return Store(tmp_path / "bot.db")


def test_refuses_full_update_without_files_or_options():
    ok, msg = updater.check_gates(
        {
            "kind": "full",
            "version": "7",
            "exam": {"passed": True, "decides": False, "total": 24},
            "fast_match": {"won": True},
            "long_match": {"won": True},
            "phone_match": {"not_worse": True},
            "files": [],
            "engine_options": {"Network File": "/x/net.nn"},
        }
    )
    assert not ok and "empty files" in msg

    ok2, msg2 = updater.check_gates(
        {
            "kind": "full",
            "version": "7",
            "exam": {"passed": True, "decides": False, "total": 24},
            "fast_match": {"won": True},
            "long_match": {"won": True},
            "phone_match": {"not_worse": True},
            "files": [{"name": "a.nn"}],
            "engine_options": {},
        }
    )
    assert not ok2 and "engine_options" in msg2


def test_build_manifest_fills_real_files_and_phone_options(tmp_path: Path):
    res = tmp_path / "results"
    (res / "network").mkdir(parents=True)
    net = res / "network" / "leela-99-1024-25.nn"
    net.write_bytes(b"N" * 100)

    repo = tmp_path / "repo"
    (repo / "lab").mkdir(parents=True)
    book = repo / "lab" / "big_book.txt"
    book.write_text("fen\te2e4\n", encoding="utf-8")

    final_p = tmp_path / "final.json"
    final_p.write_text(
        json.dumps(
            {
                "day": "2027-02-01-v9",
                "options": {
                    "Threads": 4,
                    "Hash": 512,
                    "Syzygy Path": "/some/tables",
                    "Network File": str(net),
                    "OwnBook": "true",
                    "Own Book File": str(book),
                    "P KING_DANGER": 110,
                },
            }
        ),
        encoding="utf-8",
    )
    m = auto_manifest.build_manifest(
        matches_path=tmp_path / "missing.csv",
        exam_path=tmp_path / "missing_exam.json",
        out_path=tmp_path / "manifest.json",
        final_path=final_p,
        results_dir=res,
        repo_root=repo,
        force_ready_for_test=True,
    )
    assert m["kind"] == "full"
    assert m["version"] == "9"  # dynamic, NOT hardcoded to 7!
    assert len(m["files"]) == 2
    assert all(len(f["sha256"]) == 64 and f["url"].startswith("https://") for f in m["files"])
    opts = m["engine_options"]
    assert opts["Threads"] == 8
    assert opts["Hash"] == 128
    assert "Syzygy Path" not in opts
    assert opts["Network File"].endswith("/live/leela-99-1024-25.nn")
    assert opts["Own Book File"].endswith("/live/big_book.txt")
    assert opts["P KING_DANGER"] == 110


def test_dynamic_version_detection_and_auto_queue(tmp_path: Path):
    laptop = tmp_path / "laptop.json"
    laptop.write_text(json.dumps({"live_version": "8"}), encoding="utf-8")
    assert auto_manifest.detect_next_version(laptop) == "9"
    assert auto_manifest.detect_next_version(laptop, {"day": "2027-03-01-v12"}) == "12"

    queued = tmp_path / "queued.json"
    added = auto_manifest.queue_candidate_matches(
        "9",
        {"Network File": "leela-99.nn", "P KING_DANGER": 110},
        {"Network File": "leela-88.nn", "P KING_DANGER": 90},
        queued_path=queued,
    )
    assert added == ["Z_final_v9_auto", "Z_long_v9_auto_3000", "Z_phone_v9_auto_2000"]
    data = json.loads(queued.read_text(encoding="utf-8"))
    assert data[1]["tc"] == "60+0.6" and data[1]["max_games"] == 3000 and data[1]["fixed"] is True
    assert data[2]["a_nodes"] == 684126 and data[2]["max_games"] == 2000


def test_rollback_remembers_rejected_version_and_blocks_reinstall(tmp_path: Path):
    st = _make_store(tmp_path)
    st.set("version", {"name": "7"})
    st.set("previous_version", {"name": "6"})
    st.set("previous_options", {"Network File": "/live/v6.nn"})
    updater.rollback(st, tmp_path, "fake crash")
    assert st.get("version")["name"] == "6"
    assert "7" in st.get("rejected_versions")

    ok, msg = updater.check_gates(
        {
            "kind": "full",
            "version": "7",
            "exam": {"passed": True, "decides": False},
            "fast_match": {"won": True},
            "long_match": {"won": True},
            "phone_match": {"not_worse": True},
            "files": [{"name": "a.nn"}],
            "engine_options": {"Network File": "/live/a.nn"},
        },
        rejected_versions=set(st.get("rejected_versions")),
    )
    assert not ok and "previously rejected" in msg


def test_deferred_update_installs_in_next_gap_not_one_hour_later(tmp_path: Path):
    st = _make_store(tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    src = tmp_path / "src_book.txt"
    src.write_text("fen\te2e4\n", encoding="utf-8")
    manifest = {
        "kind": "book",
        "version": "7-book",
        "exam": {"passed": True, "decides": False},
        "book_match": {"won": True},
        "files": [{"name": "new_book.txt", "local_path": str(src), "sha256": updater.sha256_file(src)}],
        "engine_options": {"Network File": str(live / "v6.nn"), "Own Book File": str(live / "new_book.txt")},
    }
    # During a game: saved as pending_update
    ok, msg = updater.apply_update(st, manifest, tmp_path, live, in_game=True)
    assert not ok and "Deferred" in msg
    assert st.get("pending_update")["version"] == "7-book"

    # Immediately next tick (even though auto_update_last_check is NOW!): installs right away!
    import time

    st.set("auto_update_last_check", time.time())
    installed = updater.maybe_auto_update(
        st, tmp_path, live, engine_bin=None, in_tournament=False, in_game=False
    )
    assert installed is True
    assert st.get("version")["name"] == "7-book"
    assert st.get("pending_update") is None


def test_verify_active_config(tmp_path: Path):
    cfg = tmp_path / "lichess-bot.yml"
    cfg.write_text("  Network File: /live/leela-21-1024-25.nn\n  Own Book File: /live/big_book.txt\n", encoding="utf-8")
    ok, _ = updater.verify_active_config(cfg, {"Network File": "/live/leela-21-1024-25.nn", "Own Book File": "/live/big_book.txt"})
    assert ok
    ok_bad, _ = updater.verify_active_config(cfg, {"Network File": "/live/leela-3-1024-10.nn"})
    assert not ok_bad


def test_10_position_expected_moves_rejects_mismatch(tmp_path: Path, monkeypatch):
    fake_bin = tmp_path / "eng"
    fake_bin.write_text("x", encoding="utf-8")

    class FakeProc:
        stdout = "\n".join(f"bestmove a2a3" for _ in range(10)) + "\n"

    monkeypatch.setattr(updater.subprocess, "run", lambda *a, **kw: FakeProc())
    expected = [{"fen": f, "move": "e2e4"} for f in updater.KNOWN_POSITIONS]
    ok, msg = updater.test_10_positions(fake_bin, {}, expected_moves=expected)
    assert not ok and "0/10 matched" in msg

    expected_match = [{"fen": f, "move": "a2a3"} for f in updater.KNOWN_POSITIONS]
    ok2, msg2 = updater.test_10_positions(fake_bin, {}, expected_moves=expected_match)
    assert ok2 and "10/10 matched" in msg2
