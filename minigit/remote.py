"""Remote repository protocol, object transfer, auth, and transport layer."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from .objects import (
    hash_object,
    list_all_objects,
    parse_commit,
    parse_tag,
    parse_tree,
    read_object,
)
from .refs import list_branches, list_tags, read_ref, resolve_head, write_ref


class RemoteError(Exception):
    """Base error for remote operations."""


class RemoteAuthError(RemoteError):
    """Raised when remote authentication fails (401/403)."""


class RemoteNetworkError(RemoteError):
    """Raised on network, DNS, timeout, or connection errors."""


class RemoteValidationError(RemoteError):
    """Raised when the remote URL/path is not a valid MiniGit repository."""


class RemoteDivergenceError(RemoteError):
    """Raised when a push is rejected due to non-fast-forward divergent history."""


def collect_missing_objects(
    git_dir: Path,
    want_oids: list[str],
    have_oids: set[str] | None = None,
) -> list[dict]:
    """Walk object graph from `want_oids`, stopping at `have_oids`, and encode bundle."""
    have = have_oids or set()
    seen: set[str] = set()
    queue = [oid for oid in want_oids if oid]
    bundle: list[dict] = []

    while queue:
        oid = queue.pop(0)
        if not oid or oid in seen or oid in have:
            continue
        seen.add(oid)
        try:
            obj_type, data = read_object(git_dir, oid)
        except FileNotFoundError:
            continue

        bundle.append(
            {
                "oid": oid,
                "type": obj_type,
                "data": base64.b64encode(data).decode("ascii"),
            }
        )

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

    return bundle


def receive_object_bundle(git_dir: Path, objects: list[dict]) -> int:
    """Validate SHA-1 and store transferred objects into `.minigit/objects/`."""
    written = 0
    for item in objects:
        oid = item["oid"]
        obj_type = item["type"]
        data = base64.b64decode(item["data"].encode("ascii"))
        header = f"{obj_type} {len(data)}\x00".encode("utf-8")
        computed = hashlib.sha1(header + data).hexdigest()
        if computed != oid:
            raise RemoteValidationError(
                f"Transferred object integrity mismatch: expected {oid}, got {computed}"
            )
        hash_object(git_dir, obj_type, data, write=True)
        written += 1
    return written


def _is_ancestor(git_dir: Path, ancestor: str, descendant: str) -> bool:
    if ancestor == descendant:
        return True
    seen: set[str] = set()
    q = [descendant]
    while q:
        cur = q.pop(0)
        if cur == ancestor:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        try:
            obj_type, data = read_object(git_dir, cur)
            if obj_type == "commit":
                q.extend(parse_commit(data).parents)
        except FileNotFoundError:
            continue
    return False


class LocalTransport:
    """Direct filesystem transport for local MiniGit repositories."""

    def __init__(self, remote_path: Path) -> None:
        self.worktree = remote_path.resolve()
        self.git_dir = self.worktree / ".minigit"

    def validate(self) -> dict:
        if not self.git_dir.is_dir() or not (self.git_dir / "objects").is_dir():
            raise RemoteValidationError(
                f"Not a valid MiniGit repository: {self.worktree}"
            )
        return {"ok": True, "type": "local", "path": str(self.worktree)}

    def list_refs(self) -> dict[str, str]:
        self.validate()
        refs: dict[str, str] = {}
        head = resolve_head(self.git_dir)
        if head:
            refs["HEAD"] = head
        for b, oid in list_branches(self.git_dir).items():
            refs[f"refs/heads/{b}"] = oid
        for t, oid in list_tags(self.git_dir).items():
            refs[f"refs/tags/{t}"] = oid
        return refs

    def fetch_objects(self, want_oids: list[str], have_oids: list[str]) -> list[dict]:
        self.validate()
        return collect_missing_objects(self.git_dir, want_oids, set(have_oids))

    def push_objects(
        self,
        objects: list[dict],
        ref_updates: list[dict],
        force: bool = False,
    ) -> dict:
        self.validate()
        stored = receive_object_bundle(self.git_dir, objects)
        updated: list[str] = []

        for upd in ref_updates:
            ref_name = upd["ref"]
            new_oid = upd["new_oid"]
            cur_oid = read_ref(self.git_dir, ref_name)
            if cur_oid and cur_oid != new_oid and not force:
                if not _is_ancestor(self.git_dir, cur_oid, new_oid):
                    raise RemoteDivergenceError(
                        f"non-fast-forward update rejected for {ref_name} "
                        f"(remote {cur_oid[:7]} is not an ancestor of {new_oid[:7]})"
                    )
            write_ref(self.git_dir, ref_name, new_oid)
            updated.append(ref_name)

        return {"ok": True, "stored": stored, "updated": updated}


class HttpTransport:
    """HTTP/JSON transport for remote MiniGit servers with Bearer auth."""

    def __init__(self, base_url: str, token: str | None = None, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token or os.environ.get("MINIGIT_REMOTE_TOKEN")
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            if exc.code in (401, 403):
                raise RemoteAuthError(f"Authentication failed ({exc.code}): {body_text}") from exc
            if exc.code == 404:
                raise RemoteValidationError(f"Remote repository not found: {url}") from exc
            if exc.code == 409:
                raise RemoteDivergenceError(body_text or "Push rejected: non-fast-forward") from exc
            raise RemoteError(f"Remote HTTP {exc.code}: {body_text}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RemoteNetworkError(f"Network error contacting {url}: {exc}") from exc

    def validate(self) -> dict:
        res = self._request("GET", "/info")
        if not res.get("ok"):
            raise RemoteValidationError(f"Invalid MiniGit remote at {self.base_url}")
        return res

    def list_refs(self) -> dict[str, str]:
        return self._request("GET", "/refs").get("refs", {})

    def fetch_objects(self, want_oids: list[str], have_oids: list[str]) -> list[dict]:
        res = self._request("POST", "/fetch", {"want": want_oids, "have": have_oids})
        return res.get("objects", [])

    def push_objects(
        self,
        objects: list[dict],
        ref_updates: list[dict],
        force: bool = False,
    ) -> dict:
        return self._request(
            "POST",
            "/push",
            {"objects": objects, "updates": ref_updates, "force": force},
        )


def make_transport(url: str, token: str | None = None) -> LocalTransport | HttpTransport:
    """Create a LocalTransport or HttpTransport from a remote URL or path."""
    if url.startswith("http://") or url.startswith("https://"):
        return HttpTransport(url, token=token)
    if url.startswith("file://"):
        return LocalTransport(Path(url[7:]))
    return LocalTransport(Path(url))
