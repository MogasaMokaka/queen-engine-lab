"""How strong the version of the last final match is: games against several strength levels of
Stockfish, on GitHub, right after the final match. The numbers are for the morning message."""

import math

from lab.weekly import strength

LEVELS = (2400, 2600, 2800, 2950, 3100, 3190)  # 3190 is the most Stockfish's setting allows
MACHINES_EACH, OPENINGS_EACH = 3, 15  # every opening is played with both colours
CLOCK = "10+0.1"


def margin(rating: float, scores: list[tuple[int, float]]) -> int:
    """95 percent, from the number of games and how even they were."""
    known = 0.0
    for level, _ in scores:
        p = 1 / (1 + 10 ** ((level - rating) / 400))
        known += p * (1 - p)
    return round(1.96 * 400 / math.log(10) / math.sqrt(max(known, 1e-9)))


def judge(scores: list[tuple[int, float]]) -> dict:
    """From (level, points) of every game."""
    rows = [
        [x, sum(p for y, p in scores if y == x), sum(y == x for y, _ in scores)]
        for x in sorted({y for y, _ in scores})
    ]
    rating = strength(scores)
    return {"levels": rows, "rating": rating, "margin": margin(rating, scores)}


def estimate(found: dict) -> str:
    text = f"about {found['rating']} ± {found['margin']} on Stockfish's own scale"
    if found["rating"] > LEVELS[-1]:
        text += ", above its strongest level and so less certain"
    return text


def lines(found: dict) -> list[str]:
    return [
        "🏆 How strong the new version is, against Stockfish's strength levels:",
        *[f"• Level {x}: {got:g} of {n} points" for x, got, n in found["levels"]],
        f"Estimated rating: {estimate(found)}. Lichess ratings are different.",
        f"Played on GitHub's machines, {CLOCK}, with {found.get('threads', 1)} threads against 1.",
    ]
