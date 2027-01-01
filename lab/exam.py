"""A fixed exam for networks: quiet middlegames and endgames with deep Stockfish scores.

python -m lab.exam make PART PARTS OUT.jsonl    on GitHub (.github/workflows/exam.yml)
python -m lab.exam early PART PARTS OUT.jsonl   the same for moves 5 to 12
python -m lab.exam join NAME A.jsonl B.jsonl    writes lab/NAME.jsonl, once and for all
python -m lab.exam mark ENGINE NET...           each network's error on both parts

The positions come from the long matches of 29 December, at most one of each kind from a game. They
must never be used for training. What counts is what the network alone says, without any search, so
the exam shows where its judgement is weak. It does not replace a match: speed does not count here.
exam_early.jsonl has positions from moves 5 to 12. Our trainings leave out the first 16 half moves,
so nobody knew how good the networks are there.
"""

import io
import json
import random
import subprocess
import sys
import zipfile
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab import game_store
from lab.hard import points
from lab.match import ROOT, tool

PAWN_EXAM = ROOT / "lab" / "exam_pawns.jsonl"
PAWNS = {"all": "all", "weak": "making a weak pawn", "break": "a break", "other": "other"}
EXAMS = (ROOT / "lab" / "exam.jsonl", ROOT / "lab" / "exam_early.jsonl")
NAMES = {"middle": "middlegame", "end": "endgame", "early": "moves 5-12"}
FROM = ("Z_long_2026-12-29-evening", "Z_long_2026-12-29-late")
EACH, NODES, DECIDED = 1000, 10_000_000, 700
SCALES = [x / 20 for x in range(8, 41)]


def kind(b: chess.Board, early: bool = False) -> str:
    """By the pieces on the board, without kings and pawns, of both sides together."""
    if early:
        return "early" if 5 <= b.fullmove_number <= 12 else ""
    pieces = sum(p.piece_type not in {chess.PAWN, chess.KING} for p in b.piece_map().values())
    if pieces <= 4 and b.occupied.bit_count() >= 6:
        return "end"
    return "middle" if pieces >= 6 and b.fullmove_number >= 12 else ""


def games() -> list[str]:
    out = []
    for file in sorted(p for n in FROM for p in game_store.zips(n)):
        with zipfile.ZipFile(file) as z:
            for name in sorted(z.namelist()):
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    out.append(game)
    return out


def quiet(b: chess.Board, best: chess.Move) -> bool:
    return not (b.is_check() or b.is_capture(best) or best.promotion or b.gives_check(best))


def make(part: int, parts: int, out: Path, early: bool = False) -> None:
    program = str(tool("stockfish/**/stockfish*.exe"))
    count = {"early": 0} if early else {"middle": 0, "end": 0}
    with chess.engine.SimpleEngine.popen_uci(program) as sf, out.open("w") as f:
        sf.configure({"Threads": 4, "Hash": 1024})
        for number, game in enumerate(games()):
            if number % parts != part:
                continue
            chance, found = random.Random(number), {k: [] for k in count}
            b = game.board()
            for m in game.mainline_moves():
                b.push(m)
                if (k := kind(b, early)) and not b.is_check():
                    found[k].append(b.fen())
            for k, fens in found.items():
                for fen in chance.sample(fens, min(4, len(fens))):  # until one of them is quiet
                    if count[k] >= EACH // parts:
                        break
                    board = chess.Board(fen)
                    first = sf.analyse(board, chess.engine.Limit(nodes=200_000))
                    score = first["score"].white().score(mate_score=5000)
                    if abs(score) > DECIDED or not quiet(board, first["pv"][0]):
                        continue
                    info = sf.analyse(board, chess.engine.Limit(nodes=NODES))
                    score = info["score"].pov(board.turn).score(mate_score=5000)
                    f.write(json.dumps({"kind": k, "fen": fen, "score": score}) + "\n")
                    f.flush()
                    count[k] += 1
                    break


def answers(engine: str, net: str, fens: list[str]) -> list[int]:
    """What the network alone says, in hundredths of a pawn for the side to move."""
    asked = [f"setoption name Network File value {net}"]
    asked += [x for fen in fens for x in (f"position fen {fen}", "eval")]
    run = subprocess.run([engine], input="\n".join([*asked, "quit", ""]), capture_output=True, text=True)
    said = [int(x.split()[1]) for x in run.stdout.splitlines() if x.startswith("network ")]
    if len(said) != len(fens):
        raise SystemExit(f"{net}: {len(said)} answers to {len(fens)} questions")
    return said


def mistake(said: list[int], true: list[int], scale: float = 1.0) -> float:
    """The mean distance in expected points."""
    return sum(abs(points(a * scale) - points(b)) for a, b in zip(said, true, strict=True)) / len(true)


def pawn_moves(rows: list[dict], best: list[int], other: list[int]) -> str:
    """The owner's idea: how often the network prefers the right move to a clearly worse pawn move.
    Both scores are the opponent's, so the lower one is better for us."""
    shown = []
    for k, name in PAWNS.items():
        right = [a < b for a, b, r in zip(best, other, rows, strict=True) if k in ("all", r["kind"])]
        if right:
            shown.append(f"{name} {100 * sum(right) / len(right):.1f}% of {len(right)}")
    return "pawn moves judged rightly: " + ", ".join(shown)


def mark(engine: str, nets: list[str]) -> None:
    rows = [json.loads(x) for file in EXAMS if file.exists() for x in file.read_text().splitlines()]
    pawns = [json.loads(x) for x in PAWN_EXAM.read_text().splitlines()] if PAWN_EXAM.exists() else []
    print("error in expected points; in brackets: with the scores stretched to fit best")
    for net in nets:
        said, shown = answers(engine, net, [r["fen"] for r in rows]), []
        for k, name in NAMES.items():
            a = [x for x, r in zip(said, rows, strict=True) if r["kind"] == k]
            b = [r["score"] for r in rows if r["kind"] == k]
            if b:
                best = min(SCALES, key=lambda s, a=a, b=b: mistake(a, b, s))
                shown.append(f"{name} {mistake(a, b):.4f} ({mistake(a, b, best):.4f} x{best:.2f})")
        print(f"{Path(net).name:24}", " | ".join(shown))
        if pawns:
            both = answers(engine, net, [r[k] for k in ("best", "chance") for r in pawns])
            print(" " * 24, pawn_moves(pawns, both[: len(pawns)], both[len(pawns) :]))


def main() -> None:
    what, more = sys.argv[1], sys.argv[2:]
    if what in {"make", "early"}:
        make(int(more[0]), int(more[1]), Path(more[2]), what == "early")
    elif what == "join":
        target = ROOT / "lab" / f"{more[0]}.jsonl"
        if target not in EXAMS or target.exists():
            raise SystemExit("an exam that exists never changes")
        text = "".join(Path(x).read_text() for x in more[1:])
        target.write_text(text, encoding="utf-8", newline="\n")
        kinds = [json.loads(x)["kind"] for x in text.splitlines()]
        print({k: kinds.count(k) for k in NAMES})
    else:
        mark(more[0], more[1:])


if __name__ == "__main__":
    main()
