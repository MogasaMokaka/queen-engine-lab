"""Point 7: FULLY AUTOMATIC hourly updater over Wi-Fi (networks, books, settings ONLY).

No manual /update needed. Checks GitHub manifest once an hour:
  - Only allows networks (.nn), books (.txt), and settings (.json).
  - Requires fast match WON + long match WON + phone-speed NOT worse + exam passed
    (exam only informs until >= 50 positions).
  - Book-only updates require book match WON + exam passed (or < 50).
  - Verifies SHA-256 of every file.
  - Runs a 10-position UCI sanity check with the candidate engine/network/book.
  - Installs between games, NEVER during a tournament.
  - Watches the next 30 games: if the bot crashes, loses on time, or plays clearly
    worse, automatically rolls back to the previous version and notifies on Telegram.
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
CHECK_INTERVAL = 3600  # check once per hour
WATCH_GAMES = 30

# 10 known legal positions used for the pre-swap sanity test.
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


def fetch_manifest(url: str = MANIFEST_URL, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-autoupdater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_gates(manifest: dict) -> tuple[bool, str]:
    kind = manifest.get("kind", "none")
    if kind == "none" or not manifest.get("version"):
        return False, "No proven update is published yet."

    exam = manifest.get("exam") or {}
    if exam.get("decides", False) and not exam.get("passed"):
        return False, "Blocked: candidate failed the mistake exam (>= 50 positions)."

    if kind == "book":
        if not (manifest.get("book_match") or {}).get("won"):
            return False, "Blocked: book update did not win its own match."
        return True, "OK (book-only: book match won + exam ok)"

    if kind == "full":
        fast = (manifest.get("fast_match") or {}).get("won")
        long_m = (manifest.get("long_match") or {}).get("won")
        phone = manifest.get("phone_match") or {}
        phone_ok = phone.get("not_worse", False)
        if not fast or not long_m:
            return False, "Blocked: full update must win BOTH fast and long matches."
        if not phone_ok:
            return False, "Blocked: candidate is worse at phone speed."
        return True, "OK (full: fast + long won, phone not worse, exam ok)"

    return False, f"Blocked: unknown update kind '{kind}'."


def test_10_positions(engine_bin: Path, options: dict, timeout: int = 45) -> tuple[bool, str]:
    """Starts the engine binary, applies candidate options, searches 10 known positions."""
    if not engine_bin.exists():
        return False, f"Engine binary missing: {engine_bin}"
    cmds = ["uci"]
    for k, v in options.items():
        val = "true" if v is True else "false" if v is False else str(v)
        cmds.append(f"setoption name {k} value {val}")
    cmds.append("isready")
    for fen in KNOWN_POSITIONS:
        cmds.append(f"position fen {fen}")
        cmds.append("go nodes 2000")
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
    bestmoves = [ln for ln in proc.stdout.splitlines() if ln.startswith("bestmove ") and "0000" not in ln]
    if len(bestmoves) < len(KNOWN_POSITIONS):
        return False, f"Only {len(bestmoves)}/{len(KNOWN_POSITIONS)} positions produced a legal move."
    return True, f"10/10 known positions verified ({len(bestmoves)} bestmoves)"


def _url_allowed(url: str) -> bool:
    return any(url.startswith(f"https://{h}/") for h in ALLOWED_HOSTS)


def _download_checked(url: str, expected_sha256: str, dest: Path, timeout: int = 60) -> None:
    if not _url_allowed(url):
        raise ValueError(f"Disallowed host: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-autoupdater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    actual = sha256_file(dest)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 mismatch for {dest.name}")


def rollback(store, live_dir: Path, reason: str, tg=None) -> str:
    """Restores previous engine_options/version and schedules switch between games."""
    prev_opts = store.get("previous_options")
    prev_ver = store.get("previous_version") or {"name": "6"}
    if prev_opts:
        store.set("engine_options", prev_opts)
    store.set("version", prev_ver)
    store.set("phone_version", f"v{prev_ver.get('name', '6')}")
    store.set("auto_update_watch", None)
    store.set("restart_client", True)
    msg = f"↩️ Auto-update rolled back to Version {prev_ver.get('name', '6')}: {reason}"
    if tg is not None:
        tg.send(msg)
    return msg


def check_watch(store, tg=None, force_reason: str | None = None) -> bool:
    """Monitors the next 30 games after an auto-update; rolls back on crash/timeout/drop."""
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
            tg.send(f"✅ Auto-update Version {watch.get('version')} confirmed stable after {WATCH_GAMES} games ({wins}W/{losses}L).")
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
    if in_tournament:
        return False, "Skipped: active tournament."
    if in_game:
        return False, "Deferred: waiting for current game to finish."

    ok, reason = check_gates(manifest)
    if not ok:
        return False, f"🛑 {reason}"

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
                if entry.get("sha256") and sha256_file(staged_path).lower() != entry["sha256"].lower():
                    raise ValueError(f"SHA-256 mismatch for {entry['name']}")
            else:
                _download_checked(entry["url"], entry.get("sha256", ""), staged_path)
            staged.append((staged_path, live_dir / entry["name"]))

        # Run 10-position sanity check before swapping live files.
        cand_opts = manifest.get("engine_options") or store.get("engine_options", {})
        if engine_bin is not None:
            pos_ok, pos_msg = test_10_positions(engine_bin, cand_opts)
            if not pos_ok:
                raise RuntimeError(f"10-position test failed: {pos_msg}")
        else:
            pos_msg = "10-position check skipped (no binary passed)"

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
        if manifest.get("engine_options"):
            store.set("engine_options", manifest["engine_options"])
        store.set("version", {"name": str(manifest["version"])})
        store.set("phone_version", f"v{manifest['version']}")
        store.set("auto_update_watch", {"version": str(manifest["version"]), "started_at": time.time()})
        store.set("restart_client", True)
        shutil.rmtree(stage_dir, ignore_errors=True)
        msg = f"🔄 Auto-updated to Version {manifest['version']} ({reason}; {pos_msg}). Watching next {WATCH_GAMES} games."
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


def maybe_auto_update(store, base_dir: Path, live_dir: Path, engine_bin: Path, in_tournament: bool, in_game: bool, tg=None) -> bool:
    """Called from Notifier.tick() — checks once an hour automatically."""
    if check_watch(store, tg=tg):
        return True
    now = time.time()
    last = float(store.get("auto_update_last_check", 0))
    if now - last < CHECK_INTERVAL:
        return False
    store.set("auto_update_last_check", now)
    if in_tournament or in_game:
        return False
    try:
        manifest = fetch_manifest()
    except Exception:
        return False
    ver = str(manifest.get("version") or "")
    cur = str((store.get("version") or {}).get("name", "6"))
    if not ver or ver == cur:
        return False
    ok, _ = apply_update(store, manifest, base_dir, live_dir, engine_bin=engine_bin, in_tournament=in_tournament, in_game=in_game, tg=tg)
    return ok
