"""Games under the conditions of a real Lichess game: no increment, and the measured
delay taken from the clock on every move. Shows whether a setup loses on time.

python -m lab.real_clock NAME --a A.json --b B.json --games 50 --base 180 --speed 1

A setup file: {"cmd": "...", "options": {...}, "ponder": true, "margin": 50}
--speed 10 plays everything, the delay included, ten times as fast.
--endless ignores draws by repetition and the 50-move rule up to --moves moves, to see
the clock survive a very long game (those results say nothing about strength).
Finished pairs are kept, so it can be stopped at any time. Sends nothing.
"""

import argparse
import json
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from lab.match import PRACTICE, RESULTS, finished, frozen, openings, save, summarise
from lab.promote import as_options, options_for_tests, passed
from lab.safe import write_text
from lab.sprt import BOUND, evidence, pair_counts
from lab.stats import points_for, read_games


def delay(dice: random.Random) -> float:
    """Seconds one move costs on Lichess beyond our thinking, as measured in live games:
    half below 0.46, nine of ten below 0.69, the worst about 1.0."""
    x = dice.random()
    if x < 0.8:
        return dice.uniform(0.42, 0.52)
    return dice.uniform(0.52, 0.75) if x < 0.96 else dice.uniform(0.75, 1.05)


def play(fen: str, white: str, setups: dict, a: argparse.Namespace, seed: int) -> chess.pgn.Game:
    dice = random.Random(seed)
    board = chess.Board(fen)
    game = chess.pgn.Game()
    game.setup(board)
    names = {True: white, False: "B" if white == "A" else "A"}
    game.headers.update(White=names[True], Black=names[False], TimeControl=f"{a.base}+{a.inc}")
    engines = {}
    clock = {True: a.base / a.speed, False: a.base / a.speed}
    node, ending = game, "normal"
    drawn, go_on = False, getattr(a, "go_on", 0)  # a drawn game goes on, only to test the clocks
    cost = getattr(a, "delay", delay)
    try:
        for side, name in names.items():
            engines[side] = chess.engine.SimpleEngine.popen_uci(setups[name]["cmd"], timeout=60)
            engines[side].configure(setups[name]["options"])
        while True:
            over = board.outcome(claim_draw=not a.endless and not drawn)
            if over and over.winner is None and any(board.legal_moves):
                if go_on and not drawn and not board.is_insufficient_material():
                    drawn = True
                    game.headers["Result"] = "1/2-1/2"
                if a.endless or drawn and not board.is_insufficient_material():
                    over = None
            if drawn and (over or board.fullmove_number > go_on):
                break
            if over or board.fullmove_number > a.moves:
                game.headers["Result"] = over.result() if over else "1/2-1/2"
                if not over:
                    ending = "adjudication"
                break
            me = board.turn
            setup = setups[names[me]]
            margin = setup.get("margin", 0) / 1000 / a.speed
            limit = chess.engine.Limit(
                white_clock=max(clock[True] - margin * me, 0.001),
                black_clock=max(clock[False] - margin * (not me), 0.001),
                white_inc=a.inc / a.speed,
                black_inc=a.inc / a.speed,
            )
            # A shuffled game would end at once for the engine: show it the bare position.
            shown = chess.Board(board.fen()) if a.endless or drawn else board
            if a.endless or drawn:
                shown.halfmove_clock = 0
            begun = time.perf_counter()
            # The client asks with the same call, pondering included.
            reply = engines[me].play(
                shown, limit, info=chess.engine.INFO_ALL, ponder=setup.get("ponder", False), game=seed
            )
            thought = time.perf_counter() - begun
            lost = setup.get("cost", cost)  # a side may have a delay of its own
            if board.fullmove_number > 1:
                if setup.get("two_speed"):
                    delay_s = lost(dice, thought * a.speed)
                else:
                    delay_s = lost(dice)
                clock[me] -= thought + delay_s / a.speed
            else:
                clock[me] -= thought
            if clock[me] <= 0 and drawn:
                game.headers["LongFlag"] = names[me]
                break
            if clock[me] <= 0:
                game.headers["Result"] = "0-1" if me else "1-0"
                ending = "time forfeit"
                break
            clock[me] += a.inc / a.speed
            board.push(reply.move)
            if drawn:
                continue
            node = node.add_variation(reply.move)
            info = reply.info
            node.comments = [
                f"t={thought:.3f} left={clock[me]:.2f} d={info.get('depth', 0)} n={info.get('nps', 0)}"
            ]
    except chess.engine.EngineError as e:
        game.headers["Result"] = "0-1" if board.turn else "1-0"
        ending = f"engine error: {e}"
    finally:
        for e in engines.values():
            e.close()
    game.headers["Termination"] = ending
    if go_on:
        game.headers["Lasted"] = str(board.fullmove_number)
        for side, name in names.items():
            game.headers[f"Left{name}"] = f"{clock[side]:.1f}"
    return game


