"""Where was a game lost, and would more thinking time have helped? On a spare GitHub machine
(.github/workflows/look.yml), so that it never slows the live bot.

look.json: {"games": [{"moves": "e2e4 ...", "us": "white", "at": [moves played before a position]}]}

With "at" only these positions are looked at, much deeper: the three best moves by Stockfish, the
move of the game, and what our engine finds. For draws by repetition. With "others": {NAME: {OPTION:
VALUE}} our engine also thinks with other options, for example an older version's network.
"""

import json
import sys
from pathlib import Path

import chess
import chess.engine

from lab import cloud, stamp
from lab.king_defence import points
from lab.match import TOOLS, frozen, tool
from lab.promote import as_options

DEEP, LOSS = 4_000_000, 0.06
VERY_DEEP = 40_000_000
TIMES = (1, 3, 10)  # seconds for our engine
WORST = 6


def score(info: dict, side: bool) -> int:
    return info["score"].pov(side).score(mate_score=3000)


def look(game: dict, sf, ours) -> None:
    us, board, value, found = game["us"] == "white", chess.Board(), None, []
    print("\n=====", game.get("name", ""), "we are", game["us"])
    line = []
    for text in game["moves"].split():
        move, before = chess.Move.from_uci(text), board.copy()
        mine = board.turn == us
        board.push(move)
        if board.is_game_over():
            break
        new = score(sf.analyse(board, chess.engine.Limit(nodes=DEEP // 4)), us)
        if mine:
            line.append(f"{before.fullmove_number}.{before.san(move)} {new / 100:+.2f}")
            if value is not None and points(value) - points(new) >= LOSS:
                found.append((points(value) - points(new), before, move, value, new))
        value = new
    print("Stockfish after each of our moves:", "; ".join(line))
    for _, before, move, old, new in sorted(found[:], key=lambda x: -x[0])[:WORST]:
        info = sf.analyse(before, chess.engine.Limit(nodes=DEEP))
        best = info["pv"][0]
        print(
            f"\nMove {before.fullmove_number}: {before.san(move)} {old / 100:+.2f} -> {new / 100:+.2f},"
            f" better {before.san(best)} ({score(info, us) / 100:+.2f})  {before.fen()}"
        )
        for seconds in TIMES:
            ours.configure({"Clear Hash": None}) if "Clear Hash" in ours.options else None
            r = ours.play(before, chess.engine.Limit(time=seconds), info=chess.engine.INFO_ALL, game=object())
            after = before.copy()
            after.push(r.move)
            true = score(sf.analyse(after, chess.engine.Limit(nodes=DEEP // 4)), us)
            said, depth = score(r.info, us), r.info.get("depth")
            print(
                f"  ours, {seconds} s: {before.san(r.move)} depth {depth}, it says {said / 100:+.2f},", end=""
            )
            print(f" Stockfish says {true / 100:+.2f}")


def think(ours, board: chess.Board, seconds: float):
    """A fresh search with the whole game known, so that repetitions count."""
    return ours.play(board, chess.engine.Limit(time=seconds), info=chess.engine.INFO_ALL, game=object())


def draws(game: dict, sf, ours, others: dict) -> None:
    us, board = game["us"] == "white", chess.Board()
    print("\n=====", game.get("name", ""), "we are", game["us"])
    for ply, text in enumerate(game["moves"].split()):
        move = chess.Move.from_uci(text)
        if ply in game["at"]:
            deep = chess.engine.Limit(nodes=VERY_DEEP)
            here = chess.Board(board.fen())  # without the moves before: what the position is worth
            best = sf.analyse(here, deep, multipv=3, game=object())
            played = sf.analyse(here, deep, root_moves=[move], game=object())
            shown = ", ".join(f"{here.san(x['pv'][0])} {score(x, us) / 100:+.2f}" for x in best)
            print(f"\nMove {here.fullmove_number}, before {here.san(move)}: {here.fen()}")
            print(f"  Stockfish: {shown}; the move of the game {score(played, us) / 100:+.2f}")
            for also in game.get("also", {}).get(str(ply), ()):
                info = sf.analyse(here, deep, root_moves=[chess.Move.from_uci(also)], game=object())
                line = here.variation_san(info["pv"][:9])
                print(f"  Stockfish about another move: {info['score'].pov(us)}  {line}")
            for name, engine in {"ours": ours, **others}.items():
                for seconds in TIMES:
                    r = think(engine, board, seconds)
                    said, depth = score(r.info, us) / 100, r.info.get("depth")
                    print(f"  {name}, {seconds} s: {here.san(r.move)} {said:+.2f} depth {depth}", flush=True)
        board.push(move)


def main() -> None:
    games = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["games"]
    if len(sys.argv) > 2:  # this machine's share: "0/3" is the first of three
        part, parts = map(int, sys.argv[2].split("/"))
        games = games[part::parts]
    with (
        chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf,
        chess.engine.SimpleEngine.popen_uci(str(frozen(TOOLS / "builds" / "base-5.exe"))) as ours,
    ):
        sf.configure({"Threads": 4, "Hash": 512})
        options = {**as_options([f"{k}={v}" for k, v in cloud.live_engine().items()]), "Threads": 4}
        ours.configure({"Hash": 128, "QueenStyle": 0, "OwnBook": False, **options})
        print("STAMP", json.dumps(stamp.live(options) | {"judge": stamp.stockfish(sf)["engine"]}))
        for g in games:
            if not g.get("at"):
                look(g, sf, ours)
                continue
            others = {}
            try:
                for name, more in g.get("others", {}).items():
                    if "Network File" in more:
                        file = Path(options["Network File"]).with_name(more["Network File"])
                        if not file.exists():
                            raise SystemExit(f"{file} does not exist")
                        more = more | {"Network File": str(file)}
                    engine = str(frozen(TOOLS / "builds" / "base-5.exe"))
                    others[name] = chess.engine.SimpleEngine.popen_uci(engine)
                    others[name].configure(
                        {"Hash": 128, "QueenStyle": 0, "OwnBook": False, **options, **more}
                    )
                draws(g, sf, ours, others)
            finally:
                for engine in others.values():
                    engine.close()


if __name__ == "__main__":
    main()
