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


def our_moves(line: str) -> dict[str, str]:
    """Our move in every position of one book line: "white Nf3 Nc6 d4 ..."."""
    side, *words = line.split()
    board, out = chess.Board(), {}
    for word in words:
        move = board.parse_san(word)
        if board.turn == (side == "white"):
            out[board.epd()] = move.uci()
        board.push(move)
    return out


def load_book(path: Path) -> list[str]:
    """The lines of a book as the engine reads it: our side and the moves."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [x for x in lines if x.split()[:1] in (["white"], ["black"])]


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
    book = [(line, our_moves(line)) for line in load_book(base_book_path)]
    bad_lines, early_exits, added = [], [], []

    for item in data.get("mistakes", []):
        if item.get("reason") != "opening" or item.get("after_cp", 0) > BAD_EVAL_CP:
            continue
        board, side = chess.Board(item["fen"]), item.get("us", "white")
        played, best = item.get("played_uci", ""), item.get("best_uci", "")
        if not best or chess.Move.from_uci(best) not in board.legal_moves:
            continue
        entry = {
            "game_id": item.get("id"),
            "opening": item.get("opening", ""),
            "move_no": item.get("move_no"),
            "better": item.get("best_move", ""),
            "after_cp": item.get("after_cp"),
        }
        kept = [(x, m) for x, m in book if not (x.startswith(side) and m.get(board.epd()) == played)]
        if len(kept) < len(book):
            bad_lines.append(entry | {"removed_move": played, "lines_removed": len(book) - len(kept)})
            book = kept
        else:
            early_exits.append(entry | {"added_move": best})
        if item.get("line"):  # how the position was reached; older entries do not have it
            added.append(f"{side} {item['line']} {item['best_move'].rstrip('!?')}")

    changed = bool(bad_lines or added)
    if changed and base_book_path.exists():
        lines = list(dict.fromkeys([x for x, _ in book] + added))
        candidate_book_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = {
        "time": time.time(),
        "base_book": base_book_path.name,
        "bad_lines": bad_lines,
        "early_exits": early_exits,
        "needs_book_match": changed,
        "candidate_book": candidate_book_path.name if changed else None,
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
