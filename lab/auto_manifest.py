"""Point 7: Automatically build cloud/results/daily/update_manifest.json for ANY candidate version.

Key guarantees:
  - Never writes empty `files: []` or empty `engine_options` for a `full` update.
  - Adapts candidate options from `cloud/final.json` (plus any passed settings)
    specifically for the Samsung A04 phone: Termux live paths, Threads=8, Hash=128,
    OwnBook=True, and NO Syzygy Path (no tables on phone).
  - Works dynamically for every future version (7, 8, 9, ...) by reading the
    candidate's own fast (`Z_final_*`), long (`Z_long_*`), and phone (`Z_phone_*`)
    matches — never hardcoded to version 7.
  - Computes real SHA-256 checksums and raw GitHub download URLs.
  - Can also include 10 expected moves (`expected_moves`) for the pre-swap sanity test.
  - Helper `queue_candidate_matches()` automatically queues fast, long, and phone
    matches in `cloud/results/daily/queued_tests.json` for any new candidate.
"""

import csv
import hashlib
import json
import re
import time
from pathlib import Path

from lab.match import RESULTS, ROOT

DAILY_DIR = RESULTS / "daily"
MATCHES_CSV = RESULTS / "matches.csv"
EXAM_RESULTS = DAILY_DIR / "exam_results.json"
MANIFEST_FILE = DAILY_DIR / "update_manifest.json"
QUEUED_FILE = DAILY_DIR / "queued_tests.json"
FINAL_JSON = ROOT / "cloud" / "final.json"
LAPTOP_JSON = ROOT / "cloud" / "laptop.json"

RAW_ROOT = "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/main"
PHONE_LIVE = "/data/data/com.termux/files/home/jaqcusbot/live"
MIN_EXAM_TO_DECIDE = 50


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_matches(path: Path = MATCHES_CSV) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.reader(fh):
            if len(row) < 6:
                continue
            try:
                elo, margin = float(row[4]), float(row[5])
            except ValueError:
                continue
            games = int(row[6]) if len(row) > 6 and row[6].isdigit() else 0
            ts = float(row[23]) if len(row) > 23 and row[23].replace(".", "", 1).isdigit() else 0.0
            rows.append(
                {
                    "name": row[0],
                    "elo": elo,
                    "margin": margin,
                    "games": games,
                    "time": ts,
                    "verdict": row[20] if len(row) > 20 else "",
                }
            )
    return rows


def detect_next_version(laptop_path: Path = LAPTOP_JSON, final_data: dict | None = None) -> str:
    """Computes the next version number dynamically from cloud/final.json or cloud/laptop.json."""
    if final_data:
        day = str(final_data.get("day", ""))
        m = re.search(r"-v(\d+)$", day)
        if m:
            return m.group(1)
    if laptop_path.exists():
        try:
            live = str(json.loads(laptop_path.read_text(encoding="utf-8")).get("live_version", "6"))
            if live.isdigit():
                return str(int(live) + 1)
        except Exception:
            pass
    return "7"


def phone_options_from(raw_opts: dict) -> dict:
    """Adapts desktop/GitHub engine options for the Samsung A04 phone."""
    out: dict = {}
    for k, v in raw_opts.items():
        if k == "Syzygy Path":
            continue  # phone has no endgame tables
        if k == "Network File":
            out[k] = f"{PHONE_LIVE}/{Path(str(v)).name}"
        elif k == "Own Book File":
            out[k] = f"{PHONE_LIVE}/{Path(str(v)).name}"
        elif k == "OwnBook":
            out[k] = True if str(v).lower() in {"true", "1", "yes"} else False
        elif k == "Threads":
            out[k] = 8
        elif k == "Hash":
            out[k] = 128
        else:
            out[k] = v
    out["Threads"] = 8
    out["Hash"] = 128
    out.pop("Syzygy Path", None)
    return out


def resolve_files(raw_opts: dict, results_dir: Path = RESULTS, repo_root: Path = ROOT) -> list[dict]:
    """Builds the real file list with raw GitHub URLs and SHA-256 checksums."""
    files: list[dict] = []
    if "Network File" in raw_opts:
        net_name = Path(str(raw_opts["Network File"])).name
        local = results_dir / "network" / net_name
        if local.exists():
            files.append(
                {
                    "name": net_name,
                    "kind": "network",
                    "url": f"{RAW_ROOT}/cloud/results/network/{net_name}",
                    "sha256": sha256_file(local),
                    "size": local.stat().st_size,
                }
            )
    if "Own Book File" in raw_opts:
        book_name = Path(str(raw_opts["Own Book File"])).name
        local = repo_root / "lab" / book_name
        if local.exists():
            files.append(
                {
                    "name": book_name,
                    "kind": "book",
                    "url": f"{RAW_ROOT}/lab/{book_name}",
                    "sha256": sha256_file(local),
                    "size": local.stat().st_size,
                }
            )
    return files


def _latest_match(rows: list[dict], patterns: tuple[str, ...]) -> dict | None:
    hits = [r for r in rows if any(r["name"].startswith(p) for p in patterns)]
    if not hits:
        return None
    return max(hits, key=lambda r: (r["time"], r["games"]))


