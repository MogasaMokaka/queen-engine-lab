import pytest


@pytest.fixture(autouse=True)
def nothing_is_sent(monkeypatch):
    monkeypatch.setenv("QUEEN_DRY_RUN", "1")


@pytest.fixture(autouse=True)
def before_the_last_final(monkeypatch):
    """Tests of a release must not depend on the time of day: after 07:50 no final match is played."""
    from lab import promote

    monkeypatch.setattr(promote, "minutes_until", lambda minute: 60)


@pytest.fixture(autouse=True)
def nothing_is_built(monkeypatch):
    """A release first rebuilds the engine when its source has changed. A test must never touch the
    real programs, and must not take minutes."""
    from lab import checkup

    monkeypatch.setattr(checkup, "build", lambda: None)


@pytest.fixture(autouse=True)
def no_plan(monkeypatch, tmp_path):
    """What I am doing just now must not show up in the texts that are tested."""
    from bot import plan

    monkeypatch.setattr(plan, "FILE", str(tmp_path / "progress.json"))
    monkeypatch.setattr(plan, "LIVE", str(tmp_path / "live.json"))
