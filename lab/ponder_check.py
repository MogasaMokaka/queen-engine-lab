"""Do we play worse after thinking on the opponent's time? On GitHub only.

29 December: in a lost game two bad moves were answered at once after 3 to 4 seconds of waiting,
and a fresh search of one second found better ones. Each position is searched five times, each
time for the same number of seconds:

  live     as in a real game: memory from the moves before, waiting, then answered at once
  warm     the same memory, but a normal search
  waiting  empty memory, waiting, answered at once
  fresh    empty memory, a normal search
  again    the same once more: how much two equal searches differ by chance

live against fresh is the question; warm and waiting tell which half is to blame. For every
search the last finished depth is noted too, so the harm or use of an unfinished answer shows.
Stockfish judges all moves.

python -m lab.ponder_check play PART PARTS MINUTES OUT      on each machine
python -m lab.ponder_check judge FILES...                   the result
"""

import json
import math
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import chess
import chess.engine

from lab import cloud, stamp
from lab.king_defence import points
from lab.match import TOOLS, frozen, tool

INPUT = cloud.CLOUD / "input" / "waiting.json"
ARMS = ("live", "warm", "waiting", "fresh", "again")
SECONDS, BEFORE, DEEP = 3.5, 2.0, 3_000_000
DECIDED = 700  # beyond this score nothing can be learned
# So little time that the waiting was long enough: the answer must come at once.
CLOCK = "wtime 100000 btime 100000 winc 0 binc 0"


class Ours:
    """The engine by its plain text language, to see every line it says."""

    def __init__(self, program: str, options: dict):
        pipe = subprocess.PIPE
        self.p = subprocess.Popen([program], stdin=pipe, stdout=pipe, text=True, bufsize=1)
        for k, v in options.items():
            self.say(f"setoption name {k} value {str(v).lower() if isinstance(v, bool) else v}")
        self.say("isready")
        wrong = [x for x in self.until("readyok") if "not loaded" in x or "unknown option" in x]
        if wrong:
            raise RuntimeError("; ".join(wrong))

    def say(self, text: str) -> None:
        self.p.stdin.write(text + "\n")
        self.p.stdin.flush()

    def until(self, word: str) -> list[str]:
        out = []
        while not out or not out[-1].startswith(word):
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("the engine stopped")
            out.append(line.strip())
        return out

    def forget(self) -> None:
        self.say("ucinewgame")
        self.say("isready")
        self.until("readyok")

    def think(self, position: str, seconds: float, waiting: bool) -> dict:
        self.say(position)
        self.say(f"go ponder {CLOCK}" if waiting else "go infinite")
        time.sleep(seconds)
        asked = time.perf_counter()
        self.say("ponderhit" if waiting else "stop")
        lines = self.until("bestmove")
        return read_answer(lines) | {"late": round(1000 * (time.perf_counter() - asked))}


def read_answer(lines: list[str]) -> dict:
    """The answer, and what the last finished depth had said. An unfinished depth that changes
    the move is reported once more under the depth before it."""
    seen = {}
    for x in lines:
        w = x.split()
        if x.startswith("info depth") and " pv " in x:
            score = w[w.index("score") + 1 : w.index("score") + 3]
            cp = int(score[1]) if score[0] == "cp" else int(math.copysign(3000, int(score[1])))
            nodes = int(w[w.index("nodes") + 1])
            seen.setdefault(int(w[2]), (w[w.index("pv") + 1], cp, nodes))
    depth = max(seen)
    move, cp, nodes = seen[depth]
    return {"move": lines[-1].split()[1], "finished": move, "score": cp, "depth": depth, "nodes": nodes}


def position(moves: list[str], ply: int, fen: str | None) -> str:
    return (f"position fen {fen}" if fen else "position startpos") + " moves " + " ".join(moves[:ply])


def look(ours: Ours, item: dict, arm: str) -> dict:
    moves, ply, fen = item["moves"], item["ply"], item.get("fen")
    ours.forget()
    if arm in {"live", "warm"}:
        for back in (6, 4, 2):
            ours.think(position(moves, ply - back, fen), BEFORE, waiting=back < 6)
    return ours.think(position(moves, ply, fen), SECONDS, waiting=arm in {"live", "waiting"})


def value(sf, board: chess.Board, move: str, known: dict) -> int:
    if move not in known:
        info = sf.analyse(
            board, chess.engine.Limit(nodes=DEEP), root_moves=[chess.Move.from_uci(move)], game=object()
        )
        known[move] = info["score"].pov(board.turn).score(mate_score=3000)
    return known[move]


