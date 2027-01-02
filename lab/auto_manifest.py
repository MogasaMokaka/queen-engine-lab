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
import itertools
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
    "r3k2r/ppp2ppp/2n5/3q4/3P4/5N2/PPP2PPP/R2Q1RK1 w kq - 0 12",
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
        if k == "Network File" or k == "Own Book File":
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
    moves = [
        ln.split()[1]
        for ln in proc.stdout.splitlines()
        if ln.startswith("bestmove ") and len(ln.split()) >= 2
    ]
    if len(moves) != len(KNOWN_POSITIONS) or any(m == "0000" for m in moves):
        return []
    return [{"fen": f, "move": m} for f, m in zip(KNOWN_POSITIONS, moves, strict=True)]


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


FILES_AND_BOOK = {"Network File", "OwnBook", "Own Book File"}
CHANGES = ("T_auto", "T_v7", "T_king", "T_positional", "T_tactics", "T_endgame", "S_", "N_", "K_", "B_")


def approved_entry(candidates_path: Path | None = None) -> dict:
    """The newest approved version: every new match is played against exactly this one."""
    cands = _load_json(candidates_path or CANDIDATES_FILE, {})
    return (cands.get("candidates") or {}).get(str(cands.get("approved_version")), {})


def test_base(candidates_path: Path | None = None) -> dict:
    """What both sides of a test have switched on: the approved version, without what would only make
    tests slower. A change of a rejected version is not in it."""
    leave = {"Threads", "Hash", "OwnBook", "Own Book File"}
    options = approved_entry(candidates_path).get("options") or {}
    return {k: v for k, v in options.items() if k not in leave}


def lost_match(cand: dict, rows: list[dict], fp_map: dict) -> dict | None:
    """The first finished match that this version did not pass. Matches are saved when they are over."""
    for kind in ("fast", "long", "phone"):
        m = _find_exact_match(rows, fp_map, str(cand["version"]), kind, cand["fingerprint"])
        if m and (m["elo"] < -m["margin"] if kind == "phone" else m["elo"] <= m["margin"]):
            return m | {"kind": kind}
    return None


def reject_failed(
    candidates_path: Path = CANDIDATES_FILE,
    matches_path: Path = MATCHES_CSV,
    fp_path: Path = FINGERPRINTS_FILE,
) -> list[str]:
    """One match not passed is enough: the version is rejected for good and its other matches stop."""
    cands = _load_json(candidates_path, {})
    approved, rows, fp_map = (
        str(cands.get("approved_version")),
        _load_matches(matches_path),
        _load_json(fp_path, {}),
    )
    out = []
    for ver, c in (cands.get("candidates") or {}).items():
        if c.get("rejected") or not ver.isdigit() or approved.isdigit() and int(ver) <= int(approved):
            continue
        if m := lost_match(c, rows, fp_map):
            c["rejected"] = {
                "time": time.time(),
                **{k: m[k] for k in ("name", "kind", "elo", "margin", "games")},
            }
            out.append(ver)
    if out:
        _save_json(candidates_path, cands)
    return out


def waiting_versions(cands: dict) -> list[str]:
    """Still in the race: newer than the approved version, tested against it, and not rejected."""
    approved = str(cands.get("approved_version"))
    return [
        ver
        for ver, c in (cands.get("candidates") or {}).items()
        if ver.isdigit()
        and not (approved.isdigit() and int(ver) <= int(approved))
        and not c.get("rejected")
        and str(c.get("against_version", approved)) == approved
    ]


def stopped_matches(candidates_path: Path | None = None, fp_path: Path | None = None) -> set[str]:
    """Matches nobody needs any more: of a rejected version, or against a version that is not the
    newest approved one."""
    cands = _load_json(candidates_path or CANDIDATES_FILE, {})
    if not cands.get("candidates"):
        return set()
    alive, known = set(waiting_versions(cands)), cands["candidates"]
    fp_map = _load_json(fp_path or FINGERPRINTS_FILE, {})
    return {
        n for n, x in fp_map.items() if str(x.get("version")) in known and str(x.get("version")) not in alive
    }


