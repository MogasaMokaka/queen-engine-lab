"""Two chess ideas of the owner as exams: promotions and quiet pawn moves.

python -m lab.ideas_exam promotions OUT.jsonl        on GitHub (.github/workflows/study.yml)
python -m lab.ideas_exam pawns PART PARTS OUT.jsonl  on GitHub
python -m lab.ideas_exam solve NET P.jsonl [NAME=N]  how many promotions the engine finds
python -m lab.ideas_exam tell PAWNS.jsonl...         our own pawn moves against Stockfish's choice
python -m lab.ideas_exam join NAME IN.jsonl...       writes lab/exam_NAME.jsonl, once and for all

Promotions: positions where only a knight, a rook or a bishop is right, from the Lichess puzzles
(CC0) and from the endgame tables. The engine has to find the move by searching.
Pawns: middlegames of the last long match. Our move, a pawn move picked by chance and Stockfish's
choice are all judged by Stockfish. For networks the pair (best move, pawn move by chance) counts:
which position does the network alone prefer? No engine of ours has chosen these pairs, so the
exam favours none of our networks. Nothing here may be used for training.
"""

import csv
import io
import json
import random
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import chess.syzygy

from lab import promote
from lab.match import ROOT, tool
from lab.position_study import passed

PUZZLES = "https://database.lichess.org/lichess_db_puzzle.csv.zst"
MATCH = "Z_long_2026-12-30-night"  # version 6 (A) against version 5 (B)
NODES, CLEAR, LEVEL, MOST = 1_000_000, 100, 300, 300
LOOKS = (20_000, 100_000, 1_000_000)
PROMOTE = (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT)


def value(info: dict, turn: bool) -> int:
    return info["score"].pov(turn).score(mate_score=3000)


def puzzle_positions(rows: list[dict]) -> list[tuple[str, str]]:
    """The position before each promotion of the solver to something else than a queen."""
    out = []
    for row in rows:
        b = chess.Board(row["FEN"])
        for n, m in enumerate(row["Moves"].split()):
            move = chess.Move.from_uci(m)
            if n % 2 and move.promotion and move.promotion != chess.QUEEN:
                out.append((b.fen(), m))
            b.push(move)
    return out


def table_positions(tables, many: int, chance: random.Random) -> list[tuple[str, str]]:
    """Positions with few pieces in which the only winning promotion is not a queen."""
    found = {p: [] for p in PROMOTE[1:]}
    for _ in range(400_000):
        if all(len(x) >= many for x in found.values()):
            break
        b = chess.Board(None)
        squares = chance.sample(range(64), 4)
        for square, piece in zip(squares, ("K", "k", "P", chance.choice("rbnpq")), strict=True):
            if piece == "P":
                square = chess.square(chess.square_file(square), 6)
            b.set_piece_at(square, chess.Piece.from_symbol(piece))
        if len(b.piece_map()) < 4 or not b.is_valid():
            continue
        good = []
        for m in b.legal_moves:
            b.push(m)
            if b.is_checkmate() or not b.is_game_over() and tables.probe_wdl(b) == -2:
                good.append(m)
            b.pop()
        if len(good) == 1 and good[0].promotion in found and len(found[good[0].promotion]) < many:
            found[good[0].promotion].append((b.fen(), good[0].uci()))
    return [x for some in found.values() for x in some]


def promotions(out: Path) -> None:
    command = f"curl -sfL --retry 5 {PUZZLES} | zstd -dc | grep -E '^PuzzleId|underPromotion'"
    text = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True).stdout
    chance = random.Random(17)
    found = puzzle_positions(list(csv.DictReader(io.StringIO(text))))
    chance.shuffle(found)
    print(len(found), "in the puzzles")
    rows = []
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as sf:
        sf.configure({"Threads": 4, "Hash": 512})
        for fen, move in found:
            b = chess.Board(fen)
            m = chess.Move.from_uci(move)
            others = [x for x in b.legal_moves if x != m]
            if not others:
                continue
            limit = chess.engine.Limit(nodes=NODES)
            mine = value(sf.analyse(b, limit, root_moves=[m]), b.turn)
            rest = value(sf.analyse(b, limit, root_moves=others), b.turn)
            if mine - rest >= CLEAR:  # the only good move
                rows.append({"from": "puzzle", "fen": fen, "best": move, "worth": mine - rest})
            if len(rows) >= MOST:
                break
    with chess.syzygy.open_tablebase(str(tool("syzygy/wdl/KQvK.rtbw").parent)) as tables:
        rows += [{"from": "tables", "fen": f, "best": m} for f, m in table_positions(tables, 25, chance)]
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(Counter((r["from"], r["best"][-1]) for r in rows))


