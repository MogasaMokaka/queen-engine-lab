"""How well do we defend our king? Our moves and scores against full-strength Stockfish.

python -m lab.king_defence study     compare us with a deep Stockfish search and group the mistakes
python -m lab.king_defence labels    collect many positions and let Stockfish score them, for tuning
python -m lab.king_defence tune      fit the king-safety numbers to those scores

Positions come from our own games only: every live loss, and test games without queen style.
Each step continues where it stopped.
"""

import argparse
import json
import random
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine

from bot.settings import GAMES
from lab.match import PRACTICE, RESULTS, ROOT, TOOLS, tool
from lab.match import WORK as LARGE
from lab.safe import write_text
from lab.stats import read_games

HOME = RESULTS / "king_defence"
WORK = LARGE / "king-defence"  # large files stay outside the repository
WANTED = 2_200  # king attacks from test games, besides every move of every live loss
OUR_NODES = 1_000_000  # about what one move gets in a live game
MORE_NODES = 8_000_000
DEEP = 4_000_000  # Stockfish
CHECK = 2_000_000
if PRACTICE:
    OUR_NODES, MORE_NODES, DEEP, CHECK = 50_000, 100_000, 200_000, 100_000
MISTAKE = 0.06  # expected points lost
# folder: the sides that played without the queen-first style
SOURCES = {
    "K_king_threats": "B",
    "L_clock_3": "AB",
    "S_clock_plan": "AB",
    "C_3min": "AB",
    "C_5min": "AB",
    "D_3min": "AB",
    "D_5min": "AB",
    "H_live_vs_test": "AB",
    "H_no_ponder": "AB",
    "B_style25": "B",
    "B_style50": "B",
    "B_style75": "B",
}
LESS_PRUNING = {
    "P FUTILITY_BASE": 250,
    "P FUTILITY_STEP": 180,
    "P SEE_QUIET": 120,
    "P LMR_BASE": 0,
    "P LMR_DIVISOR": 350,
}
GROUPS = {
    "castling": "castled too late",
    "shield": "weakened the pawns in front of the king",
    "pruning": "skipped the defensive move in the search",
    "late": "saw the attack too late",
    "defenders": "had too few defenders beside the king",
    "score": "judged the position wrongly",
}


def points(cp: int) -> float:
    return 1 / (1 + 10 ** (-cp / 400))


def ring(board: chess.Board, side: bool) -> chess.SquareSet:
    king = board.king(side)
    return chess.SquareSet(chess.BB_KING_ATTACKS[king] | chess.BB_SQUARES[king])


def attackers(board: chess.Board, side: bool) -> int:
    """Enemy pieces, pawns not counted, that hit squares beside this side's king."""
    near = ring(board, side)
    men = board.occupied_co[not side] & ~board.pawns & ~board.kings
    return sum(bool(board.attacks(sq) & near) for sq in chess.SquareSet(men))


def under_attack(board: chess.Board, side: bool) -> bool:
    return bool(board.pieces(chess.QUEEN, not side)) and attackers(board, side) >= 2


def shield(board: chess.Board, side: bool) -> int:
    """Pawns on the two ranks in front of the king, on his and the next files."""
    king = board.king(side)
    f, r = chess.square_file(king), chess.square_rank(king)
    step = 1 if side else -1
    count = 0
    for file in range(max(0, f - 1), min(7, f + 1) + 1):
        for rank in (r + step, r + 2 * step):
            if 0 <= rank < 8 and board.piece_at(chess.square(file, rank)) == chess.Piece(chess.PAWN, side):
                count += 1
    return count


def defenders(board: chess.Board, side: bool) -> int:
    men = board.occupied_co[side] & ~board.pawns & ~board.kings
    king = board.king(side)
    return sum(chess.square_distance(sq, king) <= 2 for sq in chess.SquareSet(men))


def every_position():
    """(position, name of the game, is it a live loss) for our moves in our own games."""
    for path in sorted(GAMES.glob("*.pgn")):
        for game in read_games([path]):
            ours = game.headers["White"] == "jaqcusbot"
            lost = game.headers["Result"] == ("0-1" if ours else "1-0")
            for node in game.mainline():
                board = node.parent.board()
                if board.turn == ours:
                    yield board, game.headers["GameId"], lost
    for folder, sides in SOURCES.items():
        for file in sorted((ROOT / "lab" / "results" / "pgn" / folder).glob("*.pgn")):
            for n, game in enumerate(read_games([file])):
                names = {True: game.headers["White"], False: game.headers["Black"]}
                for node in game.mainline():
                    board = node.parent.board()
                    if names[board.turn] in sides:
                        yield board, f"{folder}-{file.stem}-{n}", False


