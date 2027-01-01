"""Phase 1: Collect jaqcusbot's new public games from the Lichess API.

No token needed; safe for the public queen-engine-lab repository.
Skips games already seen, games resigned on 31 December 2026, and the first
game played with the 1-second move limit (kMnafyA5).
"""

import json
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.match import RESULTS

USERNAME = "jaqcusbot"
DAILY_DIR = RESULTS / "daily"
GAMES_FILE = DAILY_DIR / "games.jsonl"
SEEN_FILE = DAILY_DIR / "seen.json"
EAT = timezone(timedelta(hours=3))

# Explicitly excluded: first 1s-capped game + games resigned during setup on 31 Dec 2026.
EXCLUDED_IDS = {"kMnafyA5", "MeDJCIUA", "6LTMiTOj", "ow6vzamN", "cwiDHgXo", "snXejfaF"}


def _fetch_ndjson(url: str, timeout: int = 30) -> list[dict]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/x-ndjson",
            "User-Agent": "queen-engine-daily-learn/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def load_seen(path: Path = SEEN_FILE) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"ids": [], "last_ts": 0}


def save_seen(seen: dict, path: Path = SEEN_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep deterministic sorted order without dropping any ID.
    seen["ids"] = sorted(set(seen.get("ids", [])))
    path.write_text(json.dumps(seen, indent=2) + "\n", encoding="utf-8")


def normalize_game(g: dict) -> dict | None:
    gid = g.get("id", "")
    if not gid or gid in EXCLUDED_IDS:
        return None
    status = g.get("status", "")
    if status in {"aborted", "noStart"}:
        return None
    if g.get("variant", "standard") != "standard":
        return None

    players = g.get("players", {})
    w_info = players.get("white", {})
    b_info = players.get("black", {})
    w_name = w_info.get("user", {}).get("name", "")
    b_name = b_info.get("user", {}).get("name", "")
    if w_name.lower() == USERNAME:
        us, opp_name, opp_info = "white", b_name, b_info
    elif b_name.lower() == USERNAME:
        us, opp_name, opp_info = "black", w_name, w_info
    else:
        return None

    winner = g.get("winner")
    if winner is None:
        result = "draw"
    elif winner == us:
        result = "win"
    else:
        result = "loss"

    created_ms = int(g.get("createdAt", 0))
    # Skip games we resigned on 31 December 2026 during setup/testing.
    day_eat = datetime.fromtimestamp(created_ms / 1000, EAT).strftime("%Y-%m-%d")
    if day_eat == "2026-12-31" and result == "loss" and status == "resign":
        return None

    clock_cfg = g.get("clock") or {}
    init_s = int(clock_cfg.get("initial", 0))
    inc_s = int(clock_cfg.get("increment", 0))
    clock_str = f"{init_s // 60}+{inc_s}" if init_s else ""

    return {
        "id": gid,
        "created_ms": created_ms,
        "day_eat": day_eat,
        "us": us,
        # These files are public: a person who played with us is not named in them.
        "opponent": opp_name if opp_info.get("user", {}).get("title") == "BOT" else "a human",
        "opponent_rating": opp_info.get("rating"),
        "opponent_is_bot": opp_info.get("user", {}).get("title") == "BOT",
        "speed": g.get("speed", ""),
        "clock": clock_str,
        "rated": bool(g.get("rated", False)),
        "result": result,
        "status": status,
        "opening": (g.get("opening") or {}).get("name", ""),
        "opening_eco": (g.get("opening") or {}).get("eco", ""),
        "moves": g.get("moves", ""),
        "clocks": g.get("clocks", []),
        "pgn": g.get("pgn", ""),
    }


MOST = 300  # more than two days of games; with 100 the oldest would be left out


def collect(max_games: int = MOST, since_ms: int | None = None, out_dir: Path = DAILY_DIR) -> list[dict]:
    seen_path = out_dir / "seen.json"
    games_path = out_dir / "games.jsonl"
    seen = load_seen(seen_path)
    seen_ids = set(seen.get("ids", []))

    if since_ms is None:
        # Default: fetch since last saved game minus 10 minutes overlap, or last 48h.
        last = int(seen.get("last_ts", 0))
        since_ms = max(0, last - 600_000) if last else int((time.time() - 48 * 3600) * 1000)

    url = (
        f"https://lichess.org/api/games/user/{USERNAME}"
        f"?max={max_games}&since={since_ms}&pgnInJson=true&clocks=true&evals=false&opening=true"
    )
    raw_games = _fetch_ndjson(url)
    added: list[dict] = []
    max_ts = int(seen.get("last_ts", 0))

    for g in sorted(raw_games, key=lambda x: x.get("createdAt", 0)):
        gid = g.get("id", "")
        ts = int(g.get("createdAt", 0))
        if ts > max_ts:
            max_ts = ts
        if gid in seen_ids:
            continue
        norm = normalize_game(g)
        seen_ids.add(gid)
        if norm is None:
            continue
        added.append(norm)

    out_dir.mkdir(parents=True, exist_ok=True)
    if added:
        with games_path.open("a", encoding="utf-8") as fh:
            for item in added:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")

    seen["ids"] = sorted(seen_ids)
    seen["last_ts"] = max_ts
    seen["updated"] = time.time()
    save_seen(seen, seen_path)
    return added


def main() -> None:
    max_games = MOST
    since_ms = None
    args = sys.argv[1:]
    if "--max" in args:
        i = args.index("--max")
        max_games = int(args[i + 1])
    if "--since-hours" in args:
        i = args.index("--since-hours")
        since_ms = int((time.time() - float(args[i + 1]) * 3600) * 1000)
    added = collect(max_games=max_games, since_ms=since_ms)
    losses = sum(1 for g in added if g["result"] == "loss")
    draws = sum(1 for g in added if g["result"] == "draw")
    wins = sum(1 for g in added if g["result"] == "win")
    print(f"Collected {len(added)} new games ({wins}W / {draws}D / {losses}L).")


if __name__ == "__main__":
    main()
