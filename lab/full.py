"""100 games against full-strength Stockfish, no limit on its strength. On GitHub only.

Both sides get four threads, the same hash and the same endgame tables. Stockfish is a separate
program here, an opponent like any other.
"""

import json
from pathlib import Path

from lab import weekly
from lab.match import CHUNK, RESULTS
from lab.safe import write_text
from lab.stats import elo_from_score, points_for, read_games

GAMES, CLOCK, HASH, THREADS = 100, "60+0.6", 128, 4


def judge(version: str, files: list[Path]) -> dict:
    games = list(read_games(files))
    scores = [points_for(g, "A") for g in games]
    if len(games) != GAMES or None in scores:
        raise SystemExit(f"{len(games)} games instead of {GAMES}")
    wins, draws = scores.count(1.0), scores.count(0.5)
    share = sum(scores) / GAMES
    why = weekly.causes(files, 4)
    row = {"version": version, "games": GAMES, "wins": wins, "draws": draws}
    row |= {"losses": GAMES - wins - draws, "causes": dict(why.most_common())}
    row["elo"] = round(elo_from_score(share)) if 0 < share < 1 else None
    home = RESULTS / "stockfish"
    home.mkdir(parents=True, exist_ok=True)
    write_text(home / f"{version}.json", json.dumps(row, indent=1))
    kept = [g for g, s in zip(games, scores, strict=True) if s]
    write_text(home / f"{version}-not-lost.pgn", "\n\n".join(str(g) for g in kept) + "\n")
    return row


assert CHUNK % 2 == 0  # both colours of an opening stay on one machine