def new_changes(state: dict, approved: dict) -> dict[str, dict]:
    """Proven after the approved version was put together, oldest first: {name: options}."""
    done, since = state.get("done") or {}, approved.get("created_at", 0)
    found = []
    for name, info in (state.get("passed") or {}).items():
        when = (done.get(name) or {}).get("time", time.time())
        if name.startswith(CHANGES) and when > since:
            pairs = [x.split("=", 1) for x in (info.get("live") or info.get("new") or []) if "=" in x]
            pairs = [(k, v) for k, v in pairs if k in FILES_AND_BOOK or k.startswith("P ") and has_effect(k)]
            found.append((when, name, {k: int(v) if v.lstrip("-").isdigit() else v for k, v in pairs}))
    return {name: options for _, name, options in sorted(found, key=lambda x: x[:2])}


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

    # 2. Everything proven since the approved version, networks too, as one new version. One version at a
    # time: what is proven meanwhile joins the next one. A setup that was played is never played again.
    # After a version with several changes was rejected, each of them gets a chance alone.
    changes = new_changes(_load_json(state_path, {}), by_ver.get(approved_ver) or {})
    alone = {n: setup_fingerprint(base_opts | o) for n, o in changes.items()}
    base_fp = setup_fingerprint(base_opts)
    fresh = [n for n in changes if alone[n] != base_fp and alone[n] not in known_fps]
    if fresh and not waiting_versions(cands):
        networks_first = sorted(fresh, key=lambda n: not n.startswith("N_"))
        for group in (fresh, *([n] for n in networks_first)):
            merged = dict(base_opts)
            for n in group:
                merged |= changes[n]
            fp = setup_fingerprint(merged)
            if fp in known_fps or fp == base_fp:
                continue
            ver = next_ver()
            by_ver[ver] = {
                "version": ver,
                "fingerprint": fp,
                "source": f"passed:{','.join(sorted(group))}",
                "against_version": approved_ver,
                "options": merged,
                "frozen": True,
                "created_at": time.time(),
            }
            known_fps.add(fp)
            newly_queued += queue_candidate_matches(ver, merged, base_opts, fp, queued_path, fp_path)
            break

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
    exam_size: int = 0,
) -> dict:
    """Checks ALL waiting versions (> approved_version), picks the newest one that
    passed everything (exact fingerprint for fast + long + phone + exam + real files
    + 10 expected_moves). Keeps any already-approved full manifest published until
    a newer version passes, so an offline phone still gets it."""
    cands = _load_json(candidates_path, {"approved_version": "6", "candidates": {}})
    by_ver: dict[str, dict] = cands.get("candidates") or {}
    fp_map = _load_json(fp_path, {})
    rows = _load_matches(matches_path)
    existing_manifest = _load_json(out_path, {})

    exam_all = _load_json(exam_path, {})

    if target_version is not None:
        order = [by_ver[str(target_version)]] if str(target_version) in by_ver else []
    else:
        order = [by_ver[v] for v in sorted(waiting_versions(cands), key=int, reverse=True)]

    def evaluate(cand: dict) -> dict:
        ver = str(cand["version"])
        fp = cand["fingerprint"]
        raw_opts = cand["options"]
        # Only the exam of this very version counts, never the newest one of some other version.
        exam = exam_all.get(exam_label(cand)) or {
            "passed": exam_size < MIN_EXAM_TO_DECIDE,
            "total": exam_size,
        }
        exam_total = int(exam.get("total", 0))
        exam_ok = bool(exam.get("passed", True)) or exam_total < MIN_EXAM_TO_DECIDE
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
                "passed": bool(exam.get("passed", True)),
                "decides": exam_total >= MIN_EXAM_TO_DECIDE,
                "total": exam_total,
            },
            "fast_match": {
                "name": fast["name"] if fast else None,
                "won": fast_won,
                "elo": fast["elo"] if fast else None,
                "margin": fast["margin"] if fast else None,
                "fingerprint": fp if fast else None,
            },
            "long_match": {
                "name": long_m["name"] if long_m else None,
                "won": long_won,
                "elo": long_m["elo"] if long_m else None,
                "margin": long_m["margin"] if long_m else None,
                "fingerprint": fp if long_m else None,
            },
            "phone_match": {
                "name": phone["name"] if phone else None,
                "not_worse": phone_ok,
                "elo": phone["elo"] if phone else None,
                "margin": phone["margin"] if phone else None,
                "fingerprint": fp if phone else None,
            },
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


