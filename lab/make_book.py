"""Our own opening book: sound lines for both colours, about 8 to 12 moves deep.

python -m lab.make_book inputs                     on the laptop: common replies and recent games
python -m lab.make_book build white 100 OUT.jsonl  on GitHub (.github/workflows/book.yml)
python -m lab.make_book finish A.jsonl B.jsonl     writes src/own_book.txt

The most likely positions come first. Our moves are chosen from the best ones; what the other
side plays comes from real games (Lichess's free game files), from strong replies, and from our
own latest games. After every move of ours Stockfish looks deeply, and a move that leaves us
worse than LIMIT is not played. The end of a line counts for its beginning too: we do not walk
into a line where one common reply leaves us with nothing above the limit.
"""

import heapq
import itertools
import json
import pickle
import sys
import threading
import time
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab import stamp
from lab.match import ROOT, tool
from lab.safe import write_text

INPUT = ROOT / "cloud" / "input" / "book.json"
BOOK = ROOT / "src" / "own_book.txt"
BEFORE = ROOT / "cloud" / "input" / "book"
LIMIT = -30  # hundredths of a pawn, from our side
LOOK, DEEP, REPLY = 4_000_000, 25_000_000, 1_000_000  # nodes
NEAR = 15  # as good as the best move
MOVES = 12  # the longest line
FULL = 10  # up to here the most likely reply is always followed
RARE = 0.002  # replies less likely than this are left to the search
COMMON = 100  # games: fewer say nothing about a position
START = 1798518600  # version 3


def inputs() -> None:
    from bot.github import CLOUD
    from bot.settings import GAMES
    from bot.store import Store
    from lab.opening_db import TABLE

    replies = {}
    with TABLE.open("rb") as f:
        table = pickle.load(f)["moves"]
    for epd, moves in table.items():
        total = sum(moves.values())
        if total >= COMMON:
            some = {m: round(n / total, 3) for m, n in moves.items() if n / total >= 0.03}
            replies[epd] = some
    games = []
    for r in Store().where("started_at > ? and result in ('win', 'draw', 'loss')", (START,)):
        file = next(iter(GAMES.glob(f"*{r['id']}.pgn")), None)
        if file:
            with file.open(encoding="utf-8", errors="replace") as f:
                game = chess.pgn.read_game(f)
            moves = [m.uci() for m in game.mainline_moves()][: 2 * MOVES]
            games.append({"us": r["colour"], "moves": moves})
    write_text(CLOUD / "input" / INPUT.name, json.dumps({"replies": replies, "games": games}))
    print(len(replies), "positions,", len(games), "games")


def epd_after(path: list[str]) -> str:
    board = chess.Board()
    for m in path:
        board.push_uci(m)
    return board.epd()


def earlier(us: str) -> list[dict]:
    """What earlier runs have found, so that a new run goes on where they stopped."""
    file = BEFORE / f"book-{us}.jsonl"
    text = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [json.loads(x) for x in text if '"stamp"' not in x]


def played(games: list[dict], us: str) -> dict[str, set[str]]:
    """The moves of our own games in each position, of both sides."""
    out: dict[str, set[str]] = {}
    for g in games:
        board = chess.Board()
        for m in g["moves"] if g["us"] == us else []:
            out.setdefault(board.epd(), set()).add(m)
            board.push_uci(m)
    return out


def choices(number: int) -> int:
    """How many different moves of ours, for variety."""
    return 3 if number == 1 else 2 if number <= 4 else 1


