"""Synthetic tests: no game files needed. Run: python -m pytest tests/
or plain: python tests/test_extractor.py"""
import pathlib
import struct
import sys
import tempfile
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from extractor import containers, cpk, detect
from extractor.glb_export import (AnimationData, ChannelData, MaterialData,
                                  MeshData, NodeData, PrimitiveData, SkinData,
                                  build_glb)


def make_utf(table_name, columns, rows):
    """columns: [(name, type_id)]; rows: list of tuples. Per-row storage."""
    strings = bytearray(b"\0")
    string_offsets = {}

    def intern(s):
        if s not in string_offsets:
            string_offsets[s] = len(strings)
            strings.extend(s.encode() + b"\0")
        return string_offsets[s]

    name_off = intern(table_name)
    col_name_offs = [intern(c[0]) for c in columns]
    # encode row values, interning strings as we go
    fmt = {4: ">I", 6: ">Q", 0x0A: ">I"}
    row_blobs = []
    for row in rows:
        blob = bytearray()
        for (_name, type_id), value in zip(columns, row):
            if type_id == 0x0A:
                blob += struct.pack(">I", intern(value))
            else:
                blob += struct.pack(fmt[type_id], value)
        row_blobs.append(bytes(blob))
    row_width = len(row_blobs[0]) if row_blobs else 0
    schema = bytearray()
    for (_name, type_id), off in zip(columns, col_name_offs):
        schema.append(0x50 | type_id)
        schema += struct.pack(">I", off)
    header_len = 0x20
    rows_off = header_len - 8 + len(schema)
    strings_off = rows_off + row_width * len(rows)
    data_off = strings_off + len(strings)
    table = bytearray()
    table += b"@UTF"
    table += struct.pack(">I", 0)  # size placeholder
    table += struct.pack(">HHIIIHHI", 0, rows_off, strings_off, data_off,
                         name_off, len(columns), row_width, len(rows))
    assert len(table) == header_len
    table += schema
    for blob in row_blobs:
        table += blob
    table += strings
    struct.pack_into(">I", table, 4, len(table) - 8)
    return bytes(table)


def packet(magic, payload):
    return magic + struct.pack("<III", 0xFF, len(payload), 0) + payload


def make_cpk(path, files):
    """files: [(dir, name, data)] stored uncompressed."""
    toc_offset = 0x800
    content_offset = 0x1000
    toc_rows = []
    offset = 0
    blobs = []
    for dir_name, name, data in files:
        toc_rows.append((dir_name, name, len(data), len(data), offset))
        blobs.append(data)
        offset += len(data)
    header = make_utf("CpkHeader",
                      [("TocOffset", 6), ("ContentOffset", 6), ("Files", 4)],
                      [(toc_offset, content_offset, len(files))])
    toc = make_utf("CpkToc",
                   [("DirName", 0x0A), ("FileName", 0x0A), ("FileSize", 4),
                    ("ExtractSize", 4), ("FileOffset", 6)],
                   toc_rows)
    blob = bytearray(content_offset)
    blob[:16 + len(header)] = packet(b"CPK ", header)
    blob[toc_offset:toc_offset + 16 + len(toc)] = packet(b"TOC ", toc)
    # FileOffset base = min(Toc, Content) = 0x800, data at content_offset
    # so stored offsets must be shifted; rebuild toc with real offsets.
    toc_rows = [(d, n, s, e, o + content_offset - toc_offset)
                for (d, n, s, e, o) in toc_rows]
    toc = make_utf("CpkToc",
                   [("DirName", 0x0A), ("FileName", 0x0A), ("FileSize", 4),
                    ("ExtractSize", 4), ("FileOffset", 6)],
                   toc_rows)
    blob[toc_offset:toc_offset + 16 + len(toc)] = packet(b"TOC ", toc)
    for data in blobs:
        blob += data
    pathlib.Path(path).write_bytes(bytes(blob))


