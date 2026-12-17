"""Staging area (.minigit/index) management."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class IndexEntry:
    path: str      # POSIX relative path from repo root
    oid: str       # SHA-1 of the staged blob
    mode: str      # e.g. "100644"
    size: int      # file size in bytes
    mtime_ns: int  # modification time in nanoseconds


def read_index(git_dir: Path) -> dict[str, IndexEntry]:
    """Load the staging index as a {path: IndexEntry} mapping."""
    index_file = git_dir / "index"
    if not index_file.exists():
        return {}

    raw = json.loads(index_file.read_text(encoding="utf-8"))
    return {
        path: IndexEntry(**entry_data)
        for path, entry_data in raw.items()
    }


def write_index(git_dir: Path, entries: dict[str, IndexEntry]) -> None:
    """Persist the staging index sorted by path."""
    index_file = git_dir / "index"
    ordered = {k: asdict(entries[k]) for k in sorted(entries)}
    index_file.write_text(json.dumps(ordered, indent=2) + "\n", encoding="utf-8")
