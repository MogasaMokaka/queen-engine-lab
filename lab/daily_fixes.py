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

from lab import auto_manifest
from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"
OUT_FILE = DAILY_DIR / "play_fixes.json"
QUEUED_FILE = DAILY_DIR / "queued_tests.json"

MIN_REPEATS = 2

# The reason of a mistake and the test of lab/auto_manifest.py's list that could help against it. It is then
# played first. An opening has no test here: one changed line cannot be measured in general games, so the
# candidate book (lab/daily_openings.py) is only written down.
FIXES = {
    "king safety": "T_auto_lmr_base_80",
    "tactics": "T_auto_futility_wide",
    "endgame": "T_auto_net_full_endgame",
    "bad plan": "T_auto_see_quiet_62",
}


def plan_fixes(
    analysis_path: Path = ANALYSIS_FILE,
    out_path: Path = OUT_FILE,
    queued_path: Path = QUEUED_FILE,
    candidates_path: Path = auto_manifest.CANDIDATES_FILE,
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
        spec = auto_manifest.catalog_spec(FIXES.get(reason, ""), candidates_path)
        if n >= MIN_REPEATS and spec:
            spec |= {"reason": reason, "count": n}
            # "job_hint": the morning report on the phone reads it, and stops without it.
            proposed.append({**spec, "job_hint": spec["title"]})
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
