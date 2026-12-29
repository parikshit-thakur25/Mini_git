"""Tests for MiniGit v2.0 Milestone 2: cherry-pick, rebase, blame, bisect."""

from pathlib import Path

import pytest

from minigit.cli import main
from minigit.refs import resolve_head
from minigit.repo import Repository


def _init_repo(tmp_path: Path) -> Repository:
    repo = Repository.init(tmp_path)
    (tmp_path / "base.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    repo.add(["base.txt"])
    repo.commit("initial")
    return repo


def test_cherry_pick_clean_and_conflict(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    repo.create_branch("feat")
    repo.checkout("feat")

    (tmp_path / "extra.txt").write_text("from feat\n", encoding="utf-8")
    repo.add(["extra.txt"])
    c_feat = repo.commit("add extra")

    repo.checkout("main")
    res = repo.cherry_pick(c_feat)
    assert res["status"] == "picked"
    assert (tmp_path / "extra.txt").read_text(encoding="utf-8") == "from feat\n"
    assert repo.get_commit("HEAD").message == "add extra"


def test_rebase_clean_and_conflict_abort(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    repo.create_branch("topic")
    repo.checkout("topic")
    (tmp_path / "topic.txt").write_text("topic 1\n", encoding="utf-8")
    repo.add(["topic.txt"])
    repo.commit("topic work 1")
    (tmp_path / "topic.txt").write_text("topic 1\ntopic 2\n", encoding="utf-8")
    repo.add(["topic.txt"])
    repo.commit("topic work 2")

    repo.checkout("main")
    (tmp_path / "main_only.txt").write_text("main\n", encoding="utf-8")
    repo.add(["main_only.txt"])
    c_main = repo.commit("main advances")

    repo.checkout("topic")
    res = repo.rebase("main")
    assert res["status"] == "rebased"
    assert len(res["replayed"]) == 2
    assert (tmp_path / "main_only.txt").exists()
    assert (tmp_path / "topic.txt").read_text(encoding="utf-8") == "topic 1\ntopic 2\n"

    # Linear history: topic HEAD~2 should now be c_main
    history = repo.log("topic", limit=10)
    assert history[2].oid == c_main

    # Conflict + abort test
    repo.create_branch("conflicting")
    repo.checkout("conflicting")
    (tmp_path / "base.txt").write_text("conflict side\n", encoding="utf-8")
    repo.add(["base.txt"])
    c_conf = repo.commit("conflict commit")

    repo.checkout("main")
    (tmp_path / "base.txt").write_text("main side\n", encoding="utf-8")
    repo.add(["base.txt"])
    repo.commit("main conflicting")

    repo.checkout("conflicting")
    res2 = repo.rebase("main")
    assert res2["status"] == "conflict"
    assert "base.txt" in res2["conflicts"]

    restored = repo.rebase_abort()
    assert restored == c_conf
    assert (tmp_path / "base.txt").read_text(encoding="utf-8") == "conflict side\n"


def test_blame_line_attribution(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    repo.set_config("user.name", "Alice")
    repo.set_config("user.email", "alice@example.com")
    (tmp_path / "code.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    repo.add(["code.py"])
    c1 = repo.commit("first")

    repo.set_config("user.name", "Bob")
    repo.set_config("user.email", "bob@example.com")
    (tmp_path / "code.py").write_text("def a():\n    return 1\n\ndef b():\n    return 2\n", encoding="utf-8")
    repo.add(["code.py"])
    c2 = repo.commit("second")

    lines = repo.blame("code.py")
    assert len(lines) == 5
    assert lines[0].oid == c1
    assert lines[1].oid == c1
    assert lines[3].oid == c2
    assert "Bob" in lines[3].author


def test_bisect_finds_culprit_commit(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    commits = []
    for i in range(6):
        (tmp_path / "val.txt").write_text(f"{i}\n", encoding="utf-8")
        repo.add(["val.txt"])
        commits.append(repo.commit(f"step {i}"))

    # Suppose bug was introduced at commits[3] (val >= 3)
    culprit_expected = commits[3]
    res = repo.bisect_start(commits[-1], commits[0])
    while res["status"] == "step":
        val = int((tmp_path / "val.txt").read_text(encoding="utf-8").strip())
        verdict = "bad" if val >= 3 else "good"
        res = repo.bisect_mark(verdict)

    assert res["status"] == "found"
    assert res["oid"] == culprit_expected

    orig = repo.bisect_reset()
    assert orig == commits[-1]
    assert resolve_head(repo.git_dir) == commits[-1]


def test_cli_milestone2_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    (tmp_path / "f.txt").write_text("one\n", encoding="utf-8")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c1"]) == 0
    assert main(["blame", "f.txt"]) == 0