# How a test is played. A clock setting has no effect at all when every move gets a fixed number of positions
# (both sides then play the same games: exactly 0.0), and the reserve is used only without an increment.
# The engine allows 30 ms a move, about a twelfth of the phone's 350, so the clocks are a twelfth as well.
PLAYED = {
    "fast": {"tc": "10+0.1"},
    "phone": {"tc": "10+0.1", "a_nodes": 684126, "b_nodes": 684126},
    "clock": {"tc": "15+0.17"},  # 3+2
    "clock_no_increment": {"tc": "25+0"},  # 5+0
}
NO_INCREMENT = {
    "CLOCK_RESERVE",
    "CLOCK_LEAST",
    "CLOCK_FLOOR",
    "CLOCK_BY_PIECES",
    "CLOCK_BASE",
    "CLOCK_ENDING",
}
# The network's score takes the place of the hand-written king rules (src/eval.rs, evaluate_net), and a few
# endgame rules need a position without pieces or Style. Measured on 1 January 2027 with network 21: each
# of these gives the same moves and the same number of positions. Version 8 was one of them: it played
# exactly like version 7.
NO_EFFECT = ("KING_", "CHECK_", "WEAK_SQUARE", "TRAP", "DRAW_", "KPK", "RUNNER", "BUCKETS", "NO_GOING_BACK")
EFFECT = {"KING_CARE", "KING_PAWNS", "CHECK_EXTENSION"}  # these belong to the search
MOST_GAMES = 3000  # with 1,080 a gain below 9 Elo can never be told from luck


def has_effect(option: str) -> bool:
    """False for a setting that changes nothing once the network gives the score."""
    name = option.removeprefix("P ")
    return name in EFFECT or not name.startswith(NO_EFFECT)


def played_as(param: str, phone_speed: bool = False) -> str:
    if param in NO_INCREMENT:
        return "clock_no_increment"
    return "clock" if param.startswith("CLOCK_") else "phone" if phone_speed else "fast"


# Each of these could bring a real gain: large steps in the search numbers that matter most, or a part of
# the clock that was never tested with a real clock. Settings of the new side only; the other
# side is the approved version.
AUTO_REFILL_CATALOG: list[tuple[str, str, dict[str, int], str]] = [
    ("T_auto_clock_share_21", "Clock 3+2: more time for each move", {"CLOCK_SHARE": 21}, "clock"),
    (
        "T_auto_futility_wide",
        "Search: skip fewer quiet moves when behind",
        {"FUTILITY_BASE": 115, "FUTILITY_STEP": 85},
        "phone",
    ),
    ("T_auto_net_full_endgame", "Network counts fully in endgames too", {"NET_MATERIAL": 0}, "fast"),
    ("T_auto_clock_early_22", "Clock 3+2: save more time in the opening", {"CLOCK_EARLY": 22}, "clock"),
    ("T_auto_null_base_4", "Search: pass with less depth", {"NULL_BASE": 4}, "phone"),
    ("T_auto_clock_share_32", "Clock 3+2: keep more time for later", {"CLOCK_SHARE": 32}, "clock"),
    ("T_auto_rfp_30", "Search: trust a clear lead sooner", {"RFP_MARGIN": 30}, "phone"),
    ("T_auto_probcut", "Search: trust very good captures sooner", {"PROBCUT": 1}, "phone"),
    (
        "T_auto_clock_reserve_130",
        "Clock 5+0: smaller reserve for long endgames",
        {"CLOCK_RESERVE": 130, "CLOCK_LEAST": 60},
        "clock_no_increment",
    ),
    ("T_auto_lmr_base_80", "Search: look a little deeper at late moves", {"LMR_BASE": 80}, "phone"),
    ("T_auto_lmr_base_125", "Search: look less deep at late moves", {"LMR_BASE": 125}, "phone"),
    ("T_auto_see_quiet_62", "Search: skip fewer quiet moves that lose material", {"SEE_QUIET": 62}, "phone"),
]

