"""Two wishes of the owner, measured with Stockfish as the referee.

"Always protect pieces": how often does our move leave a piece or pawn that can be taken for
nothing, and does that cost anything?
"If you attack, have a plan that you will win the attack": how many attacks failed, how often does
the same drop come without an attack, and did our own score believe too much in the attack?

python -m lab.wishes run PART PARTS OUT.jsonl  on GitHub (.github/workflows/study.yml)
python -m lab.wishes tell A.jsonl B.jsonl      the answer in numbers

The games: the last long match, only version 6's side, and its games on Lichess. Nothing here
changes how the engine plays.
"""

import io
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab.ideas_exam import MATCH, value
from lab.match import ROOT, tool

REAL = ROOT / "cloud" / "input" / "version_6.pgn"
WORTH = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
QUICK, DEEP = 150_000, 1_000_000
COSTS, LEVEL, DECIDED = 50, 20, 300  # hundredths of a pawn
DROP, MOVES, BELIEF = 100, 10, 75


def balance(b: chess.Board, us: bool) -> int:
    return sum(WORTH[p.piece_type] * (1 if p.color == us else -1) for p in b.piece_map().values())


def for_nothing(b: chess.Board) -> list[chess.Move]:
    """Captures after which nobody can take back."""
    out = []
    for m in b.legal_moves:
        if b.is_capture(m):
            b.push(m)
            if not any(x.to_square == m.to_square for x in b.legal_moves):
                out.append(m)
            b.pop()
    return out


def taken(b: chess.Board, m: chess.Move) -> int:
    return WORTH[b.piece_type_at(m.to_square) or chess.PAWN]


def aims(b: chess.Board, us: bool) -> int:
    """How many of our pieces look at the squares around their king."""
    king = b.king(not us)
    ring = chess.SquareSet(chess.BB_KING_ATTACKS[king] | chess.BB_SQUARES[king])
    pieces = [s for s, p in b.piece_map().items() if p.color == us and p.piece_type not in {1, 6}]
    return sum(bool(b.attacks(s) & ring) for s in pieces)


def opens_king(b: chess.Board, m: chess.Move) -> bool:
    """A pawn in front of our own king steps forward."""
    us, king = b.turn, b.king(b.turn)
    home = chess.square_rank(king) in ({0, 1} if us else {6, 7})
    near = abs(chess.square_file(king) - chess.square_file(m.from_square)) <= 1
    side = chess.square_file(king) not in {3, 4}
    return b.piece_type_at(m.from_square) == chess.PAWN and home and near and side


def games():
    for file in sorted((ROOT / "cloud" / "games").glob(f"{MATCH}.*.zip")):
        with zipfile.ZipFile(file) as z:
            for name in sorted(z.namelist()):
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    yield "match", game.headers["White"] == "A", game
    if REAL.exists():
        source = io.StringIO(REAL.read_text(encoding="utf-8"))
        while game := chess.pgn.read_game(source):
            yield "Lichess", game.headers["Us"] == "white", game


def said(node: chess.pgn.ChildNode) -> int | None:
    """Our own score, as the match program wrote it down."""
    found = re.match(r"\s*([+-]?\d+\.\d+)/", " ".join(node.comments))
    return round(100 * float(found[1])) if found else None


def loose(sf, b: chess.Board, m: chess.Move) -> dict | None:
    """Our move `m` leaves something that can be taken for nothing. What does Stockfish say?"""
    after = b.copy(stack=False)
    won = taken(b, m) if b.is_capture(m) else 0
    after.push(m)
    free = [x for x in for_nothing(after) if taken(after, x) > won]  # not the end of a trade
    if not free:
        return None
    limit, us = chess.engine.Limit(nodes=DEEP), b.turn
    info = sf.analyse(b, limit)
    best = value(info, us)
    mine = best if info["pv"][0] == m else value(sf.analyse(b, limit, root_moves=[m]), us)
    take = value(sf.analyse(after, limit, root_moves=free), us)
    cost = max(0, best - mine)
    if cost >= COSTS:
        kind = "cost something"
    elif take - mine >= COSTS:
        kind = "protected by tactics"
    elif abs(mine) <= LEVEL:
        kind = "level anyway"
    elif abs(mine) >= DECIDED:
        kind = "decided anyway"
    else:
        kind = "right sacrifice"
    return {
        "what": "loose",
        "kind": kind,
        "piece": max(taken(after, x) for x in free),
        "cost": cost,
        "score": mine,
        "best": info["pv"][0].uci(),
    }


