"""Find queen test positions in real games, judged by Stockfish.

trap: an active queen move that looks safe (nothing can take her at once) but loses at least 3 pawns.
play: an active queen move that is best by a clear margin.
"""

import argparse
import random
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine

from lab.match import RESULTS, ROOT, tool
from lab.stats import read_games


def active_queen_move(board: chess.Board, move: chess.Move) -> bool:
    rank = chess.square_rank(move.to_square)
    forward = rank if board.turn == chess.WHITE else 7 - rank
    return board.piece_type_at(move.from_square) == chess.QUEEN and forward >= 2


def looks_safe(board: chess.Board, move: chess.Move) -> bool:
    after = board.copy(stack=False)
    after.push(move)
    return not after.is_attacked_by(after.turn, move.to_square)


def scan(fens: list[str], kind: str) -> list[tuple[str, str, str, int]]:
    found = []
    with chess.engine.SimpleEngine.popen_uci(str(tool("stockfish/**/stockfish*.exe"))) as engine:

        def deep(board: chess.Board, moves: list[chess.Move]) -> int:
            """Best score among `moves`, searched properly."""
            info = engine.analyse(board, chess.engine.Limit(depth=16), root_moves=moves)
            return info["score"].relative.score(mate_score=10_000)

        limit = chess.engine.Limit(nodes=60_000 if kind == "trap" else 25_000)
        for fen in fens:
            board = chess.Board(fen)
            infos = engine.analyse(board, limit, multipv=60 if kind == "trap" else 2)
            table = {i["pv"][0]: i["score"].relative.score(mate_score=10_000) for i in infos if "pv" in i}
            best = max(table, key=table.get)
            others = [m for m in board.legal_moves if m != best]
            second = max((v for m, v in table.items() if m != best), default=10_000)
            if kind == "play" and active_queen_move(board, best) and second + 90 <= table[best] < 2_000:
                gap = deep(board, [best]) - deep(board, others)
                if gap >= 90:
                    found.append(("play", fen, best.uci(), gap))
            if kind == "play":
                continue
            traps = [
                m
                for m, v in table.items()
                if 300 <= table[best] - v < 3_000 and active_queen_move(board, m) and looks_safe(board, m)
            ]
            for move in traps[:1]:
                drop = deep(board, [best]) - deep(board, [move])
                if drop >= 300:
                    found.append(("trap", fen, move.uci(), drop))
    return found


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["trap", "play"])
    ap.add_argument("--source", default="selfplay_normal", help="match whose games are scanned")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--positions", type=int, default=900)
    ap.add_argument("--keep", type=int, default=20)
    a = ap.parse_args()
    fens = set()
    for game in read_games(sorted((RESULTS / "pgn" / a.source).glob("*.pgn"))):
        board = game.board()
        for move in game.mainline_moves():
            queens = board.pieces(chess.QUEEN, board.turn)
            if 3 <= board.fullmove_number <= 14 and len(queens) == 1 and not board.is_check():
                fens.add(board.fen())
            board.push(move)
    pool_fens = sorted(fens)
    random.Random(7).shuffle(pool_fens)
    pool_fens = pool_fens[: a.positions]
    with ThreadPoolExecutor(a.jobs) as pool:
        found = [
            x
            for part in pool.map(lambda i: scan(pool_fens[i :: a.jobs], a.kind), range(a.jobs))
            for x in part
        ]
    lines = [f"{fen};{move};{gap}" for _, fen, move, gap in found[: a.keep]]
    out = ROOT / "tests" / "data" / f"queen_{a.kind}.txt"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"{a.kind}: kept {len(lines)} of {len(found)} found")


if __name__ == "__main__":
    main()
