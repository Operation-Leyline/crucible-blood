"""Writing files into a scratch workspace only when their bytes changed."""

from __future__ import annotations

import os
from pathlib import Path


def put(path: Path | str, data: bytes | str) -> None:
    raw = data.encode() if isinstance(data, str) else data
    path = Path(path)
    if path.is_file() and path.read_bytes() == raw:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def mirror(source: Path | str, target: Path | str, skip=lambda _rel: False) -> None:
    """Makes `target` hold what `source` does, writing only what differs, so that builds stay
    incremental."""
    source, target = Path(source), Path(target)
    wanted: set[str] = set()
    for folder, _, files in os.walk(source):
        for name in files:
            path = Path(folder) / name
            rel = path.relative_to(source).as_posix()
            if skip(rel):
                continue
            wanted.add(rel)
            put(target / rel, path.read_bytes())
    for folder, _, files in os.walk(target):
        for name in files:
            path = Path(folder) / name
            if path.relative_to(target).as_posix() not in wanted:
                path.unlink()
