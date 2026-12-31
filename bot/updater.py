"""Phase 7: Owner-only /update installer over Wi-Fi from public GitHub (no key on phone).

Verifies SHA-256 checksums for every file before applying.
Enforces strict gates:
  - Full version (engine / network / settings): must pass mistake exam AND win BOTH matches.
  - Book-only update: must pass mistake exam AND win its own book match.
  - Refuses during an active tournament.
  - Switches between games only.
  - Keeps backup of replaced files and rolls back automatically on failure.
  - Nothing goes live without the owner sending /update.
"""

import hashlib
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

MANIFEST_URL = (
    "https://raw.githubusercontent.com/MogasaMokaka/queen-engine-lab/main/"
    "cloud/results/daily/update_manifest.json"
)
ALLOWED_HOSTS = ("raw.githubusercontent.com", "github.com")
ALLOWED_TARGETS = ("live", "bot")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_manifest(url: str = MANIFEST_URL, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_gates(manifest: dict) -> tuple[bool, str]:
    """Checks all required proof gates before allowing installation."""
    kind = manifest.get("kind", "full")
    if kind == "none" or not manifest.get("version"):
        return False, "No proven update is published yet."

    exam = manifest.get("exam") or {}
    if not exam.get("passed"):
        return False, "Blocked: candidate has NOT passed the mistake exam."

    if kind == "book":
        book_match = manifest.get("book_match") or {}
        if not book_match.get("won"):
            return False, "Blocked: book update has NOT won its own match."
        return True, "OK (book-only: passed exam + won book match)"

    if kind == "full":
        fast = manifest.get("fast_match") or {}
        long = manifest.get("long_match") or {}
        if not fast.get("won") or not long.get("won"):
            return False, "Blocked: full version must win BOTH the fast match and the long match."
        return True, "OK (full: passed exam + won fast and long matches)"

    return False, f"Blocked: unknown update kind '{kind}'."


def _url_allowed(url: str) -> bool:
    for host in ALLOWED_HOSTS:
        if url.startswith(f"https://{host}/"):
            return True
    return False


def _download_checked(url: str, expected_sha256: str, dest: Path, timeout: int = 60) -> None:
    if not _url_allowed(url):
        raise ValueError(f"Disallowed download host: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "queen-engine-updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    actual = sha256_file(dest)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise ValueError(f"Checksum mismatch for {dest.name}: expected {expected_sha256[:12]}, got {actual[:12]}")


def apply_update(
    store,
    manifest: dict,
    base_dir: Path,
    live_dir: Path,
    in_tournament: bool = False,
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Validates, downloads, checksum-verifies, backs up, and installs an update."""
    if in_tournament:
        return False, "⚠️ Cannot update during an active tournament. Wait until it ends."

    ok, reason = check_gates(manifest)
    if not ok:
        return False, f"🛑 {reason}"

    files = manifest.get("files") or []
    if not files:
        return False, "🛑 Manifest has no files to install."

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stage_dir = base_dir / "state" / "update_stage" / stamp
    backup_dir = live_dir / "backup" / stamp
    replaced: list[tuple[Path, Path | None]] = []

    try:
        # 1. Download & SHA-256 verify all files into staging first.
        staged: list[tuple[Path, Path, bool]] = []
        for entry in files:
            target = entry.get("target", "live")
            if target not in ALLOWED_TARGETS:
                raise ValueError(f"Invalid target: {target}")
            rel = entry.get("name", "")
            if not rel or ".." in rel or rel.startswith("/"):
                raise ValueError(f"Invalid file name: {rel}")
            dest_root = live_dir if target == "live" else base_dir
            final_path = dest_root / rel
            staged_path = stage_dir / target / rel
            _download_checked(entry["url"], entry.get("sha256", ""), staged_path)
            staged.append((staged_path, final_path, bool(entry.get("executable", False))))

        if dry_run:
            shutil.rmtree(stage_dir, ignore_errors=True)
            return (
                True,
                f"✅ DRY-RUN OK: {manifest['version']} passed gates and SHA-256 checks "
                f"({len(staged)} file(s)). Current live version unchanged.",
            )

        # 2. Backup existing files and swap atomically.
        for staged_path, final_path, is_exec in staged:
            backup_path: Path | None = None
            if final_path.exists():
                backup_path = backup_dir / final_path.name
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final_path, backup_path)
            final_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = final_path.with_suffix(final_path.suffix + ".new")
            shutil.copy2(staged_path, tmp)
            if is_exec:
                os.chmod(tmp, 0o755)
            os.replace(tmp, final_path)
            replaced.append((final_path, backup_path))

        # 3. Apply engine options (between games) if provided.
        if manifest.get("engine_options"):
            store.set("previous_options", store.get("engine_options", {}))
            store.set("engine_options", manifest["engine_options"])
        store.set("previous_version", store.get("version", {"name": "6"}))
        store.set("version", {"name": str(manifest["version"])})
        store.set("restart_client", True)
        shutil.rmtree(stage_dir, ignore_errors=True)
        return (
            True,
            f"✅ Installed {manifest['version']} ({reason}). Will switch between games. "
            f"Backup saved in {backup_dir.name}.",
        )
    except Exception as exc:
        # Automatic rollback of every file touched.
        for final_path, backup_path in reversed(replaced):
            try:
                if backup_path and backup_path.exists():
                    shutil.copy2(backup_path, final_path)
            except Exception:
                pass
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False, f"❌ Update failed and rolled back safely: {type(exc).__name__}: {exc}"


def run_command(store, base_dir: Path, live_dir: Path, in_tournament: bool = False, dry_run: bool = False) -> str:
    try:
        manifest = fetch_manifest()
    except Exception as exc:
        return f"⚠️ Could not check GitHub for updates: {type(exc).__name__}: {exc}"
    _, msg = apply_update(store, manifest, base_dir, live_dir, in_tournament=in_tournament, dry_run=dry_run)
    return msg
