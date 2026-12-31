"""Phase 4: Fix openings safely from analyzed daily games.

Detects:
  1. Bad book lines (opening mistake with eval drop leading to <= -120 cp).
  2. Early book exits (move <= 12) where we got into trouble.
Builds a *candidate* book file (never overwrites live wide_book.txt / big_book.txt)
and writes opening_fixes.json describing removals and proposed replies.
A candidate book must win its own match + pass the mistake exam before /update.
"""

import json
import time
from pathlib import Path

import chess

from lab.match import RESULTS, ROOT

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
OUT_REPORT = DAILY_DIR / "opening_fixes.json"
CANDIDATE_BOOK = DAILY_DIR / "book_candidate.txt"
BASE_BOOK = ROOT / "lab" / "big_book.txt"
BAD_EVAL_CP = -120


def _epd_key(fen: str) -> str:
    return " ".join(fen.split()[:4])


def load_book(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    if not path.exists():
        return entries
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split(";")
        if len(parts) >= 2:
            entries[_epd_key(parts[0])] = parts[1].strip()
    return entries


def save_book(entries: dict[str, str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}\t{v}" for k, v in sorted(entries.items())]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def analyze_openings(
    analysis_path: Path = ANALYSIS_FILE,
    base_book_path: Path = BASE_BOOK,
    out_report: Path = OUT_REPORT,
    candidate_book_path: Path = CANDIDATE_BOOK,
) -> dict:
    if not analysis_path.exists():
        report = {"time": time.time(), "bad_lines": [], "early_exits": [], "needs_book_match": False}
        out_report.parent.mkdir(parents=True, exist_ok=True)
        out_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report

    data = json.loads(analysis_path.read_text(encoding="utf-8"))
    book = load_book(base_book_path)
    candidate = dict(book)
    bad_lines = []
    early_exits = []

    for gid, item in sorted(data.get("games", {}).items()):
        if item.get("skipped") or not item.get("fen"):
            continue
        if item.get("reason") != "opening" and item.get("move_no", 99) > 12:
            continue
        if item.get("after_cp", 0) > BAD_EVAL_CP:
            continue

        key = _epd_key(item["fen"])
        best_uci = item.get("best_uci", "")
        played_uci = item.get("played_uci", "")
        if key in book and book[key] == played_uci:
            bad_lines.append(
                {
                    "game_id": gid,
                    "opening": item.get("opening", ""),
                    "move_no": item.get("move_no"),
                    "removed_move": played_uci,
                    "replaced_with": best_uci,
                    "after_cp": item.get("after_cp"),
                }
            )
            if best_uci:
                candidate[key] = best_uci
            else:
                candidate.pop(key, None)
        elif best_uci:
            # Verify move legality before adding as a candidate answer.
            board = chess.Board(item["fen"])
            try:
                mv = chess.Move.from_uci(best_uci)
                if mv in board.legal_moves:
                    early_exits.append(
                        {
                            "game_id": gid,
                            "opening": item.get("opening", ""),
                            "move_no": item.get("move_no"),
                            "added_move": best_uci,
                            "best_san": item.get("best_move", ""),
                            "after_cp": item.get("after_cp"),
                        }
                    )
                    candidate[key] = best_uci
            except ValueError:
                pass

    changed = bool(bad_lines or early_exits)
    if changed and base_book_path.exists():
        save_book(candidate, candidate_book_path)

    report = {
        "time": time.time(),
        "base_book": base_book_path.name,
        "bad_lines": bad_lines,
        "early_exits": early_exits,
        "needs_book_match": changed,
        "candidate_book": str(candidate_book_path) if changed else None,
    }
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    rep = analyze_openings()
    print(
        f"Openings checked: {len(rep['bad_lines'])} bad book lines, "
        f"{len(rep['early_exits'])} early-exit additions, "
        f"needs_book_match={rep['needs_book_match']}."
    )


if __name__ == "__main__":
    main()
