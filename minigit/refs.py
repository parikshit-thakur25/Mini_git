"""Branch references, HEAD pointer, and ref resolution."""

from __future__ import annotations

from pathlib import Path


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


def resolve_rev(git_dir: Path, rev: str) -> str | None:
    """Resolve 'HEAD', a branch name, or a full/prefix commit OID."""
    if rev == "HEAD":
        return resolve_head(git_dir)

    branch_oid = read_ref(git_dir, f"refs/heads/{rev}")
    if branch_oid:
        return branch_oid

    if rev.startswith("refs/"):
        ref_oid = read_ref(git_dir, rev)
        if ref_oid:
            return ref_oid

    # Check exact or prefix OID in objects/
    if len(rev) >= 4:
        prefix_dir = git_dir / "objects" / rev[:2]
        if prefix_dir.exists():
            matches = [
                rev[:2] + p.name
                for p in prefix_dir.iterdir()
                if p.name.startswith(rev[2:])
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous revision prefix: {rev}")

    return None
