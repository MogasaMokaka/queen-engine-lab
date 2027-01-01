"""Learning from our lost games. On GitHub's machines only, see lab/cloud.py.

For a network round every lost and drawn game against full-strength Stockfish and on Lichess is
searched for the positions that we judged most wrong. The last network then plays games from
those positions and from positions one or two moves away; Stockfish scores all of them with a
deep search, and the next network trains on them too. One game in six is kept aside: neither
its positions nor anything like them is trained on. They show whether a new network has learned.
"""

import gzip
import json
import os
import random
import shutil
import subprocess
import zlib
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab import promote
from lab.king_defence import points
from lab.match import RESULTS, ROOT, TOOLS, frozen, tool
from lab.safe import write_text
from lab.stats import points_for

HOME = RESULTS / "hard"
FIRST = 7  # the first round that learns from lost games
WRONG = 0.10  # expected points between our score and Stockfish's
LOOK_DEEP, OUR_NODES = 200_000, 30_000  # nodes for each position of a lost game
TEACHER_NODES = 20_000  # for each training position; the other rounds use 3,000
POSITIONS = 1_500_000
VARIANTS = 8  # for each position kept aside


def aside(game: chess.pgn.Game) -> bool:
    """The same answer in every round, so that a kept game is never trained on later."""
    moves = " ".join(m.uci() for m in game.mainline_moves())
    return zlib.crc32((game.headers.get("FEN", "") + moves).encode()) % 6 == 0


def value(info: dict, side: bool) -> float:
    return points(info["score"].pov(side).score(mate_score=3000))


def our_engine(network: Path) -> chess.engine.SimpleEngine:
    engine = chess.engine.SimpleEngine.popen_uci(str(frozen(TOOLS / "builds" / "base-5.exe")))
    options = [x for x in promote.options_for_tests() if not x.startswith(("Network File=", "Syzygy"))]
    engine.configure(dict(x.split("=", 1) for x in ["Hash=64", "QueenStyle=0", "OwnBook=false", *options]))
    engine.configure({"Network File": str(network)})
    return engine


def network(number: int) -> Path:
    return RESULTS / "network" / f"network-{number}.nn"


def wrong_positions(game: chess.pgn.Game, ours, sf) -> list[str]:
    side, board, out = game.headers["White"] == "A", game.board(), []
    for move in game.mainline_moves():
        if board.turn == side and not board.is_check():
            true = value(sf.analyse(board, chess.engine.Limit(nodes=LOOK_DEEP)), side)
            said = value(ours.analyse(board, chess.engine.Limit(nodes=OUR_NODES)), side)
            if abs(true - said) >= WRONG:
                out.append(board.fen())
        board.push(move)
    return out


def from_losses() -> list[str]:
    path = RESULTS / "losses.json"
    found = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return [fen for x in found.values() if not x["aside"] for fen in x["wrong"]]


def similar(fens: list[str], dice: random.Random) -> list[str]:
    out = []
    for fen in fens:
        for _ in range(VARIANTS):
            board = chess.Board(fen)
            for _ in range(dice.randint(0, 3)):
                moves = list(board.legal_moves)
                if not moves:
                    break
                board.push(dice.choice(moves))
            if any(board.legal_moves) and not board.is_check():
                out.append(board.fen())
    return list(dict.fromkeys(out))


def work(number: int, part: int, machines: int, games: list[chess.pgn.Game], out: Path) -> None:
    """One machine: its share of the games, then training positions made from what it found."""
    mine = [g for g in games if points_for(g, "A") in {0, 0.5}][part::machines]
    train, kept = [], []
    last = network(number - 1)
    sf_program = str(tool("stockfish/**/stockfish*.exe"))
    with chess.engine.SimpleEngine.popen_uci(sf_program) as sf, our_engine(last) as ours:
        sf.configure({"Threads": 3, "Hash": 256})
        for g in mine:
            (kept if aside(g) else train).extend(wrong_positions(g, ours, sf))
        held = []
        for fen in similar(kept, random.Random(1000 * number + part)):
            info = sf.analyse(chess.Board(fen), chess.engine.Limit(nodes=LOOK_DEEP))
            score = info["score"].relative.score(mate_score=3000)
            if abs(score) < 1500:
                held.append(f"{fen}|{score}")
    if part == 0:  # what the live bot itself judged wrongly in its lost games, see lab/loss_check.py
        train.extend(from_losses())
    write_text(out / f"seeds_{part:02}.txt", "".join(f"{x}\n" for x in train))
    write_text(out / f"aside_{part:02}.txt", "".join(f"{x}\n" for x in held))
    print(len(mine), "games,", len(train), "wrong positions to train on,", len(held), "kept aside")
    if not train:
        return
    here, starts = ROOT / "games-here", ROOT / "starts.txt"
    starts.write_text("\n".join(train) + "\n", encoding="utf-8")
    count = POSITIONS // machines
    command = [TOOLS / "builds" / "datagen.exe", here, 4, count, starts, last]
    env = {**os.environ, "ONLY_STARTS": "1"}
    subprocess.run([str(x) for x in command], check=True, env=env)
    command = [TOOLS / "builds" / "teacher.exe", "records", here, out, sf_program, 4, TEACHER_NODES]
    subprocess.run([str(x) for x in command], check=True)
    shutil.rmtree(here)


def combine(number: int, new: list[Path]) -> str:
    HOME.mkdir(parents=True, exist_ok=True)
    count = {}
    for kind in ("seeds", "aside"):
        lines = sorted(
            {x for f in new if f.name.startswith(kind) for x in f.read_text(encoding="utf-8").splitlines()}
        )
        count[kind] = len(lines)
        text = "\n".join(lines) + "\n"
        (HOME / f"{kind}-{number}.txt.gz").write_bytes(gzip.compress(text.encode(), mtime=0))
    if not count["seeds"] or not any(f.suffix == ".bin" for f in new):
        raise SystemExit("no positions to learn from")
    return f"{count['seeds']} badly judged positions, {count['aside']} positions kept aside"


def seeds(number: int) -> list[str]:
    path = HOME / f"seeds-{number}.txt.gz"
    return gzip.decompress(path.read_bytes()).decode().split("\n")[:-1] if path.exists() else []


def error(file: Path, lines: list[str]) -> float:
    """The mean distance to Stockfish's scores, in expected points."""
    total = 0.0
    with our_engine(file) as ours:
        for line in lines:
            fen, score = line.split("|")
            board = chess.Board(fen)
            info = ours.analyse(board, chess.engine.Limit(nodes=OUR_NODES // 10))
            total += abs(value(info, board.turn) - points(int(score)))
    return total / len(lines)


def learned(number: int, out: Path) -> None:
    """Did the new network learn? Judged on positions it has never seen."""
    lines = gzip.decompress((HOME / f"aside-{number}.txt.gz").read_bytes()).decode().split("\n")[:-1]
    if not lines:
        raise SystemExit("nothing was kept aside")
    found = {"round": number, "positions": len(lines)}
    found |= {"before": round(error(network(number - 1), lines), 4)}
    found |= {"after": round(error(network(number), lines), 4)}
    write_text(out / f"learned-{number}.log", json.dumps(found, indent=1))
    print(found)
