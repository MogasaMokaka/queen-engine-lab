"""Games outside git: nothing is lost, a match goes on, and a failed upload leaves everything as it was."""

import json
import zipfile

import pytest

from lab import cloud, game_store


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A pretended release. Nothing is sent."""
    there: dict = {}
    monkeypatch.setattr(game_store, "HOME", tmp_path / "games")
    monkeypatch.setattr(game_store, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(game_store, "WAIT", 0)
    monkeypatch.setenv("QUEEN_GAMES_AWAY", "1")

    def upload(files, release):
        there.update({(release, f.name): f.read_bytes() for f in files})
        return True

    class Answer:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *_): ...

        def read(self):
            return self.data

    def urlopen(url, timeout):
        *_, release, name = url.split("/")
        if (release, name) not in there:
            raise OSError("404")
        return Answer(there[release, name])

    monkeypatch.setattr(game_store, "upload", upload)
    monkeypatch.setattr(game_store.urllib.request, "urlopen", urlopen)
    return there


def play(folder, name, chunks):
    files = []
    for c in chunks:
        f = folder / f"chunk_{c:04}.pgn"
        f.write_text(f"game {c} of {name}")
        files.append(f)
    cloud.store_games(name, files)


def test_a_match_goes_on_after_its_games_left_git(store, tmp_path):
    play(tmp_path, "T_one", [0, 1, 2])
    play(tmp_path, "T_one_more", [7])
    assert game_store.send_away() == 2
    assert not list(game_store.HOME.glob("*.zip"))
    assert cloud.known_chunks("T_one") == {0, 1, 2} and cloud.known_chunks("T_one_more") == {7}
    play(tmp_path, "T_one", [3, 4])
    assert [f.name for f in game_store.here("T_one")] == ["T_one.001.zip"]
    assert cloud.known_chunks("T_one") == {0, 1, 2, 3, 4}
    files = cloud.saved_games("T_one", tmp_path / "out")
    assert [f.name for f in files] == [f"chunk_{c:04}.pgn" for c in range(5)]
    assert files[0].read_text() == "game 0 of T_one"
    assert game_store.send_away() == 1 and len(game_store.listed("T_one")) == 2
    assert len(game_store.zips("T_*")) == 3 and cloud.known_chunks("unknown") == set()


def test_what_cannot_be_read_back_stays_in_git(store, tmp_path, monkeypatch):
    play(tmp_path, "T", [0])
    monkeypatch.setattr(game_store, "upload", lambda *_: True)  # says yes, but nothing is there
    assert game_store.send_away() == 0 and len(game_store.here("T")) == 1 and not game_store.listed("T")
    monkeypatch.setattr(game_store, "upload", lambda *_: False)
    assert game_store.send_away() == 0 and cloud.known_chunks("T") == {0}


def test_wrong_content_is_never_used(store, tmp_path):
    play(tmp_path, "T", [0])
    game_store.send_away()
    other = tmp_path / "x.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("chunk_0000.pgn", "something else")
    for k in store:
        store[k] = other.read_bytes()
    with pytest.raises(RuntimeError, match="other content"):
        cloud.saved_games("T", tmp_path / "out")


def test_nothing_is_sent_outside_the_lab(store, tmp_path, monkeypatch):
    monkeypatch.delenv("QUEEN_GAMES_AWAY")
    play(tmp_path, "T", [0])
    assert game_store.send_away() == 0 and not store and len(game_store.here("T")) == 1


def test_a_full_release_gets_a_second_one(store, tmp_path, monkeypatch):
    real = game_store.upload
    monkeypatch.setattr(game_store, "upload", lambda f, r: r.endswith("-more") and real(f, r))
    play(tmp_path, "T", [0])
    assert game_store.send_away() == 1 and game_store.listed("T")[0]["release"].endswith("-more")
    assert json.loads((game_store.HOME / "T.json").read_text())[0]["chunks"] == [0]