def play(part: int, parts: int, minutes: float, out: Path) -> None:
    end = time.time() + 60 * minutes
    items = json.loads(INPUT.read_text(encoding="utf-8"))[part::parts]
    options = cloud.live_engine() | {"Threads": 4, "Hash": 128, "QueenStyle": 0, "OwnBook": False}
    ours = Ours(str(frozen(TOOLS / "builds" / "base-5.exe")), options | {"Move Overhead": 435})
    with (
        chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf,
        out.open("w", encoding="utf-8") as f,
    ):
        f.write(json.dumps({"stamp": stamp.live(options) | {"judge": stamp.stockfish(sf)["engine"]}}) + "\n")
        sf.configure({"Threads": 4, "Hash": 256})
        for n, item in enumerate(items):
            if time.time() > end:
                break
            board = chess.Board(item.get("fen") or chess.STARTING_FEN)
            for m in item["moves"][: item["ply"]]:
                board.push_uci(m)
            info = sf.analyse(board, chess.engine.Limit(nodes=DEEP), game=object())
            top = info["score"].pov(board.turn).score(mate_score=3000)
            if abs(top) > DECIDED or board.legal_moves.count() < 2:
                continue
            order = [*ARMS[n % 5 :], *ARMS[: n % 5]]  # no arm always goes first
            row = {"from": item["from"], "fen": board.fen(), "best": info["pv"][0].uci()}
            row["arms"] = {arm: look(ours, item, arm) for arm in order}
            known = {}
            for r in row["arms"].values():
                r["true"] = value(sf, board, r["move"], known)
                r["finished_true"] = value(sf, board, r["finished"], known)
            row["top"] = max([value(sf, board, row["best"], known), *known.values()])
            f.write(json.dumps(row) + "\n")
            f.flush()
            print(n, item["from"], {k: (v["move"], v["true"]) for k, v in row["arms"].items()}, flush=True)


def mean(values: list[float]) -> tuple[float, float]:
    """The mean and its margin (95 %)."""
    n = len(values)
    if n < 2:
        return (values[0] if values else 0.0), math.inf
    m = sum(values) / n
    return m, 1.96 * math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1) / n)


def compare(rows: list[dict], a: str, b: str) -> dict:
    """How much better a's moves are than b's, in hundredths of a game."""
    gain = [100 * (points(r["arms"][a]["true"]) - points(r["arms"][b]["true"])) for r in rows]
    m, margin = mean(gain)
    other = sum(r["arms"][a]["move"] != r["arms"][b]["move"] for r in rows)
    out = {"gain": round(m, 2), "margin": round(margin, 2), "other_move": other}
    return out | {"better": sum(g > 1 for g in gain), "worse": sum(g < -1 for g in gain)}


def judge(rows: list[dict]) -> dict:
    out = {"positions": len(rows), "from": dict(Counter(r["from"] for r in rows)), "arms": {}}
    for arm in ARMS:
        mine = [r["arms"][arm] for r in rows]
        lost = [100 * (points(r["top"]) - points(r["arms"][arm]["true"])) for r in rows]
        cut = [
            100 * (points(x["true"]) - points(x["finished_true"])) for x in mine if x["move"] != x["finished"]
        ]
        gain, margin = mean(cut)
        off = [abs(100 * (points(x["score"]) - points(x["finished_true"]))) for x in mine]
        out["arms"][arm] = {
            "lost": round(mean(lost)[0], 2),
            "blunders": sum(x > 10 for x in lost),
            "score_off_by": round(mean(off)[0], 2),
            "depth": round(mean([x["depth"] for x in mine])[0], 1),
            "latest_ms": max(x["late"] for x in mine),
            "unfinished": len(cut),
            "unfinished_gain": [round(gain, 2), round(margin, 2) if len(cut) > 1 else None],
        }
    pairs = (("live", "fresh"), ("warm", "fresh"), ("waiting", "fresh"), ("live", "warm"), ("again", "fresh"))
    out["compare"] = {f"{a} - {b}": compare(rows, a, b) for a, b in pairs}
    return out


def main() -> None:
    what, *more = sys.argv[1:]
    if what == "play":
        play(int(more[0]), int(more[1]), float(more[2]), Path(more[3]))
        return
    lines = [x for p in more for x in Path(p).read_text(encoding="utf-8").splitlines()]
    rows = [json.loads(x) for x in lines if not x.startswith('{"stamp"')]
    lost = [r for r in rows if r["from"].startswith("lost")]
    rows = [r for r in rows if not r["from"].startswith("lost")]
    print(json.dumps(judge(rows), indent=1))
    for name in sorted({r["from"] for r in lost}):
        mine = [r for r in lost if r["from"] == name]
        print(name, "searched", len(mine), "times each way")
        for arm in ARMS:
            print(
                "  ",
                arm,
                Counter((r["arms"][arm]["move"], r["arms"][arm]["true"]) for r in mine).most_common(5),
            )


if __name__ == "__main__":
    main()
