"""Read-only CriWare CPK extraction (pure Python, no dependencies).

Format summary (public reverse-engineering documentation):
  - Packets: 4-byte magic ("CPK ", "TOC ", "ITOC", "ETOC"), then
    little-endian u32 flags (0xFF = plain), u32 payload size, u32 reserved.
  - Payload is a big-endian "@UTF" table: magic, u32 table size, then
    u16 version, u16 rows offset, u32 strings offset, u32 data offset,
    u32 table-name offset, u16 column count, u16 row width, u32 row
    count (offsets relative to byte 8 of the table). Columns follow:
    flag byte (storage in high nibble: 0x10 zero, 0x30/0x70 constant,
    0x50 per-row; type in low nibble) + u32 name offset; constant
    columns carry their value inline after the name.
  - The CPK header row gives TocOffset/ContentOffset. TOC rows give
    DirName/FileName/FileSize/ExtractSize/FileOffset; FileOffset is
    relative to min(TocOffset, ContentOffset) with TocOffset capped
    at 0x800 in some titles.
  - Entries with ExtractSize != FileSize are CRILAYLA-compressed.
  - @UTF payloads may be masked with CRI's LCG byte stream
    (m = 0x655f; byte ^= m & 0xFF; m = m * 0x4115 & 0xFFFF).
"""
from __future__ import annotations

import pathlib
import struct

_TYPE_FMT = {0: ">B", 1: ">b", 2: ">H", 3: ">h", 4: ">I", 5: ">i",
             6: ">Q", 7: ">q", 8: ">f", 9: ">d"}


def _unmask(data: bytes) -> bytes:
    out = bytearray(data)
    m = 0x655F
    for i in range(len(out)):
        out[i] ^= m & 0xFF
        m = (m * 0x4115) & 0xFFFF
    return bytes(out)


def parse_utf(data: bytes):
    """Parse one @UTF table -> (table_name, [row dict, ...])."""
    if data[:4] != b"@UTF":
        data = _unmask(data)
    if data[:4] != b"@UTF":
        raise ValueError("no @UTF table (masked/encrypted variant unsupported)")
    (_version, rows_off, strings_off, data_off, name_off,
     col_count, row_width, row_count) = struct.unpack_from(">HHIIIHHI", data, 8)
    base = 8  # offsets are relative to just after magic+size

    def string_at(off):
        start = base + strings_off + off
        end = data.index(b"\0", start)
        return data[start:end].decode("utf-8", "replace")

    def value_at(type_id, pos):
        if type_id in _TYPE_FMT:
            fmt = _TYPE_FMT[type_id]
            return struct.unpack_from(fmt, data, pos)[0], struct.calcsize(fmt)
        if type_id == 0x0A:  # string
            return string_at(struct.unpack_from(">I", data, pos)[0]), 4
        if type_id == 0x0B:  # data blob
            off, size = struct.unpack_from(">II", data, pos)
            start = base + data_off + off
            return data[start:start + size], 8
        raise ValueError(f"unknown @UTF column type {type_id:#x}")

    columns = []
    pos = 0x20
    for _ in range(col_count):
        flag = data[pos]
        name = string_at(struct.unpack_from(">I", data, pos + 1)[0])
        pos += 5
        storage, type_id = flag & 0xF0, flag & 0x0F
        if storage in (0x30, 0x70):
            value, size = value_at(type_id, pos)
            pos += size
            columns.append((name, "const", value))
        elif storage == 0x50:
            columns.append((name, "row", type_id))
        else:  # 0x10 zero / 0x00 none
            columns.append((name, "zero", None))

    rows = []
    for i in range(row_count):
        pos = base + rows_off + i * row_width
        row = {}
        for name, storage, payload in columns:
            if storage == "row":
                row[name], size = value_at(payload, pos)
                pos += size
            elif storage == "const":
                row[name] = payload
            else:
                row[name] = None
        rows.append(row)
    return string_at(name_off), rows


def _read_packet(fh, offset):
    fh.seek(offset)
    header = fh.read(16)
    if len(header) < 16:
        raise ValueError(f"truncated packet at {offset:#x}")
    magic = header[:4]
    _flags, size, _reserved = struct.unpack("<III", header[4:16])
    payload = fh.read(size)
    if len(payload) < size:
        raise ValueError(f"truncated packet payload at {offset:#x}")
    return magic, payload


