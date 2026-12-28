import random

from lab.sprt import BOUND, evidence, expected


def play(elo: float, dice: random.Random) -> float:
    """Simulate a whole test with half the games drawn; returns the final evidence."""
    counts = [0] * 5
    p = expected(elo)
    while abs(value := evidence(counts, 0, 10)) < BOUND and sum(counts) < 20_000:
        for _ in range(25):
            points = 0.0
            for _ in range(2):
                points += 0.5 if dice.random() < 0.5 else float(dice.random() < 2 * (p - 0.25))
            counts[int(2 * points)] += 1
    return value


def test_the_test_is_right_about_as_often_as_it_claims():
    dice = random.Random(5)
    good = sum(play(10, dice) >= BOUND for _ in range(60))
    bad = sum(play(0, dice) >= BOUND for _ in range(60))
    assert good >= 52 and bad <= 8
