"""How much does background work slow the live engine down?

Runs the live engine on its own cores, alone and then beside 2, 4, 6, 8 and 10 busy copies
at the lowest priority on the other cores. Sends nothing.
"""

import subprocess
import sys
import time

import chess
import chess.engine

from bot.power import lowest_priority, normal_priority, use_cores
from bot.settings import LIVE_CORES, LIVE_ENGINE
from lab.worker import FIRST_CORE, LAST_CORE

FENS = [
    "r1bq1rk1/pp2bppp/2n1pn2/2pp4/3P1B2/2PBPN2/PP1N1PPP/R2QK2R w KQ - 0 8",
    "r4rk1/1b2bppp/pq2pn2/1p6/3BP3/P1NB4/1P3PPP/R2QR1K1 b - - 0 15",
    "8/5pk1/1p2p1p1/p2rP2p/P2P1P1P/1P2R1P1/5K2/8 w - - 0 40",
]


def busy(count: int) -> None:
    """Child process: `count` engines that think without end."""
    lowest_priority()
    use_cores(FIRST_CORE, LAST_CORE)
    engines = [chess.engine.SimpleEngine.popen_uci(str(LIVE_ENGINE)) for _ in range(count)]
    for i, e in enumerate(engines):
        e.configure({"Hash": 16, "OwnBook": False})
        e.analysis(chess.Board(FENS[i % len(FENS)]))
    time.sleep(3600)


def speed(threads: int) -> float:
    with chess.engine.SimpleEngine.popen_uci(str(LIVE_ENGINE)) as e:
        e.configure({"Hash": 128, "Threads": threads, "QueenStyle": 0, "OwnBook": False})
        nodes = seconds = 0.0
        for fen in FENS:
            info = e.analyse(chess.Board(fen), chess.engine.Limit(time=1.5), game=object())
            nodes, seconds = nodes + info["nodes"], seconds + info["time"]
    return nodes / seconds / 1e6


def main() -> None:
    use_cores(*LIVE_CORES)
    normal_priority()
    for count in (0, 2, 4, 6, 8, 10, 0):
        load = subprocess.Popen([sys.executable, "-m", "lab.slowdown", str(count)]) if count else None
        time.sleep(4)
        line = f"{count:2} background engines: live speed {speed(1):.2f}M a second with 1 thread"
        print(line + f", {speed(2):.2f}M with 2 threads", flush=True)
        if load:
            subprocess.run(["taskkill", "/PID", str(load.pid), "/T", "/F"], capture_output=True)
            load.wait()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        busy(int(sys.argv[1]))
    else:
        main()
