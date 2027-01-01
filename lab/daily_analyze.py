"""Phase 2: Analyze EVERY real chess mistake from wins, draws, and losses using Stockfish.

Rules:
  - Technical losses (outoftime / timeout / disconnect) are NOT chess mistakes.
    They are recorded separately in `technical_losses` and NEVER enter the
    mistake exam or training mix.
  - Never save a "mistake" where best_move == played or the difference is tiny
    (< MIN_DROP_CP centipawns AND < MIN_DROP_PTS expected points).
  - Save EVERY real mistake in each game (up to MAX_PER_GAME), not only one,
    across wins, draws, AND losses.
  - Stockfish is used ONLY to judge, never its code or network.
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
# Collected but not analysed yet: saved, or these games would be lost (they already count as seen).
UNCHECKED_FILE = DAILY_DIR / "unchecked.jsonl"

QUICK_NODES = 80_000
DEEP_NODES = 350_000
MIN_DROP_CP = 60  # ignore tiny eval noise
MIN_DROP_PTS = 0.06  # expected-points drop required to count as a real mistake
MAX_PER_GAME = 5  # keep up to 5 real mistakes per game
# Smaller mistakes are lessons for the next network, never part of the exam: ("small_mistakes").
SMALL_CP, SMALL_PTS, SMALL_PER_GAME = 30, 0.03, 8
SMALL_KEPT = 500  # the newest ones: this file is saved every night, for years
MAX_GAMES_PER_RUN = 150  # about ten seconds each

# Known technical losses (connection drop / timeout while not lost).
TECHNICAL_IDS = {"UsnRF2kt", "0hBd99YU"}


def find_stockfish() -> Path:
    for pat in ("stockfish/**/stockfish*.exe", "stockfish/**/stockfish*"):
        for p in sorted(TOOLS.glob(pat)):
            if p.is_file():
                return p
    return tool("stockfish/**/stockfish*.exe")


def load_analysis(path: Path = ANALYSIS_FILE) -> dict:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("games", {})
        data.setdefault("mistakes", [])
        data.setdefault("technical_losses", [])
        return data
    return {"games": {}, "mistakes": [], "technical_losses": []}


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
    kf, kr = chess.square_file(ksq), chess.square_rank(ksq)
    attackers = 0
    for sq in chess.SQUARES:
        near = abs(chess.square_file(sq) - kf) <= 2 and abs(chess.square_rank(sq) - kr) <= 2
        if near and board.is_attacked_by(enemy, sq):
            attackers += 1
    return attackers >= 5


def classify_reason(move_no: int, board_before: chess.Board, us: bool, before_cp: int, after_cp: int) -> str:
    """Assigns one of the 5 chess mistake reasons (technical/clock handled separately)."""
    if move_no <= 12:
        return "opening"
    if len(board_before.piece_map()) <= 12:
        return "endgame"
    if _king_danger(board_before, us):
        return "king safety"
    drop_cp = before_cp - after_cp
    if drop_cp >= 180 or before_cp >= 2500 or after_cp <= -2500:
        return "tactics"
    return "bad plan"


def is_technical_loss(game: dict) -> bool:
    if game.get("id") in TECHNICAL_IDS:
        return True
    if game.get("result") != "loss":
        return False
    return game.get("status") in {"outoftime", "timeout", "cheat", "noStart"}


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


def analyze_game(
    sf: chess.engine.SimpleEngine,
    game: dict,
    quick: int = QUICK_NODES,
    deep: int = DEEP_NODES,
) -> tuple[list[dict], dict | None]:
    """Returns (list_of_real_chess_mistakes, technical_loss_or_None)."""
    gid = game["id"]
    if is_technical_loss(game):
        tech = {
            "id": gid,
            "day_eat": game.get("day_eat", ""),
            "opponent": game.get("opponent", ""),
            "status": game.get("status", "timeout"),
            "clock": game.get("clock", ""),
            "reason": "timeout/connection",
        }
        return [], tech

    us_white = game.get("us") == "white"
    board = chess.Board()
    san_moves = _parse_moves(game)
    if not san_moves:
        return [], None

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
    before_cp, _ = eval_pos(board, quick)
    for idx, san in enumerate(san_moves):
        try:
            move = board.parse_san(san)
        except ValueError:
            break
        here = board.copy()
        is_our_turn = here.turn == us_white
        board.push(move)
        after_cp, _ = eval_pos(board, quick)
        if is_our_turn:
            drop_pts = points(before_cp) - points(after_cp)
            drop_cp = before_cp - after_cp
            # Only consider real drops before we are already completely lost.
            if before_cp > -350 and drop_pts >= SMALL_PTS and drop_cp >= SMALL_CP:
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
                    }
                )
        before_cp = after_cp

    mine.sort(key=lambda x: x["drop_pts"], reverse=True)
    mistakes: list[dict] = []
    for place, cand in enumerate(mine[:SMALL_PER_GAME]):
        here = chess.Board(cand["fen"])
        d_before, best_move = eval_pos(here, deep)
        d_after, _ = eval_pos(here, deep, only=[chess.Move.from_uci(cand["uci"])])
        if not best_move:
            continue
        best_san = here.san(best_move)
        best_uci = best_move.uci()
        drop_cp = d_before - d_after
        drop_pts = points(d_before) - points(d_after)
        # Never save if best move == played move or difference is tiny.
        if best_uci == cand["uci"] or drop_cp < SMALL_CP or drop_pts < SMALL_PTS:
            continue
        real = drop_cp >= MIN_DROP_CP and drop_pts >= MIN_DROP_PTS
        small = not real or place >= MAX_PER_GAME
        reason = classify_reason(cand["move_no"], here, us_white, d_before, d_after)
        mistakes.append(
            {
                "id": gid,
                "day_eat": game.get("day_eat", ""),
                "result": game.get("result", ""),
                "status": game.get("status", ""),
                "opponent": game.get("opponent", ""),
                "opponent_rating": game.get("opponent_rating"),
                "clock": game.get("clock", ""),
                "us": game.get("us", ""),
                "opening": game.get("opening", ""),
                "move_no": cand["move_no"],
                "played": cand["played"],
                "played_uci": cand["uci"],
                "best_move": best_san,
                "best_uci": best_uci,
                "fen": cand["fen"],
                "line": " ".join(san_moves[: cand["ply"] - 1]) if reason == "opening" else "",
                "before_cp": d_before,
                "after_cp": d_after,
                "drop_cp": drop_cp,
                "reason": reason,
                "small": small,
                "analyzed_at": time.time(),
            }
        )
    return mistakes, None


def analyze_new(
    games_path: Path = GAMES_FILE,
    analysis_path: Path = ANALYSIS_FILE,
    quick: int = QUICK_NODES,
    deep: int = DEEP_NODES,
    max_games: int = MAX_GAMES_PER_RUN,
    recheck_all: bool = False,
) -> dict:
    unchecked_path = analysis_path.with_name(UNCHECKED_FILE.name)
    if not games_path.exists() and not unchecked_path.exists():
        return load_analysis(analysis_path)
    data = load_analysis(analysis_path)
    # Clean out any old technical losses (e.g., UsnRF2kt, 0hBd99YU) or bogus same-move entries.
    data["mistakes"] = [
        m
        for m in data.get("mistakes", [])
        if m.get("id") not in TECHNICAL_IDS
        and m.get("reason") != "clock"
        and m.get("played_uci") != m.get("best_uci")
        and m.get("drop_cp", 0) >= MIN_DROP_CP
    ]
    data.setdefault("small_mistakes", [])
    known_games = data.setdefault("games", {})
    tech_by_id = {t["id"]: t for t in data.setdefault("technical_losses", [])}

    waiting = {}
    for path in (unchecked_path, games_path):
        for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
            if line.strip():
                g = json.loads(line)
                if recheck_all or g["id"] not in known_games:
                    waiting[g["id"]] = g
    to_check = list(waiting.values())
    left = to_check[max_games:]
    # Without the game's text, which names both players: the moves are enough.
    slim = [{k: v for k, v in g.items() if k not in {"pgn", "clocks"}} for g in left]
    unchecked_path.write_text("".join(json.dumps(g) + "\n" for g in slim), encoding="utf-8")

    if not to_check:
        data["technical_losses"] = sorted(tech_by_id.values(), key=lambda x: x["id"])
        save_analysis(data, analysis_path)
        return data

    existing_keys = {(m["id"], m["fen"]) for m in [*data["mistakes"], *data["small_mistakes"]]}
    sf_path = find_stockfish()
    with chess.engine.SimpleEngine.popen_uci(str(sf_path)) as sf:
        sf.configure({"Threads": 2, "Hash": 256})
        if (TOOLS / "syzygy" / "wdl").exists():
            sf.configure({"SyzygyPath": ":".join(str(TOOLS / "syzygy" / k) for k in ("wdl", "dtz"))})
        for g in to_check[:max_games]:
            gid = g["id"]
            mistakes, tech = analyze_game(sf, g, quick=quick, deep=deep)
            if tech is not None:
                tech_by_id[gid] = tech
                known_games[gid] = {"id": gid, "technical": True, "status": tech["status"]}
            else:
                for m in mistakes:
                    key = (m["id"], m["fen"])
                    if key not in existing_keys:
                        small = m.pop("small", False)
                        data["small_mistakes" if small else "mistakes"].append(m)
                        existing_keys.add(key)
                known_games[gid] = {
                    "id": gid,
                    "result": g.get("result", ""),
                    "mistakes": sum(1 for m in data["mistakes"] if m["id"] == gid),
                    "technical": False,
                }
            data["technical_losses"] = sorted(tech_by_id.values(), key=lambda x: x["id"])
            del data["small_mistakes"][:-SMALL_KEPT]
            save_analysis(data, analysis_path)
    return data


def main() -> None:
    quick, deep, max_g = QUICK_NODES, DEEP_NODES, MAX_GAMES_PER_RUN
    recheck = "--recheck" in sys.argv
    args = sys.argv[1:]
    if "--quick" in args:
        quick = int(args[args.index("--quick") + 1])
    if "--deep" in args:
        deep = int(args[args.index("--deep") + 1])
    if "--max-games" in args:
        max_g = int(args[args.index("--max-games") + 1])
    data = analyze_new(quick=quick, deep=deep, max_games=max_g, recheck_all=recheck)
    print(
        f"Analysis complete: {len(data['mistakes'])} real chess mistakes, "
        f"{len(data.get('small_mistakes', []))} small ones (lessons only), "
        f"{len(data['technical_losses'])} technical losses (excluded from exam/training)."
    )
    for t in data["technical_losses"]:
        print(f"  [TECH] {t['id']} vs {t['opponent']} ({t['status']})")
    for m in data["mistakes"][-15:]:
        print(
            f"  [CHESS] {m['id']} ({m['result']}) vs {m['opponent']}: "
            f"move {m['move_no']} {m['played']} -> {m['best_move']} "
            f"[{m['reason']}] ({m['before_cp']:+d} -> {m['after_cp']:+d} cp, drop {m['drop_cp']})"
        )


if __name__ == "__main__":
    main()
