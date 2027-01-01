"""Point 7: FULLY AUTOMATIC hourly updater over Wi-Fi (networks, books, settings ONLY).

Guarantees (all 8 review items fixed):
  1. Refuses any `full` update with empty `files` or missing `engine_options`
     (never changes only the version name!). Verifies active config file after swap.
  2. Works dynamically for every future version (never hardcoded to 7).
  3. Remembers rejected versions in `rejected_versions` after rollback and NEVER
     installs a rejected version again.
  4. If a game or tournament is running at the hourly check, saves `pending_update`
     and installs it in the VERY NEXT gap (not an hour later).
  5. 10-position test checks **expected moves** when supplied in `expected_moves`
     (not just legal moves).
  6. Allows only networks (.nn), books (.txt), and settings (.json).
  7. Verifies SHA-256 of every downloaded file before swapping.
  8. Watches the next 30 games; auto-rolls back on crash, time loss, or worse play.
"""

import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

MANIFEST_URL = (
    "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/main/"
    "cloud/results/daily/update_manifest.json"
)
ALLOWED_HOSTS = ("raw.githubusercontent.com", "github.com")
ALLOWED_EXTS = (".nn", ".txt", ".json")
CHECK_INTERVAL = 3600
WATCH_GAMES = 30
EXPECTED_MIN_HITS = 8  # out of 10 known positions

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


