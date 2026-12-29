"""Tests for Mini Git core engine and FastAPI web backend."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from minigit.repo import Repository
import server.app as server_app


def test_core_lifecycle(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    (tmp_path / "hello.txt").write_text("v1\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.py").write_text("x = 1\n", encoding="utf-8")

    st = repo.status()
    assert st.branch == "main"
    assert st.untracked == ["hello.txt", "sub/a.py"]

    repo.add(["hello.txt", "sub/a.py"])
    st = repo.status()
    assert st.staged == ["hello.txt", "sub/a.py"]

    c1 = repo.commit("initial commit")
    assert repo.status().staged == []

    # Modify and commit on a new branch
    repo.checkout("feature", create=True)
    (tmp_path / "hello.txt").write_text("v2\n", encoding="utf-8")
    assert repo.status().modified == ["hello.txt"]
    repo.add(["hello.txt"])
    c2 = repo.commit("update hello")

    diffs = repo.commit_diff(c2)
    assert len(diffs) == 1
    assert diffs[0].path == "hello.txt"
    assert diffs[0].status == "modified"
    assert "-v1" in diffs[0].patch
    assert "+v2" in diffs[0].patch

    # Switch back to main and verify working tree restored
    repo.checkout("main")
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "v1\n"
    assert len(repo.log("main")) == 1
    assert repo.log("main")[0].oid == c1

    # Version 1.0: config, .minigitignore, reset, rm, restore, merge
    repo.set_config("user.name", "Parikshit")
    repo.set_config("user.email", "p@minigit.local")
    assert repo.read_config()["user.name"] == "Parikshit"

    (tmp_path / ".minigitignore").write_text("*.log\n", encoding="utf-8")
    (tmp_path / "debug.log").write_text("ignore me\n", encoding="utf-8")
    assert "debug.log" not in repo.status().untracked

    (tmp_path / "temp.txt").write_text("temp\n", encoding="utf-8")
    repo.add(["temp.txt"])
    repo.reset(["temp.txt"])
    assert "temp.txt" in repo.status().untracked

    # 3-way merge conflict & resolution
    (tmp_path / "hello.txt").write_text("main-edit\n", encoding="utf-8")
    repo.add(["hello.txt"])
    repo.commit("main edit")
    merge_res = repo.merge("feature")
    assert merge_res["status"] == "conflict"
    assert "hello.txt" in merge_res["conflicts"]
    (tmp_path / "hello.txt").write_text("resolved\n", encoding="utf-8")
    repo.add(["hello.txt"])
    merge_commit = repo.commit("resolve conflict")
    assert len(repo.get_commit(merge_commit).parents) == 2

    # rm & restore
    repo.rm(["sub/a.py"])
    assert not (tmp_path / "sub" / "a.py").exists()
    repo.restore(["sub/a.py"], source="HEAD")
    assert (tmp_path / "sub" / "a.py").exists()


def test_web_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(server_app, "DEFAULT_REPOS_DIR", tmp_path)
    server_app.seed_demo_repo()

    client = TestClient(server_app.app)

    # Root returns API status JSON
    res = client.get("/")
    assert res.status_code == 200
    assert res.json()["service"] == "minigit"

    # Demo repo is listed
    repos = client.get("/api/repos").json()
    assert len(repos) == 1
    assert repos[0]["name"] == "hello-minigit"

    # Tree & blob inspection
    tree = client.get("/api/repos/hello-minigit/tree?rev=main").json()
    names = [e["name"] for e in tree["entries"]]
    assert "README.md" in names
    assert "src" in names

    blob = client.get("/api/repos/hello-minigit/blob?rev=main&path=src/main.py").json()
    assert "greet" in blob["content"]

    # Object inspector
    obj = client.get(f"/api/repos/hello-minigit/objects/{blob['oid']}").json()
    assert obj["type"] == "blob"

    # Create a new repo and commit via API
    assert client.post("/api/repos", json={"name": "web-test"}).status_code == 201
    commit_res = client.post(
        "/api/repos/web-test/commit",
        json={
            "branch": "main",
            "path": "notes.txt",
            "content": "hello from web\n",
            "message": "add notes",
        },
    )
    assert commit_res.status_code == 201
    oid = commit_res.json()["oid"]

    detail = client.get(f"/api/repos/web-test/commits/{oid}").json()
    assert detail["commit"]["message"] == "add notes"
    assert detail["diffs"][0]["status"] == "added"

    # Sandbox CLI + internals endpoint
    internals = client.get("/api/repos/hello-minigit/internals").json()
    assert internals["active_branch"] == "main"
    assert len(internals["commits"]) >= 2

    cli_res = client.post(
        "/api/repos/hello-minigit/cli",
        json={"command": "minigit status"},
    ).json()
    assert cli_res["ok"] is True
    assert "On branch main" in cli_res["output"]

    # Download bundles for macOS & Windows
    assert client.get("/api/download/macos").status_code == 200
    assert client.get("/api/download/windows").status_code == 200

    # GitHub import validation
    assert client.post("/api/repos/import-github", json={"repo": "bad"}).status_code == 400
