"""FastAPI backend serving the Mini Git REST API and static web UI."""

from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from minigit.diff import is_binary_bytes
from minigit.objects import parse_commit, parse_tree, read_object
from minigit.refs import current_branch, resolve_head
from minigit.repo import Repository

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
_FALLBACK_REPOS = Path("/tmp/minigit-repos") if os.environ.get("VERCEL") else (PROJECT_ROOT / "repos")
DEFAULT_REPOS_DIR = Path(os.environ.get("MINIGIT_REPOS_DIR", _FALLBACK_REPOS))


class CreateRepoRequest(BaseModel):
    name: str


class CreateBranchRequest(BaseModel):
    name: str
    start_rev: str = "HEAD"


class WebCommitRequest(BaseModel):
    branch: str = "main"
    path: str
    content: str
    message: str
    author: str = "Developer <dev@minigit.local>"


def get_repos_root() -> Path:
    DEFAULT_REPOS_DIR.mkdir(parents=True, exist_ok=True)
    return DEFAULT_REPOS_DIR


def ensure_seeded() -> Path:
    root = get_repos_root()
    if not any((p / ".minigit").is_dir() for p in root.iterdir() if p.is_dir()):
        seed_demo_repo()
    return root


def _safe_repo(name: str) -> Repository:
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise HTTPException(status_code=400, detail="Invalid repository name")
    repo_path = ensure_seeded() / name
    if not (repo_path / ".minigit").is_dir():
        raise HTTPException(status_code=404, detail=f"Repository '{name}' not found")
    return Repository(repo_path)


def seed_demo_repo() -> None:
    """Create a sample repository on first run so the UI has history to browse."""
    root = get_repos_root()
    if any((p / ".minigit").is_dir() for p in root.iterdir() if p.is_dir()):
        return

    demo_dir = root / "hello-minigit"
    demo_dir.mkdir(parents=True, exist_ok=True)
    repo = Repository.init(demo_dir)

    (demo_dir / "README.md").write_text(
        "# Hello Mini Git\n\nA sample repository tracked by our pure-Python Mini Git engine.\n",
        encoding="utf-8",
    )
    (demo_dir / "src").mkdir(exist_ok=True)
    (demo_dir / "src" / "main.py").write_text(
        'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n\n\nif __name__ == "__main__":\n    print(greet("Mini Git"))\n',
        encoding="utf-8",
    )
    repo.add(["README.md", "src/main.py"])
    repo.commit("Initial commit: add README and main.py", author="Parikshit <parikshit@minigit.local>")

    (demo_dir / "src" / "utils.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (demo_dir / "src" / "main.py").write_text(
        'from utils import add\n\n\ndef greet(name: str) -> str:\n    return f"Hello, {name}!"\n\n\nif __name__ == "__main__":\n    print(greet("Mini Git"))\n    print("2 + 3 =", add(2, 3))\n',
        encoding="utf-8",
    )
    repo.add(["src/utils.py", "src/main.py"])
    repo.commit("Add utils.add helper and wire into main.py", author="Parikshit <parikshit@minigit.local>")

    # Create a feature branch with an extra commit
    repo.checkout("feature/docs", create=True)
    (demo_dir / "README.md").write_text(
        "# Hello Mini Git\n\nA sample repository tracked by our pure-Python Mini Git engine.\n\n## Usage\n\nRun `python src/main.py`.\n",
        encoding="utf-8",
    )
    repo.add(["README.md"])
    repo.commit("docs: add usage section to README", author="Parikshit <parikshit@minigit.local>")
    repo.checkout("main")


app = FastAPI(title="Mini Git Hub", version="0.1.0")


@app.on_event("startup")
def on_startup() -> None:
    seed_demo_repo()


@app.get("/api/repos")
def list_repos() -> list[dict]:
    root = ensure_seeded()
    repos = []
    for p in sorted(root.iterdir()):
        if p.is_dir() and (p / ".minigit").is_dir():
            repo = Repository(p)
            commits = repo.log("HEAD", limit=100)
            latest = asdict(commits[0]) if commits else None
            repos.append(
                {
                    "name": p.name,
                    "branch": current_branch(repo.git_dir),
                    "branches": list(repo.branches().keys()),
                    "commit_count": len(commits),
                    "latest_commit": latest,
                }
            )
    return repos


