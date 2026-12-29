"""Diff helpers for comparing blobs, detecting renames, and formatting stats."""

from __future__ import annotations

import difflib
from dataclasses import dataclass


@dataclass
class FileDiff:
    path: str
    status: str  # "added", "deleted", "modified", "renamed"
    old_oid: str | None
    new_oid: str | None
    is_binary: bool
    patch: str
    old_path: str | None = None
    similarity: int | None = None


_TEXT_CONTROLS = {7, 8, 9, 10, 12, 13, 27}


def is_binary_bytes(data: bytes) -> bool:
    """Detect binary content via NUL bytes or >30% non-text control bytes."""
    if not data:
        return False
    sample = data[:8192]
    if b"\x00" in sample:
        return True
    non_text = sum(1 for b in sample if b < 32 and b not in _TEXT_CONTROLS)
    return (non_text / len(sample)) > 0.30


def unified_diff_bytes(
    old_data: bytes | None,
    new_data: bytes | None,
    path: str,
    old_path: str | None = None,
    context: int = 3,
) -> tuple[bool, str]:
    """Produce a unified diff string between two byte blobs."""
    old_bytes = old_data or b""
    new_bytes = new_data or b""
    src_path = old_path or path

    if is_binary_bytes(old_bytes) or is_binary_bytes(new_bytes):
        return (
            True,
            f"Binary files a/{src_path} and b/{path} differ ({len(old_bytes)} -> {len(new_bytes)} bytes)\n",
        )

    old_lines = old_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
    new_lines = new_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)

    fromfile = f"a/{src_path}" if old_data is not None else "/dev/null"
    tofile = f"b/{path}" if new_data is not None else "/dev/null"

    diff_lines = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=fromfile,
        tofile=tofile,
        n=context,
        lineterm="\n",
    )
    return False, "".join(diff_lines)


def _similarity_ratio(a: bytes, b: bytes) -> float:
    if a == b:
        return 1.0
    if is_binary_bytes(a) or is_binary_bytes(b):
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def build_tree_diffs(
    old_items: dict[str, tuple[str | None, bytes]],
    new_items: dict[str, tuple[str | None, bytes]],
    detect_renames: bool = True,
    rename_threshold: float = 0.50,
    context: int = 3,
) -> list[FileDiff]:
    """Diff two {path: (oid, bytes)} maps with optional rename detection."""
    diffs: list[FileDiff] = []
    deleted: dict[str, tuple[str | None, bytes]] = {}
    added: dict[str, tuple[str | None, bytes]] = {}

    for path in sorted(set(old_items) | set(new_items)):
        in_old = path in old_items
        in_new = path in new_items
        if in_old and in_new:
            old_oid, old_b = old_items[path]
            new_oid, new_b = new_items[path]
            if old_oid is not None and old_oid == new_oid:
                continue
            if old_b == new_b:
                continue
            is_bin, patch = unified_diff_bytes(old_b, new_b, path, context=context)
            diffs.append(FileDiff(path, "modified", old_oid, new_oid, is_bin, patch))
        elif in_old:
            deleted[path] = old_items[path]
        else:
            added[path] = new_items[path]

    if detect_renames and deleted and added:
        matched_del: set[str] = set()
        matched_add: set[str] = set()
        candidates: list[tuple[float, str, str]] = []
        for dp, (d_oid, d_bytes) in deleted.items():
            for ap, (a_oid, a_bytes) in added.items():
                if d_oid and a_oid and d_oid == a_oid:
                    score = 1.0
                else:
                    score = _similarity_ratio(d_bytes, a_bytes)
                if score >= rename_threshold:
                    candidates.append((score, dp, ap))

        candidates.sort(key=lambda item: item[0], reverse=True)
        for score, dp, ap in candidates:
            if dp in matched_del or ap in matched_add:
                continue
            matched_del.add(dp)
            matched_add.add(ap)
            d_oid, d_bytes = deleted[dp]
            a_oid, a_bytes = added[ap]
            pct = int(round(score * 100))
            is_bin, patch = unified_diff_bytes(
                d_bytes, a_bytes, ap, old_path=dp, context=context
            )
            header = f"rename from {dp}\nrename to {ap} (similarity {pct}%)\n"
            diffs.append(
                FileDiff(
                    path=ap,
                    status="renamed",
                    old_oid=d_oid,
                    new_oid=a_oid,
                    is_binary=is_bin,
                    patch=header + patch,
                    old_path=dp,
                    similarity=pct,
                )
            )

        for dp in list(deleted.keys()):
            if dp in matched_del:
                del deleted[dp]
        for ap in list(added.keys()):
            if ap in matched_add:
                del added[ap]

    for dp, (d_oid, d_bytes) in sorted(deleted.items()):
        is_bin, patch = unified_diff_bytes(d_bytes, None, dp, context=context)
        diffs.append(FileDiff(dp, "deleted", d_oid, None, is_bin, patch))

    for ap, (a_oid, a_bytes) in sorted(added.items()):
        is_bin, patch = unified_diff_bytes(None, a_bytes, ap, context=context)
        diffs.append(FileDiff(ap, "added", None, a_oid, is_bin, patch))

    diffs.sort(key=lambda d: d.path)
    return diffs


def format_diff_stat(diffs: list[FileDiff]) -> str:
    """Format a `git diff --stat` style summary."""
    if not diffs:
        return ""
    lines: list[str] = []
    total_ins = 0
    total_del = 0
    for d in diffs:
        label = f"{d.old_path} -> {d.path}" if d.old_path else d.path
        if d.is_binary:
            lines.append(f" {label} | Bin")
            continue
        ins = 0
        rem = 0
        for line in d.patch.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                ins += 1
            elif line.startswith("-") and not line.startswith("---"):
                rem += 1
        total_ins += ins
        total_del += rem
        bar = "+" * min(ins, 20) + "-" * min(rem, 20)
        lines.append(f" {label} | {ins + rem} {bar}")
    lines.append(
        f" {len(diffs)} file(s) changed, {total_ins} insertion(s)(+), {total_del} deletion(s)(-)"
    )
    return "\n".join(lines) + "\n"
