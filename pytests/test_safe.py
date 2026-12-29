"""Writing a file while another program reads the old one."""

import os

import pytest

from lab import safe


def test_it_tries_again_while_the_file_is_being_read(tmp_path, monkeypatch):
    real, said = os.replace, []

    def replace(a, b):
        said.append(1)
        if len(said) < 4:
            raise PermissionError
        real(a, b)

    monkeypatch.setattr(safe.os, "replace", replace)
    monkeypatch.setattr(safe.time, "sleep", lambda _: None)
    safe.write_text(tmp_path / "x.json", "new")
    assert (tmp_path / "x.json").read_text() == "new" and len(said) == 4
    monkeypatch.setattr(safe.os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(PermissionError):
        safe.write_text(tmp_path / "x.json", "never")
