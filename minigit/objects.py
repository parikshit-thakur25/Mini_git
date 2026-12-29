"""Low-level content-addressable object store (blobs, trees, commits)."""

from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass
from pathlib import Path


VALID_TYPES = ("blob", "tree", "commit")


@dataclass(frozen=True)
class TreeEntry:
    mode: str  # e.g. "100644" for file, "40000" for directory
    name: str
    oid: str

    @property
    def is_tree(self) -> bool:
        return self.mode == "40000"


@dataclass(frozen=True)
class CommitData:
    tree: str
    parents: list[str]
    author: str
    timestamp: int
    timezone: str
    message: str


def object_path(git_dir: Path, oid: str) -> Path:
    return git_dir / "objects" / oid[:2] / oid[2:]


def hash_object(git_dir: Path, obj_type: str, data: bytes, write: bool = True) -> str:
    """Hash raw data with a Git object header and optionally store it compressed."""
    if obj_type not in VALID_TYPES:
        raise ValueError(f"Invalid object type: {obj_type}")

    header = f"{obj_type} {len(data)}\x00".encode("utf-8")
    raw = header + data
    oid = hashlib.sha1(raw).hexdigest()

    if write:
        path = object_path(git_dir, oid)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zlib.compress(raw))

    return oid


def read_object(git_dir: Path, oid: str) -> tuple[str, bytes]:
    """Read and decompress an object from .minigit/objects, returning (type, data)."""
    path = object_path(git_dir, oid)
    if not path.exists():
        raise FileNotFoundError(f"Object not found: {oid}")

    raw = zlib.decompress(path.read_bytes())
    nul = raw.index(b"\x00")
    header = raw[:nul].decode("utf-8")
    obj_type, size_str = header.split(" ", 1)
    data = raw[nul + 1 :]

    if len(data) != int(size_str):
        raise ValueError(f"Corrupt object {oid}: size mismatch")

    return obj_type, data


def serialize_tree(entries: list[TreeEntry]) -> bytes:
    """Serialize tree entries using Git's binary tree format."""
    # Git sorts directory entries as if they had a trailing '/'
    sorted_entries = sorted(
        entries,
        key=lambda e: e.name + ("/" if e.is_tree else ""),
    )
    chunks: list[bytes] = []
    for entry in sorted_entries:
        chunks.append(f"{entry.mode} {entry.name}\x00".encode("utf-8"))
        chunks.append(bytes.fromhex(entry.oid))
    return b"".join(chunks)


def parse_tree(data: bytes) -> list[TreeEntry]:
    """Parse Git's binary tree format into TreeEntry items."""
    entries: list[TreeEntry] = []
    pos = 0
    while pos < len(data):
        space = data.index(b" ", pos)
        mode = data[pos:space].decode("utf-8")
        nul = data.index(b"\x00", space + 1)
        name = data[space + 1 : nul].decode("utf-8")
        oid = data[nul + 1 : nul + 21].hex()
        entries.append(TreeEntry(mode=mode, name=name, oid=oid))
        pos = nul + 21
    return entries


def serialize_commit(commit: CommitData) -> bytes:
    """Serialize commit metadata into Git's commit text format."""
    lines = [f"tree {commit.tree}"]
    for parent in commit.parents:
        lines.append(f"parent {parent}")
    lines.append(f"author {commit.author} {commit.timestamp} {commit.timezone}")
    lines.append(f"committer {commit.author} {commit.timestamp} {commit.timezone}")
    lines.append("")
    lines.append(commit.message.rstrip("\n"))
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_commit(data: bytes) -> CommitData:
    """Parse Git's commit text format into CommitData."""
    text = data.decode("utf-8")
    header_part, _, message = text.partition("\n\n")

    tree = ""
    parents: list[str] = []
    author = "Unknown <unknown@example.com>"
    timestamp = 0
    timezone = "+0000"

    for line in header_part.splitlines():
        key, _, value = line.partition(" ")
        if key == "tree":
            tree = value.strip()
        elif key == "parent":
            parents.append(value.strip())
        elif key == "author":
            # Format: "Name <email> 1700000000 +0000"
            parts = value.rsplit(" ", 2)
            if len(parts) == 3:
                author, ts_str, timezone = parts
                timestamp = int(ts_str)
            else:
                author = value

    return CommitData(
        tree=tree,
        parents=parents,
        author=author,
        timestamp=timestamp,
        timezone=timezone,
        message=message.rstrip("\n"),
    )
