"""Phase 5: Choose systematic play fixes when the same mistake reason repeats.

Never writes a special rule for a single game. Only proposes a testable change
in settings, search, or training when a mistake category repeats (>= 2 games).
"""

import json
import time
from collections import Counter
from pathlib import Path

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
OUT_FILE = DAILY_DIR / "play_fixes.json"

MIN_REPEATS = 2

# Systematic candidate test per repeating reason (one change per test).
FIX_CATALOG = {
    "clock": {
        "area": "settings/clock",
        "action": "Retest clock reserve / CLOCK_BY_WORK=1 at live phone speed.",
        "job_hint": "S_phone_clock_by_work",
    },
    "opening": {
        "area": "book",
        "action": "Run match for candidate book (lab/daily_openings.py) before /update.",
        "job_hint": "B_daily_book_candidate",
    },
    "endgame": {
        "area": "search/training",
        "action": "Add endgame mistakes to training mix and test KING_PAWNS / RUNNER / TRADE_EXTENSION.",
        "job_hint": "S_endgame_mix",
    },
    "king safety": {
        "area": "eval/training",
        "action": "Include king-danger mistakes + similar positions in mixed Kaggle training data.",
        "job_hint": "T_king_safety_mix",
    },
    "tactics": {
        "area": "training/search",
        "action": "Prioritize POWER 2.5 loss with tactical mistakes mixed into main Leela data.",
        "job_hint": "T_tactics_p25_mix",
    },
    "bad plan": {
        "area": "training",
        "action": "Mix middlegame positional mistakes with main Leela dataset (never alone).",
        "job_hint": "T_positional_mix",
    },
}


def plan_fixes(analysis_path: Path = ANALYSIS_FILE, out_path: Path = OUT_FILE) -> dict:
    counts: Counter[str] = Counter()
    if analysis_path.exists():
        data = json.loads(analysis_path.read_text(encoding="utf-8"))
        for item in data.get("games", {}).values():
            if item.get("skipped") or not item.get("reason"):
                continue
            counts[item["reason"]] += 1

    proposed = []
    for reason, n in counts.most_common():
        if n >= MIN_REPEATS and reason in FIX_CATALOG:
            spec = FIX_CATALOG[reason]
            proposed.append(
                {
                    "reason": reason,
                    "count": n,
                    "area": spec["area"],
                    "action": spec["action"],
                    "job_hint": spec["job_hint"],
                }
            )

    report = {
        "time": time.time(),
        "counts": dict(counts),
        "min_repeats": MIN_REPEATS,
        "proposed": proposed,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    rep = plan_fixes()
    print(f"Reason counts: {rep['counts']} | Systematic fixes proposed: {len(rep['proposed'])}")
    for p in rep["proposed"]:
        print(f"  [{p['reason']} x{p['count']}] {p['area']}: {p['action']}")


if __name__ == "__main__":
    main()
