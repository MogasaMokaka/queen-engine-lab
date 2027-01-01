"""Speed and memory with one network and with two, on this machine: python -m laboratory.measure ENGINE

The phone has 8 slow ARM cores. GitHub's ARM machines have 4 fast ones: what is compared is the same
engine with and without the second network, one after the other, several times. Nothing else runs here.
"""

import json
import platform
import statistics
import subprocess
import sys
from pathlib import Path

from laboratory.matches import near

MIDDLE = (
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "2rq1rk1/pb1n1ppp/1p2pn2/2pp4/2PP4/1PN1PN2/PB2BPPP/2RQ1RK1 b - - 3 11",
)
ENDGAME = (
    "8/5pk1/6p1/1p1R3p/1P2r2P/6P1/5PK1/8 b - - 4 40",
    "6k1/6p1/6Pp/ppp5/3pn2P/1P3K2/1PP2P2/3N4 b - - 0 1",
    "4r1k1/5pp1/1p5p/p2r4/P2P4/1P3R1P/5PP1/4R1K1 w - - 0 30",
)
LIVE, SECOND = "Network File=leela-21-1024-25.nn", "Second Network File=leela-20-1024-25.nn"
ENDGAMES = ["Endgame Network File=leela-20-1024-25.nn", "Endgame Pieces=17"]
TIMES, MILLISECONDS = 3, 1200


def look(engine: Path, options: list[str], fens: tuple[str, ...]) -> tuple[int, int]:
    """(positions in a second, most memory in kB)"""
    with subprocess.Popen([str(engine)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        assert p.stdin and p.stdout

        def say(text: str) -> None:
            p.stdin.write(text + "\n")
            p.stdin.flush()

        for x in near(options):
            name, _, value = x.partition("=")
            say(f"setoption name {name} value {value}")
        speeds = []
        for fen in fens:
            say(f"ucinewgame\nposition fen {fen}\ngo movetime {MILLISECONDS}")
            last = 0
            for line in p.stdout:
                words = line.split()
                if "not loaded" in line:
                    raise SystemExit(line)
                if "nps" in words:
                    last = int(words[words.index("nps") + 1])
                if line.startswith("bestmove"):
                    break
            speeds.append(last)
        status = Path(f"/proc/{p.pid}/status")
        text = status.read_text(encoding="utf-8") if status.exists() else ""
        memory = next((int(x.split()[1]) for x in text.splitlines() if x.startswith("VmHWM")), 0)
        say("quit")
    return round(statistics.mean(speeds)), memory


def main() -> int:
    engine, out = Path(sys.argv[1]), {"machine": platform.machine()}
    same = ["QueenStyle=0", "OwnBook=false", LIVE, "Hash=128"]
    tests = {f"{n} threads": ([*same, f"Threads={n}"], SECOND, MIDDLE) for n in (4, 8)}
    tests["endgame, 1 thread"] = ([*same, "Threads=1"], ENDGAMES, ENDGAME)
    for name, (options, more, fens) in tests.items():
        with_it = [*options, *([more] if isinstance(more, str) else more)]
        rows = [(look(engine, options, fens), look(engine, with_it, fens)) for _ in range(TIMES)]
        one, two = ([r[i] for r in rows] for i in (0, 1))
        speed = [statistics.median(x[0] for x in side) for side in (one, two)]
        out[name] = {"one": speed[0], "two": speed[1], "ratio": round(speed[1] / speed[0], 3)}
        out[name]["each"] = [[x[0] for x in side] for side in (one, two)]
        out[name]["memory_mb"] = [round(max(x[1] for x in side) / 1024, 1) for side in (one, two)]
    print(json.dumps(out, indent=1))
    Path(f"speed-{platform.machine()}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
