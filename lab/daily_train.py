"""Phase 6: Build mixed training data manifest (mistakes + similar + main data).

Never trains on our mistakes alone (which causes catastrophic forgetting).
Caps mistake + similar positions at <= 15% of the mix, keeping >= 85% main
Leela dataset. Also records the required promotion chain:
  train -> convert -> mistake_exam -> fast_match -> long_match (if fast wins).
"""

import json
import time
from pathlib import Path

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
EXAM_FILE = DAILY_DIR / "mistake_exam.jsonl"
OUT_MANIFEST = DAILY_DIR / "train_mix.json"
MAX_MISTAKE_SHARE = 0.15


def build_mix(exam_path: Path = EXAM_FILE, out_path: Path = OUT_MANIFEST) -> dict:
    mistakes = []
    if exam_path.exists():
        for line in exam_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                mistakes.append(
                    {
                        "id": row.get("id", ""),
                        "fen": row.get("fen", ""),
                        "reason": row.get("reason", ""),
                        "best_uci": row.get("best_uci", ""),
                    }
                )

    worst_files = sorted(str(p.name) for p in (RESULTS / "network").glob("worst-*.txt.gz"))
    manifest = {
        "time": time.time(),
        "mistake_positions": len(mistakes),
        "similar_pools": worst_files,
        "main_data_share": round(1.0 - MAX_MISTAKE_SHARE, 2),
        "mistake_and_similar_share": MAX_MISTAKE_SHARE,
        "never_train_alone": True,
        "recipe": {
            "base": "leela-21-1024-25.nn (on8p25)",
            "power": 2.5,
            "width": 1024,
            "result_weight": 0.25,
            "scale": 300,
        },
        "chain": ["train_kaggle_free", "convert", "mistake_exam", "fast_match", "long_match"],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    m = build_mix()
    print(
        f"Training mix ready: {m['mistake_positions']} mistakes + "
        f"{len(m['similar_pools'])} similar pools "
        f"({int(m['mistake_and_similar_share'] * 100)}% mistakes/similar, "
        f"{int(m['main_data_share'] * 100)}% main data)."
    )


if __name__ == "__main__":
    main()