# After the list: single numbers of the approved version, changed enough (about a fifth) to be measurable.
TUNABLE_STEPS: list[tuple[str, int, bool]] = [
    ("LMR_DIVISOR", 22, True),
    ("CLOCK_SHARE", 5, False),
    ("FUTILITY_BASE", 20, True),
    ("RFP_MARGIN", 9, True),
    ("LMR_HISTORY", 1800, True),
    ("CLOCK_EARLY", 8, False),
    ("FUTILITY_STEP", 14, True),
    ("SEE_CAPTURE", 20, True),
    ("DELTA", 45, True),
    ("SEE_QUIET", 12, True),
    ("ASPIRATION", 5, True),
    ("CLOCK_RESERVE", 40, False),
    ("LMR_BASE", 20, True),
    ("CLOCK_LEAST", 20, False),
]


# After the single numbers (owner, 2 January 2027: enough for two months without him).
CLOSE, AGAIN_GAMES = 2.5, 6000  # a result this good that proved nothing is played once more, for longer
PAIR_STEPS = 4  # two numbers at once, each up to this many steps away


def _single_name(version: str, played: str, param: str, value: int) -> str:
    tag = "" if played == "fast" else f"{played}_"
    return f"T_auto_v{version}_{tag}{param.lower()}_{value}"


def _same_test(spec: dict) -> tuple:
    """Two tests with the same settings on the same clock are one test, whatever their names say."""
    sides = [tuple(sorted(spec.get(k) or [])) for k in ("options_a", "options_b")]
    return (*sides, spec.get("kind"), bool(spec.get("fixed")))


def repeats(queued: list[dict], rows: list[dict], version: str) -> list[dict]:
    """Close results against this version, the best first. Each is played again once, with a fixed number
    of games, and only these new games count. A repeat is never repeated."""
    last = {r["name"]: r for r in rows}
    found = []
    for spec in queued:
        name, row = str(spec.get("name", "")), last.get(spec.get("name"))
        ours = name.startswith("T_auto") and str(spec.get("version")) == version and not spec.get("fixed")
        works = all(has_effect(x.split("=")[0]) for x in spec.get("options_a") or [])
        if (
            not (ours and works and row)
            or row["verdict"] not in {"FAILED", "UNDECIDED"}
            or row["elo"] < CLOSE
        ):
            continue
        again = {"name": f"{name}_again", "title": f"{spec['title']}, again with {AGAIN_GAMES:,} games"}
        found.append((-row["elo"], spec | again | {"max_games": AGAIN_GAMES, "fixed": True}))
    return [spec for _, spec in sorted(found, key=lambda x: (x[0], x[1]["name"]))]


