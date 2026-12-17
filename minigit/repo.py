"""Core Repository operations for Mini Git."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

from .diff import FileDiff, unified_diff_bytes
from .index import IndexEntry, read_index, write_index
from .objects import (
    CommitData,
    TreeEntry,
    hash_object,
    parse_commit,
    parse_tree,
    read_object,
    serialize_commit,
    serialize_tree,
)
from .refs import (
    current_branch,
    list_branches,
    read_head,
    resolve_head,
    resolve_rev,
    write_head_detached,
    write_head_symbolic,
    write_ref,
)

IGNORED_DIRS = {".minigit", ".git", "__pycache__", ".venv", "node_modules"}


@dataclass
class StatusResult:
    branch: str | None
    staged: list[str]
    modified: list[str]
    untracked: list[str]


@dataclass
class CommitInfo:
    oid: str
    tree: str
    parents: list[str]
    author: str
    timestamp: int
    timezone: str
    message: str


class Repository:
    """Represents a Mini Git repository rooted at `worktree`."""

    def __init__(self, worktree: Path) -> None:
        self.worktree = worktree.resolve()
        self.git_dir = self.worktree / ".minigit"
        if not self.git_dir.is_dir():
            raise FileNotFoundError(f"Not a minigit repository: {self.worktree}")

    @classmethod
    def init(cls, path: Path | str = ".") -> Repository:
        worktree = Path(path).resolve()
        git_dir = worktree / ".minigit"
        (git_dir / "objects").mkdir(parents=True, exist_ok=True)
        (git_dir / "refs" / "heads").mkdir(parents=True, exist_ok=True)
        head_file = git_dir / "HEAD"
        if not head_file.exists():
            write_head_symbolic(git_dir, "refs/heads/main")
        return cls(worktree)

    @classmethod
    def find(cls, path: Path | str = ".") -> Repository:
        cur = Path(path).resolve()
        for candidate in (cur, *cur.parents):
            if (candidate / ".minigit").is_dir():
                return cls(candidate)
        raise FileNotFoundError(f"No .minigit directory found from {cur}")

    # ------------------------------------------------------------------
    # Low-level object helpers
    # ------------------------------------------------------------------

    def hash_file(self, file_path: Path, write: bool = True) -> str:
        data = file_path.read_bytes()
        return hash_object(self.git_dir, "blob", data, write=write)

    def cat_file(self, oid: str) -> tuple[str, bytes]:
        full_oid = resolve_rev(self.git_dir, oid) or oid
        return read_object(self.git_dir, full_oid)

    # ------------------------------------------------------------------
    # Staging & Trees
    # ------------------------------------------------------------------

    def _iter_worktree_files(self) -> list[Path]:
        files: list[Path] = []
        for root, dirs, filenames in os.walk(self.worktree):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
            for name in sorted(filenames):
                files.append(Path(root) / name)
        return files

    def add(self, paths: list[str]) -> list[str]:
        """Stage files or directories into the index. Returns staged relative paths."""
        index = read_index(self.git_dir)
        staged_paths: list[str] = []

        targets: list[Path] = []
        for raw_p in paths:
            p = (self.worktree / raw_p).resolve()
            if not p.exists():
                # If deleted from disk, remove from index if tracked
                rel = p.relative_to(self.worktree).as_posix()
                if rel in index:
                    del index[rel]
                    staged_paths.append(rel)
                else:
                    raise FileNotFoundError(f"Path does not exist: {raw_p}")
            elif p.is_dir():
                for root, dirs, filenames in os.walk(p):
                    dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
                    for name in sorted(filenames):
                        targets.append(Path(root) / name)
            else:
                targets.append(p)

        for file_path in targets:
            rel = file_path.relative_to(self.worktree).as_posix()
            stat = file_path.stat()
            oid = self.hash_file(file_path, write=True)
            mode = "100755" if os.access(file_path, os.X_OK) else "100644"
            index[rel] = IndexEntry(
                path=rel,
                oid=oid,
                mode=mode,
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )
            staged_paths.append(rel)

        write_index(self.git_dir, index)
        return staged_paths

    def write_tree(self) -> str:
        """Build nested tree objects from the current index and return root tree OID."""
        index = read_index(self.git_dir)
        return self._build_tree_from_index(index)

    def _build_tree_from_index(self, index: dict[str, IndexEntry]) -> str:
        # Build a nested dict representing directories and leaf IndexEntries
        root: dict = {}
        for rel_path, entry in index.items():
            parts = rel_path.split("/")
            node = root
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = entry

        def write_dir(node: dict) -> str:
            entries: list[TreeEntry] = []
            for name, value in node.items():
                if isinstance(value, IndexEntry):
                    entries.append(TreeEntry(mode=value.mode, name=name, oid=value.oid))
                else:
                    sub_oid = write_dir(value)
                    entries.append(TreeEntry(mode="40000", name=name, oid=sub_oid))
            raw_tree = serialize_tree(entries)
            return hash_object(self.git_dir, "tree", raw_tree, write=True)

        return write_dir(root)

    # ------------------------------------------------------------------
    # Commits & History
    # ------------------------------------------------------------------

    def commit(
        self,
        message: str,
        author: str = "Developer <dev@minigit.local>",
    ) -> str:
        """Create a new commit from the current index and advance HEAD."""
        index = read_index(self.git_dir)
        if not index:
            raise ValueError("Nothing staged to commit")

        tree_oid = self._build_tree_from_index(index)
        parent_oid = resolve_head(self.git_dir)
        parents = [parent_oid] if parent_oid else []

        # Avoid empty duplicate commits if tree is identical to parent
        if parent_oid:
            _, parent_raw = read_object(self.git_dir, parent_oid)
            parent_commit = parse_commit(parent_raw)
            if parent_commit.tree == tree_oid:
                raise ValueError("Nothing to commit, working tree matches HEAD")

        commit_obj = CommitData(
            tree=tree_oid,
            parents=parents,
            author=author,
            timestamp=int(time.time()),
            timezone="+0000",
            message=message,
        )
        commit_oid = hash_object(
            self.git_dir, "commit", serialize_commit(commit_obj), write=True
        )

        is_sym, target = read_head(self.git_dir)
        if is_sym:
            write_ref(self.git_dir, target, commit_oid)
        else:
            write_head_detached(self.git_dir, commit_oid)

        return commit_oid

    def get_commit(self, rev: str) -> CommitInfo:
        oid = resolve_rev(self.git_dir, rev)
        if not oid:
            raise ValueError(f"Unknown revision: {rev}")
        obj_type, data = read_object(self.git_dir, oid)
        if obj_type != "commit":
            raise ValueError(f"Object {oid} is a {obj_type}, not a commit")
        c = parse_commit(data)
        return CommitInfo(
            oid=oid,
            tree=c.tree,
            parents=c.parents,
            author=c.author,
            timestamp=c.timestamp,
            timezone=c.timezone,
            message=c.message,
        )

    def log(self, rev: str = "HEAD", limit: int = 50) -> list[CommitInfo]:
        """Walk commit history starting from `rev`."""
        start_oid = resolve_rev(self.git_dir, rev)
        if not start_oid:
            return []

        history: list[CommitInfo] = []
        seen: set[str] = set()
        queue: list[str] = [start_oid]

        while queue and len(history) < limit:
            oid = queue.pop(0)
            if oid in seen:
                continue
            seen.add(oid)
            info = self.get_commit(oid)
            history.append(info)
            for p in info.parents:
                if p not in seen:
                    queue.append(p)

        return history

    # ------------------------------------------------------------------
    # Status, Branches, Checkout
    # ------------------------------------------------------------------

    def read_tree_flat(self, tree_oid: str, prefix: str = "") -> dict[str, tuple[str, str]]:
        """Flatten a tree object into {rel_path: (mode, blob_oid)}."""
        obj_type, data = read_object(self.git_dir, tree_oid)
        if obj_type != "tree":
            raise ValueError(f"Expected tree, got {obj_type}")

        result: dict[str, tuple[str, str]] = {}
        for entry in parse_tree(data):
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if entry.is_tree:
                result.update(self.read_tree_flat(entry.oid, rel))
            else:
                result[rel] = (entry.mode, entry.oid)
        return result

    def status(self) -> StatusResult:
        index = read_index(self.git_dir)
        head_oid = resolve_head(self.git_dir)
        head_files: dict[str, tuple[str, str]] = {}
        if head_oid:
            head_commit = self.get_commit(head_oid)
            head_files = self.read_tree_flat(head_commit.tree)

        staged: list[str] = []
        for path, entry in index.items():
            if path not in head_files or head_files[path][1] != entry.oid:
                staged.append(path)
        for path in head_files:
            if path not in index:
                staged.append(path)

        modified: list[str] = []
        untracked: list[str] = []
        seen_on_disk: set[str] = set()

        for file_path in self._iter_worktree_files():
            rel = file_path.relative_to(self.worktree).as_posix()
            seen_on_disk.add(rel)
            if rel not in index:
                untracked.append(rel)
            else:
                disk_oid = self.hash_file(file_path, write=False)
                if disk_oid != index[rel].oid:
                    modified.append(rel)

        for path in index:
            if path not in seen_on_disk:
                modified.append(path)

        return StatusResult(
            branch=current_branch(self.git_dir),
            staged=sorted(staged),
            modified=sorted(modified),
            untracked=sorted(untracked),
        )

    def branches(self) -> dict[str, str]:
        return list_branches(self.git_dir)

    def create_branch(self, name: str, start_rev: str = "HEAD") -> str:
        oid = resolve_rev(self.git_dir, start_rev)
        if not oid:
            raise ValueError("Cannot create branch before first commit")
        write_ref(self.git_dir, f"refs/heads/{name}", oid)
        return oid

    def checkout(self, target: str, create: bool = False) -> str:
        """Switch to a branch or commit OID and update the working directory."""
        if create:
            oid = self.create_branch(target)
            is_branch = True
        else:
            branch_oid = list_branches(self.git_dir).get(target)
            if branch_oid:
                oid = branch_oid
                is_branch = True
            else:
                oid = resolve_rev(self.git_dir, target) or ""
                if not oid:
                    raise ValueError(f"Unknown branch or revision: {target}")
                is_branch = False

        commit_info = self.get_commit(oid)
        target_files = self.read_tree_flat(commit_info.tree)
        current_index = read_index(self.git_dir)

        # Remove tracked files that don't exist in target tree
        for tracked_path in list(current_index.keys()):
            if tracked_path not in target_files:
                disk_file = self.worktree / tracked_path
                if disk_file.exists():
                    disk_file.unlink()

        # Write target files to disk and rebuild index
        new_index: dict[str, IndexEntry] = {}
        for rel_path, (mode, blob_oid) in target_files.items():
            _, blob_data = read_object(self.git_dir, blob_oid)
            dest = self.worktree / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob_data)
            stat = dest.stat()
            new_index[rel_path] = IndexEntry(
                path=rel_path,
                oid=blob_oid,
                mode=mode,
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )

        write_index(self.git_dir, new_index)
        if is_branch:
            write_head_symbolic(self.git_dir, f"refs/heads/{target}")
        else:
            write_head_detached(self.git_dir, oid)

        return oid

    # ------------------------------------------------------------------
    # Web Browser / Inspection Helpers
    # ------------------------------------------------------------------

    def list_tree_dir(self, rev: str = "HEAD", dir_path: str = "") -> list[dict]:
        """List immediate entries of a directory at `rev`."""
        commit_info = self.get_commit(rev)
        tree_oid = commit_info.tree

        clean_dir = dir_path.strip("/")
        if clean_dir:
            for part in clean_dir.split("/"):
                _, data = read_object(self.git_dir, tree_oid)
                entries = parse_tree(data)
                match = next((e for e in entries if e.name == part and e.is_tree), None)
                if not match:
                    raise FileNotFoundError(f"Directory not found at {rev}: {dir_path}")
                tree_oid = match.oid

        _, data = read_object(self.git_dir, tree_oid)
        entries = parse_tree(data)
        # Sort folders first, then files alphabetically
        entries.sort(key=lambda e: (0 if e.is_tree else 1, e.name.lower()))

        result = []
        for entry in entries:
            full_path = f"{clean_dir}/{entry.name}" if clean_dir else entry.name
            result.append(
                {
                    "name": entry.name,
                    "path": full_path,
                    "type": "tree" if entry.is_tree else "blob",
                    "mode": entry.mode,
                    "oid": entry.oid,
                }
            )
        return result

    def read_blob_at(self, rev: str, file_path: str) -> tuple[str, bytes]:
        """Return (blob_oid, content_bytes) for a file at `rev`."""
        commit_info = self.get_commit(rev)
        flat = self.read_tree_flat(commit_info.tree)
        clean_path = file_path.strip("/")
        if clean_path not in flat:
            raise FileNotFoundError(f"File not found at {rev}: {file_path}")
        _, blob_oid = flat[clean_path]
        _, data = read_object(self.git_dir, blob_oid)
        return blob_oid, data

    def commit_diff(self, rev: str) -> list[FileDiff]:
        """Compute unified diffs for all files changed in `rev` vs its first parent."""
        commit_info = self.get_commit(rev)
        new_files = self.read_tree_flat(commit_info.tree)

        old_files: dict[str, tuple[str, str]] = {}
        if commit_info.parents:
            parent_commit = self.get_commit(commit_info.parents[0])
            old_files = self.read_tree_flat(parent_commit.tree)

        all_paths = sorted(set(old_files.keys()) | set(new_files.keys()))
        diffs: list[FileDiff] = []

        for path in all_paths:
            old_oid = old_files[path][1] if path in old_files else None
            new_oid = new_files[path][1] if path in new_files else None
            if old_oid == new_oid:
                continue

            old_data = read_object(self.git_dir, old_oid)[1] if old_oid else None
            new_data = read_object(self.git_dir, new_oid)[1] if new_oid else None
            is_bin, patch = unified_diff_bytes(old_data, new_data, path)

            if old_oid is None:
                status = "added"
            elif new_oid is None:
                status = "deleted"
            else:
                status = "modified"

            diffs.append(
                FileDiff(
                    path=path,
                    status=status,
                    old_oid=old_oid,
                    new_oid=new_oid,
                    is_binary=is_bin,
                    patch=patch,
                )
            )

        return diffs
