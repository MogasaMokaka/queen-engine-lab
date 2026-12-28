import pytest


@pytest.fixture(autouse=True)
def nothing_is_sent(monkeypatch):
    monkeypatch.setenv("QUEEN_DRY_RUN", "1")
