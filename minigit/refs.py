"""Branch references, HEAD pointer, tags, reflogs, and rev resolution."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from .objects import parse_commit, parse_tag, read_object

ZERO_OID = "0" * 40


@dataclass(frozen=True)
class ReflogEntry:
    old_oid: str
    new_oid: str
    author: str
    timestamp: int
    timezone: str
    message: str


def read_head(git_dir: Path) -> tuple[bool, str]:
    """Return (is_symbolic, target).

    If symbolic: (True, 'refs/heads/main').
    If detached: (False, '<commit-oid>').
    """
    head_file = git_dir / "HEAD"
    if not head_file.exists():
        return True, "refs/heads/main"

    content = head_file.read_text(encoding="utf-8").strip()
    if content.startswith("ref: "):
        return True, content[5:].strip()
    return False, content


def write_head_symbolic(git_dir: Path, ref_name: str) -> None:
    (git_dir / "HEAD").write_text(f"ref: {ref_name}\n", encoding="utf-8")


def write_head_detached(git_dir: Path, oid: str) -> None:
    (git_dir / "HEAD").write_text(f"{oid}\n", encoding="utf-8")


def current_branch(git_dir: Path) -> str | None:
    """Return the active branch name (e.g. 'main'), or None if detached."""
    is_sym, target = read_head(git_dir)
    if is_sym and target.startswith("refs/heads/"):
        return target[len("refs/heads/"):]
    return None


def read_ref(git_dir: Path, ref_name: str) -> str | None:
    """Read a ref's commit OID, or None if the ref does not exist yet."""
    ref_path = git_dir / ref_name
    if not ref_path.exists():
        return None
    val = ref_path.read_text(encoding="utf-8").strip()
    return val or None


def write_ref(git_dir: Path, ref_name: str, oid: str) -> None:
    ref_path = git_dir / ref_name
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref_path.write_text(f"{oid}\n", encoding="utf-8")


def delete_ref(git_dir: Path, ref_name: str) -> bool:
    ref_path = git_dir / ref_name
    if ref_path.exists():
        ref_path.unlink()
        return True
    return False


def append_reflog(
    git_dir: Path,
    ref_name: str,
    old_oid: str | None,
    new_oid: str,
    author: str,
    message: str,
    timestamp: int | None = None,
    timezone: str = "+0000",
) -> None:
    """Append an entry to .minigit/logs/<ref_name>."""
    log_path = git_dir / "logs" / ref_name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ts = timestamp if timestamp is not None else int(time.time())
    old = old_oid or ZERO_OID
    clean_msg = message.replace("\n", " ").strip()
    line = f"{old} {new_oid} {author} {ts} {timezone}\t{clean_msg}\n"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def read_reflog(git_dir: Path, ref_name: str = "HEAD") -> list[ReflogEntry]:
    """Read reflog entries newest-first for `ref_name`."""
    log_path = git_dir / "logs" / ref_name
    if not log_path.exists():
        return []
    entries: list[ReflogEntry] = []
    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip():
            continue
        meta, _, message = raw_line.partition("\t")
        parts = meta.split(" ")
        if len(parts) < 5:
            continue
        old_oid = parts[0]
        new_oid = parts[1]
        timezone = parts[-1]
        ts = int(parts[-2])
        author = " ".join(parts[2:-2])
        entries.append(
            ReflogEntry(
                old_oid=old_oid,
                new_oid=new_oid,
                author=author,
                timestamp=ts,
                timezone=timezone,
                message=message,
            )
        )
    entries.reverse()
    return entries


def resolve_head(git_dir: Path) -> str | None:
    """Resolve HEAD to a commit OID, or None if on an unborn branch."""
    is_sym, target = read_head(git_dir)
    if is_sym:
        return read_ref(git_dir, target)
    return target or None


def list_branches(git_dir: Path) -> dict[str, str]:
    """Return {branch_name: commit_oid} for all branches."""
    heads_dir = git_dir / "refs" / "heads"
    if not heads_dir.exists():
        return {}

    branches: dict[str, str] = {}
    for path in sorted(heads_dir.rglob("*")):
        if path.is_file():
            name = path.relative_to(heads_dir).as_posix()
            oid = path.read_text(encoding="utf-8").strip()
            if oid:
                branches[name] = oid
    return branches


def list_tags(git_dir: Path) -> dict[str, str]:
    """Return {tag_name: target_oid} for all tags."""
    tags_dir = git_dir / "refs" / "tags"
    if not tags_dir.exists():
        return {}

    tags: dict[str, str] = {}
    for path in sorted(tags_dir.rglob("*")):
        if path.is_file():
            name = path.relative_to(tags_dir).as_posix()
            oid = path.read_text(encoding="utf-8").strip()
            if oid:
                tags[name] = oid
    return tags


def _deref_tag_if_needed(git_dir: Path, oid: str) -> str:
    """If `oid` points to an annotated tag object, return its target commit OID."""
    try:
        obj_type, data = read_object(git_dir, oid)
        if obj_type == "tag":
            return parse_tag(data).object_oid
    except FileNotFoundError:
        pass
    return oid


def _walk_first_parent(git_dir: Path, oid: str, steps: int) -> str | None:
    cur: str | None = oid
    for _ in range(steps):
        if not cur:
            return None
        obj_type, data = read_object(git_dir, cur)
        if obj_type != "commit":
            return None
        commit = parse_commit(data)
        cur = commit.parents[0] if commit.parents else None
    return cur


def resolve_rev(git_dir: Path, rev: str) -> str | None:
    """Resolve 'HEAD', branch, tag, rev~N, rev^, or full/prefix OID."""
    # Support ~N and ^ suffixes (e.g. HEAD~1, main~2, HEAD^)
    if "~" in rev:
        base, _, count_str = rev.rpartition("~")
        if count_str.isdigit():
            base_oid = resolve_rev(git_dir, base)
            if not base_oid:
                return None
            return _walk_first_parent(git_dir, base_oid, int(count_str))
    if rev.endswith("^") and len(rev) > 1:
        base_oid = resolve_rev(git_dir, rev[:-1])
        if not base_oid:
            return None
        return _walk_first_parent(git_dir, base_oid, 1)

    if rev == "HEAD":
        return resolve_head(git_dir)

    branch_oid = read_ref(git_dir, f"refs/heads/{rev}")
    if branch_oid:
        return branch_oid

    tag_oid = read_ref(git_dir, f"refs/tags/{rev}")
    if tag_oid:
        return _deref_tag_if_needed(git_dir, tag_oid)

    if rev.startswith("refs/"):
        ref_oid = read_ref(git_dir, rev)
        if ref_oid:
            return _deref_tag_if_needed(git_dir, ref_oid)

    # Check exact or prefix OID in loose objects and packfiles
    if len(rev) >= 4:
        from .objects import list_all_objects

        matches = [oid for oid in list_all_objects(git_dir) if oid.startswith(rev)]
        if len(matches) == 1:
            return _deref_tag_if_needed(git_dir, matches[0])
        if len(matches) > 1:
            raise ValueError(f"Ambiguous revision prefix: {rev}")

    return None