class _BitReader:
    """CRILAYLA bitstream: bytes consumed from the end, MSB first."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = len(data)  # next byte to load is pos-1
        self.current = 0
        self.bits_left = 0

    def bit(self):
        if self.bits_left == 0:
            self.pos -= 1
            if self.pos < 0:
                raise ValueError("CRILAYLA stream underrun")
            self.current = self.data[self.pos]
            self.bits_left = 8
        self.bits_left -= 1
        return (self.current >> self.bits_left) & 1

    def bits(self, count):
        value = 0
        for _ in range(count):
            value = (value << 1) | self.bit()
        return value


def decompress_crilayla(data: bytes) -> bytes:
    if data[:8] != b"CRILAYLA":
        raise ValueError("missing CRILAYLA magic")
    uncompressed_size, compressed_size = struct.unpack_from("<II", data, 8)
    payload = data[16:16 + compressed_size]
    head = data[16 + compressed_size:16 + compressed_size + 0x100]
    out = bytearray(uncompressed_size + len(head))
    out[:len(head)] = head
    reader = _BitReader(payload)
    pos = len(out)  # write backwards from the end
    while pos > len(head):
        if reader.bit():
            offset = reader.bits(13) + 3
            length = reader.bits(2)
            if length == 3:
                tier = reader.bits(3)
                length += tier
                if tier == 7:
                    tier = reader.bits(5)
                    length += tier
                    if tier == 31:
                        while True:
                            tier = reader.bits(8)
                            length += tier
                            if tier < 255:
                                break
            length += 3
            for _ in range(length):
                pos -= 1
                if pos < len(head) or pos + offset >= len(out):
                    raise ValueError("CRILAYLA backreference out of range")
                out[pos] = out[pos + offset]
        else:
            pos -= 1
            out[pos] = reader.bits(8)
    return bytes(out)


def list_entries(path):
    """Return [{dir, name, offset, size, extract_size}, ...] for a CPK."""
    path = pathlib.Path(path)
    with path.open("rb") as fh:
        magic, payload = _read_packet(fh, 0)
        if magic != b"CPK ":
            raise ValueError(f"{path.name}: not a CPK file (magic {magic!r})")
        _name, header_rows = parse_utf(payload)
        if not header_rows:
            raise ValueError(f"{path.name}: empty CPK header table")
        header = header_rows[0]
        toc_offset = int(header.get("TocOffset") or 0)
        content_offset = int(header.get("ContentOffset") or 0)
        if not toc_offset:
            raise ValueError(
                f"{path.name}: no TOC (ITOC-only archives are not supported yet)")
        magic, payload = _read_packet(fh, toc_offset)
        if magic.strip() != b"TOC":
            raise ValueError(f"{path.name}: expected TOC packet, got {magic!r}")
        _name, rows = parse_utf(payload)

    # base = min(ContentOffset, min(TocOffset, 0x800)); the cap matters
    # for CPKs with the TOC at end-of-file.
    base = min(content_offset, min(toc_offset, 0x800)) if content_offset else toc_offset
    entries = []
    for row in rows:
        entries.append({
            "dir": (row.get("DirName") or "").replace("\\", "/"),
            "name": row.get("FileName") or "",
            "offset": base + int(row.get("FileOffset") or 0),
            "size": int(row.get("FileSize") or 0),
            "extract_size": int(row.get("ExtractSize") or row.get("FileSize") or 0),
        })
    return entries


def extract(path, dest, log=print) -> int:
    path = pathlib.Path(path)
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    entries = list_entries(path)
    count = 0
    with path.open("rb") as fh:
        for entry in entries:
            if not entry["name"]:
                continue
            rel = pathlib.PurePosixPath(entry["dir"]) / entry["name"]
            target = (dest / pathlib.Path(*rel.parts)).resolve()
            if dest.resolve() not in target.parents and target != dest.resolve():
                log(f"WARN skipped unsafe CPK entry {rel}")
                continue
            fh.seek(entry["offset"])
            data = fh.read(entry["size"])
            if entry["extract_size"] != entry["size"] or data[:8] == b"CRILAYLA":
                data = decompress_crilayla(data)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            count += 1
    return count
