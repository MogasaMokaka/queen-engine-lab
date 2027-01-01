"""Nothing private may become public, also not through a commit that a later one takes back."""

import io
import os
import subprocess
import zipfile

import pytest

from lab import guard


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(guard, "read_env", lambda: {"SOME_TOKEN": "very-secret-value"})
    monkeypatch.setattr(guard, "APPROVED", tmp_path / "public.txt")
    (tmp_path / "public.txt").write_text("good.py\n")
    mail = {f"GIT_{x}_EMAIL": "1+a@users.noreply.github.com" for x in ("AUTHOR", "COMMITTER")}
    for k, v in (mail | {"GIT_AUTHOR_NAME": "a", "GIT_COMMITTER_NAME": "a"}).items():
        monkeypatch.setenv(k, v)
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True)

    def commit(files: dict, message: str = "a change") -> str:
        for name, data in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            if data is None:
                (tmp_path / name).unlink()
            else:
                (tmp_path / name).write_bytes(data)
            subprocess.run(["git", "add", "-A", name], check=True)
        subprocess.run(["git", "commit", "-qm", message], check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    return commit


def push(sha: str) -> list[str]:
    return guard.check([f"refs/heads/main {sha} refs/heads/main {'0' * 40}"])


def test_a_good_file_may_go(repo):
    assert push(repo({"good.py": b"x = 1\n"})) == []


def test_a_private_file_is_seen_even_if_the_next_commit_removes_it(repo):
    repo({"good.py": b"x = 1\n", "pytests/test_kaggle.py": b"x = 1\n"})
    found = push(repo({"pytests/test_kaggle.py": None}))
    assert "pytests/test_kaggle.py: a private file" in found


def test_new_files_need_a_yes(repo):
    assert push(repo({"other.py": b"x = 1\n"})) == ["other.py: new, not approved"]


def test_a_public_file_cannot_need_a_private_one(repo):
    assert push(repo({"good.py": b"from lab import kaggle, sprt\n"})) == ["good.py: needs a private file"]
    assert push(repo({"good.py": b"from laboratory import kaggle_side\n"})) == [
        "good.py: needs a private file"
    ]


def test_secrets_are_found_also_in_packed_files_and_never_shown(repo):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", "hello very-secret-value " * 9)
    found = push(repo({"good.py": b"t = 'very-secret-value'\n", "cloud/games/a.zip": packed.getvalue()}))
    assert found == ["cloud/games/a.zip: the value of SOME_TOKEN", "good.py: the value of SOME_TOKEN"]
    assert "very-secret" not in str(found)


def test_messages_and_authors_are_checked(repo, monkeypatch):
    assert "the value of SOME_TOKEN" in push(repo({"good.py": b"1\n"}, "very-secret-value"))[0]
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "someone@" + "example.org")
    assert any("private e-mail" in x for x in push(repo({"good.py": b"2\n"})))


def test_git_really_asks_the_guard(repo, tmp_path):
    hooks = guard.ROOT / "scripts" / "hooks"
    if os.name != "nt" and not os.access(hooks / "pre-push", os.X_OK):
        pytest.skip("only used on the laptop")
    subprocess.run(["git", "init", "-q", "--bare", "there.git"], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(tmp_path / "there.git")], check=True)
    subprocess.run(["git", "config", "core.hooksPath", hooks.as_posix()], check=True)
    repo({"kaggle/a.txt": b"private\n"})
    r = subprocess.run(["git", "push", "origin", "main"], capture_output=True, text=True)
    assert r.returncode != 0 and "PUSH REFUSED" in r.stderr