def one(sf, where: str, us: bool, game, number: int) -> list[dict]:
    b, rows, line = game.board(), [], []
    nodes = list(game.mainline())
    for n, node in enumerate(nodes):
        if b.turn == us:
            before = value(sf.analyse(b, chess.engine.Limit(nodes=QUICK), game=number), us)
            place = {"where": where, "game": number, "move": b.fullmove_number}
            place |= {"fen": b.fen(), "played": node.move.uci()}
            row = loose(sf, b, node.move)
            if row:
                rows.append(place | row)
            middle = bool(b.pieces(chess.QUEEN, us)) and len(b.piece_map()) >= 16
            line.append((n, before, place, balance(b, us), opens_king(b, node.move), middle, said(node)))
        b.push(node.move)
    # The material counts four half-moves later, when a trade is over.
    boards, b = [], game.board()
    for node in nodes:
        boards.append((balance(b, us), aims(b, us)))
        b.push(node.move)
    boards.append((balance(b, us), 0))
    quiet_until = -1
    for i, (n, before, place, have, opens, middle, ours) in enumerate(line):
        later = [x[1] for x in line[i + 1 : i + 1 + MOVES]]
        if not middle or i <= quiet_until or len(later) < 3 or abs(before) > DECIDED:
            continue
        end = boards[min(n + 4, len(boards) - 1)]
        aimed = boards[min(n + 2, len(boards) - 1)][1] >= 3
        gave = end[0] <= have - 1
        attack = aimed and (gave or opens)
        row = {"what": "attack" if attack else "other", "gave": gave, "opens": opens, "before": before}
        row |= {"worst": min(later), "last": later[-1], "failed": before - min(later) >= DROP}
        row |= {"said": ours, "dropped_at": later.index(min(later)) + 1}
        rows.append(place | row)
        if attack:
            quiet_until = i + MOVES
    return rows


def run(part: int, parts: int, out: Path) -> None:
    program = str(tool("stockfish/**/stockfish*.exe"))
    with chess.engine.SimpleEngine.popen_uci(program) as sf, out.open("w", encoding="utf-8") as f:
        sf.configure({"Threads": 4, "Hash": 512})
        for number, (where, us, game) in enumerate(games()):
            if number % parts == part:
                for row in one(sf, where, us, game, number):
                    f.write(json.dumps(row) + "\n")
                f.flush()


def tell(rows: list[dict]) -> dict:
    out = {"games": len({r["game"] for r in rows})}
    for where in ("match", "Lichess"):
        mine = [r for r in rows if r["where"] == where]
        free = [r for r in mine if r["what"] == "loose"]
        out[where] = {
            "games": len({r["game"] for r in mine}),
            "left something": len(free),
            **{f"{k}, {p}": n for (k, p), n in sorted(_kinds(free).items())},
        }
        for what in ("attack", "other"):
            some = [r for r in mine if r["what"] == what]
            bad = [r for r in some if r["failed"]]
            known = [r for r in some if r["said"] is not None]
            much = [r for r in bad if r["said"] is not None and r["said"] - r["before"] >= BELIEF]
            out[where][what] = {
                "cases": len(some),
                "failed": len(bad),
                "failed %": round(100 * len(bad) / len(some), 1) if some else None,
                "failed and we believed too much": len(much),
                "believed too much, all": sum(r["said"] - r["before"] >= BELIEF for r in known),
            }
    worst = sorted((r for r in rows if r.get("kind") == "cost something"), key=lambda r: -r["cost"])
    lost = [r for r in rows if r["what"] == "attack" and r["failed"]]
    out["worst loose"], out["failed attacks"] = worst[:8], sorted(lost, key=lambda r: r["worst"])[:8]
    return out


def _kinds(free: list[dict]) -> Counter:
    return Counter((r["kind"], "pawn" if r["piece"] == 1 else "piece") for r in free)


def main() -> None:
    if sys.argv[1] == "run":
        run(int(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))
    else:
        rows = [json.loads(x) for f in sys.argv[2:] for x in Path(f).read_text("utf-8").splitlines()]
        print(json.dumps(tell(rows), indent=1))


if __name__ == "__main__":
    main()
