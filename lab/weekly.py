"""Once a week: 100 games against Stockfish at five rising levels, and why we lost.

python -m lab.weekly 2026-53

The levels surround last week's result. Every lost game is then searched for the move where
it was lost, and the causes are counted. Finished games are kept.
"""

import argparse
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine

from bot.settings import LIVE
from bot.store import Store
from lab.king_defence import points, under_attack
from lab.match import CHUNK, PRACTICE, RESULTS, engine_args, openings, play_chunk, tool
from lab.safe import write_text
from lab.stats import points_for, read_games

LEVELS, GAMES_EACH = 5, 20
LOWEST, HIGHEST = 1320, 3190  # what Stockfish's own strength setting allows
DROP = 0.12  # expected points lost in one move
CAUSES = {
    "time": "losing on time",
    "opening": "a mistake in the opening",
    "king": "an attack on my king",
    "endgame": "a mistake in the endgame",
    "tactics": "a mistake in the middlegame",
    "slowly": "getting worse little by little",
}


def levels(middle: int) -> list[int]:
    low = min(max(middle - 200, LOWEST), HIGHEST - 100 * (LEVELS - 1))
    return [low + 100 * i for i in range(LEVELS)]


def strength(scores: list[tuple[int, float]]) -> int:
    """The rating that explains the results best: (level, points) for every game."""
    low, high = LOWEST - 600.0, HIGHEST + 600.0
    total = sum(p for _, p in scores)
    for _ in range(40):
        r = (low + high) / 2
        if sum(1 / (1 + 10 ** ((level - r) / 400)) for level, _ in scores) < total:
            low = r
        else:
            high = r
    return round(low)


def cause(game, sf) -> str:
    """Where a lost game was lost: our first move that gave a lot away."""
    if "time" in game.headers.get("Termination", ""):
        return "time"
    us = game.headers["White"] == "A"
    board, value = game.board(), None
    for node in game.mainline():
        mover = board.turn
        before = board.copy(stack=False)
        board.push(node.move)
        info = sf.analyse(board, chess.engine.Limit(nodes=150_000))
        new = points(info["score"].pov(us).score(mate_score=3000))
        if mover == us and value is not None and value - new >= DROP and new < 0.45:
            if under_attack(before, us):
                return "king"
            pieces = (before.occupied & ~before.pawns & ~before.kings).bit_count()
            if pieces <= 4:
                return "endgame"
            return "opening" if before.fullmove_number <= 12 else "tactics"
        value = new
    return "slowly"


def causes(files: list[Path], threads: int) -> Counter:
    lost = [g for g in read_games(files) if points_for(g, "A") == 0]
    local, engines = threading.local(), []

    def work(game) -> str:
        if not hasattr(local, "sf"):
            local.sf = chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe")))
            engines.append(local.sf)
        return cause(game, local.sf)

    try:
        with ThreadPoolExecutor(threads) as pool:
            return Counter(pool.map(work, lost))
    finally:
        for e in engines:
            e.close()


def message(week: str, rows: list[tuple[int, float, int]], rating: int, why: Counter) -> str:
    lines = [f"📏 Weekly test against Stockfish, week {week}", ""]
    lines += [f"Level {level}: {got:g} of {n} points" for level, got, n in rows]
    lines += ["", f"That is about {rating} on Stockfish's own scale. Lichess ratings are different."]
    if why:
        name, count = why.most_common(1)[0]
        lines.append(
            f"I lost {why.total()} games, most often by {CAUSES[name]} ({count}). That is next to fix."
        )
    return "\n".join(lines)


def last_rating(week: str) -> int:
    before = sorted(p for p in (RESULTS / "weekly").glob("*.json") if p.stem < week)
    return json.loads(before[-1].read_text(encoding="utf-8"))["rating"] if before else 2400


def judge(week: str, files: list[Path], threads: int) -> str:
    """Counts the games of all levels, saves the result and returns the message."""
    scores = [(int(f.stem.split("_")[1]), points_for(g, "A")) for f in files for g in read_games([f])]
    all_levels = sorted({x for x, _ in scores})
    rows = [(x, sum(p for y, p in scores if y == x), sum(y == x for y, _ in scores)) for x in all_levels]
    why, rating = causes(files, threads), strength(scores)
    write_text(
        RESULTS / "weekly" / f"{week}.json",
        json.dumps({"rating": rating, "levels": rows, "causes": dict(why.most_common())}, indent=1),
    )
    return message(week, rows, rating, why)


def main() -> None:
    global GAMES_EACH
    ap = argparse.ArgumentParser()
    ap.add_argument("week")
    ap.add_argument("--concurrency", type=int, default=10)
    a = ap.parse_args()
    home = RESULTS / "weekly"
    home.mkdir(parents=True, exist_ok=True)
    middle = last_rating(a.week)
    folder = RESULTS / "pgn" / f"weekly_{a.week}"
    folder.mkdir(parents=True, exist_ok=True)

    store = Store()
    engine = LIVE / store.get("engine", "queen-engine.exe")
    # One thread: many games run side by side, and Stockfish has one as well.
    live = store.get("engine_options") or {}
    proven = [f"{k}={v}" for k, v in live.items() if k not in {"Threads", "Hash"}]
    if PRACTICE:
        GAMES_EACH = 2
    plan = folder / "levels.json"
    if not plan.exists():
        write_text(plan, json.dumps({"levels": levels(middle), "engine": str(engine), "options": proven}))
    plan = json.loads(plan.read_text(encoding="utf-8"))
    us = engine_args(
        "A", Path(plan["engine"]), ["Hash=64", "QueenStyle=0", "OwnBook=false", *plan["options"]]
    )
    sf = tool("stockfish/**/stockfish*.exe")
    parts, half = [], CHUNK // 2
    for level in plan["levels"]:
        them = engine_args("B", sf, ["Hash=64", "UCI_LimitStrength=true", f"UCI_Elo={level}"])
        fens = openings(GAMES_EACH // 2, level, "varied.epd")
        for i in range(0, len(fens), half):
            parts.append((level, folder / f"chunk_{level}_{i // half}.pgn", fens[i : i + half], [*us, *them]))

    def play(part) -> None:
        _, pgn, fens, sides = part
        if not pgn.exists():
            play_chunk(pgn, fens, sides, "1+0.01" if PRACTICE else "20+0.2")

    with ThreadPoolExecutor(a.concurrency) as pool:
        list(pool.map(play, parts))
    text = judge(a.week, [p[1] for p in parts], a.concurrency)
    print(text)
    if PRACTICE:
        return
    store.alert(f"weekly-test:{a.week}", text)


if __name__ == "__main__":
    main()
