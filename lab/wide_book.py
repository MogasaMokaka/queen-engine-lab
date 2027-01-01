"""A wider opening book of our own, for the moves strong bots really play.

python -m lab.wide_book build white 300 OUT.jsonl    on GitHub (.github/workflows/book.yml)
python -m lab.wide_book finish BOOK.txt A.jsonl B.jsonl
python -m lab.wide_book plan 3000                    how far a book of this size would reach

The first book (lab/make_book.py) ended after four moves: its replies came from human games, and one
line a little below a fixed limit closed the whole branch, even when no better move exists. Here
- the replies come from the games of strong bots (lab/bot_openings.py), the most likely first;
- our moves are compared with the best move of the same position. Stockfish 19 looks deeply, and
  among moves that are as good for it we take what our own engine likes best;
- `reach` is the chance that a game comes to a position, so the sum of all of them is the number of
  book moves we can expect in a game.
"""

import heapq
import itertools
import json
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import chess
import chess.engine

from lab import stamp
from lab.match import ROOT, TOOLS, tool
from lab.safe import write_text

BOTS = ROOT / "cloud" / "input" / "bots.json"
BEFORE = ROOT / "cloud" / "input" / "book"
LOOK, DEEP, REPLY, OWN = 2_000_000, 8_000_000, 500_000, 700_000  # nodes
NEAR = 15  # hundredths of a pawn: as good as the best move, when looked at deeply
WORST = -70  # below this the engine thinks for itself
TASTE = 0.2  # how much our own engine's opinion counts against Stockfish's
MOVES = 14  # the longest line
RARE = 0.00004
ENOUGH = 40  # games: from here on no guess is needed for the replies


def choices(number: int) -> int:
    """How many different moves of ours. Few: every one of them needs answers to all replies."""
    return 2 if number <= 2 else 1


def shares(counts: dict[str, int], guess: dict[str, float]) -> dict[str, float]:
    """How likely each reply is: from real games, and from a guess where there are few games."""
    games = sum(counts.values())
    trust = games / (games + 6) if guess else 1.0
    share = {m: trust * n / games for m, n in counts.items()}
    for m, x in guess.items():
        share[m] = share.get(m, 0) + (1 - trust) * x
    return share


def pick(sf: dict[str, int], own: dict[str, int], most: int) -> dict[str, int]:
    """Our moves: nearly the best for Stockfish, then by what our engine likes, best first."""
    top = max(sf.values())
    good = [m for m in sf if sf[m] >= top - NEAR]
    liked = max((own[m] for m in good if m in own), default=0)

    def value(m: str) -> float:
        return sf[m] - TASTE * min(100, liked - own.get(m, liked))

    good.sort(key=value, reverse=True)
    return {m: sf[m] for m in good[:most] if value(m) >= value(good[0]) - 6}


