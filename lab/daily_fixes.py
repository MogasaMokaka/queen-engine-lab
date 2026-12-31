"""Phase 5: When a mistake reason repeats, create and queue a REAL test job.

Reads analysis.json (real chess mistakes only, never technical losses) and
writes concrete runnable test specifications into
`cloud/results/daily/queued_tests.json`, which `lab/jobs.py` loads directly
into `JOBS` so the GitHub test queue actually plays them automatically.
"""

import json
import time
from collections import Counter
from pathlib import Path

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
OUT_FILE = DAILY_DIR / "play_fixes.json"
QUEUED_FILE = DAILY_DIR / "queued_tests.json"

MIN_REPEATS = 2

# Real runnable SPRT/tuning tests (never empty placeholder names!).
REAL_FIX_JOBS = {
    "king safety": {
        "name": "T_king_safety_mix",
        "title": "King safety: stronger king danger weights (from repeating mistakes)",
        "options_a": ["P KING_DANGER=110", "P KING_THREATS=110", "P KING_ATTACKER=28"],
        "options_b": ["P KING_DANGER=90", "P KING_THREATS=90", "P KING_ATTACKER=23"],
        "tc": "10+0.1",
        "max_games": 1080,
    },
    "bad plan": {
        "name": "T_positional_mix",
        "title": "Positional plan: lower futility & RFP aggressiveness (from repeating mistakes)",
        "options_a": ["P RFP_MARGIN=50", "P FUTILITY_BASE=95", "P FUTILITY_STEP=75"],
        "options_b": ["P RFP_MARGIN=39", "P FUTILITY_BASE=81", "P FUTILITY_STEP=65"],
        "tc": "10+0.1",
        "max_games": 1080,
    },
    "tactics": {
        "name": "T_tactics_depth",
        "title": "Tactics: check extension & deeper singular check (from repeating mistakes)",
        "options_a": ["P SINGULAR=1", "P CHECK_EXTENSION=1", "P ASPIRATION=12"],
        "options_b": ["P SINGULAR=1", "P CHECK_EXTENSION=0", "P ASPIRATION=10"],
        "tc": "10+0.1",
        "max_games": 1080,
    },
    "endgame": {
        "name": "T_endgame_mix",
        "title": "Endgame: active king & runner pawns (from repeating mistakes)",
        "options_a": ["P KING_PAWNS=1", "P RUNNER=1"],
        "options_b": ["P KING_PAWNS=0", "P RUNNER=0"],
        "tc": "10+0.1",
        "max_games": 1080,
    },
    "opening": {
        "name": "B_daily_book_candidate",
        "title": "Opening fix: candidate book from daily analysis",
        "options_a": ["OwnBook=true", "Own Book File=cloud/results/daily/book_candidate.txt"],
        "options_b": ["OwnBook=true", "Own Book File=lab/wide_book.txt"],
        "tc": "10+0.1",
        "max_games": 1080,
    },
}


def plan_fixes(
    analysis_path: Path = ANALYSIS_FILE,
    out_path: Path = OUT_FILE,
    queued_path: Path = QUEUED_FILE,
) -> dict:
    counts: Counter[str] = Counter()
    if analysis_path.exists():
        data = json.loads(analysis_path.read_text(encoding="utf-8"))
        for m in data.get("mistakes", []):
            reason = m.get("reason", "")
            if reason and reason not in {"clock", "timeout/connection"}:
                counts[reason] += 1

    existing_queued: list[dict] = []
    if queued_path.exists():
        existing_queued = json.loads(queued_path.read_text(encoding="utf-8"))
    existing_names = {q["name"] for q in existing_queued}

    proposed = []
    newly_queued = []
    for reason, n in counts.most_common():
        if n >= MIN_REPEATS and reason in REAL_FIX_JOBS:
            spec = dict(REAL_FIX_JOBS[reason])
            spec["reason"] = reason
            spec["count"] = n
            proposed.append(spec)
            if spec["name"] not in existing_names:
                existing_queued.append(spec)
                existing_names.add(spec["name"])
                newly_queued.append(spec["name"])

    queued_path.parent.mkdir(parents=True, exist_ok=True)
    queued_path.write_text(json.dumps(existing_queued, indent=2) + "\n", encoding="utf-8")

    report = {
        "time": time.time(),
        "counts": dict(counts),
        "min_repeats": MIN_REPEATS,
        "proposed": proposed,
        "newly_queued": newly_queued,
        "total_queued": len(existing_queued),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    rep = plan_fixes()
    print(
        f"Reason counts: {rep['counts']} | Real tests queued: {rep['total_queued']} "
        f"(+{len(rep['newly_queued'])} new: {rep['newly_queued']})"
    )


if __name__ == "__main__":
    main()