def collect() -> list[dict]:
    """Every move of the live losses, and a random choice from the test games."""
    saved = HOME / "positions.json"
    if saved.exists():
        return json.loads(saved.read_text(encoding="utf-8"))
    live, rest, last = [], {}, {}
    for board, name, lost in every_position():
        if PRACTICE and len(live) + len(rest) >= 6:
            break
        # The losing move often comes before the attack is visible, so a live loss counts whole.
        if not lost and (
            board.fullmove_number < 6 or board.is_check() or not under_attack(board, board.turn)
        ):
            continue
        key = (name, board.turn)
        if not lost and board.ply() - last.get(key, -99) < 8:
            continue
        last[key] = board.ply()
        item = {"fen": board.fen(), "game": name, "live": lost}
        if lost:
            live.append(item)
        else:
            rest.setdefault(key, []).append(item)
    dice = random.Random(1)
    # At most three a game and side, so no single game counts too much.
    chosen = [x for v in rest.values() for x in dice.sample(v, min(3, len(v)))]
    dice.shuffle(chosen)
    out = live + chosen[:WANTED]
    HOME.mkdir(parents=True, exist_ok=True)
    write_text(saved, json.dumps(out, indent=0))
    return out


class Pair:
    """One of our engines and one Stockfish, used by one thread."""

    def __init__(self) -> None:
        # Versions 1 and 2 ignore changes to their reduction numbers, so the newest build.
        self.ours = chess.engine.SimpleEngine.popen_uci(str(TOOLS / "builds" / "base-5.exe"))
        self.ours.configure({"Hash": 64, "QueenStyle": 0, "OwnBook": False})
        self.usual = {k: int(self.ours.options[k].default) for k in LESS_PRUNING}
        self.sf = chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe")))
        self.sf.configure({"Hash": 64})

    def think(self, board: chess.Board, **limit) -> tuple[chess.Move, int, int]:
        info = self.ours.analyse(board, chess.engine.Limit(**limit), game=object())
        return info["pv"][0], info["score"].relative.score(mate_score=3000), info["depth"]

    def judge(self, board: chess.Board, move: chess.Move, best: int) -> float:
        """Expected points this move gives away."""
        info = self.sf.analyse(board, chess.engine.Limit(nodes=CHECK), root_moves=[move], game=object())
        return max(0.0, points(best) - points(info["score"].relative.score(mate_score=3000)))

    def close(self) -> None:
        self.ours.close()
        self.sf.close()


def study_one(p: Pair, item: dict) -> dict:
    board = chess.Board(item["fen"])
    us = board.turn
    info = p.sf.analyse(board, chess.engine.Limit(nodes=DEEP), game=object())
    best, right = info["pv"][0], info["score"].relative.score(mate_score=3000)
    move, score, depth = p.think(board, nodes=OUR_NODES)
    cost = 0.0 if move == best else p.judge(board, move, right)
    out = {**item, "best": best.uci(), "sf": right, "move": move.uci(), "score": score, "depth": depth}
    out |= {"cost": round(cost, 4), "groups": []}
    if cost < MISTAKE:
        return out
    groups = out["groups"]
    king = board.king(us)
    central = chess.square_file(king) in (3, 4, 5) and chess.square_rank(king) == (0 if us else 7)
    if central and (board.is_castling(best) or board.has_castling_rights(us)):
        groups.append("castling")
    after = board.copy()
    after.push(move)
    better = board.copy()
    better.push(best)
    if shield(after, us) < shield(board, us) and shield(better, us) >= shield(board, us):
        groups.append("shield")
    # The same depth with less pruning: does the engine then see it?
    p.ours.configure(LESS_PRUNING)
    careful, _, _ = p.think(board, depth=depth, nodes=MORE_NODES)
    p.ours.configure(p.usual)
    if careful != move and p.judge(board, careful, right) < MISTAKE / 2:
        groups.append("pruning")
    longer, _, _ = p.think(board, nodes=MORE_NODES)
    if longer != move and p.judge(board, longer, right) < MISTAKE / 2:
        groups.append("late")
    if defenders(better, us) > defenders(after, us) or (
        defenders(board, us) <= 1 and attackers(board, us) >= 3
    ):
        groups.append("defenders")
    if points(score) - points(right) > 0.1 or not groups:
        groups.append("score")
    return out