def pairs(base_opts: dict, rows: list[dict], version: str) -> list[dict]:
    """Two numbers changed together, both played on the same clock. First those whose single changes
    brought the most points together; what was not measured alone counts as nothing."""
    bounds, alone = _param_bounds(), {r["name"]: r["elo"] for r in rows}
    values: dict[str, list[tuple[float, int, int, int, str]]] = {}
    for param, step, phone_speed in TUNABLE_STEPS:
        default, lo, hi = bounds.get(param, (0, -999999, 999999))
        base, played = int(base_opts.get(f"P {param}", default)), played_as(param, phone_speed)
        for ring in range(1, PAIR_STEPS + 1):
            for sign in (1, -1):
                value = max(lo, min(hi, base + sign * ring * step))
                if value != base and value not in [v[2] for v in values.get(param, [])]:
                    elo = alone.get(_single_name(version, played, param, value), 0.0)
                    values.setdefault(param, []).append((elo, ring, value, base, played))
    found = []
    for (p, some), (q, others) in itertools.combinations(values.items(), 2):
        for x, y in itertools.product(some, others):
            if x[4] != y[4]:
                continue
            name = _single_name(version, x[4], f"{p}_{x[2]}_{q}", y[2])
            title = f"Auto v{version} ({x[4].replace('_', ' ')}): {p}={x[2]} and {q}={y[2]}"
            spec = _make_refill_spec(name, title, {p: x[2], q: y[2]}, {p: x[3], q: y[3]}, x[4], version)
            found.append((-(x[0] + y[0]), x[1] + y[1], spec))
    return [spec for *_, spec in sorted(found, key=lambda x: (x[0], x[1], x[2]["name"]))]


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


def _make_refill_spec(name: str, title: str, new: dict, old: dict, played: str, version: str) -> dict:
    return {
        "name": name,
        "title": title,
        "kind": played,
        "version": version,
        "options_a": [f"P {k}={v}" for k, v in new.items()],
        "options_b": [f"P {k}={v}" for k, v in old.items()],
        "max_games": MOST_GAMES,
        "fixed": False,
        **PLAYED[played],
    }


def _catalog_spec(name: str, version: str, base: dict) -> dict | None:
    """One test of the list against the approved version; None when that version already plays so."""
    bounds = _param_bounds()
    for known, title, new, played in AUTO_REFILL_CATALOG:
        if known == name:
            old = {p: int(base.get(f"P {p}", bounds.get(p, (0, 0, 0))[0])) for p in new}
            return None if old == new else _make_refill_spec(name, title, new, old, played, version)
    return None


def catalog_spec(name: str, candidates_path: Path = CANDIDATES_FILE) -> dict | None:
    version, base = _approved_base_options(candidates_path, FINAL_JSON, LAPTOP_JSON)
    return _catalog_spec(name, version, base)


