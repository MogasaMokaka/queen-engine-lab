"""Were our draws right? Stockfish looks deeply at our turns in the first round of each repetition.
With the 50-move rule it looks at all our turns since the last capture or pawn move, and deeper
at the best chances. On GitHub only, started by a new list from the laptop (bot/draws.py).
"""

import json

import chess
import chess.engine

from lab import cloud, stamp
from lab.match import RESULTS, TOOLS, tool
from lab.safe import write_text

NODES, QUICK = 40_000_000, 8_000_000
CHANCES = 5  # of the 50 turns: the ones that looked best
INPUT, OUTPUT = cloud.CLOUD / "input" / "draws.json", RESULTS / "draws.json"


def others(board: chess.Board, played: chess.Move, checks: bool) -> list[chess.Move]:
    """The ways not to repeat: with endless checks every move without check, else any other move."""
    if checks:
        return [m for m in board.legal_moves if not board.gives_check(m)]
    return [m for m in board.legal_moves if m != played]


def fresh(board: chess.Board) -> chess.Board:
    """What the position itself is worth: without the moves before it and the 50-move count."""
    here = chess.Board(board.fen())
    here.halfmove_clock = 0
    return here


def look(sf, item: dict) -> list[dict]:
    moves, out = [chess.Move.from_uci(m) for m in item["moves"].split()], []
    us, board = item["us"] == "white", chess.Board()

    def value(here: chess.Board, only=None, nodes: int = NODES) -> tuple[int, str]:
        info = sf.analyse(here, chess.engine.Limit(nodes=nodes), root_moves=only, game=object())
        return info["score"].pov(us).score(mate_score=3000), here.san(info["pv"][0])

    if item.get("why") == "fifty":
        for ply, move in enumerate(moves):
            if ply in item["at"]:
                # With the real count: an advantage that comes too late to be used is none.
                here = chess.Board(board.fen())
                best, _ = value(here, nodes=QUICK)
                out.append({"move": here.fullmove_number, "played": here.san(move), "best": best})
                out[-1] |= {"other": None, "fen": here.fen(), "uci": move.uci()}
            board.push(move)
        deep = sorted(out, key=lambda x: -x["best"])[:CHANCES]
        worst = min(out, key=lambda x: x["best"])
        for x in [*deep, *[d for d in (out[0], worst) if d not in deep]]:
            here = chess.Board(x["fen"])
            x["quick"] = x["best"]
            x["best"], x["best_move"] = value(here)
            x["without_count"], _ = value(fresh(here))
            x["played_value"], _ = value(here, [chess.Move.from_uci(x["uci"])])
        print(*out, sep="\n", flush=True)
        for x in out:
            if "quick" not in x:  # the short look alone proves neither an advantage nor a bad position
                x["quick"], x["best"] = x["best"], max(-99, min(99, x["best"]))
        return out
    for ply, move in enumerate(moves):
        if ply in item["at"]:
            here = fresh(board)
            best, name = value(here)
            rest = others(here, move, item["checks"])
            other, instead = value(here, rest) if rest else (None, "")
            row = {"move": here.fullmove_number, "played": here.san(move), "best": best, "best_move": name}
            out.append(row | {"other": other, "other_move": instead, "fen": here.fen()})
            print(row, other, instead, flush=True)
        board.push(move)
    return out


def main() -> None:
    known = cloud.read(OUTPUT)
    new = [x for x in json.loads(INPUT.read_text(encoding="utf-8")) if x["key"] not in known]
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        sf.configure({"Threads": 4, "Hash": 1024})
        if (TOOLS / "syzygy" / "wdl").exists():
            sf.configure({"SyzygyPath": ":".join(str(TOOLS / "syzygy" / k) for k in ("wdl", "dtz"))})
        by = stamp.stockfish(sf)
        for item in new[-15:]:
            known[item["key"]] = [x | {"checked_by": by["engine"]} for x in look(sf, item)]
            write_text(OUTPUT, json.dumps(known, indent=0))


if __name__ == "__main__":
    main()
