"""Our engine looks for early queen setups by itself.

At each of our turns every legal move is scored by a search of the position it leads to
(our engine as a normal engine, QueenStyle 0). Moves within the limit of the best one stay.
The other side answers with the moves people really play most, taken from Lichess's free
games. A path ends when our queen comes out; that queen move and every move of ours before
it are then searched again much deeper. Rare lines are preferred.

All scores are saved at once, so the work can be stopped at any moment and goes on later.
Result: queen-tools/discovery/lines.json, best candidates first.
"""

import argparse
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import chess
import chess.engine

from lab.match import TOOLS
from lab.opening_db import load, played
from lab.safe import write_text

FOLDER = TOOLS / "discovery"
ENGINE = TOOLS / "builds" / "part-a.exe"
QUICK, DEEP = 120_000, 4_000_000  # nodes for each move
LIMIT = 0.5  # pawns, for each of our moves against the best one
LAST_MOVE = 5  # the queen is out by our fifth move
WIDTH = 60  # positions kept after each move and colour
REPLIES = 3
SHARE = 0.10  # a reply is common when at least this part of the games has it


@dataclass
class Path_:
    board: chess.Board
    sans: list[str] = field(default_factory=list)
    reach: float = 1.0  # how often opponents let us get here
    rarity: float = 1.0  # how unusual our own moves are, smaller is rarer
    lost: float = 0.0  # what our moves cost together


