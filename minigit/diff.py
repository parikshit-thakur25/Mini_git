"""Diff helpers for comparing blobs and directory trees."""

from __future__ import annotations

import difflib
from dataclasses import dataclass


@dataclass
class FileDiff:
    path: str
    status: str  # "added", "deleted", "modified"
    old_oid: str | None
    new_oid: str | None
    is_binary: bool
    patch: str


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def unified_diff_bytes(
    old_data: bytes | None,
    new_data: bytes | None,
    path: str,
) -> tuple[bool, str]:
    """Produce a unified diff string between two byte blobs."""
    old_bytes = old_data or b""
    new_bytes = new_data or b""

    if is_binary_bytes(old_bytes) or is_binary_bytes(new_bytes):
        return True, f"Binary files a/{path} and b/{path} differ\n"

    old_lines = old_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
    new_lines = new_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)

    fromfile = f"a/{path}" if old_data is not None else "/dev/null"
    tofile = f"b/{path}" if new_data is not None else "/dev/null"

    diff_lines = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=fromfile,
        tofile=tofile,
        lineterm="\n",
    )
    return False, "".join(diff_lines)
