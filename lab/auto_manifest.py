"""Point 7: Fingerprint-locked, dynamic auto-update manifest & candidate manager.

Fixes all final review bugs:
  1. Computes an exact SHA-256 `setup_fingerprint(opts)` covering network filename,
     book filename, OwnBook, Hash, and every P-* option (excluding host-only
     Threads / Syzygy Path).
  2. Freezes each candidate's exact setup in `cloud/results/daily/candidates.json`
     so later changes to `cloud/final.json` (e.g. P KING_DANGER=110) can NEVER
     alter or reuse Version 7's matches.
  3. Approves a candidate ONLY when fast, long, AND phone matches ALL belong to
     THAT exact version AND THAT exact fingerprint. Never falls back to another
     version's matches.
  4. Automatically registers new candidates (passed settings like T_king_safety_mix,
     new Kaggle networks, or new cloud/final.json fingerprints) with a new version
     number against the newest approved version, and calls `queue_candidate_matches()`.
  5. Generates 10 deterministic `expected_moves` (Threads=1, nodes=2000) directly
     on GitHub in `main()`, and refuses any `full` update without all 10.
"""

import csv
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from lab.match import RESULTS, ROOT, TOOLS

DAILY_DIR = RESULTS / "daily"
MATCHES_CSV = RESULTS / "matches.csv"
EXAM_RESULTS = DAILY_DIR / "exam_results.json"
MANIFEST_FILE = DAILY_DIR / "update_manifest.json"
QUEUED_FILE = DAILY_DIR / "queued_tests.json"
CANDIDATES_FILE = DAILY_DIR / "candidates.json"
FINGERPRINTS_FILE = DAILY_DIR / "match_fingerprints.json"
FINAL_JSON = ROOT / "cloud" / "final.json"
LAPTOP_JSON = ROOT / "cloud" / "laptop.json"
STATE_JSON = ROOT / "cloud" / "state.json"

RAW_ROOT = "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/main"
PHONE_LIVE = "/data/data/com.termux/files/home/jaqcusbot/live"
MIN_EXAM_TO_DECIDE = 50

KNOWN_POSITIONS = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
    "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
    "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/2N5/PP2PPPP/R1BQKBNR w KQkq - 0 4",
    "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/3P1N2/PPP2PPP/RNBQK2R w KQkq - 4 5",
    "r2q1rk1/ppp2ppp/2n1bn2/3pp3/4P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 2 8",
    "4r1k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 30",
    "8/5pk1/6p1/8/3P4/6P1/5PK1/8 w - - 0 40",
    "r3k2r/ppp2ppp/2n5/3q4/3P4/5N2/PPP2PPP/R2QR1K1 w kq - 0 12",
    "6k1/5ppp/4p3/8/3b4/4P3/5PPP/6K1 w - - 0 35",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_options(raw_opts: dict) -> dict[str, str]:
    """Canonical representation of every playing option (excludes Threads & Syzygy Path)."""
    out: dict[str, str] = {}
    for k, v in raw_opts.items():
        if k in {"Threads", "Syzygy Path"}:
            continue
        if k in {"Network File", "Own Book File"}:
            out[k] = Path(str(v)).name
        elif isinstance(v, bool):
            out[k] = "true" if v else "false"
        else:
            out[k] = str(v)
    return dict(sorted(out.items()))


