"""Where was a game lost? Stockfish looks at every position of our lost Lichess games, and deeper
at our worst moves. On GitHub only, started by a new list from the laptop (bot/losses.py).
"""

import json

import chess
import chess.engine
import chess.pgn

from bot.losses import OPENING
from lab import cloud, hard, stamp
from lab.king_defence import points
from lab.match import RESULTS, TOOLS, tool
from lab.safe import write_text

QUICK, DEEP = 1_500_000, 25_000_000
INPUT, OUTPUT = cloud.CLOUD / "input" / "losses.json", RESULTS / "losses.json"
CLEAR = 0.05  # expected points: less than this is no mistake worth a name
WORST = 4  # moves that are looked at deeply
LOST = -150  # hundredths of a pawn; what comes after we are lost did not lose the game


def look(sf, item: dict) -> dict:
    us, board, at = item["us"] == "white", chess.Board(), []
    moves = [chess.Move.from_uci(m) for m in item["moves"].split()]

    def value(here: chess.Board, nodes: int, only=None) -> tuple[int, chess.Move | None]:
        if here.is_game_over():
            return (-3000 if here.is_checkmate() and here.turn == us else 0), None
        info = sf.analyse(here, chess.engine.Limit(nodes=nodes), root_moves=only)
        return info["score"].pov(us).score(mate_score=3000), info["pv"][0]

    before, mine = value(board, QUICK)[0], []
    for move in moves:
        here = board.copy()
        board.push(move)
        after = value(board, QUICK)[0]
        if here.turn == us:
            mine.append({"move": here.fullmove_number, "played": here.san(move), "before": before})
            mine[-1] |= {"after": after, "fen": here.fen(), "uci": move.uci()}
        before = after
    at = [x for x in mine if x["before"] > LOST]
    at.sort(key=lambda x: points(x["after"]) - points(x["before"]))
    for x in at[:WORST]:
        here = chess.Board(x["fen"])
        x["before"], best = value(here, DEEP)
        x["after"], _ = value(here, DEEP, [chess.Move.from_uci(x["uci"])])
        x["best_move"] = here.san(best)
    named = [x for x in at[:WORST] if points(x["before"]) - points(x["after"]) >= CLEAR]
    worst = max(named, key=lambda x: points(x["before"]) - points(x["after"]), default=None)
    wrong = []
    for x in mine:
        said = item["said"].get(str(x["move"]))
        if said is None or abs(x["before"]) > 1500 or chess.Board(x["fen"]).is_check():
            continue
        if abs(points(round(100 * said)) - points(x["before"])) >= hard.WRONG:
            wrong.append(x["fen"])
    opening = next((x["after"] for x in mine if x["move"] == OPENING), mine[-1]["after"])
    game = chess.pgn.Game.from_board(board)
    game.headers.pop("FEN", None)
    out = {"worst": worst, "others": [x for x in named if x is not worst], "opening": opening}
    out |= {"wrong": wrong, "aside": hard.aside(game)}
    return out | {"scores": [[x["move"], x["played"], x["after"]] for x in mine]}


def main() -> None:
    if not INPUT.exists():
        return
    known = cloud.read(OUTPUT)
    new = [x for x in json.loads(INPUT.read_text(encoding="utf-8")) if x["key"] not in known]
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        sf.configure({"Threads": 4, "Hash": 1024})
        if (TOOLS / "syzygy" / "wdl").exists():
            sf.configure({"SyzygyPath": ":".join(str(TOOLS / "syzygy" / k) for k in ("wdl", "dtz"))})
        by = stamp.stockfish(sf)
        for item in new[-12:]:
            if not item.get("version") or not item.get("network"):
                raise SystemExit("nobody knows which version and network played this game")
            found = look(sf, item)
            found |= {"checked_by": by, "live_version": item["version"], "live_network": item["network"]}
            known[item["key"]] = found
            print(json.dumps(found), flush=True)
            write_text(OUTPUT, json.dumps(known, indent=0))


if __name__ == "__main__":
    main()
