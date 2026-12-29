"""FastAPI backend serving the Mini Git REST API and static web UI."""

from __future__ import annotations

import io
import os
import re
import shlex
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from minigit.diff import is_binary_bytes
from minigit.index import read_index
from minigit.objects import parse_commit, parse_tree, read_object
from minigit.refs import current_branch, read_head, resolve_head
from minigit.remote import LocalTransport, RemoteDivergenceError
from minigit.repo import Repository

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
_FALLBACK_REPOS = Path("/tmp/minigit-repos") if os.environ.get("VERCEL") else (PROJECT_ROOT / "repos")
DEFAULT_REPOS_DIR = Path(os.environ.get("MINIGIT_REPOS_DIR", _FALLBACK_REPOS))


class CreateRepoRequest(BaseModel):
    name: str


class ImportGithubRequest(BaseModel):
    repo: str  # e.g. "owner/name" or "https://github.com/owner/name"


class CreateBranchRequest(BaseModel):
    name: str
    start_rev: str = "HEAD"


class WebCommitRequest(BaseModel):
    branch: str = "main"
    path: str
    content: str
    message: str
    author: str = "Developer <dev@minigit.local>"


class CliRequest(BaseModel):
    command: str


class RemoteFetchRequest(BaseModel):
    want: list[str]
    have: list[str] = []


class RemotePushRequest(BaseModel):
    objects: list[dict]
    updates: list[dict]
    force: bool = False


def get_repos_root() -> Path:
    env_dir = os.environ.get("MINIGIT_REPOS_DIR")
    root = Path(env_dir) if env_dir else DEFAULT_REPOS_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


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


@app.post("/api/repos/import-github", status_code=201)
def import_github_repo(body: ImportGithubRequest) -> dict:
    """Fetch a public GitHub repo archive and initialize it as a MiniGit repository."""
    raw = body.repo.strip().rstrip("/").removesuffix(".git")
    match = re.search(r"(?:github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$", raw)
    if not match:
        raise HTTPException(status_code=400, detail="Enter 'owner/repo' or a GitHub URL")

    owner, repo_name = match.group(1), match.group(2)
    target = ensure_seeded() / repo_name
    if (target / ".minigit").is_dir():
        raise HTTPException(status_code=409, detail=f"Repository '{repo_name}' already exists")

    zip_url = f"https://api.github.com/repos/{owner}/{repo_name}/zipball"
    req = urllib.request.Request(
        zip_url,
        headers={"User-Agent": "MiniGit-Web/1.0", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            archive_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=exc.code, detail=f"GitHub error: {exc.reason}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch GitHub repo: {exc}") from exc

    target.mkdir(parents=True, exist_ok=True)
    repo = Repository.init(target)

    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            parts = Path(member.filename).parts
            if len(parts) <= 1:
                continue
            rel = Path(*parts[1:])
            if any(p in (".git", ".minigit", "..") for p in rel.parts):
                continue
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(member.filename))

    repo.add(["."])
    oid = repo.commit(
        f"Import {owner}/{repo_name} from GitHub",
        author=f"{owner} <{owner}@users.noreply.github.com>",
    )
    return {"name": repo_name, "branch": "main", "oid": oid}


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


def _repo_internals(repo: Repository) -> dict:
    is_sym, head_target = read_head(repo.git_dir)
    index = read_index(repo.git_dir)
    commits = repo.log("HEAD", limit=30)

    objects = []
    obj_root = repo.git_dir / "objects"
    if obj_root.is_dir():
        for sub in sorted(obj_root.iterdir()):
            if sub.is_dir() and len(sub.name) == 2:
                for item in sorted(sub.iterdir()):
                    oid = sub.name + item.name
                    try:
                        obj_type, data = read_object(repo.git_dir, oid)
                        objects.append({"oid": oid, "type": obj_type, "size": len(data)})
                    except Exception:
                        pass

    return {
        "head": f"ref: {head_target}" if is_sym else head_target,
        "active_branch": current_branch(repo.git_dir),
        "branches": repo.branches(),
        "index": [
            {"path": p, "oid": e.oid, "mode": e.mode, "size": e.size}
            for p, e in sorted(index.items())
        ],
        "commits": [asdict(c) for c in commits],
        "objects": objects,
    }


@app.get("/api/repos/{name}/internals")
def get_internals(name: str) -> dict:
    return _repo_internals(_safe_repo(name))


