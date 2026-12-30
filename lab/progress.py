"""Do we finish won endgames, or shuffle? The owner's question of 30 December.

Every endgame in which we were clearly winning, from our Lichess games and from the long match of
version 6. The first such position is played out twice against Stockfish as the defender: once by
Stockfish itself, once by our engine. That gives the moves both need, and whether the win is kept.
Of the real game it says how it ended, how long the longest stretch without a pawn move or a capture
was, and how often a position came back. On GitHub only.

python -m lab.progress list FILE      the Lichess games -> cloud/input/won_games.json (no engine)
python -m lab.progress run PART OUT   PART: live-0, live-1, match-0, match-1
python -m lab.progress tell FILE...
"""

import io
import json
import random
import statistics
import sys
import zipfile
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab.match import ROOT, tool
from lab.safe import write_text

INPUT = ROOT / "cloud" / "input" / "won_games.json"
MATCH = "Z_long_2026-12-30-night"  # version 6 is A
NETWORK = "leela-3-1024-10.nn"
WON, PIECES = 300, 4  # hundredths of a pawn; pieces without kings and pawns
LOOK, PLAY = 1_000_000, 500_000  # positions for a judgement and for a move
LONGEST, FROM_MATCH = 120, 80  # moves of a playout; games of the match


def endgame(b: chess.Board) -> bool:
    return chess.popcount(b.occupied & ~b.pawns & ~b.kings) <= PIECES


def zeroing(b: chess.Board, m: chess.Move) -> bool:
    return b.is_zeroing(m)


def shuffling(start: str, moves: list[str]) -> tuple[int, int]:
    """Our longest stretch of moves without a pawn move or a capture by anyone, and how many of the
    positions had been there before."""
    b, longest, now, seen, back = chess.Board(start), 0, 0, set(), 0
    us = b.turn
    for m in moves:
        move = chess.Move.from_uci(m)
        now = 0 if zeroing(b, move) else now + (b.turn == us)
        longest = max(longest, now)
        b.push(move)
        key = b.epd()
        back += key in seen
        seen.add(key)
    return longest, back


def candidates(game: chess.pgn.Game, us: bool) -> dict | None:
    """The moves from the first endgame position with us to move."""
    b, moves, start = game.board(), [], None
    for m in game.mainline_moves():
        if start is None and b.turn == us and endgame(b):
            start = b.fen()
        if start:
            moves.append(m.uci())
        b.push(m)
    if not start:
        return None
    result = game.headers["Result"]
    ours = {"1-0": us, "0-1": not us}.get(result)
    ended = "draw" if ours is None else "win" if ours else "loss"
    return {"start": start, "moves": moves, "ended": ended, "mate": b.is_checkmate()}


def live_games() -> list[dict]:
    from bot.settings import GAMES, read_env

    name, out = read_env()["LICHESS_USERNAME"].lower(), []
    for path in sorted(GAMES.glob("*.pgn")):
        with path.open(encoding="utf-8", errors="replace") as f:
            game = chess.pgn.read_game(f)
        if game and (found := candidates(game, game.headers["White"].lower() == name)):
            out.append({"game": game.headers.get("GameId", path.stem[-8:])} | found)
    return out


def match_games() -> list[dict]:
    out = []
    for file in sorted((ROOT / "cloud" / "games").glob(f"{MATCH}.*.zip")):
        with zipfile.ZipFile(file) as z:
            for name in sorted(z.namelist()):
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    if found := candidates(game, game.headers["White"] == "A"):
                        out.append({"game": f"{name} {game.headers['White']}"} | found)
    random.Random(20).shuffle(out)
    return out


