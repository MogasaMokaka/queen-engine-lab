"""Moves we played quickly that turned out badly: how often, and what they have in common.

python -m lab.quick_moves collect SINCE OUT.json    on the laptop: today's games and what the engine
                                                    said (from the client's log), nothing is searched
python -m lab.quick_moves judge IN.json PART PARTS OUT   on GitHub: Stockfish looks at every move
python -m lab.quick_moves report IN.json OUT...     the comparison
"""

import json
import re
import sys
import time
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab import stamp
from lab.king_defence import points
from lab.match import tool

ROOT = Path(__file__).resolve().parent.parent
FIRST, DEEP = 400_000, 6_000_000  # Stockfish's nodes: for every move, and for what looks bad
QUICK = 2.0  # seconds
BAD, NEAR = 100, 150  # hundredths of a pawn: a losing move, a close position
STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3})\s+(.*)$")


def said(lines: list[str]) -> dict[tuple[str, int], dict]:
    """What the client's log tells about each search: (game, our clock in ms) -> facts. The log
    breaks long lines, so the expected moves may go on in the next line."""
    out, open_, wanted = {}, {}, None
    for text in lines:
        m = STAMP.match(text)
        body = (m[3] if m else text).strip()
        body = re.sub(r"\s+\w+\.py:\d+\s*$", "", body)
        body = re.sub(r"^(\[[^\]]*\]\s+)?(INFO|WARNING|DEBUG)\s+", "", body)
        if s := re.match(r"Searching for wtime (\d+) btime (\d+) for game (\w+)", body):
            at = time.mktime(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")) + int(m[2]) / 1000
            wanted = {"begun": at, "game": s[3]}
            out[(s[3], int(s[1]), int(s[2]))] = open_ = wanted
        elif wanted is None:
            continue
        elif body.startswith("Source:"):
            at = time.mktime(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")) + int(m[2]) / 1000
            open_["spent"] = round(at - open_["begun"], 2)
        elif s := re.match(r"(Evaluation|Depth|Nodes|Pv): (.*)", body):
            open_[s[1].lower()] = s[2].strip()
            if s[1] == "Pv":
                wanted = None
    return out


def collect(since: float, target: Path) -> None:
    from bot.settings import GAMES, LOGS
    from bot.store import Store

    lines = []
    for name in ("chess-output.log.2", "chess-output.log.1", "chess-output.log"):
        if (LOGS / name).exists():
            lines += (LOGS / name).read_text(encoding="utf-8", errors="replace").splitlines()
    by_game: dict[str, list[tuple]] = {}
    for (game, w, b), x in said(lines).items():
        by_game.setdefault(game, []).append((w, b, x))
    out = []
    for r in Store().where("started_at>? AND result IS NOT NULL ORDER BY started_at", (since,)):
        file = next(iter(GAMES.glob(f"*{r['id']}*")), None)
        if not file:
            continue
        with file.open(encoding="utf-8", errors="replace") as f:
            game = chess.pgn.read_game(f)
        us, moves, rows, searches = r["colour"] == "white", [], [], iter(by_game.get(r["id"], []))
        found = [x for _, _, x in searches]
        for node in game.mainline():
            moves.append(node.move.uci())
        # The first moves have no search in the log; the last searches belong to the last moves.
        mine = [i for i in range(len(moves)) if (i % 2 == 0) == us]
        pairs = list(zip(reversed(mine), reversed(found), strict=False))
        for ply, x in reversed(pairs):
            rows.append({"ply": ply} | {k: v for k, v in x.items() if k not in {"game", "begun"}})
        out.append(
            {"id": r["id"], "opponent": r["opponent"], "rating": r["opponent_rating"], "clock": r["clock"]}
            | {"result": r["result"], "us": r["colour"], "moves": moves, "searches": rows}
        )
    target.write_text(json.dumps(out), encoding="utf-8")
    print(len(out), "games,", sum(len(g["searches"]) for g in out), "searches")


def expected(game: dict, ply: int) -> bool | None:
    """Did the other side play what we were thinking about? None when the log does not tell."""
    before = next((x for x in game["searches"] if x["ply"] == ply - 2), None)
    words = [w for w in (before or {}).get("pv", "").split() if not w[0].isdigit()]
    if len(words) < 2:
        return None
    board = chess.Board()
    for m in game["moves"][: ply - 1]:
        board.push_uci(m)
    try:
        return board.parse_san(words[1]) == chess.Move.from_uci(game["moves"][ply - 1])
    except ValueError:
        return None


def judge(source: Path, part: int, parts: int, target: Path) -> None:
    """Every move of ours. What seems to lose much is looked at deeply, and our engine gets a
    second look at it with more time."""
    from lab import cloud
    from lab.match import TOOLS, frozen
    from lab.ponder_check import Ours, position

    options = cloud.live_engine() | {"Threads": 4, "Hash": 128, "QueenStyle": 0, "OwnBook": False}
    ours = Ours(str(frozen(TOOLS / "builds" / "base-5.exe")), options | {"Move Overhead": 435})
    sf = chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe")))
    sf.configure({"Threads": 4, "Hash": 512})

    def value(board: chess.Board, side: bool, nodes: int) -> tuple[int, str]:
        if board.is_game_over(claim_draw=False):
            return (0 if not board.is_checkmate() else -3000 if board.turn == side else 3000), ""
        info = sf.analyse(board, chess.engine.Limit(nodes=nodes), game=object())
        return info["score"].pov(side).score(mate_score=3000), info["pv"][0].uci()

    with sf, target.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"stamp": stamp.live(options) | {"judge": stamp.stockfish(sf)["engine"]}}) + "\n")
        for game in json.loads(source.read_text(encoding="utf-8"))[part::parts]:
            side, plies = game["us"] == "white", {x["ply"] for x in game["searches"]}
            board = chess.Board()
            for ply, text in enumerate(game["moves"]):
                before = board.copy()
                board.push_uci(text)
                if ply not in plies:
                    continue
                (was, best), (now, _) = value(before, side, FIRST), value(board, side, FIRST)
                row = {"id": game["id"], "ply": ply, "was": was, "now": now, "best": best}
                if was - now >= BAD * 0.6 and points(was) - points(now) >= 0.03:
                    (was, best), (now, _) = value(before, side, DEEP), value(board, side, DEEP)
                    row |= {"was": max(was, now), "now": now, "best": best, "deep": True}
                    row["again"] = []
                    if row["was"] - now >= BAD:
                        for seconds in (1, 1, 2, 2, 4, 4, 8, 8):
                            ours.forget()
                            r = ours.think(position(game["moves"], ply, None), seconds, waiting=False)
                            after = before.copy()
                            after.push_uci(r["move"])
                            true = now if r["move"] == text else value(after, side, DEEP // 2)[0]
                            row["again"].append([seconds, r["move"], r["score"], true])
                f.write(json.dumps(row) + "\n")
                f.flush()


def report(source: Path, files: list[Path]) -> None:
    games = {g["id"]: g for g in json.loads(source.read_text(encoding="utf-8"))}
    lines = [x for p in files for x in p.read_text(encoding="utf-8").splitlines()]
    rows = [json.loads(x) for x in lines if not x.startswith('{"stamp"')]
    for r in rows:
        g = games[r["id"]]
        s = next(x for x in g["searches"] if x["ply"] == r["ply"])
        r |= {k: s.get(k) for k in ("spent", "depth", "evaluation")}
        r["guessed"] = expected(g, r["ply"])
        r["clock"], r["move"] = g["clock"], r["ply"] // 2 + 1
        r["cost"] = 100 * max(0.0, points(r["was"]) - points(r["now"]))
        r["bad"] = r["was"] - r["now"] >= BAD and r["cost"] >= 5
        r["near"] = abs(r["was"]) <= NEAR

    def show(name: str, some: list[dict]) -> None:
        if some:
            bad, cost = sum(r["bad"] for r in some), sum(r["cost"] for r in some) / len(some)
            rate = 100 * bad / len(some)
            print(
                f"{name:42} {len(some):5} moves, {bad:3} bad = {rate:4.1f}%, lost per 100 moves {cost:5.2f}"
            )

    timed = [r for r in rows if r["spent"] is not None]
    for title, chosen in (("ALL", timed), ("CLOSE POSITIONS", [r for r in timed if r["near"]])):
        print(title)
        show("all", chosen)
        show("under 2 s", [r for r in chosen if r["spent"] < QUICK])
        show("  after waiting, under 0.3 s", [r for r in chosen if r["guessed"] and r["spent"] < 0.3])
        quick = [r for r in chosen if 0.3 <= r["spent"] < QUICK]
        show("  0.3 to 2 s, reply expected", [r for r in quick if r["guessed"]])
        show("  0.3 to 2 s, reply NOT expected", [r for r in quick if r["guessed"] is False])
        for low, high in ((2, 4), (4, 8), (8, 999)):
            show(f"{low} to {high} s", [r for r in chosen if low <= r["spent"] < high])
    print("BAD MOVES UNDER 2 SECONDS")
    for r in sorted((r for r in timed if r["bad"] and r["spent"] < QUICK), key=lambda r: -r["cost"]):
        keep = ("id", "clock", "move", "was", "now", "evaluation", "spent", "guessed", "depth", "again")
        print("  ", {k: r.get(k) for k in keep})


def main() -> None:
    what, *more = sys.argv[1:]
    if what == "collect":
        collect(float(more[0]), Path(more[1]))
    elif what == "judge":
        judge(Path(more[0]), int(more[1]), int(more[2]), Path(more[3]))
    else:
        report(Path(more[0]), [Path(x) for x in more[1:]])


if __name__ == "__main__":
    main()
