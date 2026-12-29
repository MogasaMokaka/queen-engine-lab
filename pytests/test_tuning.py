"""Learning search numbers: finds the direction that wins, and never leaves the limits."""

import random

from lab import jobs, tuning


def test_it_finds_what_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(tuning, "HOME", tmp_path)
    chance = random.Random(1)
    for number in range(1, tuning.ROUNDS + 1):
        middle = tuning.start(number)
        rows = []
        for _ in range(600):
            signs = {k: chance.choice((-1, 1)) for k in tuning.NUMBERS}
            # Truth: a larger DELTA and a smaller LMR_BASE are better, all else is chance.
            won = 0.05 * signs["DELTA"] - 0.05 * signs["LMR_BASE"] + chance.gauss(0, 0.3)
            rows.append({"signs": signs, "won": won, "games": 10})
        result = tuning.learn(number, rows)
        assert result["games"] == 6000
        for name, (_, step, least, most) in tuning.NUMBERS.items():
            assert least <= result["after"][name] <= most
            assert abs(result["after"][name] - middle[name]) <= step + 0.1
    assert result["after"]["DELTA"] > 280 and result["after"]["LMR_BASE"] < 10
    assert abs(result["after"]["ASPIRATION"] - 18) < 12
    assert "P DELTA=" in (tmp_path / "tuned.txt").read_text()


def test_sides_get_opposite_numbers():
    middle = tuning.start(1)
    signs = {k: 1 for k in tuning.NUMBERS}
    a, b = tuning.options(middle, signs, 1), tuning.options(middle, signs, -1)
    assert "P RFP_MARGIN=90" in a and "P RFP_MARGIN=70" in b
    names = [j.name for j in jobs.JOBS]
    assert names.index("tuning_11") < names.index("tuning_15") < names.index("S_numbers_leela")


def test_a_new_network_begins_a_series_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(tuning, "HOME", tmp_path)
    fresh = {k: float(v[0]) for k, v in tuning.NUMBERS.items()}
    rows = [{"signs": {k: s for k in tuning.NUMBERS}, "won": s / 9, "games": 10} for s in (1, 1, -1)]
    tuning.learn(5, rows)
    tuning.learn(10, rows)
    assert tuning.start(11) == fresh != tuning.learn(11, rows)["after"] == tuning.start(12)
    assert {p.name for p in tmp_path.glob("tuned*")} == {"tuned.txt", "tuned-1.txt"}