@app.post("/api/repos/{name}/cli")
def run_sandbox_cli(name: str, body: CliRequest) -> dict:
    """Safely execute a MiniGit CLI command inside the repository."""
    repo = _safe_repo(name)
    raw = body.command.strip()
    if not raw:
        return {"ok": True, "output": "", "internals": _repo_internals(repo)}

    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        return {"ok": False, "output": f"parse error: {exc}", "internals": _repo_internals(repo)}

    if tokens[0] == "minigit":
        tokens = tokens[1:]
    if not tokens:
        return {"ok": True, "output": "", "internals": _repo_internals(repo)}

    cmd, *args = tokens
    try:
        if cmd == "help":
            out = (
                "Supported sandbox commands:\n"
                "  status\n"
                "  touch <file> [content]\n"
                "  add <file...>\n"
                "  commit -m \"<message>\"\n"
                "  log [--oneline | --graph]\n"
                "  branch [name]\n"
                "  checkout [-b] <target>\n"
                "  tag [name] [-d]\n"
                "  reflog\n"
                "  stash [push | list | pop]\n"
                "  blame <file>\n"
                "  gc | fsck\n"
                "  cat-file -p <oid>"
            )
        elif cmd == "status":
            st = repo.status()
            lines = [f"On branch {st.branch or '(detached HEAD)'}"]
            if st.staged:
                lines.append("Changes to be committed:")
                lines.extend(f"  staged:    {p}" for p in st.staged)
            if st.modified:
                lines.append("Changes not staged:")
                lines.extend(f"  modified:  {p}" for p in st.modified)
            if st.untracked:
                lines.append("Untracked files:")
                lines.extend(f"  untracked: {p}" for p in st.untracked)
            if not (st.staged or st.modified or st.untracked):
                lines.append("nothing to commit, working tree clean")
            out = "\n".join(lines)
        elif cmd == "touch":
            if not args:
                raise ValueError("usage: touch <file> [content]")
            rel = args[0].lstrip("/")
            if ".." in Path(rel).parts:
                raise ValueError("invalid path")
            dest = repo.worktree / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = " ".join(args[1:]) + "\n" if len(args) > 1 else f"# created {rel}\n"
            dest.write_text(text, encoding="utf-8")
            out = f"wrote {rel} ({len(text)} B)"
        elif cmd == "add":
            if not args:
                raise ValueError("usage: add <path...>")
            staged = repo.add(args)
            out = "\n".join(f"staged: {p}" for p in staged) or "nothing staged"
        elif cmd == "commit":
            if "-m" not in args:
                raise ValueError("usage: commit -m \"<message>\"")
            idx = args.index("-m")
            if idx + 1 >= len(args):
                raise ValueError("commit message required after -m")
            msg = args[idx + 1]
            oid = repo.commit(msg)
            out = f"[{oid[:7]}] {msg}"
        elif cmd == "log":
            if "--graph" in args:
                out = "\n".join(repo.log_graph("HEAD", limit=15)) or "No commits yet."
            elif "--oneline" in args:
                commits = repo.log("HEAD", limit=15)
                out = "\n".join(f"{c.oid[:7]} {c.message}" for c in commits) or "No commits yet."
            else:
                commits = repo.log("HEAD", limit=15)
                out = "\n\n".join(
                    f"commit {c.oid}\nAuthor: {c.author}\n\n    {c.message}" for c in commits
                ) or "No commits yet."
        elif cmd == "branch":
            if args:
                oid = repo.create_branch(args[0])
                out = f"Created branch {args[0]} at {oid[:7]}"
            else:
                cur = repo.status().branch
                out = "\n".join(
                    f"{'* ' if b == cur else '  '}{b}" for b in repo.branches()
                )
        elif cmd == "checkout":
            create = "-b" in args
            targets = [a for a in args if a != "-b"]
            if not targets:
                raise ValueError("usage: checkout [-b] <target>")
            oid = repo.checkout(targets[0], create=create)
            out = f"Switched to '{targets[0]}' ({oid[:7]})"
        elif cmd == "cat-file":
            targets = [a for a in args if a not in ("-p", "-t")]
            if not targets:
                raise ValueError("usage: cat-file -p <oid>")
            obj_type, data = repo.cat_file(targets[0])
            if "-t" in args:
                out = obj_type
            elif obj_type == "tree":
                out = "\n".join(f"{e.mode} {e.name} {e.oid[:7]}" for e in parse_tree(data))
            else:
                out = data.decode("utf-8", errors="replace")
        elif cmd == "tag":
            if "-d" in args:
                tname = next((a for a in args if a != "-d"), None)
                if not tname:
                    raise ValueError("usage: tag -d <name>")
                repo.delete_tag(tname)
                out = f"Deleted tag '{tname}'"
            elif args:
                oid = repo.create_tag(args[0])
                out = f"Created tag '{args[0]}' -> {oid[:7]}"
            else:
                out = "\n".join(repo.tags().keys()) or "No tags yet."
        elif cmd == "reflog":
            entries = repo.reflog("HEAD", limit=15)
            out = "\n".join(
                f"{e.new_oid[:7]} HEAD@{{{i}}}: {e.message}" for i, e in enumerate(entries)
            ) or "No reflog entries."
        elif cmd == "stash":
            action = args[0] if args else "push"
            if action == "push":
                oid = repo.stash_push()
                out = f"Saved working directory ({oid[:7]})"
            elif action == "list":
                out = "\n".join(
                    f"stash@{{{i}}}: {e.message}" for i, e in enumerate(repo.stash_list())
                ) or "No stashes."
            elif action == "pop":
                oid = repo.stash_pop(0)
                out = f"Popped stash@{{0}} ({oid[:7]})"
            else:
                raise ValueError("usage: stash [push | list | pop]")
        elif cmd == "blame":
            if not args:
                raise ValueError("usage: blame <file>")
            out = "\n".join(
                f"{b.oid[:7]} ({b.lineno:>3}) {b.text}" for b in repo.blame(args[0])
            )
        elif cmd == "gc":
            st = repo.gc(prune=True, pack=True)
            out = (
                f"gc: packed {st['packed']} objects ({st['deltas']} deltas), "
                f"pruned {st['pruned']}, {st['before_bytes']}B -> {st['after_bytes']}B"
            )
        elif cmd == "fsck":
            rep = repo.fsck()
            out = f"fsck checked {rep['checked']} object(s): {'OK' if rep['ok'] else 'FAILED'}"
        else:
            return {
                "ok": False,
                "output": f"unknown command '{cmd}'. Run 'help' for available commands.",
                "internals": _repo_internals(repo),
            }
        return {"ok": True, "output": out, "internals": _repo_internals(repo)}
    except Exception as exc:
        return {"ok": False, "output": f"error: {exc}", "internals": _repo_internals(repo)}


