"""Core Repository operations for Mini Git."""

from __future__ import annotations

import difflib
import fnmatch
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .diff import FileDiff, build_tree_diffs, format_diff_stat, unified_diff_bytes
from .index import IndexEntry, read_index, write_index
from .objects import (
    CommitData,
    TagData,
    TreeEntry,
    hash_object,
    list_all_objects,
    list_loose_objects,
    object_path,
    parse_commit,
    parse_tag,
    parse_tree,
    read_object,
    serialize_commit,
    serialize_tag,
    serialize_tree,
)
from .pack import pack_dir, write_packfile
from .remote import (
    collect_missing_objects,
    make_transport,
    receive_object_bundle,
)
from .refs import (
    ReflogEntry,
    ZERO_OID,
    append_reflog,
    current_branch,
    delete_ref,
    list_branches,
    list_tags,
    read_head,
    read_ref,
    read_reflog,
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


@dataclass
class BlameLine:
    oid: str
    author: str
    timestamp: int
    lineno: int
    text: str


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
        (git_dir / "refs" / "tags").mkdir(parents=True, exist_ok=True)
        head_file = git_dir / "HEAD"
        if not head_file.exists():
            write_head_symbolic(git_dir, "refs/heads/main")
        return cls(worktree)

    def _default_author(self) -> str:
        cfg = self.read_config()
        name = cfg.get("user.name", "Developer")
        email = cfg.get("user.email", "dev@minigit.local")
        return f"{name} <{email}>"

    def _record_reflog(
        self,
        ref_name: str,
        old_oid: str | None,
        new_oid: str,
        message: str,
        author: str | None = None,
    ) -> None:
        append_reflog(
            self.git_dir,
            ref_name,
            old_oid,
            new_oid,
            author or self._default_author(),
            message,
        )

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
            author = self._default_author()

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
            self._record_reflog(target, head_oid, commit_oid, f"commit: {message}", author)
        else:
            write_head_detached(self.git_dir, commit_oid)

        prefix = "commit (initial)" if not head_oid else "commit"
        self._record_reflog("HEAD", head_oid, commit_oid, f"{prefix}: {message}", author)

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

    def log_graph(self, rev: str = "HEAD", limit: int = 30) -> list[str]:
        """Render an ASCII commit DAG with branch/tag/HEAD decorations."""
        commits = self.log(rev, limit=limit)
        if not commits:
            return []

        # Map OID -> decorations
        decos: dict[str, list[str]] = {}
        head_oid = resolve_head(self.git_dir)
        cur_branch = current_branch(self.git_dir)
        if head_oid:
            label = f"HEAD -> {cur_branch}" if cur_branch else "HEAD"
            decos.setdefault(head_oid, []).append(label)
        for bname, boid in list_branches(self.git_dir).items():
            if bname != cur_branch:
                decos.setdefault(boid, []).append(bname)
        for tname, toid in list_tags(self.git_dir).items():
            resolved = resolve_rev(self.git_dir, tname) or toid
            decos.setdefault(resolved, []).append(f"tag: {tname}")

        lines: list[str] = []
        active: list[str] = []
        for c in commits:
            if c.oid not in active:
                active.insert(0, c.oid)
            col = active.index(c.oid)

            row_chars = ["*" if i == col else "|" for i in range(len(active))]
            deco_str = f" ({', '.join(decos[c.oid])})" if c.oid in decos else ""
            lines.append(f"{' '.join(row_chars)} {c.oid[:7]}{deco_str} {c.message}")

            # Replace current slot with first parent, insert additional parents for merges
            next_active: list[str] = []
            for i, oid in enumerate(active):
                if i == col:
                    for p in c.parents:
                        if p not in next_active:
                            next_active.append(p)
                else:
                    if oid not in next_active:
                        next_active.append(oid)

            if len(c.parents) > 1:
                branch_line = " ".join("|" for _ in range(col))
                prefix = f"{branch_line} " if branch_line else ""
                lines.append(f"{prefix}|\\")

            active = next_active

        return lines

    def benchmark(self, commits: int = 20, blob_size: int = 2048) -> dict:
        """Benchmark add/commit, log, gc packfile compression, and fsck in a temp repo."""
        import hashlib
        import tempfile

        with tempfile.TemporaryDirectory(prefix="minigit_bench_") as tmp:
            bench_repo = Repository.init(tmp)
            # Build varied non-trivial base content so zlib alone doesn't collapse it
            lines: list[str] = []
            while sum(len(l) for l in lines) < blob_size:
                digest = hashlib.sha1(f"seed-{len(lines)}".encode()).hexdigest()
                lines.append(f"record_{len(lines):04d} = '{digest}'\n")
            base_payload = "".join(lines)[:blob_size]

            t0 = time.perf_counter()
            for i in range(commits):
                f = Path(tmp) / "bench.txt"
                f.write_text(f"{base_payload}\nrevision={i}\n", encoding="utf-8")
                bench_repo.add(["bench.txt"])
                bench_repo.commit(f"bench commit {i}")
            commit_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            _ = bench_repo.log("HEAD", limit=commits)
            log_ms = (time.perf_counter() - t1) * 1000.0

            t2 = time.perf_counter()
            gc_stats = bench_repo.gc(prune=True, pack=True)
            gc_ms = (time.perf_counter() - t2) * 1000.0

            t3 = time.perf_counter()
            fsck_res = bench_repo.fsck()
            fsck_ms = (time.perf_counter() - t3) * 1000.0

            before = max(1, gc_stats["before_bytes"])
            ratio = round(gc_stats["after_bytes"] / before, 3)
            return {
                "commits": commits,
                "commit_ms": round(commit_ms, 2),
                "log_ms": round(log_ms, 2),
                "gc_ms": round(gc_ms, 2),
                "fsck_ms": round(fsck_ms, 2),
                "before_bytes": gc_stats["before_bytes"],
                "after_bytes": gc_stats["after_bytes"],
                "compression_ratio": ratio,
                "deltas": gc_stats["deltas"],
                "fsck_ok": fsck_res["ok"],
            }

    # ------------------------------------------------------------------
    # Version 3.0: Remotes, Clone, Fetch, Pull, Push
    # ------------------------------------------------------------------

    def add_remote(self, name: str, url: str, token: str | None = None) -> None:
        cfg = self.read_config()
        key = f"remote.{name}.url"
        if key in cfg:
            raise ValueError(f"Remote '{name}' already exists")
        self.set_config(key, url)
        if token:
            self.set_config(f"remote.{name}.token", token)

    def remove_remote(self, name: str) -> None:
        cfg = self.read_config()
        key = f"remote.{name}.url"
        if key not in cfg:
            raise ValueError(f"No such remote: '{name}'")
        cfg.pop(key, None)
        cfg.pop(f"remote.{name}.token", None)
        (self.git_dir / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8"
        )

    def set_remote_url(self, name: str, url: str, token: str | None = None) -> None:
        cfg = self.read_config()
        if f"remote.{name}.url" not in cfg:
            raise ValueError(f"No such remote: '{name}'")
        self.set_config(f"remote.{name}.url", url)
        if token is not None:
            self.set_config(f"remote.{name}.token", token)

    def list_remotes(self) -> dict[str, str]:
        cfg = self.read_config()
        remotes: dict[str, str] = {}
        for k, v in sorted(cfg.items()):
            if k.startswith("remote.") and k.endswith(".url"):
                rname = k[len("remote.") : -len(".url")]
                remotes[rname] = v
        return remotes

    def _get_transport(self, remote_or_url: str, token: str | None = None):
        cfg = self.read_config()
        url = cfg.get(f"remote.{remote_or_url}.url", remote_or_url)
        tok = token or cfg.get(f"remote.{remote_or_url}.token")
        return make_transport(url, token=tok)

    def ls_remote(self, remote_or_url: str = "origin", token: str | None = None) -> dict[str, str]:
        """List references on a remote repository."""
        transport = self._get_transport(remote_or_url, token=token)
        return transport.list_refs()

    def fetch(self, remote_name: str = "origin") -> dict:
        """Fetch objects and remote-tracking refs from `remote_name`."""
        remotes = self.list_remotes()
        if remote_name not in remotes:
            raise ValueError(f"No such remote: '{remote_name}'")

        transport = self._get_transport(remote_name)
        remote_refs = transport.list_refs()

        want_oids = [
            oid for ref, oid in remote_refs.items()
            if ref.startswith("refs/heads/") or ref.startswith("refs/tags/")
        ]
        have_oids = sorted(list_all_objects(self.git_dir))
        bundle = transport.fetch_objects(want_oids, have_oids) if want_oids else []
        stored = receive_object_bundle(self.git_dir, bundle)

        updated_refs: dict[str, str] = {}
        for ref, oid in remote_refs.items():
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/") :]
                tracking_ref = f"refs/remotes/{remote_name}/{branch}"
                write_ref(self.git_dir, tracking_ref, oid)
                updated_refs[tracking_ref] = oid
            elif ref.startswith("refs/tags/"):
                write_ref(self.git_dir, ref, oid)
                updated_refs[ref] = oid

        return {"remote": remote_name, "received": stored, "refs": updated_refs}

    def pull(self, remote_name: str = "origin", branch: str | None = None) -> dict:
        """Fetch from `remote_name` and merge the tracking branch into HEAD."""
        fetch_res = self.fetch(remote_name)
        target_branch = branch or current_branch(self.git_dir)
        if not target_branch:
            raise ValueError("Cannot pull into detached HEAD without specifying branch")

        tracking_ref = f"refs/remotes/{remote_name}/{target_branch}"
        remote_oid = read_ref(self.git_dir, tracking_ref)
        if not remote_oid:
            raise ValueError(f"Remote branch '{remote_name}/{target_branch}' not found")

        head_oid = resolve_head(self.git_dir)
        if not head_oid:
            write_ref(self.git_dir, f"refs/heads/{target_branch}", remote_oid)
            self.checkout(target_branch)
            return {
                "status": "fast-forward",
                "oid": remote_oid,
                "conflicts": [],
                "received": fetch_res["received"],
            }

        merge_res = self.merge(tracking_ref)
        merge_res["received"] = fetch_res["received"]
        return merge_res

    def push(
        self,
        remote_name: str = "origin",
        branch: str | None = None,
        force: bool = False,
        set_upstream: bool = False,
    ) -> dict:
        """Push local branch commits and objects to `remote_name`."""
        remotes = self.list_remotes()
        if remote_name not in remotes:
            raise ValueError(f"No such remote: '{remote_name}'")

        target_branch = branch or current_branch(self.git_dir)
        if not target_branch:
            raise ValueError("Cannot push from detached HEAD without specifying branch")

        local_oid = read_ref(self.git_dir, f"refs/heads/{target_branch}")
        if not local_oid:
            raise ValueError(f"Local branch '{target_branch}' has no commits")

        transport = self._get_transport(remote_name)
        remote_refs = transport.list_refs()
        remote_have = set(remote_refs.values())
        bundle = collect_missing_objects(self.git_dir, [local_oid], remote_have)

        res = transport.push_objects(
            bundle,
            [{"ref": f"refs/heads/{target_branch}", "new_oid": local_oid}],
            force=force,
        )

        tracking_ref = f"refs/remotes/{remote_name}/{target_branch}"
        write_ref(self.git_dir, tracking_ref, local_oid)

        if set_upstream:
            self.set_config(f"branch.{target_branch}.remote", remote_name)
            self.set_config(f"branch.{target_branch}.merge", f"refs/heads/{target_branch}")

        return {
            "remote": remote_name,
            "branch": target_branch,
            "oid": local_oid,
            "pushed_objects": res.get("stored", len(bundle)),
        }

    @classmethod
    def clone(
        cls,
        url: str,
        dest_path: Path | str,
        remote_name: str = "origin",
        token: str | None = None,
    ) -> Repository:
        """Clone a remote MiniGit repository into `dest_path`."""
        dest = Path(dest_path).resolve()
        if dest.exists() and any(dest.iterdir()):
            raise FileExistsError(f"Destination path already exists and is not empty: {dest}")

        transport = make_transport(url, token=token)
        transport.validate()
        remote_refs = transport.list_refs()

        repo = cls.init(dest)
        repo.add_remote(remote_name, url, token=token)
        fetch_res = repo.fetch(remote_name)

        head_oid = remote_refs.get("HEAD")
        default_branch = "main"
        for ref, oid in remote_refs.items():
            if ref.startswith("refs/heads/") and oid == head_oid:
                default_branch = ref[len("refs/heads/") :]
                break

        if head_oid:
            write_ref(repo.git_dir, f"refs/heads/{default_branch}", head_oid)
            repo.checkout(default_branch)
            repo.set_config(f"branch.{default_branch}.remote", remote_name)
            repo.set_config(f"branch.{default_branch}.merge", f"refs/heads/{default_branch}")
        elif fetch_res["refs"]:
            first_ref, first_oid = next(iter(fetch_res["refs"].items()))
            if first_ref.startswith(f"refs/remotes/{remote_name}/"):
                b = first_ref[len(f"refs/remotes/{remote_name}/") :]
                write_ref(repo.git_dir, f"refs/heads/{b}", first_oid)
                repo.checkout(b)

        return repo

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

        prev_oid = resolve_head(self.git_dir)
        prev_label = current_branch(self.git_dir) or (prev_oid[:7] if prev_oid else "unborn")

        write_index(self.git_dir, new_index)
        if is_branch:
            write_head_symbolic(self.git_dir, f"refs/heads/{target}")
        else:
            write_head_detached(self.git_dir, oid)

        self._record_reflog(
            "HEAD",
            prev_oid,
            oid,
            f"checkout: moving from {prev_label} to {target}",
        )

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

    def working_diff(
        self,
        staged: bool = False,
        detect_renames: bool = True,
        context: int = 3,
    ) -> list[FileDiff]:
        """Diff worktree vs index (or index vs HEAD when staged=True)."""
        index = read_index(self.git_dir)
        if staged:
            head_oid = resolve_head(self.git_dir)
            head_files = (
                self.read_tree_flat(self.get_commit(head_oid).tree) if head_oid else {}
            )
            old_items = {
                p: (oid, read_object(self.git_dir, oid)[1])
                for p, (_, oid) in head_files.items()
            }
            new_items = {
                p: (entry.oid, read_object(self.git_dir, entry.oid)[1])
                for p, entry in index.items()
            }
            return build_tree_diffs(
                old_items, new_items, detect_renames=detect_renames, context=context
            )

        old_items = {
            p: (entry.oid, read_object(self.git_dir, entry.oid)[1])
            for p, entry in index.items()
        }
        new_items: dict[str, tuple[str | None, bytes]] = {}
        for p in index:
            disk = self.worktree / p
            if disk.exists():
                data = disk.read_bytes()
                new_items[p] = (None, data)
        return build_tree_diffs(
            old_items, new_items, detect_renames=detect_renames, context=context
        )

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

    def _three_way_merge_trees(
        self,
        base_files: dict[str, tuple[str, str]],
        ours_files: dict[str, tuple[str, str]],
        theirs_files: dict[str, tuple[str, str]],
        theirs_label: str,
    ) -> tuple[dict[str, IndexEntry], list[str]]:
        """Apply a 3-way merge to worktree & return (new_index, conflict_paths)."""
        all_paths = sorted(set(base_files) | set(ours_files) | set(theirs_files))
        new_index: dict[str, IndexEntry] = {}
        conflicts: list[str] = []

        for rel in all_paths:
            b_oid = base_files[rel][1] if rel in base_files else None
            o_entry = ours_files.get(rel)
            t_entry = theirs_files.get(rel)
            o_oid = o_entry[1] if o_entry else None
            t_oid = t_entry[1] if t_entry else None

            if o_oid == t_oid or t_oid == b_oid:
                chosen = o_entry
            elif o_oid == b_oid:
                chosen = t_entry
            else:
                o_txt = read_object(self.git_dir, o_oid)[1].decode("utf-8", "replace") if o_oid else ""
                t_txt = read_object(self.git_dir, t_oid)[1].decode("utf-8", "replace") if t_oid else ""
                merged_txt = (
                    f"<<<<<<< HEAD\n{o_txt.rstrip(chr(10))}\n=======\n"
                    f"{t_txt.rstrip(chr(10))}\n>>>>>>> {theirs_label}\n"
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

        return new_index, conflicts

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
                self._record_reflog(
                    f"refs/heads/{cur_branch}",
                    head_oid,
                    other_oid,
                    f"merge {branch_or_rev}: Fast-forward",
                )
            return {"status": "fast-forward", "oid": other_oid, "conflicts": []}

        (self.git_dir / "ORIG_HEAD").write_text(f"{head_oid}\n", encoding="utf-8")
        base_files = self.read_tree_flat(self.get_commit(lca).tree)
        ours_files = self.read_tree_flat(self.get_commit(head_oid).tree)
        theirs_files = self.read_tree_flat(self.get_commit(other_oid).tree)

        new_index, conflicts = self._three_way_merge_trees(
            base_files, ours_files, theirs_files, branch_or_rev
        )

        write_index(self.git_dir, new_index)
        merge_head_file = self.git_dir / "MERGE_HEAD"
        if conflicts:
            merge_head_file.write_text(f"{other_oid}\n", encoding="utf-8")
            return {"status": "conflict", "oid": None, "conflicts": conflicts}

        merge_head_file.write_text(f"{other_oid}\n", encoding="utf-8")
        commit_oid = self.commit(f"Merge branch '{branch_or_rev}'")
        orig_head_file = self.git_dir / "ORIG_HEAD"
        if orig_head_file.exists():
            orig_head_file.unlink()
        return {"status": "merged", "oid": commit_oid, "conflicts": []}

    def merge_abort(self) -> str:
        """Abort an in-progress conflicted merge and restore pre-merge state."""
        merge_head_file = self.git_dir / "MERGE_HEAD"
        if not merge_head_file.exists():
            raise ValueError("There is no merge to abort (MERGE_HEAD missing)")

        orig_head_file = self.git_dir / "ORIG_HEAD"
        target_oid = (
            orig_head_file.read_text(encoding="utf-8").strip()
            if orig_head_file.exists()
            else resolve_head(self.git_dir)
        )
        if not target_oid:
            raise ValueError("Cannot determine pre-merge HEAD")

        cur_branch = current_branch(self.git_dir)
        self.checkout(target_oid)
        if cur_branch:
            write_ref(self.git_dir, f"refs/heads/{cur_branch}", target_oid)
            write_head_symbolic(self.git_dir, f"refs/heads/{cur_branch}")

        merge_head_file.unlink(missing_ok=True)
        orig_head_file.unlink(missing_ok=True)
        return target_oid

    # ------------------------------------------------------------------
    # Version 2.0: Tags, Reflog, Stash
    # ------------------------------------------------------------------

    def tags(self) -> dict[str, str]:
        """Return {tag_name: ref_oid} for all tags."""
        return list_tags(self.git_dir)

    def create_tag(
        self,
        name: str,
        target: str = "HEAD",
        message: str | None = None,
        annotated: bool = False,
    ) -> str:
        """Create a lightweight or annotated tag."""
        if name in list_tags(self.git_dir):
            raise ValueError(f"Tag '{name}' already exists")
        target_oid = resolve_rev(self.git_dir, target)
        if not target_oid:
            raise ValueError(f"Unknown revision: {target}")

        if annotated or message is not None:
            tag_obj = TagData(
                object_oid=target_oid,
                object_type="commit",
                tag=name,
                tagger=self._default_author(),
                timestamp=int(time.time()),
                timezone="+0000",
                message=message or name,
            )
            ref_oid = hash_object(
                self.git_dir, "tag", serialize_tag(tag_obj), write=True
            )
        else:
            ref_oid = target_oid

        write_ref(self.git_dir, f"refs/tags/{name}", ref_oid)
        return ref_oid

    def delete_tag(self, name: str) -> None:
        if not delete_ref(self.git_dir, f"refs/tags/{name}"):
            raise ValueError(f"Tag '{name}' not found")

    def reflog(self, ref: str = "HEAD", limit: int = 30) -> list[ReflogEntry]:
        """Return reflog entries newest-first for HEAD or a branch ref."""
        ref_name = ref
        if ref != "HEAD" and not ref.startswith("refs/"):
            ref_name = f"refs/heads/{ref}"
        return read_reflog(self.git_dir, ref_name)[:limit]

    def _rewrite_stash_log(self, entries: list[ReflogEntry]) -> None:
        """Persist stash reflog entries (input in newest-first order)."""
        log_path = self.git_dir / "logs" / "refs" / "stash"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not entries:
            log_path.unlink(missing_ok=True)
            delete_ref(self.git_dir, "refs/stash")
            return
        lines = [
            f"{e.old_oid} {e.new_oid} {e.author} {e.timestamp} {e.timezone}\t{e.message}\n"
            for e in reversed(entries)
        ]
        log_path.write_text("".join(lines), encoding="utf-8")
        write_ref(self.git_dir, "refs/stash", entries[0].new_oid)

    def stash_push(self, message: str | None = None) -> str:
        """Save current working tree & index modifications onto the stash stack."""
        st = self.status()
        if not (st.staged or st.modified):
            raise ValueError("No local changes to save")

        head_oid = resolve_head(self.git_dir)
        if not head_oid:
            raise ValueError("Cannot stash on an unborn branch")

        # Stage current tracked modifications into a temporary index snapshot
        index = read_index(self.git_dir)
        stash_index: dict[str, IndexEntry] = dict(index)
        for rel_path in list(stash_index.keys()):
            disk = self.worktree / rel_path
            if not disk.exists():
                del stash_index[rel_path]
            else:
                stat = disk.stat()
                oid = self.hash_file(disk, write=True)
                mode = "100755" if os.access(disk, os.X_OK) else "100644"
                stash_index[rel_path] = IndexEntry(
                    path=rel_path,
                    oid=oid,
                    mode=mode,
                    size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                )

        tree_oid = self._build_tree_from_index(stash_index)
        branch = current_branch(self.git_dir) or f"detached at {head_oid[:7]}"
        msg = message or f"WIP on {branch}: {head_oid[:7]}"
        author = self._default_author()
        stash_commit = CommitData(
            tree=tree_oid,
            parents=[head_oid],
            author=author,
            timestamp=int(time.time()),
            timezone="+0000",
            message=msg,
        )
        stash_oid = hash_object(
            self.git_dir, "commit", serialize_commit(stash_commit), write=True
        )

        prev_stash = read_ref(self.git_dir, "refs/stash")
        write_ref(self.git_dir, "refs/stash", stash_oid)
        self._record_reflog("refs/stash", prev_stash, stash_oid, msg, author)

        # Restore working tree & index to HEAD
        cur_branch = current_branch(self.git_dir)
        self.checkout(head_oid)
        if cur_branch:
            write_head_symbolic(self.git_dir, f"refs/heads/{cur_branch}")

        return stash_oid

    def stash_list(self) -> list[ReflogEntry]:
        """Return stash entries newest-first (stash@{0} is index 0)."""
        return read_reflog(self.git_dir, "refs/stash")

    def stash_apply(self, index_num: int = 0) -> str:
        """Apply stash@{index_num} onto the current working tree."""
        entries = self.stash_list()
        if index_num < 0 or index_num >= len(entries):
            raise ValueError(f"stash@{{{index_num}}} does not exist")

        stash_oid = entries[index_num].new_oid
        stash_commit = self.get_commit(stash_oid)
        stash_files = self.read_tree_flat(stash_commit.tree)

        base_files: dict[str, tuple[str, str]] = {}
        if stash_commit.parents:
            base_files = self.read_tree_flat(self.get_commit(stash_commit.parents[0]).tree)

        cur_index = read_index(self.git_dir)
        for rel, (mode, blob_oid) in stash_files.items():
            base_oid = base_files[rel][1] if rel in base_files else None
            if base_oid == blob_oid:
                continue
            data = read_object(self.git_dir, blob_oid)[1]
            dest = self.worktree / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        for rel in base_files:
            if rel not in stash_files and rel in cur_index:
                dest = self.worktree / rel
                if dest.exists():
                    dest.unlink()

        return stash_oid

    def stash_drop(self, index_num: int = 0) -> str:
        """Remove stash@{index_num} from the stash stack."""
        entries = self.stash_list()
        if index_num < 0 or index_num >= len(entries):
            raise ValueError(f"stash@{{{index_num}}} does not exist")
        dropped = entries.pop(index_num)
        self._rewrite_stash_log(entries)
        return dropped.new_oid

    def stash_pop(self, index_num: int = 0) -> str:
        """Apply stash@{index_num} and drop it from the stash stack."""
        oid = self.stash_apply(index_num)
        self.stash_drop(index_num)
        return oid

    # ------------------------------------------------------------------
    # Version 2.0: Cherry-pick, Rebase, Blame, Bisect
    # ------------------------------------------------------------------

    def _apply_commit_onto_head(self, target_oid: str) -> tuple[str | None, list[str]]:
        """Replay a single commit onto HEAD using 3-way merge against its first parent."""
        head_oid = resolve_head(self.git_dir)
        if not head_oid:
            raise ValueError("Cannot replay commits onto an unborn branch")

        target_commit = self.get_commit(target_oid)
        base_files: dict[str, tuple[str, str]] = {}
        if target_commit.parents:
            base_files = self.read_tree_flat(self.get_commit(target_commit.parents[0]).tree)

        ours_files = self.read_tree_flat(self.get_commit(head_oid).tree)
        theirs_files = self.read_tree_flat(target_commit.tree)

        new_index, conflicts = self._three_way_merge_trees(
            base_files, ours_files, theirs_files, target_oid[:7]
        )
        write_index(self.git_dir, new_index)

        if conflicts:
            return None, conflicts

        new_oid = self.commit(target_commit.message, author=target_commit.author)
        return new_oid, []

    def cherry_pick(self, rev: str) -> dict:
        """Apply the changes introduced by `rev` as a new commit on HEAD."""
        target_oid = resolve_rev(self.git_dir, rev)
        if not target_oid:
            raise ValueError(f"Unknown revision: {rev}")

        new_oid, conflicts = self._apply_commit_onto_head(target_oid)
        if conflicts:
            (self.git_dir / "CHERRY_PICK_HEAD").write_text(f"{target_oid}\n", encoding="utf-8")
            return {"status": "conflict", "oid": None, "conflicts": conflicts}

        return {"status": "picked", "oid": new_oid, "conflicts": []}

    def _ancestors_set(self, oid: str) -> set[str]:
        seen: set[str] = set()
        q = [oid]
        while q:
            cur = q.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            q.extend(self.get_commit(cur).parents)
        return seen

    def _finish_rebase(self, state: dict) -> dict:
        tip_oid = resolve_head(self.git_dir)
        orig_branch = state.get("orig_branch")
        orig_head = state.get("orig_head")
        if orig_branch and tip_oid:
            write_ref(self.git_dir, f"refs/heads/{orig_branch}", tip_oid)
            write_head_symbolic(self.git_dir, f"refs/heads/{orig_branch}")
            self._record_reflog(
                f"refs/heads/{orig_branch}",
                orig_head,
                tip_oid,
                f"rebase (finish): returning to refs/heads/{orig_branch}",
            )
        shutil.rmtree(self.git_dir / "rebase-merge", ignore_errors=True)
        return {
            "status": "rebased",
            "oid": tip_oid,
            "replayed": state.get("replayed", []),
            "conflicts": [],
        }

    def _run_rebase_loop(self, state: dict) -> dict:
        state_dir = self.git_dir / "rebase-merge"
        todo: list[str] = state["todo"]
        while todo:
            next_oid = todo[0]
            new_oid, conflicts = self._apply_commit_onto_head(next_oid)
            if conflicts:
                state["stopped_sha"] = next_oid
                (state_dir / "state.json").write_text(
                    json.dumps(state, indent=2), encoding="utf-8"
                )
                return {
                    "status": "conflict",
                    "oid": None,
                    "replayed": state["replayed"],
                    "conflicts": conflicts,
                }
            todo.pop(0)
            if new_oid:
                state["replayed"].append(new_oid)
        return self._finish_rebase(state)

    def rebase(self, upstream: str) -> dict:
        """Reapply commits on current HEAD on top of `upstream`."""
        state_dir = self.git_dir / "rebase-merge"
        if state_dir.exists():
            raise ValueError("A rebase is already in progress (use --continue or --abort)")

        head_oid = resolve_head(self.git_dir)
        upstream_oid = resolve_rev(self.git_dir, upstream)
        if not head_oid or not upstream_oid:
            raise ValueError(f"Cannot resolve revision: {upstream}")

        upstream_ancestors = self._ancestors_set(upstream_oid)
        if head_oid in upstream_ancestors:
            return {"status": "up-to-date", "oid": head_oid, "replayed": [], "conflicts": []}

        # Collect commits from head_oid back to upstream_ancestors (first-parent chain)
        to_replay: list[str] = []
        cur: str | None = head_oid
        while cur and cur not in upstream_ancestors:
            to_replay.append(cur)
            parents = self.get_commit(cur).parents
            cur = parents[0] if parents else None
        to_replay.reverse()

        orig_branch = current_branch(self.git_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "orig_head": head_oid,
            "orig_branch": orig_branch,
            "onto": upstream_oid,
            "todo": to_replay,
            "replayed": [],
            "stopped_sha": None,
        }
        (state_dir / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")

        self.checkout(upstream_oid)
        return self._run_rebase_loop(state)

    def rebase_continue(self) -> dict:
        """Continue an in-progress rebase after resolving conflicts."""
        state_file = self.git_dir / "rebase-merge" / "state.json"
        if not state_file.exists():
            raise ValueError("No rebase in progress")
        state = json.loads(state_file.read_text(encoding="utf-8"))
        stopped = state.get("stopped_sha")
        if stopped:
            stopped_commit = self.get_commit(stopped)
            new_oid = self.commit(stopped_commit.message, author=stopped_commit.author)
            state["replayed"].append(new_oid)
            if state["todo"] and state["todo"][0] == stopped:
                state["todo"].pop(0)
            state["stopped_sha"] = None
        return self._run_rebase_loop(state)

    def rebase_abort(self) -> str:
        """Abort an in-progress rebase and restore original HEAD/branch."""
        state_dir = self.git_dir / "rebase-merge"
        state_file = state_dir / "state.json"
        if not state_file.exists():
            raise ValueError("No rebase in progress")
        state = json.loads(state_file.read_text(encoding="utf-8"))
        orig_head = state["orig_head"]
        orig_branch = state.get("orig_branch")
        self.checkout(orig_head)
        if orig_branch:
            write_ref(self.git_dir, f"refs/heads/{orig_branch}", orig_head)
            write_head_symbolic(self.git_dir, f"refs/heads/{orig_branch}")
        shutil.rmtree(state_dir, ignore_errors=True)
        return orig_head

    def blame(self, file_path: str, rev: str = "HEAD") -> list[BlameLine]:
        """Annotate each line of `file_path` at `rev` with its introducing commit."""
        start_oid = resolve_rev(self.git_dir, rev)
        if not start_oid:
            raise ValueError(f"Unknown revision: {rev}")

        clean_path = file_path.strip("/")
        _, target_bytes = self.read_blob_at(start_oid, clean_path)
        target_lines = target_bytes.decode("utf-8", "replace").splitlines()
        if not target_lines:
            return []

        # Walk first-parent chain while file exists
        chain: list[tuple[CommitInfo, list[str]]] = []
        cur: str | None = start_oid
        while cur:
            c = self.get_commit(cur)
            flat = self.read_tree_flat(c.tree)
            if clean_path not in flat:
                break
            _, b_data = read_object(self.git_dir, flat[clean_path][1])
            chain.append((c, b_data.decode("utf-8", "replace").splitlines()))
            cur = c.parents[0] if c.parents else None

        # Start attribution at oldest commit in chain, propagate forward
        chain.reverse()
        oldest_commit, oldest_lines = chain[0]
        attribs: list[CommitInfo] = [oldest_commit] * len(oldest_lines)

        for idx in range(1, len(chain)):
            prev_lines = chain[idx - 1][1]
            curr_commit, curr_lines = chain[idx]
            new_attribs: list[CommitInfo] = [curr_commit] * len(curr_lines)
            matcher = difflib.SequenceMatcher(None, prev_lines, curr_lines, autojunk=False)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal":
                    for k in range(i2 - i1):
                        new_attribs[j1 + k] = attribs[i1 + k]
            attribs = new_attribs

        return [
            BlameLine(
                oid=attribs[i].oid,
                author=attribs[i].author,
                timestamp=attribs[i].timestamp,
                lineno=i + 1,
                text=target_lines[i],
            )
            for i in range(len(target_lines))
        ]

    # ------------------------------------------------------------------
    # Bisect
    # ------------------------------------------------------------------

    def _bisect_path(self) -> Path:
        return self.git_dir / "BISECT_STATE.json"

    def _save_bisect_state(self, state: dict) -> None:
        self._bisect_path().write_text(json.dumps(state, indent=2), encoding="utf-8")

    def _load_bisect_state(self) -> dict:
        p = self._bisect_path()
        if not p.exists():
            raise ValueError("No bisect session in progress (run 'minigit bisect start')")
        return json.loads(p.read_text(encoding="utf-8"))

    def bisect_start(self, bad_rev: str | None = None, good_rev: str | None = None) -> dict:
        """Start a bisect session, optionally with initial bad and good revisions."""
        head_oid = resolve_head(self.git_dir)
        state = {
            "orig_head": head_oid,
            "orig_branch": current_branch(self.git_dir),
            "bad": None,
            "good": [],
            "current": None,
        }
        self._save_bisect_state(state)
        if bad_rev:
            self.bisect_mark("bad", bad_rev)
        if good_rev:
            return self.bisect_mark("good", good_rev)
        return {"status": "started", "oid": head_oid, "remaining": 0}

    def bisect_mark(self, verdict: str, rev: str = "HEAD") -> dict:
        """Mark a revision as 'good' or 'bad' and advance binary search."""
        state = self._load_bisect_state()
        oid = resolve_rev(self.git_dir, rev)
        if not oid:
            raise ValueError(f"Unknown revision: {rev}")

        if verdict == "bad":
            state["bad"] = oid
        elif verdict == "good":
            if oid not in state["good"]:
                state["good"].append(oid)
        else:
            raise ValueError(f"Invalid bisect verdict: {verdict}")

        if not state["bad"] or not state["good"]:
            self._save_bisect_state(state)
            return {"status": "waiting", "oid": None, "remaining": 0}

        # Collect candidates in first-parent chain from bad excluding good ancestors
        excluded: set[str] = set()
        for g in state["good"]:
            excluded.update(self._ancestors_set(g))

        candidates: list[str] = []
        cur: str | None = state["bad"]
        while cur and cur not in excluded:
            candidates.append(cur)
            parents = self.get_commit(cur).parents
            cur = parents[0] if parents else None

        if not candidates:
            raise ValueError("No commits left between good and bad revisions")

        if len(candidates) == 1:
            culprit = candidates[0]
            state["current"] = culprit
            self._save_bisect_state(state)
            self.checkout(culprit)
            return {"status": "found", "oid": culprit, "remaining": 0}

        # Pick midpoint (oldest->newest order so midpoint splits cleanly)
        ordered = list(reversed(candidates))
        mid_oid = ordered[len(ordered) // 2]
        if mid_oid == state["bad"] and len(ordered) > 1:
            mid_oid = ordered[len(ordered) // 2 - 1]

        state["current"] = mid_oid
        self._save_bisect_state(state)
        self.checkout(mid_oid)
        return {"status": "step", "oid": mid_oid, "remaining": len(candidates) - 1}

    def bisect_reset(self) -> str | None:
        """End bisect session and return to original branch/HEAD."""
        state = self._load_bisect_state()
        orig_head = state.get("orig_head")
        orig_branch = state.get("orig_branch")
        if orig_branch:
            self.checkout(orig_branch)
        elif orig_head:
            self.checkout(orig_head)
        self._bisect_path().unlink(missing_ok=True)
        return orig_head

    # ------------------------------------------------------------------
    # Version 2.0: Unreachable detection, GC, Packfiles, and Fsck
    # ------------------------------------------------------------------

    def _collect_roots(self) -> list[str]:
        roots: list[str] = []
        head_oid = resolve_head(self.git_dir)
        if head_oid:
            roots.append(head_oid)
        roots.extend(list_branches(self.git_dir).values())
        roots.extend(list_tags(self.git_dir).values())
        stash_oid = read_ref(self.git_dir, "refs/stash")
        if stash_oid:
            roots.append(stash_oid)
        for entry in read_index(self.git_dir).values():
            roots.append(entry.oid)
        for special in ("MERGE_HEAD", "ORIG_HEAD", "CHERRY_PICK_HEAD"):
            sp = self.git_dir / special
            if sp.exists():
                val = sp.read_text(encoding="utf-8").strip()
                if val:
                    roots.append(val)
        return roots

    def reachable_objects(self) -> set[str]:
        """Return all object OIDs reachable from refs, HEAD, stash, and index."""
        seen: set[str] = set()
        queue = self._collect_roots()
        while queue:
            oid = queue.pop(0)
            if not oid or oid in seen:
                continue
            seen.add(oid)
            try:
                obj_type, data = read_object(self.git_dir, oid)
            except FileNotFoundError:
                continue
            if obj_type == "commit":
                c = parse_commit(data)
                if c.tree:
                    queue.append(c.tree)
                queue.extend(c.parents)
            elif obj_type == "tree":
                for entry in parse_tree(data):
                    queue.append(entry.oid)
            elif obj_type == "tag":
                t = parse_tag(data)
                if t.object_oid:
                    queue.append(t.object_oid)
        return seen

    def unreachable_objects(self) -> set[str]:
        """Return object OIDs present in the store but not reachable from any root."""
        return list_all_objects(self.git_dir) - self.reachable_objects()

    def _objects_disk_bytes(self) -> int:
        obj_root = self.git_dir / "objects"
        if not obj_root.exists():
            return 0
        return sum(p.stat().st_size for p in obj_root.rglob("*") if p.is_file())

    def gc(self, prune: bool = True, pack: bool = True) -> dict:
        """Prune unreachable objects and pack reachable objects with delta compression."""
        before_bytes = self._objects_disk_bytes()
        reachable = sorted(self.reachable_objects())
        unreachable = sorted(list_all_objects(self.git_dir) - set(reachable))

        pruned = 0
        if prune:
            for oid in unreachable:
                lp = object_path(self.git_dir, oid)
                if lp.exists():
                    lp.unlink()
                    pruned += 1

        pack_stats = {"pack_file": None, "packed": 0, "deltas": 0}
        if pack and reachable:
            items: list[tuple[str, str, bytes]] = []
            for oid in reachable:
                obj_type, data = read_object(self.git_dir, oid)
                items.append((oid, obj_type, data))

            # Clear older packfiles before writing the consolidated pack
            pdir = pack_dir(self.git_dir)
            if pdir.exists():
                shutil.rmtree(pdir)

            pack_stats = write_packfile(self.git_dir, items)
            # Remove now-packed loose objects
            for oid in reachable:
                lp = object_path(self.git_dir, oid)
                if lp.exists():
                    lp.unlink()

        # Clean empty two-char fan-out directories
        obj_root = self.git_dir / "objects"
        if obj_root.exists():
            for sub in obj_root.iterdir():
                if sub.is_dir() and len(sub.name) == 2 and not any(sub.iterdir()):
                    sub.rmdir()

        after_bytes = self._objects_disk_bytes()
        return {
            "reachable": len(reachable),
            "pruned": pruned,
            "packed": pack_stats["packed"],
            "deltas": pack_stats["deltas"],
            "pack_file": pack_stats["pack_file"],
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
        }

    def fsck(self) -> dict:
        """Verify SHA-1 integrity and object graph consistency across loose & packed objects."""
        import hashlib

        all_oids = sorted(list_all_objects(self.git_dir))
        errors: list[str] = []
        dangling = sorted(self.unreachable_objects())

        for oid in all_oids:
            try:
                obj_type, data = read_object(self.git_dir, oid)
                header = f"{obj_type} {len(data)}\x00".encode("utf-8")
                computed = hashlib.sha1(header + data).hexdigest()
                if computed != oid:
                    errors.append(f"corrupt sha1 {oid}: computed {computed}")
                    continue

                if obj_type == "commit":
                    c = parse_commit(data)
                    if c.tree and c.tree not in all_oids:
                        errors.append(f"commit {oid} missing tree {c.tree}")
                    for p in c.parents:
                        if p not in all_oids:
                            errors.append(f"commit {oid} missing parent {p}")
                elif obj_type == "tree":
                    for entry in parse_tree(data):
                        if entry.oid not in all_oids:
                            errors.append(f"tree {oid} missing entry {entry.oid}")
                elif obj_type == "tag":
                    t = parse_tag(data)
                    if t.object_oid not in all_oids:
                        errors.append(f"tag {oid} missing target {t.object_oid}")
            except Exception as exc:
                errors.append(f"object {oid} unreadable: {exc}")

        return {
            "ok": len(errors) == 0,
            "checked": len(all_oids),
            "errors": errors,
            "dangling": dangling,
        }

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

    def diff_revs(
        self,
        rev_a: str,
        rev_b: str,
        detect_renames: bool = True,
        context: int = 3,
    ) -> list[FileDiff]:
        """Diff two revisions `rev_a` and `rev_b` with rename detection."""
        a_files = self.read_tree_flat(self.get_commit(rev_a).tree)
        b_files = self.read_tree_flat(self.get_commit(rev_b).tree)
        old_items = {
            p: (oid, read_object(self.git_dir, oid)[1]) for p, (_, oid) in a_files.items()
        }
        new_items = {
            p: (oid, read_object(self.git_dir, oid)[1]) for p, (_, oid) in b_files.items()
        }
        return build_tree_diffs(
            old_items, new_items, detect_renames=detect_renames, context=context
        )

    def commit_diff(
        self,
        rev: str,
        detect_renames: bool = True,
        context: int = 3,
    ) -> list[FileDiff]:
        """Compute unified diffs for all files changed in `rev` vs its first parent."""
        commit_info = self.get_commit(rev)
        new_files = self.read_tree_flat(commit_info.tree)
        old_files: dict[str, tuple[str, str]] = {}
        if commit_info.parents:
            parent_commit = self.get_commit(commit_info.parents[0])
            old_files = self.read_tree_flat(parent_commit.tree)

        old_items = {
            p: (oid, read_object(self.git_dir, oid)[1]) for p, (_, oid) in old_files.items()
        }
        new_items = {
            p: (oid, read_object(self.git_dir, oid)[1]) for p, (_, oid) in new_files.items()
        }
        return build_tree_diffs(
            old_items, new_items, detect_renames=detect_renames, context=context
        )
