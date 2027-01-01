"""Phase 3: Growing mistake exam (up to 200 positions), run at normal and phone speed.

Rules:
  - Excludes technical/timeout losses (UsnRF2kt, 0hBd99YU, reason == 'clock').
  - Excludes bogus mistakes where played_uci == best_uci or drop_cp < 60.
  - Also seeds older real mistakes from cloud/results/losses.json so the exam grows
    quickly toward 200 positions.
  - Until there are >= 50 positions, the exam ONLY INFORMS (`decides = False`)
    and does not block promotions. Once >= 50 positions, `decides = True`.
"""

import contextlib
import json
import sys
import time
from pathlib import Path

import chess
import chess.engine

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
LEGACY_LOSSES = RESULTS / "losses.json"
EXAM_FILE = DAILY_DIR / "mistake_exam.jsonl"
EXAM_RESULTS = DAILY_DIR / "exam_results.json"

MAX_EXAM = 200
MIN_TO_DECIDE = 50
MIN_DROP_CP = 60
EXCLUDED_IDS = {"UsnRF2kt", "0hBd99YU", "kMnafyA5"}

NORMAL_NODES = 20_000
PHONE_NODES = 8_000
ALLOWED_DROP = 1


def _valid_mistake(m: dict) -> bool:
    if m.get("id") in EXCLUDED_IDS:
        return False
    if m.get("reason") in {"clock", "timeout/connection"}:
        return False
    if not m.get("fen") or not m.get("played_uci") or not m.get("best_uci"):
        return False
    if m["played_uci"] == m["best_uci"]:
        return False
    return abs(int(m.get("drop_cp", 0))) >= MIN_DROP_CP


def _legacy_from_losses_json(path: Path = LEGACY_LOSSES) -> list[dict]:
    """Converts older Stockfish-checked Lichess losses from cloud/results/losses.json."""
    out = []
    if not path.exists():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return out
    for gid, item in sorted(raw.items()):
        if not isinstance(item, dict) or gid in EXCLUDED_IDS:
            continue
        candidates = []
        if isinstance(item.get("worst"), dict):
            candidates.append(item["worst"])
        candidates.extend(x for x in (item.get("others") or []) if isinstance(x, dict))
        for c in candidates:
            fen = c.get("fen", "")
            played_uci = c.get("uci", "")
            best_san = c.get("best_move", "")
            if not fen or not played_uci or not best_san:
                continue
            try:
                board = chess.Board(fen)
                best_uci = board.parse_san(best_san).uci()
            except Exception:
                continue
            before_cp = int(c.get("before", 0))
            after_cp = int(c.get("after", 0))
            drop_cp = before_cp - after_cp
            row = {
                "id": gid,
                "fen": fen,
                "played_uci": played_uci,
                "played": c.get("played", ""),
                "best_uci": best_uci,
                "best_move": best_san,
                "reason": "opening"
                if int(c.get("move", 99)) <= 12
                else (
                    "endgame" if len(board.piece_map()) <= 12 else "tactics" if drop_cp >= 180 else "bad plan"
                ),
                "move_no": int(c.get("move", 0)),
                "drop_cp": drop_cp,
                "day_eat": "older",
            }
            if _valid_mistake(row):
                out.append(row)
    return out


def sync_exam(
    analysis_path: Path = ANALYSIS_FILE,
    exam_path: Path = EXAM_FILE,
    legacy_path: Path = LEGACY_LOSSES,
) -> int:
    """Rebuilds cleanly without technical/bogus mistakes, keeps all valid positions up to MAX_EXAM."""
    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(row: dict) -> bool:
        if len(kept) >= MAX_EXAM or not _valid_mistake(row):
            return False
        key = (row["id"], row["fen"])
        if key in seen:
            return False
        seen.add(key)
        kept.append(row)
        return True

    # Keep existing valid entries first (additive, never lose valid older mistakes).
    before = 0
    if exam_path.exists():
        for line in exam_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            before += 1
            add(json.loads(line))

    # Add newly analyzed real chess mistakes.
    if analysis_path.exists():
        data = json.loads(analysis_path.read_text(encoding="utf-8"))
        for m in data.get("mistakes", []):
            add(
                {
                    "id": m.get("id", ""),
                    "fen": m.get("fen", ""),
                    "played_uci": m.get("played_uci", ""),
                    "played": m.get("played", ""),
                    "best_uci": m.get("best_uci", ""),
                    "best_move": m.get("best_move", ""),
                    "reason": m.get("reason", "bad plan"),
                    "move_no": m.get("move_no", 0),
                    "drop_cp": m.get("drop_cp", 0),
                    "day_eat": m.get("day_eat", ""),
                }
            )

    # Seed older verified mistakes from cloud/results/losses.json up to MAX_EXAM.
    for row in _legacy_from_losses_json(legacy_path):
        add(row)

    exam_path.parent.mkdir(parents=True, exist_ok=True)
    exam_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept),
        encoding="utf-8",
    )
    return len(kept) - before


