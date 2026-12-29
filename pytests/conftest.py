import pytest


@pytest.fixture(autouse=True)
def nothing_is_sent(monkeypatch):
    monkeypatch.setenv("QUEEN_DRY_RUN", "1")


@pytest.fixture(autouse=True)
def before_the_last_final(monkeypatch):
    """Tests of a release must not depend on the time of day: after 07:50 no final match is played."""
    from lab import promote

    monkeypatch.setattr(promote, "minutes_until", lambda minute: 60)
