"""Phase 2: Analyze losses and missed-win draws using Stockfish (judge only).

For every loss, and every draw where we reached a winning advantage (>= +200 cp),
Stockfish finds the exact move where it went wrong, the better move, and classifies
the mistake into one of: opening, tactics, king safety, bad plan, endgame, clock.
"""

import io
import json
import sys
import time
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab.king_defence import points
from lab.match import RESULTS, TOOLS, tool

DAILY_DIR = RESULTS / "daily"
GAMES_FILE = DAILY_DIR / "games.jsonl"
ANALYSIS_FILE = DAILY_DIR / "analysis.json"

QUICK_NODES = 120_000
DEEP_NODES = 600_000
WINNING_CP = 200  # draw is a "should have won" draw if our best eval reached >= +2.00
MIN_DROP = 0.08  # expected-points drop worth reporting
MAX_PER_RUN = 20


def find_stockfish() -> Path:
    for pat in ("stockfish/**/stockfish*.exe", "stockfish/**/stockfish*"):
        for p in sorted(TOOLS.glob(pat)):
            if p.is_file():
                return p
    return tool("stockfish/**/stockfish*.exe")


def load_analysis(path: Path = ANALYSIS_FILE) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"games": {}}


def save_analysis(data: dict, path: Path = ANALYSIS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _king_danger(board: chess.Board, us: bool) -> bool:
    ksq = board.king(us)
    if ksq is None:
        return False
    if board.is_check():
        return True
    enemy = not us
    # Enemy attackers near our king or uncastled in middlegame.
    kf, kr = chess.square_file(ksq), chess.square_rank(ksq)
    attackers = 0
    for sq in chess.SQUARES:
        if abs(chess.square_file(sq) - kf) <= 2 and abs(chess.square_rank(sq) - kr) <= 2:
            if board.is_attacked_by(enemy, sq):
                attackers += 1
    return attackers >= 5


def classify_reason(
    status: str,
    move_no: int,
    board_before: chess.Board,
    us: bool,
    before_cp: int,
    after_cp: int,
    clock_before_cs: int | None,
) -> str:
    """Assigns one of the 6 exact mistake reasons."""
    if status == "outoftime" or (clock_before_cs is not None and clock_before_cs <= 1000):
        return "clock"
    if move_no <= 12:
        return "opening"
    pieces = len(board_before.piece_map())
    if pieces <= 12:
        return "endgame"
    if _king_danger(board_before, us):
        return "king safety"
    drop_cp = before_cp - after_cp
    if drop_cp >= 180 or before_cp >= 2500 or after_cp <= -2500:
        return "tactics"
    return "bad plan"


def _parse_moves(game: dict) -> list[str]:
    moves_str = (game.get("moves") or "").strip()
    if moves_str:
        return moves_str.split()
    pgn = game.get("pgn", "")
    if not pgn:
        return []
    parsed = chess.pgn.read_game(io.StringIO(pgn))
    if not parsed:
        return []
    out = []
    b = parsed.board()
    for m in parsed.mainline_moves():
        out.append(b.san(m))
        b.push(m)
    return out


def analyze_game(sf: chess.engine.SimpleEngine, game: dict, quick: int = QUICK_NODES, deep: int = DEEP_NODES) -> dict | None:
    """Returns analysis dict for a loss or missed-win draw, else None."""
    result = game.get("result")
    if result not in {"loss", "draw"}:
        return None
    us_white = game.get("us") == "white"
    board = chess.Board()
    san_moves = _parse_moves(game)
    if not san_moves:
        return None
    clocks = game.get("clocks") or []  # centiseconds remaining after each ply

    def eval_pos(b: chess.Board, nodes: int, only=None) -> tuple[int, chess.Move | None]:
        if b.is_game_over():
            if b.is_checkmate():
                return (-3000 if b.turn == us_white else 3000), None
            return 0, None
        info = sf.analyse(b, chess.engine.Limit(nodes=nodes), root_moves=only)
        score = info["score"].pov(us_white).score(mate_score=3000)
        best = info["pv"][0] if info.get("pv") else None
        return score, best

    mine = []
    peak_cp = -3000
    before_cp, _ = eval_pos(board, quick)
    for idx, san in enumerate(san_moves):
        try:
            move = board.parse_san(san)
        except ValueError:
            break
        here = board.copy()
        is_our_turn = here.turn == us_white
        clock_cs = clocks[idx - 2] if (idx >= 2 and idx - 2 < len(clocks)) else None
        board.push(move)
        after_cp, _ = eval_pos(board, quick)
        if is_our_turn:
            peak_cp = max(peak_cp, before_cp)
            drop_pts = points(before_cp) - points(after_cp)
            mine.append(
                {
                    "ply": idx + 1,
                    "move_no": here.fullmove_number,
                    "played": san,
                    "uci": move.uci(),
                    "fen": here.fen(),
                    "before_cp": before_cp,
                    "after_cp": after_cp,
                    "drop_pts": drop_pts,
                    "clock_cs": clock_cs,
                }
            )
        before_cp = after_cp

    if not mine:
        return None

    # For draws: only keep "should have won" draws where we reached >= +200 cp.
    if result == "draw" and peak_cp < WINNING_CP:
        return None

    # Pick the largest drop before we were already hopelessly lost (>-250 cp for losses, any for draws).
    candidates = [x for x in mine if (x["before_cp"] > -250 or result == "draw")]
    if not candidates:
        candidates = mine
    candidates.sort(key=lambda x: x["drop_pts"], reverse=True)
    worst = candidates[0]

    # Deep verify the worst move and get Stockfish's best move.
    here = chess.Board(worst["fen"])
    d_before, best_move = eval_pos(here, deep)
    d_after, _ = eval_pos(here, deep, only=[chess.Move.from_uci(worst["uci"])])
    best_san = here.san(best_move) if best_move else ""
    best_uci = best_move.uci() if best_move else ""

    reason = classify_reason(
        status=game.get("status", ""),
        move_no=worst["move_no"],
        board_before=here,
        us=us_white,
        before_cp=d_before,
        after_cp=d_after,
        clock_before_cs=worst.get("clock_cs"),
    )

    return {
        "id": game["id"],
        "day_eat": game.get("day_eat", ""),
        "result": result,
        "status": game.get("status", ""),
        "opponent": game.get("opponent", ""),
        "opponent_rating": game.get("opponent_rating"),
        "clock": game.get("clock", ""),
        "us": game.get("us", ""),
        "opening": game.get("opening", ""),
        "move_no": worst["move_no"],
        "played": worst["played"],
        "played_uci": worst["uci"],
        "best_move": best_san,
        "best_uci": best_uci,
        "fen": worst["fen"],
        "before_cp": d_before,
        "after_cp": d_after,
        "drop_cp": d_before - d_after,
        "peak_cp": peak_cp,
        "reason": reason,
        "analyzed_at": time.time(),
    }


def analyze_new(
    games_path: Path = GAMES_FILE,
    analysis_path: Path = ANALYSIS_FILE,
    quick: int = QUICK_NODES,
    deep: int = DEEP_NODES,
    max_per_run: int = MAX_PER_RUN,
) -> list[dict]:
    if not games_path.exists():
        return []
    data = load_analysis(analysis_path)
    known = data.setdefault("games", {})
    to_check = []
    for line in games_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        g = json.loads(line)
        if g["id"] in known:
            continue
        if g.get("result") in {"loss", "draw"}:
            to_check.append(g)

    if not to_check:
        return []

    results = []
    sf_path = find_stockfish()
    with chess.engine.SimpleEngine.popen_uci(str(sf_path)) as sf:
        sf.configure({"Threads": 2, "Hash": 256})
        if (TOOLS / "syzygy" / "wdl").exists():
            sf.configure({"SyzygyPath": ":".join(str(TOOLS / "syzygy" / k) for k in ("wdl", "dtz"))})
        for g in to_check[:max_per_run]:
            found = analyze_game(sf, g, quick=quick, deep=deep)
            if found is not None:
                known[g["id"]] = found
                results.append(found)
            else:
                # Mark as checked draw (not a missed win) so we never re-analyze it.
                known[g["id"]] = {"id": g["id"], "result": g.get("result"), "skipped": True}
            save_analysis(data, analysis_path)
    return results


def main() -> None:
    quick, deep = QUICK_NODES, DEEP_NODES
    args = sys.argv[1:]
    if "--quick" in args:
        quick = int(args[args.index("--quick") + 1])
    if "--deep" in args:
        deep = int(args[args.index("--deep") + 1])
    found = analyze_new(quick=quick, deep=deep)
    print(f"Analyzed {len(found)} new mistakes (losses / missed-win draws).")
    for f in found:
        print(
            f"  {f['id']} vs {f['opponent']} ({f['result']}): "
            f"move {f['move_no']} {f['played']} -> better {f['best_move']} "
            f"[{f['reason']}] ({f['before_cp']:+d} -> {f['after_cp']:+d} cp)"
        )


if __name__ == "__main__":
    main()
