"""Were our draws by repetition right? Stockfish looks deeply at our turns in the first round of
each repetition. On GitHub only, started by a new list from the laptop (bot/draws.py).
"""

import json

import chess
import chess.engine

from lab import cloud
from lab.match import RESULTS, tool
from lab.safe import write_text

NODES = 40_000_000
INPUT, OUTPUT = cloud.CLOUD / "input" / "draws.json", RESULTS / "draws.json"


def others(board: chess.Board, played: chess.Move, checks: bool) -> list[chess.Move]:
    """The ways not to repeat: with endless checks every move without check, else any other move."""
    if checks:
        return [m for m in board.legal_moves if not board.gives_check(m)]
    return [m for m in board.legal_moves if m != played]


def look(sf, item: dict) -> list[dict]:
    moves, out = [chess.Move.from_uci(m) for m in item["moves"].split()], []
    us, board = item["us"] == "white", chess.Board()

    def value(here: chess.Board, only=None) -> tuple[int, str]:
        info = sf.analyse(here, chess.engine.Limit(nodes=NODES), root_moves=only, game=object())
        return info["score"].pov(us).score(mate_score=3000), here.san(info["pv"][0])

    for ply, move in enumerate(moves):
        if ply in item["at"]:
            here = chess.Board(board.fen())  # without the moves before: what the position is worth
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
        for item in new[-15:]:
            known[item["key"]] = look(sf, item)
            write_text(OUTPUT, json.dumps(known, indent=0))


if __name__ == "__main__":
    main()
