"""Training positions from our own mistakes, in the format the trainer reads. On GitHub.

python -m lab.lessons own     our mistakes (the exam's list) and many positions like them, every night
python -m lab.lessons pool    once: the positions our older networks judged worst, scored anew

Stockfish, as a separate program, gives every position its expected points; none of its code and none of
its networks is used. The training mixes these positions into the main data, never alone: see
kaggle/train.py. A position is only kept when it is calm, like all the other training data.
"""

import gzip
import hashlib
import json
import math
import os
import random
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import chess
import chess.engine

from lab.daily_analyze import ANALYSIS_FILE, DAILY_DIR, find_stockfish
from lab.match import RESULTS
from lab.safe import write_text

EXAM = DAILY_DIR / "mistake_exam.jsonl"
OWN, POOL, NOTE = (DAILY_DIR / x for x in ("lessons-own.bin.gz", "lessons-pool.bin.gz", "lessons.json"))
SIZE = 32  # bytes of one position
SCALE = 300  # as in our trainings: a score of 300 is 73% of the points
A_NIGHT = 25  # new mistakes in one night, about 300 positions each
NODES, LOOK = 10_000, 2_000
LIKE_IT = 300  # positions around each mistake
NEAR = 150  # only moves this close to the best one, so that the positions stay sensible
WORKERS = max(1, min(4, (os.cpu_count() or 2)))