@app.post("/api/repos", status_code=201)
def create_repo(body: CreateRepoRequest) -> dict:
    name = body.name.strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid repository name")
    target = get_repos_root() / name
    if (target / ".minigit").is_dir():
        raise HTTPException(status_code=409, detail="Repository already exists")
    target.mkdir(parents=True, exist_ok=True)
    Repository.init(target)
    return {"name": name, "branch": "main"}


@app.get("/api/repos/{name}/summary")
def repo_summary(name: str) -> dict:
    repo = _safe_repo(name)
    branches = repo.branches()
    head_oid = resolve_head(repo.git_dir)
    active_branch = current_branch(repo.git_dir)
    return {
        "name": name,
        "active_branch": active_branch,
        "head_oid": head_oid,
        "branches": branches,
    }


@app.get("/api/repos/{name}/tree")
def get_tree(name: str, rev: str = "HEAD", path: str = "") -> dict:
    repo = _safe_repo(name)
    try:
        entries = repo.list_tree_dir(rev=rev, dir_path=path)
        commit = repo.get_commit(rev)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "rev": rev,
        "commit_oid": commit.oid,
        "path": path.strip("/"),
        "entries": entries,
    }


@app.get("/api/repos/{name}/blob")
def get_blob(name: str, rev: str = "HEAD", path: str = "") -> dict:
    repo = _safe_repo(name)
    if not path.strip("/"):
        raise HTTPException(status_code=400, detail="File path is required")
    try:
        oid, data = repo.read_blob_at(rev=rev, file_path=path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    binary = is_binary_bytes(data)
    return {
        "path": path.strip("/"),
        "oid": oid,
        "size": len(data),
        "is_binary": binary,
        "content": None if binary else data.decode("utf-8", errors="replace"),
    }


@app.get("/api/repos/{name}/commits")
def get_commits(name: str, rev: str = "HEAD", limit: int = 50) -> list[dict]:
    repo = _safe_repo(name)
    try:
        commits = repo.log(rev=rev, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return [asdict(c) for c in commits]


@app.get("/api/repos/{name}/commits/{oid}")
def get_commit_detail(name: str, oid: str) -> dict:
    repo = _safe_repo(name)
    try:
        info = repo.get_commit(oid)
        diffs = repo.commit_diff(info.oid)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "commit": asdict(info),
        "diffs": [asdict(d) for d in diffs],
    }


@app.get("/api/repos/{name}/objects/{oid}")
def inspect_object(name: str, oid: str) -> dict:
    """Inspect a raw object (blob, tree, commit) from .minigit/objects."""
    repo = _safe_repo(name)
    try:
        obj_type, data = read_object(repo.git_dir, oid)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    payload: dict = {"oid": oid, "type": obj_type, "size": len(data)}
    if obj_type == "blob":
        binary = is_binary_bytes(data)
        payload["is_binary"] = binary
        payload["content"] = None if binary else data.decode("utf-8", errors="replace")
    elif obj_type == "tree":
        payload["entries"] = [
            {"mode": e.mode, "name": e.name, "oid": e.oid, "type": "tree" if e.is_tree else "blob"}
            for e in parse_tree(data)
        ]
    elif obj_type == "commit":
        payload["commit"] = asdict(parse_commit(data))
    return payload


@app.post("/api/repos/{name}/branches", status_code=201)
def create_branch(name: str, body: CreateBranchRequest) -> dict:
    repo = _safe_repo(name)
    try:
        oid = repo.create_branch(body.name.strip(), start_rev=body.start_rev)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"branch": body.name.strip(), "oid": oid}


@app.post("/api/repos/{name}/commit", status_code=201)
def create_web_commit(name: str, body: WebCommitRequest) -> dict:
    """Write a file into the repo worktree, stage it, and create a commit."""
    repo = _safe_repo(name)
    rel_path = body.path.strip().lstrip("/")
    if not rel_path or ".." in Path(rel_path).parts:
        raise HTTPException(status_code=400, detail="Invalid file path")

    try:
        if body.branch in repo.branches():
            repo.checkout(body.branch)
        dest = repo.worktree / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body.content, encoding="utf-8")
        repo.add([rel_path])
        oid = repo.commit(body.message.strip() or f"Update {rel_path}", author=body.author)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"oid": oid, "branch": body.branch, "path": rel_path}


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
