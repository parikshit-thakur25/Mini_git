"""Tests for MiniGit v2.0 Milestone 5: commit graph visualization and benchmarking."""

from pathlib import Path

from minigit.repo import Repository


def test_log_graph_with_branch_and_merge(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    (tmp_path / "f.txt").write_text("base\n", encoding="utf-8")
    repo.add(["f.txt"])
    repo.commit("init")
    repo.create_tag("v1.0")

    repo.create_branch("feat")
    repo.checkout("feat")
    (tmp_path / "feat.txt").write_text("feature\n", encoding="utf-8")
    repo.add(["feat.txt"])
    repo.commit("feature work")

    repo.checkout("main")
    (tmp_path / "main.txt").write_text("main\n", encoding="utf-8")
    repo.add(["main.txt"])
    repo.commit("main work")

    res = repo.merge("feat")
    assert res["status"] == "merged"

    graph = repo.log_graph("HEAD", limit=10)
    joined = "\n".join(graph)
    assert "HEAD -> main" in joined
    assert "tag: v1.0" in joined
    assert "|\\" in joined
    assert "Merge branch 'feat'" in joined


def test_benchmark_reports_compression_and_fsck(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    res = repo.benchmark(commits=12, blob_size=2048)
    assert res["commits"] == 12
    assert res["fsck_ok"] is True
    assert res["deltas"] >= 1
    assert res["after_bytes"] < res["before_bytes"]
    assert res["compression_ratio"] < 1.0