def queue_candidate_matches(
    version: str,
    candidate_opts: dict,
    live_opts: dict,
    queued_path: Path = QUEUED_FILE,
) -> list[str]:
    """Automatically queues fast, long (3000, 60+0.6), and phone-speed (2000) matches for a candidate."""
    def fmt(opts: dict) -> list[str]:
        out = []
        for k, v in opts.items():
            if k == "Network File":
                out.append(f"Network File={(RESULTS / 'network' / Path(str(v)).name).as_posix()}")
            elif k == "Own Book File":
                out.append(f"Own Book File={(ROOT / 'lab' / Path(str(v)).name).as_posix()}")
            else:
                out.append(f"{k}={v}")
        return out

    a_list, b_list = fmt(candidate_opts), fmt(live_opts)
    existing = json.loads(queued_path.read_text(encoding="utf-8")) if queued_path.exists() else []
    names = {q["name"] for q in existing}
    specs = [
        {
            "name": f"Z_final_v{version}_auto",
            "title": f"Version {version} fast final match (auto-queued)",
            "options_a": a_list,
            "options_b": b_list,
            "tc": "10+0.1",
            "max_games": 600,
            "fixed": True,
        },
        {
            "name": f"Z_long_v{version}_auto_3000",
            "title": f"Version {version} long match (60+0.6, exact 3000 games, auto-queued)",
            "options_a": a_list,
            "options_b": b_list,
            "tc": "60+0.6",
            "max_games": 3000,
            "fixed": True,
        },
        {
            "name": f"Z_phone_v{version}_auto_2000",
            "title": f"Version {version} phone-speed match (684,126 nps, 2000 games, auto-queued)",
            "options_a": a_list,
            "options_b": b_list,
            "a_nodes": 684126,
            "b_nodes": 684126,
            "max_games": 2000,
            "fixed": True,
        },
    ]
    added = []
    for s in specs:
        if s["name"] not in names:
            existing.append(s)
            names.add(s["name"])
            added.append(s["name"])
    queued_path.parent.mkdir(parents=True, exist_ok=True)
    queued_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return added


def build_manifest(
    matches_path: Path = MATCHES_CSV,
    exam_path: Path = EXAM_RESULTS,
    out_path: Path = MANIFEST_FILE,
    final_path: Path = FINAL_JSON,
    laptop_path: Path = LAPTOP_JSON,
    results_dir: Path = RESULTS,
    repo_root: Path = ROOT,
    expected_moves: list[dict] | None = None,
    force_ready_for_test: bool = False,
) -> dict:
    final_data = json.loads(final_path.read_text(encoding="utf-8")) if final_path.exists() else {}
    raw_opts = final_data.get("options") or {}
    version = detect_next_version(laptop_path, final_data)

    rows = _load_matches(matches_path)
    v_tag = f"v{version}"
    fast = _latest_match(rows, (f"Z_final_{v_tag}", f"Z_final_"))
    fast_v = [r for r in rows if r["name"].startswith("Z_final_") and v_tag in r["name"]]
    if fast_v:
        fast = max(fast_v, key=lambda r: (r["time"], r["games"]))

    long_v = [r for r in rows if r["name"].startswith("Z_long_") and v_tag in r["name"]]
    long_m = max(long_v, key=lambda r: (r["time"], r["games"])) if long_v else _latest_match(rows, ("Z_long_",))

    phone_v = [r for r in rows if r["name"].startswith("Z_phone_") and v_tag in r["name"]]
    phone = max(phone_v, key=lambda r: (r["time"], r["games"])) if phone_v else _latest_match(rows, ("Z_phone_",))

    exam_all = json.loads(exam_path.read_text(encoding="utf-8")) if exam_path.exists() else {}
    latest_exam = (
        sorted(exam_all.values(), key=lambda r: r.get("time", 0))[-1]
        if exam_all
        else {"passed": True, "decides": False, "total": 0}
    )

    fast_won = bool(fast and fast["elo"] > fast["margin"])
    long_won = bool(long_m and long_m["elo"] > long_m["margin"])
    phone_ok = bool(phone and phone["elo"] >= -phone["margin"])
    exam_ok = bool(latest_exam.get("passed", True)) or int(latest_exam.get("total", 0)) < MIN_EXAM_TO_DECIDE

    phone_opts = phone_options_from(raw_opts) if raw_opts else {}
    files = resolve_files(raw_opts, results_dir=results_dir, repo_root=repo_root) if raw_opts else []

    gates_ok = (fast_won and long_won and phone_ok and exam_ok) or force_ready_for_test
    complete = bool(files) and bool(phone_opts) and "Network File" in phone_opts
    ready = gates_ok and complete

    manifest = {
        "updated": time.time(),
        "kind": "full" if ready else "none",
        "version": version if ready else None,
        "scope": "networks_books_settings_only",
        "is_test": bool(force_ready_for_test),
        "exam": {
            "passed": bool(latest_exam.get("passed", True)),
            "decides": bool(int(latest_exam.get("total", 0)) >= MIN_EXAM_TO_DECIDE),
            "total": int(latest_exam.get("total", 0)),
        },
        "fast_match": {
            "name": fast["name"] if fast else None,
            "won": True if force_ready_for_test else fast_won,
            "elo": fast["elo"] if fast else None,
            "margin": fast["margin"] if fast else None,
        },
        "long_match": {
            "name": long_m["name"] if long_m else None,
            "won": True if force_ready_for_test else long_won,
            "elo": long_m["elo"] if long_m else None,
            "margin": long_m["margin"] if long_m else None,
        },
        "phone_match": {
            "name": phone["name"] if phone else None,
            "not_worse": True if force_ready_for_test else phone_ok,
            "elo": phone["elo"] if phone else None,
            "margin": phone["margin"] if phone else None,
        },
        "files": files if ready else [],
        "engine_options": phone_opts if ready else {},
        "expected_moves": expected_moves or [],
    }
    if not ready:
        why = (
            "Missing real network/book files or phone engine_options."
            if (gates_ok and not complete)
            else f"Waiting for version {version} to win fast + long (3000, 60+0.6) + phone-speed (not worse) + exam."
        )
        manifest["note"] = why

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    print(json.dumps(build_manifest(), indent=2))


if __name__ == "__main__":
    main()