def usage(files: list[Path]) -> None:
    """Depth, speed and clock use of both sides."""
    seen: dict[str, dict[str, list[float]]] = {n: {k: [] for k in "tdnl"} for n in "AB"}
    longest = []
    for game in read_games(files):
        left = {}
        for node in game.mainline():
            who = game.headers["Black" if node.board().turn else "White"]
            parts = dict(x.split("=") for x in " ".join(node.comments).split() if "=" in x)
            if "t" not in parts:
                continue
            for k in "tdn":
                seen[who][k].append(float(parts[k]))
            left[who] = float(parts["left"])
        for who, v in left.items():
            seen[who]["l"].append(v)
        longest.append(game.end().board().fullmove_number)
    print(f"game length: median {statistics.median(longest):.0f} moves, longest {max(longest)}")
    for who, s in seen.items():
        if s["t"]:
            print(
                f"{who}: median {statistics.median(s['t']):.3f} s a move, longest {max(s['t']):.2f} s, depth"
                f" {statistics.median(s['d']):.0f}, {statistics.median(s['n']) / 1e6:.2f}M nps, clock left at"
                f" the end: median {statistics.median(s['l']):.1f} s, least {min(s['l']):.2f} s"
            )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--a", type=Path)
    ap.add_argument("--b", type=Path)
    ap.add_argument("--build", type=Path, help="this program for both sides instead of setup files")
    ap.add_argument("--new", nargs="*", default=[], help="with --build: options of side A only")
    ap.add_argument("--title", default="", help="stop when the answer is clear, and use a passed test")
    ap.add_argument("--games", type=int, default=50)
    ap.add_argument("--base", type=float, default=180)
    ap.add_argument("--inc", type=float, default=0, help="extra seconds a move")
    ap.add_argument("--speed", type=float, default=1)
    ap.add_argument("--moves", type=int, default=400)
    ap.add_argument("--endless", action="store_true")
    ap.add_argument("--cores", type=int, nargs=2, default=[0, 5])
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--openings", default="varied.epd")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    from bot.power import use_cores

    use_cores(*a.cores)
    if a.build:
        program = frozen(a.build)
        same = ["Hash=16", "QueenStyle=0", "OwnBook=false", *options_for_tests()]
        same += [f"Move Overhead={round(515 / a.speed)}"]
        setups = {
            n: {"cmd": str(program), "options": as_options([*same, *more]), "margin": 50}
            for n, more in (("A", a.new), ("B", []))
        }
    else:
        setups = {n: json.loads(p.read_text(encoding="utf-8")) for n, p in (("A", a.a), ("B", a.b))}
    if PRACTICE:
        a.games = 2
    folder = RESULTS / "pgn" / a.name
    folder.mkdir(parents=True, exist_ok=True)
    fens = openings(a.games // 2, a.seed, a.openings)
    files = [folder / f"chunk_{i:04}.pgn" for i in range(len(fens))]

    counts, answer = [0] * 5, ""

    def pair(i: int) -> None:
        nonlocal counts, answer
        if finished(files[i], 2):
            counts = [x + y for x, y in zip(counts, pair_counts(files[i]), strict=True)]
            return
        if a.title and answer:
            return
        games = [play(fens[i], white, setups, a, 1000 * i + k) for k, white in enumerate("AB")]
        write_text(files[i], "\n\n".join(str(g) for g in games) + "\n\n")
        print(
            i,
            [(g.headers["White"], g.headers["Result"], g.headers["Termination"]) for g in games],
            flush=True,
        )
        counts = [x + y for x, y in zip(counts, pair_counts(files[i]), strict=True)]
        value = evidence(counts, 0, 12)
        answer = answer or ("PASSED" if value >= BOUND else "FAILED" if value <= -BOUND else "")

    with ThreadPoolExecutor(max(1, a.concurrency // 2)) as pool:  # both sides think all the time
        list(pool.map(pair, range(len(fens))))
    row = summarise(a.name, [f for f in files if finished(f, 2)])
    if a.title:
        row |= {"verdict": answer or "UNDECIDED", "title": a.title, "time": round(time.time())}
        lost = [g for g in read_games([f for f in files if f.exists()]) if "time" in g.headers["Termination"]]
        if any(points_for(g, "A") == 0 for g in lost):
            row["verdict"] = "FAILED"  # a clock plan that ever loses on time is never used
        if row["verdict"] == "PASSED":
            passed(a.name, a.title, frozen(a.build), a.new, row)
    if not a.endless:
        save(row)
    for k in ("wins", "draws", "losses", "elo", "margin", "games", "problem_endings"):
        print(f"{k:16} {row[k]}")
    usage([f for f in files if f.exists()])


if __name__ == "__main__":
    main()
