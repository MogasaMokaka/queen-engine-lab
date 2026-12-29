"""Writing files so that a power cut leaves either the old file or the new one."""

import os
import time
from pathlib import Path


def write_bytes(path: Path, data: bytes) -> None:
    fresh = path.with_name(path.name + ".new")
    with fresh.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for tries in range(40):  # Windows refuses while another program reads the old file
        try:
            os.replace(fresh, path)
            return
        except PermissionError:
            if tries == 39:
                raise
            time.sleep(0.05)


def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))