def auto_refill_queue(
    batch_size: int = 3,
    state_path: Path = STATE_JSON,
    queued_path: Path = QUEUED_FILE,
    matches_path: Path = MATCHES_CSV,
    candidates_path: Path = CANDIDATES_FILE,
    final_path: Path = FINAL_JSON,
    laptop_path: Path = LAPTOP_JSON,
    fp_path: Path = FINGERPRINTS_FILE,
) -> list[str]:
    """When the GitHub queue runs empty, auto-add the next non-duplicate useful tests
    using the single canonical queued_tests.json format (`options_a` / `options_b`).

    When the curated catalog is exhausted, generates new small perturbations near the
    newest approved version's best settings without repeating any previous test name. After
    those come longer repeats of close results, and pairs of settings.
    """
    from lab import jobs

    state = _load_json(state_path, {})
    done = set((state.get("done") or {}).keys())
    if matches_path.exists():
        for row in _load_matches(matches_path):
            if row.get("name"):
                done.add(row["name"])
    queued = _load_json(queued_path, [])
    if not isinstance(queued, list):
        queued = []
    # Also what was added a moment ago, and without the matches that nobody needs any more.
    existing_jobs = [j.name for j in jobs.JOBS if not jobs.on_laptop(j.name)]
    existing_jobs += [q["name"] for q in queued if isinstance(q, dict) and q.get("name")]
    stopped = stopped_matches(candidates_path, fp_path)
    if any(name not in done and name not in stopped for name in existing_jobs):
        return []
    known = done | set(existing_jobs) | {q.get("name") for q in queued if isinstance(q, dict)}
    ver, base_opts = _approved_base_options(candidates_path, final_path, laptop_path)

    def current_val(param: str, default: int) -> int:
        return int(base_opts.get(f"P {param}", default))

    bounds = _param_bounds()
    added: list[str] = []
    played_so = {_same_test(q) for q in queued if isinstance(q, dict)}
    for name, *_ in AUTO_REFILL_CATALOG:
        spec = None if name in known else _catalog_spec(name, ver, base_opts)
        if spec is None:
            continue
        queued.append(spec)
        played_so.add(_same_test(spec))
        added.append(name)
        known.add(name)
        if len(added) >= batch_size:
            break

    # If the curated catalog is used up, generate small perturbations around the newest approved version.
    if len(added) < batch_size:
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
                    played = played_as(param, phone_speed)
                    name = _single_name(ver, played, param, cand)
                    if name in known:
                        continue
                    title = f"Auto v{ver} ({played.replace('_', ' ')}): {param}={cand} vs {base}"
                    spec = _make_refill_spec(name, title, {param: cand}, {param: base}, played, ver)
                    if _same_test(spec) in played_so:
                        continue
                    queued.append(spec)
                    played_so.add(_same_test(spec))
                    added.append(name)
                    known.add(name)
            if len(added) >= batch_size:
                break

    # All single numbers are played: close results once more, then two numbers together.
    if len(added) < batch_size:
        rows = _load_matches(matches_path)
        for spec in [*repeats(queued, rows, ver), *pairs(base_opts, rows, ver)]:
            if len(added) >= batch_size:
                break
            if spec["name"] not in known and _same_test(spec) not in played_so:
                queued.append(spec)
                played_so.add(_same_test(spec))
                added.append(spec["name"])
                known.add(spec["name"])

    if added:
        _save_json(queued_path, queued)
    return added


def exam_label(cand: dict) -> str:
    return f"v{cand['version']}_{cand['fingerprint'][:6]}"


def take_exams(engine: Path, candidates_path: Path = CANDIDATES_FILE) -> int:
    """Every waiting version takes the mistake exam, measured against the approved one. Returns the
    number of positions. Again when the exam has grown."""
    from lab import mistake_exam

    size = len(mistake_exam.load_exam())
    cands, saved = _load_json(candidates_path, {}), _load_json(EXAM_RESULTS, {})
    todo = [cands["candidates"][v] for v in waiting_versions(cands)]
    todo = [c for c in todo if (saved.get(exam_label(c)) or {}).get("total") != size]
    approved = approved_entry(candidates_path)
    if not size or not todo or not approved:
        return size

    def marks(cand: dict, live: dict | None) -> dict:
        options = {k: v for k, v in cand["options"].items() if k.startswith("P ")}
        network = RESULTS / "network" / Path(str(cand["options"].get("Network File", ""))).name
        if not network.is_file():  # the engine would silently play without it
            raise FileNotFoundError(network.name)
        return mistake_exam.check_candidate(
            exam_label(cand), str(engine), network.as_posix(), {**options, "OwnBook": False}, live
        )

    live = marks(approved, None)
    for c in todo:
        marks(c, live)
    return size


def main() -> None:
    if rejected := reject_failed():
        print(f"Rejected for good, its other matches stop: version {', '.join(rejected)}")
    queued = register_and_queue_candidates()
    if queued:
        print(f"Auto-queued {len(queued)} matches for new candidate(s): {queued}")

    refilled = auto_refill_queue()
    if refilled:
        print(f"Queue was empty; auto-refilled {len(refilled)} test(s): {refilled}")

    eng = _find_engine_bin()
    exp_fn = (lambda cand: generate_expected_moves(eng, cand["options"])) if eng is not None else None
    size = take_exams(eng) if eng is not None else 0
    m = build_manifest(expected_moves_fn=exp_fn, exam_size=size)
    print(json.dumps(m, indent=2))


if __name__ == "__main__":
    main()
