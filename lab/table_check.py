"""The endgame tables, asked by our engine and by an independent reader (python-chess).

python -m lab.table_check ENGINE TABLES      TABLES: folders separated by ";"

Positions where pawns can still move two squares next to an enemy pawn: there the engine once
threw a won ending away, because the taking in passing was overlooked (29 December 2026).
"""

import random
import subprocess
import sys

import chess
import chess.syzygy

LOST_ONCE = "8/8/8/5k2/2p5/4PK2/1P6/8 w - - 3 49"  # b4 loses, Ke2, Kf2 and e4+ win
POSITIONS = 300


def positions(count: int, seed: int = 1) -> list[str]:
    rnd, out = random.Random(seed), [LOST_ONCE]
    while len(out) < count:
        file = rnd.randrange(8)
        beside = rnd.choice([f for f in (file - 1, file + 1) if 0 <= f < 8])
        b = chess.Board(None)
        b.set_piece_at(chess.square(file, 1), chess.Piece(chess.PAWN, chess.WHITE))
        b.set_piece_at(chess.square(beside, 3), chess.Piece(chess.PAWN, chess.BLACK))
        free = [s for s in chess.SQUARES if not b.piece_at(s)]
        white, black, extra = rnd.sample(free, 3)
        b.set_piece_at(white, chess.Piece(chess.KING, chess.WHITE))
        b.set_piece_at(black, chess.Piece(chess.KING, chess.BLACK))
        kind = rnd.choice([None, chess.PAWN, chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK])
        if kind and not (kind == chess.PAWN and chess.square_rank(extra) in {0, 7}):
            b.set_piece_at(extra, chess.Piece(kind, rnd.choice(chess.COLORS)))
        b.turn = chess.WHITE
        if rnd.random() < 0.5:
            b = b.mirror()
        if b.is_valid() and not b.is_game_over():
            out.append(b.fen())
    return out


def sign(wdl: int) -> int:
    return (wdl == 2) - (wdl == -2)  # the 50-move rule makes the others draws


def compare(program: str, tables: str, count: int = POSITIONS) -> tuple[int, list[str]]:
    """How many positions had a double pawn move that throws something away, and our mistakes."""
    reader = chess.syzygy.Tablebase()
    for folder in tables.split(";"):
        reader.add_directory(folder)
    fens = positions(count)
    setup = [f"setoption name Syzygy Path value {tables}", "setoption name OwnBook value false"]
    engine = subprocess.Popen(
        [program], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    )

    def say(*lines: str) -> None:
        engine.stdin.write("".join(f"{x}\n" for x in lines))
        engine.stdin.flush()

    traps, wrong = 0, []
    try:
        say("uci", *setup)
        for fen in fens:
            b = chess.Board(fen)
            say(f"position fen {fen}", "go depth 2")
            line = ""
            while not line.startswith("bestmove"):
                line = engine.stdout.readline()
                if not line:
                    raise RuntimeError(f"the engine stopped at {fen}")
            played, best = line.split()[1], sign(reader.probe_wdl(b))
            for move in b.legal_moves:
                b.push(move)
                result = -sign(reader.probe_wdl(b))
                if b.ep_square is not None and b.has_legal_en_passant() and result < best:
                    traps += 1
                if move.uci() == played and result < best:
                    wrong.append(f"{fen}: {played} gives {result:+}, best is {best:+}")
                b.pop()
        say("quit")
        engine.wait(10)
    finally:
        engine.kill()
        reader.close()
    return traps, wrong


if __name__ == "__main__":
    found, mistakes = compare(sys.argv[1], sys.argv[2])
    print(f"{POSITIONS} positions, {found} traps with taking in passing, {len(mistakes)} mistakes")
    print(*mistakes[:10], sep="\n")
    sys.exit(bool(mistakes) or found < 10)
