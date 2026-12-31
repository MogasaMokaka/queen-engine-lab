"""Phase 3: Growing mistake exam saved forever, run at normal and phone speed.

Every analyzed mistake position is appended (never deleted) to
cloud/results/daily/mistake_exam.jsonl. Every candidate version must take it
at both normal speed and phone speed; a version that does clearly worse than
the live version is never accepted.
"""

import json
import sys
import time
from pathlib import Path

import chess
import chess.engine

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
EXAM_FILE = DAILY_DIR / "mistake_exam.jsonl"
EXAM_RESULTS = DAILY_DIR / "exam_results.json"

NORMAL_NODES = 20_000
PHONE_NODES = 8_000  # ~1/2.5 of normal speed (Samsung A04 ratio)
ALLOWED_DROP = 1  # cannot miss more than 1 extra mistake compared to live


def sync_exam(analysis_path: Path = ANALYSIS_FILE, exam_path: Path = EXAM_FILE) -> int:
    """Appends new mistake positions forever. Never deletes existing rows."""
    if not analysis_path.exists():
        return 0
    data = json.loads(analysis_path.read_text(encoding="utf-8"))
    existing: set[tuple[str, str]] = set()
    if exam_path.exists():
        for line in exam_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            existing.add((row.get("id", ""), row.get("fen", "")))

    added = 0
    exam_path.parent.mkdir(parents=True, exist_ok=True)
    with exam_path.open("a", encoding="utf-8") as fh:
        for gid, item in sorted(data.get("games", {}).items()):
            if item.get("skipped") or not item.get("fen"):
                continue
            key = (gid, item["fen"])
            if key in existing:
                continue
            row = {
                "id": gid,
                "fen": item["fen"],
                "played_uci": item.get("played_uci", ""),
                "played": item.get("played", ""),
                "best_uci": item.get("best_uci", ""),
                "best_move": item.get("best_move", ""),
                "reason": item.get("reason", "bad plan"),
                "move_no": item.get("move_no", 0),
                "drop_cp": item.get("drop_cp", 0),
                "day_eat": item.get("day_eat", ""),
            }
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            existing.add(key)
            added += 1
    return added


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
    """Runs the exam on an engine. Counts avoided mistakes (did NOT replay the blunder)."""
    rows = load_exam(exam_path)
    if not rows:
        return {"avoided": 0, "matched_best": 0, "total": 0, "pct": 0, "nodes": nodes, "details": []}

    avoided = 0
    matched_best = 0
    details = []
    with chess.engine.SimpleEngine.popen_uci(engine_cmd) as eng:
        cfg = {"Threads": 1, "Hash": 64}
        if network:
            cfg["Network File"] = network
        if options:
            cfg.update(options)
        for k, v in cfg.items():
            try:
                eng.configure({k: v})
            except Exception:
                pass
        for r in rows:
            board = chess.Board(r["fen"])
            res = eng.play(board, chess.engine.Limit(nodes=nodes))
            chosen = res.move.uci() if res.move else ""
            bad = r.get("played_uci", "")
            best = r.get("best_uci", "")
            is_best = bool(best and chosen == best)
            is_avoided = bool(chosen and chosen != bad)
            if is_best:
                matched_best += 1
            if is_avoided:
                avoided += 1
            details.append(
                {
                    "id": r["id"],
                    "reason": r["reason"],
                    "chosen": chosen,
                    "bad": bad,
                    "best": best,
                    "avoided": is_avoided,
                    "best_hit": is_best,
                }
            )

    total = len(rows)
    return {
        "avoided": avoided,
        "matched_best": matched_best,
        "total": total,
        "pct": round(100 * avoided / total),
        "nodes": nodes,
        "details": details,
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

    passed = True
    if live_baseline:
        ln = live_baseline.get("normal", {}).get("avoided", 0)
        lp = live_baseline.get("phone", {}).get("avoided", 0)
        if normal["avoided"] < ln - ALLOWED_DROP or phone["avoided"] < lp - ALLOWED_DROP:
            passed = False

    record = {
        "label": label,
        "time": time.time(),
        "normal": {k: v for k, v in normal.items() if k != "details"},
        "phone": {k: v for k, v in phone.items() if k != "details"},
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
        added = sync_exam()
        print(f"Mistake exam synced: +{added} new positions ({len(load_exam())} total).")
    elif cmd == "run":
        label = sys.argv[2]
        engine = sys.argv[3]
        net = sys.argv[4] if len(sys.argv) > 4 else None
        rec = check_candidate(label, engine, net)
        print(json.dumps(rec, indent=2))
    else:
        raise SystemExit(f"Unknown command: {cmd}")


if __name__ == "__main__":
    main()
