"""Compares our reading of the endgame tables with python-chess's own reader.

python -m lab.check_tables      needs queen-tools/syzygy
"""

import random
import sys

import chess
import chess.engine
import chess.syzygy

from bot.power import lowest_priority, use_cores
from lab.jobs import BASE, TABLES
from lab.match import ROOT

SETS = ["KQvKR", "KRPvKR", "KBNvK", "KPPvKP", "KQPvKQ", "KRvKB", "KPvK", "KBPvKN", "KRvKPP", "KNNvKP"]


def worth(tables: chess.syzygy.Tablebase, board: chess.Board) -> int:
    """1, 0 or -1 for the side to move, with the 50-move rule and the moves already made."""
    if board.is_checkmate():
        return -1
    wdl = tables.probe_wdl(board)
    if abs(wdl) < 2 or abs(tables.probe_dtz(board)) + board.halfmove_clock > 100:
        return 0
    return 1 if wdl > 0 else -1


def place(names: str, dice: random.Random) -> chess.Board:
    while True:
        board = chess.Board(None)
        white, black = names.split("v")
        for side, letters in ((True, white), (False, black)):
            for x in letters:
                pawn = x == "P"
                free = [s for s in chess.SQUARES if not board.piece_at(s) and (not pawn or 8 <= s < 56)]
                board.set_piece_at(dice.choice(free), chess.Piece.from_symbol(x if side else x.lower()))
        board.turn = dice.random() < 0.5
        if board.is_valid() and not board.is_game_over():
            return board


def main() -> int:
    lowest_priority()
    use_cores(6, 7)
    dice, bad = random.Random(4), 0
    folders = TABLES.split(";")
    ours = chess.engine.SimpleEngine.popen_uci(str((ROOT / BASE).resolve()))
    ours.configure({"Syzygy Path": TABLES, "QueenStyle": 0, "OwnBook": False, "Hash": 16})
    with ours, chess.syzygy.open_tablebase(folders[0]) as tables:
        tables.add_directory(folders[1])
        for names in SETS:
            for _ in range(15):
                board = place(names, dice)
                start, want = board.fen(), tables.probe_wdl(board)
                # Play it out: with perfect play the result must be what the tables say.
                while not board.is_game_over(claim_draw=False) and board.halfmove_clock < 100:
                    move = ours.play(board, chess.engine.Limit(nodes=300)).move
                    before = worth(tables, board)
                    board.push(move)
                    if len(board.piece_map()) > 2 and -worth(tables, board) < before:
                        bad += 1
                        print("worse move", move, "in", board.fen())
                        break
                if want == 2 and not board.is_checkmate():
                    bad += 1
                    print("not won:", start)
    print("all correct" if not bad else f"{bad} problems")
    return min(bad, 1)


if __name__ == "__main__":
    sys.exit(main())