class Builder:
    def __init__(self, us: str, bots: dict, minutes: float, out, before: dict[str, dict[str, int]]) -> None:
        self.us, self.bots, self.out, self.before = us == "white", bots, out, before
        self.until = time.time() + 60 * minutes
        self.lock, self.count, self.busy = threading.Condition(), itertools.count(), 0
        self.heap: list = []
        self.seen: set[str] = set()
        self.total, self.done = 0.0, 0

    def push(self, board: chess.Board, reach: float) -> None:
        epd = board.epd()
        if epd in self.seen or reach < RARE or board.fullmove_number > MOVES:
            return
        self.seen.add(epd)
        heapq.heappush(self.heap, (-reach, next(self.count), board.copy()))

    def score(self, info: dict) -> int:
        return info["score"].pov(self.us).score(mate_score=3000)

    def ours(self, sf, own, board: chess.Board) -> dict[str, int]:
        found = self.before.get(board.epd())
        if not found:
            lines = sf.analyse(board, chess.engine.Limit(nodes=LOOK), multipv=4)
            quick = {x["pv"][0].uci(): self.score(x) for x in lines}
            top = max(quick.values())
            found = {}
            for m in [m for m in quick if quick[m] >= top - 1.5 * NEAR][:3]:
                board.push_uci(m)
                found[m] = self.score(sf.analyse(board, chess.engine.Limit(nodes=DEEP)))
                board.pop()
        taste = {}
        for m in found if len(found) > 1 else ():
            board.push_uci(m)
            taste[m] = self.score(own.analyse(board, chess.engine.Limit(nodes=OWN)))
            board.pop()
        return pick(found, taste, choices(board.fullmove_number))

    def theirs(self, sf, board: chess.Board) -> dict[str, float]:
        counts = {m: n for m, n in self.bots.get(board.epd(), {}).items()}
        guess = {}
        if sum(counts.values()) < ENOUGH:
            lines = sf.analyse(board, chess.engine.Limit(nodes=REPLY), multipv=4)
            scores = {x["pv"][0].uci(): self.score(x) for x in lines}
            low = min(scores.values())
            weight = {m: 2.0 ** (-(s - low) / 12) for m, s in scores.items()}
            guess = {m: w / sum(weight.values()) for m, w in weight.items()}
        return shares(counts, guess)

    def answer(self, sf, board: chess.Board, reach: float) -> None:
        share = self.theirs(sf, board)
        with self.lock:
            for m, x in share.items():
                board.push_uci(m)
                self.push(board, reach * x)
                board.pop()
            self.lock.notify_all()

    def one(self, sf, own, board: chess.Board, reach: float) -> None:
        moves = self.ours(sf, own, board)
        row = {"path": [m.uci() for m in board.move_stack], "reach": round(reach, 7), "moves": moves}
        with self.lock:
            self.out.write(json.dumps(row) + "\n")
            self.out.flush()
            self.total += reach
            self.done += 1
            if self.done % 100 == 0:
                print(f"{self.done} positions, {self.total:.2f} book moves in a game", flush=True)
        if max(moves.values()) < WORST:
            return
        for m in moves:
            board.push_uci(m)
            if not board.is_game_over():
                self.answer(sf, board, reach / len(moves))
            board.pop()

    def work(self) -> None:
        popen = chess.engine.SimpleEngine.popen_uci
        with popen(str(tool("stockfish/**/stockfish*.exe"))) as sf, popen(str(our_engine())) as own:
            stamp.stockfish(sf)
            sf.configure({"Threads": 1, "Hash": 256})
            own.configure(our_options())
            while True:
                with self.lock:
                    while not self.heap and self.busy and time.time() < self.until:
                        self.lock.wait(5)
                    if not self.heap or time.time() > self.until:
                        return
                    reach, _, board = heapq.heappop(self.heap)
                    self.busy += 1
                try:
                    self.one(sf, own, board, -reach)
                finally:
                    with self.lock:
                        self.busy -= 1
                        self.lock.notify_all()

    def run(self, workers: int) -> None:
        board = chess.Board()
        if self.us:
            self.push(board, 1.0)
        else:
            for m, x in shares(self.bots[board.epd()], {}).items():
                board.push_uci(m)
                self.push(board, x)
                board.pop()
        threads = [threading.Thread(target=self.work) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print(f"{self.done} positions, {self.total:.2f} book moves in a game, {len(self.heap)} wait")


def our_engine() -> Path:
    return TOOLS / "builds" / "base-5.exe"


def our_options() -> dict:
    """As the live version plays, with one thread and without a book."""
    from lab import cloud

    leave = {"Threads", "Hash", "OwnBook", "Syzygy Path"}  # no endgames in a book
    options = {k: v for k, v in cloud.live_options().items() if k not in leave}
    if not Path(options.get("Network File", "missing")).is_file():
        raise SystemExit("the live network is not here: another engine would choose the moves")
    return options | {"Threads": 1, "Hash": 64, "QueenStyle": 0, "OwnBook": "false"}


def rows_of(files: list[Path]) -> list[dict]:
    text = [x for f in files if f.exists() for x in f.read_text(encoding="utf-8").splitlines()]
    return [r for x in text if "path" in (r := json.loads(x))]


def earlier(us: str) -> dict[str, dict[str, int]]:
    """What earlier runs found: nothing is looked at deeply twice."""
    out = {}
    for r in rows_of([BEFORE / f"book-{us}.jsonl", BEFORE / f"wide-{us}.jsonl"]):
        board = chess.Board()
        for m in r["path"]:
            board.push_uci(m)
        out[board.epd()] = r["moves"]
    return out


def lines(rows: list[dict], us: bool) -> list[str]:
    """The book as text: a line for every end of the tree, each position answered once."""
    known: dict[str, dict[str, int]] = {}
    for r in rows:
        board = chess.Board()
        for m in r["path"]:
            board.push_uci(m)
        if max(r["moves"].values()) >= WORST:
            known[board.epd()] = r["moves"]
    out, seen = [], set()
    board, words = chess.Board(), []

    def ours(last: int) -> None:
        epd = board.epd()
        if epd in seen:
            return
        seen.add(epd)
        for m in known[epd]:
            words.append(board.san(chess.Move.from_uci(m)))
            board.push_uci(m)
            theirs(len(words))
            board.pop()
            words.pop()

    def theirs(last: int) -> None:
        grown = False
        for reply in list(board.legal_moves):
            san = board.san(reply)
            board.push(reply)
            if board.epd() in known and board.epd() not in seen:
                words.append(san)
                ours(last)
                words.pop()
                grown = True
            board.pop()
        if not grown and last:
            out.append(" ".join(["white" if us else "black", *words[:last]]))

    if us:
        ours(0)
    else:
        theirs(0)
    return sorted(dict.fromkeys(out))


def plan(bots: dict, size: int) -> None:
    """Nothing is analysed: our moves are simply the bots' favourites. For the size of the work."""
    for us in (True, False):
        heap, seen, total, done, count = [], set(), 0.0, 0, itertools.count()

        def push(board: chess.Board, reach: float, seen=seen, heap=heap, count=count) -> None:
            if board.epd() not in seen and board.fullmove_number <= MOVES:
                seen.add(board.epd())
                heapq.heappush(heap, (-reach, next(count), board.copy()))

        def replies(board: chess.Board, reach: float, push=push) -> None:
            counts = bots.get(board.epd(), {})
            for m, n in counts.items():
                board.push_uci(m)
                push(board, reach * n / sum(counts.values()))
                board.pop()

        board = chess.Board()
        if us:
            push(board, 1.0)
        else:
            replies(board, 1.0)
        depth: Counter = Counter()
        while heap and done < size:
            reach, _, board = heapq.heappop(heap)
            total, done = total - reach, done + 1
            depth[board.fullmove_number] -= reach
            if own := bots.get(board.epd()):
                board.push_uci(max(own, key=own.get))
                replies(board, -reach)
            if done in {250, 500, 1000, 2000, 4000, 8000}:
                print("white" if us else "black", done, "positions:", round(total, 2), "book moves in a game")
        print("  still in the book at move", {d: round(x, 2) for d, x in sorted(depth.items())})


def main() -> None:
    what = sys.argv[1]
    if what == "plan":
        plan(json.loads(BOTS.read_text(encoding="utf-8")), int(sys.argv[2]))
    elif what == "build":
        side = sys.argv[2]
        with Path(sys.argv[4]).open("w", encoding="utf-8") as out:
            own = stamp.engine(our_options() | {"Threads": 1}, our_engine())
            out.write(json.dumps({"stamp": {"stockfish": stamp.STOCKFISH, "own": own}}) + "\n")
            bots = json.loads(BOTS.read_text(encoding="utf-8"))
            Builder(side, bots, float(sys.argv[3]), out, earlier(side)).run(4)
    else:
        text = []
        for file in (Path(x) for x in sys.argv[3:]):
            rows = rows_of([file])
            some = lines(rows, "white" in file.name)
            print(
                file.name,
                len(rows),
                "positions,",
                len(some),
                "lines,",
                round(sum(r["reach"] for r in rows), 2),
            )
            text += some
        write_text(Path(sys.argv[2]), "\n".join(text) + "\n")


if __name__ == "__main__":
    main()
