"""Low-level content-addressable object store (blobs, trees, commits)."""

from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass
from pathlib import Path


VALID_TYPES = ("blob", "tree", "commit", "tag")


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


@dataclass(frozen=True)
class TagData:
    object_oid: str
    object_type: str
    tag: str
    tagger: str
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
    """Read and decompress an object from loose storage or packfiles."""
    path = object_path(git_dir, oid)
    if path.exists():
        raw = zlib.decompress(path.read_bytes())
        nul = raw.index(b"\x00")
        header = raw[:nul].decode("utf-8")
        obj_type, size_str = header.split(" ", 1)
        data = raw[nul + 1 :]

        if len(data) != int(size_str):
            raise ValueError(f"Corrupt object {oid}: size mismatch")

        return obj_type, data

    from .pack import read_packed_object

    packed = read_packed_object(git_dir, oid)
    if packed is not None:
        return packed

    raise FileNotFoundError(f"Object not found: {oid}")


def list_loose_objects(git_dir: Path) -> set[str]:
    """Return all loose object OIDs in .minigit/objects/."""
    obj_dir = git_dir / "objects"
    if not obj_dir.exists():
        return set()
    oids: set[str] = set()
    for sub in obj_dir.iterdir():
        if sub.is_dir() and len(sub.name) == 2:
            for item in sub.iterdir():
                if item.is_file():
                    oids.add(sub.name + item.name)
    return oids


def list_all_objects(git_dir: Path) -> set[str]:
    """Return all loose and packed object OIDs."""
    from .pack import list_pack_indices

    oids = list_loose_objects(git_dir)
    for _, mapping in list_pack_indices(git_dir):
        oids.update(mapping.keys())
    return oids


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


def serialize_tag(tag: TagData) -> bytes:
    """Serialize an annotated tag object into Git's tag text format."""
    lines = [
        f"object {tag.object_oid}",
        f"type {tag.object_type}",
        f"tag {tag.tag}",
        f"tagger {tag.tagger} {tag.timestamp} {tag.timezone}",
        "",
        tag.message.rstrip("\n"),
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_tag(data: bytes) -> TagData:
    """Parse Git's annotated tag text format into TagData."""
    text = data.decode("utf-8")
    header_part, _, message = text.partition("\n\n")

    object_oid = ""
    object_type = "commit"
    tag_name = ""
    tagger = "Unknown <unknown@example.com>"
    timestamp = 0
    timezone = "+0000"

    for line in header_part.splitlines():
        key, _, value = line.partition(" ")
        if key == "object":
            object_oid = value.strip()
        elif key == "type":
            object_type = value.strip()
        elif key == "tag":
            tag_name = value.strip()
        elif key == "tagger":
            parts = value.rsplit(" ", 2)
            if len(parts) == 3:
                tagger, ts_str, timezone = parts
                timestamp = int(ts_str)
            else:
                tagger = value

    return TagData(
        object_oid=object_oid,
        object_type=object_type,
        tag=tag_name,
        tagger=tagger,
        timestamp=timestamp,
        timezone=timezone,
        message=message.rstrip("\n"),
    )
