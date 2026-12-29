"""Tests for MiniGit v2.0 Milestone 1: detached HEAD, tags, reflog, stash, merge --abort."""

from pathlib import Path

import pytest

from minigit.cli import main
from minigit.objects import read_object
from minigit.refs import resolve_head, resolve_rev
from minigit.repo import Repository


def _init_repo(tmp_path: Path) -> Repository:
    repo = Repository.init(tmp_path)
    (tmp_path / "app.txt").write_text("line1\n", encoding="utf-8")
    repo.add(["app.txt"])
    repo.commit("initial commit")
    return repo


def test_detached_head_and_rev_suffixes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = resolve_head(repo.git_dir)
    assert c1 is not None

    (tmp_path / "app.txt").write_text("line1\nline2\n", encoding="utf-8")
    repo.add(["app.txt"])
    c2 = repo.commit("second commit")

    assert resolve_rev(repo.git_dir, "HEAD~1") == c1
    assert resolve_rev(repo.git_dir, "HEAD^") == c1

    repo.checkout(c1)
    st = repo.status()
    assert st.branch is None
    assert resolve_head(repo.git_dir) == c1
    assert (tmp_path / "app.txt").read_text(encoding="utf-8") == "line1\n"

    # Commit while detached advances HEAD without touching main
    (tmp_path / "detached.txt").write_text("detached\n", encoding="utf-8")
    repo.add(["detached.txt"])
    c3 = repo.commit("detached work")
    assert resolve_head(repo.git_dir) == c3
    assert repo.branches()["main"] == c2


def test_lightweight_and_annotated_tags(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = resolve_head(repo.git_dir)
    assert c1 is not None

    lw_oid = repo.create_tag("v0.1")
    assert lw_oid == c1

    ann_oid = repo.create_tag("v1.0", message="Release 1.0", annotated=True)
    assert ann_oid != c1
    obj_type, _ = read_object(repo.git_dir, ann_oid)
    assert obj_type == "tag"

    # Annotated tag resolves to the underlying commit OID
    assert resolve_rev(repo.git_dir, "v1.0") == c1
    assert set(repo.tags().keys()) == {"v0.1", "v1.0"}

    with pytest.raises(ValueError):
        repo.create_tag("v1.0")

    repo.delete_tag("v0.1")
    assert set(repo.tags().keys()) == {"v1.0"}


def test_reflog_tracks_commits_and_checkouts(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = resolve_head(repo.git_dir)
    repo.create_branch("feature")
    repo.checkout("feature")

    (tmp_path / "feat.txt").write_text("hello\n", encoding="utf-8")
    repo.add(["feat.txt"])
    c2 = repo.commit("feature work")

    head_log = repo.reflog("HEAD")
    assert len(head_log) >= 3
    assert head_log[0].new_oid == c2
    assert "commit:" in head_log[0].message
    assert "checkout:" in head_log[1].message

    main_log = repo.reflog("main")
    assert len(main_log) == 1
    assert main_log[0].new_oid == c1


def test_stash_push_list_apply_pop_drop(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    (tmp_path / "app.txt").write_text("line1\nwip change\n", encoding="utf-8")
    stash1 = repo.stash_push("first wip")
    assert stash1
    assert (tmp_path / "app.txt").read_text(encoding="utf-8") == "line1\n"
    assert len(repo.stash_list()) == 1

    (tmp_path / "app.txt").write_text("line1\nsecond wip\n", encoding="utf-8")
    repo.stash_push("second wip")
    entries = repo.stash_list()
    assert len(entries) == 2
    assert entries[0].message == "second wip"
    assert entries[1].message == "first wip"

    repo.stash_pop(0)
    assert (tmp_path / "app.txt").read_text(encoding="utf-8") == "line1\nsecond wip\n"
    assert len(repo.stash_list()) == 1

    repo.stash_drop(0)
    assert len(repo.stash_list()) == 0


def test_merge_abort_restores_pre_merge_state(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    repo.create_branch("side")
    repo.checkout("side")
    (tmp_path / "app.txt").write_text("side change\n", encoding="utf-8")
    repo.add(["app.txt"])
    repo.commit("side commit")

    repo.checkout("main")
    (tmp_path / "app.txt").write_text("main change\n", encoding="utf-8")
    repo.add(["app.txt"])
    c_main = repo.commit("main commit")

    res = repo.merge("side")
    assert res["status"] == "conflict"
    assert (repo.git_dir / "MERGE_HEAD").exists()
    assert "<<<<<<< HEAD" in (tmp_path / "app.txt").read_text(encoding="utf-8")

    restored_oid = repo.merge_abort()
    assert restored_oid == c_main
    assert not (repo.git_dir / "MERGE_HEAD").exists()
    assert not (repo.git_dir / "ORIG_HEAD").exists()
    assert (tmp_path / "app.txt").read_text(encoding="utf-8") == "main change\n"


def test_cli_milestone1_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    (tmp_path / "a.txt").write_text("v1\n", encoding="utf-8")
    assert main(["add", "a.txt"]) == 0
    assert main(["commit", "-m", "init"]) == 0
    assert main(["tag", "-a", "v1.0", "-m", "first"]) == 0
    assert main(["tag"]) == 0
    assert main(["reflog"]) == 0

    (tmp_path / "a.txt").write_text("dirty\n", encoding="utf-8")
    assert main(["stash", "push", "-m", "cli wip"]) == 0
    assert main(["stash", "list"]) == 0
    assert main(["stash", "pop"]) == 0
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "dirty\n"
