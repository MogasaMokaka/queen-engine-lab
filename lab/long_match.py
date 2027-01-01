"""The long match: a version against the one before, at the clock and speed of real games.

The owner, 29 December: the fast final match has games of a few seconds, but on Lichess we play
three to ten minutes. So 600 games with 60 seconds and 0.6 a move for each side, four threads,
and the laptop's speed simulated: every machine measures the engine first and gives as much time as
the laptop would need for the same number of positions (lab/laptop_speed.py).

The rules, written down before the first game:
- a new version goes live only if it wins both matches, each by more than its margin (made stricter on
  29 December, before a new version had played; at first being ahead was enough here);
- version 4 was live already: it goes back only if it is clearly worse, by more than the margin.
"""

BASE, MORE = 60.0, 0.6
GAMES = 600
MINUTES = 35  # of play in one run, so that a more urgent test can come in between


def name(day: str) -> str:
    return f"Z_long_{day}"


def setup(final: dict, until: float | None) -> dict:
    """From the plan of the fast match: the same two versions. Other openings."""
    keep = ("a", "b", "openings", "options", "waiting", "source", "network", "day")
    return {k: final[k] for k in keep} | {
        "max": GAMES,
        "tc": f"{BASE:g}+{MORE:g}",
        "seed": final["seed"] + 250,
        "until": until,
    }


def good(row: dict) -> bool:
    return row["elo"] > row["margin"]


def text(row: dict) -> str:
    return (
        f"{row['elo']:+.1f} ± {row['margin']:.1f} Elo in {row['games']} long games"
        f" ({row['wins']} wins, {row['draws']} draws, {row['losses']} losses)"
    )
