"""Rating estimate and charts from lab/results/matches.csv.  Run: python -m lab.report"""

import csv
import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from lab.match import RESULTS  # noqa: E402

INK, SOFT, GRID, AXIS, BLUE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0"
TESTS = {
    "T_margin25": "Opening margin 25 instead of 50",
    "T_half": "Half-strength style bonuses",
    "P_keep": "Avoid equal queen trades",
    "P_team": "Queen + knight/bishop attacks",
    "P_storm": "Opposite-side castling attack",
    "P_fork": "Safe double attacks",
    "P_book": "Opening book",
    "P_qa5_vs_qd6": "Scandinavian: 3...Qa5 over 3...Qd6",
}


def load() -> dict[str, dict[str, str]]:
    with (RESULTS / "matches.csv").open(encoding="utf-8", newline="") as f:
        return {r["match"]: r for r in csv.DictReader(f)}


def rating(levels: dict[int, tuple[float, int]]) -> tuple[float, float]:
    """Most likely rating given {opponent rating: (points, games)}, with a 95% margin."""

    def expected(r: float, opponent: int) -> float:
        return 1 / (1 + 10 ** ((opponent - r) / 400))

    low, high = 0.0, 5000.0
    for _ in range(60):
        mid = (low + high) / 2
        surplus = sum(points - n * expected(mid, o) for o, (points, n) in levels.items())
        low, high = (mid, high) if surplus > 0 else (low, mid)
    information = sum(n * (p := expected(low, o)) * (1 - p) for o, (_, n) in levels.items())
    return low, 1.96 / (math.log(10) / 400 * math.sqrt(information))


def figure(title: str, subtitle: str, height: float):
    plt.rcParams["font.family"] = ["Segoe UI", "DejaVu Sans"]
    fig, ax = plt.subplots(figsize=(8, height), dpi=160)
    fig.patch.set_facecolor("#ffffff")
    ax.set_title(title + "\n", loc="left", fontsize=13, color=INK, fontweight="bold")
    ax.text(0, 1.02, subtitle, transform=ax.transAxes, fontsize=9.5, color=SOFT, va="bottom")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(colors=SOFT, length=0, labelsize=9.5)
    ax.set_axisbelow(True)
    return fig, ax


def dots(ax, labels: list[str], rows: list[dict[str, str]]) -> None:
    """One row per match: the Elo difference with its 95% range, value written beside it."""
    for y, row in enumerate(rows):
        elo, margin = float(row["elo"]), float(row["margin"])
        ax.plot([elo - margin, elo + margin], [y, y], color=BLUE, lw=2, solid_capstyle="round")
        ax.plot(elo, y, "o", color=BLUE, ms=9, mec="#ffffff", mew=2)
        ax.text(elo, y - 0.2, f"{elo:+.0f} ± {margin:.0f}", ha="center", va="bottom", fontsize=9.5, color=INK)
    ax.set_yticks(range(len(labels)), labels)
    ax.set_ylim(len(labels) - 0.5, -0.7)
    ax.axvline(0, color=AXIS, lw=1.2, zorder=0)
    ax.grid(axis="x", color=GRID, lw=0.8)


def main() -> None:
    rows = load()
    styles = [(f"QueenStyle {q}", f"{'A' if q == 100 else 'B'}_style{q}") for q in (25, 50, 75, 100)]
    styles = [(label, rows[k]) for label, k in styles if k in rows]
    if styles:
        fig, ax = figure(
            "What leading with the queen costs",
            "Elo against the normal engine, 400 games each, 95% range",
            3.4,
        )
        dots(ax, [s[0] for s in styles], [s[1] for s in styles])
        ax.set_xlabel("Elo difference", color=SOFT, fontsize=9.5)
        fig.savefig(RESULTS / "style_cost.png", bbox_inches="tight")

    levels = {}
    for name, r in rows.items():
        if name.startswith("C_sf"):
            points = int(r["wins"]) + int(r["draws"]) / 2
            levels[int(name[4:])] = (points, int(r["games"]))
    if levels:
        r, margin = rating(levels)
        print(f"estimated rating {r:.0f} +/- {margin:.0f} (Stockfish UCI_Elo scale, statistical error only)")
        fig, ax = figure(
            "QueenStyle 100 against Stockfish at fixed strength",
            f"Score in 100 games per level. Best fit: {r:.0f} ± {margin:.0f}",
            3.4,
        )
        names = [str(k) for k in sorted(levels)]
        scores = [100 * levels[k][0] / levels[k][1] for k in sorted(levels)]
        ax.bar(names, scores, color=BLUE, width=0.45)
        for i, s in enumerate(scores):
            ax.text(i, s + 1.5, f"{s:.0f}%", ha="center", fontsize=10, color=INK)
        ax.axhline(50, color=AXIS, lw=1.2, zorder=0)
        ax.set_ylim(0, 105)
        ax.set_yticks([0, 50, 100], ["0%", "50%", "100%"])
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.set_xlabel("Stockfish UCI_Elo", color=SOFT, fontsize=9.5)
        fig.savefig(RESULTS / "rating.png", bbox_inches="tight")

    tests = [(label, rows[k]) for k, label in TESTS.items() if k in rows]
    if tests:
        fig, ax = figure(
            "What each change is worth",
            "Elo of the version with the change against the one without, 400 games each, 95% range",
            0.55 * len(tests) + 1.2,
        )
        dots(ax, [t[0] for t in tests], [t[1] for t in tests])
        ax.set_xlabel("Elo difference", color=SOFT, fontsize=9.5)
        fig.savefig(RESULTS / "changes.png", bbox_inches="tight")


if __name__ == "__main__":
    main()
