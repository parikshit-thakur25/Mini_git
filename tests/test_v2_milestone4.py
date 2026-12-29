"""Tests for MiniGit v2.0 Milestone 4: delta compression, packfiles, gc, and fsck."""

from pathlib import Path

from minigit.objects import list_loose_objects, object_path
from minigit.pack import apply_delta, encode_delta
from minigit.refs import resolve_head
from minigit.repo import Repository


def test_delta_encode_apply_roundtrip() -> None:
    base = ("line " * 100 + "end\n").encode("utf-8")
    target = ("line " * 100 + "modified end!\n").encode("utf-8")
    delta = encode_delta(base, target)
    assert len(delta) < len(target)
    assert apply_delta(base, delta) == target


def test_gc_packs_with_deltas_prunes_unreachable_and_preserves_reads(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    base_text = "\n".join(f"shared line {i}" for i in range(60)) + "\n"
    (tmp_path / "doc.txt").write_text(base_text, encoding="utf-8")
    repo.add(["doc.txt"])
    c1 = repo.commit("v1")

    (tmp_path / "doc.txt").write_text(base_text + "extra line 60\n", encoding="utf-8")
    repo.add(["doc.txt"])
    c2 = repo.commit("v2")

    # Create an unreachable blob via hash_file
    (tmp_path / "orphan.txt").write_text("orphan data\n", encoding="utf-8")
    orphan_oid = repo.hash_file(tmp_path / "orphan.txt", write=True)
    (tmp_path / "orphan.txt").unlink()

    assert orphan_oid in repo.unreachable_objects()

    stats = repo.gc(prune=True, pack=True)
    assert stats["pruned"] == 1
    assert stats["packed"] >= 6
    assert stats["deltas"] >= 1
    assert stats["pack_file"] is not None
    assert len(list_loose_objects(repo.git_dir)) == 0
    assert not object_path(repo.git_dir, orphan_oid).exists()

    # Reads, log, diff, and checkout still work transparently from packfile
    history = repo.log("HEAD")
    assert [c.oid for c in history] == [c2, c1]
    repo.checkout(c1)
    assert (tmp_path / "doc.txt").read_text(encoding="utf-8") == base_text

    # fsck passes on packed repo
    report = repo.fsck()
    assert report["ok"] is True
    assert report["checked"] == stats["packed"]
    assert report["errors"] == []


def test_fsck_detects_corrupt_loose_object(tmp_path: Path) -> None:
    repo = Repository.init(tmp_path)
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    repo.add(["a.txt"])
    c1 = repo.commit("init")
    assert resolve_head(repo.git_dir) == c1

    # Corrupt a loose object by replacing it with a different valid zlib payload
    blob_oid = repo.read_blob_at("HEAD", "a.txt")[0]
    import zlib

    object_path(repo.git_dir, blob_oid).write_bytes(zlib.compress(b"blob 4\x00evil"))
    report = repo.fsck()
    assert report["ok"] is False
    assert any("corrupt sha1" in err for err in report["errors"])
