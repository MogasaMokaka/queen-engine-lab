"""Point 8: Autonomous post-Kaggle chain: convert -> exam -> fast match -> long match.

Runs automatically when a Kaggle training finishes (or directly against a saved
quantised.bin for end-to-end proof). Never auto-promotes to live without passing
every gate.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

from lab import mistake_exam
from lab.match import RESULTS, TOOLS, engine_args, openings, play_chunk, summarise


def convert_network(quantised_bin: Path, out_nn: Path, like_nn: Path, width: int = 1024) -> Path:
    """Converts a Kaggle bullet quantised.bin into a queen-engine .nn file."""
    out_nn.parent.mkdir(parents=True, exist_ok=True)
    fens_file = Path(__file__).resolve().parent / "varied.epd"
    cmd = [
        sys.executable,
        "-m",
        "lab.convert",
        "--like",
        str(like_nn),
        "--fens",
        str(fens_file),
        "--by-stage",
        str(quantised_bin),
        str(width),
        str(out_nn),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not out_nn.exists() or out_nn.stat().st_size < 1_000_000:
        raise RuntimeError(f"convert failed (rc={res.returncode}): {res.stderr.strip()[:300]}")
    return out_nn


def run_chain(
    label: str,
    quantised_bin: Path,
    engine_bin: Path,
    live_nn: Path,
    out_dir: Path,
    fast_games: int = 2,
    tc: str = "1+0.02",
    scale: int = 300,
) -> dict:
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Convert
    cand_nn = out_dir / f"{label}.nn"
    convert_network(quantised_bin, cand_nn, like_nn=live_nn)
    print(f"[CHAIN 1/4] Converted {quantised_bin.name} -> {cand_nn.name} ({cand_nn.stat().st_size:,} bytes)")

    # 2. Mistake exam (normal + phone speed)
    exam_res = mistake_exam.check_candidate(label, str(engine_bin), str(cand_nn))
    print(
        f"[CHAIN 2/4] Mistake exam: normal {exam_res['normal']['avoided']}/{exam_res['normal']['total']} "
        f"| phone {exam_res['phone']['avoided']}/{exam_res['phone']['total']} "
        f"| decides={exam_res['decides']} passed={exam_res['passed']}"
    )

    # 3. Fast match (very few games in proof mode)
    pgn_path = out_dir / f"{label}_fast.pgn"
    if pgn_path.exists():
        pgn_path.unlink()
    pairs = max(1, fast_games // 2)
    fens = openings(pairs, seed=1, book="varied.epd")
    sides = engine_args("A", engine_bin, [f"Network File={cand_nn.as_posix()}", "Hash=64", "OwnBook=false"])
    sides += engine_args("B", engine_bin, [f"Network File={live_nn.as_posix()}", "Hash=64", "OwnBook=false"])
    play_chunk(pgn_path, fens, sides, tc)
    summary = summarise(f"{label}_fast", [pgn_path])
    fast_won = summary["elo"] > summary["margin"]
    print(
        f"[CHAIN 3/4] Fast match ({summary['games']} games, {tc}): "
        f"{summary['wins']}W/{summary['draws']}D/{summary['losses']}L "
        f"({summary['elo']:+.1f} ± {summary['margin']:.1f} Elo) -> fast_won={fast_won}"
    )

    # 4. Long match gate
    next_step = "queue_long_match_3000" if (fast_won and exam_res["passed"]) else "stop_not_stronger"
    print(f"[CHAIN 4/4] Long match decision: {next_step}")

    report = {
        "label": label,
        "time": time.time(),
        "seconds": round(time.time() - t0, 1),
        "converted_nn": str(cand_nn),
        "converted_bytes": cand_nn.stat().st_size,
        "exam": exam_res,
        "fast_match": summary,
        "long_match_decision": next_step,
    }
    (out_dir / f"{label}_chain.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit("Usage: python -m lab.kaggle_chain LABEL QUANTISED_BIN [FAST_GAMES]")
    label = sys.argv[1]
    qbin = Path(sys.argv[2])
    fast_games = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    engine_bin = TOOLS / "live" / "v6.exe"
    live_nn = TOOLS / "live" / "leela-3-1024-10.nn"
    out_dir = RESULTS / "daily" / "chains"
    run_chain(label, qbin, engine_bin, live_nn, out_dir, fast_games=fast_games)


if __name__ == "__main__":
    main()
