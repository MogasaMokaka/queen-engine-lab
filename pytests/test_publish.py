"""Nothing private may reach the public repository."""

from lab import publish


def test_private_things_are_found_and_not_shown(monkeypatch):
    monkeypatch.setattr(
        publish, "read_env", lambda: {"TELEGRAM_CHAT_ID": "99887766", "LICHESS_USERNAME": "somebot"}
    )
    folder = "C:/Us" + "ers/someone/x"
    files = {
        "a": b"id 99887766",
        "b": b"mail some.one@" + b"example.com",
        "c": folder.encode(),
        "d": b"lip_" + b"A" * 20,
        "ok": b"somebot 1+users@users.noreply.github.com noreply@anthropic.com",
    }
    found = publish.problems(files)
    assert [f.split(":")[0] for f in found] == ["a", "b", "c", "d"]
    assert "99887766" not in " ".join(found)