def solve(net: str, rows: list[dict], more: dict) -> None:
    """The endgame tables stay off: the search itself has to find the move."""
    options = {k: v for k, v in promote.read()["options"].items() if not k.startswith("Syzygy")}
    options |= {"Network File": net, "Threads": 1, "Hash": 64} | more
    right = Counter()
    with chess.engine.SimpleEngine.popen_uci(str(tool("builds/base-5.exe"))) as engine:
        engine.configure(options)
        for number, r in enumerate(rows):
            for nodes in LOOKS:
                b = chess.Board(r["fen"])
                found = engine.play(b, chess.engine.Limit(nodes=nodes), game=(number, nodes)).move
                right[r["from"], r["best"][-1], nodes] += found.uci() == r["best"]
    count = Counter((r["from"], r["best"][-1]) for r in rows)
    print(Path(net).name, more or "as it plays now")
    for (source, piece), n in sorted(count.items()):
        shown = " | ".join(f"{nodes:,}: {right[source, piece, nodes]}" for nodes in LOOKS)
        print(f"  {source} {piece}: of {n} found after {shown}")


def quiet_pawn(b: chess.Board, m: chess.Move) -> bool:
    return b.piece_type_at(m.from_square) == chess.PAWN and not b.is_capture(m) and not m.promotion


def weak(b: chess.Board, us: bool) -> int:
    """Isolated, doubled and backward pawns; a pawn can count more than once."""
    pawns, theirs, count = b.pieces(chess.PAWN, us), b.pieces(chess.PAWN, not us), 0
    files = Counter(chess.square_file(s) for s in pawns)
    step = 8 if us else -8
    for s in pawns:
        file, rank = chess.square_file(s), chess.square_rank(s)
        beside = [chess.square_rank(x) for x in pawns if abs(chess.square_file(x) - file) == 1]
        behind = any(r <= rank if us else r >= rank for r in beside)
        count += files[file] > 1
        if not beside:
            count += 1
        elif not behind and chess.BB_PAWN_ATTACKS[us][s + step] & int(theirs):
            count += 1  # no neighbour can protect it, and the square ahead is guarded
    return count


def kinds(b: chess.Board, m: chess.Move) -> list[str]:
    """What a quiet pawn move does: weak = makes a weak pawn, break = attacks an enemy pawn,
    passed = makes a passed pawn."""
    if not quiet_pawn(b, m):
        return []
    us, after = b.turn, b.copy(stack=False)
    after.push(m)

    def free(x: chess.Board) -> int:
        return sum(passed(x, s, us) for s in x.pieces(chess.PAWN, us))

    out = ["pawn"]
    if weak(after, us) > weak(b, us):
        out.append("weak")
    if chess.BB_PAWN_ATTACKS[us][m.to_square] & int(after.pieces(chess.PAWN, not us)):
        out.append("break")
    if free(after) > free(b):
        out.append("passed")
    return out


def middlegames() -> list[tuple[str, str, list[tuple[str, str]]]]:
    out = []
    for file in sorted((ROOT / "cloud" / "games").glob(f"{MATCH}.*.zip")):
        with zipfile.ZipFile(file) as z:
            for name in sorted(z.namelist()):
                source = io.StringIO(z.read(name).decode("utf-8", "replace"))
                while game := chess.pgn.read_game(source):
                    b, some = game.board(), {True: [], False: []}
                    for m in game.mainline_moves():
                        pieces = chess.popcount(b.occupied & ~b.pawns & ~b.kings)
                        middle = 10 <= b.fullmove_number <= 40 and pieces >= 6 and not b.is_check()
                        if middle and any(quiet_pawn(b, x) for x in b.legal_moves):
                            some[b.turn].append((b.fen(), m.uci()))
                        b.push(m)
                    out += [(game.headers["White" if us else "Black"], us, x) for us, x in some.items()]
    return out


