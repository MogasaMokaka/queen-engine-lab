"""Where was a game lost, and would more thinking time have helped? On a spare GitHub machine
(.github/workflows/look.yml), so that it never slows the live bot.

look.json: {"games": [{"moves": "e2e4 ...", "us": "white", "times": [seconds we thought]}]}
"""

import json
import sys
from pathlib import Path

import chess
import chess.engine

from lab import cloud
from lab.king_defence import points
from lab.match import TOOLS, frozen, tool
from lab.promote import as_options

DEEP, LOSS = 4_000_000, 0.06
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


def main() -> None:
    games = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["games"]
    with (
        chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf,
        chess.engine.SimpleEngine.popen_uci(str(frozen(TOOLS / "builds" / "base-5.exe"))) as ours,
    ):
        sf.configure({"Threads": 4, "Hash": 512})
        options = {**as_options([f"{k}={v}" for k, v in cloud.live_options().items()]), "Threads": 4}
        ours.configure({"Hash": 128, "QueenStyle": 0, "OwnBook": False, **options})
        for g in games:
            look(g, sf, ours)


if __name__ == "__main__":
    main()
