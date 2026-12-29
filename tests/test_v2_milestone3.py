"""Tests for MiniGit v2.0 Milestone 3: rename detection, binary handling, advanced diff."""

from pathlib import Path

from minigit.diff import format_diff_stat, is_binary_bytes
from minigit.repo import Repository


def test_binary_detection_and_diff(tmp_path: Path) -> None:
    assert is_binary_bytes(b"\x00\x01\x02") is True
    assert is_binary_bytes(bytes(range(1, 20)) * 5) is True
    assert is_binary_bytes(b"hello world\nline 2\n") is False

    repo = Repository.init(tmp_path)
    (tmp_path / "img.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    repo.add(["img.bin"])
    c1 = repo.commit("add bin")

    (tmp_path / "img.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03\x04")
    diffs = repo.working_diff()
    assert len(diffs) == 1
    assert diffs[0].is_binary is True
    assert "Binary files" in diffs[0].patch
    assert "11 -> 13 bytes" in diffs[0].patch

    repo.add(["img.bin"])
    c2 = repo.commit("update bin")
    rev_diffs = repo.diff_revs(c1, c2)
    assert len(rev_diffs) == 1 and rev_diffs[0].is_binary is True


def test_rename_detection_exact_and_similar(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    content = "\n".join(f"line {i}" for i in range(20)) + "\n"
    (tmp_path / "old_name.py").write_text(content, encoding="utf-8")
    repo.add(["old_name.py"])
    c1 = repo.commit("add old_name")

    # Exact rename
    (tmp_path / "old_name.py").unlink()
    (tmp_path / "new_name.py").write_text(content, encoding="utf-8")
    repo.add(["old_name.py", "new_name.py"])
    c2 = repo.commit("exact rename")

    diffs = repo.commit_diff(c2)
    assert len(diffs) == 1
    assert diffs[0].status == "renamed"
    assert diffs[0].old_path == "old_name.py"
    assert diffs[0].path == "new_name.py"
    assert diffs[0].similarity == 100

    # Similar rename with slight edit
    (tmp_path / "new_name.py").unlink()
    edited = content + "line 20\n"
    (tmp_path / "final_name.py").write_text(edited, encoding="utf-8")
    repo.add(["new_name.py", "final_name.py"])
    c3 = repo.commit("similar rename")

    diffs3 = repo.diff_revs(c2, c3)
    assert len(diffs3) == 1
    assert diffs3[0].status == "renamed"
    assert diffs3[0].old_path == "new_name.py"
    assert diffs3[0].path == "final_name.py"
    assert diffs3[0].similarity is not None and diffs3[0].similarity >= 90

    stat = format_diff_stat(diffs3)
    assert "new_name.py -> final_name.py" in stat
    assert "1 insertion(s)(+)" in stat