def test_cpk_roundtrip():
    with tempfile.TemporaryDirectory() as tmp:
        archive = pathlib.Path(tmp) / "data.cpk"
        make_cpk(archive, [("unit", "agumon.bundle", b"UnityFS-fake"),
                           ("", "readme.txt", b"hello")])
        entries = cpk.list_entries(archive)
        assert [e["name"] for e in entries] == ["agumon.bundle", "readme.txt"]
        out = pathlib.Path(tmp) / "out"
        assert cpk.extract(archive, out) == 2
        assert (out / "unit" / "agumon.bundle").read_bytes() == b"UnityFS-fake"
        assert (out / "readme.txt").read_bytes() == b"hello"


def test_crilayla_literals():
    # Build a literal-only CRILAYLA stream for tail b"ABC" + 256 head bytes.
    # Decoder reads bits from payload end backwards, MSB first, and writes
    # output backwards: encode literals C, B, A in that order.
    bits = []
    for byte in b"CBA":
        bits.append(0)
        bits.extend((byte >> shift) & 1 for shift in range(7, -1, -1))
    while len(bits) % 8:
        bits.append(0)
    payload = bytearray()
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        payload.append(value)
    payload.reverse()  # decoder consumes from the end
    head = bytes(range(256))
    data = b"CRILAYLA" + struct.pack("<II", 3, len(payload)) + bytes(payload) + head
    assert cpk.decompress_crilayla(data) == head + b"ABC"


def test_detect_il2cpp_and_mono():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "Game_Data" / "il2cpp_data" / "Metadata").mkdir(parents=True)
        (root / "GameAssembly.dll").write_bytes(b"MZ")
        meta = root / "Game_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat"
        meta.write_bytes(struct.pack("<II", 0xFAB11BAF, 31) + b"\0" * 16)
        (root / "DigimonDataR.cpk").write_bytes(b"CPK ")
        report = detect.detect(root)
        assert report["backend"] == "il2cpp"
        assert report["metadata_version"] == 31
        assert len(report["containers"]) == 1
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "Game_Data" / "Managed").mkdir(parents=True)
        (root / "Game_Data" / "Managed" / "Assembly-CSharp.dll").write_bytes(b"MZ")
        assert detect.detect(root)["backend"] == "mono"


def test_zip_container_traversal_guard():
    with tempfile.TemporaryDirectory() as tmp:
        archive = pathlib.Path(tmp) / "game.apk"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("assets/bin/Data/resources.assets", b"x")
            zf.writestr("../evil.txt", b"x")
        out = pathlib.Path(tmp) / "out"
        assert containers.unpack(archive, out, log=lambda m: None) == 1
        assert (out / "assets" / "bin" / "Data" / "resources.assets").exists()
        assert not (pathlib.Path(tmp) / "evil.txt").exists()


def test_glb_skinned():
    nodes = [NodeData(name="root", children=[1, 2]),
             NodeData(name="bone", translation=(0, 1, 0)),
             NodeData(name="meshnode", mesh=0, skin=0)]
    mesh = MeshData(
        name="tri", positions=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)],
        joints=[(0, 0, 0, 0)] * 3, weights=[(1, 0, 0, 0)] * 3,
        primitives=[PrimitiveData(indices=[0, 1, 2], material=0)])
    skin = SkinData(joints=[1], skeleton=0,
                    inverse_bind=[[1, 0, 0, 0, 0, 1, 0, 0,
                                   0, 0, 1, 0, 0, -1, 0, 1]])
    anim = AnimationData(name="wave", channels=[ChannelData(
        node=1, path="rotation", times=[0.0, 1.0],
        values=[(0, 0, 0, 1), (0, 0.7071, 0, 0.7071)])])
    glb = build_glb(nodes, [mesh], [MaterialData(name="m")], [skin], [anim], [0])
    assert glb[:4] == b"glTF"
    from pygltflib import GLTF2
    doc = GLTF2.load_from_bytes(glb)
    assert doc.skins[0].joints == [1]
    assert doc.animations[0].name == "wave"
    assert doc.meshes[0].primitives[0].attributes.JOINTS_0 is not None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