def first_won(sf, row: dict) -> tuple[int, chess.Board, int] | None:
    """The first of our turns at which Stockfish calls it won. Quick looks first, then a real one."""
    b = chess.Board(row["start"])
    us = b.turn
    for n, m in enumerate(row["moves"]):
        if b.turn == us:
            for nodes in (LOOK // 10, LOOK):
                info = sf.analyse(b, chess.engine.Limit(nodes=nodes))
                value = info["score"].pov(us).score(mate_score=3000)
                if value < WON:
                    break
            else:
                return n, b, value
        b.push_uci(m)
    return None


def play_out(b: chess.Board, ours, defender, name: object) -> dict:
    b = b.copy(stack=False)
    us, moves, start = b.turn, [], b.fen()
    limit = chess.engine.Limit(nodes=PLAY)
    while not b.is_game_over(claim_draw=True) and len(moves) < 2 * LONGEST:
        m = (ours if b.turn == us else defender).play(b, limit, game=name).move
        moves.append(m.uci())
        b.push(m)
    stretch, back = shuffling(start, moves)
    end = "mate" if b.is_checkmate() else "not finished" if len(moves) >= 2 * LONGEST else "draw"
    return {"end": end, "moves": (len(moves) + 1) // 2, "stretch": stretch, "back": back, "line": moves}


def run(part: str, out: Path) -> None:
    from lab import cloud

    source, number = part.split("-")
    rows = json.loads(INPUT.read_text()) if source == "live" else match_games()
    program, options = str(tool("builds/base-5.exe")), cloud.live_engine()
    if NETWORK not in options["Network File"]:
        raise SystemExit(f"{options['Network File']} is not the network of version 6")
    stockfish, done = str(tool("stockfish/**/stockfish*.exe")), 0
    with (
        chess.engine.SimpleEngine.popen_uci(stockfish) as sf,
        chess.engine.SimpleEngine.popen_uci(stockfish) as defender,
        chess.engine.SimpleEngine.popen_uci(program) as engine,
        out.open("w") as f,
    ):
        sf.configure({"Threads": 4, "Hash": 256})
        defender.configure({"Threads": 4, "Hash": 256})
        engine.configure({k: v for k, v in options.items() if k != "Ponder"})
        for row in rows[int(number) :: 2]:
            if source == "match" and done >= FROM_MATCH // 2:
                break
            if not (found := first_won(sf, row)):
                continue
            n, b, value = found
            stretch, back = shuffling(b.fen(), row["moves"][n:])
            real = {"end": row["ended"], "mate": row["mate"], "moves": (len(row["moves"]) - n + 1) // 2}
            line = {"game": row["game"], "fen": b.fen(), "value": value}
            line["real"] = real | {"stretch": stretch, "back": back}
            line["stockfish"] = play_out(b, sf, defender, (row["game"], "s"))
            line["ours"] = play_out(b, engine, defender, (row["game"], "o"))
            f.write(json.dumps(line) + "\n")
            f.flush()
            done += 1
            print(row["game"], value, *(line[k]["end"] for k in ("real", "stockfish", "ours")), flush=True)


def tell(rows: list[dict]) -> dict:
    out: dict = {"won endgames": len(rows)}
    for who in ("stockfish", "ours"):
        ends = [r[who]["end"] for r in rows]
        out[who] = {e: ends.count(e) for e in ("mate", "draw", "not finished")}
        out[who]["longest stretch, middle game"] = statistics.median(r[who]["stretch"] for r in rows)
        out[who]["games with 20 or more moves without progress"] = sum(r[who]["stretch"] >= 20 for r in rows)
    both = [r for r in rows if r["ours"]["end"] == r["stockfish"]["end"] == "mate"]
    if both:
        out["both mate"] = len(both)
        for who in ("stockfish", "ours"):
            out[who]["moves to mate, average"] = round(statistics.mean(r[who]["moves"] for r in both), 1)
    out["real games"] = {e: sum(r["real"]["end"] == e for r in rows) for e in ("win", "draw", "loss")}
    out["real games"]["20 or more moves without progress"] = sum(r["real"]["stretch"] >= 20 for r in rows)
    missed = [r for r in rows if r["ours"]["end"] != "mate" and r["stockfish"]["end"] == "mate"]
    out["Stockfish mates, we don't"] = [[r["game"], r["value"], r["fen"], r["ours"]["end"]] for r in missed]
    return out


def main() -> None:
    what, more = sys.argv[1], sys.argv[2:]
    if what == "list":
        rows = live_games()
        write_text(Path(more[0]), json.dumps(rows) + "\n")
        print(len(rows), "games with an endgame")
    elif what == "run":
        run(more[0], Path(more[1]))
    else:
        rows = [json.loads(x) for f in more for x in Path(f).read_text().splitlines()]
        print(json.dumps(tell(rows), indent=1))


if __name__ == "__main__":
    main()