def load_exam(exam_path: Path = EXAM_FILE) -> list[dict]:
    if not exam_path.exists():
        return []
    return [json.loads(x) for x in exam_path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_exam(
    engine_cmd: str,
    network: str | None = None,
    options: dict | None = None,
    nodes: int = NORMAL_NODES,
    exam_path: Path = EXAM_FILE,
) -> dict:
    rows = load_exam(exam_path)
    total = len(rows)
    if not total:
        return {"avoided": 0, "matched_best": 0, "total": 0, "pct": 0, "nodes": nodes, "decides": False}

    avoided = 0
    matched_best = 0
    with chess.engine.SimpleEngine.popen_uci(engine_cmd) as eng:
        cfg = {"Threads": 1, "Hash": 64}
        if network:
            cfg["Network File"] = network
        if options:
            cfg.update(options)
        for k, v in cfg.items():
            with contextlib.suppress(Exception):
                eng.configure({k: v})
        for r in rows:
            board = chess.Board(r["fen"])
            res = eng.play(board, chess.engine.Limit(nodes=nodes))
            chosen = res.move.uci() if res.move else ""
            if r.get("best_uci") and chosen == r["best_uci"]:
                matched_best += 1
            if chosen and chosen != r.get("played_uci", ""):
                avoided += 1

    return {
        "avoided": avoided,
        "matched_best": matched_best,
        "total": total,
        "pct": round(100 * avoided / total),
        "nodes": nodes,
        "decides": total >= MIN_TO_DECIDE,
    }


def check_candidate(
    label: str,
    engine_cmd: str,
    network: str | None = None,
    options: dict | None = None,
    live_baseline: dict | None = None,
    exam_path: Path = EXAM_FILE,
    results_path: Path = EXAM_RESULTS,
) -> dict:
    normal = run_exam(engine_cmd, network, options, nodes=NORMAL_NODES, exam_path=exam_path)
    phone = run_exam(engine_cmd, network, options, nodes=PHONE_NODES, exam_path=exam_path)
    total = normal["total"]
    decides = total >= MIN_TO_DECIDE

    passed = True
    if decides and live_baseline:
        ln = live_baseline.get("normal", {}).get("avoided", 0)
        lp = live_baseline.get("phone", {}).get("avoided", 0)
        if normal["avoided"] < ln - ALLOWED_DROP or phone["avoided"] < lp - ALLOWED_DROP:
            passed = False

    record = {
        "label": label,
        "time": time.time(),
        "total": total,
        "decides": decides,
        "normal": normal,
        "phone": phone,
        "passed": passed,
    }
    saved = {}
    if results_path.exists():
        saved = json.loads(results_path.read_text(encoding="utf-8"))
    saved[label] = record
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    return record


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd == "sync":
        delta = sync_exam()
        total = len(load_exam())
        print(
            f"Mistake exam synced: {delta:+d} ({total} total, max {MAX_EXAM}, "
            f"decides={'YES' if total >= MIN_TO_DECIDE else f'NO — informs only until {MIN_TO_DECIDE}'})"
        )
    elif cmd == "run":
        label = sys.argv[2]
        engine = sys.argv[3]
        net = sys.argv[4] if len(sys.argv) > 4 else None
        print(json.dumps(check_candidate(label, engine, net), indent=2))
    else:
        raise SystemExit(f"Unknown command: {cmd}")


if __name__ == "__main__":
    main()