class Builder:
    def __init__(self, us: str, known: dict, minutes: float, out, before: list[dict] = ()) -> None:
        self.before = {epd_after(r["path"]): r["moves"] for r in before}  # looked at in an earlier run
        self.us, self.out = us == "white", out
        self.replies, self.games = known["replies"], played(known["games"], us)
        self.until = time.time() + 60 * minutes
        self.lock, self.count, self.busy = threading.Condition(), itertools.count(), 0
        self.heap: list = []
        self.seen: set[str] = set()

    def push(self, board: chess.Board, reach: float, urgent: float) -> None:
        epd = board.epd()
        if epd in self.seen or board.fullmove_number > MOVES:
            return
        self.seen.add(epd)
        heapq.heappush(self.heap, (-urgent, next(self.count), reach, board.copy()))

    def write(self, **row) -> None:
        self.out.write(json.dumps(row) + "\n")
        self.out.flush()

    def score(self, info: dict) -> int:
        return info["score"].pov(self.us).score(mate_score=3000)

    def ours(self, sf, board: chess.Board) -> list[tuple[chess.Move, int]]:
        """Our moves worth playing here, each looked at deeply."""
        if moves := self.before.get(board.epd()):
            return [(chess.Move.from_uci(m), s) for m, s in moves.items()]
        lines = sf.analyse(board, chess.engine.Limit(nodes=LOOK), multipv=5)
        found = {x["pv"][0]: self.score(x) for x in lines}
        best = max(found.values())
        ranked = sorted(found, key=found.get, reverse=True)
        keep = [m for m in ranked if found[m] >= best - NEAR][: choices(board.fullmove_number)]
        # What we played ourselves stays in, if it is sound: these positions come up again.
        mine = [chess.Move.from_uci(m) for m in sorted(self.games.get(board.epd(), ()))]
        keep += [m for m in mine if m not in keep and found.get(m, -999) >= best - 2 * NEAR]
        out = []
        for m in keep:
            after = board.copy()
            after.push(m)
            out.append((m, self.score(sf.analyse(after, chess.engine.Limit(nodes=DEEP)))))
        return out

    def theirs(self, sf, board: chess.Board) -> dict[chess.Move, float]:
        """What the other side may answer, and how likely that is."""
        lines = sf.analyse(board, chess.engine.Limit(nodes=REPLY), multipv=4)
        scores = {x["pv"][0]: self.score(x) for x in lines}
        low = min(scores.values())
        weight = {m: 2.0 ** (-(s - low) / 15) for m, s in scores.items() if s - low <= 60}
        share = {m: w / sum(weight.values()) for m, w in weight.items()}
        if common := self.replies.get(board.epd()):
            human = {board.parse_san(m): x for m, x in common.items()}
            share = {m: (share.get(m, 0) + human.get(m, 0)) / 2 for m in {**share, **human}}
        for m in self.games.get(board.epd(), ()):
            move = chess.Move.from_uci(m)
            share[move] = max(share.get(move, 0), 0.15)
        return share

    def answer(self, sf, board: chess.Board, reach: float, urgent: float) -> None:
        """After our move, or at the start as black: all likely replies wait for their turn."""
        share = self.theirs(sf, board)
        main = max(share, key=share.get)
        with self.lock:
            for m, x in share.items():
                after = board.copy()
                after.push(m)
                if m == main and board.fullmove_number < FULL:
                    self.push(after, reach * x, max(reach * x, 0.98 * urgent))
                elif reach * x >= RARE:
                    self.push(after, reach * x, reach * x)
            self.lock.notify_all()

    def work(self) -> None:
        with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
            stamp.stockfish(sf)
            sf.configure({"Threads": 1, "Hash": 512})
            while True:
                with self.lock:
                    while not self.heap and self.busy:
                        self.lock.wait(5)
                    if not self.heap or time.time() > self.until:
                        return
                    urgent, _, reach, board = heapq.heappop(self.heap)
                    self.busy += 1
                try:
                    self.one(sf, board, reach, -urgent)
                finally:
                    with self.lock:
                        self.busy -= 1
                        self.lock.notify_all()

    def one(self, sf, board: chess.Board, reach: float, urgent: float) -> None:
        moves = self.ours(sf, board)
        path = [m.uci() for m in board.move_stack]
        with self.lock:
            self.write(path=path, reach=round(reach, 5), moves={m.uci(): s for m, s in moves})
        good = [(m, s) for m, s in moves if s >= LIMIT - 10]
        for m, _ in good:
            after = board.copy()
            after.push(m)
            self.answer(sf, after, reach / len(good), urgent / len(good))

    def run(self, workers: int) -> None:
        board = chess.Board()
        if self.us:
            self.push(board, 1, 1)
        else:
            with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
                self.answer(sf, board, 1, 1)
        threads = [threading.Thread(target=self.work) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()


def sound(rows: list[dict], us: bool, limit: int) -> dict[str, dict[str, int]]:
    """Our moves in each position that hold the limit, with every known reply. A move counts as
    much as the worst position it can lead to."""
    known = {}
    for r in rows:
        board = chess.Board()
        for m in r["path"]:
            board.push_uci(m)
        known[board.epd()] = (board, r["moves"])
    good: dict[str, dict[str, int]] = {}

    def value(epd: str) -> int:
        """Of a position where it is our turn."""
        if epd not in good:
            board, moves = known[epd]
            good[epd] = {}  # moves only go forward in an opening line, so nothing comes back here
            found = {}
            for m, deep in moves.items():
                after = board.copy()
                after.push_uci(m)
                worst = deep
                for reply in after.legal_moves:
                    after.push(reply)
                    if after.epd() in known:
                        worst = min(worst, value(after.epd()))
                    after.pop()
                if worst >= limit:
                    found[m] = worst
            good[epd] = found
        return max(good[epd].values(), default=max(known[epd][1].values()))

    for epd in known:
        value(epd)
    return good


def lines(good: dict[str, dict[str, int]], us: bool) -> list[str]:
    """The book as text: every line from the first move to its last move of ours."""
    out, seen = [], set()

    def follow(board: chess.Board, words: list[str], last: int) -> None:
        """`last`: how many words there are up to our last move."""
        grown = False
        if board.turn == us:
            epd = board.epd()
            moves = good.get(epd, {}) if epd not in seen else {}
            seen.add(epd)
            for m in moves:
                step(board, chess.Move.from_uci(m), words, None)
                grown = True
        else:
            for reply in list(board.legal_moves):
                board.push(reply)
                go_on = bool(good.get(board.epd())) and board.epd() not in seen
                board.pop()
                if go_on:
                    step(board, reply, words, last)
                    grown = True
        if not grown and last:
            out.append(" ".join(["white" if us else "black", *words[:last]]))

    def step(board: chess.Board, move: chess.Move, words: list[str], last: int | None) -> None:
        word = board.san(move)
        board.push(move)
        follow(board, [*words, word], len(words) + 1 if last is None else last)
        board.pop()

    follow(chess.Board(), [], 0)
    return sorted(dict.fromkeys(out))


def finish(files: list[Path], limit: int = LIMIT) -> list[str]:
    text = []
    for file in files:
        rows = [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if '"stamp"' not in x]
        us = "white" in file.name
        good = sound(rows, us, limit)
        some = lines(good, us)
        deep = [(len(x.split()) - (1 if us else 0)) // 2 for x in some]  # moves of ours in the line
        count = sum(bool(x) for x in good.values())
        side = "white" if us else "black"
        print(side, len(rows), "positions,", count, "with a sound move,", len(some), "lines, depth", end=" ")
        print({d: deep.count(d) for d in sorted(set(deep))})
        text += some
    return text


def main() -> None:
    if sys.argv[1] == "inputs":
        inputs()
    elif sys.argv[1] == "build":
        with Path(sys.argv[4]).open("w", encoding="utf-8") as out:
            known = json.loads(INPUT.read_text(encoding="utf-8"))
            out.write(json.dumps({"stamp": {"engine": stamp.STOCKFISH, "network": "its own"}}) + "\n")
            Builder(sys.argv[2], known, float(sys.argv[3]), out, earlier(sys.argv[2])).run(4)
    else:
        write_text(BOOK, "\n".join(finish([Path(x) for x in sys.argv[2:]])) + "\n")


if __name__ == "__main__":
    main()
