"""Turns a network trained on Kaggle into a file for our engine, and checks it.

python -m lab.convert quantised.bin WIDTH OUT.nn --like network-7.nn [--positions FILE.bin]

The search counts in centipawns as our networks give them. Leela's scores have another size, so
the output is scaled until the average score is the same as that of the network we use now.
"""

import argparse
import struct
from pathlib import Path

import numpy as np

STAGES, INPUTS, QA, QB = 8, 768, 255, 64
AREAS = np.array([0, 1, 2, 3, 4, 4, 5, 5, 6, 6, 6, 6] + [7] * 20)  # src/nnue.rs has the same table
KNOWN = {
    "the start": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "a queen more": "rnb1kbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "a rook less": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBN1 w Qkq - 0 1",
}


class Net:
    """All numbers of a network, and its score worked out the slow and simple way."""

    def __init__(self, weights, bias, out, out_bias, scale=400):
        self.areas = weights.shape[0] // INPUTS
        self.weights, self.bias, self.out, self.out_bias = weights, bias, out, out_bias
        self.scale = scale

    @classmethod
    def trained(cls, data: bytes, width: int, areas: int = 8) -> "Net":
        """The trainer's file: rows of the hidden layer, its bias, then each output's row."""
        words = np.frombuffer(data[: len(data) // 2 * 2], "<i2")
        a = areas * INPUTS * width
        b = a + width
        c = b + STAGES * 2 * width
        if not c + STAGES <= len(words) < c + STAGES + 32:
            raise ValueError(f"{len(words)} numbers do not fit a network {width} wide")
        weights, out = words[:a].reshape(-1, width), words[b:c].reshape(STAGES, -1)
        return cls(weights, words[a:b], out, words[c : c + STAGES].astype("<i4"))

    @classmethod
    def read(cls, data: bytes) -> "Net":
        kind, width = data[:8], struct.unpack_from("<I", data, 8)[0]
        areas, scale, head = 1, 400, 12
        if kind == b"QUEENNN3":
            areas, scale = struct.unpack_from("<II", data, 12)
            head = 20
        elif kind != b"QUEENNN2":
            raise ValueError("not a network with one output for each stage")
        words = np.frombuffer(data[head:-32], "<i2")
        a = areas * INPUTS * width
        out = words[a + width :].reshape(STAGES, -1)
        last = np.frombuffer(data[-32:], "<i4")
        return cls(words[:a].reshape(-1, width), words[a : a + width], out, last, scale)

    def problems(self) -> list[str]:
        out = []
        if np.abs(self.out).max() > 128:
            out.append("an output weight is too large for the quick sum")
        # The worst case: 32 pieces, all with the largest weight there is.
        if 32 * np.abs(self.weights.astype("i4")).max() + np.abs(self.bias.astype("i4")).max() > 32767:
            out.append("the hidden layer could overflow")
        return out

    def write(self) -> bytes:
        head = b"QUEENNN3" + struct.pack("<III", len(self.bias), self.areas, self.scale)
        parts = [self.weights.astype("<i2"), self.bias.astype("<i2"), self.out.astype("<i2")]
        return head + b"".join(p.tobytes() for p in [*parts, self.out_bias.astype("<i4")])

    def score(self, men: list[tuple[int, int, int]], white: bool) -> int:
        """Centipawns for the side to move; `men` as (colour, piece, square)."""
        total = 0
        stage = min((len(men) - 2) // 4, STAGES - 1)
        for n, view in enumerate((0, 1) if white else (1, 0)):
            flip = 56 if view else 0
            king = next(s for c, p, s in men if c == view and p == 5) ^ flip
            turn = 7 if king % 8 >= 4 else 0
            king ^= turn
            area = AREAS[king // 8 * 4 + king % 8] if self.areas > 1 else 0
            rows = [area * INPUTS + (c != view) * 384 + p * 64 + (s ^ flip ^ turn) for c, p, s in men]
            hidden = np.clip(self.bias.astype("i8") + self.weights[rows].sum(axis=0, dtype="i8"), 0, QA)
            half = len(hidden)
            total += int((hidden**2 * self.out[stage, n * half : (n + 1) * half]).sum())
        value = (int(total / QA) + int(self.out_bias[stage])) * self.scale
        return int(value / (QA * QB))


def from_fen(fen: str) -> tuple[list[tuple[int, int, int]], bool]:
    board, side = fen.split()[:2]
    men = []
    for down, row in enumerate(board.split("/")):
        file = 0
        for x in row:
            if x.isdigit():
                file += int(x)
                continue
            men.append((int(x.islower()), "pnbrqk".index(x.lower()), (7 - down) * 8 + file))
            file += 1
    return men, side == "w"


def scale_like(new: Net, old: Net, fens: list[str]) -> int:
    """The scale with which both give the same average size; decided positions count less."""
    a, b = ([abs(n.score(*from_fen(f))) for f in fens] for n in (new, old))
    pairs = [(x, y) for x, y in zip(a, b, strict=True) if y < 1000]
    return round(new.scale * sum(y for _, y in pairs) / max(1, sum(x for x, _ in pairs)))


def by_stage(new: Net, old: Net, fens: list[str], least: int = 40) -> list[float]:
    """The same for each stage of the game alone: networks from other data can give full boards the
    usual scores and endgames much smaller ones. That cost network 9 about 20 Elo."""
    sums = np.zeros((STAGES, 3))
    for fen in fens:
        men, white = from_fen(fen)
        x, y = abs(new.score(men, white)), abs(old.score(men, white))
        if y < 1000:
            sums[min((len(men) - 2) // 4, STAGES - 1)] += (x, y, 1)
    whole = sums[:, 1].sum() / max(1, sums[:, 0].sum())
    return [float(y / x) if n >= least and x else float(whole) for x, y, n in sums]


def apply(net: Net, wanted: list[float]) -> None:
    """The largest goes into the common scale, so that no output weight grows."""
    most = max(wanted)
    part = np.array(wanted) / most
    net.out = np.round(net.out * part[:, None]).astype("<i2")
    net.out_bias = np.round(net.out_bias * part).astype("<i4")
    net.scale = round(net.scale * most)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("trained", type=Path)
    ap.add_argument("width", type=int)
    ap.add_argument("out", type=Path)
    ap.add_argument("--like", type=Path, required=True)
    ap.add_argument("--fens", type=Path, required=True, help="one position in each line")
    ap.add_argument("--by-stage", action="store_true", help="each stage of the game on its own")
    args = ap.parse_args()
    net, old = Net.trained(args.trained.read_bytes(), args.width), Net.read(args.like.read_bytes())
    if found := net.problems():
        raise SystemExit("; ".join(found))
    fens = args.fens.read_text(encoding="utf-8").splitlines()
    if args.by_stage:
        wanted = by_stage(net, old, fens)
        apply(net, wanted)
        print("stages:", *(f"{x:.2f}" for x in wanted))
    else:
        net.scale = scale_like(net, old, fens)
    print("scale:", net.scale)
    for name, fen in KNOWN.items():
        print(f"{name}: new {net.score(*from_fen(fen))}, old {old.score(*from_fen(fen))}")
    a, b = (np.array([n.score(*from_fen(f)) for f in fens]) for n in (net, old))
    print("both agree by", round(float(np.corrcoef(a, b)[0, 1]), 3), "over", len(fens), "positions")
    args.out.write_bytes(net.write())
    print("written:", args.out, args.out.stat().st_size)


if __name__ == "__main__":
    main()
