"""Where do games leave our opening book, and which reply was missing? Reads games, changes nothing.

python -m lab.book_depth [BOOK]      our own games on Lichess, replayed against a book file
"""

import sys
from collections import Counter
from pathlib import Path

import chess
import chess.pgn

from lab.match import ROOT

BOOK = ROOT / "src" / "own_book.txt"


def positions(text: str, white: bool) -> tuple[dict[str, set[str]], set[str]]:
    """Our moves in each position where it is our turn, and every position in the lines."""
    moves: dict[str, set[str]] = {}
    seen: set[str] = set()
    for line in text.splitlines():
        first, *words = line.split()
        if (first == "white") != white:
            continue
        board = chess.Board()
        for word in words:
            move = board.parse_san(word)
            if board.turn == white:
                moves.setdefault(board.epd(), set()).add(move.uci())
            seen.add(board.epd())
            board.push(move)
        seen.add(board.epd())
    return moves, seen


def leave(moves: dict, white: bool, game: list[chess.Move]) -> tuple[int, str, str]:
    """How many of our moves the book knows in this game (played or not), why it ends there, and
    the moves up to that point. "reply": the other side's move is missing. "ours": we played
    something else than the book, so the rest of the game says nothing about it."""
    board, known, names = chess.Board(), 0, []
    for move in game:
        if board.turn == white:
            answers = moves.get(board.epd())
            if not answers:
                return known, "reply", " ".join(names)
            known += 1
            if move.uci() not in answers:
                return known, "ours", " ".join(names)
        names.append(board.san(move))
        board.push(move)
    return known, "over", " ".join(names)


def our_games() -> list[tuple[dict, list[chess.Move]]]:
    from bot.settings import GAMES
    from bot.store import Store

    out = []
    for r in Store().where("computer = 0 AND result IN ('win', 'draw', 'loss') ORDER BY started_at"):
        file = next(iter(GAMES.glob(f"*{r['id']}.pgn")), None)
        if file:
            with file.open(encoding="utf-8", errors="replace") as f:
                game = chess.pgn.read_game(f)
            if "FEN" not in game.headers:
                out.append((dict(r), list(game.mainline_moves())))
    return out


def main() -> None:
    text = Path(sys.argv[1] if len(sys.argv) > 1 else BOOK).read_text(encoding="utf-8")
    book = {w: positions(text, w)[0] for w in (True, False)}
    why, depth, missing = Counter(), {"reply": Counter(), "ours": Counter(), "over": Counter()}, Counter()
    games = our_games()
    for row, moves in games:
        white = row["colour"] == "white"
        known, reason, path = leave(book[white], white, moves)
        why[reason] += 1
        depth[reason][known] += 1
        if reason == "reply":
            missing[("white " if white else "black ") + path] += 1
    print(len(games), "games;", dict(why))
    for reason, d in depth.items():
        if d:
            mean = sum(k * n for k, n in d.items()) / sum(d.values())
            print(f"{reason}: our moves in the book, on average {mean:.1f}:", dict(sorted(d.items())))
    print("missing replies:")
    for path, n in missing.most_common(45):
        print(n, path)


if __name__ == "__main__":
    main()
