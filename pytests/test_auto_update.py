"""Tests for all auto-update, fingerprint lock, dynamic candidate, and expected-move cases."""

import json
import time
from pathlib import Path

import pytest

from bot import updater
from bot.store import Store
from lab import auto_manifest


def _make_store(tmp_path: Path) -> Store:
    return Store(tmp_path / "bot.db")


def _write_fake_assets(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    res = tmp_path / "results"
    (res / "network").mkdir(parents=True)
    net = res / "network" / "leela-21-1024-25.nn"
    net.write_bytes(b"N" * 100)
    repo = tmp_path / "repo"
    (repo / "lab").mkdir(parents=True)
    book = repo / "lab" / "big_book.txt"
    book.write_text("fen\te2e4\n", encoding="utf-8")
    return res, repo, net, book


def _ten_moves() -> list[dict]:
    return [{"fen": f, "move": "e2e4"} for f in auto_manifest.KNOWN_POSITIONS]


def _csv_row(name: str, elo: float, margin: float, games: int = 600, ts: float = 1000.0) -> str:
    cols = [name, "100", "400", "100", str(elo), str(margin), str(games)] + [""] * 13 + ["", "", "", str(ts)]
    return ",".join(cols)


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


def test_fingerprint_mismatch_and_frozen_v7_with_new_final_json(tmp_path: Path):
    res, repo, net, book = _write_fake_assets(tmp_path)
    v7_opts = {
        "Network File": str(net),
        "OwnBook": "true",
        "Own Book File": str(book),
        "Hash": 512,
        "P KING_DANGER": 90,
    }
    fp7 = auto_manifest.setup_fingerprint(v7_opts)
    cands_p = tmp_path / "candidates.json"
    fp_p = tmp_path / "fps.json"
    queued_p = tmp_path / "queued.json"
    final_p = tmp_path / "final.json"
    laptop_p = tmp_path / "laptop.json"
    state_p = tmp_path / "state.json"
    matches_p = tmp_path / "matches.csv"

    # Freeze v7
    cands_p.write_text(
        json.dumps(
            {
                "approved_version": "7",
                "candidates": {"7": {"version": "7", "fingerprint": fp7, "options": v7_opts, "frozen": True}},
            }
        ),
        encoding="utf-8",
    )
    fp_p.write_text(
        json.dumps(
            {
                "Z_final_v7": {"version": "7", "kind": "fast", "fingerprint": fp7},
                "Z_long_v7": {"version": "7", "kind": "long", "fingerprint": fp7},
                "Z_phone_v7": {"version": "7", "kind": "phone", "fingerprint": fp7},
            }
        ),
        encoding="utf-8",
    )
    matches_p.write_text(
        "\n".join(
            [
                _csv_row("Z_final_v7", 25.0, 10.0, 600, 100),
                _csv_row("Z_long_v7", 15.0, 8.0, 3000, 200),
                _csv_row("Z_phone_v7", 5.0, 8.0, 2000, 300),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Now cloud/final.json changes on 2027-01-01 to P KING_DANGER=110!
    v8_opts = dict(v7_opts)
    v8_opts["P KING_DANGER"] = 110
    final_p.write_text(json.dumps({"day": "2027-01-01", "options": v8_opts}), encoding="utf-8")
    laptop_p.write_text(json.dumps({"live_version": "6", "live_options": v7_opts}), encoding="utf-8")
    state_p.write_text(json.dumps({"passed": {}}), encoding="utf-8")

    added = auto_manifest.register_and_queue_candidates(cands_p, final_p, laptop_p, state_p, queued_p, fp_p)
    assert len(added) == 3
    assert all("v8_" in name for name in added)

    # v7 must remain completely untouched
    cands_after = json.loads(cands_p.read_text(encoding="utf-8"))
    assert cands_after["candidates"]["7"]["fingerprint"] == fp7
    assert cands_after["candidates"]["7"]["options"]["P KING_DANGER"] == 90
    assert cands_after["candidates"]["8"]["against_version"] == "7"

    # build_manifest MUST NOT reuse v7's winning matches for v8!
    m = auto_manifest.build_manifest(
        candidates_path=cands_p,
        matches_path=matches_p,
        fp_path=fp_p,
        exam_path=tmp_path / "no_exam.json",
        out_path=tmp_path / "manifest.json",
        results_dir=res,
        repo_root=repo,
        expected_moves=_ten_moves(),
    )
    assert m["kind"] == "none" and m["version"] is None
    assert "fast match not won for this fingerprint" in m["note"]


def test_refuses_full_update_without_10_expected_moves(tmp_path: Path):
    res, repo, net, book = _write_fake_assets(tmp_path)
    opts = {"Network File": str(net), "OwnBook": "true", "Own Book File": str(book), "Hash": 128}
    fp = auto_manifest.setup_fingerprint(opts)
    cands_p, fp_p, matches_p = tmp_path / "c.json", tmp_path / "f.json", tmp_path / "m.csv"
    cands_p.write_text(
        json.dumps(
            {
                "approved_version": "6",
                "candidates": {"7": {"version": "7", "fingerprint": fp, "options": opts}},
            }
        ),
        encoding="utf-8",
    )
    fp_p.write_text(
        json.dumps(
            {
                "f1": {"version": "7", "kind": "fast", "fingerprint": fp},
                "l1": {"version": "7", "kind": "long", "fingerprint": fp},
                "p1": {"version": "7", "kind": "phone", "fingerprint": fp},
            }
        ),
        encoding="utf-8",
    )
    matches_p.write_text(
        "\n".join([_csv_row("f1", 25, 10), _csv_row("l1", 15, 8), _csv_row("p1", 5, 8)]) + "\n",
        encoding="utf-8",
    )
    m = auto_manifest.build_manifest(
        candidates_path=cands_p,
        matches_path=matches_p,
        fp_path=fp_p,
        exam_path=tmp_path / "no_exam.json",
        out_path=tmp_path / "manifest.json",
        results_dir=res,
        repo_root=repo,
        expected_moves=[],  # missing!
    )
    assert m["kind"] == "none" and "missing 10 expected_moves" in m["note"]


def test_simulation_v7_wins_then_v8_appears_and_loses_one(tmp_path: Path):
    """Exact item 4 simulation: v7 wins -> v8 appears -> gets 3 matches -> loses long -> NOT published."""
    res, repo, net, book = _write_fake_assets(tmp_path)
    v7_opts = {
        "Network File": str(net),
        "OwnBook": "true",
        "Own Book File": str(book),
        "Hash": 128,
        "P KING_DANGER": 90,
    }
    fp7 = auto_manifest.setup_fingerprint(v7_opts)
    cands_p, fp_p, queued_p = tmp_path / "c.json", tmp_path / "f.json", tmp_path / "q.json"
    final_p, laptop_p, state_p = tmp_path / "final.json", tmp_path / "laptop.json", tmp_path / "state.json"
    matches_p, out_p = tmp_path / "m.csv", tmp_path / "manifest.json"

    cands_p.write_text(
        json.dumps(
            {
                "approved_version": "6",
                "candidates": {"7": {"version": "7", "fingerprint": fp7, "options": v7_opts, "frozen": True}},
            }
        ),
        encoding="utf-8",
    )
    fp_p.write_text(
        json.dumps(
            {
                "v7_fast": {"version": "7", "kind": "fast", "fingerprint": fp7},
                "v7_long": {"version": "7", "kind": "long", "fingerprint": fp7},
                "v7_phone": {"version": "7", "kind": "phone", "fingerprint": fp7},
            }
        ),
        encoding="utf-8",
    )
    matches_p.write_text(
        "\n".join(
            [
                _csv_row("v7_fast", 25, 10, 600, 1),
                _csv_row("v7_long", 18, 7, 3000, 2),
                _csv_row("v7_phone", 10, 8, 2000, 3),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    m7 = auto_manifest.build_manifest(
        candidates_path=cands_p,
        matches_path=matches_p,
        fp_path=fp_p,
        exam_path=tmp_path / "no_exam.json",
        out_path=out_p,
        results_dir=res,
        repo_root=repo,
        expected_moves=_ten_moves(),
    )
    assert m7["kind"] == "full" and m7["version"] == "7"
    assert len(m7["files"]) == 2 and len(m7["expected_moves"]) == 10

    # Now T_positional_mix passes -> v8 appears against approved v7!
    final_p.write_text(json.dumps({"day": "2026-12-31-v7", "options": v7_opts}), encoding="utf-8")
    laptop_p.write_text(json.dumps({"live_version": "6", "live_options": v7_opts}), encoding="utf-8")
    state_p.write_text(
        json.dumps({"passed": {"T_positional_mix": {"new": ["P RFP_MARGIN=50"]}}}), encoding="utf-8"
    )
    added = auto_manifest.register_and_queue_candidates(cands_p, final_p, laptop_p, state_p, queued_p, fp_p)
    assert len(added) == 3
    fast8, long8, phone8 = added

    # v8 wins fast & phone, LOSES long!
    with matches_p.open("a", encoding="utf-8") as fh:
        fh.write(_csv_row(fast8, 18, 9, 600, 10) + "\n")
        fh.write(_csv_row(long8, -4, 7, 3000, 11) + "\n")
        fh.write(_csv_row(phone8, 6, 8, 2000, 12) + "\n")

    m8 = auto_manifest.build_manifest(
        candidates_path=cands_p,
        matches_path=matches_p,
        fp_path=fp_p,
        exam_path=tmp_path / "no_exam.json",
        out_path=out_p,
        results_dir=res,
        repo_root=repo,
        expected_moves=_ten_moves(),
    )
    # Item 4: v8 failed long so v8 is NOT published; already-approved v7 stays published!
    assert m8["kind"] == "full" and m8["version"] == "7"


def test_checks_all_waiting_versions_so_v7_not_skipped_and_expected_matches_winner(tmp_path: Path):
    res, repo, net, book = _write_fake_assets(tmp_path)
    v7_opts = {
        "Network File": str(net),
        "OwnBook": "true",
        "Own Book File": str(book),
        "Hash": 128,
        "P KING_DANGER": 90,
    }
    v8_opts = dict(v7_opts, **{"P KING_DANGER": 110})
    fp7 = auto_manifest.setup_fingerprint(v7_opts)
    fp8 = auto_manifest.setup_fingerprint(v8_opts)

    cands_p, fp_p, matches_p, out_p = (
        tmp_path / "c.json",
        tmp_path / "f.json",
        tmp_path / "m.csv",
        tmp_path / "manifest.json",
    )
    cands_p.write_text(
        json.dumps(
            {
                "approved_version": "6",
                "candidates": {
                    "7": {"version": "7", "fingerprint": fp7, "options": v7_opts},
                    "8": {"version": "8", "fingerprint": fp8, "options": v8_opts},
                },
            }
        ),
        encoding="utf-8",
    )
    fp_p.write_text(
        json.dumps(
            {
                "v7_fast": {"version": "7", "kind": "fast", "fingerprint": fp7},
                "v7_long": {"version": "7", "kind": "long", "fingerprint": fp7},
                "v7_phone": {"version": "7", "kind": "phone", "fingerprint": fp7},
            }
        ),
        encoding="utf-8",
    )
    matches_p.write_text(
        "\n".join(
            [
                _csv_row("v7_fast", 25, 10, 600, 1),
                _csv_row("v7_long", 18, 7, 3000, 2),
                _csv_row("v7_phone", 10, 8, 2000, 3),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    called_for = []

    def gen_fn(cand):
        called_for.append(cand["version"])
        return _ten_moves()

    m = auto_manifest.build_manifest(
        candidates_path=cands_p,
        matches_path=matches_p,
        fp_path=fp_p,
        exam_path=tmp_path / "no_exam.json",
        out_path=out_p,
        results_dir=res,
        repo_root=repo,
        expected_moves_fn=gen_fn,
    )
    assert m["kind"] == "full" and m["version"] == "7"
    assert called_for == ["7"]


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
    ok, msg = updater.apply_update(st, manifest, tmp_path, live, in_game=True)
    assert not ok and "Deferred" in msg
    assert st.get("pending_update")["version"] == "7-book"

    st.set("auto_update_last_check", time.time())
    assert (
        updater.maybe_auto_update(st, tmp_path, live, engine_bin=None, in_tournament=False, in_game=False)
        is True
    )
    assert st.get("version")["name"] == "7-book"
    assert st.get("pending_update") is None


def test_10_position_expected_moves_rejects_mismatch(tmp_path: Path, monkeypatch):
    fake_bin = tmp_path / "eng"
    fake_bin.write_text("x", encoding="utf-8")

    class FakeProc:
        stdout = "\n".join("bestmove a2a3" for _ in range(10)) + "\n"

    monkeypatch.setattr(updater.subprocess, "run", lambda *a, **kw: FakeProc())
    ok, msg = updater.test_10_positions(
        fake_bin, {}, expected_moves=[{"fen": f, "move": "e2e4"} for f in updater.KNOWN_POSITIONS]
    )
    assert not ok and "0/10 matched" in msg
    ok2, msg2 = updater.test_10_positions(
        fake_bin, {}, expected_moves=[{"fen": f, "move": "a2a3"} for f in updater.KNOWN_POSITIONS]
    )
    assert ok2 and "10/10 matched" in msg2


def full_update(tmp_path, live, version, files, damaged=False):
    """A manifest that passes every gate, with small files."""
    entries = []
    for name, text in files.items():
        src = tmp_path / f"{version}-{name}"
        src.write_text(text, encoding="utf-8")
        right = "0" * 64 if damaged else updater.sha256_file(src)
        entries.append({"name": name, "local_path": str(src), "sha256": right})
    return {
        "version": version,
        "kind": "full",
        "files": entries,
        "engine_options": {"Network File": f"{live}/net{version}.nn", "Own Book File": f"{live}/book.txt"},
        "fast_match": {"won": True},
        "long_match": {"won": True},
        "phone_match": {"not_worse": True},
    }


def phone(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    (live / "book.txt").write_text("old book", encoding="utf-8")
    st = Store(tmp_path / "phone.db")
    st.set("version", {"name": "7"})
    st.set("engine_options", {"Network File": "net7.nn", "Own Book File": f"{live}/book.txt"})
    return st, live


def test_going_back_also_brings_back_a_file_of_the_same_name(tmp_path):
    st, live = phone(tmp_path)
    new = full_update(tmp_path, live, "9", {"net9.nn": "n9", "book.txt": "new book"})
    assert updater.apply_update(st, new, tmp_path, live)[0]
    assert (live / "book.txt").read_text(encoding="utf-8") == "new book"
    updater.rollback(st, live, "test")
    assert (live / "book.txt").read_text(encoding="utf-8") == "old book"
    assert st.get("version") == {"name": "7"} and st.get("engine_options")["Network File"] == "net7.nn"


@pytest.mark.parametrize("why", ["rejected", "damaged"])
def test_a_waiting_update_that_cannot_be_installed_does_not_block_the_next_one(tmp_path, monkeypatch, why):
    st, live = phone(tmp_path)
    st.set("rejected_versions", ["9"] if why == "rejected" else [])
    st.set("pending_update", full_update(tmp_path, live, "9", {"net9.nn": "n9"}, why == "damaged"))
    later = full_update(tmp_path, live, "10", {"net10.nn": "n10"})
    monkeypatch.setattr(updater, "fetch_manifest", lambda *a, **k: later)
    gap = {"engine_bin": None, "in_tournament": False, "in_game": False}
    assert updater.maybe_auto_update(st, tmp_path, live, **gap)
    assert st.get("version") == {"name": "10"} and not st.get("pending_update")


def test_without_internet_the_phone_plays_on_with_its_version(tmp_path, monkeypatch):
    st, live = phone(tmp_path)

    def offline(*a, **k):
        raise OSError("no internet")

    monkeypatch.setattr(updater, "fetch_manifest", offline)
    assert not updater.maybe_auto_update(st, tmp_path, live, None, False, False)
    assert st.get("version") == {"name": "7"}
