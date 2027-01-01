"""Two questions of the owner about our real games, answered with Stockfish as the referee.

1. Was there an undefended piece that we could take and did not?
2. In balanced positions, do we push our passed pawns when that is right?

python -m lab.position_study collect GAMES.pgn         on the laptop: our games, without names
python -m lab.position_study look PART PARTS OUT.jsonl on GitHub (.github/workflows/study.yml)
python -m lab.position_study tell A.jsonl B.jsonl      the answer in numbers

A choice counts as wrong when it costs WRONG or more, in hundredths of a pawn. Stockfish only
judges; nothing here changes how the engine plays.
"""

import io
import json
import sys
from collections import Counter
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab.match import ROOT, tool

GAMES = ROOT / "cloud" / "input" / "own_games.pgn"
NODES, WRONG, BALANCED, MIDDLE = 1_500_000, 50, 100, 15
# Positions somebody asked about: looked at longer, with the best answers.
ASKED = {"7.Bd2 in the Catalan": "d4 Nf6 c4 c6 Nf3 e6 g3 d5 Bg2 dxc4 Ne5 Bb4+ Bd2"}


def free_pieces(b: chess.Board) -> list[chess.Move]:
    """Captures of a piece, not a pawn, that nobody defends."""
    out = []
    for m in b.legal_moves:
        if b.piece_type_at(m.to_square) in {None, chess.PAWN}:
            continue
        b.push(m)
        if not any(x.to_square == m.to_square for x in b.legal_moves):
            out.append(m)
        b.pop()
    return out


def passed(b: chess.Board, sq: int, us: bool) -> bool:
    file, rank = chess.square_file(sq), chess.square_rank(sq)
    for other in b.pieces(chess.PAWN, not us):
        ahead = chess.square_rank(other) > rank if us else chess.square_rank(other) < rank
        if ahead and abs(chess.square_file(other) - file) <= 1:
            return False
    return True


def pushes(b: chess.Board) -> list[chess.Move]:
    """Steps forward of our passed pawns."""
    pawns = [s for s in b.pieces(chess.PAWN, b.turn) if passed(b, s, b.turn)]
    return [m for m in b.legal_moves if m.from_square in pawns and not b.is_capture(m)]


def collect(text: str) -> str:
    out, source = [], io.StringIO(text)
    while game := chess.pgn.read_game(source):
        us = "white" if game.headers["White"].lower() == "jaqcusbot" else "black"
        clean = chess.pgn.Game()
        for key in list(clean.headers):
            del clean.headers[key]
        clean.headers["Id"], clean.headers["Us"] = game.headers["GameId"], us
        clean.add_line(game.mainline_moves())
        out.append(str(clean))
    return "\n\n".join(out) + "\n"


def judge(sf, b: chess.Board, played: chess.Move, **more) -> dict:
    limit = chess.engine.Limit(nodes=NODES)

    def score(info: dict) -> int:
        return info["score"].pov(b.turn).score(mate_score=3000)

    info = sf.analyse(b, limit, **more)
    best = info["pv"][0]
    mine = score(info) if best == played else score(sf.analyse(b, limit, root_moves=[played], **more))
    return {"best": best.uci(), "score": score(info), "cost": max(0, score(info) - mine)}


def look(part: int, parts: int, out: Path) -> None:
    source, number = io.StringIO(GAMES.read_text(encoding="utf-8")), -1
    program = str(tool("stockfish/**/stockfish*.exe"))
    with chess.engine.SimpleEngine.popen_uci(program) as sf, out.open("w") as f:
        sf.configure({"Threads": 4, "Hash": 512})
        if part == 0:
            for name, line in ASKED.items():
                b = chess.Board()
                for m in line.split():
                    b.push_san(m)
                found = sf.analyse(b, chess.engine.Limit(nodes=60_000_000), multipv=4)
                best = [(b.san(x["pv"][0]), x["score"].pov(b.turn).score(mate_score=3000)) for x in found]
                f.write(json.dumps({"asked": name, "best": best}) + "\n")
        while game := chess.pgn.read_game(source):
            number += 1
            if number % parts != part:
                continue
            us, b = game.headers["Us"] == "white", chess.Board()
            for m in game.mainline_moves():
                free, push = (free_pieces(b), pushes(b)) if b.turn == us else ([], [])
                if free or push and b.fullmove_number >= MIDDLE:
                    row = {"id": game.headers["Id"], "move": b.fullmove_number, "fen": b.fen()}
                    row |= {"played": m.uci(), "free": [x.uci() for x in free]}
                    row |= {"push": [x.uci() for x in push], **judge(sf, b, m, game=number)}
                    f.write(json.dumps(row) + "\n")
                    f.flush()
                b.push(m)


def rank_of(row: dict, move: str) -> int:
    """How far the pawn has come after this move: 8 is the promotion."""
    rank = int(move[3])
    return rank if row["fen"].split()[1] == "w" else 9 - rank


def tell(rows: list[dict]) -> dict:
    rows = [r for r in rows if "asked" not in r]
    free = [r for r in rows if r["free"]]
    left = [r for r in free if r["played"] not in r["free"]]
    level = [r for r in rows if r["push"] and abs(r["score"]) <= BALANCED and r["move"] >= MIDDLE]
    right = [r for r in level if r["best"] in r["push"]]
    missed = [r for r in right if r["played"] not in r["push"]]
    wrong = [r for r in level if r["best"] not in r["push"] and r["played"] in r["push"]]

    def bad(some: list[dict]) -> list[dict]:
        return sorted((r for r in some if r["cost"] >= WRONG), key=lambda r: -r["cost"])

    others = [r for r in level if r not in right and r not in wrong]
    return {
        "free": len(free),
        "left": len(left),
        "left_wrongly": bad(left),
        "level": len(level),
        "push_was_best": len(right),
        "not_pushed": len(missed),
        "not_pushed_wrongly": bad(missed),
        "pushed_wrongly": bad(wrong),
        "other_mistakes": len(bad(others)),
        "others": len(others),
        "missed_by_rank": dict(Counter(rank_of(r, r["best"]) for r in bad(missed))),
    }


def main() -> None:
    what = sys.argv[1]
    if what == "collect":
        sys.stdout.write(collect(Path(sys.argv[2]).read_text(encoding="utf-8")))
    elif what == "look":
        look(int(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))
    else:
        rows = [json.loads(x) for f in sys.argv[2:] for x in Path(f).read_text().splitlines()]
        print(json.dumps(tell(rows) | {"asked": [r for r in rows if "asked" in r]}, indent=1))


if __name__ == "__main__":
    main()
