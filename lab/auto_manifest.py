"""Point 7: Automatically generate cloud/results/daily/update_manifest.json on GitHub.

A full update (networks, books, settings ONLY — never arbitrary code) is emitted
ONLY when ALL gates pass:
  1. Fast match won by more than its margin (elo > margin).
  2. Long match won by more than its margin (elo > margin).
  3. Phone-speed match NOT worse (elo >= -margin).
  4. Mistake exam passed (informs only until >= 50 positions; decides at >= 50).

Book-only updates require: book match won + mistake exam passed (or < 50 positions).
"""

import csv
import hashlib
import json
import time
from pathlib import Path

from lab.match import RESULTS

DAILY_DIR = RESULTS / "daily"
MATCHES_CSV = RESULTS / "matches.csv"
EXAM_RESULTS = DAILY_DIR / "exam_results.json"
MANIFEST_FILE = DAILY_DIR / "update_manifest.json"
MIN_EXAM_TO_DECIDE = 50


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_matches(path: Path = MATCHES_CSV) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.reader(fh):
            if len(row) < 6:
                continue
            try:
                elo, margin = float(row[4]), float(row[5])
            except ValueError:
                continue
            out[row[0]] = {"name": row[0], "elo": elo, "margin": margin, "verdict": row[20] if len(row) > 20 else ""}
    return out


def build_manifest(
    matches_path: Path = MATCHES_CSV,
    exam_path: Path = EXAM_RESULTS,
    out_path: Path = MANIFEST_FILE,
) -> dict:
    matches = _load_matches(matches_path)
    exam_all = json.loads(exam_path.read_text(encoding="utf-8")) if exam_path.exists() else {}
    latest_exam = (
        sorted(exam_all.values(), key=lambda r: r.get("time", 0))[-1]
        if exam_all
        else {"passed": True, "decides": False, "total": 0}
    )

    fast = matches.get("Z_final_2026-12-31-v7")
    long_m = matches.get("Z_long_v7_vs_v6_3000") or matches.get("Z_long_2026-12-31-v7")
    phone = matches.get("Z_phone_v7_vs_v6_2000")

    fast_won = bool(fast and fast["elo"] > fast["margin"])
    long_won = bool(long_m and long_m["elo"] > long_m["margin"])
    phone_ok = bool(phone and phone["elo"] >= -phone["margin"])
    exam_ok = bool(latest_exam.get("passed", True)) or not latest_exam.get("decides", False)

    ready = fast_won and long_won and phone_ok and exam_ok
    manifest = {
        "updated": time.time(),
        "kind": "full" if ready else "none",
        "version": "7" if ready else None,
        "scope": "networks_books_settings_only",
        "exam": {
            "passed": bool(latest_exam.get("passed", True)),
            "decides": bool(latest_exam.get("total", 0) >= MIN_EXAM_TO_DECIDE),
            "total": int(latest_exam.get("total", 0)),
        },
        "fast_match": {"name": fast["name"] if fast else None, "won": fast_won, "elo": fast["elo"] if fast else None, "margin": fast["margin"] if fast else None},
        "long_match": {"name": long_m["name"] if long_m else None, "won": long_won, "elo": long_m["elo"] if long_m else None, "margin": long_m["margin"] if long_m else None},
        "phone_match": {"name": phone["name"] if phone else None, "not_worse": phone_ok, "elo": phone["elo"] if phone else None, "margin": phone["margin"] if phone else None},
        "files": [],
    }
    if not ready:
        manifest["note"] = "Waiting for version 7 to pass fast + long (3000, 60+0.6) + phone-speed (not worse) + exam."

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    m = build_manifest()
    print(json.dumps(m, indent=2))


if __name__ == "__main__":
    main()
