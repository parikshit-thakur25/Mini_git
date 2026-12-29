"""Delta compression and packfile (.pack + .idx) implementation for MiniGit."""

from __future__ import annotations

import difflib
import hashlib
import json
import struct
import zlib
from pathlib import Path

PACK_MAGIC = b"MPACK"
PACK_VERSION = 1
ENTRY_FULL = 0
ENTRY_DELTA = 1

OP_COPY = 0x80
OP_INSERT = 0x00


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def encode_delta(base: bytes, target: bytes) -> bytes:
    """Encode `target` as a compact binary delta against `base`."""
    out = bytearray()
    out.extend(_encode_varint(len(base)))
    out.extend(_encode_varint(len(target)))

    # Line/chunk-level SequenceMatcher works well for both text and moderate binary blobs
    if len(base) <= 65536 and len(target) <= 65536:
        matcher = difflib.SequenceMatcher(None, base, target, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                length = i2 - i1
                if length > 0:
                    out.append(OP_COPY)
                    out.extend(_encode_varint(i1))
                    out.extend(_encode_varint(length))
            else:
                chunk = target[j1:j2]
                if chunk:
                    out.append(OP_INSERT)
                    out.extend(_encode_varint(len(chunk)))
                    out.extend(chunk)
    else:
        out.append(OP_INSERT)
        out.extend(_encode_varint(len(target)))
        out.extend(target)

    return bytes(out)


def apply_delta(base: bytes, delta: bytes) -> bytes:
    """Reconstruct `target` bytes from `base` and `delta`."""
    pos = 0
    base_len, pos = _decode_varint(delta, pos)
    target_len, pos = _decode_varint(delta, pos)
    if base_len != len(base):
        raise ValueError("Delta base length mismatch")

    out = bytearray()
    while pos < len(delta):
        op = delta[pos]
        pos += 1
        if op == OP_COPY:
            offset, pos = _decode_varint(delta, pos)
            length, pos = _decode_varint(delta, pos)
            out.extend(base[offset : offset + length])
        elif op == OP_INSERT:
            length, pos = _decode_varint(delta, pos)
            out.extend(delta[pos : pos + length])
            pos += length
        else:
            raise ValueError(f"Unknown delta opcode: {op}")

    if len(out) != target_len:
        raise ValueError("Delta target length mismatch")
    return bytes(out)


def pack_dir(git_dir: Path) -> Path:
    return git_dir / "objects" / "pack"


def list_pack_indices(git_dir: Path) -> list[tuple[Path, dict[str, int]]]:
    pdir = pack_dir(git_dir)
    if not pdir.exists():
        return []
    result: list[tuple[Path, dict[str, int]]] = []
    for idx_file in sorted(pdir.glob("*.idx")):
        pack_file = idx_file.with_suffix(".pack")
        if pack_file.exists():
            mapping = json.loads(idx_file.read_text(encoding="utf-8"))
            result.append((pack_file, mapping))
    return result


def read_packed_object(git_dir: Path, oid: str) -> tuple[str, bytes] | None:
    """Look up and reconstruct an object from packfiles, or return None if absent."""
    for pack_file, mapping in list_pack_indices(git_dir):
        if oid not in mapping:
            continue
        with pack_file.open("rb") as fh:
            return _read_entry_at(fh, mapping[oid], mapping)
    return None


def _read_entry_at(fh, offset: int, mapping: dict[str, int]) -> tuple[str, bytes]:
    fh.seek(offset)
    kind = fh.read(1)[0]
    type_len = fh.read(1)[0]
    obj_type = fh.read(type_len).decode("utf-8")
    _oid_bytes = fh.read(20)

    if kind == ENTRY_FULL:
        (comp_len,) = struct.unpack(">I", fh.read(4))
        payload = zlib.decompress(fh.read(comp_len))
        return obj_type, payload

    if kind == ENTRY_DELTA:
        base_oid = fh.read(20).hex()
        (comp_len,) = struct.unpack(">I", fh.read(4))
        delta = zlib.decompress(fh.read(comp_len))
        base_type, base_data = _read_entry_at(fh, mapping[base_oid], mapping)
        return base_type, apply_delta(base_data, delta)

    raise ValueError(f"Unknown pack entry kind: {kind}")


def write_packfile(
    git_dir: Path,
    objects: list[tuple[str, str, bytes]],
) -> dict:
    """Write `(oid, obj_type, data)` objects into a delta-compressed .pack + .idx."""
    pdir = pack_dir(git_dir)
    pdir.mkdir(parents=True, exist_ok=True)

    # Sort by (type, size) so similar-sized blobs/trees sit adjacent for delta compression
    ordered = sorted(objects, key=lambda item: (item[1], len(item[2]), item[0]))

    buf = bytearray()
    buf.extend(PACK_MAGIC)
    buf.extend(struct.pack(">II", PACK_VERSION, len(ordered)))

    index_map: dict[str, int] = {}
    last_by_type: dict[str, tuple[str, bytes]] = {}
    delta_count = 0
    raw_bytes = 0

    for oid, obj_type, data in ordered:
        raw_bytes += len(data)
        offset = len(buf)
        index_map[oid] = offset
        type_bytes = obj_type.encode("utf-8")
        oid_bytes = bytes.fromhex(oid)

        use_delta = False
        delta_comp = b""
        base_oid = ""

        if obj_type in ("blob", "tree") and obj_type in last_by_type:
            cand_oid, cand_data = last_by_type[obj_type]
            if abs(len(data) - len(cand_data)) <= max(4096, len(cand_data)):
                delta = encode_delta(cand_data, data)
                delta_comp = zlib.compress(delta, level=9)
                full_comp = zlib.compress(data, level=9)
                if len(delta_comp) < int(len(full_comp) * 0.85):
                    use_delta = True
                    base_oid = cand_oid

        if use_delta:
            buf.append(ENTRY_DELTA)
            buf.append(len(type_bytes))
            buf.extend(type_bytes)
            buf.extend(oid_bytes)
            buf.extend(bytes.fromhex(base_oid))
            buf.extend(struct.pack(">I", len(delta_comp)))
            buf.extend(delta_comp)
            delta_count += 1
        else:
            full_comp = zlib.compress(data, level=9)
            buf.append(ENTRY_FULL)
            buf.append(len(type_bytes))
            buf.extend(type_bytes)
            buf.extend(oid_bytes)
            buf.extend(struct.pack(">I", len(full_comp)))
            buf.extend(full_comp)
            last_by_type[obj_type] = (oid, data)

    pack_hash = hashlib.sha1(bytes(buf)).hexdigest()[:16]
    pack_path = pdir / f"pack-{pack_hash}.pack"
    idx_path = pdir / f"pack-{pack_hash}.idx"
    pack_path.write_bytes(bytes(buf))
    idx_path.write_text(json.dumps(index_map, separators=(",", ":")), encoding="utf-8")

    return {
        "pack_file": pack_path.name,
        "packed": len(ordered),
        "deltas": delta_count,
        "raw_bytes": raw_bytes,
        "pack_bytes": len(buf),
    }