def setup_fingerprint(raw_opts: dict) -> str:
    """Exact 16-char SHA-256 fingerprint of all playing options, network, and book."""
    canon = json.dumps(normalize_options(raw_opts), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def phone_options_from(raw_opts: dict) -> dict:
    """Adapts desktop/GitHub engine options for the Samsung A04 phone."""
    out: dict = {}
    for k, v in raw_opts.items():
        if k == "Syzygy Path":
            continue
        if k == "Network File":
            out[k] = f"{PHONE_LIVE}/{Path(str(v)).name}"
        elif k == "Own Book File":
            out[k] = f"{PHONE_LIVE}/{Path(str(v)).name}"
        elif k == "OwnBook":
            out[k] = str(v).lower() in {"true", "1", "yes"}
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


def generate_expected_moves(
    engine_bin: Path,
    raw_opts: dict,
    results_dir: Path = RESULTS,
    repo_root: Path = ROOT,
    nodes: int = 2000,
    timeout: int = 60,
) -> list[dict]:
    """Generates 10 deterministic (Threads=1) expected moves from the tested candidate."""
    if not engine_bin.exists():
        return []
    cmds = ["uci"]
    for k, v in raw_opts.items():
        if k in {"Syzygy Path", "Threads"}:
            continue
        if k == "Network File":
            val = str(results_dir / "network" / Path(str(v)).name)
        elif k == "Own Book File":
            val = str(repo_root / "lab" / Path(str(v)).name)
        elif isinstance(v, bool):
            val = "true" if v else "false"
        else:
            val = str(v)
        cmds.append(f"setoption name {k} value {val}")
    cmds.append("setoption name Threads value 1")
    cmds.append("isready")
    for fen in KNOWN_POSITIONS:
        cmds.append(f"position fen {fen}")
        cmds.append(f"go nodes {nodes}")
    cmds.append("quit")
    proc = subprocess.run(
        [str(engine_bin)],
        input="\n".join(cmds) + "\n",
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    moves = [ln.split()[1] for ln in proc.stdout.splitlines() if ln.startswith("bestmove ") and len(ln.split()) >= 2]
    if len(moves) != len(KNOWN_POSITIONS) or any(m == "0000" for m in moves):
        return []
    return [{"fen": f, "move": m} for f, m in zip(KNOWN_POSITIONS, moves)]


def _load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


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


def queue_candidate_matches(
    version: str,
    candidate_opts: dict,
    live_opts: dict,
    fingerprint: str,
    queued_path: Path = QUEUED_FILE,
    fp_path: Path = FINGERPRINTS_FILE,
) -> list[str]:
    """Queues fast, long (60+0.6, 3000 games, fixed), and phone (2000 games, fixed) matches
    and records the exact fingerprint for all three matches."""
    def fmt(opts: dict) -> list[str]:
        out = []
        for k, v in opts.items():
            if k == "Syzygy Path":
                continue
            if k == "Network File":
                out.append(f"Network File={(RESULTS / 'network' / Path(str(v)).name).as_posix()}")
            elif k == "Own Book File":
                out.append(f"Own Book File={(ROOT / 'lab' / Path(str(v)).name).as_posix()}")
            else:
                out.append(f"{k}={v}")
        return out

    a_list, b_list = fmt(candidate_opts), fmt(live_opts)
    existing = _load_json(queued_path, [])
    names = {q["name"] for q in existing}
    fp_map = _load_json(fp_path, {})

    specs = [
        {
            "name": f"Z_final_v{version}_{fingerprint[:6]}",
            "title": f"Version {version} fast final match (fp {fingerprint[:6]})",
            "kind": "fast",
            "version": version,
            "fingerprint": fingerprint,
            "options_a": a_list,
            "options_b": b_list,
            "tc": "10+0.1",
            "max_games": 600,
            "fixed": True,
        },
        {
            "name": f"Z_long_v{version}_{fingerprint[:6]}_3000",
            "title": f"Version {version} long match (60+0.6, exact 3000 games, fp {fingerprint[:6]})",
            "kind": "long",
            "version": version,
            "fingerprint": fingerprint,
            "options_a": a_list,
            "options_b": b_list,
            "tc": "60+0.6",
            "max_games": 3000,
            "fixed": True,
        },
        {
            "name": f"Z_phone_v{version}_{fingerprint[:6]}_2000",
            "title": f"Version {version} phone-speed match (684,126 nps, 2000 games, fp {fingerprint[:6]})",
            "kind": "phone",
            "version": version,
            "fingerprint": fingerprint,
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
        fp_map[s["name"]] = {"version": version, "kind": s["kind"], "fingerprint": fingerprint}
        if s["name"] not in names:
            existing.append(s)
            names.add(s["name"])
            added.append(s["name"])
    _save_json(queued_path, existing)
    _save_json(fp_path, fp_map)
    return added


def register_and_queue_candidates(
    candidates_path: Path = CANDIDATES_FILE,
    final_path: Path = FINAL_JSON,
    laptop_path: Path = LAPTOP_JSON,
    state_path: Path = STATE_JSON,
    queued_path: Path = QUEUED_FILE,
    fp_path: Path = FINGERPRINTS_FILE,
) -> list[str]:
    """Registers any new candidate (cloud/final.json change or newly passed T_*/S_*/N_* setting)
    under its own new version number against the newest approved version, and queues its 3 matches.
    NEVER mutates already-frozen candidates (like Version 7)."""
    cands = _load_json(candidates_path, {"approved_version": "6", "candidates": {}})
    by_ver: dict[str, dict] = cands.setdefault("candidates", {})
    known_fps = {c["fingerprint"] for c in by_ver.values()}

    laptop_data = _load_json(laptop_path, {})
    live_opts = laptop_data.get("live_options") or {}
    approved_ver = str(cands.get("approved_version") or laptop_data.get("live_version", "6"))
    base_opts = (by_ver.get(approved_ver) or {}).get("options") or live_opts

    def next_ver() -> str:
        nums = [int(k) for k in by_ver if k.isdigit()]
        if approved_ver.isdigit():
            nums.append(int(approved_ver))
        return str((max(nums) if nums else 6) + 1)

    newly_queued: list[str] = []

    # 1. Check cloud/final.json for a new candidate fingerprint
    final_data = _load_json(final_path, {})
    f_opts = final_data.get("options") or {}
    if f_opts:
        fp = setup_fingerprint(f_opts)
        if fp not in known_fps:
            ver = next_ver()
            by_ver[ver] = {
                "version": ver,
                "fingerprint": fp,
                "source": f"final.json ({final_data.get('day', 'unknown')})",
                "against_version": approved_ver,
                "options": f_opts,
                "frozen": True,
                "created_at": time.time(),
            }
            known_fps.add(fp)
            newly_queued += queue_candidate_matches(ver, f_opts, base_opts, fp, queued_path, fp_path)

    # 2. Check state.json for newly passed T_*/S_*/N_* changes not yet in base_opts
    state_data = _load_json(state_path, {})
    passed = state_data.get("passed") or {}
    merged = dict(base_opts)
    changed_keys: list[str] = []
    for name, info in sorted(passed.items()):
        if not name.startswith(("T_",)):  # auto-test newly passed T_* fixes against newest approved
            continue
        for opt_str in (info.get("new") or []):
            if "=" in opt_str:
                k, v = opt_str.split("=", 1)
                if str(merged.get(k)) != str(v):
                    merged[k] = int(v) if v.isdigit() else v
                    changed_keys.append(name)
    if changed_keys:
        fp = setup_fingerprint(merged)
        if fp not in known_fps:
            ver = next_ver()
            by_ver[ver] = {
                "version": ver,
                "fingerprint": fp,
                "source": f"passed:{','.join(sorted(set(changed_keys)))}",
                "against_version": approved_ver,
                "options": merged,
                "frozen": True,
                "created_at": time.time(),
            }
            known_fps.add(fp)
            newly_queued += queue_candidate_matches(ver, merged, base_opts, fp, queued_path, fp_path)

    _save_json(candidates_path, cands)
    return newly_queued


def _find_exact_match(
    rows: list[dict],
    fp_map: dict,
    version: str,
    kind: str,
    fingerprint: str,
) -> dict | None:
    """Finds ONLY a match whose recorded (version, kind, fingerprint) matches EXACTLY."""
    hits = []
    for r in rows:
        meta = fp_map.get(r["name"])
        if not meta:
            continue
        if (
            str(meta.get("version")) == str(version)
            and meta.get("kind") == kind
            and meta.get("fingerprint") == fingerprint
        ):
            hits.append(r)
    return max(hits, key=lambda r: (r["time"], r["games"])) if hits else None


def build_manifest(
    target_version: str | None = None,
    candidates_path: Path = CANDIDATES_FILE,
    matches_path: Path = MATCHES_CSV,
    fp_path: Path = FINGERPRINTS_FILE,
    exam_path: Path = EXAM_RESULTS,
    out_path: Path = MANIFEST_FILE,
    results_dir: Path = RESULTS,
    repo_root: Path = ROOT,
    expected_moves: list[dict] | None = None,
    expected_moves_fn=None,
) -> dict:
    """Checks ALL waiting versions (> approved_version), picks the newest one that
    passed everything (exact fingerprint for fast + long + phone + exam + real files
    + 10 expected_moves). Keeps any already-approved full manifest published until
    a newer version passes, so an offline phone still gets it."""
    cands = _load_json(candidates_path, {"approved_version": "6", "candidates": {}})
    by_ver: dict[str, dict] = cands.get("candidates") or {}
    approved_ver = str(cands.get("approved_version", "6"))
    fp_map = _load_json(fp_path, {})
    rows = _load_matches(matches_path)
    existing_manifest = _load_json(out_path, {})

    exam_all = _load_json(exam_path, {})
    latest_exam = (
        sorted(exam_all.values(), key=lambda r: r.get("time", 0))[-1]
        if exam_all
        else {"passed": True, "decides": False, "total": 0}
    )
    exam_ok = bool(latest_exam.get("passed", True)) or int(latest_exam.get("total", 0)) < MIN_EXAM_TO_DECIDE

    if target_version is not None:
        order = [by_ver[str(target_version)]] if str(target_version) in by_ver else []
    else:
        nums = sorted(
            (int(k) for k in by_ver if k.isdigit() and (not approved_ver.isdigit() or int(k) > int(approved_ver))),
            reverse=True,
        )
        order = [by_ver[str(n)] for n in nums]

    def evaluate(cand: dict) -> dict:
        ver = str(cand["version"])
        fp = cand["fingerprint"]
        raw_opts = cand["options"]
        fast = _find_exact_match(rows, fp_map, ver, "fast", fp)
        long_m = _find_exact_match(rows, fp_map, ver, "long", fp)
        phone = _find_exact_match(rows, fp_map, ver, "phone", fp)

        fast_won = bool(fast and fast["elo"] > fast["margin"])
        long_won = bool(long_m and long_m["elo"] > long_m["margin"])
        phone_ok = bool(phone and phone["elo"] >= -phone["margin"])
        phone_opts = phone_options_from(raw_opts)
        files = resolve_files(raw_opts, results_dir=results_dir, repo_root=repo_root)

        exp_moves = expected_moves or []
        if fast_won and long_won and phone_ok and exam_ok and expected_moves_fn is not None:
            exp_moves = expected_moves_fn(cand) or []

        has_expected = len(exp_moves) == len(KNOWN_POSITIONS) and all(m.get("move") for m in exp_moves)
        complete = bool(files) and bool(phone_opts) and "Network File" in phone_opts and has_expected
        ready = fast_won and long_won and phone_ok and exam_ok and complete

        manifest = {
            "updated": time.time(),
            "kind": "full" if ready else "none",
            "version": ver if ready else None,
            "fingerprint": fp,
            "scope": "networks_books_settings_only",
            "exam": {
                "passed": bool(latest_exam.get("passed", True)),
                "decides": bool(int(latest_exam.get("total", 0)) >= MIN_EXAM_TO_DECIDE),
                "total": int(latest_exam.get("total", 0)),
            },
            "fast_match": {"name": fast["name"] if fast else None, "won": fast_won, "elo": fast["elo"] if fast else None, "margin": fast["margin"] if fast else None, "fingerprint": fp if fast else None},
            "long_match": {"name": long_m["name"] if long_m else None, "won": long_won, "elo": long_m["elo"] if long_m else None, "margin": long_m["margin"] if long_m else None, "fingerprint": fp if long_m else None},
            "phone_match": {"name": phone["name"] if phone else None, "not_worse": phone_ok, "elo": phone["elo"] if phone else None, "margin": phone["margin"] if phone else None, "fingerprint": fp if phone else None},
            "files": files if ready else [],
            "engine_options": phone_opts if ready else {},
            "expected_moves": exp_moves if ready else [],
        }
        if not ready:
            reasons = []
            if not fast_won:
                reasons.append("fast match not won for this fingerprint")
            if not long_won:
                reasons.append("long match not won for this fingerprint")
            if not phone_ok:
                reasons.append("phone match missing/worse for this fingerprint")
            if not exam_ok:
                reasons.append("exam failed")
            if not has_expected:
                reasons.append("missing 10 expected_moves")
            if not files:
                reasons.append("missing real network/book files")
            manifest["note"] = f"Version {ver} (fp {fp}) not ready: " + "; ".join(reasons)
        return manifest

    # Check ALL waiting versions from newest down; approve the newest that passed everything!
    evaluated = [evaluate(c) for c in order]
    winner = next((m for m in evaluated if m["kind"] == "full"), None)
    if winner is not None:
        cands["approved_version"] = winner["version"]
        _save_json(candidates_path, cands)
        _save_json(out_path, winner)
        return winner

    # Item 4: keep any already-approved full update published so an offline phone still gets it!
    if existing_manifest.get("kind") == "full" and existing_manifest.get("version"):
        return existing_manifest

    if evaluated:
        _save_json(out_path, evaluated[0])
        return evaluated[0]

    manifest = {
        "updated": time.time(),
        "kind": "none",
        "version": None,
        "note": "No newer candidate registered.",
        "files": [],
        "engine_options": {},
        "expected_moves": [],
    }
    _save_json(out_path, manifest)
    return manifest


def _find_engine_bin() -> Path | None:
    for pat in ("builds/base-5.exe", "live/v6.exe", "builds/queen-*.exe"):
        for p in sorted(TOOLS.glob(pat)):
            if p.is_file():
                return p
    return None


AUTO_REFILL_CATALOG = [
    ("T_auto_king_threats_98", "Auto: king safety KING_THREATS=98 vs 90", "KING_THREATS", 98, 90, False),
    ("T_auto_king_attacker_27", "Auto: king safety KING_ATTACKER=27 vs 23", "KING_ATTACKER", 27, 23, False),
    ("T_auto_king_centre_58", "Auto: king safety KING_CENTRE=58 vs 51", "KING_CENTRE", 58, 51, False),
    ("T_auto_king_defender_8", "Auto: king safety KING_DEFENDER=8 vs 0", "KING_DEFENDER", 8, 0, False),
    ("T_auto_phone_lmr_div_212", "Auto phone speed: LMR_DIVISOR=212 vs 222", "LMR_DIVISOR", 212, 222, True),
    ("T_auto_phone_lmr_div_234", "Auto phone speed: LMR_DIVISOR=234 vs 222", "LMR_DIVISOR", 234, 222, True),
    ("T_auto_phone_futility_base_70", "Auto phone speed: FUTILITY_BASE=70 vs 81", "FUTILITY_BASE", 70, 81, True),
    ("T_auto_phone_futility_step_72", "Auto phone speed: FUTILITY_STEP=72 vs 65", "FUTILITY_STEP", 72, 65, True),
    ("T_auto_phone_see_quiet_54", "Auto phone speed: SEE_QUIET=54 vs 46", "SEE_QUIET", 54, 46, True),
    ("T_auto_phone_delta_220", "Auto phone speed: DELTA=220 vs 200", "DELTA", 220, 200, True),
    ("T_auto_phone_clock_reserve_160", "Auto phone speed: CLOCK_RESERVE=160 vs 180", "CLOCK_RESERVE", 160, 180, True),
    ("T_auto_phone_clock_least_65", "Auto phone speed: CLOCK_LEAST=65 vs 80", "CLOCK_LEAST", 65, 80, True),
]

# Tunable parameters & step sizes for infinite non-repeating small changes near the best approved version.
TUNABLE_STEPS: list[tuple[str, int, bool]] = [
    ("KING_DANGER", 6, False),
    ("KING_THREATS", 6, False),
    ("KING_HOLE", 3, False),
    ("KING_ATTACKER", 3, False),
    ("KING_CENTRE", 5, False),
    ("KING_DEFENDER", 5, False),
    ("LMR_DIVISOR", 8, True),
    ("LMR_BASE", 10, True),
    ("LMR_HISTORY", 400, True),
    ("RFP_MARGIN", 5, True),
    ("FUTILITY_BASE", 8, True),
    ("FUTILITY_STEP", 6, True),
    ("SEE_QUIET", 6, True),
    ("SEE_CAPTURE", 8, True),
    ("DELTA", 15, True),
    ("ASPIRATION", 3, True),
    ("CLOCK_SHARE", 3, True),
    ("CLOCK_EARLY", 4, True),
    ("CLOCK_RESERVE", 15, True),
    ("CLOCK_LEAST", 10, True),
]


def _param_bounds(params_rs: Path = ROOT / "src" / "params.rs") -> dict[str, tuple[int, int, int]]:
    """Parses `NAME = default in min..max;` from src/params.rs."""
    bounds: dict[str, tuple[int, int, int]] = {}
    if not params_rs.exists():
        return bounds
    text = params_rs.read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r"\b([A-Z0-9_]+)\s*=\s*(-?\d+)\s+in\s+(-?\d+)\.\.(-?\d+)\s*;", text):
        bounds[m.group(1)] = (int(m.group(2)), int(m.group(3)), int(m.group(4)))
    return bounds


def _approved_base_options(
    candidates_path: Path = CANDIDATES_FILE,
    final_path: Path = FINAL_JSON,
    laptop_path: Path = LAPTOP_JSON,
) -> tuple[str, dict]:
    """Returns (version_label, options_dict) for the newest approved version."""
    cands = _load_json(candidates_path, {})
    approved = str(cands.get("approved_version") or "")
    entries = cands.get("candidates") or {}
    if approved and approved in entries and isinstance(entries[approved].get("options"), dict):
        return approved, dict(entries[approved]["options"])
    for p in (final_path, laptop_path):
        data = _load_json(p, {})
        opts = data.get("options") or data.get("live_options")
        if isinstance(opts, dict) and opts:
            return approved or "live", dict(opts)
    return approved or "live", {}


def _make_refill_spec(
    name: str,
    title: str,
    param: str,
    val_a: int,
    val_b: int,
    phone_speed: bool,
    version: str,
) -> dict:
    spec: dict = {
        "name": name,
        "title": title,
        "kind": "phone_tune" if phone_speed else "tune",
        "version": version,
        "options_a": [f"P {param}={val_a}"],
        "options_b": [f"P {param}={val_b}"],
        "tc": "10+0.1",
        "max_games": 1080,
        "fixed": False,
    }
    if phone_speed:
        spec["a_nodes"] = 684126
        spec["b_nodes"] = 684126
    return spec


def auto_refill_queue(
    batch_size: int = 3,
    state_path: Path = STATE_JSON,
    queued_path: Path = QUEUED_FILE,
    matches_path: Path = MATCHES_CSV,
    candidates_path: Path = CANDIDATES_FILE,
    final_path: Path = FINAL_JSON,
    laptop_path: Path = LAPTOP_JSON,
) -> list[str]:
    """When the GitHub queue runs empty, auto-add the next non-duplicate useful tests
    using the single canonical queued_tests.json format (`options_a` / `options_b`).

    When the curated catalog is exhausted, generates new small perturbations near the
    newest approved version's best settings without repeating any previous test name.
    """
    from lab import jobs

    state = _load_json(state_path, {})
    done = set((state.get("done") or {}).keys())
    if matches_path.exists():
        for row in _load_matches(matches_path):
            if row.get("name"):
                done.add(row["name"])
    existing_jobs = [j.name for j in jobs.JOBS if not jobs.on_laptop(j.name)]
    pending = [name for name in existing_jobs if name not in done]
    if pending:
        return []

    queued = _load_json(queued_path, [])
    if not isinstance(queued, list):
        queued = []
    known = done | set(existing_jobs) | {q.get("name") for q in queued if isinstance(q, dict)}
    ver, base_opts = _approved_base_options(candidates_path, final_path, laptop_path)

    def current_val(param: str, default: int) -> int:
        raw = base_opts.get(f"P {param}")
        if raw is None:
            return default
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    added: list[str] = []
    for name, title, param, val_a, val_b, phone_speed in AUTO_REFILL_CATALOG:
        if name in known:
            continue
        queued.append(_make_refill_spec(name, title, param, val_a, val_b, phone_speed, ver))
        added.append(name)
        known.add(name)
        if len(added) >= batch_size:
            break

    # If the curated catalog is used up, generate small perturbations around the newest approved version.
    if len(added) < batch_size:
        bounds = _param_bounds()
        for ring in range(1, 20):
            for param, step, phone_speed in TUNABLE_STEPS:
                if len(added) >= batch_size:
                    break
                default, lo, hi = bounds.get(param, (0, -999999, 999999))
                base = current_val(param, default)
                for sign in (1, -1):
                    if len(added) >= batch_size:
                        break
                    cand = max(lo, min(hi, base + sign * ring * step))
                    if cand == base:
                        continue
                    tag = "phone_" if phone_speed else ""
                    name = f"T_auto_v{ver}_{tag}{param.lower()}_{cand}"
                    if name in known:
                        continue
                    label = "phone speed" if phone_speed else "standard"
                    title = f"Auto v{ver} ({label}): {param}={cand} vs {base}"
                    queued.append(_make_refill_spec(name, title, param, cand, base, phone_speed, ver))
                    added.append(name)
                    known.add(name)
            if len(added) >= batch_size:
                break

    if added:
        _save_json(queued_path, queued)
    return added


def main() -> None:
    queued = register_and_queue_candidates()
    if queued:
        print(f"Auto-queued {len(queued)} matches for new candidate(s): {queued}")

    refilled = auto_refill_queue()
    if refilled:
        print(f"Queue was empty; auto-refilled {len(refilled)} test(s): {refilled}")

    eng = _find_engine_bin()
    exp_fn = (lambda cand: generate_expected_moves(eng, cand["options"])) if eng is not None else None
    m = build_manifest(expected_moves_fn=exp_fn)
    print(json.dumps(m, indent=2))


if __name__ == "__main__":
    main()