def pawns(part: int, parts: int, out: Path, each: int = 3) -> None:
    program = str(tool("stockfish/**/stockfish*.exe"))
    with chess.engine.SimpleEngine.popen_uci(program) as sf, out.open("w") as f:
        sf.configure({"Threads": 4, "Hash": 512})
        limit = chess.engine.Limit(nodes=NODES)
        for number, (who, _, some) in enumerate(middlegames()):
            if number % parts != part:
                continue
            chance = random.Random(number)
            for fen, played in chance.sample(some, min(each, len(some))):
                b = chess.Board(fen)
                info = sf.analyse(b, limit)
                best, score = info["pv"][0], value(info, b.turn)
                if abs(score) > LEVEL:
                    continue
                pick = chance.choice([m for m in b.legal_moves if quiet_pawn(b, m)])
                row = {"who": who, "fen": fen, "score": score, "best": best.uci(), "best_is": kinds(b, best)}
                for name, m in (("played", chess.Move.from_uci(played)), ("chance", pick)):
                    cost = 0 if m == best else score - value(sf.analyse(b, limit, root_moves=[m]), b.turn)
                    row |= {name: m.uci(), f"{name}_is": kinds(b, m), f"{name}_cost": max(0, cost)}
                f.write(json.dumps(row) + "\n")
                f.flush()


def tell(rows: list[dict], wrong: int = 50) -> dict:
    out = {}
    for who, name in (("A", "version 6"), ("B", "version 5")):
        mine = [r for r in rows if r["who"] == who]
        out[name] = {"positions": len(mine)}
        for kind in ("pawn", "weak", "break", "passed"):
            did = [r for r in mine if kind in r["played_is"]]
            due = [r for r in mine if kind in r["best_is"]]
            out[name][kind] = {
                "played": len(did),
                "played_wrongly": sum(r["played_cost"] >= wrong for r in did),
                "was_best": len(due),
                "missed": sum(kind not in r["played_is"] for r in due),
                "missed_wrongly": sum(kind not in r["played_is"] and r["played_cost"] >= wrong for r in due),
            }
        others = [r for r in mine if not r["played_is"] and not r["best_is"]]
        bad = sum(r["played_cost"] >= wrong for r in others)
        out[name]["no pawn move involved"] = {"positions": len(others), "wrong": bad}
    return out


def pairs(rows: list[dict], wrong: int = 50) -> list[dict]:
    """The best move and a pawn move by chance that is clearly worse, both leaving a calm position."""
    out = []
    for r in rows:
        b, best = chess.Board(r["fen"]), chess.Move.from_uci(r["best"])
        if r["chance_cost"] < wrong or b.is_capture(best) or best.promotion or b.gives_check(best):
            continue
        row = {"kind": next((k for k in ("weak", "break", "passed") if k in r["chance_is"]), "other")}
        for name in ("best", "chance"):
            after = b.copy(stack=False)
            after.push_uci(r[name])
            row[name] = after.fen()
        out.append(row | {"cost": r["chance_cost"]})
    return out


def join(name: str, files: list[str]) -> None:
    target = ROOT / "lab" / f"exam_{name}.jsonl"
    if target.exists():
        raise SystemExit("an exam that exists never changes")
    rows = [json.loads(x) for f in files for x in Path(f).read_text().splitlines()]
    rows = pairs(rows) if name == "pawns" else rows
    target.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
    print(len(rows), target)


def main() -> None:
    what, more = sys.argv[1], sys.argv[2:]
    if what == "promotions":
        promotions(Path(more[0]))
    elif what == "pawns":
        pawns(int(more[0]), int(more[1]), Path(more[2]))
    elif what == "solve":
        rows = [json.loads(x) for x in Path(more[1]).read_text().splitlines()]
        numbers = dict(x.split("=") for x in more[2:])
        solve(more[0], rows, {k: int(v) for k, v in numbers.items()})
    elif what == "tell":
        print(
            json.dumps(
                tell([json.loads(x) for f in more for x in Path(f).read_text().splitlines()]), indent=1
            )
        )
    else:
        join(more[0], more[1:])


if __name__ == "__main__":
    main()
