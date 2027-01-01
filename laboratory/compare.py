"""The engine's score of some positions beside the slow and simple count of the same network file. That
count is what the trainer's own scores are compared with: python -m laboratory.compare ENGINE NETWORK.nn"""

import subprocess
import sys
from pathlib import Path

from lab import convert
from lab.match import ROOT


def main() -> int:
    engine, file = sys.argv[1:]
    net = convert.Net.read(Path(file).read_bytes())
    fens = (ROOT / "lab" / "endings.epd").read_text(encoding="utf-8").splitlines()[:200]
    lines = [f"setoption name Network File value {Path(file).resolve()}"]
    for fen in fens:
        lines += [f"position fen {fen}", "eval"]
    out = subprocess.run(
        [str(Path(engine).resolve())], input="\n".join([*lines, "quit", ""]), capture_output=True, text=True
    )
    said = [int(x.split()[1]) for x in out.stdout.splitlines() if x.startswith("network ")]
    ours = [net.score(*convert.from_fen(f)) for f in fens]
    apart = [abs(a - b) for a, b in zip(said, ours, strict=True)]
    print(f"{len(fens)} positions, largest difference {max(apart)} centipawns")
    return int(max(apart) > 1)


if __name__ == "__main__":
    sys.exit(main())
