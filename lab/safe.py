"""Writing files so that a power cut leaves either the old file or the new one."""

import os
from pathlib import Path


def write_bytes(path: Path, data: bytes) -> None:
    fresh = path.with_name(path.name + ".new")
    with fresh.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(fresh, path)


def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))
