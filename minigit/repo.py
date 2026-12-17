"""Core Repository operations for Mini Git."""

from __future__ import annotations

import fnmatch
import json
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

    def _load_ignore_patterns(self) -> list[str]:
        ignore_file = self.worktree / ".minigitignore"
        if not ignore_file.exists():
            return []
        return [
            line.strip()
            for line in ignore_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    def _is_ignored(self, rel_path: str, patterns: list[str]) -> bool:
        parts = rel_path.split("/")
        for pat in patterns:
            clean = pat.rstrip("/")
            if fnmatch.fnmatch(rel_path, clean) or any(fnmatch.fnmatch(p, clean) for p in parts):
                return True
            if rel_path.startswith(f"{clean}/"):
                return True
        return False

    def _iter_worktree_files(self) -> list[Path]:
        patterns = self._load_ignore_patterns()
        files: list[Path] = []
        for root, dirs, filenames in os.walk(self.worktree):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
            for name in sorted(filenames):
                full = Path(root) / name
                rel = full.relative_to(self.worktree).as_posix()
                if not self._is_ignored(rel, patterns):
                    files.append(full)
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
        author: str | None = None,
    ) -> str:
        """Create a new commit from the current index and advance HEAD."""
        index = read_index(self.git_dir)
        if not index:
            raise ValueError("Nothing staged to commit")

        if author is None:
            cfg = self.read_config()
            name = cfg.get("user.name", "Developer")
            email = cfg.get("user.email", "dev@minigit.local")
            author = f"{name} <{email}>"

        tree_oid = self._build_tree_from_index(index)
        merge_head_file = self.git_dir / "MERGE_HEAD"
        head_oid = resolve_head(self.git_dir)

        if merge_head_file.exists():
            merge_oid = merge_head_file.read_text(encoding="utf-8").strip()
            parents = [p for p in (head_oid, merge_oid) if p]
        else:
            parents = [head_oid] if head_oid else []

        # Avoid empty duplicate commits if tree is identical to parent
        if head_oid and not merge_head_file.exists():
            _, parent_raw = read_object(self.git_dir, head_oid)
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

        if merge_head_file.exists():
            merge_head_file.unlink()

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
    # Version 1.0: Config, Reset, Rm, Restore, Working Diff, Merge
    # ------------------------------------------------------------------

    def read_config(self) -> dict[str, str]:
        cfg_file = self.git_dir / "config.json"
        if not cfg_file.exists():
            return {}
        return json.loads(cfg_file.read_text(encoding="utf-8"))

    def set_config(self, key: str, value: str) -> None:
        cfg = self.read_config()
        cfg[key] = value
        (self.git_dir / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8"
        )

    def reset(self, paths: list[str]) -> list[str]:
        """Unstage files back to HEAD (or remove from index if unborn/new)."""
        index = read_index(self.git_dir)
        head_oid = resolve_head(self.git_dir)
        head_files = (
            self.read_tree_flat(self.get_commit(head_oid).tree) if head_oid else {}
        )

        unstaged: list[str] = []
        for raw in paths:
            rel = (self.worktree / raw).resolve().relative_to(self.worktree).as_posix()
            if rel in head_files:
                mode, blob_oid = head_files[rel]
                _, data = read_object(self.git_dir, blob_oid)
                index[rel] = IndexEntry(
                    path=rel, oid=blob_oid, mode=mode, size=len(data), mtime_ns=0
                )
                unstaged.append(rel)
            elif rel in index:
                del index[rel]
                unstaged.append(rel)
            else:
                raise FileNotFoundError(f"Path not in index: {raw}")

        write_index(self.git_dir, index)
        return unstaged

    def rm(self, paths: list[str]) -> list[str]:
        """Remove tracked files from both working tree and index."""
        index = read_index(self.git_dir)
        removed: list[str] = []
        for raw in paths:
            rel = (self.worktree / raw).resolve().relative_to(self.worktree).as_posix()
            if rel not in index:
                raise FileNotFoundError(f"Path not tracked: {raw}")
            del index[rel]
            disk_file = self.worktree / rel
            if disk_file.exists():
                disk_file.unlink()
            removed.append(rel)
        write_index(self.git_dir, index)
        return removed

    def restore(self, paths: list[str], source: str | None = None, staged: bool = False) -> list[str]:
        """Restore files from index, HEAD, or a specified revision."""
        index = read_index(self.git_dir)
        source_files: dict[str, tuple[str, str]] | None = None
        if source or staged:
            rev = source or "HEAD"
            commit = self.get_commit(rev)
            source_files = self.read_tree_flat(commit.tree)

        restored: list[str] = []
        for raw in paths:
            rel = (self.worktree / raw).resolve().relative_to(self.worktree).as_posix()
            if source_files is not None:
                if rel not in source_files:
                    raise FileNotFoundError(f"Path '{rel}' not found in {source or 'HEAD'}")
                mode, blob_oid = source_files[rel]
            else:
                if rel not in index:
                    raise FileNotFoundError(f"Path '{rel}' not in index")
                mode, blob_oid = index[rel].mode, index[rel].oid

            _, data = read_object(self.git_dir, blob_oid)
            if staged:
                index[rel] = IndexEntry(
                    path=rel, oid=blob_oid, mode=mode, size=len(data), mtime_ns=0
                )
            else:
                dest = self.worktree / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            restored.append(rel)

        if staged:
            write_index(self.git_dir, index)
        return restored

    def working_diff(self, staged: bool = False) -> list[FileDiff]:
        """Diff worktree vs index (or index vs HEAD when staged=True)."""
        index = read_index(self.git_dir)
        if staged:
            head_oid = resolve_head(self.git_dir)
            head_files = (
                self.read_tree_flat(self.get_commit(head_oid).tree) if head_oid else {}
            )
            all_paths = sorted(set(head_files.keys()) | set(index.keys()))
            diffs: list[FileDiff] = []
            for p in all_paths:
                old_oid = head_files[p][1] if p in head_files else None
                new_oid = index[p].oid if p in index else None
                if old_oid == new_oid:
                    continue
                old_d = read_object(self.git_dir, old_oid)[1] if old_oid else None
                new_d = read_object(self.git_dir, new_oid)[1] if new_oid else None
                is_bin, patch = unified_diff_bytes(old_d, new_d, p)
                st = "added" if old_oid is None else ("deleted" if new_oid is None else "modified")
                diffs.append(FileDiff(p, st, old_oid, new_oid, is_bin, patch))
            return diffs

        diffs = []
        for p, entry in sorted(index.items()):
            old_d = read_object(self.git_dir, entry.oid)[1]
            disk = self.worktree / p
            new_d = disk.read_bytes() if disk.exists() else None
            if new_d is not None and disk.exists():
                if self.hash_file(disk, write=False) == entry.oid:
                    continue
            is_bin, patch = unified_diff_bytes(old_d, new_d, p)
            st = "deleted" if new_d is None else "modified"
            diffs.append(FileDiff(p, st, entry.oid, None, is_bin, patch))
        return diffs

    def _find_lca(self, oid_a: str, oid_b: str) -> str | None:
        ancestors_a: set[str] = set()
        q = [oid_a]
        while q:
            cur = q.pop(0)
            if cur in ancestors_a:
                continue
            ancestors_a.add(cur)
            q.extend(self.get_commit(cur).parents)

        seen_b: set[str] = set()
        q = [oid_b]
        while q:
            cur = q.pop(0)
            if cur in ancestors_a:
                return cur
            if cur in seen_b:
                continue
            seen_b.add(cur)
            q.extend(self.get_commit(cur).parents)
        return None

    def merge(self, branch_or_rev: str) -> dict:
        """Merge `branch_or_rev` into HEAD (fast-forward or 3-way merge)."""
        head_oid = resolve_head(self.git_dir)
        other_oid = resolve_rev(self.git_dir, branch_or_rev)
        if not head_oid or not other_oid:
            raise ValueError(f"Cannot resolve branch or revision: {branch_or_rev}")
        if head_oid == other_oid:
            return {"status": "up-to-date", "oid": head_oid, "conflicts": []}

        lca = self._find_lca(head_oid, other_oid)
        if not lca:
            raise ValueError("Refusing to merge unrelated histories")
        if lca == other_oid:
            return {"status": "up-to-date", "oid": head_oid, "conflicts": []}

        if lca == head_oid:
            cur_branch = current_branch(self.git_dir)
            self.checkout(other_oid)
            if cur_branch:
                write_ref(self.git_dir, f"refs/heads/{cur_branch}", other_oid)
                write_head_symbolic(self.git_dir, f"refs/heads/{cur_branch}")
            return {"status": "fast-forward", "oid": other_oid, "conflicts": []}

        base_files = self.read_tree_flat(self.get_commit(lca).tree)
        ours_files = self.read_tree_flat(self.get_commit(head_oid).tree)
        theirs_files = self.read_tree_flat(self.get_commit(other_oid).tree)

        all_paths = sorted(set(base_files) | set(ours_files) | set(theirs_files))
        new_index: dict[str, IndexEntry] = {}
        conflicts: list[str] = []

        for rel in all_paths:
            b_oid = base_files[rel][1] if rel in base_files else None
            o_entry = ours_files.get(rel)
            t_entry = theirs_files.get(rel)
            o_oid = o_entry[1] if o_entry else None
            t_oid = t_entry[1] if t_entry else None

            chosen = None
            if o_oid == t_oid or t_oid == b_oid:
                chosen = o_entry
            elif o_oid == b_oid:
                chosen = t_entry
            else:
                # Conflict
                o_txt = read_object(self.git_dir, o_oid)[1].decode("utf-8", "replace") if o_oid else ""
                t_txt = read_object(self.git_dir, t_oid)[1].decode("utf-8", "replace") if t_oid else ""
                merged_txt = (
                    f"<<<<<<< HEAD\n{o_txt.rstrip(chr(10))}\n=======\n"
                    f"{t_txt.rstrip(chr(10))}\n>>>>>>> {branch_or_rev}\n"
                ).encode("utf-8")
                dest = self.worktree / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(merged_txt)
                c_oid = hash_object(self.git_dir, "blob", merged_txt, write=True)
                new_index[rel] = IndexEntry(
                    path=rel, oid=c_oid, mode="100644", size=len(merged_txt), mtime_ns=0
                )
                conflicts.append(rel)
                continue

            dest = self.worktree / rel
            if chosen:
                mode, blob_oid = chosen
                data = read_object(self.git_dir, blob_oid)[1]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                new_index[rel] = IndexEntry(
                    path=rel, oid=blob_oid, mode=mode, size=len(data), mtime_ns=0
                )
            elif dest.exists():
                dest.unlink()

        write_index(self.git_dir, new_index)
        merge_head_file = self.git_dir / "MERGE_HEAD"
        if conflicts:
            merge_head_file.write_text(f"{other_oid}\n", encoding="utf-8")
            return {"status": "conflict", "oid": None, "conflicts": conflicts}

        merge_head_file.write_text(f"{other_oid}\n", encoding="utf-8")
        commit_oid = self.commit(f"Merge branch '{branch_or_rev}'")
        return {"status": "merged", "oid": commit_oid, "conflicts": []}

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