class Judge:
    """Scores from our engine, remembered in a small database."""

    def __init__(self, jobs: int) -> None:
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(FOLDER / "scores.db", check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS scores (build TEXT, epd TEXT, nodes INTEGER, cp INTEGER,"
            " PRIMARY KEY (build, epd, nodes))"
        )
        self.build = hashlib.sha256(ENGINE.read_bytes()).hexdigest()[:12]
        self.lock = threading.Lock()
        self.local = threading.local()
        self.engines: list[chess.engine.SimpleEngine] = []
        self.pool = ThreadPoolExecutor(jobs)

    def engine(self) -> chess.engine.SimpleEngine:
        if not hasattr(self.local, "engine"):
            self.local.engine = chess.engine.SimpleEngine.popen_uci(str(ENGINE))
            self.local.engine.configure({"Hash": 64, "QueenStyle": 0, "OwnBook": False})
            with self.lock:
                self.engines.append(self.local.engine)
        return self.local.engine

    def score(self, board: chess.Board, nodes: int) -> int:
        """Centipawns for the side to move."""
        if board.is_checkmate():
            return -10_000
        if board.is_game_over():
            return 0
        key = (self.build, board.epd(), nodes)
        with self.lock:
            row = self.db.execute("SELECT cp FROM scores WHERE build=? AND epd=? AND nodes=?", key).fetchone()
        if row:
            return row[0]
        info = self.engine().analyse(board, chess.engine.Limit(nodes=nodes), game=object())
        cp = info["score"].relative.score(mate_score=10_000)
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO scores VALUES (?, ?, ?, ?)", (*key, cp))
        return cp

    def after(self, board: chess.Board, move: chess.Move, nodes: int) -> int:
        """The mover's score for one move."""
        child = board.copy(stack=False)
        child.push(move)
        return -self.score(child, nodes)

    def losses(self, board: chess.Board, moves: list[chess.Move], nodes: int) -> dict[chess.Move, float]:
        scores = dict(zip(moves, self.pool.map(lambda m: self.after(board, m, nodes), moves), strict=True))
        best = max(scores.values())
        return {m: (best - s) / 100 for m, s in scores.items()}

    def close(self) -> None:
        self.pool.shutdown()
        for e in self.engines:
            e.quit()
        self.db.close()


def replies(board: chess.Board, judge: Judge) -> list[tuple[str, float]]:
    """The answers we must expect, with their share of the games."""
    known = played(board)
    total = sum(known.values())
    if total >= 30:
        common = [(san, n / total) for san, n in known.items() if n / total >= SHARE][:REPLIES]
        if common:
            return common
    losses = judge.losses(board, list(board.legal_moves), QUICK)
    return [(board.san(min(losses, key=losses.get)), 1.0)]


def rarity(board: chess.Board, move: chess.Move) -> float:
    """Share of the games in which people choose our move here. Unknown counts as very rare."""
    known = played(board)
    total = sum(known.values())
    return (known.get(board.san(move), 0) + 0.5) / (total + 50)


def queen_moves_open(board: chess.Board, side: chess.Color) -> int:
    """How many empty squares our queen reaches: more means her way is open."""
    queens = board.pieces(chess.QUEEN, side)
    return sum(len(board.attacks(q) & ~chess.SquareSet(board.occupied)) for q in queens)


def step(path: Path_, side: chess.Color, judge: Judge) -> tuple[list[Path_], list[Path_]]:
    """One move of ours and the common answers. Returns (queen is out, go on)."""
    board = path.board
    losses = judge.losses(board, list(board.legal_moves), QUICK)
    # The quick score is noisy, so it may be a little over the limit; the deep one decides.
    good = [m for m in losses if losses[m] <= LIMIT + 0.15]
    queen = [m for m in good if board.piece_type_at(m.from_square) == chess.QUEEN and not board.is_capture(m)]
    queen += [m for m in good if board.piece_type_at(m.from_square) == chess.QUEEN and board.is_capture(m)]

    def opens(m: chess.Move) -> int:
        child = board.copy(stack=False)
        child.push(m)
        return queen_moves_open(child, side)

    others = sorted((m for m in good if m not in queen), key=lambda m: (-opens(m), losses[m]))[:6]
    out, on = [], []
    for m in queen + others:
        child = board.copy(stack=False)
        san = child.san_and_push(m)
        new = Path_(
            child,
            [*path.sans, san],
            path.reach,
            path.rarity * rarity(board, m),
            path.lost + losses[m],
        )
        if m in queen:
            out.append(new)
            continue
        for reply, share in replies(child, judge):
            after = child.copy(stack=False)
            after.push_san(reply)
            on.append(Path_(after, [*new.sans, reply], new.reach * share, new.rarity, new.lost))
    return out, on


def value(p: Path_) -> float:
    """Often reachable, rarely played, and sound."""
    return p.reach * p.rarity**-0.25 * max(1.2 - p.lost, 0.05)


def deep_check(p: Path_, side: chess.Color, judge: Judge) -> list[float] | None:
    """Loss of each of our moves at full depth, or None when one is over the limit."""
    board = chess.Board()
    found = []
    for san in p.sans:
        move = board.parse_san(san)
        if board.turn == side:
            quick = judge.losses(board, list(board.legal_moves), QUICK)
            rivals = sorted(quick, key=quick.get)[:4]
            loss = judge.losses(board, list({*rivals, move}), DEEP)[move]
            if loss > LIMIT:
                return None
            found.append(loss)
        board.push(move)
    return found


def discover(side: chess.Color, judge: Judge, wanted: int) -> list[dict]:
    colour = "white" if side else "black"
    start = Path_(chess.Board())
    front = [start]
    if not side:
        front = []
        for san, share in list(replies_first())[:4]:
            b = chess.Board()
            b.push_san(san)
            front.append(Path_(b, [san], share))
    finished: list[Path_] = []
    for number in range(1, LAST_MOVE + 1):
        nexts: dict[str, Path_] = {}
        for p in front:
            out, on = step(p, side, judge)
            finished += out
            for q in on:
                key = q.board.epd()
                if key not in nexts or value(q) > value(nexts[key]):
                    nexts[key] = q
        # Keep different first moves alive: no family may fill the whole list.
        front, families = [], {}
        for q in sorted(nexts.values(), key=value, reverse=True):
            family = " ".join(q.sans[: 2 if side else 3])
            if families.get(family, 0) < WIDTH // 5:
                families[family] = families.get(family, 0) + 1
                front.append(q)
        front = front[:WIDTH]
        print(
            f"{colour} move {number}: {len(finished)} queen setups, {len(front)} positions go on", flush=True
        )

    lines, used = [], {}
    for p in sorted(finished, key=value, reverse=True):
        if len(lines) >= wanted:
            break
        # A setup is where the queen goes after which first moves of ours.
        ours = p.sans[0 if side else 1 :: 2]
        setup = (p.sans[0], ours[0], ours[-1])
        if used.get(setup, 0) >= 2 or used.get(setup[:2], 0) >= 5:
            continue
        losses = deep_check(p, side, judge)
        if losses is None:
            continue
        used[setup] = used.get(setup, 0) + 1
        used[setup[:2]] = used.get(setup[:2], 0) + 1
        before = chess.Board()
        for san in p.sans[:-1]:
            before.push_san(san)
        known = played(before)
        lines.append(
            {
                "side": colour,
                "moves": p.sans,
                "losses": [round(x, 2) for x in losses],
                "reach": round(p.reach, 4),
                "games_before_queen_move": sum(known.values()),
                "games_with_queen_move": known.get(p.sans[-1], 0),
            }
        )
        print(f"{colour}: {' '.join(p.sans)} losses {lines[-1]['losses']}", flush=True)
    return lines


def replies_first() -> list[tuple[str, float]]:
    known = played(chess.Board())
    total = sum(known.values())
    return [(san, n / total) for san, n in known.items()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--wanted", type=int, default=24, help="lines for each colour")
    a = ap.parse_args()
    judge = Judge(a.concurrency)
    lines = [x for side in (chess.WHITE, chess.BLACK) for x in discover(side, judge, a.wanted)]
    judge.close()
    note = {"source": load()["source"], "games": load()["games"], "limit": LIMIT, "lines": lines}
    write_text(FOLDER / "lines.json", json.dumps(note, indent=1))
    print(f"{len(lines)} lines saved")


if __name__ == "__main__":
    main()
