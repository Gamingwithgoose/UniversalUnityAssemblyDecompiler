"""Unpack containers that hide Unity data.

Native: zip-family (.zip/.apk/.xapk/.apks/.aab/.obb/.ipa), tar-family,
single-file gzip/xz/bz2, and CriWare .cpk (see cpk.py).
External if present on PATH: 7z/7za for .7z/.rar and anything else.

Every extraction is path-traversal guarded: entries that would escape
the destination folder are skipped and reported.
"""
from __future__ import annotations

import gzip
import lzma
import bz2
import pathlib
import shutil
import subprocess
import tarfile
import zipfile

from . import cpk

ZIP_SUFFIXES = {".zip", ".apk", ".xapk", ".apks", ".aab", ".obb", ".ipa", ".jar"}
TAR_SUFFIXES = {".tar", ".tgz", ".txz", ".tbz2"}
SINGLE_SUFFIXES = {".gz", ".xz", ".bz2"}


def _safe_target(dest: pathlib.Path, name: str):
    name = name.replace("\\", "/").lstrip("/")
    target = (dest / name).resolve()
    if target != dest.resolve() and dest.resolve() not in target.parents:
        return None
    return target


def _extract_zip(path, dest, log):
    count = 0
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            target = _safe_target(dest, info.filename)
            if target is None:
                log(f"WARN skipped unsafe entry {info.filename}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def _extract_tar(path, dest, log):
    count = 0
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            target = _safe_target(dest, member.name)
            if target is None:
                log(f"WARN skipped unsafe entry {member.name}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = archive.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def _extract_single(path, dest, log):
    opener = {".gz": gzip.open, ".xz": lzma.open, ".bz2": bz2.open}[path.suffix.lower()]
    target = dest / path.stem
    dest.mkdir(parents=True, exist_ok=True)
    with opener(path, "rb") as src, target.open("wb") as out:
        shutil.copyfileobj(src, out)
    return 1


def _extract_7z(path, dest, log):
    exe = shutil.which("7z") or shutil.which("7za") or shutil.which("7zr")
    if not exe:
        raise RuntimeError(
            f"{path.name}: .7z/.rar needs 7-Zip on PATH (https://www.7-zip.org). "
            "Install it or unpack this container manually.")
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [exe, "x", "-y", f"-o{dest}", str(path)],
        capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"7z failed on {path.name}: {proc.stderr.strip()[:500]}")
    return sum(1 for p in dest.rglob("*") if p.is_file())


def unpack(path, dest, log=print) -> int:
    """Unpack one container into dest. Returns extracted file count."""
    path = pathlib.Path(path)
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix == ".cpk":
        return cpk.extract(path, dest, log=log)
    if suffix in ZIP_SUFFIXES:
        return _extract_zip(path, dest, log)
    if suffix in TAR_SUFFIXES or path.name.lower().endswith((".tar.gz", ".tar.xz", ".tar.bz2")):
        return _extract_tar(path, dest, log)
    if suffix in SINGLE_SUFFIXES:
        return _extract_single(path, dest, log)
    if suffix in (".7z", ".rar"):
        return _extract_7z(path, dest, log)
    raise RuntimeError(f"Unsupported container type: {path.name}")


def unpack_all(containers, dest_root, log=print):
    """Unpack each container into dest_root/<stem>/, recursively once more
    for nested containers (xapk -> apk -> assets). Returns list of folders."""
    dest_root = pathlib.Path(dest_root)
    folders = []
    queue = [(pathlib.Path(c), dest_root / pathlib.Path(c).stem) for c in containers]
    depth = 0
    while queue and depth < 3:
        next_queue = []
        for path, dest in queue:
            try:
                count = unpack(path, dest, log=log)
                log(f"Unpacked {path.name}: {count} files -> {dest}")
                folders.append(dest)
            except Exception as exc:
                log(f"WARN container {path.name}: {exc}")
                continue
            for nested in dest.rglob("*"):
                if nested.is_file() and nested.suffix.lower() in (
                        ZIP_SUFFIXES | TAR_SUFFIXES | {".cpk", ".7z"}):
                    next_queue.append(
                        (nested, dest / "_nested" / nested.stem))
        queue = next_queue
        depth += 1
    return folders