def pack(board: chess.Board, score: int, result: int) -> bytes:
    """The 32 bytes of the trainer. `score` and `result` (0, 1, 2) are those of the side to move, who is
    always shown as White."""
    b = board if board.turn == chess.WHITE else board.mirror()
    pieces, codes = b.piece_map(), bytearray(16)
    for n, sq in enumerate(sorted(pieces)):
        code = (pieces[sq].piece_type - 1) | (0 if pieces[sq].color else 8)
        codes[n // 2] |= code << (4 * (n % 2))
    score = max(-32_000, min(32_000, score))
    kings = b.king(chess.WHITE), b.king(chess.BLACK) ^ 56
    return struct.pack("<Q16shBBB3x", b.occupied, bytes(codes), score, result, *kings)


def lesson(board: chess.Board, info: dict, dice: random.Random) -> bytes | None:
    """None when the position is not calm: a static score cannot know what a capture will bring."""
    best = (info.get("pv") or [None])[0]
    if best is None or board.is_check() or board.is_capture(best) or best.promotion:
        return None
    wdl = info["wdl"].relative
    points = min(0.998, max(0.002, wdl.expectation()))
    result = dice.choices((2, 1, 0), (wdl.wins, wdl.draws, wdl.losses))[0]
    return pack(board, round(SCALE * math.log(points / (1 - points))), result)


def engine() -> chess.engine.SimpleEngine:
    sf = chess.engine.SimpleEngine.popen_uci(str(find_stockfish()))
    sf.configure({"Threads": 1, "Hash": 16, "UCI_ShowWDL": True})
    return sf


def dice_for(text: str) -> random.Random:
    return random.Random(hashlib.sha256(text.encode()).hexdigest())


def around(sf, row: dict, many: int = LIKE_IT) -> list[bytes]:
    """The mistake itself, what follows from our move and from the better one, and positions a few
    sensible moves further on."""
    dice, start = dice_for(row["fen"]), chess.Board(row["fen"])
    roots = [start]
    for move in (row["played_uci"], row["best_uci"]):
        after = start.copy()
        after.push_uci(move)
        roots.append(after)
    found, seen = [], set()
    for n in range(4 * many):
        board = roots[n % 3].copy()
        for _ in range(0 if n < 3 else dice.randint(1, 6)):
            lines = sf.analyse(board, chess.engine.Limit(nodes=LOOK), multipv=4)
            top = lines[0]["score"].relative.score(mate_score=3000) if lines else 0
            good = [
                x["pv"][0]
                for x in lines
                if x.get("pv") and x["score"].relative.score(mate_score=3000) >= top - NEAR
            ]
            if not good:
                break
            board.push(dice.choice(good))
        if board.epd() in seen or board.is_game_over():
            continue
        seen.add(board.epd())
        if made := lesson(board, sf.analyse(board, chess.engine.Limit(nodes=NODES)), dice):
            found.append(made)
        if len(found) >= many:
            break
    return found


def own_part(rows: list[dict]) -> list[bytes]:
    with engine() as sf:
        return [x for row in rows for x in around(sf, row)]


def pool_part(fens: list[str]) -> list[bytes]:
    out = []
    with engine() as sf:
        for fen in fens:
            board = chess.Board(fen)
            if board.is_valid() and not board.is_check() and not board.is_game_over():
                out.append(lesson(board, sf.analyse(board, chess.engine.Limit(nodes=NODES)), dice_for(fen)))
    return [x for x in out if x]


def shared(work, items: list) -> bytes:
    """The same work on all processors."""
    parts = [items[i::WORKERS] for i in range(WORKERS) if items[i::WORKERS]]
    with ProcessPoolExecutor(len(parts) or 1) as pool:
        return b"".join(x for part in pool.map(work, parts) for x in part)


def save(file: Path, data: bytes) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(gzip.compress(data, mtime=0))


def note(**new) -> dict:
    old = json.loads(NOTE.read_text(encoding="utf-8")) if NOTE.exists() else {}
    if new:
        write_text(NOTE, json.dumps(old | new, indent=1) + "\n")
    return old | new


def next_mistakes(rows: list[dict], small: list[dict], done: set[str]) -> list[dict]:
    """All real mistakes that are not in yet, then the newest small ones with the largest loss, up to
    A_NIGHT together: the file is saved every night and must stay small for years."""
    fits = {r["fen"]: r for r in rows if r.get("played_uci") and r.get("best_uci") and r["fen"] not in done}
    newest = [r for r in small[-200:] if r["fen"] not in done and r["fen"] not in fits]
    newest = list({r["fen"]: r for r in newest}.values())
    newest.sort(key=lambda r: -r.get("drop_cp", 0))
    return [*fits.values(), *newest[: max(0, A_NIGHT - len(fits))]]


def own() -> None:
    """Only mistakes that are not in it yet: the others are scored already."""
    rows = (
        [json.loads(x) for x in EXAM.read_text(encoding="utf-8").splitlines() if x] if EXAM.exists() else []
    )
    found: dict = {}
    if ANALYSIS_FILE.exists():  # from wins, draws and losses; the small ones are only here, not in the exam
        found = json.loads(ANALYSIS_FILE.read_text(encoding="utf-8"))
        rows += found.get("mistakes", [])
    done = set(note().get("mistakes", []))
    new = next_mistakes(rows, found.get("small_mistakes", []), done)
    old = gzip.decompress(OWN.read_bytes()) if OWN.exists() else b""
    if new:
        old += shared(own_part, new)
        save(OWN, old)
        note(mistakes=sorted(done | {r["fen"] for r in new}), own=len(old) // SIZE)
    print(
        f"Lessons: {len(new)} new mistakes, {len(old) // SIZE} positions from {len(done) + len(new)} mistakes"
    )


def pool(most: int | None = None) -> None:
    if POOL.exists():
        print("The pool is there already:", note().get("pool"), "positions")
        return
    fens = set()
    for file in sorted((RESULTS / "network").glob("worst-*.txt.gz")):
        fens |= {
            x.split("|")[0].strip() for x in gzip.decompress(file.read_bytes()).decode().splitlines() if x
        }
    data = shared(pool_part, sorted(fens)[:most])
    save(POOL, data)
    note(pool=len(data) // SIZE)
    print(f"Pool: {len(data) // SIZE} calm positions of {len(fens)}")


if __name__ == "__main__":
    pool() if sys.argv[1:] == ["pool"] else own()