# ---------------------------------------------------------------------------
# Version 3.0: Remote Sync HTTP Protocol Endpoints
# ---------------------------------------------------------------------------


def _verify_remote_auth(authorization: str | None) -> None:
    expected = os.environ.get("MINIGIT_REMOTE_TOKEN")
    if not expected:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[len("Bearer ") :].strip()
    if token != expected:
        raise HTTPException(status_code=403, detail="Invalid remote token")


@app.get("/api/remote/{name}/info")
def remote_info(name: str, authorization: str | None = Header(default=None)) -> dict:
    _verify_remote_auth(authorization)
    repo = _safe_repo(name)
    return LocalTransport(repo.worktree).validate()


@app.get("/api/remote/{name}/refs")
def remote_refs(name: str, authorization: str | None = Header(default=None)) -> dict:
    _verify_remote_auth(authorization)
    repo = _safe_repo(name)
    return {"ok": True, "refs": LocalTransport(repo.worktree).list_refs()}


@app.post("/api/remote/{name}/fetch")
def remote_fetch(
    name: str,
    body: RemoteFetchRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _verify_remote_auth(authorization)
    repo = _safe_repo(name)
    objs = LocalTransport(repo.worktree).fetch_objects(body.want, body.have)
    return {"ok": True, "objects": objs}


@app.post("/api/remote/{name}/push")
def remote_push(
    name: str,
    body: RemotePushRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _verify_remote_auth(authorization)
    repo = _safe_repo(name)
    try:
        return LocalTransport(repo.worktree).push_objects(
            body.objects, body.updates, force=body.force
        )
    except RemoteDivergenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/download/{platform}")
def download_cli_bundle(platform: str) -> StreamingResponse:
    """Bundle the pure-Python minigit CLI with an OS-specific launcher."""
    if platform not in ("macos", "windows"):
        raise HTTPException(status_code=404, detail="Unsupported platform")

    buf = io.BytesIO()
    minigit_dir = PROJECT_ROOT / "minigit"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for py_file in sorted(minigit_dir.glob("*.py")):
            zf.write(py_file, arcname=f"minigit/{py_file.name}")

        if platform == "macos":
            launcher = "#!/usr/bin/env bash\npython3 -m minigit \"$@\"\n"
            info = zipfile.ZipInfo("minigit-cli")
            info.external_attr = 0o755 << 16
            zf.writestr(info, launcher)
            zf.writestr(
                "README.txt",
                "MiniGit for macOS\n\nRun commands using:\n  ./minigit-cli init\n  ./minigit-cli status\n\nOr install globally:\n  sudo cp minigit-cli /usr/local/bin/minigit\n",
            )
        else:
            zf.writestr("minigit.bat", "@echo off\r\npython -m minigit %*\r\n")
            zf.writestr(
                "README.txt",
                "MiniGit for Windows\r\n\r\nRun commands in Command Prompt or PowerShell:\r\n  minigit.bat init\r\n  minigit.bat status\r\n",
            )

    buf.seek(0)
    filename = f"minigit-{platform}.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
