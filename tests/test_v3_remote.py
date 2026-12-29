"""Integration tests for MiniGit v3.0: remote, clone, fetch, pull, push, HTTP protocol, auth."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from minigit.cli import main
from minigit.refs import read_ref, resolve_head
from minigit.remote import (
    HttpTransport,
    RemoteAuthError,
    RemoteDivergenceError,
    RemoteNetworkError,
    RemoteValidationError,
    receive_object_bundle,
)
from minigit.repo import Repository
from server.app import app


def _make_origin(path: Path) -> Repository:
    repo = Repository.init(path)
    (path / "README.md").write_text("hello v3\n", encoding="utf-8")
    repo.add(["README.md"])
    repo.commit("initial commit")
    repo.create_tag("v0.1")
    return repo


def test_remote_config_and_validation(tmp_path: Path) -> None:
    origin = _make_origin(tmp_path / "origin")
    local = Repository.init(tmp_path / "local")

    local.add_remote("origin", str(origin.worktree))
    assert local.list_remotes() == {"origin": str(origin.worktree)}

    local.set_remote_url("origin", str(tmp_path / "other"))
    assert local.list_remotes() == {"origin": str(tmp_path / "other")}

    with pytest.raises(RemoteValidationError):
        local.ls_remote("origin")

    local.remove_remote("origin")
    assert local.list_remotes() == {}


def test_clone_fetch_pull_push_and_divergence(tmp_path: Path) -> None:
    origin = _make_origin(tmp_path / "origin")

    # Clone origin -> alice & bob
    alice = Repository.clone(str(origin.worktree), tmp_path / "alice")
    bob = Repository.clone(str(origin.worktree), tmp_path / "bob")

    assert (alice.worktree / "README.md").read_text(encoding="utf-8") == "hello v3\n"
    assert read_ref(alice.git_dir, "refs/remotes/origin/main") == resolve_head(origin.git_dir)
    assert read_ref(alice.git_dir, "refs/tags/v0.1") == resolve_head(origin.git_dir)

    # Alice commits and pushes
    (alice.worktree / "alice.txt").write_text("from alice\n", encoding="utf-8")
    alice.add(["alice.txt"])
    c_alice = alice.commit("alice commit")
    push_res = alice.push("origin")
    assert push_res["oid"] == c_alice
    assert read_ref(origin.git_dir, "refs/heads/main") == c_alice

    # Bob pulls fast-forward
    pull_res = bob.pull("origin")
    assert pull_res["status"] == "fast-forward"
    assert (bob.worktree / "alice.txt").read_text(encoding="utf-8") == "from alice\n"

    # Create divergent commit on origin and on bob
    (origin.worktree / "README.md").write_text("origin edit\n", encoding="utf-8")
    origin.add(["README.md"])
    origin.commit("origin diverges")

    (bob.worktree / "README.md").write_text("bob edit\n", encoding="utf-8")
    bob.add(["README.md"])
    bob.commit("bob diverges")

    # Non-fast-forward push must be rejected
    with pytest.raises(RemoteDivergenceError):
        bob.push("origin")

    # Pull detects merge conflict cleanly
    conflict_res = bob.pull("origin")
    assert conflict_res["status"] == "conflict"
    assert "README.md" in conflict_res["conflicts"]


def test_tampered_object_rejected(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    bad_bundle = [{"oid": "0" * 40, "type": "blob", "data": "aGVsbG8="}]
    with pytest.raises(RemoteValidationError):
        receive_object_bundle(repo.git_dir, bad_bundle)


def test_http_remote_endpoints_and_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIGIT_REPOS_DIR", str(tmp_path))
    monkeypatch.setenv("MINIGIT_REMOTE_TOKEN", "secret-token-123")

    origin = _make_origin(tmp_path / "remote-repo")
    client = TestClient(app)

    # Missing/invalid auth -> 401/403
    assert client.get("/api/remote/remote-repo/info").status_code == 401
    assert (
        client.get(
            "/api/remote/remote-repo/info",
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 403
    )

    headers = {"Authorization": "Bearer secret-token-123"}
    info = client.get("/api/remote/remote-repo/info", headers=headers)
    assert info.status_code == 200 and info.json()["ok"] is True

    refs = client.get("/api/remote/remote-repo/refs", headers=headers).json()["refs"]
    assert refs["refs/heads/main"] == resolve_head(origin.git_dir)

    # Fetch missing objects over HTTP API
    fetch_res = client.post(
        "/api/remote/remote-repo/fetch",
        json={"want": [refs["refs/heads/main"]], "have": []},
        headers=headers,
    )
    assert fetch_res.status_code == 200
    assert len(fetch_res.json()["objects"]) >= 3


def test_http_transport_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request

    def _fail(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _fail)
    transport = HttpTransport("http://localhost:9999/api/remote/demo", timeout=0.5)
    with pytest.raises(RemoteNetworkError):
        transport.validate()


def test_cli_remote_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin = _make_origin(tmp_path / "origin")
    dest = tmp_path / "cloned"
    assert main(["clone", str(origin.worktree), str(dest)]) == 0

    monkeypatch.chdir(dest)
    assert main(["remote", "-v"]) == 0
    assert main(["ls-remote", "origin"]) == 0
    (dest / "new.txt").write_text("cli push\n", encoding="utf-8")
    assert main(["add", "new.txt"]) == 0
    assert main(["commit", "-m", "cli commit"]) == 0
    assert main(["push", "origin", "-u"]) == 0
    assert main(["fetch", "origin"]) == 0
    assert main(["pull", "origin"]) == 0