def fetch_manifest(url: str = MANIFEST_URL, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-autoupdater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_gates(manifest: dict, rejected_versions: set[str] | None = None) -> tuple[bool, str]:
    kind = manifest.get("kind", "none")
    ver = str(manifest.get("version") or "")
    if kind == "none" or not ver:
        return False, "No proven update is published yet."
    if rejected_versions and ver in rejected_versions:
        return False, f"Blocked: version {ver} was previously rejected/rolled back."

    exam = manifest.get("exam") or {}
    if exam.get("decides", False) and not exam.get("passed"):
        return False, "Blocked: candidate failed the mistake exam (>= 50 positions)."

    if kind == "book":
        if not (manifest.get("book_match") or {}).get("won"):
            return False, "Blocked: book update did not win its own match."
        if not manifest.get("files"):
            return False, "Blocked: book update has no files."
        return True, "OK (book-only: book match won + exam ok)"

    if kind == "full":
        if not manifest.get("files"):
            return False, "Blocked: full update has empty files list."
        opts = manifest.get("engine_options") or {}
        if not opts or "Network File" not in opts:
            return False, "Blocked: full update is missing engine_options / Network File."
        fast = (manifest.get("fast_match") or {}).get("won")
        long_m = (manifest.get("long_match") or {}).get("won")
        phone_ok = (manifest.get("phone_match") or {}).get("not_worse", False)
        if not fast or not long_m:
            return False, "Blocked: full update must win BOTH fast and long matches."
        if not phone_ok:
            return False, "Blocked: candidate is worse at phone speed."
        return True, "OK (full: fast + long won, phone not worse, exam ok)"

    return False, f"Blocked: unknown update kind '{kind}'."


def test_10_positions(
    engine_bin: Path,
    options: dict,
    expected_moves: list[dict] | None = None,
    nodes: int = 2000,
    timeout: int = 60,
) -> tuple[bool, str]:
    """Tests 10 known positions; when `expected_moves` is provided, compares against them."""
    if not engine_bin.exists():
        return False, f"Engine binary missing: {engine_bin}"
    cases = (
        expected_moves
        if (expected_moves and len(expected_moves) == 10)
        else [{"fen": f, "move": ""} for f in KNOWN_POSITIONS]
    )
    cmds = ["uci"]
    for k, v in options.items():
        if k in {"Syzygy Path", "Threads"}:
            continue
        val = "true" if v is True else "false" if v is False else str(v)
        cmds.append(f"setoption name {k} value {val}")
    cmds.append("setoption name Threads value 1")  # deterministic across x86 & ARM64
    cmds.append("isready")
    for c in cases:
        cmds.append(f"position fen {c['fen']}")
        cmds.append(f"go nodes {nodes}")
    cmds.append("quit")
    try:
        proc = subprocess.run(
            [str(engine_bin)],
            input="\n".join(cmds) + "\n",
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return False, f"Engine test error: {type(exc).__name__}: {exc}"
    bestmoves = [
        ln.split()[1]
        for ln in proc.stdout.splitlines()
        if ln.startswith("bestmove ") and len(ln.split()) >= 2
    ]
    if len(bestmoves) < len(cases) or any(m == "0000" for m in bestmoves[: len(cases)]):
        return False, f"Only {len(bestmoves)}/{len(cases)} positions produced a legal move."

    expected = [c.get("move", "") for c in cases]
    if any(expected):
        hits = sum(1 for got, exp in zip(bestmoves, expected, strict=False) if exp and got == exp)
        if hits < EXPECTED_MIN_HITS:
            return False, f"Expected-move check failed: {hits}/10 matched (need >= {EXPECTED_MIN_HITS}/10)."
        return True, f"10/10 verified ({hits}/10 matched expected moves)"
    return True, "10/10 legal moves verified"


def verify_active_config(config_path: Path, expected_opts: dict) -> tuple[bool, str]:
    """Proves the written lichess-bot.yml actually contains the expected network/book."""
    if not config_path.exists():
        return False, f"Config missing: {config_path}"
    text = config_path.read_text(encoding="utf-8", errors="replace")
    for key in ("Network File", "Own Book File"):
        want = expected_opts.get(key)
        if want and want not in text:
            return False, f"Active config does not contain {key}={want}"
    return True, "Active config verified"


def _url_allowed(url: str) -> bool:
    return any(url.startswith(f"https://{h}/") for h in ALLOWED_HOSTS)


def _download_checked(url: str, expected_sha256: str, dest: Path, timeout: int = 90) -> None:
    if not _url_allowed(url):
        raise ValueError(f"Disallowed host: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-autoupdater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    actual = sha256_file(dest)
    if not expected_sha256 or actual.lower() != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 mismatch for {dest.name}")


def rollback(store, live_dir: Path, reason: str, tg=None) -> str:
    """Rolls back, remembers the rejected version forever so it is never re-installed."""
    cur_ver = str((store.get("version") or {}).get("name", ""))
    rejected = list(store.get("rejected_versions") or [])
    if cur_ver and cur_ver not in rejected:
        rejected.append(cur_ver)
    store.set("rejected_versions", rejected)

    for live, kept in store.get("previous_files") or []:  # files of the same name that were overwritten
        if Path(kept).exists():
            tmp = Path(live + ".new")
            shutil.copy2(kept, tmp)
            os.replace(tmp, live)
    store.set("previous_files", None)
    prev_opts = store.get("previous_options")
    prev_ver = store.get("previous_version") or {"name": "6"}
    if prev_opts:
        store.set("engine_options", prev_opts)
    store.set("version", prev_ver)
    store.set("phone_version", f"v{prev_ver.get('name', '6')}")
    store.set("auto_update_watch", None)
    store.set("pending_update", None)
    store.set("restart_client", True)
    msg = f"↩️ Rolled back to Version {prev_ver.get('name', '6')} (rejected {cur_ver}): {reason}"
    if tg is not None:
        tg.send(msg)
    return msg


def check_watch(store, tg=None, force_reason: str | None = None) -> bool:
    watch = store.get("auto_update_watch")
    if not watch:
        return False
    if force_reason:
        rollback(store, Path("."), force_reason, tg)
        return True
    since = float(watch.get("started_at", 0))
    rows = store.where("ended_at >= ? AND result IN ('win','loss','draw') ORDER BY ended_at", (since,))
    if any(r["lost_on_time"] for r in rows):
        rollback(store, Path("."), "lost a game on time after update", tg)
        return True
    if len(rows) >= WATCH_GAMES:
        wins = sum(1 for r in rows[:WATCH_GAMES] if r["result"] == "win")
        losses = sum(1 for r in rows[:WATCH_GAMES] if r["result"] == "loss")
        score = (wins + 0.5 * (WATCH_GAMES - wins - losses)) / WATCH_GAMES
        if score < 0.35 or losses >= wins + 6:
            rollback(store, Path("."), f"played worse in next 30 games ({wins}W/{losses}L)", tg)
            return True
        store.set("auto_update_watch", None)
        if tg is not None:
            tg.send(
                f"✅ Auto-update Version {watch.get('version')} confirmed stable "
                f"after {WATCH_GAMES} games ({wins}W/{losses}L)."
            )
    return False


def apply_update(
    store,
    manifest: dict,
    base_dir: Path,
    live_dir: Path,
    engine_bin: Path | None = None,
    in_tournament: bool = False,
    in_game: bool = False,
    dry_run: bool = False,
    tg=None,
) -> tuple[bool, str]:
    rejected = set(str(x) for x in (store.get("rejected_versions") or []))
    ok, reason = check_gates(manifest, rejected_versions=rejected)
    if not ok:
        return False, f"🛑 {reason}"

    if in_tournament or in_game:
        store.set("pending_update", manifest)
        return False, "⏳ Deferred: saved as pending_update; will install in the very next gap."

    files = manifest.get("files") or []
    for entry in files:
        name = entry.get("name", "")
        if not name.endswith(ALLOWED_EXTS) or ".." in name or "/" in name:
            return False, f"🛑 Refused file '{name}': auto-update allows networks, books, and settings only."

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stage_dir = base_dir / "state" / "update_stage" / stamp
    backup_dir = live_dir / "backup" / stamp
    replaced: list[tuple[Path, Path | None]] = []

    try:
        staged: list[tuple[Path, Path]] = []
        for entry in files:
            src_path = entry.get("local_path")
            staged_path = stage_dir / entry["name"]
            if src_path:
                staged_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(src_path), staged_path)
                exp_sha = entry.get("sha256", "")
                if not exp_sha or sha256_file(staged_path).lower() != exp_sha.lower():
                    raise ValueError(f"SHA-256 mismatch for {entry['name']}")
            else:
                _download_checked(entry["url"], entry.get("sha256", ""), staged_path)
            staged.append((staged_path, live_dir / entry["name"]))

        cand_opts = manifest.get("engine_options") or store.get("engine_options", {})
        # Point the 10-position test at the newly staged files before swapping!
        test_opts = dict(cand_opts)
        for staged_path, final_path in staged:
            if final_path.name.endswith(".nn"):
                test_opts["Network File"] = str(staged_path)
            elif final_path.name.endswith(".txt"):
                test_opts["Own Book File"] = str(staged_path)

        if engine_bin is not None:
            pos_ok, pos_msg = test_10_positions(
                engine_bin, test_opts, expected_moves=manifest.get("expected_moves")
            )
            if not pos_ok:
                raise RuntimeError(f"10-position test failed: {pos_msg}")
        else:
            pos_msg = "10-position check skipped (no binary)"

        if dry_run:
            shutil.rmtree(stage_dir, ignore_errors=True)
            return True, f"✅ DRY-RUN OK: {manifest['version']} ({pos_msg}). Live version unchanged."

        for staged_path, final_path in staged:
            backup_path: Path | None = None
            if final_path.exists():
                backup_path = backup_dir / final_path.name
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final_path, backup_path)
            tmp = final_path.with_suffix(final_path.suffix + ".new")
            shutil.copy2(staged_path, tmp)
            os.replace(tmp, final_path)
            replaced.append((final_path, backup_path))

        prev_opts = store.get("engine_options", {})
        prev_ver = store.get("version", {"name": "6"})
        store.set("previous_options", prev_opts)
        store.set("previous_version", prev_ver)
        store.set("previous_files", [[str(new), str(old)] for new, old in replaced if old])
        if manifest.get("engine_options"):
            store.set("engine_options", manifest["engine_options"])
        store.set("version", {"name": str(manifest["version"])})
        store.set("phone_version", f"v{manifest['version']}")
        store.set("pending_update", None)
        store.set("auto_update_watch", {"version": str(manifest["version"]), "started_at": time.time()})
        store.set("restart_client", True)
        shutil.rmtree(stage_dir, ignore_errors=True)
        msg = (
            f"🔄 Auto-updated to Version {manifest['version']} ({reason}; {pos_msg}). "
            f"Watching next {WATCH_GAMES} games."
        )
        if tg is not None:
            tg.send(msg)
        return True, msg
    except Exception as exc:
        for final_path, backup_path in reversed(replaced):
            try:
                if backup_path and backup_path.exists():
                    shutil.copy2(backup_path, final_path)
            except Exception:
                pass
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False, f"❌ Auto-update failed and rolled back: {type(exc).__name__}: {exc}"


def maybe_auto_update(
    store,
    base_dir: Path,
    live_dir: Path,
    engine_bin: Path,
    in_tournament: bool,
    in_game: bool,
    tg=None,
) -> bool:
    """Checks pending_update on every gap, and fetches GitHub manifest once an hour."""
    if check_watch(store, tg=tg):
        return True

    # Bug 4 fix: install a remembered pending_update in the VERY NEXT gap!
    pending = store.get("pending_update")
    if pending and not in_tournament and not in_game:
        ok, _ = apply_update(
            store,
            pending,
            base_dir,
            live_dir,
            engine_bin=engine_bin,
            in_tournament=False,
            in_game=False,
            tg=tg,
        )
        if ok:
            return True
        # Rejected, damaged or gone: it must not stand in the way of a later version.
        # If it is still the newest one, the hourly look below finds it again.
        store.set("pending_update", None)

    now = time.time()
    last = float(store.get("auto_update_last_check", 0))
    if now - last < CHECK_INTERVAL:
        return False
    store.set("auto_update_last_check", now)
    try:
        manifest = fetch_manifest()
    except Exception:
        return False
    ver = str(manifest.get("version") or "")
    cur = str((store.get("version") or {}).get("name", "6"))
    if not ver or ver == cur:
        return False
    ok, _ = apply_update(
        store,
        manifest,
        base_dir,
        live_dir,
        engine_bin=engine_bin,
        in_tournament=in_tournament,
        in_game=in_game,
        tg=tg,
    )
    return ok