def study(threads: int) -> None:
    items = collect()
    path = HOME / "study.jsonl"
    done = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                done.append(json.loads(line))
            except ValueError:
                continue  # the last line before a power cut
    known = {x["fen"] for x in done}
    todo = [x for x in items if x["fen"] not in known]
    print(f"{len(items)} positions, {len(todo)} to go", flush=True)
    lock, local, pairs = threading.Lock(), threading.local(), []

    def work(item: dict) -> None:
        if not hasattr(local, "pair"):
            local.pair = Pair()
            pairs.append(local.pair)
        result = study_one(local.pair, item)
        with lock, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(result) + "\n")
            done.append(result)
            if len(done) % 100 == 0:
                print(f"{len(done)} positions compared", flush=True)

    try:
        with ThreadPoolExecutor(threads) as pool:
            list(pool.map(work, todo))
    finally:
        for p in pairs:
            p.close()
    report(done)


def report(done: list[dict]) -> dict:
    # Positions that are lost or won whatever we play teach nothing about defence.
    fair = [x for x in done if abs(x["sf"]) < 600]
    wrong = [x for x in fair if x["cost"] >= MISTAKE]
    main_group = Counter(x["groups"][0] for x in wrong)
    any_group = Counter(g for x in wrong for g in x["groups"])
    out = {
        "positions": len(done),
        "balanced": len(fair),
        "mistakes": len(wrong),
        "average_cost": round(sum(x["cost"] for x in fair) / max(len(fair), 1), 4),
        "too_hopeful": round(sum(points(x["score"]) - points(x["sf"]) for x in fair) / max(len(fair), 1), 4),
        "groups": dict(any_group.most_common()),
        "first_group": dict(main_group.most_common()),
        "under_attack": sum(under_attack(chess.Board(x["fen"]), " w " in x["fen"]) for x in done),
        "live_mistakes": [x for x in wrong if x["live"]],
    }
    write_text(HOME / "report.json", json.dumps(out, indent=1))
    print(f"{len(done)} positions, {len(fair)} still open, {len(wrong)} mistakes")
    for g, n in any_group.most_common():
        print(f"{n:5} {GROUPS[g]}")
    return out


def biggest() -> str:
    """The largest group of mistakes in plain words, for messages."""
    there = ROOT.parent / "queen-engine-lab" / "cloud" / "results" / "king_defence"  # studied on GitHub
    path = next((p for p in (HOME / "report.json", there / "report.json") if p.exists()), None)
    if path is None:
        return ""
    groups = json.loads(path.read_text(encoding="utf-8"))["groups"]
    return GROUPS[max(groups, key=groups.get)] if groups else ""


def labels(threads: int) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    source, out = WORK / "positions.txt", WORK / "labels.txt"
    if not source.exists():
        dice = random.Random(2)
        lines = set()
        for board, name, _ in every_position():
            if board.fullmove_number < 6 or board.is_check():
                continue
            if PRACTICE and len(lines) >= 150:
                break
            pressed = under_attack(board, board.turn) or under_attack(board, not board.turn)
            # Every king attack, and about one in four of all other positions.
            if pressed or dice.random() < 0.25:
                lines.add(f"{board.fen()}|{'king' if pressed else 'other'}:{name}")
        write_text(source, "\n".join(sorted(lines)) + "\n")
    program = TOOLS / "builds" / "teacher.exe"
    sf = tool("stockfish/**/stockfish*.exe")
    command = [program, "fens", source, out, sf, threads, 4_000 if PRACTICE else 40_000]
    subprocess.run([str(x) for x in command], check=True)


NUMBERS = [
    *["KING_THREATS", "KING_CENTRE", "KING_DANGER", "KING_DANGER_MOST", "KING_BY_KNIGHT", "KING_BY_BISHOP"],
    *["KING_BY_ROOK", "KING_BY_QUEEN", "KING_ATTACKER", "KING_HOLE", "KING_HOLE_ALONE", "KING_DEFENDER"],
    *["WEAK_SQUARE", "CHECK_KNIGHT", "CHECK_BISHOP", "CHECK_ROOK", "CHECK_QUEEN", "KING_THREATS_MOST"],
]


def tune(threads: int) -> int:
    program = TOOLS / "builds" / "tune.exe"
    command = [program, WORK / "labels.txt", HOME / "tuned.txt", threads, *NUMBERS]
    lines = []
    with subprocess.Popen([str(x) for x in command], stdout=subprocess.PIPE, text=True) as run:
        for line in run.stdout or []:
            print(line, end="", flush=True)  # the worker looks for signs of life
            lines.append(line)
    write_text(HOME / "tuning.log", "".join(lines))
    # 3: it did not help on the positions kept aside. That is a result, not a failure.
    return 0 if run.returncode == 3 else run.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["study", "labels", "tune"])
    ap.add_argument("--concurrency", type=int, default=10)
    a = ap.parse_args()
    if a.what == "tune":
        return tune(a.concurrency)
    {"study": study, "labels": labels}[a.what](a.concurrency)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
